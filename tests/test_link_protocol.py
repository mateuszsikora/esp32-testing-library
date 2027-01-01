"""The link protocol's codec and handshake (`docs/protocol.md`), without a runner."""

import base64
import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from esp32tl.link import protocol
from esp32tl.link.protocol import (
    MAX_LINE,
    Adc,
    ChipReset,
    Console,
    ConsoleRx,
    EthRx,
    EthTx,
    FlashDump,
    FlashDumpAck,
    FlashWrite,
    FlashWriteAck,
    GpioIn,
    GpioOut,
    HarnessHello,
    HciRx,
    HciTx,
    Message,
    Power,
    ProtocolError,
    Release,
    Reset,
    RunnerHello,
    SdCardAck,
    SdCardChange,
    SdClear,
    SdFault,
    SdLost,
    SdOp,
    SdStallStats,
    Sender,
    Sleep,
    Stats,
    Stop,
    Sync,
    UartCfg,
    UartRx,
    UartStats,
    UartTx,
    Uptime,
    Wait,
    Warn,
    WifiAp,
    WifiLink,
    WifiSta,
    WifiStats,
    as_json,
    decode,
    encode,
    handshake,
)

ROOT = Path(__file__).resolve().parent.parent

EVERY_MESSAGE: list[tuple[Sender, Message]] = [
    ("runner", RunnerHello(2, "esp32", "emulated-fifo-write", "8c65215" + "0" * 33)),
    ("runner", UartTx(7, 1_500_000_000, 1, (26,), 115200, b"AT\r")),
    ("runner", UartTx(8, 1_500_000_000, 1, (), None, b"\x00\xff")),
    ("runner", UartCfg(3, 312_456_789, 1, (4,), 5, 9600)),
    ("runner", UartCfg(4, 312_456_789, 2, (), None, None)),
    ("runner", GpioOut(9, 2_000_000_000, ((4, 1), (5, 0)), (4,), (4,))),
    ("runner", Reset(12, 4_100_000_000, 12, 0x8004_0004)),
    ("runner", WifiLink(13, 4_200_000_000, True)),
    ("runner", WifiLink(14, 4_300_000_000, False)),
    ("runner", EthTx(13, 4_200_000_000, b"\xff" * 6 + b"\x24\x6f\x28\x00\x11\x22\x08\x06")),
    ("runner", HciTx(14, 4_300_000_000, b"\x01\x03\x0c\x00")),
    ("runner", HciTx(15, 4_300_000_000, b"\x02" * protocol.HCI_MAX)),
    (
        "runner",
        Stats(5, "stop", 0, 2, (), 0, 0, 0, 0, 9, wifi=WifiStats(3, 0, 2, 1, 0)),
    ),
    ("runner", SdOp(2_100_000_000, 1, "write", (541, 541), "error", None, False)),
    ("runner", SdOp(2_200_000_000, 2, "erase", (64, 127), "delay", 250_000_000, True)),
    ("runner", SdOp(2_300_000_000, 3, "write", (541, 541), "observe", None, True)),
    ("runner", SdLost(2_400_000_000, 2, 541, "old")),
    ("runner", SdLost(2_500_000_000, 2, 541, "unreadable")),
    ("runner", Sync(2_000_000_000)),
    ("runner", Console(812_345_678, b"Hello world!\n")),
    ("runner", SdCardAck(2_500_000_000, "/tmp/card.img")),
    ("runner", SdCardAck(2_600_000_000, None, "/tmp/b.img: the slot holds /tmp/card.img already")),
    ("runner", FlashDumpAck(2_700_000_000)),
    ("runner", FlashDumpAck(2_700_000_000, "/tmp/flash.bin: no space left on device")),
    ("runner", FlashWriteAck(2_700_000_000)),
    ("runner", FlashWriteAck(2_700_000_000, "/tmp/nvs-9000.bin: No such file or directory")),
    ("runner", Uptime(49_000_000, 48_000_000, 49_000_000)),
    ("runner", Uptime(1_000_000, 0, 0)),
    ("runner", Uptime(2_000_000, None, None)),
    ("runner", Sleep(3_000_000, 2_000_000, 3_000_000, ("timer",))),
    ("runner", Sleep(3_000_000, 2_000_000, 2_600_001, ("ext0", "timer"))),
    ("runner", Sleep(3_000_000, 2_000_000, 3_000_000, ())),
    # a C3 or C6 that armed its deep-sleep GPIO wake beside the timer
    ("runner", Sleep(3_000_000, 2_000_000, 3_000_000, ("gpio", "timer"))),
    ("runner", Warn(1_000_000_000, "frm_err", "baud", port=1, pin=5, baud=115200, nbytes=3)),
    ("runner", Warn(1_000_000_000, "a kind of a later version", "detail")),
    (
        "runner",
        Stats(
            12_000_000_000,
            "emulator",
            1,
            13,
            (UartStats(1, 0, 864, 0, 0), UartStats(2, 5, 0, 1, 2)),
            72,
            0,
            3,
            40,
            31_000_000_000,
            stop="Unimplemented",
            detail="Unimplemented(0x40080000)",
        ),
    ),
    ("harness", HarnessHello(2, "esp32", "esp32-devkitc", (4, 5))),
    ("harness", HarnessHello(2, "esp32", "esp32-devkitc")),
    ("harness", UartRx(2_000_000_000, 5, 9600, b"$GPGGA*6E\r\n")),
    ("harness", GpioIn(3_000_000_000, ((33, 1),))),
    ("harness", Release(3_500_000_000, (33,))),
    ("harness", Adc(3_000_000_000, 34, 1.25)),
    ("harness", EthRx(4_201_000_000, bytes(14))),
    ("harness", HciRx(4_301_000_000, b"\x04\x0e\x04\x01\x03\x0c\x00")),
    ("harness", HciRx(4_301_000_000, b"\x04")),
    ("harness", ConsoleRx(2_000_000_000, b"help\n")),
    ("harness", ConsoleRx(2_000_000_000, b"")),
    ("harness", WifiAp(5_000_000_000, False)),
    ("harness", WifiAp(6_000_000_000, True)),
    ("harness", WifiSta(6_000_000_000, False)),
    ("harness", WifiSta(7_000_000_000, True)),
    ("harness", Power(7_000_000_000, False)),
    ("harness", Power(8_000_000_000, True)),
    ("harness", ChipReset(9_000_000_000)),
    ("harness", ChipReset(9_000_000_000, 12, 0x8004_0004)),
    ("harness", ChipReset(9_000_000_000, 16)),
    ("harness", SdFault(2_500_000_000, 1, "write", "error", count=1)),
    ("harness", SdFault(0, 2, "read", "delay", 50_000_000, None, (0, 63))),
    ("harness", SdFault(0, 3, "erase", "observe", None, 4, (8, 15))),
    ("harness", SdFault(0, 4, "write", "delay", 50_000_000, None, None, "old")),
    ("harness", SdFault(0, 5, "write", "delay", 50_000_000, 1, (8, 8), "unreadable")),
    ("harness", SdClear(3_000_000_000, (1, 2))),
    ("harness", SdClear(3_000_000_000)),
    ("harness", SdCardChange(7_000_000_000, "/tmp/card.img")),
    ("harness", SdCardChange(8_000_000_000, None)),
    ("harness", FlashDump()),
    ("harness", FlashWrite(0x9000, "/tmp/esp32tl-x1/nvs-9000.bin")),
    ("harness", Wait(9, 3_000_000_000, 1_000_000)),
    ("harness", Wait(0, None, None)),
    ("harness", Stop()),
]


@pytest.mark.parametrize(("sender", "message"), EVERY_MESSAGE)
def test_every_message_goes_through_the_codec_unchanged(sender: Sender, message: Message) -> None:
    line = encode(message)
    assert line.endswith(b"\n") and line.count(b"\n") == 1
    assert decode(line, sender) == message


def protocol_examples() -> list[dict[str, Any]]:
    """The JSON objects in the code blocks of `docs/protocol.md`."""
    text = (ROOT / "docs" / "protocol.md").read_text()
    examples = []
    decoder = json.JSONDecoder()
    for block in re.findall(r"```json\n(.*?)```", text, re.DOTALL):
        at = 0
        while block[at:].strip():
            at += len(block[at:]) - len(block[at:].lstrip())
            obj, at = decoder.raw_decode(block, at)
            examples.append(obj)
    return examples


def test_the_examples_of_the_protocol_document_decode_and_encode_back() -> None:
    examples = protocol_examples()
    assert {obj["type"] for obj in examples} == {
        *protocol.DECODERS["runner"],
        *protocol.DECODERS["harness"],
    } - {"stop"}
    for obj in examples:
        # The runner's hello declares its clock; the harness's does not.
        runner = obj["type"] in protocol.DECODERS["runner"] and (
            obj["type"] != "hello" or "clock" in obj
        )
        message = decode(json.dumps(obj).encode(), "runner" if runner else "harness")
        assert {k: v for k, v in as_json(message).items() if v is not None} == {
            k: v for k, v in obj.items() if v is not None
        }


def test_null_and_an_absent_field_are_the_same_and_unknown_fields_are_ignored() -> None:
    absent = decode(b'{"type":"uart_cfg","seq":1,"t":0,"port":1,"tx_pins":[],"later":2}', "runner")
    null = decode(
        b'{"type":"uart_cfg","seq":1,"t":0,"port":1,"tx_pins":[],"rx_pin":null,"baud":null}',
        "runner",
    )
    assert absent == null == UartCfg(1, 0, 1, (), None, None)


def test_a_runner_hello_of_another_version_decodes_on_its_version_alone() -> None:
    assert decode(b'{"type":"hello","version":99,"chip":["esp32"]}', "runner") == RunnerHello(99)


@pytest.mark.parametrize(
    ("sender", "line", "error"),
    [
        ("runner", b"not json", "not JSON"),
        ("runner", b'["sync"]', "not a JSON object"),
        ("runner", b'{"t":0}', "no message type None"),
        ("runner", b'{"type":"teleport","t":0}', "no message type 'teleport' from the runner"),
        # Each side sends its own messages only.
        ("runner", b'{"type":"wait","ack":0}', "no message type 'wait' from the runner"),
        ("harness", b'{"type":"sync","t":0}', "no message type 'sync' from the harness"),
        ("runner", b'{"type":"sync"}', "sync: no t"),
        ("runner", b'{"type":"sync","t":null}', "sync: no t"),
        ("runner", b'{"type":"sync","t":1.0}', "sync: t is not an integer: 1.0"),
        ("runner", b'{"type":"sync","t":true}', "sync: t is not an integer: True"),
        ("runner", b'{"type":"sync","t":-1}', "sync: t is -1, below 0"),
        ("runner", b'{"type":"sync","t":"0"}', "sync: t is not an integer: '0'"),
        (
            "runner",
            b'{"type":"reset","seq":0,"t":0,"cause":12,"hint":0}',
            "reset: seq is 0, below 1",
        ),
        ("runner", b'{"type":"reset","seq":1,"t":0,"cause":12}', "reset: no hint"),
        (
            "runner",
            b'{"type":"uptime","t":0,"earliest":5,"latest":null}',
            "uptime: earliest and latest are both null or neither",
        ),
        (
            "runner",
            b'{"type":"uptime","t":0,"earliest":5,"latest":4}',
            "uptime: latest is 4, before earliest 5",
        ),
        (
            "runner",
            b'{"type":"sleep","t":0,"earliest":5,"latest":4,"wakes":[]}',
            "sleep: latest is 4, before earliest 5",
        ),
        (
            "runner",
            b'{"type":"sleep","t":0,"earliest":0,"latest":0,"wakes":["uart"]}',
            "sleep: wakes holds 'uart', not one of ext0, ext1, gpio, timer, touch, ulp",
        ),
        (
            "runner",
            b'{"type":"sleep","t":0,"earliest":0,"latest":0,"wakes":["timer","timer"]}',
            "sleep: wakes holds ['timer', 'timer'], a wake twice",
        ),
        (
            "runner",
            b'{"type":"sleep","t":0,"earliest":null,"latest":0,"wakes":[]}',
            "sleep: no earliest",
        ),
        (
            "runner",
            b'{"type":"console","t":0,"data":"SGVsbG8"}',
            "console: data is not base64",
        ),
        ("runner", b'{"type":"console","t":0,"data":"SGV@bG8="}', "console: data is not base64"),
        (
            "runner",
            b'{"type":"uart_tx","seq":1,"t":0,"port":1,"tx_pins":4,"baud":null,"data":""}',
            "uart_tx: tx_pins is not an array: 4",
        ),
        (
            "runner",
            b'{"type":"gpio_out","seq":1,"t":0,"changes":[[4,2]],"enabled":[],"output":[]}',
            "gpio_out: changes holds level 2",
        ),
        (
            "runner",
            b'{"type":"gpio_out","seq":1,"t":0,"changes":[4],"enabled":[],"output":[]}',
            "gpio_out: changes holds 4, not a [pin, level] pair",
        ),
        ("runner", b'{"type":"stats","t":0,"end":"stop"}', "stats: no resets"),
        # the runner and the harness come from one checkout: a runner's stats carry the count
        (
            "runner",
            b'{"type":"stats","t":0,"end":"stop","resets":0,"turns":1,"uart":[],'
            b'"unrouted_rx_bytes":0,"inputs_on_output":0,"inputs_not_applied":0,'
            b'"rx_bytes_not_paced":0}',
            "stats: no instructions",
        ),
        ("harness", b'{"type":"uart_rx","t":0,"pin":5,"baud":0,"data":""}', "baud is 0, below 1"),
        ("harness", b'{"type":"adc","t":0,"pin":34,"volts":NaN}', "not JSON: NaN is not a JSON"),
        ("harness", b'{"type":"adc","t":0,"pin":34,"volts":"1"}', "volts is not a number"),
        ("harness", b'{"type":"hello","version":1,"chip":"esp32"}', "hello: no board"),
        ("harness", b'{"type":"sync"}\xff', "not UTF-8"),
        # JSON in UTF-16, which json.loads would take from bytes.
        ("runner", '{"type":"sync","t":0}'.encode("utf-16"), "not UTF-8"),
        ("runner", b'{"type":"sync","t":0,"t":5}', "not JSON: field 't' given twice"),
    ],
)
def test_what_is_not_a_message_of_version_1_is_refused(
    sender: Sender, line: bytes, error: str
) -> None:
    with pytest.raises(ProtocolError, match=re.escape(error)):
        decode(line, sender)


def test_a_line_is_at_most_one_mebibyte() -> None:
    data = b"x" * (MAX_LINE * 3 // 4 - 64)
    line = encode(Console(0, data))
    assert len(line) <= MAX_LINE + 1
    assert decode(line, "runner") == Console(0, data)
    with pytest.raises(ProtocolError, match="over the 1048576-byte line"):
        encode(Console(0, data + b"x" * 192))
    with pytest.raises(ProtocolError, match="a line of 1048577 bytes, over the 1048576-byte limit"):
        decode(b" " * (MAX_LINE + 1), "runner")


RUNNER = RunnerHello(2, "esp32", "emulated-fifo-write", "cb4bdb4c330947bb7d68f6d929421a9193b331b0")


def test_the_handshake_answers_with_the_board_and_the_watched_pins() -> None:
    answer, mismatch = handshake(RUNNER, chip="esp32", board="esp32-devkitc", watch=[5, 4, 5])
    assert answer == HarnessHello(2, "esp32", "esp32-devkitc", (4, 5))
    assert mismatch is None


@pytest.mark.parametrize(
    ("runner", "mismatch"),
    [
        (RunnerHello(99), "the runner speaks link protocol version 99, the harness 2"),
        (
            RunnerHello(2, "esp32s3", "emulated-fifo-write", "0"),
            "the runner emulates chip 'esp32s3', the board profile is 'esp32'",
        ),
        (RunnerHello(2, "esp32", None, "0"), "the runner's hello has no clock"),
    ],
)
def test_a_mismatched_handshake_is_answered_all_the_same(
    runner: RunnerHello, mismatch: str
) -> None:
    answer, found = handshake(runner, chip="esp32", board="esp32-devkitc", watch=[])
    # The answer carries the harness's version and chip, so the runner finds the mismatch too.
    assert answer == HarnessHello(2, "esp32", "esp32-devkitc", ())
    assert found == mismatch


@pytest.mark.parametrize(
    ("line", "sender"),
    [
        (b'{"type":"eth_tx","seq":1,"t":0,"data":"AAAAAAAAAAAAAAAAAA=="}', "runner"),
        (
            b'{"type":"eth_rx","t":0,"data":"' + base64.b64encode(bytes(1519)) + b'"}',
            "harness",
        ),
        (b'{"type":"wifi_ap","t":0,"on":1}', "harness"),
        (b'{"type":"wifi_ap","t":0}', "harness"),
        (b'{"type":"wifi_sta","t":0,"on":1}', "harness"),
        (b'{"type":"wifi_sta","t":0}', "harness"),
        (b'{"type":"power","t":0,"on":0}', "harness"),
        (b'{"type":"power","t":0}', "harness"),
        (b'{"type":"chip_reset"}', "harness"),
        (b'{"type":"chip_reset","t":-1}', "harness"),
    ],
)
def test_ethernet_frames_are_14_to_1518_bytes_and_switches_are_true_or_false(
    line: bytes, sender: Sender
) -> None:
    with pytest.raises(ProtocolError):
        decode(line, sender)


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ('"op":"trim","action":"error"', "op is 'trim', not read or write or erase"),
        ('"op":"read","action":"drop"', "action is 'drop', not error or delay or observe"),
        ('"op":"write","action":"observe","delay":5', "an observe takes no delay"),
        ('"op":"erase","action":"error"', "an erase cannot fail, only be delayed"),
        ('"op":"read","action":"error","delay":5', "an error takes no delay"),
        ('"op":"read","action":"delay"', "a delay takes delay"),
        ('"op":"read","action":"delay","delay":0', "a delay of 0 ns"),
        ('"op":"read","action":"delay","delay":10000000001', "a delay of 10000000001 ns"),
        ('"op":"read","action":"error","count":0', "count is 0, below 1"),
        (
            '"op":"read","action":"error","count":9223372036854775808',
            "a count of 9223372036854775808",
        ),
        ('"op":"read","action":"error","blocks":[4,3]', "blocks is 4 to 3"),
        ('"op":"read","action":"error","blocks":[4]', "blocks is [4], not [first, last]"),
        (
            '"op":"write","action":"delay","delay":5,"power_loss":"new"',
            "power_loss is 'new', not old or unreadable",
        ),
        (
            '"op":"read","action":"delay","delay":5,"power_loss":"old"',
            "power_loss goes with a delayed write only",
        ),
        (
            '"op":"write","action":"observe","power_loss":"old"',
            "power_loss goes with a delayed write only",
        ),
    ],
)
def test_an_sd_fault_the_runner_would_refuse_does_not_decode(fields: str, error: str) -> None:
    line = f'{{"type":"sd_fault","t":0,"id":1,{fields}}}'.encode()
    with pytest.raises(ProtocolError, match=re.escape(error)):
        decode(line, "harness")


def test_an_sd_lost_says_old_or_unreadable() -> None:
    line = b'{"type":"sd_lost","t":5,"fault":2,"block":541,"left":"new"}'
    with pytest.raises(ProtocolError, match="left is 'new', not old or unreadable"):
        decode(line, "runner")


def test_a_chip_reset_carries_a_cause_and_a_hint_only_when_warm() -> None:
    assert encode(ChipReset(5)) == b'{"type":"chip_reset","t":5}\n'
    assert encode(ChipReset(5, 12, 0x8004_0004)) == (
        b'{"type":"chip_reset","t":5,"cause":12,"hint":2147745796}\n'
    )
    assert decode(b'{"type":"chip_reset","t":5,"cause":16}', "harness") == ChipReset(5, 16)


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ('"hint":0', "a hint without a cause"),
        ('"cause":1', "cause 1 is a power-on's; a chip_reset without a cause is one"),
        ('"cause":12,"hint":4294967296', "hint is over 32 bits: 4294967296"),
        ('"cause":4294967308', "cause is over 32 bits: 4294967308"),
    ],
)
def test_a_chip_reset_the_runner_would_refuse_does_not_decode(fields: str, error: str) -> None:
    line = f'{{"type":"chip_reset","t":0,{fields}}}'.encode()
    with pytest.raises(ProtocolError, match=re.escape(error)):
        decode(line, "harness")


def test_stats_without_wifi_has_no_wifi_field() -> None:
    stats = Stats(5, "stop", 0, 2, (), 0, 0, 0, 0, 7)
    assert "wifi" not in as_json(stats)
    assert decode(encode(stats), "runner") == stats


def test_stats_has_console_rx_lost_with_the_console_on_usb_only() -> None:
    stats = Stats(5, "stop", 0, 2, (), 0, 0, 0, 0, 7)
    assert "console_rx_lost" not in as_json(stats)
    lost = Stats(5, "stop", 0, 2, (), 0, 0, 0, 0, 7, console_rx_lost=5)
    assert as_json(lost)["console_rx_lost"] == 5
    assert decode(encode(lost), "runner") == lost


def test_stats_has_sd_stall_with_the_option_only_zeros_included() -> None:
    stats = Stats(5, "stop", 0, 2, (), 0, 0, 0, 0, 7)
    assert "sd_stall" not in as_json(stats)
    for stall in (SdStallStats(84_257, 61_258_161_000), SdStallStats(0, 0)):
        stalled = replace(stats, sd_stall=stall)
        assert as_json(stalled)["sd_stall"] == {"count": stall.count, "ns": stall.ns}
        assert decode(encode(stalled), "runner") == stalled


@pytest.mark.parametrize(
    ("field", "error"),
    [
        ("3", "sd_stall holds 3, not an object"),
        ('{"count":3}', "no ns"),
        ('{"count":-1,"ns":0}', "count is -1"),
    ],
)
def test_an_sd_stall_that_is_not_two_counts_does_not_decode(field: str, error: str) -> None:
    line = encode(Stats(5, "stop", 0, 2, (), 0, 0, 0, 0, 7)).removesuffix(b"}\n")
    with pytest.raises(ProtocolError, match=error):
        decode(line + f',"sd_stall":{field}}}'.encode(), "runner")


def test_console_rx_comes_from_the_harness_only_and_carries_base64() -> None:
    with pytest.raises(ProtocolError, match="no message type 'console_rx' from the runner"):
        decode(b'{"type":"console_rx","t":0,"data":"aGVscAo="}', "runner")
    with pytest.raises(ProtocolError, match="console_rx: data is not base64"):
        decode(b'{"type":"console_rx","t":0,"data":"Zg"}', "harness")
    with pytest.raises(ProtocolError, match="console_rx: no t"):
        decode(b'{"type":"console_rx","data":"aGVscAo="}', "harness")


@pytest.mark.parametrize("sender", ["runner", "harness"])
@pytest.mark.parametrize("length", [0, protocol.HCI_MAX + 1])
def test_an_h4_packet_is_1_to_496_bytes_either_way(sender: Sender, length: int) -> None:
    data = base64.b64encode(bytes(length)).decode()
    kind = "hci_tx" if sender == "runner" else "hci_rx"
    line = f'{{"type":"{kind}","seq":1,"t":0,"data":"{data}"}}'
    with pytest.raises(
        ProtocolError,
        match=f"^{kind}: data is an H4 packet of {length} bytes; esp32sim's VHCI carries 1 to 496$",
    ):
        decode(line.encode(), sender)
