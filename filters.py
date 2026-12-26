import ctypes, functools, hashlib, io, itertools, json, math, os, platform, shutil, subprocess, urllib.request, zipfile
from pathlib import Path

from store import CONFIG_DIRECTORY, write_file

PLUGINS = {
    "rnnoise": {
        "file": "librnnoise_ladspa.so", "label": "noise_suppressor_mono", "ports": ("Input", "Output"),
        "url": "https://github.com/werman/noise-suppression-for-voice/releases/download/v1.22/linux-rnnoise.zip",
        "sha256": "df97df45a4ce81709ec20db75d3f771e4fcad33c5b863d1c29a87e9a49f186aa", "member": "linux-rnnoise/ladspa/librnnoise_ladspa.so",
    },
    "deepfilter": {
        "file": "libdeep_filter_ladspa.so", "label": "deep_filter_mono", "ports": ("Audio In", "Audio Out"),
        "url": "https://github.com/Rikorose/DeepFilterNet/releases/download/v0.5.6/"
               "libdeep_filter_ladspa-0.5.6-x86_64-unknown-linux-gnu.so",
        "sha256": "2ca3205c2911d389604a826a240e745597d50252b5cab81c8248252b335e2236", "member": None,
    },
}
BUILTINS = {
    "gain": {"label": "linear"},
    "highpass": {"label": "bq_highpass"},
    "lowpass": {"label": "bq_lowpass"},
    "bandpass": {"label": "bq_bandpass"},
    "lowshelf": {"label": "bq_lowshelf"},
    "highshelf": {"label": "bq_highshelf"},
    "peaking": {"label": "bq_peaking"},
    "notch": {"label": "bq_notch"},
    "noisegate": {"label": "noisegate", "version_dependent": True},
    "delay": {"label": "delay", "config": {"max-delay": 1}},
    "dcblock": {"label": "dcblock", "ports": ("In 1", "Out 1"), "version_dependent": True},
    "zeroramp": {"label": "zeroramp", "version_dependent": True},
    "clamp": {"label": "clamp"},
}
SWH_FILE_PATTERN = "*_[0-9][0-9][0-9][0-9].so"
PACKAGES = {
    "rnnoise": ("RNNoise", "Light noise suppression for voice. GPL-3.0, installed for your user only.",
                ("rnnoise",)),
    "deepfilter": ("DeepFilterNet", "Stronger noise suppression that uses more CPU. 53 MB, MIT or Apache-2.0, "
                   "installed for your user only.", ("deepfilter",)),
    "swh": ("SWH plugins", "A large collection of effects: dynamics, EQ, reverb, delay, distortion and more. "
            "GPL, installed for all users, asks for your password.",
            ("swh_gate", "swh_sc4m", "swh_fastLookaheadLimiter", "swh_mbeq", "swh_singlePara", "swh_gverb",
             "swh_pitchScale")),
}
LOCAL = Path.home() / ".local/share/pipemixer/plugins"
CONFIGS = CONFIG_DIRECTORY / "filters"
UNIT = Path.home() / ".config/systemd/user/pipemixer-filter@.service"
CAPTURE_NAME_PREFIX = "pipemixer_capture_"
FILTERED_NAME_PREFIX = "pipemixer_filter_"
SOUND_NAME_PREFIX = "pipemixer_sound_"

FILTERS = {
    "rnnoise": ("Noise suppression (RNNoise)", [("VAD Threshold (%)", "Voice threshold (%)", 0, 99, 85)]),
    "deepfilter": ("Noise suppression (DeepFilterNet)", [
        ("Attenuation Limit (dB)", "Max reduction (dB)", 0, 100, 60)]),
    "gain": ("Gain (PipeWire)", [("Mult", "Gain (dB)", -60, 30, 0)]),
    "highpass": ("High-pass (PipeWire)", [
        ("Freq", "Cutoff (Hz)", 20, 500, 80), ("Q", "Q", 0.1, 10, 0.71)]),
    "lowpass": ("Low-pass (PipeWire)", [
        ("Freq", "Cutoff (Hz)", 1000, 20000, 12000), ("Q", "Q", 0.1, 10, 0.71)]),
    "bandpass": ("Band-pass (PipeWire)", [
        ("Freq", "Center (Hz)", 100, 8000, 1000), ("Q", "Q", 0.1, 10, 0.71)]),
    "lowshelf": ("Low shelf (PipeWire)", [
        ("Freq", "Frequency (Hz)", 20, 1000, 150), ("Gain", "Gain (dB)", -24, 24, 0), ("Q", "Q", 0.1, 10, 0.71)]),
    "highshelf": ("High shelf (PipeWire)", [
        ("Freq", "Frequency (Hz)", 1000, 16000, 6000), ("Gain", "Gain (dB)", -24, 24, 0), ("Q", "Q", 0.1, 10, 0.71)]),
    "peaking": ("Peaking EQ (PipeWire)", [
        ("Freq", "Center (Hz)", 20, 20000, 1000), ("Gain", "Gain (dB)", -24, 24, 0), ("Q", "Q", 0.1, 10, 1)]),
    "notch": ("Notch (PipeWire)", [
        ("Freq", "Center (Hz)", 20, 16000, 50), ("Q", "Q", 1, 50, 10)]),
    "delay": ("Delay (PipeWire)", [("Delay (s)", "Delay (ms)", 0, 1, 0.1)]),
    "dcblock": ("DC blocker (PipeWire)", [("R", "Bass kept (R)", 0.9, 0.999, 0.995)]),
    "zeroramp": ("Click smoothing (PipeWire)", [
        ("Gap (s)", "Shortest silence (ms)", 0.0001, 0.02, 0.000666),
        ("Duration (s)", "Fade (ms)", 0.0001, 0.02, 0.000666)]),
    "clamp": ("Hard clip (PipeWire)", [
        ("Min", "Negative limit", -1, 0, -0.9), ("Max", "Positive limit", 0, 1, 0.9)]),
    "noisegate": ("Noise gate (PipeWire)", [
        ("Open Threshold", "Open threshold (%)", 0, 0.2, 0.04), ("Close Threshold", "Close threshold (%)", 0, 0.2, 0.03),
        ("Attack (s)", "Attack (ms)", 0, 0.5, 0.005), ("Hold (s)", "Hold (ms)", 0, 1, 0.05),
        ("Release (s)", "Release (ms)", 0, 1, 0.01)]),
}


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


def load_swh_plugins():
    library_paths = {}
    for folder in plugin_folders():
        for path in folder.glob(SWH_FILE_PATTERN):
            library_paths.setdefault(path.name, path)

    discovered = []
    for filename, path in library_paths.items():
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
                        if hints & 0x10 and minimum > 0 and maximum > 0:
                            default = math.exp(
                                math.log(minimum) * (1 - upper_weight) + math.log(maximum) * upper_weight)
                        else:
                            default = minimum * (1 - upper_weight) + maximum * upper_weight
                    else:
                        default = {0x40: minimum, 0x140: maximum, 0x200: 0, 0x240: 1,
                                   0x280: 100, 0x2C0: 440}.get(default_hint, 0)
                    default = min(max(default, minimum), maximum)

                    if hints & 0x20 or toggled:
                        minimum, maximum, default = round(minimum), round(maximum), round(default)
                    else:
                        minimum, maximum, default = (round(number, 4) for number in (minimum, maximum, default))
                    controls.append((port_name, port_name, minimum, maximum, default))

            if not audio_inputs or not audio_outputs:
                continue
            plugin = {"file": filename, "label": label, "ports": (audio_inputs[0], audio_outputs[0])}
            if len(audio_inputs) > 1:
                plugin["stereo_inputs"] = tuple(audio_inputs)
            if len(audio_outputs) > 1:
                plugin["stereo_outputs"] = tuple(audio_outputs)
            discovered.append((descriptor.name.decode(errors="replace"), f"swh_{label}", plugin, controls))

    for title, kind, plugin, controls in sorted(discovered, key=lambda item: item[0].lower()):
        PLUGINS[kind] = plugin
        FILTERS[kind] = (f"{title} (SWH)", controls)


load_swh_plugins()


def filtered_name(item_id):
    return f"{FILTERED_NAME_PREFIX}{item_id}"


def capture_name(item_id):
    return f"{CAPTURE_NAME_PREFIX}{item_id}"


def config_path(item_id):
    return CONFIGS / f"{item_id}.conf"


def filter_definition(kind):
    return FILTERS.get(kind, ("Missing filter", []))


@functools.cache
def builtin_available(kind):
    if not BUILTINS.get(kind, {}).get("version_dependent"):
        return True
    return any(BUILTINS[kind]["label"].encode() in path.read_bytes()
               for pattern in ("lib*/spa-0.2/filter-graph", "lib*/*/spa-0.2/filter-graph")
               for path in Path("/usr").glob(f"{pattern}/libspa-filter-graph-plugin-builtin.so"))


def plugin_path(kind):
    pattern = SWH_FILE_PATTERN if kind == "swh" else PLUGINS[kind]["file"]
    return next((path for folder in plugin_folders() for path in folder.glob(pattern)), None)


def is_installed(kind):
    return kind in FILTERS and (kind not in PLUGINS or plugin_path(kind) is not None)


def display_format(kind, control_definition):
    control, label, low, high, default = control_definition
    if control.endswith("(s)") and label.endswith("(ms)"):
        scale = 1000
    elif control.endswith("Threshold") and label.endswith("(%)"):
        scale = 100
    else:
        scale = 1

    displayed_span = (high - low) * scale
    if kind.startswith("swh_") and all(isinstance(bound, int) for bound in (low, high, default)):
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
    if kind == "swh":
        for command in (
            ("apt-get", "install", "-y", "swh-plugins"),
            ("dnf", "install", "-y", "ladspa-swh-plugins"),
            ("pacman", "-S", "--noconfirm", "--needed", "swh-plugins"),
        ):
            if shutil.which(command[0]):
                result = subprocess.run(["pkexec", *command], capture_output=True, text=True)
                if result.returncode or plugin_path(kind) is None:
                    raise RuntimeError(result.stderr.strip() or "The plugin was not installed.")
                load_swh_plugins()
                return
        raise RuntimeError("No supported package manager. Install the SWH LADSPA plugins manually.")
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
    if kind != "swh":
        (LOCAL / PLUGINS[kind]["file"]).unlink()
        return
    for command in (
        ("apt-get", "remove", "-y", "swh-plugins"),
        ("dnf", "remove", "-y", "ladspa-swh-plugins"),
        ("pacman", "-R", "--noconfirm", "swh-plugins"),
    ):
        if shutil.which(command[0]):
            result = subprocess.run(["pkexec", *command], capture_output=True, text=True)
            if result.returncode or plugin_path(kind) is not None:
                raise RuntimeError(result.stderr.strip() or "The plugins were not uninstalled.")
            for discovered_kind in [name for name in FILTERS if name.startswith("swh_")]:
                del FILTERS[discovered_kind], PLUGINS[discovered_kind]
            return
    raise RuntimeError("No supported package manager. Uninstall the SWH LADSPA plugins manually.")


def control_value(control, value):
    return 10 ** (value / 20) if control == "Mult" else value


def switch_controls(filter_id, filtered_level):
    return {f"f{filter_id}_switch:Gain 1": filtered_level, f"f{filter_id}_switch:Gain 2": 1 - filtered_level}


def uses_switches(item_id):
    path = config_path(item_id)
    return path.exists() and "_switch" in path.read_text()


def write_config(item_id, source_label, item_filters, is_app):
    nodes, ports, internal_links = [], [], []
    for entry in item_filters:
        kind, name = entry["type"], f"f{entry['id']}"
        if not is_installed(kind):
            if entry["enabled"]:
                raise RuntimeError("A filter plugin is missing. Remove or turn off the missing filter first.")
            continue
        controls = {
            control: control_value(control, entry["values"].get(control, default))
            for control, _, _, _, default in FILTERS[kind][1]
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