"""The workloads of tools/idle_skip/measure.py, one test each: five on the classic ESP32, of
which one, `crypto`, never idles, a busy one and `bt_s3` on the ESP32-S3, and three mostly idle
ones on each of the ESP32-C3 and the ESP32-C6.

Not part of the suite (pyproject's `testpaths` leaves `tools/` out): measure.py runs them with
`ESP32TL_RUNNER` pointing at the runner under test. Each keeps the board running for a fixed
stretch of emulated time and writes the guest's console, as the backend received it, to the
file `ESP32TL_IDLE_CONSOLE` names, so that two runners can be checked to have run the same guest.
Needs `make firmware` (hello_world, mqtt_session, bt_spp_initiator, http_request, and of the
`--chips` images gatt_server for the S3, the C3 and the C6, and hello_world and http_request for the
C3 and the C6) and, for `crypto` and `s3`, tools/cryptobench built with mbedTLS in software for the
classic ESP32 into `tools/cryptobench/build-esp32` and for the S3 into
`tools/cryptobench/build-esp32s3` (docs/stage0-findings.md, "Reproducing").
"""

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from esp32tl import runtime
from esp32tl.backends.esp32sim import Esp32Sim
from esp32tl.interfaces.bluetooth import Bluetooth
from esp32tl.interfaces.wifi import Wifi
from esp32tl.net.mqtt import Broker
from esp32tl.units import seconds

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
    """ESP-IDF's bt_spp_initiator with `bt` and no peer: one 38.4 s inquiry, then Bluedroid idles,
    the peer's 100 µs `latency` bounding every slice. `ESP32TL_IDLE_BT_LATENCY_NS` gives the peer
    another `latency`, to tell what the bound costs (docs/stage0-findings.md)."""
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
        # it advertises to nobody, the peer's 100 µs `latency` bounding every slice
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
