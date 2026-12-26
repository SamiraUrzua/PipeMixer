"""Global hotkeys: an X11 key grab, or the GlobalShortcuts portal on Wayland."""
import ctypes
import ctypes.util
import os
import threading

from PySide6.QtCore import QObject, QSocketNotifier, Signal

NAMES = {"Space": "space", "PgUp": "Prior", "PgDown": "Next", "Ins": "Insert", "Del": "Delete", "Esc": "Escape",
         "Backspace": "BackSpace", "Enter": "KP_Enter", "Print": "Print", "-": "minus", "=": "equal",
         ",": "comma", ".": "period", "/": "slash", ";": "semicolon", "'": "apostrophe", "`": "grave",
         "[": "bracketleft", "]": "bracketright", "\\": "backslash"}
X_MODIFIERS = {"Shift": 1, "Ctrl": 4, "Alt": 8, "Meta": 64}
PORTAL_MODIFIERS = {"Shift": "SHIFT", "Ctrl": "CTRL", "Alt": "ALT", "Meta": "LOGO"}


def parse(sequence):
    *modifiers, key = sequence.split("+")
    return modifiers, NAMES.get(key, key.lower() if len(key) == 1 else key)


class KeyEvent(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong), ("send_event", ctypes.c_int),
                ("display", ctypes.c_void_p), ("window", ctypes.c_ulong), ("root", ctypes.c_ulong),
                ("subwindow", ctypes.c_ulong), ("time", ctypes.c_ulong), ("x", ctypes.c_int), ("y", ctypes.c_int),
                ("x_root", ctypes.c_int), ("y_root", ctypes.c_int), ("state", ctypes.c_uint),
                ("keycode", ctypes.c_uint)]


class Event(ctypes.Union):
    _fields_ = [("key", KeyEvent), ("padding", ctypes.c_long * 24)]


ErrorHandler = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)


class X11Hotkeys(QObject):
    activated = Signal(str)
    failed = Signal(str)

    def __init__(self):
        super().__init__()
        self.display = self.notifier = None

    def bind(self, shortcuts):
        """shortcuts: [(script_id, name, sequence)]"""
        self.close()
        if not shortcuts:
            return
        x = self.x = ctypes.CDLL(ctypes.util.find_library("X11"))
        x.XOpenDisplay.restype = ctypes.c_void_p
        x.XStringToKeysym.restype = ctypes.c_ulong
        x.XDefaultRootWindow.restype = ctypes.c_ulong
        x.XDefaultRootWindow.argtypes = x.XPending.argtypes = x.XConnectionNumber.argtypes = [ctypes.c_void_p]
        x.XCloseDisplay.argtypes = [ctypes.c_void_p]
        x.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x.XKeysymToKeycode.restype = ctypes.c_ubyte
        x.XGrabKey.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_ulong,
                               ctypes.c_int, ctypes.c_int, ctypes.c_int]
        x.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        x.XkbSetDetectableAutoRepeat.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        x.XSetErrorHandler.argtypes = [ctypes.c_void_p]
        x.XSetErrorHandler.restype = ctypes.c_void_p
        self.display = x.XOpenDisplay(None)
        if not self.display:
            self.failed.emit("Hotkeys: cannot open the X display.")
            return
        x.XkbSetDetectableAutoRepeat(self.display, 1, None)
        self.keys, self.held = {}, set()
        errors = []
        # Without a handler, a key already taken by another app would end PipeMixer
        handler = ErrorHandler(lambda *_: errors.append(1) or 0)
        previous = x.XSetErrorHandler(ctypes.cast(handler, ctypes.c_void_p))
        root = x.XDefaultRootWindow(self.display)
        for script_id, name, sequence in shortcuts:
            modifiers, key = parse(sequence)
            code = x.XKeysymToKeycode(self.display, x.XStringToKeysym(key.encode()))
            mask = sum(X_MODIFIERS.get(m, 0) for m in modifiers)
            errors.clear()
            if code:
                for locks in (0, 2, 16, 18):  # with Caps Lock and Num Lock on or off
                    x.XGrabKey(self.display, code, mask | locks, root, 0, 1, 1)
                x.XSync(self.display, 0)
            if not code or errors:
                self.failed.emit(f"Could not assign {sequence} to {name}. It may be in use.")
            else:
                self.keys[code, mask] = script_id
        x.XSetErrorHandler(previous)
        self.notifier = QSocketNotifier(x.XConnectionNumber(self.display), QSocketNotifier.Type.Read, self)
        self.notifier.activated.connect(self.read)

    def read(self):
        event = Event()
        while self.display and self.x.XPending(self.display):
            self.x.XNextEvent(self.display, ctypes.byref(event))
            code = event.key.keycode
            if event.key.type == 3:  # release
                self.held.discard(code)
            elif event.key.type == 2 and code not in self.held:
                self.held.add(code)
                script_id = self.keys.get((code, event.key.state & 77))
                if script_id:
                    self.activated.emit(script_id)

    def close(self):
        if self.notifier:
            self.notifier.setEnabled(False)
            self.notifier.deleteLater()
        if self.display:
            self.x.XCloseDisplay(self.display)  # also releases the grabs
        self.display = self.notifier = None


class PortalHotkeys(QObject):
    activated = Signal(str)
    failed = Signal(str)
    connection = None

    def bind(self, shortcuts):
        self.close()
        if not shortcuts:
            return
        try:
            from jeepney import DBusAddress, MatchRule, new_method_call
            from jeepney.bus_messages import message_bus
            from jeepney.io.blocking import open_dbus_connection
            connection = self.connection = open_dbus_connection()
            portal = DBusAddress("/org/freedesktop/portal/desktop", "org.freedesktop.portal.Desktop",
                                 "org.freedesktop.portal.GlobalShortcuts")
            for interface in ("Request", "GlobalShortcuts"):
                rule = MatchRule(type="signal", interface=f"org.freedesktop.portal.{interface}")
                connection.send_and_get_reply(message_bus.AddMatch(rule))
            options = {"handle_token": ("s", "pipemixer_create"), "session_handle_token": ("s", "pipemixer")}
            connection.send(new_method_call(portal, "CreateSession", "a{sv}", (options,)))
        except Exception as error:
            self.failed.emit(f"Hotkeys unavailable: {error}")
            return

        def listen():
            session = None
            try:
                while True:
                    message = connection.receive()
                    fields, body = message.header.fields, message.body
                    member = fields.get(3)  # header field 3 is the member name
                    if message.header.message_type.name == "error":
                        raise RuntimeError(body[0] if body else "portal error")
                    if member == "Response":
                        if body[0]:
                            raise RuntimeError("the request was refused")
                        if session is None:
                            session = body[1]["session_handle"][1]
                            entries = [(script_id, {
                                "description": ("s", name),
                                "preferred_trigger": ("s", "+".join(
                                    [PORTAL_MODIFIERS[m] for m in parse(sequence)[0]] + [parse(sequence)[1]])),
                            }) for script_id, name, sequence in shortcuts]
                            connection.send(new_method_call(
                                portal, "BindShortcuts", "oa(sa{sv})sa{sv}",
                                (session, entries, "", {"handle_token": ("s", "pipemixer_bind")})))
                    elif member == "Activated" and body[0] == session:
                        self.activated.emit(body[1])
            except Exception as error:
                if self.connection is connection:  # not closed on purpose
                    self.failed.emit(f"Hotkeys unavailable: {error}")

        threading.Thread(target=listen, daemon=True).start()

    def close(self):
        connection, self.connection = self.connection, None
        if connection:
            try:
                connection.sock.shutdown(2)
                connection.close()
            except OSError:
                pass


def create():
    return PortalHotkeys() if os.environ.get("XDG_SESSION_TYPE") == "wayland" else X11Hotkeys()
