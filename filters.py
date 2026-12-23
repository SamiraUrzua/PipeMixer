import hashlib, io, json, os, platform, re, subprocess, urllib.request, zipfile
from pathlib import Path

# kind: the LADSPA plugins that are downloaded on request. "member" is the path inside a zip.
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
    nodes, ports = [], []
    for index, entry in enumerate(chain):
        kind, name = entry["type"], f"f{index}"
        controls = {c: control_value(c, entry["values"][c]) for c, *_ in FILTERS[kind][1]}
        if kind in PLUGINS:
            plugin, path = PLUGINS[kind], plugin_path(kind)
            if path is None:
                raise RuntimeError("A noise suppression plugin is missing.")
            node = {"type": "ladspa", "plugin": str(path), "label": plugin["label"]}
            ports.append(tuple(f"{name}:{port}" for port in plugin["ports"]))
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
            "links": [{"output": a[1], "input": b[0]} for a, b in zip(ports, ports[1:])],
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