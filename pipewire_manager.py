import configparser
import json
import re
import subprocess
import time
import uuid
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QSocketNotifier, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtGui import QIcon

import filters
from libpipewire_wrapper import SOURCE_MEDIA_CLASSES, LibPipewireWrapper, LibPulseWrapper
from peak_meter import FilterRecorder, PeakMeter
from store import Store

VIRTUAL_MIC_CONFIGURATION_DIRECTORY = Path.home() / ".config" / "pipewire" / "pipewire.conf.d"
VIRTUAL_MIC_PREFIX = "pipemixertest"
RECONCILE_DELAY_MILLISECONDS = 100
REFRESH_DELAY_MILLISECONDS = 20
RESTORE_WINDOW_SECONDS = 2
INACTIVE_PORT_INITIAL_VOLUME = 0.4
FALLBACK_ICONS_BY_MEDIA_CLASS = {
    "Audio/Source": "audio-input-microphone",
    "Audio/Source/Virtual": "audio-input-microphone",
    "Stream/Output/Audio": "application-x-executable",
    "Audio/Sink": "audio-headphones",
}


class PipewireManager(QObject):
    changed = Signal()
    sinks_changed = Signal()

    def __init__(self):
        super().__init__()
        self.store = Store()
        self.nodes = {}
        self.ports = {}
        self.links = {}
        self.volumes = {}
        self.running_node_ids = set()
        self.restore_deadlines = {}
        self.default_node_names = {}
        self.sink_ports = {}
        self.sinks_changed.connect(self.update_sink_ports, Qt.ConnectionType.QueuedConnection)

        self.reconcile_timer = QTimer(self)
        self.reconcile_timer.setSingleShot(True)
        self.reconcile_timer.setInterval(RECONCILE_DELAY_MILLISECONDS)
        self.reconcile_timer.timeout.connect(self.reconcile)

        self.refresh_timer = QTimer(self)
        self.refresh_timer.setSingleShot(True)
        self.refresh_timer.setInterval(REFRESH_DELAY_MILLISECONDS)
        self.refresh_timer.timeout.connect(self.changed.emit)

        self.connect_to_pipewire()

    def connect_to_pipewire(self):
        self.initial_sync_done = False
        self.wrapper = LibPipewireWrapper(
            on_node_added=self.handle_node_added,
            on_node_removed=self.handle_node_removed,
            on_node_state=self.handle_node_state,
            on_node_props=self.handle_node_props,
            on_port_added=self.handle_port_added,
            on_link_added=self.handle_link_added,
            on_object_removed=self.handle_object_removed,
        )
        self.socket_notifier = QSocketNotifier(self.wrapper.get_fd(), QSocketNotifier.Type.Read, self)
        self.socket_notifier.activated.connect(lambda *_: self.wrapper.iterate())

        self.metadata_process = QProcess(self)
        self.metadata_process.setProgram("stdbuf")
        self.metadata_process.setArguments(["-oL", "pw-metadata", "-m"])
        retry_timer = QTimer(self.metadata_process)
        retry_timer.setSingleShot(True)
        retry_timer.setInterval(1000)
        retry_timer.timeout.connect(self.metadata_process.start)
        self.metadata_process.finished.connect(lambda *_: retry_timer.start())
        self.metadata_process.readyReadStandardOutput.connect(self.read_default_nodes)
        self.metadata_process.start()

        # Without libpulse or pipewire-pulse the app still works, just without meters
        try:
            self.peaks = LibPulseWrapper(self.sinks_changed.emit)
        except (OSError, RuntimeError) as error:
            print(f"Peak meters and port switching unavailable: {error}")
            self.peaks = None
        self.update_sink_ports()

    def is_port_active(self, item_id):
        item = self.store.items[item_id]
        port_name = item.get("port_name")
        return port_name is None or self.sink_ports.get(item["node_name"], {}).get("active_port") == port_name

    def is_port_available(self, item_id):
        item = self.store.items[item_id]
        return item.get("port_name") not in self.sink_ports.get(item["node_name"], {}).get("unavailable_ports", set())

    def update_sink_ports(self):
        sinks = self.peaks.sinks() if self.peaks is not None else None
        if sinks is None or sinks == self.sink_ports:
            return

        previous_sinks = self.sink_ports
        self.sink_ports = sinks

        for item_id, item in self.store.outputs.items():
            sink = sinks.get(item["node_name"])
            if item.get("port_name") is None and sink and len(sink["ports"]) > 1 and sink["active_port"]:
                port_label = f"({sink['ports'][sink['active_port']]}) {item['device_name']}"
                if item["display_name"] == item["device_name"]:
                    self.store.rename_item(item_id, port_label)
                self.store.set_node_name(item_id, item["node_name"], port_label, sink["active_port"])

        switched_sink_names = {
            sink_name
            for sink_name, sink in sinks.items()
            if (sink_name in previous_sinks or self.initial_sync_done)
            and previous_sinks.get(sink_name, {}).get("active_port") != sink["active_port"]
        }
        active_pairs = set()
        stale_pairs = set()
        for connection in self.store.connections:
            if not connection["enabled"]:
                continue
            pairs = self.port_pairs(connection["source_id"], connection["output_id"])
            if self.is_port_active(connection["output_id"]):
                active_pairs.update(pairs)
            elif self.store.items[connection["output_id"]]["node_name"] in switched_sink_names:
                stale_pairs.update(pairs)
        for link_id, pair in self.links.items():
            if pair in stale_pairs - active_pairs:
                self.wrapper.destroy_object(link_id)

        for item_id, item in self.store.outputs.items():
            if item["node_name"] not in switched_sink_names or not item.get("port_name") or not self.is_port_active(item_id):
                continue
            for node_id in self.nodes_for_item(item_id):
                self.restore_deadlines[node_id] = time.monotonic() + RESTORE_WINDOW_SECONDS
                if item["volume"] is not None:
                    subprocess.run(["wpctl", "set-volume", str(node_id), str(item["volume"])], check=True)
                if item["muted"] is not None:
                    subprocess.run(["wpctl", "set-mute", str(node_id), "1" if item["muted"] else "0"], check=True)

        self.reconcile_timer.start()
        self.refresh_ui()

    def read_default_nodes(self):
        while self.metadata_process.canReadLine():
            line = bytes(self.metadata_process.readLine()).decode()
            match = re.search(r"key:'(default\.audio\.(?:sink|source))' value:'(.*)' type:", line)
            if match:
                self.default_node_names[match[1]] = json.loads(match[2])["name"]
                self.refresh_ui()

    def set_default(self, item_id):
        node_ids = self.nodes_for_item(item_id)
        if node_ids and self.is_port_available(item_id):
            port_name = self.store.items[item_id].get("port_name")
            if port_name and self.peaks is not None:
                self.peaks.set_sink_port(self.store.items[item_id]["node_name"], port_name)
                self.update_sink_ports()
            properties = self.nodes[node_ids[0]]
            kind = "sink" if properties["media.class"] == "Audio/Sink" else "source"
            node_name = json.dumps({"name": properties["node.name"]})
            subprocess.run(["pw-metadata", "0", f"default.configured.audio.{kind}", node_name, "Spa:String:JSON"], check=True, stdout=subprocess.DEVNULL)
        self.refresh_ui()

    def close_metadata_process(self):
        self.metadata_process.blockSignals(True)
        self.metadata_process.kill()
        self.metadata_process.waitForFinished()
        self.metadata_process.deleteLater()

    def close_peaks(self):
        if self.peaks is not None:
            self.peaks.close()

    def restart_pipewire(self):
        self.socket_notifier.setEnabled(False)
        self.socket_notifier.deleteLater()
        self.reconcile_timer.stop()
        self.close_metadata_process()
        self.close_peaks()
        self.wrapper.close()
        try:
            subprocess.run(
                ["systemctl", "--user", "restart", "pipewire", "pipewire-pulse", "wireplumber"],
                check=True,
                capture_output=True,
                text=True,
                timeout=20,
            )
        finally:
            for cache in (self.nodes, self.ports, self.links, self.volumes, self.restore_deadlines, self.running_node_ids, self.default_node_names, self.sink_ports):
                cache.clear()
            self.connect_to_pipewire()
            self.refresh_ui()

    def refresh_ui(self):
        self.refresh_timer.start()

    def nodes_for_item(self, item_id):
        node_name = self.store.items[item_id]["node_name"]
        return [node_id for node_id, properties in self.nodes.items() if properties.get("node.name") == node_name]

    def source_nodes(self, item_id):
        """The nodes to listen to: the filtered one when filters are on."""
        if any(entry["enabled"] for entry in self.store.items[item_id].get("filters", [])):
            name = filters.filtered_name(item_id)
            return [node_id for node_id, properties in self.nodes.items() if properties.get("node.name") == name]
        return self.nodes_for_item(item_id)

    def apply_filters(self, item_id):
        item = self.store.items[item_id]
        filters.apply(item_id, item["node_name"], item["display_name"], item.get("filters", []), item.get("apply_to_all", False))

    def set_filters(self, item_id, chain, apply_to_all=None):
        connections = [c for c in self.store.connections if c["source_id"] == item_id]
        for connection in connections:
            self.remove_links(item_id, connection["output_id"])
        item = self.store.items[item_id]
        previous = item.get("filters", [])
        previous_scope = item.get("apply_to_all", False)
        item["filters"] = chain
        item["apply_to_all"] = previous_scope if apply_to_all is None else apply_to_all
        try:
            self.apply_filters(item_id)
        except Exception:
            item["filters"], item["apply_to_all"] = previous, previous_scope
            raise
        finally:
            self.store.save_later()
            self.reconcile_timer.start()
            # The new filter's ports can take a while to appear, so look again
            for delay in (500, 1500, 3000):
                QTimer.singleShot(delay, self.reconcile_timer.start)
            self.refresh_ui()

    def set_filter_value(self, item_id, row, control, value):
        item = self.store.items[item_id]
        entry = item["filters"][row]
        entry["values"][control] = value
        self.store.save_later()
        if not entry["enabled"]:
            return
        chain = [e for e in item["filters"] if e["enabled"]]
        index = next(i for i, e in enumerate(chain) if e is entry)
        smart = item.get("apply_to_all", False) and filters.supported()
        filters.write_config(item_id, item["node_name"], item["display_name"], chain, smart)
        for node_id, properties in self.nodes.items():
            if properties.get("node.name") == f"pipemixer_capture_{item_id}":
                params = json.dumps({"params": [f"f{index}:{control}", filters.control_value(control, value)]})
                subprocess.Popen(["pw-cli", "set-param", str(node_id), "Props", params], stdout=subprocess.DEVNULL)

    def item_volume(self, item_id):
        for node_id in self.nodes_for_item(item_id):
            if node_id in self.volumes:
                return self.volumes[node_id]["volume"], self.volumes[node_id]["muted"]
        return None, None

    def available_nodes(self, media_classes):
        used_devices = {(item["node_name"], item.get("port_name")) for item in self.store.items.values()}
        listed_node_names = set()
        available = []
        for node_id, properties in self.nodes.items():
            if properties.get("node.name", "").startswith("pipemixer_") and not properties["node.name"].startswith(VIRTUAL_MIC_PREFIX + "_") or properties["media.class"] not in media_classes:
                continue

            if properties["node.name"] not in listed_node_names:
                listed_node_names.add(properties["node.name"])
                sink = self.sink_ports.get(properties["node.name"], {})
                ports = sink.get("ports", {})
                for port_name in ports if len(ports) > 1 else [None]:
                    if (properties["node.name"], port_name) not in used_devices and port_name not in sink.get("unavailable_ports", set()):
                        available.append((node_id, port_name, properties))
        return available

    def node_label(self, properties, port_name=None):
        label_key = "application.name" if properties["media.class"].startswith("Stream/") else "node.description"
        label = properties.get(label_key) or properties["node.name"]
        if port_name is None:
            return label
        return f"({self.sink_ports[properties['node.name']]['ports'][port_name]}) {label}"

    def add_item(self, node_id, section, port_name=None):
        properties = self.nodes[node_id]
        media_class = properties["media.class"]
        binary = properties.get("application.process.binary", "")
        application_name = properties.get("application.name", "")
        application_identifiers = {binary.lower(), application_name.lower()} - {""}

        desktop_entry_icon = None
        desktop_file_paths = [
            desktop_file_path
            for applications_directory in QStandardPaths.standardLocations(
                QStandardPaths.StandardLocation.ApplicationsLocation
            )
            for desktop_file_path in sorted(Path(applications_directory).glob("*.desktop"))
        ]
        for desktop_file_path in desktop_file_paths:
            desktop_file_parser = configparser.RawConfigParser(strict=False)
            desktop_file_parser.optionxform = str
            try:
                desktop_file_parser.read(desktop_file_path, encoding="utf-8")
            except (configparser.Error, UnicodeDecodeError):
                continue

            if not desktop_file_parser.has_section("Desktop Entry"):
                continue

            desktop_entry = desktop_file_parser["Desktop Entry"]
            executable_name = Path((desktop_entry.get("Exec", "").split() or [""])[0]).name
            desktop_entry_identifiers = {
                desktop_file_path.stem.lower(),
                desktop_entry.get("Name", "").lower(),
                desktop_entry.get("StartupWMClass", "").lower(),
                executable_name.lower(),
            } - {""}
            if application_identifiers & desktop_entry_identifiers:
                desktop_entry_icon = desktop_entry.get("Icon")
                break

        icon = FALLBACK_ICONS_BY_MEDIA_CLASS[media_class]
        for candidate in (properties.get("application.icon-name"), desktop_entry_icon, binary):
            if candidate and QIcon.hasThemeIcon(candidate):
                icon = candidate
                break

        if port_name is not None:
            icon = "audio-headphones" if "headphone" in port_name else "audio-speakers"

        self.save_new_item(section, properties["node.name"], self.node_label(properties, port_name), icon, False, port_name)

    def add_virtual_mic(self, display_name):
        node_name = f"{VIRTUAL_MIC_PREFIX}_{uuid.uuid4().hex[:8]}"

        self.write_virtual_mic(node_name, display_name)

        return self.save_new_item(
            "outputs",
            node_name,
            display_name,
            FALLBACK_ICONS_BY_MEDIA_CLASS["Audio/Source/Virtual"],
            True,
        )

    def write_virtual_mic(self, node_name, display_name):
        VIRTUAL_MIC_CONFIGURATION_DIRECTORY.mkdir(parents=True, exist_ok=True)
        configuration_path = VIRTUAL_MIC_CONFIGURATION_DIRECTORY / f"{VIRTUAL_MIC_PREFIX}-{node_name}.conf"
        configuration_path.write_text(
            "context.objects = [\n"
            "  {\n"
            "    factory = adapter\n"
            "    args = {\n"
            "      factory.name     = support.null-audio-sink\n"
            f"      node.name        = {node_name}\n"
            f"      node.description = {json.dumps(display_name)}\n"
            "      media.class      = Audio/Source/Virtual\n"
            "      object.linger    = true\n"
            "    }\n"
            "  }\n"
            "]\n"
        )
        self.wrapper.create_virtual_mic_node(node_name, display_name)

    def save_new_item(self, section, node_name, display_name, icon, is_virtual, port_name=None):
        item_id = self.store.add_item(section, node_name, display_name, icon, is_virtual, port_name)
        volume, muted = self.item_volume(item_id) if self.is_port_active(item_id) else (INACTIVE_PORT_INITIAL_VOLUME, False)
        self.store.set_volume_state(item_id, volume, muted)
        self.refresh_ui()
        return item_id

    def remove_item(self, item_id):
        item = self.store.items[item_id]
        if item.get("is_virtual"):
            configuration_path = (
                VIRTUAL_MIC_CONFIGURATION_DIRECTORY / f"{VIRTUAL_MIC_PREFIX}-{item['node_name']}.conf"
            )
            configuration_path.unlink(missing_ok=True)
            for node_id in self.nodes_for_item(item_id):
                self.wrapper.destroy_object(node_id)

        if item.get("filters"):
            filters.apply(item_id, item["node_name"], item["display_name"], [], False)
        self.store.remove_item(item_id)
        self.refresh_ui()

    def rename_item(self, item_id, display_name):
        item = self.store.items[item_id]
        display_name = display_name or item.get("device_name")
        if display_name is None:
            return

        if item.get("is_virtual") and item["display_name"] != display_name:
            for node_id in self.nodes_for_item(item_id):
                self.wrapper.destroy_object(node_id)
            self.write_virtual_mic(item["node_name"], display_name)

        self.store.rename_item(item_id, display_name)
        self.refresh_ui()

    def reassociate_item(self, item_id, node_id, port_name=None):
        for connection in self.store.connections:
            if connection["enabled"] and item_id in (connection["source_id"], connection["output_id"]):
                self.remove_links(connection["source_id"], connection["output_id"])

        self.store.set_node_name(
            item_id, self.nodes[node_id]["node.name"], self.node_label(self.nodes[node_id], port_name), port_name
        )
        if self.store.items[item_id].get("filters"):
            self.apply_filters(item_id)
        self.reconcile_timer.start()
        self.refresh_ui()

    def set_sources_open(self, item_id, sources_open):
        self.store.set_sources_open(item_id, sources_open)
        self.refresh_ui()

    def set_connection(self, source_id, output_id, enabled):
        is_first_source = not any(connection["output_id"] == output_id for connection in self.store.connections)
        was_enabled = self.store.set_connection(source_id, output_id, enabled)
        if is_first_source:
            self.store.set_sources_open(output_id, True)
        if was_enabled and not enabled:
            self.remove_links(source_id, output_id)

        self.reconcile_timer.start()
        self.refresh_ui()

    def remove_connection(self, source_id, output_id):
        self.store.remove_connection(source_id, output_id)
        self.refresh_ui()

    def set_volume(self, item_id, volume):
        node_ids = self.nodes_for_item(item_id) if self.is_port_active(item_id) else []
        if not node_ids:
            self.store.set_volume_state(item_id, volume, self.store.items[item_id]["muted"])
        for node_id in node_ids:
            self.restore_deadlines.pop(node_id, None)
            subprocess.run(["wpctl", "set-volume", str(node_id), str(volume)], check=True)
        self.refresh_ui()

    def set_mute(self, item_id, muted):
        node_ids = self.nodes_for_item(item_id) if self.is_port_active(item_id) else []
        if not node_ids:
            self.store.set_volume_state(item_id, self.store.items[item_id]["volume"], muted)
        for node_id in node_ids:
            self.restore_deadlines.pop(node_id, None)
            subprocess.run(["wpctl", "set-mute", str(node_id), "1" if muted else "0"], check=True)
        self.refresh_ui()

    def port_pairs(self, source_id, output_id):
        return self.node_port_pairs(self.source_nodes(source_id), self.nodes_for_item(output_id))

    def node_port_pairs(self, source_node_ids, output_node_ids):
        pairs = []
        for source_node_id in source_node_ids:
            for output_node_id in output_node_ids:
                source_ports = []
                output_ports = []
                for port_id, properties in self.ports.items():
                    if properties.get("port.monitor") == "true":
                        continue

                    node_id = int(properties["node.id"])
                    port = (int(properties.get("port.id", 0)), port_id, properties.get("audio.channel"))
                    if node_id == source_node_id and properties["port.direction"] == "out":
                        source_ports.append(port)
                    elif node_id == output_node_id and properties["port.direction"] == "in":
                        output_ports.append(port)

                source_ports.sort()
                output_ports.sort()
                node_pairs = [
                    (source_port_id, output_port_id)
                    for _, source_port_id, source_channel in source_ports
                    for _, output_port_id, output_channel in output_ports
                    if source_channel == output_channel or "MONO" in (source_channel, output_channel)
                ]
                if not node_pairs:
                    node_pairs = [(source[1], output[1]) for source, output in zip(source_ports, output_ports)]
                pairs.extend(node_pairs)
        return pairs

    def reconcile(self):
        # The first reconcile runs once the startup burst of existing nodes is over
        self.initial_sync_done = True
        linked_pairs = set(self.links.values())
        wanted = []
        for connection in self.store.connections:
            if connection["enabled"] and self.is_port_active(connection["output_id"]):
                wanted += self.port_pairs(connection["source_id"], connection["output_id"])

        # Without "apply to all apps", PipeMixer also feeds each mic into its filter
        for item_id, item in self.store.sources.items():
            if item.get("apply_to_all") and filters.supported():
                continue
            if any(entry["enabled"] for entry in item.get("filters", [])):
                capture = f"pipemixer_capture_{item_id}"
                captures = [i for i, p in self.nodes.items() if p.get("node.name") == capture]
                wanted += self.node_port_pairs(self.nodes_for_item(item_id), captures)

        # Feed each filtered meter's recorder from its filter's output
        for meter in PeakMeter.active_meters:
            recorder = meter.stream
            if isinstance(recorder, FilterRecorder) and recorder.item_id in self.store.items:
                nodes = [i for i, p in self.nodes.items() if p.get("node.name") == recorder.node_name]
                wanted += self.node_port_pairs(self.source_nodes(recorder.item_id), nodes)

        for pair in wanted:
            if pair not in linked_pairs:
                self.wrapper.create_link(*pair)
                linked_pairs.add(pair)

    def remove_links(self, source_id, output_id):
        if not self.is_port_active(output_id):
            return
        pairs = set(self.port_pairs(source_id, output_id))
        for link_id, pair in self.links.items():
            if pair in pairs:
                self.wrapper.destroy_object(link_id)

    def handle_node_added(self, node_id, properties):
        self.nodes[node_id] = properties
        if self.initial_sync_done and any(
            item["node_name"] == properties.get("node.name") for item in self.store.items.values()
        ):
            # The app may set its own volume right after connecting, so keep enforcing for a moment
            self.restore_deadlines[node_id] = time.monotonic() + RESTORE_WINDOW_SECONDS
        self.reconcile_timer.start()
        self.refresh_ui()

    def handle_node_removed(self, node_id):
        self.nodes.pop(node_id, None)
        self.volumes.pop(node_id, None)
        self.running_node_ids.discard(node_id)
        self.restore_deadlines.pop(node_id, None)
        self.refresh_ui()

    def handle_node_state(self, node_id, running):
        if running == (node_id in self.running_node_ids):
            return

        if running:
            self.running_node_ids.add(node_id)
        else:
            self.running_node_ids.discard(node_id)
        self.refresh_ui()

    def handle_node_props(self, node_id, volume, muted, channel_volumes):
        if channel_volumes:
            volume = max(channel_volumes)
        if node_id not in self.nodes or (volume is None and muted is None):
            return

        node_volume = self.volumes.setdefault(node_id, {"volume": None, "muted": None})
        if volume is not None:
            node_volume["volume"] = volume
        if muted is not None:
            node_volume["muted"] = muted

        if any(item.get("port_name") and item["node_name"] == self.nodes[node_id].get("node.name") for item in self.store.outputs.values()):
            self.update_sink_ports()

        restoring = time.monotonic() < self.restore_deadlines.get(node_id, 0)

        for item_id, item in self.store.items.items():
            if item["node_name"] != self.nodes[node_id].get("node.name") or not self.is_port_active(item_id):
                continue

            saved_volume, saved_muted = item["volume"], item["muted"]
            if restoring and saved_volume is not None:
                if node_volume["volume"] != saved_volume:
                    subprocess.run(["wpctl", "set-volume", str(node_id), str(saved_volume)], check=True)
                if saved_muted is not None and node_volume["muted"] != saved_muted:
                    subprocess.run(["wpctl", "set-mute", str(node_id), "1" if saved_muted else "0"], check=True)
            else:
                self.store.set_volume_state(item_id, node_volume["volume"], node_volume["muted"])

        self.refresh_ui()

    def handle_port_added(self, port_id, properties):
        self.ports[port_id] = properties
        self.reconcile_timer.start()

    def handle_link_added(self, link_id, properties):
        self.links[link_id] = (int(properties["link.output.port"]), int(properties["link.input.port"]))
        self.reconcile_timer.start()
        self.refresh_ui()

    def handle_object_removed(self, object_id):
        self.ports.pop(object_id, None)
        if self.links.pop(object_id, None) is not None:
            self.reconcile_timer.start()
            self.refresh_ui()

    def close(self):
        self.socket_notifier.setEnabled(False)
        self.reconcile_timer.stop()
        self.refresh_timer.stop()
        self.store.save()
        for meter in list(PeakMeter.active_meters):
            meter.stop()
        self.close_metadata_process()
        self.close_peaks()
        self.wrapper.close()