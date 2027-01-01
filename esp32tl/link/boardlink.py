"""`BoardLink`: the harness's end of the link, between the runner and the board's interfaces.

It reads the runner's messages to end of file and writes only in its own turns, each ended by
exactly one `wait` (`docs/protocol.md` §4; section numbers below are that document's). Events go
to the interfaces on the pins they touch, as they arrive; what the interfaces answer, and what
they send unprompted, bytes or GPIO levels, go out in the next turn, none stamped before its
`sync`. The turn's `wait` bounds the next one with the minimum `quiet_until` and the minimum
`latency` over the interfaces, `None` counting as no bound (§7).

A link made with a `hold` asks it at the start of every turn, the first at `t = 0` before the
guest's first instruction (§6, rule 4), and takes the turn only once it returns: the `esp32sim`
backend holds the run there for as long as the test is not waiting, and emulated time does not
move meanwhile. What the hold returns bounds the next turn, as an interface's `quiet_until` does,
and `None` ends the run with `stop`; a `RunTo` bounds it with a `latency` too, as an interface's
`latency` does, so that a turn comes soon after each event of the runner's. With `console`, the
guest's console reaches it as the runner's `console` messages carry it (`--console socket` or
`both`).

With `--wifi`, the Ethernet frames the station sends (`eth_tx`) go to the one interface that is the
network behind the access point (`Interface.ethernet`), a frame per call, and what it answers goes
in as `eth_rx`, a frame per output. With `--sd-spi`, the one interface that is the SD card slot
(`Interface.card_slot`) changes the card in it with its `inputs` (`sd_card`), and gets what the
runner says the slot holds after each change (`sd_card_ack`). With `--bt`, the H4 packets the
guest's Bluetooth host sends (`hci_tx`) go to the one interface that is its controller
(`Interface.bluetooth`), a packet per call, and what it answers goes in as `hci_rx`, a packet per
output. With `--console-port usb`, and on a chip whose UARTs have no pins in esp32sim, what the
one interface that is the console without pins (`Interface.pinless_console`) sends goes in as
`console_rx`.

The backend can also switch the board's supply and pulse the chip's EN pin (`board_input`): the
message goes out in the harness's answer to the turn the link is held at, or to the first turn
before the run reaches it, before what the interfaces send. Every `reset` the
runner sends is kept in `resets`, in order, and given to `on_reset`. Where each boot's uptime
counter counted zero (`uptime`) is kept in `uptimes`, by boot number, the runner's last word on
each boot, and when each boot went into deep sleep (`sleep`) in `sleeps`, by boot number, in
order; a second `sleep` in one boot is an error.

What the runner reports of the SD card's fault rules (`sd_op`, `sd_lost`) goes to the same
interface, which alone may send `sd_fault` and `sd_clear`.

With `--i2c-device`, each interface that is an I2C bus (`Interface.i2c_bus`, its SDA and SCL) gets
what the guest wrote to its devices and read from them (`i2c_write`, `i2c_read`), and alone may
change their bytes (`i2c_set`); two interfaces on one bus's pins are refused.

A hold may also ask for the flash (`flash_dump`, 5.21), write a file into it with the board's
supply off (`flash_write`, 5.25), or ask for the pixels of the RGB panel's last frame (`lcd_read`,
5.28), in the turn it holds: the link sends the message, reads to the runner's `flash_dump_ack`,
`flash_write_ack` or `lcd_read_ack` and gives it to the hold, which holds the same turn on. They go
out after the board's inputs the turn holds so far, so that the runner has the `power` that
switched the supply off before it.

Each frame of the RGB panel that changed its picture, or came first in its boot (`lcd_frame`), is
kept in `frames`, in order; an `lcd_read_ack` must name the last of them.

Warnings and the run's `stats` are kept for the test report. What the harness finds wrong with
the run is kept in `error`, the first cause only; the harness then ends the run with `stop` at the
runner's next turn, and still reads to end of file. A `frm_err` warning is such an error: bytes
sent at another baud than the guest's UART receives at would otherwise be lost in silence. It is
none when the interface whose RX pin it is takes frame errors (`Interface.takes_frame_errors`):
the link tells it of them (`frame_errors`), and the run goes on.

A UART interface's output goes in at its wire's `baud`, or at the rate it gives as a third item,
`(t, bytes, baud)`, each output at its own: the runner paces each `uart_rx` at its own rate, behind
what is on the line already (6.1). An interface without a line has no rate to give.
"""

import socket
import traceback
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from esp32tl.link.protocol import (
    MAX_LINE,
    Adc,
    ChipReset,
    Console,
    ConsoleRx,
    EthRx,
    EthTx,
    Event,
    FlashDump,
    FlashDumpAck,
    FlashWrite,
    FlashWriteAck,
    GpioIn,
    GpioOut,
    HarnessMessage,
    HciRx,
    HciTx,
    I2cReadOp,
    I2cSet,
    I2cSetAck,
    I2cWriteOp,
    Input,
    LcdFrame,
    LcdRead,
    LcdReadAck,
    Power,
    ProtocolError,
    Release,
    Reset,
    RunnerHello,
    RunnerMessage,
    SdCardAck,
    SdCardChange,
    SdClear,
    SdFault,
    SdLost,
    SdOp,
    Sleep,
    Stats,
    Stop,
    Sync,
    UartCfg,
    UartRx,
    UartTx,
    Uptime,
    Wait,
    Warn,
    WifiAp,
    WifiLink,
    WifiSta,
    as_json,
    decode_harness,
    decode_runner,
    encode,
    handshake,
)

# `out` of the ESP32 or `in` to it, as in the recording format (plan 4.3).
Direction = Literal["in", "out"]

# What an interface sends into the chip: from `t`, in nanoseconds, these bytes.
Output = tuple[int, bytes]
# The same at a line rate of its own, `baud`, a positive int: a UART interface's only.
OutputAtRate = tuple[int, bytes, int]


@dataclass(frozen=True)
class Wire:
    """A UART interface's pins, as the board profile gives them. `tx` is the ESP32's TX pin,
    where the guest's bytes come out; `rx` its RX pin, where the interface's go in; either may
    be missing (a GNSS receiver that takes no commands has no `tx`). `baud` is the interface's
    own line rate, which its bytes go in at unless an output gives its own."""

    tx: int | None
    rx: int | None
    baud: int

    @property
    def pins(self) -> frozenset[int]:
        return frozenset(pin for pin in (self.tx, self.rx) if pin is not None)


class Interface:
    """One wire of the board, as `BoardLink` drives it: a UART on `wire`, or GPIO lines.

    A UART interface receives `(t_ns, direction, bytes)` and returns `(t_ns, bytes)` (plan §3),
    or `(t_ns, bytes, baud)` for bytes that go in at `baud` rather than at the wire's;
    an interface without a `wire` has no UART, and sends GPIO levels through `inputs`. It sees
    times on the backend's clock and nothing else of the backend, so it cannot tell the emulator
    from a real board but through that clock. The defaults are an interface with nothing behind
    it: it hears everything and says nothing.

    `BoardLink` calls it from the link's thread only, never while it is answering another call.
    """

    def __init__(self, name: str, wire: Wire | None) -> None:
        self.name = name
        self.wire = wire

    @property
    def lossless(self) -> bool:
        """Whether UART receive overflow must fail this route's run."""
        return False

    def instant(self, t: int) -> str:
        """`t`, nanoseconds, as the link's errors about this interface's times write it: as
        nanoseconds, `1500 ns`, unless the interface states its times otherwise."""
        return in_ns(t)

    def _station_link(self, t: int, ready: bool) -> bool:
        """A virtual station's data-link transition; other interfaces ignore it. Whether the
        frames the interface sent, and the link holds until their time, were for that station: it
        has not heard them, and they are dropped."""
        return False

    @property
    def ethernet(self) -> bool:
        """Whether the interface is the network behind the Wi-Fi access point: it has no wire,
        `receive` gets each Ethernet frame the station sends (`eth_tx`), and each output it
        returns is one frame for the station (`eth_rx`). Its `inputs` may switch the access
        point (`wifi_ap`) and the virtual station beside it (`wifi_sta`)."""
        return False

    @property
    def bluetooth(self) -> bool:
        """Whether the interface is the guest's Bluetooth controller, with `--bt`: it has no wire,
        `receive` gets each H4 packet the guest's host sends (`hci_tx`), with its packet-type
        byte, and each output it returns is one H4 packet for the host (`hci_rx`), at most
        `HCI_MAX` bytes."""
        return False

    @property
    def pinless_console(self) -> bool:
        """Whether the interface is the guest's console without pins: its USB-Serial/JTAG
        controller, with `--console-port usb`, or UART0 on a chip whose UARTs have no pins in
        esp32sim (the ESP32-P4 and the ESP32-S31). It has no wire, the guest's output reaches the
        link's `console`, and each output it returns goes in as `console_rx`: the runner takes it
        into the controller with no line rate, or into UART0 at its baud rate."""
        return False

    @property
    def card_slot(self) -> bool:
        """Whether the interface is the SD card slot: it has no wire, its `inputs` may change the
        card in it (`sd_card`), and `card_changed` gets what the runner says the slot holds after
        each change (`sd_card_ack`). Its `inputs` may also be fault rules for the card (`sd_fault`,
        `sd_clear`), `sd_op` gets each operation they met, and `sd_lost` each block the card lost
        its power in the write of."""
        return False

    @property
    def i2c_bus(self) -> tuple[int, int] | None:
        """The SDA and SCL pins of the I2C bus the interface is, or `None`: it has no wire, its
        `inputs` may change the bytes of the devices on the bus (`i2c_set`), and `i2c_transfer`
        gets each write and read of them (`i2c_write`, `i2c_read`)."""
        return None

    @property
    def pins(self) -> frozenset[int]:
        """The GPIOs the interface is wired to, which the link watches: its wire's."""
        return frozenset() if self.wire is None else self.wire.pins

    def receive(self, t: int, direction: Direction, data: bytes) -> Iterable[Output | OutputAtRate]:
        """`data` crossed the wire at `t`, `out` of the ESP32 (what the guest transmitted). The
        bytes of one wire come in order but cut anywhere: where one call ends carries no meaning
        but the `t` of the next (protocol 5.2), so requests are found by their terminator.
        Returns the answers, each stamped at least `latency()` after the request it answers."""
        return ()

    def arrive(self, now: int) -> None:
        """What has come due by `now` reaches the interface's far end, asked at the start of every
        turn, before the hold, so that the test holding this turn sees it. It sends nothing: what
        it makes goes out in `poll`, after the hold."""

    def poll(self, now: int) -> Iterable[Output | OutputAtRate]:
        """What the interface sends unprompted, asked at every turn; none stamped before `now`.
        Its outputs may lie in the future: the runner queues them (protocol §8)."""
        return ()

    def transmitted(self, t: int, baud: int | None, data: bytes) -> None:
        """The guest's UART transmits `data`, the bytes of the next `receive`, at `baud`, `None`
        when it has none set: the rate of the `uart_tx`, which `configured` does not give when two
        ports share the wire. Raising fails the run, and `receive` does not come."""

    def inputs(self, now: int) -> Iterable[Input]:
        """The GPIO inputs (`gpio_in`, `release`) the interface sends in the turn at `now`, on
        its own pins, asked at every turn after `poll`; none stamped before `now`."""
        return ()

    def quiet_until(self) -> int | None:
        """Before this time the interface sends nothing unprompted; `None` when it has nothing
        scheduled. Asked after `poll(now)`, and must be later than `now`."""
        return None

    def latency(self) -> int | None:
        """The shortest time in which the interface answers what it receives, in nanoseconds;
        `None` when it answers nothing."""
        return None

    def configured(self, t: int, baud: int | None, transmits: bool, receives: bool) -> None:
        """The guest's UART routes on this wire changed at `t`: `transmits` whether a UART's TX
        reaches `wire.tx`, `receives` whether a UART's RX listens on `wire.rx`, and `baud` the
        route's rate (`None` while unset, or when no route touches the wire), the receiving
        route's when two ports share the wire. The interface's bytes still go in at `wire.baud`,
        its own line rate, or at the rate each output gives: a mismatch reaches the UART as the
        frame error it is (protocol 11.6), and this is how a receive-only interface can tell one
        before the `frm_err` warning."""

    @property
    def takes_frame_errors(self) -> bool:
        """Whether a `frm_err` on this interface's RX pin goes to `frame_errors`, and the run goes
        on, rather than failing the run."""
        return False

    def frame_errors(self, t: int, count: int, baud: int | None) -> None:
        """`count` bytes this interface sent from `t` on were dropped as frame errors on its RX
        pin (a `frm_err` warning, merged): the guest's UART receives there at `baud`, `None`
        with none set. Called only when `takes_frame_errors`; raising fails the run."""

    def driven(self, t: int, changes: Sequence[tuple[int, int]], enabled: frozenset[int]) -> None:
        """The guest changed the output of this interface's pins at `t`: the `[pin, level]`
        changes in the order written, and the pins whose output driver is enabled after them."""

    def sd_op(self, message: SdOp) -> None:
        """One of the interface's SD fault rules met a block operation (`sd_op`)."""

    def sd_lost(self, message: SdLost) -> None:
        """The card lost its power in the middle of a write one of the interface's SD fault rules
        delayed, and holds the old block, or one that cannot be read (`sd_lost`)."""

    def card_changed(self, t: int, image: str | None, error: str | None) -> None:
        """The runner applied the slot's next `sd_card` at `t`, in the order they were sent: the
        slot holds the image file `image` now, or no card; `error` says why it refused the
        change, which left the slot as it was."""

    def i2c_transfer(self, message: I2cWriteOp | I2cReadOp) -> None:
        """The guest wrote to a device on the interface's I2C bus, or read from one, as the
        runner reported it once the transfer ended."""

    def i2c_set_acked(self, message: I2cSetAck) -> None:
        """The runner put the interface's next `i2c_set` into its device, or dropped it, in the
        order they were sent."""


@dataclass(frozen=True)
class RunTo:
    """What a hold returns to let the run go on to `until` at the latest, and to a turn no
    later than `latency` after each event: the link folds `latency` into the turn's `wait` with
    the interfaces' (5.13). The hold answers no event, so a promise it makes cannot be broken."""

    until: int
    latency: int


# What a hold may ask of the runner in the turn it holds, and the runner's answers to it.
Request = FlashDump | FlashWrite | LcdRead
Answer = FlashDumpAck | FlashWriteAck | LcdReadAck
ANSWERS: dict[type[Request], type[Answer]] = {
    FlashDump: FlashDumpAck,
    FlashWrite: FlashWriteAck,
    LcdRead: LcdReadAck,
}


class Hold(Protocol):
    """What holds the run in the harness's turns: the test's clock."""

    def turn(self, now: int) -> int | RunTo | Request | None:
        """Called at the start of the turn at `now`, before the interfaces are polled; returns,
        once the run may go on, the latest time of the next turn, later than `now`, or a `RunTo`
        that adds a `latency`, or `None` to end the run with `stop` in this turn. Or a `Request`,
        `FlashDump`, `FlashWrite` or `LcdRead`, for the link to send it to the runner in this
        turn, and call `answered` with its answer."""
        ...

    def answered(self, ack: Answer) -> int | RunTo | Request | None:
        """The runner has answered the `Request` that `turn`, or this, returned; returns as `turn`
        does, in the same turn."""
        ...


class LinkError(Exception):
    """What the harness found wrong with the run: the runner broke the protocol, or an
    interface broke its promises or raised."""


# How errors name the hold and the console's reader.
HOLD = "the test's clock"
CONSOLE = "the console"

# The most bytes one `uart_rx` carries: 512 KiB is 683 KiB of base64, well within the 1 MiB
# line. A longer output goes out as several messages of the same `t`, which the runner paces one
# after another on the line, as one (protocol 6, rule 5).
UART_RX_CHUNK = 512 * 1024


class BoardLink:
    """The link to one run of the runner, on the board profile `board` of `chip`, with its
    `interfaces`. `watch`, sent in the harness's `hello`, is their pins. `on_error` is called
    once, from the link's thread, when the harness finds the run wrong, so that the backend can
    end the run without waiting for the runner's next turn. `hold` holds every turn until it
    returns, and bounds the next. `console` is called with the `t` and the bytes of every
    `console` message. With `clock`, or a way to ask it when the runner says hello, a runner whose
    `hello` names another clock fails the link.
    `on_reset` is called, from the link's thread, with every `reset` the runner sends."""

    def __init__(
        self,
        board: str,
        interfaces: Sequence[Interface] = (),
        *,
        chip: str = "esp32",
        on_error: Callable[[str], None] | None = None,
        hold: Hold | None = None,
        console: Callable[[int, bytes], None] | None = None,
        clock: str | Callable[[], str] | None = None,
        on_reset: Callable[[Reset], None] | None = None,
    ) -> None:
        owners: dict[int, str] = {}
        for interface in interfaces:
            for pin in interface.pins:
                if isinstance(pin, bool) or not isinstance(pin, int) or pin < 0:
                    raise ValueError(
                        f"the pins of {interface.name} hold {pin!r}, not a GPIO number"
                    )
                if pin in owners:
                    raise ValueError(f"GPIO {pin} is on {owners[pin]} and {interface.name}")
                owners[pin] = interface.name
        ethernet = [interface.name for interface in interfaces if interface.ethernet]
        if len(ethernet) > 1:
            raise ValueError(f"one network behind the access point, not {', '.join(ethernet)}")
        controllers = [interface.name for interface in interfaces if interface.bluetooth]
        if len(controllers) > 1:
            raise ValueError(f"one Bluetooth controller, not {', '.join(controllers)}")
        slots = [interface.name for interface in interfaces if interface.card_slot]
        if len(slots) > 1:
            raise ValueError(f"one SD card slot, not {', '.join(slots)}")
        buses: dict[tuple[int, int], str] = {}
        for interface in interfaces:
            bus = interface.i2c_bus
            if bus is None:
                continue
            if bus in buses:
                raise ValueError(
                    f"the I2C bus on SDA GPIO {bus[0]}, SCL GPIO {bus[1]} is {buses[bus]} and"
                    f" {interface.name}"
                )
            buses[bus] = interface.name
        self.board = board
        self.chip = chip
        self._clock = clock
        self.interfaces = tuple(interfaces)
        self._watched = frozenset(owners)
        self.watch = tuple(sorted(self._watched))
        self.on_error = on_error
        self.hold = hold
        self.console = console
        self.on_reset = on_reset
        # The chip's resets, as the runner reported them.
        self.resets: list[Reset] = []
        # Where each boot's uptime counter counted zero, by boot number, as the runner last said.
        self.uptimes: dict[int, Uptime] = {}
        # When each boot went into deep sleep, by boot number, in order: one per boot at most.
        self.sleep_boots: list[int] = []
        self.sleeps: dict[int, Sleep] = {}
        # The RGB panel's frames that changed its picture or came first in their boot, in order.
        self.frames: list[LcdFrame] = []
        # The board's own inputs for the next turn: its supply switched, its EN pulsed.
        self._board_inputs: list[Power | ChipReset] = []
        # What the run told and what the harness found, read once `run` has returned.
        self.runner: RunnerHello | None = None
        self.warnings: list[Warn] = []
        self.stats: Stats | None = None
        self.turns = 0
        self.error: str | None = None
        self.error_traceback: str | None = None
        self.connected = False
        # The turn a `flash_dump`, a `flash_write` or an `lcd_read` is out in, and the answer it
        # asks for, until the runner sends it.
        self._asking: tuple[int, type[Answer]] | None = None
        self._seq = 0
        self._t = 0
        self._stopped = False
        self._routes: dict[int, UartCfg] = {}
        # What each interface was last told of its wire's routes; before the first uart_cfg,
        # every port has no pins and no baud (5.3).
        self._configured: list[tuple[int | None, bool, bool]] = [(None, False, False)] * len(
            self.interfaces
        )
        self._enabled: frozenset[int] = frozenset()
        self._answers: list[tuple[Interface, int, bytes, int | None]] = []
        # Where each UART interface's line rate changed, `(t, baud)` in the order sent, an entry
        # only when the rate is not the one before: what the frm_err message names.
        self._rates: dict[Interface, list[tuple[int, int]]] = {}

    @property
    def clock(self) -> str | None:
        """The clock the runner's `hello` must name, if any."""
        return self._clock() if callable(self._clock) else self._clock

    def board_input(self, message: Power | ChipReset) -> None:
        """Sends `message` in the harness's answer to the turn the link is held at, or to the
        first turn before the run reaches it, ahead of the interfaces' inputs; its `t` must not
        be before that turn's. Called from the test's thread while the hold keeps the link in a
        turn, or before the run's first turn."""
        self._board_inputs.append(message)

    def run(self, conn: socket.socket) -> None:
        """Reads the runner's messages from `conn` to end of file, writing the harness's in its
        turns, whatever has gone wrong: the runner sends its `stats` before it closes the link,
        also after a mismatched handshake. Leaves `conn` open."""
        # Here only: "connected" is what the report's "never connected" is about.
        self.connected = True
        writable = True
        with conn.makefile("rb") as stream:
            while line := stream.readline(MAX_LINE + 1):
                if not line.endswith(b"\n"):
                    if len(line) > MAX_LINE:
                        self._fail(f"the runner sent a line of more than {MAX_LINE} bytes")
                        while line and not line.endswith(b"\n"):
                            line = stream.readline(MAX_LINE + 1)
                        if line:
                            continue
                    self._fail("the link ended inside a line: the runner died mid-message")
                    break
                try:
                    message = decode_runner(line)
                except ProtocolError as error:
                    self._fail(f"the runner sent a malformed message: {error}")
                    continue
                replies = self.receive(message)
                if not (replies and writable):
                    continue
                try:
                    payload = b"".join(encode(reply) for reply in replies)
                except Exception as error:
                    # Unreachable with checked inputs; were it reached, the runner would wait
                    # for a turn that never ends.
                    self._fail(f"the harness cannot encode its turn: {_raised(error)}", error)
                    payload = b""
                    if self._awaits_answer(message):
                        self._stopped = True
                        payload = encode(Stop())
                if payload:
                    try:
                        conn.sendall(payload)
                    except OSError:
                        # The runner closed its end in the harness's turn, as it does on SIGTERM
                        # (protocol §9): what it sends before end of file is still to be read.
                        writable = False

    def receive(self, message: RunnerMessage) -> list[HarnessMessage]:
        """Takes the runner's next message; returns what the harness writes now, which is
        something only at the handshake and at the end of the runner's turn. Never raises:
        whatever goes wrong is the link's `error`, and the run ends at the next turn."""
        try:
            return self._receive(message)
        except LinkError as error:
            self._fail(str(error), error.__cause__)
        except Exception as error:
            # A fault of the harness's own: it fails the link all the same, so that the runner
            # is not left waiting for a turn that never ends.
            self._fail(f"the harness failed on {message.TYPE}: {_raised(error)}", error)
        if self._awaits_answer(message):
            self._stopped = True
            return [Stop()]
        return []

    def _awaits_answer(self, message: RunnerMessage) -> bool:
        """Whether the runner stays in the turn after `message` until the harness writes, and the
        harness has not stopped the run yet: a turn left without an answer never ends."""
        return isinstance(message, Sync | Answer) and not self._stopped

    def _receive(self, message: RunnerMessage) -> list[HarnessMessage]:
        if self.stats is not None:
            raise LinkError(f"the runner sent {message.TYPE} after its stats")
        if self.runner is None:
            if not isinstance(message, RunnerHello):
                raise LinkError(f"the runner's first message is {message.TYPE}, not hello")
            self.runner = message
            answer, mismatch = handshake(
                message, chip=self.chip, board=self.board, watch=self.watch
            )
            if mismatch is not None:
                # Not on_error: the runner finds the mismatch in the answer and ends the run
                # itself, with the exit code that says so (§4).
                self._fail(mismatch, notify=False)
            elif self.clock is not None and message.clock != self.clock:
                # The interfaces' times are on the backend's clock: the run would not be.
                self._fail(f"the runner's clock is {message.clock}, the backend's {self.clock}")
            return [answer]
        if isinstance(message, RunnerHello):
            raise LinkError("the runner sent a second hello")
        if isinstance(message, Warn):
            self.warnings.append(message)
        elif isinstance(message, Stats):
            self.stats = message
        if self.error is not None:
            # Only the end of the run is of interest now.
            if self._awaits_answer(message):
                self._stopped = True
                return [Stop()]
            return []
        if message.t < self._t:
            raise LinkError(
                f"the runner sent {message.TYPE} at {message.t} ns after a message at {self._t} ns"
            )
        self._t = message.t
        if isinstance(message, Event):
            if message.seq != self._seq + 1:
                raise LinkError(
                    f"the runner sent {message.TYPE} with seq {message.seq} after {self._seq}"
                )
            self._seq = message.seq
        if isinstance(message, UartTx):
            self._uart_tx(message)
        elif isinstance(message, WifiLink):
            for interface in self.interfaces:
                if interface.ethernet and interface._station_link(message.t, message.ready):
                    self._answers = [a for a in self._answers if a[0] is not interface]
        elif isinstance(message, EthTx | HciTx):
            self._packet(message)
        elif isinstance(message, UartCfg):
            self._uart_cfg(message)
        elif isinstance(message, GpioOut):
            self._gpio_out(message)
        elif isinstance(message, Warn):
            if message.kind == "frm_err":
                self._frame_errors(message)
            if message.kind == "rxfifo_ovf":
                owner = next(
                    (
                        i
                        for i in self.interfaces
                        if i.lossless and i.wire is not None and i.wire.rx == message.pin
                    ),
                    None,
                )
                if owner is not None:
                    raise LinkError(
                        f"{owner.name}: UART receive overflow (rxfifo_ovf) on GPIO "
                        f"{message.pin}: the simulated network requires a lossless route"
                    )
        elif isinstance(message, SdCardAck):
            self._sd_card_ack(message)
        elif isinstance(message, Console):
            if self.console is not None:
                with calling(CONSOLE, "console"):
                    self.console(message.t, message.data)
        elif isinstance(message, SdOp | SdLost):
            card = next((i for i in self.interfaces if i.card_slot), None)
            if card is None:
                raise LinkError(
                    f"the runner sent {message.TYPE}, and no interface is the SD card slot"
                )
            with calling(card.name, message.TYPE):
                if isinstance(message, SdOp):
                    card.sd_op(message)
                else:
                    card.sd_lost(message)
        elif isinstance(message, I2cWriteOp | I2cReadOp | I2cSetAck):
            bus = next(
                (i for i in self.interfaces if i.i2c_bus == (message.sda, message.scl)), None
            )
            if bus is None:
                raise LinkError(
                    f"the runner sent {message.TYPE} on SDA GPIO {message.sda}, SCL GPIO"
                    f" {message.scl}, and no interface is that I2C bus"
                )
            if isinstance(message, I2cSetAck):
                with calling(bus.name, "i2c_set_acked"):
                    bus.i2c_set_acked(message)
            else:
                with calling(bus.name, "i2c_transfer"):
                    bus.i2c_transfer(message)
        elif isinstance(message, Sync):
            return self._turn(message.t)
        elif isinstance(message, Answer):
            return self._answered(message)
        elif isinstance(message, LcdFrame):
            self.frames.append(message)
        elif isinstance(message, Reset):
            # The link tells no interface: the board persists across it (5.5), and the routes and
            # pins it resets come again as uart_cfg and gpio_out. `on_reset` tells what has to know
            # of the reset itself.
            self.resets.append(message)
            if self.on_reset is not None:
                with calling("the board", "on_reset"):
                    self.on_reset(message)
        elif isinstance(message, Uptime):
            # the boot running when the runner saw it: the one the last reset started
            self.uptimes[len(self.resets) + 1] = message
        elif isinstance(message, Sleep):
            # the boot that went to sleep: its wake's reset comes after it, so a boot sleeps once
            boot = len(self.resets) + 1
            if boot in self.sleeps:
                raise LinkError(f"the runner sent a second sleep in boot {boot}")
            self.sleeps[boot] = message
            self.sleep_boots.append(boot)
        else:
            assert isinstance(message, Stats), message
        return []

    def _uart_tx(self, message: UartTx) -> None:
        for interface in self.interfaces:
            wire = interface.wire
            if wire is not None and wire.tx is not None and wire.tx in message.tx_pins:
                with calling(interface.name, "transmitted"):
                    interface.transmitted(message.t, message.baud, message.data)
                with calling(interface.name, "receive"):
                    answers = _outputs(
                        interface.name, "receive", interface.receive(message.t, "out", message.data)
                    )
                self._answers += [(interface, *answer) for answer in answers]

    def _packet(self, message: EthTx | HciTx) -> None:
        """An Ethernet frame to the network behind the access point, or an H4 packet to the
        guest's Bluetooth controller."""
        for interface in self.interfaces:
            receives = interface.ethernet if isinstance(message, EthTx) else interface.bluetooth
            if receives:
                with calling(interface.name, "receive"):
                    answers = _outputs(
                        interface.name, "receive", interface.receive(message.t, "out", message.data)
                    )
                self._answers += [(interface, *answer) for answer in answers]

    def _sd_card_ack(self, message: SdCardAck) -> None:
        slot = next((i for i in self.interfaces if i.card_slot), None)
        if slot is None:
            raise LinkError("the runner sent sd_card_ack, and no interface is the SD card slot")
        with calling(slot.name, "card_changed"):
            slot.card_changed(message.t, message.image, message.error)

    def _uart_cfg(self, message: UartCfg) -> None:
        self._routes[message.port] = message
        for index, interface in enumerate(self.interfaces):
            wire = interface.wire
            if wire is None:
                continue
            baud, transmits, receives = None, False, False
            # Over every port: two of them can share a wire, one transmitting, one receiving.
            for route in self._routes.values():
                tx = wire.tx is not None and wire.tx in route.tx_pins
                rx = wire.rx is not None and route.rx_pin == wire.rx
                if rx or (tx and not receives):
                    baud = route.baud
                transmits, receives = transmits or tx, receives or rx
            state = (baud, transmits, receives)
            if state != self._configured[index]:
                self._configured[index] = state
                with calling(interface.name, "configured"):
                    interface.configured(message.t, *state)

    def _frame_errors(self, warning: Warn) -> None:
        """A `frm_err` warning goes to the interface whose RX pin it is, when it takes frame
        errors, and the run goes on; otherwise it fails the run: the bytes went in at another
        baud than the guest's UART receives at, so the firmware lost them without a sign the test
        could see, and whatever it should have done with them would fail later as a timeout
        (5.8). A warning without its count fails the run all the same."""
        pin = warning.pin
        owner = (
            None
            if pin is None
            else next((i for i in self.interfaces if i.wire is not None and i.wire.rx == pin), None)
        )
        if owner is not None and warning.nbytes is not None and owner.takes_frame_errors:
            with calling(owner.name, "frame_errors"):
                owner.frame_errors(warning.t, warning.nbytes, warning.baud)
            return
        rate = "with no baud set" if warning.baud is None else f"at {warning.baud} baud"
        uart = "UART" if warning.port is None else f"UART{warning.port}"
        dropped = "bytes" if warning.nbytes is None else counted(warning.nbytes, "byte")
        if owner is not None:
            assert owner.wire is not None
            sender = (
                f"{owner.name} sends at {self._dropped_rate(owner, warning)} baud on GPIO {pin}"
            )
        elif pin is not None:
            sender = f"bytes on GPIO {pin}"
        else:
            sender = "bytes on a pin the runner did not name"
        raise LinkError(
            f"{sender}, and the firmware's {uart} receives there {rate}:"
            f" {dropped} dropped as frame errors (frm_err)"
        )

    def _dropped_rate(self, owner: Interface, warning: Warn) -> int:
        """The rate `owner`'s dropped bytes went in at, as well as the link can tell: the warning
        comes after the outputs it is about, which may have gone in at several rates. Of the
        rates it sent at by the warning's `t`, the last the guest's route does not read (more than
        3 % off, as `matches_baud`), else the last; the wire's `baud` before any."""
        assert owner.wire is not None
        sent = [(t, baud) for t, baud in self._rates.get(owner, []) if t <= warning.t]
        for _, baud in reversed(sent):
            if not reads(warning.baud, baud):
                return baud
        return sent[-1][1] if sent else owner.wire.baud

    def _gpio_out(self, message: GpioOut) -> None:
        for interface in self.interfaces:
            pins = interface.pins
            changes = [(pin, level) for pin, level in message.changes if pin in pins]
            enabled = pins & frozenset(message.enabled)
            # An enable-only change comes with empty changes (5.4).
            if changes or enabled != pins & self._enabled:
                with calling(interface.name, "driven"):
                    interface.driven(message.t, changes, enabled)
        self._enabled = frozenset(message.enabled)

    def _turn(self, now: int) -> list[HarnessMessage]:
        """The harness's turn at the block point `now`: the inputs, then the `wait`; or `stop`,
        when the hold ends the run."""
        self.turns += 1
        for interface in self.interfaces:
            with calling(interface.name, "arrive"):
                interface.arrive(now)
        if self.hold is None:
            return self._end_turn(now, None)
        with calling(HOLD, "turn"):
            bound = self.hold.turn(now)
        return self._held(now, bound)

    def _answered(self, ack: Answer) -> list[HarnessMessage]:
        """The runner has answered a `flash_dump`, a `flash_write` or an `lcd_read`, and is still
        in the turn it came in."""
        asking, self._asking = self._asking, None
        if asking is None or not isinstance(ack, asking[1]) or self.hold is None:
            raise LinkError(f"the runner sent {ack.TYPE}, and the harness asked for none")
        if isinstance(ack, LcdReadAck):
            last = self.frames[-1] if self.frames else None
            read = None if ack.digest is None else (ack.width, ack.height, ack.digest)
            sent = None if last is None else (last.width, last.height, last.digest)
            if read != sent:
                raise LinkError(
                    f"the runner's lcd_read_ack is of {_frame(read)}, and the last lcd_frame it"
                    f" sent of {_frame(sent)}"
                )
        with calling(HOLD, "answered"):
            bound = self.hold.answered(ack)
        return self._held(asking[0], bound)

    def _held(self, now: int, bound: int | RunTo | Request | None) -> list[HarnessMessage]:
        """What the hold returned of the turn at `now`, once the run may go on."""
        if isinstance(bound, Request):
            # the supply's switches of this turn first: the runner writes only with it off
            board = self._board_now(now)
            self._asking = (now, ANSWERS[type(bound)])
            return [*board, bound]
        if bound is None:
            self._stopped = True
            return [Stop()]
        if isinstance(bound, RunTo):
            return self._end_turn(now, bound.until, bound.latency)
        return self._end_turn(now, bound)

    def _board_now(self, now: int) -> list[Power | ChipReset]:
        """The board's inputs the test gave since they last went out, to go out in the turn at
        `now`."""
        board, self._board_inputs = self._board_inputs, []
        for switch in board:
            if switch.t < now:
                raise LinkError(
                    f"the board's {switch.TYPE} is stamped {switch.t} ns, before the turn at"
                    f" {now} ns"
                )
        return board

    def _end_turn(
        self, now: int, hold: int | None, hold_latency: int | None = None
    ) -> list[HarnessMessage]:
        """The inputs of the turn at `now`, then the `wait`, bounded by `hold` and
        `hold_latency`, if any."""
        # Each bound, with how the errors about it write a time: the hold's in nanoseconds.
        bounds: list[tuple[str, int | None, Callable[[int], str]]] = (
            [(HOLD, hold, in_ns)] if hold is not None else []
        )
        board = self._board_now(now)
        outputs, self._answers = self._answers, []
        for interface in self.interfaces:
            with calling(interface.name, "poll"):
                polled = _outputs(interface.name, "poll", interface.poll(now))
            outputs += [(interface, *output) for output in polled]
        inputs: list[tuple[Interface, Input]] = []
        for interface, t, data, baud in outputs:
            if not data:
                continue
            if t < now:
                raise LinkError(
                    f"{interface.name} sent bytes stamped {interface.instant(t)} in the turn at"
                    f" {interface.instant(now)}: it answered sooner than its latency, or sent past"
                    " its quiet_until"
                )
            if baud is not None and (
                interface.ethernet or interface.bluetooth or interface.pinless_console
            ):
                raise LinkError(
                    f"{interface.name} sent bytes at {baud} baud, and has no line rate to send"
                    " them at: its outputs are (t_ns, bytes) pairs"
                )
            if interface.ethernet:
                inputs.append((interface, EthRx(t, data)))
                continue
            if interface.bluetooth:
                inputs.append((interface, HciRx(t, data)))
                continue
            if interface.pinless_console:
                inputs += [(interface, ConsoleRx(t, chunk)) for chunk in _chunks(data)]
                continue
            wire = interface.wire
            if wire is None or wire.rx is None:
                raise LinkError(f"{interface.name} sent bytes, and has no RX pin to send them on")
            rate = wire.baud if baud is None else baud
            changes = self._rates.setdefault(interface, [])
            if not changes or changes[-1][1] != rate:
                changes.append((t, rate))
            inputs += [(interface, UartRx(t, wire.rx, rate, chunk)) for chunk in _chunks(data)]
        for interface in self.interfaces:
            with calling(interface.name, "inputs"):
                inputs += [(interface, message) for message in interface.inputs(now)]
        for interface in self.interfaces:
            with calling(interface.name, "quiet_until"):
                bounds.append((interface.name, interface.quiet_until(), interface.instant))
        for interface, message in inputs:
            self._check_input(interface, message, now)
        quiet_until = None
        for name, bound, instant in bounds:
            if bound is None:
                continue
            if isinstance(bound, bool) or not isinstance(bound, int):
                raise LinkError(f"{name}.quiet_until returned {bound!r}, not nanoseconds")
            if bound <= now:
                raise LinkError(
                    f"{name} is quiet until {instant(bound)}, not after the turn at"
                    f" {instant(now)}: what it sends by then belongs in this turn"
                )
            quiet_until = bound if quiet_until is None else min(quiet_until, bound)
        latencies: list[tuple[str, int | None]] = [(HOLD, hold_latency)]
        for interface in self.interfaces:
            with calling(interface.name, "latency"):
                latencies.append((interface.name, interface.latency()))
        latency = None
        for name, bound in latencies:
            if bound is None:
                continue
            if isinstance(bound, bool) or not isinstance(bound, int) or bound < 0:
                raise LinkError(f"{name} declares a latency of {bound!r} ns")
            latency = bound if latency is None else min(latency, bound)
        return [
            *board,
            *(message for _, message in inputs),
            Wait(self._seq, quiet_until, latency),
        ]

    def _check_input(self, interface: Interface, message: Input, now: int) -> None:
        """Refuses, naming the interface that sent it, an input the runner would refuse: one that
        is not a message of version 2, one stamped before the turn, one on a pin the link does not
        watch; and one on a pin another interface is wired to, which the runner would take."""
        source = interface.name
        if not isinstance(
            message,
            UartRx
            | GpioIn
            | Release
            | Adc
            | EthRx
            | HciRx
            | ConsoleRx
            | WifiAp
            | WifiSta
            | SdCardChange
            | SdFault
            | SdClear
            | I2cSet,
        ):
            raise LinkError(f"{source} sent {message!r}, which is not an input")
        try:
            # What the runner reads, through the same codec: types, ranges, the line's length.
            decode_harness(encode(message))
        except (ProtocolError, TypeError, ValueError) as error:
            raise LinkError(
                f"{source} sent a {message.TYPE} the link cannot carry: {error}"
            ) from None
        if message.t < now:
            raise LinkError(
                f"{source} sent {message.TYPE} stamped {message.t} ns in the turn at {now} ns:"
                " it held it back past its quiet_until"
            )
        if isinstance(message, EthRx | WifiAp | WifiSta):
            if not interface.ethernet:
                raise LinkError(
                    f"{source} sent {message.TYPE}, and is not the network behind the access point"
                )
            return
        if isinstance(message, HciRx):
            if not interface.bluetooth:
                raise LinkError(
                    f"{source} sent {message.TYPE}, and is not the guest's Bluetooth controller"
                )
            return
        if isinstance(message, ConsoleRx):
            if not interface.pinless_console:
                raise LinkError(
                    f"{source} sent {message.TYPE}, and is not the console without pins"
                )
            return
        if isinstance(message, SdCardChange | SdFault | SdClear):
            if not interface.card_slot:
                raise LinkError(f"{source} sent {message.TYPE}, and is not the SD card slot")
            return
        if isinstance(message, I2cSet):
            if interface.i2c_bus != (message.sda, message.scl):
                raise LinkError(
                    f"{source} sent {message.TYPE} on SDA GPIO {message.sda}, SCL GPIO"
                    f" {message.scl}, and is not that I2C bus"
                )
            return
        if isinstance(message, GpioIn):
            pins = {pin for pin, _ in message.levels}
        elif isinstance(message, Release):
            pins = set(message.pins)
        else:
            pins = {message.pin}
        if not pins <= self._watched:
            raise LinkError(
                f"{source} sent {message.TYPE} on {_pins(sorted(pins - self._watched))}, which"
                " the link does not watch"
            )
        if not pins <= interface.pins:
            raise LinkError(
                f"{source} sent {message.TYPE} on {_pins(sorted(pins - interface.pins))}, which"
                " another interface is wired to"
            )

    def _fail(self, reason: str, cause: BaseException | None = None, notify: bool = True) -> None:
        if self.error is not None:
            return
        self.error = reason
        if cause is not None:
            self.error_traceback = "".join(traceback.format_exception(cause))
        if notify and self.on_error is not None:
            self.on_error(reason)

    def report(self) -> str:
        """What the run told and what the harness found, for the test report."""
        lines = [f"board {self.board}, watching {_pins(self.watch) or 'no pins'}"]
        runner = self.runner
        if not self.connected:
            lines.append("the runner never connected")
        elif runner is not None and runner.esp32sim is None:
            lines.append(f"runner: protocol version {runner.version}")
        elif runner is not None:
            lines.append(
                f"runner: protocol version {runner.version}, esp32sim {runner.esp32sim},"
                f" clock {runner.clock}; {counted(self.turns, 'turn')} taken by the harness"
            )
        if self.warnings:
            lines.append(f"warnings ({len(self.warnings)}):")
            lines += [f"  {_time(w.t)}  {w.kind}: {w.detail}" for w in self.warnings]
        stats = self.stats
        if stats is not None:
            end = stats.end + "".join(f", {extra}" for extra in (stats.stop, stats.detail) if extra)
            lines.append(
                f"stats: the run ended at {_time(stats.t)} ({end});"
                f" {counted(stats.turns, 'turn')}, {counted(stats.resets, 'reset')}"
            )
            lines.append(f"  guest instructions {stats.instructions:_}")
            if stats.sd_stall is not None:
                stall = stats.sd_stall
                times = "1 time" if stall.count == 1 else f"{stall.count:_} times"
                lines.append(
                    "  SD card stall: "
                    + (f"{times}, for {stall.ns / 1e9:.6f} s" if stall.count else "never")
                )
            if stats.rt_resyncs is not None:
                lines.append(
                    f"  {counted(stats.rt_resyncs, 'resync')}: stretches of wall time the guest did"
                    " not see"
                )
            lines += [
                f"  UART{u.port}: {u.tx_bytes} bytes sent, {u.rx_bytes} received,"
                f" {u.rxfifo_ovf} rxfifo_ovf, {u.frm_err} frm_err"
                for u in stats.uart
            ]
            lines.append(
                f"  unrouted_rx_bytes {stats.unrouted_rx_bytes},"
                f" inputs_on_output {stats.inputs_on_output},"
                f" inputs_not_applied {stats.inputs_not_applied},"
                f" rx_bytes_not_paced {stats.rx_bytes_not_paced}"
            )
            if stats.console_rx_lost is not None:
                lines.append(
                    f"  console without pins: {counted(stats.console_rx_lost, 'byte')} of"
                    " console_rx lost with the board's supply off"
                )
            if stats.wifi is not None:
                w = stats.wifi
                lines.append(
                    f"  Wi-Fi: {counted(w.eth_tx, 'Ethernet frame')} sent"
                    f" ({w.eth_tx_dropped} dropped by the relay), {w.eth_rx} received"
                    f" ({w.eth_rx_dropped} with the access point off the air);"
                    f" {counted(w.rx_dropped, 'frame')} from the air with no receive descriptor"
                )
        elif self.connected:
            lines.append("no stats: the link ended without them (the runner was killed, or died)")
        if self.error is not None:
            lines.append(f"error: {self.error}")
        if self.error_traceback is not None:
            lines.append(self.error_traceback.rstrip())
        return "\n".join(lines)

    def properties(self) -> dict[str, Any]:
        """The same as data, for the report's `user_properties`."""
        return {
            "board": self.board,
            "watch": list(self.watch),
            "warnings": [as_json(warning) for warning in self.warnings],
            "stats": None if self.stats is None else as_json(self.stats),
            "error": self.error,
        }


@contextmanager
def calling(name: str, method: str) -> Iterator[None]:
    """Turns what `name`'s `method` raises into the `LinkError` that names them. Callers read an
    iterable it returns inside the block, so that a generator raises there too."""
    try:
        yield
    except LinkError:
        raise
    except Exception as error:
        raise LinkError(f"{name}.{method} raised {_raised(error)}") from error


def _outputs(
    name: str, method: str, values: Iterable[Output | OutputAtRate]
) -> list[tuple[int, bytes, int | None]]:
    """`values` read, each checked to be a `(t_ns, bytes)` pair or a `(t_ns, bytes, baud)`
    triple; a pair's rate is `None`, the wire's."""
    outputs: list[tuple[int, bytes, int | None]] = []
    for value in values:
        if not (
            isinstance(value, tuple)
            and len(value) in (2, 3)
            and isinstance(value[0], int)
            and not isinstance(value[0], bool)
            and isinstance(value[1], bytes)
            and (len(value) == 2 or is_baud(value[2]))
        ):
            raise LinkError(
                f"{name}.{method} returned {value!r:.80}, not a (t_ns, bytes) pair or a"
                " (t_ns, bytes, baud) triple"
            )
        outputs.append((value[0], value[1], value[2] if len(value) == 3 else None))
    return outputs


def reads(route: int | None, baud: int) -> bool:
    """Whether a guest's UART at `route` reads bytes sent at `baud`: within 3 % of `baud`, as
    the runner's `matches_baud`; never with no rate set."""
    return route is not None and abs(route - baud) * 100 <= baud * 3


def is_baud(value: object) -> bool:
    """Whether `value` is a line rate an output may give: a positive `int`."""
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def in_ns(t: int) -> str:
    """`t` as nanoseconds: `1500 ns`."""
    return f"{t} ns"


def _chunks(data: bytes) -> list[bytes]:
    return [data[at : at + UART_RX_CHUNK] for at in range(0, len(data), UART_RX_CHUNK)]


def _raised(error: Exception) -> str:
    return f"{type(error).__name__}: {error}"


def counted(n: int, noun: str) -> str:
    return f"{n} {noun}" + ("" if n == 1 else "s")


def _pins(pins: Iterable[int]) -> str:
    return ", ".join(f"GPIO {pin}" for pin in pins)


def _frame(frame: tuple[int | None, int | None, str] | None) -> str:
    """A frame of the panel as the link's errors name it: `320x240, digest 00ab…`, or `no
    frame`."""
    if frame is None:
        return "no frame"
    width, height, digest = frame
    return f"{width}x{height}, digest {digest}"


def _time(t: int) -> str:
    return f"{t // 10**9}.{t % 10**9:09d} s"
