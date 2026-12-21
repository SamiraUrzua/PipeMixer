import ctypes
import math
import re
import struct
from ctypes import CFUNCTYPE, POINTER, Structure, byref, c_char_p, c_int, c_size_t, c_uint32, c_uint64, c_void_p

MINIMUM_LIBRARY_VERSION = (0, 3, 50)

NODE_INTERFACE_TYPE = b"PipeWire:Interface:Node"
PORT_INTERFACE_TYPE = b"PipeWire:Interface:Port"
LINK_INTERFACE_TYPE = b"PipeWire:Interface:Link"
OBSERVED_INTERFACE_TYPES = (NODE_INTERFACE_TYPE, PORT_INTERFACE_TYPE, LINK_INTERFACE_TYPE)

NODE_INTERFACE_VERSION = 3
LINK_INTERFACE_VERSION = 3
REGISTRY_INTERFACE_VERSION = 3

SUPPORTED_MEDIA_CLASSES = {
    "Audio/Sink",
    "Audio/Source",
    "Audio/Source/Virtual",
    "Stream/Output/Audio",
    "Stream/Input/Audio",
}

NODE_CHANGE_MASK_PROPS = 1 << 3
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
        on_node_props,
        on_port_added,
        on_port_removed,
        on_link_added,
        on_link_removed,
    ):
        self.on_node_added = on_node_added
        self.on_node_removed = on_node_removed
        self.on_node_props = on_node_props
        self.on_port_added = on_port_added
        self.on_port_removed = on_port_removed
        self.on_link_added = on_link_added
        self.on_link_removed = on_link_removed
        self.bound_nodes = {}
        self.object_kinds = {}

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
        if library_version < MINIMUM_LIBRARY_VERSION:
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
        if interface_type not in OBSERVED_INTERFACE_TYPES or not properties_pointer:
            return

        properties = read_spa_dict(properties_pointer)

        if interface_type == PORT_INTERFACE_TYPE:
            self.object_kinds[object_id] = "port"
            self.on_port_added(object_id, properties)
            return

        if interface_type == LINK_INTERFACE_TYPE:
            self.object_kinds[object_id] = "link"
            self.on_link_added(object_id, properties)
            return

        if properties.get("media.class") not in SUPPORTED_MEDIA_CLASSES:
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
        object_kind = self.object_kinds.pop(object_id, None)
        if object_kind == "port":
            self.on_port_removed(object_id)
            return
        if object_kind == "link":
            self.on_link_removed(object_id)
            return

        bound_node = self.bound_nodes.pop(object_id, None)
        if bound_node is None:
            return

        self.library.pw_proxy_destroy(bound_node["proxy"])
        if bound_node["announced"]:
            self.on_node_removed(object_id)

    def handle_node_info(self, data, info_pointer):
        info = info_pointer.contents
        bound_node = self.bound_nodes.get(info.id)
        if bound_node is None or bound_node["announced"]:
            return

        if info.change_mask & NODE_CHANGE_MASK_PROPS and info.properties:
            bound_node["announced"] = True
            self.on_node_added(info.id, read_spa_dict(info.properties))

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
            property_key, property_flags, value_size, value_type = struct.unpack_from("=IIII", pod_bytes, offset)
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