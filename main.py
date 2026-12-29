#!/usr/bin/env python3
"""Recortador: light video trimmer / cropper / compressor (GTK3 + GStreamer + ffmpeg)."""
import os
import subprocess
import sys
import threading

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gst", "1.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gtk, Gdk, Gst, GLib, GdkPixbuf, Gio, Pango

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import media
from crop import CropOverlay
from timeline import Timeline

VERSION = "1.1.0"
APP_NAME = "Recortador"
N_THUMBS = 16
THUMB_H = 72
SEEK_GUARD_MS = 400
ASPECTS = [("Libre", None), ("16:9", 16 / 9), ("9:16 (vertical)", 9 / 16), ("1:1", 1.0),
           ("4:3", 4 / 3), ("4:5", 4 / 5), ("21:9", 21 / 9)]
VIDEO_EXT = (".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".flv", ".wmv", ".mpg",
             ".mpeg", ".ts", ".3gp", ".ogv", ".gif")

CSS = b"""
.video-bg { background: #000; }
.sidebar { background: #1d1d20; border-left: 1px solid #2c2c30; }
.section { font-weight: bold; color: #f5c42e; margin-top: 10px; }
.time { font-family: monospace; font-size: 13px; }
.big-time { font-family: monospace; font-size: 15px; font-weight: bold; }
.hint { color: #8c8c94; font-size: 12px; }
.drop { color: #9a9aa2; font-size: 17px; }
.export-btn { font-weight: bold; min-height: 40px; }
"""


def fmt_time(t):
    t = max(0.0, t)
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h}:{m:02d}:{s:02d}.{ms:03d}" if h else f"{m}:{s:02d}.{ms:03d}"


def parse_time(text):
    text = text.strip().replace(",", ".")
    if not text:
        raise ValueError
    total = 0.0
    for part in text.split(":"):
        total = total * 60 + float(part)
    return total


def fmt_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024


def combo(items):
    c = Gtk.ComboBoxText()
    for key, label in items:
        c.append(key, label)
    c.set_active(0)
    return c


class Window(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=APP_NAME)
        self.set_default_size(1280, 800)
        self.info = None
        self.playing = False
        self.pos = 0.0
        self._seek_busy = False
        self._seek_pending = None
        self._seek_guard = None
        self._loading = False
        self._resume_play = False
        self._thumb_gen = 0
        self.job = None
        self.proxy_job = None
        media.clean_proxies()

        self._build_player()
        self._build_ui()
        self.connect("key-press-event", self._on_key)
        self.connect("destroy", self._on_destroy)
        self.drag_dest_set(Gtk.DestDefaults.ALL, [], Gdk.DragAction.COPY)
        self.drag_dest_add_uri_targets()
        self.connect("drag-data-received", self._on_drop)
        GLib.timeout_add(30, self._tick)

    def _on_destroy(self, *_):
        self.player.set_state(Gst.State.NULL)
        for job in (self.proxy_job, self.job):
            if job:
                job.cancel()

    # ================================================================ player
    def _build_player(self):
        self.player = Gst.ElementFactory.make("playbin", "player")
        self.sink = Gst.ElementFactory.make("gtksink", "sink")
        self.player.set_property("video-sink", self.sink)
        flip = Gst.ElementFactory.make("videoflip", "flip")
        if flip:
            Gst.util_set_object_arg(flip, "video-direction", "auto")
            self.player.set_property("video-filter", flip)
        bus = self.player.get_bus()
        bus.add_signal_watch()
        bus.connect("message::eos", self._on_eos)
        bus.connect("message::error", self._on_gst_error)
        bus.connect("message::async-done", self._on_async_done)

    def snap(self, t):
        """Time of the frame shown at t (marks and seeks always land on a frame)."""
        if not self.info:
            return t
        fps = self.info.fps
        return min(max(0.0, self.info.duration), max(0.0, round(t * fps) / fps))

    def _seek(self, t):
        """Seek to the frame at t. Never queues: while one seek decodes, only the newest
        target is remembered, so scrubbing can't fall behind the mouse."""
        if not self.info:
            return
        t = self.snap(t)
        self.pos = t
        self._update_pos_ui()
        if self._seek_busy or self._loading:
            self._seek_pending = t
            return
        self._seek_busy = True
        self._seek_pending = None
        # A hair past the frame's pts so float rounding can't show the previous frame.
        ns = int((t + 0.2 / self.info.fps) * Gst.SECOND)
        self.player.seek_simple(Gst.Format.TIME, Gst.SeekFlags.FLUSH | Gst.SeekFlags.ACCURATE, ns)
        if self._seek_guard:
            GLib.source_remove(self._seek_guard)
        self._seek_guard = GLib.timeout_add(SEEK_GUARD_MS, self._on_seek_guard)

    def _on_seek_guard(self):
        self._seek_guard = None
        self._seek_done()
        return False

    def _on_async_done(self, *_):
        if self._loading:
            self._loading = False
            if self._resume_play:
                self.player.set_state(Gst.State.PLAYING)
            self._seek_pending = self._seek_pending if self._seek_pending is not None else self.pos
        self._seek_done()

    def _seek_done(self):
        self._seek_busy = False
        if self._seek_pending is not None:
            t, self._seek_pending = self._seek_pending, None
            self._seek(t)

    def _set_source(self, path, keep_pos):
        """Switches the file being previewed; restores position once it prerolls."""
        self._loading = True
        self._seek_busy = False
        self._resume_play = self.playing and keep_pos
        if keep_pos:
            self._seek_pending = self.pos
        self.player.set_state(Gst.State.NULL)
        self.player.set_property("uri", Gst.filename_to_uri(path))
        self.player.set_state(Gst.State.PAUSED)

    def _play_range(self):
        """Where playback starts and stops, leaving out removed parts at the edges."""
        segs = self.timeline.segments() or [(self.timeline.start, self.timeline.end)]
        return segs[0][0], segs[-1][1]

    def play(self):
        if not self.info:
            return
        tl = self.timeline
        first, last = self._play_range()
        if self.pos >= last - 0.5 / self.info.fps or self.pos < tl.start - 0.001:
            self._seek(first)
        self.player.set_state(Gst.State.PLAYING)
        self.playing = True
        self._sync_play_icon()

    def pause(self):
        self.player.set_state(Gst.State.PAUSED)
        self.playing = False
        self._sync_play_icon()

    def toggle_play(self):
        self.pause() if self.playing else self.play()

    def step(self, frames):
        if not self.info:
            return
        self.pause()
        t = self.pos + frames / self.info.fps
        self._seek(min(self.info.duration, max(0.0, t)))

    def _tick(self):
        if not self.info:
            return True
        if self.info.duration <= 0:
            ok, d = self.player.query_duration(Gst.Format.TIME)
            if ok and d > 0:
                self.info.duration = d / Gst.SECOND
                self.timeline.reset(self.info.duration, N_THUMBS)
                self._update_range_ui()
        if self.playing and not self.timeline.drag and not self._loading and not self._seek_busy:
            ok, p = self.player.query_position(Gst.Format.TIME)
            if ok:
                self.pos = p / Gst.SECOND
                first, last = self._play_range()
                if self.pos >= last:
                    if self.loop_btn.get_active():
                        self._seek(first)
                    else:
                        self.pause()
                        self._seek(last)
                else:
                    half = 0.5 / self.info.fps
                    for a, b in self.timeline.merged_cuts():
                        if a <= self.pos < b - half:
                            self._seek(b)
                            break
                self._update_pos_ui()
        return True

    def _on_eos(self, *_):
        if self.loop_btn.get_active():
            self._seek(self._play_range()[0])
        else:
            self.pause()

    def _on_gst_error(self, _bus, msg):
        err, _dbg = msg.parse_error()
        self._toast(f"Error de reproducción: {err.message}", error=True)

    # ================================================================ UI
    def _build_ui(self):
        prov = Gtk.CssProvider()
        prov.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), prov,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        hb = Gtk.HeaderBar(show_close_button=True, title=APP_NAME)
        open_btn = Gtk.Button.new_from_icon_name("document-open-symbolic", Gtk.IconSize.BUTTON)
        open_btn.set_label(" Abrir")
        open_btn.set_always_show_image(True)
        open_btn.set_tooltip_text("Abrir video (Ctrl+O)")
        open_btn.connect("clicked", lambda *_: self.open_dialog())
        hb.pack_start(open_btn)
        help_btn = Gtk.Button.new_from_icon_name("help-about-symbolic", Gtk.IconSize.BUTTON)
        help_btn.set_tooltip_text(
            "Atajos:\nEspacio  reproducir / pausar\nI / O  marcar inicio / fin\n"
            "Supr  quitar el fragmento marcado\nCtrl+Z  recuperar el último quitado\n"
            "Flechas  fotograma anterior / siguiente\nShift + flechas  1 segundo\n"
            "Inicio / Fin  ir al inicio / fin del corte\nC  recortar área\n"
            "Ctrl+O  abrir    Ctrl+E  exportar")
        hb.pack_end(help_btn)
        self.set_titlebar(hb)
        self.headerbar = hb

        root = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.add(root)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        root.pack_start(left, True, True, 0)

        self.infobar = Gtk.InfoBar(show_close_button=True)
        self.info_label = Gtk.Label(xalign=0, wrap=True, selectable=True)
        self.infobar.get_content_area().add(self.info_label)
        self.info_open_btn = self.infobar.add_button("Abrir video", 1)
        self.info_dir_btn = self.infobar.add_button("Abrir carpeta", 2)
        self.infobar.connect("response", self._on_info_response)
        self.infobar.set_no_show_all(True)
        left.pack_start(self.infobar, False, False, 0)

        self.stack = Gtk.Stack()
        drop = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, valign=Gtk.Align.CENTER)
        img = Gtk.Image.new_from_icon_name("video-x-generic-symbolic", Gtk.IconSize.DIALOG)
        img.set_pixel_size(96)
        img.set_opacity(0.45)
        drop.pack_start(img, False, False, 0)
        lbl = Gtk.Label(label="Arrastra un video aquí o pulsa Abrir")
        lbl.get_style_context().add_class("drop")
        drop.pack_start(lbl, False, False, 0)
        self.stack.add_named(drop, "empty")

        overlay = Gtk.Overlay()
        video = self.sink.get_property("widget")
        video.set_hexpand(True)
        video.set_vexpand(True)
        overlay.add(video)
        self.crop = CropOverlay(on_click=self.toggle_play, on_change=self._on_crop_change)
        overlay.add_overlay(self.crop)
        black = Gtk.EventBox()
        black.get_style_context().add_class("video-bg")
        black.add(overlay)
        self.stack.add_named(black, "video")
        left.pack_start(self.stack, True, True, 0)

        self.proxy_label = Gtk.Label(xalign=0, margin_start=14, margin_top=4)
        self.proxy_label.get_style_context().add_class("hint")
        self.proxy_label.set_no_show_all(True)
        left.pack_start(self.proxy_label, False, False, 0)
        self.timeline = Timeline(on_seek=self._on_timeline_seek, on_range=self._on_range)
        left.pack_start(self.timeline, False, False, 0)

        bar = Gtk.Box(spacing=6, margin=8)
        left.pack_start(bar, False, False, 0)

        def icon_btn(icon, tip, cb):
            b = Gtk.Button.new_from_icon_name(icon, Gtk.IconSize.BUTTON)
            b.set_tooltip_text(tip)
            b.connect("clicked", lambda *_: cb())
            return b

        bar.pack_start(icon_btn("media-skip-backward-symbolic", "Ir al inicio del corte (Inicio)",
                                lambda: self._seek(self.timeline.start)), False, False, 0)
        bar.pack_start(icon_btn("go-previous-symbolic", "Fotograma anterior (Flecha izquierda)",
                                lambda: self.step(-1)), False, False, 0)
        self.play_btn = icon_btn("media-playback-start-symbolic", "Reproducir / pausar (Espacio)",
                                 self.toggle_play)
        bar.pack_start(self.play_btn, False, False, 0)
        bar.pack_start(icon_btn("go-next-symbolic", "Fotograma siguiente (Flecha derecha)",
                                lambda: self.step(1)), False, False, 0)
        bar.pack_start(icon_btn("media-skip-forward-symbolic", "Ir al fin del corte (Fin)",
                                lambda: self._seek(self.timeline.end)), False, False, 0)
        self.loop_btn = Gtk.ToggleButton()
        self.loop_btn.set_image(Gtk.Image.new_from_icon_name("media-playlist-repeat-symbolic",
                                                             Gtk.IconSize.BUTTON))
        self.loop_btn.set_tooltip_text("Repetir el corte en bucle")
        self.loop_btn.set_active(True)
        bar.pack_start(self.loop_btn, False, False, 0)

        self.pos_label = Gtk.Label(label="0:00.000 / 0:00.000", margin_start=10)
        self.pos_label.get_style_context().add_class("big-time")
        bar.pack_start(self.pos_label, False, False, 0)

        self.sel_label = Gtk.Label()
        self.sel_label.get_style_context().add_class("big-time")
        bar.pack_end(self.sel_label, False, False, 0)
        bar.pack_end(Gtk.Label(label="Duración del corte:"), False, False, 0)
        hint = Gtk.Label(label="Arrastra los bordes amarillos para marcar",
                         ellipsize=Pango.EllipsizeMode.END)
        hint.get_style_context().add_class("hint")
        bar.pack_start(hint, True, True, 0)

        marks = Gtk.Box(spacing=6, margin_start=8, margin_end=8, margin_bottom=10)
        left.pack_start(marks, False, False, 0)
        self.start_entry = self._time_entry(self._on_start_entry)
        self.end_entry = self._time_entry(self._on_end_entry)
        for label, entry, tip, cb in (
                ("Inicio", self.start_entry, "Marcar inicio aquí (I)", self.mark_start),
                ("Fin", self.end_entry, "Marcar fin aquí (O)", self.mark_end)):
            marks.pack_start(Gtk.Label(label=label), False, False, 0)
            marks.pack_start(entry, False, False, 0)
            b = Gtk.Button(label="Marcar aquí")
            b.set_tooltip_text(tip)
            b.connect("clicked", lambda *_, f=cb: f())
            marks.pack_start(b, False, False, 12)
        self.cut_btn = Gtk.Button(label="Quitar fragmento")
        self.cut_btn.set_tooltip_text("Borra lo marcado en amarillo y une el resto (Supr).\n"
                                      "Puedes quitar varios fragmentos.")
        self.cut_btn.connect("clicked", lambda *_: self.cut_selection())
        marks.pack_start(self.cut_btn, False, False, 0)
        self.undo_btn = icon_btn("edit-undo-symbolic", "Recuperar el último fragmento quitado (Ctrl+Z)",
                                 self.undo_cut)
        self.undo_btn.set_sensitive(False)
        marks.pack_start(self.undo_btn, False, False, 0)
        reset = Gtk.Button(label="Video completo")
        reset.set_tooltip_text("Quitar las marcas y recuperar todos los fragmentos quitados")
        reset.connect("clicked", lambda *_: self.reset_range())
        marks.pack_start(reset, False, False, 0)

        root.pack_start(self._build_sidebar(), False, False, 0)
        self._set_loaded(False)

    def _time_entry(self, cb):
        e = Gtk.Entry(width_chars=11, max_width_chars=11)
        e.get_style_context().add_class("time")
        e.set_tooltip_text("Escribe un tiempo (ej. 1:23.5 o 83.5) y pulsa Enter")
        e.connect("activate", cb)
        e.connect("focus-out-event", lambda w, _e: (cb(w), False)[1])
        return e

    def _build_sidebar(self):
        sb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sb.get_style_context().add_class("sidebar")
        sb.set_size_request(300, -1)
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=14)
        sb.pack_start(inner, True, True, 0)

        def section(text):
            l = Gtk.Label(label=text, xalign=0)
            l.get_style_context().add_class("section")
            inner.pack_start(l, False, False, 0)

        def row(label, widget):
            box = Gtk.Box(spacing=8)
            box.pack_start(Gtk.Label(label=label, xalign=0), False, False, 0)
            box.pack_end(widget, False, False, 0)
            inner.pack_start(box, False, False, 0)
            return box

        self.file_label = Gtk.Label(xalign=0, wrap=True, max_width_chars=34)
        self.file_label.get_style_context().add_class("hint")
        inner.pack_start(self.file_label, False, False, 0)

        section("Recortar área")
        self.crop_switch = Gtk.Switch()
        self.crop_switch.set_tooltip_text("Dibuja un rectángulo sobre el video (C)")
        self.crop_switch.connect("notify::active", self._on_crop_toggle)
        row("Activar", self.crop_switch)
        self.aspect_combo = combo([(str(i), a[0]) for i, a in enumerate(ASPECTS)])
        self.aspect_combo.connect("changed", self._on_aspect)
        self.aspect_row = row("Proporción", self.aspect_combo)
        self.crop_label = Gtk.Label(xalign=0)
        self.crop_label.get_style_context().add_class("hint")
        inner.pack_start(self.crop_label, False, False, 0)

        section("Formato")
        self.fmt_combo = combo([(f[0], f[1]) for f in media.FORMATS])
        self.fmt_combo.connect("changed", self._on_format)
        inner.pack_start(self.fmt_combo, False, False, 0)

        section("Compresión")
        self.q_combo = combo(media.QUALITIES)
        self.q_combo.connect("changed", self._on_format)
        self.q_row = row("Calidad", self.q_combo)
        self.size_spin = Gtk.SpinButton.new_with_range(0.5, 4000, 0.5)
        self.size_spin.set_value(10)
        self.size_spin.set_digits(1)
        self.size_spin.set_tooltip_text("Tamaño final aproximado. Útil para Discord (10 MB), WhatsApp...")
        self.size_spin.connect("value-changed", lambda *_: self._update_estimate())
        self.size_row = row("Tamaño (MB)", self.size_spin)
        self.size_row.set_no_show_all(True)
        for w in self.size_row.get_children():
            w.show()
        self.res_combo = combo([(r[0], r[1]) for r in media.RESOLUTIONS])
        self.res_row = row("Resolución", self.res_combo)
        self.fps_combo = combo([(f[0], f[1]) for f in media.FPS_OPTIONS])
        self.fps_row = row("Fotogramas/s", self.fps_combo)
        self.mute_check = Gtk.CheckButton(label="Quitar el audio")
        inner.pack_start(self.mute_check, False, False, 0)
        self.fmt_hint = Gtk.Label(xalign=0, wrap=True, max_width_chars=34)
        self.fmt_hint.get_style_context().add_class("hint")
        inner.pack_start(self.fmt_hint, False, False, 4)

        bottom = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=14)
        sb.pack_end(bottom, False, False, 0)
        self.progress = Gtk.ProgressBar(show_text=True)
        self.progress.set_no_show_all(True)
        bottom.pack_start(self.progress, False, False, 0)
        self.cancel_btn = Gtk.Button(label="Cancelar")
        self.cancel_btn.set_no_show_all(True)
        self.cancel_btn.connect("clicked", lambda *_: self.job and self.job.cancel())
        bottom.pack_start(self.cancel_btn, False, False, 0)
        self.export_btn = Gtk.Button(label="Exportar")
        self.export_btn.get_style_context().add_class("suggested-action")
        self.export_btn.get_style_context().add_class("export-btn")
        self.export_btn.set_tooltip_text("Guardar el fragmento (Ctrl+E)")
        self.export_btn.connect("clicked", lambda *_: self.export_dialog())
        bottom.pack_start(self.export_btn, False, False, 0)

        self._on_format()
        return sb

    # ================================================================ loading
    def open_dialog(self):
        dlg = Gtk.FileChooserNative.new("Abrir video", self, Gtk.FileChooserAction.OPEN,
                                        "Abrir", "Cancelar")
        f = Gtk.FileFilter()
        f.set_name("Videos")
        f.add_mime_type("video/*")
        for ext in VIDEO_EXT:
            f.add_pattern("*" + ext)
            f.add_pattern("*" + ext.upper())
        dlg.add_filter(f)
        allf = Gtk.FileFilter()
        allf.set_name("Todos los archivos")
        allf.add_pattern("*")
        dlg.add_filter(allf)
        if self.info:
            dlg.set_current_folder(os.path.dirname(self.info.path))
        if dlg.run() == Gtk.ResponseType.ACCEPT:
            self.load(dlg.get_filename())
        dlg.destroy()

    def _on_drop(self, _w, _ctx, _x, _y, data, _info, _time):
        uris = data.get_uris()
        if uris:
            path, _ = GLib.filename_from_uri(uris[0])
            self.load(path)

    def load(self, path):
        try:
            info = media.probe(path)
        except Exception as e:  # noqa: BLE001 - any probe failure is shown to the user
            self._toast(f"No se pudo abrir {os.path.basename(path)}:\n{e}", error=True)
            return
        self.pause()
        if self.proxy_job:
            self.proxy_job.cancel()
            self.proxy_job = None
        self.info = info
        self.pos = 0.0
        self._seek_pending = None
        proxy = media.proxy_path(info)
        ready = os.path.exists(proxy)
        self._set_source(proxy if ready else path, keep_pos=False)
        self.timeline.reset(info.duration, N_THUMBS)
        self.timeline.fps = info.fps
        self.crop.set_video(info.width, info.height)
        self.headerbar.set_subtitle(os.path.basename(path))
        self.file_label.set_text(
            f"{info.width} x {info.height}  ·  {info.fps:.3g} fps  ·  {fmt_size(info.size_bytes)}"
            + ("" if info.has_audio else "  ·  sin audio"))
        self._set_loaded(True)
        self._update_range_ui()
        self._update_pos_ui()
        self._on_crop_change(self.crop.rect)
        if ready:
            self._set_proxy_status(None)
            self._start_thumbs(proxy)
        else:
            self._start_proxy()

    def _start_proxy(self):
        info = self.info
        self._set_proxy_status(0.0)

        def done(ok, result):
            if info is not self.info:
                return False
            self.proxy_job = None
            if ok:
                self._set_source(result, keep_pos=True)
                self._set_proxy_status(None)
                self._start_thumbs(result)
            else:
                self._set_proxy_status(None)
                self._start_thumbs(info.path)
            return False

        self.proxy_job = media.proxy_job(
            info, on_progress=lambda f: GLib.idle_add(self._set_proxy_status, f, info),
            on_done=lambda ok, r: GLib.idle_add(done, ok, r))
        self.proxy_job.start()

    def _set_proxy_status(self, frac, info=None):
        if info is not None and info is not self.info:
            return False
        if frac is None:
            self.proxy_label.hide()
        else:
            self.proxy_label.set_text(
                f"Preparando vista previa fluida... {int(frac * 100)}%  "
                "(ya puedes usarla; al terminar irá sin tirones)")
            self.proxy_label.show()
        return False

    def _start_thumbs(self, path):
        self._thumb_gen += 1
        gen, dur = self._thumb_gen, self.info.duration
        if dur <= 0:
            return

        def work():
            for i in range(N_THUMBS):
                if gen != self._thumb_gen:
                    return
                png = media.grab_thumb_png(path, dur * (i + 0.5) / N_THUMBS, THUMB_H)
                if png:
                    GLib.idle_add(self._set_thumb, gen, i, png)

        threading.Thread(target=work, daemon=True).start()

    def _set_thumb(self, gen, i, png):
        if gen == self._thumb_gen:
            loader = GdkPixbuf.PixbufLoader.new_with_type("png")
            loader.write(png)
            loader.close()
            self.timeline.set_thumb(i, loader.get_pixbuf())
        return False

    def _set_loaded(self, on):
        self.stack.set_visible_child_name("video" if on else "empty")
        for w in (self.export_btn, self.crop_switch, self.timeline, self.cut_btn):
            w.set_sensitive(on)

    # ================================================================ range
    def _on_timeline_seek(self, t, final):
        if self.playing:
            self.pause()
        self._seek(t)

    def _on_range(self, _s, _e):
        self._update_range_ui()

    def mark_start(self):
        tl = self.timeline
        tl.start = min(self.snap(self.pos), tl.end - 1 / self.info.fps)
        tl.queue_draw()
        self._update_range_ui()

    def mark_end(self):
        tl = self.timeline
        tl.end = max(self.snap(self.pos), tl.start + 1 / self.info.fps)
        tl.queue_draw()
        self._update_range_ui()

    def reset_range(self):
        if self.info:
            self.timeline.start, self.timeline.end = 0.0, self.info.duration
            self.timeline.cuts = []
            self.timeline.queue_draw()
            self._update_range_ui()

    def cut_selection(self):
        """Removes the marked range and goes back to the whole video, so more can be removed."""
        if not self.info:
            return
        tl = self.timeline
        cut = (tl.start, tl.end)
        tl.cuts.append(cut)
        tl.start, tl.end = 0.0, self.info.duration
        if not tl.segments():
            tl.cuts.pop()
            tl.start, tl.end = cut
            self._toast("Marca primero el fragmento a quitar con los bordes amarillos: "
                        "ahora mismo se borraría todo el video.", error=True)
            return
        tl.queue_draw()
        self._update_range_ui()

    def undo_cut(self):
        if self.info and self.timeline.cuts:
            self.timeline.cuts.pop()
            self.timeline.queue_draw()
            self._update_range_ui()

    def _on_start_entry(self, e):
        try:
            t = parse_time(e.get_text())
            self.timeline.start = min(self.snap(t), self.timeline.end - 1 / self.info.fps)
            self._seek(self.timeline.start)
        except ValueError:
            pass
        self.timeline.queue_draw()
        self._update_range_ui()

    def _on_end_entry(self, e):
        try:
            t = parse_time(e.get_text())
            self.timeline.end = max(self.snap(t), self.timeline.start + 1 / self.info.fps)
            self._seek(self.timeline.end)
        except (ValueError, AttributeError):
            pass
        self.timeline.queue_draw()
        self._update_range_ui()

    def _update_range_ui(self):
        tl = self.timeline
        self.start_entry.set_text(fmt_time(tl.start))
        self.end_entry.set_text(fmt_time(tl.end))
        self.sel_label.set_text(fmt_time(sum(b - a for a, b in tl.segments())))
        self.undo_btn.set_sensitive(bool(tl.cuts))
        self._update_estimate()

    def _update_pos_ui(self):
        self.timeline.pos = self.pos
        self.timeline.queue_draw()
        dur = self.info.duration if self.info else 0
        self.pos_label.set_text(f"{fmt_time(self.pos)} / {fmt_time(dur)}")

    def _sync_play_icon(self):
        name = "media-playback-pause-symbolic" if self.playing else "media-playback-start-symbolic"
        self.play_btn.set_image(Gtk.Image.new_from_icon_name(name, Gtk.IconSize.BUTTON))

    # ================================================================ crop / format
    def _on_crop_toggle(self, sw, _p):
        self.crop.set_enabled(sw.get_active())
        self._on_crop_change(self.crop.rect)
        self._on_format()

    def _on_aspect(self, c):
        self.crop.set_aspect(ASPECTS[int(c.get_active_id())][1])

    def _on_crop_change(self, rect):
        if self.crop.enabled and rect:
            self.crop_label.set_text(f"Área: {int(rect[2]) // 2 * 2} x {int(rect[3]) // 2 * 2} px")
        else:
            self.crop_label.set_text("Desactivado: se exporta el cuadro completo")

    def _on_format(self, *_):
        fmt = self.fmt_combo.get_active_id()
        q = self.q_combo.get_active_id()
        is_copy, is_audio = fmt == "copy", fmt == "mp3"
        self.q_row.set_sensitive(not is_copy)
        self.size_row.set_visible(q == "size" and not is_copy)
        self.res_row.set_sensitive(not (is_copy or is_audio))
        self.fps_row.set_sensitive(not (is_copy or is_audio))
        self.mute_check.set_sensitive(fmt not in ("gif", "mp3"))
        self.aspect_row.set_sensitive(self.crop_switch.get_active())
        hints = {
            "copy": "Mismo formato y calidad que el original. Si el inicio cae justo en un "
                    "fotograma clave es instantáneo y sin pérdida; si no, o si quitaste "
                    "fragmentos, recodifica a calidad casi idéntica para que el corte sea exacto.",
            "gif": "Sin audio. Para que pese poco: 480p o menos y 10-15 fps.",
            "mp3": "Extrae solo el audio del fragmento.",
            "webm": "Pesa menos que MP4 con la misma calidad, pero tarda más en exportar.",
        }
        self.fmt_hint.set_text(hints.get(fmt, "Corte exacto al fotograma."))
        self._update_estimate()

    def _update_estimate(self):
        if not hasattr(self, "q_combo"):
            return
        if self.q_combo.get_active_id() == "size" and self.info:
            dur = max(0.01, sum(b - a for a, b in self.timeline.segments()))
            kbps = self.size_spin.get_value() * 8192 / dur
            self.size_spin.set_tooltip_text(f"Tasa de bits resultante: {kbps:.0f} kbps")

    def _settings(self, out_path):
        segs = self.timeline.segments()
        fmt = self.fmt_combo.get_active_id()
        res = dict((r[0], r[2]) for r in media.RESOLUTIONS)[self.res_combo.get_active_id()]
        fps = dict((f[0], f[2]) for f in media.FPS_OPTIONS)[self.fps_combo.get_active_id()]
        if fmt == "copy":
            res = fps = 0
        return media.ExportSettings(
            start=segs[0][0], end=segs[-1][1], segments=segs, out_path=out_path, fmt=fmt,
            quality=self.q_combo.get_active_id(), target_mb=self.size_spin.get_value(),
            res=res, fps=fps, mute=self.mute_check.get_active(),
            crop=self.crop.crop_or_none())

    # ================================================================ export
    def export_dialog(self):
        if not self.info or self.job:
            return
        self.pause()
        if not self.timeline.segments():
            self._toast("No queda nada para exportar: todo lo marcado está quitado.", error=True)
            return
        fmt = self.fmt_combo.get_active_id()
        src = self.info.path
        stem, src_ext = os.path.splitext(os.path.basename(src))
        ext = dict((f[0], f[2]) for f in media.FORMATS)[fmt] or src_ext.lstrip(".")
        dlg = Gtk.FileChooserNative.new("Guardar fragmento", self, Gtk.FileChooserAction.SAVE,
                                        "Guardar", "Cancelar")
        dlg.set_do_overwrite_confirmation(True)
        dlg.set_current_folder(os.path.dirname(src))
        name = f"{stem}_corte.{ext}"
        n = 2
        while os.path.exists(os.path.join(os.path.dirname(src), name)):
            name = f"{stem}_corte{n}.{ext}"
            n += 1
        dlg.set_current_name(name)
        if dlg.run() != Gtk.ResponseType.ACCEPT:
            dlg.destroy()
            return
        out = dlg.get_filename()
        dlg.destroy()
        if not out.lower().endswith("." + ext.lower()):
            out += "." + ext
        if os.path.abspath(out) == os.path.abspath(src):
            self._toast("No se puede sobrescribir el video original mientras está abierto.", error=True)
            return
        s = self._settings(out)
        self._last_settings = s
        if fmt == "mp3" and not self.info.has_audio:
            self._toast("Este video no tiene audio.", error=True)
            return
        self.job = media.export_job(
            self.info, s,
            on_progress=lambda f: GLib.idle_add(self._on_progress, f),
            on_done=lambda ok, err: GLib.idle_add(self._on_done, ok, err, out))
        self.progress.set_fraction(0)
        self.progress.set_text("Exportando... 0%")
        self.progress.show()
        self.cancel_btn.show()
        self.export_btn.set_sensitive(False)
        self.infobar.hide()
        self.job.start()

    def _on_progress(self, f):
        self.progress.set_fraction(f)
        self.progress.set_text(f"Exportando... {int(f * 100)}%")
        return False

    def _on_done(self, ok, err, out):
        self.job = None
        self.progress.hide()
        self.cancel_btn.hide()
        self.export_btn.set_sensitive(True)
        if ok:
            size = os.path.getsize(out)
            ratio = size / self.info.size_bytes * 100 if self.info.size_bytes else 0
            note = f"\n{self._last_settings.note}" if self._last_settings.note else ""
            self._toast(f"Guardado: {os.path.basename(out)}  ({fmt_size(size)}, "
                        f"{ratio:.0f}% del original){note}", path=out)
        elif err != "Cancelado.":
            self._toast(f"Falló la exportación:\n{err[-1500:]}", error=True)
        return False

    def _toast(self, text, error=False, path=None):
        self._toast_path = path
        self.info_label.set_text(text)
        self.infobar.set_message_type(Gtk.MessageType.ERROR if error else Gtk.MessageType.INFO)
        self.infobar.show_all()
        self.info_open_btn.set_visible(bool(path))
        self.info_dir_btn.set_visible(bool(path))

    def _on_info_response(self, bar, resp):
        path = getattr(self, "_toast_path", None)
        if resp == 1 and path:
            subprocess.Popen(["xdg-open", path])
        elif resp == 2 and path:
            subprocess.Popen(["xdg-open", os.path.dirname(path)])
        else:
            bar.hide()

    # ================================================================ keys
    def _on_key(self, _w, ev):
        ctrl = ev.state & Gdk.ModifierType.CONTROL_MASK
        shift = ev.state & Gdk.ModifierType.SHIFT_MASK
        key = Gdk.keyval_name(ev.keyval) or ""
        if ctrl and key.lower() == "o":
            self.open_dialog()
            return True
        if ctrl and key.lower() in ("e", "s"):
            self.export_dialog()
            return True
        if isinstance(self.get_focus(), Gtk.Entry) or not self.info:
            return False
        if key == "space":
            self.toggle_play()
        elif key in ("Left", "Right"):
            sign = -1 if key == "Left" else 1
            if shift:
                self.pause()
                self._seek(min(self.info.duration, max(0.0, self.pos + sign)))
            else:
                self.step(sign)
        elif key.lower() == "i":
            self.mark_start()
        elif key.lower() == "o":
            self.mark_end()
        elif key in ("Delete", "KP_Delete"):
            self.cut_selection()
        elif ctrl and key.lower() == "z":
            self.undo_cut()
        elif key == "Home":
            self._seek(self.timeline.start)
        elif key == "End":
            self._seek(self.timeline.end)
        elif key.lower() == "c":
            self.crop_switch.set_active(not self.crop_switch.get_active())
        else:
            return False
        return True


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="com.plazma.recortador",
                         flags=Gio.ApplicationFlags.HANDLES_OPEN | Gio.ApplicationFlags.NON_UNIQUE)

    def do_activate(self):
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)
        self.win = Window(self)
        self.win.show_all()
        return self.win

    def do_open(self, files, _n, _hint):
        win = self.do_activate()
        if files:
            win.load(files[0].get_path())


if __name__ == "__main__":
    GLib.set_prgname("recortador")
    GLib.set_application_name("Recortador de video")
    Gtk.Window.set_default_icon_name("recortador")
    Gst.init(None)
    sys.exit(App().run(sys.argv))
