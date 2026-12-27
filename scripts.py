"""Scripts: ordered actions, run by a hotkey or by hand."""
from PySide6.QtCore import QObject, QTimer, Signal

from script_actions import create_action


class ScriptRunner(QObject):
    failed = Signal(str)

    def __init__(self, manager):
        super().__init__()
        self.manager = manager
        self.waiting_runs = {}
        self.saved_settings = {}

    def run(self, script_id):
        for script in self.manager.store.data["scripts"]:
            if script["id"] == script_id:
                self.run_actions(script_id, [dict(action) for action in script["actions"]])
                break

    def run_by_name(self, name):
        matching_ids = [script["id"] for script in self.manager.store.scripts if script["name"] == name]
        if not matching_ids:
            raise ValueError(f"There is no script named \"{name}\"")
        if len(matching_ids) > 1:
            raise ValueError(f"There are {len(matching_ids)} scripts named \"{name}\", rename them so each is unique")
        self.run(matching_ids[0])

    def run_actions(self, script_id, actions):
        saved_settings = self.saved_settings.setdefault(script_id, {})
        while actions:
            try:
                action = create_action(self.manager.store, actions.pop(0))
                if "device" in action.fields and action.item is None:  # deleted devices are skipped
                    continue
                resume_signal = action.run(self.manager, saved_settings)
            except Exception as error:
                self.failed.emit(str(getattr(error, "stderr", None) or error))
                continue

            if resume_signal is not None:
                current_run = self.waiting_runs[script_id] = object()  # pressing again restarts the script

                def resume():
                    if self.waiting_runs.get(script_id) is current_run:
                        self.run_actions(script_id, actions)

                resume_signal.connect(lambda *_: QTimer.singleShot(0, resume))
                return

        self.waiting_runs.pop(script_id, None)
        self.saved_settings.pop(script_id, None)