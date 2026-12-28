# eGela · Descargador de PDFs (con interfaz gráfica)

Aplicación de escritorio para descargar los PDFs de tus asignaturas de eGela
(Moodle de la UPV/EHU), conservando la estructura de temas y carpetas.

## Instalación

```bash
pip install -r requirements.txt
```

`tkinter` no necesita instalarse aparte: viene incluido con Python en Windows
(y en la mayoría de instalaciones de Linux/Mac; si faltara en Linux,
`sudo apt install python3-tk`).

## Ejecución

```bash
python egela_gui.py
```

## Flujo de uso

1. **Login**: introduce tu usuario y contraseña de eGela. La contraseña solo
   se usa para iniciar sesión; no se guarda en disco.
2. **Asignatura**: elige de la lista la asignatura en la que quieres buscar
   PDFs (se detectan automáticamente las asignaturas en las que estás
   matriculado/a). Mientras se analiza puedes pulsar **Cancelar**.
3. **Árbol de carpetas y PDFs**: se muestra un árbol con todos los temas,
   carpetas y archivos PDF de la asignatura. Marca los checkboxes de lo que
   quieras descargar (marcar una carpeta marca todo su contenido). Elige la
   carpeta de destino y pulsa "Descargar seleccionados". Puedes cancelar la
   descarga en cualquier momento.

La estructura de carpetas se recrea en el destino tal cual aparece en eGela
(Tema/Carpeta/Subcarpeta/archivo.pdf).

## Características

- **Independiente del idioma de eGela**: el tipo de recurso (archivo o
  carpeta) se deduce de la URL del módulo de Moodle (`/mod/resource/`,
  `/mod/folder/`), no del texto traducido. Funciona en castellano, euskera
  e inglés.
- **Carga rápida**: los nombres reales de los archivos se comprueban en
  paralelo (`EgelaScraper.MAX_WORKERS`, 4 por defecto) sin descargar su
  contenido. El log muestra cuánto ha tardado en cargarse el árbol.
- **Descargas en paralelo** (`TreeFrame.MAX_DOWNLOAD_WORKERS`, 3 por defecto)
  con barra de progreso.
- **No repite trabajo**: si un archivo ya existe en el destino se omite sin
  hacer ninguna petición, así que puedes volver a pulsar "Descargar" sin
  bajar de nuevo lo ya descargado. Los archivos se escriben primero como
  `.part` y se renombran al terminar, por lo que una descarga interrumpida
  nunca deja un PDF corrupto.
- **Conexión robusta**: una sola `requests.Session` (reutiliza la conexión
  HTTPS y gestiona las cookies), con timeouts y reintentos con espera
  creciente. Un fallo de red en un archivo se avisa en el log y no aborta el
  resto.
- **Seguridad en las rutas**: los nombres de archivo y de carpeta que
  vienen del servidor se sanean (`sanitize_filename`) y se comprueba que
  cada fichero se guarde dentro de la carpeta de destino.

> [!NOTE]
> "Ya existe" se decide solo por el nombre del archivo. Si un PDF cambia en
> eGela pero conserva el nombre, bórralo del destino para volver a
> descargarlo.

> Si eGela responde lento o da errores de conexión, baja `MAX_WORKERS` y
> `MAX_DOWNLOAD_WORKERS`. Más peticiones simultáneas no siempre es más
> rápido y puede hacer que el servidor te limite.

## Estructura del proyecto (patrón MVC ligero)

- `egela_scraper.py` — **Modelo**. Toda la lógica de red/scraping (login,
  listar asignaturas y temas, construir el árbol de carpetas/PDFs,
  descargar ficheros, cancelación mediante `threading.Event`). No depende de
  ninguna librería de interfaz gráfica, así que también se puede reutilizar
  desde un script de terminal o desde tests.
- `egela_gui.py` — **Vista + Controlador**. Interfaz Tkinter organizada en
  tres pantallas (Login → Asignaturas → Árbol/Descarga), cada una en su
  propia clase `Frame`. Las operaciones de red se lanzan en hilos
  (`threading.Thread`) para no congelar la ventana, y se comunican con la
  interfaz mediante una `queue.Queue` sondeada con `after()`. Los hilos
  nunca tocan los widgets directamente.
- `eGela_PDF_downloader.py` — script de terminal original, anterior a la
  interfaz gráfica.
- `tests/test_scraper.py` — tests unitarios del modelo.

## Tests

Los tests no usan red ni interfaz gráfica (simulan las respuestas de eGela):

```bash
pip install -r requirements-dev.txt
python -m pytest
```

Cubren el saneado de nombres, la lectura de `Content-Disposition`, la
detección de recursos en varios idiomas, las redirecciones y la sesión
caducada, las descargas (incluida la cancelación y las interrupciones) y el
aislamiento de errores de red. No cubren el login ni la interfaz.

## Notas / limitaciones respecto al script original

- Ya no depende de `msvcrt` (era específico de Windows) ni de argumentos
  de terminal: todo se introduce en la interfaz.
- Ya no está hardcodeada la asignatura "Sistemas Web": se detectan todas
  las asignaturas y se elige la deseada en pantalla.
- El filtro de extensión (por defecto solo `.pdf`) se resuelve *antes* de
  mostrar el árbol, siguiendo las redirecciones de Moodle pero sin
  descargar el contenido — así el árbol solo enseña archivos que realmente
  son PDF.
- Se ha retirado, por simplicidad, la exportación de tareas a CSV que
  tenía el script original (era una funcionalidad aparte, no relacionada
  con los PDFs). Si la quieres recuperar, se puede añadir fácilmente como
  una pestaña adicional reutilizando `EgelaScraper`.
- El scraping depende de la estructura HTML del tema por defecto de
  Moodle (por ejemplo, la clase `aalink stretched-link`). Si eGela cambia
  de tema, puede que haya que ajustar los selectores en `egela_scraper.py`.
