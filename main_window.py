import os
import subprocess
import sys

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMainWindow, QMessageBox, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from device_widget import DeviceWidget
from device_dialog import DeviceDialog
from pipewire_manager import SOURCE_MEDIA_CLASSES


class MainWindow(QMainWindow):
    def __init__(self, pipewire_manager):
        super().__init__()
        self.setObjectName("mainWindow")
        self.setWindowTitle("PipeMixer")
        self.pipewire_manager = pipewire_manager
        self.device_widgets = {}
        self.column_layouts = {}
        self.scroll_areas = []

        self.menuBar().setNativeMenuBar(False)
        audio_menu = self.menuBar().addMenu("Audio")
        audio_menu.addAction("Restart PipeWire").triggered.connect(self.restart_pipewire)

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
            cards_container = QWidget()
            cards_container.setObjectName(f"{column_name}Container")
            cards_layout = QVBoxLayout(cards_container)
            cards_layout.addStretch()
            scroll_area.setWidget(cards_container)
            column_layout.addWidget(scroll_area)

            self.scroll_areas.append(scroll_area)
            self.column_layouts[column_name] = cards_layout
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
                removed_widget.hide()
                removed_widget.deleteLater()

        for column_name, column_items in (("sources", store.sources), ("outputs", store.outputs)):
            cards_layout = self.column_layouts[column_name]
            for item_id in column_items:
                if item_id in self.device_widgets:
                    self.device_widgets[item_id].refresh()
                    continue

                device_widget = DeviceWidget(self.pipewire_manager, item_id)
                cards_layout.insertWidget(cards_layout.count() - 1, device_widget)
                self.device_widgets[item_id] = device_widget

        # Deferred so that new cards are shown and measured first
        QTimer.singleShot(0, self.equalize_columns)

    def equalize_columns(self):
        # Both columns get the same minimum: whatever the widest card on either side needs
        width = max(
            area.widget().minimumSizeHint().width()
            + area.verticalScrollBar().sizeHint().width()
            + 2 * area.frameWidth()
            for area in self.scroll_areas
        )
        for area in self.scroll_areas:
            area.setMinimumWidth(width)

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
            self.pipewire_manager.add_item(node_id, "outputs")

    def restart_pipewire(self):
        answer = QMessageBox.question(
            self, "Restart PipeWire", "Restart PipeWire? Sound will cut out for a moment and PipeMixer will reopen."
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        try:
            subprocess.run(
                ["systemctl", "--user", "restart", "pipewire", "pipewire-pulse", "wireplumber"],
                check=True,
                capture_output=True,
                text=True,
                timeout=20,
            )
        except (OSError, subprocess.SubprocessError) as error:
            details = getattr(error, "stderr", None) or str(error)
            QMessageBox.warning(self, "Restart PipeWire", f"Could not restart PipeWire:\n{details}")

        # The old connection does not survive a restart, so start the app again
        store = self.pipewire_manager.store
        store.window_size = (self.width(), self.height())
        store.save()
        os.execv(sys.executable, [sys.executable, *sys.argv])

    def closeEvent(self, event):
        self.pipewire_manager.store.window_size = (self.width(), self.height())
        super().closeEvent(event)