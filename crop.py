"""Transparent overlay over the video: crop rectangle editing, click-to-play otherwise."""
import cairo
import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gtk, Gdk

from timeline import ACCENT

GRAB = 12
MIN_PX = 16
CURSORS = {"nw": "nwse-resize", "se": "nwse-resize", "ne": "nesw-resize", "sw": "nesw-resize",
           "n": "ns-resize", "s": "ns-resize", "e": "ew-resize", "w": "ew-resize",
           "move": "move", None: "crosshair"}


class CropOverlay(Gtk.DrawingArea):
    def __init__(self, on_click, on_change):
        super().__init__()
        self.on_click, self.on_change = on_click, on_change
        self.vw = self.vh = 0
        self.enabled = False
        self.rect = None      # (x, y, w, h) in video pixels
        self.aspect = None    # w/h or None for free
        self.drag = None
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
                        | Gdk.EventMask.POINTER_MOTION_MASK)
        self.connect("draw", self._draw)
        self.connect("button-press-event", self._press)
        self.connect("motion-notify-event", self._motion)
        self.connect("button-release-event", self._release)

    # ------------------------------------------------------------ state
    def set_video(self, w, h):
        self.vw, self.vh = w, h
        self.rect = None
        if self.enabled:
            self.fit_aspect()
        self.queue_draw()

    def set_enabled(self, on):
        self.enabled = on
        if on and self.rect is None:
            self.fit_aspect()
        self._set_cursor("default")
        self.queue_draw()

    def set_aspect(self, aspect):
        self.aspect = aspect
        self.fit_aspect()

    def fit_aspect(self):
        """Largest rectangle of the chosen aspect, centered in the frame."""
        if not self.vw:
            return
        if self.aspect is None:
            self.rect = (0.0, 0.0, float(self.vw), float(self.vh))
        else:
            w = min(self.vw, self.vh * self.aspect)
            h = w / self.aspect
            self.rect = ((self.vw - w) / 2, (self.vh - h) / 2, w, h)
        self._changed()

    def crop_or_none(self):
        if not self.enabled or not self.rect:
            return None
        x, y, w, h = self.rect
        if w >= self.vw - 1 and h >= self.vh - 1:
            return None
        return self.rect

    def _changed(self):
        self.on_change(self.rect)
        self.queue_draw()

    # ------------------------------------------------------------ geometry
    def _box(self):
        W, H = self.get_allocated_width(), self.get_allocated_height()
        s = min(W / self.vw, H / self.vh)
        return (W - self.vw * s) / 2, (H - self.vh * s) / 2, s

    def _to_video(self, x, y):
        ox, oy, s = self._box()
        return (min(self.vw, max(0.0, (x - ox) / s)), min(self.vh, max(0.0, (y - oy) / s)))

    def _hit(self, x, y):
        ox, oy, s = self._box()
        rx, ry, rw, rh = self.rect
        l, t, r, b = ox + rx * s, oy + ry * s, ox + (rx + rw) * s, oy + (ry + rh) * s
        near = lambda a, v: abs(a - v) <= GRAB
        inx, iny = l - GRAB <= x <= r + GRAB, t - GRAB <= y <= b + GRAB
        v = "n" if near(y, t) and inx else "s" if near(y, b) and inx else ""
        h = "w" if near(x, l) and iny else "e" if near(x, r) and iny else ""
        if v and h:
            return v + h
        if self.aspect is None and (v or h):
            return v or h
        if l < x < r and t < y < b:
            return "move"
        return None

    def _set_cursor(self, name):
        win = self.get_window()
        if win:
            win.set_cursor(Gdk.Cursor.new_from_name(self.get_display(), name))

    # ------------------------------------------------------------ drawing
    def _draw(self, _w, cr):
        if not (self.enabled and self.rect and self.vw):
            return
        ox, oy, s = self._box()
        rx, ry, rw, rh = self.rect
        x, y, w, h = ox + rx * s, oy + ry * s, rw * s, rh * s
        cr.set_fill_rule(cairo.FILL_RULE_EVEN_ODD)  # even-odd: darken everything outside the rect
        cr.rectangle(ox, oy, self.vw * s, self.vh * s)
        cr.rectangle(x, y, w, h)
        cr.set_source_rgba(0, 0, 0, 0.6)
        cr.fill()
        cr.set_fill_rule(cairo.FILL_RULE_WINDING)

        cr.set_source_rgba(1, 1, 1, 0.35)
        cr.set_line_width(1)
        for k in (1, 2):
            cr.move_to(x + w * k / 3, y)
            cr.line_to(x + w * k / 3, y + h)
            cr.move_to(x, y + h * k / 3)
            cr.line_to(x + w, y + h * k / 3)
        cr.stroke()
        cr.set_source_rgb(*ACCENT)
        cr.set_line_width(2)
        cr.rectangle(x, y, w, h)
        cr.stroke()
        L = min(18, w / 3, h / 3)
        cr.set_line_width(5)
        for cx, cy, dx, dy in ((x, y, 1, 1), (x + w, y, -1, 1), (x, y + h, 1, -1),
                               (x + w, y + h, -1, -1)):
            cr.move_to(cx + dx * L, cy)
            cr.line_to(cx, cy)
            cr.line_to(cx, cy + dy * L)
        cr.stroke()

        label = f"{int(rw) // 2 * 2} x {int(rh) // 2 * 2}"
        cr.select_font_face("Sans", 0, 1)
        cr.set_font_size(13)
        ext = cr.text_extents(label)
        lx, ly = x + 8, y + 8
        cr.set_source_rgba(0, 0, 0, 0.7)
        cr.rectangle(lx - 5, ly - 3, ext.width + 10, ext.height + 8)
        cr.fill()
        cr.set_source_rgb(1, 1, 1)
        cr.move_to(lx, ly + ext.height)
        cr.show_text(label)

    # ------------------------------------------------------------ input
    def _press(self, _w, ev):
        if ev.button != 1:
            return False
        if not (self.enabled and self.vw):
            self.on_click()
            return True
        mode = self._hit(ev.x, ev.y)
        vx, vy = self._to_video(ev.x, ev.y)
        rx, ry, rw, rh = self.rect
        if mode == "move":
            self.drag = ("move", vx - rx, vy - ry)
        elif mode and len(mode) == 2:
            ax = rx + rw if "w" in mode else rx
            ay = ry + rh if "n" in mode else ry
            self.drag = ("corner", ax, ay)
        elif mode:
            self.drag = ("edge", mode)
        else:
            self.drag = ("corner", vx, vy)  # draw a fresh rectangle from here
        return True

    def _motion(self, _w, ev):
        if not (self.enabled and self.vw):
            return False
        if not self.drag:
            self._set_cursor(CURSORS[self._hit(ev.x, ev.y)])
            return True
        vx, vy = self._to_video(ev.x, ev.y)
        kind = self.drag[0]
        rx, ry, rw, rh = self.rect
        if kind == "move":
            nx = min(self.vw - rw, max(0.0, vx - self.drag[1]))
            ny = min(self.vh - rh, max(0.0, vy - self.drag[2]))
            self.rect = (nx, ny, rw, rh)
        elif kind == "corner":
            ax, ay = self.drag[1], self.drag[2]
            w, h = max(MIN_PX, abs(vx - ax)), max(MIN_PX, abs(vy - ay))
            if self.aspect:
                if w / h > self.aspect:
                    w = h * self.aspect
                else:
                    h = w / self.aspect
            nx = ax - w if vx < ax else ax
            ny = ay - h if vy < ay else ay
            nx, ny = max(0.0, nx), max(0.0, ny)
            w, h = min(w, self.vw - nx), min(h, self.vh - ny)
            if self.aspect:
                w = min(w, h * self.aspect)
                h = w / self.aspect
            self.rect = (nx, ny, w, h)
        else:
            side = self.drag[1]
            l, t, r, b = rx, ry, rx + rw, ry + rh
            if side == "w":
                l = min(vx, r - MIN_PX)
            elif side == "e":
                r = max(vx, l + MIN_PX)
            elif side == "n":
                t = min(vy, b - MIN_PX)
            else:
                b = max(vy, t + MIN_PX)
            self.rect = (l, t, r - l, b - t)
        self._changed()
        return True

    def _release(self, _w, _ev):
        self.drag = None
        return True
