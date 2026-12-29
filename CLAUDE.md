# Recortador de video — guía del proyecto

App de escritorio para Linux (Python 3 + GTK 3 + GStreamer + ffmpeg) que corta, recorta, comprime
y convierte videos. La interfaz y los mensajes están en **español**; el código y los comentarios en inglés.
Repo público: https://github.com/luxyf3r/recortador

## Estructura

- `main.py` — Ventana y app (`Window`, `App`). Reproductor GStreamer (`playbin` + `gtksink`),
  barra lateral de exportación, atajos (`_on_key`), carga de archivos, diálogo de exportación.
  `VERSION` está aquí y el script de empaquetado la lee de aquí.
- `media.py` — Todo lo de ffprobe/ffmpeg: `probe()` → `VideoInfo`, miniaturas, keyframes,
  proxies, `ExportSettings`, `build_commands()` (arma los comandos ffmpeg) y `FfmpegJob`
  (ejecuta ffmpeg en un hilo y reporta el progreso leyendo `-progress pipe:1`).
- `timeline.py` — Widget `Timeline` (DrawingArea con Cairo): miniaturas, cabezal y asas de inicio/fin
  y tramos quitados.
- `crop.py` — Widget `CropOverlay`: rectángulo de recorte sobre el video, con proporción opcional.
- `packaging/build_deb.sh` — Genera `dist/recortador_<VERSION>_all.deb` (instala en
  `/usr/share/recortador`, lanzador `/usr/bin/recortador`, `.desktop` e icono SVG).

## Decisiones clave (no romperlas)

- **Proxy para la vista previa**: al abrir un video se genera en segundo plano una copia de 540p
  con un keyframe cada 4 fotogramas (`proxy_command`), en `~/.cache/recortador/proxies`. El nombre
  es un hash de ruta + tamaño + mtime; se borran a los 7 días. La **exportación siempre usa el
  archivo original**, nunca el proxy.
- **Seeks sin cola** (`Window._seek`): mientras hay un seek en curso solo se guarda el último
  destino, así arrastrar por la línea de tiempo no se queda atrás. `SEEK_GUARD_MS` es un respaldo
  por si GStreamer no emite `async-done`.
- **Precisión al fotograma**: los tiempos se ajustan al fotograma (`snap`) y el `-ss` de ffmpeg
  se desplaza una fracción de fotograma para no caer en el anterior.
- **Formato "Original"**: copia sin recodificar solo si el inicio cae en un keyframe y no hay recorte;
  si no, recodifica casi sin pérdida (MKV/WebM) y avisa con `ExportSettings.note`.
- **Quitar fragmentos**: `Timeline.cuts` guarda los tramos quitados y `Timeline.segments()` devuelve
  lo que queda; todo lo demás (duración, reproducción, exportación) parte de `segments()`. Con más de
  un segmento, `_join_segments` abre una entrada con `-ss` por segmento y las une con el filtro
  `concat`; en ese caso el formato "Original" siempre recodifica.
- **Tamaño objetivo (MB)**: codificación en dos pasadas con el bitrate calculado (margen del 3 %).
  Las dos pasadas usan el mismo muxer: con `-f null` en la primera, x264 puede colgarse.
- Las dimensiones se fuerzan a pares (yuv420p lo exige).

## Desarrollo

- Ejecutar: `python3 main.py [video]`. No hay tests ni dependencias de pip.
- Generar el paquete: `bash packaging/build_deb.sh`. Si se agrega un archivo `.py`, sumarlo a la
  línea `install -m644 ...` del script.
- `build/`, `dist/` y `__pycache__/` están en `.gitignore`: el `.deb` **no se versiona**.

## Publicar una versión nueva

1. Subir `VERSION` en `main.py`.
2. `bash packaging/build_deb.sh`
3. Commit, tag `vX.Y.Z` y push.
4. `gh release create vX.Y.Z dist/recortador_X.Y.Z_all.deb --title "Recortador X.Y.Z" --notes "..."`
5. Actualizar el nombre del archivo en el README si cambia.
