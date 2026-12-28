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
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

TIMEOUT = (20, 60)  # (conexión, lectura) en segundos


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


class LoginError(Exception):
    """Se lanza cuando el login falla o la sesión no es válida."""
    pass


class EgelaScraper:

    BASE_URL = "https://egela.ehu.eus/"
    PROFILE_URL = BASE_URL + "user/profile.php"

    def __init__(self, debug=False):
        # Session: reutiliza la conexión TLS y gestiona las cookies sola.
        # Abrir una conexión nueva por cada PDF saturaba/bloqueaba al servidor.
        self.session = requests.Session()
        retry = Retry(total=4, connect=4, read=3, backoff_factor=1.5,
                      status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=frozenset(['GET']))
        adapter = HTTPAdapter(max_retries=retry, pool_connections=2, pool_maxsize=2)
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
    def build_topic_tree(self, nombre_tema, url_tema, allowed_ext=('.pdf',), progress_cb=None):
        """
        Devuelve un nodo raíz:
            {'type': 'topic', 'name': ..., 'children': [...]}
        Cada hijo es:
            {'type': 'folder', 'name': ..., 'children': [...]}
            {'type': 'file',   'name': ..., 'url': ...}
        Solo se incluyen archivos cuya extensión resuelta esté en allowed_ext.
        """
        res = self._get(url_tema)
        soup = bs4.BeautifulSoup(res.text, 'html.parser')
        nodo = {'type': 'topic', 'name': nombre_tema, 'children': []}
        self._recorrer_recursos(soup, nodo, allowed_ext, progress_cb)
        return nodo

    def _recorrer_recursos(self, soup, nodo_padre, allowed_ext, progress_cb):
        for enlace in soup.find_all('a', href=True, attrs={'class': 'aalink stretched-link'}):
            span = enlace.find('span')
            if not span:
                continue
            texto = span.text
            partes = texto.split(sep="  ")
            nombre_recurso = partes[0].strip()
            tipo_recurso = partes[-1].strip()
            url_recurso = enlace['href']

            if "Archivo" in tipo_recurso:
                if progress_cb:
                    progress_cb(f"Comprobando: {nombre_recurso}")
                try:
                    nombre_real = self._resolve_filename(url_recurso)
                except requests.RequestException as e:
                    # Un fallo de red en un fichero no debe abortar toda la asignatura
                    if progress_cb:
                        progress_cb(f"No se pudo comprobar '{nombre_recurso}': {type(e).__name__}")
                    continue
                if nombre_real and nombre_real.lower().endswith(tuple(allowed_ext)):
                    nodo_padre['children'].append({
                        'type': 'file',
                        'name': nombre_real,
                        'url': url_recurso,
                    })

            elif "Carpeta" in tipo_recurso:
                if progress_cb:
                    progress_cb(f"Explorando carpeta: {nombre_recurso}")
                subnodo = {'type': 'folder', 'name': nombre_recurso, 'children': []}
                res_sub = self._get(url_recurso)
                soup_sub = bs4.BeautifulSoup(res_sub.text, 'html.parser')
                self._recorrer_recursos(soup_sub, subnodo, allowed_ext, progress_cb)
                # Solo añadimos la carpeta si contiene algo relevante
                if subnodo['children']:
                    nodo_padre['children'].append(subnodo)

    def _resolve_filename(self, url, max_redirects=10):
        """Sigue las redirecciones del recurso Moodle y devuelve el nombre real
        del fichero SIN descargar su contenido (cierra la conexión en cuanto
        tiene las cabeceras)."""
        uri_actual = url
        for _ in range(max_redirects):
            res = self.session.get(uri_actual, allow_redirects=False,
                                   stream=True, timeout=TIMEOUT)

            if res.status_code in (301, 302, 303):
                uri_actual = res.headers.get('Location')
                res.close()
                if not uri_actual or "login/index.php" in uri_actual:
                    return None
                continue

            if res.status_code == 200:
                cd = res.headers.get('Content-Disposition')
                nombre_real = None
                if cd and "filename=" in cd:
                    m = re.findall('filename="?(.+?)"?$', cd)
                    if m:
                        nombre_real = m[0]
                        try:
                            nombre_real = nombre_real.encode('latin1').decode('utf-8')
                        except Exception:
                            pass
                res.close()
                return nombre_real

            res.close()
            return None
        return None

    # ------------------------------------------------------------------ #
    # Descarga de un fichero concreto
    # ------------------------------------------------------------------ #
    def download_file(self, url, dest_dir, filename_hint=None,
                       allowed_ext=('.pdf',), max_redirects=10):
        """Descarga un único recurso Moodle a dest_dir.
        Devuelve (ok: bool, mensaje_o_ruta: str)."""
        os.makedirs(dest_dir, exist_ok=True)
        uri_actual = url

        for _ in range(max_redirects):
            res = self.session.get(uri_actual, allow_redirects=False,
                                   stream=True, timeout=TIMEOUT)

            if res.status_code in (301, 302, 303):
                uri_actual = res.headers.get('Location')
                res.close()
                if not uri_actual or "login/index.php" in uri_actual:
                    return False, "Sesión expirada. Vuelve a iniciar sesión."
                continue

            if res.status_code == 200:
                cd = res.headers.get('Content-Disposition')
                nombre_real = filename_hint
                if cd and "filename=" in cd:
                    m = re.findall('filename="?(.+?)"?$', cd)
                    if m:
                        nombre_real = m[0]
                        try:
                            nombre_real = nombre_real.encode('latin1').decode('utf-8')
                        except Exception:
                            pass

                if not nombre_real:
                    res.close()
                    return False, "No se pudo determinar el nombre del fichero."

                if allowed_ext and not nombre_real.lower().endswith(tuple(allowed_ext)):
                    res.close()
                    return False, f"Extensión no permitida: {nombre_real}"

                nombre_real = sanitize_filename(nombre_real)
                if allowed_ext and not nombre_real.lower().endswith(tuple(allowed_ext)):
                    res.close()
                    return False, f"Nombre de fichero no válido: {nombre_real}"

                path = os.path.join(dest_dir, nombre_real)
                # Defensa extra: la ruta final debe quedar dentro de dest_dir
                if os.path.commonpath([os.path.abspath(dest_dir),
                                       os.path.abspath(path)]) != os.path.abspath(dest_dir):
                    res.close()
                    return False, "Ruta de destino no permitida."
                with open(path, 'wb') as f:
                    for chunk in res.iter_content(chunk_size=8192):
                        if chunk:
                            f.write(chunk)
                res.close()
                return True, path

            res.close()
            return False, f"Error HTTP {res.status_code}"

        return False, "Demasiadas redirecciones."