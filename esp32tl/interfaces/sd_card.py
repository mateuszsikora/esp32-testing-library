"""The board profile's SD card slot, `sd_card`: what is in it. The `sd_card` fixture is it.

On the `esp32sim` backend the card is a model in the runner, holding an image file: an SD card in
SPI mode on the slot's pins, which writes what the firmware writes into the file as it goes. The
test puts a card in before power-on, and may take it out and put one in while the firmware runs.
The image builder and reader use mtools, and `CardImage.blocks` and `layout` read the image's FAT
file system themselves; external image paths remain supported.

The test can also make the card fail or slow down at block level, from the board's current
instant on: `sd_card.fail("write")`, `sd_card.delay("read", ms(50))`, or only watch what the
firmware does with it: `sd_card.observe("write")`. The rules go to the runner on the link
(`sd_fault`, `sd_clear`), and what they met comes back (`sd_op`) as `FaultedOperation`s. A rule
that delays a write may say what the card holds when it loses its power before the delay is over
(`on_power_loss`); that it did comes back too (`sd_lost`).
"""

import errno
import os
import shutil
import struct
import subprocess
import threading
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory, mkdtemp
from typing import Literal

from esp32tl.boards import SdCardRoute
from esp32tl.boards.capabilities import Request
from esp32tl.interfaces import RunEnded, SourceError
from esp32tl.interfaces.history import History
from esp32tl.interfaces.uart import same_file
from esp32tl.link.boardlink import Interface, LinkError, counted
from esp32tl.link.protocol import (
    SD_COUNT_MAX,
    SD_DELAY_MAX,
    Input,
    SdCardChange,
    SdClear,
    SdFault,
    SdLost,
    SdOp,
)
from esp32tl.report import RunLog
from esp32tl.units import Duration

# The capacity unit of a high capacity card (CSD C_SIZE): an image is a whole number of them.
UNIT = 512 * 1024
# The most a card holds: 2^22 units (CSD C_SIZE).
MAX_SIZE = UNIT << 22
# The most the builder makes, in MiB: 1 TiB, as #132 chose after mformat asserted near 2 TiB, which
# mtools 4.0.43 and 4.0.50 have not repeated; `insert` goes further
# (docs/features/pytest-plugin-technical.md).
BUILD_MAX_MB = 1 << 20
# The clusters the builder makes, in KiB: mformat's -c takes 2 to 128 sectors.
CLUSTER_KB = (1, 2, 4, 8, 16, 32, 64)
# From here on the builder makes FAT32 whatever the clusters, in the geometry its BPB usually has.
FAT32_FROM_MB = 512
FAT32_HEADS = 255
FAT32_SECTORS = 63
# What a FAT32 volume's count of clusters may be (Microsoft's FAT specification): a file system
# with fewer is FAT16 to whoever mounts it, whatever it says of itself.
FAT32_CLUSTERS = range(65525, 0x0FFFFFF5 + 1)
# mformat's FAT32: its reserved sectors and FATs, and the FAT entries a sector holds.
FAT32_RESERVED = 32
FAT32_FATS = 2
FAT32_ENTRIES = 128

MTOOLS = ("mformat", "mcopy", "mtype", "mdir")

# What a built card's files and directories say of when they were written: 1980-01-01 00:00, the
# earliest time FAT holds, in UTC (#287). mcopy would stamp them with the host's clock, and
# mformat would draw the volume's serial number from it, so that two runs gave the firmware
# different bytes.
BUILT_AT = 315_532_800
# The volume serial number of the n-th card a slot builds: E32D0001 for the first (mdir shows
# E32D-0001), so that two cards of one test differ and two runs of it give each card the same.
SERIAL_BASE = 0xE32D0000

# A block of the card, the unit its fault rules count in.
BLOCK = 512
# The longest delay a rule may give.
MAX_DELAY = Duration(SD_DELAY_MAX)

ReadOrWrite = Literal["read", "write"]
Operation = Literal["read", "write", "erase"]
# What a rule does to the operations it meets.
Action = Literal["error", "delay", "observe"]
# What the card holds of a block it lost its power in the delayed write of, when not the new one.
Left = Literal["old", "unreadable"]
OnPowerLoss = Literal["new"] | Left


def _mtools(command: str, *args: str) -> bytes:
    try:
        result = subprocess.run(
            [command, *args],
            capture_output=True,
            check=True,
            # In UTC: FAT holds local time, which mcopy takes from the host's zone.
            env={**os.environ, "MTOOLS_SKIP_CHECK": "1", "TZ": "UTC"},
        )
    except FileNotFoundError:
        raise SourceError(f"sd_card: {command} is missing; install mtools") from None
    except subprocess.CalledProcessError as error:
        detail = error.stderr.decode("utf-8", errors="replace").strip()
        raise SourceError(f"sd_card: {command} failed: {detail}") from None
    return result.stdout


def _path(name: str) -> PurePosixPath:
    """Only relative FAT paths, without traversal, wildcards or drive syntax."""
    if not isinstance(name, str) or not name:
        raise ValueError("card file paths must be non-empty relative strings")
    parts = name.split("/")
    if any(
        part in ("", ".", "..")
        or part.endswith((".", " "))
        or any(ord(char) < 32 or char in '<>:"\\|?*[]' for char in part)
        for part in parts
    ):
        raise ValueError(f"invalid card file path: {name!r}")
    return PurePosixPath(name)


@dataclass(frozen=True)
class CardImage(os.PathLike[str]):
    """A built FAT image, valid until its board closes. Reads reopen the current image.

    The test must wait for firmware to finish/close its writes before reading.
    This object never mounts the image or caches FAT metadata between calls.
    """

    path: Path
    _check: Callable[[], None]

    def __fspath__(self) -> str:
        self._check()
        return str(self.path)

    def read_bytes(self, name: str) -> bytes:
        self._check()
        path, is_directory = self._resolve(name)
        if is_directory:
            raise IsADirectoryError(errno.EISDIR, "card path is a directory", name)
        return _mtools("mtype", "-i", str(self.path), f"::{path}")

    def read_text(self, name: str, *, encoding: str = "utf-8") -> str:
        """Decode exact file bytes, preserving CRLF and other line endings."""
        return self.read_bytes(name).decode(encoding)

    def list_files(self, directory: str = "") -> list[str]:
        """Sorted immediate filenames in a directory; excludes subdirectories."""
        self._check()
        path = PurePosixPath(".")
        if directory:
            path, is_directory = self._resolve(directory)
            if not is_directory:
                raise NotADirectoryError(errno.ENOTDIR, "card path is not a directory", directory)
        return sorted(name for name, is_directory in self._entries(path) if not is_directory)

    def blocks(self, name: str) -> tuple[range, ...]:
        """The card blocks that hold the file or directory `name` on the image as it is now: its
        clusters in the order of its chain, neighbouring ones merged into one range. `""` or `"/"`
        is the root directory: the fixed root region of FAT12 and FAT16, the root's chain on
        FAT32. An empty file holds no cluster, so it gives `()`."""
        self._check()
        with self._volume() as volume:
            if name in ("", "/"):
                return volume.root_blocks()
            parts = _path(name).parts
            directory: int | None = volume.root_cluster
            walked = PurePosixPath(".")
            for index, part in enumerate(parts):
                match = next(
                    (e for e in volume.entries(directory, str(walked)) if e.matches(part)), None
                )
                if match is None:
                    raise FileNotFoundError(errno.ENOENT, "no such file or directory on card", name)
                found = match
                walked /= found.name
                if index < len(parts) - 1 and not found.directory:
                    raise NotADirectoryError(
                        errno.ENOTDIR, "card path is not a directory", str(walked)
                    )
                directory = found.cluster
            if found.cluster == 0:
                if found.directory:
                    raise SourceError(f"sd_card: the directory {walked} on the card has no cluster")
                return ()
            return volume.runs(volume.chain(found.cluster, str(walked)))

    @property
    def layout(self) -> "CardLayout":
        """The regions of the file system on the image as it is now, in card blocks."""
        self._check()
        with self._volume() as volume:
            return volume.layout

    def _volume(self) -> "_Volume":
        try:
            return _Volume(self.path)
        except FileNotFoundError:
            raise SourceError(f"sd_card: no image at {self.path}") from None

    def _entries(self, directory: PurePosixPath) -> list[tuple[str, bool]]:
        # Read actual directory entries instead of interpreting locale-dependent tool errors.
        target = "" if directory == PurePosixPath(".") else f"{directory}/"
        entries = _mtools("mdir", "-b", "-i", str(self.path), f"::/{target}")
        return [
            (PurePosixPath(entry).name, entry.endswith("/"))
            for entry in entries.decode("utf-8").splitlines()
        ]

    def _resolve(self, name: str) -> tuple[PurePosixPath, bool]:
        parts = _path(name).parts
        parent = PurePosixPath(".")
        for index, part in enumerate(parts):
            entry = next(
                (
                    entry
                    for entry in self._entries(parent)
                    if entry[0].casefold() == part.casefold()
                ),
                None,
            )
            if entry is None:
                raise FileNotFoundError(errno.ENOENT, "no such file or directory on card", name)
            actual_name, is_directory = entry
            parent /= actual_name
            if index < len(parts) - 1 and not is_directory:
                raise NotADirectoryError(errno.ENOTDIR, "card path is not a directory", str(parent))
        return parent, is_directory


@dataclass(frozen=True)
class CardLayout:
    """The regions of a card image's FAT file system, in the card's 512-byte blocks: `fats`, one
    range per copy of the FAT, in order; `root`, the fixed root directory region of FAT12 and
    FAT16, `None` on FAT32, whose root is a cluster chain; `data`, from the first data block to
    the end of the file system; and `cluster_blocks`, the blocks of a cluster. The blocks below
    `fats[0].start` are the reserved region: the boot sector, and on FAT32 its FSInfo sector and
    the backup boot sector."""

    fats: tuple[range, ...]
    root: range | None
    data: range
    cluster_blocks: int


@dataclass(frozen=True)
class _Entry:
    """A directory entry: its long name, or its short one without a long name; its short name;
    whether it is a directory; and its first cluster, 0 for none."""

    name: str
    short: str
    directory: bool
    cluster: int

    def matches(self, part: str) -> bool:
        wanted = part.casefold()
        return wanted in (self.name.casefold(), self.short.casefold())


class _Volume:
    """The FAT file system at block 0 of an image, read from the file as it is: the image is a
    superfloppy, as the builder makes it, so that block N of the card is sector N of the image."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._file = path.open("rb")
        try:
            self._parse()
        except BaseException:
            self._file.close()
            raise

    def __enter__(self) -> "_Volume":
        return self

    def __exit__(self, *_: object) -> None:
        self._file.close()

    def _refuse(self, why: str) -> SourceError:
        return SourceError(f"sd_card: {self.path} holds no FAT file system at block 0: {why}")

    def _invalid(self, boot: bytes, why: str) -> SourceError:
        """The refusal of a boot sector whose BIOS parameter block no FAT has: a partition table
        when the MBR's table at 446 names a partition, as after ESP-IDF formats the card."""
        if any(boot[446 + 16 * n + 4] for n in range(4)):
            return self._refuse("it starts with a partition table")
        return self._refuse(why)

    def _read(self, block: int, count: int) -> bytes:
        self._file.seek(block * BLOCK)
        data = self._file.read(count * BLOCK)
        if len(data) != count * BLOCK:
            raise SourceError(
                f"sd_card: {self.path} ends before block {block + count - 1} of its file system"
            )
        return data

    def _parse(self) -> None:
        boot = self._read(0, 1)
        if boot[510:512] != b"\x55\xaa":
            raise self._refuse("its boot sector has no 55 AA signature")
        sector_bytes, per_cluster, reserved, fats, root_entries, total16 = struct.unpack_from(
            "<HBHBHH", boot, 11
        )
        (fat16_length,) = struct.unpack_from("<H", boot, 22)
        total32, fat32_length, _, _, root_cluster = struct.unpack_from("<IIHHI", boot, 32)
        if sector_bytes != BLOCK:
            raise self._invalid(boot, f"its sectors are {sector_bytes} bytes, not {BLOCK}")
        if per_cluster not in (1, 2, 4, 8, 16, 32, 64, 128) or reserved == 0 or fats == 0:
            raise self._invalid(boot, "its BIOS parameter block is not a FAT one")
        fat_length = fat16_length or fat32_length
        total = total16 or total32
        root_blocks = (root_entries * 32 + BLOCK - 1) // BLOCK
        first_data = reserved + fats * fat_length + root_blocks
        if fat_length == 0 or total <= first_data:
            raise self._invalid(boot, "its BIOS parameter block is not a FAT one")
        self.clusters = (total - first_data) // per_cluster
        # The FAT type is the count of clusters' (Microsoft's FAT specification).
        if self.clusters < 4085:
            self.bits = 12
        elif self.clusters < 65525:
            self.bits = 16
        else:
            self.bits = 32
        if (self.bits == 32) != (root_entries == 0):
            raise self._refuse(f"{self.clusters} clusters with a fixed root of {root_entries}")
        start = reserved + fats * fat_length
        self.layout = CardLayout(
            fats=tuple(
                range(reserved + n * fat_length, reserved + (n + 1) * fat_length)
                for n in range(fats)
            ),
            root=None if self.bits == 32 else range(start, first_data),
            data=range(first_data, total),
            cluster_blocks=per_cluster,
        )
        self.root_cluster = root_cluster if self.bits == 32 else None
        self._fat = reserved

    def _next(self, cluster: int) -> int:
        """The FAT's entry for `cluster`, in the first FAT: FAT32's active copy flag (`ext_flags`)
        is not read, since mformat and FatFs keep the copies mirrored."""
        offset = cluster + cluster // 2 if self.bits == 12 else cluster * self.bits // 8
        self._file.seek(self._fat * BLOCK + offset)
        raw = self._file.read(4 if self.bits == 32 else 2)
        value = int.from_bytes(raw, "little")
        if self.bits == 12:
            return value >> 4 if cluster & 1 else value & 0xFFF
        return value & 0x0FFFFFFF if self.bits == 32 else value

    def chain(self, cluster: int, name: str) -> list[int]:
        """The clusters of the chain that starts at `cluster`, in order."""
        end = {12: 0xFF8, 16: 0xFFF8, 32: 0x0FFFFFF8}[self.bits]
        chain: list[int] = []
        while True:
            if not 2 <= cluster < self.clusters + 2 or len(chain) == self.clusters:
                raise SourceError(f"sd_card: the cluster chain of {name} on the card is broken")
            chain.append(cluster)
            cluster = self._next(cluster)
            if cluster >= end:
                return chain

    def runs(self, chain: list[int]) -> tuple[range, ...]:
        """The blocks of `chain`, neighbouring clusters merged into one range."""
        size = self.layout.cluster_blocks
        runs: list[range] = []
        for cluster in chain:
            start = self.layout.data.start + (cluster - 2) * size
            if runs and runs[-1].stop == start:
                runs[-1] = range(runs[-1].start, start + size)
            else:
                runs.append(range(start, start + size))
        return tuple(runs)

    def root_blocks(self) -> tuple[range, ...]:
        if self.layout.root is not None:
            return (self.layout.root,)
        assert self.root_cluster is not None
        return self.runs(self.chain(self.root_cluster, "/"))

    def entries(self, cluster: int | None, name: str) -> Iterator[_Entry]:
        """The entries of the directory whose chain starts at `cluster`; `None` is the root."""
        if cluster is None:
            regions = self.root_blocks()
        elif cluster == 0:
            raise SourceError(f"sd_card: the directory {name} on the card has no cluster")
        else:
            regions = self.runs(self.chain(cluster, name))
        pieces: dict[int, bytes] = {}
        for region in regions:
            data = self._read(region.start, len(region))
            for offset in range(0, len(data), 32):
                record = data[offset : offset + 32]
                first, attributes = record[0], record[11]
                if first == 0:
                    return
                if first == 0xE5:
                    pieces = {}
                    continue
                if attributes & 0x3F == 0x0F:
                    if first & 0x40:
                        pieces = {}
                    pieces[first & 0x1F] = record
                    continue
                long_name = _long_name(pieces, record[:11])
                pieces = {}
                if attributes & 0x08 or record[:2] in (b".\x20", b".."):
                    continue
                short = _short_name(record)
                high = struct.unpack_from("<H", record, 20)[0] if self.bits == 32 else 0
                yield _Entry(
                    long_name or short,
                    short,
                    bool(attributes & 0x10),
                    high << 16 | struct.unpack_from("<H", record, 26)[0],
                )


def _short_name(record: bytes) -> str:
    """An entry's 8.3 name, lowercased as its case bits say, in code page 437 as FatFs's is."""
    base = (b"\xe5" + record[1:8] if record[0] == 0x05 else record[:8]).rstrip(b" ")
    extension = record[8:11].rstrip(b" ")
    name, ext = base.decode("cp437"), extension.decode("cp437")
    if record[12] & 0x08:
        name = name.lower()
    if record[12] & 0x10:
        ext = ext.lower()
    return f"{name}.{ext}" if ext else name


def _long_name(pieces: dict[int, bytes], short: bytes) -> str | None:
    """The long name its pieces spell, or `None` when they are not whole or are another
    entry's."""
    if not pieces or sorted(pieces) != list(range(1, len(pieces) + 1)):
        return None
    checksum = 0
    for byte in short:
        checksum = (((checksum & 1) << 7) + (checksum >> 1) + byte) & 0xFF
    if any(piece[13] != checksum for piece in pieces.values()):
        return None
    raw = b"".join(pieces[n][1:11] + pieces[n][14:26] + pieces[n][28:32] for n in sorted(pieces))
    units = [raw[n : n + 2] for n in range(0, len(raw), 2)]
    if b"\x00\x00" in units:
        units = units[: units.index(b"\x00\x00")]
    return b"".join(units).decode("utf-16-le", errors="replace")


def fat32_clusters(size_mb: int, cluster_kb: int) -> int:
    """The clusters of a FAT32 file system on a whole card, with FATs just long enough for them,
    as mformat makes them (tests/test_card_image.py)."""
    sectors = (size_mb << 11) - FAT32_RESERVED
    per_cluster = cluster_kb * 2
    per_fat_sector = FAT32_ENTRIES * per_cluster + FAT32_FATS
    fat = (sectors + 2 * per_cluster + per_fat_sector - 1) // per_fat_sector
    return (sectors - FAT32_FATS * fat) // per_cluster


class CardImageBuilder:
    """Declare initial files; build creates a fresh image without inserting it. `cluster_kb` is
    the size of its clusters; `None` leaves them to mformat."""

    def __init__(self, slot: "SdCard", size_mb: int, cluster_kb: int | None = None) -> None:
        if type(size_mb) is not int or not 1 <= size_mb <= BUILD_MAX_MB:
            raise ValueError(f"size_mb must be a whole number from 1 to {BUILD_MAX_MB} (MiB)")
        if cluster_kb is not None:
            if type(cluster_kb) is not int or cluster_kb not in CLUSTER_KB:
                choices = ", ".join(str(kb) for kb in CLUSTER_KB)
                raise ValueError(f"cluster_kb must be one of {choices} (KiB)")
            if size_mb >= FAT32_FROM_MB:
                clusters = fat32_clusters(size_mb, cluster_kb)
                if clusters not in FAT32_CLUSTERS:
                    raise ValueError(
                        f"a FAT32 card of {size_mb} MiB with {cluster_kb} KiB clusters has"
                        f" {clusters} clusters; FAT32 takes {FAT32_CLUSTERS[0]} to"
                        f" {FAT32_CLUSTERS[-1]}: choose another size_mb or cluster_kb"
                    )
        self._slot = slot
        self._size_mb = size_mb
        self._cluster_kb = cluster_kb
        self._files: dict[PurePosixPath, bytes] = {}

    def with_text(self, name: str, contents: str, *, encoding: str = "utf-8") -> "CardImageBuilder":
        return self.with_bytes(name, contents.encode(encoding))

    def with_bytes(self, name: str, contents: bytes) -> "CardImageBuilder":
        path = _path(name)
        if not isinstance(contents, bytes):
            raise TypeError("with_bytes contents must be bytes")
        key = str(path).casefold()
        for existing in self._files:
            other = str(existing).casefold()
            if key == other or key.startswith(other + "/") or other.startswith(key + "/"):
                raise ValueError(f"card file path conflicts with {str(existing)!r}: {name!r}")
        self._files[path] = contents
        return self

    def build(self) -> CardImage:
        self._slot._can_build()
        missing = [command for command in MTOOLS if shutil.which(command) is None]
        if missing:
            raise SourceError(f"sd_card: missing {', '.join(missing)}; install mtools")
        directory = self._slot._image_directory()
        path = directory / "card.img"
        serial = self._slot._next_serial()
        try:
            with path.open("wb") as image:
                image.truncate(self._size_mb << 20)
            fat32 = self._size_mb >= FAT32_FROM_MB
            cluster = () if self._cluster_kb is None else ("-c", str(self._cluster_kb * 2))
            _mtools(
                "mformat",
                "-i",
                str(path),
                "-N",
                f"{serial:08x}",
                *(("-F",) if fat32 else ()),
                "-T",
                str(self._size_mb << 11),
                "-h",
                str(FAT32_HEADS if fat32 else 64),
                "-s",
                str(FAT32_SECTORS if fat32 else 32),
                *cluster,
                "::",
            )
            directories: set[str] = set()
            with TemporaryDirectory(dir=directory) as staging:
                # An empty directory, copied with its time for each one the card holds: mmd
                # would stamp it, and its `.` and `..`, with the host's clock.
                empty = Path(staging, "empty")
                empty.mkdir()
                os.utime(empty, (BUILT_AT, BUILT_AT))
                for name, contents in self._files.items():
                    for parent in reversed(name.parents):
                        if parent == PurePosixPath(".") or str(parent).casefold() in directories:
                            continue
                        _mtools("mcopy", "-s", "-m", "-i", str(path), str(empty), f"::{parent}")
                        directories.add(str(parent).casefold())
                    source = Path(staging, "file")
                    source.write_bytes(contents)
                    os.utime(source, (BUILT_AT, BUILT_AT))
                    _mtools("mcopy", "-m", "-i", str(path), str(source), f"::{name}")
                    source.unlink()
        except BaseException:
            shutil.rmtree(directory)
            raise
        return CardImage(path, self._slot._check_open)


@dataclass(frozen=True)
class CardChange:
    """What the slot held from `t`, once the board was on: the card with the image `image`, or
    no card (`None`), as the runner acknowledged it."""

    t: int
    image: Path | None


@dataclass(frozen=True)
class FaultedOperation:
    """A block operation of the card that one of the test's rules met: `fault`, at `at` on the
    board's clock, the `op` on `blocks` (one block for a read or a write), and what the rule did,
    `action` "error", "delay" with its `delay`, or "observe", nothing. `written` says whether the
    card wrote the image: never for a read or a failed write, always for a write or erase it
    carried out. `power_loss` is set when the card lost its power before the delay of a write was
    over, and the delaying rule's `on_power_loss` left something else than the new block: "old",
    the block is as before the write, or "unreadable", it cannot be read; `written` stays true. A
    rule that observes the same write has it on its own operation too."""

    at: Duration
    fault: "CardFault"
    op: Operation
    blocks: range
    action: Action
    delay: Duration | None
    written: bool
    # Set on the hit the test may hold already, when the runner says so: not in the hash, which
    # stays what it was.
    power_loss: Left | None = field(default=None, hash=False)

    def __str__(self) -> str:
        blocks = (
            f"block {self.blocks.start}"
            if len(self.blocks) == 1
            else f"blocks {self.blocks.start} to {self.blocks[-1]}"
        )
        if self.action == "delay":
            what = f"delayed {self.delay}"
        else:
            what = "failed" if self.action == "error" else "observed"
        done = "written" if self.written else "not written"
        if self.power_loss == "old":
            done += ", lost with the power: the old block stays"
        elif self.power_loss == "unreadable":
            done += ", lost with the power, cannot be read"
        return f"{self.op} of {blocks} {what}, {done}"


class CardFault:
    """A rule the test gave the card, from `at` on the board's clock: what `op`s it applies to,
    on which `blocks` (`None`: any), what it does (`action` "error", "delay" by `delay`, or
    "observe", nothing), and to how many (`count`; `None`: every one until cleared).
    `on_power_loss` is what the card holds of a block whose delayed write it lost its power in.
    `hits` are the operations it met so far, as the link has brought them."""

    def __init__(
        self,
        slot: "SdCard",
        id: int,
        at: Duration,
        op: Operation,
        action: Action,
        delay: Duration | None,
        count: int | None,
        blocks: range | None,
        on_power_loss: OnPowerLoss,
        call: str,
    ) -> None:
        self._slot = slot
        self.id = id
        self.at = at
        self.op = op
        self.action = action
        self.delay = delay
        self.count = count
        self.blocks = blocks
        self.on_power_loss = on_power_loss
        self.call = call
        self.cleared_at: Duration | None = None
        self._hits: list[FaultedOperation] = []

    @property
    def hits(self) -> Sequence[FaultedOperation]:
        return History(self._hits, lock=self._slot._lock)

    @property
    def active(self) -> bool:
        """Whether the rule still applies: not cleared, and with operations left."""
        with self._slot._lock:
            return self._active()

    def _active(self) -> bool:
        spent = self.count is not None and len(self._hits) >= self.count
        return self.cleared_at is None and not spent

    def clear(self) -> None:
        """Removes the rule from the board's current instant on. An operation it applied to that
        is still under way, a delayed read or a busy write, keeps its delay, and a write what a
        loss of power leaves of its block."""
        self._slot._clear([self], f"{self.call}.clear()")

    def __repr__(self) -> str:
        return f"<CardFault {self.id}: {self.call}>"


class SdCard(Interface):
    """The slot on `route`, empty until the test inserts a card.

    Before the first `board.power_on()`, `insert` puts a card in the slot from power-on and
    `remove` takes it out again. After it, both act at the board's current instant (`now`): the link
    sends them in its next turn (`sd_card`), the runner applies them at the first slice boundary
    at or after that instant, between two of the chip's SPI transactions, and says what the slot
    holds then (`sd_card_ack`), which `changes` keeps. `started` says whether the run has started:
    with the board's supply off after that, the card still goes through the link.

    `asked` is called with the `Request` of a `model` source before a card goes in or comes out,
    and refuses it by raising: the backend's checks, that a backend gives that source. A relative
    image path is taken from `directory`, the test file's. `log`, when given, gets the test's
    `insert` and `remove` as steps. `files` holds the files the run reads and writes, shared with
    the routes, so that no tap writes over the card's image and the card writes over no
    recording. `now`
    is the board's clock, which stamps the changes and the fault rules, and `ended` says whether
    the run is over, when no rule reaches the card any more.

    On the link the slot is the card's fault rules too: it sends the rules the test gave in the next
    turn, and takes what the runner reports of them.
    """

    name = "sd_card"

    def __init__(
        self,
        route: SdCardRoute,
        *,
        directory: Path,
        asked: Callable[[Request], None] = lambda request: None,
        log: RunLog | None = None,
        files: dict[Path, tuple[str, str]] | None = None,
        now: Callable[[], int] = lambda: 0,
        ended: Callable[[], bool] = lambda: False,
        started: Callable[[], bool] = lambda: False,
    ) -> None:
        super().__init__(self.name, None)
        self.route = route
        self.directory = directory
        self.asked = asked
        self.log = log
        self.files = {} if files is None else files
        self._now = now
        self._started = started
        # The image of the card in the slot, absolute, as the test last put it; None while the
        # slot is empty.
        self.image_path: Path | None = None
        self._temporary: TemporaryDirectory[str] | None = None
        self._closed = False
        self._now = now
        self._ended = ended
        self._started = started
        self._lock = threading.Lock()
        # The changes the test made with the board on, and the rules and clears it gave, in order:
        # not sent yet; then the changes not acknowledged yet.
        self._pending: list[SdCardChange | SdFault | SdClear] = []
        self._sent: deque[SdCardChange] = deque()
        self._changes: list[CardChange] = []
        self._refused: list[CardChange] = []
        # The image of the card in the slot at power-on, kept by the first change made with the
        # board on; empty until then.
        self._at_power_on: list[Path | None] = []
        # The card's size in blocks, once it is in.
        self._blocks = 0
        self._faults: dict[int, CardFault] = {}
        self._faulted: list[FaultedOperation] = []
        # The cards the builder has made for this slot, which numbers their serials.
        self._built = 0

    @property
    def card_slot(self) -> bool:
        return True

    def image(self, *, size_mb: int = 32, cluster_kb: int | None = None) -> CardImageBuilder:
        """Start a FAT image builder. Building and insertion are separate operations."""
        self._can_build()
        return CardImageBuilder(self, size_mb, cluster_kb)

    def owned_image(self) -> CardImage:
        """A path for an image the slot owns, with nothing at it yet: gone when the board closes,
        as a built image is. Asks no backend: the card goes in, or skips, at `insert`."""
        self._check_open()
        return CardImage(self._image_directory() / "card.img", self._check_open)

    def _check_open(self) -> None:
        if self._closed:
            raise SourceError("sd_card: the board is closed")

    def _can_build(self) -> None:
        self._check_open()
        self.asked(Request(self.name, source="model"))

    def _next_serial(self) -> int:
        """The volume serial number of the next card built for this slot."""
        with self._lock:
            self._built += 1
            return SERIAL_BASE + self._built

    def _image_directory(self) -> Path:
        if self._temporary is None:
            self._temporary = TemporaryDirectory(prefix="esp32tl-sd-")
        return Path(mkdtemp(dir=self._temporary.name)).resolve()

    def close(self) -> None:
        """Remove only builder-owned images, after the backend has stopped accessing them."""
        self._closed = True
        if self._temporary is not None:
            self._temporary.cleanup()

    def insert(self, image: str | os.PathLike[str]) -> Path:
        """Puts a card holding the image file `image` in the empty slot: from power-on before
        `board.power_on()`, from the board's current instant after it. The firmware's writes go
        into the file, which must be readable and writable. The image is a whole number of 512
        KiB units, from one to 2 TiB; its contents are the test's, a FAT file system or anything
        else. Returns the image's absolute path."""
        self._check_open()
        if self.image_path is not None:
            raise SourceError(f"{self.name} has a card already: remove it first")
        self.asked(Request(self.name, source="model"))
        path = (self.directory / image).resolve()
        try:
            size = path.stat().st_size
        except OSError as error:
            raise SourceError(f"{self.name}: no image at {path}: {error.strerror}") from None
        if not path.is_file():
            raise SourceError(f"{self.name}: {path} is not a file")
        if size == 0 or size % UNIT:
            raise SourceError(
                f"{self.name}: {path} has {size} bytes; an SD card image is a whole number of"
                " 512 KiB units"
            )
        if size > MAX_SIZE:
            raise SourceError(
                f"{self.name}: {path} has {size} bytes; an SD card image is at most 2 TiB"
            )
        # The card writes into it, and the runner opens it for writing when it goes in.
        if not os.access(path, os.R_OK | os.W_OK):
            raise SourceError(
                f"{self.name}: {path} cannot be read and written: the card writes into it"
            )
        for claimed, (kind, interface) in self.files.items():
            if same_file(path, claimed):
                raise SourceError(
                    f"{self.name}: cannot hold {path}: it is the {kind} of {interface}"
                )
        self.files[path] = ("card", self.name)
        t = self._change(None, str(path))
        self.image_path = path
        self._blocks = size // BLOCK
        if self.log is not None:
            self.log.test(t, f"{self.name}.insert({os.fspath(image)!r})")
        return path

    def remove(self) -> Path:
        """Takes the card out of the slot: before `board.power_on()`, so that the slot is empty
        at power-on; after it, from the board's current instant. The firmware sees no answer
        from the slot from then on. What the card had written stays in its image, but for a block
        still under a delay whose rule says otherwise (`delay`'s `on_power_loss`); what it had
        not received whole, it never writes. Returns the image's absolute path."""
        self._check_open()
        # Asked first: on a backend that has no card model the call skips, whatever is in the slot.
        self.asked(Request(self.name, source="model"))
        path = self.image_path
        if path is None:
            raise SourceError(f"{self.name} is empty: there is no card to remove")
        self.files.pop(path, None)
        t = self._change(path, None)
        self.image_path = None
        if self.log is not None:
            self.log.test(t, f"{self.name}.remove()")
        return path

    def _change(self, before: Path | None, image: str | None) -> int:
        """Queues the change from `before` to `image` for the link once the run has started; its
        instant, 0 before."""
        if not self._started():
            return 0
        t = self._now()
        with self._lock:
            if not self._at_power_on:
                self._at_power_on.append(before)
            self._pending.append(SdCardChange(t, image))
        return t

    @property
    def held(self) -> Path | None:
        """The image of the card in the slot as the run has it: after the last change the runner
        acknowledged, else from power-on. A change the run has not reached does not count."""
        with self._lock:
            if self._changes:
                return self._changes[-1].image
            if self._at_power_on:
                return self._at_power_on[0]
        return self.image_path

    @property
    def not_reached(self) -> list[CardChange]:
        """The changes the test made with the board on that the runner has not acknowledged, in
        order, at the instants the test made them: those the run ended before, once it has."""
        with self._lock:
            pending = [m for m in self._pending if isinstance(m, SdCardChange)]
            unacknowledged = [*self._sent, *pending]
        return [_card_change(change.t, change.image) for change in unacknowledged]

    @property
    def refused(self) -> Sequence[CardChange]:
        """The changes the runner refused, at the instants it did, each with the image the test
        asked for: a refusal fails the link, so there is one at most."""
        return History(self._refused, lock=self._lock)

    @property
    def changes(self) -> Sequence[CardChange]:
        """What the slot held after each change the test made with the board on, as the runner
        acknowledged it, in order: a change the run has not reached yet is not there."""
        return History(self._changes, lock=self._lock)

    # Fault rules: the test's side.

    def fail(
        self,
        op: ReadOrWrite,
        *,
        count: int | None = None,
        blocks: int | range | None = None,
    ) -> CardFault:
        """Makes the card fail reads or writes from the board's current instant on: a read
        answers the data error token "card ECC failed", a write the data response "write
        error", and the block on the image stays as it was. `count` operations, or every one
        until the rule is cleared; on `blocks`, a block number or a range of them, or any. A
        block of a multiple block read or write is one operation, and a read the firmware ends
        with its stop command does not reach the block after its last."""
        if op not in ("read", "write"):
            raise ValueError(f"sd_card.fail: op {op!r} is not 'read' or 'write'")
        return self._give("sd_card.fail", repr(op), op, "error", None, count, blocks)

    def delay(
        self,
        op: Operation,
        by: Duration,
        *,
        count: int | None = None,
        blocks: int | range | None = None,
        on_power_loss: OnPowerLoss = "new",
    ) -> CardFault:
        """Makes the card take `by` longer, on the board's clock, from its current instant on: a
        read holds its data block back, a write keeps the card busy after its data response, an
        erase after its R1, `by` from the operation's start; firmware that times out first sees
        its timeout. At most 10 s. `count` and `blocks` as for `fail`; an erase meets a rule
        whose blocks overlap its range.

        `on_power_loss`, for a write only, says what the card holds of the block when it loses its
        power before the delay is over, at `board.power_off()` or taken out of the slot: the "new"
        block; the "old" one, as it was before the write; or an "unreadable" one, each read of
        which fails as `fail("read")` has it, until the firmware writes or erases the block."""
        if op not in ("read", "write", "erase"):
            raise ValueError(f"sd_card.delay: op {op!r} is not 'read', 'write' or 'erase'")
        if not isinstance(by, Duration):
            raise TypeError(f"sd_card.delay: by is {by!r}, not a Duration")
        if not Duration(1) <= by <= MAX_DELAY:
            raise ValueError(f"sd_card.delay: a delay of {by}; one is 1 ns to {MAX_DELAY}")
        if on_power_loss not in ("new", "old", "unreadable"):
            raise ValueError(
                f"sd_card.delay: on_power_loss {on_power_loss!r} is not 'new', 'old' or"
                " 'unreadable'"
            )
        if on_power_loss != "new" and op != "write":
            raise ValueError(
                f"sd_card.delay: on_power_loss {on_power_loss!r} is for a write, not {op!r}"
            )
        return self._give(
            "sd_card.delay", f"{op!r}, {by!r}", op, "delay", by, count, blocks, on_power_loss
        )

    def observe(
        self,
        op: Operation,
        *,
        count: int | None = None,
        blocks: int | range | None = None,
    ) -> CardFault:
        """Watches the card's reads, writes or erases from the board's current instant on,
        changing nothing: the firmware sees the card, its answers and their timing as without the
        rule, and the rule's `hits` list the operations, with whether the card wrote the image.
        A rule that fails or delays the same operation does so as without this one, which records
        it too. `count` and `blocks` as for `delay`."""
        if op not in ("read", "write", "erase"):
            raise ValueError(f"sd_card.observe: op {op!r} is not 'read', 'write' or 'erase'")
        return self._give("sd_card.observe", repr(op), op, "observe", None, count, blocks)

    def clear_faults(self) -> None:
        """Removes every rule from the board's current instant on."""
        self._clear(self.faults, "sd_card.clear_faults()", every=True)

    @property
    def faults(self) -> tuple[CardFault, ...]:
        """Every rule the test gave, in order, cleared ones too."""
        with self._lock:
            return tuple(self._faults.values())

    @property
    def faulted(self) -> Sequence[FaultedOperation]:
        """The operations the rules met, in the order of the board's time: one per rule an
        operation met, in the order the test gave them."""
        return History(self._faulted, lock=self._lock)

    def _give(
        self,
        what: str,
        arguments: str,
        op: Operation,
        action: Action,
        delay: Duration | None,
        count: int | None,
        blocks: int | range | None,
        on_power_loss: OnPowerLoss = "new",
    ) -> CardFault:
        self._check_open()
        if self.image_path is None:
            raise SourceError(f"{what}: the slot is empty: insert a card first")
        if self._ended():
            raise RunEnded(f"{what}: the run has ended: no rule reaches the card any more")
        if count is not None and (isinstance(count, bool) or not isinstance(count, int)):
            raise TypeError(f"{what}: count is {count!r}, not a whole number")
        if count is not None and not 1 <= count <= SD_COUNT_MAX:
            raise ValueError(f"{what}: a count of {count}; it is 1 to 2**63 - 1, or None")
        span = self._span(blocks, what)
        if count is not None:
            arguments += f", count={count}"
        if blocks is not None:
            arguments += f", blocks={blocks!r}"
        if on_power_loss != "new":
            arguments += f", on_power_loss={on_power_loss!r}"
        call = f"{what}({arguments})"
        now = self._now()
        with self._lock:
            fault = CardFault(
                self,
                len(self._faults) + 1,
                Duration(now),
                op,
                action,
                delay,
                count,
                span,
                on_power_loss,
                call,
            )
            self._faults[fault.id] = fault
            self._pending.append(
                SdFault(
                    now,
                    fault.id,
                    op,
                    action,
                    None if delay is None else delay.ns,
                    count,
                    None if span is None else (span.start, span[-1]),
                    None if on_power_loss == "new" else on_power_loss,
                )
            )
        if self.log is not None:
            self.log.test(now, call)
        return fault

    def _span(self, blocks: int | range | None, what: str) -> range | None:
        if blocks is None:
            return None
        if isinstance(blocks, int) and not isinstance(blocks, bool):
            blocks = range(blocks, blocks + 1)
        if not isinstance(blocks, range):
            raise TypeError(f"{what}: blocks is {blocks!r}, not a block number or a range")
        if blocks.step != 1 or not blocks:
            raise ValueError(f"{what}: blocks {blocks!r} is not a non-empty range of step 1")
        if blocks.start < 0 or blocks.stop > self._blocks:
            raise ValueError(
                f"{what}: blocks {blocks!r}, and the card has blocks 0 to {self._blocks - 1}"
            )
        return blocks

    def _clear(self, faults: Iterable[CardFault], call: str, every: bool = False) -> None:
        self._check_open()
        now = self._now()
        with self._lock:
            ids = []
            for fault in faults:
                # A spent rule stays as it ended. One that looks active may be spent by the time
                # this comes due, which the runner takes as no error.
                if fault._active():
                    fault.cleared_at = Duration(now)
                    ids.append(fault.id)
            if ids:
                self._pending.append(SdClear(now, None if every else tuple(ids)))
        if self.log is not None:
            self.log.test(now, call)

    # The link's side.

    def inputs(self, now: int) -> Iterable[Input]:
        with self._lock:
            pending, self._pending = self._pending, []
            # Given before power-on, or while the link was between turns: at the turn's instant.
            sent = [replace(message, t=max(message.t, now)) for message in pending]
            self._sent.extend(m for m in sent if isinstance(m, SdCardChange))
        return sent

    def card_changed(self, t: int, image: str | None, error: str | None) -> None:
        with self._lock:
            change = self._sent.popleft() if self._sent else None
        if change is None:
            raise LinkError(f"{self.name}: the runner acknowledged a change nobody asked for")
        if error is not None:
            with self._lock:
                self._refused.append(_card_change(t, change.image))
            raise LinkError(f"{self.name}: the runner refused the card at {t} ns: {error}")
        # What the runner says the slot holds, also when it is not what the test asked for.
        with self._lock:
            self._changes.append(_card_change(t, image))
        if image != change.image:
            wanted = "no card" if change.image is None else change.image
            raise LinkError(
                f"{self.name}: the runner says the slot holds {image or 'no card'} at {t} ns,"
                f" where the test asked for {wanted}"
            )

    def sd_op(self, message: SdOp) -> None:
        with self._lock:
            fault = self._faults.get(message.fault)
            what = f"the runner says rule {message.fault} met a {message.op} as {message.action}"
            if fault is None:
                raise LinkError(f"{self.name}: {what}; the test gave no rule {message.fault}")
            # The report and the hits say what the test's rule does, so the runner must agree.
            delay = None if fault.delay is None else fault.delay.ns
            if (message.op, message.action, message.delay) != (fault.op, fault.action, delay):
                raise LinkError(f"{self.name}: {what}; the test gave it as {fault.call}")
            first, last = message.blocks
            done = FaultedOperation(
                Duration(message.t),
                fault,
                fault.op,
                range(first, last + 1),
                fault.action,
                fault.delay,
                message.written,
            )
            fault._hits.append(done)
            self._faulted.append(done)

    def sd_lost(self, message: SdLost) -> None:
        with self._lock:
            fault = self._faults.get(message.fault)
            what = (
                f"the runner says block {message.block}, whose write rule {message.fault} delayed,"
                f" is {message.left} after a loss of power"
            )
            if fault is None:
                raise LinkError(f"{self.name}: {what}; the test gave no rule {message.fault}")
            if message.left != fault.on_power_loss:
                raise LinkError(f"{self.name}: {what}; the test gave it as {fault.call}")
            # A card busy with a write hears nothing: it is the last one the rule met.
            hit = fault._hits[-1] if fault._hits else None
            if hit is None or hit.blocks.start != message.block or not hit.written:
                raise LinkError(f"{self.name}: {what}; that is not the last write the rule met")
            # The rules that observe the write have operations of their own for it.
            for done in self._faulted:
                if (done.op, done.at, done.blocks) == (hit.op, hit.at, hit.blocks):
                    object.__setattr__(done, "power_loss", message.left)

    def report(self) -> list[str]:
        """The rules the test gave and what each did, for the run's report."""
        lines = []
        for fault in self.faults:
            cleared = "" if fault.cleared_at is None else f", cleared at {fault.cleared_at}"
            hits = fault.hits
            lines.append(
                f"  fault {fault.id}: {fault.call} at {fault.at}{cleared};"
                f" {counted(len(hits), 'operation')}"
            )
            lines += [f"    {hit.at}  {hit}" for hit in hits]
        return lines

    def properties(self) -> list[dict[str, object]]:
        """The same as data, for the report's `user_properties`."""
        return [
            {
                "id": fault.id,
                "call": fault.call,
                "t_ns": fault.at.ns,
                "cleared_t_ns": None if fault.cleared_at is None else fault.cleared_at.ns,
                "operations": [
                    {
                        "t_ns": hit.at.ns,
                        "op": hit.op,
                        "blocks": [hit.blocks.start, hit.blocks[-1]],
                        "action": hit.action,
                        "delay_ns": None if hit.delay is None else hit.delay.ns,
                        "written": hit.written,
                        "power_loss": hit.power_loss,
                    }
                    for hit in fault.hits
                ],
            }
            for fault in self.faults
        ]


def _card_change(t: int, image: str | None) -> CardChange:
    return CardChange(t, None if image is None else Path(image))
