import uuid

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDoubleSpinBox, QFormLayout, QFrame, QHBoxLayout, QLabel,
                               QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton, QScrollArea, QSlider,
                               QSplitter, QVBoxLayout, QWidget)

import filters
from manage_filters_dialog import ManageFiltersDialog
from peak_meter import PeakMeter
from spectrum_analyzer import SpectrumAnalyzer

STEPS = 1000
FILTER_LIST_WIDTH = 320
NUMBER_FIELD_WIDTH = 110
METER_PANE_HEIGHT = 260
SECTION_GAP = 8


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

        self.filter_list = QListWidget()
        self.filter_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        add_button, remove_button = QPushButton("+ Add"), QPushButton("Remove")
        add_button.setProperty("role", "primary")
        self.add_menu = QMenu(self)
        self.fill_add_menu()
        add_button.setMenu(self.add_menu)
        remove_button.clicked.connect(self.remove_filter)
        list_buttons = QHBoxLayout()
        list_buttons.addWidget(add_button)
        list_buttons.addWidget(remove_button)
        manage_button = QPushButton("Manage filters\u2026")
        manage_button.clicked.connect(self.manage_filters)
        for button in (add_button, remove_button, manage_button):
            button.setAutoDefault(False)
        list_panel = QWidget()
        list_panel.setFixedWidth(FILTER_LIST_WIDTH)
        list_layout = QVBoxLayout(list_panel)
        list_layout.setContentsMargins(0, 0, 0, 0)
        list_layout.addWidget(self.filter_list)
        list_layout.addLayout(list_buttons)
        list_layout.addWidget(manage_button)

        self.settings_layout = QVBoxLayout()
        self.control_fields = {}
        settings_pane = QFrame()
        settings_pane.setObjectName("section")
        settings_pane_layout = QHBoxLayout(settings_pane)
        settings_pane_layout.addWidget(list_panel)
        settings_pane_layout.addLayout(self.settings_layout, 1)

        meter_pane = QFrame()
        meter_pane.setObjectName("section")
        meter_layout = QVBoxLayout(meter_pane)
        self.meter_label = QLabel()
        self.meter = PeakMeter(manager)
        self.spectrum = SpectrumAnalyzer(manager)
        meter_layout.addWidget(self.meter_label)
        meter_layout.addWidget(self.meter)
        meter_layout.addWidget(self.spectrum, 1)

        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.addWidget(settings_pane)
        self.splitter.addWidget(meter_pane)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(SECTION_GAP)  # The gap between the sections is what you drag
        self.splitter.setStyleSheet("QFrame#section { border: 1px solid palette(mid); border-radius: 6px; }"
                                    "QSplitter::handle { background: transparent; }")
        self.splitter.setStretchFactor(0, 1)  # Resizing the window changes the upper part
        self.splitter.setStretchFactor(1, 0)
        meter_height = manager.store.data["filters_meter_height"] or METER_PANE_HEIGHT
        upper_height = self.height() - meter_height - SECTION_GAP
        self.splitter.setSizes([max(upper_height, 1), meter_height])
        self.splitter.splitterMoved.connect(self.remember_meter_height)
        layout = QVBoxLayout(self)
        layout.addWidget(self.splitter)

        self.fill()
        self.filter_list.currentRowChanged.connect(self.show_settings)
        self.filter_list.itemChanged.connect(self.toggle_filter)
        self.filter_list.model().rowsMoved.connect(self.reorder_filters, Qt.ConnectionType.QueuedConnection)
        manager.changed.connect(self.update_meter)
        manager.filters_failed.connect(self.show_failure)
        manager.filter_values_changed.connect(self.show_current_values)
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
                self.add_menu.addAction(title, lambda kind=kind: self.add_filter(kind))

    def manage_filters(self):
        ManageFiltersDialog(self.manager, self).exec()
        self.fill_add_menu()

    def fill(self, selected_row=0):
        with QSignalBlocker(self.filter_list):
            self.filter_list.clear()
            for entry in self.chain:
                title, _ = filters.filter_definition(entry["type"])
                list_item = QListWidgetItem(f"\u2630  {title}")
                list_item.setData(Qt.ItemDataRole.UserRole, entry["id"])
                list_item.setFlags(list_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                list_item.setCheckState(Qt.CheckState.Checked if entry["enabled"] else Qt.CheckState.Unchecked)
                self.filter_list.addItem(list_item)
            self.filter_list.setCurrentRow(min(selected_row, len(self.chain) - 1))
        self.show_settings(self.filter_list.currentRow())

    def change_chain(self, new_chain, selected_row=0):
        self.manager.set_filters(self.item_id, new_chain)
        self.chain = new_chain
        self.fill(selected_row)
        self.update_meter()

    def add_filter(self, kind):
        values = {control: default for control, _, _, _, default in filters.FILTERS[kind][1]}
        entry = {"id": str(uuid.uuid4()), "type": kind, "enabled": True, "values": values}
        self.change_chain([*self.chain, entry], len(self.chain))

    def remove_filter(self):
        row = self.filter_list.currentRow()
        if row >= 0:
            self.change_chain(self.chain[:row] + self.chain[row + 1:], row)

    def toggle_filter(self, list_item):
        row = self.filter_list.row(list_item)
        chain = [dict(entry) for entry in self.chain]
        chain[row]["enabled"] = list_item.checkState() == Qt.CheckState.Checked
        self.change_chain(chain, row)

    def reorder_filters(self):
        entries_by_id = {entry["id"]: entry for entry in self.chain}
        ordered_ids = [
            self.filter_list.item(row).data(Qt.ItemDataRole.UserRole) for row in range(self.filter_list.count())
        ]
        self.change_chain([entries_by_id[entry_id] for entry_id in ordered_ids], self.filter_list.currentRow())

    def show_settings(self, row):
        self.control_fields = {}
        while self.settings_layout.count():
            previous_panel = self.settings_layout.takeAt(0).widget()
            previous_panel.hide()
            previous_panel.deleteLater()
        if row < 0:
            return

        entry = self.chain[row]
        if entry["type"] not in filters.FILTERS:
            missing_label = QLabel("The plugin of this filter is not installed.")
            missing_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.settings_layout.addWidget(missing_label)
            return

        panel = QWidget()
        form = QFormLayout(panel)
        for control_definition in filters.FILTERS[entry["type"]][1]:
            control, label, low, high, default = control_definition
            scale, decimals = filters.display_format(entry["type"], control_definition)
            current_value = entry["values"].get(control, default)
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(0, STEPS)
            slider.setValue(round((current_value - low) / (high - low) * STEPS))
            number_field = QDoubleSpinBox()
            number_field.setDecimals(decimals)
            number_field.setRange(low * scale, high * scale)
            number_field.setSingleStep(10 ** -decimals)
            number_field.setValue(current_value * scale)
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
            self.control_fields[control] = (number_field, slider, low, high, scale, default)
            control_row = QHBoxLayout()
            control_row.addWidget(number_field)
            control_row.addWidget(slider, 1)
            form.addRow(label, control_row)
        reset_button = QPushButton("Reset defaults")
        reset_button.setAutoDefault(False)
        reset_button.clicked.connect(lambda: self.reset_filter(row))
        form.addRow(reset_button)
        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setWidget(panel)
        self.settings_layout.addWidget(scroll_area)

    def reset_filter(self, row):
        chain = [dict(entry) for entry in self.chain]
        chain[row]["values"] = {
            control: default for control, _, _, _, default in filters.FILTERS[chain[row]["type"]][1]
        }
        self.change_chain(chain, row)

    def update_meter(self):
        item = self.manager.store.items.get(self.item_id)
        if item is None:
            self.reject()
            return

        if item["filters"] is not self.chain:
            self.chain = item["filters"]
            self.fill(max(self.filter_list.currentRow(), 0))
        self.show_current_values()
        self.meter_label.setText("Filtered level" if self.manager.has_active_filters(self.item_id) else "Unfiltered level")
        target = self.manager.meter_target(self.item_id)
        self.meter.set_target(target)
        self.spectrum.set_target(target)

    def show_current_values(self):
        for control, (number_field, slider, low, high, scale, default) in self.control_fields.items():
            value = self.chain[self.filter_list.currentRow()]["values"].get(control, default)
            if number_field.value() == round(value * scale, number_field.decimals()):
                continue
            with QSignalBlocker(number_field), QSignalBlocker(slider):
                number_field.setValue(value * scale)
                slider.setValue(round((value - low) / (high - low) * STEPS))

    def show_failure(self, item_id, message):
        if item_id == self.item_id:
            self.update_meter()
            QMessageBox.warning(self, "Filters", message)

    def close_meter(self):
        self.manager.changed.disconnect(self.update_meter)
        self.manager.filters_failed.disconnect(self.show_failure)
        self.manager.filter_values_changed.disconnect(self.show_current_values)
        self.meter.set_target(None)
        self.spectrum.set_target(None)