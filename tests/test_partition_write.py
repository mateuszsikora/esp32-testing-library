"""`board.write_partition` on firmware/persistence, which counts its boots in NVS and prints the
`note` the test wrote beside the count: an NVS image written as raw bytes before power-on and
between two boots, in order with `board.nvs`, and bytes in the app partition past the app, read back
with `board.flash()`. Needs `make firmware` (persistence)."""

import pytest

from esp32tl.backends.esp32sim import Esp32Sim
from esp32tl.flash import nvs_image, u32
from esp32tl.interfaces import BoardOff
from esp32tl.interfaces.console import Console
from esp32tl.units import seconds

pytestmark = pytest.mark.app_path("../firmware/persistence")

# The size of persistence's `nvs` partition, ESP-IDF's single-app table's.
NVS_SIZE = 0x6000


def test_an_nvs_image_written_as_bytes_before_power_on_is_what_the_firmware_reads(
    board: Esp32Sim, console: Console
) -> None:
    image = nvs_image({"persistence": {"boots": u32(10), "note": "raw"}}, NVS_SIZE)
    board.write_partition("nvs", image)
    board.power_on()
    console.expect_exact("persistence: boot=11 ")
    console.expect_exact("persistence: note=raw")
    console.expect_exact("persistence: done")
    assert "board.write_partition('nvs', <24576 bytes>, offset=0x0)" in board.report(run=True)


@pytest.mark.parametrize("later", ["write_partition", "nvs"])
def test_the_later_of_nvs_and_a_partition_write_is_what_the_firmware_reads(
    board: Esp32Sim, console: Console, later: str
) -> None:
    def keys() -> None:
        board.nvs({"persistence": {"boots": u32(10), "note": "keys"}})

    def raw() -> None:
        image = nvs_image({"persistence": {"boots": u32(10), "note": "bytes"}}, NVS_SIZE)
        board.write_partition("nvs", image)

    first, second = (keys, raw) if later == "write_partition" else (raw, keys)
    first()
    second()
    board.power_on()
    console.expect_exact("persistence: boot=11 ")
    console.expect_exact(f"persistence: note={'bytes' if later == 'write_partition' else 'keys'}")
    console.expect_exact("persistence: done")


def test_a_write_after_a_power_off_reaches_the_next_boot_and_leaves_the_rest_of_the_flash(
    board: Esp32Sim, console: Console
) -> None:
    board.power_on()
    console.expect_exact("persistence: boot=2 ")
    console.expect_exact("persistence: done")
    board.power_off()
    before = board.flash()
    factory = before.table["factory"]
    marker = b"esp32tl-marker"
    at = factory.size - len(marker)
    # in the instant the supply went off, the board's time not moving
    now = board.now
    board.write_partition("factory", marker, offset=at)
    assert board.now == now
    after = board.flash()
    assert after.partition("factory")[at:] == marker
    # every byte but the marker's as it was: the app before it, the firmware's NVS, the rest
    start = factory.offset + at
    assert after.contents[:start] == before.contents[:start]
    assert after.contents[start + len(marker) :] == before.contents[start + len(marker) :]
    assert after.nvs() == {"persistence": {"boots": u32(2)}}

    board.write_partition("nvs", nvs_image({"persistence": {"boots": u32(20)}}, NVS_SIZE))
    board.wait(seconds(1))
    board.power_on()
    console.expect_exact("persistence: boot=21 ")
    console.expect_exact("persistence: done")
    assert board.flash().partition("factory")[at:] == marker


def test_a_partition_write_on_a_board_that_is_on_is_refused(
    board: Esp32Sim, console: Console
) -> None:
    board.power_on()
    console.expect_exact("persistence: done")
    with pytest.raises(BoardOff) as on:
        board.write_partition("nvs", b"late")
    assert str(on.value) == (
        "board.write_partition: the board is on: call board.power_off() first, and write the"
        " flash while it is off"
    )
    assert board.flash().nvs() == {"persistence": {"boots": u32(2)}}
