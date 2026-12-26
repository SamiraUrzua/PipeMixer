import json
import uuid
from pathlib import Path

from PySide6.QtCore import QTimer

CONFIG_DIRECTORY = Path.home() / ".config" / "pipemixer"
STORE_PATH = CONFIG_DIRECTORY / "store.json"
SAVE_DELAY_MILLISECONDS = 1000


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
            "window_size": None,
            "filters_window_size": None,
            "filters_meter_height": None,
            "show_peaks": True,
            "allow_volume_boost": True,
            "close_to_tray": True,
            "offline_display": "normal",
            "enabled_filters": [
                "rnnoise", "deepfilter", "gain", "highpass", "lowpass", "bandpass", "lowshelf", "highshelf", "peaking",
                "notch", "delay", "dcblock", "zeroramp", "clamp", "noisegate", "swh_gate", "swh_sc4m",
                "swh_fastLookaheadLimiter", "swh_mbeq", "swh_singlePara", "swh_gverb", "swh_pitchScale",
            ],
        }
        if STORE_PATH.exists():
            self.data.update(json.loads(STORE_PATH.read_text()))

        # Scripts refer to filters by ID, so every filter needs one
        entries_without_id = [
            entry for item in self.items.values() for entry in item.get("filters", []) if "id" not in entry
        ]
        for entry in entries_without_id:
            entry["id"] = str(uuid.uuid4())

        for item in self.sources.values():
            item.setdefault("is_app", item["icon"] != "audio-input-microphone" and not item.get("filters"))

        self.save_timer = QTimer()
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(SAVE_DELAY_MILLISECONDS)
        self.save_timer.timeout.connect(self.save)
        if entries_without_id:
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
        return self.data["connections"]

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

    def set_connection(self, source_id, output_id, enabled):
        for connection in self.connections:
            if connection["source_id"] == source_id and connection["output_id"] == output_id:
                connection["enabled"] = enabled
                break
        else:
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

    def save_later(self):
        self.save_timer.start()

    def save(self):
        self.save_timer.stop()
        write_file(STORE_PATH, json.dumps(self.data, indent=2))