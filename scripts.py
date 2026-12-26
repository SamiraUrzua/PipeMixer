"""Scripts: ordered actions, run by a hotkey or by hand."""
from PySide6.QtCore import QObject, QTimer, Signal


def find_filter(item, filter_id):
    return next((e for e in item.get("filters", []) if e.get("id") == filter_id), None)


def switched(mode, current):
    return not current if mode == "toggle" else mode == "on"


class ScriptRunner(QObject):
    failed = Signal(str)

    def __init__(self, manager):
        super().__init__()
        self.manager = manager
        self.timers = {}

    def run(self, script_id):
        script = next((s for s in self.manager.store.data["scripts"] if s["id"] == script_id), None)
        if script is None:
            return
        if script_id in self.timers:  # pressing again restarts the script
            self.timers.pop(script_id).stop()
        self.step(script_id, [dict(a) for a in script["actions"]])

    def step(self, script_id, actions):
        while actions:
            action = actions.pop(0)
            if action["type"] == "delay":
                timer = self.timers[script_id] = QTimer(self)
                timer.setSingleShot(True)
                timer.timeout.connect(lambda: self.step(script_id, actions))
                timer.start(round(action["value"] * 1000))
                return
            try:
                if action["type"] == "filter":
                    # Neighbouring filter steps on one device restart its service only once
                    batch = [action]
                    while actions and actions[0]["type"] == "filter" and actions[0]["item"] == action["item"]:
                        batch.append(actions.pop(0))
                    self.set_filters(action["item"], batch)
                else:
                    self.perform(action)
            except Exception as error:
                self.failed.emit(str(getattr(error, "stderr", None) or error))

    def set_filters(self, item_id, batch):
        item = self.manager.store.items.get(item_id)
        if item is None:
            return
        chain = [dict(e) for e in item.get("filters", [])]
        for action in batch:
            entry = find_filter({"filters": chain}, action["filter"])
            if entry:
                entry["enabled"] = switched(action["mode"], entry["enabled"])
        if chain != item.get("filters", []):
            self.manager.set_filters(item_id, chain)

    def perform(self, action):
        manager, item_id, mode = self.manager, action["item"], action.get("mode")
        item = manager.store.items.get(item_id)
        if item is None:  # deleted devices are skipped
            return
        if action["type"] == "mute":
            manager.set_mute(item_id, switched(mode, bool(item["muted"])))
        elif action["type"] == "volume":
            amount = action["value"] / 100
            if mode != "set":
                if item["volume"] is None:
                    return
                amount = item["volume"] + (amount if mode == "up" else -amount)
            manager.set_volume(item_id, round(min(max(amount, 0), 1.5), 2))
        elif action["type"] == "default":
            manager.set_default(item_id)
        elif action["type"] == "connection":
            for connection in manager.store.connections:
                if connection["source_id"] == item_id and connection["output_id"] == action["output"]:
                    manager.set_connection(item_id, action["output"], switched(mode, connection["enabled"]))
                    break
