import uuid

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
                               QHBoxLayout, QKeySequenceEdit, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
                               QVBoxLayout)

import filters
from scripts import find_filter

TYPES = {"mute": "Mute", "volume": "Volume", "filter": "Filter", "connection": "Source under an output",
         "default": "Set default device", "delay": "Delay"}
SWITCH = {"on": "On", "off": "Off", "toggle": "Toggle"}
VOLUME = {"set": "Set to", "up": "Raise by", "down": "Lower by"}


def describe(store, action):
    kind = action["type"]
    if kind == "delay":
        return f"Wait {action['value']:g} s"
    item = store.items.get(action["item"])
    name = item["display_name"] if item else "Missing device"
    if kind == "default":
        return f"Set default: {name}"
    if kind == "volume":
        return f"Volume, {name}: {VOLUME[action['mode']].lower()} {action['value']:g}%"
    mode = SWITCH[action["mode"]]
    if kind == "filter":
        entry = find_filter(item or {}, action["filter"])
        title = filters.FILTERS.get(entry["type"], ["Missing filter"])[0] if entry else "Missing filter"
        return f"Filter {title} on {name}: {mode}"
    if kind == "connection":
        output = store.items.get(action["output"])
        return f"{name} under {output['display_name'] if output else 'Missing device'}: {mode}"
    return f"Mute {name}: {mode}"


class ActionDialog(QDialog):
    def __init__(self, store, action, parent):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle("Step")
        self.setMinimumWidth(380)
        self.form = QFormLayout(self)
        self.type, self.item, self.target, self.mode = (QComboBox() for _ in range(4))
        self.value = QDoubleSpinBox()
        for label, widget in (("Action", self.type), ("Device", self.item), ("Target", self.target),
                              ("Do", self.mode), ("Value", self.value)):
            self.form.addRow(label, widget)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.form.addRow(self.buttons)
        for key, label in TYPES.items():
            self.type.addItem(label, key)
        self.type.currentIndexChanged.connect(self.fill)
        self.item.currentIndexChanged.connect(self.fill_target)
        if action:
            self.type.setCurrentIndex(self.type.findData(action["type"]))
        self.fill()
        if action:
            for widget, key in ((self.item, "item"), (self.target, "output" if "output" in action else "filter"),
                                (self.mode, "mode")):
                widget.setCurrentIndex(widget.findData(action.get(key)))
            self.value.setValue(action.get("value", 0))

    def fill(self):
        kind = self.type.currentData()
        self.item.blockSignals(True)
        self.item.clear()
        for item_id, item in self.store.items.items():
            if kind == "filter" and not item.get("filters"):
                continue
            if kind == "connection" and not any(c["source_id"] == item_id for c in self.store.connections):
                continue
            self.item.addItem(item["display_name"], item_id)
        self.item.blockSignals(False)
        self.mode.clear()
        for key, label in (VOLUME if kind == "volume" else SWITCH).items():
            self.mode.addItem(label, key)
        self.value.setRange(0, 3600 if kind == "delay" else 150)
        self.value.setSuffix(" s" if kind == "delay" else " %")
        self.value.setValue(5 if kind == "delay" else 100)
        self.form.setRowVisible(self.item, kind != "delay")
        self.form.setRowVisible(self.target, kind in ("filter", "connection"))
        self.form.setRowVisible(self.mode, kind not in ("delay", "default"))
        self.form.setRowVisible(self.value, kind in ("delay", "volume"))
        self.fill_target()

    def fill_target(self):
        kind, item_id = self.type.currentData(), self.item.currentData()
        self.target.clear()
        if kind == "filter" and item_id:
            for number, entry in enumerate(self.store.items[item_id]["filters"], 1):
                self.target.addItem(f"{number}. {filters.FILTERS[entry['type']][0]}", entry["id"])
        elif kind == "connection":
            for c in self.store.connections:
                if c["source_id"] == item_id:
                    self.target.addItem(self.store.items[c["output_id"]]["display_name"], c["output_id"])
        ready = kind == "delay" or (item_id and (kind not in ("filter", "connection") or self.target.count()))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(ready))

    def action(self):
        kind = self.type.currentData()
        result = {"type": kind}
        if kind != "delay":
            result["item"] = self.item.currentData()
        if kind not in ("delay", "default"):
            result["mode"] = self.mode.currentData()
        if kind in ("delay", "volume"):
            result["value"] = self.value.value()
        if kind in ("filter", "connection"):
            result["output" if kind == "connection" else "filter"] = self.target.currentData()
        return result


class ScriptsDialog(QDialog):
    def __init__(self, store, runner, parent=None):
        super().__init__(parent)
        self.store, self.scripts = store, store.data["scripts"]
        self.setWindowTitle("Scripts and hotkeys")
        self.resize(820, 480)

        def button(text, slot, layout):
            widget = QPushButton(text)
            widget.setAutoDefault(False)
            widget.clicked.connect(slot)
            layout.addWidget(widget)

        layout = QHBoxLayout(self)
        left, right = QVBoxLayout(), QVBoxLayout()
        layout.addLayout(left, 1)
        layout.addLayout(right, 2)
        self.list = QListWidget()
        left.addWidget(self.list)
        button("New script", self.new, left)
        button("Delete script", self.delete, left)

        self.name = QLineEdit()
        self.name.setPlaceholderText("Name")
        self.name.textEdited.connect(self.rename)
        self.key = QKeySequenceEdit()
        self.key.setClearButtonEnabled(True)
        self.key.keySequenceChanged.connect(self.set_key)
        self.steps = QListWidget()
        self.steps.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.steps.model().rowsMoved.connect(self.reorder, Qt.ConnectionType.QueuedConnection)
        self.steps.itemDoubleClicked.connect(self.edit)
        for widget in (self.name, self.key, self.steps):
            right.addWidget(widget)
        row = QHBoxLayout()
        right.addLayout(row)
        button("+ Add step", self.add, row)
        button("Edit", self.edit, row)
        button("Remove", self.remove, row)
        button("Run", lambda: self.current() and runner.run(self.current()["id"]), row)

        self.list.currentRowChanged.connect(self.show_script)
        for script in self.scripts:
            self.list.addItem(script["name"])
        self.list.setCurrentRow(0)
        self.show_script()

    def current(self):
        row = self.list.currentRow()
        return self.scripts[row] if 0 <= row < len(self.scripts) else None

    def new(self):
        self.scripts.append({"id": str(uuid.uuid4()), "name": "New script", "hotkey": "", "actions": []})
        self.list.addItem("New script")
        self.list.setCurrentRow(len(self.scripts) - 1)
        self.store.save_later()

    def delete(self):
        row = self.list.currentRow()
        if self.current():
            del self.scripts[row]
            self.list.takeItem(row)
            self.show_script()
            self.store.save_later()

    def show_script(self):
        script = self.current()
        for widget in (self.name, self.key, self.steps):
            widget.setEnabled(script is not None)
        self.name.setText(script["name"] if script else "")
        self.key.blockSignals(True)
        self.key.setKeySequence(QKeySequence(script["hotkey"] if script else ""))
        self.key.blockSignals(False)
        self.fill_steps()

    def fill_steps(self, row=0):
        self.steps.clear()
        for action in (self.current() or {}).get("actions", []):
            entry = QListWidgetItem(describe(self.store, action))
            entry.setData(Qt.ItemDataRole.UserRole, action)
            self.steps.addItem(entry)
        self.steps.setCurrentRow(min(row, self.steps.count() - 1))

    def rename(self, text):
        if self.current():
            self.current()["name"] = text
            self.list.currentItem().setText(text)
            self.store.save_later()

    def set_key(self, sequence):
        if not self.current():
            return
        text = QKeySequence(sequence[0]).toString() if sequence.count() else ""  # one combination only
        for script in self.scripts:
            if text and script is not self.current() and script["hotkey"] == text:
                script["hotkey"] = ""  # the newest assignment wins
        self.current()["hotkey"] = text
        self.store.save_later()

    def add(self):
        dialog = ActionDialog(self.store, None, self)
        if self.current() and dialog.exec():
            self.current()["actions"].append(dialog.action())
            self.fill_steps(self.steps.count())
            self.store.save_later()

    def edit(self):
        row = self.steps.currentRow()
        if row >= 0:
            dialog = ActionDialog(self.store, self.current()["actions"][row], self)
            if dialog.exec():
                self.current()["actions"][row] = dialog.action()
                self.fill_steps(row)
                self.store.save_later()

    def remove(self):
        row = self.steps.currentRow()
        if row >= 0:
            del self.current()["actions"][row]
            self.fill_steps(row)
            self.store.save_later()

    def reorder(self):
        self.current()["actions"] = [self.steps.item(i).data(Qt.ItemDataRole.UserRole)
                                     for i in range(self.steps.count())]
        self.store.save_later()