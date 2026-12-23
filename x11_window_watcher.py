import ctypes
from ctypes import CFUNCTYPE, POINTER, Structure, byref, c_char_p, c_int, c_long, c_uint, c_ulong, c_void_p

from PySide6.QtCore import QObject, QSocketNotifier, QTimer, Signal

PROPERTY_CHANGE_MASK = 1 << 22
STRUCTURE_NOTIFY_MASK = 1 << 17
DESTROY_NOTIFY = 17
UNMAP_NOTIFY = 18
MAP_NOTIFY = 19
CONFIGURE_NOTIFY = 22
PROPERTY_NOTIFY = 28
ANY_PROPERTY_TYPE = 0
ALL_DESKTOPS = 0xFFFFFFFF
FULLY_OPAQUE = 0xFFFFFFFF
UPDATE_DELAY_MILLISECONDS = 100
WATCHED_PROPERTY_NAMES = (
    "_NET_CLIENT_LIST_STACKING",
    "_NET_CURRENT_DESKTOP",
    "_NET_WM_DESKTOP",
    "_NET_WM_STATE",
    "_NET_WM_WINDOW_OPACITY",
    "_NET_FRAME_EXTENTS",
    "_GTK_FRAME_EXTENTS",
)

XErrorHandler = CFUNCTYPE(c_int, c_void_p, c_void_p)


class XEventHeader(Structure):
    _fields_ = [
        ("type", c_int),
        ("serial", c_ulong),
        ("send_event", c_int),
        ("display", c_void_p),
        ("window", c_ulong),
        ("atom", c_ulong),
    ]


class X11WindowWatcher(QObject):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.library = ctypes.CDLL("libX11.so.6")
        for name, result_type, argument_types in (
            ("XOpenDisplay", c_void_p, [c_char_p]),
            ("XDefaultRootWindow", c_ulong, [c_void_p]),
            ("XInternAtom", c_ulong, [c_void_p, c_char_p, c_int]),
            ("XSelectInput", c_int, [c_void_p, c_ulong, c_long]),
            ("XConnectionNumber", c_int, [c_void_p]),
            ("XPending", c_int, [c_void_p]),
            ("XNextEvent", c_int, [c_void_p, c_void_p]),
            ("XFree", c_int, [c_void_p]),
            ("XSetErrorHandler", XErrorHandler, [XErrorHandler]),
            (
                "XGetWindowProperty",
                c_int,
                [
                    c_void_p,
                    c_ulong,
                    c_ulong,
                    c_long,
                    c_long,
                    c_int,
                    c_ulong,
                    POINTER(c_ulong),
                    POINTER(c_int),
                    POINTER(c_ulong),
                    POINTER(c_ulong),
                    POINTER(c_void_p),
                ],
            ),
            (
                "XGetGeometry",
                c_int,
                [
                    c_void_p,
                    c_ulong,
                    POINTER(c_ulong),
                    POINTER(c_int),
                    POINTER(c_int),
                    POINTER(c_uint),
                    POINTER(c_uint),
                    POINTER(c_uint),
                    POINTER(c_uint),
                ],
            ),
            (
                "XTranslateCoordinates",
                c_int,
                [c_void_p, c_ulong, c_ulong, c_int, c_int, POINTER(c_int), POINTER(c_int), POINTER(c_ulong)],
            ),
        ):
            function = getattr(self.library, name)
            function.restype = result_type
            function.argtypes = argument_types

        self.display = self.library.XOpenDisplay(None)
        if not self.display:
            raise RuntimeError("Could not connect to the X server")

        self.error_handler = XErrorHandler(
            lambda display, error: 0 if display == self.display else self.previous_error_handler(display, error)
        )
        self.previous_error_handler = self.library.XSetErrorHandler(self.error_handler)

        self.root_window = self.library.XDefaultRootWindow(self.display)
        self.atoms = {
            name: self.library.XInternAtom(self.display, name.encode(), False)
            for name in (*WATCHED_PROPERTY_NAMES, "_NET_WM_STATE_HIDDEN")
        }
        self.watched_atoms = {self.atoms[name] for name in WATCHED_PROPERTY_NAMES}
        self.library.XSelectInput(self.display, self.root_window, PROPERTY_CHANGE_MASK)

        self.update_timer = QTimer(self)
        self.update_timer.setSingleShot(True)
        self.update_timer.setInterval(UPDATE_DELAY_MILLISECONDS)
        self.update_timer.timeout.connect(self.changed.emit)

        self.socket_notifier = QSocketNotifier(
            self.library.XConnectionNumber(self.display), QSocketNotifier.Type.Read, self
        )
        self.socket_notifier.activated.connect(lambda *_: self.read_events())
        self.read_events()

    def read_events(self):
        event_buffer = (c_long * 24)()
        while self.library.XPending(self.display):
            self.library.XNextEvent(self.display, event_buffer)
            event = XEventHeader.from_buffer(event_buffer)
            window_moved = event.type in (DESTROY_NOTIFY, UNMAP_NOTIFY, MAP_NOTIFY, CONFIGURE_NOTIFY)
            property_changed = event.type == PROPERTY_NOTIFY and event.atom in self.watched_atoms
            if (window_moved or property_changed) and not self.update_timer.isActive():
                self.update_timer.start()

    def read_property(self, window, property_name):
        actual_type = c_ulong()
        actual_format = c_int()
        item_count = c_ulong()
        remaining_bytes = c_ulong()
        data = c_void_p()
        status = self.library.XGetWindowProperty(
            self.display,
            window,
            self.atoms[property_name],
            0,
            4096,
            False,
            ANY_PROPERTY_TYPE,
            byref(actual_type),
            byref(actual_format),
            byref(item_count),
            byref(remaining_bytes),
            byref(data),
        )
        if status != 0 or not data.value:
            return []

        values = []
        if actual_format.value == 32:
            values = [value & 0xFFFFFFFF for value in (c_ulong * item_count.value).from_address(data.value)]
        self.library.XFree(data)
        return values

    def covering_rectangles(self, own_window):
        stacked_windows = self.read_property(self.root_window, "_NET_CLIENT_LIST_STACKING")
        for window in stacked_windows:
            self.library.XSelectInput(self.display, window, STRUCTURE_NOTIFY_MASK | PROPERTY_CHANGE_MASK)

        current_desktop = self.read_property(self.root_window, "_NET_CURRENT_DESKTOP")
        rectangles = []
        own_origin = None
        for window in stacked_windows:
            window_desktop = self.read_property(window, "_NET_WM_DESKTOP")
            on_screen = self.atoms["_NET_WM_STATE_HIDDEN"] not in self.read_property(window, "_NET_WM_STATE") and (
                not window_desktop or window_desktop[0] == ALL_DESKTOPS or window_desktop == current_desktop
            )
            if window != own_window and (own_origin is None or not on_screen):
                continue
            if window == own_window and not on_screen:
                rectangles = None
                break

            left = c_int()
            top = c_int()
            child_window = c_ulong()
            self.library.XTranslateCoordinates(
                self.display, window, self.root_window, 0, 0, byref(left), byref(top), byref(child_window)
            )
            if window == own_window:
                own_origin = (left.value, top.value)
                continue

            opacity = self.read_property(window, "_NET_WM_WINDOW_OPACITY")
            if opacity and opacity[0] < FULLY_OPAQUE:
                continue

            geometry_root = c_ulong()
            relative_left = c_int()
            relative_top = c_int()
            width = c_uint()
            height = c_uint()
            border_width = c_uint()
            depth = c_uint()
            if not self.library.XGetGeometry(
                self.display,
                window,
                byref(geometry_root),
                byref(relative_left),
                byref(relative_top),
                byref(width),
                byref(height),
                byref(border_width),
                byref(depth),
            ):
                continue

            frame_left, frame_right, frame_top, frame_bottom = (
                self.read_property(window, "_NET_FRAME_EXTENTS") or (0, 0, 0, 0)
            )
            shadow_left, shadow_right, shadow_top, shadow_bottom = (
                self.read_property(window, "_GTK_FRAME_EXTENTS") or (0, 0, 0, 0)
            )
            rectangles.append(
                (
                    left.value - frame_left + shadow_left - own_origin[0],
                    top.value - frame_top + shadow_top - own_origin[1],
                    left.value + width.value + frame_right - shadow_right - own_origin[0],
                    top.value + height.value + frame_bottom - shadow_bottom - own_origin[1],
                )
            )

        self.read_events()
        return rectangles
