"""Scripts: ordered actions, run by a hotkey or by hand."""
from PySide6.QtCore import QObject, QTimer, Signal

from script_actions import DEFAULT_DEVICES, create_action


class ScriptRunner(QObject):
    failed = Signal(str)

    def __init__(self, manager):
        super().__init__()
        self.manager = manager
        self.waiting_runs = {}
        self.saved_settings = {}
        self.held_script_ids = set()

    def find_script(self, script_id):
        return next((script for script in self.manager.store.scripts if script["id"] == script_id), None)

    def press(self, script_id):
        script = self.find_script(script_id)
        if script is None or script["trigger"] == "release":
            return

        if script["trigger"] == "both":
            self.held_script_ids.add(script_id)
        self.run_actions(script_id, list(script["actions"]))

    def release(self, script_id):
        self.held_script_ids.discard(script_id)
        script = self.find_script(script_id)
        if script is None or script["trigger"] == "press":
            return

        waiting_run = self.waiting_runs.get(script_id)
        if script["trigger"] == "both" and script["release_waits"] and waiting_run is not None:
            waiting_run["actions"].extend(script["release_actions"])
        else:
            self.run_actions(script_id, list(script["release_actions"]))

    def run_by_name(self, name):
        matching_scripts = [script for script in self.manager.store.scripts if script["name"] == name]
        if not matching_scripts:
            raise ValueError(f"There is no script named \"{name}\"")
        if len(matching_scripts) > 1:
            raise ValueError(
                f"There are {len(matching_scripts)} scripts named \"{name}\", rename them so each is unique"
            )
        script = matching_scripts[0]
        press_actions = script["actions"] if script["trigger"] != "release" else []
        release_actions = script["release_actions"] if script["trigger"] != "press" else []
        self.run_actions(script["id"], [*press_actions, *release_actions])

    def run_actions(self, script_id, actions):
        saved_settings = self.saved_settings.setdefault(script_id, {})
        while actions:
            try:
                settings = dict(actions.pop(0))
                default_item_ids = {
                    default_device: self.manager.default_item_id(default_device.removeprefix("default_"))
                    for default_device in DEFAULT_DEVICES
                }
                for key in ("item", "output"):
                    default_device = settings.get(key)
                    if default_device in DEFAULT_DEVICES:
                        settings[key] = default_item_ids[default_device]
                        if settings[key] is None:
                            raise RuntimeError(
                                f"{DEFAULT_DEVICES[default_device]}: that device is not in PipeMixer, add it first"
                            )
                if "outputs" in settings:
                    settings["outputs"] = [
                        default_item_ids.get(output_id, output_id) for output_id in settings["outputs"]
                    ]
                action = create_action(self.manager.store, settings)
                if "device" in action.fields and action.item is None:  # deleted devices are skipped
                    continue
                resume_signal = action.run(self.manager, saved_settings)
            except Exception as error:
                self.failed.emit(str(getattr(error, "stderr", None) or error))
                continue

            if resume_signal is not None:
                current_run = self.waiting_runs[script_id] = {"actions": actions}  # pressing again restarts the script

                def resume():
                    if self.waiting_runs.get(script_id) is current_run:
                        self.run_actions(script_id, actions)

                resume_signal.connect(lambda *_: QTimer.singleShot(0, resume))
                return

        self.waiting_runs.pop(script_id, None)
        if script_id not in self.held_script_ids:
            self.saved_settings.pop(script_id, None)