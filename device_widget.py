from PySide6.QtCore import QEvent, QPoint, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPen
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QSlider, QStyle, QStyleOptionSlider, QToolButton, QVBoxLayout, QWidget

import filters
from device_dialog import DeviceDialog
from filters_dialog import FiltersDialog
from peak_meter import PeakMeter
from pipewire_manager import SOURCE_MEDIA_CLASSES

MAXIMUM_VOLUME_PERCENT = 150
VOLUME_SEND_INTERVAL_MILLISECONDS = 50
DRAG_SCROLL_MARGIN = 40


class ElidedLabel(QLabel):
    """A device name that ends in an ellipsis when it does not fit."""

    def minimumSizeHint(self):
        return QSize(48, super().minimumSizeHint().height())

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setPen(self.palette().color(self.foregroundRole()))
        area = self.contentsRect()
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, area.width())
        painter.drawText(area, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)


class VolumeSlider(QSlider):
    def wheelEvent(self, event):
        event.ignore()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            option = QStyleOptionSlider()
            self.initStyleOption(option)
            groove = self.style().subControlRect(
                QStyle.ComplexControl.CC_Slider, option, QStyle.SubControl.SC_SliderGroove, self
            )
            handle = self.style().subControlRect(
                QStyle.ComplexControl.CC_Slider, option, QStyle.SubControl.SC_SliderHandle, self
            )
            self.setValue(
                QStyle.sliderValueFromPosition(
                    self.minimum(),
                    self.maximum(),
                    round(event.position().x()) - groove.x() - handle.width() // 2,
                    groove.width() - handle.width(),
                )
            )
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        self.setValue(100)


class DraggableFrame(QFrame):
    def __init__(self, item_id, parent=None):
        super().__init__(parent)
        self.item_id = item_id
        self.drag_start_position = None

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_start_position = event.position().toPoint()
            event.accept()
            return

        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.drag_start_position is None or not event.buttons() & Qt.MouseButton.LeftButton:
            return

        dragged_distance = (event.position().toPoint() - self.drag_start_position).manhattanLength()
        if dragged_distance < QApplication.startDragDistance():
            return

        hot_spot = self.drag_start_position
        self.drag_start_position = None
        self.parentWidget().start_drag(self, hot_spot)

    def mouseReleaseEvent(self, event):
        self.drag_start_position = None
        super().mouseReleaseEvent(event)


class ReorderContainer(QWidget):
    def __init__(self, scroll_area, move_card):
        super().__init__()
        self.scroll_area = scroll_area
        self.move_card = move_card
        self.drop_position = 0
        self.dragged_card = None
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.cards_layout = QVBoxLayout(self)
        self.ghost_card = QFrame(self)
        self.ghost_card.setObjectName("ghostCard")
        self.ghost_card.setStyleSheet("#ghostCard { border: 2px dashed palette(highlight); border-radius: 8px; }")
        self.ghost_card.hide()

    def start_drag(self, dragged_card, hot_spot):
        self.dragged_card = dragged_card
        self.drag_hot_spot = hot_spot
        self.drag_preview = QLabel(
            self.window(), Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowTransparentForInput
        )
        self.drag_preview.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.drag_preview.setStyleSheet("background: transparent;")
        self.drag_preview.setPixmap(dragged_card.grab())
        self.drag_preview.adjustSize()
        self.drag_preview.move(dragged_card.mapToGlobal(QPoint(0, 0)))
        self.drag_preview.show()
        self.grabMouse(Qt.CursorShape.ClosedHandCursor)
        self.grabKeyboard()

    def mouseMoveEvent(self, event):
        if self.dragged_card is None:
            return

        cursor_position = event.position().toPoint()
        self.drag_preview.move(event.globalPosition().toPoint() - self.drag_hot_spot)

        if self.scroll_area is not None:
            self.scroll_area.ensureVisible(cursor_position.x(), cursor_position.y(), 0, DRAG_SCROLL_MARGIN)

        layout_widgets = [self.cards_layout.itemAt(index).widget() for index in range(self.cards_layout.count())]
        other_cards = [widget for widget in layout_widgets if widget not in (None, self.dragged_card, self.ghost_card)]
        self.drop_position = sum(card.geometry().center().y() < cursor_position.y() for card in other_cards)

        self.ghost_card.setFixedHeight(self.dragged_card.height())
        self.dragged_card.hide()
        self.cards_layout.removeWidget(self.ghost_card)
        if self.drop_position < len(other_cards):
            ghost_index = self.cards_layout.indexOf(other_cards[self.drop_position])
        else:
            ghost_index = self.cards_layout.indexOf(other_cards[-1]) + 1 if other_cards else 0
        self.cards_layout.insertWidget(ghost_index, self.ghost_card)
        self.ghost_card.show()

    def mouseReleaseEvent(self, event):
        if self.dragged_card is not None and event.button() == Qt.MouseButton.LeftButton:
            self.finish_drag(cancelled=False)

    def keyPressEvent(self, event):
        if self.dragged_card is not None and event.key() == Qt.Key.Key_Escape:
            self.finish_drag(cancelled=True)

    def finish_drag(self, cancelled):
        self.releaseMouse()
        self.releaseKeyboard()
        self.drag_preview.deleteLater()
        dragged_card = self.dragged_card
        self.dragged_card = None
        if self.ghost_card.isHidden():
            return

        self.ghost_card.hide()
        self.cards_layout.removeWidget(self.ghost_card)
        dragged_card.show()
        if not cancelled:
            self.move_card(dragged_card.item_id, self.drop_position)


class DeviceWidget(DraggableFrame):
    def __init__(self, pipewire_manager, item_id, parent=None):
        super().__init__(item_id, parent)
        self.setObjectName("deviceWidget")
        self.pipewire_manager = pipewire_manager
        self.store = pipewire_manager.store
        self.is_output = item_id in self.store.outputs
        self.shown_sources = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(4)

        title_row = QHBoxLayout()
        self.icon_label = QLabel()
        self.icon_label.setObjectName("deviceIcon")
        self.name_label = ElidedLabel()
        self.name_label.setObjectName("deviceName")
        self.name_label.installEventFilter(self)
        self.name_edit = QLineEdit()
        self.name_edit.setObjectName("deviceNameEdit")
        self.name_edit.installEventFilter(self)
        self.name_edit.editingFinished.connect(self.finish_rename)
        self.name_edit.hide()
        self.default_button = QPushButton()
        self.default_button.setObjectName("defaultButton")
        self.default_button.setCheckable(True)
        self.default_button.clicked.connect(lambda: self.pipewire_manager.set_default(self.item_id))
        remove_button = QPushButton("\u2715")
        remove_button.setObjectName("removeButton")
        remove_button.setAccessibleName("Remove")
        remove_button.clicked.connect(self.remove)
        title_row.addWidget(self.icon_label)
        title_row.addWidget(self.name_label, 1)
        title_row.addWidget(self.name_edit, 1)
        title_row.addWidget(self.default_button)
        title_row.addWidget(remove_button)
        layout.addLayout(title_row)

        volume_row = QHBoxLayout()
        self.volume_slider = VolumeSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setObjectName("volumeSlider")
        self.volume_slider.setRange(0, MAXIMUM_VOLUME_PERCENT)
        self.volume_slider.valueChanged.connect(self.queue_volume)
        self.volume_slider.sliderReleased.connect(self.refresh)
        
        self.volume_timer = QTimer(self)
        self.volume_timer.setSingleShot(True)
        self.volume_timer.setInterval(VOLUME_SEND_INTERVAL_MILLISECONDS)
        self.volume_timer.timeout.connect(self.send_volume)
        self.volume_label = QLabel()
        self.volume_label.setObjectName("volumeLabel")
        self.mute_button = QPushButton("Mute")
        self.mute_button.setObjectName("muteButton")
        self.mute_button.setCheckable(True)
        self.mute_button.clicked.connect(lambda muted: self.pipewire_manager.set_mute(self.item_id, muted))
        probe = QPushButton("Filters (88)", self)
        probe.setObjectName("filtersButton")
        probe.ensurePolished()
        button_width = probe.sizeHint().width()
        probe.hide()
        probe.deleteLater()
        self.mute_button.setFixedWidth(button_width)
        volume_row.addWidget(self.volume_slider, 1)
        volume_row.addWidget(self.volume_label)
        volume_row.addWidget(self.mute_button)
        self.filters_button = None
        item = self.store.items[item_id]
        # Microphones only
        is_app = item["node_name"] and any(
            p.get("node.name") == item["node_name"] and p["media.class"].startswith("Stream/")
            for p in pipewire_manager.nodes.values()
        )
        if not self.is_output and not is_app and item["icon"] != "application-x-executable":
            self.filters_button = QPushButton("Filters")
            self.filters_button.setObjectName("filtersButton")
            self.filters_button.setFixedWidth(button_width)
            self.filters_button.clicked.connect(
                lambda: FiltersDialog(self.pipewire_manager, self.item_id, self.window()).show()
            )
        layout.addLayout(volume_row)

        self.peak_meter = PeakMeter(pipewire_manager)
        self.peak_meter.setVisible(pipewire_manager.peaks is not None)
        meter_row = QHBoxLayout()
        meter_row.addWidget(self.peak_meter, 1)
        if self.filters_button is not None:
            meter_row.addWidget(self.filters_button, 0, Qt.AlignmentFlag.AlignRight)
        layout.addLayout(meter_row)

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

            self.sources_container = ReorderContainer(None, self.move_source)
            self.sources_container.setObjectName("connectedSources")
            self.sources_layout = self.sources_container.cards_layout
            self.sources_layout.setContentsMargins(0, 0, 0, 0)
            self.sources_layout.setSpacing(4)
            layout.addWidget(self.sources_container)

        self.refresh()

    def refresh(self):
        item = self.store.items.get(self.item_id)
        if item is None:
            return

        node_ids = self.pipewire_manager.nodes_for_item(self.item_id)
        offline = not node_ids
        media_class = self.pipewire_manager.nodes[node_ids[0]]["media.class"] if node_ids else ""
        default_key = "default.audio.sink" if media_class == "Audio/Sink" else "default.audio.source"
        is_default = self.pipewire_manager.default_node_names.get(default_key) == item["node_name"]
        self.default_button.setVisible(media_class.startswith("Audio/"))
        self.default_button.setChecked(is_default)
        self.default_button.setText("\u2713 Default" if is_default else "Set default")
        self.default_button.setToolTip(f"Default {'output' if media_class == 'Audio/Sink' else 'input'} device")
        peak_target = None
        if not item["muted"]:
            for node_id in node_ids:
                properties = self.pipewire_manager.nodes[node_id]
                media_class = properties["media.class"]
                allows_suspend = media_class != "Audio/Source"
                if allows_suspend and node_id not in self.pipewire_manager.running_node_ids:
                    continue

                if media_class.startswith("Stream/"):
                    peak_target = (node_id, None, int(properties.get("object.serial", node_id)), allows_suspend)
                elif media_class == "Audio/Sink":
                    peak_target = (node_id, f"{item['node_name']}.monitor", None, allows_suspend)
                else:
                    peak_target = (node_id, item["node_name"], None, allows_suspend)
                break
        active = sum(entry["enabled"] for entry in item.get("filters", []))
        if self.filters_button is not None:
            self.filters_button.setText(f"Filters ({active})" if active else "Filters")
            self.filters_button.setProperty("active", bool(active))
            self.filters_button.style().unpolish(self.filters_button)
            self.filters_button.style().polish(self.filters_button)
        if active and peak_target and item.get("apply_to_all") and filters.supported():
            for node_id in self.pipewire_manager.source_nodes(self.item_id):
                peak_target = (node_id, filters.filtered_name(self.item_id), None, False)
        self.peak_meter.set_target(peak_target)
        volume, muted = item["volume"], bool(item["muted"])
        icon_size = self.style().pixelMetric(QStyle.PixelMetric.PM_LargeIconSize)

        self.icon_label.setPixmap(QIcon.fromTheme(item["icon"]).pixmap(icon_size, icon_size))
        self.name_label.setText(f"{item['display_name']} (offline)" if offline else item["display_name"])

        # While the user is changing the volume, the slider is ahead of the saved value
        if not (self.volume_slider.isSliderDown() or self.volume_timer.isActive()):
            self.volume_slider.blockSignals(True)
            self.volume_slider.setValue(round((volume or 0) * 100))
            self.volume_slider.blockSignals(False)
            self.volume_label.setText("" if volume is None else f"{round(volume * 100)}%")
        self.mute_button.setChecked(muted)

        jack = ("speaker" if media_class == "Audio/Sink" else "microphone") if is_default else ""
        if self.property("offline") != offline or self.property("muted") != muted or self.property("jack") != jack:
            self.setProperty("jack", jack)
            self.setProperty("offline", offline)
            self.setProperty("muted", muted)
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
                not self.pipewire_manager.nodes_for_item(connection["source_id"]),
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

        source_icon_size = self.style().pixelMetric(QStyle.PixelMetric.PM_SmallIconSize)
        for source_id, display_name, icon_name, enabled, source_offline in connected_sources:
            row = DraggableFrame(source_id)
            row.setObjectName("connectedSourceRow")
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(8, 2, 2, 2)
            source_icon = QLabel()
            source_icon.setObjectName("connectedSourceIcon")
            source_icon.setPixmap(QIcon.fromTheme(icon_name).pixmap(source_icon_size, source_icon_size))
            source_name = ElidedLabel(f"{display_name} (offline)" if source_offline else display_name)
            source_name.setProperty("offline", source_offline)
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
            disconnect_button = QPushButton("\u2715")
            disconnect_button.setObjectName("disconnectButton")
            disconnect_button.setAccessibleName("Disconnect")
            disconnect_button.clicked.connect(
                lambda _, source_id=source_id: self.pipewire_manager.remove_connection(source_id, self.item_id)
            )
            row_layout.addWidget(source_icon)
            row_layout.addWidget(source_name, 1)
            row_layout.addWidget(enable_button)
            row_layout.addWidget(disconnect_button)
            self.sources_layout.addWidget(row)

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

    def move_source(self, source_id, position):
        self.store.move_connection(source_id, self.item_id, position)
        self.refresh()

    def queue_volume(self, percent):
        self.volume_label.setText(f"{percent}%")
        # Not restarted while running, so a long drag keeps sending at a steady rate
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
        # An empty name makes the manager fall back to the device's own name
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