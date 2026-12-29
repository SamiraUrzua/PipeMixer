import contextlib
import ctypes
import itertools
import os
import re
import struct
import threading
from ctypes import CFUNCTYPE, POINTER, Structure, byref, c_char_p, c_int, c_size_t, c_uint32, c_uint64, c_void_p

import numpy
import pulsectl

NODE_INTERFACE_TYPE = b"PipeWire:Interface:Node"
PORT_INTERFACE_TYPE = b"PipeWire:Interface:Port"
LINK_INTERFACE_TYPE = b"PipeWire:Interface:Link"

METER_NAME_PREFIX = "pipemixer_meter_"

NODE_INTERFACE_VERSION = 3
LINK_INTERFACE_VERSION = 3
REGISTRY_INTERFACE_VERSION = 3

NODE_CHANGE_MASK_STATE = 1 << 2
NODE_CHANGE_MASK_PROPS = 1 << 3
NODE_STATE_RUNNING = 3
PARAM_ID_PROPS = 2
PROP_PARAMS = 0x80001
SPA_TYPE_ID = 3
SPA_TYPE_INT = 4
SPA_TYPE_FLOAT = 6
SPA_TYPE_STRING = 8
SPA_TYPE_ARRAY = 13
SPA_TYPE_STRUCT = 14
SPA_TYPE_OBJECT = 15
SPA_TYPE_OBJECT_PROPS = 0x40002
SPA_TYPE_OBJECT_FORMAT = 0x40003
SPA_TYPE_OBJECT_BUFFERS = 0x40004
PARAM_ID_ENUM_FORMAT = 3
PARAM_ID_BUFFERS = 5
BUFFERS_COUNT = 1
FORMAT_MEDIA_TYPE = 1
FORMAT_MEDIA_SUBTYPE = 2
FORMAT_AUDIO_FORMAT = 0x10001
FORMAT_AUDIO_RATE = 0x10003
FORMAT_AUDIO_CHANNELS = 0x10004
FORMAT_AUDIO_POSITION = 0x10005
MEDIA_TYPE_AUDIO = 1
MEDIA_SUBTYPE_RAW = 1
AUDIO_FORMAT_F32_LE = 0x11B
AUDIO_CHANNEL_FRONT_LEFT = 3
AUDIO_CHANNEL_FRONT_RIGHT = 4
DIRECTION_INPUT = 0
DIRECTION_OUTPUT = 1
ANY_TARGET = 0xFFFFFFFF
STREAM_FLAG_MAP_BUFFERS = 1 << 2
STREAM_FLAG_REALTIME_PROCESS = 1 << 4
CAPTURE_BUFFER_COUNT = 32

PEAKS_PER_SECOND = 25
PEAK_CHANNELS = 2
SAMPLE_RATE = 48000
SOUND_READ_MODE = 0x10


class SpaDictItem(Structure):
    _fields_ = [("key", c_char_p), ("value", c_char_p)]


class SpaDict(Structure):
    _fields_ = [("flags", c_uint32), ("item_count", c_uint32), ("items", POINTER(SpaDictItem))]


class SpaCallbacks(Structure):
    _fields_ = [("funcs", c_void_p), ("data", c_void_p)]


class SpaInterface(Structure):
    _fields_ = [("type", c_char_p), ("version", c_uint32), ("callbacks", SpaCallbacks)]


class SpaHook(Structure):
    _fields_ = [
        ("link_next", c_void_p),
        ("link_previous", c_void_p),
        ("callbacks", SpaCallbacks),
        ("removed", c_void_p),
        ("private_data", c_void_p),
    ]


class PwLoop(Structure):
    _fields_ = [
        ("system", c_void_p),
        ("loop", c_void_p),
        ("control", POINTER(SpaInterface)),
        ("utils", c_void_p),
    ]


class SpaLoopControlMethods(Structure):
    _fields_ = [
        ("version", c_uint32),
        ("get_fd", CFUNCTYPE(c_int, c_void_p)),
        ("add_hook", c_void_p),
        ("enter", CFUNCTYPE(None, c_void_p)),
        ("leave", CFUNCTYPE(None, c_void_p)),
        ("iterate", CFUNCTYPE(c_int, c_void_p, c_int)),
    ]


class PwNodeInfo(Structure):
    _fields_ = [
        ("id", c_uint32),
        ("max_input_ports", c_uint32),
        ("max_output_ports", c_uint32),
        ("change_mask", c_uint64),
        ("input_port_count", c_uint32),
        ("output_port_count", c_uint32),
        ("state", c_int),
        ("error", c_char_p),
        ("properties", POINTER(SpaDict)),
    ]


RegistryGlobalCallback = CFUNCTYPE(None, c_void_p, c_uint32, c_uint32, c_char_p, c_uint32, POINTER(SpaDict))
RegistryGlobalRemoveCallback = CFUNCTYPE(None, c_void_p, c_uint32)
NodeInfoCallback = CFUNCTYPE(None, c_void_p, POINTER(PwNodeInfo))


class PwRegistryEvents(Structure):
    _fields_ = [
        ("version", c_uint32),
        ("global_added", RegistryGlobalCallback),
        ("global_removed", RegistryGlobalRemoveCallback),
    ]


class PwNodeEvents(Structure):
    _fields_ = [
        ("version", c_uint32),
        ("info", NodeInfoCallback),
        ("param", c_void_p),
    ]


class PwCoreMethods(Structure):
    _fields_ = [
        ("version", c_uint32),
        ("add_listener", c_void_p),
        ("hello", c_void_p),
        ("sync", c_void_p),
        ("pong", c_void_p),
        ("error", c_void_p),
        ("get_registry", CFUNCTYPE(c_void_p, c_void_p, c_uint32, c_size_t)),
        (
            "create_object",
            CFUNCTYPE(c_void_p, c_void_p, c_char_p, c_char_p, c_uint32, POINTER(SpaDict), c_size_t),
        ),
    ]


class PwRegistryMethods(Structure):
    _fields_ = [
        ("version", c_uint32),
        ("add_listener", CFUNCTYPE(c_int, c_void_p, POINTER(SpaHook), POINTER(PwRegistryEvents), c_void_p)),
        ("bind", CFUNCTYPE(c_void_p, c_void_p, c_uint32, c_char_p, c_uint32, c_size_t)),
        ("destroy", CFUNCTYPE(c_int, c_void_p, c_uint32)),
    ]


class PwNodeMethods(Structure):
    _fields_ = [
        ("version", c_uint32),
        ("add_listener", CFUNCTYPE(c_int, c_void_p, POINTER(SpaHook), POINTER(PwNodeEvents), c_void_p)),
        ("subscribe_params", c_void_p),
        ("enum_params", c_void_p),
        ("set_param", CFUNCTYPE(c_int, c_void_p, c_uint32, c_uint32, c_char_p)),
    ]


class SpaChunk(Structure):
    _fields_ = [("offset", c_uint32), ("size", c_uint32), ("stride", ctypes.c_int32), ("flags", ctypes.c_int32)]


class SpaData(Structure):
    _fields_ = [
        ("type", c_uint32),
        ("flags", c_uint32),
        ("fd", ctypes.c_int64),
        ("map_offset", c_uint32),
        ("maximum_size", c_uint32),
        ("data", c_void_p),
        ("chunk", POINTER(SpaChunk)),
    ]


class SpaBuffer(Structure):
    _fields_ = [("meta_count", c_uint32), ("data_count", c_uint32), ("metas", c_void_p), ("datas", POINTER(SpaData))]


class PwBuffer(Structure):
    _fields_ = [("buffer", POINTER(SpaBuffer)), ("user_data", c_void_p), ("size", c_uint64)]


StreamProcessCallback = CFUNCTYPE(None, c_void_p)


class PwStreamEvents(Structure):
    _fields_ = [
        ("version", c_uint32),
        ("destroy", c_void_p),
        ("state_changed", c_void_p),
        ("control_info", c_void_p),
        ("io_changed", c_void_p),
        ("param_changed", c_void_p),
        ("add_buffer", c_void_p),
        ("remove_buffer", c_void_p),
        ("process", StreamProcessCallback),
        ("drained", StreamProcessCallback),
        ("command", c_void_p),
        ("trigger_done", c_void_p),
    ]


class SoundInfo(Structure):
    _fields_ = [
        ("frame_count", ctypes.c_int64),
        ("sample_rate", c_int),
        ("channels", c_int),
        ("format", c_int),
        ("sections", c_int),
        ("seekable", c_int),
    ]


def read_pipewire_version():
    library = ctypes.CDLL("libpipewire-0.3.so.0")
    library.pw_get_library_version.restype = c_char_p
    version_text = library.pw_get_library_version().decode()
    return tuple(int(number) for number in re.findall(r"\d+", version_text)[:3])


def get_interface_methods(proxy, methods_type):
    interface = ctypes.cast(proxy, POINTER(SpaInterface)).contents
    methods = ctypes.cast(interface.callbacks.funcs, POINTER(methods_type)).contents
    return methods, interface.callbacks.data


def read_spa_dict(dict_pointer):
    properties = {}
    for index in range(dict_pointer.contents.item_count):
        item = dict_pointer.contents.items[index]
        properties[item.key.decode(errors="replace")] = item.value.decode(errors="replace") if item.value else ""
    return properties


def build_spa_dict(properties):
    items = (SpaDictItem * len(properties))(
        *[SpaDictItem(key.encode(), value.encode()) for key, value in properties.items()]
    )
    return SpaDict(0, len(properties), items)


def build_audio_format(sample_rate):
    format_properties = b""
    for key, value_type, value in (
        (FORMAT_MEDIA_TYPE, SPA_TYPE_ID, struct.pack("=I", MEDIA_TYPE_AUDIO)),
        (FORMAT_MEDIA_SUBTYPE, SPA_TYPE_ID, struct.pack("=I", MEDIA_SUBTYPE_RAW)),
        (FORMAT_AUDIO_FORMAT, SPA_TYPE_ID, struct.pack("=I", AUDIO_FORMAT_F32_LE)),
        (FORMAT_AUDIO_RATE, SPA_TYPE_INT, struct.pack("=I", sample_rate)),
        (FORMAT_AUDIO_CHANNELS, SPA_TYPE_INT, struct.pack("=I", PEAK_CHANNELS)),
        (
            FORMAT_AUDIO_POSITION,
            SPA_TYPE_ARRAY,
            struct.pack("=IIII", 4, SPA_TYPE_ID, AUDIO_CHANNEL_FRONT_LEFT, AUDIO_CHANNEL_FRONT_RIGHT),
        ),
    ):
        padded_value = value.ljust((len(value) + 7) // 8 * 8, b"\0")
        format_properties += struct.pack("=IIII", key, 0, len(value), value_type) + padded_value
    return (
        struct.pack(
            "=IIII", len(format_properties) + 8, SPA_TYPE_OBJECT, SPA_TYPE_OBJECT_FORMAT, PARAM_ID_ENUM_FORMAT
        )
        + format_properties
    )


class NodeCapture:
    """A recording stream that PipeMixer links to the node it listens to."""

    numbers = itertools.count()

    def __init__(self, library, core, node_id, allows_suspend):
        self.library = library
        self.node_id = node_id
        self.node_name = f"{METER_NAME_PREFIX}{os.getpid()}_{next(self.numbers)}"

        stream_properties = build_spa_dict(
            {
                "node.name": self.node_name,
                "node.description": "PipeMixer meter",
                "node.autoconnect": "false",
                "node.passive": "true" if allows_suspend else "false",
                "node.latency": f"{SAMPLE_RATE // PEAKS_PER_SECOND}/{SAMPLE_RATE}",
                "stream.monitor": "true",
                "state.restore-props": "false",
            }
        )
        self.stream = library.pw_stream_new(
            core, b"PipeMixer meter", library.pw_properties_new_dict(byref(stream_properties))
        )
        if not self.stream:
            raise RuntimeError("Could not create a meter stream")

        buffers_property = struct.pack("=IIIIII", BUFFERS_COUNT, 0, 4, SPA_TYPE_INT, CAPTURE_BUFFER_COUNT, 0)
        buffers_object = (
            struct.pack("=IIII", len(buffers_property) + 8, SPA_TYPE_OBJECT, SPA_TYPE_OBJECT_BUFFERS, PARAM_ID_BUFFERS)
            + buffers_property
        )
        library.pw_stream_connect(
            self.stream,
            DIRECTION_INPUT,
            ANY_TARGET,
            STREAM_FLAG_MAP_BUFFERS | STREAM_FLAG_REALTIME_PROCESS,
            (c_char_p * 2)(build_audio_format(SAMPLE_RATE), buffers_object),
            2,
        )

    def read(self):
        received = bytearray()
        while buffer_address := self.library.pw_stream_dequeue_buffer(self.stream):
            block = ctypes.cast(buffer_address, POINTER(PwBuffer)).contents.buffer.contents.datas[0]
            if block.data and block.chunk:
                chunk = block.chunk.contents
                received += ctypes.string_at(block.data + chunk.offset, chunk.size)
            self.library.pw_stream_queue_buffer(self.stream, buffer_address)
        return bytes(received)

    def close(self):
        if self.stream:
            self.library.pw_stream_destroy(self.stream)
            self.stream = None


class SoundPlayback:
    """A playback stream that PipeMixer links to the outputs that play the sound."""

    def __init__(self, library, core, node_name, sound_path, volume, on_finished):
        self.library = library
        self.volume = volume
        self.on_finished = on_finished
        self.stream = None
        self.reached_end = False

        self.sound_library = ctypes.CDLL("libsndfile.so.1")
        self.sound_library.sf_open.argtypes = [c_char_p, c_int, POINTER(SoundInfo)]
        self.sound_library.sf_open.restype = c_void_p
        self.sound_library.sf_readf_float.argtypes = [c_void_p, c_void_p, ctypes.c_int64]
        self.sound_library.sf_readf_float.restype = ctypes.c_int64
        self.sound_library.sf_strerror.argtypes = [c_void_p]
        self.sound_library.sf_strerror.restype = c_char_p
        self.sound_library.sf_close.argtypes = [c_void_p]

        self.sound_info = SoundInfo()
        self.sound_file = self.sound_library.sf_open(os.fsencode(sound_path), SOUND_READ_MODE, byref(self.sound_info))
        if not self.sound_file:
            details = self.sound_library.sf_strerror(None).decode(errors="replace")
            raise RuntimeError(f"Could not play {os.path.basename(sound_path)}: {details}")

        stream_properties = build_spa_dict(
            {
                "node.name": node_name,
                "node.description": "PipeMixer sound",
                "media.class": "Stream/Output/Audio",
                "node.autoconnect": "false",
                "state.restore-props": "false",
            }
        )
        self.stream = library.pw_stream_new(
            core, b"PipeMixer sound", library.pw_properties_new_dict(byref(stream_properties))
        )
        if not self.stream:
            self.close()
            raise RuntimeError("Could not create a sound stream")

        self.events = PwStreamEvents(
            process=StreamProcessCallback(self.process), drained=StreamProcessCallback(self.handle_drained)
        )
        self.hook = SpaHook()
        library.pw_stream_add_listener(self.stream, byref(self.hook), byref(self.events), None)
        library.pw_stream_connect(
            self.stream,
            DIRECTION_OUTPUT,
            ANY_TARGET,
            STREAM_FLAG_MAP_BUFFERS,
            (c_char_p * 1)(build_audio_format(self.sound_info.sample_rate)),
            1,
        )

    def process(self, data):
        channels = self.sound_info.channels
        while not self.reached_end:
            buffer_address = self.library.pw_stream_dequeue_buffer(self.stream)
            if not buffer_address:
                return

            block = ctypes.cast(buffer_address, POINTER(PwBuffer)).contents.buffer.contents.datas[0]
            frame_limit = block.maximum_size // (PEAK_CHANNELS * 4) if block.data else 0
            samples = numpy.zeros((frame_limit, channels), dtype=numpy.float32)
            frame_count = self.sound_library.sf_readf_float(self.sound_file, samples.ctypes.data, frame_limit)
            samples = samples[:frame_count]
            stereo_samples = numpy.repeat(samples, 2, axis=1) if channels == 1 else samples[:, :PEAK_CHANNELS]
            sound_bytes = (stereo_samples * self.volume).astype(numpy.float32).tobytes()
            if sound_bytes:
                ctypes.memmove(block.data, sound_bytes, len(sound_bytes))
            chunk = block.chunk.contents
            chunk.offset, chunk.size, chunk.stride = 0, len(sound_bytes), PEAK_CHANNELS * 4
            self.library.pw_stream_queue_buffer(self.stream, buffer_address)

            if frame_count < frame_limit or not frame_limit:
                self.reached_end = True
                self.library.pw_stream_flush(self.stream, True)

    def handle_drained(self, data):
        self.on_finished()

    def close(self):
        if self.stream:
            self.library.pw_stream_destroy(self.stream)
            self.stream = None
        if self.sound_file:
            self.sound_library.sf_close(self.sound_file)
            self.sound_file = None


class PipewireConnection:
    def __init__(
        self,
        is_relevant_node,
        on_node_added,
        on_node_removed,
        on_node_state,
        on_port_added,
        on_link_added,
        on_object_removed,
    ):
        self.is_relevant_node = is_relevant_node
        self.on_node_added = on_node_added
        self.on_node_removed = on_node_removed
        self.on_node_state = on_node_state
        self.on_port_added = on_port_added
        self.on_link_added = on_link_added
        self.on_object_removed = on_object_removed
        self.bound_nodes = {}
        self.context = self.core = self.registry = None

        self.library = ctypes.CDLL("libpipewire-0.3.so.0")
        self.library.pw_init.argtypes = [c_void_p, c_void_p]
        self.library.pw_loop_new.argtypes = [c_void_p]
        self.library.pw_loop_new.restype = c_void_p
        self.library.pw_loop_destroy.argtypes = [c_void_p]
        self.library.pw_context_new.argtypes = [c_void_p, c_void_p, c_size_t]
        self.library.pw_context_new.restype = c_void_p
        self.library.pw_context_connect.argtypes = [c_void_p, c_void_p, c_size_t]
        self.library.pw_context_connect.restype = c_void_p
        self.library.pw_context_destroy.argtypes = [c_void_p]
        self.library.pw_core_disconnect.argtypes = [c_void_p]
        self.library.pw_proxy_destroy.argtypes = [c_void_p]
        self.library.pw_properties_new_dict.argtypes = [c_void_p]
        self.library.pw_properties_new_dict.restype = c_void_p
        self.library.pw_stream_new.argtypes = [c_void_p, c_char_p, c_void_p]
        self.library.pw_stream_new.restype = c_void_p
        self.library.pw_stream_add_listener.argtypes = [c_void_p, c_void_p, c_void_p, c_void_p]
        self.library.pw_stream_add_listener.restype = None
        self.library.pw_stream_connect.argtypes = [c_void_p, c_int, c_uint32, c_int, c_void_p, c_uint32]
        self.library.pw_stream_dequeue_buffer.argtypes = [c_void_p]
        self.library.pw_stream_dequeue_buffer.restype = c_void_p
        self.library.pw_stream_queue_buffer.argtypes = [c_void_p, c_void_p]
        self.library.pw_stream_flush.argtypes = [c_void_p, ctypes.c_bool]
        self.library.pw_stream_destroy.argtypes = [c_void_p]
        self.library.pw_stream_destroy.restype = None

        pipewire_version = read_pipewire_version()
        if pipewire_version < (0, 3, 50):
            version_text = ".".join(map(str, pipewire_version))
            raise RuntimeError(f"PipeWire {version_text} is too old, minimum is 0.3.50")

        self.library.pw_init(None, None)

        self.loop = self.library.pw_loop_new(None)
        if not self.loop:
            raise RuntimeError("Could not create the PipeWire loop")

        loop_control = ctypes.cast(self.loop, POINTER(PwLoop)).contents.control.contents
        self.loop_control_methods = ctypes.cast(
            loop_control.callbacks.funcs, POINTER(SpaLoopControlMethods)
        ).contents
        self.loop_control_data = loop_control.callbacks.data
        self.loop_control_methods.enter(self.loop_control_data)

        self.context = self.library.pw_context_new(self.loop, None, 0)
        if self.context:
            self.core = self.library.pw_context_connect(self.context, None, 0)
        if not self.core:
            self.close()
            raise RuntimeError("Could not connect to PipeWire, is it running?")

        self.core_methods, self.core_object = get_interface_methods(self.core, PwCoreMethods)
        self.registry = self.core_methods.get_registry(self.core_object, REGISTRY_INTERFACE_VERSION, 0)
        self.registry_methods, self.registry_object = get_interface_methods(self.registry, PwRegistryMethods)

        self.node_events = PwNodeEvents(0, NodeInfoCallback(self.handle_node_info), None)
        self.registry_events = PwRegistryEvents(
            0,
            RegistryGlobalCallback(self.handle_global_added),
            RegistryGlobalRemoveCallback(self.handle_global_removed),
        )
        self.registry_hook = SpaHook()
        self.registry_methods.add_listener(
            self.registry_object, byref(self.registry_hook), byref(self.registry_events), None
        )

    def get_fd(self):
        return self.loop_control_methods.get_fd(self.loop_control_data)

    def iterate(self):
        self.loop_control_methods.iterate(self.loop_control_data, 0)

    def create_object(self, factory_name, interface_type, interface_version, properties):
        property_dict = build_spa_dict(properties)
        proxy = self.core_methods.create_object(
            self.core_object, factory_name, interface_type, interface_version, byref(property_dict), 0
        )
        if not proxy:
            raise RuntimeError(f"Could not create an object with {factory_name.decode()}")

        self.library.pw_proxy_destroy(proxy)

    def create_link(self, output_port_id, input_port_id):
        self.create_object(
            b"link-factory",
            LINK_INTERFACE_TYPE,
            LINK_INTERFACE_VERSION,
            {
                "link.output.port": str(output_port_id),
                "link.input.port": str(input_port_id),
                "object.linger": "true",
            },
        )

    def create_node(self, properties):
        self.create_object(b"adapter", NODE_INTERFACE_TYPE, NODE_INTERFACE_VERSION, properties)

    def open_capture(self, node_id, allows_suspend):
        return NodeCapture(self.library, self.core, node_id, allows_suspend)

    def play_sound(self, node_name, sound_path, volume, on_finished):
        return SoundPlayback(self.library, self.core, node_name, sound_path, volume, on_finished)

    def destroy_object(self, object_id):
        self.registry_methods.destroy(self.registry_object, object_id)

    def handle_global_added(self, data, object_id, permissions, interface_type, interface_version, properties_pointer):
        if interface_type not in (NODE_INTERFACE_TYPE, PORT_INTERFACE_TYPE, LINK_INTERFACE_TYPE) or not properties_pointer:
            return

        properties = read_spa_dict(properties_pointer)

        if interface_type == PORT_INTERFACE_TYPE:
            self.on_port_added(object_id, properties)
            return

        if interface_type == LINK_INTERFACE_TYPE:
            self.on_link_added(object_id, properties)
            return

        if not self.is_relevant_node(properties):
            return

        proxy = self.registry_methods.bind(
            self.registry_object, object_id, NODE_INTERFACE_TYPE, NODE_INTERFACE_VERSION, 0
        )
        node_methods, node_object = get_interface_methods(proxy, PwNodeMethods)
        hook = SpaHook()
        node_methods.add_listener(node_object, byref(hook), byref(self.node_events), object_id)

        self.bound_nodes[object_id] = {"proxy": proxy, "hook": hook, "announced": False}

    def handle_global_removed(self, data, object_id):
        bound_node = self.bound_nodes.pop(object_id, None)
        if bound_node is None:
            self.on_object_removed(object_id)
            return

        self.library.pw_proxy_destroy(bound_node["proxy"])
        if bound_node["announced"]:
            self.on_node_removed(object_id)

    def handle_node_info(self, data, info_pointer):
        info = info_pointer.contents
        bound_node = self.bound_nodes.get(info.id)
        if bound_node is None:
            return

        if not bound_node["announced"]:
            if not (info.change_mask & NODE_CHANGE_MASK_PROPS and info.properties):
                return
            bound_node["announced"] = True
            self.on_node_added(info.id, read_spa_dict(info.properties))

        if info.change_mask & NODE_CHANGE_MASK_STATE:
            self.on_node_state(info.id, info.state == NODE_STATE_RUNNING)

    def set_filter_controls(self, node_id, controls):
        names_and_values = b""
        for control_name, value in controls.items():
            encoded_name = control_name.encode() + b"\0"
            padded_name = encoded_name.ljust((len(encoded_name) + 7) // 8 * 8, b"\0")
            names_and_values += (
                struct.pack("=II", len(encoded_name), SPA_TYPE_STRING)
                + padded_name
                + struct.pack("=IIfI", 4, SPA_TYPE_FLOAT, value, 0)
            )
        params_property = (
            struct.pack("=IIII", PROP_PARAMS, 0, len(names_and_values), SPA_TYPE_STRUCT) + names_and_values
        )
        props_object = (
            struct.pack("=IIII", len(params_property) + 8, SPA_TYPE_OBJECT, SPA_TYPE_OBJECT_PROPS, PARAM_ID_PROPS)
            + params_property
        )
        node_methods, node_object = get_interface_methods(self.bound_nodes[node_id]["proxy"], PwNodeMethods)
        node_methods.set_param(node_object, PARAM_ID_PROPS, 0, props_object)

    def close(self):
        for bound_node in self.bound_nodes.values():
            self.library.pw_proxy_destroy(bound_node["proxy"])
        self.bound_nodes.clear()

        if self.registry:
            self.library.pw_proxy_destroy(self.registry)
        if self.core:
            self.library.pw_core_disconnect(self.core)
        if self.context:
            self.library.pw_context_destroy(self.context)
        self.loop_control_methods.leave(self.loop_control_data)
        self.library.pw_loop_destroy(self.loop)


class PulseControl:
    def __init__(self, on_changed, on_disconnected):
        self.on_disconnected = on_disconnected
        self.closed = False
        self.devices = {}
        self.listener = threading.Thread(target=self.listen, daemon=True)
        self.pulse = pulsectl.Pulse("PipeMixer", connect=False)
        self.event_pulse = pulsectl.Pulse("PipeMixer events", connect=False)
        try:
            self.pulse.connect()
            self.event_pulse.connect()
            self.event_pulse.event_mask_set("sink", "source", "sink_input", "server", "card")
        except pulsectl.PulseError as error:
            self.close()
            raise RuntimeError(f"Could not connect to pipewire-pulse: {error}") from error

        self.event_pulse.event_callback_set(lambda event: on_changed())
        self.listener.start()

    def listen(self):
        with contextlib.suppress(pulsectl.PulseDisconnected):
            self.event_pulse.event_listen()
        if not self.closed:
            self.on_disconnected()

    def read_state(self):
        if not self.pulse.connected:
            return None

        try:
            server = self.pulse.server_info()
            sinks = self.pulse.sink_list()
            sources = [source for source in self.pulse.source_list() if not source.monitor_of_sink_name]
            streams = self.pulse.sink_input_list()
        except pulsectl.PulseError:
            return None

        self.devices = {device.index: device for device in (*sinks, *sources, *streams)}
        default_node_names = {"sink": server.default_sink_name, "source": server.default_source_name}
        sink_ports = {
            sink.name: {
                "ports": {port.name: port.description for port in sink.port_list},
                "unavailable_ports": {port.name for port in sink.port_list if port.available == "no"},
                "active_port": sink.port_active.name if sink.port_active else None,
            }
            for sink in sinks
        }
        return default_node_names, sink_ports

    def volume_state(self, device_index):
        device = self.devices.get(device_index)
        if device is None:
            return None
        return max(device.volume.values, default=0), bool(device.mute)

    def change_device(self, device_index, method, *arguments):
        device = self.devices.get(device_index)
        if device is not None:
            with contextlib.suppress(pulsectl.PulseError):
                method(device, *arguments)

    def set_volume(self, device_index, volume):
        self.change_device(device_index, self.pulse.volume_set_all_chans, volume)

    def set_mute(self, device_index, muted):
        self.change_device(device_index, self.pulse.mute, muted)

    def set_port(self, device_index, port_name):
        self.change_device(device_index, self.pulse.port_set, port_name)

    def set_default(self, device_index):
        self.change_device(device_index, self.pulse.default_set)

    def close(self):
        self.closed = True
        self.event_pulse.close()
        if self.listener.is_alive():
            self.listener.join(1)
        self.pulse.close()


PA_CONTEXT_NOAUTOSPAWN = 1
PA_CONTEXT_READY = 4
PA_CONTEXT_FAILED = 5
PA_CONTEXT_TERMINATED = 6
PA_SAMPLE_FLOAT32LE = 5
PA_STREAM_DONT_MOVE = 0x0200
PA_STREAM_PEAK_DETECT = 0x0800
PA_STREAM_ADJUST_LATENCY = 0x2000
PA_STREAM_DONT_INHIBIT_AUTO_SUSPEND = 0x8000


class PaSampleSpec(Structure):
    _fields_ = [("format", c_int), ("rate", c_uint32), ("channels", ctypes.c_uint8)]


class PaBufferAttr(Structure):
    _fields_ = [
        ("maxlength", c_uint32),
        ("tlength", c_uint32),
        ("prebuf", c_uint32),
        ("minreq", c_uint32),
        ("fragsize", c_uint32),
    ]


PaContextStateCallback = CFUNCTYPE(None, c_void_p, c_void_p)


class PeakStreams:
    def __init__(self):
        self.library = ctypes.CDLL("libpulse.so.0")
        for name, result_type, argument_types in (
            ("pa_threaded_mainloop_new", c_void_p, []),
            ("pa_threaded_mainloop_get_api", c_void_p, [c_void_p]),
            ("pa_threaded_mainloop_start", c_int, [c_void_p]),
            ("pa_threaded_mainloop_stop", None, [c_void_p]),
            ("pa_threaded_mainloop_free", None, [c_void_p]),
            ("pa_threaded_mainloop_lock", None, [c_void_p]),
            ("pa_threaded_mainloop_unlock", None, [c_void_p]),
            ("pa_threaded_mainloop_wait", None, [c_void_p]),
            ("pa_threaded_mainloop_signal", None, [c_void_p, c_int]),
            ("pa_context_new", c_void_p, [c_void_p, c_char_p]),
            ("pa_context_set_state_callback", None, [c_void_p, PaContextStateCallback, c_void_p]),
            ("pa_context_connect", c_int, [c_void_p, c_char_p, c_int, c_void_p]),
            ("pa_context_get_state", c_int, [c_void_p]),
            ("pa_context_disconnect", None, [c_void_p]),
            ("pa_context_unref", None, [c_void_p]),
            ("pa_stream_new", c_void_p, [c_void_p, c_char_p, POINTER(PaSampleSpec), c_void_p]),
            ("pa_stream_connect_record", c_int, [c_void_p, c_char_p, POINTER(PaBufferAttr), c_int]),
            ("pa_stream_readable_size", c_size_t, [c_void_p]),
            ("pa_stream_peek", c_int, [c_void_p, POINTER(c_void_p), POINTER(c_size_t)]),
            ("pa_stream_drop", c_int, [c_void_p]),
            ("pa_stream_disconnect", c_int, [c_void_p]),
            ("pa_stream_unref", None, [c_void_p]),
        ):
            function = getattr(self.library, name)
            function.restype = result_type
            function.argtypes = argument_types

        self.streams = set()
        self.mainloop = self.library.pa_threaded_mainloop_new()
        if not self.mainloop:
            raise RuntimeError("Could not create the PulseAudio loop")
        api = self.library.pa_threaded_mainloop_get_api(self.mainloop)
        self.context = self.library.pa_context_new(api, b"PipeMixer peaks")
        self.state_callback = PaContextStateCallback(
            lambda *_: self.library.pa_threaded_mainloop_signal(self.mainloop, 0)
        )
        self.library.pa_context_set_state_callback(self.context, self.state_callback, None)

        self.library.pa_threaded_mainloop_lock(self.mainloop)
        connected = (
            self.library.pa_context_connect(self.context, None, PA_CONTEXT_NOAUTOSPAWN, None) >= 0
            and self.library.pa_threaded_mainloop_start(self.mainloop) >= 0
        )
        while connected:
            state = self.library.pa_context_get_state(self.context)
            if state == PA_CONTEXT_READY:
                break
            if state in (PA_CONTEXT_FAILED, PA_CONTEXT_TERMINATED):
                connected = False
            else:
                self.library.pa_threaded_mainloop_wait(self.mainloop)
        self.library.pa_threaded_mainloop_unlock(self.mainloop)

        if not connected:
            self.close()
            raise RuntimeError("Could not connect to pipewire-pulse")

    def open_stream(self, device_name, allows_suspend, captures_samples):
        sample_rate = SAMPLE_RATE if captures_samples else PEAKS_PER_SECOND
        sample_spec = PaSampleSpec(PA_SAMPLE_FLOAT32LE, sample_rate, PEAK_CHANNELS)
        unset = 0xFFFFFFFF
        fragment_bytes = sample_rate // PEAKS_PER_SECOND * PEAK_CHANNELS * 4
        attributes = PaBufferAttr(unset, unset, unset, unset, fragment_bytes)
        flags = PA_STREAM_DONT_MOVE | PA_STREAM_ADJUST_LATENCY
        if not captures_samples:
            flags |= PA_STREAM_PEAK_DETECT
        if allows_suspend:
            flags |= PA_STREAM_DONT_INHIBIT_AUTO_SUSPEND

        self.library.pa_threaded_mainloop_lock(self.mainloop)
        stream = self.library.pa_stream_new(self.context, b"Peak meter", byref(sample_spec), None)
        if stream:
            self.streams.add(stream)
            self.library.pa_stream_connect_record(stream, device_name.encode(), byref(attributes), flags)
        self.library.pa_threaded_mainloop_unlock(self.mainloop)
        return stream

    def read_stream(self, stream):
        if stream not in self.streams:
            return b""

        chunks = []
        data = c_void_p()
        byte_count = c_size_t()
        self.library.pa_threaded_mainloop_lock(self.mainloop)
        while self.library.pa_stream_readable_size(stream) not in (0, c_size_t(-1).value):
            if self.library.pa_stream_peek(stream, byref(data), byref(byte_count)) < 0 or not byte_count.value:
                break
            if data.value:
                chunks.append(ctypes.string_at(data.value, byte_count.value))
            self.library.pa_stream_drop(stream)
        self.library.pa_threaded_mainloop_unlock(self.mainloop)
        return b"".join(chunks)

    def close_stream(self, stream):
        if stream not in self.streams:
            return
        self.library.pa_threaded_mainloop_lock(self.mainloop)
        self.library.pa_stream_disconnect(stream)
        self.library.pa_stream_unref(stream)
        self.library.pa_threaded_mainloop_unlock(self.mainloop)
        self.streams.discard(stream)

    def close(self):
        if not self.mainloop:
            return
        for stream in list(self.streams):
            self.close_stream(stream)
        self.library.pa_threaded_mainloop_lock(self.mainloop)
        self.library.pa_context_disconnect(self.context)
        self.library.pa_context_unref(self.context)
        self.library.pa_threaded_mainloop_unlock(self.mainloop)
        self.library.pa_threaded_mainloop_stop(self.mainloop)
        self.library.pa_threaded_mainloop_free(self.mainloop)
        self.mainloop = None