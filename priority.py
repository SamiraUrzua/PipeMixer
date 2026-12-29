import time

from PySide6.QtCore import QObject, QTimer

import filters
from audio_tap import AudioTap

ADVANCE_INTERVAL_MILLISECONDS = 20
LOWER_FADE_SECONDS = 0.1
RESTORE_FADE_SECONDS = 0.5


class LevelListener:
    needs_samples = False

    def __init__(self, manager, on_level=None):
        self.manager = manager
        self.on_level = on_level
        self.target = None
        self.tap = None
        self.level = 0

    def set_target(self, target):
        if target == self.target:
            return

        if self.tap is not None:
            self.tap.unsubscribe(self)
        self.target = target
        self.level = 0
        self.tap = AudioTap.subscribe(self.manager, target, self)

    def advance(self, peak, mono_samples):
        self.level = peak
        if self.on_level is not None:
            self.on_level()


class PriorityController(QObject):
    def __init__(self, manager):
        super().__init__(manager)
        self.manager = manager
        self.store = manager.store
        self.listeners = {}
        self.output_states = {}
        self.advanced_at = 0
        self.advance_timer = QTimer(self)
        self.advance_timer.setInterval(ADVANCE_INTERVAL_MILLISECONDS)
        self.advance_timer.timeout.connect(self.advance)
        manager.changed.connect(self.update_listeners)
        self.update_listeners()

    def set_sources(self, output_id, source_ids):
        had_priority = self.store.has_priority(output_id)
        self.store.set_priority(output_id, source_ids=source_ids)
        if self.store.has_priority(output_id) != had_priority:
            display_name = self.store.outputs[output_id]["display_name"]
            self.manager.filter_controller.update_service(output_id, display_name, [])
        self.update_listeners()
        self.manager.reconcile()
        self.manager.refresh_ui()

    def update_listeners(self):
        self.output_states = {
            output_id: self.output_states.get(output_id, {"volume": 1, "heard_at": None, "lowering": False})
            for output_id in self.store.outputs
            if self.store.has_priority(output_id)
        }
        priority_source_ids = {
            source_id
            for output_id in self.output_states
            for source_id in self.store.priority(output_id)["source_ids"]
            if source_id in self.store.sources
        }

        for source_id in list(self.listeners):
            if source_id not in priority_source_ids:
                self.listeners.pop(source_id).set_target(None)

        for source_id in priority_source_ids:
            listener = self.listeners.get(source_id)
            if listener is None:
                listener = self.listeners[source_id] = LevelListener(self.manager, self.advance)
            muted = self.store.sources[source_id]["muted"]
            listener.set_target(None if muted else self.manager.meter_target(source_id))

        self.advance()

    def level(self, output_id):
        source_ids = self.store.priority(output_id)["source_ids"]
        return max(
            (self.listeners[source_id].level for source_id in source_ids if source_id in self.listeners), default=0
        )

    def is_lowering(self, output_id):
        return output_id in self.output_states and self.output_states[output_id]["lowering"]

    def advance(self):
        now = time.monotonic()
        is_timer_active = self.advance_timer.isActive()
        elapsed_seconds = now - self.advanced_at if is_timer_active else ADVANCE_INTERVAL_MILLISECONDS / 1000
        self.advanced_at = now
        is_listening = any(listener.tap is not None for listener in self.listeners.values())
        needs_timer = False

        for output_id, state in self.output_states.items():
            if output_id not in self.store.outputs:
                continue

            settings = self.store.priority(output_id)
            if self.level(output_id) >= 10 ** (settings["trigger_level"] / 20):
                state["heard_at"] = now
            lowering = state["heard_at"] is not None and now - state["heard_at"] <= settings["restore_seconds"]
            if lowering != state["lowering"]:
                state["lowering"] = lowering
                self.manager.refresh_ui()

            target_volume = settings["lowered_volume"] if lowering else 1
            if state["volume"] > target_volume:
                volume = max(state["volume"] - elapsed_seconds / LOWER_FADE_SECONDS, target_volume)
            else:
                volume = min(state["volume"] + elapsed_seconds / RESTORE_FADE_SECONDS, target_volume)
            if volume != state["volume"]:
                state["volume"] = volume
                self.send_volume(output_id)
            if volume != target_volume or (lowering and not is_listening):
                needs_timer = True

        if needs_timer and not is_timer_active:
            self.advance_timer.start()
        elif not needs_timer:
            self.advance_timer.stop()

    def send_volume(self, output_id):
        half_gain = self.output_states[output_id]["volume"] ** 3 / 2
        switch_name = f"f{filters.PRIORITY_GAIN_ID}_switch"
        controls = {f"{switch_name}:Gain 1": half_gain, f"{switch_name}:Gain 2": half_gain}
        for node_id in self.manager.nodes_named(filters.capture_name(output_id)):
            self.manager.pipewire.set_filter_controls(node_id, controls)

    def handle_node_added(self, node_name):
        for output_id in self.output_states:
            if node_name == filters.capture_name(output_id):
                self.send_volume(output_id)

    def close(self):
        self.advance_timer.stop()
        for output_id, state in self.output_states.items():
            state["volume"] = 1
            self.send_volume(output_id)
        for listener in self.listeners.values():
            listener.set_target(None)
        if self.manager.pipewire is not None:
            self.manager.pipewire.iterate()