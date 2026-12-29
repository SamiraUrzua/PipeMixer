from pathlib import Path

from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QMenu, QPushButton, QSizePolicy, QSlider, QStyle, QStyleOptionSlider, QVBoxLayout, QWidget

from theme import theme

DRAG_SCROLL_MARGIN = 40
MUTE_ICON_SIZE = 22


def tinted_pixmap(pixmap, color):
    tinted = QPixmap(pixmap)
    painter = QPainter(tinted)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    painter.fillRect(tinted.rect(), color)
    painter.end()
    return tinted


class ElidedLabel(QLabel):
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


class CheckMenu(QMenu):
    """Stays open when an option is ticked, so several can be changed at once."""

    def mouseReleaseEvent(self, event):
        action = self.actionAt(event.position().toPoint())
        if action is not None and action.isCheckable() and action.isEnabled():
            action.trigger()
            return
        super().mouseReleaseEvent(event)


class MuteButton(QPushButton):
    def __init__(self):
        super().__init__()
        self.show_icons()
        self.setIconSize(QSize(MUTE_ICON_SIZE, MUTE_ICON_SIZE))
        self.setObjectName("muteButton")
        self.setAccessibleName("Mute")
        self.setToolTip("Mute")
        self.setCheckable(True)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)

    def show_icons(self):
        speaker_icon = QIcon()
        for icon_name, state in (("speaker", QIcon.State.Off), ("speaker_muted", QIcon.State.On)):
            icon_path = Path(__file__).with_name("icons") / f"{icon_name}.svg"
            pixmap = QIcon(str(icon_path)).pixmap(MUTE_ICON_SIZE, MUTE_ICON_SIZE)
            if theme.is_light and state == QIcon.State.Off:
                pixmap = tinted_pixmap(pixmap, theme.color("text"))
            speaker_icon.addPixmap(pixmap, state=state)
        self.setIcon(speaker_icon)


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
    drag_in_progress = False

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
        self.ghost_card.hide()

    def start_drag(self, dragged_card, hot_spot):
        ReorderContainer.drag_in_progress = True
        self.dragged_card = dragged_card
        self.drag_hot_spot = hot_spot
        self.drag_preview = QLabel(
            self.window(), Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowTransparentForInput
        )
        self.drag_preview.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.drag_preview.setObjectName("dragPreview")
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
        cards_below = [
            card for card in other_cards if not card.isHidden() and card.geometry().center().y() >= cursor_position.y()
        ]
        self.drop_position = other_cards.index(cards_below[0]) if cards_below else len(other_cards)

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
        ReorderContainer.drag_in_progress = False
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