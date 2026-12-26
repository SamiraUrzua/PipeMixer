import numpy
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget

from audio_bindings import PEAK_CHANNELS

FRAME_MILLISECONDS = 40


class AudioTap:
    """The single capture of one audio target, shared by every widget that shows it."""

    taps = {}
    frame_timer = None

    def __init__(self, pipewire_manager, target):
        self.pipewire_manager = pipewire_manager
        self.target = target
        self.subscribers = set()
        self.streams = []
        self.captures_samples = False

    @classmethod
    def subscribe(cls, pipewire_manager, target, subscriber):
        if target is None:
            return None

        if cls.frame_timer is None:
            cls.frame_timer = QTimer()
            cls.frame_timer.setInterval(FRAME_MILLISECONDS)
            cls.frame_timer.timeout.connect(cls.advance_all)

        tap = cls.taps.get(target)
        if tap is None:
            tap = cls.taps[target] = cls(pipewire_manager, target)
        tap.subscribers.add(subscriber)
        tap.update_capture()

        if not cls.frame_timer.isActive():
            cls.frame_timer.start()
        return tap

    def unsubscribe(self, subscriber):
        self.subscribers.discard(subscriber)
        if self.taps.get(self.target) is not self:
            return

        if self.subscribers:
            self.update_capture()
            return

        self.close()
        del self.taps[self.target]
        if not self.taps:
            self.frame_timer.stop()

    def update_capture(self):
        needs_samples = any(subscriber.needs_samples for subscriber in self.subscribers)
        if self.streams and needs_samples == self.captures_samples:
            return

        self.close()
        self.captures_samples = needs_samples
        self.streams = [
            self.pipewire_manager.open_meter(node_id, device_name, allows_suspend, needs_samples)
            for node_id, device_name, allows_suspend in self.target
        ]

    def advance(self):
        stream_samples = [
            numpy.frombuffer(self.pipewire_manager.read_meter(stream), dtype=numpy.float32)
            for stream in self.streams
        ]
        peak = max(float(numpy.abs(samples).max(initial=0)) for samples in stream_samples)
        mono_samples = stream_samples[0].reshape(-1, PEAK_CHANNELS).mean(axis=1) if self.captures_samples else None
        for subscriber in list(self.subscribers):
            subscriber.advance(peak, mono_samples)

    def close(self):
        for stream in self.streams:
            self.pipewire_manager.close_meter(stream)
        self.streams = []

    @classmethod
    def advance_all(cls):
        for tap in list(cls.taps.values()):
            tap.advance()

    @classmethod
    def close_all(cls):
        for tap in cls.taps.values():
            tap.close()
        cls.taps.clear()
        if cls.frame_timer is not None:
            cls.frame_timer.stop()


class AudioTapWidget(QWidget):
    needs_samples = False

    def __init__(self, pipewire_manager, parent=None):
        super().__init__(parent)
        self.pipewire_manager = pipewire_manager
        self.target = None
        self.tap = None
        self.listening = False

    def set_target(self, target):
        if target != self.target:
            self.target = target
            self.update_tap()

    def set_listening(self, listening):
        if listening != self.listening:
            self.listening = listening
            self.update_tap()

    def update_tap(self):
        if self.tap is not None:
            self.tap.unsubscribe(self)
        self.tap = AudioTap.subscribe(self.pipewire_manager, self.target if self.listening else None, self)
        if self.tap is None:
            self.reset()
            self.update()