from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QDoubleSpinBox, QFormLayout, QFrame, QHBoxLayout, QLabel,
                               QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton, QScrollArea, QSlider,
                               QSplitter, QVBoxLayout, QWidget)

import filters
from peak_meter import PeakMeter
from spectrum_analyzer import SpectrumAnalyzer

STEPS = 1000
FILTER_LIST_WIDTH = 320
NUMBER_FIELD_WIDTH = 110
METER_PANE_HEIGHT = 260
SECTION_GAP = 8


class FiltersWindow(QWidget):
    current = None

    @classmethod
    def open_for(cls, manager, item_id, manage_filters):
        """Only one filters window at a time."""
        if cls.current is not None and cls.current.item_id != item_id:
            cls.current.close()
        if cls.current is None:
            cls.current = cls(manager, item_id, manage_filters)
        cls.current.setWindowState(cls.current.windowState() & ~Qt.WindowState.WindowMinimized)
        cls.current.show()
        cls.current.raise_()
        cls.current.activateWindow()

    def __init__(self, manager, item_id, manage_filters):
        # A normal window rather than a dialog, so the window manager can minimize and maximize it
        super().__init__()
        self.setObjectName("secondaryWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self).activated.connect(self.close)
        self.manager, self.item_id = manager, item_id
        self.filter_controller = manager.filter_controller
        item = manager.store.items[item_id]
        self.chain = item.setdefault("filters", [])
        self.setWindowTitle(f"Filters: {item['display_name']}")
        self.resize(*(manager.store.data["filters_window_size"] or (1100, 640)))

        self.filter_list = QListWidget()
        self.filter_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        add_button, remove_button = QPushButton("+ Add"), QPushButton("Remove")
        add_button.setProperty("role", "primary")
        self.add_menu = QMenu(self)
        self.add_menu.aboutToShow.connect(self.fill_add_menu)
        add_button.setMenu(self.add_menu)
        remove_button.clicked.connect(self.remove_filter)
        list_buttons = QHBoxLayout()
        list_buttons.addWidget(add_button)
        list_buttons.addWidget(remove_button)
        manage_button = QPushButton("Manage filters\u2026")
        manage_button.clicked.connect(manage_filters)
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
        self.filter_controller.failed.connect(self.show_failure)
        self.filter_controller.values_changed.connect(self.show_current_values)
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
        for kind, (title, _) in list(filters.FILTERS.items()):
            if kind in enabled_kinds and filters.is_installed(kind) and filters.builtin_available(kind):
                self.add_menu.addAction(title, lambda kind=kind: self.add_filter(kind))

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

    def reload_chain(self, selected_row):
        self.chain = self.manager.store.items[self.item_id]["filters"]
        self.fill(selected_row)
        self.update_meter()

    def add_filter(self, kind):
        self.filter_controller.add_filter(self.item_id, kind)
        self.reload_chain(len(self.manager.store.items[self.item_id]["filters"]) - 1)

    def confirm_losing_settings(self, row, title, question):
        """Asks only when the filter has settings that differ from the defaults."""
        entry = self.chain[row]
        filter_title, controls = filters.filter_definition(entry["type"])
        default_values = {control.name: control.default for control in controls}
        if all(value == default_values.get(control_name) for control_name, value in entry["values"].items()):
            return True
        message = f"{question.format(filter_title)}\n\nIts current settings will be lost."
        return QMessageBox.question(self, title, message) == QMessageBox.StandardButton.Yes

    def remove_filter(self):
        row = self.filter_list.currentRow()
        if row >= 0 and self.confirm_losing_settings(row, "Remove filter", "Remove {}?"):
            self.filter_controller.remove_filter(self.item_id, self.chain[row]["id"])
            self.reload_chain(row)

    def toggle_filter(self, list_item):
        self.filter_controller.set_filter_enabled(
            self.item_id, list_item.data(Qt.ItemDataRole.UserRole), list_item.checkState() == Qt.CheckState.Checked
        )
        self.reload_chain(self.filter_list.row(list_item))

    def reorder_filters(self):
        ordered_ids = [
            self.filter_list.item(row).data(Qt.ItemDataRole.UserRole) for row in range(self.filter_list.count())
        ]
        self.filter_controller.reorder_filters(self.item_id, ordered_ids)
        self.reload_chain(self.filter_list.currentRow())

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
        for control in filters.FILTERS[entry["type"]][1]:
            scale, decimals = filters.display_format(entry["type"], control)
            current_value = entry["values"].get(control.name, control.default)
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(0, STEPS)
            slider.setValue(
                round((current_value - control.minimum) / (control.maximum - control.minimum) * STEPS)
            )
            number_field = QDoubleSpinBox()
            number_field.setDecimals(decimals)
            number_field.setRange(control.minimum * scale, control.maximum * scale)
            number_field.setSingleStep(10 ** -decimals)
            number_field.setValue(current_value * scale)
            number_field.setKeyboardTracking(False)
            number_field.setFixedWidth(NUMBER_FIELD_WIDTH)
            number_field.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            def slider_moved(position, control=control, scale=scale, number_field=number_field):
                value = control.minimum + (control.maximum - control.minimum) * position / STEPS
                number_field.setValue(value * scale)

            def number_changed(displayed_value, control=control, scale=scale, slider=slider):
                value = round(displayed_value / scale, 7)
                with QSignalBlocker(slider):
                    slider.setValue(round((value - control.minimum) / (control.maximum - control.minimum) * STEPS))
                self.filter_controller.set_filter_value(self.item_id, row, control.name, value)

            slider.valueChanged.connect(slider_moved)
            number_field.valueChanged.connect(number_changed)
            self.control_fields[control.name] = (number_field, slider, scale, control)
            control_row = QHBoxLayout()
            control_row.addWidget(number_field)
            control_row.addWidget(slider, 1)
            form.addRow(control.label, control_row)
        reset_button = QPushButton("Reset defaults")
        reset_button.clicked.connect(lambda: self.reset_filter(row))
        form.addRow(reset_button)
        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setWidget(panel)
        self.settings_layout.addWidget(scroll_area)

    def reset_filter(self, row):
        if self.confirm_losing_settings(row, "Reset defaults", "Reset {} to its defaults?"):
            self.filter_controller.reset_filter(self.item_id, self.chain[row]["id"])
            self.reload_chain(row)

    def update_meter(self):
        item = self.manager.store.items.get(self.item_id)
        if item is None:
            self.close()
            return

        if item["filters"] is not self.chain:
            self.chain = item["filters"]
            self.fill(max(self.filter_list.currentRow(), 0))
        self.show_current_values()
        self.meter_label.setText("Filtered level" if self.manager.store.has_active_filters(self.item_id) else "Unfiltered level")
        target = self.manager.meter_target(self.item_id)
        self.meter.set_target(target)
        self.spectrum.set_target(target)

    def show_current_values(self):
        for number_field, slider, scale, control in self.control_fields.values():
            value = self.chain[self.filter_list.currentRow()]["values"].get(control.name, control.default)
            if number_field.value() == round(value * scale, number_field.decimals()):
                continue
            with QSignalBlocker(number_field), QSignalBlocker(slider):
                number_field.setValue(value * scale)
                slider.setValue(round((value - control.minimum) / (control.maximum - control.minimum) * STEPS))

    def show_failure(self, item_id, message):
        if item_id == self.item_id:
            self.update_meter()
            QMessageBox.warning(self, "Filters", message)

    def closeEvent(self, event):
        if FiltersWindow.current is not self:
            super().closeEvent(event)
            return

        self.manager.changed.disconnect(self.update_meter)
        self.filter_controller.failed.disconnect(self.show_failure)
        self.filter_controller.values_changed.disconnect(self.show_current_values)
        self.meter.set_target(None)
        self.spectrum.set_target(None)
        super().closeEvent(event)
        FiltersWindow.current = None
        QTimer.singleShot(0, lambda: self.deleteLater())