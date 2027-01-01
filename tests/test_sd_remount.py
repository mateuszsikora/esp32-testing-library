"""`sd_remount` with the SD card taken out and put back while it runs (#106): the firmware sees
its writes fail once the card is out, keeps what it wrote before on that card, and mounts the card
the test puts in, another image or the same one again. The power cut in the middle of a write the
test delays, and what the next boot finds of the block (`on_power_loss`, #445). Needs `make
firmware` (sd_remount) and mtools.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest

from esp32tl.backends.esp32sim import Esp32Sim
from esp32tl.interfaces.console import Console
from esp32tl.interfaces.sd_card import CardImage, OnPowerLoss, SdCard
from esp32tl.report import board_time
from esp32tl.units import ms, seconds

pytestmark = [pytest.mark.app_path("../firmware/sd_remount"), pytest.mark.requires_mtools]

SD_REMOUNT = Path(__file__).resolve().parent.parent / "firmware" / "sd_remount"

# A line every 100 ms; a write to a card that is gone fails within a few hundred.
TIMEOUT = 10
# The longest a slice runs, without a block point to end it sooner: an emulated millisecond.
SLICE = 1_000_000


def written(console: Console) -> list[int]:
    """The line numbers the firmware has announced, in order."""
    found = console.lines(r"^sd_remount: wrote (\d+)$")
    return [int(line.match[1]) for line in found if line.match is not None]


def lines(first: int, last: int) -> str:
    return "".join(f"{n}\n" for n in range(first, last + 1))


def take_out(sd_card: SdCard, console: Console, card: CardImage) -> int:
    """Takes `card` out and waits for the write that fails; returns the last line written
    before it, every one of which is on the card, and nothing after it."""
    assert sd_card.remove() == card.path
    failed = console.expect(rb"sd_remount: write failed \(([^)\r\n]+)\)", timeout=TIMEOUT)
    # the firmware learns of it from the I/O error alone: there is no card-detect line
    assert failed[1] == b"I/O error"
    last = written(console)[-1]
    return last


def test_writes_fail_once_the_card_is_out_and_go_on_on_the_card_put_in(
    board: Esp32Sim, sd_card: SdCard, console: Console
) -> None:
    first = sd_card.image(size_mb=32).build()
    sd_card.insert(first)
    board.power_on()
    console.expect_exact("sd_remount: mounted 1", timeout=TIMEOUT)
    console.expect_exact("sd_remount: wrote 3", timeout=TIMEOUT)
    out_at = board.now.ns
    last = take_out(sd_card, console, first)
    # what was written before is on the card, and the line that failed is not
    assert first.read_text("LOG.TXT") == lines(1, last)
    console.expect(r"sd_remount: no card \(ESP_ERR_\w+\)", timeout=TIMEOUT)

    # another card: a fresh FAT image, mounted afresh, the lines going on where they were
    second = sd_card.image(size_mb=64).with_text("README.TXT", "the second card\n").build()
    in_at = board.now.ns
    sd_card.insert(second)
    console.expect_exact("sd_remount: mounted 2", timeout=TIMEOUT)
    console.expect_exact(f"sd_remount: wrote {last + 2}", timeout=TIMEOUT)
    again_out_at = board.now.ns
    second_last = take_out(sd_card, console, second)
    assert second.read_text("LOG.TXT") == lines(last + 1, second_last)
    assert second.list_files() == ["LOG.TXT", "README.TXT"]

    # the first card again: the firmware appends to the file it left there
    again_in_at = board.now.ns
    sd_card.insert(first)
    console.expect_exact("sd_remount: mounted 3", timeout=TIMEOUT)
    console.expect_exact(f"sd_remount: wrote {second_last + 2}", timeout=TIMEOUT)
    assert first.read_text("LOG.TXT").startswith(lines(1, last) + f"{second_last + 1}\n")

    # the runner applied each change, in order, at the first slice boundary at or after the
    # instant the test made it, and said so
    changes = sd_card.changes
    assert [c.image for c in changes] == [None, second.path, None, first.path]
    for change, asked in zip(changes, [out_at, in_at, again_out_at, again_in_at], strict=True):
        assert asked <= change.t < asked + SLICE, (change, asked)

    # one more removal, which the run never reaches: the run still has the first card
    sd_card.remove()
    report = board.report(run=True)
    assert f"sd_card: a card holding {first.path}" in report
    put_in = re.escape(f"{second.path} put in")
    assert re.search(rf"\n  \S+ s  taken out\n  \S+ s  {put_in}\n", report)
    assert f"  {board_time(board.now.ns)}  not reached: taken out\n" in report
    assert "sd_card.remove()" in report
    assert board.properties()["sd_card"] == {
        "image": str(first.path),
        "changes": [
            {"t_ns": c.t, "image": None if c.image is None else str(c.image)} for c in changes
        ],
        "refused": [],
        "not_reached": [{"t_ns": board.now.ns, "image": None}],
        "faults": [],
    }


def test_a_fault_rule_stays_through_a_change_of_card_until_it_is_cleared(
    board: Esp32Sim, sd_card: SdCard, console: Console
) -> None:
    first = sd_card.image(size_mb=32).build()
    sd_card.insert(first)
    board.power_on()
    console.expect_exact("sd_remount: wrote 2", timeout=TIMEOUT)
    fault = sd_card.fail("write")
    sd_card.remove()
    second = sd_card.image(size_mb=32).build()
    sd_card.insert(second)
    console.expect_exact("sd_remount: mounted 2", timeout=TIMEOUT)

    # the firmware mounts the new card, and its writes meet the rule given on the old one
    board.wait_until(lambda: fault.hits, within=seconds(TIMEOUT))
    assert all(hit.op == "write" and not hit.written for hit in fault.hits)
    assert second.list_files() == []

    fault.clear()
    wrote = board.wait_until(console.line(r"^sd_remount: wrote \d+$"), within=seconds(TIMEOUT))
    assert wrote.match is not None
    assert "LOG.TXT" in second.list_files()


def block(card: CardImage, number: int) -> bytes:
    """The 512 bytes of the image's block `number`."""
    with card.path.open("rb") as image:
        image.seek(number * 512)
        return image.read(512)


@pytest.mark.parametrize(
    ("outcome", "cut_after", "left"),
    [
        pytest.param("old", 250, "old", id="old"),
        pytest.param("old", 250, "old", id="old-stalls", marks=pytest.mark.sd_card_stall),
        pytest.param("old", 550, None, id="old-after-the-delay"),
        pytest.param("new", 250, None, id="new"),
    ],
)
def test_the_next_boot_reads_what_a_power_cut_left_of_the_directory(
    board: Esp32Sim,
    sd_card: SdCard,
    console: Console,
    outcome: OnPowerLoss,
    cut_after: int,
    left: str | None,
) -> None:
    """The firmware appends line 4, then writes the root's block with the file's new length, which
    the rule holds for half a second. With the old block back, line 4 is not in the file the next
    boot appends to; otherwise it is."""
    card = sd_card.image(size_mb=32).build()
    sd_card.insert(card)
    board.power_on()
    console.expect_exact("sd_remount: wrote 3", timeout=TIMEOUT)
    (root,) = card.blocks("")
    before = block(card, root.start)
    held = sd_card.delay("write", ms(500), count=1, blocks=root.start, on_power_loss=outcome)
    [hit] = board.wait_until(lambda: held.hits, within=seconds(TIMEOUT))
    board.wait(hit.at + ms(cut_after) - board.now)
    # written at once, whatever a cut would leave
    after = block(card, root.start)
    assert after != before and hit.written and hit.power_loss is None
    board.power_off()
    board.wait(ms(1))
    assert hit.power_loss == left
    assert block(card, root.start) == (after if left is None else before)
    kept = 4 if left is None else 3
    assert card.read_text("LOG.TXT") == lines(1, kept)
    lost = ", lost with the power: the old block stays" if left else ""
    report = board.report(run=True)
    assert f"write of block {root.start} delayed 0.5 s, written{lost}\n" in report

    board.power_on()
    console.expect_exact("sd_remount: wrote 2", timeout=TIMEOUT)
    assert card.read_text("LOG.TXT").startswith(lines(1, kept) + lines(1, 2))


def test_a_card_taken_out_in_the_middle_of_a_write_holds_the_old_block(
    board: Esp32Sim, sd_card: SdCard, console: Console
) -> None:
    card = sd_card.image(size_mb=32).build()
    sd_card.insert(card)
    board.power_on()
    console.expect_exact("sd_remount: wrote 3", timeout=TIMEOUT)
    (root,) = card.blocks("")
    held = sd_card.delay("write", ms(500), count=1, blocks=root.start, on_power_loss="old")
    [hit] = board.wait_until(lambda: held.hits, within=seconds(TIMEOUT))
    sd_card.remove()
    board.wait_until(lambda: sd_card.changes, within=seconds(1))
    assert hit.power_loss == "old"
    assert card.read_text("LOG.TXT") == lines(1, 3)


def test_a_block_a_power_cut_left_unreadable_fails_until_the_firmware_writes_it(
    board: Esp32Sim, sd_card: SdCard, console: Console
) -> None:
    """The file's first block, which each append reads before it adds its line."""
    card = sd_card.image(size_mb=32).build()
    sd_card.insert(card)
    board.power_on()
    console.expect_exact("sd_remount: wrote 3", timeout=TIMEOUT)
    first = card.blocks("LOG.TXT")[0].start
    held = sd_card.delay("write", ms(500), count=1, blocks=first, on_power_loss="unreadable")
    [hit] = board.wait_until(lambda: held.hits, within=seconds(TIMEOUT))
    board.power_off()
    board.wait(ms(1))
    assert hit.power_loss == "unreadable"
    assert str(hit).endswith("delayed 0.5 s, written, lost with the power, cannot be read")

    reads = sd_card.observe("read", blocks=first)
    board.power_on()
    console.expect_exact("sd_remount: mounted 1", timeout=TIMEOUT)
    console.expect_exact("sd_remount: write failed (I/O error)", timeout=TIMEOUT)
    # 0x108 is ESP_ERR_INVALID_RESPONSE, as for `sd_card.fail("read")`
    assert console.lines(r"sdmmc_read_blocks failed \(0x108\)")
    assert reads.hits

    # the same card put back is no better
    sd_card.remove()
    console.expect(r"sd_remount: no card \(ESP_ERR_\w+\)", timeout=TIMEOUT)
    failed = len(reads.hits)
    sd_card.insert(card)
    console.expect_exact("sd_remount: write failed (I/O error)", timeout=TIMEOUT)
    assert len(reads.hits) > failed

    # with the file gone the firmware creates it again, in the same block, and reads it from then on
    sd_card.remove()
    console.expect(r"sd_remount: no card \(ESP_ERR_\w+\)", timeout=TIMEOUT)
    env = {**os.environ, "MTOOLS_SKIP_CHECK": "1"}
    subprocess.run(["mdel", "-i", str(card.path), "::LOG.TXT"], check=True, env=env)
    failed = len(reads.hits)
    sd_card.insert(card)
    written_again = sd_card.observe("write", blocks=first)
    console.expect_exact("sd_remount: wrote 3", timeout=TIMEOUT)
    assert card.blocks("LOG.TXT")[0].start == first
    assert written_again.hits[0].at < reads.hits[failed].at
    assert card.read_text("LOG.TXT").startswith(lines(1, 3))


def test_a_slot_empty_at_power_on_takes_a_card_later(
    board: Esp32Sim, sd_card: SdCard, console: Console
) -> None:
    board.power_on()
    console.expect(r"sd_remount: no card \(ESP_ERR_\w+\)", timeout=TIMEOUT)
    card = sd_card.image(size_mb=32).build()
    sd_card.insert(card)
    console.expect_exact("sd_remount: mounted 1", timeout=TIMEOUT)
    console.expect_exact("sd_remount: wrote 2", timeout=TIMEOUT)
    assert card.read_text("LOG.TXT").startswith(lines(1, 2))


def test_a_card_swapped_with_the_supply_off_is_the_one_the_next_boot_finds(
    board: Esp32Sim, sd_card: SdCard, console: Console
) -> None:
    first = sd_card.image(size_mb=32).build()
    sd_card.insert(first)
    board.power_on()
    console.expect_exact("sd_remount: wrote 1", timeout=TIMEOUT)
    board.power_off()
    assert sd_card.remove() == first.path
    second = sd_card.image(size_mb=32).build()
    sd_card.insert(second)
    # the runner applies the changes with the supply off, at their time
    board.wait(seconds(0.1))
    assert [c.image for c in sd_card.changes] == [None, second.path]
    assert sd_card.held == second.path
    assert first.read_text("LOG.TXT") == lines(1, written(console)[-1])
    assert second.list_files() == []
    # the new boot counts from 1 again, and writes on the card it finds
    board.power_on()
    console.expect_exact("sd_remount: mounted 1", timeout=TIMEOUT)
    console.expect_exact("sd_remount: wrote 2", timeout=TIMEOUT)
    assert second.read_text("LOG.TXT").startswith(lines(1, 2))


def test_a_rule_on_the_directory_s_blocks_sees_the_file_created_and_hits_map_back_to_it(
    board: Esp32Sim, sd_card: SdCard, console: Console
) -> None:
    """`LOG.TXT` goes into the root directory, whose blocks are known before the firmware runs: a
    rule on them sees the firmware create the file. After the run, from the image as it is then,
    every block a rule on the whole card saw written is the file's, the root's or a FAT's (#337)."""
    card = sd_card.image(size_mb=32).build()
    layout = card.layout
    # 32 MiB is FAT16: the root is the fixed region.
    (root,) = card.blocks("")
    assert root == layout.root
    with pytest.raises(FileNotFoundError):
        card.blocks("LOG.TXT")  # not created yet: no blocks
    sd_card.insert(card)
    directory = sd_card.observe("write", blocks=root)
    every = sd_card.observe("write")
    board.power_on()
    console.expect_exact("sd_remount: wrote 3", timeout=TIMEOUT)
    board.wait_until(lambda: directory.hits, within=seconds(TIMEOUT))

    # the firmware wrote the file's entry into the root, and every write the rule saw is there
    assert all(hit.written and hit.blocks.start in root for hit in directory.hits)
    with card.path.open("rb") as image:
        image.seek(root.start * 512)
        assert b"LOG     TXT" in image.read(len(root) * 512)

    log = card.blocks("LOG.TXT")
    assert log

    def owner(block: int) -> str | None:
        if any(block in run for run in log):
            return "LOG.TXT"
        if block in root:
            return "/"
        if any(block in fat for fat in layout.fats):
            return "FAT"
        return None

    owners = [owner(block) for hit in every.hits for block in hit.blocks]
    assert None not in owners, [hit for hit in every.hits if None in map(owner, hit.blocks)]
    assert {"LOG.TXT", "/", "FAT"} <= set(owners)
    # the file's entry reached the root before any of its bytes reached the file: FatFs writes the
    # root's sector out of its window when it moves to the FAT to give the file a cluster
    assert owners.index("/") < owners.index("LOG.TXT")
    # the two rules met the same writes of the root
    in_root = [hit.at for hit in every.hits if hit.blocks.start in root]
    assert in_root == [hit.at for hit in directory.hits]


def test_a_card_the_runner_cannot_open_ends_the_run(pytester: pytest.Pytester) -> None:
    if not (SD_REMOUNT / "build" / "esp32tl-built").is_file():
        pytest.fail(f"{SD_REMOUNT}/build holds no finished build: run make firmware", pytrace=False)
    pytester.makepyfile(
        test_refused=f"""
        import os

        import pytest

        pytestmark = pytest.mark.app_path({str(SD_REMOUNT)!r})

        def test_a_card_gone_before_it_goes_in(board, sd_card, console):
            board.power_on()
            card = sd_card.image(size_mb=1).build()
            sd_card.insert(card)
            # checked at insert, gone by the time the runner opens it
            os.remove(card.path)
            console.expect_exact("sd_remount: mounted 1", timeout=5)
        """
    )
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "-rA")
    # the waiting call fails on the end of the run, with the link's reason first
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        [
            "*RunEnded: the run ended * while the test waited for 'sd_remount: mounted 1' on the"
            " console: the link failed: sd_card: the runner refused the card at * ns: */card.img:"
            " No such file or directory (os error 2)*",
        ]
    )
