import math

import numpy
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen

from audio_bindings import SAMPLE_RATE
from audio_tap import FRAME_MILLISECONDS, AudioTapWidget
from theme import theme

FFT_SIZE = 8192
MINIMUM_FREQUENCY = 20
MAXIMUM_FREQUENCY = 20000
MINIMUM_DECIBELS = -90
FALL_DECIBELS_PER_SECOND = 250
LEFT_MARGIN = 36
RIGHT_MARGIN = 12
TOP_MARGIN = 8
BOTTOM_MARGIN = 20
MINIMUM_HEIGHT = 120
READOUT_WIDTH = 100
LIGHT_THEME_LINE_BRIGHTNESS = 0.7
DECIBEL_GRID_LINES = (0, -20, -40, -60, -80)
FREQUENCY_GRID_LINES = ((50, "50"), (100, "100"), (200, "200"), (500, "500"), (1000, "1k"), (2000, "2k"), (5000, "5k"), (10000, "10k"))


class SpectrumAnalyzer(AudioTapWidget):
    needs_samples = True

    def __init__(self, pipewire_manager, parent=None):
        super().__init__(pipewire_manager, parent)
        self.setMinimumHeight(MINIMUM_HEIGHT)
        self.setMouseTracking(True)
        self.hover_position = None

        self.window_function = numpy.hanning(FFT_SIZE).astype(numpy.float32)
        self.amplitude_scale = 2 / self.window_function.sum()
        self.bin_frequencies = numpy.fft.rfftfreq(FFT_SIZE, 1 / SAMPLE_RATE)
        self.visible_bins = (self.bin_frequencies >= MINIMUM_FREQUENCY) & (self.bin_frequencies <= MAXIMUM_FREQUENCY)
        visible_frequencies = self.bin_frequencies[self.visible_bins]
        self.line_positions = numpy.log(visible_frequencies / MINIMUM_FREQUENCY) / math.log(MAXIMUM_FREQUENCY / MINIMUM_FREQUENCY)
        self.line_frequencies = visible_frequencies
        self.reset()

    def reset(self):
        self.history = numpy.zeros(FFT_SIZE, dtype=numpy.float32)
        self.band_levels = numpy.full(self.line_positions.size, float(MINIMUM_DECIBELS))

    def showEvent(self, event):
        super().showEvent(event)
        self.set_listening(True)

    def hideEvent(self, event):
        super().hideEvent(event)
        self.set_listening(False)

    def mouseMoveEvent(self, event):
        self.hover_position = event.position().x()
        self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.hover_position = None
        self.update()

    def advance(self, peak, samples):
        new_levels = numpy.full(self.line_positions.size, float(MINIMUM_DECIBELS))
        new_sample_count = min(samples.size, FFT_SIZE)
        if new_sample_count:
            self.history[:-new_sample_count] = self.history[new_sample_count:]
            self.history[-new_sample_count:] = samples[-new_sample_count:]
            magnitudes = numpy.abs(numpy.fft.rfft(self.history * self.window_function)) * self.amplitude_scale
            new_levels = 20 * numpy.log10(numpy.maximum(magnitudes[self.visible_bins], 1e-9))

        fallen_levels = self.band_levels - FALL_DECIBELS_PER_SECOND * FRAME_MILLISECONDS / 1000
        band_levels = numpy.clip(numpy.maximum(new_levels, fallen_levels), MINIMUM_DECIBELS, 0)
        if not numpy.array_equal(band_levels, self.band_levels):
            self.band_levels = band_levels
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        plot_area = QRectF(
            LEFT_MARGIN, TOP_MARGIN, self.width() - LEFT_MARGIN - RIGHT_MARGIN, self.height() - TOP_MARGIN - BOTTOM_MARGIN
        )
        painter.fillRect(plot_area, theme.color("card"))
        pixels_per_decibel = plot_area.height() / -MINIMUM_DECIBELS
        frequency_range = math.log(MAXIMUM_FREQUENCY / MINIMUM_FREQUENCY)

        font = painter.font()
        font.setPixelSize(10)
        painter.setFont(font)

        for decibels in DECIBEL_GRID_LINES:
            line_height = plot_area.top() - decibels * pixels_per_decibel
            painter.setPen(theme.color("border"))
            painter.drawLine(QPointF(plot_area.left(), line_height), QPointF(plot_area.right(), line_height))
            painter.setPen(theme.color("muted_text"))
            painter.drawText(
                QRectF(0, line_height - 7, LEFT_MARGIN - 6, 14),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                str(decibels),
            )

        for frequency, label in FREQUENCY_GRID_LINES:
            line_position = plot_area.left() + math.log(frequency / MINIMUM_FREQUENCY) / frequency_range * plot_area.width()
            painter.setPen(theme.color("border"))
            painter.drawLine(QPointF(line_position, plot_area.top()), QPointF(line_position, plot_area.bottom()))
            painter.setPen(theme.color("muted_text"))
            painter.drawText(
                QRectF(line_position - 20, plot_area.bottom() + 4, 40, 14), Qt.AlignmentFlag.AlignCenter, label
            )

        # Where several bins share a pixel column, draw only the loudest
        columns = (plot_area.left() + self.line_positions * plot_area.width()).astype(int)
        line_columns, first_bins = numpy.unique(columns, return_index=True)
        column_levels = numpy.maximum.reduceat(self.band_levels, first_bins)
        line_brightness = LIGHT_THEME_LINE_BRIGHTNESS if theme.is_light else 1.0
        for column, level in zip(line_columns.tolist(), column_levels.tolist()):
            if level > MINIMUM_DECIBELS:
                line_top = plot_area.bottom() - (level - MINIMUM_DECIBELS) * pixels_per_decibel
                # Red for low frequencies through to violet for high ones, like visible light
                position = min(max((column - plot_area.left()) / plot_area.width(), 0.0), 1.0)
                painter.setPen(QPen(QColor.fromHsvF(0.78 * position, 0.9, line_brightness), 1))
                painter.drawLine(QPointF(column + 0.5, plot_area.bottom()), QPointF(column + 0.5, line_top))

        marker = self.hover_position
        if marker is None or not plot_area.left() <= marker <= plot_area.right():
            return

        positions = plot_area.left() + self.line_positions * plot_area.width()
        frequency = MINIMUM_FREQUENCY * (MAXIMUM_FREQUENCY / MINIMUM_FREQUENCY) ** (
            (marker - plot_area.left()) / plot_area.width()
        )
        text = f"{frequency:.0f} Hz"
        # The level is that of the loudest line within a few pixels of the mouse
        nearby = numpy.flatnonzero(numpy.abs(positions - marker) <= 4)
        if nearby.size:
            level = self.band_levels[nearby].max()
            if level > MINIMUM_DECIBELS:
                text += f"  {level:.0f} dB"

        painter.setPen(theme.color("strong_text"))
        painter.drawLine(QPointF(marker, plot_area.top()), QPointF(marker, plot_area.bottom()))
        fits_on_the_right = marker + 4 + READOUT_WIDTH <= plot_area.right()
        label_left = marker + 4 if fits_on_the_right else marker - 4 - READOUT_WIDTH
        label_area = QRectF(label_left, plot_area.top() + 4, READOUT_WIDTH, 16)
        painter.fillRect(label_area, theme.color("border"))
        painter.drawText(label_area, Qt.AlignmentFlag.AlignCenter, text)