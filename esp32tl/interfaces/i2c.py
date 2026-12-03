"""The board's I2C buses, and the register devices a test puts on them.

A bus is a board profile's `[i2c.<bus>]`, its SDA and SCL pins. Before the first power-on the test
declares devices on it (`bus.device`): each answers its 7-bit address with a register file, 256
bytes, or 65,536 with a 16-bit pointer, which the firmware's writes select a register of and fill,
and its reads read, as a part with registers does. The device lives in the runner, which answers
every transaction at once, from its bytes: nothing waits for the test. The runner reports each
write and read once it has ended, and the device keeps them (`writes`, `reads`); the test changes
the bytes at the board's current instant (`set`), and reads them as they are now (`contents`),
from the declared ones, its own `set`s and the firmware's writes in the order of the board's time.
What a particular part does on top of its registers, a status that clears on read, an input port
that follows a pin, is the test's to write, from `next_write` and `set`, as a model of a UART is.

An address with no device gets a NACK, as on a board where nothing answers it. When the board's
supply goes off, every device holds its declared bytes again, its pointer at 0: the part loses its
power with the board. A reset of the chip, an EN pulse or a warm reset, leaves them as they are.
"""

import os
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from esp32tl.boards import I2cRoute
from esp32tl.boards.capabilities import Request
from esp32tl.interfaces import BoardOff, RunEnded, SourceError
from esp32tl.interfaces.condition import Condition, FirstFrom
from esp32tl.interfaces.history import History
from esp32tl.link.boardlink import Interface, LinkError, counted
from esp32tl.link.protocol import (
    I2C_ADDRESS_MAX,
    I2C_ADDRESS_MIN,
    I2cReadOp,
    I2cSet,
    I2cWriteOp,
    Input,
)
from esp32tl.report import RunLog
from esp32tl.units import Duration

# How many bytes a device holds by the length of its register pointer: none, one byte or two.
POINTERS = (0, 1, 2)


def cells(pointer: int) -> int:
    """The bytes of a device with a `pointer` of 0, 1 or 2 bytes: 256, 256 and 65,536."""
    return 1 << 16 if pointer == 2 else 1 << 8


@dataclass(frozen=True)
class I2cWrite:
    """The firmware wrote `data` to a device, at `at` on the board's clock, when the write ended:
    the bytes after the register pointer's, from `register` on, the pointer the write set or the
    one it found; `None` for a device without a pointer, whose writes start at its byte 0."""

    at: Duration
    register: int | None
    data: bytes


@dataclass(frozen=True)
class I2cRead:
    """The firmware read `data` from a device, at `at` on the board's clock, when the read ended,
    from `register` on, as `I2cWrite`; `length` is how many bytes it read."""

    at: Duration
    register: int | None
    data: bytes

    @property
    def length(self) -> int:
        return len(self.data)


class I2cDevice:
    """A register device at `address` on `bus`, with a register pointer of `pointer` bytes,
    declared with `bus.device`."""

    def __init__(self, bus: "I2cBus", address: int, pointer: int, declared: bytearray) -> None:
        self.bus = bus
        self.address = address
        self.pointer = pointer
        # What the device holds at power-on, and as the run has it now.
        self._declared = declared
        self._bytes = bytearray(declared)
        self._writes: list[I2cWrite] = []
        self._reads: list[I2cRead] = []

    @property
    def name(self) -> str:
        """The device as errors and the report name it: `i2c.main 0x20`."""
        return f"{self.bus.name} {self.address:#04x}"

    @property
    def size(self) -> int:
        """How many bytes the device holds."""
        return len(self._declared)

    @property
    def writes(self) -> Sequence[I2cWrite]:
        """Every write of the firmware's to the device, oldest first, as the link has brought them.
        A write of the register pointer alone, as before a read, is none."""
        return History(self._writes, lock=self.bus._lock)

    @property
    def reads(self) -> Sequence[I2cRead]:
        """Every read of the firmware's from the device, oldest first, as `writes`."""
        return History(self._reads, lock=self.bus._lock)

    def next_write(self, register: int | None = None) -> Condition[I2cWrite | None]:
        """A described condition for the first write after this call, or the first that starts at
        `register`: a write that starts elsewhere does not satisfy it. The boundary is the writes
        there are now; the condition consumes nothing, and returns the same write each time."""
        if register is not None:
            if self.pointer == 0:
                raise ValueError(
                    f"{self.name}.next_write: the device has no register pointer: its writes"
                    " start at byte 0, so give no register"
                )
            self._check_register("next_write", register)
        description = f"the next write to {self.name}"
        if register is not None:
            description = f"the next write to register {register:#x} of {self.name}"
        first = FirstFrom(
            lambda: self._writes,
            len(self._writes),
            lambda write: register is None or write.register == register,
        )
        return Condition(first, description)

    def contents(self, register: int, length: int = 1) -> bytes:
        """`length` bytes of the device from `register` on, as the run has them now: the declared
        ones, the test's `set`s and the firmware's writes as far as the link has brought them."""
        self._check_span("contents", register, length)
        with self.bus._lock:
            return bytes(self._bytes[register : register + length])

    def set(self, register: int, data: bytes) -> None:
        """Puts `data` into the device from `register` on: before the first `board.power_on()`,
        into what it holds at power-on; after it, at the board's current instant. The runner puts
        the bytes in at its next slice boundary, between two transactions on the classic ESP32,
        where the controller carries out a whole transaction at once, and possibly between two
        bytes of one on the S3, the C3 and the C6, as a part's register can change at any time. A
        device without a pointer takes `register` as the byte its transfers start from, 0.
        `BoardOff` while the board's supply is off: the device has no power."""
        call = f"{self.name}.set"
        if not isinstance(data, bytes | bytearray) or not data:
            raise TypeError(f"{call}: data is {data!r}, not bytes, at least one")
        self._check_span("set", register, len(data))
        self.bus._set(self, register, bytes(data), f"{call}({register:#x}, {bytes(data)!r})")

    def _check_register(self, what: str, register: object) -> int:
        if isinstance(register, bool) or not isinstance(register, int):
            raise TypeError(f"{self.name}.{what}: register is {register!r}, not a number")
        if not 0 <= register < self.size:
            raise ValueError(
                f"{self.name}.{what}: register {register:#x}; the device holds bytes 0 to"
                f" {self.size - 1:#x}"
            )
        return register

    def _check_span(self, what: str, register: object, length: object) -> None:
        start = self._check_register(what, register)
        if isinstance(length, bool) or not isinstance(length, int) or length < 1:
            raise ValueError(f"{self.name}.{what}: length is {length!r}, not 1 or more")
        if start + length > self.size:
            raise ValueError(
                f"{self.name}.{what}: {length} bytes from register {start:#x} run past the"
                f" device's {self.size} bytes"
            )

    def _store(self, register: int | None, data: bytes) -> None:
        """`data` into the run's bytes from `register` on, wrapping, as the device stores a
        write."""
        at = register or 0
        for byte in data:
            self._bytes[at] = byte
            at = (at + 1) % self.size

    def __repr__(self) -> str:
        return f"<I2cDevice {self.name}, {self.pointer}-byte pointer>"


class I2cBus(Interface):
    """The I2C bus `bus` of the profile, on `route`'s pins.

    `asked` is called with the `Request` of a `model` source when the test declares a device, and
    refuses it by raising: the backend's checks, that a backend gives that source. `log`, when
    given, gets the test's `set`s as steps. `now` is the board's clock, `started` says whether the
    run has started, and `ended` whether it is over, when nothing reaches the devices any more.
    """

    def __init__(
        self,
        bus: str,
        route: I2cRoute,
        *,
        asked: Callable[[Request], None] = lambda request: None,
        log: RunLog | None = None,
        now: Callable[[], int] = lambda: 0,
        started: Callable[[], bool] = lambda: False,
        ended: Callable[[], bool] = lambda: False,
    ) -> None:
        super().__init__(f"i2c.{bus}", None)
        self.bus = bus
        self.route = route
        self.asked = asked
        self.log = log
        self._now = now
        self._started = started
        self._ended = ended
        self._lock = threading.Lock()
        self._devices: dict[int, I2cDevice] = {}
        # The test's sets with the board on, not sent yet.
        self._pending: list[I2cSet] = []
        # From when to when the board's supply was off, the last switch on still to come as None.
        self._off: list[tuple[int, int | None]] = []
        self._temporary: TemporaryDirectory[str] | None = None

    @property
    def i2c_bus(self) -> tuple[int, int]:
        return self.route.sda, self.route.scl

    @property
    def devices(self) -> tuple[I2cDevice, ...]:
        """The devices declared on the bus, in order."""
        with self._lock:
            return tuple(self._devices.values())

    def device(
        self,
        address: int,
        *,
        pointer: int = 1,
        contents: bytes | Mapping[int, bytes] = b"",
    ) -> I2cDevice:
        """Declares a register device at the 7-bit `address`, 0x08 to 0x77, one per address,
        before the first `board.power_on()`. `pointer` is how many bytes of each write the device
        takes as its register pointer, big-endian: 0, a device with no pointer, whose every
        transfer starts at byte 0, as an expander's port; 1, 256 bytes with an 8-bit pointer; 2,
        65,536 bytes with a 16-bit one. A read goes on from the pointer, a write after the pointer's
        bytes too, a byte at a time, wrapping at the end. `contents` is what the device holds at
        power-on, zeros elsewhere: bytes from byte 0, or bytes by the register they start at."""
        call = f"{self.name}.device"
        self.asked(Request(self.name, source="model"))
        if self._started():
            raise SourceError("I2cBus.device: declare a device before power_on()")
        if isinstance(address, bool) or not isinstance(address, int):
            raise TypeError(f"{call}: address is {address!r}, not a number")
        if not I2C_ADDRESS_MIN <= address <= I2C_ADDRESS_MAX:
            raise ValueError(
                f"{call}: address {address:#x} is not a 7-bit address from"
                f" {I2C_ADDRESS_MIN:#04x} to {I2C_ADDRESS_MAX:#04x}"
            )
        if isinstance(pointer, bool) or pointer not in POINTERS:
            raise ValueError(f"{call}: pointer is {pointer!r}, not 0, 1 or 2 bytes")
        size = cells(pointer)
        declared = bytearray(size)
        pieces = (
            [(0, contents)]
            if isinstance(contents, bytes | bytearray)
            else list(contents.items())
            if isinstance(contents, Mapping)
            else None
        )
        if pieces is None:
            raise TypeError(f"{call}: contents is {contents!r}, not bytes or bytes by register")
        end = 0
        for register, data in sorted(pieces, key=lambda piece: piece[0]):
            if isinstance(register, bool) or not isinstance(register, int):
                raise TypeError(f"{call}: contents has register {register!r}, not a number")
            if not isinstance(data, bytes | bytearray):
                raise TypeError(f"{call}: contents at {register:#x} is {data!r}, not bytes")
            if register < end:
                raise ValueError(f"{call}: contents at {register:#x} overlaps the bytes before")
            if register + len(data) > size:
                raise ValueError(
                    f"{call}: contents run to byte {register + len(data) - 1:#x}; a device"
                    f" with a {pointer}-byte pointer holds {size} bytes"
                )
            declared[register : register + len(data)] = data
            end = register + len(data)
        with self._lock:
            if address in self._devices:
                raise SourceError(f"{call}: {self.name} has a device at {address:#04x} already")
            device = I2cDevice(self, address, pointer, declared)
            self._devices[address] = device
        return device

    def _set(self, device: I2cDevice, register: int, data: bytes, call: str) -> None:
        if not self._started():
            with self._lock:
                device._declared[register : register + len(data)] = data
                device._bytes[register : register + len(data)] = data
            if self.log is not None:
                self.log.test(0, call)
            return
        if self._ended():
            raise RunEnded(f"{call}: the run has ended: nothing reaches the device any more")
        if self._off and self._off[-1][1] is None:
            raise BoardOff(
                f"{call}: the board is off, and the device with it: call board.power_on() first"
            )
        now = self._now()
        sda, scl = self.i2c_bus
        with self._lock:
            device._bytes[register : register + len(data)] = data
            self._pending.append(I2cSet(now, sda, scl, device.address, register, data))
        if self.log is not None:
            self.log.test(now, call)

    # The backend's side.

    def runner_args(self) -> list[str]:
        """The runner's `--i2c-device` for each device, with a file of its declared bytes when
        they are not all zero."""
        args = []
        for device in self.devices:
            spec = (
                f"sda={self.route.sda},scl={self.route.scl},address={device.address:#04x},"
                f"pointer={device.pointer}"
            )
            declared = bytes(device._declared).rstrip(b"\0")
            if declared:
                if self._temporary is None:
                    self._temporary = TemporaryDirectory(prefix="esp32tl-i2c-")
                path = Path(self._temporary.name, f"{self.bus}-{device.address:02x}.bin")
                path.write_bytes(declared)
                spec += f",contents={os.fspath(path)}"
            args += ["--i2c-device", spec]
        return args

    def power_off(self, t: int) -> None:
        """The board's supply goes off at `t`: every device holds its declared bytes again, and the
        test's sets not sent yet are dropped, since the runner would apply them after the switch,
        which the link sends ahead of the interfaces' inputs, to a device without power. What the
        firmware wrote from `t` until the supply comes back, the link brings after this, and the
        runner had it before the devices lost it."""
        with self._lock:
            for device in self._devices.values():
                device._bytes[:] = device._declared
            self._pending.clear()
            self._off.append((t, None))

    def power_on(self, t: int) -> None:
        """The board's supply comes back at `t`."""
        with self._lock:
            if self._off and self._off[-1][1] is None:
                self._off[-1] = (self._off[-1][0], t)

    def close(self) -> None:
        if self._temporary is not None:
            self._temporary.cleanup()
            self._temporary = None

    # The link's side.

    def inputs(self, now: int) -> Iterable[Input]:
        with self._lock:
            pending, self._pending = self._pending, []
        # Given while the link was between turns: at the turn's instant.
        return [replace(message, t=max(message.t, now)) for message in pending]

    def i2c_transfer(self, message: I2cWriteOp | I2cReadOp) -> None:
        kind = "write" if isinstance(message, I2cWriteOp) else "read"
        with self._lock:
            device = self._devices.get(message.address)
            if device is None:
                raise LinkError(
                    f"{self.name}: the runner reports a {kind} of {message.address:#04x}, and the"
                    " test put no device there"
                )
            if (message.register is None) != (device.pointer == 0):
                raise LinkError(
                    f"{device.name}: the runner reports a {kind} at register"
                    f" {message.register!r}, and the device has a {device.pointer}-byte pointer"
                )
            at = Duration(message.t)
            if isinstance(message, I2cReadOp):
                device._reads.append(I2cRead(at, message.register, message.data))
                return
            device._writes.append(I2cWrite(at, message.register, message.data))
            # The devices lost what the firmware wrote before the supply went off.
            if not any(
                off <= message.t and (on is None or message.t < on) for off, on in self._off
            ):
                device._store(message.register, message.data)

    def report(self) -> list[str]:
        """Each device and what the firmware did with it, for the run's report."""
        return [
            f"  {device.address:#04x}, {device.pointer}-byte pointer:"
            f" {counted(len(device._writes), 'write')}, {counted(len(device._reads), 'read')}"
            for device in self.devices
        ]

    def properties(self) -> list[dict[str, object]]:
        """The same as data, for the report's `user_properties`."""
        return [
            {
                "address": device.address,
                "pointer": device.pointer,
                "writes": [
                    {"t_ns": w.at.ns, "register": w.register, "data": w.data.hex()}
                    for w in device.writes
                ],
                "reads": [
                    {"t_ns": r.at.ns, "register": r.register, "data": r.data.hex()}
                    for r in device.reads
                ],
            }
            for device in self.devices
        ]
