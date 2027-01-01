"""The chip's Wi-Fi air: a virtual access point for device station mode, a virtual station joining
the device's own SoftAP, or both for a device in AP+STA. Either alone carries Ethernet to the
harness network on the board's clock; together, the access point does.
"""

import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType

from esp32tl.boards import CHIPS
from esp32tl.boards.capabilities import Request
from esp32tl.interfaces import SourceError
from esp32tl.interfaces.history import History
from esp32tl.link.boardlink import Direction, Interface, Output
from esp32tl.link.protocol import Input, WifiAp, WifiSta
from esp32tl.net import LATENCY_NS, Internet
from esp32tl.net.handlers import refuse_board, reraise
from esp32tl.net.ntp import DEFAULT_UTC
from esp32tl.net.presence import Presence
from esp32tl.net.station import DEFAULT_MAC
from esp32tl.report import RunLog

NAME = "wifi"
# esp32sim's access point's, without `bssid=` (`ApConfig`'s default).
DEFAULT_BSSID = "02:53:49:4d:00:01"


@dataclass(frozen=True)
class EmulatedMacs:
    """The emulated device's own two Wi-Fi MACs on esp32sim, lowercase and colon-separated: its
    station interface's and its SoftAP interface's."""

    station: str
    softap: str


# The emulated device's own MACs on esp32sim, by chip (a profile's `chip`), the same in every run.
# The station's is the base MAC the runner gives the machine (`MAC` in `runner/src/chip/<chip>.rs`,
# the one esp32sim's CLI gives the chip). The SoftAP's is derived from it as ESP-IDF's
# `esp_read_mac(…, ESP_MAC_WIFI_SOFTAP)` derives it with the chip's default
# `CONFIG_<CHIP>_UNIVERSAL_MAC_ADDRESSES` (`components/esp_hw_support/port/<chip>/Kconfig.mac`
# and `mac_addr.c`, the same in v5.3.6, v5.5.4 and v6.1): with four universal MACs (the classic
# ESP32, the S3, C3 and C6) the base with one added to its last octet; with two (the S31) the base
# made locally administered, `esp_derive_local_mac`. The ESP32-P4 has no Wi-Fi: `None`. They are
# not a physical board's, whose MACs come from its eFuses, nor the virtual peers' on the air: the
# virtual station's (`esp32tl.net.station.DEFAULT_MAC` unless `wifi.station` gets `mac=`) or the
# virtual access point's BSSID.
EMULATED_MACS: Mapping[str, EmulatedMacs | None] = MappingProxyType(
    {
        "esp32": EmulatedMacs("24:6f:28:00:11:22", "24:6f:28:00:11:23"),
        "esp32s3": EmulatedMacs("44:1b:f6:75:dc:e0", "44:1b:f6:75:dc:e1"),
        "esp32c3": EmulatedMacs("60:55:f9:00:11:22", "60:55:f9:00:11:23"),
        "esp32c6": EmulatedMacs("dc:1e:d5:6e:8c:dc", "dc:1e:d5:6e:8c:dd"),
        "esp32p4": None,
        "esp32s31": EmulatedMacs("10:20:30:40:50:60", "12:20:30:40:50:60"),
    }
)


def emulated_macs(chip: str) -> EmulatedMacs:
    """The emulated device's Wi-Fi MACs on esp32sim for `chip`, a profile's `chip`
    (`board.profile.chip` in a test): the same in every run, known before power-on. A physical
    board's MACs are its eFuses', which esp32tl does not read. Raises `ValueError` for a chip
    esp32tl does not run, and for the ESP32-P4, which has no Wi-Fi."""
    if chip not in CHIPS:
        raise ValueError(f"emulated_macs: {chip!r} is not one of {', '.join(CHIPS)}")
    macs = EMULATED_MACS.get(chip)
    if macs is None:
        raise ValueError(f"emulated_macs: the {CHIPS[chip].title} has no Wi-Fi")
    return macs


@dataclass(frozen=True)
class AccessPoint:
    """The access point the station can join: open without a `password`, WPA2-PSK with one."""

    ssid: str
    password: str | None
    channel: int
    bssid: str | None

    def spec(self) -> str:
        """`--wifi`'s value."""
        spec = f"ssid={self.ssid},chan={self.channel}"
        if self.password is not None:
            spec += f",psk={self.password}"
        if self.bssid is not None:
            spec += f",bssid={self.bssid}"
        return spec


@dataclass(frozen=True)
class StationConfig:
    """The virtual station joining the device's access point."""

    ssid: str
    password: str | None
    mac: str

    def spec(self) -> str:
        spec = f"ssid={self.ssid},mac={self.mac}"
        return spec + (f",psk={self.password}" if self.password is not None else "")


@dataclass(frozen=True)
class Nearby:
    """A network around the station that a scan lists and nothing can join."""

    ssid: str
    channel: int
    rssi: int
    secure: bool
    bssid: str | None

    def spec(self) -> str:
        """`--wifi-nearby`'s value."""
        spec = f"ssid={self.ssid},chan={self.channel},rssi={self.rssi},secure={int(self.secure)}"
        return spec + (f",bssid={self.bssid}" if self.bssid is not None else "")


@dataclass(frozen=True)
class AirEvent:
    """The access point going off the air (`on` false) or back on it, at the board's `t`."""

    t: int
    on: bool


class Wifi(Interface):
    """The chip's Wi-Fi air. `station(...)` joins the device's SoftAP.
    `access_point(...)` puts an access point on the air for the device to join; `nearby(...)`
    adds networks around that AP. Either role is configured before power-on and returns the
    network behind it. For a device in AP+STA a test gives both, the access point first: the
    network is the access point's, and the station is a client of the device's SoftAP that only
    joins and leaves. Without a configured role there is no virtual peer on the air.
    `now` is the board's clock, `world` the world's time at power-on, which the network's NTP
    tells. `chip` is the emulated board's chip, whose `EMULATED_MACS` the virtual station may not
    take as its own (a `KeyError` for a chip it does not name); `None` on a physical board, whose
    MACs esp32tl does not know. `asked` is called with the request before a virtual peer is made,
    and refuses it by raising, as for a UART's source. `bridging` goes to the network, which calls
    it before a bridge to a real service is made (`Internet.bridge`), and so does `test_error`,
    which takes an exception of the test's code that the network ran while the board advanced."""

    def __init__(
        self,
        *,
        now: Callable[[], int],
        world: Callable[[], datetime] = lambda: DEFAULT_UTC,
        chip: str | None = None,
        asked: Callable[[Request], None] = lambda request: None,
        log: RunLog | None = None,
        bridging: Callable[[str], None] = lambda call: None,
        test_error: Callable[[BaseException], None] = reraise,
    ) -> None:
        super().__init__(NAME, None)
        self._now = now
        self._own = None if chip is None else EMULATED_MACS[chip]
        self._bridging = bridging
        self._test_error = test_error
        self._world = world
        self.asked = asked
        self.log = log
        self._lock = threading.Lock()
        self._access_point: AccessPoint | None = None
        self._station: StationConfig | None = None
        self._network: Internet | None = None
        # The station's, beside an access point: its joins and leaves, and no traffic.
        self._presence: Presence | None = None
        self._nearby: list[Nearby] = []
        self._on = False
        # The switches the test asked for and the link has not sent.
        self._pending: list[tuple[type[WifiAp | WifiSta], AirEvent]] = []
        self._events: list[AirEvent] = []
        self._station_on = False
        self._station_events: list[AirEvent] = []

    @property
    def events(self) -> Sequence[AirEvent]:
        return History(self._events, lock=self._lock)

    @property
    def ethernet(self) -> bool:
        return True

    # The test's side.

    def access_point(
        self,
        ssid: str,
        *,
        password: str | None = None,
        channel: int = 6,
        bssid: str | None = None,
    ) -> Internet:
        """Puts an access point on the air from power-on: open, or WPA2-PSK with `password` (8
        to 63 bytes), on `channel` (1 to 14), at `bssid` (`02:53:49:4d:00:01` unless
        given). Returns the simulated network behind it, which gives the station its address by
        DHCP. Once per test, before `board.power_on()`, and before `station` in a test that gives
        both."""
        if self._station is not None:
            raise SourceError(
                "wifi.access_point: give it before wifi.station(), whose network carries no"
                " traffic beside an access point"
            )
        _ssid(ssid, "wifi.access_point")
        if password is not None:
            _text(password, "wifi.access_point: password")
            if not 8 <= len(password.encode()) <= 63:
                raise ValueError("wifi.access_point: a WPA2 password has 8 to 63 bytes")
        _channel(channel, "wifi.access_point")
        _bssid(bssid, "wifi.access_point")
        with self._lock:
            if self._access_point is not None:
                raise SourceError("wifi has its access point already: one per test")
        self.asked(Request(NAME, source="model"))
        if any(n.ssid == ssid or (bssid and n.bssid == bssid) for n in self._nearby):
            raise ValueError(f"wifi.access_point: {ssid!r} is a network around already")
        network = Internet(
            self._now,
            self._world,
            link="ethernet",
            bridging=self._bridging,
            test_error=self._test_error,
        )
        with self._lock:
            if self._access_point is not None:
                raise SourceError("wifi has its access point already: one per test")
            self._access_point = AccessPoint(ssid, password, channel, bssid)
            self._network = network
            self._on = True
        network.start(0)
        network.log(f"wifi: access point {ssid!r} on the air, channel {channel}")
        if self.log is not None:
            self.log.test(0, f"wifi.access_point({ssid!r}, channel={channel})")
        return network

    def station(
        self, ssid: str, *, password: str | None = None, mac: str | None = None
    ) -> Internet:
        """Join the device's SoftAP, open or WPA2-PSK, from the moment it is on the air. Before
        `board.power_on()`, once per test. Returns the network with the harness as the host behind
        the station.

        After `access_point`, for a device in AP+STA, the station is there only to join and leave:
        the host behind it is esp32sim's own, which takes a lease from the device and answers ARP,
        and none of its traffic reaches the test. The network returned then has `link_changes`,
        `next_link_up()` and `next_link_down()`, and raises `SourceError` for what carries traffic,
        as `connect`, `http_client` or `is_leased`. `station_off()` and `station_on()` switch it."""
        _ssid(ssid, "wifi.station")
        if password is not None:
            _text(password, "wifi.station: password")
            if not 8 <= len(password.encode()) <= 63 or not password.isascii():
                raise ValueError("wifi.station: a WPA2 password has 8 to 63 ASCII bytes")
        mac = DEFAULT_MAC if mac is None else mac
        _bssid(mac, "wifi.station", field="mac")
        mac = mac.lower()
        if int(mac[:2], 16) & 1:
            raise ValueError("wifi.station: mac must be unicast")
        own = self._own
        if own is not None and mac in (own.station, own.softap):
            raise ValueError(
                f"wifi.station: mac must differ from the device's station and SoftAP MACs,"
                f" {own.station} and {own.softap}"
            )
        ap = self._access_point
        if ap is not None and mac == (ap.bssid or DEFAULT_BSSID).lower():
            raise ValueError(f"wifi.station: mac {mac} is the access point's BSSID")
        self.asked(Request(NAME, source="model", role="station"))
        with self._lock:
            if self._station is not None:
                raise SourceError("wifi has its station already: one per test")
            network: Internet
            if self._access_point is not None:
                network = self._presence = Presence(self._now, self._world, mac=mac)
            else:
                network = self._network = Internet(
                    self._now,
                    self._world,
                    link="station",
                    mac=mac,
                    bridging=self._bridging,
                    test_error=self._test_error,
                )
                self._on = True
                network.start(0)
            self._station = StationConfig(ssid, password, mac)
            self._station_on = True
        network.log(f"wifi: station {mac} joining {ssid!r}")
        if self.log is not None:
            self.log.test(0, f"wifi.station({ssid!r}, mac={mac!r})")
        return network

    def nearby(
        self,
        ssid: str,
        *,
        channel: int = 1,
        rssi: int = -60,
        secure: bool = True,
        bssid: str | None = None,
    ) -> None:
        """A network around the station, which a scan lists on `channel` at `rssi` dBm, WPA2-PSK
        when `secure`, and which nothing can join. Before `board.power_on()`, and after
        `access_point`: the networks around are on its air."""
        if self._station is not None and self._access_point is None:
            raise SourceError("wifi.nearby requires a virtual access point, not wifi.station")
        _ssid(ssid, "wifi.nearby")
        _channel(channel, "wifi.nearby")
        _bssid(bssid, "wifi.nearby")
        if isinstance(rssi, bool) or not isinstance(rssi, int) or not -128 <= rssi <= 127:
            raise ValueError(f"wifi.nearby: rssi {rssi!r} is not -128 to 127 dBm")
        self.asked(Request(NAME, source="model"))
        with self._lock:
            ap = self._access_point
            if ap is None:
                raise SourceError("wifi.nearby: the networks around need wifi.access_point() first")
            if ssid == ap.ssid or (bssid is not None and bssid == ap.bssid):
                raise ValueError(f"wifi.nearby: {ssid!r} would be the access point")
            if any(n.ssid == ssid and n.bssid == bssid for n in self._nearby):
                raise ValueError(f"wifi.nearby: {ssid!r} is around already")
            if len(self._nearby) >= 32:
                raise ValueError("wifi.nearby: at most 32 networks around")
            self._nearby.append(Nearby(ssid, channel, rssi, bool(secure), bssid))
        if self.log is not None:
            self.log.test(0, f"wifi.nearby({ssid!r}, channel={channel}, rssi={rssi})")

    def access_point_off(self) -> None:
        """Takes the access point, and the networks around, off the air from the board's current
        instant on: the station hears no beacon and finds out as on a real network. The network
        behind it loses its connections."""
        self._switch(False, "wifi.access_point_off()")

    def access_point_on(self) -> None:
        """Puts the access point back on the air from the board's current instant on, as a fresh
        one: the station must join it again."""
        self._switch(True, "wifi.access_point_on()")

    def station_off(self) -> None:
        """The virtual station beside `access_point` leaves the device's SoftAP and goes off the
        air from the board's current instant on, telling the device so, as a phone whose Wi-Fi is
        switched off does. `next_link_down()` of its network waits until it has left."""
        self._switch_station(False, "wifi.station_off()")

    def station_on(self) -> None:
        """The virtual station beside `access_point` comes back on the air from the board's current
        instant on, and joins the device's SoftAP again once it hears it."""
        self._switch_station(True, "wifi.station_on()")

    @property
    def network(self) -> Internet:
        """The network behind the configured virtual access point or station; with both, the
        access point's."""
        if self._network is None:
            raise SourceError("wifi has no access point: give it with wifi.access_point()")
        return self._network

    @property
    def on_air(self) -> bool:
        """Whether the configured virtual radio role is enabled (not an association indicator);
        with both, the access point."""
        return self._on

    @property
    def configuration(self) -> AccessPoint | StationConfig | None:
        """The virtual access point or station the test gave, if any; with both, the access
        point."""
        return self._access_point or self._station

    @property
    def around(self) -> tuple[Nearby, ...]:
        """The networks around the station."""
        return tuple(self._nearby)

    def runner_args(self) -> list[str]:
        """The runner's radio flags, or none before a role is configured."""
        args = []
        if self._access_point is not None:
            args += ["--wifi", self._access_point.spec()]
        for nearby in self._nearby:
            args += ["--wifi-nearby", nearby.spec()]
        if self._station is not None:
            args += ["--wifi-sta", self._station.spec()]
        return args

    def _switch(self, on: bool, step: str) -> None:
        refuse_board(step.removesuffix("()"))
        if self._station is not None and self._access_point is None:
            raise SourceError(f"{step}: wifi.station has no virtual access point to switch")
        network = self.network
        now = self._now()
        if self.log is not None:
            self.log.test(now, step)
        with self._lock:
            if self._on == on:
                return
            self._on = on
            event = AirEvent(now, on)
            self._pending.append((WifiAp, event))
            self._events.append(event)
        if on:
            network.start(now)
            network.log("wifi: access point back on the air")
        else:
            network.stop(now)
            network.log("wifi: access point off the air")

    def _switch_station(self, on: bool, step: str) -> None:
        refuse_board(step.removesuffix("()"))
        network = self._presence
        if network is None:
            raise SourceError(
                f"{step}: "
                + (
                    "wifi has no station: give it with wifi.station()"
                    if self._station is None
                    else "esp32sim switches a virtual station only beside wifi.access_point();"
                    " alone it is on the air for the whole run"
                )
            )
        now = self._now()
        if self.log is not None:
            self.log.test(now, step)
        with self._lock:
            if self._station_on == on:
                return
            self._station_on = on
            event = AirEvent(now, on)
            self._pending.append((WifiSta, event))
            self._station_events.append(event)
        network.log(f"wifi: station {'back on' if on else 'off'} the air")

    # The link's side.

    def _networks(self) -> list[Internet]:
        """The networks behind the roles the test gave, which a reset of the device reaches."""
        return [network for network in (self._network, self._presence) if network is not None]

    def _station_link(self, t: int, ready: bool) -> bool:
        if self._presence is not None:
            # the frames are the access point's network's, for the device's own station
            self._presence._station_link(t, ready)
            return False
        if self._station is not None and self._network is not None:
            self._network._station_link(t, ready)
        return True

    def receive(self, t: int, direction: Direction, data: bytes) -> Iterable[Output]:
        network = self._network
        if network is None or not network.active:
            return ()
        return network.receive(t, data)

    def arrive(self, now: int) -> None:
        # Off the air too: the broker's keepalive ends what the link's end left open.
        network = self._network
        if network is not None:
            network.arrive(now)

    def poll(self, now: int) -> Iterable[Output]:
        network = self._network
        return () if network is None else network.poll(now)

    def inputs(self, now: int) -> Iterable[Input]:
        with self._lock:
            pending, self._pending = self._pending, []
        return [message(max(event.t, now), event.on) for message, event in pending]

    def quiet_until(self) -> int | None:
        network = self._network
        return None if network is None else network.quiet_until()

    def latency(self) -> int | None:
        return None if self._network is None else LATENCY_NS

    def report(self) -> list[str]:
        """The access point, the networks around, the switches and the network's events; then the
        station and its own."""
        station = []
        if self._station is not None:
            sta = self._station
            security = "WPA2-PSK" if sta.password is not None else "open"
            network = self._presence or self.network
            station = [
                f"wifi: station {sta.mac} joining {sta.ssid!r}, {security}",
                *network.report(),
            ]
        ap = self._access_point
        if ap is None:
            return station or ["wifi: no access point"]
        security = "WPA2-PSK" if ap.password is not None else "open"
        lines = [f"wifi: access point {ap.ssid!r}, channel {ap.channel}, {security}"]
        lines += [
            f"  around: {n.ssid!r}, channel {n.channel}, {n.rssi} dBm,"
            f" {'WPA2-PSK' if n.secure else 'open'}"
            for n in self._nearby
        ]
        return lines + self.network.report() + station

    def properties(self) -> dict[str, object] | None:
        station: dict[str, object] = {}
        if self._station is not None:
            sta = self._station
            station = {"ssid": sta.ssid, "mac": sta.mac, "secure": sta.password is not None}
        ap = self._access_point
        if ap is None:
            return {"station": station, "network": self.network.transcript()} if station else None
        if self._presence is not None:
            station["switches"] = [{"t_ns": e.t, "on": e.on} for e in self._station_events]
            station["network"] = self._presence.transcript()
        properties: dict[str, object] = {
            "access_point": {
                "ssid": ap.ssid,
                "channel": ap.channel,
                "secure": ap.password is not None,
            },
            "nearby": [
                {"ssid": n.ssid, "channel": n.channel, "rssi": n.rssi, "secure": n.secure}
                for n in self._nearby
            ],
            "switches": [{"t_ns": e.t, "on": e.on} for e in self.events],
            "network": self.network.transcript(),
        }
        return {**properties, "station": station} if station else properties


def _text(value: object, what: str) -> None:
    if not isinstance(value, str):
        raise TypeError(f"{what} is {value!r}, not text")
    # esp32sim's spec is key=value pairs between commas
    if "," in value:
        raise ValueError(f"{what} {value!r}: a comma cannot reach esp32sim's access point")


def _ssid(ssid: str, what: str) -> None:
    _text(ssid, f"{what}: ssid")
    if not 1 <= len(ssid.encode()) <= 32:
        raise ValueError(f"{what}: an SSID has 1 to 32 bytes, {ssid!r} has {len(ssid.encode())}")


def _channel(channel: int, what: str) -> None:
    if isinstance(channel, bool) or not isinstance(channel, int) or not 1 <= channel <= 14:
        raise ValueError(f"{what}: channel {channel!r} is not 1 to 14")


def _bssid(bssid: str | None, what: str, *, field: str = "bssid") -> None:
    if bssid is None:
        return
    parts = bssid.split(":") if isinstance(bssid, str) else []
    if len(parts) != 6 or not all(
        len(p) == 2 and all(c in "0123456789abcdefABCDEF" for c in p) for p in parts
    ):
        raise ValueError(f"{what}: {field} {bssid!r} is not six hexadecimal octets")
    if set(bssid) == {"0", ":"}:
        raise ValueError(f"{what}: {field} {bssid!r} names no station or access point")
