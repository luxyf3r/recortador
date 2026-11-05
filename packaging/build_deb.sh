#!/usr/bin/env bash
# Builds dist/recortador_<version>_all.deb (Debian/Ubuntu/Mint). Usage: bash packaging/build_deb.sh
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION=$(python3 -c "import re;print(re.search(r'^VERSION = \"(.+)\"', open('main.py').read(), re.M).group(1))")
PKG=build/recortador_${VERSION}_all
rm -rf build && mkdir -p "$PKG/DEBIAN" "$PKG/usr/share/recortador" "$PKG/usr/bin" \
  "$PKG/usr/share/applications" "$PKG/usr/share/icons/hicolor/scalable/apps" dist

install -m644 main.py media.py timeline.py crop.py "$PKG/usr/share/recortador/"
install -m644 packaging/recortador.svg "$PKG/usr/share/icons/hicolor/scalable/apps/recortador.svg"
cat > "$PKG/usr/bin/recortador" <<'SH'
#!/bin/sh
exec python3 /usr/share/recortador/main.py "$@"
SH
chmod 755 "$PKG/usr/bin/recortador"

cat > "$PKG/usr/share/applications/recortador.desktop" <<'DT'
[Desktop Entry]
Type=Application
Name=Recortador de video
GenericName=Editor de video
Comment=Cortar, recortar y comprimir videos
Exec=recortador %f
Icon=recortador
Terminal=false
Categories=AudioVideo;Video;AudioVideoEditing;
Keywords=video;cortar;trim;recortar;comprimir;gif;
MimeType=video/mp4;video/x-matroska;video/webm;video/quicktime;video/x-msvideo;video/x-flv;video/mpeg;video/3gpp;video/ogg;video/x-ms-wmv;
StartupWMClass=recortador
DT

cat > "$PKG/DEBIAN/control" <<CTRL
Package: recortador
Version: ${VERSION}
Section: video
Priority: optional
Architecture: all
Depends: python3 (>= 3.8), python3-gi, python3-gi-cairo, python3-cairo, gir1.2-gtk-3.0, gir1.2-gstreamer-1.0, gir1.2-gst-plugins-base-1.0, gir1.2-gdkpixbuf-2.0, gstreamer1.0-gtk3, gstreamer1.0-plugins-base, gstreamer1.0-plugins-good, gstreamer1.0-libav, ffmpeg
Maintainer: Plazma <noreply@plazmatoys.com>
Installed-Size: $(du -sk "$PKG/usr" | cut -f1)
Description: Recortador de video liviano
 Corta la duración de un video al fotograma exacto, recorta el área,
 comprime (calidad o tamaño objetivo en MB) y convierte a MP4, WebM,
 MKV, GIF o MP3. Vista previa fluida con línea de tiempo y miniaturas.
CTRL

cat > "$PKG/DEBIAN/postinst" <<'PI'
#!/bin/sh
set -e
command -v update-desktop-database >/dev/null && update-desktop-database -q /usr/share/applications || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
PI
cp "$PKG/DEBIAN/postinst" "$PKG/DEBIAN/postrm"
chmod 755 "$PKG/DEBIAN/postinst" "$PKG/DEBIAN/postrm"

dpkg-deb --root-owner-group --build "$PKG" "dist/recortador_${VERSION}_all.deb" >/dev/null
rm -rf build
echo "dist/recortador_${VERSION}_all.deb"
