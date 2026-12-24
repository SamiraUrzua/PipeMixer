import itertools
import json
import os
import subprocess

import numpy
from PySide6.QtCore import QProcess, QTimer

from libpipewire_wrapper import PEAK_CHANNELS, SAMPLE_RATE

FRAME_MILLISECONDS = 40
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
            *self.raw_option, "--target", "0", "--rate", str(SAMPLE_RATE), "--channels", "1", "--format", "f32",
            "--latency", "40ms", "-P", json.dumps(properties), "-",
        ])

    def read(self):
        data = self.remainder + bytes(self.process.readAllStandardOutput())
        whole_length = len(data) - len(data) % 4
        self.remainder = data[whole_length:]
        return data[:whole_length]

    def close(self):
        self.process.kill()
        self.process.waitForFinished(500)


class AudioTap:
    """The single capture of one audio target, shared by every widget that shows it."""

    taps = {}
    frame_timer = None

    def __init__(self, pipewire_manager, target):
        self.pipewire_manager = pipewire_manager
        self.target = target
        self.subscribers = set()
        self.recorder = None
        self.stream = None
        self.captures_samples = False

    @classmethod
    def subscribe(cls, pipewire_manager, target, subscriber):
        if target is None or pipewire_manager.peaks is None:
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
        if self.target[0] == FILTERED:
            if self.recorder is None:
                self.recorder = FilterRecorder(self.target[1])
            return

        needs_samples = any(subscriber.needs_samples for subscriber in self.subscribers)
        if self.stream is not None and needs_samples == self.captures_samples:
            return

        self.close()
        _, device_name, monitor_index, allows_suspend = self.target
        self.captures_samples = needs_samples
        self.stream = self.pipewire_manager.peaks.open_stream(device_name, monitor_index, allows_suspend, needs_samples)

    def advance(self):
        if self.recorder is not None:
            samples = numpy.frombuffer(self.recorder.read(), dtype=numpy.float32)
            mono_samples = samples
        else:
            samples = numpy.frombuffer(self.pipewire_manager.peaks.read_stream(self.stream), dtype=numpy.float32)
            mono_samples = samples.reshape(-1, PEAK_CHANNELS).mean(axis=1) if self.captures_samples else None

        peak = float(numpy.abs(samples).max(initial=0))
        for subscriber in list(self.subscribers):
            subscriber.advance(peak, mono_samples)

    def close(self):
        if self.recorder is not None:
            self.recorder.close()
            self.recorder = None
        if self.stream is not None:
            self.pipewire_manager.peaks.close_stream(self.stream)
            self.stream = None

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
