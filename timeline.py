"""Timeline widget: thumbnail strip, draggable in/out handles, removed parts and playhead."""
import math

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gtk, Gdk

ACCENT = (1.0, 0.78, 0.18)
PAD = 14
STRIP_Y = 10
STRIP_H = 52
GRAB = 14


def _rounded(cr, x, y, w, h, r):
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


class Timeline(Gtk.DrawingArea):
    def __init__(self, on_seek, on_range):
        super().__init__()
        self.on_seek, self.on_range = on_seek, on_range
        self.duration = 0.0
        self.start = self.end = self.pos = 0.0
        self.cuts = []  # removed (start, end) parts, in the order they were made
        self.thumbs = []
        self.fps = 30.0
        self.drag = None
        self.set_size_request(-1, STRIP_H + 2 * STRIP_Y)
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
                        | Gdk.EventMask.POINTER_MOTION_MASK)
        self.connect("draw", self._draw)
        self.connect("button-press-event", self._press)
        self.connect("motion-notify-event", self._motion)
        self.connect("button-release-event", self._release)

    def reset(self, duration, n_thumbs):
        self.duration = duration
        self.start, self.end, self.pos = 0.0, duration, 0.0
        self.cuts = []
        self.thumbs = [None] * n_thumbs
        self.queue_draw()

    def set_thumb(self, i, pixbuf):
        if 0 <= i < len(self.thumbs):
            self.thumbs[i] = pixbuf
            self.queue_draw()

    def merged_cuts(self):
        out = []
        for a, b in sorted(self.cuts):
            if out and a <= out[-1][1]:
                out[-1] = (out[-1][0], max(b, out[-1][1]))
            else:
                out.append((a, b))
        return out

    def segments(self):
        """What is left of start..end once the cuts are removed (may be empty)."""
        segs, a = [], self.start
        for ca, cb in self.merged_cuts():
            segs.append((a, min(ca, self.end)))
            a = max(a, cb)
        segs.append((a, self.end))
        half = 0.5 / self.fps
        return [(a, b) for a, b in segs if b - a > half]

    def _x(self, t):
        w = self.get_allocated_width() - 2 * PAD
        return PAD + (t / self.duration) * w if self.duration else PAD

    def _t(self, x):
        w = max(1, self.get_allocated_width() - 2 * PAD)
        return min(self.duration, max(0.0, (x - PAD) / w * self.duration))

    def _draw(self, _w, cr):
        W = self.get_allocated_width()
        H = self.get_allocated_height()
        x0, x1 = PAD, W - PAD
        cr.set_source_rgb(0.09, 0.09, 0.1)
        cr.paint()
        if not self.duration:
            return

        cr.save()
        _rounded(cr, x0, STRIP_Y, x1 - x0, STRIP_H, 6)
        cr.clip()
        cr.set_source_rgb(0.16, 0.16, 0.18)
        cr.paint()
        n = len(self.thumbs)
        slot = (x1 - x0) / n if n else 0
        for i, pb in enumerate(self.thumbs):
            if pb is None:
                continue
            sx = x0 + i * slot
            scale = max(slot / pb.get_width(), STRIP_H / pb.get_height())
            cr.save()
            cr.rectangle(sx, STRIP_Y, slot + 0.5, STRIP_H)
            cr.clip()
            cr.translate(sx + slot / 2, STRIP_Y + STRIP_H / 2)
            cr.scale(scale, scale)
            Gdk.cairo_set_source_pixbuf(cr, pb, -pb.get_width() / 2, -pb.get_height() / 2)
            cr.paint()
            cr.restore()
        xs, xe = self._x(self.start), self._x(self.end)
        cr.set_source_rgba(0, 0, 0, 0.68)
        cr.rectangle(x0, STRIP_Y, xs - x0, STRIP_H)
        cr.rectangle(xe, STRIP_Y, x1 - xe, STRIP_H)
        cr.fill()
        for a, b in self.merged_cuts():
            self._draw_cut(cr, self._x(a), self._x(b))
        cr.restore()

        cr.set_source_rgb(*ACCENT)
        cr.set_line_width(3)
        cr.rectangle(xs, STRIP_Y + 1.5, xe - xs, STRIP_H - 3)
        cr.stroke()
        for hx, left in ((xs, True), (xe, False)):
            bx = hx - 10 if left else hx
            _rounded(cr, bx, STRIP_Y - 2, 10, STRIP_H + 4, 3)
            cr.set_source_rgb(*ACCENT)
            cr.fill()
            cr.set_source_rgba(0.1, 0.08, 0.0, 0.8)
            cr.set_line_width(1.5)
            for dy in (-6, 0, 6):
                cr.move_to(bx + 3, STRIP_Y + STRIP_H / 2 + dy)
                cr.line_to(bx + 7, STRIP_Y + STRIP_H / 2 + dy)
            cr.stroke()

        px = self._x(self.pos)
        cr.set_source_rgba(0, 0, 0, 0.5)
        cr.rectangle(px - 2, 2, 4, H - 4)
        cr.fill()
        cr.set_source_rgb(1, 1, 1)
        cr.rectangle(px - 1, 2, 2, H - 4)
        cr.fill()
        cr.move_to(px - 6, 1)
        cr.line_to(px + 6, 1)
        cr.line_to(px, 8)
        cr.close_path()
        cr.fill()

    def _draw_cut(self, cr, xa, xb):
        cr.save()
        cr.rectangle(xa, STRIP_Y, max(2, xb - xa), STRIP_H)
        cr.clip()
        cr.set_source_rgba(0.3, 0.04, 0.05, 0.85)
        cr.paint()
        cr.set_source_rgba(0.95, 0.3, 0.3, 0.55)
        cr.set_line_width(1.5)
        x = xa - STRIP_H
        while x < xb:
            cr.move_to(x, STRIP_Y + STRIP_H)
            cr.line_to(x + STRIP_H, STRIP_Y)
            x += 10
        cr.stroke()
        cr.restore()

    def _press(self, _w, ev):
        if not self.duration or ev.button != 1:
            return False
        ds = abs(ev.x - (self._x(self.start) - 5))
        de = abs(ev.x - (self._x(self.end) + 5))
        if min(ds, de) <= GRAB:
            self.drag = "start" if ds < de or (ds == de and ev.x < self._x(self.start)) else "end"
        else:
            self.drag = "pos"
        self._apply(ev.x, final=False)
        return True

    def _motion(self, _w, ev):
        if self.drag:
            self._apply(ev.x, final=False)
        elif self.duration:
            ds = abs(ev.x - (self._x(self.start) - 5))
            de = abs(ev.x - (self._x(self.end) + 5))
            name = "ew-resize" if min(ds, de) <= GRAB else "pointer"
            win = self.get_window()
            if win:
                win.set_cursor(Gdk.Cursor.new_from_name(self.get_display(), name))
        return True

    def _release(self, _w, ev):
        if self.drag:
            self._apply(ev.x, final=True)
            self.drag = None
        return True

    def _apply(self, x, final):
        t = min(self.duration, round(self._t(x) * self.fps) / self.fps)
        frame = 1.0 / self.fps
        if self.drag == "start":
            self.start = min(t, self.end - frame)
            self.on_range(self.start, self.end)
            self.on_seek(self.start, final)
        elif self.drag == "end":
            self.end = max(t, self.start + frame)
            self.on_range(self.start, self.end)
            self.on_seek(self.end, final)
        else:
            self.on_seek(t, final)
        self.queue_draw()
