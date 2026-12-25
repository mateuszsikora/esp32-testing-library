"""`board.watch_resets()` on the esp32sim backend, without an emulator: the runner thread of
`test_clock.Run` feeds the backend's link the console, the resets and the deep sleeps a runner
would, and the test waits on the backend's clock from its own thread (issue #392)."""

import re
from collections.abc import Callable, Iterator, Sequence
from typing import Any, cast

import pytest
from test_clock import MS, Run, S

from esp32tl import UnexpectedReset
from esp32tl.backends.clock import HeldClock
from esp32tl.backends.esp32sim import Esp32Sim
from esp32tl.boards import profile
from esp32tl.interfaces import NeverHappened
from esp32tl.interfaces.bluetooth import Bluetooth
from esp32tl.interfaces.board import (
    CONSOLE_BEFORE_RESET,
    DEEPSLEEP_RESET,
    POWERON_RESET,
    RESET_KINDS,
    ResetKind,
    reset_hint,
    warm_reset,
)
from esp32tl.interfaces.wifi import Wifi
from esp32tl.link.protocol import ChipReset, Power, Reset
from esp32tl.link.protocol import Sleep as SleepMessage
from esp32tl.report import RunLog
from esp32tl.units import seconds

SW_CPU_RESET = 12
# The resets of the firmware's own: esp_restart(), and abort(), a panic.
RESTART = (SW_CPU_RESET, 0)
PANIC = (SW_CPU_RESET, reset_hint(4))


class ResetRun(Run):
    """`Run` whose resets carry a hint, `(t, cause, hint)`, and whose boots in `sleeping` go into
    a deep sleep, as the runner says in a `sleep` (5.26), just before the reset that ends them.
    As the runner, it resets the chip at the time of a `chip_reset` and of a `power` that brings
    the supply back (5.5)."""

    def __init__(
        self,
        clock: HeldClock,
        console: Sequence[tuple[int, bytes]],
        resets: Sequence[tuple[int, int, int]],
        sleeping: Sequence[int],
        end: int,
        before_reset: Callable[[], None] | None,
    ) -> None:
        self.sleeping = set(sleeping)
        self.boot = 1
        self.before_reset = before_reset
        super().__init__(console, end, clock=clock, resets=cast(Any, resets))

    def _print(self, until: int) -> None:
        asked = [
            (m.t, m.cause or POWERON_RESET, m.hint or 0)
            if isinstance(m, ChipReset)
            else (m.t, POWERON_RESET, 0)
            for m in self.sent
            if isinstance(m, ChipReset) or (isinstance(m, Power) and m.on)
        ]
        self.sent = [m for m in self.sent if not isinstance(m, ChipReset | Power)]
        self.resets = sorted([*self.resets, *cast(Any, asked)], key=lambda reset: reset[0])
        super()._print(until)

    def _reset(self) -> None:
        t, cause, hint = cast(tuple[int, int, int], self.resets.pop(0))
        if self.before_reset is not None:
            self.before_reset()
        if self.boot in self.sleeping:
            self.link.receive(SleepMessage(t, t - MS, t - MS, ("timer",)))
        self.seq += 1
        self.boot += 1
        self.link.receive(Reset(self.seq, t, cause, hint))


class Watched:
    """An `Esp32Sim` past power-on with only what its waits, its resets and its supply read, on
    the link of a `ResetRun`. `stop` ends the run."""

    def __init__(self) -> None:
        self.runs: list[ResetRun] = []

    def __call__(
        self,
        console: Sequence[tuple[int, bytes]] = (),
        resets: Sequence[tuple[int, int, int]] = (),
        sleeping: Sequence[int] = (),
        *,
        end: int = 3600 * S,
        before_reset: Callable[[], None] | None = None,
    ) -> Esp32Sim:
        board = Esp32Sim.__new__(Esp32Sim)
        board.profile = profile("esp32-devkitc")
        board._hold = HeldClock()
        board.process = cast(Any, object())
        board._supply = True
        board._uarts = {}
        board._i2c = {}
        board._wifi = Wifi(now=lambda: 0)
        board._bluetooth = Bluetooth()
        board.log = RunLog()
        board._asked_reset = None
        board._asked_resets = []
        board._watching = None
        board._boot_lines = [0]
        run = ResetRun(board._hold, console, resets, sleeping, end, before_reset)
        # The runner holds its first turn until the test waits: no reset has come yet.
        run.link.on_reset = board._reset
        board.link = run.link
        board.console_lines = run.console_lines
        board.console_output = run.console_output
        self.runs.append(run)
        return board

    def stop(self) -> None:
        for run in self.runs:
            run.clock.stop()
            run.runner.join(5)


@pytest.fixture
def watched() -> Iterator[Watched]:
    made = Watched()
    try:
        yield made
    finally:
        made.stop()


def panicking(watched: Watched) -> Esp32Sim:
    """A board whose firmware prints a panic's lines and panics at 1.05 s: boot 2, which prints
    a line of its own at 1.2 s."""
    return watched(
        console=[
            (500 * MS, b"edit mode\n"),
            (1000 * MS, b"abort() was called at PC 0x400d1234 on core 0\n"),
            (1010 * MS, b"Rebooting...\n"),
            (1200 * MS, b"edit mode expired\n"),
        ],
        resets=[(1050 * MS, *PANIC)],
    )


def test_a_reset_ends_the_wait_at_its_turn_before_the_condition_is_asked(
    watched: Watched,
) -> None:
    board = panicking(watched)
    board.watch_resets()
    asked: list[int] = []

    def rebooted() -> bool:
        # true once the reboot is in: it must not hide the reset
        asked.append(board.now.ns)
        return len(board.boots) > 1

    with pytest.raises(UnexpectedReset) as raised:
        board.wait_until(rebooted, within=seconds(5))
    # asked at every turn before the reset, and not at the first turn after it, at 1.1 s
    assert asked == [i * 100 * MS for i in range(11)]
    assert board.now.ns == 1100 * MS
    error = raised.value
    assert isinstance(error, AssertionError)
    assert (error.boot.number, error.boot.cause, error.boot.idf_reason) == (
        2,
        SW_CPU_RESET,
        "ESP_RST_PANIC",
    )
    assert error.waiting == "the wait up to 5 s for the condition " + (
        "test_a_reset_ends_the_wait_at_its_turn_before_the_condition_is_asked.<locals>.rebooted"
    )
    assert [line.text for line in error.console] == [
        "edit mode",
        "abort() was called at PC 0x400d1234 on core 0",
        "Rebooting...",
    ]
    assert str(error) == (
        "boot 2 at 1.05 s is SW_CPU_RESET, ESP_RST_PANIC: a reset the firmware caused, which"
        f" board.watch_resets() does not allow; it interrupted {error.waiting}. The console"
        " before it:\n"
        "  0.500000000 s  edit mode\n"
        "  1.000000000 s  abort() was called at PC 0x400d1234 on core 0\n"
        "  1.010000000 s  Rebooting..."
    )
    log = "\n".join(board.log.lines())
    assert "board.watch_resets()" in log
    assert f"boot 2: not allowed by board.watch_resets(); {error.waiting} ends" in log
    # raised once: the next wait goes on, and the teardown has nothing left
    board.wait(seconds(1))
    assert board._unexpected_reset_at_teardown() is None


def test_a_console_wait_is_interrupted_and_its_cursor_does_not_move(watched: Watched) -> None:
    board = panicking(watched)
    next_boot = board.next_boot()
    next_sleep = board.next_sleep()
    board.watch_resets()
    with pytest.raises(UnexpectedReset) as raised:
        board.console.expect_exact("edit mode expired", timeout=65)
    assert raised.value.waiting == "the wait up to 65 s for 'edit mode expired' on the console"
    assert "it interrupted the wait up to 65 s for 'edit mode expired' on the console" in str(
        raised.value
    )
    # the console's cursor is where it was: what boot 1 printed is still ahead of it
    board.console.expect_exact("edit mode", timeout=0)
    board.console.expect_exact("abort() was called", timeout=0)
    # the conditions armed before the reset still find what came after them
    boot = next_boot()
    assert boot is not None and boot.number == 2
    assert next_sleep() is None
    board.console.expect_exact("edit mode expired", timeout=1)


def test_without_watching_nothing_changes(watched: Watched) -> None:
    board = panicking(watched)
    boot = board.wait_until(board.next_boot(), within=seconds(5))
    assert boot.number == 2
    board.console.expect_exact("edit mode expired", timeout=65)
    assert board._unexpected_reset_at_teardown() is None
    assert "watch_resets" not in "\n".join(board.log.lines())


def test_a_wait_that_runs_out_gives_never_happened_without_a_reset(watched: Watched) -> None:
    board = watched()
    board.watch_resets()
    with pytest.raises(NeverHappened):
        board.console.expect_exact("never", timeout=1)


@pytest.mark.parametrize("kind", RESET_KINDS)
def test_a_reset_the_test_asks_for_is_expected(watched: Watched, kind: ResetKind) -> None:
    warm = warm_reset(kind)
    cause, hint = (POWERON_RESET, 0) if warm is None else (warm.cause, warm.hint)
    # the firmware restarts itself after the test's reset
    board = watched(resets=[(1500 * MS, *RESTART)])
    board.watch_resets()
    board.wait(seconds(1))
    board.reset(kind=kind)
    board.wait(seconds(0.4))
    assert [(boot.cause, boot.idf_reason) for boot in board.boots][1:] == [
        (cause, "ESP_RST_POWERON" if warm is None else warm.idf_reason)
    ]
    assert hint == board.link.resets[0].hint
    # the asked reset is used: the firmware's own restart after it is not
    with pytest.raises(UnexpectedReset) as raised:
        board.wait(seconds(1))
    assert raised.value.boot.number == 3
    assert raised.value.waiting == "board.wait(1 s)"


def test_a_power_cycle_is_expected(watched: Watched) -> None:
    board = watched()
    board.watch_resets()
    board.wait(seconds(1))
    board.power_off()
    board.wait(seconds(1))
    board.power_on()
    board.wait(seconds(1))
    assert [boot.cause for boot in board.boots] == [POWERON_RESET, POWERON_RESET]


def test_a_wake_after_a_recorded_deep_sleep_is_expected(watched: Watched) -> None:
    board = watched(resets=[(2 * S, DEEPSLEEP_RESET, 0)], sleeping=[1])
    board.watch_resets()
    boot = board.wait_for_wake(within=seconds(5))
    assert boot.number == 2 and len(board.sleeps) == 1


def test_a_wake_without_a_recorded_sleep_is_unexpected(watched: Watched) -> None:
    board = watched(resets=[(2 * S, DEEPSLEEP_RESET, 0)])
    board.watch_resets()
    with pytest.raises(UnexpectedReset) as raised:
        board.wait(seconds(5))
    assert str(raised.value).startswith(
        "boot 2 at 2 s is DEEPSLEEP_RESET, ESP_RST_DEEPSLEEP: a reset the firmware caused"
    )
    assert str(raised.value).endswith(
        "it interrupted board.wait(5 s). Boot 1 printed no line on the console before it."
    )


@pytest.mark.parametrize("name", ["esp32-s3-devkitc", "esp32-c3-devkitm", "esp32-c6-devkitc"])
def test_a_wake_is_told_by_the_recorded_sleep_on_the_s3_c3_and_c6_too(
    watched: Watched, name: str
) -> None:
    # the runner reports the S3's, C3's and C6's sleeps as the classic chip's (#229, G1): a wake
    # after one is expected, and one without it is not
    board = watched(resets=[(2 * S, DEEPSLEEP_RESET, 0)], sleeping=[1])
    board.profile = profile(name)
    board.watch_resets()
    boot = board.wait_for_wake(within=seconds(5))
    assert boot.number == 2 and len(board.sleeps) == 1
    unreported = watched(resets=[(2 * S, DEEPSLEEP_RESET, 0)])
    unreported.profile = profile(name)
    unreported.watch_resets()
    with pytest.raises(UnexpectedReset):
        unreported.wait(seconds(5))


def test_wait_for_wake_raises_unexpected_reset_for_a_panic(watched: Watched) -> None:
    board = watched(resets=[(2 * S, *PANIC)], sleeping=[])
    board.watch_resets()
    with pytest.raises(UnexpectedReset) as raised:
        board.wait_for_wake(within=seconds(5))
    assert raised.value.waiting == "the wait up to 5 s for a wake from deep sleep"
    # allowed, it is the AssertionError of a boot that is no wake, as without watching
    board = watched(resets=[(2 * S, *PANIC)], sleeping=[])
    board.watch_resets(allow=["ESP_RST_PANIC"])
    with pytest.raises(AssertionError, match="not a wake from deep sleep") as other:
        board.wait_for_wake(within=seconds(5))
    assert not isinstance(other.value, UnexpectedReset)


@pytest.mark.parametrize("name", ["ESP_RST_PANIC", "SW_CPU_RESET"])
def test_allow_names_the_idf_reason_or_the_rom_s(watched: Watched, name: str) -> None:
    board = panicking(watched)
    board.watch_resets(allow=[name])
    board.console.expect_exact("edit mode expired", timeout=65)
    assert f"board.watch_resets(allow=[{name!r}])" in "\n".join(board.log.lines())


def test_allow_another_reason_does_not_allow_this_one(watched: Watched) -> None:
    board = panicking(watched)
    board.watch_resets(allow=["ESP_RST_SW", "ESP_RST_TASK_WDT"])
    with pytest.raises(UnexpectedReset):
        board.console.expect_exact("edit mode expired", timeout=65)


def test_watching_again_replaces_allow(watched: Watched) -> None:
    board = watched(resets=[(1 * S, *RESTART), (2 * S, *PANIC)])
    board.watch_resets(allow=["ESP_RST_SW"])
    board.wait(seconds(1.5))
    board.watch_resets(allow=["ESP_RST_PANIC"])
    board.wait(seconds(1))
    board.watch_resets()
    assert len(board.boots) == 3


def test_an_unknown_reason_is_a_value_error(watched: Watched) -> None:
    board = watched()
    with pytest.raises(ValueError) as raised:
        board.watch_resets(allow=["ESP_RST_SW", "ESP_RST_FOO"])
    assert str(raised.value) == (
        "board.watch_resets: 'ESP_RST_FOO' is not a reset reason; allow takes esp_reset_reason()"
        " names, as ESP_RST_SW, or the ROM's, as SW_CPU_RESET"
    )
    assert board._watching is None


@pytest.mark.parametrize("allow", ["ESP_RST_SW", b"ESP_RST_SW", 12, [12]])
def test_allow_that_is_no_list_of_names_is_a_type_error(watched: Watched, allow: object) -> None:
    board = watched()
    with pytest.raises(TypeError, match=re.escape("board.watch_resets: ")):
        board.watch_resets(allow=cast(Any, allow))


def deliver(board: Esp32Sim, t: int, cause: int, hint: int) -> None:
    """A reset the link brings in a turn no wait of the test's sees: as after the test's last
    wait. The link appends it, then tells the board."""
    message = Reset(len(board.link.resets) + 1, t, cause, hint)
    board.link.resets.append(message)
    board._reset(message)


def test_stop_watching_drops_the_reset_no_wait_raised(watched: Watched) -> None:
    board = watched(resets=[(3 * S, *PANIC)])
    board.watch_resets()
    deliver(board, 0, *RESTART)
    board.stop_watching_resets()
    board.wait(seconds(5))
    assert board._unexpected_reset_at_teardown() is None
    assert "board.stop_watching_resets()" in "\n".join(board.log.lines())


def test_a_reset_no_wait_raised_is_for_the_teardown(watched: Watched) -> None:
    board = watched()
    board.watch_resets()
    deliver(board, 0, *RESTART)
    error = board._unexpected_reset_at_teardown()
    assert isinstance(error, UnexpectedReset)
    assert error.waiting is None
    assert str(error) == (
        "boot 2 at 0 s is SW_CPU_RESET, ESP_RST_SW: a reset the firmware caused, which"
        " board.watch_resets() does not allow; no wait of the test's raised it before the test"
        " ended. Boot 1 printed no line on the console before it."
    )
    assert "boot 2: not allowed by board.watch_resets(); the test ends" in "\n".join(
        board.log.lines()
    )
    # once
    assert board._unexpected_reset_at_teardown() is None


def test_the_console_is_the_last_lines_of_the_boot_that_reset(watched: Watched) -> None:
    many = [(i * MS, f"line {i}\n".encode()) for i in range(1, 41)]
    board = watched(
        console=[(10 * MS, b"boot 1\n"), (200 * MS, b"boot 2\n"), *[(S + t, d) for t, d in many]],
        resets=[(100 * MS, *RESTART), (2 * S, *PANIC), (3 * S, *PANIC)],
    )
    board.watch_resets(allow=["ESP_RST_SW"])
    with pytest.raises(UnexpectedReset) as raised:
        board.wait(seconds(2.5))
    assert len(raised.value.console) == CONSOLE_BEFORE_RESET == 30
    assert [line.text for line in raised.value.console] == [f"line {i}" for i in range(11, 41)]
    # boot 3 printed nothing: none of boot 2's lines are its
    with pytest.raises(UnexpectedReset) as again:
        board.wait(seconds(5))
    assert again.value.boot.number == 4 and again.value.console == ()
    assert board.console.lines()[0].text == "boot 1"
    # boot 1's lines are not boot 2's: the second boot printed one line before its panic
    board = watched(
        console=[(10 * MS, b"boot 1\n"), (200 * MS, b"boot 2\n")],
        resets=[(100 * MS, *RESTART), (2 * S, *PANIC)],
    )
    board.watch_resets(allow=["ESP_RST_SW"])
    with pytest.raises(UnexpectedReset) as only:
        board.wait(seconds(5))
    assert [line.text for line in only.value.console] == ["boot 2"]


# The `board` fixture with a backend that stands for esp32sim's: what the fixture calls of it.
FAKE_BACKEND = """
import pytest
import esp32tl.pytest_plugin as plugin
from esp32tl import Boot, UnexpectedReset
from esp32tl.units import Duration

class FakeSim:
    name = "esp32sim"
    report_section = "esp32sim"
    report_property = "esp32sim"
    started = True
    guest_instructions = None

    def __init__(self, *args, **kwargs):
        self.watching = None
        self.pending = False

    def watch_resets(self, *, allow=()):
        self.watching = tuple(allow)

    def close(self):
        pass

    def set_up(self):
        return []

    def report(self, run=False):
        return "the report"

    def properties(self):
        return {}

    def _unexpected_reset_at_teardown(self):
        if not self.pending:
            return None
        self.pending = False
        boot = Boot(2, Duration(10**9), 12, idf_reason="ESP_RST_SW")
        return UnexpectedReset(boot, [])

@pytest.fixture(autouse=True)
def fake_backend(monkeypatch):
    monkeypatch.setattr(plugin, "Esp32Sim", FakeSim)
"""

TESTS = """
def test_watching(board):
    assert board.watching == WATCHING

def test_pending(board):
    board.pending = True

def test_failed_already(board):
    board.pending = True
    assert False, "the test's own failure"
"""


@pytest.mark.parametrize(("ini", "watching"), [("", None), ("true", ()), ("FALSE", None)])
def test_the_ini_option_watches_for_every_test_that_uses_board(
    pytester: pytest.Pytester, ini: str, watching: tuple[str, ...] | None
) -> None:
    pytester.makeconftest(FAKE_BACKEND)
    pytester.makepyfile(TESTS.replace("WATCHING", repr(watching)))
    if ini:
        pytester.makeini(f"[pytest]\nesp32tl_watch_resets = {ini}\n")
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    # the reset no wait raised fails the test at teardown; a test that failed has its own error
    result.assert_outcomes(passed=2, failed=1, errors=1)
    result.stdout.fnmatch_lines(
        [
            "*ERROR at teardown of test_pending*",
            "E*UnexpectedReset: boot 2 at 1 s is SW_CPU_RESET, ESP_RST_SW: a reset the firmware"
            " caused, which board.watch_resets() does not allow; no wait of the test's raised it"
            " before the test ended. Boot 1 printed no line on the console before it.",
        ]
    )
    assert "ERROR at teardown of test_failed_already" not in result.stdout.str()


@pytest.mark.parametrize("value", ["yes", "1", "on"])
def test_another_value_of_the_ini_option_is_a_usage_error(
    pytester: pytest.Pytester, value: str
) -> None:
    pytester.makeini(f"[pytest]\nesp32tl_watch_resets = {value}\n")
    pytester.makepyfile("def test_nothing(): pass")
    result = pytester.runpytest_subprocess()
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines([f"*esp32tl_watch_resets must be true or false, not {value!r}"])


def test_the_reset_comes_before_a_handler_s_error_of_the_same_turn(watched: Watched) -> None:
    clock: list[HeldClock] = []
    board = watched(
        resets=[(1 * S, *PANIC)],
        # in the link's thread, before the reset: a handler of the test's raised
        before_reset=lambda: clock[0].fail(RuntimeError("the handler failed")),
    )
    clock.append(board._hold)
    board.watch_resets()
    with pytest.raises(UnexpectedReset):
        board.wait(seconds(2))
    # the handler's error is the next wait's
    with pytest.raises(RuntimeError, match="the handler failed"):
        board.wait(seconds(1))


def test_a_run_that_ends_after_the_reset_gives_unexpected_reset(watched: Watched) -> None:
    board = watched(resets=[(1 * S, *PANIC)], end=2 * S)
    board.watch_resets()
    # no turn between the reset and the run's end at 2 s: the wait leaves on the end
    with pytest.raises(UnexpectedReset) as raised:
        board.wait(seconds(5))
    assert raised.value.boot.number == 2 and board._hold.ended
    assert board._unexpected_reset_at_teardown() is None
