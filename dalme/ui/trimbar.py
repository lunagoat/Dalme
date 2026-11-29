"""Timeline with draggable in/out handles and a playhead."""
from __future__ import annotations

from gi.repository import Adw, Gdk, GObject, Gtk

HANDLE_W = 10
TRACK_PAD = HANDLE_W


class TrimBar(Gtk.DrawingArea):
    __gsignals__ = {
        # Emitted while dragging/clicking: seconds to seek to.
        "seek": (GObject.SignalFlags.RUN_FIRST, None, (float,)),
        "range-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self) -> None:
        super().__init__()
        self.duration = 0.0
        self.start = 0.0
        self.end = 0.0
        self.position = 0.0
        self._drag: str | None = None
        self._drag_x0 = 0.0
        self.set_content_height(44)
        self.set_hexpand(True)
        self.add_css_class("trimbar")
        self.set_draw_func(self._draw)
        self.set_focusable(True)
        self.set_cursor(Gdk.Cursor.new_from_name("pointer"))

        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._on_begin)
        drag.connect("drag-update", self._on_update)
        drag.connect("drag-end", lambda *_: setattr(self, "_drag", None))
        self.add_controller(drag)

    # -- API -------------------------------------------------------------------
    def set_duration(self, duration: float) -> None:
        self.duration = max(0.0, duration)
        self.start, self.end = 0.0, self.duration
        self.queue_draw()
        self.emit("range-changed")

    def set_position(self, seconds: float) -> None:
        self.position = seconds
        self.queue_draw()

    def set_start(self, t: float) -> None:
        self.start = min(max(0.0, t), max(0.0, self.end - 0.5))
        self.queue_draw()
        self.emit("range-changed")

    def set_end(self, t: float) -> None:
        self.end = max(min(self.duration, t), min(self.duration, self.start + 0.5))
        self.queue_draw()
        self.emit("range-changed")

    def reset(self) -> None:
        self.set_duration(self.duration)

    @property
    def is_trimmed(self) -> bool:
        return self.start > 0.05 or self.end < self.duration - 0.05

    # -- geometry ----------------------------------------------------------------
    def _x(self, t: float) -> float:
        w = self.get_width() - 2 * TRACK_PAD
        return TRACK_PAD + (t / self.duration * w if self.duration else 0)

    def _t(self, x: float) -> float:
        w = max(1, self.get_width() - 2 * TRACK_PAD)
        return min(self.duration, max(0.0, (x - TRACK_PAD) / w * self.duration))

    def _on_begin(self, gesture, x, _y) -> None:
        if not self.duration:
            return
        self.grab_focus()
        self._drag_x0 = x
        xs, xe = self._x(self.start), self._x(self.end)
        if abs(x - (xs - HANDLE_W / 2)) <= HANDLE_W:
            self._drag = "start"
        elif abs(x - (xe + HANDLE_W / 2)) <= HANDLE_W:
            self._drag = "end"
        else:
            self._drag = "seek"
            self.emit("seek", self._t(x))

    def _on_update(self, gesture, dx, _dy) -> None:
        if not self._drag:
            return
        t = self._t(self._drag_x0 + dx)
        if self._drag == "start":
            self.set_start(t)
            self.emit("seek", self.start)
        elif self._drag == "end":
            self.set_end(t)
            self.emit("seek", self.end)
        else:
            self.emit("seek", t)

    # -- drawing -----------------------------------------------------------------
    def _draw(self, _area, cr, width, height) -> None:
        fg = self.get_color()
        accent = Adw.StyleManager.get_default().get_accent_color_rgba()

        top, bottom = 6, height - 6
        h = bottom - top
        # Track
        cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.12)
        _rounded(cr, TRACK_PAD, top, width - 2 * TRACK_PAD, h, 6)
        cr.fill()
        if not self.duration:
            return
        xs, xe = self._x(self.start), self._x(self.end)
        # Selected range
        cr.set_source_rgba(accent.red, accent.green, accent.blue, 0.30)
        cr.rectangle(xs, top, xe - xs, h)
        cr.fill()
        # Frame + handles
        cr.set_source_rgba(accent.red, accent.green, accent.blue, 1)
        cr.set_line_width(3)
        cr.rectangle(xs, top + 1.5, xe - xs, h - 3)
        cr.stroke()
        for hx in (xs - HANDLE_W, xe):
            _rounded(cr, hx, top, HANDLE_W, h, 3)
            cr.fill()
        cr.set_source_rgba(1, 1, 1, 0.9)
        for hx in (xs - HANDLE_W / 2, xe + HANDLE_W / 2):
            cr.rectangle(hx - 1, top + h / 2 - 7, 2, 14)
            cr.fill()
        # Playhead
        px = self._x(self.position)
        cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.95)
        cr.rectangle(px - 1, 1, 2, height - 2)
        cr.fill()
        cr.arc(px, 3, 3.5, 0, 6.2832)
        cr.fill()


def _rounded(cr, x, y, w, h, r) -> None:
    r = min(r, w / 2, h / 2)
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -1.5708, 0)
    cr.arc(x + w - r, y + h - r, r, 0, 1.5708)
    cr.arc(x + r, y + h - r, r, 1.5708, 3.1416)
    cr.arc(x + r, y + r, r, 3.1416, 4.7124)
    cr.close_path()
