import json
import re
import subprocess
from pathlib import Path

from PySide6.QtCore import QObject, QSocketNotifier, Signal

from libpipewire_wrapper import LibPipewireWrapper

VIRTUAL_MIC_CONFIGURATION_DIRECTORY = Path.home() / ".config" / "pipewire" / "pipewire.conf.d"


class PipewireManager(QObject):
    node_added = Signal(int, dict)
    node_removed = Signal(int)
    node_props_changed = Signal(int, object, object, object)
    port_added = Signal(int, dict)
    port_removed = Signal(int)
    link_added = Signal(int, dict)
    link_removed = Signal(int)

    def __init__(self):
        super().__init__()
        self.wrapper = LibPipewireWrapper(
            on_node_added=self.node_added.emit,
            on_node_removed=self.node_removed.emit,
            on_node_props=self.node_props_changed.emit,
            on_port_added=self.port_added.emit,
            on_port_removed=self.port_removed.emit,
            on_link_added=self.link_added.emit,
            on_link_removed=self.link_removed.emit,
        )
        self.socket_notifier = QSocketNotifier(self.wrapper.get_fd(), QSocketNotifier.Type.Read, self)
        self.socket_notifier.activated.connect(lambda *_: self.wrapper.iterate())

    def set_volume(self, node_id, volume):
        subprocess.run(["wpctl", "set-volume", str(node_id), str(volume)], check=True)

    def set_mute(self, node_id, muted):
        subprocess.run(["wpctl", "set-mute", str(node_id), "1" if muted else "0"], check=True)

    def create_link(self, output_port_id, input_port_id):
        self.wrapper.create_link(output_port_id, input_port_id)

    def destroy_link(self, link_id):
        self.wrapper.destroy_object(link_id)

    def create_virtual_mic(self, node_name, display_name):
        if not re.fullmatch(r"\w+", node_name):
            raise ValueError(f"Virtual mic node name must only contain letters, digits and underscores: {node_name}")

        VIRTUAL_MIC_CONFIGURATION_DIRECTORY.mkdir(parents=True, exist_ok=True)
        configuration_path = VIRTUAL_MIC_CONFIGURATION_DIRECTORY / f"pipemixer-{node_name}.conf"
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

    def destroy_virtual_mic(self, node_id, node_name):
        configuration_path = VIRTUAL_MIC_CONFIGURATION_DIRECTORY / f"pipemixer-{node_name}.conf"
        configuration_path.unlink(missing_ok=True)
        self.wrapper.destroy_object(node_id)

    def close(self):
        self.socket_notifier.setEnabled(False)
        self.wrapper.close()