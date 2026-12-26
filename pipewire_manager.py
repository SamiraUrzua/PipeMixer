import configparser
import copy
import json
import queue
import subprocess
import threading
import time
import uuid
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QSocketNotifier, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtGui import QIcon

import filters
from audio_bindings import SOURCE_MEDIA_CLASSES, PeakStreams, PipewireConnection, PulseControl
from audio_tap import AudioTap
from store import Store, write_file

VIRTUAL_MIC_CONFIGURATION_DIRECTORY = Path.home() / ".config" / "pipewire" / "pipewire.conf.d"
VIRTUAL_MIC_PREFIX = "pipemixer_mic"
LEGACY_VIRTUAL_MIC_FILE_PREFIX = "pipemixertest-"
RECONCILE_DELAY_MILLISECONDS = 100
REFRESH_DELAY_MILLISECONDS = 20
PULSE_UPDATE_DELAY_MILLISECONDS = 20
FILTER_SAVE_DELAY_MILLISECONDS = 500
RECONNECT_DELAY_MILLISECONDS = 1000
SOUND_LINK_DELAY_MILLISECONDS = 20
RAMP_INTERVAL_MILLISECONDS = 20
SWITCH_FADE_SECONDS = 0.1
PROCESS_TIMEOUT_MILLISECONDS = 1000
WORKER_CLOSE_TIMEOUT_SECONDS = 10
FALLBACK_ICONS_BY_MEDIA_CLASS = {
    "Audio/Source": "audio-input-microphone",
    "Audio/Source/Virtual": "audio-input-microphone",
    "Stream/Output/Audio": "application-x-executable",
    "Audio/Sink": "audio-headphones",
}


class PipewireManager(QObject):
    changed = Signal()
    problem = Signal(str)
    filters_failed = Signal(str, str)
    filter_values_changed = Signal()
    task_finished = Signal(object, object)
    pulse_changed = Signal()
    disconnected = Signal()

    def __init__(self):
        super().__init__()
        self.store = Store()
        self.pipewire = None
        self.pulse = None
        self.peaks = None
        self.socket_notifier = None
        self.nodes = {}
        self.ports = {}
        self.links = {}
        self.captures = []
        self.running_node_ids = set()
        self.default_node_names = {}
        self.sink_ports = {}
        self.unsaved_filter_item_ids = set()
        self.applying_filters = {}
        self.filter_ramps = {}
        self.sounds = {}
        self.reported_waiting = False

        self.reconcile_timer = self.create_timer(RECONCILE_DELAY_MILLISECONDS, self.reconcile)
        self.refresh_timer = self.create_timer(REFRESH_DELAY_MILLISECONDS, self.changed.emit)
        self.pulse_timer = self.create_timer(PULSE_UPDATE_DELAY_MILLISECONDS, self.update_from_pulse)
        self.filter_save_timer = self.create_timer(FILTER_SAVE_DELAY_MILLISECONDS, self.save_filter_configurations)
        self.reconnect_timer = self.create_timer(RECONNECT_DELAY_MILLISECONDS, self.connect_to_pipewire)
        self.sound_link_timer = self.create_timer(SOUND_LINK_DELAY_MILLISECONDS, self.reconcile)
        self.ramp_timer = self.create_timer(RAMP_INTERVAL_MILLISECONDS, self.advance_filter_ramps)

        self.pulse_changed.connect(self.pulse_timer.start, Qt.ConnectionType.QueuedConnection)
        self.disconnected.connect(self.handle_disconnected, Qt.ConnectionType.QueuedConnection)
        self.task_finished.connect(self.finish_task, Qt.ConnectionType.QueuedConnection)

        self.tasks = queue.Queue()
        self.worker = threading.Thread(target=self.run_tasks, daemon=True)
        self.worker.start()

    def create_timer(self, delay_milliseconds, handler):
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(delay_milliseconds)
        timer.timeout.connect(handler)
        return timer

    def run_in_background(self, task, on_finished):
        self.tasks.put((task, on_finished))

    def run_tasks(self):
        while (queued_task := self.tasks.get()) is not None:
            task, on_finished = queued_task
            error = None
            try:
                task()
            except Exception as task_error:
                error = task_error
            self.task_finished.emit(on_finished, error)

    def finish_task(self, on_finished, error):
        if self.worker.is_alive():
            on_finished(error)

    def connect_to_pipewire(self):
        try:
            self.pipewire = PipewireConnection(
                on_node_added=self.handle_node_added,
                on_node_removed=self.handle_node_removed,
                on_node_state=self.handle_node_state,
                on_port_added=self.handle_port_added,
                on_link_added=self.handle_link_added,
                on_object_removed=self.handle_object_removed,
            )
            self.pulse = PulseControl(self.pulse_changed.emit, self.disconnected.emit)
            self.peaks = PeakStreams()
        except (OSError, RuntimeError) as error:
            self.close_connections()
            if not self.reported_waiting:
                self.reported_waiting = True
                self.problem.emit(f"Waiting for PipeWire: {error}")
            self.reconnect_timer.start()
            return

        self.reported_waiting = False
        self.socket_notifier = QSocketNotifier(self.pipewire.get_fd(), QSocketNotifier.Type.Read, self)
        self.socket_notifier.activated.connect(lambda *_: self.pipewire.iterate())
        self.update_from_pulse()

        for item_id, item in self.store.sources.items():
            applied_to_all = item.pop("apply_to_all", False)
            if applied_to_all:
                self.store.save_later()
            if self.has_filters(item_id) and (applied_to_all or not filters.uses_switches(item_id)):
                self.update_filter_service(item_id, item["display_name"], item["filters"])

    def handle_disconnected(self):
        for cache in (self.nodes, self.ports, self.links, self.running_node_ids, self.default_node_names, self.sink_ports):
            cache.clear()
        self.changed.emit()
        AudioTap.close_all()
        self.close_connections()
        self.reconnect_timer.start()

    def close_connections(self):
        self.reconcile_timer.stop()
        self.sound_link_timer.stop()
        self.pulse_timer.stop()
        if self.socket_notifier is not None:
            self.socket_notifier.setEnabled(False)
            self.socket_notifier.deleteLater()
        for connection in (self.peaks, self.pulse, self.pipewire):
            if connection is not None:
                connection.close()
        self.socket_notifier = self.peaks = self.pulse = self.pipewire = None

    def restart_pipewire(self):
        subprocess.run(
            ["systemctl", "--user", "restart", "pipewire", "pipewire-pulse", "wireplumber"],
            check=True,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def refresh_ui(self):
        self.refresh_timer.start()

    def update_from_pulse(self):
        pulse_state = self.pulse.read_state() if self.pulse is not None else None
        if pulse_state is None:
            return

        previous_sinks = self.sink_ports
        self.default_node_names, self.sink_ports = pulse_state

        for item in self.store.outputs.values():
            sink = self.sink_ports.get(item["node_name"])
            if item.get("port_name") is None and sink and len(sink["ports"]) > 1 and sink["active_port"]:
                port_label = f"({sink['ports'][sink['active_port']]}) {item['device_name']}"
                if item["display_name"] == item["device_name"]:
                    item["display_name"] = port_label
                item.update(device_name=port_label, port_name=sink["active_port"])
                self.store.save_later()

        for item_id in self.store.items:
            for node_id in self.active_nodes(item_id):
                volume_state = self.pulse.volume_state(self.pulse_index(node_id))
                if volume_state is not None:
                    self.store.set_volume_state(item_id, *volume_state)
                    break

        if self.sink_ports != previous_sinks:
            self.reconcile(
                {
                    sink_name
                    for sink_name, sink in self.sink_ports.items()
                    if previous_sinks and previous_sinks.get(sink_name, {}).get("active_port") != sink["active_port"]
                }
            )
        self.refresh_ui()

    def is_port_active(self, item_id):
        item = self.store.items[item_id]
        port_name = item.get("port_name")
        return port_name is None or self.sink_ports.get(item["node_name"], {}).get("active_port") == port_name

    def is_port_available(self, item_id):
        item = self.store.items[item_id]
        return item.get("port_name") not in self.sink_ports.get(item["node_name"], {}).get("unavailable_ports", set())

    def nodes_named(self, node_name):
        return [node_id for node_id, properties in self.nodes.items() if properties.get("node.name") == node_name]

    def nodes_for_item(self, item_id):
        return self.nodes_named(self.store.items[item_id]["node_name"])

    def active_nodes(self, item_id):
        return self.nodes_for_item(item_id) if self.is_port_active(item_id) else []

    def has_filters(self, item_id):
        return bool(self.store.items[item_id].get("filters"))

    def has_active_filters(self, item_id):
        return any(entry["enabled"] for entry in self.store.items[item_id].get("filters", []))

    def source_nodes(self, item_id):
        """The nodes to listen to: the filtered one when there are filters, even if they are all off."""
        if self.has_filters(item_id):
            return self.nodes_named(filters.filtered_name(item_id))
        return self.nodes_for_item(item_id)

    def pulse_index(self, node_id):
        return int(self.nodes[node_id].get("object.serial", node_id))

    def meter_target(self, item_id):
        if not self.active_nodes(item_id):
            return None

        # A filtered mic shows its level after the filters
        streams = []
        for node_id in self.source_nodes(item_id):
            node_name, media_class = self.nodes[node_id]["node.name"], self.nodes[node_id]["media.class"]
            is_filtered_mic = self.has_filters(item_id) and not self.store.items[item_id].get("is_app")
            allows_suspend = media_class != "Audio/Source" and not is_filtered_mic
            if allows_suspend and node_id not in self.running_node_ids:
                continue

            if media_class.startswith("Stream/") or media_class == "Audio/Source/Virtual":
                streams.append((node_id, None, allows_suspend))
            elif media_class == "Audio/Sink":
                streams.append((node_id, f"{node_name}.monitor", allows_suspend))
            else:
                streams.append((node_id, node_name, allows_suspend))
        return tuple(streams) or None

    def open_meter(self, node_id, device_name, allows_suspend, needs_samples):
        if device_name is not None:
            return self.peaks.open_stream(device_name, allows_suspend, needs_samples)

        capture = self.pipewire.open_capture(node_id, allows_suspend)
        self.captures.append(capture)
        return capture

    def read_meter(self, meter):
        return meter.read() if meter in self.captures else self.peaks.read_stream(meter)

    def close_meter(self, meter):
        if meter in self.captures:
            self.captures.remove(meter)
            meter.close()
        else:
            self.peaks.close_stream(meter)

    def set_default(self, item_id):
        node_ids = self.nodes_for_item(item_id)
        if node_ids and self.is_port_available(item_id):
            device_index = self.pulse_index(node_ids[0])
            port_name = self.store.items[item_id].get("port_name")
            if port_name:
                self.pulse.set_port(device_index, port_name)
            self.pulse.set_default(device_index)
        self.refresh_ui()

    def set_volume(self, item_id, volume):
        node_ids = self.active_nodes(item_id)
        if node_ids:
            self.store.set_volume_state(item_id, volume, self.store.items[item_id]["muted"])
            for node_id in node_ids:
                self.pulse.set_volume(self.pulse_index(node_id), volume)
        self.refresh_ui()

    def set_mute(self, item_id, muted):
        node_ids = self.active_nodes(item_id)
        if node_ids:
            self.store.set_volume_state(item_id, self.store.items[item_id]["volume"], muted)
            for node_id in node_ids:
                self.pulse.set_mute(self.pulse_index(node_id), muted)
        self.refresh_ui()

    def set_filters(self, item_id, chain):
        item = self.store.items[item_id]
        previous_chain = item.get("filters", [])
        item["filters"] = chain
        if chain and not previous_chain:
            item["filters_open"] = True
        self.store.save_later()
        self.reconcile_timer.start()
        self.refresh_ui()
        if self.needs_filter_restart(item_id, previous_chain):
            self.update_filter_service(item_id, item["display_name"], previous_chain)
            return

        for row, (entry, previous_entry) in enumerate(zip(chain, previous_chain)):
            if entry["enabled"] != previous_entry["enabled"]:
                active_ramp = self.filter_ramps.get((item_id, entry["id"], None))
                start_level = active_ramp["value"] if active_ramp else float(previous_entry["enabled"])
                self.ramp_filter(item_id, entry["id"], None, start_level, float(entry["enabled"]), SWITCH_FADE_SECONDS)
            for control, value in list(entry["values"].items()):
                if value != previous_entry["values"].get(control):
                    self.set_filter_value(item_id, row, control, value)

    def needs_filter_restart(self, item_id, applied_chain):
        current_chain = self.store.sources.get(item_id, {}).get("filters", [])
        current_filters, applied_filters = (
            [
                (entry["id"], entry["type"], entry["enabled"] and not filters.is_installed(entry["type"]))
                for entry in chain
            ]
            for chain in (current_chain, applied_chain)
        )
        return current_filters != applied_filters

    def update_filter_service(self, item_id, display_name, previous_chain):
        if item_id in self.applying_filters:
            return

        source = self.store.sources.get(item_id, {})
        chain = copy.deepcopy(source.get("filters", []))
        is_app = source.get("is_app", False)
        self.applying_filters[item_id] = chain

        def finish(error):
            del self.applying_filters[item_id]
            item = self.store.sources.get(item_id)
            if self.needs_filter_restart(item_id, chain):
                self.update_filter_service(item_id, display_name, chain if error is None else previous_chain)
            elif error is None:
                self.unsaved_filter_item_ids.add(item_id)
                self.filter_save_timer.start()
            else:
                details = str(getattr(error, "stderr", None) or error)
                if item is None:
                    filters.config_path(item_id).unlink(missing_ok=True)
                    self.problem.emit(f"Could not stop the filters of {display_name}: {details}")
                else:
                    item["filters"] = previous_chain
                    self.store.save_later()
                    self.filters_failed.emit(item_id, details)
                    self.problem.emit(details)
            self.reconcile_timer.start()
            self.refresh_ui()

        self.run_in_background(lambda: filters.apply(item_id, display_name, chain, is_app), finish)

    def set_filter_value(self, item_id, row, control, value):
        chain = self.store.items[item_id]["filters"]
        entry = chain[row]
        entry["values"][control] = value
        self.filter_ramps.pop((item_id, entry["id"], control), None)
        self.store.save_later()
        for node_id in self.nodes_named(filters.capture_name(item_id)):
            self.pipewire.set_filter_controls(
                node_id, {f"f{entry['id']}:{control}": filters.control_value(control, value)}
            )
        self.unsaved_filter_item_ids.add(item_id)
        self.filter_save_timer.start()

    def ramp_filter(self, item_id, filter_id, control, start_value, target_value, duration_seconds):
        """Moves a filter setting gradually, or the switch of the filter when control is None."""
        self.filter_ramps[item_id, filter_id, control] = {
            "value": start_value,
            "start_value": start_value,
            "target_value": target_value,
            "started_at": time.monotonic(),
            "duration_seconds": duration_seconds,
        }
        self.advance_filter_ramps()

    def advance_filter_ramps(self):
        now = time.monotonic()
        for ramp_key, ramp in list(self.filter_ramps.items()):
            item_id, filter_id, control = ramp_key
            chain = self.store.sources.get(item_id, {}).get("filters", [])
            entry = next((entry for entry in chain if entry["id"] == filter_id), None)
            if entry is None:
                del self.filter_ramps[ramp_key]
                continue

            elapsed_seconds = now - ramp["started_at"]
            finished = elapsed_seconds >= ramp["duration_seconds"]
            if finished:
                ramp["value"] = ramp["target_value"]
            else:
                progress = elapsed_seconds / ramp["duration_seconds"]
                ramp["value"] = ramp["start_value"] + (ramp["target_value"] - ramp["start_value"]) * progress

            if control is None:
                controls = filters.switch_controls(filter_id, ramp["value"])
            else:
                entry["values"][control] = ramp["value"]
                controls = {f"f{filter_id}:{control}": filters.control_value(control, ramp["value"])}
            for node_id in self.nodes_named(filters.capture_name(item_id)):
                self.pipewire.set_filter_controls(node_id, controls)

            if finished:
                del self.filter_ramps[ramp_key]
                self.store.save_later()
                self.unsaved_filter_item_ids.add(item_id)
                self.filter_save_timer.start()
                self.refresh_ui()

        self.filter_values_changed.emit()
        if self.filter_ramps:
            self.ramp_timer.start()

    def play_sound(self, sound_path, volume, output_ids):
        if not Path(sound_path).is_file():
            raise RuntimeError(f"Sound file not found: {sound_path}")
        if not any(output_id in self.store.outputs and self.active_nodes(output_id) for output_id in output_ids):
            raise RuntimeError(f"No output is available to play {Path(sound_path).name}")

        node_name = f"{filters.SOUND_NAME_PREFIX}{uuid.uuid4().hex}"
        properties = {"node.name": node_name, "node.description": "PipeMixer sound", "state.restore-props": "false"}
        process = QProcess(self)

        def finish(*_):
            del self.sounds[node_name]
            if process.exitStatus() == QProcess.ExitStatus.NormalExit and process.exitCode():
                details = bytes(process.readAllStandardError()).decode(errors="replace").strip()
                self.problem.emit(f"Could not play {Path(sound_path).name}: {details}")
            process.deleteLater()

        process.finished.connect(finish)
        process.start(
            "pw-play",
            ["--target", "0", "--volume", f"{volume ** 3:.6f}", "--properties", json.dumps(properties), sound_path],
        )
        if not process.waitForStarted(PROCESS_TIMEOUT_MILLISECONDS):
            process.deleteLater()
            raise RuntimeError("Could not start pw-play. Install the PipeWire command line tools.")

        self.sounds[node_name] = {"process": process, "output_ids": output_ids}
        return process

    def save_filter_configurations(self):
        for item_id in self.unsaved_filter_item_ids:
            if item_id in self.store.sources and self.has_filters(item_id):
                item = self.store.sources[item_id]
                try:
                    filters.write_config(item_id, item["display_name"], item["filters"], item.get("is_app", False))
                except (OSError, RuntimeError) as error:
                    self.problem.emit(str(error))
        self.unsaved_filter_item_ids.clear()

    def available_nodes(self, section):
        media_classes = SOURCE_MEDIA_CLASSES if section == "sources" else ("Audio/Sink",)
        used_devices = {(item["node_name"], item.get("port_name")) for item in self.store.items.values()}
        listed_node_names = set()
        available = []
        for node_id, properties in self.nodes.items():
            node_name = properties.get("node.name", "")
            is_internal = node_name.startswith(
                (filters.FILTERED_NAME_PREFIX, filters.CAPTURE_NAME_PREFIX, filters.SOUND_NAME_PREFIX)
            )
            if is_internal or node_name in listed_node_names or properties["media.class"] not in media_classes:
                continue

            listed_node_names.add(node_name)
            sink = self.sink_ports.get(node_name, {})
            ports = sink.get("ports", {})
            for port_name in ports if len(ports) > 1 else [None]:
                if (node_name, port_name) not in used_devices and port_name not in sink.get("unavailable_ports", set()):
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

        self.store.add_item(
            section,
            properties["node.name"],
            self.node_label(properties, port_name),
            icon,
            port_name=port_name,
            is_app=media_class.startswith("Stream/"),
        )
        self.pulse_timer.start()
        self.refresh_ui()

    def add_virtual_mic(self, display_name):
        node_name = f"{VIRTUAL_MIC_PREFIX}_{uuid.uuid4().hex[:8]}"
        self.write_virtual_mic(node_name, display_name)
        icon = FALLBACK_ICONS_BY_MEDIA_CLASS["Audio/Source/Virtual"]
        self.store.add_item("outputs", node_name, display_name, icon, is_virtual=True)
        self.refresh_ui()

    def virtual_mic_configuration_path(self, node_name):
        legacy_path = VIRTUAL_MIC_CONFIGURATION_DIRECTORY / f"{LEGACY_VIRTUAL_MIC_FILE_PREFIX}{node_name}.conf"
        return legacy_path if legacy_path.exists() else VIRTUAL_MIC_CONFIGURATION_DIRECTORY / f"{node_name}.conf"

    def write_virtual_mic(self, node_name, display_name):
        properties = {
            "factory.name": "support.null-audio-sink",
            "node.name": node_name,
            "node.description": display_name,
            "media.class": "Audio/Source/Virtual",
            "object.linger": "true",
        }
        context_objects = [{"factory": "adapter", "args": properties}]
        write_file(
            self.virtual_mic_configuration_path(node_name),
            f"context.objects = {json.dumps(context_objects, indent=2)}\n",
        )
        if self.pipewire is not None:
            self.pipewire.create_node(properties)

    def remove_item(self, item_id):
        item = self.store.items[item_id]
        if item.get("is_virtual"):
            self.virtual_mic_configuration_path(item["node_name"]).unlink(missing_ok=True)
            for node_id in self.nodes_for_item(item_id):
                self.pipewire.destroy_object(node_id)

        self.store.remove_item(item_id)
        if item.get("filters"):
            self.update_filter_service(item_id, item["display_name"], [])
        self.refresh_ui()

    def rename_item(self, item_id, display_name):
        item = self.store.items[item_id]
        display_name = display_name or item.get("device_name")
        if display_name is None:
            return

        if item.get("is_virtual") and item["display_name"] != display_name:
            for node_id in self.nodes_for_item(item_id):
                self.pipewire.destroy_object(node_id)
            self.write_virtual_mic(item["node_name"], display_name)

        self.store.rename_item(item_id, display_name)
        self.refresh_ui()

    def set_connection(self, source_id, output_id, enabled):
        if not any(connection["output_id"] == output_id for connection in self.store.connections):
            self.store.outputs[output_id]["sources_open"] = True
        self.store.set_connection(source_id, output_id, enabled)
        self.reconcile()
        self.refresh_ui()

    def remove_connection(self, source_id, output_id):
        self.store.remove_connection(source_id, output_id)
        self.refresh_ui()

    def node_port_pairs(self, source_node_ids, output_node_ids):
        pairs = []
        for source_node_id in source_node_ids:
            for output_node_id in output_node_ids:
                if source_node_id == output_node_id:
                    continue

                source_ports = []
                output_ports = []
                for port_id, properties in self.ports.items():
                    node_id = int(properties["node.id"])
                    is_sink = self.nodes.get(node_id, {}).get("media.class") == "Audio/Sink"
                    if is_sink and properties.get("port.monitor") == "true":
                        continue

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

    def reconcile(self, switched_sink_names=()):
        wanted_pairs = set()
        unwanted_pairs = set()
        for connection in self.store.connections:
            source_id, output_id = connection["source_id"], connection["output_id"]
            output_node_ids = self.nodes_for_item(output_id)
            pairs = self.node_port_pairs(self.source_nodes(source_id), output_node_ids)
            if self.is_port_active(output_id):
                (wanted_pairs if connection["enabled"] else unwanted_pairs).update(pairs)
                if self.has_filters(source_id):
                    unwanted_pairs.update(self.node_port_pairs(self.nodes_for_item(source_id), output_node_ids))
            elif connection["enabled"] and self.store.outputs[output_id]["node_name"] in switched_sink_names:
                unwanted_pairs.update(pairs)

        # PipeMixer also feeds each mic into its filter
        for item_id in self.store.sources:
            if self.has_filters(item_id):
                capture_node_ids = self.nodes_named(filters.capture_name(item_id))
                wanted_pairs.update(self.node_port_pairs(self.nodes_for_item(item_id), capture_node_ids))

        # Feed each meter's recorder from the node it listens to
        for capture in self.captures:
            if capture.node_id in self.nodes:
                wanted_pairs.update(self.node_port_pairs([capture.node_id], self.nodes_named(capture.node_name)))

        for node_name, sound in self.sounds.items():
            for output_id in sound["output_ids"]:
                if output_id in self.store.outputs:
                    wanted_pairs.update(
                        self.node_port_pairs(self.nodes_named(node_name), self.active_nodes(output_id))
                    )

        unwanted_pairs -= wanted_pairs
        for link_id, pair in self.links.items():
            if pair in unwanted_pairs:
                self.pipewire.destroy_object(link_id)
        for pair in wanted_pairs - set(self.links.values()):
            self.pipewire.create_link(*pair)

    def handle_node_added(self, node_id, properties):
        self.nodes[node_id] = properties
        for item_id, item in self.store.sources.items():
            if properties.get("node.name") == filters.capture_name(item_id):
                for entry in item.get("filters", []):
                    controls = filters.switch_controls(entry["id"], float(entry["enabled"]))
                    for control, value in entry["values"].items():
                        controls[f"f{entry['id']}:{control}"] = filters.control_value(control, value)
                    self.pipewire.set_filter_controls(node_id, controls)
        self.pulse_timer.start()
        self.reconcile_timer.start()
        if self.sounds:
            self.sound_link_timer.start()
        self.refresh_ui()

    def handle_node_removed(self, node_id):
        self.nodes.pop(node_id, None)
        self.running_node_ids.discard(node_id)
        self.refresh_ui()

    def handle_node_state(self, node_id, running):
        if running == (node_id in self.running_node_ids):
            return

        if running:
            self.running_node_ids.add(node_id)
        else:
            self.running_node_ids.discard(node_id)
        self.refresh_ui()

    def handle_port_added(self, port_id, properties):
        self.ports[port_id] = properties
        self.reconcile_timer.start()
        if self.sounds:
            self.sound_link_timer.start()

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
        self.refresh_timer.stop()
        self.reconnect_timer.stop()
        self.filter_save_timer.stop()
        for ramp in self.filter_ramps.values():
            ramp["duration_seconds"] = 0
        self.advance_filter_ramps()
        self.filter_save_timer.stop()
        self.refresh_timer.stop()
        for sound in list(self.sounds.values()):
            sound["process"].kill()
            sound["process"].waitForFinished(PROCESS_TIMEOUT_MILLISECONDS)
        self.tasks.put(None)
        self.worker.join(WORKER_CLOSE_TIMEOUT_SECONDS)
        for item_id, applied_chain in self.applying_filters.items():
            if self.needs_filter_restart(item_id, applied_chain) and not self.worker.is_alive():
                item = self.store.sources.get(item_id, {})
                try:
                    filters.apply(
                        item_id, item.get("display_name", ""), item.get("filters", []), item.get("is_app", False)
                    )
                except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                    print(f"Could not update the filters: {error}")
        self.unsaved_filter_item_ids.update(self.applying_filters)
        self.applying_filters.clear()
        self.save_filter_configurations()
        self.store.save()
        AudioTap.close_all()
        self.close_connections()