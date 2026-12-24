import math
import time

from PySide6.QtCore import QRectF, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from audio_tap import FILTERED, FRAME_MILLISECONDS, AudioTap

MINIMUM_DECIBELS = -60
ZONES = ((MINIMUM_DECIBELS, -18, QColor("#2ecc71")), (-18, -6, QColor("#f1c40f")), (-6, 0, QColor("#e74c3c")))
FALL_DECIBELS_PER_SECOND = 24
PEAK_HOLD_SECONDS = 1.5
CLIP_HOLD_SECONDS = 2
PAUSE_DELAY_MILLISECONDS = 3000


class PeakMeter(QWidget):
    needs_samples = False

    def __init__(self, pipewire_manager, parent=None):
        super().__init__(parent)
        self.pipewire_manager = pipewire_manager
        self.setFixedHeight(8)
        self.setToolTip("Peak level (dBFS)\nGreen: safe\nYellow: loud, above -18\nRed: near clipping, above -6")
        self.target = None
        self.tap = None
        self.paused = False
        self.muted = False
        self.drawn_state = None
        self.reset()

        self.pause_timer = QTimer(self)
        self.pause_timer.setSingleShot(True)
        self.pause_timer.setInterval(PAUSE_DELAY_MILLISECONDS)
        self.pause_timer.timeout.connect(self.pause)

    def set_target(self, target):
        if target != self.target:
            self.stop()
            self.target = target
            self.start()

    def set_muted(self, muted):
        if muted != self.muted:
            self.muted = muted
            self.update()

    def set_paused(self, paused):
        if not paused:
            self.pause_timer.stop()
            if self.paused:
                self.paused = False
                self.start()
        elif not self.paused and not self.pause_timer.isActive():
            self.pause_timer.start()

    def pause(self):
        self.paused = True
        self.stop()

    def start(self):
        if not self.paused:
            self.tap = AudioTap.subscribe(self.pipewire_manager, self.target, self)

    def stop(self):
        if self.tap is not None:
            self.tap.unsubscribe(self)
            self.tap = None
        self.reset()
        self.update()

    def reset(self):
        self.level = self.held_peak = MINIMUM_DECIBELS
        self.held_until = 0
        self.clipped_until = 0

    def advance(self, peak, samples):
        now = time.monotonic()
        if peak >= 1:
            self.clipped_until = now + CLIP_HOLD_SECONDS

        decibels = 20 * math.log10(peak) if peak > 0 else MINIMUM_DECIBELS
        fallen_level = self.level - FALL_DECIBELS_PER_SECOND * FRAME_MILLISECONDS / 1000
        self.level = max(MINIMUM_DECIBELS, min(0, max(decibels, fallen_level)))
        if self.level >= self.held_peak or now >= self.held_until:
            self.held_peak = self.level
            self.held_until = now + PEAK_HOLD_SECONDS

        pixels_per_decibel = self.width() / -MINIMUM_DECIBELS
        state = (
            round(self.level * pixels_per_decibel),
            round(self.held_peak * pixels_per_decibel),
            now < self.clipped_until,
        )
        if state != self.drawn_state:
            self.drawn_state = state
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        pixels_per_decibel = self.width() / -MINIMUM_DECIBELS

        for start, end, color in ZONES:
            left = (start - MINIMUM_DECIBELS) * pixels_per_decibel
            dim_color = QColor(color)
            dim_color.setAlpha(50)
            painter.fillRect(QRectF(left, 0, (end - start) * pixels_per_decibel, self.height()), dim_color)

            lit_width = (min(self.level, end) - start) * pixels_per_decibel
            if lit_width > 0:
                painter.fillRect(QRectF(left, 0, lit_width, self.height()), color)
            if start < self.held_peak <= end:
                held_position = (self.held_peak - MINIMUM_DECIBELS) * pixels_per_decibel
                painter.fillRect(QRectF(held_position - 2, 0, 2, self.height()), color)

        if time.monotonic() < self.clipped_until:
            painter.fillRect(QRectF(self.width() - 8, 0, 8, self.height()), QColor("#ff0000"))

        if self.muted:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(209, 52, 56, 102), 5))
            for stripe_left in range(-self.height(), self.width() + self.height(), 16):
                painter.drawLine(stripe_left, self.height(), stripe_left + self.height(), 0)