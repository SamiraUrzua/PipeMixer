"""Scripts: Lua code, run by a hotkey or by hand."""
from PySide6.QtCore import QObject, QTimer, Signal

from script_engine import LuaScript, ScriptError


class ScriptRunner(QObject):
    failed = Signal(str)
    message = Signal(str, str)

    def __init__(self, manager):
        super().__init__()
        self.manager = manager
        self.loaded_scripts = {}
        self.runs = {}
        self.held_script_ids = set()
        manager.sound_finished.connect(self.continue_after_sound)

    def find_script(self, script_id):
        return next((script for script in self.manager.store.scripts if script["id"] == script_id), None)

    def load(self, script_id):
        lua_script = self.loaded_scripts.get(script_id)
        if lua_script is None:
            lua_script = self.loaded_scripts[script_id] = LuaScript(
                self.manager,
                self.find_script(script_id),
                lambda: script_id in self.held_script_ids,
                lambda text: self.message.emit(script_id, text),
            )
        return lua_script

    def unload(self, script_id):
        self.stop(script_id)
        lua_script = self.loaded_scripts.pop(script_id, None)
        if lua_script is not None:
            lua_script.close()

    def press(self, script_id):
        self.held_script_ids.add(script_id)
        self.start(script_id, ["pressed"])

    def release(self, script_id):
        self.held_script_ids.discard(script_id)
        script = self.find_script(script_id)
        lua_script = self.loaded_scripts.get(script_id)
        if script is None or lua_script is None:
            return

        current_run = self.runs.get(script_id)
        if not lua_script.has_function("released"):
            if current_run is None:
                lua_script.clear_saved_values()
        elif script["release_waits"] and current_run is not None:
            current_run["functions"].append("released")
        else:
            self.start(script_id, ["released"])

    def run(self, script_id):
        self.start(script_id, ["pressed", "released"])

    def run_by_name(self, name):
        matching_scripts = [script for script in self.manager.store.scripts if script["name"] == name]
        if not matching_scripts:
            raise ValueError(f"There is no script named \"{name}\"")
        if len(matching_scripts) > 1:
            raise ValueError(
                f"There are {len(matching_scripts)} scripts named \"{name}\", rename them so each is unique"
            )
        self.run(matching_scripts[0]["id"])

    def start(self, script_id, function_names):
        if self.find_script(script_id) is None:
            return

        self.stop(script_id)
        try:
            lua_script = self.load(script_id)
            lua_script.check_inputs()
            if "pressed" in function_names:
                lua_script.keep_interrupted_values()
        except ScriptError as error:
            self.report(script_id, str(error))
            return

        timer = QTimer(self)
        timer.setSingleShot(True)
        run = self.runs[script_id] = {
            "functions": [name for name in function_names if lua_script.has_function(name)],
            "function_started": False,
            "timer": timer,
            "sound_name": None,
        }
        timer.timeout.connect(lambda: self.advance(script_id, run))
        self.advance(script_id, run)

    def stop(self, script_id):
        run = self.runs.pop(script_id, None)
        if run is not None:
            run["timer"].stop()
            run["timer"].deleteLater()

    def advance(self, script_id, run):
        if self.runs.get(script_id) is not run:
            return

        lua_script = self.loaded_scripts[script_id]
        while run["function_started"] or run["functions"]:
            if not run["function_started"]:
                lua_script.start(run["functions"].pop(0))
                run["function_started"] = True

            try:
                action, detail = lua_script.resume()
            except Exception as error:
                action, detail = "error", str(error)

            if action == "error":
                self.report(script_id, str(ScriptError(detail)))
                break
            if action == "finished":
                run["function_started"] = False
            elif action == "wait":
                run["timer"].start(round(detail * 1000))
                return
            elif action == "sound" and detail in self.manager.sounds:
                run["sound_name"] = detail
                return

        self.stop(script_id)
        if script_id not in self.held_script_ids:
            lua_script.clear_saved_values()

    def continue_after_sound(self, sound_name):
        for script_id, run in list(self.runs.items()):
            if run["sound_name"] == sound_name:
                run["sound_name"] = None
                self.advance(script_id, run)

    def report(self, script_id, text):
        self.message.emit(script_id, text)
        self.failed.emit(f"{self.find_script(script_id)['name']}: {text}")