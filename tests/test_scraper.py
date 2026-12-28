# -*- coding: utf-8 -*-
"""Tests del modelo (egela_scraper.py). No usan red ni interfaz gráfica."""

import os
import sys
import threading

import bs4
import pytest
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from egela_scraper import EgelaScraper, OperationCancelled, sanitize_filename  # noqa: E402


# ---------------------------------------------------------------------- #
# Utilidades de test
# ---------------------------------------------------------------------- #
class FakeResponse:
    def __init__(self, status=200, headers=None, text="", body=b"%PDF-fake"):
        self.status_code = status
        self.headers = headers or {}
        self.text = text
        self._body = body

    def close(self):
        pass

    def iter_content(self, chunk_size=8192):
        yield self._body


def item(mod, nombre, tipo, href=None):
    """Enlace de actividad de Moodle; 'tipo' es el texto oculto traducido."""
    href = href or f"https://egela.ehu.eus/mod/{mod}/view.php?id=1"
    return (f'<a class="aalink stretched-link" href="{href}">'
            f'<span class="instancename">{nombre} '
            f'<span class="accesshide "> {tipo}</span></span></a>')


def pdf_response(nombre):
    return FakeResponse(200, {'Content-Disposition': f'attachment; filename="{nombre}"'})


@pytest.fixture
def scraper():
    return EgelaScraper()


def parse(html):
    return bs4.BeautifulSoup(html, 'html.parser')


# ---------------------------------------------------------------------- #
# sanitize_filename
# ---------------------------------------------------------------------- #
@pytest.mark.parametrize("entrada, esperado", [
    ("ok.pdf", "ok.pdf"),
    ("../../evil.pdf", ".._.._evil.pdf"),
    ("a:b?.pdf", "a_b_.pdf"),
    ("Tema 1: Intro", "Tema 1_ Intro"),
    ("CON.pdf", "_CON.pdf"),
    ("..", "sin_nombre"),
    ("", "sin_nombre"),
    (None, "sin_nombre"),
    ("nombre con espacios final. ", "nombre con espacios final"),
])
def test_sanitize_filename(entrada, esperado):
    assert sanitize_filename(entrada) == esperado


def test_sanitize_filename_sin_separadores_de_ruta():
    resultado = sanitize_filename("a/b\\c.pdf")
    assert "/" not in resultado and "\\" not in resultado


def test_sanitize_filename_limita_longitud():
    assert len(sanitize_filename("x" * 500 + ".pdf")) <= 200


# ---------------------------------------------------------------------- #
# _filename_from_headers
# ---------------------------------------------------------------------- #
def test_filename_con_comillas():
    res = FakeResponse(headers={'Content-Disposition': 'attachment; filename="tema1.pdf"'})
    assert EgelaScraper._filename_from_headers(res) == "tema1.pdf"


def test_filename_sin_comillas():
    res = FakeResponse(headers={'Content-Disposition': 'attachment; filename=tema1.pdf'})
    assert EgelaScraper._filename_from_headers(res) == "tema1.pdf"


def test_filename_con_acentos_latin1_mal_decodificado():
    # Moodle envía UTF-8 que requests interpreta como latin-1
    cabecera = 'attachment; filename="Introducción.pdf"'.encode('utf-8').decode('latin1')
    res = FakeResponse(headers={'Content-Disposition': cabecera})
    assert EgelaScraper._filename_from_headers(res) == "Introducción.pdf"


def test_filename_sin_cabecera():
    assert EgelaScraper._filename_from_headers(FakeResponse()) is None


# ---------------------------------------------------------------------- #
# _nombre_recurso
# ---------------------------------------------------------------------- #
@pytest.mark.parametrize("tipo", ["Archivo", "File", "Fitxategia"])
def test_nombre_recurso_quita_texto_oculto(tipo):
    enlace = parse(item('resource', 'Tema 1: Intro', tipo)).a
    assert EgelaScraper._nombre_recurso(enlace) == "Tema 1: Intro"


# ---------------------------------------------------------------------- #
# _recorrer_recursos (independiente del idioma)
# ---------------------------------------------------------------------- #
@pytest.mark.parametrize("tipo_f, tipo_c", [
    ("Archivo", "Carpeta"),
    ("File", "Folder"),
    ("Fitxategia", "Karpeta"),
])
def test_recorrer_detecta_archivos_y_carpetas_en_cualquier_idioma(scraper, tipo_f, tipo_c):
    scraper._resolve_filename = lambda url: "apuntes.pdf"
    scraper._get = lambda url: FakeResponse(
        text=item('resource', 'Interno', tipo_f, "https://egela.ehu.eus/mod/resource/view.php?id=9"))

    html = (item('resource', 'Tema 1', tipo_f)
            + item('folder', 'Practicas', tipo_c)
            + item('url', 'Enlace web', 'URL'))
    nodo = {'children': []}
    scraper._recorrer_recursos(parse(html), nodo, ('.pdf',), None)

    tipos = [(c['type'], c['name']) for c in nodo['children']]
    assert tipos[0] == ('file', 'apuntes.pdf')
    assert tipos[1][0] == 'folder' and tipos[1][1] == 'Practicas'
    assert len(tipos) == 2  # el módulo /mod/url/ se ignora


def test_recorrer_filtra_por_extension(scraper):
    nombres = {"https://egela.ehu.eus/mod/resource/view.php?id=1": "a.pdf",
               "https://egela.ehu.eus/mod/resource/view.php?id=2": "b.docx"}
    scraper._resolve_filename = lambda url: nombres[url]
    html = (item('resource', 'A', 'File', "https://egela.ehu.eus/mod/resource/view.php?id=1")
            + item('resource', 'B', 'File', "https://egela.ehu.eus/mod/resource/view.php?id=2"))
    nodo = {'children': []}
    scraper._recorrer_recursos(parse(html), nodo, ('.pdf',), None)
    assert [c['name'] for c in nodo['children']] == ['a.pdf']


def test_recorrer_mantiene_el_orden_original(scraper):
    scraper._resolve_filename = lambda url: f"doc{url[-1]}.pdf"
    html = ''.join(item('resource', f'N{i}', 'File',
                        f"https://egela.ehu.eus/mod/resource/view.php?id={i}")
                   for i in range(8))
    nodo = {'children': []}
    scraper._recorrer_recursos(parse(html), nodo, ('.pdf',), None)
    assert [c['name'] for c in nodo['children']] == [f"doc{i}.pdf" for i in range(8)]


def test_recorrer_omite_carpetas_vacias(scraper):
    scraper._resolve_filename = lambda url: "x.docx"  # no pasa el filtro
    scraper._get = lambda url: FakeResponse(text=item('resource', 'Z', 'File'))
    nodo = {'children': []}
    scraper._recorrer_recursos(parse(item('folder', 'Vacia', 'Folder')), nodo, ('.pdf',), None)
    assert nodo['children'] == []


def test_fallo_de_red_en_un_archivo_no_aborta_el_resto(scraper):
    def resolver(url):
        if url.endswith("id=2"):
            raise requests.ConnectTimeout("timeout")
        return f"doc{url[-1]}.pdf"

    scraper._resolve_filename = resolver
    mensajes = []
    html = ''.join(item('resource', f'N{i}', 'File',
                        f"https://egela.ehu.eus/mod/resource/view.php?id={i}")
                   for i in (1, 2, 3))
    nodo = {'children': []}
    scraper._recorrer_recursos(parse(html), nodo, ('.pdf',), mensajes.append)
    assert [c['name'] for c in nodo['children']] == ['doc1.pdf', 'doc3.pdf']
    assert any("No se pudo comprobar" in m for m in mensajes)


# ---------------------------------------------------------------------- #
# _open_resource
# ---------------------------------------------------------------------- #
def test_open_resource_sigue_redirecciones_relativas(scraper):
    visitadas = []

    def fake_get(url, **kw):
        visitadas.append(url)
        if url.endswith("/view"):
            return FakeResponse(302, {'Location': '/pluginfile.php/1/doc.pdf'})
        return pdf_response("doc.pdf")

    scraper.session.get = fake_get
    res, error = scraper._open_resource("https://egela.ehu.eus/mod/resource/view")
    assert error is None and res is not None
    assert visitadas[-1] == "https://egela.ehu.eus/pluginfile.php/1/doc.pdf"


def test_open_resource_detecta_sesion_caducada(scraper):
    scraper.session.get = lambda url, **kw: FakeResponse(
        302, {'Location': 'https://egela.ehu.eus/login/index.php'})
    res, error = scraper._open_resource("https://egela.ehu.eus/x")
    assert res is None and error == scraper.SESION_EXPIRADA


def test_open_resource_error_http(scraper):
    scraper.session.get = lambda url, **kw: FakeResponse(404)
    res, error = scraper._open_resource("https://egela.ehu.eus/x")
    assert res is None and "404" in error


def test_open_resource_bucle_de_redirecciones(scraper):
    scraper.session.get = lambda url, **kw: FakeResponse(302, {'Location': '/otra'})
    res, error = scraper._open_resource("https://egela.ehu.eus/x")
    assert res is None and "redirecciones" in error.lower()


# ---------------------------------------------------------------------- #
# download_file
# ---------------------------------------------------------------------- #
def test_download_guarda_el_fichero(scraper, tmp_path):
    scraper.session.get = lambda url, **kw: pdf_response("apuntes.pdf")
    ok, ruta = scraper.download_file("https://egela.ehu.eus/x", str(tmp_path / "Tema" / "Sub"))
    assert ok
    assert os.path.basename(ruta) == "apuntes.pdf"
    assert open(ruta, 'rb').read() == b"%PDF-fake"


def test_download_usa_el_hint_si_no_hay_cabecera(scraper, tmp_path):
    scraper.session.get = lambda url, **kw: FakeResponse(200)
    ok, ruta = scraper.download_file("https://egela.ehu.eus/x", str(tmp_path),
                                     filename_hint="pista.pdf")
    assert ok and os.path.basename(ruta) == "pista.pdf"


def test_download_no_escapa_de_la_carpeta_destino(scraper, tmp_path):
    scraper.session.get = lambda url, **kw: pdf_response("../../evil.pdf")
    destino = tmp_path / "destino"
    ok, ruta = scraper.download_file("https://egela.ehu.eus/x", str(destino))
    assert ok
    assert os.path.commonpath([str(destino), ruta]) == str(destino)
    assert not (tmp_path / "evil.pdf").exists()


def test_download_rechaza_extension_no_permitida(scraper, tmp_path):
    scraper.session.get = lambda url, **kw: pdf_response("virus.exe")
    ok, mensaje = scraper.download_file("https://egela.ehu.eus/x", str(tmp_path))
    assert not ok and "Extensión" in mensaje
    assert list(tmp_path.iterdir()) == []


def test_download_no_deja_pdf_corrupto_si_se_interrumpe(scraper, tmp_path):
    class Cortada(FakeResponse):
        def iter_content(self, chunk_size=8192):
            yield b"%PDF-parcial"
            raise requests.ConnectionError("corte")

    scraper.session.get = lambda url, **kw: Cortada(
        200, {'Content-Disposition': 'attachment; filename="a.pdf"'})
    with pytest.raises(requests.ConnectionError):
        scraper.download_file("https://egela.ehu.eus/x", str(tmp_path))
    assert list(tmp_path.iterdir()) == []  # ni a.pdf ni a.pdf.part


def test_download_cancelado_a_mitad_borra_el_parcial(scraper, tmp_path):
    cancel = threading.Event()

    class Lenta(FakeResponse):
        def iter_content(self, chunk_size=8192):
            yield b"%PDF-uno"
            cancel.set()  # el usuario cancela tras el primer bloque
            yield b"%PDF-dos"

    scraper.session.get = lambda url, **kw: Lenta(
        200, {'Content-Disposition': 'attachment; filename="a.pdf"'})
    ok, msg = scraper.download_file("https://egela.ehu.eus/x", str(tmp_path), cancel=cancel)
    assert not ok and msg == "Cancelado."
    assert list(tmp_path.iterdir()) == []


def test_download_ya_cancelado_no_hace_peticiones(scraper, tmp_path):
    cancel = threading.Event()
    cancel.set()

    def no_deberia_llamarse(url, **kw):
        raise AssertionError("no debe haber peticiones")

    scraper.session.get = no_deberia_llamarse
    ok, msg = scraper.download_file("https://egela.ehu.eus/x", str(tmp_path), cancel=cancel)
    assert not ok and msg == "Cancelado."


def test_recorrer_cancelado_lanza_operation_cancelled(scraper):
    cancel = threading.Event()
    cancel.set()
    scraper._resolve_filename = lambda url: "a.pdf"
    with pytest.raises(OperationCancelled):
        scraper._recorrer_recursos(parse(item('resource', 'A', 'File')),
                                   {'children': []}, ('.pdf',), None, cancel)


def test_cancelar_a_mitad_no_resuelve_los_archivos_pendientes(scraper):
    cancel = threading.Event()
    resueltos = []

    def resolver(url):
        resueltos.append(url)
        cancel.set()  # se cancela al resolver el primero
        return "a.pdf"

    scraper.MAX_WORKERS = 1
    scraper._resolve_filename = resolver
    html = ''.join(item('resource', f'N{i}', 'File',
                        f"https://egela.ehu.eus/mod/resource/view.php?id={i}")
                   for i in range(10))
    with pytest.raises(OperationCancelled):
        scraper._recorrer_recursos(parse(html), {'children': []}, ('.pdf',), None, cancel)
    assert len(resueltos) < 10


def test_download_sesion_caducada(scraper, tmp_path):
    scraper.session.get = lambda url, **kw: FakeResponse(
        302, {'Location': 'https://egela.ehu.eus/login/index.php'})
    ok, mensaje = scraper.download_file("https://egela.ehu.eus/x", str(tmp_path))
    assert not ok and mensaje == scraper.SESION_EXPIRADA
