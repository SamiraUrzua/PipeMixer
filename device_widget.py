import re
from pathlib import Path

from PySide6.QtCore import Property, QEvent, QPoint, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QSizePolicy, QStyle, QToolButton, QVBoxLayout, QWidget

import filters
from card_controls import CheckMenu, DraggableFrame, ElidedLabel, MuteButton, ReorderContainer, VolumeSlider, tinted_pixmap
from filters_window import FiltersWindow
from peak_meter import PeakMeter
from pipewire_manager import MAXIMUM_VOLUME_PERCENT
from priority_popup import PriorityPopup
from store import MAXIMUM_NAME_LENGTH
from theme import theme

VOLUME_SEND_INTERVAL_MILLISECONDS = 50
VOLUME_EDIT_WIDTH = 60
MINIMUM_ICON_LIGHTNESS = 60
MAXIMUM_ICON_LIGHTNESS = 150


def is_hard_to_see(pixmap):
    average_color = pixmap.toImage().scaled(
        1, 1, mode=Qt.TransformationMode.SmoothTransformation
    ).pixelColor(0, 0)
    if theme.is_light:
        return average_color.lightness() > MAXIMUM_ICON_LIGHTNESS
    return average_color.lightness() < MINIMUM_ICON_LIGHTNESS


def load_icon(icon_name, icon_size):
    pixmap = QIcon.fromTheme(icon_name).pixmap(icon_size, icon_size)
    if not pixmap.isNull() and (Path(__file__).with_name("icons") / f"{icon_name}.svg").exists():
        if is_hard_to_see(pixmap):
            pixmap = QPixmap()
    for bundled_name in (icon_name, "application-x-executable"):
        bundled_path = Path(__file__).with_name("icons") / f"{bundled_name}.svg"
        if pixmap.isNull() and bundled_path.exists():
            pixmap = QIcon(str(bundled_path)).pixmap(icon_size, icon_size)
            if theme.is_light and is_hard_to_see(pixmap):
                pixmap = tinted_pixmap(pixmap, theme.color("text"))
    return pixmap


def style_color(attribute_name):
    def read_color(widget):
        return getattr(widget, attribute_name, QColor())

    def write_color(widget, color):
        setattr(widget, attribute_name, color)
        widget.update()

    return Property(QColor, read_color, write_color)


class DeviceWidget(DraggableFrame):
    microphone_glow_color = style_color("_microphone_glow_color")
    speaker_glow_color = style_color("_speaker_glow_color")

    def __init__(self, pipewire_manager, item_id, parent=None):
        super().__init__(item_id, parent)
        self.setObjectName("deviceWidget")
        self.pipewire_manager = pipewire_manager
        self.store = pipewire_manager.store
        self.is_output = item_id in self.store.outputs
        self.shown_rows = None
        self.jack = None
        self.volume_label = None
        self.volume_edit = None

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
        self.name_edit.setMaxLength(MAXIMUM_NAME_LENGTH)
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
        if not self.is_output:
            self.offline_filters_button = QPushButton("Filters")
            self.offline_filters_button.setObjectName("filtersButton")
            self.offline_filters_button.setProperty("role", "card")
            self.offline_filters_button.clicked.connect(self.open_filters)
            title_row.addWidget(self.offline_filters_button)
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
        self.volume_label.setCursor(Qt.CursorShape.IBeamCursor)
        self.volume_label.setToolTip("Click to type a volume")
        self.volume_label.installEventFilter(self)
        self.volume_edit = QLineEdit()
        self.volume_edit.setFixedWidth(VOLUME_EDIT_WIDTH)
        self.volume_edit.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.volume_edit.installEventFilter(self)
        self.volume_edit.editingFinished.connect(self.finish_volume_edit)
        self.volume_edit.hide()
        self.volume_timer = QTimer(self)
        self.volume_timer.setSingleShot(True)
        self.volume_timer.setInterval(VOLUME_SEND_INTERVAL_MILLISECONDS)
        self.volume_timer.timeout.connect(self.send_volume)
        self.peak_meter = PeakMeter(pipewire_manager)
        self.level_grid.addWidget(self.volume_slider, 0, 0)
        self.level_grid.addWidget(self.peak_meter, 1, 0)
        self.level_grid.setRowMinimumHeight(2, 4)
        self.level_grid.addWidget(self.volume_label, 0, 1, 3, 1)
        self.level_grid.addWidget(self.volume_edit, 0, 1, 3, 1)
        self.level_grid.addWidget(self.mute_button, 0, 2, 3, 1)
        card_layout.addWidget(self.level_block)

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
            self.sources_menu = CheckMenu(self)
            self.sources_menu.aboutToShow.connect(self.fill_sources_menu)
            section_button.setMenu(self.sources_menu)
            self.priority_button = QPushButton("Priority")
            self.priority_button.setObjectName("filtersButton")
            self.priority_button.setProperty("role", "card")
            self.priority_button.setToolTip("Lower the other sources while the chosen ones are heard")
            self.priority_button.clicked.connect(self.open_priority_popup)
        else:
            section_button = QPushButton("Filters")
            section_button.setObjectName("filtersButton")
            section_button.clicked.connect(self.open_filters)
            self.toggle_all_button = QPushButton()
            self.toggle_all_button.setProperty("role", "card")
            self.toggle_all_button.clicked.connect(
                lambda: self.pipewire_manager.filter_controller.toggle_all_filters(self.item_id)
            )
        section_button.setProperty("role", "card")
        self.section_button = section_button

        section_row.addWidget(self.section_toggle)
        if not self.is_output:
            section_row.addWidget(self.toggle_all_button)
        section_row.addStretch()
        if self.is_output:
            section_row.addWidget(self.priority_button)
        section_row.addWidget(section_button)
        card_layout.addLayout(section_row)

        self.rows_container = ReorderContainer(None, self.move_row)
        self.rows_container.setObjectName("connectedSources")
        self.rows_layout = self.rows_container.cards_layout
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(4)
        card_layout.addWidget(self.rows_container)

        theme.changed.connect(self.refresh_icons)
        self.refresh()

    def refresh_icons(self):
        self.mute_button.show_icons()
        self.shown_rows = None
        self.refresh()

    def refresh(self):
        item = self.store.items.get(self.item_id)
        if item is None:
            return

        manager = self.pipewire_manager
        node_ids = manager.nodes_for_item(self.item_id)
        offline = not node_ids
        inactive = not offline and not manager.is_port_active(self.item_id)
        unplugged = not offline and not manager.is_port_available(self.item_id)
        collapsed = offline or inactive or unplugged
        muted = bool(item["muted"])
        media_class = manager.nodes[node_ids[0]]["media.class"] if node_ids else ""
        is_sink = media_class == "Audio/Sink"

        is_default = manager.is_default(self.item_id)
        self.default_button.setEnabled(not unplugged)
        self.default_button.setVisible(media_class.startswith("Audio/"))
        self.default_button.setChecked(is_default)
        self.default_button.setText("\u2713 Default" if is_default else "Set default")
        self.default_button.setToolTip(f"Default {'output' if is_sink else 'input'} device")

        icon_size = self.style().pixelMetric(QStyle.PixelMetric.PM_LargeIconSize)
        self.icon_label.setPixmap(load_icon(item["icon"], icon_size))
        status = " (offline)" if offline else " (unplugged)" if unplugged else " (inactive)" if inactive else ""
        self.name_label.setText(f"{item['display_name']}{status}")

        self.level_block.setVisible(not collapsed)
        self.refresh_level(item, collapsed)

        device_kind = "speaker" if is_sink else "microphone"
        if self.default_button.property("kind") != device_kind:
            self.default_button.setProperty("kind", device_kind)
            self.default_button.style().unpolish(self.default_button)
            self.default_button.style().polish(self.default_button)
        jack = device_kind if is_default else None
        if jack != self.jack:
            self.jack = jack
            self.update()
        if self.property("offline") != collapsed or self.property("muted") != muted:
            self.setProperty("offline", collapsed)
            self.setProperty("muted", muted)
            for widget in (self, *self.findChildren(QWidget)):
                widget.style().unpolish(widget)
                widget.style().polish(widget)

        self.refresh_rows(item, collapsed)

    def refresh_level(self, item, collapsed):
        volume, muted = item["volume"], bool(item["muted"])
        show_peaks = self.store.data["show_peaks"] and not collapsed
        self.peak_meter.setVisible(show_peaks)
        self.peak_meter.set_target(self.pipewire_manager.meter_target(self.item_id) if show_peaks and not muted else None)
        self.peak_meter.set_muted(muted)
        self.level_grid.removeWidget(self.volume_slider)
        self.level_grid.addWidget(self.volume_slider, 0, 0, 1 if show_peaks else 3, 1)

        self.mute_button.setChecked(muted)
        if not (self.volume_slider.isSliderDown() or self.volume_timer.isActive()):
            self.volume_slider.blockSignals(True)
            self.volume_slider.setMaximum(MAXIMUM_VOLUME_PERCENT if self.store.data["allow_volume_boost"] else 100)
            self.volume_slider.setValue(round((volume or 0) * 100))
            self.volume_slider.blockSignals(False)
            self.volume_label.setText("" if volume is None else f"{round(volume * 100)}%")

    def refresh_rows(self, item, collapsed):
        if self.is_output:
            sources = self.store.sources
            rows = [
                (
                    connection["source_id"],
                    sources[connection["source_id"]]["display_name"],
                    sources[connection["source_id"]]["icon"],
                    connection["enabled"],
                    not self.pipewire_manager.nodes_for_item(connection["source_id"]),
                )
                for connection in self.store.connections
                if connection["output_id"] == self.item_id
            ]
            is_lowering = self.pipewire_manager.priority_controller.is_lowering(self.item_id)
            self.priority_button.setText("Lowering" if is_lowering else "Priority")
            self.priority_button.setVisible(not collapsed)
            highlighted_buttons, is_active = [self.priority_button], self.store.has_priority(self.item_id)
        else:
            rows = [
                (entry["id"], filters.filter_title(entry), None, entry["enabled"], False)
                for entry in item.get("filters", [])
            ]
            self.offline_filters_button.setVisible(collapsed)
            highlighted_buttons = [self.section_button, self.offline_filters_button]
            is_active = self.store.has_active_filters(self.item_id)
            self.toggle_all_button.setText("Turn all off" if is_active else "Turn all on")
            self.toggle_all_button.setVisible(bool(rows) and not collapsed)

        for highlighted_button in highlighted_buttons:
            if highlighted_button.property("active") != is_active:
                highlighted_button.setProperty("active", is_active)
                highlighted_button.style().unpolish(highlighted_button)
                highlighted_button.style().polish(highlighted_button)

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
            row_layout.setContentsMargins(8, 2, 8, 2)
            if icon_name is not None:
                row_icon = QLabel()
                row_icon.setObjectName("connectedSourceIcon")
                row_icon.setPixmap(load_icon(icon_name, row_icon_size))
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
                lambda checked, row_key=row_key: self.set_row_enabled(row_key, checked)
            )
            row_layout.addWidget(row_name, 1)
            row_layout.addWidget(enable_button)
            if self.is_output:
                disconnect_button = QPushButton("\u2715")
                disconnect_button.setProperty("role", "icon")
                disconnect_button.setAccessibleName("Remove")
                disconnect_button.setToolTip("Removes it from PipeMixer, the connection stays as it is")
                disconnect_button.clicked.connect(
                    lambda _, row_key=row_key: self.pipewire_manager.remove_connection(row_key, self.item_id)
                )
                row_layout.addWidget(disconnect_button)
            self.rows_layout.addWidget(row)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.jack is None:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        glow_color = QColor(self.microphone_glow_color if self.jack == "microphone" else self.speaker_glow_color)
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

        ordered_filter_ids = [entry["id"] for entry in self.store.items[self.item_id]["filters"]]
        ordered_filter_ids.remove(row_key)
        ordered_filter_ids.insert(position, row_key)
        self.shown_rows = None
        self.pipewire_manager.filter_controller.reorder_filters(self.item_id, ordered_filter_ids)

    def set_row_enabled(self, row_key, enabled):
        if self.is_output:
            self.pipewire_manager.set_connection(row_key, self.item_id, enabled)
            return

        self.shown_rows = None
        self.pipewire_manager.filter_controller.set_filter_enabled(self.item_id, row_key, enabled)

    def queue_volume(self, percent):
        self.volume_label.setText(f"{percent}%")
        if not self.volume_timer.isActive():
            self.volume_timer.start()

    def send_volume(self):
        self.pipewire_manager.set_volume(self.item_id, self.volume_slider.value() / 100)

    def open_filters(self):
        FiltersWindow.open_for(self.pipewire_manager, self.item_id, self.window().manage_filters)

    def open_priority_popup(self):
        popup = PriorityPopup(self.pipewire_manager, self.item_id, self)
        popup.adjustSize()
        button = self.priority_button
        position = button.mapToGlobal(QPoint(button.width() - popup.width(), button.height() + 4))
        screen_area = self.screen().availableGeometry()
        position.setX(max(position.x(), screen_area.left()))
        position.setY(min(position.y(), screen_area.bottom() - popup.height()))
        popup.move(position)
        popup.show()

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
            self.start_rename()
            return True

        is_left_press = event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton
        if watched is self.volume_label and is_left_press and self.volume_label.text():
            self.volume_edit.setText(self.volume_label.text().removesuffix("%"))
            self.volume_label.hide()
            self.volume_edit.show()
            self.volume_edit.setFocus()
            self.volume_edit.selectAll()
            return True

        if watched is self.name_edit and event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self.name_edit.hide()
            self.name_label.show()
            return True

        if watched is self.volume_edit and event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self.volume_edit.hide()
            self.volume_label.show()
            return True

        return super().eventFilter(watched, event)

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        menu.addAction("Rename", self.start_rename)
        if not self.is_output:
            menu.addAction("Filters", self.open_filters)
        can_set_default = self.default_button.isVisibleTo(self) and self.default_button.isEnabled()
        if can_set_default and not self.default_button.isChecked():
            menu.addAction("Set default", lambda: self.pipewire_manager.set_default(self.item_id))
        menu.addSeparator()
        menu.addAction("Remove", self.remove)
        menu.exec(event.globalPos())
        menu.deleteLater()

    def start_rename(self):
        self.name_edit.setText(self.store.items[self.item_id]["display_name"])
        self.name_label.hide()
        self.name_edit.show()
        self.name_edit.setFocus()
        self.name_edit.selectAll()

    def finish_volume_edit(self):
        if self.volume_edit.isHidden():
            return

        volume_text = self.volume_edit.text().strip().removesuffix("%").strip().replace(",", ".")
        self.volume_edit.hide()
        self.volume_label.show()
        if re.fullmatch(r"\d+(?:\.\d+)?", volume_text):
            self.volume_slider.setValue(round(min(float(volume_text), self.volume_slider.maximum())))

    def finish_rename(self):
        if self.name_edit.isHidden():
            return

        display_name = self.name_edit.text().strip()
        self.name_edit.hide()
        self.name_label.show()
        self.pipewire_manager.rename_item(self.item_id, display_name)

    def remove(self):
        item = self.store.items[self.item_id]
        if item.get("is_virtual"):
            title = "Remove virtual mic"
            message = (
                f"Delete the virtual mic \u201c{item['display_name']}\u201d?\n\nApps that record from it will lose it."
            )
        else:
            title = "Remove device"
            message = f"Remove \u201c{item['display_name']}\u201d from PipeMixer?"
        if self.store.has_filters(self.item_id):
            message += "\n\nIts filters and their settings will be lost."
        script_names = [script["name"] for script in self.store.scripts if f'"{self.item_id}"' in script["code"]]
        if script_names:
            message += f"\n\nThese scripts use it and will stop working: {', '.join(script_names)}."

        if QMessageBox.question(self, title, message) == QMessageBox.StandardButton.Yes:
            self.pipewire_manager.remove_item(self.item_id)