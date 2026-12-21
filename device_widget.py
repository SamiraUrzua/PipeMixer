from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QSlider, QStyle, QToolButton, QVBoxLayout, QWidget

from input_dialog import InputDialog

MAXIMUM_VOLUME_PERCENT = 150


class DeviceWidget(QFrame):
    def __init__(self, pipewire_manager, item_id, parent=None):
        super().__init__(parent)
        self.setObjectName("deviceWidget")
        self.pipewire_manager = pipewire_manager
        self.store = pipewire_manager.store
        self.item_id = item_id
        self.is_output = item_id in self.store.outputs
        self.shown_sources = None

        layout = QVBoxLayout(self)

        title_row = QHBoxLayout()
        self.icon_label = QLabel()
        self.icon_label.setObjectName("deviceIcon")
        self.name_label = QLabel()
        self.name_label.setObjectName("deviceName")
        self.name_label.installEventFilter(self)
        self.name_edit = QLineEdit()
        self.name_edit.setObjectName("deviceNameEdit")
        self.name_edit.installEventFilter(self)
        self.name_edit.editingFinished.connect(self.finish_rename)
        self.name_edit.hide()
        remove_button = QPushButton("X")
        remove_button.setObjectName("removeButton")
        remove_button.clicked.connect(self.remove)
        title_row.addWidget(self.icon_label)
        title_row.addWidget(self.name_label, 1)
        title_row.addWidget(self.name_edit, 1)
        title_row.addWidget(remove_button)
        layout.addLayout(title_row)

        volume_row = QHBoxLayout()
        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setObjectName("volumeSlider")
        self.volume_slider.setRange(0, MAXIMUM_VOLUME_PERCENT)
        self.volume_slider.valueChanged.connect(
            lambda percent: self.pipewire_manager.set_volume(self.item_id, percent / 100)
        )
        self.volume_label = QLabel()
        self.volume_label.setObjectName("volumeLabel")
        self.mute_button = QPushButton("Mute")
        self.mute_button.setObjectName("muteButton")
        self.mute_button.setCheckable(True)
        self.mute_button.clicked.connect(lambda muted: self.pipewire_manager.set_mute(self.item_id, muted))
        volume_row.addWidget(self.volume_slider, 1)
        volume_row.addWidget(self.volume_label)
        volume_row.addWidget(self.mute_button)
        layout.addLayout(volume_row)

        if self.is_output:
            sources_header_row = QHBoxLayout()
            self.sources_toggle = QToolButton()
            self.sources_toggle.setObjectName("sourcesToggle")
            self.sources_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            self.sources_toggle.clicked.connect(
                lambda: self.pipewire_manager.set_sources_open(
                    self.item_id, not self.store.items[self.item_id]["sources_open"]
                )
            )
            connect_button = QPushButton("Connect sources")
            connect_button.setObjectName("connectSourcesButton")
            self.sources_menu = QMenu(self)
            self.sources_menu.aboutToShow.connect(self.fill_sources_menu)
            connect_button.setMenu(self.sources_menu)
            sources_header_row.addWidget(self.sources_toggle)
            sources_header_row.addStretch()
            sources_header_row.addWidget(connect_button)
            layout.addLayout(sources_header_row)

            self.sources_container = QWidget()
            self.sources_container.setObjectName("connectedSources")
            self.sources_layout = QVBoxLayout(self.sources_container)
            layout.addWidget(self.sources_container)

        self.refresh()

    def refresh(self):
        item = self.store.items.get(self.item_id)
        if item is None:
            return

        offline = not self.pipewire_manager.nodes_for_item(self.item_id)
        volume, muted = self.pipewire_manager.item_volume(self.item_id)
        icon_size = self.style().pixelMetric(QStyle.PixelMetric.PM_LargeIconSize)

        self.icon_label.setPixmap(QIcon.fromTheme(item["icon"]).pixmap(icon_size, icon_size))
        self.name_label.setText(f"{item['display_name']} (offline)" if offline else item["display_name"])

        self.volume_slider.setEnabled(not offline)
        self.mute_button.setEnabled(not offline)
        if not self.volume_slider.isSliderDown():
            self.volume_slider.blockSignals(True)
            self.volume_slider.setValue(round((volume or 0) * 100))
            self.volume_slider.blockSignals(False)
        self.volume_label.setText("" if volume is None else f"{round(volume * 100)}%")
        self.mute_button.setChecked(bool(muted))

        if self.property("offline") != offline or self.property("muted") != bool(muted):
            self.setProperty("offline", offline)
            self.setProperty("muted", bool(muted))
            for widget in (self, *self.findChildren(QWidget)):
                widget.style().unpolish(widget)
                widget.style().polish(widget)

        if not self.is_output:
            return

        connected_sources = [
            (
                connection["source_id"],
                self.store.items[connection["source_id"]]["display_name"],
                self.store.items[connection["source_id"]]["icon"],
                connection["enabled"],
            )
            for connection in self.store.connections
            if connection["output_id"] == self.item_id
        ]

        expanded = item["sources_open"] and bool(connected_sources)
        self.sources_toggle.setText(f"Sources ({len(connected_sources)})")
        self.sources_toggle.setEnabled(bool(connected_sources))
        self.sources_toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        self.sources_container.setVisible(expanded)

        if connected_sources == self.shown_sources:
            return
        self.shown_sources = connected_sources

        while self.sources_layout.count():
            old_row = self.sources_layout.takeAt(0).widget()
            old_row.hide()
            old_row.deleteLater()

        for source_id, display_name, icon_name, enabled in connected_sources:
            row = QWidget()
            row.setObjectName("connectedSourceRow")
            row_layout = QHBoxLayout(row)
            source_icon = QLabel()
            source_icon.setObjectName("connectedSourceIcon")
            source_icon.setPixmap(QIcon.fromTheme(icon_name).pixmap(icon_size, icon_size))
            source_name = QLabel(display_name)
            source_name.setObjectName("connectedSourceName")
            enable_button = QPushButton("On" if enabled else "Off")
            enable_button.setObjectName("enableButton")
            enable_button.setCheckable(True)
            enable_button.setChecked(enabled)
            enable_button.clicked.connect(
                lambda checked, source_id=source_id: self.pipewire_manager.set_connection(
                    source_id, self.item_id, checked
                )
            )
            disconnect_button = QPushButton("X")
            disconnect_button.setObjectName("disconnectButton")
            disconnect_button.clicked.connect(
                lambda _, source_id=source_id: self.pipewire_manager.remove_connection(source_id, self.item_id)
            )
            row_layout.addWidget(source_icon)
            row_layout.addWidget(source_name, 1)
            row_layout.addWidget(enable_button)
            row_layout.addWidget(disconnect_button)
            self.sources_layout.addWidget(row)

    def fill_sources_menu(self):
        self.sources_menu.clear()
        connected_source_ids = {
            connection["source_id"]
            for connection in self.store.connections
            if connection["output_id"] == self.item_id
        }

        for source_id, source in self.store.sources.items():
            action = self.sources_menu.addAction(source["display_name"])
            action.setCheckable(True)
            action.setChecked(source_id in connected_source_ids)
            action.triggered.connect(
                lambda checked, source_id=source_id: self.pipewire_manager.set_connection(source_id, self.item_id, True)
                if checked
                else self.pipewire_manager.remove_connection(source_id, self.item_id)
            )

        if self.sources_menu.isEmpty():
            self.sources_menu.addAction("Add a source first").setEnabled(False)

    def eventFilter(self, watched, event):
        if watched is self.name_label and event.type() == QEvent.Type.MouseButtonDblClick:
            self.name_edit.setText(self.store.items[self.item_id]["display_name"])
            self.name_label.hide()
            self.name_edit.show()
            self.name_edit.setFocus()
            self.name_edit.selectAll()
            return True

        if watched is self.name_edit and event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self.name_edit.setText(self.store.items[self.item_id]["display_name"])
            self.finish_rename()
            return True

        return super().eventFilter(watched, event)

    def finish_rename(self):
        if self.name_edit.isHidden():
            return

        display_name = self.name_edit.text().strip()
        self.name_edit.hide()
        self.name_label.show()
        if display_name:
            self.pipewire_manager.rename_item(self.item_id, display_name)

    def contextMenuEvent(self, event):
        if self.store.items[self.item_id].get("is_virtual"):
            return

        menu = QMenu(self)
        reassociate_action = menu.addAction("Re-associate")
        if menu.exec(event.globalPos()) is not reassociate_action:
            return

        dialog = InputDialog(
            self.pipewire_manager,
            self,
            title="Re-associate",
            group_labels=("Speakers and headphones",) if self.is_output else ("Microphones", "Apps"),
        )
        if dialog.exec() and dialog.selected_node_id() is not None:
            self.pipewire_manager.reassociate_item(self.item_id, dialog.selected_node_id())

    def remove(self):
        item = self.store.items[self.item_id]
        if item.get("is_virtual"):
            answer = QMessageBox.question(
                self, "Remove virtual mic", f"Delete the virtual mic \u201c{item['display_name']}\u201d?"
            )
            if answer != QMessageBox.StandardButton.Yes:
                return

        self.pipewire_manager.remove_item(self.item_id)