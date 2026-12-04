"""firmware/rgb_panel on the ESP32-S3, with its frame buffers in internal RAM, as rgb_panel_psram
in PSRAM, and as rgb_panel_bounce an 800 x 480 panel with its frame buffers in PSRAM behind bounce
buffers: the frames it streams to its RGB panel through the LCD_CAM reach `board.display` as changes
of the picture, with their pixels on request: the first frame's quadrants, no entry while the panel
refreshes the same picture, the frames after two `fill`s, a PNG of the picture, and the first frame
of a boot after a reset, with no image between the reset and it nor while the board is off; and the
VSYNC period the firmware measures against the one the panel's timings give. Other chips skip a test
that asks for the display. Needs `make firmware` (rgb_panel, rgb_panel_psram and rgb_panel_bounce
for the S3, hello_world for the C3). `tests/test_display.py` has the same without the emulator."""

import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

import pytest

from esp32tl.backends.esp32sim import Esp32Sim
from esp32tl.interfaces import BoardOff
from esp32tl.interfaces.console import Console
from esp32tl.interfaces.display import Display, DisplayFrame
from esp32tl.units import ms, seconds

RED, GREEN, BLUE, WHITE = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)


@dataclass(frozen=True)
class Image:
    """A build of firmware/rgb_panel: its name, its panel's size, the line it prints once its
    panel is on, and the VSYNC period its timings give, in microseconds."""

    name: str
    width: int
    height: int
    line: str
    period_us: int


IMAGES = [
    # 180 x 130 clocks a frame at 2 MHz
    Image("rgb_panel", 160, 120, "rgb_panel: 160x120 quadrants", 11_700),
    Image(
        "rgb_panel_psram",
        160,
        120,
        "rgb_panel: 160x120 quadrants, frame buffers in PSRAM",
        11_700,
    ),
    # 820 x 516 clocks a frame at 16 MHz
    Image(
        "rgb_panel_bounce",
        800,
        480,
        "rgb_panel: 800x480 quadrants, frame buffers in PSRAM, 10-line bounce buffers",
        26_445,
    ),
]

# How far the period the firmware measures may be from the timings', as a fraction of them: at the
# esp32sim pin, every image's comes about 0.12 % long (validation-firmware-technical.md, "Frame
# timing").
PERIOD_TOLERANCE = 0.01


def first_frame(board: Esp32Sim, console: Console, line: str) -> DisplayFrame:
    """Powers the board on and waits for the panel's first frame."""
    first = board.display.next_frame()
    board.power_on()
    console.expect_exact(line, timeout=2)
    return board.wait_until(first, within=seconds(1))


def fill(board: Esp32Sim, console: Console, colour: str) -> DisplayFrame:
    """Has the firmware fill the screen with `colour`, and returns the frame it shows."""
    changed = board.display.next_frame()
    console.sendline(f"fill {colour}")
    console.expect_exact(f"rgb_panel: fill {colour}: ESP_OK", timeout=1)
    return board.wait_until(changed, within=seconds(1))


def corners(display: Display) -> tuple[tuple[int, int, int], ...]:
    image = display.image()
    return tuple(
        image.pixel(x, y) for x, y in ((0, 0), (image.width - 1, 0), (0, image.height - 1))
    )


def on_the_s3(build: Image) -> type:
    """The tests of one image, as a class: its build on the class, where esp32tl reads the markers
    at collection, not through `pytest.param`."""
    WIDTH, HEIGHT, line = build.width, build.height, build.line

    @pytest.mark.board_profile("esp32-s3-devkitc")
    @pytest.mark.app_path(f"../firmware/{build.name}", build_dir="build-esp32s3")
    class Tests:
        def test_the_first_frame_shows_the_quadrants(
            self, board: Esp32Sim, console: Console
        ) -> None:
            first = board.display.next_frame()
            board.power_on()
            console.expect_exact(line, timeout=2)
            frame = board.wait_until(first, within=seconds(1))
            assert (frame.width, frame.height) == (WIDTH, HEIGHT)
            assert frame.at <= board.now
            image = board.display.image()
            assert (image.width, image.height, image.digest) == (WIDTH, HEIGHT, frame.digest)
            assert image.pixel(0, 0) == image.pixel(WIDTH // 2 - 1, HEIGHT // 2 - 1) == RED
            assert image.pixel(WIDTH - 1, 0) == image.pixel(WIDTH // 2, HEIGHT // 2 - 1) == GREEN
            assert image.pixel(0, HEIGHT - 1) == image.pixel(WIDTH // 2 - 1, HEIGHT // 2) == BLUE
            assert (
                image.pixel(WIDTH - 1, HEIGHT - 1) == image.pixel(WIDTH // 2, HEIGHT // 2) == WHITE
            )

        def test_a_panel_that_refreshes_the_same_picture_adds_no_frame(
            self, board: Esp32Sim, console: Console
        ) -> None:
            first_frame(board, console, line)
            # about 85 refreshes a second at 160 x 120 and 2 MHz, 38 at 800 x 480 and 16 MHz
            board.wait(seconds(0.5))
            assert len(board.display.frames) == 1

        def test_each_fill_is_the_next_frame_whole(self, board: Esp32Sim, console: Console) -> None:
            first = first_frame(board, console, line)
            # the REPL reads the console from its prompt on
            console.expect_exact("rgb_panel>", timeout=1)
            # an argument without a digit is no colour: the screen stays as it is
            console.sendline('fill ""')
            console.expect_exact(
                "rgb_panel: fill takes an RGB565 colour, four hex digits", timeout=1
            )
            assert board.display.frames == [first]
            blue = fill(board, console, "001f")
            assert blue.digest != first.digest
            assert first.at < blue.at
            assert corners(board.display) == (BLUE, BLUE, BLUE)
            assert board.display.image().digest == blue.digest
            # at once: the firmware fills the buffer the panel has just left
            green = fill(board, console, "07e0")
            assert corners(board.display) == (GREEN, GREEN, GREEN)
            # the driver switches the frame buffer between two frames: none shows half of each
            board.wait(seconds(0.1))
            assert board.display.frames == [first, blue, green]

        def test_save_png_writes_the_picture(
            self, board: Esp32Sim, console: Console, tmp_path: Path
        ) -> None:
            first_frame(board, console, line)
            path = board.display.image().save_png(tmp_path / "screen.png")
            data = path.read_bytes()
            assert data[:8] == b"\x89PNG\r\n\x1a\n"
            assert struct.unpack(">4sIIBBBBB", data[12:29]) == (
                b"IHDR",
                WIDTH,
                HEIGHT,
                8,
                2,
                0,
                0,
                0,
            )
            idat = data.index(b"IDAT")
            (length,) = struct.unpack(">I", data[idat - 4 : idat])
            rows = zlib.decompress(data[idat + 4 : idat + 4 + length])
            stride = 1 + WIDTH * 3
            assert len(rows) == HEIGHT * stride
            top, bottom = rows[:stride], rows[(HEIGHT - 1) * stride :]
            assert (top[0], tuple(top[1:4]), tuple(top[-3:])) == (0, RED, GREEN)
            assert (tuple(bottom[1:4]), tuple(bottom[-3:])) == (BLUE, WHITE)

        def test_the_first_frame_after_a_reset_is_a_frame_whatever_it_shows(
            self, board: Esp32Sim, console: Console
        ) -> None:
            first = first_frame(board, console, line)
            again = board.display.next_frame()
            board.reset()
            # asked for, not reached yet: the old boot's frames are gone all the same
            with pytest.raises(LookupError, match=r"no complete frame since board\.reset\(\) at"):
                board.display.image()
            # the chip has reset, and its bootloader runs: the panel takes no frame for tens of ms
            board.wait(ms(1))
            assert len(board.boots) == 2
            # the old boot's frames are not what the panel shows
            with pytest.raises(
                LookupError, match=r"no complete frame since boot 2 began, at \d+\.\d+ s"
            ):
                board.display.image()
            console.expect_exact(line, timeout=2)
            frame = board.wait_until(again, within=seconds(1))
            assert frame.digest == first.digest
            assert frame.at > first.at
            assert len(board.display.frames) == 2
            assert corners(board.display) == (RED, GREEN, BLUE)

        def test_the_board_off_has_no_image_nor_the_boot_before_a_power_cycle(
            self, board: Esp32Sim, console: Console
        ) -> None:
            first_frame(board, console, line)
            board.power_off()
            with pytest.raises(BoardOff, match="the board is off, and the panel with it"):
                board.display.image()
            board.wait(ms(10))
            again = board.display.next_frame()
            board.power_on()
            # the power-on reset the run has not reached yet: no frame of the boot before it
            with pytest.raises(
                LookupError, match=r"no complete frame since board\.power_on\(\) at"
            ):
                board.display.image()
            board.wait_until(again, within=seconds(1))
            assert corners(board.display) == (RED, GREEN, BLUE)

        def test_the_image_before_the_first_frame_says_so(self, board: Esp32Sim) -> None:
            board.power_on()
            # the bootloader has not started the application yet
            with pytest.raises(
                LookupError, match="the panel has had no complete frame since power-on"
            ):
                board.display.image()

        def test_the_vsync_period_is_the_panel_timings(
            self, board: Esp32Sim, console: Console
        ) -> None:
            first_frame(board, console, line)
            console.expect_exact("rgb_panel>", timeout=1)
            console.sendline("vsync 0")
            console.expect_exact("rgb_panel: vsync takes a number of frames, 1 to 1000", timeout=1)
            console.sendline("vsync 20")
            # 20 frames of the firmware's own time, whatever it is
            found = console.expect(
                r"rgb_panel: vsync (\d+) frames, (\d+) us a frame, expected (\d+) us",
                timeout=seconds(10),
            )
            frames, mean, expected = (int(group) for group in found.groups())
            # a late wake-up of the firmware's task times one frame more, and the mean holds
            assert frames >= 20
            assert expected == build.period_us
            assert abs(mean - expected) <= expected * PERIOD_TOLERANCE, (
                f"a frame every {mean} us, the panel's timings give {expected} us"
            )

    Tests.__name__ = Tests.__qualname__ = f"TestOn{build.name.title().replace('_', '')}"
    return Tests


TestOnRgbPanel, TestOnRgbPanelPsram, TestOnRgbPanelBounce = (on_the_s3(image) for image in IMAGES)


@pytest.mark.board_profile("esp32-c3-devkitm")
@pytest.mark.app_path("../firmware/hello_world", build_dir="build-esp32c3")
def test_another_chip_skips_with_the_reason(board: Esp32Sim) -> None:
    with pytest.raises(
        pytest.skip.Exception,
        match="display on esp32c3: esp32sim gives the board the frames of the ESP32-S3's"
        " LCD_CAM RGB interface only",
    ):
        _ = board.display
