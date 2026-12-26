import uuid

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
                               QHBoxLayout, QKeySequenceEdit, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
                               QVBoxLayout)

import filters
from scripts import find_filter

ACTION_LABELS = {"mute": "Mute", "volume": "Volume", "filter": "Filter", "connection": "Source under an output",
                 "default": "Set default device", "delay": "Delay"}
SWITCH_LABELS = {"on": "On", "off": "Off", "toggle": "Toggle"}
VOLUME_LABELS = {"set": "Set to", "up": "Raise by", "down": "Lower by"}


def describe(store, action):
    kind = action["type"]
    if kind == "delay":
        return f"Wait {action['value']:g} s"
    item = store.items.get(action["item"])
    name = item["display_name"] if item else "Missing device"
    if kind == "default":
        return f"Set default: {name}"
    if kind == "volume":
        return f"Volume, {name}: {VOLUME_LABELS[action['mode']].lower()} {action['value']:g}%"
    mode = SWITCH_LABELS[action["mode"]]
    if kind == "filter":
        entry = find_filter(item.get("filters", []) if item else [], action["filter"])
        title, _ = filters.filter_definition(entry["type"] if entry else None)
        return f"Filter {title} on {name}: {mode}"
    if kind == "connection":
        output = store.items.get(action["output"])
        return f"{name} under {output['display_name'] if output else 'Missing device'}: {mode}"
    return f"Mute {name}: {mode}"


class HotkeyEdit(QKeySequenceEdit):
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
        self.kind_box, self.device_box, self.target_box, self.mode_box = (QComboBox() for _ in range(4))
        self.value_field = QDoubleSpinBox()
        for label, widget in (("Action", self.kind_box), ("Device", self.device_box), ("Target", self.target_box),
                              ("Do", self.mode_box), ("Value", self.value_field)):
            self.form.addRow(label, widget)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.form.addRow(self.buttons)
        for kind, label in ACTION_LABELS.items():
            self.kind_box.addItem(label, kind)
        self.kind_box.currentIndexChanged.connect(self.fill)
        self.device_box.currentIndexChanged.connect(self.fill_targets)
        if action:
            self.kind_box.setCurrentIndex(self.kind_box.findData(action["type"]))
        self.fill()
        if action:
            for combo_box, key in ((self.device_box, "item"), (self.target_box, "output" if "output" in action else "filter"),
                                   (self.mode_box, "mode")):
                combo_box.setCurrentIndex(combo_box.findData(action.get(key)))
            self.value_field.setValue(action.get("value", 0))

    def fill(self):
        kind = self.kind_box.currentData()
        self.device_box.blockSignals(True)
        self.device_box.clear()
        for item_id, item in self.store.items.items():
            if kind == "filter" and not item.get("filters"):
                continue
            if kind == "connection" and not any(
                connection["source_id"] == item_id for connection in self.store.connections
            ):
                continue
            self.device_box.addItem(item["display_name"], item_id)
        self.device_box.blockSignals(False)
        self.mode_box.clear()
        for mode, label in (VOLUME_LABELS if kind == "volume" else SWITCH_LABELS).items():
            self.mode_box.addItem(label, mode)
        self.value_field.setRange(0, 3600 if kind == "delay" else 150)
        self.value_field.setSuffix(" s" if kind == "delay" else " %")
        self.value_field.setValue(5 if kind == "delay" else 100)
        self.form.setRowVisible(self.device_box, kind != "delay")
        self.form.setRowVisible(self.target_box, kind in ("filter", "connection"))
        self.form.setRowVisible(self.mode_box, kind not in ("delay", "default"))
        self.form.setRowVisible(self.value_field, kind in ("delay", "volume"))
        self.fill_targets()

    def fill_targets(self):
        kind, item_id = self.kind_box.currentData(), self.device_box.currentData()
        self.target_box.clear()
        if kind == "filter" and item_id:
            for number, entry in enumerate(self.store.items[item_id]["filters"], 1):
                self.target_box.addItem(f"{number}. {filters.filter_definition(entry['type'])[0]}", entry["id"])
        elif kind == "connection":
            for connection in self.store.connections:
                if connection["source_id"] == item_id:
                    output_id = connection["output_id"]
                    self.target_box.addItem(self.store.items[output_id]["display_name"], output_id)
        ready = kind == "delay" or (item_id and (kind not in ("filter", "connection") or self.target_box.count()))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(ready))

    def action(self):
        kind = self.kind_box.currentData()
        action = {"type": kind}
        if kind != "delay":
            action["item"] = self.device_box.currentData()
        if kind not in ("delay", "default"):
            action["mode"] = self.mode_box.currentData()
        if kind in ("delay", "volume"):
            action["value"] = self.value_field.value()
        if kind in ("filter", "connection"):
            action["output" if kind == "connection" else "filter"] = self.target_box.currentData()
        return action


class ScriptsDialog(QDialog):
    def __init__(self, store, runner, parent=None):
        super().__init__(parent)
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
            button.setAutoDefault(False)
            button.clicked.connect(handler)
            button_layout.addWidget(button)

        self.script_list.currentRowChanged.connect(self.show_script)
        for script in self.scripts:
            self.script_list.addItem(script["name"])
        self.script_list.setCurrentRow(0)
        self.show_script()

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
            list_item = QListWidgetItem(describe(self.store, action))
            list_item.setData(Qt.ItemDataRole.UserRole, row)
            self.step_list.addItem(list_item)
        self.step_list.setCurrentRow(min(selected_row, self.step_list.count() - 1))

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
