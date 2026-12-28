import copy, functools, hashlib, io, json, platform, queue, re, shutil, subprocess, sys, threading, time, uuid
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal

from filter_tables import BUILTINS, FILTERS, PACKAGE_MANAGERS, PACKAGES, PLUGINS, SYSTEM_PACKAGES, FilterControl
from plugin_scan import LOCAL, SCAN_ARGUMENT, find_system_libraries, plugin_folders
from store import CONFIG_DIRECTORY, write_file

CONFIGS = CONFIG_DIRECTORY / "filters"
UNIT = Path.home() / ".config/systemd/user/pipemixer-filter@.service"
CAPTURE_NAME_PREFIX = "pipemixer_capture_"
FILTERED_NAME_PREFIX = "pipemixer_filter_"
PRIORITY_GAIN_ID = "priority"
FILTER_SAVE_DELAY_MILLISECONDS = 500
RAMP_INTERVAL_MILLISECONDS = 20
SWITCH_FADE_SECONDS = 0.1
WORKER_CLOSE_TIMEOUT_SECONDS = 10
SCAN_TIMEOUT_SECONDS = 30


def load_system_plugins():
    if not find_system_libraries():
        return

    command = [sys.executable]
    if not getattr(sys, "frozen", False):
        command.append(str(Path(__file__).resolve().with_name("main.py")))
    try:
        scan = subprocess.run(
            [*command, SCAN_ARGUMENT], check=True, capture_output=True, text=True, timeout=SCAN_TIMEOUT_SECONDS
        )
        discovered = json.loads(scan.stdout.splitlines()[-1])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError) as error:
        print(f"Could not read the installed filter plugins: {error}")
        return

    for title, kind, plugin, controls in sorted(discovered, key=lambda item: item[0].lower()):
        PLUGINS[kind] = plugin
        FILTERS[kind] = (
            title, [FilterControl(sys.intern(name), sys.intern(label), *limits) for name, label, *limits in controls]
        )


def filtered_name(item_id):
    return f"{FILTERED_NAME_PREFIX}{item_id}"


def capture_name(item_id):
    return f"{CAPTURE_NAME_PREFIX}{item_id}"


def config_path(item_id):
    return CONFIGS / f"{item_id}.conf"


def filter_definition(kind):
    return FILTERS.get(kind, ("Missing filter", []))


def filter_title(entry):
    return entry.get("name") or filter_definition(entry["type"])[0]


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


def number_text(number):
    return f"{number:.7f}".rstrip("0").rstrip(".")


def filters_to_text(chain):
    blocks = []
    for entry in chain:
        if entry["type"] not in FILTERS:
            continue
        title, controls = FILTERS[entry["type"]]
        if entry.get("name"):
            title = f'{title} "{entry["name"]}"'
        lines = [title if entry["enabled"] else f"{title} [off]"]
        for control in controls:
            scale, _ = display_format(entry["type"], control)
            value = entry["values"].get(control.name, control.default)
            lines.append(f"{control.label}: {number_text(value * scale)}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def filters_from_text(text, untitled_kind=None):
    """Reads what filters_to_text writes, and also returns the lines that it could not use.

    Settings without a filter name above them belong to a filter of the untitled kind."""
    kinds_by_title = {
        title.casefold(): kind
        for kind, (title, _) in list(FILTERS.items())
        if is_installed(kind) and builtin_available(kind)
    }
    entries = []
    ignored_lines = []
    controls_by_label = {}
    if untitled_kind is not None:
        title, controls = FILTERS[untitled_kind]
        kinds_by_title[title.casefold()] = untitled_kind
        controls_by_label = {control.label.strip().casefold(): control for control in controls}
        entries.append({"id": str(uuid.uuid4()), "type": untitled_kind, "enabled": True, "values": {}})
    for line in text.replace("**", "").replace("\u2212", "-").splitlines():
        line = re.sub(r"^[\s*#`>\u2022-]+|[\s*`]+$", "", line)
        if not line:
            continue

        title = line.removesuffix("[off]").strip()
        kind, name = kinds_by_title.get(title.casefold()), ""
        named_title = re.fullmatch(r'(.+?) "(.+)"', title)
        if kind is None and named_title is not None:
            kind, name = kinds_by_title.get(named_title[1].casefold()), named_title[2]
        if kind is not None:
            controls = FILTERS[kind][1]
            controls_by_label = {control.label.strip().casefold(): control for control in controls}
            entries.append({
                "id": str(uuid.uuid4()),
                "type": kind,
                "name": name,
                "enabled": not line.endswith("[off]"),
                "values": {},
            })
            continue

        label, _, value_text = line.rpartition(":")
        control = controls_by_label.get(label.strip().casefold())
        number_match = re.fullmatch(r"\s*([-+]?\d+(?:\.\d+)?)\s*[A-Za-z%]*", value_text)
        if control is None or number_match is None:
            ignored_lines.append(line)
            is_untitled = untitled_kind is not None and len(entries) == 1
            if control is None and number_match is None and not is_untitled:
                controls_by_label = {}
            continue

        scale, _ = display_format(entries[-1]["type"], control)
        value = round(float(number_match[1]) / scale, 7)
        entries[-1]["values"][control.name] = min(max(value, control.minimum), control.maximum)
    return entries, ignored_lines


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
    import urllib.request
    import zipfile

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
        self.histories = {}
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

    def insert_filters(self, item_id, position, entries):
        for entry in entries:
            default_values = {control.name: control.default for control in FILTERS[entry["type"]][1]}
            entry["values"] = {**default_values, **entry["values"]}
        chain = self.store.items[item_id]["filters"]
        self.set_filters(item_id, [*chain[:position], *entries, *chain[position:]])

    def remove_filters(self, item_id, filter_ids):
        chain = self.store.items[item_id]["filters"]
        self.set_filters(item_id, [entry for entry in chain if entry["id"] not in filter_ids])

    def rename_filter(self, item_id, filter_id, name):
        chain = self.store.items[item_id]["filters"]
        self.set_filters(
            item_id, [dict(entry, name=name) if entry["id"] == filter_id else dict(entry) for entry in chain]
        )

    def set_filter_enabled(self, item_id, filter_id, enabled):
        chain = self.store.items[item_id]["filters"]
        self.set_filters(
            item_id, [dict(entry, enabled=enabled) if entry["id"] == filter_id else dict(entry) for entry in chain]
        )

    def toggle_all_filters(self, item_id):
        item = self.store.items[item_id]
        chain = item["filters"]
        active_filter_ids = [entry["id"] for entry in chain if entry["enabled"]]
        if active_filter_ids:
            item["paused_filter_ids"] = active_filter_ids
            wanted_filter_ids = []
        else:
            available_filter_ids = [entry["id"] for entry in chain if is_installed(entry["type"])]
            paused_filter_ids = item.pop("paused_filter_ids", [])
            wanted_filter_ids = [
                filter_id for filter_id in available_filter_ids if filter_id in paused_filter_ids
            ] or available_filter_ids
        self.set_filters(item_id, [dict(entry, enabled=entry["id"] in wanted_filter_ids) for entry in chain])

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
            for control in filter_definition(entry["type"])[1]:
                value = entry["values"].get(control.name, control.default)
                if value != previous_entry["values"].get(control.name, control.default):
                    self.set_filter_value(item_id, row, control.name, value)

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