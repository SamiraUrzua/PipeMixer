import json
import uuid
from pathlib import Path

from PySide6.QtCore import QTimer

CONFIG_DIRECTORY = Path.home() / ".config" / "pipemixer"
STORE_PATH = CONFIG_DIRECTORY / "store.json"
SAVE_DELAY_MILLISECONDS = 1000
DEFAULT_PRIORITY = {"source_ids": [], "trigger_level": -40, "lowered_volume": 0.5, "restore_seconds": 1}
NEW_SCRIPT_CODE = "function pressed()\nend\n\nfunction released()\nend\n"


def write_file(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    temporary_path.write_bytes(content if isinstance(content, bytes) else content.encode())
    temporary_path.replace(path)


class Store:
    def __init__(self):
        self.data = {
            "sources": {},
            "outputs": {},
            "connections": [],
            "scripts": [],
            "simple_scripts": True,
            "sounds": {},
            "window_size": None,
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

        self.save_timer = QTimer()
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(SAVE_DELAY_MILLISECONDS)
        self.save_timer.timeout.connect(self.save)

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
        return self.data["connections"]

    @property
    def scripts(self):
        return self.data["scripts"]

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
            "volume": None,
            "muted": None,
        }
        if section == "outputs":
            item.update(is_virtual=is_virtual, sources_open=True)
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
        self.data["connections"] = [
            connection for connection in self.connections if item_id not in (connection["source_id"], connection["output_id"])
        ]
        self.save_later()

    def rename_item(self, item_id, display_name):
        self.items[item_id]["display_name"] = display_name
        self.save_later()

    def set_volume_state(self, item_id, volume, muted):
        item = self.items[item_id]
        if (item["volume"], item["muted"]) != (volume, muted):
            item.update(volume=volume, muted=muted)
            self.save_later()

    def set_filters(self, item_id, chain):
        item = self.items[item_id]
        if chain and not item.get("filters"):
            item["filters_open"] = True
        item["filters"] = chain
        self.save_later()

    def set_connection(self, source_id, output_id, enabled):
        for connection in self.connections:
            if connection["source_id"] == source_id and connection["output_id"] == output_id:
                connection["enabled"] = enabled
                break
        else:
            if not any(connection["output_id"] == output_id for connection in self.connections):
                self.outputs[output_id]["sources_open"] = True
            self.connections.append({"source_id": source_id, "output_id": output_id, "enabled": enabled})

        self.save_later()

    def move_connection(self, source_id, output_id, position):
        output_connections = [connection for connection in self.connections if connection["output_id"] == output_id]
        other_connections = [connection for connection in self.connections if connection["output_id"] != output_id]
        moved_connection = next(connection for connection in output_connections if connection["source_id"] == source_id)
        output_connections.remove(moved_connection)
        output_connections.insert(position, moved_connection)
        self.data["connections"] = other_connections + output_connections
        self.save_later()

    def remove_connection(self, source_id, output_id):
        self.data["connections"] = [
            connection
            for connection in self.connections
            if not (connection["source_id"] == source_id and connection["output_id"] == output_id)
        ]
        self.save_later()

    def device_kind(self, item_id):
        if item_id in self.outputs:
            return "output"
        return "app" if self.sources[item_id].get("is_app") else "microphone"

    def add_script(self, name="New script", code=NEW_SCRIPT_CODE, release_waits=False):
        self.scripts.append({
            "id": str(uuid.uuid4()),
            "name": name,
            "hotkey": "",
            "hotkey_code": None,
            "blocks_input": True,
            "release_waits": release_waits,
            "code": code,
        })
        self.save_later()

    def add_sound(self, sound_path):
        for sound_id, saved_path in self.data["sounds"].items():
            if saved_path == sound_path:
                return sound_id
        sound_id = str(uuid.uuid4())
        self.data["sounds"][sound_id] = sound_path
        self.save_later()
        return sound_id

    def remove_script(self, script_id):
        self.data["scripts"] = [script for script in self.scripts if script["id"] != script_id]
        self.save_later()

    def update_script(self, script_id, **changes):
        new_hotkey_code = changes.get("hotkey_code")
        for script in self.scripts:
            if script["id"] == script_id:
                script.update(changes)
            elif new_hotkey_code and script["hotkey_code"] == new_hotkey_code:
                script.update(hotkey="", hotkey_code=None)  # the newest assignment wins
        self.save_later()

    def save_later(self):
        self.save_timer.start()

    def save(self):
        self.save_timer.stop()
        write_file(STORE_PATH, json.dumps(self.data, indent=2))