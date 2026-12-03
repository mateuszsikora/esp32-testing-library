"""firmware/i2c_devices against the register devices a test puts on the devkit's I2C bus, on the
classic ESP32, the ESP32-S3, the ESP32-C3 and the ESP32-C6: each transfer's writes and reads, bytes
the test sets between two reads, `next_write`, the NACK of an address nobody answers with the
driver's error, and the declared bytes coming back with the supply. On the ESP32-P4 and the
ESP32-S31, whose I2C controllers esp32sim matches no device to by its pins, a device skips the
test with the reason. Needs `make firmware` (i2c_devices, and hello_world of the P4 and the S31).
`tests/test_i2c_devices.py` has the same without the emulator."""

import pytest

from esp32tl.backends.esp32sim import BackendError, Esp32Sim
from esp32tl.interfaces.console import Console
from esp32tl.interfaces.i2c import I2cDevice
from esp32tl.units import seconds

# The chip, its devkit profile, and the build directory of firmware/i2c_devices for it.
CHIPS = [
    ("esp32", "esp32-devkitc", "build"),
    ("esp32s3", "esp32-s3-devkitc", "build-esp32s3"),
    ("esp32c3", "esp32-c3-devkitm", "build-esp32c3"),
    ("esp32c6", "esp32-c6-devkitc", "build-esp32c6"),
]
# The devkits' [i2c.main], which firmware/i2c_devices's defaults are.
PINS = {"esp32": (21, 22), "esp32s3": (8, 9), "esp32c3": (1, 3), "esp32c6": (2, 3)}

EEPROM = b"\x01\x02\x03\x04"


def devices(board: Esp32Sim) -> tuple[I2cDevice, I2cDevice, I2cDevice]:
    """What firmware/i2c_devices talks to: an expander's port without a register pointer, an
    EEPROM with a 16-bit one, holding `EEPROM` at 0x0100, and a part with 8-bit registers. Nothing
    at 0x33."""
    bus = board.i2c("main")
    expander = bus.device(0x20, pointer=0)
    eeprom = bus.device(0x50, pointer=2, contents={0x0100: EEPROM})
    regs = bus.device(0x68)
    return expander, eeprom, regs


def boot(console: Console) -> None:
    """The lines of one boot of firmware/i2c_devices with `devices`, to its first look at regs."""
    console.expect_exact("expander 0x20: write 5a: ESP_OK", timeout=2)
    console.expect_exact("eeprom 0x50: read 0x0100: 01 02 03 04: ESP_OK", timeout=1)
    console.expect_exact("regs 0x68: write 0x10: aa bb: ESP_OK", timeout=1)
    console.expect_exact("nobody 0x33: read: ESP_ERR_INVALID_STATE", timeout=1)
    console.expect_exact("regs 0x68: 0x00 = 00", timeout=1)


def on_chip(chip: str, profile: str, build: str) -> type:
    """The tests of one chip, as a class: its devkit profile and its build of the image on the
    class, where esp32tl reads the markers at collection, not through `pytest.param`."""

    @pytest.mark.board_profile(profile)
    @pytest.mark.app_path("../firmware/i2c_devices", build_dir=build)
    class Tests:
        def test_each_transfer_reaches_its_device_and_an_address_nobody_answers_is_nacked(
            self, board: Esp32Sim, console: Console
        ) -> None:
            expander, eeprom, regs = devices(board)
            board.power_on()
            sda, scl = PINS[chip]
            console.expect_exact(f"i2c_devices: SDA GPIO{sda} SCL GPIO{scl}", timeout=2)
            boot(console)
            assert [(w.register, w.data) for w in expander.writes] == [(None, b"\x5a")]
            assert expander.contents(0) == b"\x5a"
            # the EEPROM's address alone is no write: the read says where it started
            assert eeprom.writes == []
            assert [(r.register, r.data, r.length) for r in eeprom.reads] == [(0x0100, EEPROM, 4)]
            first = regs.writes[0]
            assert (first.register, first.data) == (0x10, b"\xaa\xbb")
            assert regs.contents(0x10, 2) == b"\xaa\xbb"
            assert first.at <= regs.reads[0].at <= board.now
            # the acknowledgement of the first value the firmware read, 0
            board.wait_until(lambda: len(regs.writes) > 1, within=seconds(1))
            assert (regs.writes[1].register, regs.writes[1].data) == (0x01, b"\x01")

        def test_bytes_the_test_sets_reach_the_next_read_and_next_write_sees_the_answer(
            self, board: Esp32Sim, console: Console
        ) -> None:
            _, _, regs = devices(board)
            board.power_on()
            boot(console)
            # the acknowledgement of 0, after which the firmware writes nothing until 0x00 changes
            board.wait_until(lambda: len(regs.writes) > 1, within=seconds(1))
            answer = regs.next_write(0x01)
            set_at = board.now
            regs.set(0x00, b"\x07")
            write = board.wait_until(answer, within=seconds(1))
            assert write.data == b"\x08"
            assert set_at < write.at
            console.expect_exact("regs 0x68: 0x00 = 07", timeout=1)
            assert regs.contents(0x00, 2) == b"\x07\x08"
            # every read of register 0x00 after the answer read 7
            assert all(r.data == b"\x07" for r in regs.reads if r.at > write.at)

        def test_a_reset_keeps_the_devices_bytes_and_a_power_cycle_restores_the_declared_ones(
            self, board: Esp32Sim, console: Console
        ) -> None:
            _, eeprom, regs = devices(board)
            board.power_on()
            boot(console)
            eeprom.set(0x0100, b"\x09\x09\x09\x09")
            board.reset()
            console.expect_exact("eeprom 0x50: read 0x0100: 09 09 09 09: ESP_OK", timeout=2)
            board.power_off()
            assert eeprom.contents(0x0100, 4) == EEPROM
            assert regs.contents(0x10, 2) == b"\0\0"
            board.wait(seconds(0.1))
            board.power_on()
            boot(console)
            assert eeprom.reads[-1].data == EEPROM

    Tests.__name__ = Tests.__qualname__ = f"TestOn{chip.upper()}"
    return Tests


TestOnESP32, TestOnESP32S3, TestOnESP32C3, TestOnESP32C6 = (on_chip(*chip) for chip in CHIPS)


@pytest.mark.app_path("../firmware/hello_world")
@pytest.mark.board_profile("gps-alarm-clock")
def test_a_bus_the_profile_does_not_have_is_refused_with_its_interfaces(board: Esp32Sim) -> None:
    with pytest.raises(BackendError, match=r"the board profile gps-alarm-clock has no i2c\.main;"):
        board.i2c("main")


def p4_or_s31(chip: str) -> type:
    """The skip on the ESP32-P4 or the ESP32-S31, with a profile of tests/boards/ that has the
    bus, and the chip's hello_world: the device never reaches a firmware."""

    title = {"esp32p4": "ESP32-P4", "esp32s31": "ESP32-S31"}[chip]

    @pytest.mark.board_profile(path=f"boards/esp32-{chip.removeprefix('esp32')}-i2c.toml")
    @pytest.mark.app_path("../firmware/hello_world", build_dir=f"build-{chip}")
    class Tests:
        def test_a_device_skips_the_test_with_the_gap(self, board: Esp32Sim) -> None:
            with pytest.raises(
                pytest.skip.Exception, match=rf"i2c.main on {chip}: esp32sim's {title} does not"
            ):
                board.i2c("main").device(0x20)

    Tests.__name__ = Tests.__qualname__ = f"TestOn{chip.upper()}"
    return Tests


TestOnESP32P4, TestOnESP32S31 = (p4_or_s31(chip) for chip in ("esp32p4", "esp32s31"))
