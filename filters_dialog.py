import subprocess
import uuid

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDoubleSpinBox, QFormLayout, QFrame, QHBoxLayout,
                               QListWidget, QListWidgetItem, QCheckBox, QMenu, QMessageBox, QPushButton,
                               QScrollArea, QSlider, QSplitter, QVBoxLayout, QWidget, QLabel)

import filters
from manage_filters_dialog import ManageFiltersDialog
from peak_meter import FILTERED, PeakMeter
from spectrum_analyzer import SpectrumAnalyzer

STEPS = 1000
FILTER_LIST_WIDTH = 320
NUMBER_FIELD_WIDTH = 110
SETTINGS_PANE_HEIGHT = 380
METER_PANE_HEIGHT = 260
MINIMUM_SPECTRUM_HEIGHT = 120
SECTION_GAP = 8
QWIDGETSIZE_MAX = (1 << 24) - 1  # Qt's "no maximum size", not exposed by PySide6.QtWidgets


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
                cls.current.setWindowState(cls.current.windowState() & ~Qt.WindowState.WindowMinimized)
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
        # A normal window rather than a dialog, so the window manager can minimize and maximize it
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowMinMaxButtonsHint
                            | Qt.WindowType.WindowCloseButtonHint)
        self.manager, self.item_id = manager, item_id
        item = manager.store.items[item_id]
        self.chain = item.setdefault("filters", [])
        self.setWindowTitle(f"Filters: {item['display_name']}")
        self.resize(*(manager.store.data["filters_window_size"] or (1100, 640)))

        self.list = QListWidget()
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        add, remove = QPushButton("+ Add"), QPushButton("Remove")
        add.setProperty("role", "primary")
        self.add_menu = QMenu(self)
        self.fill_add_menu()
        add.setMenu(self.add_menu)
        remove.clicked.connect(self.remove)
        buttons = QHBoxLayout()
        buttons.addWidget(add)
        buttons.addWidget(remove)
        manage = QPushButton("Manage filters\u2026")
        manage.clicked.connect(self.manage_filters)
        for button in (add, remove, manage):
            button.setAutoDefault(False)
        list_panel = QWidget()
        list_panel.setFixedWidth(FILTER_LIST_WIDTH)
        left = QVBoxLayout(list_panel)
        left.setContentsMargins(0, 0, 0, 0)
        left.addWidget(self.list)
        left.addLayout(buttons)
        left.addWidget(manage)

        self.settings = QVBoxLayout()
        columns = QHBoxLayout()
        columns.addWidget(list_panel)
        columns.addLayout(self.settings, 1)
        settings_pane = QFrame()
        settings_pane.setObjectName("section")
        upper = QVBoxLayout(settings_pane)
        upper.addLayout(columns)
        if filters.supported():
            scope = QCheckBox("Apply to all apps using this mic")
            scope.setChecked(item.get("apply_to_all", False))
            scope.clicked.connect(lambda checked: self.change(self.chain, self.list.currentRow(), checked))
            left.addWidget(scope)
        meter_pane = QFrame()
        meter_pane.setObjectName("section")
        lower = QVBoxLayout(meter_pane)
        self.meter_label = QLabel()
        lower.addWidget(self.meter_label)
        self.meter = PeakMeter(manager)
        lower.addWidget(self.meter)
        self.spectrum = SpectrumAnalyzer(manager)
        # The analyzer has a fixed height by default; here it follows the divider
        self.spectrum.setMinimumHeight(MINIMUM_SPECTRUM_HEIGHT)
        self.spectrum.setMaximumHeight(QWIDGETSIZE_MAX)
        lower.addWidget(self.spectrum, 1)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(settings_pane)
        splitter.addWidget(meter_pane)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(SECTION_GAP)  # The gap between the sections is what you drag
        splitter.setStyleSheet("QFrame#section { border: 1px solid palette(mid); border-radius: 6px; }"
                               "QSplitter::handle { background: transparent; }")
        splitter.setStretchFactor(0, 1)  # Resizing the window changes the upper part
        splitter.setStretchFactor(1, 0)
        meter_height = manager.store.data["filters_meter_height"] or METER_PANE_HEIGHT
        upper_height = self.height() - meter_height - SECTION_GAP
        splitter.setSizes([max(upper_height, 1), meter_height])
        layout = QVBoxLayout(self)
        layout.addWidget(splitter)
        self.splitter = splitter
        splitter.splitterMoved.connect(self.remember_meter_height)

        self.fill()
        self.list.currentRowChanged.connect(self.show_settings)
        self.list.itemChanged.connect(self.toggle)
        self.list.model().rowsMoved.connect(self.reorder, Qt.ConnectionType.QueuedConnection)
        manager.changed.connect(self.update_meter)
        self.finished.connect(self.close_meter)
        self.update_meter()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # A maximized size is not saved, so the next window opens at the last normal size
        if self.isVisible() and not (self.isMaximized() or self.isFullScreen()):
            self.manager.store.set_setting("filters_window_size", [self.width(), self.height()])

    def remember_meter_height(self):
        # Saved on drag only, so a small window squeezing the pane does not overwrite the choice
        self.manager.store.set_setting("filters_meter_height", self.splitter.sizes()[1])

    def fill_add_menu(self):
        self.add_menu.clear()
        enabled_kinds = self.manager.store.data["enabled_filters"]
        for kind, (title, _) in filters.FILTERS.items():
            installed = kind not in filters.PLUGINS or filters.plugin_path(kind) is not None
            usable = kind != "noisegate" or filters.gate_available()
            if kind in enabled_kinds and installed and usable:
                self.add_menu.addAction(title, lambda kind=kind: self.add(kind))

    def manage_filters(self):
        ManageFiltersDialog(self.manager, self).exec()
        self.fill_add_menu()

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
        values = {control: default for control, _, _, _, default in filters.FILTERS[kind][1]}
        self.change([*self.chain, {"id": str(uuid.uuid4()), "type": kind, "enabled": True, "values": values}], len(self.chain))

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
            if control.endswith("(s)") and label.endswith("(ms)"):
                scale = 1000
            elif control.endswith("Threshold") and label.endswith("(%)"):
                scale = 100
            else:
                scale = 1
            displayed_span = (high - low) * scale
            is_integer_control = (entry["type"].startswith("swh_")
                                  and all(isinstance(bound, int) for bound in (low, high, default)))
            if is_integer_control:
                decimals = 0
            elif displayed_span <= 2:
                decimals = 3
            elif displayed_span <= 20:
                decimals = 2
            elif displayed_span <= 1000:
                decimals = 1
            else:
                decimals = 0

            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(0, STEPS)
            slider.setValue(round((entry["values"][control] - low) / (high - low) * STEPS))
            number_field = QDoubleSpinBox()
            number_field.setDecimals(decimals)
            number_field.setRange(low * scale, high * scale)
            number_field.setSingleStep(10 ** -decimals)
            number_field.setValue(entry["values"][control] * scale)
            number_field.setKeyboardTracking(False)
            number_field.setFixedWidth(NUMBER_FIELD_WIDTH)
            number_field.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            def slider_moved(position, low=low, high=high, scale=scale, number_field=number_field):
                number_field.setValue((low + (high - low) * position / STEPS) * scale)

            def number_changed(displayed_value, control=control, low=low, high=high, scale=scale, slider=slider):
                value = round(displayed_value / scale, 7)
                with QSignalBlocker(slider):
                    slider.setValue(round((value - low) / (high - low) * STEPS))
                self.manager.set_filter_value(self.item_id, row, control, value)

            slider.valueChanged.connect(slider_moved)
            number_field.valueChanged.connect(number_changed)
            line = QHBoxLayout()
            line.addWidget(number_field)
            line.addWidget(slider, 1)
            form.addRow(label, line)
        reset = QPushButton("Reset defaults")
        reset.setAutoDefault(False)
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
            self.spectrum.set_target(target)

    def close_meter(self):
        self.manager.changed.disconnect(self.update_meter)
        self.meter.set_target(None)
        self.spectrum.set_target(None)