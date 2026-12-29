"""Global hotkeys: an X11 key grab, or the GlobalShortcuts portal on Wayland."""
import os
import struct
import threading
import time

from PySide6.QtCore import QObject, QSocketNotifier, Signal
from Xlib import X
from Xlib.display import Display
from Xlib.error import BadAccess, CatchError, DisplayError
from Xlib.ext import ge, xinput

from application_entry import APPLICATION_ID, install_application_entry

USES_PORTAL = os.environ.get("XDG_SESSION_TYPE") == "wayland"
KEY_NAMES = {"Space": "space", "PgUp": "Prior", "PgDown": "Next", "Ins": "Insert", "Del": "Delete", "Esc": "Escape",
             "Backspace": "BackSpace", "Enter": "KP_Enter", "Print": "Print", "+": "plus", "-": "minus", "=": "equal",
             ",": "comma", ".": "period", "/": "slash", ";": "semicolon", "'": "apostrophe", "`": "grave",
             "[": "bracketleft", "]": "bracketright", "\\": "backslash"}
NUMPAD_KEY_NAMES = {"+": "Add", "-": "Subtract", "*": "Multiply", "/": "Divide", ".": "Decimal", ",": "Separator",
                    "Enter": "Enter"}
MODIFIER_MASKS = {"Shift": X.ShiftMask, "Ctrl": X.ControlMask, "Alt": X.Mod1Mask, "Meta": X.Mod4Mask}
MODIFIER_MASK = sum(MODIFIER_MASKS.values())
NEW_ENTRY_WAIT_SECONDS = 1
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
    released = Signal(str)
    failed = Signal(str)

    def __init__(self):
        super().__init__()
        self.display = self.notifier = None
        self.script_ids = {}
        self.watched_inputs = set()
        self.held_script_ids = {}
        self.blocked_buttons = set()

    def bind(self, shortcuts):
        """shortcuts: [(script_id, name, sequence, input_code, blocks_input)]"""
        self.close()
        if not shortcuts:
            return
        try:
            self.display = Display()
        except DisplayError as error:
            self.failed.emit(f"Hotkeys: {error}")
            return

        self.script_ids = {}
        self.watched_inputs = set()
        self.held_script_ids = {}
        self.root_window = self.display.screen().root
        xinput.XIQueryVersion(
            display=self.display.display,
            opcode=self.display.display.get_extension_major(xinput.extname),
            major_version=2,
            minor_version=1,
        )
        raw_events_mask = (
            xinput.RawKeyPressMask | xinput.RawKeyReleaseMask | xinput.RawButtonPressMask | xinput.RawButtonReleaseMask
        )
        self.root_window.xinput_select_events([(xinput.AllMasterDevices, raw_events_mask)])

        for script_id, name, sequence, input_code, blocks_input in shortcuts:
            code, modifier_mask, *input_kind = input_code
            is_button = bool(input_kind)
            self.script_ids[is_button, code, modifier_mask] = script_id
            self.watched_inputs.add((is_button, code))
            if blocks_input and is_button:
                self.blocked_buttons.add(code)
            elif blocks_input:
                grab_error = CatchError(BadAccess)
                for locks in (0, 2, 16, 18):  # with Caps Lock and Num Lock on or off
                    self.root_window.grab_key(
                        code, modifier_mask | locks, False, X.GrabModeAsync, X.GrabModeAsync, onerror=grab_error
                    )
                self.display.sync()
                if grab_error.get_error():
                    self.failed.emit(f"Could not block {sequence} for {name}, another app is also using it.")

        if self.blocked_buttons and self.map_blocked_buttons(blocked=True) != X.MappingSuccess:
            self.failed.emit("Could not block the mouse button in other apps.")
        self.display.sync()
        self.notifier = QSocketNotifier(self.display.fileno(), QSocketNotifier.Type.Read, self)
        self.notifier.activated.connect(self.read_events)
        self.read_events()

    def map_blocked_buttons(self, blocked):
        button_mapping = list(self.display.get_pointer_mapping())
        for button in self.blocked_buttons:
            if button <= len(button_mapping):
                button_mapping[button - 1] = 0 if blocked else button
        return self.display.set_pointer_mapping(button_mapping)

    def read_events(self):
        while self.display and self.display.pending_events():
            event = self.display.next_event()
            if event.type == X.KeyPress:
                self.display.ungrab_keyboard(X.CurrentTime)
                self.display.flush()
                continue
            if event.type != ge.GenericEventCode:
                continue

            is_press = event.evtype in (xinput.RawKeyPress, xinput.RawButtonPress)
            is_release = event.evtype in (xinput.RawKeyRelease, xinput.RawButtonRelease)
            if not is_press and not is_release:
                continue

            is_button = event.evtype in (xinput.RawButtonPress, xinput.RawButtonRelease)
            _, _, code = struct.unpack_from("=HII", event.data)
            pressed_input = (is_button, code)
            if is_release:
                script_id = self.held_script_ids.pop(pressed_input, None)
                if script_id:
                    self.released.emit(script_id)
            elif pressed_input in self.watched_inputs and pressed_input not in self.held_script_ids:
                modifier_mask = self.root_window.query_pointer().mask & MODIFIER_MASK
                script_id = self.script_ids.get((is_button, code, modifier_mask))
                self.held_script_ids[pressed_input] = script_id
                if script_id:
                    self.activated.emit(script_id)

    def close(self):
        if self.notifier:
            self.notifier.setEnabled(False)
            self.notifier.deleteLater()
        if self.display:
            if self.blocked_buttons:
                self.map_blocked_buttons(blocked=False)
                self.blocked_buttons.clear()
            self.display.close()  # also releases the grabs
        self.display = self.notifier = None


class PortalHotkeys(QObject):
    activated = Signal(str)
    released = Signal(str)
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
            entry_changed = install_application_entry()
            connection = self.connection = open_dbus_connection()
            portal = DBusAddress("/org/freedesktop/portal/desktop", "org.freedesktop.portal.Desktop",
                                 "org.freedesktop.portal.GlobalShortcuts")
            for interface in ("Request", "GlobalShortcuts"):
                rule = MatchRule(type="signal", interface=f"org.freedesktop.portal.{interface}")
                connection.send_and_get_reply(message_bus.AddMatch(rule))
        except Exception as error:
            self.failed.emit(f"Hotkeys unavailable: {error}")
            return

        def listen():
            session = None
            script_ids = {}
            try:
                if entry_changed:
                    time.sleep(NEW_ENTRY_WAIT_SECONDS)
                registry = DBusAddress("/org/freedesktop/portal/desktop", "org.freedesktop.portal.Desktop",
                                       "org.freedesktop.host.portal.Registry")
                registration = connection.send_and_get_reply(
                    new_method_call(registry, "Register", "sa{sv}", (APPLICATION_ID, {})))
                if registration.header.message_type.name == "error":
                    print(f"PipeMixer could not register its ID: {registration.body}")

                options = {"handle_token": ("s", "pipemixer_create"), "session_handle_token": ("s", "pipemixer")}
                connection.send(new_method_call(portal, "CreateSession", "a{sv}", (options,)))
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
                            for script_id, name, sequence, *_ in shortcuts:
                                modifiers, key = parse(sequence)
                                trigger = "+".join([*(PORTAL_MODIFIERS[modifier] for modifier in modifiers), key])
                                shortcut_id = f"{script_id}_{trigger}"
                                script_ids[shortcut_id] = script_id
                                entries.append(
                                    (shortcut_id, {"description": ("s", name), "preferred_trigger": ("s", trigger)})
                                )
                            connection.send(new_method_call(
                                portal, "BindShortcuts", "oa(sa{sv})sa{sv}",
                                (session, entries, "", {"handle_token": ("s", "pipemixer_bind")})))
                    elif member == "Activated" and body[0] == session:
                        self.activated.emit(script_ids[body[1]])
                    elif member == "Deactivated" and body[0] == session:
                        self.released.emit(script_ids[body[1]])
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
    return PortalHotkeys() if USES_PORTAL else X11Hotkeys()