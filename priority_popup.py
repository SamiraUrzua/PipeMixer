from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QPainter, QPalette
from PySide6.QtWidgets import QFrame, QGridLayout, QLabel, QListWidget, QListWidgetItem, QSlider, QVBoxLayout

from audio_tap import FRAME_MILLISECONDS
from peak_meter import MINIMUM_DECIBELS, PeakMeter

POPUP_WIDTH = 380
SOURCE_LIST_HEIGHT = 160
VALUE_LABEL_WIDTH = 56


class TriggerMeter(PeakMeter):
    def __init__(self, pipewire_manager):
        super().__init__(pipewire_manager)
        self.trigger_level = MINIMUM_DECIBELS
        self.setFixedHeight(12)

    def set_trigger_level(self, trigger_level):
        self.trigger_level = trigger_level
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        trigger_position = self.width() * (self.trigger_level - MINIMUM_DECIBELS) / -MINIMUM_DECIBELS
        line_left = min(max(trigger_position - 1, 0), self.width() - 2)
        painter.fillRect(
            QRectF(line_left, 0, 2, self.height()), self.palette().color(QPalette.ColorRole.WindowText)
        )


class PriorityPopup(QFrame):
    def __init__(self, pipewire_manager, output_id, parent):
        super().__init__(parent, Qt.WindowType.Popup)
        self.setObjectName("secondaryWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setFixedWidth(POPUP_WIDTH)
        self.store = pipewire_manager.store
        self.priority_controller = pipewire_manager.priority_controller
        self.output_id = output_id
        settings = self.store.priority(output_id)

        layout = QVBoxLayout(self)
        has_sources = bool(self.store.sources)
        layout.addWidget(QLabel("Lower other sources when these are heard:" if has_sources else "Add a source first"))

        self.source_list = QListWidget()
        self.source_list.setMaximumHeight(SOURCE_LIST_HEIGHT)
        for source_id, source in self.store.sources.items():
            list_item = QListWidgetItem(source["display_name"])
            list_item.setData(Qt.ItemDataRole.UserRole, source_id)
            list_item.setFlags(list_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            is_priority = source_id in settings["source_ids"]
            list_item.setCheckState(Qt.CheckState.Checked if is_priority else Qt.CheckState.Unchecked)
            self.source_list.addItem(list_item)
        self.source_list.itemChanged.connect(self.save_sources)
        self.source_list.setVisible(has_sources)
        layout.addWidget(self.source_list)

        settings_grid = QGridLayout()
        settings_grid.setColumnStretch(1, 1)
        self.trigger_meter = TriggerMeter(pipewire_manager)
        self.trigger_meter.set_trigger_level(settings["trigger_level"])
        settings_grid.addWidget(QLabel("Level"), 0, 0)
        settings_grid.addWidget(self.trigger_meter, 0, 1)
        for row, (label, setting_name, minimum, maximum, steps_per_unit, describe) in enumerate((
            ("Trigger level", "trigger_level", MINIMUM_DECIBELS, 0, 1, lambda position: f"{position} dB"),
            ("Lower to", "lowered_volume", 0, 90, 100, lambda position: f"{position}%"),
            ("Restore after", "restore_seconds", 0, 50, 10, lambda position: f"{position / 10:.1f} s"),
        ), 1):
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(minimum, maximum)
            slider.setValue(round(settings[setting_name] * steps_per_unit))
            value_label = QLabel(describe(slider.value()))
            value_label.setFixedWidth(VALUE_LABEL_WIDTH)
            value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            def slider_moved(
                position, setting_name=setting_name, steps_per_unit=steps_per_unit, describe=describe,
                value_label=value_label
            ):
                self.store.set_priority(self.output_id, **{setting_name: position / steps_per_unit})
                value_label.setText(describe(position))
                self.trigger_meter.set_trigger_level(self.store.priority(self.output_id)["trigger_level"])

            slider.valueChanged.connect(slider_moved)
            settings_grid.addWidget(QLabel(label), row, 0)
            settings_grid.addWidget(slider, row, 1)
            settings_grid.addWidget(value_label, row, 2)
        layout.addLayout(settings_grid)

        self.meter_timer = QTimer(self)
        self.meter_timer.timeout.connect(self.show_level)
        self.meter_timer.start(FRAME_MILLISECONDS)

    def save_sources(self):
        list_items = [self.source_list.item(row) for row in range(self.source_list.count())]
        self.priority_controller.set_sources(
            self.output_id,
            [
                list_item.data(Qt.ItemDataRole.UserRole)
                for list_item in list_items
                if list_item.checkState() == Qt.CheckState.Checked
            ],
        )

    def show_level(self):
        if self.output_id in self.store.outputs:
            self.trigger_meter.advance(self.priority_controller.level(self.output_id), None)