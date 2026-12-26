"""Scripts: ordered actions, run by a hotkey or by hand."""
from PySide6.QtCore import QObject, QTimer, Signal

MAXIMUM_VOLUME = 1.5


def find_filter(chain, filter_id):
    return next((entry for entry in chain if entry.get("id") == filter_id), None)


def switched(mode, current):
    return not current if mode == "toggle" else mode == "on"


class ScriptRunner(QObject):
    failed = Signal(str)

    def __init__(self, manager):
        super().__init__()
        self.manager = manager
        self.timers = {}

    def run(self, script_id):
        for script in self.manager.store.data["scripts"]:
            if script["id"] == script_id:
                self.run_actions(script_id, [dict(action) for action in script["actions"]])
                break

    def run_actions(self, script_id, actions):
        if script_id in self.timers:  # pressing again restarts the script
            previous_timer = self.timers.pop(script_id)
            previous_timer.stop()
            previous_timer.deleteLater()

        while actions:
            action = actions.pop(0)
            if action["type"] == "delay":
                timer = self.timers[script_id] = QTimer(self)
                timer.setSingleShot(True)
                timer.timeout.connect(lambda: self.run_actions(script_id, actions))
                timer.start(round(action["value"] * 1000))
                return
            try:
                if action["type"] == "filter":
                    # Neighbouring filter steps on one device restart its service only once
                    filter_actions = [action]
                    while actions and actions[0]["type"] == "filter" and actions[0]["item"] == action["item"]:
                        filter_actions.append(actions.pop(0))
                    self.switch_filters(action["item"], filter_actions)
                else:
                    self.perform(action)
            except Exception as error:
                self.failed.emit(str(getattr(error, "stderr", None) or error))

    def switch_filters(self, item_id, filter_actions):
        item = self.manager.store.items.get(item_id)
        if item is None:
            return
        current_chain = item.get("filters", [])
        chain = [dict(entry) for entry in current_chain]
        for action in filter_actions:
            entry = find_filter(chain, action["filter"])
            if entry:
                entry["enabled"] = switched(action["mode"], entry["enabled"])
        if chain != current_chain:
            self.manager.set_filters(item_id, chain)

    def perform(self, action):
        manager, item_id, mode = self.manager, action["item"], action.get("mode")
        item = manager.store.items.get(item_id)
        if item is None:  # deleted devices are skipped
            return
        if action["type"] == "mute":
            manager.set_mute(item_id, switched(mode, bool(item["muted"])))
        elif action["type"] == "volume":
            volume, current_volume = action["value"] / 100, item["volume"]
            if mode != "set" and current_volume is None:
                return
            if mode == "up":
                raise_limit = MAXIMUM_VOLUME if manager.store.data["allow_volume_boost"] else 1
                volume = min(current_volume + volume, max(current_volume, raise_limit))
            elif mode == "down":
                volume = current_volume - volume
            manager.set_volume(item_id, round(min(max(volume, 0), MAXIMUM_VOLUME), 2))
        elif action["type"] == "default":
            manager.set_default(item_id)
        elif action["type"] == "connection":
            for connection in manager.store.connections:
                if connection["source_id"] == item_id and connection["output_id"] == action["output"]:
                    manager.set_connection(item_id, action["output"], switched(mode, connection["enabled"]))
                    break
