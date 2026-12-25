"""Deterministic AT dialogue, independent of the runner and of the simulated network."""

import struct
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from test_net_mqtt import CONNECT, PUBLISH
from test_net_mqtt_failures import Peer
from test_net_mqtt_failures import Wire as PppWire
from test_net_ppp import control, unframe

from esp32tl import boards, recording
from esp32tl.boards import LineRoute
from esp32tl.interfaces import SourceError
from esp32tl.interfaces.lines import Lines
from esp32tl.interfaces.modem import Modem as ModemRoute
from esp32tl.link.boardlink import BoardLink, Wire
from esp32tl.link.protocol import GpioIn, GpioOut, RunnerHello, Sync, UartCfg, UartTx, Wait
from esp32tl.net import Internet
from esp32tl.net.ntp import NTP_EPOCH
from esp32tl.net.ppp import RESTART_NS
from esp32tl.report import RunLog
from esp32tl.sources.model.modem import (
    LATENCY_NS,
    MAX_COMMAND,
    ModeCause,
    ModeChange,
    Modem,
    ModemPower,
    ModemRestart,
)
from esp32tl.units import NS_PER_S, Duration, hours, minutes, ms, seconds

LILYGO = boards.profile("lilygo-t-a7670g-r2")


def reply(model: Modem, command: str, t: int = 0) -> bytes:
    return b"".join(data for _, data in model.receive(t, command.encode() + b"\r\n"))


@pytest.mark.parametrize(
    ("command", "answer"),
    [
        ("AT", b"\r\nOK\r\n"),
        ("ATE0", b"\r\nOK\r\n"),
        ("AT+CPIN?", b"\r\n+CPIN: READY\r\n\r\nOK\r\n"),
        ("AT+CREG?", b"\r\n+CREG: 0,1\r\n\r\nOK\r\n"),
        ("AT+CGREG?", b"\r\n+CGREG: 0,1\r\n\r\nOK\r\n"),
        ("AT+CEREG?", b"\r\n+CEREG: 0,1\r\n\r\nOK\r\n"),
        ("AT+CSQ", b"\r\n+CSQ: 20,99\r\n\r\nOK\r\n"),
        ('AT+CGDCONT=1,"IP","internet"', b"\r\nOK\r\n"),
        ("AT+CFUN=1", b"\r\nOK\r\n"),
        ("AT+CTZU=1", b"\r\nOK\r\n"),
        ("AT+COPS=0", b"\r\nOK\r\n"),
        ("AT+COPS=?", b"\r\nOK\r\n"),
        ("AT+COPS?", b'\r\n+COPS: 0,0,"ESP32TL",7\r\n\r\nOK\r\n'),
        ("ATD*99#", b"\r\nCONNECT\r\n"),
        ('AT+CGDATA="PPP",1', b"\r\nCONNECT\r\n"),
        ("AT+NEWCOMMAND", b"\r\nOK\r\n"),
    ],
)
def test_the_at_dialogue(command: str, answer: bytes) -> None:
    model = Modem(lambda: 0)
    assert reply(model, command, 123) == answer
    assert [(c.at, c.text, c.response) for c in model.commands] == [
        (Duration(123), command, answer)
    ]
    assert model.commands[0].fallback == (command == "AT+NEWCOMMAND")


def test_command_framing_and_response_times_do_not_depend_on_uart_chunks() -> None:
    dialogue = b"+++AT\r\nnoiseAT\r\nATE0\nAT+CPIN?\rAT+CEREG?\r\n"
    reference = Modem(lambda: 0)
    expected = list(reference.receive(500, dialogue))
    for size in range(1, len(dialogue) + 1):
        model = Modem(lambda: 0)
        result = [
            output
            for i in range(0, len(dialogue), size)
            for output in model.receive(500, dialogue[i : i + size])
        ]
        assert result == expected
        assert model.commands == reference.commands
    assert [c.text for c in reference.commands] == ["AT", "ATE0", "AT+CPIN?", "AT+CEREG?"]
    assert all(t == 500 + LATENCY_NS for t, _ in expected)
    # The time of the command's last byte, not the first chunk's.
    model = Modem(lambda: 0)
    assert list(model.receive(1, b"AT+CS")) == []
    assert list(model.receive(2, b"Q")) == []
    assert next(iter(model.receive(3, b"\r")))[0] == 3 + LATENCY_NS
    assert model.commands[0].at == Duration(3)


def test_noise_and_command_mode_escape_never_leave_a_reply() -> None:
    model = Modem(lambda: 0)
    for data in (b"+", b"+", b"+", b"\r\n", b"noiseAT\r", b" AT\r", b"\xff\n"):
        assert list(model.receive(0, data)) == []
    assert reply(model, "AT+CEREG?").startswith(b"\r\n+CEREG: 0,1")
    assert len(model.commands) == 1


def test_an_overlong_line_is_discarded_and_the_next_command_is_read() -> None:
    model = Modem(lambda: 0)
    assert list(model.receive(0, b"AT" + b"x" * MAX_COMMAND + b"\r\n")) == []
    assert reply(model, "AT") == b"\r\nOK\r\n"


@pytest.mark.parametrize(
    ("dbm", "csq"), [(-200, 0), (-113, 0), (-111, 1), (-73, 20), (-51, 31), (0, 31)]
)
def test_signal_maps_to_csq(dbm: int, csq: int) -> None:
    model = Modem(lambda: 0)
    model.signal(dbm=dbm)
    assert f"+CSQ: {csq},99".encode() in reply(model, "AT+CSQ")


@pytest.mark.parametrize("name", ["CREG", "CGREG", "CEREG"])
def test_registration_and_function_changes_are_visible_at_the_next_query(name: str) -> None:
    model = Modem(lambda: 0)
    assert reply(model, f"AT+{name}=2") == b"\r\nOK\r\n"
    model.lose_registration()
    assert f"+{name}: 2,0".encode() in reply(model, f"AT+{name}?")
    assert reply(model, "ATD*99#") == b"\r\nNO CARRIER\r\n"
    model.register()
    assert f"+{name}: 2,1".encode() in reply(model, f"AT+{name}?")
    reply(model, "AT+CFUN=0")
    model.register()
    assert not model.registered
    reply(model, "AT+CFUN=1")
    assert model.registered
    reply(model, "AT+CFUN=4")
    assert b"+CFUN: 4" in reply(model, "AT+CFUN?")
    assert not model.registered


def test_echo_can_be_enabled_and_disabled() -> None:
    model = Modem(lambda: 0)
    assert reply(model, "ATE1") == b"\r\nOK\r\n"
    assert reply(model, "AT") == b"AT\r\n\r\nOK\r\n"
    assert reply(model, "ATE0") == b"ATE0\r\n\r\nOK\r\n"
    assert reply(model, "AT") == b"\r\nOK\r\n"


def test_dial_and_escape_change_parser_even_inside_a_chunk() -> None:
    for size in range(1, 40):
        model = Modem(lambda: 0)
        data = b"ATD*99#\r\n\x7ePPP\x7e+++AT+CSQ\r\n"
        outputs = [
            out for i in range(0, len(data), size) for out in model.receive(0, data[i : i + size])
        ]
        assert b"".join(d for _, d in outputs) == (
            b"\r\nCONNECT\r\n\r\nOK\r\n\r\n+CSQ: 20,99\r\n\r\nOK\r\n"
        )
        assert b"".join(d for _, d in model.data_received) == b"\x7ePPP\x7e"
        assert not model.data_mode
        assert [c.text for c in model.commands] == ["ATD*99#", "AT+CSQ"]


def test_data_is_passed_to_the_optional_peer_without_being_parsed_as_at() -> None:
    class Peer:
        def receive(self, t: int, data: bytes) -> list[tuple[int, bytes]]:
            return [(t + LATENCY_NS, data[::-1])]

        def poll(self, now: int) -> list[tuple[int, bytes]]:
            return [(now, b"poll")]

        def quiet_until(self) -> int:
            return 12345

        def latency(self) -> int:
            return LATENCY_NS // 2

    model = Modem(lambda: 0, data=Peer())
    assert list(model.poll(0)) == []
    reply(model, "ATD*99#")
    assert list(model.receive(10, b"AT\r\n")) == [(10 + LATENCY_NS, b"\n\rTA")]
    assert list(model.poll(20)) == [(20, b"poll")]
    assert model.quiet_until() == 12345
    assert model.latency() == LATENCY_NS // 2
    model.lose_registration()
    assert list(model.poll(30)) == [] and model.quiet_until() is None


def route(tmp_path: Path, now: list[int]) -> tuple[ModemRoute, Lines, RunLog]:
    log = RunLog()
    lines = Lines(LILYGO.name, LILYGO.lines, lambda: now[0], log=log)
    return (
        ModemRoute(
            "uart.modem",
            Wire(tx=26, rx=27, baud=115200),
            clock=recording.EMULATED,
            directory=tmp_path,
            now=lambda: now[0],
            lines=lines,
            pins=LILYGO.lines["modem"],
            log=log,
        ),
        lines,
        log,
    )


def test_model_selection_is_atomic_and_ri_has_one_driver(tmp_path: Path) -> None:
    modem, lines, _ = route(tmp_path, [0])
    with pytest.raises(ValueError):
        modem.signal(dbm=float("nan"))
    assert modem.source is None and lines.events() == []
    lines.drive("modem.ri", 1)
    with pytest.raises(SourceError, match="driven by the test already"):
        modem.power_on()
    assert modem.source is None
    lines.release("modem.ri")
    modem.power_on()
    changes: list[Callable[[], None]] = [
        lambda: lines.drive(33, 0),
        lambda: lines.release("modem.ri"),
    ]
    for change in changes:
        with pytest.raises(SourceError, match=r"driven by uart\.modem"):
            change()
    assert modem.powered
    assert list(lines.inputs(0))[-1] == GpioIn(0, ((33, 1),))


def test_named_controls_are_observable_without_changing_modem_state(tmp_path: Path) -> None:
    now = [0]
    modem, lines, _ = route(tmp_path, now)
    modem.register()
    reply(modem.modem_model(), "ATE1")
    controls = {
        "modem.dtr": 25,
        "gnss.wake": 19,
        "gnss.pps": 23,
        "board.power_enable": 12,
    }
    for t, level in ((1, 1), (4, 0)):
        now[0] = seconds(t).ns
        lines.driven(
            now[0], [(pin, level) for pin in controls.values()], frozenset(controls.values())
        )
        assert all(lines.level(name) == level for name in controls)
        assert modem.powered and modem.registered
        assert reply(modem.modem_model(), "AT", now[0]) == b"AT\r\n\r\nOK\r\n"


def test_powerkey_uses_profile_timing_and_power_loss_prevents_restart(tmp_path: Path) -> None:
    now = [0]
    modem, lines, log = route(tmp_path, now)
    modem.power_off()
    list(lines.inputs(0))
    # Short pulse: no start. Disabled output also ends the pulse.
    lines.driven(1, [(4, 1)], frozenset({4}))
    lines.driven(ms(49).ns, [(4, 0)], frozenset())
    assert not modem.powered
    lines.driven(seconds(1).ns, [(4, 1)], frozenset({4}))
    lines.driven(seconds(1).ns + ms(100).ns, [(4, 0)], frozenset({4}))
    assert modem.powered
    assert list(lines.inputs(seconds(1).ns + ms(100).ns)) == []
    assert lines.quiet_until() == seconds(1).ns + ms(101).ns
    assert list(lines.inputs(seconds(1).ns + ms(101).ns)) == [
        GpioIn(seconds(1).ns + ms(101).ns, ((33, 1),))
    ]
    assert lines.quiet_until() is None
    lines.driven(seconds(2).ns, [(4, 1)], frozenset({4}))
    lines.driven(seconds(5).ns, [(4, 0)], frozenset({4}))
    assert not modem.powered
    now[0] = seconds(6).ns
    modem.lose_power()
    lines.driven(seconds(7).ns, [(4, 1)], frozenset({4}))
    lines.driven(seconds(8).ns, [(4, 0)], frozenset({4}))
    assert not modem.powered
    modem.restore_power()
    lines.driven(seconds(9).ns, [(4, 1)], frozenset({4}))
    lines.driven(seconds(10).ns, [(4, 0)], frozenset({4}))
    assert modem.powered
    assert any(e.by == "model" and e.level == 1 for e in lines.events())
    assert any("6.000000000 s" in entry and "lose_power()" in entry for entry in log.lines())


def test_power_loss_clears_partial_commands_and_data_mode(tmp_path: Path) -> None:
    modem, lines, _ = route(tmp_path, [0])
    modem.power_on()
    reply(modem.modem_model(), "ATD*99#")
    modem.lose_power()
    assert not modem.data_mode and not modem.registered
    assert reply(modem.modem_model(), "AT") == b""
    assert list(lines.inputs(0))[-1] == GpioIn(0, ((33, 0),))
    modem.power_on()
    list(modem.modem_model().receive(0, b"AT+"))
    modem.power_off()
    modem.power_on()
    assert reply(modem.modem_model(), "AT") == b"\r\nOK\r\n"


def test_a_tap_and_report_keep_commands_even_after_the_wire_log_rolls_over(tmp_path: Path) -> None:
    modem, _, log = route(tmp_path, [0])
    tap = modem.tap("modem.jsonl")
    modem.signal(dbm=-73)
    for i in range(250):
        modem.receive(i, "out", b"AT+NEW\r\n")
    assert len(modem.commands) == 250
    assert "fallback OK" in modem.command_report()[1]
    assert "0.000000000 s" in modem.command_report()[1]
    assert len(log.lines()) < 250
    assert modem.recorded_source() == "model:modem"
    assert tap.events[0] == (0, "out", b"AT+NEW\r\n")
    assert tap.events[1] == (LATENCY_NS, "in", b"\r\nOK\r\n")


def test_the_real_link_routes_uart_and_gpio_without_duplicate_owners(tmp_path: Path) -> None:
    modem, lines, _ = route(tmp_path, [0])
    modem.power_on()
    link = BoardLink(LILYGO.name, [modem, lines])
    link.receive(
        RunnerHello(2, "esp32", "emulated-fifo-write", "60e94fc398c7435fa393fff00d0f5fc1f31202f5")
    )
    assert link.receive(Sync(0))[-1] == Wait(0, None, LATENCY_NS)
    link.receive(UartCfg(1, 0, 1, (26,), 27, 115200))
    link.receive(UartTx(2, 100, 1, (26,), 115200, b"AT\r"))
    outputs = link.receive(Sync(100 + LATENCY_NS))
    assert link.error is None, link.error
    assert any(getattr(output, "data", None) == b"\r\nOK\r\n" for output in outputs)
    link.receive(GpioOut(3, seconds(1).ns, ((4, 1),), (4,), (4,)))
    link.receive(Sync(seconds(1).ns + LATENCY_NS))
    link.receive(GpioOut(4, seconds(4).ns, ((4, 0),), (4,), (4,)))
    outputs = link.receive(Sync(seconds(4).ns + LATENCY_NS))
    assert GpioIn(seconds(4).ns + LATENCY_NS, ((33, 0),)) in outputs
    assert link.error is None, link.error


def test_a_replay_and_model_are_exclusive_and_reading_state_selects_neither(tmp_path: Path) -> None:
    modem, lines, _ = route(tmp_path, [0])
    with pytest.raises(SourceError, match="has no modem model"):
        assert modem.powered
    assert modem.source is None
    recording.write(
        tmp_path / "input.jsonl",
        recording.Recording(
            recording.Header(
                LILYGO.name, "uart.modem", "generated", recording.EMULATED, "2026-01-01T12:00:00Z"
            ),
            (),
        ),
    )
    modem.replay("input.jsonl")
    with pytest.raises(
        SourceError,
        match=r"^uart\.modem replays a recording: it has no modem to describe;"
        r" one source per test$",
    ):
        modem.signal(dbm=-73)
    assert modem.source_kind == "replay"
    assert modem.recorded_source() == "replay"
    assert lines.latency() is None and lines.events() == []
    other, _, _ = route(tmp_path, [0])
    other.power_on()
    with pytest.raises(SourceError, match="has its source already"):
        other.replay("input.jsonl")


def test_power_loss_before_a_scheduled_ri_response_cancels_that_response(tmp_path: Path) -> None:
    now = [0]
    modem, lines, _ = route(tmp_path, now)
    modem.power_off()
    assert list(lines.inputs(0))[-1] == GpioIn(0, ((33, 0),))
    lines.driven(0, [(4, 1)], frozenset({4}))
    lines.driven(ms(100).ns, [(4, 0)], frozenset({4}))
    assert modem.powered
    # A test deadline ends the turn before the response's 1 ms latency elapses.
    now[0] = ms(100).ns + 500_000
    assert list(lines.inputs(now[0])) == []
    assert lines.quiet_until() == ms(101).ns
    modem.lose_power()
    assert list(lines.inputs(now[0])) == []  # RI was low and stays low.
    assert lines.quiet_until() is None
    assert list(lines.inputs(ms(101).ns)) == []
    assert not modem.powered
    assert not any(event.by == "model" and event.level == 1 for event in lines.events())


@pytest.mark.parametrize("command", ["ATD*99#", "ATD*99***1#", "ATD*99##", "ATDT*99#"])
def test_packet_data_dial_variants_connect_or_report_no_carrier(command: str) -> None:
    model = Modem(lambda: 0)
    assert reply(model, command) == b"\r\nCONNECT\r\n"
    assert model.data_mode and not model.commands[-1].fallback
    model.lose_registration()
    assert reply(model, command) == b"\r\nNO CARRIER\r\n"
    assert not model.data_mode and not model.commands[-1].fallback


def test_nominal_lilygo_pulses_work_even_when_a_tick_truncates_them() -> None:
    model = Modem(lambda: 0, pwrkey=LILYGO.lines["modem"]["pwrkey"])
    model.power_off()
    model.driven(0, 1)
    model.driven(ms(49.9).ns, 0)
    assert not model.powered
    model.driven(seconds(1).ns, 1)
    model.driven(seconds(1).ns + ms(99.9).ns, 0)
    assert model.powered
    model.driven(seconds(2).ns, 1)
    model.driven(seconds(2).ns + ms(2499.9).ns, 0)
    assert model.powered
    model.driven(seconds(5).ns, 1)
    model.driven(seconds(5).ns + ms(2999.9).ns, 0)
    assert not model.powered


@pytest.mark.parametrize("name", ["CREG", "CGREG", "CEREG"])
def test_registration_test_command_lists_modes_without_changing_the_setting(name: str) -> None:
    model = Modem(lambda: 0)
    reply(model, f"AT+{name}=2")
    assert reply(model, f"AT+{name}=?") == f"\r\n+{name}: (0-2)\r\n\r\nOK\r\n".encode()
    assert not model.commands[-1].fallback
    assert f"+{name}: 2,1".encode() in reply(model, f"AT+{name}?")


def test_echo_preserves_non_ascii_command_bytes() -> None:
    model = Modem(lambda: 0)
    reply(model, "ATE1")
    assert list(model.receive(0, b"AT+X=\xff\r")) == [(LATENCY_NS, b"AT+X=\xff\r\n\r\nOK\r\n")]
    assert model.commands[-1].text == "AT+X=\ufffd"


def test_only_sent_model_gpio_changes_appear_in_the_run_log(tmp_path: Path) -> None:
    now = [0]
    modem, lines, log = route(tmp_path, now)
    modem.power_off()
    list(lines.inputs(0))
    lines.driven(0, [(4, 1)], frozenset({4}))
    lines.driven(ms(99.9).ns, [(4, 0)], frozenset({4}))
    before = [entry for entry in log.lines() if "modem.ri in" in entry]
    assert len(before) == 1 and before[0].endswith("0")
    list(lines.inputs(ms(100.9).ns))
    now[0] = seconds(1).ns
    modem.power_off()
    list(lines.inputs(now[0]))
    changes = [entry.split() for entry in log.lines() if "modem.ri in" in entry]
    assert [(entry[0], entry[-1]) for entry in changes] == [
        ("0.000000000", "0"),
        ("0.100900000", "1"),
        ("1.000000000", "0"),
    ]
    # A cancelled response is never reported as a wire change.
    lines.driven(seconds(2).ns, [(4, 1)], frozenset({4}))
    lines.driven(seconds(2).ns + ms(99.9).ns, [(4, 0)], frozenset({4}))
    now[0] = seconds(2).ns + ms(100).ns
    modem.lose_power()
    list(lines.inputs(now[0]))
    assert len([entry for entry in log.lines() if "modem.ri in" in entry]) == 3


def test_a_model_selection_that_loses_to_replay_does_not_claim_ri(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from esp32tl.boards.capabilities import Request

    modem, lines, _ = route(tmp_path, [0])
    recording.write(
        tmp_path / "input.jsonl",
        recording.Recording(
            recording.Header(
                LILYGO.name, "uart.modem", "generated", recording.EMULATED, "2026-01-01T12:00:00Z"
            ),
            (),
        ),
    )
    asked, resume = Event(), Event()

    def pause_model(request: Request) -> None:
        if request.source == "model":
            asked.set()
            assert resume.wait(5)

    monkeypatch.setattr(modem, "asked", pause_model)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(modem.power_on)
        try:
            assert asked.wait(5)
            modem.replay("input.jsonl")
        finally:
            resume.set()
        with pytest.raises(SourceError, match="has its source already"):
            pending.result(timeout=5)
    assert modem.source_kind == "replay"
    assert lines.latency() is None and lines.events() == []
    lines.drive("modem.ri", 1)


def test_network_selection_guarded_escape_and_loss_reset(tmp_path: Path) -> None:
    now = [0]
    modem, _, _ = route(tmp_path, now)
    network = modem.network()
    assert modem.network() is network and modem.lossless
    model = modem.modem_model()
    assert b"CONNECT" in reply(model, "ATD*99#")
    model.poll(1_000_000)
    # Pluses within an ordinary binary stream never escape, across UART chunks.
    model.receive(2_000_000, b"~abc++")
    model.receive(3_000_000, b"+xyz~")
    assert model.data_mode
    assert b"".join(data for _, data in model.data_received) == b"~abc+++xyz~"
    model.receive(2_000_000_000, b"+")
    model.receive(2_010_000_000, b"++")
    # The device sent no LCP Configure-Request, so the far end sends its own 3 s after CONNECT.
    assert model.quiet_until() == LATENCY_NS + RESTART_NS
    assert len(list(model.poll(LATENCY_NS + RESTART_NS))) == 1
    assert model.quiet_until() == 3_010_000_000
    assert list(model.poll(3_010_000_000)) == [(3_010_000_000, b"\r\nOK\r\n")]
    assert not model.data_mode and not network.active
    reply(model, "ATD*99#", 4_000_000_000)
    assert network.active
    model.lose_registration()
    assert not network.active and not network.ppp.started and not model.data_mode
    assert list(network.poll(5_000_000_000)) == []
    model.register()
    reply(model, "ATD*99#", 6_000_000_000)
    model.lose_power()
    assert not network.active and not network.ppp.started


def test_only_a_network_route_fails_on_receive_overflow(tmp_path: Path) -> None:
    from esp32tl.link.protocol import Warn

    for selected, pin, fails in [(True, 27, True), (True, 5, False), (False, 27, False)]:
        modem, _, _ = route(tmp_path, [0])
        if selected:
            modem.network()
        link = BoardLink("lilygo-t-a7670g-r2", interfaces=[modem])
        link.receive(RunnerHello(2, "esp32", "emulated-fifo-write", "revision"))
        warning = Warn(1, "rxfifo_ovf", "dropped", pin=pin, port=1, nbytes=1)
        link.receive(warning)
        assert (link.error is not None) is fails
        assert link.warnings == [warning]
        if fails:
            assert "uart.modem: UART receive overflow (rxfifo_ovf) on GPIO 27" in str(link.error)


def test_the_board_s_supply_and_the_test_s_lose_power_are_apart(tmp_path: Path) -> None:
    now = [0]
    modem, lines, _ = route(tmp_path, now)
    modem.signal(dbm=-73)
    modem.lose_power()
    modem.supply(False)
    modem.supply(True)
    # the board's power is back, the modem's own supply is still the test's to give back
    lines.driven(seconds(1).ns, [(4, 1)], frozenset({4}))
    lines.driven(seconds(1).ns + ms(100).ns, [(4, 0)], frozenset({4}))
    assert not modem.powered
    modem.restore_power()
    lines.driven(seconds(2).ns, [(4, 1)], frozenset({4}))
    lines.driven(seconds(2).ns + ms(100).ns, [(4, 0)], frozenset({4}))
    assert modem.powered
    # and the test's power_on waits for the board's supply
    modem.supply(False)
    modem.power_on()
    assert not modem.powered
    modem.supply(True)
    assert not modem.powered


def test_a_modem_on_the_board_s_supply_waits_for_pwrkey_when_it_comes_back(
    tmp_path: Path,
) -> None:
    now = [0]
    modem, lines, _ = route(tmp_path, now)
    modem.signal(dbm=-73)
    assert modem.powered
    modem.supply(False)
    assert not modem.powered
    assert list(lines.inputs(0))[-1] == GpioIn(0, ((33, 0),))
    modem.supply(True)
    assert not modem.powered
    lines.driven(seconds(1).ns, [(4, 1)], frozenset({4}))
    lines.driven(seconds(1).ns + ms(100).ns, [(4, 0)], frozenset({4}))
    assert modem.powered


def test_cclk_is_the_world_s_clock_at_the_command_s_instant() -> None:
    world = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    model = Modem(lambda: 0, world=lambda: world)
    assert reply(model, "AT+CCLK?") == b'\r\n+CCLK: "26/01/01,12:00:00+00"\r\n\r\nOK\r\n'
    assert not model.commands[-1].fallback
    assert b'"26/01/01,12:00:05+00"' in reply(model, "AT+CCLK?", seconds(5.9).ns)
    assert b'"26/01/01,12:01:05+00"' in reply(model, "AT+CCLK?", seconds(65).ns)


@pytest.mark.parametrize(
    ("wrong_by", "zone", "answer"),
    [
        (hours(-1), hours(2), b'"26/01/01,13:00:05+08"'),
        (seconds(0), hours(-2), b'"26/01/01,10:00:05-08"'),
        (seconds(0), minutes(15), b'"26/01/01,12:15:05+01"'),
        (seconds(0), minutes(-15), b'"26/01/01,11:45:05-01"'),
        (seconds(0), seconds(0), b'"26/01/01,12:00:05+00"'),
        (seconds(0), hours(24), b'"26/01/02,12:00:05+96"'),
        (seconds(0), hours(-24), b'"25/12/31,12:00:05-96"'),
        (hours(24), seconds(0), b'"26/01/02,12:00:05+00"'),
    ],
)
def test_cclk_offsets_the_time_and_gives_the_zone_in_quarters_of_an_hour(
    wrong_by: Duration, zone: Duration, answer: bytes
) -> None:
    world = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    model = Modem(lambda: 0, world=lambda: world)
    model.clock(wrong_by=wrong_by, zone=zone)
    assert answer in reply(model, "AT+CCLK?", seconds(5).ns)


@pytest.mark.parametrize(
    ("zone", "shown"),
    [
        (minutes(20), "20"),
        (minutes(-20), "-20"),
        (hours(24) + minutes(15), "1455"),
        (hours(-25), "-1500"),
        (hours(-24) - minutes(15), "-1455"),
        (seconds(1), "0.016667"),
    ],
)
def test_clock_refuses_a_zone_that_is_no_quarter_of_an_hour_or_out_of_range(
    zone: Duration, shown: str
) -> None:
    with pytest.raises(ValueError) as refused:
        Modem(lambda: 0).clock(zone=zone)
    assert str(refused.value) == (
        f"modem.clock: zone is {shown} minutes: a whole number of quarters of an hour"
        " from -24 to +24 hours"
    )


@pytest.mark.parametrize("arguments", [{"zone": 2}, {"wrong_by": 3600.0}])
def test_clock_takes_durations_only(arguments: dict[str, object]) -> None:
    with pytest.raises(TypeError, match="not a Duration"):
        Modem(lambda: 0).clock(**arguments)  # type: ignore[arg-type]


def test_an_unset_clock_has_no_zone_and_runs_on_from_the_call() -> None:
    now = [seconds(10).ns]
    model = Modem(lambda: now[0], world=lambda: datetime(2026, 1, 1, tzinfo=UTC))
    model.clock(wrong_by=hours(1), zone=hours(2))
    model.clock_not_set(reads=datetime(2000, 1, 1, tzinfo=UTC))
    assert reply(model, "AT+CCLK?", seconds(10).ns) == (
        b'\r\n+CCLK: "00/01/01,00:00:00"\r\n\r\nOK\r\n'
    )
    assert b'"00/01/01,00:01:05"' in reply(model, "AT+CCLK?", seconds(75).ns)
    model.clock_set_by_network()
    assert b'"26/01/01,00:01:15+00"' in reply(model, "AT+CCLK?", seconds(75).ns)


def test_an_unset_clock_needs_what_it_reads() -> None:
    model = Modem(lambda: 0)
    with pytest.raises(TypeError, match="reads"):
        model.clock_not_set()  # type: ignore[call-arg]
    naive = datetime(2000, 1, 1)
    with pytest.raises(TypeError, match="not a datetime with a timezone"):
        model.clock_not_set(reads=naive)
    other = datetime(2000, 1, 1, 12, tzinfo=timezone(timedelta(hours=2)))
    model.clock_not_set(reads=other)
    assert b'"00/01/01,12:00:00"' in reply(model, "AT+CCLK?")


def test_setting_the_clock_stays_a_fallback() -> None:
    model = Modem(lambda: 0)
    assert reply(model, 'AT+CCLK="26/01/01,12:00:00+00"') == b"\r\nOK\r\n"
    assert model.commands[-1].fallback
    assert b'"26/01/01,12:00:00+00"' in reply(model, "AT+CCLK?")


@pytest.mark.parametrize(
    ("command", "answer"),
    [
        ("AT+COPS=3,0", b'+COPS: 0,0,"Example Mobile",7'),
        ("AT+COPS=3,1", b'+COPS: 0,1,"EXM",7'),
        ("AT+COPS=3,2", b'+COPS: 0,2,"26001",7'),
    ],
)
def test_the_operator_format_chooses_what_cops_names(command: str, answer: bytes) -> None:
    model = Modem(lambda: 0)
    model.operator(name="Example Mobile", numeric="26001", short="EXM", act=7)
    assert reply(model, command) == b"\r\nOK\r\n"
    assert not model.commands[-1].fallback
    assert answer in reply(model, "AT+COPS?")


def test_the_default_operator_s_code_matches_the_imsi_and_short_falls_back_to_the_name() -> None:
    model = Modem(lambda: 0)
    assert b'+COPS: 0,1,"ESP32TL",7' in reply(model, "AT+COPS=3,1") + reply(model, "AT+COPS?")
    assert b'+COPS: 0,2,"26000",7' in reply(model, "AT+COPS=3,2") + reply(model, "AT+COPS?")
    assert reply(model, "AT+CIMI").startswith(b"\r\n26000")


@pytest.mark.parametrize("command", ["AT+COPS=3", "AT+COPS=3,3", "AT+COPS=3,", "AT+COPS=3,2,1"])
def test_any_other_operator_format_is_an_error_and_changes_nothing(command: str) -> None:
    model = Modem(lambda: 0)
    reply(model, "AT+COPS=3,2")
    assert reply(model, command) == b"\r\nERROR\r\n"
    assert not model.commands[-1].fallback
    assert b'+COPS: 0,2,"26000",7' in reply(model, "AT+COPS?")


def test_the_operator_format_goes_back_at_a_power_cycle_and_clock_and_operator_stay() -> None:
    world = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    model = Modem(lambda: 0, world=lambda: world)
    model.operator(name="Example Mobile", numeric="260010", act=2)
    model.clock(zone=hours(2))
    reply(model, "AT+COPS=3,2")
    model.power_off()
    model.power_on()
    assert b'+COPS: 0,0,"Example Mobile",2' in reply(model, "AT+COPS?")
    assert b'+08"' in reply(model, "AT+CCLK?")
    reply(model, "AT+COPS=3,2")
    assert b'+COPS: 0,2,"260010",2' in reply(model, "AT+COPS?")


def test_an_unregistered_modem_names_no_operator() -> None:
    model = Modem(lambda: 0)
    reply(model, "AT+COPS=3,2")
    model.lose_registration()
    assert reply(model, "AT+COPS?") == b"\r\n+COPS: 0\r\n\r\nOK\r\n"


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"numeric": "2600"}, "modem.operator: numeric is '2600', not 5 or 6 digits"),
        ({"numeric": "2600000"}, "modem.operator: numeric is '2600000', not 5 or 6 digits"),
        ({"numeric": "2600a"}, "modem.operator: numeric is '2600a', not 5 or 6 digits"),
        ({"numeric": 26000}, "modem.operator: numeric is 26000, not 5 or 6 digits"),
        ({"name": ""}, "modem.operator: name is '', not text for quotes"),
        ({"short": 'a"b'}, "modem.operator: short is 'a\"b', not text for quotes"),
        ({"name": "X\r\nOK"}, "modem.operator: name is 'X\\r\\nOK', not text for quotes"),
        ({"short": "X\n"}, "modem.operator: short is 'X\\n', not text for quotes"),
        ({"act": True}, "modem.operator: act is True, not a whole number"),
        ({"act": -1}, "modem.operator: act is -1, not a whole number"),
    ],
)
def test_operator_refuses_what_cops_could_not_say(
    arguments: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError) as refused:
        Modem(lambda: 0).operator(**arguments)  # type: ignore[arg-type]
    assert str(refused.value) == message


def test_the_clock_and_operator_are_steps_of_the_run(tmp_path: Path) -> None:
    modem, _, log = route(tmp_path, [0])
    modem.clock(zone=hours(2))
    modem.clock_not_set(reads=datetime(2000, 1, 1, tzinfo=UTC))
    modem.clock_set_by_network()
    modem.operator(numeric="26001")
    logged = "\n".join(log.lines())
    for step in (
        "clock(wrong_by=",
        "clock_not_set(reads=",
        "clock_set_by_network()",
        "operator(name=",
    ):
        assert f"uart.modem.{step}" in logged
    modem.modem_model()


def test_a_refused_clock_or_operator_leaves_the_route_without_a_source(tmp_path: Path) -> None:
    modem, _, _ = route(tmp_path, [0])
    with pytest.raises(ValueError):
        modem.clock(zone=minutes(20))
    with pytest.raises(ValueError):
        modem.operator(numeric="2600")
    assert modem.source is None


def lilygo() -> Modem:
    return Modem(
        lambda: 0, pwrkey=LILYGO.lines["modem"]["pwrkey"], reset=LILYGO.lines["modem"]["reset"]
    )


def pulse(driven: Callable[[int, int | None], None], at: Duration, length: Duration) -> None:
    driven(at.ns, 1)
    driven((at + length).ns, 0)


def test_a_hung_modem_answers_nothing_and_keeps_its_commands() -> None:
    model = Modem(lambda: 0)
    assert not model.hung
    model.hang()
    assert model.hung and model.powered and model.registered
    assert reply(model, "AT", 5) == b""
    assert reply(model, "ATE1", 6) == b""
    assert [(c.at, c.text, c.response, c.fallback) for c in model.commands] == [
        (Duration(5), "AT", b"", False),
        (Duration(6), "ATE1", b"", False),
    ]
    assert list(model.poll(7)) == [] and model.quiet_until() is None


@pytest.mark.parametrize("loss", ["lose_registration", "power_off", "escape"])
def test_the_keepalive_runs_out_with_the_call_ended(tmp_path: Path, loss: str) -> None:
    now = [0]
    modem, _, _ = route(tmp_path, now)
    network = modem.network()
    model = modem.modem_model()
    assert b"CONNECT" in reply(model, "ATD*99#")
    wire = PppWire(network)
    peer = Peer(wire, 4000)
    peer.send(CONNECT)  # keepalive 10 s, at 0: it expires at 15 s
    assert peer.read().startswith(b"\x20\x02")
    if loss == "lose_registration":
        model.lose_registration()
    elif loss == "power_off":
        model.power_off()
    else:
        model.receive(NS_PER_S, b"+++")
        assert list(model.poll(2 * NS_PER_S)) == [(2 * NS_PER_S, b"\r\nOK\r\n")]
    assert not model.data_mode and not network.active
    # Out of data mode, the network's deadline is still the modem's: nothing else would run it.
    assert network.broker.session("c") is not None
    assert model.quiet_until() == 15 * NS_PER_S
    model.arrive(15 * NS_PER_S)
    assert [e["event"] for e in network.events[-2:]] == [
        "mqtt: c keepalive expired",
        "net: TCP 10.64.0.2:4000 → 203.0.113.153:1883"
        " closed by its service with no device to answer",
    ]
    assert not network.ip._flows
    assert list(model.poll(15 * NS_PER_S)) == [] and model.quiet_until() is None


def mqtt_with_a_will(tmp_path: Path, now: list[int]) -> tuple[ModemRoute, Modem, Internet, Peer]:
    """A dialled modem whose network's broker has accepted client ID c, keepalive 10 s, at 0,
    with a Will of `gone` on a/b: it expires at 15 s."""
    modem, _, _ = route(tmp_path, now)
    network = modem.network()
    model = modem.modem_model()
    assert b"CONNECT" in reply(model, "ATD*99#")
    peer = Peer(PppWire(network), 4000)
    peer.send(b"\x10\x18\0\x04MQTT\x04\x2e\0\x0a\0\x01c\0\x03a/b\0\x04gone")
    assert peer.read().startswith(b"\x20\x02")
    return modem, model, network, peer


def test_a_dropped_call_ends_the_mqtt_connection_at_its_keepalive_with_the_will(
    tmp_path: Path,
) -> None:
    modem, model, network, _ = mqtt_with_a_will(tmp_path, [0])
    broker = network.broker
    ended = broker.next_end("c")
    modem.drop_call()
    assert not model.data_mode and ended() is None
    model.arrive(15 * NS_PER_S)
    end = ended()
    assert end is not None
    assert (end.at, end.by, end.will_sent) == (Duration(15 * NS_PER_S), "keepalive", True)
    assert broker.ended(end.connection_id) is end
    assert [m.at for m in broker.messages if m.will] == [end.at]


def test_a_disconnect_ends_the_mqtt_connection_at_once_with_no_will(tmp_path: Path) -> None:
    now = [0]
    _, _, network, peer = mqtt_with_a_will(tmp_path, now)
    ended = network.broker.next_end("c")
    peer.wire.now = now[0] = NS_PER_S
    peer.send(b"\xe0\0")
    end = ended()
    assert end is not None
    assert (end.at, end.by, end.will_sent) == (Duration(NS_PER_S), "disconnect", False)
    assert any(e.get("event") == "mqtt: c sent DISCONNECT" for e in network.events)
    assert not any(m.will for m in network.broker.messages)


@pytest.mark.parametrize("deadline", ["puback", "keepalive"])
def test_a_broker_deadline_at_the_escapes_instant_runs_before_it(
    tmp_path: Path, deadline: str
) -> None:
    now = [0]
    modem, _, _ = route(tmp_path, now)
    network = modem.network()
    model = modem.modem_model()
    assert b"CONNECT" in reply(model, "ATD*99#")
    wire = PppWire(network)
    peer = Peer(wire, 4000)
    peer.send(CONNECT)  # keepalive 10 s: it expires at 15 s
    assert peer.read().startswith(b"\x20\x02")
    broker = network.broker
    at = 15 * NS_PER_S
    publication = None
    if deadline == "puback":
        at = 3 * NS_PER_S
        broker.puback = seconds(3)
        peer.send(PUBLISH)
        [message] = broker.messages
        publication = message.publication
        assert publication is not None
    # One second of silence before and after the pluses: the escape is at `at`, with the deadline.
    model.receive(at - NS_PER_S, b"+++")
    assert model.quiet_until() == at
    model.arrive(at)
    if publication is not None:
        assert (publication.status, publication.puback_at) == ("emitted", Duration(at))
    else:
        assert network.events[-1]["event"] == "mqtt: c keepalive expired"
        assert broker.session("c") is None  # CleanSession=1: closing discards it
    # Ending data mode drops what the deadline wrote: only the escape's OK reaches the firmware.
    assert list(model.poll(at)) == [(at, b"\r\nOK\r\n")]
    assert not model.data_mode


def test_a_hung_modem_passes_no_data_and_sends_no_no_carrier(tmp_path: Path) -> None:
    now = [seconds(1).ns]
    modem, lines, _ = route(tmp_path, now)
    network = modem.network()
    model = modem.modem_model()
    assert b"CONNECT" in reply(model, "ATD*99#", now[0])
    list(model.poll(now[0]))
    received = len(model.data_received)
    modem.hang()
    assert not modem.data_mode and not network.active
    # what the firmware's PPP goes on sending, as esp_modem ends it: a newline before its AT
    assert list(model.receive(now[0], b"\x7e\xff\x03PPP\x7e\n")) == []
    assert len(model.data_received) == received
    assert list(model.poll(now[0])) == [] and model.quiet_until() is None
    assert reply(model, "AT", now[0]) == b""
    assert modem.commands[-1].response == b""
    # RI stays high: it went out once, at its start
    list(lines.inputs(now[0] + LATENCY_NS))
    assert [e.level for e in lines.events() if e.name == "modem.ri"] == [1]


def test_the_report_shows_a_command_with_no_answer(tmp_path: Path) -> None:
    modem, _, _ = route(tmp_path, [0])
    modem.hang()
    reply(modem.modem_model(), "AT")
    assert modem.command_report()[-1].endswith("'AT' (no answer)")


def test_hang_refuses_a_modem_that_is_off_and_a_pwrkey_that_is_no_bool(tmp_path: Path) -> None:
    model = Modem(lambda: 0)
    model.power_off()
    with pytest.raises(SourceError, match=r"modem\.hang: the modem is off"):
        model.hang()
    assert not model.hung
    modem, _, _ = route(tmp_path, [0])
    with pytest.raises(TypeError, match="pwrkey is 1, not True or False"):
        modem.hang(pwrkey=1)  # type: ignore[arg-type]
    assert modem.source is None


def test_pwrkey_recovers_a_hung_modem_that_honours_it() -> None:
    model = lilygo()
    model.hang(pwrkey=True)
    # A short pulse does nothing to a running modem, hung or not.
    pulse(model.driven, seconds(1), ms(100))
    assert model.hung and model.powered
    pulse(model.driven, seconds(2), ms(3000))
    assert not model.powered and not model.hung
    pulse(model.driven, seconds(10), ms(100))
    assert model.powered and not model.hung
    assert reply(model, "AT") == b"\r\nOK\r\n"
    assert model.restarts == (ModemRestart(seconds(5) + ms(1), "pwrkey"),)


def test_pwrkey_does_nothing_to_a_hung_modem_that_ignores_it() -> None:
    model = lilygo()
    model.hang(pwrkey=False)
    pulse(model.driven, seconds(1), ms(3000))
    assert model.hung and model.powered
    assert model.restarts == ()
    assert reply(model, "AT") == b""


def test_a_pwrkey_pulse_begun_before_the_hang_does_not_end_after_it() -> None:
    model = lilygo()
    model.driven(0, 1)
    model.hang(pwrkey=False)
    model.driven(seconds(3).ns, 0)
    assert model.hung and model.powered
    # and the next pulse after RESET is timed from its own start
    pulse(model.reset_driven, seconds(4), ms(2000))
    model.driven(seconds(7).ns, 1)
    model.driven(seconds(7).ns + ms(100).ns, 0)
    assert model.powered


@pytest.mark.parametrize("pwrkey", [True, False])
def test_reset_restarts_a_hung_modem_in_command_mode(pwrkey: bool) -> None:
    model = lilygo()
    reply(model, "ATE1")
    reply(model, "AT+COPS=3,2")
    model.hang(pwrkey=pwrkey)
    pulse(model.reset_driven, seconds(1), ms(2600))
    assert not model.hung and model.powered and model.registered and not model.data_mode
    assert model.restarts == (ModemRestart(seconds(1) + ms(2601), "reset"),)
    # echo and format are back at their power-on values
    assert reply(model, "AT") == b"\r\nOK\r\n"
    assert b'+COPS: 0,0,"ESP32TL",7' in reply(model, "AT+COPS?")
    # PWRKEY works again: the later short pulse changes nothing, a long one switches it off
    pulse(model.driven, seconds(14), ms(100))
    assert model.powered
    pulse(model.driven, seconds(20), ms(3000))
    assert not model.powered


def test_reset_is_judged_at_release_and_at_the_profile_s_threshold() -> None:
    model = lilygo()
    reply(model, "ATE1")
    pulse(model.reset_driven, seconds(1), ms(1999))
    assert not model.restarts
    assert reply(model, "AT") == b"AT\r\n\r\nOK\r\n"
    # held, nothing has happened yet
    model.reset_driven(seconds(5).ns, 1)
    model.reset_driven(seconds(9).ns, 1)
    assert reply(model, "AT") == b"AT\r\n\r\nOK\r\n" and not model.restarts
    model.reset_driven(seconds(9).ns, None)  # an output that stops driving ends the pulse too
    assert model.restarts == (ModemRestart(seconds(9) + ms(1), "reset"),)
    pulse(model.reset_driven, seconds(20), ms(2000))
    assert len(model.restarts) == 2


def test_reset_is_active_high_at_the_pad() -> None:
    model = lilygo()
    # Low for 3 s, as an active-low RESET would be pressed: nothing.
    model.reset_driven(seconds(1).ns, 0)
    model.reset_driven(seconds(4).ns, 1)
    assert not model.restarts
    model.reset_driven(seconds(6).ns + ms(500).ns, 0)
    assert len(model.restarts) == 1


def test_reset_of_a_modem_that_is_off_does_nothing() -> None:
    model = lilygo()
    model.power_off()
    pulse(model.reset_driven, seconds(1), ms(3000))
    assert not model.powered and model.restarts == ()
    model = lilygo()
    model.hang(pwrkey=True)
    pulse(model.driven, seconds(1), ms(3000))
    restarts = model.restarts
    pulse(model.reset_driven, seconds(5), ms(2600))
    assert not model.powered and model.restarts == restarts


def test_a_loss_of_supply_ends_the_hang_and_a_later_start_has_pwrkey() -> None:
    now = [seconds(1).ns]
    model = Modem(
        lambda: now[0],
        pwrkey=LILYGO.lines["modem"]["pwrkey"],
        reset=LILYGO.lines["modem"]["reset"],
    )
    model.hang(pwrkey=False)
    model.lose_power()
    assert not model.hung and not model.powered
    model.restore_power()
    pulse(model.driven, seconds(2), ms(100))
    assert model.powered
    model.hang(pwrkey=False)
    now[0] = seconds(5).ns
    model.supply(False)
    assert not model.hung
    assert [(r.at, r.cause) for r in model.restarts] == [
        (seconds(1), "supply"),
        (seconds(5), "supply"),
    ]


def test_restarts_name_what_ended_each_run_and_a_start_is_no_restart() -> None:
    now = [0]
    model = Modem(lambda: now[0], pwrkey=LILYGO.lines["modem"]["pwrkey"])
    # Before the board's first instant, this says how the modem starts.
    model.power_off()
    assert not model.restarts
    now[0] = seconds(1).ns
    model.power_on()
    assert not model.restarts
    now[0] = seconds(2).ns
    model.power_on()  # on a running modem: a restart
    now[0] = seconds(3).ns
    model.power_off()
    model.power_off()  # already off
    assert [(r.at, r.cause) for r in model.restarts] == [
        (seconds(2), "test"),
        (seconds(3), "test"),
    ]


def test_a_route_watches_pwrkey_and_reset_through_lines(tmp_path: Path) -> None:
    now = [0]
    modem, lines, log = route(tmp_path, now)
    modem.hang(pwrkey=False)
    assert modem.hung and not modem.restarts
    assert "uart.modem.hang(pwrkey=False)" in "\n".join(log.lines())
    lines.driven(seconds(1).ns, [(4, 1)], frozenset({4}))
    lines.driven(seconds(4).ns, [(4, 0)], frozenset({4}))
    assert modem.hung
    lines.driven(seconds(5).ns, [(5, 1)], frozenset({5}))
    lines.driven(seconds(7).ns + ms(600).ns, [(5, 0)], frozenset({5}))
    assert not modem.hung and modem.powered
    assert modem.restarts == (ModemRestart(seconds(7) + ms(601), "reset"),)


def test_power_enable_has_no_effect_on_the_modem(tmp_path: Path) -> None:
    modem, lines, _ = route(tmp_path, [0])
    modem.hang()
    lines.driven(seconds(1).ns, [(12, 1)], frozenset({12}))
    lines.driven(seconds(2).ns, [(12, 0)], frozenset({12}))
    lines.driven(seconds(3).ns, [(12, 1)], frozenset({12}))
    assert lines.level("board.power_enable") == 1
    assert modem.powered and modem.hung and modem.restarts == ()


def dialled(tmp_path: Path, now: list[int]) -> tuple[ModemRoute, Modem, Internet]:
    """A route with its network, which has dialled and has an open LCP."""
    modem, _, _ = route(tmp_path, now)
    network = modem.network()
    model = modem.modem_model()
    reply(model, "ATD*99#", now[0])
    list(model.poll(now[0]))
    network.ppp.lcp_open = True
    return modem, model, network


def test_a_dropped_call_stays_registered_says_no_carrier_and_leaves_data_mode(
    tmp_path: Path,
) -> None:
    now = [seconds(1).ns]
    modem, model, network = dialled(tmp_path, now)
    modem.drop_call()
    assert modem.registered and modem.powered and not modem.data_mode and not network.active
    assert list(model.poll(now[0])) == [(now[0] + LATENCY_NS, b"\r\nNO CARRIER\r\n")]
    assert list(model.poll(now[0])) == []
    # command mode: AT works again, and the firmware can dial
    assert reply(model, "AT", now[0]) == b"\r\nOK\r\n"
    assert b"+CEREG: 0,1" in reply(model, "AT+CEREG?", now[0])
    assert reply(model, "ATD*99#", now[0]) == b"\r\nCONNECT\r\n"
    assert model.data_mode and network.active


def test_a_dropped_call_offers_a_terminate_request_first_when_the_test_asks(
    tmp_path: Path,
) -> None:
    now = [seconds(1).ns]
    modem, model, _ = dialled(tmp_path, now)
    modem.drop_call(terminate=True)
    first, second = list(model.poll(now[0]))
    assert first[0] == second[0] == now[0] + LATENCY_NS
    assert first[1].startswith(b"\x7e\xff}#\xc0!}%")  # LCP, code 5, escaped
    assert second[1] == b"\r\nNO CARRIER\r\n"
    assert modem.registered and not modem.data_mode


def test_a_call_dropped_without_terminate_offers_no_terminate_request(tmp_path: Path) -> None:
    modem, model, _ = dialled(tmp_path, [0])
    modem.drop_call(terminate=False)
    assert [data for _, data in model.poll(0)] == [b"\r\nNO CARRIER\r\n"]


def test_a_dropped_call_goes_out_through_the_link_in_the_test_s_turn(tmp_path: Path) -> None:
    now = [seconds(1).ns]
    modem, _, _ = dialled(tmp_path, now)
    link = BoardLink(LILYGO.name, [modem])
    link.receive(RunnerHello(2, "esp32", "emulated-fifo-write", "revision"))
    link.receive(Sync(now[0]))
    modem.drop_call()
    outputs = link.receive(Sync(now[0] + 1))
    assert link.error is None, link.error
    assert any(getattr(output, "data", None) == b"\r\nNO CARRIER\r\n" for output in outputs)
    assert modem.source is not None and modem.source.quiet_until() is None


def test_lose_registration_stays_silent(tmp_path: Path) -> None:
    modem, model, _ = dialled(tmp_path, [0])
    modem.lose_registration()
    assert list(model.poll(0)) == []
    assert not modem.registered and not modem.data_mode


def test_drop_call_refuses_a_modem_with_no_call_and_a_terminate_with_no_ppp(
    tmp_path: Path,
) -> None:
    modem, _, _ = route(tmp_path, [0])
    with pytest.raises(SourceError, match=r"modem\.drop_call: the modem is not in data mode"):
        modem.drop_call()
    assert modem.source is None
    with pytest.raises(TypeError, match="terminate is 1, not True or False"):
        Modem(lambda: 0).drop_call(terminate=1)  # type: ignore[arg-type]
    model = Modem(lambda: 0)
    reply(model, "ATD*99#")
    with pytest.raises(SourceError, match=r"terminate needs modem\.network\(\)"):
        model.drop_call(terminate=True)
    assert model.data_mode
    model.drop_call()
    assert [data for _, data in model.poll(0)] == [b"\r\nNO CARRIER\r\n"]


@pytest.mark.parametrize("after", ["hang", "lose_power"])
def test_a_hang_or_a_power_loss_takes_back_what_a_dropped_call_had_queued(
    tmp_path: Path, after: str
) -> None:
    modem, model, _ = dialled(tmp_path, [0])
    modem.drop_call()
    getattr(modem, after)()
    assert list(model.poll(0)) == []


def test_drop_call_refuses_a_terminate_before_lcp_is_open(tmp_path: Path) -> None:
    modem, _, _ = route(tmp_path, [0])
    network = modem.network()
    model = modem.modem_model()
    reply(model, "ATD*99#")
    assert not network.ppp.lcp_open
    with pytest.raises(SourceError, match="terminate needs LCP open"):
        modem.drop_call(terminate=True)
    assert model.data_mode and network.active


LCP, IPCP = 0xC021, 0x8021
NO_CARRIER = b"\r\nNO CARRIER\r\n"


def sent(outputs: Iterable[tuple[int, bytes]]) -> list[bytes]:
    """What the modem sends, each frame unframed and each text as it is."""
    return [unframe(data) if data.startswith(b"\x7e") else data for _, data in outputs]


def open_lcp(model: Modem, network: Internet, t: int) -> None:
    """The device and the far end acknowledge each other's LCP Configure-Request at `t`."""
    model.receive(t, control(LCP, 1, 7))
    model.receive(t, control(LCP, 2, network.ppp._requests[LCP][0]))
    assert network.ppp.lcp_open


def open_ipcp(model: Modem, network: Internet, t: int) -> None:
    open_lcp(model, network, t)
    ident, options = network.ppp._requests[IPCP]
    model.receive(t, control(IPCP, 2, ident, options))
    model.receive(t, control(IPCP, 1, 8, b"\x03\x06\x0a\x40\0\x02"))
    assert network.ppp.ipcp_open


def refusing(tmp_path: Path, stage: str) -> tuple[ModemRoute, Modem, Internet]:
    """A route with its network, which refuses PPP at `stage`, and a dial at 1 s."""
    modem, _, _ = route(tmp_path, [seconds(1).ns])
    network = modem.network()
    modem.refuse_ppp(stage)  # type: ignore[arg-type]
    model = modem.modem_model()
    assert reply(model, "ATD*99#", seconds(1).ns) == b"\r\nCONNECT\r\n"
    return modem, model, network


def test_a_call_refused_at_lcp_hangs_up_at_the_devices_terminate_request(tmp_path: Path) -> None:
    modem, model, network = refusing(tmp_path, "lcp")
    # the far end asks nothing and answers none of the device's Configure-Requests
    assert list(model.poll(seconds(1).ns)) == []
    for ident, at in ((1, 2), (2, 8), (3, 14)):
        assert list(model.receive(seconds(at).ns, control(LCP, 1, ident))) == []
    assert model.data_mode and not network.ppp.lcp_open
    # the device gives up: its Terminate-Request is acknowledged, then NO CARRIER
    gave_up = seconds(30).ns
    outputs = list(model.receive(gave_up, control(LCP, 5, 4)))
    assert [t for t, _ in outputs] == [gave_up + LATENCY_NS] * 2
    assert sent(outputs) == [b"\x06\x04\x00\x04", NO_CARRIER]
    assert not modem.data_mode and modem.registered and modem.powered
    assert model.mode_changes == (
        ModeChange(seconds(1), "data", "dial"),
        ModeChange(seconds(30), "command", "ppp refused"),
    )
    # the link never came up, so it records nothing; the modem is back in command mode
    assert network.link_changes == [] and not network.active
    assert reply(model, "AT", gave_up) == b"\r\nOK\r\n"
    assert b"+CEREG: 0,1" in reply(model, "AT+CEREG?", gave_up)


def test_a_call_refused_at_ipcp_opens_lcp_and_hangs_up_at_the_terminate_ack(
    tmp_path: Path,
) -> None:
    modem, model, network = refusing(tmp_path, "ipcp")
    assert list(model.poll(seconds(1).ns)) == []
    open_lcp(model, network, seconds(2).ns)
    # the device's first IPCP Configure-Request is answered with an LCP Terminate-Request
    outputs = list(model.receive(seconds(3).ns, control(IPCP, 1, 9, b"\x03\x06\0\0\0\0")))
    [terminate] = sent(outputs)
    assert terminate[0] == 5 and terminate[2:] == b"\x00\x04"
    assert model.data_mode and network.ppp.lcp_open and not network.ppp.ipcp_open
    # lwIP's Terminate-Ack ends the negotiation: NO CARRIER, and command mode, registered
    assert sent(model.receive(seconds(4).ns, control(LCP, 6, terminate[1]))) == [NO_CARRIER]
    assert not modem.data_mode and modem.registered
    assert [(c.at, c.cause) for c in model.mode_changes] == [
        (seconds(1), "dial"),
        (seconds(4), "ppp refused"),
    ]
    assert network.link_changes == [] and network.ppp.ipcp_opened == 0
    assert reply(model, "AT", seconds(4).ns) == b"\r\nOK\r\n"


def end_refused(model: Modem, network: Internet, stage: str, t: int) -> None:
    """The device goes through a call refused at `stage` from its dial at `t` to NO CARRIER."""
    list(model.poll(t))
    if stage == "lcp":
        model.receive(t, control(LCP, 1, 1))
        assert sent(model.receive(t, control(LCP, 5, 2)))[-1] == NO_CARRIER
        return
    open_lcp(model, network, t)
    [terminate] = sent(model.receive(t, control(IPCP, 1, 9, b"\x03\x06\0\0\0\0")))
    assert terminate[0] == 5
    assert sent(model.receive(t, control(LCP, 6, terminate[1]))) == [NO_CARRIER]


@pytest.mark.parametrize("stage", ["lcp", "ipcp"])
def test_a_dial_after_accept_ppp_comes_up(tmp_path: Path, stage: str) -> None:
    modem, model, network = refusing(tmp_path, stage)
    end_refused(model, network, stage, seconds(2).ns)
    assert [c.cause for c in model.mode_changes] == ["dial", "ppp refused"]
    # refused again at the next dial: each attempt has its own entry
    reply(model, "ATD*99#", seconds(3).ns)
    end_refused(model, network, stage, seconds(4).ns)
    modem.accept_ppp()
    reply(model, "ATD*99#", seconds(5).ns)
    list(model.poll(seconds(5).ns))
    open_ipcp(model, network, seconds(6).ns)
    assert model.data_mode and not network.negotiation_failed
    assert [c.cause for c in model.mode_changes] == [
        "dial",
        "ppp refused",
        "dial",
        "ppp refused",
        "dial",
    ]
    assert [(c.at, c.up, c.cause) for c in network.link_changes] == [
        (seconds(6), True, "IPCP open")
    ]


def test_accept_ppp_leaves_a_refused_call_refused_until_it_ends(tmp_path: Path) -> None:
    modem, model, network = refusing(tmp_path, "ipcp")
    list(model.poll(seconds(1).ns))
    open_lcp(model, network, seconds(2).ns)
    modem.accept_ppp()
    # the call connected under the refusal keeps it: IPCP still gets a Terminate-Request
    assert network.ppp.refuse == "ipcp"
    [terminate] = sent(model.receive(seconds(3).ns, control(IPCP, 1, 9, b"\x03\x06\0\0\0\0")))
    assert terminate[0] == 5 and terminate[2:] == b"\x00\x04"
    assert sent(model.receive(seconds(4).ns, control(LCP, 6, terminate[1]))) == [NO_CARRIER]
    # and the next dial is accepted
    reply(model, "ATD*99#", seconds(5).ns)
    assert network.ppp.refuse is None


def test_a_session_already_up_is_not_touched_and_the_refusal_outlives_a_restart(
    tmp_path: Path,
) -> None:
    modem, _, _ = route(tmp_path, [seconds(1).ns])
    network = modem.network()
    model = modem.modem_model()
    reply(model, "ATD*99#", seconds(1).ns)
    list(model.poll(seconds(1).ns))
    open_ipcp(model, network, seconds(1).ns)
    modem.refuse_ppp("ipcp")
    # the call that is up goes on: the refusal is for the next dial
    assert network.ppp.refuse is None and network.ppp.ipcp_open and model.data_mode
    echo = list(model.receive(seconds(2).ns, control(LCP, 9, 30, b"\0\0\0\0")))
    assert sent(echo)[0][0] == 10  # Echo-Reply
    # the refusal is the network's: the modem's restart keeps it
    modem.power_on()
    reply(model, "ATD*99#", seconds(3).ns)
    assert network.ppp.refuse == "ipcp"


def test_an_escape_from_a_refused_call_is_an_escape(tmp_path: Path) -> None:
    modem, model, network = refusing(tmp_path, "lcp")
    model.receive(seconds(1).ns, control(LCP, 1, 1))
    model.receive(seconds(3).ns, b"+++")
    assert list(model.poll(seconds(4).ns)) == [(seconds(4).ns, b"\r\nOK\r\n")]
    assert [c.cause for c in model.mode_changes] == ["dial", "escape"]
    assert modem.registered and network.link_changes == []


def test_refuse_ppp_needs_the_network_and_a_stage(tmp_path: Path) -> None:
    modem, _, _ = route(tmp_path, [0])
    with pytest.raises(SourceError, match=r"modem\.refuse_ppp: needs modem\.network\(\)"):
        modem.refuse_ppp("lcp")
    assert modem.source is None  # a refused first call selects no model
    network = modem.network()
    with pytest.raises(ValueError, match="stage is 'LCP', not 'lcp' or 'ipcp'"):
        modem.refuse_ppp("LCP")  # type: ignore[arg-type]
    with pytest.raises(SourceError, match=r"needs modem\.network"):
        Modem(lambda: 0).refuse_ppp("ipcp")
    modem.accept_ppp()  # nothing refused: nothing to undo
    reply(modem.modem_model(), "ATD*99#")
    assert modem.modem_model().data_mode and network.ppp.refuse is None


@pytest.mark.parametrize("hung", [False, True])
def test_a_command_stuck_to_ppp_bytes_is_lost_whole(hung: bool) -> None:
    model = Modem(lambda: 0)
    if hung:
        model.hang()
    before = len(model.commands)
    assert list(model.receive(0, b"\x7e\xff\x03PPP\x7eAT\r")) == []
    assert len(model.commands) == before
    # the terminator cleared the line: the next command is read
    assert reply(model, "AT") == (b"" if hung else b"\r\nOK\r\n")
    assert [c.text for c in model.commands] == ["AT"]


def test_the_model_refuses_a_reset_line_with_two_thresholds(tmp_path: Path) -> None:
    lines = Lines(LILYGO.name, LILYGO.lines, lambda: 0)
    modem = ModemRoute(
        "uart.modem",
        Wire(tx=26, rx=27, baud=115200),
        clock=recording.EMULATED,
        directory=tmp_path,
        now=lambda: 0,
        lines=lines,
        pins={**LILYGO.lines["modem"], "reset": LineRoute(5, active=1, on_ms=50, off_ms=2500)},
    )
    with pytest.raises(SourceError, match="needs reset with pulse_ms in the profile"):
        modem.power_on()
    assert modem.source is None


def test_a_reset_line_with_no_timing_is_only_observed(tmp_path: Path) -> None:
    now = [0]
    lines = Lines(LILYGO.name, LILYGO.lines, lambda: now[0])
    modem = ModemRoute(
        "uart.modem",
        Wire(tx=26, rx=27, baud=115200),
        clock=recording.EMULATED,
        directory=tmp_path,
        now=lambda: now[0],
        lines=lines,
        pins={**LILYGO.lines["modem"], "reset": LineRoute(5)},
    )
    modem.hang()
    lines.driven(seconds(1).ns, [(5, 1)], frozenset({5}))
    lines.driven(seconds(4).ns, [(5, 0)], frozenset({5}))
    assert modem.hung and not modem.restarts


@pytest.mark.parametrize("second", [True, False])
def test_a_second_hang_is_refused_and_keeps_the_first_s_choice(second: bool) -> None:
    model = lilygo()
    model.hang(pwrkey=False)
    with pytest.raises(SourceError, match=r"modem\.hang: the modem is hung already"):
        model.hang(pwrkey=second)
    pulse(model.driven, seconds(1), ms(3000))
    assert model.hung and model.powered
    # a restart ends it, and the modem can hang again
    pulse(model.reset_driven, seconds(5), ms(2600))
    model.hang()
    assert model.hung


def test_a_wrong_and_an_unset_clock_survive_a_power_cycle() -> None:
    now = [0]
    world = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    model = Modem(lambda: now[0], world=lambda: world)
    model.clock(wrong_by=hours(-1), zone=hours(2))
    now[0] = seconds(5).ns
    model.power_off()
    model.power_on()
    assert b'"26/01/01,13:00:07+08"' in reply(model, "AT+CCLK?", seconds(7).ns)
    # set at 10 s and cycled at 20 s, it goes on from the first: the cycle does not start it again
    now[0] = seconds(10).ns
    model.clock_not_set(reads=datetime(2000, 1, 1, tzinfo=UTC))
    now[0] = seconds(20).ns
    model.power_off()
    model.power_on()
    assert b'"00/01/01,00:00:15"' in reply(model, "AT+CCLK?", seconds(25).ns)


def test_reset_takes_its_polarity_and_threshold_from_the_profile() -> None:
    model = Modem(lambda: 0, reset=LineRoute(5, active=0, pulse_ms=500))
    # high is the idle level here, however long
    model.reset_driven(seconds(1).ns, 1)
    model.reset_driven(seconds(5).ns, 0)
    model.reset_driven(seconds(5).ns + ms(499).ns, 1)
    assert not model.restarts
    model.reset_driven(seconds(6).ns, 0)
    model.reset_driven(seconds(6).ns + ms(500).ns, 1)
    assert model.restarts == (ModemRestart(seconds(6) + ms(501), "reset"),)


def test_reset_of_a_modem_in_data_mode_ends_the_call_and_returns_to_command_mode(
    tmp_path: Path,
) -> None:
    now = [seconds(1).ns]
    modem, model, network = dialled(tmp_path, now)
    assert modem.data_mode and network.active
    pulse(model.reset_driven, seconds(2), ms(2600))
    assert not modem.data_mode and not network.active
    assert modem.powered and modem.registered
    assert reply(model, "AT", seconds(5).ns) == b"\r\nOK\r\n"
    assert reply(model, "ATD*99#", seconds(5).ns) == b"\r\nCONNECT\r\n"


def test_the_test_s_power_calls_end_a_hang_and_restore_power_does_not() -> None:
    model = lilygo()
    model.hang(pwrkey=False)
    model.restore_power()
    assert model.hung
    pulse(model.driven, seconds(1), ms(3000))
    assert model.hung and model.powered
    # power_on restarts it: it answers, and PWRKEY works again
    model.power_on()
    assert not model.hung and model.powered
    assert reply(model, "AT") == b"\r\nOK\r\n"
    pulse(model.driven, seconds(5), ms(3000))
    assert not model.powered
    # power_off ends it too: the next start has PWRKEY, and is not hung
    model.power_on()
    model.hang(pwrkey=False)
    model.power_off()
    assert not model.hung and not model.powered
    pulse(model.driven, seconds(10), ms(100))
    assert model.powered and not model.hung
    assert reply(model, "AT") == b"\r\nOK\r\n"


def test_a_route_and_a_bare_model_start_from_the_same_world(tmp_path: Path) -> None:
    modem, _, _ = route(tmp_path, [0])
    modem.signal(dbm=-73)
    assert reply(modem.modem_model(), "AT+CCLK?") == reply(Modem(lambda: 0), "AT+CCLK?")


def test_the_clock_and_ntp_tell_the_same_time_with_their_defaults() -> None:
    model = Modem(lambda: 0, data=Internet(lambda: 0))
    assert isinstance(model.data, Internet)
    answer = model.data.ntp.on_datagram(b"\x23" + bytes(47))
    assert answer is not None
    seconds_since_1900 = struct.unpack(">I", answer[40:44])[0]
    told = NTP_EPOCH + timedelta(seconds=seconds_since_1900)
    assert f"{told:%y/%m/%d,%H:%M:%S}".encode() in reply(model, "AT+CCLK?")


def test_the_modems_interface_has_the_name_the_link_reports_its_errors_with(
    tmp_path: Path,
) -> None:
    modem, _, _ = route(tmp_path, [0])
    assert modem.name == "uart.modem"


def test_each_dial_is_a_mode_change_stamped_as_its_command_with_its_result() -> None:
    model = Modem(lambda: 0)
    model.lose_registration()
    assert reply(model, "ATD*99#", 5) == b"\r\nNO CARRIER\r\n"
    model.register()
    assert reply(model, 'AT+CGDATA="PPP",1', 7) == b"\r\nCONNECT\r\n"
    assert model.mode_changes == (
        ModeChange(Duration(5), "command", "no carrier"),
        ModeChange(Duration(7), "data", "dial"),
    )
    assert [c.at for c in model.commands] == [Duration(5), Duration(7)]
    # A hung modem answers no dial, so the dial has no result.
    model = Modem(lambda: 0)
    model.hang()
    assert reply(model, "ATD*99#", 9) == b"" and model.mode_changes == ()


def test_an_escape_is_a_mode_change_only_once_it_takes_effect(tmp_path: Path) -> None:
    # Without a network, at the third plus; never in `commands`.
    model = Modem(lambda: 0)
    model.receive(0, b"ATD*99#\r\n~PPP~++")
    assert [c.cause for c in model.mode_changes] == ["dial"]
    model.receive(40, b"+AT\r\n")
    assert model.mode_changes == (
        ModeChange(Duration(0), "data", "dial"),
        ModeChange(Duration(40), "command", "escape"),
    )
    assert [c.text for c in model.commands] == ["ATD*99#", "AT"]
    # With one, a +++ within the guard time is PPP payload and no mode change; one guarded by a
    # second of silence on each side is one, at the instant its OK is sent.
    modem, _, _ = route(tmp_path, [0])
    modem.network()
    model = modem.modem_model()
    reply(model, "ATD*99#")
    model.receive(ms(500).ns, b"+++")
    model.receive(ms(600).ns, b"~")
    assert model.data_mode and [c.cause for c in model.mode_changes] == ["dial"]
    model.receive(seconds(2).ns, b"+++")
    assert [c.cause for c in model.mode_changes] == ["dial"]
    assert list(model.poll(seconds(3).ns)) == [(seconds(3).ns, b"\r\nOK\r\n")]
    assert model.mode_changes == (
        ModeChange(Duration(0), "data", "dial"),
        ModeChange(seconds(3), "command", "escape"),
    )
    assert [c.text for c in model.commands] == ["ATD*99#"]


@pytest.mark.parametrize(
    ("end", "cause"),
    [
        ("drop_call", "drop"),
        ("hang", "hang"),
        ("lose_registration", "registration"),
        ("lose_power", "restart"),
        ("power_off", "restart"),
        ("power_on", "restart"),
    ],
)
def test_the_test_s_calls_that_end_data_mode_say_why(
    tmp_path: Path, end: str, cause: ModeCause
) -> None:
    now = [seconds(1).ns]
    modem, model, _ = dialled(tmp_path, now)
    now[0] = seconds(4).ns
    getattr(modem, end)()
    assert model.mode_changes == (
        ModeChange(seconds(1), "data", "dial"),
        ModeChange(seconds(4), "command", cause),
    )
    # Each change is one: ending what has already ended is none.
    modem.lose_registration()
    assert len(model.mode_changes) == 2


def test_a_pwrkey_restart_ends_data_mode_at_the_restart_s_instant() -> None:
    model = lilygo()
    reply(model, "ATD*99#", seconds(1).ns)
    pulse(model.driven, seconds(2), ms(3000))
    assert model.restarts == (ModemRestart(seconds(5) + ms(1), "pwrkey"),)
    assert model.mode_changes == (
        ModeChange(seconds(1), "data", "dial"),
        ModeChange(seconds(5) + ms(1), "command", "restart"),
    )
    # The start that follows is in command mode, as the modem was: no change.
    pulse(model.driven, seconds(10), ms(100))
    assert model.powered and len(model.mode_changes) == 2


def test_a_reset_restart_and_a_loss_in_command_mode() -> None:
    model = lilygo()
    reply(model, "ATD*99#", seconds(1).ns)
    pulse(model.reset_driven, seconds(2), ms(2600))
    assert model.mode_changes[1:] == [ModeChange(seconds(4) + ms(601), "command", "restart")]
    # In command mode, functionality and a loss add no entry.
    assert reply(model, "AT+CFUN=0", seconds(5).ns) == b"\r\nOK\r\n"
    model.hang()
    model.lose_power()
    assert len(model.mode_changes) == 2


def test_the_next_mode_change_is_a_condition_from_this_call(tmp_path: Path) -> None:
    now = [seconds(1).ns]
    modem, model, _ = dialled(tmp_path, now)
    any_change = modem.next_mode_change()
    into_data = modem.next_mode_change("data")
    assert repr(any_change) == "the modem's next mode change"
    assert repr(into_data) == "the modem's next change to data mode"
    assert any_change() is None and into_data() is None
    with pytest.raises(TypeError, match="call the condition"):
        bool(any_change)
    modem.drop_call()
    dropped = ModeChange(seconds(1), "command", "drop")
    assert any_change() == dropped and into_data() is None
    model.lose_registration()
    reply(model, "ATD*99#", seconds(2).ns)
    assert into_data() is None
    model.register()
    reply(model, "ATD*99#", seconds(3).ns)
    dial = ModeChange(seconds(3), "data", "dial")
    assert into_data() == dial and any_change() == dropped
    assert modem.next_mode_change("command")() is None
    assert modem.mode_changes == model.mode_changes


@pytest.mark.parametrize("mode", ["Data", "escape", 1])
def test_next_mode_change_refuses_what_is_no_mode(tmp_path: Path, mode: object) -> None:
    modem, _, _ = dialled(tmp_path, [0])
    with pytest.raises(ValueError, match=r"^modem.next_mode_change: mode is .*, not 'command'"):
        modem.next_mode_change(mode)  # type: ignore[arg-type]


def test_mode_changes_need_the_modem_model(tmp_path: Path) -> None:
    modem, _, _ = route(tmp_path, [0])
    with pytest.raises(SourceError, match="has no modem model"):
        modem.next_mode_change()
    assert modem.source is None


def clocked() -> tuple[Modem, list[int]]:
    now = [0]
    model = Modem(
        lambda: now[0],
        pwrkey=LILYGO.lines["modem"]["pwrkey"],
        reset=LILYGO.lines["modem"]["reset"],
    )
    return model, now


def test_a_pwrkey_recovery_is_an_off_and_an_on_each_at_its_release_and_a_millisecond() -> None:
    model, _ = clocked()
    pulse(model.driven, seconds(2), ms(3000))
    pulse(model.driven, seconds(10), ms(100))
    assert model.power_changes == (
        ModemPower(seconds(5) + ms(1), False, "pwrkey"),
        ModemPower(seconds(10) + ms(101), True, "pwrkey"),
    )
    # restarts keeps its one entry for the run that ended
    assert model.restarts == (ModemRestart(seconds(5) + ms(1), "pwrkey"),)


def test_a_reset_restart_and_power_on_of_a_running_modem_change_no_power() -> None:
    model, now = clocked()
    pulse(model.reset_driven, seconds(1), ms(2600))
    now[0] = seconds(5).ns
    model.power_on()
    assert [r.cause for r in model.restarts] == ["reset", "test"]
    assert not model.power_changes


def test_the_supply_s_loss_is_an_off_and_the_next_start_is_pwrkey_s() -> None:
    model, now = clocked()
    now[0] = seconds(1).ns
    model.lose_power()
    # off already: losing the supply again, or the board's, changes nothing
    model.lose_power()
    model.supply(False)
    model.supply(True)
    now[0] = seconds(2).ns
    model.restore_power()
    pulse(model.driven, seconds(3), ms(100))
    now[0] = seconds(6).ns
    model.supply(False)
    assert model.power_changes == (
        ModemPower(seconds(1), False, "supply"),
        ModemPower(seconds(3) + ms(101), True, "pwrkey"),
        ModemPower(seconds(6), False, "supply"),
    )


def test_the_test_s_power_calls_change_power_once_and_the_start_is_no_entry() -> None:
    model, now = clocked()
    # Before the board's first instant, this says how the modem starts.
    model.power_off()
    assert not model.power_changes
    now[0] = seconds(1).ns
    model.power_off()  # off already
    model.power_on()
    model.power_on()  # on already: a restart, but no change of power
    now[0] = seconds(2).ns
    model.power_off()
    model.power_off()
    assert model.power_changes == (
        ModemPower(seconds(1), True, "test"),
        ModemPower(seconds(2), False, "test"),
    )


def test_a_pulse_that_switches_nothing_is_no_entry() -> None:
    model, now = clocked()
    # too short to switch a running modem off, and a hung modem that ignores PWRKEY
    pulse(model.driven, seconds(1), ms(100))
    model.hang(pwrkey=False)
    pulse(model.driven, seconds(2), ms(3000))
    now[0] = seconds(6).ns
    model.power_off()
    # RESET on a modem that is off, and PWRKEY with no supply
    pulse(model.reset_driven, seconds(7), ms(2600))
    now[0] = seconds(10).ns
    model.lose_power()
    pulse(model.driven, seconds(11), ms(100))
    assert model.power_changes == (ModemPower(seconds(6), False, "test"),)


def test_the_next_power_change_is_a_condition_from_this_call(tmp_path: Path) -> None:
    now = [seconds(1).ns]
    modem, _, _ = route(tmp_path, now)
    modem.signal(dbm=-73)
    model = modem.modem_model()
    model.power_off()
    any_change = modem.next_power_change()
    on = modem.next_power_change(True)
    off = modem.next_power_change(powered=False)
    assert repr(any_change) == "the modem's next power change"
    assert repr(on) == "the modem's next power-on"
    assert repr(off) == "the modem's next power-off"
    assert any_change() is None and on() is None and off() is None
    with pytest.raises(TypeError, match="call the condition"):
        bool(any_change)
    pulse(model.driven, seconds(2), ms(100))
    started = ModemPower(seconds(2) + ms(101), True, "pwrkey")
    assert any_change() == started and on() == started and off() is None
    now[0] = seconds(4).ns
    modem.lose_power()
    lost = ModemPower(seconds(4), False, "supply")
    assert off() == lost and any_change() == started
    assert modem.next_power_change()() is None
    assert modem.power_changes == model.power_changes
    assert model.power_changes == (ModemPower(seconds(1), False, "test"), started, lost)


@pytest.mark.parametrize("powered", [1, 0, "on", "True"])
def test_next_power_change_refuses_what_is_no_bool(tmp_path: Path, powered: object) -> None:
    modem, _, _ = route(tmp_path, [0])
    modem.signal(dbm=-73)
    with pytest.raises(
        ValueError, match=r"^modem.next_power_change: powered is .*, not True, False or None$"
    ):
        modem.next_power_change(powered)  # type: ignore[arg-type]


def test_power_changes_need_the_modem_model(tmp_path: Path) -> None:
    modem, _, _ = route(tmp_path, [0])
    with pytest.raises(SourceError, match="has no modem model"):
        modem.next_power_change()
    with pytest.raises(SourceError, match="has no modem model"):
        _ = modem.power_changes
    assert modem.source is None
