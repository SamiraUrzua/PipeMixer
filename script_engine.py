import inspect
import math
import re
from pathlib import Path
from typing import NamedTuple

from lupa.lua54 import LuaRuntime, lua_type

import filters
from peak_meter import MINIMUM_DECIBELS
from pipewire_manager import MAXIMUM_VOLUME_PERCENT
from priority import LevelListener

INSTRUCTION_LIMIT = 10_000_000
FREE_CALLS_WITHOUT_WAIT = 200
CALLS_PER_ADDED_WAIT = 10
MEMORY_LIMIT_BYTES = 64 * 1024 * 1024
HELD_CHECK_SECONDS = 0.01
MINIMUM_WAIT_SECONDS = 0.01
LEVEL_START_SECONDS = 0.4
MAXIMUM_SECONDS = 3600
DEFAULT_DEVICES = {
    "default_sink": ("Default speakers", "output"),
    "default_source": ("Default mic", "microphone"),
}

PRELUDE = r"""
function(host, instruction_limit, held_check_seconds)
    local error, load, pcall, setmetatable, tostring, type = error, load, pcall, setmetatable, tostring, type
    local create_thread, resume_thread, thread_status, yield =
        coroutine.create, coroutine.resume, coroutine.status, coroutine.yield
    local concat, pack, unpack = table.concat, table.pack, table.unpack
    local set_hook, get_info = debug.sethook, debug.getinfo
    local host_inputs = setmetatable({}, { __mode = "k" })
    local running_thread

    local function call(host_function, ...)
        local completed, succeeded, result, pause_action, pause_detail = pcall(host_function, ...)
        if not completed then
            error("This value cannot be used here", 3)
        end
        if not succeeded then
            error(result, 3)
        end
        if pause_action then
            yield(pause_action, pause_detail)
        end
        return result
    end

    local function host_values(...)
        local values = pack(...)
        for index = 1, values.n do
            values[index] = host_inputs[values[index]] or values[index]
        end
        return unpack(values, 1, values.n)
    end

    local input_metatable = {
        __metatable = false,
        __index = function(object, name)
            name = tostring(name)
            if not call(host.is_method, host_inputs[object], name) then
                if name == "level" then
                    call(host.listen, host_inputs[object])
                end
                return (call(host.read, host_inputs[object], name))
            end
            return function(target, ...)
                if not host_inputs[target] then
                    error("Expected an input here, and a colon before the method name", 2)
                end
                return (call(host.call_method, host_inputs[target], name, host_values(...)))
            end
        end,
        __newindex = function(object, name, value)
            call(host.write, host_inputs[object], tostring(name), (host_values(value)))
        end,
    }

    local function input_creator(kind)
        return function(...)
            local line = get_info(2, "l").currentline
            local host_input = call(host.create_input, line, kind, host_values(...))
            local object = {}
            host_inputs[object] = host_input
            return setmetatable(object, input_metatable)
        end
    end

    string.dump = nil
    local environment = {
        assert = assert, error = error, ipairs = ipairs, next = next, pairs = pairs, pcall = pcall, select = select,
        tonumber = tonumber, tostring = tostring, type = type, math = math, string = string, table = table,
        input = { device = input_creator("device"), filter = input_creator("filter"), sound = input_creator("sound") },
        hotkey = setmetatable({}, {
            __metatable = false,
            __index = function(_, name)
                if name ~= "held" then
                    error("hotkey has no \"" .. tostring(name) .. "\"", 2)
                end
                call(host.wait, held_check_seconds)
                return (call(host.is_hotkey_held))
            end,
            __newindex = function()
                error("hotkey cannot be changed", 2)
            end,
        }),
        wait = function(seconds)
            call(host.wait, seconds)
        end,
        print = function(...)
            local texts = pack(...)
            for index = 1, texts.n do
                texts[index] = tostring(texts[index])
            end
            call(host.show_message, concat(texts, "  "))
        end,
    }
    environment._G = environment

    local function resume_limited(thread)
        local function stop_running()
            set_hook(thread, stop_running, "", 1)
            error("This ran too long without a wait()", 2)
        end
        set_hook(thread, stop_running, "", instruction_limit)
        return resume_thread(thread)
    end

    local function describe_error(message)
        return type(message) == "string" and message or "The script raised an error"
    end

    local function load_script(code)
        local chunk, syntax_message = load(code, "=script", "t", environment)
        if not chunk then
            return syntax_message
        end
        local succeeded, message = resume_limited(create_thread(chunk))
        return succeeded and "" or describe_error(message)
    end

    local function has_function(function_name)
        return type(environment[function_name]) == "function"
    end

    local function start(function_name)
        running_thread = create_thread(environment[function_name])
    end

    local function resume()
        local succeeded, action, detail = resume_limited(running_thread)
        if not succeeded then
            return "error", describe_error(action)
        end
        if thread_status(running_thread) == "dead" then
            return "finished", ""
        end
        return action, detail or ""
    end

    return load_script, has_function, start, resume
end
"""


class ScriptError(Exception):
    def __init__(self, message):
        location = re.match(r"script:(\d+): ", message)
        self.line = int(location[1]) if location else None
        self.message = message[location.end():] if location else message
        super().__init__(f"Line {self.line}: {self.message}" if location else message)


class Pause(NamedTuple):
    action: str
    detail: object


def checked_number(value, minimum, maximum):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ScriptError("Use a number here")
    return min(max(value, minimum), maximum)


def checked_switch(value):
    if not isinstance(value, bool):
        raise ScriptError("Use true or false here")
    return value


def checked_device(value):
    if not isinstance(value, Device):
        raise ScriptError("Expected a device here")
    return value


class Input:
    script_names = ()

    def __init__(self, script, line):
        self.script = script
        self.manager = script.manager
        self.store = script.manager.store
        self.line = line


class Device(Input):
    script_names = (
        "volume", "muted", "online", "is_default", "make_default", "is_connected", "set_connected",
        "level", "playing", "play", "pause", "toggle_playback",
    )

    def __init__(self, script, line, device_id=""):
        super().__init__(script, line)
        self.device_id = device_id

    def find(self):
        if self.device_id in DEFAULT_DEVICES:
            item_id = self.manager.default_item_id(self.device_id.removeprefix("default_"))
            if item_id is None:
                raise ScriptError(
                    f"{DEFAULT_DEVICES[self.device_id][0]}: that device is not in PipeMixer, add it first"
                )
            return item_id
        if self.device_id in self.store.items:
            return self.device_id
        if not self.script.is_command:
            raise ScriptError("Choose this device first")

        items = self.store.items
        matching_ids = [
            item_id for item_id, item in items.items()
            if item["display_name"].casefold() == str(self.device_id).casefold()
        ]
        if not matching_ids:
            names = ", ".join(item["display_name"] for item in items.values())
            raise ScriptError(f'There is no device named "{self.device_id}", the devices are: {names}')
        if len(matching_ids) > 1:
            raise ScriptError(
                f'There are {len(matching_ids)} devices named "{self.device_id}", rename them so each is unique'
            )
        return matching_ids[0]

    def find_connection(self, output):
        source_id, output_id = self.find(), checked_device(output).find()
        if source_id not in self.store.sources or output_id not in self.store.outputs:
            raise ScriptError("Only an app or a mic can be connected to an output")
        return source_id, output_id

    def find_app(self):
        item_id = self.find()
        if self.store.device_kind(item_id) != "app":
            raise ScriptError("Only apps can play or pause")
        return item_id

    @property
    def volume(self):
        return round((self.store.items[self.find()]["volume"] or 0) * 100, 1)

    @volume.setter
    def volume(self, percent):
        maximum_percent = MAXIMUM_VOLUME_PERCENT if self.store.data["allow_volume_boost"] else 100
        self.manager.set_volume(self.find(), round(checked_number(percent, 0, maximum_percent) / 100, 3))

    @property
    def muted(self):
        return bool(self.store.items[self.find()]["muted"])

    @muted.setter
    def muted(self, muted):
        self.manager.set_mute(self.find(), checked_switch(muted))

    def listen(self):
        """Follows the sound of the device until the script ends, and tells how long to wait for the level."""
        item_id = self.find()
        listener = self.script.level_listeners.get(item_id)
        if listener is None:
            listener = self.script.level_listeners[item_id] = LevelListener(self.manager)
        target = None if self.store.items[item_id]["muted"] else self.manager.meter_target(item_id)
        is_new_target = target != listener.target
        listener.set_target(target)
        return LEVEL_START_SECONDS if is_new_target else HELD_CHECK_SECONDS

    @property
    def level(self):
        listener = self.script.level_listeners.get(self.find())
        peak = listener.level if listener else 0
        return round(max(20 * math.log10(max(peak, 0.000001)), float(MINIMUM_DECIBELS)), 1)

    @property
    def online(self):
        return bool(self.manager.nodes_for_item(self.find()))

    @property
    def is_default(self):
        return bool(self.manager.is_default(self.find()))

    def make_default(self):
        item_id = self.find()
        if self.store.device_kind(item_id) == "app":
            raise ScriptError("An app cannot be the default device")
        self.manager.set_default(item_id)

    def is_connected(self, output):
        source_id, output_id = self.find_connection(output)
        return any(
            connection["enabled"]
            for connection in self.store.connections
            if connection["source_id"] == source_id and connection["output_id"] == output_id
        )

    def set_connected(self, output, connected):
        if checked_switch(connected) != self.is_connected(output):
            self.manager.set_connection(*self.find_connection(output), connected)

    @property
    def playing(self):
        return self.manager.is_playing(self.find_app())

    def play(self):
        self.manager.control_media(self.find_app(), "play")

    def pause(self):
        self.manager.control_media(self.find_app(), "pause")

    def toggle_playback(self):
        self.manager.control_media(self.find_app(), "toggle")


class Filter(Input):
    script_names = ("enabled", "settings", "get", "set", "fade")

    def __init__(self, script, line, device, filter_type, filter_id=""):
        super().__init__(script, line)
        self.device = checked_device(device)
        self.filter_type = filter_type
        self.filter_id = filter_id

    def find(self):
        item_id = self.device.find()
        item = self.store.items[item_id]
        chain = item.get("filters", [])
        entries = [entry for entry in chain if entry["type"] == self.filter_type]
        if not entries and self.script.is_command:
            titles = [filters.filter_title(entry) for entry in chain]
            wanted_title = str(self.filter_type).casefold()
            entries = [entry for entry, title in zip(chain, titles) if title.casefold() == wanted_title] or [
                entry for entry in chain if filters.filter_definition(entry["type"])[0].casefold() == wanted_title
            ]
            if not entries:
                raise ScriptError(
                    f'{item["display_name"]} has no filter named "{self.filter_type}", '
                    f"its filters are: {', '.join(titles) or 'none'}"
                )
        if not entries:
            title = filters.filter_definition(self.filter_type)[0]
            raise ScriptError(f"Add the filter {title} to {item['display_name']} first")
        return item_id, filters.find_filter(entries, self.filter_id) or entries[0]

    def find_control(self, control_name):
        item_id, entry = self.find()
        title, controls = filters.filter_definition(entry["type"])
        for control in controls:
            if control_name in (control.label, control.name):
                scale, _ = filters.display_format(entry["type"], control)
                return item_id, entry, control, scale
        raise ScriptError(f'{title} has no setting named "{control_name}"')

    @property
    def enabled(self):
        return bool(self.find()[1]["enabled"])

    @enabled.setter
    def enabled(self, enabled):
        item_id, entry = self.find()
        if not filters.is_installed(entry["type"]):
            title = filters.filter_definition(entry["type"])[0]
            raise ScriptError(f"The plugin of {title} is not installed")
        if checked_switch(enabled) != entry["enabled"]:
            self.manager.filter_controller.set_filter_enabled(item_id, entry["id"], enabled)

    @property
    def settings(self):
        """A press that interrupts its own script gets the settings from before the first press."""
        _, entry = self.find()
        values = self.script.interrupted_values.pop(entry["id"], None) or dict(entry["values"])
        self.script.saved_values.setdefault(entry["id"], values)
        settings = {}
        for control in filters.filter_definition(entry["type"])[1]:
            scale, _ = filters.display_format(entry["type"], control)
            settings[control.label] = round(values.get(control.name, control.default) * scale, 7)
        return self.script.lua.table_from(settings)

    @settings.setter
    def settings(self, saved_settings):
        if lua_type(saved_settings) != "table":
            raise ScriptError("No settings were saved in this variable")
        self.fade(saved_settings, 0)

    def get(self, control_name):
        _, entry, control, scale = self.find_control(control_name)
        return round(entry["values"].get(control.name, control.default) * scale, 7)

    def set(self, control_name, value):
        self.fade(control_name, value, 0)

    def fade(self, control_name_or_settings, value_or_seconds, seconds=None):
        if lua_type(control_name_or_settings) == "table":
            for control_name, value in dict(control_name_or_settings.items()).items():
                self.fade(control_name, value, value_or_seconds)
            self.script.saved_values.pop(self.find()[1]["id"], None)
            return

        item_id, entry, control, scale = self.find_control(control_name_or_settings)
        minimum, maximum = control.minimum * scale, control.maximum * scale
        target_value = checked_number(value_or_seconds, minimum, maximum) / scale
        self.manager.filter_controller.ramp_filter(
            item_id,
            entry["id"],
            control.name,
            entry["values"].get(control.name, control.default),
            min(max(target_value, control.minimum), control.maximum),
            checked_number(seconds, 0, MAXIMUM_SECONDS),
        )


class Sound(Input):
    script_names = ("play", "play_and_wait")

    def __init__(self, script, line, sound_id=""):
        super().__init__(script, line)
        self.sound_id = sound_id

    def find(self):
        sounds = self.store.data["sounds"]
        if self.sound_id in sounds:
            return sounds[self.sound_id]
        if not self.script.is_command:
            raise ScriptError("Choose this sound first")

        sound_name = str(self.sound_id)
        if Path(sound_name).is_absolute():
            return sound_name
        for sound_path in sounds.values():
            if Path(sound_path).stem.casefold() == sound_name.casefold():
                return sound_path
        names = ", ".join(Path(sound_path).stem for sound_path in sounds.values()) or "none"
        raise ScriptError(f'There is no sound named "{sound_name}", use a full path or one of these: {names}')

    def start(self, percent, outputs):
        if not outputs:
            raise ScriptError("Choose at least one output for the sound")
        output_ids = [checked_device(output).find() for output in outputs]
        volume = checked_number(percent, 0, MAXIMUM_VOLUME_PERCENT) / 100
        return self.manager.play_sound(self.find(), volume, output_ids)

    def play(self, percent, *outputs):
        self.start(percent, outputs)

    def play_and_wait(self, percent, *outputs):
        return Pause("sound", self.start(percent, outputs))


INPUT_KINDS = {"device": Device, "filter": Filter, "sound": Sound}


def refuse_attribute(*_):
    raise AttributeError("Not available")


syntax_runtime = LuaRuntime(register_eval=False, register_builtins=False, attribute_filter=refuse_attribute)
compile_message = syntax_runtime.eval(
    'function(code) local chunk, message = load(code, "=script", "t", {}) return chunk and "" or message end'
)


def syntax_error(code):
    message = compile_message(code)
    return ScriptError(message) if message else None


def call_checked(function, *arguments):
    try:
        inspect.signature(function).bind(*arguments)
    except TypeError as error:
        raise ScriptError("There are missing or extra values in the parentheses") from error
    return function(*arguments)


class LuaScript:
    def __init__(self, manager, script, is_hotkey_held, show_message):
        self.manager = manager
        self.script = script
        self.inputs = []
        self.is_loading = True
        self.is_command = script.get("is_command", False)
        self.saved_values = {}
        self.interrupted_values = {}
        self.level_listeners = {}
        self.calls_without_wait = 0

        def guard(function):
            def call(*arguments):
                try:
                    if self.is_loading and function != self.create_input:
                        raise ScriptError("Use this inside pressed() or released()")
                    result = function(*arguments)
                except Exception as error:
                    return False, str(error) or type(error).__name__
                if isinstance(result, Pause):
                    self.calls_without_wait = 0
                    return True, None, *result

                self.calls_without_wait += 1
                needs_wait = self.calls_without_wait > FREE_CALLS_WITHOUT_WAIT and not self.is_loading
                if needs_wait and self.calls_without_wait % CALLS_PER_ADDED_WAIT == 0:
                    return True, result, "wait", MINIMUM_WAIT_SECONDS
                return True, result

            return call

        self.lua = LuaRuntime(
            unpack_returned_tuples=True,
            register_eval=False,
            register_builtins=False,
            attribute_filter=refuse_attribute,
            max_memory=MEMORY_LIMIT_BYTES,
        )
        host = self.lua.table_from({
            "create_input": guard(self.create_input),
            "is_method": guard(self.is_method),
            "listen": guard(self.listen),
            "read": guard(self.read),
            "write": guard(self.write),
            "call_method": guard(self.call_method),
            "wait": guard(self.wait),
            "is_hotkey_held": guard(is_hotkey_held),
            "show_message": guard(show_message),
        })
        load_script, self.defines_function, self.start_function, self.resume = self.lua.eval(PRELUDE)(
            host, INSTRUCTION_LIMIT, HELD_CHECK_SECONDS
        )
        try:
            error_message = load_script(script["code"])
        except Exception as error:
            error_message = str(error) or type(error).__name__
        self.is_loading = False
        if error_message:
            self.close()
            raise ScriptError(error_message)

    def close(self):
        self.lua = self.defines_function = self.start_function = self.resume = None

    def start(self, function_name):
        self.calls_without_wait = 0
        self.start_function(function_name)

    def has_function(self, name):
        """An empty function counts as missing, so an empty released() does not cancel the press."""
        is_empty = re.search(rf"function\s+{name}\s*\(\s*\)\s*end\b", self.script["code"])
        return self.defines_function(name) and not is_empty

    def stop_listening(self):
        for listener in self.level_listeners.values():
            listener.set_target(None)
        self.level_listeners.clear()

    def keep_interrupted_values(self):
        self.interrupted_values = {**self.saved_values, **self.interrupted_values}
        self.saved_values = {}

    def clear_saved_values(self):
        self.saved_values.clear()
        self.interrupted_values.clear()

    def check_inputs(self):
        for script_input in self.inputs:
            try:
                script_input.find()
            except ScriptError as error:
                raise ScriptError(f"script:{script_input.line}: {error}") from error

    def create_input(self, line, kind, *arguments):
        if not self.is_loading and not self.is_command:
            raise ScriptError("Define inputs at the top of the script, outside functions")
        script_input = call_checked(INPUT_KINDS[kind], self, line, *arguments)
        self.inputs.append(script_input)
        return script_input

    def is_method(self, script_input, name):
        return name in script_input.script_names and callable(getattr(type(script_input), name))

    def listen(self, script_input):
        return Pause("wait", script_input.listen()) if isinstance(script_input, Device) else None

    def read(self, script_input, name):
        if name not in script_input.script_names:
            raise ScriptError(f'This input has no "{name}"')
        return getattr(script_input, name)

    def write(self, script_input, name, value):
        attribute = getattr(type(script_input), name) if name in script_input.script_names else None
        if not isinstance(attribute, property) or attribute.fset is None:
            raise ScriptError(f'"{name}" cannot be changed')
        setattr(script_input, name, value)

    def call_method(self, script_input, name, *arguments):
        if not self.is_method(script_input, name):
            raise ScriptError(f'This input has no "{name}"')
        return call_checked(getattr(script_input, name), *arguments)

    def wait(self, seconds):
        return Pause("wait", checked_number(seconds, MINIMUM_WAIT_SECONDS, MAXIMUM_SECONDS))