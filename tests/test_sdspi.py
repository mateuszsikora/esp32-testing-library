"""ESP-IDF's storage/sd_card/sdspi example, unmodified, with the runner's SD card model in the
board profile's slot (plan M7): the test prepares a FAT image with mtools, the example mounts it
over SPI, writes, renames and reads its files, and the test reads them back from the image with
mtools. The same on the ESP32-S3, the ESP32-C3 and the ESP32-C6, whose SD SPI driver reads through
GP-SPI RX DMA, with a fault rule of each kind on the card there too, and with the `sd_card_stall`
marker (invariant 351). Also what the card's fault
rules do to the example on the classic ESP32, and what a test that uses the `sd_card` fixture out
of order sees. Needs `make firmware` (sdspi, and its builds for the three chips) and mtools.
"""

import itertools
import json
import os
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path
from xml.etree import ElementTree

import pytest

from esp32tl.backends.esp32sim import Esp32Sim
from esp32tl.interfaces import RunEnded, SourceError
from esp32tl.interfaces.console import Console
from esp32tl.interfaces.gnss import Gnss
from esp32tl.interfaces.modem import Modem
from esp32tl.interfaces.sd_card import FaultedOperation, SdCard
from esp32tl.interfaces.uart import Uart
from esp32tl.units import ms, seconds

ROOT = Path(__file__).resolve().parent.parent
SDSPI = ROOT / "firmware" / "sdspi"

pytestmark = [pytest.mark.app_path("../firmware/sdspi"), pytest.mark.requires_mtools]

# The example is done in about 0.1 s of the board's time.
TIMEOUT = 5


def mtools(*args: str) -> str:
    """An mtools command on an image file. MTOOLS_SKIP_CHECK: mtools compares a file system's
    geometry with the drive's, and an image file is no drive."""
    env = {**os.environ, "MTOOLS_SKIP_CHECK": "1"}
    return subprocess.run(args, check=True, capture_output=True, text=True, env=env).stdout


def fat_image(path: Path, files: dict[str, bytes] | None = None) -> Path:
    """A 32 MiB FAT image at `path`, without a partition table, holding `files`."""
    path.write_bytes(b"")
    os.truncate(path, 32 << 20)
    mtools("mformat", "-i", str(path), "-T", str(32 << 11), "-h", "64", "-s", "32", "::")
    for name, data in (files or {}).items():
        source = path.with_name(name)
        source.write_bytes(data)
        mtools("mcopy", "-i", str(path), str(source), f"::{name}")
    return path


def read(image: Path, name: str) -> bytes:
    return subprocess.run(
        ["mtype", "-i", str(image), f"::{name}"],
        check=True,
        capture_output=True,
        env={**os.environ, "MTOOLS_SKIP_CHECK": "1"},
    ).stdout


def changed_blocks(before: bytes, after: bytes) -> set[int]:
    """The 512-byte blocks of an image that differ."""
    return {
        n
        for n in range(len(before) // 512)
        if before[n * 512 : (n + 1) * 512] != after[n * 512 : (n + 1) * 512]
    }


def names(image: Path) -> list[str]:
    """The root directory's file names, as `mdir -b` lists them: `::/FOO.TXT`."""
    return sorted(mtools("mdir", "-b", "-i", str(image), "::").split())


def test_the_example_writes_its_files_into_the_image(
    tmp_path: Path, board: Esp32Sim, sd_card: SdCard, console: Console
) -> None:
    # foo.txt is there before: the example deletes it before its rename
    image = fat_image(tmp_path / "card.img", {"foo.txt": b"from the test\n"})
    assert sd_card.insert(image) == image
    board.power_on()
    console.expect_exact("example: Filesystem mounted", timeout=TIMEOUT)
    # the card's registers, as the driver read them: CID, CSD, SSR
    for line in ("Name: SIMSD", "Type: SDHC/SDXC", "Size: 32MB", "SSR: bus_width=1"):
        console.expect_exact(line, timeout=TIMEOUT)
    console.expect_exact("example: Read from file: 'Hello SIMSD!'", timeout=TIMEOUT)
    console.expect_exact("example: Read from file: 'Nihao SIMSD!'", timeout=TIMEOUT)
    console.expect_exact("example: Card unmounted", timeout=TIMEOUT)
    assert names(image) == ["::/FOO.TXT", "::/NIHAO.TXT"]
    assert read(image, "foo.txt") == b"Hello SIMSD!\n"
    assert read(image, "nihao.txt") == b"Nihao SIMSD!\n"
    # the run's report names the card and the test's step
    report = board.report(run=True)
    assert f"sd_card: a card holding {image}" in report
    assert f"sd_card.insert({str(image)!r})" in report
    assert board.properties()["sd_card"] == {
        "image": str(image),
        "changes": [],
        "refused": [],
        "not_reached": [],
        "faults": [],
    }


def test_the_example_mounts_a_32_gib_card_with_32_kib_clusters(
    board: Esp32Sim, sd_card: SdCard, console: Console
) -> None:
    card = sd_card.image(size_mb=32768, cluster_kb=32).build()
    sd_card.insert(card)
    board.power_on()
    console.expect_exact("example: Filesystem mounted", timeout=TIMEOUT)
    for line in ("Type: SDHC/SDXC", "Size: 32768MB"):
        console.expect_exact(line, timeout=TIMEOUT)
    console.expect_exact("example: Card unmounted", timeout=TIMEOUT)
    assert card.read_text("nihao.txt") == "Nihao SIMSD!\n"


@pytest.mark.board_profile("lilygo-t-a7670g-r2")
def test_the_lilygo_slot_writes_an_image_alongside_both_uart_models(
    tmp_path: Path,
    board: Esp32Sim,
    sd_card: SdCard,
    console: Console,
    gnss: Gnss,
    modem: Modem,
) -> None:
    gnss.lose_fix()
    modem.register()
    image = fat_image(tmp_path / "lilygo.img")
    sd_card.insert(image)
    board.power_on()
    console.expect_exact("example: Card unmounted", timeout=TIMEOUT)
    assert read(image, "foo.txt") == b"Hello SIMSD!\n"
    assert read(image, "nihao.txt") == b"Nihao SIMSD!\n"


def test_no_tap_writes_over_the_card_s_image(
    tmp_path: Path, board: Esp32Sim, sd_card: SdCard, gnss: Uart
) -> None:
    image = tmp_path / "card.img"
    image.write_bytes(bytes(1 << 20))
    sd_card.insert(image)
    with pytest.raises(SourceError, match="it is the card of sd_card"):
        gnss.tap(image)
    # nor does a replay read what the card writes
    with pytest.raises(SourceError, match=r"cannot replay .*: it is the card of sd_card"):
        gnss.replay(image)
    # a test that sets up a card and does not power on fails at teardown
    board.power_on()


def test_a_card_does_not_take_a_tap_s_file(
    tmp_path: Path, board: Esp32Sim, sd_card: SdCard, gnss: Uart
) -> None:
    tap = tmp_path / "gnss.jsonl"
    gnss.tap(tap)
    tap.write_bytes(bytes(1 << 20))
    with pytest.raises(SourceError, match=r"sd_card: cannot hold .*: it is the tap of uart.gnss"):
        sd_card.insert(tap)
    assert board.report().endswith("sd_card: empty")
    assert board.properties()["sd_card"] == {
        "image": None,
        "changes": [],
        "refused": [],
        "not_reached": [],
        "faults": [],
    }
    board.power_on()


def test_a_rule_given_after_the_end_of_the_run_is_refused(
    tmp_path: Path, board: Esp32Sim, sd_card: SdCard
) -> None:
    sd_card.insert(fat_image(tmp_path / "card.img"))
    board.power_on()
    board.wait(seconds(0.01))
    board._terminate()
    with pytest.raises(RunEnded):
        board.wait(seconds(1))
    with pytest.raises(RunEnded, match="the run has ended"):
        sd_card.fail("read")


def test_a_card_without_a_file_system_does_not_mount(
    tmp_path: Path, board: Esp32Sim, sd_card: SdCard, console: Console
) -> None:
    image = tmp_path / "blank.img"
    image.write_bytes(bytes(1 << 20))
    sd_card.insert(image)
    board.power_on()
    # the example does not format a card it cannot mount
    console.expect_exact("example: Failed to mount filesystem.", timeout=TIMEOUT)
    assert image.read_bytes() == bytes(1 << 20)


def check_read_delays(
    image: Path, board: Esp32Sim, sd_card: SdCard, console: Console
) -> Sequence[FaultedOperation]:
    """The example with every read 20 ms late, from the power-on; returns its reads."""
    fat_image(image, {"foo.txt": b"from the test\n"})
    sd_card.insert(image)
    slow = sd_card.delay("read", ms(20))
    board.power_on()
    console.expect_exact("example: Card unmounted", timeout=TIMEOUT)
    reads = slow.hits
    assert all(io.op == "read" and io.delay == ms(20) and io.action == "delay" for io in reads)
    # the driver waits for each block before it asks for the next one, and has it soon after the
    # delay: within 1.1 ms on the C3
    gaps = [b.at - a.at for a, b in itertools.pairwise(reads)]
    assert gaps and ms(20) <= min(gaps) < ms(25)
    assert read(image, "foo.txt") == b"Hello SIMSD!\n"
    assert sd_card.faulted == reads
    return reads


def test_read_delays_hold_each_read_on_the_board_s_clock(
    tmp_path: Path, board: Esp32Sim, sd_card: SdCard, console: Console
) -> None:
    reads = check_read_delays(tmp_path / "card.img", board, sd_card, console)
    assert (
        f"  fault 1: sd_card.delay('read', seconds(0.02)) at 0 s; {len(reads)} operations"
        in board.report().splitlines()
    )


def test_a_rule_that_observes_changes_nothing_the_firmware_sees(
    tmp_path: Path, pytester: pytest.Pytester
) -> None:
    """The example run twice on the same image, without rules and with a rule that observes
    each kind of operation: the same console at the same times and the same image, and the
    writes the rules saw cover every block the example changed."""
    if not (SDSPI / "build" / "esp32tl-built").is_file():
        pytest.fail(f"{SDSPI}/build holds no finished build: run make firmware", pytrace=False)
    source = fat_image(tmp_path / "card.img", {"foo.txt": b"from the test\n"})
    out = tmp_path / "out"
    out.mkdir()
    pytester.makepyfile(
        test_observe=f"""
        import json
        import shutil

        import pytest

        from esp32tl.units import seconds

        pytestmark = pytest.mark.app_path({str(SDSPI)!r})

        @pytest.mark.parametrize("observed", [False, True], ids=["without", "with"])
        def test_the_example(board, sd_card, console, tmp_path, observed):
            image = shutil.copyfile({str(source)!r}, tmp_path / "card.img")
            sd_card.insert(image)
            ops = ("read", "write", "erase") if observed else ()
            rules = {{op: sd_card.observe(op) for op in ops}}
            board.power_on()
            # the example is done in about 0.1 s; a fixed instant, for both runs
            board.wait(seconds(1))
            console.expect_exact("example: Card unmounted", timeout=0)
            name = "with" if observed else "without"
            shutil.copyfile(image, {str(out)!r} + f"/{{name}}.img")
            result = {{
                "console": [[line.at.ns, line.text] for line in console.lines()],
                "hits": {{
                    op: [[h.at.ns, h.blocks.start, len(h.blocks), h.action, h.written]
                         for h in rule.hits]
                    for op, rule in rules.items()
                }},
                "faulted": len(sd_card.faulted),
            }}
            with open({str(out)!r} + f"/{{name}}.json", "w") as file:
                json.dump(result, file)
        """
    )
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "-rA")
    result.assert_outcomes(passed=2)
    without, observed = (
        json.loads((out / f"{name}.json").read_text()) for name in ("without", "with")
    )
    assert observed["console"] == without["console"]
    assert (out / "with.img").read_bytes() == (out / "without.img").read_bytes()
    assert (without["hits"], without["faulted"]) == ({}, 0)

    hits = observed["hits"]
    assert all(action == "observe" for op in hits.values() for *_, action, _ in op)
    assert hits["read"] and not any(written for *_, written in hits["read"])
    writes = hits["write"]
    assert writes and all(written and n == 1 for _, _, n, _, written in writes)
    changed = changed_blocks(source.read_bytes(), (out / "with.img").read_bytes())
    # a FAT update may write a block as it was; every block that changed was written
    assert changed and changed <= {block for _, block, *_ in writes}
    assert observed["faulted"] == sum(len(op) for op in hits.values())


def check_stall(pytester: pytest.Pytester, tmp_path: Path, chip: str) -> None:
    """The example run twice on the same image with every read 20 ms late, without and with the
    `sd_card_stall` marker: the same console, hits and image, each no later or earlier than a
    poll per read, for a third of the instructions at most, and the stalls in the stats and the
    report of the second."""
    build = "build" if chip == "esp32" else f"build-{chip}"
    if not (SDSPI / build / "esp32tl-built").is_file():
        pytest.fail(f"{SDSPI}/{build} holds no finished build: run make firmware", pytrace=False)
    board = ROOT / "tests" / "boards" / f"esp32-{chip.removeprefix('esp32')}-sd.toml"
    profile = '"esp32-devkitc"' if chip == "esp32" else f"path={str(board)!r}"
    source = fat_image(tmp_path / "card.img", {"foo.txt": b"from the test\n"})
    out = tmp_path / "out"
    out.mkdir()
    pytester.makepyfile(
        test_stall=f"""
        import json
        import shutil

        import pytest

        from esp32tl.units import ms

        pytestmark = [
            pytest.mark.app_path({str(SDSPI)!r}, build_dir={build!r}),
            pytest.mark.board_profile({profile}),
        ]

        @pytest.mark.parametrize(
            "name", ["polls", pytest.param("stalls", marks=pytest.mark.sd_card_stall)]
        )
        def test_the_example(board, sd_card, console, tmp_path, name):
            image = shutil.copyfile({str(source)!r}, tmp_path / "card.img")
            sd_card.insert(image)
            slow = sd_card.delay("read", ms(20))
            board.power_on()
            console.expect_exact("example: Card unmounted", timeout={TIMEOUT})
            shutil.copyfile(image, {str(out)!r} + f"/{{name}}.img")
            result = {{
                "console": [[line.at.ns, line.text] for line in console.lines()],
                "hits": [[h.at.ns, h.blocks.start, len(h.blocks)] for h in slow.hits],
            }}
            with open({str(out)!r} + f"/{{name}}.json", "w") as file:
                json.dump(result, file)
        """
    )
    report = pytester.path / "report.xml"
    result = pytester.runpytest_subprocess(
        "-p", "no:cacheprovider", "-rA", "--junitxml", str(report)
    )
    result.assert_outcomes(passed=2)
    polls, stalls = (json.loads((out / f"{n}.json").read_text()) for n in ("polls", "stalls"))
    assert (out / "stalls.img").read_bytes() == (out / "polls.img").read_bytes()
    # ESP-IDF's log lines carry the milliseconds they were printed at
    lines = [
        [re.sub(r"\(\d+\)", "", text) for _, text in run["console"]] for run in (polls, stalls)
    ]
    assert lines[1] == lines[0]
    assert [hit[1:] for hit in stalls["hits"]] == [hit[1:] for hit in polls["hits"]]
    poll = 16_000 * len(polls["hits"])
    for kind in ("console", "hits"):
        moved = [abs(a[0] - b[0]) for a, b in zip(polls[kind], stalls[kind], strict=True)]
        assert max(moved) <= poll, moved
    properties = [
        {p.get("name"): p.attrib["value"] for p in case.iter("property")}
        for case in ElementTree.parse(report).iter("testcase")
    ]
    [ran, stalled] = (int(p["guest_instructions"]) for p in properties)
    assert stalled < ran / 3
    # the stalls are in the stats of the run that had the marker only, and took nearly all the time
    # the rule held the reads for
    [plain, marked] = (json.loads(p["esp32sim_link"])["stats"] for p in properties)
    assert "sd_stall" not in plain
    count, ns = marked["sd_stall"]["count"], marked["sd_stall"]["ns"]
    delayed = len(stalls["hits"]) * 20_000_000
    assert count > 0 and 0.95 * delayed <= ns <= delayed
    told = [line for line in result.outlines if "SD card stall" in line]
    assert told == [f"  SD card stall: {count:_} times, for {ns / 1e9:.6f} s"]


def test_a_stall_changes_only_what_a_delay_costs(pytester: pytest.Pytester, tmp_path: Path) -> None:
    check_stall(pytester, tmp_path, "esp32")


def check_read_timeout(image: Path, board: Esp32Sim, sd_card: SdCard, console: Console) -> None:
    """The example with its first read later than the driver waits for it."""
    fat_image(image)
    before = image.read_bytes()
    sd_card.insert(image)
    slow = sd_card.delay("read", seconds(1.5), count=1)
    board.power_on()
    console.expect_exact("example: Failed to mount filesystem.", timeout=TIMEOUT)
    [first] = slow.hits
    assert first.blocks == range(0, 1)
    # ESP-IDF's read timeout is 1 s (SDMMC_DEFAULT_CMD_TIMEOUT_MS): 0x107 is ESP_ERR_TIMEOUT
    [timeout] = console.lines("sdmmc_read_blocks failed \\(0x107\\)")
    assert seconds(1) <= timeout.at - first.at < seconds(1.01)
    assert image.read_bytes() == before


@pytest.mark.parametrize(
    "stall", [False, pytest.param(True, marks=pytest.mark.sd_card_stall)], ids=["polls", "stalls"]
)
def test_a_read_slower_than_the_driver_s_timeout_fails_the_mount_on_the_board_s_clock(
    tmp_path: Path, board: Esp32Sim, sd_card: SdCard, console: Console, stall: bool
) -> None:
    check_read_timeout(tmp_path / "card.img", board, sd_card, console)


def check_failed_boot_sector(
    image: Path, board: Esp32Sim, sd_card: SdCard, console: Console
) -> None:
    """The example with the first read of block 0 failed, from the power-on."""
    fat_image(image)
    sd_card.insert(image)
    broken = sd_card.fail("read", blocks=0, count=1)
    board.power_on()
    console.expect_exact("example: Failed to mount filesystem.", timeout=TIMEOUT)
    [io] = broken.hits
    assert (io.op, io.blocks, io.action, io.written) == ("read", range(0, 1), "error", False)
    [error] = console.lines(r"sdmmc_read_blocks failed \(0x108\)")
    assert ms(1) <= error.at - io.at < ms(5)


def test_a_failed_read_of_the_boot_sector_fails_the_mount(
    tmp_path: Path, board: Esp32Sim, sd_card: SdCard, console: Console
) -> None:
    check_failed_boot_sector(tmp_path / "card.img", board, sd_card, console)


def test_fault_rules_are_the_test_s_and_outlast_a_power_cycle(
    tmp_path: Path, board: Esp32Sim, sd_card: SdCard, console: Console
) -> None:
    image = fat_image(tmp_path / "card.img")
    sd_card.insert(image)
    board.power_on()
    console.expect_exact("example: Card unmounted", timeout=TIMEOUT)
    board.power_off()
    # given with the supply off, it acts on the first read after it comes back
    broken = sd_card.fail("read", blocks=0, count=1)
    board.power_on()
    console.expect_exact("example: Failed to mount filesystem.", timeout=TIMEOUT)
    [io] = broken.hits
    assert (io.blocks, io.action) == (range(0, 1), "error")
    assert board.boots[-1].number == 2


def test_fault_rules_outlast_a_reset_of_the_chip(
    tmp_path: Path, board: Esp32Sim, sd_card: SdCard, console: Console
) -> None:
    image = fat_image(tmp_path / "card.img")
    sd_card.insert(image)
    board.power_on()
    console.expect_exact("example: Card unmounted", timeout=TIMEOUT)
    broken = sd_card.fail("read", blocks=0, count=1)
    board.reset()
    console.expect_exact("example: Failed to mount filesystem.", timeout=TIMEOUT)
    [io] = broken.hits
    assert (io.blocks, io.action) == (range(0, 1), "error")
    assert board.boots[-1].number == 2


def test_an_empty_slot_never_answers(board: Esp32Sim, console: Console) -> None:
    board.power_on()
    console.expect_exact(
        "example: Failed to initialize the card (ESP_ERR_TIMEOUT)", timeout=TIMEOUT
    )


def test_the_slot_used_out_of_order_fails_the_test(
    tmp_path: Path, pytester: pytest.Pytester
) -> None:
    if not (SDSPI / "build" / "esp32tl-built").is_file():
        pytest.fail(f"{SDSPI}/build holds no finished build: run make firmware", pytrace=False)
    image = fat_image(tmp_path / "card.img")
    pytester.makepyfile(
        test_sd=f"""
        import pytest

        pytestmark = pytest.mark.app_path({str(SDSPI)!r})

        def test_remove_from_an_empty_slot(board, sd_card):
            board.power_on()
            sd_card.remove()

        def test_never_powered(sd_card):
            sd_card.insert({str(image)!r})

        def test_two_cards(sd_card):
            sd_card.insert({str(image)!r})
            sd_card.insert({str(image)!r})

        def test_a_bad_image(sd_card):
            sd_card.insert("missing.img")

        def test_a_short_image(sd_card, tmp_path):
            (tmp_path / "short.img").write_bytes(bytes(1000))
            sd_card.insert(tmp_path / "short.img")

        def test_a_read_only_image(sd_card, tmp_path):
            (tmp_path / "ro.img").write_bytes(bytes(512 << 10))
            (tmp_path / "ro.img").chmod(0o444)
            sd_card.insert(tmp_path / "ro.img")

        @pytest.mark.board_profile("gps-alarm-clock")
        def test_no_slot(sd_card):
            pass
        """
    )
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "-rA")
    # test_never_powered passes its call and errors at teardown; test_two_cards fails on its call
    # only, as the other calls that raise.
    result.assert_outcomes(passed=1, failed=5, errors=2)
    result.stdout.fnmatch_lines_random(
        [
            "*SourceError: sd_card is empty: there is no card to remove",
            "*esp32sim: the test set up a card in sd_card and never called board.power_on():"
            " it ran no firmware",
            "*SourceError: sd_card has a card already: remove it first",
            f"*SourceError: sd_card: no image at {pytester.path}/missing.img: No such file or"
            " directory",
            "*SourceError: sd_card: */short.img has 1000 bytes; an SD card image is a whole"
            " number of 512 KiB units",
            "*SourceError: sd_card: */ro.img cannot be read and written: the card writes into it",
            "*esp32sim: the board profile gps-alarm-clock has no sd_card; its interfaces are"
            " console, uart.gnss, lines.alarm, wifi, bluetooth, display",
        ]
    )


def on_chip(chip: str) -> type:
    """The example on another chip, with a profile of tests/boards/ whose slot is on the pins the
    example takes there by default. ESP-IDF's SD SPI driver reads every block through GP-SPI RX
    DMA (`SDSPI_DEFAULT_DMA`), so the files reach the image only through it."""

    @pytest.mark.board_profile(path=f"boards/esp32-{chip.removeprefix('esp32')}-sd.toml")
    @pytest.mark.app_path("../firmware/sdspi", build_dir=f"build-{chip}")
    class Tests:
        def test_the_example_writes_its_files_into_the_image(
            self, tmp_path: Path, board: Esp32Sim, sd_card: SdCard, console: Console
        ) -> None:
            image = fat_image(tmp_path / "card.img", {"foo.txt": b"from the test\n"})
            sd_card.insert(image)
            board.power_on()
            console.expect_exact("example: Filesystem mounted", timeout=TIMEOUT)
            # ESP-IDF v5.3.6 prints "Type: SDHC/SDXC", v5.5.4 (the C6's) "Type: SDHC"
            for line in ("Name: SIMSD", "Type: SDHC", "Size: 32MB"):
                console.expect_exact(line, timeout=TIMEOUT)
            console.expect_exact("example: Read from file: 'Hello SIMSD!'", timeout=TIMEOUT)
            console.expect_exact("example: Read from file: 'Nihao SIMSD!'", timeout=TIMEOUT)
            console.expect_exact("example: Card unmounted", timeout=TIMEOUT)
            assert names(image) == ["::/FOO.TXT", "::/NIHAO.TXT"]
            assert read(image, "foo.txt") == b"Hello SIMSD!\n"
            assert read(image, "nihao.txt") == b"Nihao SIMSD!\n"

        def test_read_delays_hold_each_read_on_the_board_s_clock(
            self, tmp_path: Path, board: Esp32Sim, sd_card: SdCard, console: Console
        ) -> None:
            check_read_delays(tmp_path / "card.img", board, sd_card, console)

        def test_a_stall_changes_only_what_a_delay_costs(
            self, pytester: pytest.Pytester, tmp_path: Path
        ) -> None:
            check_stall(pytester, tmp_path, chip)

        @pytest.mark.sd_card_stall
        def test_a_stalled_driver_still_times_out(
            self, tmp_path: Path, board: Esp32Sim, sd_card: SdCard, console: Console
        ) -> None:
            check_read_timeout(tmp_path / "card.img", board, sd_card, console)

        def test_rules_that_observe_report_what_the_example_reads_and_writes(
            self, tmp_path: Path, board: Esp32Sim, sd_card: SdCard, console: Console
        ) -> None:
            image = fat_image(tmp_path / "card.img", {"foo.txt": b"from the test\n"})
            before = image.read_bytes()
            sd_card.insert(image)
            reads, writes = sd_card.observe("read"), sd_card.observe("write")
            board.power_on()
            console.expect_exact("example: Card unmounted", timeout=TIMEOUT)
            [mounting] = console.lines("example: Mounting filesystem")
            [mounted] = console.lines("example: Filesystem mounted")
            [unmounted] = console.lines("example: Card unmounted")
            # the boot sector is read during the mount, the files are written after it
            assert reads.hits[0].blocks == range(0, 1)
            assert mounting.at < reads.hits[0].at < mounted.at
            assert all(mounted.at < io.at < unmounted.at and io.written for io in writes.hits)
            changed = changed_blocks(before, image.read_bytes())
            assert changed and changed <= {io.blocks.start for io in writes.hits}

        def test_a_failed_read_of_the_boot_sector_fails_the_mount(
            self, tmp_path: Path, board: Esp32Sim, sd_card: SdCard, console: Console
        ) -> None:
            check_failed_boot_sector(tmp_path / "card.img", board, sd_card, console)

    Tests.__name__ = Tests.__qualname__ = f"TestOn{chip.upper()}"
    return Tests


TestOnESP32S3, TestOnESP32C3, TestOnESP32C6 = (
    on_chip(chip) for chip in ("esp32s3", "esp32c3", "esp32c6")
)
