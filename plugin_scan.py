import ctypes
import itertools
import json
import math
import os
import sys
from fnmatch import fnmatchcase
from pathlib import Path

from filter_tables import SWH_TITLES, SYSTEM_PACKAGES, UNSUPPORTED_FILTERS, FilterControl

SCAN_ARGUMENT = "--scan-plugins"
LOCAL = Path.home() / ".local/share/pipemixer/plugins"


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


def find_system_libraries():
    libraries = {}
    for package_kind, package in SYSTEM_PACKAGES.items():
        for folder in plugin_folders():
            for path in folder.glob(package["file_pattern"]):
                libraries.setdefault(path.name, (package_kind, path))
    return libraries


def scan_plugins():
    discovered = []
    for filename, (package_kind, path) in find_system_libraries().items():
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

    return discovered


def print_plugins():
    sys.stdout.write(f"\n{json.dumps(scan_plugins())}\n")
    sys.stdout.flush()
    os._exit(0)
