"""The link protocol, version 2: its messages, their NDJSON codec and the handshake.

`docs/protocol.md` is the contract; the section numbers below are its. Every message of version 2
is here, both directions, so that a fake runner in the tests speaks the same codec as `BoardLink`.
Decoding checks what a message must carry and ignores fields it does not know (§2); a `null` and
an absent field are the same. Times are integers in emulated nanoseconds (§3).
"""

import base64
import binascii
import json
import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass, fields
from typing import Any, ClassVar, Literal, cast

VERSION = 2

# The longest line either side accepts, its newline not counted (§2).
MAX_LINE = 1 << 20

# An Ethernet frame without FCS, as esp32sim's relay takes and gives it (5.15). The station's
# frames end in 4 bytes more, libpp's guard word, within the same limit: a 1500-byte datagram's
# frame is 1518 bytes with them.
ETH_MIN = 14
ETH_MAX = 1518

# The longest H4 packet esp32sim's VHCI carries either way (5.22): its 512-byte buffer less the 16
# bytes before the packet, which hold its length word and the controller task's name
# (`esp-soc/src/ble/vhci.rs`).
HCI_MAX = 496

# The longest delay an `sd_fault` may give, in nanoseconds (5.20): 10 s.
SD_DELAY_MAX = 10_000_000_000
# The largest `count` an `sd_fault` may give (5.20): what the runner's JSON integers hold.
SD_COUNT_MAX = 2**63 - 1
# What an `sd_fault` applies to and what it does (5.20).
SD_OPS = ("read", "write", "erase")
SD_ACTIONS = ("error", "delay", "observe")
# What a power cut inside a delayed write leaves of the block, when not the new one (5.20).
SD_LEFT = ("old", "unreadable")
# The 7-bit addresses an I2C device may have (5.27): the others are reserved (UM10204, 3.1.12).
I2C_ADDRESS_MIN = 0x08
I2C_ADDRESS_MAX = 0x77
# The most bytes one `i2c_set` carries, the most a device holds (5.27).
I2C_SET_MAX = 1 << 16
# What a deep sleep can have armed to wake it, by ESP-IDF's names, in the order `sleep` gives them
# (5.26).
WAKES = ("ext0", "ext1", "gpio", "timer", "touch", "ulp")

Sender = Literal["runner", "harness"]


class ProtocolError(Exception):
    """A line that is not a message of version 2."""


@dataclass(frozen=True)
class RunnerHello:
    """The runner's `hello` (5.1). Only `version` is required to decode it: a runner of another
    version may send another `hello`, and the harness answers it all the same (§4)."""

    TYPE: ClassVar[str] = "hello"
    version: int
    chip: str | None = None
    clock: str | None = None
    esp32sim: str | None = None


@dataclass(frozen=True)
class HarnessHello:
    """The harness's `hello` (5.1): its board profile and the pins the peer is wired to."""

    TYPE: ClassVar[str] = "hello"
    version: int
    chip: str
    board: str
    watch: tuple[int, ...] = ()


@dataclass(frozen=True)
class UartTx:
    """Bytes the guest wrote into a UART's TX FIFO, with the route at the write (5.2)."""

    TYPE: ClassVar[str] = "uart_tx"
    seq: int
    t: int
    port: int
    tx_pins: tuple[int, ...]
    baud: int | None
    data: bytes


@dataclass(frozen=True)
class UartCfg:
    """A UART route's configuration, when it changes on a watched pin (5.3)."""

    TYPE: ClassVar[str] = "uart_cfg"
    seq: int
    t: int
    port: int
    tx_pins: tuple[int, ...]
    rx_pin: int | None
    baud: int | None


@dataclass(frozen=True)
class GpioOut:
    """A change of a watched pin's output level or enable (5.4)."""

    TYPE: ClassVar[str] = "gpio_out"
    seq: int
    t: int
    changes: tuple[tuple[int, int], ...]
    enabled: tuple[int, ...]
    output: tuple[int, ...]


@dataclass(frozen=True)
class Reset:
    """The guest reset, `cause` the ROM's reset reason, `hint` the register ESP-IDF keeps its
    reset-reason hint in, as the reset found it (5.5)."""

    TYPE: ClassVar[str] = "reset"
    seq: int
    t: int
    cause: int
    hint: int


@dataclass(frozen=True)
class WifiLink:
    """The virtual station's data link changed at a runner slice boundary."""

    TYPE: ClassVar[str] = "wifi_link"
    seq: int
    t: int
    ready: bool


@dataclass(frozen=True)
class EthTx:
    """An Ethernet frame the Wi-Fi station sent, with `--wifi` (5.15)."""

    TYPE: ClassVar[str] = "eth_tx"
    seq: int
    t: int
    data: bytes


@dataclass(frozen=True)
class HciTx:
    """An H4 packet the guest's Bluetooth host sent its controller, with its packet-type byte,
    with `--bt` (5.22)."""

    TYPE: ClassVar[str] = "hci_tx"
    seq: int
    t: int
    data: bytes


@dataclass(frozen=True)
class SdOp:
    """A block operation of the SD card that the harness's rule `fault` met, at `t` (5.20): its
    first and last block, the rule's `action` and `delay`, and whether the card wrote the image.
    Not an event: it has no `seq`."""

    TYPE: ClassVar[str] = "sd_op"
    t: int
    fault: int
    op: str
    blocks: tuple[int, int]
    action: str
    delay: int | None
    written: bool


@dataclass(frozen=True)
class SdLost:
    """The SD card lost its power at `t`, with the board's supply or taken out of the slot, in the
    middle of the write of `block` that the harness's rule `fault` delayed (5.20): `left` says what
    the card holds now, the "old" block, or an "unreadable" one. Not an event: it has no `seq`."""

    TYPE: ClassVar[str] = "sd_lost"
    t: int
    fault: int
    block: int
    left: str


@dataclass(frozen=True)
class I2cWriteOp:
    """The guest wrote `data` to the I2C device at `address` on the bus of `sda` and `scl`, from
    `register` on, `None` for a device without a register pointer; reported once the write ended,
    at `t` (5.27). Not an event: the device answered already."""

    TYPE: ClassVar[str] = "i2c_write"
    t: int
    sda: int
    scl: int
    address: int
    register: int | None
    data: bytes


@dataclass(frozen=True)
class I2cReadOp:
    """The guest read `data` from the I2C device at `address` on the bus of `sda` and `scl`, from
    `register` on, as `I2cWriteOp` (5.27)."""

    TYPE: ClassVar[str] = "i2c_read"
    t: int
    sda: int
    scl: int
    address: int
    register: int | None
    data: bytes


@dataclass(frozen=True)
class I2cSetAck:
    """The harness's next `i2c_set` for the device at `address` on the bus of `sda` and `scl` is
    in its bytes from `t` on, or, with `applied` false, was dropped: it came due with the supply
    off, or the supply went off while it waited for a transfer to end (5.27). Not an event."""

    TYPE: ClassVar[str] = "i2c_set_ack"
    t: int
    sda: int
    scl: int
    address: int
    applied: bool


@dataclass(frozen=True)
class SdCardAck:
    """What the SD card slot holds after the harness's `sd_card`, and why the change was
    refused, if it was (5.19). Not an event: nothing answers it."""

    TYPE: ClassVar[str] = "sd_card_ack"
    t: int
    image: str | None
    error: str | None = None


@dataclass(frozen=True)
class Uptime:
    """Where the boot's uptime counter, the one `esp_timer_get_time()` reads, counted zero, as the
    runner saw it at `t`: no sooner than `earliest`, no later than `latest`; both `None` when the
    runner no longer knows (5.24). Not an event: nothing answers it."""

    TYPE: ClassVar[str] = "uptime"
    t: int
    earliest: int | None
    latest: int | None


@dataclass(frozen=True)
class Sleep:
    """The boot went into deep sleep no sooner than `earliest` and no later than `latest`, with
    `wakes` armed to wake it, as the runner saw it at `t` (5.26). Not an event: nothing answers
    it."""

    TYPE: ClassVar[str] = "sleep"
    t: int
    earliest: int
    latest: int
    wakes: tuple[str, ...]


@dataclass(frozen=True)
class FlashDumpAck:
    """The file of `--flash-out` holds the flash of the turn at `t`, unless `error` says why it
    does not (5.21). Not an event: the turn it answers is still going on."""

    TYPE: ClassVar[str] = "flash_dump_ack"
    t: int
    error: str | None = None


@dataclass(frozen=True)
class FlashWriteAck:
    """The flash holds the file of the harness's `flash_write` from the turn at `t` on, unless
    `error` says why it does not (5.25). Not an event: the turn it answers is still going on."""

    TYPE: ClassVar[str] = "flash_write_ack"
    t: int
    error: str | None = None


@dataclass(frozen=True)
class LcdFrame:
    """A complete frame of the chip's RGB panel changed its picture at `t`, or is the first of its
    boot: `width` x `height` pixels, RGB565, whose bytes have the FNV-1a digest `digest`, 16
    lowercase hexadecimal digits (5.28). Not an event: nothing answers it."""

    TYPE: ClassVar[str] = "lcd_frame"
    t: int
    width: int
    height: int
    digest: str


@dataclass(frozen=True)
class LcdReadAck:
    """The file of the harness's `lcd_read` holds the pixels of the last `lcd_frame` the runner
    sent before the turn at `t`, `width`, `height` and `digest` as that message says; all three
    `None`, and the file not written, when it has sent none; `error` says why the file could not
    be written (5.28). Not an event: the turn it answers is still going on."""

    TYPE: ClassVar[str] = "lcd_read_ack"
    t: int
    width: int | None
    height: int | None
    digest: str | None
    error: str | None = None


@dataclass(frozen=True)
class Sync:
    """The end of the runner's turn at the block point `t` (5.6)."""

    TYPE: ClassVar[str] = "sync"
    t: int


@dataclass(frozen=True)
class Console:
    """Bytes the guest wrote to UART0, with `--console socket` or `both` (5.7)."""

    TYPE: ClassVar[str] = "console"
    t: int
    data: bytes


@dataclass(frozen=True)
class Warn:
    """What the emulator dropped or refused (5.8). `nbytes` is the `bytes` field. A kind this
    version does not list is accepted, as the protocol asks."""

    TYPE: ClassVar[str] = "warn"
    t: int
    kind: str
    detail: str
    port: int | None = None
    pin: int | None = None
    baud: int | None = None
    nbytes: int | None = None


@dataclass(frozen=True)
class WifiStats:
    """`stats.wifi`, with `--wifi` (5.9)."""

    eth_tx: int
    eth_tx_dropped: int
    eth_rx: int
    eth_rx_dropped: int
    rx_dropped: int


@dataclass(frozen=True)
class SdStallStats:
    """`stats.sd_stall`, with `--sd-stall` (5.9): how many times the runner stalled a guest that
    polled a delayed SD card, and for how many emulated nanoseconds in all."""

    count: int
    ns: int


@dataclass(frozen=True)
class UartStats:
    """One port's entry in `stats.uart`."""

    port: int
    tx_bytes: int
    rx_bytes: int
    rxfifo_ovf: int
    frm_err: int


@dataclass(frozen=True)
class Stats:
    """The last message of a run (5.9). `stop` and `detail` come with some kinds of `end`."""

    TYPE: ClassVar[str] = "stats"
    t: int
    end: str
    resets: int
    turns: int
    uart: tuple[UartStats, ...]
    unrouted_rx_bytes: int
    inputs_on_output: int
    inputs_not_applied: int
    rx_bytes_not_paced: int
    # The guest's instructions on every core over the whole run, across its resets and power
    # cycles: what the run cost, the same on every host for one image and one test.
    instructions: int
    stop: str | None = None
    detail: str | None = None
    wifi: WifiStats | None = None
    rt_resyncs: int | None = None
    console_rx_lost: int | None = None
    sd_stall: SdStallStats | None = None


@dataclass(frozen=True)
class UartRx:
    """Bytes the peer sends into the chip on `pin`, at its own line rate `baud` (5.10)."""

    TYPE: ClassVar[str] = "uart_rx"
    t: int
    pin: int
    baud: int
    data: bytes


@dataclass(frozen=True)
class GpioIn:
    """From `t` the peer drives each pin to its level (5.11)."""

    TYPE: ClassVar[str] = "gpio_in"
    t: int
    levels: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class Release:
    """From `t` the peer stops driving the pins (5.11)."""

    TYPE: ClassVar[str] = "release"
    t: int
    pins: tuple[int, ...]


@dataclass(frozen=True)
class Adc:
    """From `t` the pad of `pin` sees `volts` (5.12)."""

    TYPE: ClassVar[str] = "adc"
    t: int
    pin: int
    volts: float


@dataclass(frozen=True)
class EthRx:
    """From `t` the access point puts this Ethernet frame on the air for the station (5.15)."""

    TYPE: ClassVar[str] = "eth_rx"
    t: int
    data: bytes


@dataclass(frozen=True)
class ConsoleRx:
    """From `t` these bytes are the host's, for the guest's USB-Serial/JTAG console, with
    `--console-port usb` (5.23)."""

    TYPE: ClassVar[str] = "console_rx"
    t: int
    data: bytes


@dataclass(frozen=True)
class HciRx:
    """From `t` this H4 packet, with its packet-type byte, is for the guest's Bluetooth host,
    which reads it at its next VHCI poll (5.22)."""

    TYPE: ClassVar[str] = "hci_rx"
    t: int
    data: bytes


@dataclass(frozen=True)
class WifiAp:
    """From `t` the access point is on the air, or off it (5.16)."""

    TYPE: ClassVar[str] = "wifi_ap"
    t: int
    on: bool


@dataclass(frozen=True)
class WifiSta:
    """From `t` the virtual station beside the access point is on the air, or off it (5.29)."""

    TYPE: ClassVar[str] = "wifi_sta"
    t: int
    on: bool


@dataclass(frozen=True)
class Power:
    """From `t` the board's supply is on, or off (5.17)."""

    TYPE: ClassVar[str] = "power"
    t: int
    on: bool


@dataclass(frozen=True)
class ChipReset:
    """At `t` the chip's EN pin is pulsed: a power-on reset of the chip alone (5.18). With a
    `cause`, the ROM's, a warm reset instead, with `hint` in the reset-reason hint register, 0 when
    `None`; neither goes on the wire when `None`."""

    TYPE: ClassVar[str] = "chip_reset"
    t: int
    cause: int | None = None
    hint: int | None = None


@dataclass(frozen=True)
class SdFault:
    """From `t` the SD card applies the rule `id` to the block operations it matches (5.20):
    `count` of them, or every one until cleared, on `blocks`, first and last, or any. For a
    delayed write, `power_loss` is what a power cut inside the delay leaves of the block: the
    "old" one, an "unreadable" one, or, with `None`, the new one."""

    TYPE: ClassVar[str] = "sd_fault"
    t: int
    id: int
    op: str
    action: str
    delay: int | None = None
    count: int | None = None
    blocks: tuple[int, int] | None = None
    power_loss: str | None = None


@dataclass(frozen=True)
class SdClear:
    """From `t` the SD card's rules `ids`, or all of them, are gone (5.20)."""

    TYPE: ClassVar[str] = "sd_clear"
    t: int
    ids: tuple[int, ...] | None = None


@dataclass(frozen=True)
class SdCardChange:
    """From `t` the SD card slot holds a card with the image file `image`, or, with `None`, no
    card (5.19)."""

    TYPE: ClassVar[str] = "sd_card"
    t: int
    image: str | None


@dataclass(frozen=True)
class I2cSet:
    """From `t` the I2C device at `address` on the bus of `sda` and `scl` holds `data` from
    `register` on (5.27)."""

    TYPE: ClassVar[str] = "i2c_set"
    t: int
    sda: int
    scl: int
    address: int
    register: int
    data: bytes


@dataclass(frozen=True)
class FlashDump:
    """The whole flash into the file of `--flash-out`, now, in this turn (5.21): the runner answers
    with `flash_dump_ack`, and the turn goes on."""

    TYPE: ClassVar[str] = "flash_dump"


@dataclass(frozen=True)
class FlashWrite:
    """The bytes of the file `path` into the flash at `offset`, now, in this turn, with the board's
    supply off (5.25): the runner answers with `flash_write_ack`, and the turn goes on."""

    TYPE: ClassVar[str] = "flash_write"
    offset: int
    path: str


@dataclass(frozen=True)
class LcdRead:
    """The pixels of the last frame of the RGB panel the runner has sent as `lcd_frame` into the
    file `path`, now, in this turn (5.28): the runner answers with `lcd_read_ack`, and the turn
    goes on."""

    TYPE: ClassVar[str] = "lcd_read"
    path: str


@dataclass(frozen=True)
class Wait:
    """The end of the peer's turn (5.13); `None` is no bound."""

    TYPE: ClassVar[str] = "wait"
    ack: int
    quiet_until: int | None
    latency: int | None


@dataclass(frozen=True)
class Stop:
    """The end of the peer's turn and of the run (5.14)."""

    TYPE: ClassVar[str] = "stop"


Event = WifiLink | UartTx | UartCfg | GpioOut | Reset | EthTx | HciTx
RunnerMessage = (
    RunnerHello
    | Event
    | Sync
    | Console
    | Warn
    | SdCardAck
    | SdOp
    | SdLost
    | I2cWriteOp
    | I2cReadOp
    | I2cSetAck
    | FlashDumpAck
    | FlashWriteAck
    | LcdFrame
    | LcdReadAck
    | Uptime
    | Sleep
    | Stats
)
Input = (
    UartRx
    | GpioIn
    | Release
    | Adc
    | EthRx
    | HciRx
    | ConsoleRx
    | WifiAp
    | WifiSta
    | Power
    | ChipReset
    | SdCardChange
    | SdFault
    | SdClear
    | I2cSet
)
HarnessMessage = HarnessHello | Input | FlashDump | FlashWrite | LcdRead | Wait | Stop
Message = RunnerMessage | HarnessMessage

_STATS_OPTIONAL = ("wifi", "rt_resyncs", "console_rx_lost", "sd_stall")

# The fields whose JSON name is not the attribute's.
JSON_NAMES = {"nbytes": "bytes"}


def as_json(message: Message | UartStats | WifiStats | SdStallStats) -> dict[str, Any]:
    """The message as the JSON object that goes on the socket."""
    obj: dict[str, Any] = {}
    if not isinstance(message, UartStats | WifiStats | SdStallStats):
        obj["type"] = message.TYPE
    for field in fields(message):
        value = getattr(message, field.name)
        # `stats.wifi` is there with `--wifi` only, `stats.rt_resyncs` with `--realtime` only,
        # `stats.console_rx_lost` with `--console-port usb` only, `stats.sd_stall` with
        # `--sd-stall` only; `chip_reset.cause` and `hint` with a warm reset only
        optional = (isinstance(message, Stats) and field.name in _STATS_OPTIONAL) or isinstance(
            message, ChipReset
        )
        if not (optional and value is None):
            obj[JSON_NAMES.get(field.name, field.name)] = _to_json(value)
    return obj


def _to_json(value: Any) -> Any:
    if isinstance(value, bytes):
        return base64.b64encode(value).decode("ascii")
    if isinstance(value, tuple):
        return [_to_json(item) for item in value]
    if isinstance(value, UartStats | WifiStats | SdStallStats):
        return as_json(value)
    return value


def encode(message: Message) -> bytes:
    """One line of NDJSON, newline included."""
    line = json.dumps(as_json(message), separators=(",", ":"), allow_nan=False).encode()
    if len(line) > MAX_LINE:
        raise ProtocolError(f"{message.TYPE} is {len(line)} bytes, over the {MAX_LINE}-byte line")
    return line + b"\n"


def decode(line: bytes, sender: Sender) -> Message:
    """The message on one line from `sender`, its newline stripped or not."""
    line = line.removesuffix(b"\n")
    if len(line) > MAX_LINE:
        raise ProtocolError(f"a line of {len(line)} bytes, over the {MAX_LINE}-byte limit")
    try:
        # Decoded first: given bytes, json.loads would take UTF-16 and UTF-32 too.
        obj = json.loads(
            line.decode("utf-8"), parse_constant=_no_constant, object_pairs_hook=_no_duplicates
        )
    except UnicodeDecodeError as error:
        raise ProtocolError(f"not UTF-8: {error}") from None
    except ValueError as error:
        raise ProtocolError(f"not JSON: {error}") from None
    if not isinstance(obj, dict):
        raise ProtocolError(f"not a JSON object: {_excerpt(line)}")
    kind = obj.get("type")
    decoder = DECODERS[sender].get(kind) if isinstance(kind, str) else None
    if decoder is None:
        raise ProtocolError(f"no message type {kind!r} from the {sender}: {_excerpt(line)}")
    try:
        return decoder(Fields(obj))
    except ProtocolError as error:
        raise ProtocolError(f"{kind}: {error}") from None


def decode_runner(line: bytes) -> RunnerMessage:
    """A message from the runner."""
    return cast(RunnerMessage, decode(line, "runner"))


def decode_harness(line: bytes) -> HarnessMessage:
    """A message from the harness, as the runner reads it."""
    return cast(HarnessMessage, decode(line, "harness"))


def _no_constant(name: str) -> None:
    raise ValueError(f"{name} is not a JSON number")


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) < len(pairs):
        names = [name for name, _ in pairs]
        raise ValueError(f"field {next(n for n in names if names.count(n) > 1)!r} given twice")
    return obj


def _excerpt(line: bytes) -> str:
    return repr(line[:120]) + ("..." if len(line) > 120 else "")


class Fields:
    """The fields of one JSON object, read with their types checked."""

    def __init__(self, obj: dict[str, Any]) -> None:
        self.obj = obj

    def _get(self, name: str) -> Any:
        value = self.obj.get(name)
        if value is None:
            raise ProtocolError(f"no {name}")
        return value

    def integer(self, name: str, minimum: int = 0) -> int:
        return _int(self._get(name), name, minimum)

    def opt_integer(self, name: str, minimum: int = 0) -> int | None:
        value = self.obj.get(name)
        return None if value is None else _int(value, name, minimum)

    def string(self, name: str) -> str:
        value = self._get(name)
        if not isinstance(value, str):
            raise ProtocolError(f"{name} is not a string: {value!r}")
        return value

    def opt_string(self, name: str) -> str | None:
        return None if self.obj.get(name) is None else self.string(name)

    def pins(self, name: str) -> tuple[int, ...]:
        return tuple(_int(pin, name, 0) for pin in self.array(name))

    def opt_integers(self, name: str) -> tuple[int, ...] | None:
        """An array of non-negative integers; None when absent or null."""
        if self.obj.get(name) is None:
            return None
        return tuple(_int(value, name, 0) for value in self.array(name))

    def levels(self, name: str) -> tuple[tuple[int, int], ...]:
        pairs = []
        for pair in self.array(name):
            if not (isinstance(pair, list) and len(pair) == 2):
                raise ProtocolError(f"{name} holds {pair!r}, not a [pin, level] pair")
            pin, level = _int(pair[0], name, 0), _int(pair[1], name, 0)
            if level > 1:
                raise ProtocolError(f"{name} holds level {level}; a level is 0 or 1")
            pairs.append((pin, level))
        return tuple(pairs)

    def array(self, name: str) -> list[Any]:
        value = self._get(name)
        if not isinstance(value, list):
            raise ProtocolError(f"{name} is not an array: {value!r}")
        return value

    def data(self, name: str) -> bytes:
        value = self.string(name)
        try:
            return base64.b64decode(value, validate=True)
        except binascii.Error as error:
            raise ProtocolError(f"{name} is not base64 ({error})") from None

    def boolean(self, name: str) -> bool:
        value = self._get(name)
        if not isinstance(value, bool):
            raise ProtocolError(f"{name} is not true or false: {value!r}")
        return value

    def choice(self, name: str, choices: tuple[str, ...]) -> str:
        value = self.string(name)
        if value not in choices:
            raise ProtocolError(f"{name} is {value!r}, not {' or '.join(choices)}")
        return value

    def pair(self, name: str) -> tuple[int, int] | None:
        """`[first, last]`, first not after last; None when absent or null."""
        if self.obj.get(name) is None:
            return None
        items = self.array(name)
        if len(items) != 2:
            raise ProtocolError(f"{name} is {items!r}, not [first, last]")
        first, last = (_int(item, name, 0) for item in items)
        if first > last:
            raise ProtocolError(f"{name} is {first} to {last}: the last before the first")
        return first, last

    def frame(self, name: str) -> bytes:
        data = self.data(name)
        if not ETH_MIN <= len(data) <= ETH_MAX:
            raise ProtocolError(
                f"{name} is an Ethernet frame of {len(data)} bytes; one without FCS has"
                f" {ETH_MIN} to {ETH_MAX}"
            )
        return data

    def packet(self, name: str) -> bytes:
        data = self.data(name)
        if not 1 <= len(data) <= HCI_MAX:
            raise ProtocolError(
                f"{name} is an H4 packet of {len(data)} bytes; esp32sim's VHCI carries 1 to"
                f" {HCI_MAX}"
            )
        return data

    def number(self, name: str) -> float:
        value = self._get(name)
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ProtocolError(f"{name} is not a number: {value!r}")
        if not math.isfinite(value):
            raise ProtocolError(f"{name} is not finite: {value!r}")
        return float(value)


def _int(value: Any, name: str, minimum: int) -> int:
    # bool is an int in Python, and true is not a number in JSON
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProtocolError(f"{name} is not an integer: {value!r}")
    if value < minimum:
        raise ProtocolError(f"{name} is {value}, below {minimum}")
    return value


def _runner_hello(f: Fields) -> RunnerHello:
    version = f.integer("version")
    if version != VERSION:
        # Whatever else it says is another version's.
        return RunnerHello(version)
    return RunnerHello(
        version, f.opt_string("chip"), f.opt_string("clock"), f.opt_string("esp32sim")
    )


def _harness_hello(f: Fields) -> HarnessHello:
    watch = () if f.obj.get("watch") is None else f.pins("watch")
    return HarnessHello(f.integer("version"), f.string("chip"), f.string("board"), watch)


def _uart_stats(value: Any) -> UartStats:
    if not isinstance(value, dict):
        raise ProtocolError(f"uart holds {value!r}, not an object")
    f = Fields(value)
    return UartStats(
        f.integer("port"),
        f.integer("tx_bytes"),
        f.integer("rx_bytes"),
        f.integer("rxfifo_ovf"),
        f.integer("frm_err"),
    )


def _wifi_stats(value: Any) -> WifiStats | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ProtocolError(f"wifi holds {value!r}, not an object")
    f = Fields(value)
    return WifiStats(
        f.integer("eth_tx"),
        f.integer("eth_tx_dropped"),
        f.integer("eth_rx"),
        f.integer("eth_rx_dropped"),
        f.integer("rx_dropped"),
    )


def _sd_stall_stats(value: Any) -> SdStallStats | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ProtocolError(f"sd_stall holds {value!r}, not an object")
    f = Fields(value)
    return SdStallStats(f.integer("count"), f.integer("ns"))


def _uptime(f: Fields) -> Uptime:
    earliest, latest = f.opt_integer("earliest"), f.opt_integer("latest")
    if (earliest is None) != (latest is None):
        raise ProtocolError("earliest and latest are both null or neither")
    if earliest is not None and latest is not None and latest < earliest:
        raise ProtocolError(f"latest is {latest}, before earliest {earliest}")
    return Uptime(f.integer("t"), earliest, latest)


def _sleep(f: Fields) -> Sleep:
    earliest, latest = f.integer("earliest"), f.integer("latest")
    if latest < earliest:
        raise ProtocolError(f"latest is {latest}, before earliest {earliest}")
    wakes = f.array("wakes")
    for wake in wakes:
        if wake not in WAKES:
            raise ProtocolError(f"wakes holds {wake!r}, not one of {', '.join(WAKES)}")
    if len(set(wakes)) != len(wakes):
        raise ProtocolError(f"wakes holds {wakes!r}, a wake twice")
    return Sleep(f.integer("t"), earliest, latest, tuple(wakes))


def _sd_op(f: Fields) -> SdOp:
    blocks = f.pair("blocks")
    if blocks is None:
        raise ProtocolError("no blocks")
    return SdOp(
        f.integer("t"),
        f.integer("fault"),
        f.choice("op", SD_OPS),
        blocks,
        f.choice("action", SD_ACTIONS),
        f.opt_integer("delay", 1),
        f.boolean("written"),
    )


def _i2c(f: Fields, kind: type[I2cWriteOp] | type[I2cReadOp]) -> I2cWriteOp | I2cReadOp:
    data = f.data("data")
    if not data:
        raise ProtocolError("no byte in data")
    register = f.opt_integer("register")
    if register is not None and register >= I2C_SET_MAX:
        raise ProtocolError(f"register is {register}, over 65535")
    return kind(
        f.integer("t"),
        f.integer("sda"),
        f.integer("scl"),
        _address(f),
        register,
        data,
    )


def _digest(digest: str) -> str:
    """The `digest` of an `lcd_frame` or an `lcd_read_ack`: 16 lowercase hexadecimal digits."""
    if len(digest) != 16 or any(c not in "0123456789abcdef" for c in digest):
        raise ProtocolError(f"digest is {digest!r}, not 16 lowercase hexadecimal digits")
    return digest


def _lcd_frame(f: Fields) -> LcdFrame:
    return LcdFrame(
        f.integer("t"), f.integer("width", 1), f.integer("height", 1), _digest(f.string("digest"))
    )


def _lcd_read_ack(f: Fields) -> LcdReadAck:
    width, height = f.opt_integer("width", 1), f.opt_integer("height", 1)
    digest = f.opt_string("digest")
    if len({width is None, height is None, digest is None}) != 1:
        raise ProtocolError("width, height and digest are all null or none of them")
    return LcdReadAck(
        f.integer("t"),
        width,
        height,
        None if digest is None else _digest(digest),
        f.opt_string("error"),
    )


def _address(f: Fields) -> int:
    address = f.integer("address")
    if address > 0x7F:
        raise ProtocolError(f"address is {address}, not a 7-bit address")
    return address


def _i2c_set(f: Fields) -> I2cSet:
    """An `i2c_set`, checked as the runner checks it without the device."""
    register = f.integer("register")
    if register >= I2C_SET_MAX:
        raise ProtocolError(f"register is {register}, over 65535")
    data = f.data("data")
    if not 1 <= len(data) <= I2C_SET_MAX:
        raise ProtocolError(f"{len(data)} bytes of data; one sets 1 to {I2C_SET_MAX}")
    for name in ("sda", "scl"):
        if f.integer(name) > 63:
            raise ProtocolError(f"{name} is {f.integer(name)}, not a GPIO number")
    return I2cSet(f.integer("t"), f.integer("sda"), f.integer("scl"), _address(f), register, data)


def _chip_reset(f: Fields) -> ChipReset:
    """A `chip_reset`, checked as the runner checks it without the chip: a `hint` only with a
    `cause`, no cause 1, and both 32-bit."""
    cause, hint = f.opt_integer("cause"), f.opt_integer("hint")
    if cause is None and hint is not None:
        raise ProtocolError("a hint without a cause")
    if cause == 1:
        raise ProtocolError("cause 1 is a power-on's; a chip_reset without a cause is one")
    for name, value in (("cause", cause), ("hint", hint)):
        if value is not None and value > 0xFFFF_FFFF:
            raise ProtocolError(f"{name} is over 32 bits: {value}")
    return ChipReset(f.integer("t"), cause, hint)


def _sd_fault(f: Fields) -> SdFault:
    """An `sd_fault`, checked as the runner checks it without the card."""
    op = f.choice("op", SD_OPS)
    action = f.choice("action", SD_ACTIONS)
    delay = f.opt_integer("delay")
    if action == "error":
        if op == "erase":
            raise ProtocolError("an erase cannot fail, only be delayed")
        if delay is not None:
            raise ProtocolError("an error takes no delay")
    elif action == "observe":
        if delay is not None:
            raise ProtocolError("an observe takes no delay")
    elif delay is None:
        raise ProtocolError("a delay takes delay")
    elif not 1 <= delay <= SD_DELAY_MAX:
        raise ProtocolError(f"a delay of {delay} ns; one is 1 ns to {SD_DELAY_MAX} ns (10 s)")
    count = f.opt_integer("count", 1)
    if count is not None and count > SD_COUNT_MAX:
        raise ProtocolError(f"a count of {count}; one is at most {SD_COUNT_MAX}")
    power_loss = None if f.opt_string("power_loss") is None else f.choice("power_loss", SD_LEFT)
    if power_loss is not None and (op, action) != ("write", "delay"):
        raise ProtocolError("power_loss goes with a delayed write only")
    return SdFault(
        f.integer("t"), f.integer("id"), op, action, delay, count, f.pair("blocks"), power_loss
    )


def _stats(f: Fields) -> Stats:
    return Stats(
        t=f.integer("t"),
        end=f.string("end"),
        resets=f.integer("resets"),
        turns=f.integer("turns"),
        uart=tuple(_uart_stats(entry) for entry in f.array("uart")),
        unrouted_rx_bytes=f.integer("unrouted_rx_bytes"),
        inputs_on_output=f.integer("inputs_on_output"),
        inputs_not_applied=f.integer("inputs_not_applied"),
        rx_bytes_not_paced=f.integer("rx_bytes_not_paced"),
        instructions=f.integer("instructions"),
        stop=f.opt_string("stop"),
        detail=f.opt_string("detail"),
        wifi=_wifi_stats(f.obj.get("wifi")),
        rt_resyncs=f.opt_integer("rt_resyncs"),
        console_rx_lost=f.opt_integer("console_rx_lost"),
        sd_stall=_sd_stall_stats(f.obj.get("sd_stall")),
    )


DECODERS: dict[Sender, dict[str, Callable[[Fields], Message]]] = {
    "runner": {
        "hello": _runner_hello,
        "uart_tx": lambda f: UartTx(
            f.integer("seq", 1),
            f.integer("t"),
            f.integer("port"),
            f.pins("tx_pins"),
            f.opt_integer("baud", 1),
            f.data("data"),
        ),
        "uart_cfg": lambda f: UartCfg(
            f.integer("seq", 1),
            f.integer("t"),
            f.integer("port"),
            f.pins("tx_pins"),
            f.opt_integer("rx_pin"),
            f.opt_integer("baud", 1),
        ),
        "gpio_out": lambda f: GpioOut(
            f.integer("seq", 1),
            f.integer("t"),
            f.levels("changes"),
            f.pins("enabled"),
            f.pins("output"),
        ),
        "reset": lambda f: Reset(
            f.integer("seq", 1), f.integer("t"), f.integer("cause"), f.integer("hint")
        ),
        "wifi_link": lambda f: WifiLink(f.integer("seq", 1), f.integer("t"), f.boolean("ready")),
        "eth_tx": lambda f: EthTx(f.integer("seq", 1), f.integer("t"), f.frame("data")),
        "hci_tx": lambda f: HciTx(f.integer("seq", 1), f.integer("t"), f.packet("data")),
        "sync": lambda f: Sync(f.integer("t")),
        "console": lambda f: Console(f.integer("t"), f.data("data")),
        "warn": lambda f: Warn(
            f.integer("t"),
            f.string("kind"),
            f.string("detail"),
            f.opt_integer("port"),
            f.opt_integer("pin"),
            f.opt_integer("baud"),
            f.opt_integer("bytes"),
        ),
        "sd_op": _sd_op,
        "sd_lost": lambda f: SdLost(
            f.integer("t"), f.integer("fault"), f.integer("block"), f.choice("left", SD_LEFT)
        ),
        "i2c_write": lambda f: _i2c(f, I2cWriteOp),
        "i2c_read": lambda f: _i2c(f, I2cReadOp),
        "i2c_set_ack": lambda f: I2cSetAck(
            f.integer("t"), f.integer("sda"), f.integer("scl"), _address(f), f.boolean("applied")
        ),
        "sd_card_ack": lambda f: SdCardAck(
            f.integer("t"), f.opt_string("image"), f.opt_string("error")
        ),
        "flash_dump_ack": lambda f: FlashDumpAck(f.integer("t"), f.opt_string("error")),
        "flash_write_ack": lambda f: FlashWriteAck(f.integer("t"), f.opt_string("error")),
        "lcd_frame": _lcd_frame,
        "lcd_read_ack": _lcd_read_ack,
        "uptime": _uptime,
        "sleep": _sleep,
        "stats": _stats,
    },
    "harness": {
        "hello": _harness_hello,
        "uart_rx": lambda f: UartRx(
            f.integer("t"), f.integer("pin"), f.integer("baud", 1), f.data("data")
        ),
        "gpio_in": lambda f: GpioIn(f.integer("t"), f.levels("levels")),
        "release": lambda f: Release(f.integer("t"), f.pins("pins")),
        "adc": lambda f: Adc(f.integer("t"), f.integer("pin"), f.number("volts")),
        "eth_rx": lambda f: EthRx(f.integer("t"), f.frame("data")),
        "hci_rx": lambda f: HciRx(f.integer("t"), f.packet("data")),
        "console_rx": lambda f: ConsoleRx(f.integer("t"), f.data("data")),
        "wifi_ap": lambda f: WifiAp(f.integer("t"), f.boolean("on")),
        "wifi_sta": lambda f: WifiSta(f.integer("t"), f.boolean("on")),
        "power": lambda f: Power(f.integer("t"), f.boolean("on")),
        "chip_reset": _chip_reset,
        "sd_fault": _sd_fault,
        "sd_clear": lambda f: SdClear(f.integer("t"), f.opt_integers("ids")),
        "sd_card": lambda f: SdCardChange(f.integer("t"), f.opt_string("image")),
        "i2c_set": _i2c_set,
        "wait": lambda f: Wait(
            f.integer("ack"), f.opt_integer("quiet_until"), f.opt_integer("latency")
        ),
        "flash_dump": lambda f: FlashDump(),
        "flash_write": lambda f: FlashWrite(f.integer("offset"), f.string("path")),
        "lcd_read": lambda f: LcdRead(f.string("path")),
        "stop": lambda f: Stop(),
    },
}


def handshake(
    runner: RunnerHello, *, chip: str, board: str, watch: Iterable[int]
) -> tuple[HarnessHello, str | None]:
    """The harness's answer to the runner's `hello`, and what is wrong with the runner's, or
    None. The answer goes out also on a mismatch: it carries the harness's version and chip, so
    the runner finds the mismatch too and ends the run with its `stats` (§4)."""
    answer = HarnessHello(VERSION, chip, board, tuple(sorted(set(watch))))
    if runner.version != VERSION:
        return answer, (
            f"the runner speaks link protocol version {runner.version}, the harness {VERSION}"
        )
    if runner.chip != chip:
        return answer, f"the runner emulates chip {runner.chip!r}, the board profile is {chip!r}"
    if runner.clock is None or runner.esp32sim is None:
        missing = "clock" if runner.clock is None else "esp32sim"
        return answer, f"the runner's hello has no {missing}"
    return answer, None
