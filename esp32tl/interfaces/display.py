"""The board's display: what the firmware shows on the panel of the chip's RGB interface.

On the ESP32-S3 the firmware streams its frame buffer to an RGB (DPI) panel through the LCD_CAM
peripheral, which refreshes the panel many times a second with mostly the same picture. The runner
compares each complete frame with the one before and reports only those that change the picture,
and the first of each boot, whatever it shows: those are `frames`, each with its time on the
board's clock, its size and a digest of its bytes, so that a test sees the screen come up and
change without the pixels crossing the link. `image()` asks the runner for the pixels of the last
of them, a frame of the boot under way only: the panel takes none between a reset of the chip and
the new boot's first frame; `pixel` reads one as 8-bit RGB, and `save_png` writes the
picture for a test that compares it with a reference image of its own.
"""

import struct
import zlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

from esp32tl.interfaces.condition import Condition, FirstFrom
from esp32tl.units import Duration


@dataclass(frozen=True)
class DisplayFrame:
    """A complete frame of the panel that changed its picture, or came first in its boot, at `at`
    on the board's clock: `width` x `height` pixels, whose RGB565 bytes have the digest `digest`,
    FNV-1a of 64 bits as 16 lowercase hexadecimal digits. The digest is of the bytes alone: two
    frames with one digest and one size show the same picture, short of a collision of the hash,
    and frames of other sizes may share a digest."""

    at: Duration
    width: int
    height: int
    digest: str


@dataclass(frozen=True)
class DisplayImage:
    """The pixels of a frame of the panel: `width` x `height`, row by row from the top left, each
    an RGB565 value, little-endian, in `rgb565`, as the firmware's frame buffer holds them; and
    their `digest`, that of the `DisplayFrame` it is."""

    width: int
    height: int
    rgb565: bytes = field(repr=False)
    digest: str

    def __post_init__(self) -> None:
        if len(self.rgb565) != self.width * self.height * 2:
            raise ValueError(
                f"a frame of {self.width}x{self.height} RGB565 pixels is"
                f" {self.width * self.height * 2} bytes, not {len(self.rgb565)}"
            )

    def pixel(self, x: int, y: int) -> tuple[int, int, int]:
        """The pixel at column `x` and row `y`, from the top left, as 8-bit red, green and blue:
        each RGB565 channel scaled up with its top bits repeated, so that full scale is 255."""
        for name, value, size in (("x", x, self.width), ("y", y, self.height)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"pixel: {name} is {value!r}, not a whole number")
            if not 0 <= value < size:
                raise IndexError(
                    f"pixel: {name} is {value}, outside the frame's {self.width}x{self.height}"
                )
        offset = (y * self.width + x) * 2
        return rgb888(int.from_bytes(self.rgb565[offset : offset + 2], "little"))

    def save_png(self, path: str | Path) -> Path:
        """Writes the picture to `path` as a PNG, 8-bit RGB, and returns the path; a relative one
        is the working directory's, as `open` takes it."""
        target = Path(path)
        target.write_bytes(png(self.width, self.height, self.rgb565))
        return target


def rgb888(value: int) -> tuple[int, int, int]:
    """An RGB565 value as 8-bit red, green and blue."""
    red, green, blue = value >> 11 & 0x1F, value >> 5 & 0x3F, value & 0x1F
    return red << 3 | red >> 2, green << 2 | green >> 4, blue << 3 | blue >> 2


@cache
def _rgb888_table() -> tuple[bytes, ...]:
    """Every RGB565 value's 8-bit red, green and blue, by value."""
    return tuple(bytes(rgb888(value)) for value in range(1 << 16))


def png(width: int, height: int, rgb565: bytes) -> bytes:
    """A PNG of `width` x `height` RGB565 pixels, little-endian: 8-bit RGB, no interlace, each row
    with filter type 0 (PNG specification, third edition, sections 11.2.1 and 9)."""
    table = _rgb888_table()
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        row = rgb565[y * width * 2 : (y + 1) * width * 2]
        for offset in range(0, len(row), 2):
            rows += table[row[offset] | row[offset + 1] << 8]

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFF_FFFF)
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(rows)))
        + chunk(b"IEND", b"")
    )


class Display:
    """The panel on the chip's RGB interface, as `board.display` gives it: `frames`, the frames
    that changed its picture as the link brought them, and `image()`, the pixels of the last of
    them, read from the runner when called."""

    def __init__(self, frames: Sequence[DisplayFrame], read: Callable[[], DisplayImage]) -> None:
        self._frames = frames
        self._read = read

    @property
    def frames(self) -> Sequence[DisplayFrame]:
        """The frames that changed the panel's picture, oldest first, and the first of each boot,
        whatever it shows: a frame that repeats the one before adds none, however often the
        panel refreshes."""
        return self._frames

    def next_frame(self) -> Condition[DisplayFrame | None]:
        """A described condition for the first frame after this call that changes the picture,
        or is the first of a boot. The boundary is the frames there are now, `frames` at this
        call; the condition consumes nothing, and returns the same frame each time it is
        asked."""
        return Condition(
            FirstFrom(lambda: self._frames, len(self._frames), lambda _: True),
            "the next frame on the display",
        )

    def image(self) -> DisplayImage:
        """The pixels of the last of `frames`, read from the runner; the board's time does not
        move. Only a frame of the boot under way: before the panel's first complete frame since
        power-on, or since the chip's last reset, the run's or one the test has just asked for with
        `board.reset()` or `board.power_on()`, it raises `LookupError`, and with the board's supply
        off `BoardOff`."""
        return self._read()
