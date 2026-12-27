import uuid
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QHBoxLayout, QKeySequenceEdit, QLineEdit, QListWidget,
                               QListWidgetItem, QPushButton, QVBoxLayout, QWidget)

import filters
from script_actions import SCRIPT_ACTIONS, create_action, find_filter


class HotkeyEdit(QKeySequenceEdit):
    recording_changed = Signal(bool)

    def __init__(self):
        super().__init__()
        self.recording = False

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.recording = True
        self.recording_changed.emit(True)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.recording = False
        self.recording_changed.emit(False)

    def keyPressEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.KeypadModifier:
            self.setKeySequence(QKeySequence(event.keyCombination()))
            return
        super().keyPressEvent(event)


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
        for output_id, output in store.outputs.items():
            list_item = QListWidgetItem(output["display_name"])
            list_item.setData(Qt.ItemDataRole.UserRole, output_id)
            list_item.setFlags(list_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            is_chosen = bool(action) and output_id in action.get("outputs", [])
            list_item.setCheckState(Qt.CheckState.Checked if is_chosen else Qt.CheckState.Unchecked)
            self.outputs_list.addItem(list_item)
        self.wait_box = QCheckBox("Wait until it ends before the next step")
        self.form.addRow("Action", self.kind_box)
        self.field_widgets = {}
        for field, label, widget in (("device", "Device", self.device_box), ("target", "Target", self.target_box),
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
        self.device_box.currentIndexChanged.connect(self.fill_targets)
        self.target_box.currentIndexChanged.connect(self.fill_controls)
        self.control_box.currentIndexChanged.connect(self.fill_value)
        self.outputs_list.itemChanged.connect(self.update_ok_button)
        if action:
            self.kind_box.setCurrentIndex(self.kind_box.findData(action["type"]))
        self.fill()
        if action:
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
        for item_id, item in self.store.items.items():
            if action_class.target_key is None or action_class.available_targets(self.store, item_id):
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
            entry = find_filter(self.store.items[self.device_box.currentData()]["filters"], self.target_box.currentData())
            for control in filters.filter_definition(entry["type"])[1]:
                self.control_box.addItem(control.label, control.name)
        self.control_box.blockSignals(False)
        self.fill_value()

    def fill_value(self):
        if self.control_box.currentIndex() >= 0:
            entry = find_filter(self.store.items[self.device_box.currentData()]["filters"], self.target_box.currentData())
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


class ScriptsWindow(QWidget):
    def __init__(self, store, runner, bind_hotkeys):
        super().__init__()
        self.setObjectName("secondaryWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self).activated.connect(self.close)
        self.bind_hotkeys = bind_hotkeys
        self.store, self.runner, self.scripts = store, runner, store.data["scripts"]
        self.setWindowTitle("Scripts and hotkeys")
        self.resize(820, 480)

        layout = QHBoxLayout(self)
        left_column, right_column, step_buttons = QVBoxLayout(), QVBoxLayout(), QHBoxLayout()
        layout.addLayout(left_column, 1)
        layout.addLayout(right_column, 2)

        self.script_list = QListWidget()
        left_column.addWidget(self.script_list)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Name")
        self.name_edit.textEdited.connect(self.rename_script)
        self.hotkey_edit = HotkeyEdit()
        self.hotkey_edit.setClearButtonEnabled(True)
        self.hotkey_edit.keySequenceChanged.connect(self.set_hotkey)
        self.hotkey_edit.recording_changed.connect(bind_hotkeys)
        self.step_list = QListWidget()
        self.step_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.step_list.model().rowsMoved.connect(self.reorder_steps, Qt.ConnectionType.QueuedConnection)
        self.step_list.itemDoubleClicked.connect(self.edit_step)
        for widget in (self.name_edit, self.hotkey_edit, self.step_list):
            right_column.addWidget(widget)
        right_column.addLayout(step_buttons)

        for text, handler, button_layout in (
            ("New script", self.add_script, left_column),
            ("Delete script", self.delete_script, left_column),
            ("+ Add step", self.add_step, step_buttons),
            ("Edit", self.edit_step, step_buttons),
            ("Remove", self.remove_step, step_buttons),
            ("Run", self.run_script, step_buttons),
        ):
            button = QPushButton(text)
            button.clicked.connect(handler)
            button_layout.addWidget(button)

        self.script_list.currentRowChanged.connect(self.show_script)
        for script in self.scripts:
            self.script_list.addItem(script["name"])
        self.script_list.setCurrentRow(0)
        self.show_script()
        runner.manager.changed.connect(self.update_step_descriptions)

    def closeEvent(self, event):
        super().closeEvent(event)
        was_recording = self.hotkey_edit.recording
        self.script_list.setFocus()
        if not was_recording:
            self.bind_hotkeys(False)

    def current_script(self):
        row = self.script_list.currentRow()
        return self.scripts[row] if 0 <= row < len(self.scripts) else None

    def add_script(self):
        self.scripts.append({"id": str(uuid.uuid4()), "name": "New script", "hotkey": "", "actions": []})
        self.script_list.addItem("New script")
        self.script_list.setCurrentRow(len(self.scripts) - 1)
        self.store.save_later()

    def delete_script(self):
        if self.current_script():
            row = self.script_list.currentRow()
            del self.scripts[row]
            self.script_list.takeItem(row)
            self.show_script()
            self.store.save_later()
            self.bind_hotkeys(False)

    def run_script(self):
        if self.current_script():
            self.runner.run(self.current_script()["id"])

    def show_script(self):
        script = self.current_script()
        for widget in (self.name_edit, self.hotkey_edit, self.step_list):
            widget.setEnabled(script is not None)
        self.name_edit.setText(script["name"] if script else "")
        self.hotkey_edit.blockSignals(True)
        self.hotkey_edit.setKeySequence(QKeySequence(script["hotkey"] if script else ""))
        self.hotkey_edit.blockSignals(False)
        self.fill_steps()

    def fill_steps(self, selected_row=0):
        script = self.current_script()
        self.step_list.clear()
        for row, action in enumerate(script["actions"] if script else []):
            list_item = QListWidgetItem(create_action(self.store, action).describe())
            list_item.setData(Qt.ItemDataRole.UserRole, row)
            self.step_list.addItem(list_item)
        self.step_list.setCurrentRow(min(selected_row, self.step_list.count() - 1))

    def update_step_descriptions(self):
        script = self.current_script()
        for row in range(self.step_list.count() if script else 0):
            list_item = self.step_list.item(row)
            description = create_action(
                self.store, script["actions"][list_item.data(Qt.ItemDataRole.UserRole)]
            ).describe()
            if list_item.text() != description:
                list_item.setText(description)

    def rename_script(self, name):
        if self.current_script():
            self.current_script()["name"] = name
            self.script_list.currentItem().setText(name)
            self.store.save_later()

    def set_hotkey(self, sequence):
        current_script = self.current_script()
        if not current_script:
            return
        hotkey = QKeySequence(sequence[0]).toString() if sequence.count() else ""  # one combination only
        for script in self.scripts:
            if hotkey and script is not current_script and script["hotkey"] == hotkey:
                script["hotkey"] = ""  # the newest assignment wins
        current_script["hotkey"] = hotkey
        self.store.save_later()
        if not self.hotkey_edit.recording:
            self.bind_hotkeys(False)

    def add_step(self):
        if not self.current_script():
            return
        dialog = ActionDialog(self.store, None, self)
        if dialog.exec():
            self.current_script()["actions"].append(dialog.action())
            self.fill_steps(self.step_list.count())
            self.store.save_later()

    def edit_step(self):
        row = self.step_list.currentRow()
        if row >= 0:
            dialog = ActionDialog(self.store, self.current_script()["actions"][row], self)
            if dialog.exec():
                self.current_script()["actions"][row] = dialog.action()
                self.fill_steps(row)
                self.store.save_later()

    def remove_step(self):
        row = self.step_list.currentRow()
        if row >= 0:
            del self.current_script()["actions"][row]
            self.fill_steps(row)
            self.store.save_later()

    def reorder_steps(self):
        actions = self.current_script()["actions"]
        previous_rows = [
            self.step_list.item(row).data(Qt.ItemDataRole.UserRole) for row in range(self.step_list.count())
        ]
        self.current_script()["actions"] = [actions[previous_row] for previous_row in previous_rows]
        self.fill_steps(self.step_list.currentRow())
        self.store.save_later()