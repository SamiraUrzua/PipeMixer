"""Scripts: ordered actions, run by a hotkey or by hand."""
from PySide6.QtCore import QObject, QTimer, Signal

import filters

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
        self.saved_settings = {}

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
                elif action["type"] == "sound":
                    process = self.manager.play_sound(action["path"], action["value"] / 100, action["outputs"])
                    if action["wait"]:
                        timer = self.timers[script_id] = QTimer(self)
                        timer.setSingleShot(True)
                        timer.timeout.connect(lambda: self.run_actions(script_id, actions))
                        process.finished.connect(
                            lambda *_: timer.start() if self.timers.get(script_id) is timer else None
                        )
                        return
                else:
                    self.perform(script_id, action)
            except Exception as error:
                self.failed.emit(str(getattr(error, "stderr", None) or error))
        self.saved_settings.pop(script_id, None)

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

    def perform(self, script_id, action):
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
        elif action["type"] == "setting":
            entry = find_filter(item.get("filters", []), action["filter"])
            if entry is None:
                return
            for control, _, _, _, default in filters.filter_definition(entry["type"])[1]:
                if control == action["control"]:
                    current_value = entry["values"].get(control, default)
                    manager.ramp_filter(
                        item_id, entry["id"], control, current_value, action["value"], action["duration"]
                    )
        elif action["type"] in ("save", "restore"):
            entry = find_filter(item.get("filters", []), action["filter"])
            if entry is None:
                return
            current_values = {
                control: entry["values"].get(control, default)
                for control, _, _, _, default in filters.filter_definition(entry["type"])[1]
            }
            saved_settings = self.saved_settings.setdefault(script_id, {})
            if action["type"] == "save":
                saved_settings.setdefault(entry["id"], current_values)
            else:
                saved_values = saved_settings.pop(entry["id"], {})
                for control, current_value in current_values.items():
                    if control in saved_values:
                        manager.ramp_filter(
                            item_id, entry["id"], control, current_value, saved_values[control], action["duration"]
                        )
        elif action["type"] == "default":
            manager.set_default(item_id)
        elif action["type"] == "connection":
            for connection in manager.store.connections:
                if connection["source_id"] == item_id and connection["output_id"] == action["output"]:
                    manager.set_connection(item_id, action["output"], switched(mode, connection["enabled"]))
                    break