import copy, ctypes, functools, hashlib, io, itertools, json, math, os, platform, queue, shutil, subprocess
import threading, time, urllib.request, uuid, zipfile
from fnmatch import fnmatchcase
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal

from filter_tables import (BUILTINS, FILTERS, PACKAGE_MANAGERS, PACKAGES, PLUGINS, SWH_TITLES, SYSTEM_PACKAGES,
                           UNSUPPORTED_FILTERS, FilterControl)
from store import CONFIG_DIRECTORY, write_file

LOCAL = Path.home() / ".local/share/pipemixer/plugins"
CONFIGS = CONFIG_DIRECTORY / "filters"
UNIT = Path.home() / ".config/systemd/user/pipemixer-filter@.service"
CAPTURE_NAME_PREFIX = "pipemixer_capture_"
FILTERED_NAME_PREFIX = "pipemixer_filter_"
PRIORITY_GAIN_ID = "priority"
FILTER_SAVE_DELAY_MILLISECONDS = 500
RAMP_INTERVAL_MILLISECONDS = 20
SWITCH_FADE_SECONDS = 0.1
WORKER_CLOSE_TIMEOUT_SECONDS = 10


class PortRangeHint(ctypes.Structure):
    _fields_ = [("hints", ctypes.c_int), ("lower_bound", ctypes.c_float), ("upper_bound", ctypes.c_float)]


class LadspaDescriptor(ctypes.Structure):
    _fields_ = [
        ("unique_id", ctypes.c_ulong), ("label", ctypes.c_char_p), ("properties", ctypes.c_int),
        ("name", ctypes.c_char_p), ("maker", ctypes.c_char_p), ("copyright", ctypes.c_char_p),
        ("port_count", ctypes.c_ulong), ("port_descriptors", ctypes.POINTER(ctypes.c_int)),
        ("port_names", ctypes.POINTER(ctypes.c_char_p)), ("port_range_hints", ctypes.POINTER(PortRangeHint)),
    ]


def plugin_folders():
    folders = [Path(folder) for folder in os.environ.get("LADSPA_PATH", "").split(":") if folder]
    folders += [Path("/usr/lib/ladspa"), Path("/usr/lib64/ladspa"), Path("/usr/local/lib/ladspa")]
    return folders + [*Path("/usr/lib").glob("*/ladspa"), LOCAL]


def load_system_plugins():
    libraries = {}
    for package_kind, package in SYSTEM_PACKAGES.items():
        for folder in plugin_folders():
            for path in folder.glob(package["file_pattern"]):
                libraries.setdefault(path.name, (package_kind, path))

    discovered = []
    for filename, (package_kind, path) in libraries.items():
        try:
            get_descriptor = ctypes.CDLL(str(path)).ladspa_descriptor
        except (OSError, AttributeError):
            continue
        get_descriptor.argtypes = [ctypes.c_ulong]
        get_descriptor.restype = ctypes.POINTER(LadspaDescriptor)

        for plugin_index in itertools.count():
            descriptor_pointer = get_descriptor(plugin_index)
            if not descriptor_pointer:
                break
            descriptor = descriptor_pointer.contents
            label = descriptor.label.decode(errors="replace")
            kind = f"{package_kind}_{label.rsplit('/', 1)[-1]}"
            if any(fnmatchcase(kind, pattern) for pattern in UNSUPPORTED_FILTERS):
                continue

            audio_inputs, audio_outputs, controls = [], [], []
            for port_index in range(descriptor.port_count):
                port_type = descriptor.port_descriptors[port_index]
                port_name = descriptor.port_names[port_index].decode(errors="replace")
                is_input, is_output, is_control, is_audio = (bool(port_type & flag) for flag in (1, 2, 4, 8))
                if is_audio and is_input:
                    audio_inputs.append(port_name)
                elif is_audio and is_output:
                    audio_outputs.append(port_name)
                elif is_control and is_input:
                    range_hint = descriptor.port_range_hints[port_index]
                    hints = range_hint.hints
                    bounded_below, bounded_above, toggled = (bool(hints & flag) for flag in (0x1, 0x2, 0x4))
                    scale = 48000 if hints & 0x8 else 1
                    minimum = range_hint.lower_bound * scale if bounded_below else None
                    maximum = range_hint.upper_bound * scale if bounded_above else None
                    if toggled:
                        minimum, maximum = 0, 1
                    if minimum is None:
                        minimum = 0 if maximum is None or maximum > 0 else maximum - 100
                    if maximum is None:
                        maximum = max(minimum * 2, minimum + 100)

                    default_hint = hints & 0x3C0
                    upper_weight = {0x80: 0.25, 0xC0: 0.5, 0x100: 0.75}.get(default_hint)
                    if upper_weight is not None:
                        lowest_logarithmic_value = minimum or 0.0001 if package_kind == "lsp" else minimum
                        if hints & 0x10 and lowest_logarithmic_value > 0 and maximum > 0:
                            default = math.exp(math.log(lowest_logarithmic_value) * (1 - upper_weight)
                                               + math.log(maximum) * upper_weight)
                        else:
                            default = minimum * (1 - upper_weight) + maximum * upper_weight
                    else:
                        unspecified_default = maximum / 2 if package_kind == "lsp" else 0
                        default = {0x40: minimum, 0x140: maximum, 0x200: 0, 0x240: 1,
                                   0x280: 100, 0x2C0: 440}.get(default_hint, unspecified_default)
                    default = min(max(default, minimum), maximum)
                    control_label = port_name
                    if port_name.endswith("(G)"):
                        minimum, maximum, default = (
                            20 * math.log10(max(gain, 0.000001)) for gain in (minimum, maximum, default))
                        control_label = f"{port_name.removesuffix('(G)')}(dB)"

                    if hints & 0x20 or toggled:
                        minimum, maximum, default = round(minimum), round(maximum), round(default)
                    else:
                        minimum, maximum, default = (round(number, 4) for number in (minimum, maximum, default))
                    if minimum < maximum:
                        controls.append(FilterControl(port_name, control_label, minimum, maximum, default))

            if not audio_inputs or not audio_outputs:
                continue
            original_name = descriptor.name.decode(errors="replace")
            plugin = {"file": filename, "label": label, "ports": (audio_inputs[0], audio_outputs[0]),
                      "original_name": original_name}
            if len(audio_inputs) > 1:
                plugin["stereo_inputs"] = tuple(audio_inputs)
            if len(audio_outputs) > 1:
                plugin["stereo_outputs"] = tuple(audio_outputs)
            title = f"{SWH_TITLES.get(label, original_name)} ({SYSTEM_PACKAGES[package_kind]['source']})"
            discovered.append((title, kind, plugin, controls))

    for title, kind, plugin, controls in sorted(discovered, key=lambda item: item[0].lower()):
        PLUGINS[kind] = plugin
        FILTERS[kind] = (title, controls)


def filtered_name(item_id):
    return f"{FILTERED_NAME_PREFIX}{item_id}"


def capture_name(item_id):
    return f"{CAPTURE_NAME_PREFIX}{item_id}"


def config_path(item_id):
    return CONFIGS / f"{item_id}.conf"


def filter_definition(kind):
    return FILTERS.get(kind, ("Missing filter", []))


def find_filter(chain, filter_id):
    return next((entry for entry in chain if entry["id"] == filter_id), None)


def belongs_to_package(kind, package_kind):
    return kind == package_kind or kind.startswith(f"{package_kind}_")


@functools.cache
def builtin_available(kind):
    if not BUILTINS.get(kind, {}).get("version_dependent"):
        return True
    return any(BUILTINS[kind]["label"].encode() in path.read_bytes()
               for pattern in ("lib*/spa-0.2/filter-graph", "lib*/*/spa-0.2/filter-graph")
               for path in Path("/usr").glob(f"{pattern}/libspa-filter-graph-plugin-builtin.so"))


def plugin_path(kind):
    pattern = SYSTEM_PACKAGES[kind]["file_pattern"] if kind in SYSTEM_PACKAGES else PLUGINS[kind]["file"]
    return next((path for folder in plugin_folders() for path in folder.glob(pattern)), None)


def is_installed(kind):
    return kind in FILTERS and (kind not in PLUGINS or plugin_path(kind) is not None)


def display_format(kind, control):
    if control.name.endswith("(s)") and control.label.endswith("(ms)"):
        scale = 1000
    elif control.name.endswith("Threshold") and control.label.endswith("(%)"):
        scale = 100
    else:
        scale = 1

    displayed_span = (control.maximum - control.minimum) * scale
    from_system_package = kind.startswith(tuple(f"{package_kind}_" for package_kind in SYSTEM_PACKAGES))
    if from_system_package and all(
        isinstance(number, int) for number in (control.minimum, control.maximum, control.default)
    ):
        decimals = 0
    elif displayed_span <= 2:
        decimals = 3
    elif displayed_span <= 20:
        decimals = 2
    elif displayed_span <= 1000:
        decimals = 1
    else:
        decimals = 0
    return scale, decimals


def download_plugin(kind):
    if kind in SYSTEM_PACKAGES:
        for package_manager, (install_arguments, _) in PACKAGE_MANAGERS.items():
            package_name = SYSTEM_PACKAGES[kind]["package_names"].get(package_manager)
            if package_name and shutil.which(package_manager):
                command = ["pkexec", package_manager, *install_arguments, package_name]
                result = subprocess.run(command, capture_output=True, text=True)
                if result.returncode or plugin_path(kind) is None:
                    raise RuntimeError(result.stderr.strip() or "The plugin was not installed.")
                load_system_plugins()
                return
        raise RuntimeError(f"No supported package for this system. Install {PACKAGES[kind][0]} (LADSPA) manually.")
    plugin = PLUGINS[kind]
    if platform.machine() != "x86_64":
        raise RuntimeError("No download for this CPU. Check your distro for a LADSPA package.")
    with urllib.request.urlopen(plugin["url"], timeout=30) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != plugin["sha256"]:
        raise RuntimeError("The download failed verification.")
    if plugin["member"]:
        data = zipfile.ZipFile(io.BytesIO(data)).read(plugin["member"])
    write_file(LOCAL / plugin["file"], data)


def uninstall_plugin(kind):
    if kind not in SYSTEM_PACKAGES:
        (LOCAL / PLUGINS[kind]["file"]).unlink()
        return
    for package_manager, (_, remove_arguments) in PACKAGE_MANAGERS.items():
        package_name = SYSTEM_PACKAGES[kind]["package_names"].get(package_manager)
        if package_name and shutil.which(package_manager):
            command = ["pkexec", package_manager, *remove_arguments, package_name]
            result = subprocess.run(command, capture_output=True, text=True)
            if result.returncode or plugin_path(kind) is not None:
                raise RuntimeError(result.stderr.strip() or "The plugins were not uninstalled.")
            for discovered_kind in [name for name in FILTERS if name.startswith(f"{kind}_")]:
                del FILTERS[discovered_kind], PLUGINS[discovered_kind]
            return
    raise RuntimeError(f"No supported package for this system. Uninstall {PACKAGES[kind][0]} (LADSPA) manually.")


def control_value(control, value):
    return 10 ** (value / 20) if control == "Mult" or control.endswith("(G)") else value


def switch_controls(filter_id, filtered_level):
    return {f"f{filter_id}_switch:Gain 1": filtered_level, f"f{filter_id}_switch:Gain 2": 1 - filtered_level}


def write_config(item_id, source_label, item_filters, is_app):
    nodes, ports, internal_links = [], [], []
    for entry in item_filters:
        kind, name = entry["type"], f"f{entry['id']}"
        if not is_installed(kind):
            if entry["enabled"]:
                raise RuntimeError("A filter plugin is missing. Remove or turn off the missing filter first.")
            continue
        controls = {
            control.name: control_value(control.name, entry["values"].get(control.name, control.default))
            for control in FILTERS[kind][1]
        }
        if kind in PLUGINS:
            plugin = PLUGINS[kind]
            node = {"type": "ladspa", "plugin": str(plugin_path(kind)), "label": plugin["label"]}
            filter_inputs = plugin.get("stereo_inputs", plugin["ports"][:1])
            filter_outputs = plugin.get("stereo_outputs", plugin["ports"][1:])
        else:
            builtin = BUILTINS[kind]
            node = {"type": "builtin", "label": builtin["label"]}
            if "config" in builtin:
                node["config"] = builtin["config"]
            input_port, output_port = builtin.get("ports", ("In", "Out"))
            filter_inputs, filter_outputs = (input_port,), (output_port,)
        filtered_level = 1 if entry["enabled"] else 0
        nodes += [
            {"type": "builtin", "label": "copy", "name": f"{name}_input"},
            {**node, "name": name, "control": controls},
            {"type": "builtin", "label": "mixer", "name": f"{name}_switch",
             "control": {"Gain 1": filtered_level, "Gain 2": 1 - filtered_level}},
        ]
        internal_links += [{"output": f"{name}_input:Out", "input": f"{name}:{port}"} for port in filter_inputs]
        filter_output = f"{name}:{filter_outputs[0]}"
        if len(filter_outputs) > 1:
            nodes.append({"type": "builtin", "label": "mixer", "name": f"{name}_join",
                          "control": {f"Gain {channel}": 1 / len(filter_outputs)
                                      for channel in range(1, len(filter_outputs) + 1)}})
            internal_links += [{"output": f"{name}:{port}", "input": f"{name}_join:In {channel}"}
                               for channel, port in enumerate(filter_outputs, 1)]
            filter_output = f"{name}_join:Out"
        internal_links += [{"output": filter_output, "input": f"{name}_switch:In 1"},
                           {"output": f"{name}_input:Out", "input": f"{name}_switch:In 2"}]
        ports.append((f"{name}_input:In", f"{name}_switch:Out"))
    if not ports:
        nodes.append({"type": "builtin", "label": "copy", "name": "empty_switch"})
        ports.append(("empty_switch:In", "empty_switch:Out"))
    common = {"audio.rate": 48000, "audio.channels": 2 if is_app else 1,
              "audio.position": ["FL", "FR"] if is_app else ["MONO"], "node.autoconnect": False}
    module = {
        "node.description": f"{source_label} (filtered)",
        "filter.graph": {
            "nodes": nodes,
            "links": internal_links + [{"output": previous_ports[1], "input": next_ports[0]}
                                       for previous_ports, next_ports in zip(ports, ports[1:])],
            "inputs": [ports[0][0]], "outputs": [ports[-1][1]],
        },
        "capture.props": {**common, "node.name": capture_name(item_id), "node.passive": not is_app},
        "playback.props": {**common, "node.name": filtered_name(item_id), "node.passive": is_app},
    }
    modules = [{"name": f"libpipewire-module-{name}"} for name in ("protocol-native", "client-node", "adapter")]
    modules.append({"name": "libpipewire-module-filter-chain", "args": module})
    write_file(
        config_path(item_id),
        'context.spa-libs = { audio.convert.* = audioconvert/libspa-audioconvert support.* = support/libspa-support }\n'
        f"context.modules = {json.dumps(modules, indent=2)}\n")


def systemctl(*arguments):
    subprocess.run(["systemctl", "--user", *arguments], check=True, capture_output=True, text=True, timeout=20)


def apply(item_id, source_label, item_filters, is_app):
    """Runs the filters in a user service that outlives PipeMixer and starts at login."""
    service = f"pipemixer-filter@{item_id}.service"
    if not item_filters:
        if config_path(item_id).exists():
            systemctl("disable", "--now", service)
            config_path(item_id).unlink()
        return
    write_config(item_id, source_label, item_filters, is_app)
    unit_text = (
        "[Unit]\nStartLimitIntervalSec=0\nAfter=pipewire.service\nPartOf=pipewire.service\n\n"
        f"[Service]\nExecStart=/usr/bin/env pipewire -c %h/{CONFIGS.relative_to(Path.home())}/%i.conf\n"
        "Restart=on-failure\n\n"
        "[Install]\nWantedBy=pipewire.service\n")
    if not UNIT.exists() or UNIT.read_text() != unit_text:
        write_file(UNIT, unit_text)
        systemctl("daemon-reload")
    if not (UNIT.parent / "pipewire.service.wants" / service).is_symlink():
        systemctl("enable", service)
    systemctl("restart", service)


class FilterController(QObject):
    failed = Signal(str, str)
    values_changed = Signal()
    task_finished = Signal(object, object)

    def __init__(self, manager):
        super().__init__(manager)
        self.manager = manager
        self.store = manager.store
        self.unsaved_item_ids = set()
        self.applying_chains = {}
        self.ramps = {}
        load_system_plugins()

        self.save_timer = manager.create_timer(FILTER_SAVE_DELAY_MILLISECONDS, self.save_configurations)
        self.ramp_timer = manager.create_timer(RAMP_INTERVAL_MILLISECONDS, self.advance_ramps)
        self.task_finished.connect(self.finish_task, Qt.ConnectionType.QueuedConnection)

        self.tasks = queue.Queue()
        self.worker = threading.Thread(target=self.run_tasks, daemon=True)
        self.worker.start()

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

    def add_filter(self, item_id, kind):
        values = {control.name: control.default for control in FILTERS[kind][1]}
        entry = {"id": str(uuid.uuid4()), "type": kind, "enabled": True, "values": values}
        self.set_filters(item_id, [*self.store.items[item_id].get("filters", []), entry])

    def remove_filter(self, item_id, filter_id):
        chain = self.store.items[item_id]["filters"]
        self.set_filters(item_id, [entry for entry in chain if entry["id"] != filter_id])

    def set_filter_enabled(self, item_id, filter_id, enabled):
        chain = self.store.items[item_id]["filters"]
        self.set_filters(
            item_id, [dict(entry, enabled=enabled) if entry["id"] == filter_id else dict(entry) for entry in chain]
        )

    def reset_filter(self, item_id, filter_id):
        chain = [dict(entry) for entry in self.store.items[item_id]["filters"]]
        entry = find_filter(chain, filter_id)
        entry["values"] = {control.name: control.default for control in FILTERS[entry["type"]][1]}
        self.set_filters(item_id, chain)

    def reorder_filters(self, item_id, ordered_filter_ids):
        chain = self.store.items[item_id]["filters"]
        reordered_chain = [find_filter(chain, filter_id) for filter_id in ordered_filter_ids]
        if reordered_chain != chain:
            self.set_filters(item_id, reordered_chain)

    def set_filters(self, item_id, chain):
        item = self.store.items[item_id]
        previous_chain = item.get("filters", [])
        self.store.set_filters(item_id, chain)
        self.manager.reconcile_timer.start()
        self.manager.refresh_ui()
        if self.needs_restart(item_id, previous_chain):
            self.update_service(item_id, item["display_name"], previous_chain)
            return

        for row, (entry, previous_entry) in enumerate(zip(chain, previous_chain)):
            if entry["enabled"] != previous_entry["enabled"]:
                active_ramp = self.ramps.get((item_id, entry["id"], None))
                start_level = active_ramp["value"] if active_ramp else float(previous_entry["enabled"])
                self.ramp_filter(item_id, entry["id"], None, start_level, float(entry["enabled"]), SWITCH_FADE_SECONDS)
            for control, value in list(entry["values"].items()):
                if value != previous_entry["values"].get(control):
                    self.set_filter_value(item_id, row, control, value)

    def service_chain(self, item_id):
        if self.store.has_priority(item_id):
            return [{"id": PRIORITY_GAIN_ID, "type": "gain", "enabled": True, "values": {"Mult": 0}}]
        return self.store.sources.get(item_id, {}).get("filters", [])

    def needs_restart(self, item_id, applied_chain):
        current_chain = self.service_chain(item_id)
        current_filters, applied_filters = (
            [(entry["id"], entry["type"], entry["enabled"] and not is_installed(entry["type"])) for entry in chain]
            for chain in (current_chain, applied_chain)
        )
        return current_filters != applied_filters

    def update_service(self, item_id, display_name, previous_chain):
        if item_id in self.applying_chains:
            return

        chain = copy.deepcopy(self.service_chain(item_id))
        is_app = self.store.items.get(item_id, {}).get("is_app", item_id in self.store.outputs)
        self.applying_chains[item_id] = chain

        def finish(error):
            del self.applying_chains[item_id]
            item = self.store.sources.get(item_id)
            if self.needs_restart(item_id, chain):
                self.update_service(item_id, display_name, chain if error is None else previous_chain)
            elif error is None:
                self.unsaved_item_ids.add(item_id)
                self.save_timer.start()
            else:
                details = str(getattr(error, "stderr", None) or error)
                if item_id in self.store.outputs:
                    self.store.set_priority(item_id, source_ids=[])
                    self.manager.problem.emit(f"Could not change the priority of {display_name}: {details}")
                elif item is None:
                    config_path(item_id).unlink(missing_ok=True)
                    self.manager.problem.emit(f"Could not stop the filters of {display_name}: {details}")
                else:
                    item["filters"] = previous_chain
                    self.store.save_later()
                    self.failed.emit(item_id, details)
                    self.manager.problem.emit(details)
            self.manager.reconcile_timer.start()
            self.manager.refresh_ui()

        self.tasks.put((lambda: apply(item_id, display_name, chain, is_app), finish))

    def sources_using_package(self, package_kind):
        return [
            item_id
            for item_id, item in self.store.sources.items()
            if any(belongs_to_package(entry["type"], package_kind) for entry in item.get("filters", []))
        ]

    def change_package(self, package_kind, on_finished):
        installing = plugin_path(package_kind) is None
        previous_chains = {}
        if not installing:
            for item_id in self.sources_using_package(package_kind):
                chain = previous_chains[item_id] = self.store.sources[item_id]["filters"]
                self.set_filters(
                    item_id, [entry for entry in chain if not belongs_to_package(entry["type"], package_kind)]
                )

        def finish(error):
            if error is not None:
                for item_id, chain in previous_chains.items():
                    if item_id in self.store.sources:
                        self.set_filters(item_id, chain)
            elif installing:
                familiar_kinds = PACKAGES[package_kind][2]
                self.store.set_setting(
                    "enabled_filters", sorted({*self.store.data["enabled_filters"], *familiar_kinds})
                )
                for item_id in self.sources_using_package(package_kind):
                    item = self.store.sources[item_id]
                    self.update_service(item_id, item["display_name"], item["filters"])
            on_finished(error)

        change_plugin = download_plugin if installing else uninstall_plugin
        self.tasks.put((lambda: change_plugin(package_kind), finish))

    def set_filter_value(self, item_id, row, control, value):
        entry = self.store.items[item_id]["filters"][row]
        entry["values"][control] = value
        self.ramps.pop((item_id, entry["id"], control), None)
        self.store.save_later()
        for node_id in self.manager.nodes_named(capture_name(item_id)):
            self.manager.pipewire.set_filter_controls(
                node_id, {f"f{entry['id']}:{control}": control_value(control, value)}
            )
        self.unsaved_item_ids.add(item_id)
        self.save_timer.start()

    def send_values(self, node_id, node_name):
        for item_id, item in self.store.sources.items():
            if node_name == capture_name(item_id):
                for entry in item.get("filters", []):
                    controls = switch_controls(entry["id"], float(entry["enabled"]))
                    for control, value in entry["values"].items():
                        controls[f"f{entry['id']}:{control}"] = control_value(control, value)
                    self.manager.pipewire.set_filter_controls(node_id, controls)

    def ramp_filter(self, item_id, filter_id, control, start_value, target_value, duration_seconds):
        """Moves a filter setting gradually, or the switch of the filter when control is None."""
        self.ramps[item_id, filter_id, control] = {
            "value": start_value,
            "start_value": start_value,
            "target_value": target_value,
            "started_at": time.monotonic(),
            "duration_seconds": duration_seconds,
        }
        self.advance_ramps()

    def advance_ramps(self):
        now = time.monotonic()
        for ramp_key, ramp in list(self.ramps.items()):
            item_id, filter_id, control = ramp_key
            entry = find_filter(self.store.sources.get(item_id, {}).get("filters", []), filter_id)
            if entry is None:
                del self.ramps[ramp_key]
                continue

            elapsed_seconds = now - ramp["started_at"]
            finished = elapsed_seconds >= ramp["duration_seconds"]
            if finished:
                ramp["value"] = ramp["target_value"]
            else:
                progress = elapsed_seconds / ramp["duration_seconds"]
                ramp["value"] = ramp["start_value"] + (ramp["target_value"] - ramp["start_value"]) * progress

            if control is None:
                controls = switch_controls(filter_id, ramp["value"])
            else:
                entry["values"][control] = ramp["value"]
                controls = {f"f{filter_id}:{control}": control_value(control, ramp["value"])}
            for node_id in self.manager.nodes_named(capture_name(item_id)):
                self.manager.pipewire.set_filter_controls(node_id, controls)

            if finished:
                del self.ramps[ramp_key]
                self.store.save_later()
                self.unsaved_item_ids.add(item_id)
                self.save_timer.start()
                self.manager.refresh_ui()

        self.values_changed.emit()
        if self.ramps:
            self.ramp_timer.start()

    def save_configurations(self):
        for item_id in self.unsaved_item_ids:
            if item_id in self.store.sources and self.store.has_filters(item_id):
                item = self.store.sources[item_id]
                try:
                    write_config(item_id, item["display_name"], item["filters"], item.get("is_app", False))
                except (OSError, RuntimeError) as error:
                    self.manager.problem.emit(str(error))
        self.unsaved_item_ids.clear()

    def close(self):
        for ramp in self.ramps.values():
            ramp["duration_seconds"] = 0
        self.advance_ramps()
        self.save_timer.stop()
        self.tasks.put(None)
        self.worker.join(WORKER_CLOSE_TIMEOUT_SECONDS)
        for item_id, applied_chain in self.applying_chains.items():
            if self.needs_restart(item_id, applied_chain) and not self.worker.is_alive():
                item = self.store.items.get(item_id, {})
                is_app = item.get("is_app", item_id in self.store.outputs)
                try:
                    apply(item_id, item.get("display_name", ""), self.service_chain(item_id), is_app)
                except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                    print(f"Could not update the filters: {error}")
        self.unsaved_item_ids.update(self.applying_chains)
        self.applying_chains.clear()
        self.save_configurations()