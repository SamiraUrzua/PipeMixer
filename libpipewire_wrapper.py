import ctypes
import math
import re
import struct
from ctypes import CFUNCTYPE, POINTER, Structure, byref, c_char_p, c_int, c_size_t, c_uint32, c_uint64, c_void_p

NODE_INTERFACE_TYPE = b"PipeWire:Interface:Node"
PORT_INTERFACE_TYPE = b"PipeWire:Interface:Port"
LINK_INTERFACE_TYPE = b"PipeWire:Interface:Link"

SOURCE_MEDIA_CLASSES = ("Audio/Source", "Audio/Source/Virtual", "Stream/Output/Audio")

NODE_INTERFACE_VERSION = 3
LINK_INTERFACE_VERSION = 3
REGISTRY_INTERFACE_VERSION = 3

NODE_CHANGE_MASK_STATE = 1 << 2
NODE_CHANGE_MASK_PROPS = 1 << 3
NODE_STATE_RUNNING = 3
PARAM_ID_PROPS = 2
PROP_VOLUME = 0x10003
PROP_MUTE = 0x10004
PROP_CHANNEL_VOLUMES = 0x10008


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
NodeParamCallback = CFUNCTYPE(None, c_void_p, c_int, c_uint32, c_uint32, c_uint32, c_void_p)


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
        ("param", NodeParamCallback),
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
        ("subscribe_params", CFUNCTYPE(c_int, c_void_p, POINTER(c_uint32), c_uint32)),
    ]


def get_interface_methods(proxy, methods_type):
    interface = ctypes.cast(proxy, POINTER(SpaInterface)).contents
    methods = ctypes.cast(interface.callbacks.funcs, POINTER(methods_type)).contents
    return methods, interface.callbacks.data


def read_spa_dict(dict_pointer):
    properties = {}
    for index in range(dict_pointer.contents.item_count):
        item = dict_pointer.contents.items[index]
        properties[item.key.decode()] = item.value.decode() if item.value else ""
    return properties


class LibPipewireWrapper:
    def __init__(
        self,
        on_node_added,
        on_node_removed,
        on_node_state,
        on_node_props,
        on_port_added,
        on_link_added,
        on_object_removed,
    ):
        self.on_node_added = on_node_added
        self.on_node_removed = on_node_removed
        self.on_node_state = on_node_state
        self.on_node_props = on_node_props
        self.on_port_added = on_port_added
        self.on_link_added = on_link_added
        self.on_object_removed = on_object_removed
        self.bound_nodes = {}

        self.library = ctypes.CDLL("libpipewire-0.3.so.0")
        self.library.pw_get_library_version.restype = c_char_p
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

        version_text = self.library.pw_get_library_version().decode()
        library_version = tuple(int(number) for number in re.findall(r"\d+", version_text)[:3])
        if library_version < (0, 3, 50):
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
        if not self.context:
            raise RuntimeError("Could not create the PipeWire context")

        self.core = self.library.pw_context_connect(self.context, None, 0)
        if not self.core:
            raise RuntimeError("Could not connect to PipeWire, is it running?")

        self.core_methods, self.core_object = get_interface_methods(self.core, PwCoreMethods)
        self.registry = self.core_methods.get_registry(self.core_object, REGISTRY_INTERFACE_VERSION, 0)
        self.registry_methods, self.registry_object = get_interface_methods(self.registry, PwRegistryMethods)

        self.node_events = PwNodeEvents(
            0,
            NodeInfoCallback(self.handle_node_info),
            NodeParamCallback(self.handle_node_param),
        )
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
        property_items = (SpaDictItem * len(properties))(
            *[SpaDictItem(key.encode(), value.encode()) for key, value in properties.items()]
        )
        property_dict = SpaDict(0, len(properties), property_items)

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

    def create_virtual_mic_node(self, node_name, display_name):
        self.create_object(
            b"adapter",
            NODE_INTERFACE_TYPE,
            NODE_INTERFACE_VERSION,
            {
                "factory.name": "support.null-audio-sink",
                "node.name": node_name,
                "node.description": display_name,
                "media.class": "Audio/Source/Virtual",
                "object.linger": "true",
            },
        )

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

        # A filter's input is a stream, but PipeMixer has to see it to link the mic to it
        is_filter_input = properties.get("node.name", "").startswith(("pipemixer_capture_", "pipemixer_meter_"))
        if not is_filter_input and properties.get("media.class") not in ("Audio/Sink", *SOURCE_MEDIA_CLASSES):
            return

        proxy = self.registry_methods.bind(
            self.registry_object, object_id, NODE_INTERFACE_TYPE, NODE_INTERFACE_VERSION, 0
        )
        node_methods, node_object = get_interface_methods(proxy, PwNodeMethods)
        hook = SpaHook()
        node_methods.add_listener(node_object, byref(hook), byref(self.node_events), object_id)

        subscribed_param_ids = (c_uint32 * 1)(PARAM_ID_PROPS)
        node_methods.subscribe_params(node_object, subscribed_param_ids, 1)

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

    def handle_node_param(self, node_id, sequence, param_id, index, next_index, pod_pointer):
        if param_id != PARAM_ID_PROPS or not pod_pointer:
            return

        pod_body_size = ctypes.cast(pod_pointer, POINTER(c_uint32))[0]
        pod_bytes = ctypes.string_at(pod_pointer, pod_body_size + 8)

        volume = None
        muted = None
        channel_volumes = None

        offset = 16
        while offset < len(pod_bytes):
            property_key, _, value_size, _ = struct.unpack_from("=IIII", pod_bytes, offset)
            value_offset = offset + 16

            if property_key == PROP_VOLUME:
                volume = math.cbrt(struct.unpack_from("=f", pod_bytes, value_offset)[0])
            elif property_key == PROP_MUTE:
                muted = struct.unpack_from("=i", pod_bytes, value_offset)[0] != 0
            elif property_key == PROP_CHANNEL_VOLUMES:
                channel_count = (value_size - 8) // 4
                linear_volumes = struct.unpack_from(f"={channel_count}f", pod_bytes, value_offset + 8)
                channel_volumes = [math.cbrt(linear_volume) for linear_volume in linear_volumes]

            offset = value_offset + (value_size + 7) // 8 * 8

        self.on_node_props(node_id, volume, muted, channel_volumes)

    def close(self):
        for bound_node in self.bound_nodes.values():
            self.library.pw_proxy_destroy(bound_node["proxy"])
        self.bound_nodes.clear()

        self.library.pw_proxy_destroy(self.registry)
        self.library.pw_core_disconnect(self.core)
        self.library.pw_context_destroy(self.context)
        self.loop_control_methods.leave(self.loop_control_data)
        self.library.pw_loop_destroy(self.loop)


PA_CONTEXT_NOAUTOSPAWN = 1
PA_CONTEXT_READY = 4
PA_CONTEXT_FAILED = 5
PA_CONTEXT_TERMINATED = 6
PA_SAMPLE_FLOAT32LE = 5
PA_STREAM_DONT_MOVE = 0x0200
PA_STREAM_PEAK_DETECT = 0x0800
PA_STREAM_ADJUST_LATENCY = 0x2000
PA_STREAM_DONT_INHIBIT_AUTO_SUSPEND = 0x8000

PA_OPERATION_RUNNING = 0
PA_SUBSCRIPTION_MASK_SINK = 0x0001
PA_SUBSCRIPTION_MASK_CARD = 0x0200
PA_PORT_AVAILABLE_NO = 1

PEAKS_PER_SECOND = 25
PEAK_CHANNELS = 2
SAMPLE_RATE = 48000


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


class PaChannelMap(Structure):
    _fields_ = [("channels", ctypes.c_uint8), ("map", c_int * 32)]


class PaChannelVolume(Structure):
    _fields_ = [("channels", ctypes.c_uint8), ("values", c_uint32 * 32)]


class PaPortInfo(Structure):
    _fields_ = [("name", c_char_p), ("description", c_char_p), ("priority", c_uint32), ("available", c_int)]


class PaSinkInfo(Structure):
    _fields_ = [
        ("name", c_char_p),
        ("index", c_uint32),
        ("description", c_char_p),
        ("sample_spec", PaSampleSpec),
        ("channel_map", PaChannelMap),
        ("owner_module", c_uint32),
        ("volume", PaChannelVolume),
        ("mute", c_int),
        ("monitor_source", c_uint32),
        ("monitor_source_name", c_char_p),
        ("latency", c_uint64),
        ("driver", c_char_p),
        ("flags", c_int),
        ("proplist", c_void_p),
        ("configured_latency", c_uint64),
        ("base_volume", c_uint32),
        ("state", c_int),
        ("volume_step_count", c_uint32),
        ("card", c_uint32),
        ("port_count", c_uint32),
        ("ports", POINTER(POINTER(PaPortInfo))),
        ("active_port", POINTER(PaPortInfo)),
    ]


PaContextStateCallback = CFUNCTYPE(None, c_void_p, c_void_p)
PaSinkInfoCallback = CFUNCTYPE(None, c_void_p, POINTER(PaSinkInfo), c_int, c_void_p)
PaSuccessCallback = CFUNCTYPE(None, c_void_p, c_int, c_void_p)
PaSubscribeCallback = CFUNCTYPE(None, c_void_p, c_int, c_uint32, c_void_p)


class LibPulseWrapper:
    def __init__(self, on_sinks_changed):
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
            ("pa_stream_set_monitor_stream", c_int, [c_void_p, c_uint32]),
            ("pa_stream_connect_record", c_int, [c_void_p, c_char_p, POINTER(PaBufferAttr), c_int]),
            ("pa_stream_readable_size", c_size_t, [c_void_p]),
            ("pa_stream_peek", c_int, [c_void_p, POINTER(c_void_p), POINTER(c_size_t)]),
            ("pa_stream_drop", c_int, [c_void_p]),
            ("pa_stream_disconnect", c_int, [c_void_p]),
            ("pa_stream_unref", None, [c_void_p]),
            ("pa_context_get_sink_info_list", c_void_p, [c_void_p, PaSinkInfoCallback, c_void_p]),
            ("pa_context_set_sink_port_by_name", c_void_p, [c_void_p, c_char_p, c_char_p, PaSuccessCallback, c_void_p]),
            ("pa_context_set_subscribe_callback", None, [c_void_p, PaSubscribeCallback, c_void_p]),
            ("pa_context_subscribe", c_void_p, [c_void_p, c_int, PaSuccessCallback, c_void_p]),
            ("pa_operation_get_state", c_int, [c_void_p]),
            ("pa_operation_unref", None, [c_void_p]),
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

        self.success_callback = PaSuccessCallback(
            lambda *_: self.library.pa_threaded_mainloop_signal(self.mainloop, 0)
        )
        self.subscribe_callback = PaSubscribeCallback(lambda *_: on_sinks_changed())
        self.library.pa_threaded_mainloop_lock(self.mainloop)
        self.library.pa_context_set_subscribe_callback(self.context, self.subscribe_callback, None)
        self.wait_for_operation(
            self.library.pa_context_subscribe(self.context, PA_SUBSCRIPTION_MASK_SINK | PA_SUBSCRIPTION_MASK_CARD, self.success_callback, None)
        )
        self.library.pa_threaded_mainloop_unlock(self.mainloop)

    def wait_for_operation(self, operation):
        if not operation:
            return
        while self.library.pa_operation_get_state(operation) == PA_OPERATION_RUNNING:
            self.library.pa_threaded_mainloop_wait(self.mainloop)
        self.library.pa_operation_unref(operation)

    def sinks(self):
        if not self.mainloop:
            return None

        sinks = {}

        def collect_sink(context, info_pointer, end_of_list, data):
            if end_of_list:
                self.library.pa_threaded_mainloop_signal(self.mainloop, 0)
                return
            info = info_pointer.contents
            ports = [info.ports[index].contents for index in range(info.port_count)]
            sinks[info.name.decode()] = {
                "ports": {port.name.decode(): port.description.decode() for port in ports},
                "unavailable_ports": {port.name.decode() for port in ports if port.available == PA_PORT_AVAILABLE_NO},
                "active_port": info.active_port.contents.name.decode() if info.active_port else None,
            }

        sink_callback = PaSinkInfoCallback(collect_sink)
        self.library.pa_threaded_mainloop_lock(self.mainloop)
        connected = self.library.pa_context_get_state(self.context) == PA_CONTEXT_READY
        if connected:
            self.wait_for_operation(self.library.pa_context_get_sink_info_list(self.context, sink_callback, None))
        self.library.pa_threaded_mainloop_unlock(self.mainloop)
        return sinks if connected else None

    def set_sink_port(self, sink_name, port_name):
        if not self.mainloop:
            return
        self.library.pa_threaded_mainloop_lock(self.mainloop)
        self.wait_for_operation(
            self.library.pa_context_set_sink_port_by_name(
                self.context, sink_name.encode(), port_name.encode(), self.success_callback, None
            )
        )
        self.library.pa_threaded_mainloop_unlock(self.mainloop)

    def open_stream(self, device_name, monitor_index, allows_suspend, captures_samples):
        if not self.mainloop:
            return None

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
            if monitor_index is not None:
                self.library.pa_stream_set_monitor_stream(stream, monitor_index)
            self.library.pa_stream_connect_record(
                stream, device_name.encode() if device_name else None, byref(attributes), flags
            )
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