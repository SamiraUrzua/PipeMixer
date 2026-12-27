from pathlib import Path

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout, QWidget)

import filters
from hotkeys import MODIFIER_MASK, MODIFIER_MASKS, USES_PORTAL
from script_actions import DEFAULT_DEVICES, DEFAULT_SPEAKERS, SCRIPT_ACTIONS, create_action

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


class ActionDialog(QDialog):
    def __init__(self, store, action, parent):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle("Step")
        self.setMinimumWidth(380)
        self.form = QFormLayout(self)
        self.value_scale = 1
        self.kind_box, self.device_box, self.target_box, self.control_box, self.mode_box = (
            QComboBox() for _ in range(5)
        )
        self.default_box = QComboBox()
        for default_device, label in DEFAULT_DEVICES.items():
            self.default_box.addItem(label, default_device)
        self.value_field, self.duration_field = QDoubleSpinBox(), QDoubleSpinBox()
        self.duration_field.setRange(0, 3600)
        self.duration_field.setSuffix(" s")
        self.path_field = QLineEdit()
        self.path_field.setReadOnly(True)
        self.path_field.setPlaceholderText("No file chosen")
        choose_button = QPushButton("Choose\u2026")
        choose_button.setAutoDefault(False)
        choose_button.clicked.connect(self.choose_sound)
        sound_row = QWidget()
        sound_layout = QHBoxLayout(sound_row)
        sound_layout.setContentsMargins(0, 0, 0, 0)
        sound_layout.addWidget(self.path_field, 1)
        sound_layout.addWidget(choose_button)
        self.outputs_list = QListWidget()
        self.outputs_list.setMaximumHeight(160)
        output_names = {output_id: output["display_name"] for output_id, output in store.outputs.items()}
        for output_id, output_name in {DEFAULT_SPEAKERS: DEFAULT_DEVICES[DEFAULT_SPEAKERS], **output_names}.items():
            list_item = QListWidgetItem(output_name)
            list_item.setData(Qt.ItemDataRole.UserRole, output_id)
            list_item.setFlags(list_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            is_chosen = bool(action) and output_id in action.get("outputs", [])
            list_item.setCheckState(Qt.CheckState.Checked if is_chosen else Qt.CheckState.Unchecked)
            self.outputs_list.addItem(list_item)
        self.wait_box = QCheckBox("Wait until it ends before the next step")
        self.form.addRow("Action", self.kind_box)
        self.field_widgets = {}
        for field, label, widget in (("default", "Set", self.default_box),
                                     ("device", "Device", self.device_box), ("target", "Target", self.target_box),
                                     ("control", "Setting", self.control_box), ("mode", "Do", self.mode_box),
                                     ("sound", "Sound", sound_row), ("outputs", "Outputs", self.outputs_list),
                                     ("value", "Value", self.value_field),
                                     ("duration", "Duration", self.duration_field), ("wait", "", self.wait_box)):
            self.form.addRow(label, widget)
            self.field_widgets[field] = widget
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.form.addRow(self.buttons)
        for kind, action_class in SCRIPT_ACTIONS.items():
            self.kind_box.addItem(action_class.label, kind)
        self.kind_box.currentIndexChanged.connect(self.fill)
        self.default_box.currentIndexChanged.connect(self.fill)
        self.device_box.currentIndexChanged.connect(self.fill_targets)
        self.target_box.currentIndexChanged.connect(self.fill_controls)
        self.control_box.currentIndexChanged.connect(self.fill_value)
        self.outputs_list.itemChanged.connect(self.update_ok_button)
        if action:
            self.kind_box.setCurrentIndex(self.kind_box.findData(action["type"]))
        self.fill()
        if action:
            if "default" in self.action_class.fields and action["item"] in store.items:
                default_device = self.action_class.default_device_for(store, action["item"])
                self.default_box.setCurrentIndex(self.default_box.findData(default_device))
            for combo_box, key in ((self.device_box, "item"), (self.target_box, self.action_class.target_key),
                                   (self.control_box, "control"), (self.mode_box, "mode")):
                combo_box.setCurrentIndex(combo_box.findData(action.get(key)))
            self.value_field.setValue(action.get("value", 0) * self.value_scale)
            self.duration_field.setValue(action.get("duration", 1))
            self.path_field.setText(action.get("path", ""))
            self.wait_box.setChecked(action.get("wait", False))
            self.update_ok_button()

    @property
    def action_class(self):
        return SCRIPT_ACTIONS[self.kind_box.currentData()]

    def fill(self):
        action_class = self.action_class
        self.device_box.blockSignals(True)
        self.device_box.clear()
        for default_device in action_class.default_devices:
            self.device_box.addItem(DEFAULT_DEVICES[default_device], default_device)
        for item_id, item in self.store.items.items():
            if not action_class.supports_item(self.store, item_id):
                continue
            if "default" in action_class.fields:
                if action_class.default_device_for(self.store, item_id) != self.default_box.currentData():
                    continue
            self.device_box.addItem(item["display_name"], item_id)
        self.device_box.blockSignals(False)
        self.mode_box.clear()
        for mode, label in action_class.mode_labels.items():
            self.mode_box.addItem(label, mode)
        self.value_scale = 1
        self.value_field.setDecimals(2)
        self.value_field.setSingleStep(1)
        self.value_field.setRange(0, action_class.value_maximum)
        self.value_field.setSuffix(action_class.value_suffix)
        self.value_field.setValue(action_class.default_value)
        self.duration_field.setValue(action_class.default_duration)
        for field, widget in self.field_widgets.items():
            self.form.setRowVisible(widget, field in action_class.fields)
        self.fill_targets()
        self.adjustSize()

    def fill_targets(self):
        item_id = self.device_box.currentData()
        self.target_box.blockSignals(True)
        self.target_box.clear()
        if item_id:
            for label, target_id in self.action_class.available_targets(self.store, item_id):
                self.target_box.addItem(label, target_id)
        self.target_box.blockSignals(False)
        self.fill_controls()

    def fill_controls(self):
        self.control_box.blockSignals(True)
        self.control_box.clear()
        if "control" in self.action_class.fields and self.target_box.currentIndex() >= 0:
            entry = filters.find_filter(self.store.items[self.device_box.currentData()]["filters"], self.target_box.currentData())
            for control in filters.filter_definition(entry["type"])[1]:
                self.control_box.addItem(control.label, control.name)
        self.control_box.blockSignals(False)
        self.fill_value()

    def fill_value(self):
        if self.control_box.currentIndex() >= 0:
            entry = filters.find_filter(self.store.items[self.device_box.currentData()]["filters"], self.target_box.currentData())
            control = filters.filter_definition(entry["type"])[1][self.control_box.currentIndex()]
            self.value_scale, decimals = filters.display_format(entry["type"], control)
            self.value_field.setSuffix("")
            self.value_field.setDecimals(decimals)
            self.value_field.setSingleStep(10 ** -decimals)
            self.value_field.setRange(control.minimum * self.value_scale, control.maximum * self.value_scale)
            self.value_field.setValue(entry["values"].get(control.name, control.default) * self.value_scale)
        self.update_ok_button()

    def choose_sound(self):
        sound_path, _ = QFileDialog.getOpenFileName(
            self, "Choose a sound", str(Path(self.path_field.text()).parent) if self.path_field.text() else str(Path.home()),
            "Sounds (*.wav *.flac *.ogg *.oga *.opus *.mp3 *.aiff *.aif);;All files (*)"
        )
        if sound_path:
            self.path_field.setText(sound_path)
            self.update_ok_button()

    def chosen_outputs(self):
        list_items = [self.outputs_list.item(row) for row in range(self.outputs_list.count())]
        return [list_item.data(Qt.ItemDataRole.UserRole) for list_item in list_items
                if list_item.checkState() == Qt.CheckState.Checked]

    def update_ok_button(self):
        fields = self.action_class.fields
        ready = (("device" not in fields or self.device_box.currentData())
                 and ("target" not in fields or self.target_box.currentIndex() >= 0)
                 and ("control" not in fields or self.control_box.currentIndex() >= 0)
                 and ("sound" not in fields or self.path_field.text())
                 and ("outputs" not in fields or self.chosen_outputs()))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(ready))

    def action(self):
        action_class = self.action_class
        fields = action_class.fields
        action = {"type": action_class.kind}
        if "device" in fields:
            action["item"] = self.device_box.currentData()
        if "target" in fields:
            action[action_class.target_key] = self.target_box.currentData()
        if "control" in fields:
            action["control"] = self.control_box.currentData()
        if "mode" in fields:
            action["mode"] = self.mode_box.currentData()
        if "value" in fields:
            action["value"] = round(self.value_field.value() / self.value_scale, 7)
        if "duration" in fields:
            action["duration"] = self.duration_field.value()
        if "sound" in fields:
            action["path"] = self.path_field.text()
        if "outputs" in fields:
            action["outputs"] = self.chosen_outputs()
        if "wait" in fields:
            action["wait"] = self.wait_box.isChecked()
        return action


class StepEditor(QWidget):
    def __init__(self, store, title, actions_key, run_steps):
        super().__init__()
        self.store = store
        self.actions_key = actions_key
        self.run_steps = run_steps
        self.script = None

        layout, step_buttons = QVBoxLayout(self), QHBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        self.step_list = QListWidget()
        self.step_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.step_list.model().rowsMoved.connect(self.reorder_steps, Qt.ConnectionType.QueuedConnection)
        self.step_list.itemDoubleClicked.connect(self.edit_step)
        layout.addWidget(QLabel(title))
        layout.addWidget(self.step_list)
        layout.addLayout(step_buttons)

        for text, handler in (
            ("+ Add step", self.add_step),
            ("Edit", self.edit_step),
            ("Remove", self.remove_step),
            ("Run", self.run_script),
        ):
            button = QPushButton(text)
            button.clicked.connect(handler)
            step_buttons.addWidget(button)

    def show_script(self, script):
        self.script = script
        self.setEnabled(script is not None)
        self.fill_steps()

    def fill_steps(self, selected_row=0):
        self.step_list.clear()
        for row, action in enumerate(self.script[self.actions_key] if self.script else []):
            list_item = QListWidgetItem(create_action(self.store, action).describe())
            list_item.setData(Qt.ItemDataRole.UserRole, row)
            self.step_list.addItem(list_item)
        self.step_list.setCurrentRow(min(selected_row, self.step_list.count() - 1))

    def update_step_descriptions(self):
        for row in range(self.step_list.count() if self.script else 0):
            list_item = self.step_list.item(row)
            description = create_action(
                self.store, self.script[self.actions_key][list_item.data(Qt.ItemDataRole.UserRole)]
            ).describe()
            if list_item.text() != description:
                list_item.setText(description)

    def save_steps(self, actions, selected_row):
        self.store.update_script(self.script["id"], **{self.actions_key: actions})
        self.fill_steps(selected_row)

    def add_step(self):
        if not self.script:
            return
        dialog = ActionDialog(self.store, None, self)
        if dialog.exec():
            self.save_steps([*self.script[self.actions_key], dialog.action()], self.step_list.count())

    def edit_step(self):
        row = self.step_list.currentRow()
        if row >= 0:
            dialog = ActionDialog(self.store, self.script[self.actions_key][row], self)
            if dialog.exec():
                actions = list(self.script[self.actions_key])
                actions[row] = dialog.action()
                self.save_steps(actions, row)

    def remove_step(self):
        row = self.step_list.currentRow()
        if row >= 0:
            actions = self.script[self.actions_key]
            self.save_steps(actions[:row] + actions[row + 1:], row)

    def reorder_steps(self):
        previous_rows = [
            self.step_list.item(row).data(Qt.ItemDataRole.UserRole) for row in range(self.step_list.count())
        ]
        actions = self.script[self.actions_key]
        self.save_steps([actions[previous_row] for previous_row in previous_rows], self.step_list.currentRow())

    def run_script(self):
        if self.script:
            self.run_steps(self.script["id"])


class ScriptsWindow(QWidget):
    def __init__(self, store, runner, bind_hotkeys):
        super().__init__()
        self.setObjectName("secondaryWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self).activated.connect(self.close)
        self.bind_hotkeys = bind_hotkeys
        self.store = store
        self.setWindowTitle("Scripts and hotkeys")
        self.resize(820, 620)

        layout = QHBoxLayout(self)
        left_column, right_column = QVBoxLayout(), QVBoxLayout()
        layout.addLayout(left_column, 1)
        layout.addLayout(right_column, 2)

        self.script_list = QListWidget()
        left_column.addWidget(self.script_list)
        for text, handler in (("New script", self.add_script), ("Delete script", self.delete_script)):
            button = QPushButton(text)
            button.clicked.connect(handler)
            left_column.addWidget(button)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Name")
        self.name_edit.textEdited.connect(self.rename_script)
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
        self.trigger_box = QComboBox()
        for label, trigger in (
            ("Run when the hotkey is pressed", "press"),
            ("Run when the hotkey is released", "release"),
            ("Run on both press and release", "both"),
        ):
            self.trigger_box.addItem(label, trigger)
        self.trigger_box.activated.connect(self.change_trigger)
        self.release_box = QComboBox()
        self.release_box.addItem("Releasing cancels the remaining press steps", False)
        self.release_box.addItem("Releasing waits for the press steps to finish", True)
        self.release_box.activated.connect(self.change_release_mode)
        self.press_steps = StepEditor(store, "When pressed", "actions", runner.press)
        self.release_steps = StepEditor(store, "When released", "release_actions", runner.release)
        right_column.addWidget(self.name_edit)
        right_column.addLayout(hotkey_row)
        right_column.addWidget(self.trigger_box)
        right_column.addWidget(self.release_box)
        right_column.addWidget(self.press_steps, 1)
        right_column.addWidget(self.release_steps, 1)

        self.script_list.currentRowChanged.connect(self.show_script)
        for script in self.store.scripts:
            self.script_list.addItem(script["name"])
        self.script_list.setCurrentRow(0)
        self.show_script()
        for step_editor in (self.press_steps, self.release_steps):
            runner.manager.changed.connect(step_editor.update_step_descriptions)

    def closeEvent(self, event):
        super().closeEvent(event)
        was_recording = self.hotkey_edit.recording
        self.script_list.setFocus()
        if not was_recording:
            self.bind_hotkeys(False)

    def current_script(self):
        row = self.script_list.currentRow()
        return self.store.scripts[row] if 0 <= row < len(self.store.scripts) else None

    def add_script(self):
        self.store.add_script()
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

        self.store.remove_script(script["id"])
        self.script_list.takeItem(self.script_list.currentRow())
        self.show_script()
        self.bind_hotkeys(False)

    def show_script(self):
        script = self.current_script()
        for widget in (
            self.name_edit, self.hotkey_edit, self.clear_hotkey_button, self.block_checkbox, self.trigger_box,
            self.release_box
        ):
            widget.setEnabled(script is not None)
        self.name_edit.setText(script["name"] if script else "")
        self.hotkey_edit.setText(script["hotkey"] if script else "")
        self.block_checkbox.setChecked(script["blocks_input"] if script else True)

        trigger = script["trigger"] if script else "press"
        self.trigger_box.setCurrentIndex(self.trigger_box.findData(trigger))
        self.release_box.setCurrentIndex(1 if script and script["release_waits"] else 0)
        self.release_box.setVisible(trigger == "both")
        self.press_steps.setVisible(trigger != "release")
        self.release_steps.setVisible(trigger != "press")
        self.press_steps.show_script(script)
        self.release_steps.show_script(script)

    def rename_script(self, name):
        if self.current_script():
            self.store.update_script(self.current_script()["id"], name=name)
            self.script_list.currentItem().setText(name)

    def set_hotkey(self, hotkey, key_code):
        script = self.current_script()
        if not script:
            return
        self.store.update_script(script["id"], hotkey=hotkey, hotkey_code=key_code)
        self.hotkey_edit.setText(hotkey)
        if not self.hotkey_edit.recording:
            self.bind_hotkeys(False)

    def change_blocking(self, blocks_input):
        if self.current_script():
            self.store.update_script(self.current_script()["id"], blocks_input=blocks_input)
            self.bind_hotkeys(False)

    def change_trigger(self):
        script = self.current_script()
        trigger = self.trigger_box.currentData()
        if not script or trigger == script["trigger"]:
            return

        changes = {"trigger": trigger}
        if "both" not in (trigger, script["trigger"]):
            shown_key, hidden_key = (
                ("actions", "release_actions") if trigger == "press" else ("release_actions", "actions")
            )
            if not script[shown_key]:
                changes.update({shown_key: script[hidden_key], hidden_key: []})
        self.store.update_script(script["id"], **changes)
        self.show_script()

    def change_release_mode(self):
        if self.current_script():
            self.store.update_script(self.current_script()["id"], release_waits=self.release_box.currentData())