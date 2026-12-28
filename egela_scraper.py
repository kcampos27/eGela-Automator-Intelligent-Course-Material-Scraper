# -*- coding: utf-8 -*-
"""
egela_scraper.py
-----------------
Capa de MODELO (patrón MVC): toda la lógica de red / scraping de eGela,
completamente independiente de la interfaz gráfica.

La GUI (egela_gui.py) solo llama a los métodos de EgelaScraper y recibe
estructuras de datos (dicts) o llama a callbacks de progreso; nunca
maneja requests ni BeautifulSoup directamente.
"""

import os
import re
import bs4
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

TIMEOUT = (20, 60)  # (conexión, lectura) en segundos


_MOD_RE = re.compile(r'/mod/(resource|folder)/')
_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = {'CON', 'PRN', 'AUX', 'NUL',
                   *(f'COM{i}' for i in range(1, 10)),
                   *(f'LPT{i}' for i in range(1, 10))}


def sanitize_filename(nombre, default="sin_nombre"):
    """Devuelve un nombre seguro para usar como fichero o carpeta:
    sin separadores de ruta, sin caracteres inválidos en Windows,
    sin '..' ni nombres reservados."""
    nombre = _INVALID_CHARS.sub('_', str(nombre or ''))
    nombre = nombre.strip().rstrip('. ')
    if not nombre or set(nombre) <= {'.'}:
        return default
    if nombre.split('.')[0].upper() in _RESERVED_NAMES:
        nombre = '_' + nombre
    return nombre[:200]


class OperationCancelled(Exception):
    """Se lanza cuando el usuario cancela una operación larga."""


def _check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise OperationCancelled()


class LoginError(Exception):
    """Se lanza cuando el login falla o la sesión no es válida."""
    pass


class EgelaScraper:

    BASE_URL = "https://egela.ehu.eus/"
    PROFILE_URL = BASE_URL + "user/profile.php"
    MAX_WORKERS = 8  # peticiones simultáneas al comprobar archivos

    def __init__(self, debug=False):
        # Session: reutiliza la conexión TLS y gestiona las cookies sola.
        # Abrir una conexión nueva por cada PDF saturaba/bloqueaba al servidor.
        self.session = requests.Session()
        retry = Retry(total=4, connect=4, read=3, backoff_factor=1.5,
                      status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=frozenset(['GET']))
        adapter = HTTPAdapter(max_retries=retry, pool_connections=2,
                              pool_maxsize=self.MAX_WORKERS)
        self.session.mount('https://', adapter)
        self.session.mount('http://', adapter)
        self.logged_in = False
        self.display_name = None
        self._profile_soup = None
        self._base_soup = None
        self.debug = debug  # si es True, imprime cada petición/respuesta por consola

    # ------------------------------------------------------------------ #
    # Utilidades internas de red
    # ------------------------------------------------------------------ #
    def _log(self, metodo, uri, payload, respuesta):
        if not self.debug:
            return
        print(f"\n>>> SOLICITUD: {metodo} {uri}")
        if payload:
            print(f"CONTENIDO: {payload}")
        print(f"<<< RESPUESTA: {respuesta.status_code} {respuesta.reason}")
        if 'Location' in respuesta.headers:
            print(f"Location: {respuesta.headers['Location']}")
        if 'Set-Cookie' in respuesta.headers:
            print(f"Set-Cookie: {respuesta.headers['Set-Cookie']}")

    def _get(self, url, **kwargs):
        kwargs.setdefault('timeout', TIMEOUT)
        res = self.session.get(url, allow_redirects=False, **kwargs)
        self._log('GET', url, None, res)
        return res

    def _post(self, url, data, **kwargs):
        kwargs.setdefault('timeout', TIMEOUT)
        res = self.session.post(url, data=data, allow_redirects=False, **kwargs)
        self._log('POST', url, data, res)
        return res

    # ------------------------------------------------------------------ #
    # Login
    # ------------------------------------------------------------------ #
    def login(self, usuario, password):
        """Inicia sesión en eGela. Lanza LoginError si falla.
        Devuelve el nombre mostrado del usuario si tiene éxito."""

        res1 = self._get(self.BASE_URL)
        if 'Location' not in res1.headers:
            raise LoginError("No se ha podido contactar con eGela (respuesta inesperada).")

        uri_login = res1.headers['Location']
        res2 = self._get(uri_login)

        soup = BeautifulSoup(res2.text, 'html.parser')
        token_input = soup.find('input', attrs={'name': 'logintoken'})
        if not token_input:
            raise LoginError("No se ha encontrado el formulario de login.")
        login_token = token_input['value']

        payload = {
            'anchor': '',
            'logintoken': login_token,
            'username': usuario,
            'password': password,
        }

        # Igual que en el script original: hacemos el POST y NO intentamos
        # deducir el éxito/fracaso a partir de su status_code o su Location,
        # porque esa señal no es fiable en todas las instancias de Moodle.
        # (self._post ya actualiza la cookie de sesión si cambia)
        self._post(uri_login, payload)

        # La comprobación real de éxito, como en el original, se hace
        # accediendo al perfil: si las credenciales fallaron, Moodle nos
        # redirige de vuelta al login (no nos da un 200 con el perfil).
        res4 = self._get(self.PROFILE_URL)

        if res4.status_code != 200:
            raise LoginError("Usuario o contraseña incorrectos.")

        soup4 = BeautifulSoup(res4.text, 'html.parser')

        # Si en la página que se supone que es el perfil seguimos viendo
        # un campo de contraseña, es que nos han vuelto a mostrar el login.
        if soup4.find('input', attrs={'name': 'password'}):
            err = soup4.find(id='loginerrormessage') or soup4.find(class_='loginerrors')
            msg = err.get_text(strip=True) if err else "Usuario o contraseña incorrectos."
            raise LoginError(msg)

        res5= self._get(self.BASE_URL)
        soup5 = BeautifulSoup(res5.text, 'html.parser')
        self._base_soup = soup5

        titulo = soup4.find('h1')
        self.display_name = titulo.get_text(strip=True) if titulo else usuario
        self._profile_soup = soup4
        self.logged_in = True
        return self.display_name

    # ------------------------------------------------------------------ #
    # Listado de asignaturas y temas
    # ------------------------------------------------------------------ #
    def list_courses(self):
        """Devuelve [(nombre_asignatura, url), ...] leyendo la página de perfil."""
        if not self.logged_in:
            raise LoginError("No hay sesión iniciada.")

        cursos = []
        vistos = set()
        for a in self._base_soup.find_all('a', class_='aalink coursename mr-2 mb-1'):
            nombre = a.get_text(strip=True)
            url = a['href']
            if nombre and url not in vistos:
                vistos.add(url)
                cursos.append((nombre, url))
        return cursos

    def list_topics(self, course_url):
        """Devuelve [(nombre_tema, url), ...] (pestañas/secciones de la asignatura)."""
        res = self._get(course_url)
        soup = BeautifulSoup(res.text, 'html.parser')

        temas = []
        for li in soup.find_all('li', class_='nav-item'):
            link = li.find('a', class_='nav-link')
            if link and link.get('title'):
                temas.append((link['title'], link['href']))

        if not temas:
            # Cursos con formato de una sola página (sin pestañas)
            temas.append(("General", course_url))
        return temas

    # ------------------------------------------------------------------ #
    # Construcción del árbol de recursos (carpetas + archivos PDF)
    # ------------------------------------------------------------------ #
    def build_topic_tree(self, nombre_tema, url_tema, allowed_ext=('.pdf',),
                         progress_cb=None, cancel=None):
        """
        Devuelve un nodo raíz:
            {'type': 'topic', 'name': ..., 'children': [...]}
        Cada hijo es:
            {'type': 'folder', 'name': ..., 'children': [...]}
            {'type': 'file',   'name': ..., 'url': ...}
        Solo se incluyen archivos cuya extensión resuelta esté en allowed_ext.
        'cancel' es un threading.Event; si se activa se lanza OperationCancelled.
        """
        _check_cancel(cancel)
        res = self._get(url_tema)
        soup = bs4.BeautifulSoup(res.text, 'html.parser')
        nodo = {'type': 'topic', 'name': nombre_tema, 'children': []}
        self._recorrer_recursos(soup, nodo, allowed_ext, progress_cb, cancel)
        return nodo

    def _recorrer_recursos(self, soup, nodo_padre, allowed_ext, progress_cb, cancel=None):
        # 1) Leer los recursos de la página, conservando el orden original
        entradas = []
        for enlace in soup.find_all('a', href=True, attrs={'class': 'aalink stretched-link'}):
            # El tipo se deduce de la URL del m\u00f3dulo de Moodle (/mod/resource/,
            # /mod/folder/), que NO cambia con el idioma de la interfaz.
            m = _MOD_RE.search(enlace['href'])
            if not m:
                continue
            kind = 'file' if m.group(1) == 'resource' else 'folder'
            entradas.append({'kind': kind,
                             'nombre': self._nombre_recurso(enlace),
                             'url': enlace['href']})

        # 2) Resolver los nombres reales de todos los archivos EN PARALELO
        nombres = self._resolve_many([e for e in entradas if e['kind'] == 'file'],
                                     progress_cb, cancel)

        # 3) Construir los nodos en el orden original
        for e in entradas:
            if e['kind'] == 'file':
                nombre_real = nombres.get(e['url'])
                if nombre_real and nombre_real.lower().endswith(tuple(allowed_ext)):
                    nodo_padre['children'].append({
                        'type': 'file',
                        'name': nombre_real,
                        'url': e['url'],
                    })
            else:
                _check_cancel(cancel)
                if progress_cb:
                    progress_cb(f"Explorando carpeta: {e['nombre']}")
                subnodo = {'type': 'folder', 'name': e['nombre'], 'children': []}
                try:
                    res_sub = self._get(e['url'])
                except requests.RequestException as ex:
                    if progress_cb:
                        progress_cb(f"No se pudo abrir la carpeta '{e['nombre']}': {type(ex).__name__}")
                    continue
                soup_sub = bs4.BeautifulSoup(res_sub.text, 'html.parser')
                self._recorrer_recursos(soup_sub, subnodo, allowed_ext, progress_cb, cancel)
                # Solo añadimos la carpeta si contiene algo relevante
                if subnodo['children']:
                    nodo_padre['children'].append(subnodo)

    @staticmethod
    def _nombre_recurso(enlace):
        """Nombre visible del recurso, sin el texto oculto del tipo
        ('Archivo', 'File', 'Fitxategia'...) que Moodle a\u00f1ade en un span
        con clase 'accesshide'."""
        span = enlace.find('span', class_='instancename') or enlace.find('span') or enlace
        copia = bs4.BeautifulSoup(str(span), 'html.parser')
        for oculto in copia.find_all(class_='accesshide'):
            oculto.decompose()
        nombre = copia.get_text(' ', strip=True)
        return re.sub(r'\s+', ' ', nombre) or "sin_nombre"

    def _resolve_many(self, archivos, progress_cb, cancel=None):
        """Resuelve el nombre real de varios recursos en paralelo.
        Devuelve {url: nombre_real | None}. Un fallo de red en un archivo
        no afecta al resto."""
        resultados = {}
        if not archivos:
            return resultados

        def tarea(entrada):
            if cancel is not None and cancel.is_set():
                return entrada, None, None  # no se hace la petición
            try:
                return entrada, self._resolve_filename(entrada['url']), None
            except requests.RequestException as ex:
                return entrada, None, ex

        with ThreadPoolExecutor(max_workers=self.MAX_WORKERS) as pool:
            futuros = [pool.submit(tarea, e) for e in archivos]
            for futuro in as_completed(futuros):
                entrada, nombre, error = futuro.result()
                resultados[entrada['url']] = nombre
                if progress_cb:
                    if error:
                        progress_cb(f"No se pudo comprobar '{entrada['nombre']}': {type(error).__name__}")
                    else:
                        progress_cb(f"Comprobado: {entrada['nombre']}")
        _check_cancel(cancel)
        return resultados

    # ------------------------------------------------------------------ #
    # Utilidades compartidas por la comprobación y la descarga
    # ------------------------------------------------------------------ #
    SESION_EXPIRADA = "Sesión expirada. Vuelve a iniciar sesión."

    def _open_resource(self, url, max_redirects=10):
        """Sigue las redirecciones de un recurso Moodle hasta obtener un 200.
        Devuelve (respuesta_abierta_en_stream, None) o (None, mensaje_error).
        El llamador debe cerrar la respuesta."""
        uri_actual = url
        for _ in range(max_redirects):
            res = self.session.get(uri_actual, allow_redirects=False,
                                   stream=True, timeout=TIMEOUT)
            if res.status_code in (301, 302, 303, 307, 308):
                destino = res.headers.get('Location')
                res.close()
                if not destino:
                    return None, "Redirección sin destino."
                uri_actual = urljoin(uri_actual, destino)
                if "login/index.php" in uri_actual:
                    return None, self.SESION_EXPIRADA
                continue
            if res.status_code == 200:
                return res, None
            codigo = res.status_code
            res.close()
            return None, f"Error HTTP {codigo}"
        return None, "Demasiadas redirecciones."

    @staticmethod
    def _filename_from_headers(res):
        """Nombre de fichero indicado en Content-Disposition, o None."""
        cd = res.headers.get('Content-Disposition')
        if not cd or "filename=" not in cd:
            return None
        m = re.findall('filename="?(.+?)"?$', cd)
        if not m:
            return None
        nombre = m[0]
        try:
            nombre = nombre.encode('latin1').decode('utf-8')
        except Exception:
            pass
        return nombre

    def _resolve_filename(self, url):
        """Devuelve el nombre real del fichero SIN descargar su contenido
        (cierra la conexión en cuanto tiene las cabeceras)."""
        res, _error = self._open_resource(url)
        if res is None:
            return None
        try:
            return self._filename_from_headers(res)
        finally:
            res.close()

    # ------------------------------------------------------------------ #
    # Descarga de un fichero concreto
    # ------------------------------------------------------------------ #
    def download_file(self, url, dest_dir, filename_hint=None, allowed_ext=('.pdf',),
                      cancel=None):
        """Descarga un único recurso Moodle a dest_dir.
        Devuelve (ok: bool, mensaje_o_ruta: str).
        Si 'cancel' se activa durante la descarga se borra el parcial y
        se devuelve (False, "Cancelado.")."""
        if cancel is not None and cancel.is_set():
            return False, "Cancelado."
        res, error = self._open_resource(url)
        if res is None:
            return False, error

        try:
            nombre_real = self._filename_from_headers(res) or filename_hint
            if not nombre_real:
                return False, "No se pudo determinar el nombre del fichero."

            nombre_real = sanitize_filename(nombre_real)
            if allowed_ext and not nombre_real.lower().endswith(tuple(allowed_ext)):
                return False, f"Extensión no permitida: {nombre_real}"

            os.makedirs(dest_dir, exist_ok=True)
            path = os.path.join(dest_dir, nombre_real)
            # Defensa extra: la ruta final debe quedar dentro de dest_dir
            if os.path.commonpath([os.path.abspath(dest_dir),
                                   os.path.abspath(path)]) != os.path.abspath(dest_dir):
                return False, "Ruta de destino no permitida."

            # Se escribe en un .part y se renombra al terminar: si la descarga
            # se interrumpe nunca queda un PDF corrupto con el nombre final
            # (que luego se daría por "ya descargado").
            parcial = path + ".part"
            try:
                with open(parcial, 'wb') as f:
                    for chunk in res.iter_content(chunk_size=8192):
                        _check_cancel(cancel)
                        if chunk:
                            f.write(chunk)
                os.replace(parcial, path)
            except BaseException as e:
                if os.path.exists(parcial):
                    os.remove(parcial)
                if isinstance(e, OperationCancelled):
                    return False, "Cancelado."
                raise
            return True, path
        finally:
            res.close()
