import json
import subprocess
import sys
import time

from PySide6.QtCore import QCoreApplication

from libpipewire_wrapper import SUPPORTED_MEDIA_CLASSES
from pipewire_manager import VIRTUAL_MIC_CONFIGURATION_DIRECTORY, PipewireManager

TEST_SINK_NAME = "automatic-test-sink"
SECOND_TEST_SINK_NAME = "automatic-test-sink-second"
TEST_MIC_NAME = "automatic_test_mic"
TEST_MIC_DISPLAY_NAME = "Automatic Test Mic"
TEST_VOLUME = 0.37
VOLUME_TOLERANCE = 0.01

application = QCoreApplication(sys.argv)
manager = PipewireManager()

discovered_nodes = {}
discovered_ports = {}
discovered_links = {}
latest_props = {}
removed_node_ids = set()
removed_link_ids = set()
check_results = []


def record_node_added(node_id, properties):
    discovered_nodes[node_id] = properties
    latest_props[node_id] = {"volume": None, "muted": None, "channel_volumes": None}


def record_node_removed(node_id):
    removed_node_ids.add(node_id)


def record_node_props(node_id, volume, muted, channel_volumes):
    for prop_name, value in (("volume", volume), ("muted", muted), ("channel_volumes", channel_volumes)):
        if value is not None:
            latest_props[node_id][prop_name] = value


def record_port_added(port_id, properties):
    discovered_ports[port_id] = properties


def record_port_removed(port_id):
    discovered_ports.pop(port_id, None)


def record_link_added(link_id, properties):
    discovered_links[link_id] = properties


def record_link_removed(link_id):
    discovered_links.pop(link_id, None)
    removed_link_ids.add(link_id)


manager.node_added.connect(record_node_added)
manager.node_removed.connect(record_node_removed)
manager.node_props_changed.connect(record_node_props)
manager.port_added.connect(record_port_added)
manager.port_removed.connect(record_port_removed)
manager.link_added.connect(record_link_added)
manager.link_removed.connect(record_link_removed)


def wait_until(condition, timeout_seconds):
    deadline = time.monotonic() + timeout_seconds
    while not condition() and time.monotonic() < deadline:
        application.processEvents()
        time.sleep(0.01)
    return condition()


def check(description, passed, detail=""):
    check_results.append(passed)
    if passed:
        print(f"PASS {description}")
    else:
        print(f"FAIL {description} {detail}")


def find_node_id(node_name):
    for node_id, properties in discovered_nodes.items():
        if properties.get("node.name") == node_name:
            return node_id
    return None


def reported_volume_matches(node_id, expected_volume):
    node_props = latest_props[node_id]
    reported_volumes = list(node_props["channel_volumes"] or [])
    if node_props["volume"] is not None:
        reported_volumes.append(node_props["volume"])
    return any(abs(volume - expected_volume) < VOLUME_TOLERANCE for volume in reported_volumes)


def find_port_ids_by_channel(node_id, direction):
    return {
        properties.get("audio.channel"): port_id
        for port_id, properties in discovered_ports.items()
        if properties.get("node.id") == str(node_id) and properties.get("port.direction") == direction
    }


def find_link_ids(output_node_id, input_node_id):
    return [
        link_id
        for link_id, properties in discovered_links.items()
        if properties.get("link.output.node") == str(output_node_id)
        and properties.get("link.input.node") == str(input_node_id)
    ]


wait_until(lambda: len(discovered_nodes) > 0, 3)
wait_until(lambda: False, 0.5)

pw_dump_output = subprocess.run(["pw-dump"], capture_output=True, text=True, check=True).stdout
expected_node_ids = {
    pw_object["id"]
    for pw_object in json.loads(pw_dump_output)
    if pw_object["type"] == "PipeWire:Interface:Node"
    and pw_object.get("info", {}).get("props", {}).get("media.class") in SUPPORTED_MEDIA_CLASSES
}
check(
    "discovered nodes match pw-dump",
    set(discovered_nodes) == expected_node_ids,
    f"discovered={sorted(discovered_nodes)} expected={sorted(expected_node_ids)}",
)

node_ids_without_props = [
    node_id
    for node_id, node_props in latest_props.items()
    if all(value is None for value in node_props.values())
]
check("every discovered node reported props", not node_ids_without_props, f"no props for {node_ids_without_props}")

test_sinks_process = subprocess.Popen(
    ["pw-cli"],
    stdin=subprocess.PIPE,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
    text=True,
)
for sink_name in (TEST_SINK_NAME, SECOND_TEST_SINK_NAME):
    test_sinks_process.stdin.write(
        "create-node adapter { factory.name=support.null-audio-sink "
        f"node.name={sink_name} media.class=Audio/Sink audio.position=[FL FR] }}\n"
    )
test_sinks_process.stdin.flush()

test_sinks_added = wait_until(
    lambda: find_node_id(TEST_SINK_NAME) is not None and find_node_id(SECOND_TEST_SINK_NAME) is not None, 3
)
check("nodes created while running are detected", test_sinks_added)
if not test_sinks_added:
    test_sinks_process.terminate()
    manager.close()
    sys.exit(1)

test_sink_id = find_node_id(TEST_SINK_NAME)
second_test_sink_id = find_node_id(SECOND_TEST_SINK_NAME)

props_received = wait_until(lambda: latest_props[test_sink_id]["channel_volumes"] is not None, 3)
check("props received for the new node", props_received, f"props={latest_props[test_sink_id]}")

manager.set_volume(test_sink_id, TEST_VOLUME)
volume_detected = wait_until(lambda: reported_volume_matches(test_sink_id, TEST_VOLUME), 3)
check("volume change detected", volume_detected, f"props={latest_props[test_sink_id]}")

wpctl_volume_output = subprocess.run(
    ["wpctl", "get-volume", str(test_sink_id)], capture_output=True, text=True
).stdout
check(
    "volume matches wpctl",
    abs(float(wpctl_volume_output.split()[1]) - TEST_VOLUME) < VOLUME_TOLERANCE,
    f"wpctl said {wpctl_volume_output.strip()}",
)

manager.set_mute(test_sink_id, True)
mute_detected = wait_until(lambda: latest_props[test_sink_id]["muted"] is True, 3)
check("mute detected", mute_detected, f"props={latest_props[test_sink_id]}")

wpctl_mute_output = subprocess.run(
    ["wpctl", "get-volume", str(test_sink_id)], capture_output=True, text=True
).stdout
check("mute matches wpctl", "[MUTED]" in wpctl_mute_output, f"wpctl said {wpctl_mute_output.strip()}")

manager.set_mute(test_sink_id, False)
unmute_detected = wait_until(lambda: latest_props[test_sink_id]["muted"] is False, 3)
check("unmute detected", unmute_detected, f"props={latest_props[test_sink_id]}")

ports_detected = wait_until(
    lambda: len(find_port_ids_by_channel(test_sink_id, "out")) == 2
    and len(find_port_ids_by_channel(second_test_sink_id, "in")) == 2,
    3,
)
check(
    "ports of the new nodes detected",
    ports_detected,
    f"ports={discovered_ports}",
)

output_port_ids_by_channel = find_port_ids_by_channel(test_sink_id, "out")
input_port_ids_by_channel = find_port_ids_by_channel(second_test_sink_id, "in")
shared_channels = sorted(set(output_port_ids_by_channel) & set(input_port_ids_by_channel))
check("both nodes share channels to link", len(shared_channels) == 2, f"channels={shared_channels}")

for channel in shared_channels:
    manager.create_link(output_port_ids_by_channel[channel], input_port_ids_by_channel[channel])

links_detected = wait_until(
    lambda: len(find_link_ids(test_sink_id, second_test_sink_id)) == len(shared_channels), 3
)
check("created links detected", links_detected, f"links={discovered_links}")

expected_port_pairs = {
    (str(output_port_ids_by_channel[channel]), str(input_port_ids_by_channel[channel]))
    for channel in shared_channels
}
actual_port_pairs = {
    (discovered_links[link_id]["link.output.port"], discovered_links[link_id]["link.input.port"])
    for link_id in find_link_ids(test_sink_id, second_test_sink_id)
}
check("links connect the matching channels", actual_port_pairs == expected_port_pairs, f"links={discovered_links}")

link_ids_to_destroy = find_link_ids(test_sink_id, second_test_sink_id)
for link_id in link_ids_to_destroy:
    manager.destroy_link(link_id)
links_removed = wait_until(lambda: all(link_id in removed_link_ids for link_id in link_ids_to_destroy), 3)
check("link removal detected", links_removed)

manager.create_virtual_mic(TEST_MIC_NAME, TEST_MIC_DISPLAY_NAME)
test_mic_configuration_path = VIRTUAL_MIC_CONFIGURATION_DIRECTORY / f"pipemixer-{TEST_MIC_NAME}.conf"
check("virtual mic configuration file written", test_mic_configuration_path.exists())

test_mic_detected = wait_until(lambda: find_node_id(TEST_MIC_NAME) is not None, 3)
check("virtual mic node detected", test_mic_detected)
if not test_mic_detected:
    test_mic_configuration_path.unlink(missing_ok=True)
    test_sinks_process.terminate()
    manager.close()
    sys.exit(1)

test_mic_id = find_node_id(TEST_MIC_NAME)
test_mic_properties = discovered_nodes[test_mic_id]
check(
    "virtual mic has the expected media class and description",
    test_mic_properties.get("media.class") == "Audio/Source/Virtual"
    and test_mic_properties.get("node.description") == TEST_MIC_DISPLAY_NAME,
    f"properties={test_mic_properties}",
)

mic_ports_detected = wait_until(lambda: len(find_port_ids_by_channel(test_mic_id, "in")) == 2, 3)
check(
    "virtual mic input ports detected",
    mic_ports_detected,
    f"ports={[p for p in discovered_ports.values() if p.get('node.id') == str(test_mic_id)]}",
)

mic_input_port_ids_by_channel = find_port_ids_by_channel(test_mic_id, "in")
mic_shared_channels = sorted(set(output_port_ids_by_channel) & set(mic_input_port_ids_by_channel))
check("source node and virtual mic share channels to link", len(mic_shared_channels) == 2, f"channels={mic_shared_channels}")

for channel in mic_shared_channels:
    manager.create_link(output_port_ids_by_channel[channel], mic_input_port_ids_by_channel[channel])
mic_links_detected = wait_until(
    lambda: len(find_link_ids(test_sink_id, test_mic_id)) == len(mic_shared_channels), 3
)
check("links into the virtual mic detected", mic_links_detected, f"links={discovered_links}")

manager.destroy_virtual_mic(test_mic_id, TEST_MIC_NAME)
check("virtual mic configuration file removed", not test_mic_configuration_path.exists())

test_mic_removed = wait_until(lambda: test_mic_id in removed_node_ids, 3)
check("virtual mic node removal detected", test_mic_removed)

mic_links_removed = wait_until(lambda: not find_link_ids(test_sink_id, test_mic_id), 3)
check("links into the virtual mic removed together with it", mic_links_removed)

test_sinks_process.terminate()
test_sinks_process.wait()
nodes_removed = wait_until(
    lambda: test_sink_id in removed_node_ids and second_test_sink_id in removed_node_ids, 3
)
check("node removal detected", nodes_removed)

ports_removed = wait_until(
    lambda: not any(
        properties.get("node.id") in (str(test_sink_id), str(second_test_sink_id))
        for properties in discovered_ports.values()
    ),
    3,
)
check("ports removed together with their nodes", ports_removed)

manager.close()
print(f"{check_results.count(True)}/{len(check_results)} checks passed")
sys.exit(0 if all(check_results) else 1)