"""The SD card's fault rules without the emulator: what `sd_card.fail`, `sd_card.delay`,
`sd_card.observe` and the clears send on the link, and when; what they refuse; and what the
runner's `sd_op` and `sd_lost` make of them. `examples/sd_data_logger/tests/test_logger.py` and
`tests/test_sd_remount.py` run them against a firmware."""

import re
from pathlib import Path

import pytest

from esp32tl.boards import SdCardRoute
from esp32tl.interfaces import RunEnded, SourceError
from esp32tl.interfaces.sd_card import UNIT, SdCard
from esp32tl.link.boardlink import BoardLink, Interface
from esp32tl.link.protocol import (
    RunnerHello,
    SdCardAck,
    SdCardChange,
    SdClear,
    SdFault,
    SdLost,
    SdOp,
    Stop,
    Sync,
    Wait,
)
from esp32tl.report import RunLog
from esp32tl.units import Duration, ms, seconds

HELLO = RunnerHello(2, "esp32", "emulated-fifo-write", "cb4bdb4c330947bb7d68f6d929421a9193b331b0")
ROUTE = SdCardRoute(sclk=14, mosi=15, miso=2, cs=13)
MS = 1_000_000


class Clock:
    def __init__(self) -> None:
        self.now = 0


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def card(tmp_path: Path, clock: Clock) -> SdCard:
    """A slot holding a 1 MiB card: blocks 0 to 2047."""
    image = tmp_path / "card.img"
    image.write_bytes(bytes(2 * UNIT))
    slot = SdCard(ROUTE, directory=tmp_path, log=RunLog(), now=lambda: clock.now)
    slot.insert(image)
    return slot


def started(*interfaces: Interface) -> BoardLink:
    link = BoardLink("esp32-devkitc", interfaces)
    link.receive(HELLO)
    return link


def test_rules_go_out_in_the_next_turn_at_the_instant_the_test_gave_them(
    card: SdCard, clock: Clock
) -> None:
    before = card.fail("write", count=1)
    link = started(card)
    # given before power-on: from the first instruction
    assert link.receive(Sync(0)) == [SdFault(0, 1, "write", "error", count=1), Wait(0, None, None)]
    clock.now = 3 * MS
    slow = card.delay("read", ms(50), blocks=range(64, 128))
    erase = card.delay("erase", seconds(1), count=2, blocks=7)
    assert link.receive(Sync(3 * MS)) == [
        SdFault(3 * MS, 2, "read", "delay", 50 * MS, None, (64, 127)),
        SdFault(3 * MS, 3, "erase", "delay", 1000 * MS, 2, (7, 7)),
        Wait(0, None, None),
    ]
    clock.now = 5 * MS
    slow.clear()
    # a rule cleared twice sends nothing more
    slow.clear()
    assert link.receive(Sync(5 * MS)) == [SdClear(5 * MS, (2,)), Wait(0, None, None)]
    clock.now = 6 * MS
    card.clear_faults()
    assert link.receive(Sync(6 * MS)) == [SdClear(6 * MS, None), Wait(0, None, None)]
    assert [f.active for f in card.faults] == [False, False, False]
    assert [f.call for f in card.faults] == [
        "sd_card.fail('write', count=1)",
        "sd_card.delay('read', seconds(0.05), blocks=range(64, 128))",
        "sd_card.delay('erase', seconds(1), count=2, blocks=7)",
    ]
    assert (before.at, slow.at, slow.cleared_at, erase.cleared_at) == (
        Duration(0),
        Duration(3 * MS),
        Duration(5 * MS),
        Duration(6 * MS),
    )
    assert link.error is None


def test_a_spent_rule_is_not_cleared(card: SdCard, clock: Clock) -> None:
    spent = card.fail("write", count=1)
    link = started(card)
    link.receive(Sync(0))
    link.receive(SdOp(MS, 1, "write", (9, 9), "error", None, False))
    clock.now = 2 * MS
    spent.clear()
    card.clear_faults()
    assert link.receive(Sync(2 * MS)) == [Wait(0, None, None)]
    assert spent.cleared_at is None
    assert "cleared" not in card.report()[0]
    # one the link has not told it is spent yet is cleared all the same: the runner takes that
    late = card.fail("write", count=1)
    late.clear()
    assert link.receive(Sync(3 * MS))[-2] == SdClear(3 * MS, (2,))


def test_what_a_rule_did_reaches_the_rule_and_the_slot(card: SdCard) -> None:
    fault = card.fail("write", count=2)
    link = started(card)
    link.receive(Sync(0))
    link.receive(SdOp(2 * MS, 1, "write", (541, 541), "error", None, False))
    assert fault.active, "one of two"
    link.receive(SdOp(3 * MS, 1, "write", (509, 509), "error", None, False))
    assert not fault.active, "spent"
    (first, second) = fault.hits
    assert card.faulted == (first, second)
    assert (first.at, first.op, first.blocks, first.action, first.delay, first.written) == (
        Duration(2 * MS),
        "write",
        range(541, 542),
        "error",
        None,
        False,
    )
    assert str(second) == "write of block 509 failed, not written"
    assert card.report() == [
        "  fault 1: sd_card.fail('write', count=2) at 0 s; 2 operations",
        "    0.002 s  write of block 541 failed, not written",
        "    0.003 s  write of block 509 failed, not written",
    ]
    assert card.properties()[0]["operations"] == [
        {
            "t_ns": 2 * MS,
            "op": "write",
            "blocks": [541, 541],
            "action": "error",
            "delay_ns": None,
            "written": False,
            "power_loss": None,
        },
        {
            "t_ns": 3 * MS,
            "op": "write",
            "blocks": [509, 509],
            "action": "error",
            "delay_ns": None,
            "written": False,
            "power_loss": None,
        },
    ]
    delayed = card.delay("erase", ms(250))
    link.receive(Sync(4 * MS))
    link.receive(SdOp(5 * MS, 2, "erase", (64, 127), "delay", 250 * MS, True))
    assert str(delayed.hits[0]) == "erase of blocks 64 to 127 delayed 0.25 s, written"


def test_a_rule_that_observes_goes_out_without_a_delay_and_says_what_it_met(
    card: SdCard, clock: Clock
) -> None:
    clock.now = 2 * MS
    writes = card.observe("write")
    erases = card.observe("erase", count=1, blocks=range(64, 128))
    failing = card.fail("write", count=1)
    link = started(card)
    assert link.receive(Sync(2 * MS)) == [
        SdFault(2 * MS, 1, "write", "observe"),
        SdFault(2 * MS, 2, "erase", "observe", None, 1, (64, 127)),
        SdFault(2 * MS, 3, "write", "error", None, 1),
        Wait(0, None, None),
    ]
    assert (writes.action, writes.delay, writes.op) == ("observe", None, "write")
    # one write met by both rules: each gets its own hit, in the order the test gave them
    link.receive(SdOp(3 * MS, 1, "write", (541, 541), "observe", None, False))
    link.receive(SdOp(3 * MS, 3, "write", (541, 541), "error", None, False))
    link.receive(SdOp(4 * MS, 1, "write", (541, 541), "observe", None, True))
    link.receive(SdOp(5 * MS, 2, "erase", (100, 120), "observe", None, True))
    assert [hit.written for hit in writes.hits] == [False, True]
    assert writes.active and not erases.active and not failing.active
    assert card.faulted == (writes.hits[0], failing.hits[0], writes.hits[1], erases.hits[0])
    assert card.report() == [
        "  fault 1: sd_card.observe('write') at 0.002 s; 2 operations",
        "    0.003 s  write of block 541 observed, not written",
        "    0.004 s  write of block 541 observed, written",
        "  fault 2: sd_card.observe('erase', count=1, blocks=range(64, 128)) at 0.002 s;"
        " 1 operation",
        "    0.005 s  erase of blocks 100 to 120 observed, written",
        "  fault 3: sd_card.fail('write', count=1) at 0.002 s; 1 operation",
        "    0.003 s  write of block 541 failed, not written",
    ]
    assert card.properties()[1]["operations"] == [
        {
            "t_ns": 5 * MS,
            "op": "erase",
            "blocks": [100, 120],
            "action": "observe",
            "delay_ns": None,
            "written": True,
            "power_loss": None,
        }
    ]
    steps = [line for line in card.log.lines() if " test " in line]  # type: ignore[union-attr]
    assert steps[-3] == "  0.002000000 s  test  sd_card.observe('write')"
    assert link.error is None


def test_a_delayed_write_says_what_a_loss_of_power_leaves_and_the_hit_that_it_did(
    card: SdCard, clock: Clock
) -> None:
    old = card.delay("write", ms(500), count=1, on_power_loss="old")
    gone = card.delay("write", ms(20), blocks=range(64, 128), on_power_loss="unreadable")
    new = card.delay("write", ms(1), on_power_loss="new")
    card.delay("read", ms(1), on_power_loss="new")
    link = started(card)
    assert link.receive(Sync(0)) == [
        SdFault(0, 1, "write", "delay", 500 * MS, 1, None, "old"),
        SdFault(0, 2, "write", "delay", 20 * MS, None, (64, 127), "unreadable"),
        SdFault(0, 3, "write", "delay", MS),
        SdFault(0, 4, "read", "delay", MS),
        Wait(0, None, None),
    ]
    assert [rule.on_power_loss for rule in (old, gone, new)] == ["old", "unreadable", "new"]
    assert [rule.call for rule in (old, gone, new)] == [
        "sd_card.delay('write', seconds(0.5), count=1, on_power_loss='old')",
        "sd_card.delay('write', seconds(0.02), blocks=range(64, 128), on_power_loss='unreadable')",
        "sd_card.delay('write', seconds(0.001))",
    ]
    link.receive(SdOp(2 * MS, 1, "write", (541, 541), "delay", 500 * MS, True))
    [hit] = old.hits
    key = hash(hit)
    assert hit.power_loss is None
    # a rule cleared while the write goes on still decides
    old.clear()
    link.receive(SdLost(3 * MS, 1, 541, "old"))
    # on the hit the test held already, as on the rule's and the slot's
    assert hit.power_loss == old.hits[0].power_loss == card.faulted[0].power_loss == "old"
    assert hit.written and hash(hit) == key
    # a block that stays new after one that does not: the last hit is the one lost
    link.receive(SdOp(4 * MS, 2, "write", (64, 64), "delay", 20 * MS, True))
    link.receive(SdOp(30 * MS, 2, "write", (64, 64), "delay", 20 * MS, True))
    link.receive(SdLost(31 * MS, 2, 64, "unreadable"))
    assert [hit.power_loss for hit in gone.hits] == [None, "unreadable"]
    assert link.error is None
    assert card.report()[:5] == [
        f"  fault 1: {old.call} at 0 s; 1 operation",
        "    0.002 s  write of block 541 delayed 0.5 s, written, lost with the power: the old"
        " block stays",
        f"  fault 2: {gone.call} at 0 s; 2 operations",
        "    0.004 s  write of block 64 delayed 0.02 s, written",
        "    0.03 s  write of block 64 delayed 0.02 s, written, lost with the power, cannot be"
        " read",
    ]
    lost = [[o["power_loss"] for o in p["operations"]] for p in card.properties()]
    assert lost == [["old"], [None, "unreadable"], [], []]


def test_a_rule_that_observes_a_lost_write_says_so_too(card: SdCard, clock: Clock) -> None:
    before = card.observe("write")
    held = card.delay("write", ms(500), on_power_loss="old")
    after = card.observe("write", blocks=5)
    link = started(card)

    def write(t: int, block: int) -> None:
        """The `sd_op`s of a write, one for each rule it meets, in the order of the rules."""
        span = (block, block)
        link.receive(SdOp(t, 1, "write", span, "observe", None, True))
        link.receive(SdOp(t, 2, "write", span, "delay", 500 * MS, True))
        if block == 5:
            link.receive(SdOp(t, 3, "write", span, "observe", None, True))

    write(1 * MS, 5)
    write(600 * MS, 6)
    write(1200 * MS, 5)
    link.receive(SdLost(1300 * MS, 2, 5, "old"))
    assert link.error is None
    # the last write alone: neither the one of the same block before it nor the one of another
    assert [hit.power_loss for hit in before.hits] == [None, None, "old"]
    assert [hit.power_loss for hit in held.hits] == [None, None, "old"]
    assert [hit.power_loss for hit in after.hits] == [None, "old"]
    assert card.report()[3] == (
        "    1.2 s  write of block 5 observed, written, lost with the power: the old block stays"
    )


@pytest.mark.parametrize(
    ("lost", "error"),
    [
        (
            SdLost(2 * MS, 1, 9, "unreadable"),
            "sd_card: the runner says block 9, whose write rule 1 delayed, is unreadable after a"
            " loss of power; the test gave it as sd_card.delay('write', seconds(0.001),"
            " on_power_loss='old')",
        ),
        (
            SdLost(2 * MS, 1, 8, "old"),
            "sd_card: the runner says block 8, whose write rule 1 delayed, is old after a loss of"
            " power; that is not the last write the rule met",
        ),
        (
            SdLost(2 * MS, 2, 9, "old"),
            "sd_card: the runner says block 9, whose write rule 2 delayed, is old after a loss of"
            " power; the test gave it as sd_card.delay('write', seconds(0.001))",
        ),
        (
            SdLost(2 * MS, 3, 9, "old"),
            "sd_card: the runner says block 9, whose write rule 3 delayed, is old after a loss of"
            " power; the test gave no rule 3",
        ),
    ],
)
def test_an_sd_lost_that_is_not_what_its_rule_says_fails_the_link(
    card: SdCard, lost: SdLost, error: str
) -> None:
    card.delay("write", ms(1), on_power_loss="old")
    card.delay("write", ms(1))
    link = started(card)
    link.receive(Sync(0))
    link.receive(SdOp(MS, 1, "write", (9, 9), "delay", MS, True))
    link.receive(lost)
    assert link.error == error
    assert card.faulted[0].power_loss is None


@pytest.mark.parametrize(
    ("give", "error", "message"),
    [
        (
            lambda c: c.fail("erase"),
            ValueError,
            "sd_card.fail: op 'erase' is not 'read' or 'write'",
        ),
        (
            lambda c: c.delay("trim", ms(1)),
            ValueError,
            "sd_card.delay: op 'trim' is not 'read', 'write' or 'erase'",
        ),
        (lambda c: c.delay("read", 5), TypeError, "sd_card.delay: by is 5, not a Duration"),
        (
            lambda c: c.observe("trim"),
            ValueError,
            "sd_card.observe: op 'trim' is not 'read', 'write' or 'erase'",
        ),
        (lambda c: c.observe("write", count=0), ValueError, "sd_card.observe: a count of 0"),
        (
            lambda c: c.observe("erase", blocks=2048),
            ValueError,
            "sd_card.observe: blocks range(2048, 2049), and the card has blocks 0 to 2047",
        ),
        (
            lambda c: c.delay("read", Duration(0)),
            ValueError,
            "sd_card.delay: a delay of 0 s; one is 1 ns to 10 s",
        ),
        (
            lambda c: c.delay("write", seconds(10.5)),
            ValueError,
            "sd_card.delay: a delay of 10.5 s; one is 1 ns to 10 s",
        ),
        (
            lambda c: c.delay("write", ms(1), on_power_loss="random"),
            ValueError,
            "sd_card.delay: on_power_loss 'random' is not 'new', 'old' or 'unreadable'",
        ),
        (
            lambda c: c.delay("write", ms(1), on_power_loss=None),
            ValueError,
            "sd_card.delay: on_power_loss None is not 'new', 'old' or 'unreadable'",
        ),
        (
            lambda c: c.delay("read", ms(1), on_power_loss="old"),
            ValueError,
            "sd_card.delay: on_power_loss 'old' is for a write, not 'read'",
        ),
        (
            lambda c: c.delay("erase", ms(1), on_power_loss="unreadable"),
            ValueError,
            "sd_card.delay: on_power_loss 'unreadable' is for a write, not 'erase'",
        ),
        (lambda c: c.fail("read", count=0), ValueError, "sd_card.fail: a count of 0"),
        (lambda c: c.fail("read", count=True), TypeError, "sd_card.fail: count is True"),
        (
            lambda c: c.fail("read", count=2**63),
            ValueError,
            f"sd_card.fail: a count of {2**63}; it is 1 to 2**63 - 1, or None",
        ),
        (
            lambda c: c.fail("read", blocks=2048),
            ValueError,
            "sd_card.fail: blocks range(2048, 2049), and the card has blocks 0 to 2047",
        ),
        (
            lambda c: c.fail("read", blocks=range(10, 5)),
            ValueError,
            "sd_card.fail: blocks range(10, 5) is not a non-empty range of step 1",
        ),
        (
            lambda c: c.fail("read", blocks=range(0, 8, 2)),
            ValueError,
            "is not a non-empty range of step 1",
        ),
        (
            lambda c: c.fail("read", blocks=[1, 2]),
            TypeError,
            "sd_card.fail: blocks is [1, 2], not a block number or a range",
        ),
    ],
)
def test_a_rule_the_card_cannot_take_is_refused_at_the_call(
    card: SdCard, give: object, error: type[Exception], message: str
) -> None:
    with pytest.raises(error, match=re.escape(message)):
        give(card)  # type: ignore[operator]
    assert card.faults == ()


def test_an_empty_slot_or_a_closed_board_takes_no_rule(tmp_path: Path) -> None:
    slot = SdCard(ROUTE, directory=tmp_path)
    with pytest.raises(SourceError, match=r"sd_card\.fail: the slot is empty: insert a card first"):
        slot.fail("read")
    slot.close()
    with pytest.raises(SourceError, match="the board is closed"):
        slot.delay("read", ms(1))


def test_a_run_that_has_ended_takes_no_rule(tmp_path: Path) -> None:
    image = tmp_path / "card.img"
    image.write_bytes(bytes(2 * UNIT))
    ended = [False]
    slot = SdCard(ROUTE, directory=tmp_path, ended=lambda: ended[0])
    slot.insert(image)
    fault = slot.fail("write")
    ended[0] = True
    with pytest.raises(RunEnded, match=r"sd_card\.fail: the run has ended"):
        slot.fail("read")
    with pytest.raises(RunEnded, match=r"sd_card\.delay: the run has ended"):
        slot.delay("read", ms(1))
    with pytest.raises(RunEnded, match=r"sd_card\.observe: the run has ended"):
        slot.observe("read")
    assert slot.faults == (fault,)
    # clearing asks for nothing the run would still have to do
    fault.clear()
    assert not fault.active


def test_rules_and_card_changes_go_out_in_order_and_only_changes_are_acknowledged(
    tmp_path: Path,
) -> None:
    big, small = tmp_path / "big.img", tmp_path / "small.img"
    big.write_bytes(bytes(2 * UNIT))
    small.write_bytes(bytes(UNIT))
    slot = SdCard(ROUTE, directory=tmp_path, now=lambda: MS, started=lambda: True)
    changes = slot.changes
    slot.insert(big)
    link = started(slot)
    link.receive(Sync(0))
    assert link.receive(SdCardAck(MS, str(big))) == []
    assert len(changes) == 1
    fault = slot.fail("write", blocks=2047)
    slot.remove()
    with pytest.raises(SourceError, match="the slot is empty"):
        slot.fail("read")
    slot.insert(small)
    # against the card now in the slot: 1024 blocks
    with pytest.raises(ValueError, match="the card has blocks 0 to 1023"):
        slot.fail("read", blocks=2047)
    later = slot.delay("read", ms(1))
    assert len(slot.not_reached) == 2, "the changes, not the rules"
    assert link.receive(Sync(MS)) == [
        SdFault(MS, 1, "write", "error", None, None, (2047, 2047)),
        SdCardChange(MS, None),
        SdCardChange(MS, str(small)),
        SdFault(MS, 2, "read", "delay", MS, None, None),
        Wait(0, None, None),
    ]
    assert len(slot.not_reached) == 2
    link.receive(SdCardAck(2 * MS, None))
    link.receive(SdCardAck(2 * MS, str(small)))
    assert slot.not_reached == []
    assert link.error is None
    # a rule outlives the card it was given on
    assert fault.active and later.active


def test_an_sd_rule_the_runner_would_refuse_fails_the_link_naming_the_slot() -> None:
    class Slot(Interface):
        @property
        def card_slot(self) -> bool:
            return True

        def inputs(self, now: int) -> list[SdFault]:
            return [SdFault(now, 1, "erase", "error")]

    link = started(Slot("sd_card", None))
    assert link.receive(Sync(0)) == [Stop()]
    assert link.error == (
        "sd_card sent a sd_fault the link cannot carry: sd_fault: an erase cannot fail, only be"
        " delayed"
    )


def test_only_the_card_sends_sd_fault_and_sd_op_needs_a_card(card: SdCard) -> None:
    class Impostor(Interface):
        def inputs(self, now: int) -> list[SdFault]:
            return [SdFault(now, 1, "read", "error")]

    link = started(Impostor("lines", None))
    assert link.receive(Sync(0)) == [Stop()]
    assert link.error == "lines sent sd_fault, and is not the SD card slot"

    link = started()
    link.receive(SdOp(0, 1, "read", (0, 0), "error", None, False))
    assert link.error == "the runner sent sd_op, and no interface is the SD card slot"
    link = started()
    link.receive(SdLost(0, 1, 0, "old"))
    assert link.error == "the runner sent sd_lost, and no interface is the SD card slot"

    with pytest.raises(ValueError, match="one SD card slot, not sd_card, sd_card"):
        BoardLink("esp32-devkitc", [card, card])


@pytest.mark.parametrize(
    ("op", "error"),
    [
        (
            SdOp(MS, 1, "write", (9, 9), "observe", None, True),
            "sd_card: the runner says rule 1 met a write as observe; the test gave it as"
            " sd_card.fail('write')",
        ),
        (
            SdOp(MS, 2, "read", (9, 9), "delay", 2 * MS, False),
            "sd_card: the runner says rule 2 met a read as delay; the test gave it as"
            " sd_card.delay('read', seconds(0.001))",
        ),
        (
            SdOp(MS, 3, "read", (9, 9), "observe", None, False),
            "sd_card: the runner says rule 3 met a read as observe; the test gave it as"
            " sd_card.observe('write')",
        ),
        (
            SdOp(MS, 4, "write", (9, 9), "observe", None, True),
            "sd_card: the runner says rule 4 met a write as observe; the test gave no rule 4",
        ),
    ],
)
def test_an_sd_op_that_is_not_what_its_rule_does_fails_the_link(
    card: SdCard, op: SdOp, error: str
) -> None:
    card.fail("write")
    card.delay("read", ms(1))
    card.observe("write")
    link = started(card)
    link.receive(Sync(0))
    link.receive(op)
    assert link.error == error
    assert card.faulted == ()


def test_the_steps_go_in_the_run_log(card: SdCard, clock: Clock) -> None:
    assert card.log is not None
    clock.now = 2 * MS
    card.fail("read", blocks=range(0, 4)).clear()
    steps = [line for line in card.log.lines() if " test " in line]
    assert steps[-2:] == [
        "  0.002000000 s  test  sd_card.fail('read', blocks=range(0, 4))",
        "  0.002000000 s  test  sd_card.fail('read', blocks=range(0, 4)).clear()",
    ]
