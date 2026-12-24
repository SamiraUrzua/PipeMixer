import math
import subprocess

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QRegion
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMainWindow, QMessageBox, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from card_controls import ReorderContainer
from device_widget import DeviceWidget
from device_dialog import DeviceDialog
from pipewire_manager import SOURCE_MEDIA_CLASSES
from x11_window_watcher import X11WindowWatcher



class MainWindow(QMainWindow):
    def __init__(self, pipewire_manager):
        super().__init__()
        self.setObjectName("mainWindow")
        self.setWindowTitle("PipeMixer")
        self.pipewire_manager = pipewire_manager
        self.device_widgets = {}
        self.column_layouts = {}
        self.scroll_areas = []
        self.window_watcher = None
        if QGuiApplication.platformName() == "xcb":
            self.window_watcher = X11WindowWatcher(self)
            self.window_watcher.changed.connect(self.pause_unseen_meters)

        self.menuBar().setNativeMenuBar(False)
        settings_menu = self.menuBar().addMenu("Settings")
        settings_menu.setObjectName("settingsMenu")
        show_peaks_action = settings_menu.addAction("Show peak meters")
        show_peaks_action.setCheckable(True)
        show_peaks_action.setChecked(pipewire_manager.store.show_peaks)
        show_peaks_action.setEnabled(pipewire_manager.peaks is not None)
        show_peaks_action.toggled.connect(self.set_show_peaks)
        settings_menu.addAction("Restart PipeWire").triggered.connect(self.restart_pipewire)

        central_widget = QWidget()
        columns_layout = QHBoxLayout(central_widget)
        self.setCentralWidget(central_widget)

        for column_name, title, button_text, add_handler in (
            ("sources", "Sources", "+ Add source", self.add_source),
            ("outputs", "Outputs", "+ Add output", self.add_output),
        ):
            column_layout = QVBoxLayout()

            header_row = QHBoxLayout()
            title_label = QLabel(title)
            title_label.setObjectName(f"{column_name}Title")
            add_button = QPushButton(button_text)
            add_button.setObjectName(f"{column_name}AddButton")
            add_button.setProperty("role", "primary")
            add_button.clicked.connect(add_handler)
            header_row.addWidget(title_label)
            header_row.addStretch()
            header_row.addWidget(add_button)
            column_layout.addLayout(header_row)

            scroll_area = QScrollArea()
            scroll_area.setObjectName(f"{column_name}ScrollArea")
            scroll_area.setWidgetResizable(True)
            scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            # Ignore the content's preferred width so both columns share the window equally
            scroll_area.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
            cards_container = ReorderContainer(scroll_area, self.move_device)
            cards_container.cards_layout.setSpacing(10)
            cards_container.cards_layout.addStretch()
            cards_container.setObjectName(f"{column_name}Container")
            scroll_area.setWidget(cards_container)
            column_layout.addWidget(scroll_area)
            scroll_area.verticalScrollBar().valueChanged.connect(self.pause_unseen_meters)
            scroll_area.verticalScrollBar().rangeChanged.connect(self.pause_unseen_meters)

            self.scroll_areas.append(scroll_area)
            self.column_layouts[column_name] = cards_container.cards_layout
            columns_layout.addLayout(column_layout, 1)

        if pipewire_manager.store.window_size:
            self.resize(*pipewire_manager.store.window_size)

        pipewire_manager.changed.connect(self.refresh)
        self.refresh()

    def refresh(self):
        store = self.pipewire_manager.store

        for item_id in list(self.device_widgets):
            if item_id not in store.items:
                removed_widget = self.device_widgets.pop(item_id)
                removed_widget.peak_meter.set_target(None)
                removed_widget.hide()
                removed_widget.deleteLater()

        for column_name, column_items in (("sources", store.sources), ("outputs", store.outputs)):
            cards_layout = self.column_layouts[column_name]
            for position, item_id in enumerate(column_items):
                if item_id in self.device_widgets:
                    device_widget = self.device_widgets[item_id]
                    if cards_layout.indexOf(device_widget) != position:
                        cards_layout.removeWidget(device_widget)
                        cards_layout.insertWidget(position, device_widget)
                    device_widget.refresh()
                    continue

                device_widget = DeviceWidget(self.pipewire_manager, item_id)
                cards_layout.insertWidget(position, device_widget)
                self.device_widgets[item_id] = device_widget

        QTimer.singleShot(0, self.equalize_columns)

    def move_device(self, item_id, position):
        self.pipewire_manager.store.move_item(item_id, position)
        self.refresh()

    def set_show_peaks(self, show_peaks):
        self.pipewire_manager.store.show_peaks = show_peaks
        self.pipewire_manager.refresh_ui()

    def pause_unseen_meters(self):
        window_handle = self.windowHandle()
        window_unseen = self.isMinimized() or window_handle is None or not window_handle.isExposed()
        covering_region = QRegion()
        if self.window_watcher is not None and not window_unseen:
            covering_rectangles = self.window_watcher.covering_rectangles(int(self.winId()))
            if covering_rectangles is None:
                window_unseen = True
            else:
                pixel_ratio = self.devicePixelRatioF()
                for left, top, right, bottom in covering_rectangles:
                    covering_region += QRect(
                        QPoint(math.ceil(left / pixel_ratio), math.ceil(top / pixel_ratio)),
                        QPoint(math.floor(right / pixel_ratio) - 1, math.floor(bottom / pixel_ratio) - 1),
                    )

        for device_widget in self.device_widgets.values():
            peak_meter = device_widget.peak_meter
            shown_region = peak_meter.visibleRegion().translated(peak_meter.mapTo(self, QPoint(0, 0)))
            peak_meter.set_paused(window_unseen or shown_region.subtracted(covering_region).isEmpty())

    def showEvent(self, event):
        super().showEvent(event)
        self.windowHandle().installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Expose and watched is self.windowHandle():
            self.pause_unseen_meters()
        return super().eventFilter(watched, event)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self.pause_unseen_meters()

    def equalize_columns(self):
        width = max(
            area.widget().minimumSizeHint().width()
            + area.verticalScrollBar().sizeHint().width()
            + 2 * area.frameWidth()
            for area in self.scroll_areas
        )
        for area in self.scroll_areas:
            area.setMinimumWidth(width)
        self.pause_unseen_meters()

    def add_source(self):
        dialog = DeviceDialog(self.pipewire_manager, SOURCE_MEDIA_CLASSES, self)
        if dialog.exec() and dialog.selected_node_id() is not None:
            self.pipewire_manager.add_item(dialog.selected_node_id(), "sources")

    def add_output(self):
        dialog = DeviceDialog(self.pipewire_manager, ("Audio/Sink",), self, title="Add output", offers_virtual_mic=True)
        if not dialog.exec():
            return

        virtual_mic_name = dialog.virtual_mic_name()
        node_id = dialog.selected_node_id()
        if virtual_mic_name:
            self.pipewire_manager.add_virtual_mic(virtual_mic_name)
        elif node_id is not None:
            self.pipewire_manager.add_item(node_id, "outputs", dialog.selected_port_name())

    def restart_pipewire(self):
        answer = QMessageBox.question(
            self,
            "Restart PipeWire",
            "Restart PipeWire?\n\n"
            "All sound and recording will be interrupted, including calls and streams. "
            "Some apps may stay silent or lose their microphone until you restart them.\n\n"
            "PipeMixer will reconnect automatically.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        # The meters are stopped here so that they start again on the new server, even if node IDs repeat
        for device_widget in self.device_widgets.values():
            device_widget.peak_meter.set_target(None)

        try:
            self.pipewire_manager.restart_pipewire()
        except (OSError, subprocess.SubprocessError) as error:
            details = getattr(error, "stderr", None) or str(error)
            QMessageBox.warning(self, "Restart PipeWire", f"Could not restart PipeWire:\n{details}")

    def closeEvent(self, event):
        self.pipewire_manager.store.window_size = (self.width(), self.height())
        super().closeEvent(event)