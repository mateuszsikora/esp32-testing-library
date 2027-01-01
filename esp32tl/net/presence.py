"""A virtual station that is only there: joined to the device's access point, with none of its
traffic in the harness."""

from typing import Any

from esp32tl.interfaces import SourceError
from esp32tl.net import Internet

# What a network carries or serves. Behind a presence nothing would ever come of it.
CARRIES = frozenset(
    {
        "accepting",
        "block",
        "bridge",
        "broker",
        "connect",
        "device_address",
        "dhcp",
        "dns",
        "find_lease",
        "http",
        "http_client",
        "is_leased",
        "lease",
        "leases",
        "listen",
        "next_lease",
        "ntp",
        "set_path",
        "unblock",
        "websocket",
    }
)


class Presence(Internet):
    """The station of `wifi.station()` beside `wifi.access_point()`. The host behind it is
    esp32sim's own: it takes its lease from the device and answers ARP. The relay carries the
    frames of the device's station alone, so no frame of this one reaches the harness, and none of
    the harness's reaches it. The network has the station's joins and leaves (`link_changes`,
    `next_link_up()`, `next_link_down()`); every member that carries or serves traffic raises
    `SourceError`."""

    _sealed = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs, link="station")
        self._sealed = True

    def __getattribute__(self, name: str) -> Any:
        if name in CARRIES and object.__getattribute__(self, "_sealed"):
            raise SourceError(
                f"network.{name}: wifi.station() beside wifi.access_point() carries no traffic of"
                " the test's: esp32sim relays only the frames of the device's station, and is"
                " itself the host behind this one. It joins and leaves: link_changes,"
                " next_link_up(), next_link_down(). For its traffic give wifi.station() without"
                " wifi.access_point()"
            )
        return super().__getattribute__(name)

    def _station_link(self, t: int, ready: bool) -> None:
        self._at = t
        try:
            self.log(f"wifi station: {'ready' if ready else 'disconnected'}")
            self._link_change(False, "station left")
            if ready:
                self._link_change(True, "station joined")
        finally:
            self._at = None

    def device_reset(self, t: int, why: str) -> None:
        self._at = t
        try:
            self._link_change(False, "device lost its power" if "power" in why else "device reset")
        finally:
            self._at = None
