"""The six workloads of tools/idle_skip/measure.py, one test each: five on the classic ESP32, of
which one, `crypto`, never idles, and one busy one on the ESP32-S3.

Not part of the suite (pyproject's `testpaths` leaves `tools/` out): measure.py runs them with
`ESP32TL_RUNNER` pointing at the runner under test. Each keeps the board running for a fixed
stretch of emulated time and writes the guest's console, as the backend received it, to the
file `ESP32TL_IDLE_CONSOLE` names, so that two runners can be checked to have run the same guest.
Needs `make firmware` (hello_world, mqtt_session, bt_spp_initiator, http_request) and, for `crypto`
and `s3`, tools/cryptobench built with mbedTLS in software for the classic ESP32 into
`tools/cryptobench/build-esp32` and for the S3 into `tools/cryptobench/build-esp32s3`
(docs/stage0-findings.md, "Reproducing").
"""

import os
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
