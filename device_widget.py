from PySide6.QtCore import QEvent, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPen
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QSizePolicy, QStyle, QToolButton, QVBoxLayout, QWidget

import filters
from card_controls import DraggableFrame, ElidedLabel, MuteButton, ReorderContainer, VolumeSlider
from device_dialog import DeviceDialog
from filters_dialog import FiltersDialog, apply_filter_chain
from peak_meter import FILTERED, PeakMeter
from pipewire_manager import SOURCE_MEDIA_CLASSES

MAXIMUM_VOLUME_PERCENT = 150
VOLUME_SEND_INTERVAL_MILLISECONDS = 50


class DeviceWidget(DraggableFrame):
    def __init__(self, pipewire_manager, item_id, parent=None):
        super().__init__(item_id, parent)
        self.setObjectName("deviceWidget")
        self.pipewire_manager = pipewire_manager
        self.store = pipewire_manager.store
        self.is_output = item_id in self.store.outputs
        self.shown_rows = None
        item = self.store.items[item_id]

        card_layout = QVBoxLayout(self)
        card_layout.setContentsMargins(10, 8, 10, 8)
        card_layout.setSpacing(4)

        title_row = QHBoxLayout()
        self.icon_label = QLabel()
        self.icon_label.setObjectName("deviceIcon")
        self.name_label = ElidedLabel()
        self.name_label.setObjectName("deviceName")
        self.name_label.installEventFilter(self)
        self.name_edit = QLineEdit()
        self.name_edit.installEventFilter(self)
        self.name_edit.editingFinished.connect(self.finish_rename)
        self.name_edit.hide()
        title_row.addWidget(self.icon_label)
        title_row.addWidget(self.name_label, 1)
        title_row.addWidget(self.name_edit, 1)

        self.default_button = QPushButton()
        self.default_button.setObjectName("defaultButton")
        self.default_button.setProperty("role", "card")
        self.default_button.setCheckable(True)
        self.default_button.clicked.connect(lambda: self.pipewire_manager.set_default(self.item_id))
        remove_button = QPushButton("\u2715")
        remove_button.setProperty("role", "icon")
        remove_button.setAccessibleName("Remove")
        remove_button.clicked.connect(self.remove)
        title_row.addWidget(self.default_button)
        title_row.addWidget(remove_button)
        card_layout.addLayout(title_row)

        self.level_block = QWidget()
        self.level_block.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.level_grid = QGridLayout(self.level_block)
        self.level_grid.setContentsMargins(0, 0, 0, 0)
        self.level_grid.setHorizontalSpacing(8)
        self.level_grid.setVerticalSpacing(4)
        self.mute_button = MuteButton()
        self.mute_button.clicked.connect(lambda muted: self.pipewire_manager.set_mute(self.item_id, muted))
        self.volume_slider = VolumeSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(0, MAXIMUM_VOLUME_PERCENT)
        self.volume_slider.valueChanged.connect(self.queue_volume)
        self.volume_slider.sliderReleased.connect(self.refresh)
        self.volume_label = QLabel()
        self.volume_label.setObjectName("volumeLabel")
        self.volume_timer = QTimer(self)
        self.volume_timer.setSingleShot(True)
        self.volume_timer.setInterval(VOLUME_SEND_INTERVAL_MILLISECONDS)
        self.volume_timer.timeout.connect(self.send_volume)
        self.peak_meter = PeakMeter(pipewire_manager)
        self.level_grid.addWidget(self.volume_slider, 0, 0)
        self.level_grid.addWidget(self.peak_meter, 1, 0)
        self.level_grid.setRowMinimumHeight(2, 4)
        self.level_grid.addWidget(self.volume_label, 0, 1, 3, 1)
        self.level_grid.addWidget(self.mute_button, 0, 2, 3, 1)
        card_layout.addWidget(self.level_block)

        is_app = item["node_name"] and any(
            properties.get("node.name") == item["node_name"] and properties["media.class"].startswith("Stream/")
            for properties in pipewire_manager.nodes.values()
        )
        has_filters = not self.is_output and not is_app and item["icon"] != "application-x-executable"
        self.filters_button = None
        self.section_toggle = None
        if self.is_output or has_filters:
            self.section_title = "Sources" if self.is_output else "Filters"
            self.section_open_key = "sources_open" if self.is_output else "filters_open"

            section_row = QHBoxLayout()
            self.section_toggle = QToolButton()
            self.section_toggle.setObjectName("sourcesToggle")
            self.section_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            self.section_toggle.clicked.connect(self.toggle_section)

            if self.is_output:
                section_button = QPushButton("+ Connect")
                section_button.setObjectName("connectSourcesButton")
                self.sources_menu = QMenu(self)
                self.sources_menu.aboutToShow.connect(self.fill_sources_menu)
                section_button.setMenu(self.sources_menu)
            else:
                section_button = QPushButton("Filters")
                section_button.setObjectName("filtersButton")
                section_button.clicked.connect(
                    lambda: FiltersDialog.open_for(self.pipewire_manager, self.item_id, self.window())
                )
                self.filters_button = section_button
            section_button.setProperty("role", "card")
            self.section_button = section_button

            section_row.addWidget(self.section_toggle)
            section_row.addStretch()
            section_row.addWidget(section_button)
            card_layout.addLayout(section_row)

            self.rows_container = ReorderContainer(None, self.move_row)
            self.rows_container.setObjectName("connectedSources")
            self.rows_layout = self.rows_container.cards_layout
            self.rows_layout.setContentsMargins(0, 0, 0, 0)
            self.rows_layout.setSpacing(4)
            card_layout.addWidget(self.rows_container)

        self.refresh()

    def refresh(self):
        item = self.store.items.get(self.item_id)
        if item is None:
            return

        node_ids = self.pipewire_manager.nodes_for_item(self.item_id)
        offline = not node_ids
        inactive = not offline and not self.pipewire_manager.is_port_active(self.item_id)
        media_class = self.pipewire_manager.nodes[node_ids[0]]["media.class"] if node_ids else ""
        default_key = "default.audio.sink" if media_class == "Audio/Sink" else "default.audio.source"
        unplugged = not offline and not self.pipewire_manager.is_port_available(self.item_id)
        self.default_button.setEnabled(not unplugged)
        is_default = not inactive and self.pipewire_manager.default_node_names.get(default_key) == item["node_name"]
        self.default_button.setVisible(media_class.startswith("Audio/"))
        self.default_button.setChecked(is_default)
        self.default_button.setText("\u2713 Default" if is_default else "Set default")
        self.default_button.setToolTip(f"Default {'output' if media_class == 'Audio/Sink' else 'input'} device")
        peak_target = None
        if not item["muted"]:
            for node_id in [] if inactive else node_ids:
                properties = self.pipewire_manager.nodes[node_id]
                allows_suspend = properties["media.class"] != "Audio/Source"
                if allows_suspend and node_id not in self.pipewire_manager.running_node_ids:
                    continue

                if properties["media.class"].startswith("Stream/"):
                    peak_target = (node_id, None, int(properties.get("object.serial", node_id)), allows_suspend)
                elif properties["media.class"] == "Audio/Sink":
                    peak_target = (node_id, f"{item['node_name']}.monitor", None, allows_suspend)
                else:
                    peak_target = (node_id, item["node_name"], None, allows_suspend)
                break
        active = sum(entry["enabled"] for entry in item.get("filters", []))
        if self.filters_button is not None:
            self.filters_button.setProperty("active", bool(active))
            self.filters_button.style().unpolish(self.filters_button)
            self.filters_button.style().polish(self.filters_button)
        if active and not self.is_output:
            # A filtered mic shows its level after the filters
            audible = not item["muted"] and self.pipewire_manager.source_nodes(self.item_id)
            peak_target = (FILTERED, self.item_id) if node_ids and audible else None
        collapsed = self.store.data["offline_display"] != "normal" and (offline or inactive or unplugged)
        self.level_block.setVisible(not collapsed)
        show_peaks = self.store.data["show_peaks"] and self.pipewire_manager.peaks is not None and not collapsed
        self.peak_meter.setVisible(show_peaks)
        self.peak_meter.set_target(peak_target if show_peaks else None)
        self.level_grid.removeWidget(self.volume_slider)
        self.level_grid.addWidget(self.volume_slider, 0, 0, 1 if show_peaks else 3, 1)
        volume, muted = item["volume"], bool(item["muted"])
        icon_size = self.style().pixelMetric(QStyle.PixelMetric.PM_LargeIconSize)

        self.icon_label.setPixmap(QIcon.fromTheme(item["icon"]).pixmap(icon_size, icon_size))
        status = " (offline)" if offline else " (unplugged)" if unplugged else " (inactive)" if inactive else ""
        self.name_label.setText(f"{item['display_name']}{status}")

        if not (self.volume_slider.isSliderDown() or self.volume_timer.isActive()):
            self.volume_slider.blockSignals(True)
            self.volume_slider.setMaximum(MAXIMUM_VOLUME_PERCENT if self.store.data["allow_volume_boost"] else 100)
            self.volume_slider.setValue(round((volume or 0) * 100))
            self.volume_slider.blockSignals(False)
            self.volume_label.setText("" if volume is None else f"{round(volume * 100)}%")
        self.mute_button.setChecked(muted)
        self.peak_meter.set_muted(muted)

        jack = ("speaker" if media_class == "Audio/Sink" else "microphone") if is_default else ""
        dimmed = offline or inactive or unplugged
        if self.property("offline") != dimmed or self.property("muted") != muted or self.property("jack") != jack:
            self.setProperty("jack", jack)
            self.setProperty("offline", dimmed)
            self.setProperty("muted", muted)
            for widget in (self, *self.findChildren(QWidget)):
                widget.style().unpolish(widget)
                widget.style().polish(widget)

        if self.section_toggle is None:
            return

        if self.is_output:
            rows = [
                (
                    connection["source_id"],
                    self.store.items[connection["source_id"]]["display_name"],
                    self.store.items[connection["source_id"]]["icon"],
                    connection["enabled"],
                    not self.pipewire_manager.nodes_for_item(connection["source_id"]),
                )
                for connection in self.store.connections
                if connection["output_id"] == self.item_id
            ]
        else:
            rows = [
                (filter_index, filters.FILTERS[entry["type"]][0], None, entry["enabled"], False)
                for filter_index, entry in enumerate(item.get("filters", []))
            ]

        expanded = item.get(self.section_open_key, False) and bool(rows)
        self.section_toggle.setText(f"{self.section_title} ({len(rows)})")
        self.section_toggle.setEnabled(bool(rows))
        self.section_toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        self.section_toggle.setVisible(not collapsed)
        self.section_button.setVisible(not collapsed)
        self.rows_container.setVisible(expanded and not collapsed)

        if rows == self.shown_rows:
            return
        self.shown_rows = rows

        while self.rows_layout.count():
            old_row = self.rows_layout.takeAt(0).widget()
            old_row.hide()
            old_row.deleteLater()

        row_icon_size = self.style().pixelMetric(QStyle.PixelMetric.PM_SmallIconSize)
        for row_key, display_name, icon_name, enabled, row_offline in rows:
            row = DraggableFrame(row_key)
            row.setObjectName("connectedSourceRow")
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(8, 2, 0 if self.is_output else 8, 2)
            if icon_name is not None:
                row_icon = QLabel()
                row_icon.setObjectName("connectedSourceIcon")
                row_icon.setPixmap(QIcon.fromTheme(icon_name).pixmap(row_icon_size, row_icon_size))
                row_layout.addWidget(row_icon)
            row_name = ElidedLabel(f"{display_name} (offline)" if row_offline else display_name)
            row_name.setProperty("offline", row_offline)
            row_name.setObjectName("connectedSourceName")
            enable_button = QPushButton("On" if enabled else "Off")
            enable_button.setObjectName("enableButton")
            enable_button.setProperty("role", "card")
            enable_button.setCheckable(True)
            enable_button.setChecked(enabled)
            enable_button.clicked.connect(
                lambda checked, row_key=row_key: self.pipewire_manager.set_connection(row_key, self.item_id, checked)
                if self.is_output
                else self.change_filters(
                    [
                        dict(entry, enabled=checked) if filter_index == row_key else entry
                        for filter_index, entry in enumerate(self.store.items[self.item_id]["filters"])
                    ]
                )
            )
            row_layout.addWidget(row_name, 1)
            row_layout.addWidget(enable_button)
            if self.is_output:
                disconnect_button = QPushButton("\u2715")
                disconnect_button.setProperty("role", "icon")
                disconnect_button.setAccessibleName("Disconnect")
                disconnect_button.clicked.connect(
                    lambda _, row_key=row_key: self.pipewire_manager.remove_connection(row_key, self.item_id)
                )
                row_layout.addWidget(disconnect_button)
            self.rows_layout.addWidget(row)

    def paintEvent(self, event):
        super().paintEvent(event)
        jack = self.property("jack")
        if not jack:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        glow_color = QColor("#a8587e" if jack == "microphone" else "#5c9458")
        for inset in range(1, 8):
            glow_color.setAlphaF(0.5 * (1 - inset / 8) ** 2)
            painter.setPen(QPen(glow_color, 1))
            ring_area = QRectF(self.rect()).adjusted(inset + 0.5, inset + 0.5, -inset - 0.5, -inset - 0.5)
            painter.drawRoundedRect(ring_area, 12 - inset, 12 - inset)

    def toggle_section(self):
        item = self.store.items[self.item_id]
        item[self.section_open_key] = not item.get(self.section_open_key, False)
        self.store.save_later()
        self.refresh()

    def move_row(self, row_key, position):
        if self.is_output:
            self.store.move_connection(row_key, self.item_id, position)
            self.refresh()
            return

        current_chain = self.store.items[self.item_id]["filters"]
        reordered_chain = list(current_chain)
        reordered_chain.insert(position, reordered_chain.pop(row_key))
        if reordered_chain != current_chain:
            self.change_filters(reordered_chain)

    def change_filters(self, chain):
        if not apply_filter_chain(self.window(), self.pipewire_manager, self.item_id, chain):
            self.shown_rows = None
            self.refresh()

    def queue_volume(self, percent):
        self.volume_label.setText(f"{percent}%")
        if not self.volume_timer.isActive():
            self.volume_timer.start()

    def send_volume(self):
        self.pipewire_manager.set_volume(self.item_id, self.volume_slider.value() / 100)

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
            self.name_edit.hide()
            self.name_label.show()
            return True

        return super().eventFilter(watched, event)

    def finish_rename(self):
        if self.name_edit.isHidden():
            return

        display_name = self.name_edit.text().strip()
        self.name_edit.hide()
        self.name_label.show()
        self.pipewire_manager.rename_item(self.item_id, display_name)

    def contextMenuEvent(self, event):
        if self.store.items[self.item_id].get("is_virtual"):
            return

        menu = QMenu(self)
        reassociate_action = menu.addAction("Re-associate")
        if menu.exec(event.globalPos()) is not reassociate_action:
            return

        media_classes = ("Audio/Sink",) if self.is_output else SOURCE_MEDIA_CLASSES
        dialog = DeviceDialog(self.pipewire_manager, media_classes, self, title="Re-associate")
        if dialog.exec() and dialog.selected_node_id() is not None:
            self.pipewire_manager.reassociate_item(self.item_id, dialog.selected_node_id(), dialog.selected_port_name())

    def remove(self):
        item = self.store.items[self.item_id]
        if item.get("is_virtual"):
            answer = QMessageBox.question(
                self, "Remove virtual mic", f"Delete the virtual mic \u201c{item['display_name']}\u201d?"
            )
            if answer != QMessageBox.StandardButton.Yes:
                return

        self.pipewire_manager.remove_item(self.item_id)