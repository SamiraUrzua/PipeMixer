import math

from PySide6.QtCore import QObject, QPoint, QRect, QSocketNotifier, QTimer, Signal
from PySide6.QtGui import QRegion
from Xlib import X
from Xlib.display import Display
from Xlib.error import XError

ALL_DESKTOPS = 0xFFFFFFFF
FULLY_OPAQUE = 0xFFFFFFFF
UPDATE_DELAY_MILLISECONDS = 100
MONITOR_WORKSPACE_WINDOW_MANAGERS = ("i3", "bspwm", "awesome", "qtile", "LG3D")
WATCHED_PROPERTY_NAMES = (
    "_NET_CLIENT_LIST_STACKING",
    "_NET_CURRENT_DESKTOP",
    "_NET_WM_DESKTOP",
    "_NET_WM_STATE",
    "_NET_WM_WINDOW_OPACITY",
    "_NET_FRAME_EXTENTS",
    "_GTK_FRAME_EXTENTS",
)


class X11WindowWatcher(QObject):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.display = Display()
        self.display.set_error_handler(lambda *_: None)
        self.root_window = self.display.screen().root
        self.watched_atoms = {self.display.get_atom(name) for name in WATCHED_PROPERTY_NAMES}
        self.root_window.change_attributes(event_mask=X.PropertyChangeMask)

        self.update_timer = QTimer(self)
        self.update_timer.setSingleShot(True)
        self.update_timer.setInterval(UPDATE_DELAY_MILLISECONDS)
        self.update_timer.timeout.connect(self.changed.emit)

        self.socket_notifier = QSocketNotifier(self.display.fileno(), QSocketNotifier.Type.Read, self)
        self.socket_notifier.activated.connect(lambda *_: self.read_events())
        self.read_events()

    def read_events(self):
        while self.display.pending_events():
            event = self.display.next_event()
            window_moved = event.type in (X.DestroyNotify, X.UnmapNotify, X.MapNotify, X.ConfigureNotify)
            property_changed = event.type == X.PropertyNotify and event.atom in self.watched_atoms
            if (window_moved or property_changed) and not self.update_timer.isActive():
                self.update_timer.start()

    def read_property(self, window, property_name):
        window_property = window.get_full_property(self.display.get_atom(property_name), X.AnyPropertyType)
        return list(window_property.value) if window_property else []

    def covering_region(self, own_widget):
        own_window_id = int(own_widget.winId())
        pixel_ratio = own_widget.devicePixelRatioF()
        hidden_state = self.display.get_atom("_NET_WM_STATE_HIDDEN")
        current_desktop = self.read_property(self.root_window, "_NET_CURRENT_DESKTOP")
        region = QRegion()
        own_origin = None

        window_manager_name = ""
        manager_window_ids = self.read_property(self.root_window, "_NET_SUPPORTING_WM_CHECK")
        if manager_window_ids:
            manager_window = self.display.create_resource_object("window", manager_window_ids[0])
            try:
                window_manager_name = bytes(self.read_property(manager_window, "_NET_WM_NAME")).decode(errors="replace")
            except XError:
                pass
        has_monitor_workspaces = window_manager_name in MONITOR_WORKSPACE_WINDOW_MANAGERS

        for window_id in self.read_property(self.root_window, "_NET_CLIENT_LIST_STACKING"):
            window = self.display.create_resource_object("window", window_id)
            try:
                window.change_attributes(event_mask=X.StructureNotifyMask | X.PropertyChangeMask)
                if own_origin is None and window_id != own_window_id:
                    continue

                if has_monitor_workspaces:
                    on_shown_desktop = window.get_attributes().map_state == X.IsViewable
                else:
                    window_desktop = self.read_property(window, "_NET_WM_DESKTOP")
                    on_shown_desktop = (
                        not window_desktop or window_desktop[0] == ALL_DESKTOPS or window_desktop == current_desktop
                    )
                on_screen = on_shown_desktop and hidden_state not in self.read_property(window, "_NET_WM_STATE")
                if window_id == own_window_id:
                    if not on_screen:
                        region = None
                        break
                    origin = self.root_window.translate_coords(window, 0, 0)
                    own_origin = (origin.x, origin.y)
                    continue
                if not on_screen:
                    continue

                opacity = self.read_property(window, "_NET_WM_WINDOW_OPACITY")
                if opacity and opacity[0] < FULLY_OPAQUE:
                    continue

                origin = self.root_window.translate_coords(window, 0, 0)
                geometry = window.get_geometry()
                frame = self.read_property(window, "_NET_FRAME_EXTENTS") or (0, 0, 0, 0)
                shadow = self.read_property(window, "_GTK_FRAME_EXTENTS") or (0, 0, 0, 0)
            except XError:
                continue

            margin_left, margin_right, margin_top, margin_bottom = (
                frame_size - shadow_size for frame_size, shadow_size in zip(frame, shadow)
            )
            left = origin.x - own_origin[0] - margin_left
            top = origin.y - own_origin[1] - margin_top
            right = origin.x - own_origin[0] + geometry.width + margin_right
            bottom = origin.y - own_origin[1] + geometry.height + margin_bottom
            region += QRect(
                QPoint(math.ceil(left / pixel_ratio), math.ceil(top / pixel_ratio)),
                QPoint(math.floor(right / pixel_ratio) - 1, math.floor(bottom / pixel_ratio) - 1),
            )

        self.read_events()
        return region