# eGela · Descargador de PDFs (con interfaz gráfica)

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

1. **Login**: introduce tu usuario y contraseña de eGela.
2. **Asignatura**: elige de la lista la asignatura en la que quieres buscar
   PDFs (se detectan automáticamente todas las asignaturas en las que
   estás matriculado/a, leyendo tu página de perfil).
3. **Árbol de carpetas y PDFs**: se muestra un árbol con todos los temas,
   carpetas y archivos PDF de la asignatura. Marca los checkboxes de lo
   que quieras descargar (marcar una carpeta marca automáticamente todo
   su contenido). Elige la carpeta de destino y pulsa
   "Descargar seleccionados".

La estructura de carpetas se recrea en el destino tal cual aparece en
eGela (Tema/Carpeta/Subcarpeta/archivo.pdf).

## Estructura del proyecto (patrón MVC)

- `egela_scraper.py` — **Modelo**. Toda la lógica de red/scraping
  (login, listar asignaturas, listar temas, construir el árbol de
  carpetas/PDFs, descargar ficheros). No depende de ninguna librería de
  interfaz gráfica, así que también se puede reutilizar desde un script
  de terminal o desde tests.
- `egela_gui.py` — **Vista + Controlador**. Interfaz Tkinter organizada
  en tres pantallas (Login → Asignaturas → Árbol/Descarga), cada una en
  su propia clase `Frame`. Las operaciones de red se lanzan en hilos
  (`threading.Thread`) para no congelar la ventana, y se comunican con
  la interfaz mediante una `queue.Queue` sondeada con `after()`.

## Notas / limitaciones respecto al script original

- Ya no depende de `msvcrt` (era específico de Windows) ni de argumentos
  de terminal: todo se introduce en la interfaz.
- Ya no está hardcodeada la asignatura "Sistemas Web": se detectan todas
  las asignaturas del perfil y se elige la deseada en pantalla.
- El filtro de extensión (por defecto solo `.pdf`) se resuelve *antes* de
  mostrar el árbol, siguiendo las redirecciones de Moodle pero sin
  descargar el contenido — así el árbol solo enseña archivos que
  realmente son PDF.
- Se ha retirado, por simplicidad, la exportación de tareas a CSV que
  tenía el script original (era una funcionalidad aparte, no relacionada
  con los PDFs). Si la quieres recuperar, se puede añadir fácilmente
  como una pestaña adicional reutilizando `EgelaScraper`.
