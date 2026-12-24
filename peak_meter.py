import itertools
import json
import math
import os
import subprocess
import time
from array import array

from PySide6.QtCore import QProcess, QRectF, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

MINIMUM_DECIBELS = -60
ZONES = ((MINIMUM_DECIBELS, -18, QColor("#2ecc71")), (-18, -6, QColor("#f1c40f")), (-6, 0, QColor("#e74c3c")))
FALL_DECIBELS_PER_SECOND = 24
PEAK_HOLD_SECONDS = 1.5
CLIP_HOLD_SECONDS = 2
FRAME_MILLISECONDS = 40
PAUSE_DELAY_MILLISECONDS = 3000
FILTERED = "filtered"  # target: (FILTERED, item_id)


class FilterRecorder:
    """A pw-record stream that PipeMixer links to a filter's output."""

    numbers = itertools.count()
    raw_option = None

    def __init__(self, item_id):
        self.item_id = item_id
        self.node_name = f"pipemixer_meter_{os.getpid()}_{next(self.numbers)}"
        self.remainder = b""
        if FilterRecorder.raw_option is None:
            # Newer versions need --raw to write plain samples, 1.0 does it without and rejects the option
            usage = subprocess.run(["pw-record", "--help"], capture_output=True, text=True)
            FilterRecorder.raw_option = ["--raw"] if "--raw" in usage.stdout + usage.stderr else []
        properties = {"node.name": self.node_name, "node.description": "PipeMixer meter", "node.autoconnect": False,
                      "stream.monitor": True}  # tells sound managers this is only a level meter
        self.process = QProcess()
        self.process.start("pw-record", [
            *self.raw_option, "--target", "0", "--rate", "48000", "--channels", "1", "--format", "f32",
            "--latency", "40ms", "-P", json.dumps(properties), "-",
        ])

    def take_peak(self):
        data = self.remainder + bytes(self.process.readAllStandardOutput())
        whole = len(data) - len(data) % 4
        self.remainder = data[whole:]
        return max(map(abs, array("f", data[:whole])), default=0.0)

    def close(self):
        self.process.kill()
        self.process.waitForFinished(500)


class PeakMeter(QWidget):
    shared_frame_timer = None
    active_meters = set()

    def __init__(self, pipewire_manager, parent=None):
        super().__init__(parent)
        self.pipewire_manager = pipewire_manager
        self.setFixedHeight(8)
        self.setToolTip("Peak level (dBFS)\nGreen: safe\nYellow: loud, above -18\nRed: near clipping, above -6")
        self.target = None
        self.stream = None
        self.paused = False
        self.muted = False
        self.drawn_state = None
        self.reset()

        self.pause_timer = QTimer(self)
        self.pause_timer.setSingleShot(True)
        self.pause_timer.setInterval(PAUSE_DELAY_MILLISECONDS)
        self.pause_timer.timeout.connect(self.pause)

        if PeakMeter.shared_frame_timer is None:
            PeakMeter.shared_frame_timer = QTimer()
            PeakMeter.shared_frame_timer.setInterval(FRAME_MILLISECONDS)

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
        peaks = self.pipewire_manager.peaks
        if self.paused or self.target is None or peaks is None:
            return
        if self.target[0] == FILTERED:
            self.stream = FilterRecorder(self.target[1])
        else:
            _, device_name, monitor_index, allows_suspend = self.target
            self.stream = peaks.open_stream(device_name, monitor_index, allows_suspend)
        if self.stream is None:
            return

        self.shared_frame_timer.timeout.connect(self.advance)
        self.active_meters.add(self)
        if not self.shared_frame_timer.isActive():
            self.shared_frame_timer.start()

    def stop(self):
        if self.stream is not None:
            self.shared_frame_timer.timeout.disconnect(self.advance)
            self.active_meters.discard(self)
            if not self.active_meters:
                self.shared_frame_timer.stop()
            if isinstance(self.stream, FilterRecorder):
                self.stream.close()
            else:
                self.pipewire_manager.peaks.close_stream(self.stream)
            self.stream = None
        self.reset()
        self.update()

    def reset(self):
        self.level = self.held_peak = MINIMUM_DECIBELS
        self.held_until = 0
        self.clipped_until = 0

    def advance(self):
        now = time.monotonic()
        if isinstance(self.stream, FilterRecorder):
            peak = self.stream.take_peak()
        else:
            peak = self.pipewire_manager.peaks.take_peak(self.stream)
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