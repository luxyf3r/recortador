# Recortador de video

Editor de video liviano para Linux: **corta** un video al fotograma exacto, **recorta** el área,
**comprime** (por calidad o a un tamaño objetivo en MB) y **convierte** a MP4, WebM, MKV, GIF o MP3.

Hecho con GTK 3 + GStreamer (vista previa) y ffmpeg (exportación).

## Funciones

- Línea de tiempo con miniaturas, marcas de inicio/fin y avance fotograma a fotograma.
- **Quitar fragmentos del medio**: marca un tramo, pulsa "Quitar fragmento" (`Supr`) y el resto se
  une al exportar. Se pueden quitar varios; quedan en rojo en la línea de tiempo y la vista previa
  los salta.
- Vista previa fluida incluso en videos pesados: crea una copia ligera en segundo plano
  (en `~/.cache/recortador/proxies`, se limpia sola a los 7 días).
- Recorte de área con proporciones fijas (16:9, 9:16, 1:1, 4:3, 4:5, 21:9) o libre.
- Formatos: MP4 (H.264), WebM (VP9), MKV, GIF animado, MP3 o "Original" (sin recodificar
  cuando el corte cae en un fotograma clave).
- Compresión por calidad (Alta / Media / Baja) o por **tamaño objetivo** en MB (dos pasadas),
  útil para Discord, WhatsApp, etc.
- Cambio de resolución y fotogramas por segundo, opción para quitar el audio.
- Abrir arrastrando el archivo a la ventana.

## Instalación (Ubuntu, Debian, Linux Mint y derivadas)

1. Descarga el `.deb` desde la página de
   [Releases](https://github.com/luxyf3r/recortador/releases/latest).
2. Instálalo (apt instala también las dependencias, incluido ffmpeg):

   ```bash
   sudo apt install ./recortador_1.1.0_all.deb
   ```

3. Ábrelo desde el menú de aplicaciones ("Recortador de video") o con `recortador video.mp4`.

Para desinstalar: `sudo apt remove recortador`.

### Construir el .deb desde el código

```bash
git clone https://github.com/luxyf3r/recortador.git
cd recortador
bash packaging/build_deb.sh        # genera dist/recortador_<versión>_all.deb
sudo apt install ./dist/recortador_*_all.deb
```

### Ejecutar sin instalar (cualquier distro)

Instala las dependencias (nombres de Debian/Ubuntu; en otras distros busca los equivalentes):

```bash
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-gstreamer-1.0 \
  gir1.2-gst-plugins-base-1.0 gstreamer1.0-gtk3 gstreamer1.0-plugins-good \
  gstreamer1.0-libav ffmpeg
```

y luego:

```bash
python3 main.py [video]
```

## Atajos de teclado

| Tecla | Acción |
|---|---|
| `Espacio` | Reproducir / pausar |
| `←` / `→` | Retroceder / avanzar un fotograma |
| `Shift` + `←` / `→` | Retroceder / avanzar un segundo |
| `I` / `O` | Marcar inicio / fin del corte |
| `Supr` | Quitar el fragmento marcado y conservar el resto |
| `Ctrl+Z` | Recuperar el último fragmento quitado |
| `Inicio` / `Fin` | Ir al inicio / fin del corte |
| `C` | Activar / desactivar el recorte de área |
| `Ctrl+O` | Abrir video |
| `Ctrl+E` / `Ctrl+S` | Exportar |
