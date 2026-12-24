import subprocess

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QDialog, QFormLayout, QHBoxLayout, QListWidget, QListWidgetItem,
                               QCheckBox, QMenu, QMessageBox, QPushButton, QScrollArea, QSlider, QVBoxLayout, QWidget, QLabel)

import filters
from peak_meter import FILTERED, PeakMeter

STEPS = 1000


def apply_filter_chain(parent, manager, item_id, chain, apply_to_all=None):
    item = manager.store.items[item_id]
    if chain and not item.get("filters"):
        item["filters_open"] = True
    try:
        manager.set_filters(item_id, chain, apply_to_all)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        QMessageBox.warning(parent, "Filters", str(getattr(error, "stderr", None) or error))
        return False
    return True


class FiltersDialog(QDialog):
    current = None

    @classmethod
    def open_for(cls, manager, item_id, parent=None):
        """Only one filters window at a time."""
        if cls.current is not None:
            if cls.current.item_id == item_id:
                cls.current.show()
                cls.current.raise_()
                cls.current.activateWindow()
                return
            cls.current.close()
        cls.current = cls(manager, item_id, parent)
        cls.current.finished.connect(cls.forget)
        cls.current.show()

    @classmethod
    def forget(cls):
        cls.current.deleteLater()
        cls.current = None

    def __init__(self, manager, item_id, parent=None):
        super().__init__(parent)
        self.manager, self.item_id = manager, item_id
        item = manager.store.items[item_id]
        self.chain = item.setdefault("filters", [])
        self.setWindowTitle(f"Filters: {item['display_name']}")
        self.resize(820, 380)

        self.list = QListWidget()
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        add, remove = QPushButton("+ Add"), QPushButton("Remove")
        add.setProperty("role", "primary")
        menu = QMenu(self)
        unused_gate = "swhgate" if filters.gate_available() else "noisegate"
        for kind, (title, _) in filters.FILTERS.items():
            if kind != unused_gate:
                menu.addAction(title, lambda kind=kind: self.add(kind))
        add.setMenu(menu)
        remove.clicked.connect(self.remove)
        buttons = QHBoxLayout()
        buttons.addWidget(add)
        buttons.addWidget(remove)
        left = QVBoxLayout()
        left.addWidget(self.list)
        left.addLayout(buttons)

        self.settings = QVBoxLayout()
        columns = QHBoxLayout()
        columns.addLayout(left, 2)
        columns.addLayout(self.settings, 3)
        layout = QVBoxLayout(self)
        layout.addLayout(columns)
        self.note = QLabel()
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        if filters.supported():
            scope = QCheckBox("Apply to all apps using this mic")
            scope.setChecked(item.get("apply_to_all", False))
            scope.clicked.connect(lambda checked: self.change(self.chain, self.list.currentRow(), checked))
            layout.addWidget(scope)
        self.meter_label = QLabel()
        layout.addWidget(self.meter_label)
        self.meter = PeakMeter(manager)
        layout.addWidget(self.meter)

        self.fill()
        self.list.currentRowChanged.connect(self.show_settings)
        self.list.itemChanged.connect(self.toggle)
        self.list.model().rowsMoved.connect(self.reorder, Qt.ConnectionType.QueuedConnection)
        manager.changed.connect(self.update_meter)
        self.finished.connect(self.close_meter)
        self.update_meter()

    def fill(self, row=0):
        self.list.blockSignals(True)
        self.list.clear()
        for entry in self.chain:
            item = QListWidgetItem("\u2630  " + filters.FILTERS[entry["type"]][0])
            item.setData(Qt.ItemDataRole.UserRole, entry)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if entry["enabled"] else Qt.CheckState.Unchecked)
            self.list.addItem(item)
        self.list.blockSignals(False)
        self.list.setCurrentRow(min(row, len(self.chain) - 1))
        self.show_settings(self.list.currentRow())

    def change(self, new_chain, row=0, apply_to_all=None):
        apply_filter_chain(self, self.manager, self.item_id, new_chain, apply_to_all)
        self.chain = self.manager.store.items[self.item_id]["filters"]
        self.fill(row)
        self.update_meter()

    def add(self, kind):
        if kind in filters.PLUGINS and filters.plugin_path(kind) is None:
            action = "Install" if filters.PLUGINS[kind]["url"] is None else "Download"
            box = QMessageBox(QMessageBox.Icon.Question, filters.FILTERS[kind][0],
                              filters.PLUGINS[kind]["prompt"], parent=self)
            download = box.addButton(action, QMessageBox.ButtonRole.AcceptRole)
            box.setDefaultButton(box.addButton(QMessageBox.StandardButton.Cancel))
            box.exec()
            if box.clickedButton() is not download:
                return
            try:
                QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
                filters.download_plugin(kind)
            except Exception as error:
                QApplication.restoreOverrideCursor()
                QMessageBox.warning(self, f"{action} failed", str(error))
                return
            finally:
                QApplication.restoreOverrideCursor()
        values = {control: default for control, _, _, _, default in filters.FILTERS[kind][1]}
        self.change([*self.chain, {"type": kind, "enabled": True, "values": values}], len(self.chain))

    def remove(self):
        row = self.list.currentRow()
        if row >= 0:
            self.change(self.chain[:row] + self.chain[row + 1:], row)

    def toggle(self, item):
        row = self.list.row(item)
        chain = [dict(entry) for entry in self.chain]
        chain[row]["enabled"] = item.checkState() == Qt.CheckState.Checked
        self.change(chain, row)

    def reorder(self):
        self.change([self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())])

    def show_settings(self, row):
        while self.settings.count():
            widget = self.settings.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        if row < 0:
            return
        entry = self.chain[row]
        panel = QWidget()
        form = QFormLayout(panel)
        for control, label, low, high, default in filters.FILTERS[entry["type"]][1]:
            slider, number = QSlider(Qt.Orientation.Horizontal), QLabel()
            # Small values are shown in ms or percent, so one decimal is enough
            scale = 1000 if control.endswith("(s)") else 100 if control.endswith("Threshold") else 1
            decimals = 2 if (high - low) * scale <= 2 else 1
            number.setText(f"{entry['values'][control] * scale:.{decimals}f}")
            # Room for the widest value, so the slider keeps its width while dragged
            number.ensurePolished()
            number.setFixedWidth(number.fontMetrics().horizontalAdvance("-0000.0"))
            number.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            slider.setRange(0, STEPS)
            slider.setValue(round((entry["values"][control] - low) / (high - low) * STEPS))

            def moved(position, control=control, low=low, high=high, number=number, scale=scale, decimals=decimals):
                value = round(low + (high - low) * position / STEPS, 3)
                number.setText(f"{value * scale:.{decimals}f}")
                self.manager.set_filter_value(self.item_id, row, control, value)

            slider.valueChanged.connect(moved)
            line = QHBoxLayout()
            line.addWidget(slider, 1)
            line.addWidget(number)
            form.addRow(label, line)
        reset = QPushButton("Reset defaults")
        reset.clicked.connect(lambda: self.reset(row))
        form.addRow(reset)
        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setWidget(panel)
        self.settings.addWidget(scroll_area)

    def reset(self, row):
        chain = [dict(entry) for entry in self.chain]
        chain[row]["values"] = {c: d for c, _, _, _, d in filters.FILTERS[chain[row]["type"]][1]}
        self.change(chain, row)

    def update_meter(self):
        if self.item_id in self.manager.store.items:
            item = self.manager.store.items[self.item_id]
            if item["filters"] is not self.chain:
                self.chain = item["filters"]
                self.fill(max(self.list.currentRow(), 0))
            to_all = item.get("apply_to_all", False) and filters.supported()
            connected = any(c["source_id"] == self.item_id for c in self.manager.store.connections)
            self.note.setText("Filters apply to every app using this mic." if to_all else
                              "Filters apply only to the outputs this mic is connected to." if connected else
                              "Filters apply only to outputs. This mic isn\u2019t connected to any yet.")
            filtered = any(entry["enabled"] for entry in self.chain)
            self.meter_label.setText("Filtered level" if filtered else "Mic level")
            target = None
            if filtered:
                if self.manager.source_nodes(self.item_id):
                    target = (FILTERED, self.item_id)
            else:
                nodes = self.manager.nodes_for_item(self.item_id)
                if nodes:
                    target = (nodes[0], self.manager.nodes[nodes[0]]["node.name"], None, False)
            self.meter.set_target(target)

    def close_meter(self):
        self.manager.changed.disconnect(self.update_meter)
        self.meter.set_target(None)