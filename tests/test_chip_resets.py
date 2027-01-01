"""A model on a UART is told each reset of the chip, `chip_reset(at, boot)` (issue #443): first on
`Uart`, a `BoardLink` and the backend's `_reset` alone, then on the emulator with
firmware/reset_reasons, which resets itself through `esp_restart()`, two panics and a wake from deep
sleep, firmware/timer_wake, which wakes twice, and firmware/gpio_echo, which drives a line. None of
them reads the part's UART: what the part sends there is in the route's tap. firmware/modem_at does
read it, and shows which boot gets an answer that was pending at a reset. Needs `make firmware`
(reset_reasons, timer_wake, gpio_echo, modem_at) for the tests that take `board`."""

from collections.abc import Callable, Iterable
from pathlib import Path

import pytest
from test_bluetooth_guest import backend_with
from test_uart_model import HELLO, Silent, Wrapped, aux

from esp32tl import Board, Boot
from esp32tl.interfaces.bluetooth import Bluetooth
from esp32tl.interfaces.board import DEEPSLEEP_RESET, POWERON_RESET, ResetKind
from esp32tl.interfaces.uart import Source, Supplied, Uart
from esp32tl.link.boardlink import BoardLink, LinkError
from esp32tl.link.protocol import Reset, Stop, Sync, UartRx, UartTx, Wait
from esp32tl.sources.model import ReactiveModel, Timed, in_nanoseconds
from esp32tl.units import Duration, ms, seconds

SW_CPU_RESET = 12
BANNER = b"\r\nPART READY\r\n"
# How long after a reset the part says its banner: within the boots of reset_reasons, tens of
# milliseconds long, so that each boot's banner comes in that boot.
STARTS_IN = ms(5)
# How long a slow part takes to answer: longer than modem_at takes from a reset to its first
# command, so that an answer to the boot before finds the next one listening.
SLOW = ms(500)
OK = b"\r\nOK\r\n"


class Part(ReactiveModel):
    """A part that starts again with the chip: `BANNER`, `STARTS_IN` after each reset while it has
    power. `told` is every `supply` and `chip_reset` call, in order, and `resets` the latter's
    arguments."""

    answer_after: Duration | None = STARTS_IN

    def __init__(self) -> None:
        self.told: list[str] = []
        self.resets: list[tuple[Duration, Boot]] = []
        self._powered = True
        self._banner_at: Duration | None = None

    def receive(self, at: Duration, data: bytes) -> Iterable[Timed]:
        return ()

    def supply(self, on: bool) -> None:
        self.told.append(f"supply({on})")
        self._powered = on
        self._banner_at = None

    def chip_reset(self, at: Duration, boot: Boot) -> None:
        self.told.append("chip_reset")
        self.resets.append((at, boot))
        if self._powered:
            self._banner_at = at + STARTS_IN

    def poll(self, now: Duration) -> Iterable[Timed]:
        if self._banner_at is None or now < self._banner_at:
            return ()
        at, self._banner_at = self._banner_at, None
        return [(at, BANNER)]

    def quiet_until(self) -> Duration | None:
        return self._banner_at


class InNs(Silent):
    """A source in nanoseconds that is told the resets."""

    def __init__(self) -> None:
        self.resets: list[tuple[int, Boot]] = []

    def chip_reset(self, t: int, boot: Boot) -> None:
        self.resets.append((t, boot))


class NotAMethod(Silent):
    """A source in nanoseconds whose `chip_reset` cannot be called."""

    chip_reset = 0


class PartWithNoMethod(Part):
    """A `Model` whose `chip_reset` cannot be called."""

    chip_reset = 0  # type: ignore[assignment]


class Early(Part):
    """Says its banner a nanosecond sooner than its latency allows."""

    def poll(self, now: Duration) -> Iterable[Timed]:
        return [(at - Duration(1), data) for at, data in super().poll(now)]


class AnswersNothing(Part):
    """Says it answers nothing, and sends a banner after a reset all the same."""

    answer_after = None


class OnALine(Part):
    """Reads the firmware's PWRKEY: `at_reset` in each `chip_reset`, and `polled` the levels its
    `poll` has seen since the last one, each change once."""

    answer_after = ms(1)

    def __init__(self, board: Board) -> None:
        super().__init__()
        self.board = board
        self.at_reset: list[int | None] = []
        self.polled: list[int | None] = []

    def chip_reset(self, at: Duration, boot: Boot) -> None:
        self.at_reset.append(self.board.lines.level("modem.pwrkey"))
        self.polled = []

    def poll(self, now: Duration) -> Iterable[Timed]:
        level = self.board.lines.level("modem.pwrkey")
        if self.polled[-1:] != [level]:
            self.polled.append(level)
        return ()


class Slow(ReactiveModel):
    """Answers each line `SLOW` after it, and returns the answer from `receive` at once. `due` is
    the instant of every answer it has promised."""

    answer_after = ms(1)

    def __init__(self) -> None:
        self.due: list[Duration] = []
        self._heard = b""

    def receive(self, at: Duration, data: bytes) -> Iterable[Timed]:
        self._heard += data
        *lines, self._heard = self._heard.split(b"\r\n")
        answers = [(at + SLOW, OK) for _ in lines]
        self.due += [due for due, _ in answers]
        return answers


class Forgets(Slow):
    """The same part, which forgets its pending answers when the chip resets: it keeps each until
    it is due, and returns it from `poll`."""

    def __init__(self) -> None:
        super().__init__()
        self._pending: list[Timed] = []

    def receive(self, at: Duration, data: bytes) -> Iterable[Timed]:
        self._pending += super().receive(at, data)
        return []

    def chip_reset(self, at: Duration, boot: Boot) -> None:
        self._pending.clear()
        self._heard = b""

    def quiet_until(self) -> Duration | None:
        return self._pending[0][0] if self._pending else None

    def poll(self, now: Duration) -> Iterable[Timed]:
        due = [answer for answer in self._pending if answer[0] <= now]
        del self._pending[: len(due)]
        return due


class Raises(Part):
    def chip_reset(self, at: Duration, boot: Boot) -> None:
        raise ValueError(f"boot {boot.number}")


BOOT = Boot(2, ms(40), SW_CPU_RESET, idf_reason="ESP_RST_SW")


def test_the_adapter_has_chip_reset_only_when_the_model_has_it() -> None:
    part = Part()
    adapter = in_nanoseconds(part, "uart.aux", LinkError)
    chip_reset = getattr(adapter, "chip_reset", None)
    assert callable(chip_reset) and isinstance(adapter, Supplied)
    chip_reset(BOOT.at.ns, BOOT)
    [(at, boot)] = part.resets
    assert at == ms(40) and boot is BOOT

    class Without(ReactiveModel):
        answer_after = ms(1)

        def receive(self, at: Duration, data: bytes) -> Iterable[Timed]:
            return ()

    assert not hasattr(in_nanoseconds(Without(), "uart.aux", LinkError), "chip_reset")


def test_a_source_in_nanoseconds_is_told_in_nanoseconds(tmp_path: Path) -> None:
    uart, _ = aux(tmp_path)
    source = uart.model(InNs())
    uart.chip_reset(BOOT.at.ns, BOOT)
    [(t, boot)] = source.resets
    assert t == 40_000_000 and isinstance(t, int) and boot is BOOT


def test_a_source_in_nanoseconds_behind_a_proxy_is_told(tmp_path: Path) -> None:
    uart, _ = aux(tmp_path)
    source = InNs()
    uart.model(Wrapped(source))  # type: ignore[type-var]
    link = reset_at(uart, BOOT.at.ns)
    assert source.resets == [(40_000_000, BOOT)] and link.error is None


@pytest.mark.parametrize(
    "give", [None, Silent, lambda: Wrapped(Silent()), NotAMethod, PartWithNoMethod]
)
def test_a_route_without_the_method_takes_a_reset_in_silence(
    tmp_path: Path, give: Callable[[], Source] | None
) -> None:
    uart, _ = aux(tmp_path)
    if give is not None:
        uart.model(give())
    uart.chip_reset(BOOT.at.ns, BOOT)


def linked(uart: Uart) -> BoardLink:
    """A link with `uart`, past its turn at 0, whose resets go to the backend's `_reset`, which
    tells the route."""
    backend = backend_with(Bluetooth(chip="esp32"))
    backend._uarts = {uart.name: uart}
    link = backend.link = BoardLink("aux-uart", [uart], on_reset=backend._reset)
    link.receive(HELLO)
    link.receive(Sync(0))
    return link


def reset_at(uart: Uart, t: int) -> BoardLink:
    """`linked(uart)`, on which the chip has reset at `t`."""
    link = linked(uart)
    assert link.receive(Reset(1, t, SW_CPU_RESET, 0)) == []
    return link


def test_the_part_s_banner_goes_in_from_its_latency_after_the_reset_on(tmp_path: Path) -> None:
    uart, _ = aux(tmp_path)
    part = uart.model(Part())
    t = ms(40).ns
    link = reset_at(uart, t)
    assert part.resets == [(Duration(t), BOOT)] and part.resets[0][1].idf_reason == "ESP_RST_SW"
    # A turn the runner takes sooner, for another route's event: the banner is not due, and the
    # wait says when it is.
    assert link.receive(Sync(t)) == [Wait(1, t + STARTS_IN.ns, STARTS_IN.ns)]
    # The turn that wait asks for, the part's latency after the reset: a banner stamped there is on
    # time.
    at = t + STARTS_IN.ns
    assert link.receive(Sync(at)) == [UartRx(at, 27, 115200, BANNER), Wait(1, None, STARTS_IN.ns)]
    assert link.error is None


def test_a_banner_sooner_than_the_latency_after_the_reset_fails_the_run(tmp_path: Path) -> None:
    uart, _ = aux(tmp_path)
    uart.model(Early())
    t = ms(40).ns
    link = reset_at(uart, t)
    assert link.receive(Sync(t + STARTS_IN.ns)) == [Stop()]
    assert link.error == (
        "uart.aux sent bytes stamped 0.044999999 s in the turn at 0.045 s: it answered sooner than"
        " its latency, or sent past its quiet_until"
    )


def test_a_part_with_no_latency_gets_its_turn_whenever_the_next_one_is(tmp_path: Path) -> None:
    uart, _ = aux(tmp_path)
    uart.model(AnswersNothing())
    t = ms(40).ns
    link = reset_at(uart, t)
    assert link.receive(Sync(seconds(1).ns)) == [Stop()]
    assert link.error == (
        "uart.aux sent bytes stamped 0.045 s in the turn at 1 s: it answered sooner than its"
        " latency, or sent past its quiet_until"
    )


def test_what_chip_reset_raises_fails_the_run_with_the_route_s_name(tmp_path: Path) -> None:
    uart, _ = aux(tmp_path)
    uart.model(Raises())
    link = reset_at(uart, ms(40).ns)
    assert link.error == "uart.aux.chip_reset raised ValueError: boot 2"


def asked_at(uart: Uart, t: int) -> BoardLink:
    """`linked(uart)`, on which the firmware has sent the part a line at `t`."""
    link = linked(uart)
    assert link.receive(UartTx(1, t, 1, (26,), 115200, b"AT\r\n")) == []
    return link


@pytest.mark.parametrize("turn_between", [False, True])
def test_an_answer_returned_before_a_reset_goes_in_after_it(
    tmp_path: Path, turn_between: bool
) -> None:
    uart, _ = aux(tmp_path)
    uart.model(Slow())
    asked, reset = ms(39).ns, ms(40).ns
    link = asked_at(uart, asked)
    answer = UartRx(asked + SLOW.ns, 27, 115200, OK)
    sent = link.receive(Sync(reset)) if turn_between else []
    assert link.receive(Reset(2, reset, SW_CPU_RESET, 0)) == []
    sent += link.receive(Sync(reset + ms(1).ns))
    assert [message for message in sent if isinstance(message, UartRx)] == [answer]
    assert link.error is None


@pytest.mark.parametrize("before_due", [0, 1, ms(1).ns, SLOW.ns - 1])
def test_an_answer_kept_until_it_is_due_is_dropped_by_a_reset(
    tmp_path: Path, before_due: int
) -> None:
    uart, _ = aux(tmp_path)
    uart.model(Forgets())
    asked = ms(39).ns
    due = asked + SLOW.ns
    link = asked_at(uart, asked)
    # A turn before the reset, whichever it is: the wait says when the answer is due.
    assert link.receive(Sync(asked)) == [Wait(1, due, ms(1).ns)]
    reset = due - before_due
    assert link.receive(Reset(2, reset, SW_CPU_RESET, 0)) == []
    assert link.receive(Sync(reset + ms(1).ns)) == [Wait(2, None, ms(1).ns)]
    assert link.error is None


def test_an_answer_kept_until_it_is_due_goes_in_then_without_a_reset(tmp_path: Path) -> None:
    uart, _ = aux(tmp_path)
    uart.model(Forgets())
    asked = ms(39).ns
    due = asked + SLOW.ns
    link = asked_at(uart, asked)
    assert link.receive(Sync(asked + ms(1).ns)) == [Wait(1, due, ms(1).ns)]
    assert link.receive(Sync(due)) == [
        UartRx(due, 27, 115200, OK),
        Wait(1, None, ms(1).ns),
    ]
    assert link.error is None


def check_told_of_each_boot(part: Part, board: Board) -> None:
    """One call for each of `board.boots` after the first, with its instant, number and cause and
    what ESP-IDF calls it."""
    told = [(at, boot.number, boot.at, boot.cause, boot.idf_reason) for at, boot in part.resets]
    assert told == [
        (boot.at, boot.number, boot.at, boot.cause, boot.idf_reason) for boot in board.boots[1:]
    ]


def check_banners(events: Iterable[tuple[int, str, bytes]], resets: list[Duration]) -> None:
    """The part said its banner `STARTS_IN` after each of `resets`, and nothing else."""
    sent = [(t, data) for t, direction, data in events if direction == "in"]
    assert sent == [((at + STARTS_IN).ns, BANNER) for at in resets]


@pytest.mark.app_path("../firmware/reset_reasons")
@pytest.mark.board_profile(path="boards/aux-uart.toml")
def test_a_part_hears_each_reset_the_firmware_causes_and_says_its_banner(
    board: Board, tmp_path: Path
) -> None:
    uart = board.uart("aux")
    part = uart.model(Part())
    tap = uart.tap(tmp_path / "aux.jsonl")
    board.power_on()
    board.console.expect_exact("reset_reasons: done", timeout=seconds(5))
    board.wait(STARTS_IN)
    assert [boot.idf_reason for _, boot in part.resets] == [
        "ESP_RST_SW",
        "ESP_RST_PANIC",
        "ESP_RST_TASK_WDT",
        "ESP_RST_DEEPSLEEP",
    ]
    check_told_of_each_boot(part, board)
    check_banners(tap.events, [boot.at for boot in board.boots[1:]])
    assert part.told == ["chip_reset"] * 4


@pytest.mark.app_path("../firmware/reset_reasons")
@pytest.mark.board_profile(path="boards/aux-uart.toml")
@pytest.mark.parametrize("kind", ["en", "rtc_wdt", "brownout"])
def test_a_part_hears_the_test_s_reset(board: Board, kind: ResetKind) -> None:
    part = board.uart("aux").model(Part())
    board.power_on()
    board.console.expect_exact("reset_reasons: done", timeout=seconds(5))
    before, at = len(part.resets), board.now
    board.reset(kind=kind)
    assert len(part.resets) == before, "the reset comes with the test's next wait"
    board.wait(ms(1))
    assert len(part.resets) == before + 1 and part.resets[-1][0] == at
    check_told_of_each_boot(part, board)


@pytest.mark.app_path("../firmware/reset_reasons")
@pytest.mark.board_profile(path="boards/aux-uart.toml")
def test_the_power_on_reset_comes_after_the_supply(board: Board, tmp_path: Path) -> None:
    uart = board.uart("aux")
    part = uart.model(Part())
    tap = uart.tap(tmp_path / "aux.jsonl")
    board.power_on()
    board.console.expect_exact("reset_reasons: done", timeout=seconds(5))
    board.wait(STARTS_IN)
    before = len(part.resets)
    part.told.clear()
    board.power_off()
    board.wait(seconds(1))
    assert part.told == ["supply(False)"]
    on = board.now
    board.power_on()
    # Past the turn at which the banner is due, which the part is asked in once the test waits on.
    board.wait(2 * STARTS_IN)
    assert part.told == ["supply(False)", "supply(True)", "chip_reset"]
    at, boot = part.resets[before]
    assert at == on and (boot.cause, boot.idf_reason) == (POWERON_RESET, "ESP_RST_POWERON")
    check_told_of_each_boot(part, board)
    check_banners(tap.events, [boot.at for boot in board.boots[1:]])


@pytest.mark.app_path("../firmware/reset_reasons")
@pytest.mark.board_profile(path="boards/aux-uart.toml")
def test_a_reset_at_the_instant_the_supply_goes_off_comes_after_it(board: Board) -> None:
    part = board.uart("aux").model(Part())
    board.power_on()
    board.console.expect_exact("reset_reasons: done", timeout=seconds(5))
    part.told.clear()
    board.reset()
    board.power_off()
    board.wait(seconds(1))
    assert part.told == ["supply(False)", "chip_reset"]
    check_told_of_each_boot(part, board)


@pytest.mark.app_path("../firmware/timer_wake")
@pytest.mark.board_profile(path="boards/aux-uart.toml")
def test_a_part_hears_each_wake_from_deep_sleep(board: Board) -> None:
    part = board.uart("aux").model(Part())
    board.power_on()
    for _ in range(2):
        board.wait_for_wake(within=seconds(3))
    board.console.expect_exact("timer_wake: done", timeout=seconds(1))
    assert [boot.cause for _, boot in part.resets] == [DEEPSLEEP_RESET, DEEPSLEEP_RESET]
    check_told_of_each_boot(part, board)


@pytest.mark.app_path("../firmware/gpio_echo")
@pytest.mark.board_profile("lilygo-t-a7670g-r2")
def test_a_line_s_level_is_the_ended_boot_s_in_chip_reset_and_the_new_one_s_in_poll(
    board: Board,
) -> None:
    part = board.uart("gnss").model(OnALine(board))
    # gpio_echo drives PWRKEY to RI's level, some 45 ms into each boot.
    board.lines.drive("modem.ri", 1)
    board.power_on()
    board.wait(ms(100))
    for kind in ("panic", "en"):
        board.reset(kind=kind)
        board.wait(ms(100))
        assert part.at_reset.pop() == 1 and part.polled == [None, 1], kind
    # The chip lets go of its pins as the supply goes off, before the reset that follows.
    board.power_off()
    board.wait(ms(100))
    board.power_on()
    board.wait(ms(100))
    assert part.at_reset == [None] and part.polled == [None, 1]


@pytest.mark.app_path("../firmware/modem_at")
@pytest.mark.board_profile(path="boards/aux-uart.toml")
@pytest.mark.parametrize("make", [Slow, Forgets])
def test_the_next_boot_gets_a_slow_answer_unless_the_part_forgets_it(
    board: Board, tmp_path: Path, make: type[Slow]
) -> None:
    uart = board.uart("aux")
    part = uart.model(make())
    tap = uart.tap(tmp_path / "aux.jsonl")
    board.power_on()
    board.wait_until(lambda: part.due or None, within=seconds(1))
    board.reset()
    answered = board.console.line("OK")
    line = board.wait_until(answered, within=seconds(2))
    # The first boot asked once, and so has the second by the old answer's time.
    old, new = part.due[:2]
    assert board.boot.at < old < new
    first = old if make is Slow else new
    assert first <= line.at < first + ms(5)
    sent = [t for t, direction, _ in tap.events if direction == "in"]
    assert sent[0] == first.ns


@pytest.mark.app_path("../firmware/modem_at")
@pytest.mark.board_profile(path="boards/aux-uart.toml")
@pytest.mark.parametrize("before_due", [0, 1000, ms(1).ns])
def test_a_reset_about_when_a_kept_answer_is_due_leaves_the_next_boot_its_own(
    board: Board, tmp_path: Path, before_due: int
) -> None:
    uart = board.uart("aux")
    part = uart.model(Forgets())
    tap = uart.tap(tmp_path / "aux.jsonl")
    board.power_on()
    board.wait_until(lambda: part.due or None, within=seconds(1))
    board.wait(part.due[0] - board.now - Duration(before_due))
    board.reset()
    line = board.wait_until(board.console.line("OK"), within=seconds(2))
    old, new = part.due[:2]
    assert (board.boot.at < old) is (before_due > 0)
    assert new <= line.at < new + ms(5)
    sent = [t for t, direction, _ in tap.events if direction == "in"]
    # At the instant itself the answer is on its way already, and lost in the chip that boots.
    assert sent[:2] == [old.ns, new.ns] if before_due == 0 else sent[0] == new.ns
