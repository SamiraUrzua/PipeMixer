import json
import os
import shutil
import time
import uuid
from pathlib import Path

from PySide6.QtCore import QTimer

from script_lines import read_ids, remove_ids, restore_ids
from script_templates import SCRIPT_TEMPLATES

CONFIG_DIRECTORY = Path.home() / ".config" / "pipemixer"
STORE_PATH = CONFIG_DIRECTORY / "store.json"
SCRIPTS_DIRECTORY = CONFIG_DIRECTORY / "scripts"
BACKUP_DIRECTORY = CONFIG_DIRECTORY / "backup"
SCRIPT_FILE_SUFFIX = ".lua"
SCRIPT_FILE_NAME_LIMIT_BYTES = 200
MAXIMUM_NAME_LENGTH = 100
RELEASE_WAITS_LINE = "release_waits = true\n"
UNSAVED_ITEM_STATE = {"volume": None, "muted": None}
SCRIPT_DEFAULTS = {"hotkey": "", "hotkey_code": None, "blocks_input": True}
SAVE_DELAY_MILLISECONDS = 1000
DEFAULT_PRIORITY = {"source_ids": [], "trigger_level": -40, "lowered_volume": 0.5, "restore_seconds": 1}
NEW_SCRIPT_CODE = "function pressed()\nend\n\nfunction released()\nend\n"


def write_file(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    with temporary_path.open("wb") as temporary_file:
        temporary_file.write(content if isinstance(content, bytes) else content.encode())
        temporary_file.flush()
        os.fsync(temporary_file.fileno())
    temporary_path.replace(path)


def replace_failed_settings():
    """Keeps a copy of the settings that PipeMixer could not open with, and puts the backup in their place."""
    failed_settings = STORE_PATH.read_bytes()
    copy_path = STORE_PATH.with_name(f"store-damaged-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}.json")
    STORE_PATH.replace(copy_path)
    backup_path = BACKUP_DIRECTORY / STORE_PATH.name
    if backup_path.exists() and backup_path.read_bytes() != failed_settings:
        write_file(STORE_PATH, backup_path.read_bytes())
        return f"Your settings were damaged, so the last ones that worked were restored. The damaged ones are in {copy_path}"
    return f"Your settings were damaged, so PipeMixer started over. The damaged ones are in {copy_path}"


def script_file_path(name):
    return SCRIPTS_DIRECTORY / f"{name}{SCRIPT_FILE_SUFFIX}"


def read_script_file(path):
    code = path.read_text()
    release_waits = code.startswith(RELEASE_WAITS_LINE)
    if release_waits:
        code = code.removeprefix(RELEASE_WAITS_LINE).lstrip("\n")
    return code, release_waits


def script_file_content(code, release_waits):
    header = f"{RELEASE_WAITS_LINE}\n" if release_waits else ""
    return f"{header}{remove_ids(code).rstrip()}\n"


class Store:
    def __init__(self):
        self.data = {
            "sources": {},
            "outputs": {},
            "simple_scripts": True,
            "theme": "system",
            "sounds": {},
            "window_size": None,
            "window_maximized": False,
            "filters_window_size": None,
            "filters_meter_height": None,
            "show_peaks": True,
            "allow_volume_boost": True,
            "close_to_tray": True,
            "websocket_control": False,
            "hide_offline_devices": False,
            "enabled_filters": [
                "rnnoise", "deepfilter", "gain", "highpass", "lowpass", "bandpass", "lowshelf", "highshelf", "peaking",
                "notch", "delay", "dcblock", "zeroramp", "clamp", "noisegate", "swh_gate", "swh_sc4m",
                "swh_fastLookaheadLimiter", "swh_mbeq", "swh_singlePara", "swh_gverb", "swh_pitchScale",
            ],
        }
        if STORE_PATH.exists():
            self.data.update(json.loads(STORE_PATH.read_text()))
        for item in self.items.values():
            item.update(UNSAVED_ITEM_STATE)
        saved_scripts = self.data.pop("scripts", [])

        self.save_timer = QTimer()
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(SAVE_DELAY_MILLISECONDS)
        self.save_timer.timeout.connect(self.save)

        saved_file_names = {script["file_name"] for script in saved_scripts}
        new_scripts = [
            {"id": str(uuid.uuid4()), **SCRIPT_DEFAULTS, "file_name": script_path.name}
            for script_path in sorted(SCRIPTS_DIRECTORY.glob(f"*{SCRIPT_FILE_SUFFIX}"))
            if script_path.name not in saved_file_names
        ]
        self.scripts = []
        for script in saved_scripts + new_scripts:
            script_path = SCRIPTS_DIRECTORY / script.pop("file_name")
            try:
                code, release_waits = read_script_file(script_path)
            except (OSError, ValueError) as error:
                print(f"Could not read the script {script_path}: {error}")
                continue

            chosen_ids = script.pop("chosen_ids", {})
            script.update(name=script_path.stem, code=restore_ids(code, chosen_ids), release_waits=release_waits)
            self.scripts.append(script)

        if not SCRIPTS_DIRECTORY.exists():
            for template_name, template_code in SCRIPT_TEMPLATES.items():
                self.add_script(template_name, template_code)
        self.save_later()

    @property
    def sources(self):
        return self.data["sources"]

    @property
    def outputs(self):
        return self.data["outputs"]

    @property
    def items(self):
        return {**self.sources, **self.outputs}

    @property
    def connections(self):
        return [
            {"source_id": source_id, "output_id": output_id, "enabled": enabled}
            for output_id, output in self.outputs.items()
            for source_id, enabled in output["sources"].items()
        ]

    def has_filters(self, item_id):
        return bool(self.items[item_id].get("filters"))

    def has_active_filters(self, item_id):
        return any(entry["enabled"] for entry in self.items[item_id].get("filters", []))

    def priority(self, output_id):
        return {**DEFAULT_PRIORITY, **self.outputs[output_id].get("priority", {})}

    def has_priority(self, output_id):
        return output_id in self.outputs and bool(self.priority(output_id)["source_ids"])

    def set_priority(self, output_id, **changes):
        self.outputs[output_id]["priority"] = {**self.priority(output_id), **changes}
        self.save_later()

    def set_setting(self, setting_name, value):
        self.data[setting_name] = value
        self.save_later()

    def add_item(self, section, node_name, display_name, icon, port_name=None, is_virtual=False, is_app=False):
        item_id = str(uuid.uuid4())
        item = {
            "node_name": node_name,
            "port_name": port_name,
            "display_name": display_name,
            "device_name": None if is_virtual else display_name,
            "icon": icon,
            **UNSAVED_ITEM_STATE,
        }
        if section == "outputs":
            item.update(is_virtual=is_virtual, sources={}, sources_open=True)
            if is_virtual:
                item["saved_volume"] = 1
        else:
            item["is_app"] = is_app
        self.data[section][item_id] = item
        self.save_later()

    def move_item(self, item_id, position):
        section = "sources" if item_id in self.sources else "outputs"
        ordered_item_ids = list(self.data[section])
        ordered_item_ids.remove(item_id)
        ordered_item_ids.insert(position, item_id)
        self.data[section] = {ordered_id: self.data[section][ordered_id] for ordered_id in ordered_item_ids}
        self.save_later()

    def remove_item(self, item_id):
        del (self.sources if item_id in self.sources else self.outputs)[item_id]
        for output in self.outputs.values():
            output["sources"].pop(item_id, None)
        self.save_later()

    def rename_item(self, item_id, display_name):
        self.items[item_id]["display_name"] = display_name
        self.save_later()

    def set_volume_state(self, item_id, volume, muted, was_chosen=False):
        item = self.items[item_id]
        item.update(volume=volume, muted=muted)
        if item.get("is_virtual") and (volume or was_chosen) and item.get("saved_volume") != volume:
            item["saved_volume"] = volume
            self.save_later()

    def set_filters(self, item_id, chain):
        item = self.items[item_id]
        if chain and not item.get("filters"):
            item["filters_open"] = True
        item["filters"] = chain
        self.save_later()

    def set_connection(self, source_id, output_id, enabled):
        output = self.outputs[output_id]
        if not output["sources"]:
            output["sources_open"] = True
        output["sources"][source_id] = enabled
        self.save_later()

    def move_connection(self, source_id, output_id, position):
        output_sources = self.outputs[output_id]["sources"]
        ordered_source_ids = list(output_sources)
        ordered_source_ids.remove(source_id)
        ordered_source_ids.insert(position, source_id)
        self.outputs[output_id]["sources"] = {
            ordered_id: output_sources[ordered_id] for ordered_id in ordered_source_ids
        }
        self.save_later()

    def remove_connection(self, source_id, output_id):
        self.outputs[output_id]["sources"].pop(source_id, None)
        self.save_later()

    def device_kind(self, item_id):
        if item_id in self.outputs:
            return "output"
        return "app" if self.sources[item_id].get("is_app") else "microphone"

    def free_script_name(self, name):
        shortened_name = name.replace("/", "-").encode(errors="ignore")[:SCRIPT_FILE_NAME_LIMIT_BYTES]
        base_name = shortened_name.decode(errors="ignore").strip() or "Script"
        free_name, number = base_name, 2
        while script_file_path(free_name).exists():
            free_name = f"{base_name} {number}"
            number += 1
        return free_name

    def write_script(self, script):
        write_file(script_file_path(script["name"]), script_file_content(script["code"], script["release_waits"]))

    def add_script(self, name="New script", code=NEW_SCRIPT_CODE, release_waits=False):
        script = {
            "id": str(uuid.uuid4()),
            **SCRIPT_DEFAULTS,
            "name": self.free_script_name(name),
            "code": code,
            "release_waits": release_waits,
        }
        self.write_script(script)
        self.scripts.append(script)
        self.save_later()

    def rename_script(self, script, name):
        free_name = self.free_script_name(name)
        script_file_path(script["name"]).rename(script_file_path(free_name))
        script["name"] = free_name
        self.save_later()

    def add_sound(self, sound_path):
        for sound_id, saved_path in self.data["sounds"].items():
            if saved_path == sound_path:
                return sound_id
        sound_id = str(uuid.uuid4())
        self.data["sounds"][sound_id] = sound_path
        self.save_later()
        return sound_id

    def remove_script(self, script):
        script_file_path(script["name"]).unlink(missing_ok=True)
        self.scripts.remove(script)
        self.save_later()

    def update_script(self, script_id, **changes):
        new_hotkey_code = changes.get("hotkey_code")
        for script in self.scripts:
            if script["id"] == script_id:
                script.update(changes)
                if "code" in changes or "release_waits" in changes:
                    self.write_script(script)
            elif new_hotkey_code and script["hotkey_code"] == new_hotkey_code:
                script.update(hotkey="", hotkey_code=None)  # the newest assignment wins
        self.save_later()

    def back_up(self):
        """Copies the settings and scripts on the disk, called once PipeMixer has opened with them."""
        if not STORE_PATH.exists():
            return
        new_backup_directory = BACKUP_DIRECTORY.with_name("backup.new")
        shutil.rmtree(new_backup_directory, ignore_errors=True)
        write_file(new_backup_directory / STORE_PATH.name, STORE_PATH.read_bytes())
        for script in self.scripts:
            script_path = script_file_path(script["name"])
            write_file(new_backup_directory / SCRIPTS_DIRECTORY.name / script_path.name, script_path.read_bytes())
        shutil.rmtree(BACKUP_DIRECTORY, ignore_errors=True)
        new_backup_directory.rename(BACKUP_DIRECTORY)

    def save_later(self):
        self.save_timer.start()

    def save(self):
        self.save_timer.stop()
        script_assignments = [
            {
                "file_name": script_file_path(script["name"]).name,
                **{key: script[key] for key in ("id", *SCRIPT_DEFAULTS)},
                "chosen_ids": read_ids(script["code"]),
            }
            for script in self.scripts
        ]
        saved_items = {
            section: {
                item_id: {key: value for key, value in item.items() if key not in UNSAVED_ITEM_STATE}
                for item_id, item in self.data[section].items()
            }
            for section in ("sources", "outputs")
        }
        write_file(STORE_PATH, json.dumps({**self.data, **saved_items, "scripts": script_assignments}, indent=2))