"""The display without the emulator: RGB565 to 8-bit RGB, `pixel`, the PNG writer, `frames` and
`next_frame`, and the messages of the RGB panel through the codec. `tests/test_rgb_panel.py` runs
them against a firmware."""

import struct
import zlib
from pathlib import Path

import pytest

from esp32tl.interfaces.display import Display, DisplayFrame, DisplayImage, png, rgb888
from esp32tl.link.protocol import (
    LcdFrame,
    LcdRead,
    LcdReadAck,
    ProtocolError,
    decode_harness,
    decode_runner,
    encode,
)
from esp32tl.units import Duration


@pytest.mark.parametrize(
    ("value", "rgb"),
    [
        (0x0000, (0, 0, 0)),
        (0xFFFF, (255, 255, 255)),
        (0xF800, (255, 0, 0)),
        (0x07E0, (0, 255, 0)),
        (0x001F, (0, 0, 255)),
        # the top bits repeat into the low ones: 0b10000 is 0b10000100, 0b100000 is 0b10000010
        (0x8410, (132, 130, 132)),
        (0x0821, (8, 4, 8)),
    ],
)
def test_rgb565_scales_to_8_bits_with_full_scale_at_255(
    value: int, rgb: tuple[int, int, int]
) -> None:
    assert rgb888(value) == rgb


def image(width: int, height: int, values: list[int]) -> DisplayImage:
    return DisplayImage(
        width, height, b"".join(v.to_bytes(2, "little") for v in values), "0123456789abcdef"
    )


def test_a_pixel_is_read_row_by_row_from_the_top_left_little_endian() -> None:
    picture = image(2, 2, [0xF800, 0x07E0, 0x001F, 0xFFFF])
    assert picture.pixel(0, 0) == (255, 0, 0)
    assert picture.pixel(1, 0) == (0, 255, 0)
    assert picture.pixel(0, 1) == (0, 0, 255)
    assert picture.pixel(1, 1) == (255, 255, 255)
    # the pixels stay out of the repr
    assert "rgb565" not in repr(picture)


def test_a_pixel_outside_the_frame_or_not_a_whole_number_is_refused() -> None:
    picture = image(2, 1, [0, 0])
    with pytest.raises(IndexError, match="pixel: x is 2, outside the frame's 2x1"):
        picture.pixel(2, 0)
    with pytest.raises(IndexError, match="pixel: y is -1, outside the frame's 2x1"):
        picture.pixel(0, -1)
    with pytest.raises(TypeError, match=r"pixel: x is 1\.0, not a whole number"):
        picture.pixel(1.0, 0)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="pixel: y is True, not a whole number"):
        picture.pixel(0, True)


def test_an_image_of_the_wrong_length_is_refused() -> None:
    with pytest.raises(ValueError, match="a frame of 2x2 RGB565 pixels is 8 bytes, not 4"):
        DisplayImage(2, 2, bytes(4), "0123456789abcdef")


def chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    """The chunks of a PNG, each checked against its CRC."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    found, at = [], 8
    while at < len(data):
        (length,) = struct.unpack(">I", data[at : at + 4])
        kind, body = data[at + 4 : at + 8], data[at + 8 : at + 8 + length]
        (crc,) = struct.unpack(">I", data[at + 8 + length : at + 12 + length])
        assert crc == zlib.crc32(kind + body)
        found.append((kind, body))
        at += 12 + length
    return found


def test_the_png_is_8_bit_rgb_with_a_filter_byte_per_row() -> None:
    data = png(2, 2, b"".join(v.to_bytes(2, "little") for v in [0xF800, 0x07E0, 0x001F, 0xFFFF]))
    (ihdr, header), (idat, body), (iend, end) = chunks(data)
    assert (ihdr, idat, iend, end) == (b"IHDR", b"IDAT", b"IEND", b"")
    assert struct.unpack(">IIBBBBB", header) == (2, 2, 8, 2, 0, 0, 0)
    assert zlib.decompress(body) == bytes([0, 255, 0, 0, 0, 255, 0, 0, 0, 0, 255, 255, 255, 255])


def test_save_png_writes_the_file_and_returns_its_path(tmp_path: Path) -> None:
    picture = image(1, 1, [0x07E0])
    path = picture.save_png(tmp_path / "screen.png")
    assert path == tmp_path / "screen.png"
    assert path.read_bytes() == png(1, 1, picture.rgb565)


def test_next_frame_starts_at_its_call_and_image_reads_the_runner() -> None:
    frames: list[DisplayFrame] = [DisplayFrame(Duration(1), 2, 1, "00000000000000aa")]
    reads: list[DisplayImage] = []

    def read() -> DisplayImage:
        reads.append(image(2, 1, [0, 0]))
        return reads[-1]

    display = Display(frames, read)
    assert display.frames == frames
    nxt = display.next_frame()
    assert repr(nxt) == "the next frame on the display"
    assert nxt() is None
    frames.append(DisplayFrame(Duration(5), 2, 1, "00000000000000bb"))
    frames.append(DisplayFrame(Duration(9), 2, 1, "00000000000000aa"))
    assert nxt() == frames[1]
    assert nxt() == frames[1]
    assert display.image() is reads[0]


def test_the_panel_s_messages_round_trip_through_the_codec() -> None:
    for message in (
        LcdFrame(5, 160, 120, "0123456789abcdef"),
        LcdReadAck(5, 160, 120, "0123456789abcdef"),
        LcdReadAck(5, None, None, None),
        LcdReadAck(5, 160, 120, "0123456789abcdef", "/tmp/lcd.bin: no space"),
    ):
        assert decode_runner(encode(message)) == message
    assert decode_harness(encode(LcdRead("/tmp/lcd.bin"))) == LcdRead("/tmp/lcd.bin")


@pytest.mark.parametrize(
    ("line", "error"),
    [
        (
            b'{"type":"lcd_frame","t":0,"width":2,"height":1,"digest":"ABCDEF0123456789"}',
            "digest is 'ABCDEF0123456789', not 16 lowercase hexadecimal digits",
        ),
        (
            b'{"type":"lcd_frame","t":0,"width":2,"height":1,"digest":"abc"}',
            "digest is 'abc', not 16 lowercase hexadecimal digits",
        ),
        (b'{"type":"lcd_frame","t":0,"width":0,"height":1,"digest":"0123456789abcdef"}', "width"),
        (
            b'{"type":"lcd_read_ack","t":0,"width":2,"height":1,"digest":null}',
            "width, height and digest are all null or none of them",
        ),
    ],
)
def test_what_the_panel_s_messages_refuse(line: bytes, error: str) -> None:
    with pytest.raises(ProtocolError, match=error):
        decode_runner(line)
