# -*- coding: utf-8 -*-
"""
egela_gui.py
------------
Interfaz gráfica (Tkinter) para el descargador de PDFs de eGela.

Patrón usado: MVC ligero.
  - Modelo      -> egela_scraper.EgelaScraper (sin nada de UI)
  - Vista/Ctrl  -> este fichero (App), que orquesta pantallas y lanza
                   las operaciones de red en hilos aparte para no
                   congelar la ventana.

Flujo de pantallas:
  1) Login (usuario / contraseña)
  2) Selección de asignatura
  3) Árbol de carpetas y PDFs con checkboxes + descarga
"""

import os
import queue
import threading
import time
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor, as_completed
from tkinter import ttk, messagebox, filedialog

from egela_scraper import EgelaScraper, LoginError, OperationCancelled, sanitize_filename

CHECK_UNCHECKED = "☐"
CHECK_CHECKED = "☑"
CHECK_PARTIAL = "▣"

ICONS = {'topic': "📚 ", 'folder': "📁 ", 'file': "📄 "}


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("eGela · Descargador de PDFs")
        self.geometry("880x620")
        self.minsize(700, 500)

        self.scraper = EgelaScraper()
        self.msg_queue = queue.Queue()

        self.courses = []
        self.node_meta = {}     # iid -> nodo del modelo
        self.checked = {}       # iid -> bool
        self.dest_dir = None

        self.container = ttk.Frame(self)
        self.container.pack(fill='both', expand=True)

        self.frames = {}
        for F in (LoginFrame, CoursesFrame, TreeFrame):
            frame = F(self.container, self)
            self.frames[F] = frame
            frame.place(relwidth=1, relheight=1)

        self.show_frame(LoginFrame)
        self.after(100, self._poll_queue)

    def show_frame(self, cls):
        self.frames[cls].tkraise()
        if hasattr(self.frames[cls], 'on_show'):
            self.frames[cls].on_show()

    # ------------------------------------------------------------------ #
    # Comunicación hilo de trabajo -> hilo de la interfaz
    # ------------------------------------------------------------------ #
    def _poll_queue(self):
        try:
            while True:
                msg = self.msg_queue.get_nowait()
                self._handle_msg(msg)
        except queue.Empty:
            pass
        self.after(100, self._poll_queue)

    def _handle_msg(self, msg):
        kind = msg[0]

        if kind == 'login_ok':
            self.frames[CoursesFrame].populate(self.scraper.display_name, self.courses)
            self.show_frame(CoursesFrame)

        elif kind == 'login_error':
            self.frames[LoginFrame].on_error(msg[1])

        elif kind == 'status':
            self.frames[CoursesFrame].set_status(msg[1])

        elif kind == 'tree_ready':
            self.frames[TreeFrame].populate(msg[1], elapsed=msg[2])
            self.show_frame(TreeFrame)

        elif kind == 'build_cancelled':
            self.frames[CoursesFrame].set_loading(False)
            self.frames[CoursesFrame].set_status("Carga cancelada.")

        elif kind == 'build_error':
            messagebox.showerror("Error", msg[1])
            self.frames[CoursesFrame].set_loading(False)

        elif kind == 'log':
            self.frames[TreeFrame].log(msg[1])

        elif kind == 'progress_max':
            self.frames[TreeFrame].progress.config(maximum=msg[1], value=0)

        elif kind == 'progress':
            self.frames[TreeFrame].progress.config(value=msg[1])

        elif kind == 'download_done':
            self.frames[TreeFrame].download_finished(*msg[1:])


# ========================================================================
# Pantalla 1: Login
# ========================================================================
class LoginFrame(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app

        wrap = ttk.Frame(self)
        wrap.place(relx=0.5, rely=0.42, anchor='center')

        ttk.Label(wrap, text="eGela · Descargador de PDFs",
                  font=('Segoe UI', 16, 'bold')).grid(row=0, column=0, columnspan=2, pady=(0, 20))

        ttk.Label(wrap, text="Usuario:").grid(row=1, column=0, sticky='e', padx=5, pady=5)
        self.user_entry = ttk.Entry(wrap, width=30)
        self.user_entry.grid(row=1, column=1, pady=5)

        ttk.Label(wrap, text="Contraseña:").grid(row=2, column=0, sticky='e', padx=5, pady=5)
        self.pass_entry = ttk.Entry(wrap, width=30, show='*')
        self.pass_entry.grid(row=2, column=1, pady=5)

        self.show_pass_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(wrap, text="Mostrar contraseña", variable=self.show_pass_var,
                         command=self._toggle_show).grid(row=3, column=1, sticky='w')

        self.login_btn = ttk.Button(wrap, text="Iniciar sesión", command=self.do_login)
        self.login_btn.grid(row=4, column=0, columnspan=2, pady=15)

        self.status_label = ttk.Label(wrap, text="", foreground='red')
        self.status_label.grid(row=5, column=0, columnspan=2)

        self.pass_entry.bind('<Return>', lambda e: self.do_login())
        self.user_entry.bind('<Return>', lambda e: self.pass_entry.focus())

    def _toggle_show(self):
        self.pass_entry.config(show='' if self.show_pass_var.get() else '*')

    def do_login(self):
        usuario = self.user_entry.get().strip()
        password = self.pass_entry.get()
        if not usuario or not password:
            self.status_label.config(text="Introduce usuario y contraseña.")
            return

        self.login_btn.config(state='disabled')
        self.status_label.config(text="Conectando con eGela...", foreground='black')
        threading.Thread(target=self._login_worker, args=(usuario, password), daemon=True).start()

    def _login_worker(self, usuario, password):
        try:
            self.app.scraper.login(usuario, password)
            self.app.courses = self.app.scraper.list_courses()
            self.app.msg_queue.put(('login_ok',))
        except LoginError as e:
            self.app.msg_queue.put(('login_error', str(e)))
        except Exception as e:
            self.app.msg_queue.put(('login_error', f"Error inesperado: {e}"))

    def on_error(self, texto):
        self.login_btn.config(state='normal')
        self.status_label.config(text=texto, foreground='red')


# ========================================================================
# Pantalla 2: Selección de asignatura
# ========================================================================
class CoursesFrame(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app

        top = ttk.Frame(self, padding=15)
        top.pack(fill='x')
        self.welcome_label = ttk.Label(top, text="", font=('Segoe UI', 13, 'bold'))
        self.welcome_label.pack(anchor='w')

        body = ttk.Frame(self, padding=15)
        body.pack(fill='both', expand=True)

        ttk.Label(body, text="Selecciona una asignatura:").pack(anchor='w')
        self.listbox = tk.Listbox(body, height=15)
        self.listbox.pack(fill='both', expand=True, pady=8)
        self.listbox.bind('<Double-Button-1>', lambda e: self.load_course())

        bottom = ttk.Frame(self, padding=15)
        bottom.pack(fill='x')
        self.load_btn = ttk.Button(bottom, text="Cargar carpetas y PDFs",
                                    command=self.load_course)
        self.load_btn.pack(side='left')
        self.cancel_btn = ttk.Button(bottom, text="Cancelar", state='disabled',
                                      command=self.cancel_load)
        self.cancel_btn.pack(side='left', padx=(8, 0))
        self.status_label = ttk.Label(bottom, text="")
        self.status_label.pack(side='left', padx=15)

    def populate(self, display_name, courses):
        self.welcome_label.config(text=f"Bienvenido/a, {display_name}")
        self.listbox.delete(0, 'end')
        for nombre, _url in courses:
            self.listbox.insert('end', nombre)
        self.set_status("")
        self.set_loading(False)

    def set_status(self, texto):
        self.status_label.config(text=texto)

    def set_loading(self, loading):
        self.load_btn.config(state='disabled' if loading else 'normal')
        self.cancel_btn.config(state='normal' if loading else 'disabled')

    def cancel_load(self):
        self.cancel.set()
        self.cancel_btn.config(state='disabled')
        self.set_status("Cancelando...")

    def load_course(self):
        sel = self.listbox.curselection()
        if not sel:
            messagebox.showinfo("Selecciona una asignatura", "Elige primero una asignatura de la lista.")
            return
        nombre, url = self.app.courses[sel[0]]
        self.set_loading(True)
        self.set_status(f"Analizando '{nombre}'... esto puede tardar un poco.")
        self.cancel = threading.Event()  # un Event nuevo por operación
        threading.Thread(target=self._build_worker, args=(url, self.cancel), daemon=True).start()

    def _build_worker(self, course_url, cancel):
        inicio = time.perf_counter()
        try:
            temas = self.app.scraper.list_topics(course_url)
            topic_nodes = []
            for nombre_tema, url_tema in temas:
                if cancel.is_set():
                    raise OperationCancelled()
                self.app.msg_queue.put(('status', f"Analizando tema: {nombre_tema}"))
                nodo = self.app.scraper.build_topic_tree(
                    nombre_tema, url_tema,
                    progress_cb=lambda m: self.app.msg_queue.put(('status', m)),
                    cancel=cancel
                )
                topic_nodes.append(nodo)
            self.app.msg_queue.put(('tree_ready', topic_nodes, time.perf_counter() - inicio))
        except OperationCancelled:
            self.app.msg_queue.put(('build_cancelled',))
        except Exception as e:
            self.app.msg_queue.put(('build_error', str(e)))


# ========================================================================
# Pantalla 3: Árbol de carpetas/archivos con checkboxes + descarga
# ========================================================================
class TreeFrame(ttk.Frame):
    MAX_DOWNLOAD_WORKERS = 3  # descargas simultáneas (<= EgelaScraper.MAX_WORKERS)

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app

        top = ttk.Frame(self, padding=(15, 10))
        top.pack(fill='x')
        ttk.Button(top, text="⟵ Cambiar de asignatura",
                   command=lambda: app.show_frame(CoursesFrame)).pack(side='left')
        ttk.Button(top, text="Marcar todo", command=lambda: self.select_all(True)).pack(side='left', padx=5)
        ttk.Button(top, text="Desmarcar todo", command=lambda: self.select_all(False)).pack(side='left')

        mid = ttk.Frame(self, padding=(15, 0))
        mid.pack(fill='both', expand=True)

        self.tree = ttk.Treeview(mid, columns=('sel',), show='tree headings', selectmode='none')
        self.tree.heading('#0', text='Carpetas y archivos PDF')
        self.tree.heading('sel', text='✔')
        self.tree.column('#0', width=560, stretch=True)
        self.tree.column('sel', width=50, anchor='center', stretch=False)
        self.tree.pack(side='left', fill='both', expand=True)

        vsb = ttk.Scrollbar(mid, orient='vertical', command=self.tree.yview)
        vsb.pack(side='left', fill='y')
        self.tree.config(yscrollcommand=vsb.set)

        self.tree.bind('<Button-1>', self._on_click)

        dest_bar = ttk.Frame(self, padding=(15, 8))
        dest_bar.pack(fill='x')
        ttk.Button(dest_bar, text="Elegir carpeta destino...",
                   command=self.choose_dest).pack(side='left')
        self.dest_label = ttk.Label(dest_bar, text="(sin seleccionar)")
        self.dest_label.pack(side='left', padx=10)

        bottom = ttk.Frame(self, padding=(15, 5))
        bottom.pack(fill='x')
        self.download_btn = ttk.Button(bottom, text="Descargar seleccionados",
                                        command=self.start_download)
        self.download_btn.pack(side='left')
        self.cancel_btn = ttk.Button(bottom, text="Cancelar", state='disabled',
                                      command=self.cancel_download)
        self.cancel_btn.pack(side='left', padx=(8, 0))
        self.progress = ttk.Progressbar(bottom, mode='determinate', length=300)
        self.progress.pack(side='left', padx=15)

        log_frame = ttk.Frame(self, padding=(15, 0, 15, 15))
        log_frame.pack(fill='both', expand=False)
        ttk.Label(log_frame, text="Registro:").pack(anchor='w')
        self.log_text = tk.Text(log_frame, height=6, state='disabled', wrap='word')
        self.log_text.pack(fill='both', expand=True)

    # -------------------------- construcción del árbol ------------------
    def populate(self, topic_nodes, elapsed=None):
        self.tree.delete(*self.tree.get_children())
        self.node_meta = self.app.node_meta = {}
        self.checked = self.app.checked = {}
        self.log_clear()

        total_pdfs = 0
        for nodo in topic_nodes:
            self._insert_node('', nodo)
            total_pdfs += self._count_files(nodo)

        tiempo = f" en {elapsed:.1f} s" if elapsed is not None else ""
        self.log(f"Árbol cargado{tiempo}. {total_pdfs} archivo(s) PDF encontrados.")
        if total_pdfs == 0:
            self.log("No se ha encontrado ningún PDF en esta asignatura.")

    def _count_files(self, nodo):
        if nodo['type'] == 'file':
            return 1
        return sum(self._count_files(c) for c in nodo.get('children', []))

    def _insert_node(self, parent_iid, nodo):
        etiqueta = ICONS.get(nodo['type'], '') + nodo['name']
        iid = self.tree.insert(parent_iid, 'end', text=etiqueta, values=(CHECK_UNCHECKED,))
        self.node_meta[iid] = nodo
        self.checked[iid] = False
        for hijo in nodo.get('children', []):
            self._insert_node(iid, hijo)
        # Las carpetas/temas se muestran ya desplegados
        if nodo['type'] in ('topic', 'folder'):
            self.tree.item(iid, open=True)
        return iid

    # -------------------------- checkboxes -------------------------------
    def _on_click(self, event):
        region = self.tree.identify('region', event.x, event.y)
        if region != 'cell':
            return
        col = self.tree.identify_column(event.x)
        if col != '#1':
            return
        iid = self.tree.identify_row(event.y)
        if iid:
            self._toggle(iid)

    def _toggle(self, iid):
        nuevo_estado = not self.checked.get(iid, False)
        self._set_recursive(iid, nuevo_estado)
        self._update_ancestors(self.tree.parent(iid))

    def _set_recursive(self, iid, estado):
        self.checked[iid] = estado
        self.tree.set(iid, 'sel', CHECK_CHECKED if estado else CHECK_UNCHECKED)
        for hijo in self.tree.get_children(iid):
            self._set_recursive(hijo, estado)

    def _update_ancestors(self, iid):
        while iid:
            hijos = self.tree.get_children(iid)
            estados = [self.checked.get(h, False) for h in hijos]
            if estados and all(estados):
                self.checked[iid] = True
                self.tree.set(iid, 'sel', CHECK_CHECKED)
            elif any(estados):
                self.checked[iid] = False
                self.tree.set(iid, 'sel', CHECK_PARTIAL)
            else:
                self.checked[iid] = False
                self.tree.set(iid, 'sel', CHECK_UNCHECKED)
            iid = self.tree.parent(iid)

    def select_all(self, estado):
        for iid in self.tree.get_children(''):
            self._set_recursive(iid, estado)

    # -------------------------- descarga ----------------------------------
    def choose_dest(self):
        carpeta = filedialog.askdirectory(title="Selecciona la carpeta de destino")
        if carpeta:
            self.app.dest_dir = carpeta
            self.dest_label.config(text=carpeta)

    def _rel_dir_for(self, iid):
        partes = []
        p = self.tree.parent(iid)
        while p:
            partes.append(sanitize_filename(self.node_meta[p]['name']))
            p = self.tree.parent(p)
        partes.reverse()
        return os.path.join(*partes) if partes else ''

    def _gather_selected(self, parent=''):
        resultado = []
        for iid in self.tree.get_children(parent):
            nodo = self.node_meta[iid]
            if nodo['type'] == 'file' and self.checked.get(iid):
                resultado.append((iid, nodo))
            resultado.extend(self._gather_selected(iid))
        return resultado

    def start_download(self):
        if not self.app.dest_dir:
            self.choose_dest()
            if not self.app.dest_dir:
                return

        seleccionados = self._gather_selected()
        if not seleccionados:
            messagebox.showinfo("Nada seleccionado", "Marca al menos un archivo PDF para descargar.")
            return

        # La ruta relativa se calcula aquí (hilo de la interfaz): el Treeview
        # no debe consultarse desde los hilos de trabajo.
        seleccionados = [(nodo, self._rel_dir_for(iid)) for iid, nodo in seleccionados]
        self.download_btn.config(state='disabled')
        self.cancel_btn.config(state='normal')
        self.cancel = threading.Event()  # un Event nuevo por operación
        threading.Thread(target=self._download_worker, args=(seleccionados, self.cancel),
                         daemon=True).start()

    def cancel_download(self):
        self.cancel.set()
        self.cancel_btn.config(state='disabled')
        self.log("Cancelando... se terminan las descargas en curso.")

    def _download_one(self, nodo, dest_dir, cancel):
        """Descarga un archivo (se ejecuta en un hilo del pool).
        Devuelve (nodo, estado, mensaje) con estado
        'ok' | 'skip' | 'error' | 'cancel'."""
        if cancel.is_set():
            return nodo, 'cancel', ''
        ruta = os.path.join(dest_dir, sanitize_filename(nodo['name']))
        if os.path.exists(ruta):
            return nodo, 'skip', ruta
        try:
            ok, msg = self.app.scraper.download_file(nodo['url'], dest_dir,
                                                     filename_hint=nodo['name'],
                                                     cancel=cancel)
        except Exception as e:
            return nodo, 'error', f"{type(e).__name__}: {e}"
        if not ok and cancel.is_set():
            return nodo, 'cancel', ''
        return nodo, ('ok' if ok else 'error'), msg

    def _download_worker(self, seleccionados, cancel):
        total = len(seleccionados)
        self.app.msg_queue.put(('progress_max', total))
        ok_count = skip_count = error_count = cancel_count = hechos = 0

        # Dos archivos distintos podrían mapear a la misma ruta: se descarga uno solo
        tareas, vistas = [], set()
        for nodo, rel_dir in seleccionados:
            dest_dir = os.path.join(self.app.dest_dir, rel_dir)
            ruta = os.path.join(dest_dir, sanitize_filename(nodo['name']))
            if ruta in vistas:
                hechos += 1
                skip_count += 1
                self.app.msg_queue.put(('log', f"⏭ Duplicado en la selección, se omite: {nodo['name']}"))
                self.app.msg_queue.put(('progress', hechos))
                continue
            vistas.add(ruta)
            tareas.append((nodo, dest_dir))

        with ThreadPoolExecutor(max_workers=self.MAX_DOWNLOAD_WORKERS) as pool:
            futuros = [pool.submit(self._download_one, n, d, cancel) for n, d in tareas]
            for futuro in as_completed(futuros):
                nodo, estado, msg = futuro.result()
                hechos += 1
                if estado == 'ok':
                    ok_count += 1
                    self.app.msg_queue.put(('log', f"✔ {nodo['name']} → {msg}"))
                elif estado == 'skip':
                    skip_count += 1
                    self.app.msg_queue.put(('log', f"⏭ Ya existe, se omite: {msg}"))
                elif estado == 'cancel':
                    cancel_count += 1
                else:
                    error_count += 1
                    self.app.msg_queue.put(('log', f"✘ {nodo['name']}: {msg}"))
                self.app.msg_queue.put(('progress', hechos))

        self.app.msg_queue.put(('download_done', ok_count, skip_count, error_count, cancel_count))

    def download_finished(self, ok, skipped, errores, cancelados):
        self.download_btn.config(state='normal')
        self.cancel_btn.config(state='disabled')
        resumen = f"{ok} descargado(s), {skipped} ya existente(s), {errores} con error"
        if cancelados:
            resumen += f", {cancelados} cancelado(s)"
        resumen += "."
        titulo = "Descarga cancelada" if cancelados else "Descarga completada"
        self.log(f"{titulo}: {resumen}")
        messagebox.showinfo(titulo, resumen)

    # -------------------------- registro / log -----------------------------
    def log(self, texto):
        self.log_text.config(state='normal')
        self.log_text.insert('end', texto + "\n")
        self.log_text.see('end')
        self.log_text.config(state='disabled')

    def log_clear(self):
        self.log_text.config(state='normal')
        self.log_text.delete('1.0', 'end')
        self.log_text.config(state='disabled')


if __name__ == "__main__":
    App().mainloop()
