"""The workloads of tools/idle_skip/measure.py, one test each: five on the classic ESP32, of
which one, `crypto`, never idles, a busy one and `bt_s3` on the ESP32-S3, and three mostly idle
ones on each of the ESP32-C3 and the ESP32-C6. The `sd` ones run ESP-IDF's `sdspi` example to its
end instead, on a card that is slow or not.

Not part of the suite (pyproject's `testpaths` leaves `tools/` out): measure.py runs them with
`ESP32TL_RUNNER` pointing at the runner under test. Each keeps the board running for a fixed
stretch of emulated time and writes the guest's console, as the backend received it, to the
file `ESP32TL_IDLE_CONSOLE` names, so that two runners can be checked to have run the same guest.
Needs `make firmware` (hello_world, mqtt_session, bt_spp_initiator, http_request, and of the
`--chips` images gatt_server for the S3, the C3 and the C6, and hello_world and http_request for the
C3 and the C6) and, for `crypto` and `s3`, tools/cryptobench built with mbedTLS in software for the
classic ESP32 into `tools/cryptobench/build-esp32` and for the S3 into
`tools/cryptobench/build-esp32s3` (docs/stage0-findings.md, "Reproducing"). The `sd` ones need
sdspi, also of the `--chips` images for the S3, the C3 and the C6, mtools and, for the `_240` and
`_80` ones, sdspi for a CPU at 240 and 80 MHz in `build/sdspi-240` and `build/sdspi-80`.
"""

import hashlib
import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from esp32tl import runtime
from esp32tl.backends.esp32sim import Esp32Sim
from esp32tl.interfaces.bluetooth import Bluetooth
from esp32tl.interfaces.console import Console
from esp32tl.interfaces.sd_card import Operation, SdCard
from esp32tl.interfaces.wifi import Wifi
from esp32tl.net.mqtt import Broker
from esp32tl.units import Duration, ms, seconds

# The esp32sim revision the runner under test was built against, as its `--runtime-version` says:
# the backend refuses a runner of another revision than esp32tl's, and the two runners compared
# here differ in nothing else.
runtime.SIM_REV = os.environ.get("ESP32TL_IDLE_SIM_REV", runtime.SIM_REV)

# How long each workload runs, in emulated seconds, from power-on.
IDLE = 300
MODEM = 120
BT = 60
WIFI = 60
CRYPTO = 20
S3 = 20
DEVKIT = 60


def keep_console(board: Esp32Sim) -> None:
    Path(os.environ["ESP32TL_IDLE_CONSOLE"]).write_bytes(bytes(board.console_output))


@pytest.mark.app_path("../../firmware/hello_world")
def test_idle(board: Esp32Sim) -> None:
    """ESP-IDF's hello_world: a 10 s countdown in vTaskDelay, then esp_restart, over and over."""
    board.power_on()
    board.wait(seconds(IDLE))
    keep_console(board)


@pytest.mark.app_path("../../firmware/mqtt_session")
@pytest.mark.board_profile("lilygo-t-a7670g-r2")
def test_modem(board: Esp32Sim, broker: Broker) -> None:
    """The modem model on UART1, PPP over it, and an MQTT session kept alive: no `wifi`."""
    board.power_on()
    board.wait_until(broker.is_subscribed("session/commands"), within=seconds(60))
    board.wait(seconds(MODEM) - board.now)
    keep_console(board)


@pytest.mark.app_path("../../firmware/bt_spp_initiator")
def test_bt(board: Esp32Sim, bt: Bluetooth) -> None:
    """ESP-IDF's bt_spp_initiator with `bt` and no peer: one 38.4 s inquiry, then Bluedroid idles.
    The peer's 100 µs `latency` bounded every slice of a runner before #424.
    `ESP32TL_IDLE_BT_LATENCY_NS` gives the peer another `latency`, to tell what that bound cost
    (docs/stage0-findings.md)."""
    if "ESP32TL_IDLE_BT_LATENCY_NS" in os.environ:
        bt._latency = int(os.environ["ESP32TL_IDLE_BT_LATENCY_NS"])
    board.power_on()
    board.wait(seconds(BT))
    keep_console(board)


@pytest.mark.app_path("../../firmware/http_request")
def test_wifi(board: Esp32Sim, wifi: Wifi) -> None:
    """ESP-IDF's http_request on the harness's access point: a GET every 10 s or so."""
    network = wifi.access_point("myssid", password="mypassword")
    network.http.serve("/", "hello from the test\n")
    board.power_on()
    board.wait(seconds(WIFI))
    keep_console(board)


@pytest.mark.app_path("../cryptobench", build_dir="build-esp32")
def test_crypto(board: Esp32Sim) -> None:
    """tools/cryptobench on the classic ESP32 with mbedTLS in software: `s3`'s program, on the chip
    whose memory compiled code reaches without a helper from mikroverk/esp32sim#521 on (#415)."""
    board.power_on()
    board.wait(seconds(CRYPTO))
    keep_console(board)


@pytest.mark.app_path("../cryptobench", build_dir="build-esp32s3")
@pytest.mark.board_profile("esp32-s3-devkitc")
def test_s3(board: Esp32Sim) -> None:
    """tools/cryptobench on the ESP32-S3 with mbedTLS in software: SHA-256, AES, bignum and
    elliptic-curve arithmetic on the CPU, one phase after another, with no idle stretch."""
    board.power_on()
    board.wait(seconds(S3))
    keep_console(board)


def on_devkit(chip: str, profile: str) -> tuple[Callable[..., None], ...]:
    """The three workloads of a chip other than the classic one: `idle`, `bt` and `wifi`, as there,
    but with ESP-IDF's BLE gatt_server in place of the Classic bt_spp_initiator, which these chips'
    radios do not have. No image of the modem runs on them."""

    def image(name: str) -> pytest.MarkDecorator:
        return pytest.mark.app_path(f"../../firmware/{name}", build_dir=f"build-{chip}")

    @image("hello_world")
    @pytest.mark.board_profile(profile)
    def idle(board: Esp32Sim) -> None:
        board.power_on()
        board.wait(seconds(DEVKIT))
        keep_console(board)

    @image("gatt_server")
    @pytest.mark.board_profile(profile)
    def bt(board: Esp32Sim, bt: Bluetooth) -> None:
        # it advertises to nobody
        board.power_on()
        board.wait(seconds(DEVKIT))
        keep_console(board)

    @image("http_request")
    @pytest.mark.board_profile(profile)
    def http(board: Esp32Sim, wifi: Wifi) -> None:
        network = wifi.access_point("myssid", password="mypassword")
        network.http.serve("/", "hello from the test\n")
        board.power_on()
        board.wait(seconds(DEVKIT))
        keep_console(board)

    return idle, bt, http


_, test_bt_s3, _ = on_devkit("esp32s3", "esp32-s3-devkitc")
test_idle_c3, test_bt_c3, test_wifi_c3 = on_devkit("esp32c3", "esp32-c3-devkitm")
test_idle_c6, test_bt_c6, test_wifi_c6 = on_devkit("esp32c6", "esp32-c6-devkitc")


Workload = Callable[..., Callable[..., None]]


def on_card(profile: pytest.MarkDecorator, build_dir: str = "build") -> Workload:
    """The workloads of #431: ESP-IDF's sdspi example, which mounts the card, writes, renames and
    reads its files, to its end, without a rule or with every operation `op` late by
    `delay`. Beside the console go its lines with their times, what the rule met and the image's
    hash, for measure.py's `--times-move`."""

    def workload(op: Operation | None = None, delay: Duration | None = None) -> Callable[..., None]:
        @pytest.mark.app_path("../../firmware/sdspi", build_dir=build_dir)
        @profile
        def card(board: Esp32Sim, sd_card: SdCard, console: Console, tmp_path: Path) -> None:
            image = tmp_path / "card.img"
            image.write_bytes(b"")
            os.truncate(image, 32 << 20)
            subprocess.run(
                # with a serial number: mformat makes one of the time of day
                [
                    *("mformat", "-i", str(image), "-T", str(32 << 11), "-h", "64", "-s", "32"),
                    *("-N", "12345678", "::"),
                ],
                check=True,
                env={**os.environ, "MTOOLS_SKIP_CHECK": "1"},
            )
            sd_card.insert(image)
            rule = sd_card.delay(op, delay) if op and delay else None
            board.power_on()
            console.expect_exact("example: Card unmounted", timeout=120)
            keep_console(board)
            kept = {
                "lines": [[line.at.ns, line.text] for line in console.lines()],
                "hits": [
                    [h.at.ns, h.op, h.blocks.start, len(h.blocks), h.written]
                    for h in (rule.hits if rule else [])
                ],
                "image": hashlib.sha256(image.read_bytes()).hexdigest(),
            }
            Path(os.environ["ESP32TL_IDLE_CONSOLE"] + ".json").write_text(json.dumps(kept))

        return card

    return workload


def sd_board(chip: str) -> Workload:
    profile = pytest.mark.board_profile(path=f"../../tests/boards/esp32-{chip}-sd.toml")
    return on_card(profile, f"build-esp32{chip}")


card = on_card(pytest.mark.board_profile("esp32-devkitc"))
test_sd = card()
test_sd_read20 = card("read", ms(20))
test_sd_read200 = card("read", ms(200))
test_sd_write120 = card("write", ms(120))
card_240 = on_card(pytest.mark.board_profile("esp32-devkitc"), "../../build/sdspi-240")
test_sd_240, test_sd_read20_240 = card_240(), card_240("read", ms(20))
card_80 = on_card(pytest.mark.board_profile("esp32-devkitc"), "../../build/sdspi-80")
test_sd_80, test_sd_read20_80 = card_80(), card_80("read", ms(20))
card_s3 = sd_board("s3")
test_sd_s3, test_sd_read20_s3 = card_s3(), card_s3("read", ms(20))
card_c3 = sd_board("c3")
test_sd_c3, test_sd_read20_c3 = card_c3(), card_c3("read", ms(20))
card_c6 = sd_board("c6")
test_sd_c6, test_sd_read20_c6 = card_c6(), card_c6("read", ms(20))
