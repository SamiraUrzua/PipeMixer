from pathlib import Path

from PySide6.QtCore import QEvent, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QMessageBox, QPlainTextEdit, QPushButton,
                               QSplitter, QVBoxLayout, QWidget)

from filters_window import SECTION_GAP
from hotkeys import MODIFIER_MASK, MODIFIER_MASKS, USES_PORTAL
from script_editor import ScriptEditor
from script_engine import ScriptError, syntax_error
from store import MAXIMUM_NAME_LENGTH, SCRIPT_FILE_SUFFIX, SCRIPTS_DIRECTORY, read_script_file, script_file_content, write_file

SCRIPT_FILE_FILTER = f"Lua scripts (*{SCRIPT_FILE_SUFFIX})"
MODIFIER_KEYS = (
    Qt.Key.Key_Shift, Qt.Key.Key_Control, Qt.Key.Key_Alt, Qt.Key.Key_AltGr, Qt.Key.Key_Meta,
    Qt.Key.Key_Super_L, Qt.Key.Key_Super_R,
)
QT_MODIFIERS = {
    "Shift": Qt.KeyboardModifier.ShiftModifier, "Ctrl": Qt.KeyboardModifier.ControlModifier,
    "Alt": Qt.KeyboardModifier.AltModifier, "Meta": Qt.KeyboardModifier.MetaModifier,
}
FIRST_SIDE_BUTTON = 8


class HotkeyEdit(QLineEdit):
    recorded = Signal(str, object)
    recording_changed = Signal(bool)
    recording = False
    has_recorded = False

    def __init__(self):
        super().__init__()
        self.setReadOnly(True)
        self.setPlaceholderText("Click and press a hotkey")

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.recording = True
        self.has_recorded = False
        self.recording_changed.emit(True)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.recording = False
        self.recording_changed.emit(False)

    def event(self, event):
        event_type = event.type()
        if event_type == QEvent.Type.ShortcutOverride:
            event.accept()
            return True

        if event_type == QEvent.Type.KeyPress:
            if event.key() not in MODIFIER_KEYS and not event.isAutoRepeat():
                keycode = event.nativeScanCode()
                hotkey = QKeySequence(event.keyCombination()).toString()
                self.has_recorded = True
                self.recorded.emit(
                    hotkey if hotkey.isprintable() and hotkey else f"Key {keycode}",
                    [keycode, event.nativeModifiers() & MODIFIER_MASK],
                )
            return True

        if event_type == QEvent.Type.KeyRelease:
            if self.has_recorded and not event.isAutoRepeat():
                self.clearFocus()
            return True

        is_mouse_press = event_type in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick)
        if self.recording and not USES_PORTAL and (is_mouse_press or event_type == QEvent.Type.MouseButtonRelease):
            button = event.button().value.bit_length() + 4
            if button >= FIRST_SIDE_BUTTON:
                if is_mouse_press:
                    held_modifiers = [name for name, modifier in QT_MODIFIERS.items() if event.modifiers() & modifier]
                    modifier_mask = sum(MODIFIER_MASKS[name] for name in held_modifiers)
                    self.has_recorded = True
                    self.recorded.emit(
                        "+".join([*held_modifiers, f"Mouse {button}"]), [button, modifier_mask, "button"]
                    )
                elif self.has_recorded:
                    self.clearFocus()
                return True

        return super().event(event)


class ImportDialog(QDialog):
    def __init__(self, name, code, parent):
        super().__init__(parent)
        self.setWindowTitle("Import script")
        self.resize(620, 480)
        explanation = QLabel(
            f"Import \u201c{name}\u201d?\n\nIt can change your volumes, filters and connections, and turn your mic on. "
            "It cannot access your files, run programs or use the internet."
        )
        explanation.setTextFormat(Qt.TextFormat.PlainText)
        explanation.setWordWrap(True)
        code_view = QPlainTextEdit()
        code_view.setObjectName("codeEditor")
        code_view.setPlainText(code)
        code_view.setReadOnly(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton("Import", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(explanation)
        layout.addWidget(code_view, 1)
        layout.addWidget(buttons)


class ScriptsWindow(QWidget):
    def __init__(self, manager, runner, bind_hotkeys):
        super().__init__()
        self.setObjectName("secondaryWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self).activated.connect(self.close)
        self.bind_hotkeys = bind_hotkeys
        self.store = manager.store
        self.runner = runner
        self.held_script_id = None
        self.setWindowTitle("Scripts and hotkeys")
        self.resize(940, 760)

        layout = QVBoxLayout(self)
        scripts_pane, editor_pane = QFrame(), QFrame()
        for pane in (scripts_pane, editor_pane):
            pane.setObjectName("section")
        scripts_layout = QVBoxLayout(scripts_pane)
        right_column = QVBoxLayout(editor_pane)

        self.script_list = QListWidget()
        delete_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Delete), self.script_list)
        delete_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        delete_shortcut.activated.connect(self.delete_script)
        scripts_layout.addWidget(self.script_list, 1)
        for text, handler in (
            ("New script", self.add_script),
            ("Delete script", self.delete_script),
            ("Import\u2026", self.import_script),
            ("Export\u2026", self.export_script),
            ("Open folder", self.open_scripts_folder),
        ):
            button = QPushButton(text)
            button.clicked.connect(lambda _, handler=handler: handler())
            scripts_layout.addWidget(button)

        main_splitter = QSplitter(Qt.Orientation.Horizontal)
        main_splitter.addWidget(scripts_pane)
        main_splitter.addWidget(editor_pane)
        main_splitter.setStretchFactor(0, 0)
        main_splitter.setStretchFactor(1, 1)
        main_splitter.setSizes([300, 640])
        main_splitter.setChildrenCollapsible(False)
        main_splitter.setHandleWidth(SECTION_GAP)
        layout.addWidget(main_splitter, 1)

        self.name_edit = QLineEdit()
        self.name_edit.setMaxLength(MAXIMUM_NAME_LENGTH)
        self.name_edit.setPlaceholderText("Name")
        self.name_edit.editingFinished.connect(self.rename_script)
        self.hotkey_edit = HotkeyEdit()
        self.hotkey_edit.recorded.connect(self.set_hotkey)
        self.hotkey_edit.recording_changed.connect(bind_hotkeys)
        self.clear_hotkey_button = QPushButton("\u2715")
        self.clear_hotkey_button.setProperty("role", "icon")
        self.clear_hotkey_button.setAccessibleName("Clear hotkey")
        self.clear_hotkey_button.setToolTip("Clear hotkey")
        self.clear_hotkey_button.clicked.connect(lambda: self.set_hotkey("", None))
        self.block_checkbox = QCheckBox("Block in other apps")
        self.block_checkbox.setToolTip("When off, other apps also receive the key or mouse button")
        self.block_checkbox.setVisible(not USES_PORTAL)
        self.block_checkbox.clicked.connect(self.change_blocking)
        hotkey_row = QHBoxLayout()
        hotkey_row.addWidget(self.hotkey_edit, 1)
        hotkey_row.addWidget(self.clear_hotkey_button)
        hotkey_row.addWidget(self.block_checkbox)
        self.release_box = QComboBox()
        self.release_box.addItem("Releasing cancels the remaining press steps", False)
        self.release_box.addItem("Releasing waits for the press steps to finish", True)
        self.release_box.activated.connect(self.change_release_mode)
        self.script_editor = ScriptEditor(manager, self.save_script)
        self.add_line_button = QPushButton("+ Add line")
        self.add_line_button.clicked.connect(lambda: self.script_editor.add_line())
        self.simple_checkbox = QCheckBox("Simple mode")
        self.simple_checkbox.setChecked(self.script_editor.is_simple)
        self.simple_checkbox.toggled.connect(self.script_editor.set_simple)
        editor_row = QHBoxLayout()
        editor_row.addWidget(self.add_line_button)
        editor_row.addWidget(self.simple_checkbox)
        editor_row.addStretch()
        self.message_label = QLabel()
        self.message_label.setObjectName("scriptMessage")
        self.message_label.setTextFormat(Qt.TextFormat.PlainText)
        self.message_label.setWordWrap(True)
        self.message_label.hide()
        self.run_button, self.stop_button = QPushButton("Run"), QPushButton("Stop")
        self.run_button.setProperty("role", "primary")
        self.run_button.setToolTip("Acts like the hotkey: hold it to keep the script held")
        self.run_button.pressed.connect(self.run_script)
        self.run_button.released.connect(self.release_script)
        self.stop_button.clicked.connect(self.stop_script)
        run_row = QHBoxLayout()
        run_row.addWidget(self.run_button)
        run_row.addWidget(self.stop_button)
        run_row.addWidget(self.message_label, 1)
        run_row.addStretch()
        right_column.addWidget(self.name_edit)
        right_column.addLayout(hotkey_row)
        right_column.addWidget(self.release_box)
        right_column.addLayout(editor_row)
        right_column.addWidget(self.script_editor, 1)
        right_column.addLayout(run_row)

        self.script_list.addItems([script["name"] for script in self.store.scripts])
        self.show_script_labels()
        self.script_list.setCurrentRow(0)
        self.script_list.currentRowChanged.connect(self.show_script)
        self.show_script()
        runner.message.connect(self.show_script_message)

    def closeEvent(self, event):
        super().closeEvent(event)
        self.release_script()
        self.script_editor.save()
        was_recording = self.hotkey_edit.recording
        self.script_list.setFocus()
        if not was_recording:
            self.bind_hotkeys(False)

    def current_script(self):
        row = self.script_list.currentRow()
        return self.store.scripts[row] if 0 <= row < len(self.store.scripts) else None

    def show_script_labels(self):
        for row, script in enumerate(self.store.scripts):
            hotkey_note = f"  ({script['hotkey']})" if script["hotkey"] else ""
            self.script_list.item(row).setText(f"{script['name']}{hotkey_note}")

    def add_script(self):
        self.script_editor.save()
        self.store.add_script()
        self.show_new_script()

    def show_new_script(self):
        self.script_list.addItem(self.store.scripts[-1]["name"])
        self.script_list.setCurrentRow(len(self.store.scripts) - 1)

    def delete_script(self):
        script = self.current_script()
        if not script:
            return

        answer = QMessageBox.question(
            self, "Delete script", f"Delete the script \u201c{script['name']}\u201d?\n\nThis cannot be undone."
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        self.script_editor.load(None)
        self.runner.unload(script["id"])
        self.store.remove_script(script)
        self.script_list.takeItem(self.script_list.currentRow())
        self.show_script()
        self.bind_hotkeys(False)

    def import_script(self):
        file_path, _ = QFileDialog.getOpenFileName(self, "Import script", str(Path.home()), SCRIPT_FILE_FILTER)
        if not file_path:
            return

        try:
            name = Path(file_path).stem
            code, release_waits = read_script_file(Path(file_path))
            error = syntax_error(code)
            if error is not None:
                raise error
        except (OSError, ValueError, ScriptError) as error:
            QMessageBox.warning(self, "Import script", f"Could not import the script: {error}")
            return

        if ImportDialog(name, code, self).exec():
            self.script_editor.save()
            self.store.add_script(name, code, release_waits)
            self.show_new_script()

    def export_script(self):
        self.script_editor.save()
        script = self.current_script()
        if not script:
            return

        suggested_path = Path.home() / f"{script['name']}{SCRIPT_FILE_SUFFIX}"
        file_path, _ = QFileDialog.getSaveFileName(self, "Export script", str(suggested_path), SCRIPT_FILE_FILTER)
        if not file_path:
            return

        try:
            write_file(Path(file_path), script_file_content(script["code"], script["release_waits"]))
        except OSError as error:
            QMessageBox.warning(self, "Export script", f"Could not export the script: {error}")

    def open_scripts_folder(self):
        self.script_editor.save()
        SCRIPTS_DIRECTORY.mkdir(parents=True, exist_ok=True)
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(SCRIPTS_DIRECTORY))):
            QMessageBox.warning(self, "Open folder", f"Could not open {SCRIPTS_DIRECTORY}")

    def show_script(self):
        self.script_editor.save()
        script = self.current_script()
        for widget in (
            self.name_edit, self.hotkey_edit, self.clear_hotkey_button, self.block_checkbox, self.release_box,
            self.script_editor, self.add_line_button, self.run_button, self.stop_button
        ):
            widget.setEnabled(script is not None)
        self.name_edit.setText(script["name"] if script else "")
        self.hotkey_edit.setText(script["hotkey"] if script else "")
        self.block_checkbox.setChecked(script["blocks_input"] if script else True)
        self.release_box.setCurrentIndex(1 if script and script["release_waits"] else 0)
        self.script_editor.load(script)
        self.reload_script()

    def reload_script(self):
        script = self.current_script()
        error = None
        has_both_functions = False
        if script:
            try:
                lua_script = self.runner.load(script["id"])
                has_both_functions = lua_script.has_function("pressed") and lua_script.has_function("released")
            except ScriptError as script_error:
                error = script_error

        self.show_message(str(error) if error else "")
        self.release_box.setVisible(has_both_functions)
        self.script_editor.show_error(error.line if error else None)

    def save_script(self, script_id, code):
        self.runner.unload(script_id)
        self.store.update_script(script_id, code=code)
        self.reload_script()

    def show_message(self, text):
        self.message_label.setText(text)
        self.message_label.setVisible(bool(text))

    def show_script_message(self, script_id, text):
        script = self.current_script()
        if script and script["id"] == script_id:
            self.show_message(text)

    def run_script(self):
        self.script_editor.save()
        script = self.current_script()
        if script:
            self.show_message("")
            self.held_script_id = script["id"]
            self.runner.press(script["id"])

    def release_script(self):
        script_id, self.held_script_id = self.held_script_id, None
        if script_id is not None:
            self.runner.release(script_id)

    def stop_script(self):
        script = self.current_script()
        if script:
            self.runner.stop(script["id"])

    def rename_script(self):
        script = self.current_script()
        if not script or self.name_edit.text().strip() == script["name"]:
            return

        try:
            self.store.rename_script(script, self.name_edit.text())
        except OSError as error:
            self.show_message(f"Could not rename the script: {error}")
        self.name_edit.setText(script["name"])
        self.show_script_labels()

    def set_hotkey(self, hotkey, key_code):
        script = self.current_script()
        if not script:
            return
        previous_owners = [
            other_script["name"] for other_script in self.store.scripts
            if key_code and other_script is not script and other_script["hotkey_code"] == key_code
        ]
        self.store.update_script(script["id"], hotkey=hotkey, hotkey_code=key_code)
        self.show_script_labels()
        if previous_owners:
            self.show_message(f"{hotkey} was removed from \u201c{', '.join(previous_owners)}\u201d")
        self.hotkey_edit.setText(hotkey)
        if not self.hotkey_edit.recording:
            self.bind_hotkeys(False)

    def change_blocking(self, blocks_input):
        if self.current_script():
            self.store.update_script(self.current_script()["id"], blocks_input=blocks_input)
            self.bind_hotkeys(False)

    def change_release_mode(self):
        if self.current_script():
            self.store.update_script(self.current_script()["id"], release_waits=self.release_box.currentData())