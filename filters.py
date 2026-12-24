import hashlib, io, json, os, platform, re, shutil, subprocess, urllib.request, zipfile
from pathlib import Path

# kind: the LADSPA plugins. Those without a url are installed as a system package. "member" is the path inside a zip.
PLUGINS = {
    "rnnoise": {
        "file": "librnnoise_ladspa.so", "label": "noise_suppressor_mono", "ports": ("Input", "Output"),
        "url": "https://github.com/werman/noise-suppression-for-voice/releases/download/v1.22/linux-rnnoise.zip",
        "sha256": "df97df45a4ce81709ec20db75d3f771e4fcad33c5b863d1c29a87e9a49f186aa", "member": "linux-rnnoise/ladspa/librnnoise_ladspa.so",
        "prompt": "Download RNNoise noise suppression from its GitHub page?\nGPL-3.0, installed for your user only.",
    },
    "deepfilter": {
        "file": "libdeep_filter_ladspa.so", "label": "deep_filter_mono", "ports": ("Audio In", "Audio Out"),
        "url": "https://github.com/Rikorose/DeepFilterNet/releases/download/v0.5.6/"
               "libdeep_filter_ladspa-0.5.6-x86_64-unknown-linux-gnu.so",
        "sha256": "2ca3205c2911d389604a826a240e745597d50252b5cab81c8248252b335e2236", "member": None,
        "prompt": "Download DeepFilterNet noise suppression (53 MB) from its GitHub page?\n"
                  "MIT or Apache-2.0, installed for your user only. It uses more CPU than RNNoise.",
    },
}
SWH_PROMPT = ("Install the SWH LADSPA plugins for this filter from your distro's repositories?\n"
              "GPL, installed for all users. It asks for your password.")
for kind, filename, label, extra in (
    ("swhgate", "gate_1410.so", "gate", {"fixed_controls": {
        "LF key filter (Hz)": 20, "HF key filter (Hz)": 20000,
        "Output select (-1 = key listen, 0 = gate, 1 = bypass)": 0}}),
    ("compressor", "sc4m_1916.so", "sc4m", {"fixed_controls": {"RMS/peak": 0}}),
    ("limiter", "fast_lookahead_limiter_1913.so", "fastLookaheadLimiter", {
        "stereo_inputs": ("Input 1", "Input 2"), "stereo_outputs": ("Output 1", "Output 2")}),
    ("equalizer", "mbeq_1197.so", "mbeq", {}),
    ("parametric", "single_para_1203.so", "singlePara", {}),
    ("reverb", "gverb_1216.so", "gverb", {"stereo_outputs": ("Left output", "Right output")}),
    ("pitch", "pitch_scale_1193.so", "pitchScale", {}),
):
    PLUGINS[kind] = {"file": filename, "label": label, "ports": ("Input", "Output"), "url": None,
                     "prompt": SWH_PROMPT, **extra}
LOCAL = Path.home() / ".local/share/pipemixer/plugins"
CONFIGS = Path.home() / ".config/pipemixer/filters"
UNIT = Path.home() / ".config/systemd/user/pipemixer-filter@.service"

# type: (title, [(control, label, minimum, maximum, default)])
FILTERS = {
    "rnnoise": ("Noise suppression (RNNoise)", [("VAD Threshold (%)", "Voice threshold (%)", 0, 99, 85)]),
    "deepfilter": ("Noise suppression (DeepFilterNet)", [
        ("Attenuation Limit (dB)", "Max reduction (dB)", 0, 100, 60)]),
    "gain": ("Gain", [("Mult", "Gain (dB)", -30, 30, 0)]),
    "highpass": ("High-pass", [("Freq", "Cutoff (Hz)", 20, 500, 80)]),
    "noisegate": ("Noise gate", [
        ("Open Threshold", "Open threshold (%)", 0, 0.2, 0.04), ("Close Threshold", "Close threshold (%)", 0, 0.2, 0.03),
        ("Attack (s)", "Attack (ms)", 0, 0.5, 0.005), ("Hold (s)", "Hold (ms)", 0, 1, 0.05),
        ("Release (s)", "Release (ms)", 0, 1, 0.01)]),
    "swhgate": ("Noise gate", [
        ("Threshold (dB)", "Threshold (dB)", -70, 0, -40), ("Attack (ms)", "Attack (ms)", 0.1, 500, 5),
        ("Hold (ms)", "Hold (ms)", 2, 1000, 50), ("Decay (ms)", "Release (ms)", 2, 1000, 100),
        ("Range (dB)", "Reduction when closed (dB)", -90, 0, -90)]),
    "compressor": ("Compressor", [
        ("Threshold level (dB)", "Threshold (dB)", -30, 0, -18), ("Ratio (1:n)", "Ratio (1:n)", 1, 20, 3),
        ("Attack time (ms)", "Attack (ms)", 1.5, 400, 10), ("Release time (ms)", "Release (ms)", 2, 800, 150),
        ("Knee radius (dB)", "Knee (dB)", 1, 10, 3), ("Makeup gain (dB)", "Makeup gain (dB)", 0, 24, 0)]),
    "limiter": ("Limiter", [
        ("Input gain (dB)", "Input gain (dB)", -20, 20, 0), ("Limit (dB)", "Limit (dB)", -20, 0, -1),
        ("Release time (s)", "Release (ms)", 0.01, 2, 0.2)]),
    "equalizer": ("Equalizer (15 bands)", [
        ("50Hz gain (low shelving)", "50 Hz (dB)", -24, 12, 0),
        *((f"{frequency}Hz gain", f"{frequency} Hz (dB)", -24, 12, 0) for frequency in (
            100, 156, 220, 311, 440, 622, 880, 1250, 1750, 2500, 3500, 5000, 10000, 20000))]),
    "parametric": ("Parametric EQ band", [
        ("Frequency (Hz)", "Frequency (Hz)", 20, 16000, 1000), ("Gain (dB)", "Gain (dB)", -24, 12, 0),
        ("Bandwidth (octaves)", "Width (octaves)", 0.1, 4, 1)]),
    "reverb": ("Reverb", [
        ("Roomsize (m)", "Room size (m)", 1, 300, 30), ("Reverb time (s)", "Reverb time (ms)", 0.1, 10, 2),
        ("Damping", "Damping", 0, 1, 0.5), ("Input bandwidth", "Input bandwidth", 0, 1, 0.75),
        ("Dry signal level (dB)", "Dry level (dB)", -70, 0, 0),
        ("Early reflection level (dB)", "Early reflections (dB)", -70, 0, -20),
        ("Tail level (dB)", "Tail level (dB)", -70, 0, -25)]),
    "pitch": ("Pitch shift", [("Pitch co-efficient", "Pitch multiplier", 0.5, 2, 1)]),
}


def filtered_name(item_id):
    return f"pipemixer_filter_{item_id}"


def supported():
    try:
        text = subprocess.run(["wireplumber", "--version"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    version = re.search(r"libwireplumber (\d+)\.(\d+)", text)
    return bool(version) and tuple(map(int, version.groups())) >= (0, 5)


def gate_available():
    return any(b"noisegate" in path.read_bytes()
               for path in Path("/usr").glob("lib*/**/libspa-filter-graph-plugin-builtin.so"))


def plugin_path(kind):
    filename = PLUGINS[kind]["file"]
    folders = [Path(p) for p in os.environ.get("LADSPA_PATH", "").split(":") if p]
    folders += [Path("/usr/lib/ladspa"), Path("/usr/lib64/ladspa"), Path("/usr/local/lib/ladspa")]
    folders += [*Path("/usr/lib").glob("*/ladspa"), LOCAL]
    return next((folder / filename for folder in folders if (folder / filename).is_file()), None)


def download_plugin(kind):
    plugin = PLUGINS[kind]
    if plugin["url"] is None:
        for command in (
            ("apt-get", "install", "-y", "swh-plugins"),
            ("dnf", "install", "-y", "ladspa-swh-plugins"),
            ("pacman", "-S", "--noconfirm", "--needed", "swh-plugins"),
        ):
            if shutil.which(command[0]):
                result = subprocess.run(["pkexec", *command], capture_output=True, text=True)
                if result.returncode or plugin_path(kind) is None:
                    raise RuntimeError(result.stderr.strip() or "The plugin was not installed.")
                return
        raise RuntimeError("No supported package manager. Install the SWH LADSPA plugins manually.")
    if platform.machine() != "x86_64":
        raise RuntimeError("No download for this CPU. Check your distro for a LADSPA package.")
    with urllib.request.urlopen(plugin["url"], timeout=30) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != plugin["sha256"]:
        raise RuntimeError("The download failed verification.")
    if plugin["member"]:
        data = zipfile.ZipFile(io.BytesIO(data)).read(plugin["member"])
    LOCAL.mkdir(parents=True, exist_ok=True)
    (LOCAL / plugin["file"]).write_bytes(data)


def control_value(control, value):
    return 10 ** (value / 20) if control == "Mult" else value


def write_config(item_id, mic_name, mic_label, chain, smart):
    nodes, ports, internal_links = [], [], []
    for index, entry in enumerate(chain):
        kind, name = entry["type"], f"f{index}"
        controls = {c: control_value(c, entry["values"][c]) for c, *_ in FILTERS[kind][1]}
        if kind in PLUGINS:
            plugin, path = PLUGINS[kind], plugin_path(kind)
            if path is None:
                raise RuntimeError("A filter plugin is missing.")
            node = {"type": "ladspa", "plugin": str(path), "label": plugin["label"]}
            controls = {**plugin.get("fixed_controls", {}), **controls}
            input_port, output_port = (f"{name}:{port}" for port in plugin["ports"])
            if "stereo_inputs" in plugin:
                nodes.append({"type": "builtin", "label": "copy", "name": f"{name}_split"})
                internal_links += [{"output": f"{name}_split:Out", "input": f"{name}:{port}"}
                                   for port in plugin["stereo_inputs"]]
                input_port = f"{name}_split:In"
            if "stereo_outputs" in plugin:
                nodes.append({"type": "builtin", "label": "mixer", "name": f"{name}_join",
                              "control": {"Gain 1": 0.5, "Gain 2": 0.5}})
                internal_links += [{"output": f"{name}:{port}", "input": f"{name}_join:In {channel}"}
                                   for channel, port in enumerate(plugin["stereo_outputs"], 1)]
                output_port = f"{name}_join:Out"
            ports.append((input_port, output_port))
        else:
            label = {"gain": "linear", "highpass": "bq_highpass", "noisegate": "noisegate"}[kind]
            node = {"type": "builtin", "label": label}
            ports.append((f"{name}:In", f"{name}:Out"))
        nodes.append({**node, "name": name, "control": controls})
    common = {"audio.rate": 48000, "audio.channels": 1, "audio.position": ["MONO"]}
    module = {
        "node.description": f"{mic_label} (filtered)",
        "filter.graph": {
            "nodes": nodes,
            "links": internal_links + [{"output": a[1], "input": b[0]} for a, b in zip(ports, ports[1:])],
            "inputs": [ports[0][0]], "outputs": [ports[-1][1]],
        },
        "capture.props": {**common, "node.name": f"pipemixer_capture_{item_id}", "node.passive": True},
        "playback.props": {
            **common, "node.name": filtered_name(item_id),
        },
    }
    if smart:
        # WirePlumber 0.5 routes every app that uses the mic through the filter
        module["playback.props"].update({
            "media.class": "Audio/Source", "filter.smart": True, "filter.smart.name": filtered_name(item_id),
            "filter.smart.target": {"node.name": mic_name},
        })
    else:
        # Plain streams that apps cannot pick; PipeMixer makes the links itself
        module["capture.props"]["node.autoconnect"] = False
        module["playback.props"]["node.autoconnect"] = False
    modules = [{"name": f"libpipewire-module-{n}"} for n in ("protocol-native", "client-node", "adapter")]
    modules.append({"name": "libpipewire-module-filter-chain", "args": module})
    CONFIGS.mkdir(parents=True, exist_ok=True)
    (CONFIGS / f"{item_id}.conf").write_text(
        'context.spa-libs = { audio.convert.* = audioconvert/libspa-audioconvert support.* = support/libspa-support }\n'
        f"context.modules = {json.dumps(modules, indent=2)}\n")


def systemctl(*arguments):
    subprocess.run(["systemctl", "--user", *arguments], check=True, capture_output=True, text=True, timeout=20)


def apply(item_id, mic_name, mic_label, filters, smart):
    """Runs the enabled filters in a user service that outlives PipeMixer and starts at login."""
    service = f"pipemixer-filter@{item_id}.service"
    chain = [entry for entry in filters if entry["enabled"]]
    if not chain:
        if (CONFIGS / f"{item_id}.conf").exists():
            systemctl("disable", "--now", service)
            (CONFIGS / f"{item_id}.conf").unlink()
        return
    write_config(item_id, mic_name, mic_label, chain, smart and supported())
    UNIT.parent.mkdir(parents=True, exist_ok=True)
    UNIT.write_text(
        "[Unit]\nStartLimitIntervalSec=0\nAfter=pipewire.service\nPartOf=pipewire.service\n\n"
        "[Service]\nExecStart=/usr/bin/env pipewire -c %h/.config/pipemixer/filters/%i.conf\nRestart=on-failure\n\n"
        "[Install]\nWantedBy=pipewire.service\n")
    systemctl("daemon-reload")
    systemctl("enable", service)
    systemctl("restart", service)