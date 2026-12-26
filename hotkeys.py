"""Global hotkeys: an X11 key grab, or the GlobalShortcuts portal on Wayland."""
import os
import threading

from PySide6.QtCore import QObject, QSocketNotifier, Signal
from Xlib import XK, X
from Xlib.display import Display
from Xlib.error import BadAccess, CatchError, DisplayError

KEY_NAMES = {"Space": "space", "PgUp": "Prior", "PgDown": "Next", "Ins": "Insert", "Del": "Delete", "Esc": "Escape",
             "Backspace": "BackSpace", "Enter": "KP_Enter", "Print": "Print", "+": "plus", "-": "minus", "=": "equal",
             ",": "comma", ".": "period", "/": "slash", ";": "semicolon", "'": "apostrophe", "`": "grave",
             "[": "bracketleft", "]": "bracketright", "\\": "backslash"}
NUMPAD_KEY_NAMES = {"+": "Add", "-": "Subtract", "*": "Multiply", "/": "Divide", ".": "Decimal", ",": "Separator",
                    "Enter": "Enter"}
X_MODIFIERS = {"Shift": X.ShiftMask, "Ctrl": X.ControlMask, "Alt": X.Mod1Mask, "Meta": X.Mod4Mask}
PORTAL_MODIFIERS = {"Shift": "SHIFT", "Ctrl": "CTRL", "Alt": "ALT", "Meta": "LOGO"}


def parse(sequence):
    modifiers_text, _, key_start = sequence[:-1].rpartition("+")
    key = key_start + sequence[-1]
    modifiers = modifiers_text.split("+") if modifiers_text else []
    if "Num" in modifiers:
        modifiers.remove("Num")
        return modifiers, "KP_" + NUMPAD_KEY_NAMES.get(key, KEY_NAMES.get(key, key))
    return modifiers, KEY_NAMES.get(key, key.lower() if len(key) == 1 else key)


class X11Hotkeys(QObject):
    activated = Signal(str)
    failed = Signal(str)

    def __init__(self):
        super().__init__()
        self.display = self.notifier = None
        self.script_ids = {}
        self.held_keycodes = set()

    def bind(self, shortcuts):
        """shortcuts: [(script_id, name, sequence)]"""
        self.close()
        if not shortcuts:
            return
        try:
            self.display = Display()
        except DisplayError as error:
            self.failed.emit(f"Hotkeys: {error}")
            return

        self.script_ids = {}
        self.held_keycodes = set()
        root_window = self.display.screen().root
        for script_id, name, sequence in shortcuts:
            modifiers, key = parse(sequence)
            keysym = ord(key) if len(key) == 1 else XK.string_to_keysym(key)
            keycode, column = next(iter(self.display.keysym_to_keycodes(keysym)), (0, 0)) if keysym else (0, 0)
            modifier_mask = sum(X_MODIFIERS.get(modifier, 0) for modifier in modifiers)
            if column % 2 and not key.startswith("KP_"):
                modifier_mask |= X.ShiftMask

            grab_error = CatchError(BadAccess)
            if keycode:
                for locks in (0, 2, 16, 18):  # with Caps Lock and Num Lock on or off
                    root_window.grab_key(
                        keycode, modifier_mask | locks, False, X.GrabModeAsync, X.GrabModeAsync, onerror=grab_error
                    )
                self.display.sync()
            if not keycode or grab_error.get_error():
                self.failed.emit(f"Could not assign {sequence} to {name}. It may be in use.")
            else:
                self.script_ids[keycode, modifier_mask] = script_id

        self.notifier = QSocketNotifier(self.display.fileno(), QSocketNotifier.Type.Read, self)
        self.notifier.activated.connect(self.read_events)
        self.read_events()

    def read_events(self):
        while self.display and self.display.pending_events():
            event = self.display.next_event()
            if event.type not in (X.KeyPress, X.KeyRelease):
                continue

            keycode = event.detail
            if event.type == X.KeyRelease:
                still_pressed = self.display.query_keymap()[keycode // 8] >> keycode % 8 & 1
                if not still_pressed:
                    self.held_keycodes.discard(keycode)
            elif keycode not in self.held_keycodes:
                self.held_keycodes.add(keycode)
                script_id = self.script_ids.get((keycode, event.state & sum(X_MODIFIERS.values())))
                if script_id:
                    self.activated.emit(script_id)

    def close(self):
        if self.notifier:
            self.notifier.setEnabled(False)
            self.notifier.deleteLater()
        if self.display:
            self.display.close()  # also releases the grabs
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
                            entries = []
                            for script_id, name, sequence in shortcuts:
                                modifiers, key = parse(sequence)
                                trigger = "+".join([*(PORTAL_MODIFIERS[modifier] for modifier in modifiers), key])
                                entries.append(
                                    (script_id, {"description": ("s", name), "preferred_trigger": ("s", trigger)})
                                )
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