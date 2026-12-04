"""I2C devices without the emulator: what `bus.device` declares and refuses, the runner's
arguments it makes, what `set` sends on the link and when, the writes and reads the runner reports,
`next_write`, and the bytes `contents` reads after sets, writes and a power cycle.
`tests/test_i2c_firmware.py` runs them against a firmware."""

from pathlib import Path

import pytest

from esp32tl.boards import I2cRoute
from esp32tl.boards.capabilities import Request
from esp32tl.interfaces import BoardOff, RunEnded, SourceError
from esp32tl.interfaces.i2c import I2cBus, I2cRead, I2cWrite
from esp32tl.link.boardlink import BoardLink, LinkError
from esp32tl.link.protocol import (
    I2cReadOp,
    I2cSet,
    I2cSetAck,
    I2cWriteOp,
    RunnerHello,
    Stop,
    Sync,
    Wait,
    decode_harness,
    decode_runner,
    encode,
)
from esp32tl.report import RunLog
from esp32tl.units import Duration

HELLO = RunnerHello(2, "esp32", "emulated-fifo-write", "cecd69c2bd4b2f44c156a601c7aabf74cfd72609")
ROUTE = I2cRoute(sda=21, scl=22)
MS = 1_000_000


class Board:
    """The backend's side: the clock, and whether the run has started or ended."""

    def __init__(self) -> None:
        self.now = 0
        self.started = False
        self.ended = False
        self.asked: list[Request] = []


@pytest.fixture
def board() -> Board:
    return Board()


@pytest.fixture
def bus(board: Board) -> I2cBus:
    return I2cBus(
        "main",
        ROUTE,
        asked=board.asked.append,
        log=RunLog(),
        now=lambda: board.now,
        started=lambda: board.started,
        ended=lambda: board.ended,
    )


def started(bus: I2cBus) -> BoardLink:
    link = BoardLink("esp32-devkitc", [bus])
    link.receive(HELLO)
    return link


def write(t: int, address: int, register: int | None, data: bytes) -> I2cWriteOp:
    return I2cWriteOp(t, 21, 22, address, register, data)


def read(t: int, address: int, register: int | None, data: bytes) -> I2cReadOp:
    return I2cReadOp(t, 21, 22, address, register, data)


def test_a_device_is_declared_with_its_contents_and_goes_to_the_runner(
    bus: I2cBus, board: Board
) -> None:
    expander = bus.device(0x20, pointer=0, contents=b"\xff")
    eeprom = bus.device(0x50, pointer=2, contents={0x0100: b"\x01\x02", 0xFFFF: b"\x03"})
    blank = bus.device(0x68)
    assert board.asked == [Request("i2c.main", source="model")] * 3
    assert (expander.size, eeprom.size, blank.size) == (256, 65536, 256)
    assert eeprom.contents(0x0100, 2) == b"\x01\x02"
    assert eeprom.contents(0xFFFF) == b"\x03"
    assert bus.devices == (expander, eeprom, blank)
    args = bus.runner_args()
    assert args[0::2] == ["--i2c-device"] * 3
    specs = args[1::2]
    assert specs[0].startswith("sda=21,scl=22,address=0x20,pointer=0,contents=")
    assert specs[2] == "sda=21,scl=22,address=0x68,pointer=1"
    # the declared bytes, without the zeros after the last one that is not
    contents = Path(specs[1].partition(",contents=")[2]).read_bytes()
    assert len(contents) == 65536
    assert contents[0x0100:0x0102] == b"\x01\x02"
    assert contents[-1] == 3
    bus.close()
    assert not Path(specs[1].partition(",contents=")[2]).exists()


@pytest.mark.parametrize(
    ("arguments", "error", "message"),
    [
        ({"address": 0x07}, ValueError, "address 0x7 is not a 7-bit address from 0x08 to 0x77"),
        ({"address": 0x78}, ValueError, "address 0x78 is not a 7-bit address"),
        ({"address": True}, TypeError, "address is True, not a number"),
        ({"address": 0x20, "pointer": 3}, ValueError, "pointer is 3, not 0, 1 or 2 bytes"),
        ({"address": 0x20, "pointer": 1.0}, ValueError, "pointer is 1.0, not 0, 1 or 2 bytes"),
        (
            {"address": 0x20, "contents": bytes(257)},
            ValueError,
            "contents run to byte 0x100; a device with a 1-byte pointer holds 256 bytes",
        ),
        (
            {"address": 0x20, "contents": {0: b"\x01\x02", 1: b"\x03"}},
            ValueError,
            "contents at 0x1 overlaps the bytes before",
        ),
        ({"address": 0x20, "contents": "text"}, TypeError, "not bytes or bytes by register"),
    ],
)
def test_what_a_device_cannot_be_is_refused_at_the_call(
    bus: I2cBus, arguments: dict[str, object], error: type[Exception], message: str
) -> None:
    with pytest.raises(error, match=message):
        bus.device(**arguments)  # type: ignore[arg-type]


def test_one_device_per_address_and_none_after_power_on(bus: I2cBus, board: Board) -> None:
    bus.device(0x20)
    with pytest.raises(SourceError, match=r"i2c\.main has a device at 0x20 already"):
        bus.device(0x20, pointer=0)
    board.started = True
    with pytest.raises(SourceError, match=r"I2cBus.device: declare a device before power_on\(\)"):
        bus.device(0x21)


def test_a_set_before_power_on_is_what_the_device_holds_and_after_it_goes_out_in_the_next_turn(
    bus: I2cBus, board: Board
) -> None:
    device = bus.device(0x20)
    device.set(0x10, b"\xaa\xbb")
    assert "address=0x20,pointer=1,contents=" in bus.runner_args()[1]
    board.started = True
    link = started(bus)
    assert link.receive(Sync(0)) == [Wait(0, None, None)]
    board.now = 3 * MS
    device.set(0x11, b"\xcc")
    assert device.contents(0x10, 2) == b"\xaa\xcc"
    assert link.receive(Sync(3 * MS)) == [
        I2cSet(3 * MS, 21, 22, 0x20, 0x11, b"\xcc"),
        Wait(0, None, None),
    ]
    board.ended = True
    with pytest.raises(RunEnded, match="nothing reaches the device any more"):
        device.set(0, b"\x00")


def test_what_set_and_contents_refuse(bus: I2cBus) -> None:
    device = bus.device(0x20)
    with pytest.raises(ValueError, match="2 bytes from register 0xff run past the device's 256"):
        device.set(0xFF, b"\x01\x02")
    with pytest.raises(TypeError, match="not bytes, at least one"):
        device.set(0, b"")
    with pytest.raises(ValueError, match="register 0x100; the device holds bytes 0 to 0xff"):
        device.contents(0x100)
    with pytest.raises(ValueError, match="length is 0, not 1 or more"):
        device.contents(0, 0)


def test_the_runners_transfers_reach_the_device_and_its_bytes(bus: I2cBus, board: Board) -> None:
    device = bus.device(0x20, contents=b"\x00\x11\x22")
    expander = bus.device(0x21, pointer=0)
    board.started = True
    link = started(bus)
    link.receive(Sync(0))
    link.receive(write(1 * MS, 0x20, 0xFF, b"\x05\x06"))
    link.receive(read(2 * MS, 0x20, 1, b"\x11\x22"))
    link.receive(write(3 * MS, 0x21, None, b"\x80"))
    assert device.writes == [I2cWrite(Duration(MS), 0xFF, b"\x05\x06")]
    assert device.reads == [I2cRead(Duration(2 * MS), 1, b"\x11\x22")]
    assert device.reads[0].length == 2
    # the write wrapped to byte 0
    assert device.contents(0xFF) == b"\x05"
    assert device.contents(0, 2) == b"\x06\x11"
    assert expander.writes == [I2cWrite(Duration(3 * MS), None, b"\x80")]
    assert expander.contents(0) == b"\x80"
    assert "0x20, 1-byte pointer: 1 write, 1 read" in "\n".join(bus.report())
    assert bus.properties()[1] == {
        "address": 0x21,
        "pointer": 0,
        "writes": [{"t_ns": 3 * MS, "register": None, "data": "80"}],
        "reads": [],
    }


def test_next_write_starts_at_its_call_and_may_wait_for_a_register(
    bus: I2cBus, board: Board
) -> None:
    device = bus.device(0x20)
    board.started = True
    link = started(bus)
    link.receive(Sync(0))
    link.receive(write(1 * MS, 0x20, 0x01, b"\x01"))
    any_write = device.next_write()
    to_two = device.next_write(0x02)
    assert repr(to_two) == "the next write to register 0x2 of i2c.main 0x20"
    assert any_write() is None
    link.receive(write(2 * MS, 0x20, 0x01, b"\x02"))
    link.receive(write(3 * MS, 0x20, 0x02, b"\x03"))
    assert any_write() == I2cWrite(Duration(2 * MS), 0x01, b"\x02")
    assert to_two() == I2cWrite(Duration(3 * MS), 0x02, b"\x03")
    with pytest.raises(ValueError, match="register 0x100"):
        device.next_write(0x100)
    with pytest.raises(TypeError, match="call the condition"):
        bool(device.next_write())


def test_a_device_without_a_pointer_has_no_register_to_wait_for(bus: I2cBus) -> None:
    expander = bus.device(0x20, pointer=0)
    with pytest.raises(ValueError, match="the device has no register pointer"):
        expander.next_write(0)
    assert repr(expander.next_write()) == "the next write to i2c.main 0x20"


def test_a_power_cycle_restores_the_declared_bytes(bus: I2cBus, board: Board) -> None:
    device = bus.device(0x20, contents=b"\x01\x02")
    board.started = True
    link = started(bus)
    link.receive(Sync(0))
    link.receive(write(1 * MS, 0x20, 0, b"\x09"))
    board.now = 2 * MS
    bus.power_off(2 * MS)
    assert device.contents(0, 2) == b"\x01\x02"
    # a write the firmware ended just before the runner switched the supply off: the device lost
    # it, and the link brings it after
    link.receive(Sync(2 * MS))
    link.receive(write(2 * MS + 10, 0x20, 0, b"\x07"))
    assert device.contents(0) == b"\x01"
    bus.power_on(4 * MS)
    # what the runner reports after its power-on reset is the device's again
    bus.chip_reset(4 * MS, 1)
    link.receive(write(5 * MS, 0x20, 0, b"\x08"))
    assert device.contents(0) == b"\x08"
    assert len(device.writes) == 3


def test_a_power_cycle_in_one_instant_loses_the_write_before_it_too(
    bus: I2cBus, board: Board
) -> None:
    device = bus.device(0x20, contents=b"\x01")
    board.started = True
    link = started(bus)
    link.receive(Sync(0))
    board.now = 2 * MS
    bus.power_off(2 * MS)
    bus.power_on(2 * MS)
    link.receive(Sync(2 * MS))
    # ended in the instant of the switch, before the runner restored the device
    link.receive(write(2 * MS + 10, 0x20, 0, b"\x07"))
    assert device.contents(0) == b"\x01"
    # a reset that is not the power-on's ends nothing
    bus.chip_reset(2 * MS + 20, 12)
    link.receive(write(2 * MS + 30, 0x20, 0, b"\x06"))
    assert device.contents(0) == b"\x01"
    bus.chip_reset(2 * MS + 40, 1)
    link.receive(write(5 * MS, 0x20, 0, b"\x08"))
    assert device.contents(0) == b"\x08"


def test_a_transfer_the_test_did_not_declare_fails_the_link(bus: I2cBus, board: Board) -> None:
    bus.device(0x20)
    board.started = True
    link = started(bus)
    link.receive(Sync(0))
    link.receive(write(MS, 0x21, 0, b"\x01"))
    assert link.error is not None
    assert "the runner reports a write of 0x21, and the test put no device there" in link.error
    assert link.receive(Sync(2 * MS)) == [Stop()]


def test_a_register_on_a_device_without_a_pointer_fails_the_link(bus: I2cBus, board: Board) -> None:
    bus.device(0x20, pointer=0)
    board.started = True
    link = started(bus)
    link.receive(write(MS, 0x20, 3, b"\x01"))
    assert link.error is not None and "has a 0-byte pointer" in link.error


def test_a_transfer_on_a_bus_no_interface_is_fails_the_link() -> None:
    link = BoardLink("esp32-devkitc", [])
    link.receive(HELLO)
    with pytest.raises(LinkError, match="no interface is that I2C bus"):
        link._receive(I2cWriteOp(MS, 8, 9, 0x20, 0, b"\x01"))


def test_two_interfaces_on_one_bus_are_refused() -> None:
    with pytest.raises(ValueError, match=r"the I2C bus on SDA GPIO 21, SCL GPIO 22 is i2c\.a and"):
        BoardLink("esp32-devkitc", [I2cBus("a", ROUTE), I2cBus("b", ROUTE)])


def test_the_messages_round_trip_through_the_codec() -> None:
    message = I2cSet(5, 21, 22, 0x20, 0xFFFF, b"\x01")
    assert decode_harness(encode(message)) == message
    assert decode_runner(encode(write(5, 0x20, None, b"\x01"))) == write(5, 0x20, None, b"\x01")
    assert decode_runner(encode(read(5, 0x50, 0x1234, b"\x01\x02"))) == read(
        5, 0x50, 0x1234, b"\x01\x02"
    )


def test_a_set_the_supply_switch_overtakes_is_dropped_and_none_is_taken_while_it_is_off(
    bus: I2cBus, board: Board
) -> None:
    device = bus.device(0x20, contents=b"\x01")
    board.started = True
    link = started(bus)
    link.receive(Sync(0))
    board.now = 2 * MS
    device.set(0, b"\x07")
    # the backend's power_off in the same turn: the link sends the switch ahead of the set, so
    # the runner would put the set into a device without power
    bus.power_off(2 * MS)
    assert link.receive(Sync(2 * MS)) == [Wait(0, None, None)]
    assert device.contents(0) == b"\x01"
    with pytest.raises(BoardOff, match="the board is off, and the device with it"):
        device.set(0, b"\x08")
    bus.power_on(3 * MS)
    device.set(0, b"\x09")
    assert device.contents(0) == b"\x09"


def ack(t: int, address: int, applied: bool = True) -> I2cSetAck:
    return I2cSetAck(t, 21, 22, address, applied)


def test_a_set_is_shown_at_once_and_takes_the_runners_order_at_its_acknowledgement(
    bus: I2cBus, board: Board
) -> None:
    device = bus.device(0x20)
    board.started = True
    link = started(bus)
    link.receive(Sync(0))
    board.now = 3 * MS
    device.set(0, b"\x55")
    assert device.contents(0) == b"\x55"
    link.receive(Sync(3 * MS))
    # a write that ended before the runner put the set in, reported after the test made it
    link.receive(write(3 * MS + 10, 0x20, 0, b"\x09"))
    assert device.contents(0) == b"\x55"
    link.receive(ack(4 * MS, 0x20))
    assert device.contents(0) == b"\x55"
    # and one after it
    link.receive(write(5 * MS, 0x20, 0, b"\x0a"))
    assert device.contents(0) == b"\x0a"


def test_a_dropped_set_leaves_the_runners_bytes_and_an_acknowledgement_nobody_asked_for_fails(
    bus: I2cBus, board: Board
) -> None:
    device = bus.device(0x20, contents=b"\x01")
    board.started = True
    link = started(bus)
    link.receive(Sync(0))
    board.now = 3 * MS
    device.set(0, b"\x55")
    link.receive(Sync(3 * MS))
    link.receive(ack(4 * MS, 0x20, applied=False))
    assert device.contents(0) == b"\x01"
    link.receive(ack(5 * MS, 0x20))
    assert link.error is not None
    assert "acknowledged a set for 0x20, and the link sent none for it" in link.error


def test_a_set_the_runner_put_in_before_restoring_the_device_is_lost_with_it(
    bus: I2cBus, board: Board
) -> None:
    device = bus.device(0x20, contents=b"\x01")
    board.started = True
    link = started(bus)
    link.receive(Sync(0))
    board.now = 3 * MS
    device.set(0, b"\x55")
    link.receive(Sync(3 * MS))
    board.now = 4 * MS
    bus.power_off(4 * MS)
    assert device.contents(0) == b"\x01"
    # it waited for a transfer, which the switch ended, and went in at the switch's boundary
    link.receive(Sync(4 * MS))
    link.receive(ack(4 * MS + 10, 0x20))
    assert device.contents(0) == b"\x01"


def test_a_set_for_an_idle_device_may_be_acknowledged_before_one_that_waits(
    bus: I2cBus, board: Board
) -> None:
    busy = bus.device(0x20)
    idle = bus.device(0x21)
    board.started = True
    link = started(bus)
    link.receive(Sync(0))
    board.now = 3 * MS
    busy.set(0, b"\x01")
    idle.set(0, b"\x02")
    link.receive(Sync(3 * MS))
    # 0x20 waits for its transfer; 0x21's set goes in first
    link.receive(ack(3 * MS, 0x21))
    assert link.error is None
    link.receive(write(4 * MS, 0x20, 0, b"\x09"))
    link.receive(ack(4 * MS, 0x20))
    assert link.error is None
    assert (busy.contents(0), idle.contents(0)) == (b"\x01", b"\x02")
