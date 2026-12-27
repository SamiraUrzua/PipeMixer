import time

from PySide6.QtCore import QObject, QTimer

import filters
from audio_tap import AudioTap

ADVANCE_INTERVAL_MILLISECONDS = 20
LOWER_FADE_SECONDS = 0.1
RESTORE_FADE_SECONDS = 0.5


class PriorityListener:
    needs_samples = False

    def __init__(self, manager):
        self.manager = manager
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
                listener = self.listeners[source_id] = PriorityListener(self.manager)
            muted = self.store.sources[source_id]["muted"]
            listener.set_target(None if muted else self.manager.meter_target(source_id))

        is_listening = any(listener.tap is not None for listener in self.listeners.values())
        if is_listening and not self.advance_timer.isActive():
            self.advanced_at = time.monotonic()
            self.advance_timer.start()

    def level(self, output_id):
        source_ids = self.store.priority(output_id)["source_ids"]
        return max(
            (self.listeners[source_id].level for source_id in source_ids if source_id in self.listeners), default=0
        )

    def is_lowering(self, output_id):
        return output_id in self.output_states and self.output_states[output_id]["lowering"]

    def advance(self):
        now = time.monotonic()
        elapsed_seconds = now - self.advanced_at
        self.advanced_at = now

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

        is_listening = any(listener.tap is not None for listener in self.listeners.values())
        is_restored = all(state["volume"] == 1 and not state["lowering"] for state in self.output_states.values())
        if not is_listening and is_restored:
            self.advance_timer.stop()

    def send_volume(self, output_id):
        gain = self.output_states[output_id]["volume"] ** 3
        for node_id in self.manager.nodes_named(filters.capture_name(output_id)):
            self.manager.pipewire.set_filter_controls(node_id, {f"f{filters.PRIORITY_GAIN_ID}:Mult": gain})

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