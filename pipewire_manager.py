import configparser
import contextlib
import json
import re
import subprocess
import uuid
from pathlib import Path

from jeepney import DBusAddress, DBusErrorResponse, MessageType, new_method_call
from jeepney.io.blocking import open_dbus_connection
from PySide6.QtCore import QObject, QSocketNotifier, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtGui import QIcon

import filters
from audio_bindings import METER_NAME_PREFIX, PeakStreams, PipewireConnection, PulseControl
from audio_tap import AudioTap
from priority import PriorityController
from store import Store, write_file

VIRTUAL_MIC_CONFIGURATION_DIRECTORY = Path.home() / ".config" / "pipewire" / "pipewire.conf.d"
VIRTUAL_MIC_PREFIX = "pipemixer_mic"
SOUND_NAME_PREFIX = "pipemixer_sound_"
SOURCE_MEDIA_CLASSES = ("Audio/Source", "Audio/Source/Virtual", "Stream/Output/Audio")
MAXIMUM_VOLUME_PERCENT = 150
MAXIMUM_SOUNDS = 32
RECONCILE_DELAY_MILLISECONDS = 100
REFRESH_DELAY_MILLISECONDS = 20
PULSE_UPDATE_DELAY_MILLISECONDS = 20
RECONNECT_DELAY_MILLISECONDS = 1000
SOUND_LINK_DELAY_MILLISECONDS = 20
MEDIA_PLAYER_TIMEOUT_SECONDS = 1
MEDIA_PLAYER_NAME_PREFIX = "org.mpris.MediaPlayer2."
MEDIA_PLAYER_PATH = "/org/mpris/MediaPlayer2"
MEDIA_PLAYER_INTERFACE = "org.mpris.MediaPlayer2"
MEDIA_PLAYBACK_INTERFACE = "org.mpris.MediaPlayer2.Player"
DBUS_SERVICE = ("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus")
FALLBACK_ICONS_BY_MEDIA_CLASS = {
    "Audio/Source": "audio-input-microphone",
    "Audio/Source/Virtual": "audio-input-microphone",
    "Stream/Output/Audio": "application-x-executable",
    "Audio/Sink": "audio-headphones",
}


class PipewireManager(QObject):
    changed = Signal()
    problem = Signal(str)
    pulse_changed = Signal()
    disconnected = Signal()
    sound_finished = Signal(str)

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
        self.sounds = {}
        self.controlled_players = {}
        self.new_virtual_mics = {}
        self.reported_waiting = False

        self.reconcile_timer = self.create_timer(RECONCILE_DELAY_MILLISECONDS, self.reconcile)
        self.refresh_timer = self.create_timer(REFRESH_DELAY_MILLISECONDS, self.changed.emit)
        self.pulse_timer = self.create_timer(PULSE_UPDATE_DELAY_MILLISECONDS, self.update_from_pulse)
        self.reconnect_timer = self.create_timer(RECONNECT_DELAY_MILLISECONDS, self.connect_to_pipewire)
        self.sound_link_timer = self.create_timer(SOUND_LINK_DELAY_MILLISECONDS, self.reconcile)
        self.filter_controller = filters.FilterController(self)
        self.priority_controller = PriorityController(self)

        self.pulse_changed.connect(self.pulse_timer.start, Qt.ConnectionType.QueuedConnection)
        self.disconnected.connect(self.handle_disconnected, Qt.ConnectionType.QueuedConnection)

    def create_timer(self, delay_milliseconds, handler):
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(delay_milliseconds)
        timer.timeout.connect(handler)
        return timer

    def connect_to_pipewire(self):
        try:
            self.pipewire = PipewireConnection(
                is_relevant_node=self.is_relevant_node,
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

    def handle_disconnected(self):
        for cache in (self.nodes, self.ports, self.links, self.running_node_ids, self.default_node_names, self.sink_ports):
            cache.clear()
        self.changed.emit()
        AudioTap.close_all()
        for node_name in list(self.sounds):
            self.finish_sound(node_name)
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

        for item_id in self.store.items:
            for node_id in self.active_nodes(item_id):
                volume_state = self.pulse.volume_state(self.pulse_index(node_id))
                if volume_state is not None:
                    volume, muted = volume_state
                    new_virtual_mic = self.new_virtual_mics.get(self.nodes[node_id]["node.name"])
                    if new_virtual_mic is not None and node_id not in new_virtual_mic["replaced_node_ids"]:
                        volume = new_virtual_mic["volume"]
                        self.pulse.set_volume(self.pulse_index(node_id), volume)
                        del self.new_virtual_mics[self.nodes[node_id]["node.name"]]
                    self.store.set_volume_state(item_id, volume, muted)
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

    def is_default(self, item_id):
        node_ids = self.active_nodes(item_id)
        if not node_ids:
            return False

        device_kind = "sink" if self.nodes[node_ids[0]]["media.class"] == "Audio/Sink" else "source"
        return self.default_node_names.get(device_kind) == self.store.items[item_id]["node_name"]

    def default_item_id(self, device_kind):
        for item_id in self.store.items:
            if self.is_default(item_id):
                media_class = self.nodes[self.nodes_for_item(item_id)[0]]["media.class"]
                if (media_class == "Audio/Sink") == (device_kind == "sink"):
                    return item_id
        return None

    def is_relevant_node(self, properties):
        # A filter's input is a stream, but PipeMixer has to see it to link the mic to it
        is_filter_input = properties.get("node.name", "").startswith((filters.CAPTURE_NAME_PREFIX, METER_NAME_PREFIX))
        return is_filter_input or properties.get("media.class") in ("Audio/Sink", *SOURCE_MEDIA_CLASSES)

    def nodes_named(self, node_name):
        return [node_id for node_id, properties in self.nodes.items() if properties.get("node.name") == node_name]

    def nodes_for_item(self, item_id):
        return self.nodes_named(self.store.items[item_id]["node_name"])

    def active_nodes(self, item_id):
        return self.nodes_for_item(item_id) if self.is_port_active(item_id) else []

    def source_nodes(self, item_id):
        """The nodes to listen to: the filtered one when there are filters, even if they are all off."""
        if self.store.has_filters(item_id):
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
            is_filtered_mic = self.store.has_filters(item_id) and not self.store.items[item_id].get("is_app")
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

    def play_sound(self, sound_path, volume, output_ids):
        if not Path(sound_path).is_file():
            raise RuntimeError(f"Sound file not found: {sound_path}")
        if not any(output_id in self.store.outputs and self.active_nodes(output_id) for output_id in output_ids):
            raise RuntimeError(f"No output is available to play {Path(sound_path).name}")
        if len(self.sounds) >= MAXIMUM_SOUNDS:
            raise RuntimeError(f"Only {MAXIMUM_SOUNDS} sounds can play at the same time")

        node_name = f"{SOUND_NAME_PREFIX}{uuid.uuid4().hex}"
        playback = self.pipewire.play_sound(
            node_name, sound_path, volume ** 3, lambda: QTimer.singleShot(0, lambda: self.finish_sound(node_name))
        )
        self.sounds[node_name] = {"playback": playback, "output_ids": output_ids}
        return node_name

    def finish_sound(self, node_name):
        sound = self.sounds.pop(node_name, None)
        if sound is not None:
            sound["playback"].close()
            self.sound_finished.emit(node_name)

    def call_dbus(self, service, path, interface, method, signature=None, *arguments):
        message = new_method_call(DBusAddress(path, service, interface), method, signature, arguments)
        with contextlib.closing(open_dbus_connection()) as connection:
            reply = connection.send_and_get_reply(message, timeout=MEDIA_PLAYER_TIMEOUT_SECONDS)
        if reply.header.message_type == MessageType.error:
            raise DBusErrorResponse(reply)
        return reply.body

    def media_players(self, item_id):
        """The media players of an app with their playback states."""
        item = self.store.items[item_id]
        app_names = {item["node_name"], item.get("device_name"), item["icon"]}
        app_process_ids = set()
        for node_id in self.nodes_for_item(item_id):
            properties = self.nodes[node_id]
            app_names.update((properties.get("application.name"), properties.get("application.process.binary")))
            app_process_ids.add(int(properties.get("application.process.id", 0)))
        app_word_sets = [set(re.findall(r"\w+", app_name.casefold())) for app_name in app_names if app_name]

        playback_states = {}
        player_process_ids = {}
        players_matched_by_name = []
        for player in self.call_dbus(*DBUS_SERVICE, "ListNames")[0]:
            if not player.startswith(MEDIA_PLAYER_NAME_PREFIX) or player == f"{MEDIA_PLAYER_NAME_PREFIX}playerctld":
                continue

            player_properties = (player, MEDIA_PLAYER_PATH, "org.freedesktop.DBus.Properties")
            try:
                process_id = self.call_dbus(*DBUS_SERVICE, "GetConnectionUnixProcessID", "s", player)[0]
                description = self.call_dbus(*player_properties, "GetAll", "s", MEDIA_PLAYER_INTERFACE)[0]
                playback_state = self.call_dbus(
                    *player_properties, "Get", "ss", MEDIA_PLAYBACK_INTERFACE, "PlaybackStatus"
                )[0][1]
            except (DBusErrorResponse, TimeoutError):
                continue

            playback_states[player] = playback_state
            player_process_ids[player] = process_id
            player_names = [player.removeprefix(MEDIA_PLAYER_NAME_PREFIX).split(".")[0]]
            player_names += [description[key][1] for key in ("Identity", "DesktopEntry") if key in description]
            for player_name in player_names:
                player_words = set(re.findall(r"\w+", player_name.casefold()))
                if player_words and any(player_words <= app_words for app_words in app_word_sets):
                    players_matched_by_name.append(player)
                    break

        players_matched_by_process = set()
        for process_id in app_process_ids:
            while process_id > 1:
                owned_players = {
                    player for player, owner_id in player_process_ids.items() if owner_id == process_id
                }
                if owned_players:
                    players_matched_by_process |= owned_players
                    break
                try:
                    process_status = Path(f"/proc/{process_id}/stat").read_text(errors="replace")
                except OSError:
                    break
                process_id = int(process_status.rpartition(")")[2].split()[1])

        previous_players = [
            player for player in self.controlled_players.get(item_id, []) if player in playback_states
        ]
        players = players_matched_by_process or previous_players or players_matched_by_name
        return {player: playback_states[player] for player in players}

    def is_playing(self, item_id):
        return "Playing" in self.media_players(item_id).values()

    def control_media(self, item_id, mode):
        players = self.media_players(item_id)
        if not players:
            if mode == "pause" and not self.nodes_for_item(item_id):
                return
            raise RuntimeError(f"No media player found for {self.store.items[item_id]['display_name']}")

        playing_players = [player for player, playback_state in players.items() if playback_state == "Playing"]
        if mode == "toggle":
            mode = "pause" if playing_players else "play"

        if mode == "pause":
            method, target_players = "Pause", playing_players
        elif playing_players:
            return
        else:
            method = "Play"
            target_players = [player for player in self.controlled_players.get(item_id, []) if player in players]
            if not target_players:
                target_players = sorted(players, key=lambda player: players[player] != "Paused")[:1]

        if target_players:
            self.controlled_players[item_id] = target_players
        for player in target_players:
            self.call_dbus(player, MEDIA_PLAYER_PATH, MEDIA_PLAYBACK_INTERFACE, method)

    def available_nodes(self, section):
        media_classes = SOURCE_MEDIA_CLASSES if section == "sources" else ("Audio/Sink",)
        used_devices = {(item["node_name"], item.get("port_name")) for item in self.store.items.values()}
        listed_node_names = set()
        available = []
        for node_id, properties in self.nodes.items():
            node_name = properties.get("node.name", "")
            is_internal = node_name.startswith(
                (filters.FILTERED_NAME_PREFIX, filters.CAPTURE_NAME_PREFIX, SOUND_NAME_PREFIX)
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
        self.write_virtual_mic(node_name, display_name, 1)
        icon = FALLBACK_ICONS_BY_MEDIA_CLASS["Audio/Source/Virtual"]
        self.store.add_item("outputs", node_name, display_name, icon, is_virtual=True)
        self.refresh_ui()

    def virtual_mic_configuration_path(self, node_name):
        return VIRTUAL_MIC_CONFIGURATION_DIRECTORY / f"{node_name}.conf"

    def write_virtual_mic(self, node_name, display_name, volume):
        self.new_virtual_mics[node_name] = {"volume": volume, "replaced_node_ids": self.nodes_named(node_name)}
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
        for connection in list(self.store.connections):
            if item_id in (connection["source_id"], connection["output_id"]):
                self.remove_connection(connection["source_id"], connection["output_id"])
        for output_id in self.store.outputs:
            priority_source_ids = self.store.priority(output_id)["source_ids"]
            if item_id in priority_source_ids:
                self.priority_controller.set_sources(
                    output_id, [source_id for source_id in priority_source_ids if source_id != item_id]
                )

        had_service = bool(item.get("filters")) or self.store.has_priority(item_id)
        if item.get("is_virtual"):
            self.virtual_mic_configuration_path(item["node_name"]).unlink(missing_ok=True)
            for node_id in self.nodes_for_item(item_id):
                self.pipewire.destroy_object(node_id)

        self.store.remove_item(item_id)
        if had_service:
            self.filter_controller.update_service(item_id, item["display_name"], [])
        self.refresh_ui()

    def rename_item(self, item_id, display_name):
        item = self.store.items[item_id]
        display_name = display_name or item.get("device_name")
        if display_name is None:
            return

        if item.get("is_virtual") and item["display_name"] != display_name:
            for node_id in self.nodes_for_item(item_id):
                self.pipewire.destroy_object(node_id)
            self.write_virtual_mic(item["node_name"], display_name, item["volume"] or 1)

        self.store.rename_item(item_id, display_name)
        self.refresh_ui()

    def set_connection(self, source_id, output_id, enabled):
        self.store.set_connection(source_id, output_id, enabled)
        self.reconcile()
        self.refresh_ui()

    def remove_connection(self, source_id, output_id):
        source_node_ids = self.source_nodes(source_id)
        lowered_pairs = set(
            self.node_port_pairs(source_node_ids, self.nodes_named(filters.capture_name(output_id)))
        )
        lowered_link_ids = [link_id for link_id, pair in self.links.items() if pair in lowered_pairs]
        if lowered_link_ids:
            direct_pairs = set(self.node_port_pairs(source_node_ids, self.active_nodes(output_id)))
            for pair in direct_pairs - set(self.links.values()):
                self.pipewire.create_link(*pair)
            for link_id in lowered_link_ids:
                self.pipewire.destroy_object(link_id)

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
            lowered_node_ids = self.nodes_named(filters.capture_name(output_id))
            is_lowered = (
                self.store.has_priority(output_id)
                and source_id not in self.store.priority(output_id)["source_ids"]
                and bool(lowered_node_ids)
            )
            pairs = self.node_port_pairs(
                self.source_nodes(source_id), lowered_node_ids if is_lowered else output_node_ids
            )
            if self.is_port_active(output_id):
                (wanted_pairs if connection["enabled"] else unwanted_pairs).update(pairs)
                possible_node_ids = [*output_node_ids, *lowered_node_ids]
                if lowered_node_ids:
                    unwanted_pairs.update(self.node_port_pairs(self.source_nodes(source_id), possible_node_ids))
                if self.store.has_filters(source_id):
                    unwanted_pairs.update(self.node_port_pairs(self.nodes_for_item(source_id), possible_node_ids))
            elif connection["enabled"] and self.store.outputs[output_id]["node_name"] in switched_sink_names:
                unwanted_pairs.update(pairs)

        for output_id in self.store.outputs:
            if self.store.has_priority(output_id):
                pairs = self.node_port_pairs(
                    self.nodes_named(filters.filtered_name(output_id)), self.nodes_for_item(output_id)
                )
                (wanted_pairs if self.is_port_active(output_id) else unwanted_pairs).update(pairs)

        # PipeMixer also feeds each mic into its filter
        for item_id in self.store.sources:
            if self.store.has_filters(item_id):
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
        self.filter_controller.send_values(node_id, properties.get("node.name"))
        self.priority_controller.handle_node_added(properties.get("node.name"))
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
        self.reconnect_timer.stop()
        for sound in self.sounds.values():
            sound["playback"].close()
        self.sounds.clear()
        self.priority_controller.close()
        self.filter_controller.close()
        self.refresh_timer.stop()
        self.store.save()
        AudioTap.close_all()
        self.close_connections()