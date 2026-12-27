from pathlib import Path

from PySide6.QtCore import QTimer

import filters
from pipewire_manager import MAXIMUM_VOLUME_PERCENT

MAXIMUM_VOLUME = MAXIMUM_VOLUME_PERCENT / 100
SWITCH_LABELS = {"on": "On", "off": "Off", "toggle": "Toggle"}
VOLUME_LABELS = {"set": "Set to", "up": "Raise by", "down": "Lower by"}
MEDIA_LABELS = {"pause": "Pause", "play": "Play", "toggle": "Toggle"}
DEFAULT_SPEAKERS = "default_sink"
DEFAULT_MICROPHONE = "default_source"
DEFAULT_DEVICES = {DEFAULT_SPEAKERS: "Default speakers", DEFAULT_MICROPHONE: "Default mic"}


def switched(mode, current):
    return not current if mode == "toggle" else mode == "on"


class ScriptAction:
    kind = ""
    label = ""
    fields = ()
    target_key = None
    default_devices = ()
    mode_labels = SWITCH_LABELS
    value_maximum = MAXIMUM_VOLUME_PERCENT
    value_suffix = " %"
    default_value = 100
    default_duration = 1

    def __init__(self, store, settings):
        self.store = store
        self.settings = settings
        self.item_id = settings.get("item")
        self.item = store.items.get(self.item_id)
        self.device_name = self.name_of(self.item_id)

    def name_of(self, item_id):
        if item_id in DEFAULT_DEVICES:
            return DEFAULT_DEVICES[item_id]
        item = self.store.items.get(item_id)
        return item["display_name"] if item else "Missing device"

    @classmethod
    def available_targets(cls, store, item_id):
        return []

    @classmethod
    def supports_item(cls, store, item_id):
        return cls.target_key is None or bool(cls.available_targets(store, item_id))

    def describe(self):
        raise NotImplementedError

    def run(self, manager, saved_settings):
        raise NotImplementedError


class MuteAction(ScriptAction):
    kind = "mute"
    label = "Mute"
    fields = ("device", "mode")
    default_devices = (DEFAULT_SPEAKERS, DEFAULT_MICROPHONE)

    def describe(self):
        return f"Mute {self.device_name}: {self.mode_labels[self.settings['mode']]}"

    def run(self, manager, saved_settings):
        manager.set_mute(self.item_id, switched(self.settings["mode"], bool(self.item["muted"])))


class VolumeAction(ScriptAction):
    kind = "volume"
    label = "Volume"
    fields = ("device", "mode", "value")
    default_devices = (DEFAULT_SPEAKERS, DEFAULT_MICROPHONE)
    mode_labels = VOLUME_LABELS

    def describe(self):
        mode_label = self.mode_labels[self.settings["mode"]].lower()
        return f"Volume, {self.device_name}: {mode_label} {self.settings['value']:g}%"

    def run(self, manager, saved_settings):
        mode = self.settings["mode"]
        volume, current_volume = self.settings["value"] / 100, self.item["volume"]
        if mode != "set" and current_volume is None:
            return
        if mode == "up":
            raise_limit = MAXIMUM_VOLUME if self.store.data["allow_volume_boost"] else 1
            volume = min(current_volume + volume, max(current_volume, raise_limit))
        elif mode == "down":
            volume = current_volume - volume
        manager.set_volume(self.item_id, round(min(max(volume, 0), MAXIMUM_VOLUME), 2))


class FilterAction(ScriptAction):
    target_key = "filter"

    def __init__(self, store, settings):
        super().__init__(store, settings)
        self.filter_id = settings["filter"]
        self.entry = filters.find_filter(self.item.get("filters", []) if self.item else [], self.filter_id)
        self.filter_title, self.controls = filters.filter_definition(self.entry["type"] if self.entry else None)
        self.current_values = {
            control.name: self.entry["values"].get(control.name, control.default) for control in self.controls
        }

    @classmethod
    def available_targets(cls, store, item_id):
        return [
            (f"{number}. {filters.filter_definition(entry['type'])[0]}", entry["id"])
            for number, entry in enumerate(store.items[item_id].get("filters", []), 1)
        ]


class FilterSwitchAction(FilterAction):
    kind = "filter"
    label = "Filter"
    fields = ("device", "target", "mode")

    def describe(self):
        return f"Filter {self.filter_title} on {self.device_name}: {self.mode_labels[self.settings['mode']]}"

    def run(self, manager, saved_settings):
        if self.entry is None:
            return
        enabled = switched(self.settings["mode"], self.entry["enabled"])
        if enabled != self.entry["enabled"]:
            manager.filter_controller.set_filter_enabled(self.item_id, self.filter_id, enabled)


class FilterSettingAction(FilterAction):
    kind = "setting"
    label = "Filter setting"
    fields = ("device", "target", "control", "value", "duration")

    def describe(self):
        for control in self.controls:
            if control.name == self.settings["control"]:
                scale, decimals = filters.display_format(self.entry["type"], control)
                return (f"{self.filter_title} on {self.device_name}: {control.label} to "
                        f"{self.settings['value'] * scale:.{decimals}f} over {self.settings['duration']:g} s")
        return f"{self.filter_title} on {self.device_name}: {self.settings['control']}"

    def run(self, manager, saved_settings):
        control_name = self.settings["control"]
        if control_name in self.current_values:
            manager.filter_controller.ramp_filter(
                self.item_id, self.filter_id, control_name, self.current_values[control_name],
                self.settings["value"], self.settings["duration"]
            )


class SaveFilterAction(FilterAction):
    kind = "save"
    label = "Save filter settings"
    fields = ("device", "target")

    def describe(self):
        return f"Save {self.filter_title} on {self.device_name}"

    def run(self, manager, saved_settings):
        saved_settings.setdefault(self.filter_id, self.current_values)


class RestoreFilterAction(FilterAction):
    kind = "restore"
    label = "Restore filter settings"
    fields = ("device", "target", "duration")
    default_duration = 0

    def describe(self):
        return f"Restore {self.filter_title} on {self.device_name} over {self.settings['duration']:g} s"

    def run(self, manager, saved_settings):
        saved_values = saved_settings.pop(self.filter_id, {})
        for control_name, current_value in self.current_values.items():
            if control_name in saved_values:
                manager.filter_controller.ramp_filter(
                    self.item_id, self.filter_id, control_name, current_value,
                    saved_values[control_name], self.settings["duration"]
                )


class ConnectionAction(ScriptAction):
    kind = "connection"
    label = "Source under an output"
    fields = ("device", "target", "mode")
    target_key = "output"
    default_devices = (DEFAULT_MICROPHONE,)

    @classmethod
    def available_targets(cls, store, item_id):
        if item_id == DEFAULT_MICROPHONE:
            output_ids = list(store.outputs)
        else:
            output_ids = [
                connection["output_id"] for connection in store.connections if connection["source_id"] == item_id
            ]
        if not output_ids:
            return []
        return [
            (DEFAULT_DEVICES[DEFAULT_SPEAKERS], DEFAULT_SPEAKERS),
            *((store.outputs[output_id]["display_name"], output_id) for output_id in output_ids),
        ]

    def describe(self):
        output_name = self.name_of(self.settings["output"])
        return f"{self.device_name} under {output_name}: {self.mode_labels[self.settings['mode']]}"

    def run(self, manager, saved_settings):
        output_id = self.settings["output"]
        for connection in self.store.connections:
            if connection["source_id"] == self.item_id and connection["output_id"] == output_id:
                manager.set_connection(
                    self.item_id, output_id, switched(self.settings["mode"], connection["enabled"])
                )
                break


class SoundAction(ScriptAction):
    kind = "sound"
    label = "Play sound"
    fields = ("sound", "outputs", "value", "wait")

    def describe(self):
        output_names = ", ".join(self.name_of(output_id) for output_id in self.settings["outputs"])
        waiting = ", wait until it ends" if self.settings["wait"] else ""
        return f"Play {Path(self.settings['path']).name} on {output_names} at {self.settings['value']:g}%{waiting}"

    def run(self, manager, saved_settings):
        process = manager.play_sound(self.settings["path"], self.settings["value"] / 100, self.settings["outputs"])
        return process.finished if self.settings["wait"] else None


class MediaAction(ScriptAction):
    kind = "media"
    label = "Media playback"
    fields = ("device", "mode")
    mode_labels = MEDIA_LABELS

    @classmethod
    def supports_item(cls, store, item_id):
        return store.items[item_id].get("is_app", False)

    def describe(self):
        return f"Media playback, {self.device_name}: {self.mode_labels[self.settings['mode']]}"

    def run(self, manager, saved_settings):
        manager.control_media(self.item_id, self.settings["mode"])


class DefaultDeviceAction(ScriptAction):
    kind = "default"
    label = "Set default device"
    fields = ("default", "device")

    @classmethod
    def supports_item(cls, store, item_id):
        return not store.items[item_id].get("is_app", False)

    @classmethod
    def default_device_for(cls, store, item_id):
        is_microphone = item_id in store.sources or store.items[item_id].get("is_virtual", False)
        return DEFAULT_MICROPHONE if is_microphone else DEFAULT_SPEAKERS

    def describe(self):
        if self.item is None:
            return f"Set default: {self.device_name}"
        return f"Set {DEFAULT_DEVICES[self.default_device_for(self.store, self.item_id)].lower()}: {self.device_name}"

    def run(self, manager, saved_settings):
        manager.set_default(self.item_id)


class DelayAction(ScriptAction):
    kind = "delay"
    label = "Delay"
    fields = ("value",)
    value_maximum = 3600
    value_suffix = " s"
    default_value = 5

    def describe(self):
        return f"Wait {self.settings['value']:g} s"

    def run(self, manager, saved_settings):
        timer = QTimer(manager)
        timer.setSingleShot(True)
        timer.timeout.connect(timer.deleteLater)
        timer.start(round(self.settings["value"] * 1000))
        return timer.timeout


SCRIPT_ACTIONS = {
    action_class.kind: action_class
    for action_class in (
        MuteAction, VolumeAction, FilterSwitchAction, FilterSettingAction, SaveFilterAction, RestoreFilterAction,
        ConnectionAction, SoundAction, MediaAction, DefaultDeviceAction, DelayAction,
    )
}


def create_action(store, settings):
    return SCRIPT_ACTIONS[settings["type"]](store, settings)