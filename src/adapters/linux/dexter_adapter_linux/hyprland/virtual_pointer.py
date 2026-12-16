"""Client bindings for the wlroots virtual pointer protocol, version 1.

PyWayland ships the core interfaces. Request order here follows
wlr-protocols/unstable/wlr-virtual-pointer-unstable-v1.xml (wire opcodes).
"""

from pywayland.protocol.wayland import WlSeat
from pywayland.protocol_core import Argument, ArgumentType, Interface, Proxy

UINT = Argument(ArgumentType.Uint)
FIXED = Argument(ArgumentType.Fixed)


class Pointer(Interface):
    name = "zwlr_virtual_pointer_v1"
    version = 1


class PointerProxy(Proxy):
    interface = Pointer

    @Pointer.request(UINT, FIXED, FIXED)
    def motion(self, stamp, dx, dy):
        self._marshal(0, stamp, dx, dy)

    @Pointer.request(UINT, UINT, UINT, UINT, UINT)
    def motion_absolute(self, stamp, x, y, width, height):
        self._marshal(1, stamp, x, y, width, height)

    @Pointer.request(UINT, UINT, UINT)
    def button(self, stamp, code, down):
        self._marshal(2, stamp, code, int(down))

    @Pointer.request(UINT, UINT, FIXED)
    def axis(self, stamp, axis, distance):
        self._marshal(3, stamp, axis, distance)

    @Pointer.request()
    def frame(self):
        self._marshal(4)

    @Pointer.request(UINT)
    def axis_source(self, source):
        self._marshal(5, source)

    @Pointer.request(UINT, UINT)
    def axis_stop(self, stamp, axis):
        self._marshal(6, stamp, axis)

    @Pointer.request(UINT, UINT, FIXED, Argument(ArgumentType.Int))
    def axis_discrete(self, stamp, axis, distance, ticks):
        self._marshal(7, stamp, axis, distance, ticks)


class Manager(Interface):
    name = "zwlr_virtual_pointer_manager_v1"
    version = 1


class ManagerProxy(Proxy):
    interface = Manager

    @Manager.request(
        Argument(ArgumentType.Object, nullable=True, interface=WlSeat), Argument(ArgumentType.NewId, interface=Pointer)
    )
    def create_virtual_pointer(self):
        return self._marshal_constructor(0, Pointer, None)


Pointer._gen_c()
Pointer.proxy_class = PointerProxy
Manager._gen_c()
Manager.proxy_class = ManagerProxy
