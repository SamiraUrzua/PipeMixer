import json
import uuid
from pathlib import Path

from PySide6.QtCore import QTimer

STORE_PATH = Path.home() / ".config" / "PipeMixer" / "store.json"
SAVE_DELAY_MILLISECONDS = 1000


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
                "rnnoise", "deepfilter", "gain", "highpass", "noisegate", "swh_gate", "swh_sc4m",
                "swh_fastLookaheadLimiter", "swh_mbeq", "swh_singlePara", "swh_gverb", "swh_pitchScale",
            ],
        }
        if STORE_PATH.exists():
            self.data.update(json.loads(STORE_PATH.read_text()))

        # Scripts refer to filters by ID, so every filter needs one
        missing = [e for item in self.items.values() for e in item.get("filters", []) if "id" not in e]
        for entry in missing:
            entry["id"] = str(uuid.uuid4())

        self.save_timer = QTimer()
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(SAVE_DELAY_MILLISECONDS)
        self.save_timer.timeout.connect(self.save)
        if missing:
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

    @property
    def window_size(self):
        return self.data["window_size"]

    @window_size.setter
    def window_size(self, size):
        self.data["window_size"] = list(size)
        self.save_later()

    def set_setting(self, setting_name, value):
        self.data[setting_name] = value
        self.save_later()

    def add_item(self, section, node_name, display_name, icon, is_virtual, port_name=None):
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
        self.data[section][item_id] = item
        self.save_later()
        return item_id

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

    def set_node_name(self, item_id, node_name, device_name, port_name=None):
        self.items[item_id].update(node_name=node_name, device_name=device_name, port_name=port_name)
        self.save_later()

    def set_sources_open(self, item_id, sources_open):
        self.items[item_id]["sources_open"] = sources_open
        self.save_later()

    def set_volume_state(self, item_id, volume, muted):
        self.items[item_id].update(volume=volume, muted=muted)
        self.save_later()

    def set_connection(self, source_id, output_id, enabled):
        for connection in self.connections:
            if connection["source_id"] == source_id and connection["output_id"] == output_id:
                was_enabled = connection["enabled"]
                connection["enabled"] = enabled
                break
        else:
            was_enabled = False
            self.connections.append({"source_id": source_id, "output_id": output_id, "enabled": enabled})

        self.save_later()
        return was_enabled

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
        STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = STORE_PATH.with_suffix(".tmp")
        temporary_path.write_text(json.dumps(self.data, indent=2))
        temporary_path.replace(STORE_PATH)