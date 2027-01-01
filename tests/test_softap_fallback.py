"""`firmware/softap_fallback`: a device in AP+STA that starts a SoftAP when its network is missing
and tries that network again only while no client is on the SoftAP. Its rule needs both virtual
roles in one test: the access point it joins, and a station on its own SoftAP."""

import pytest

from esp32tl.backends.esp32sim import Esp32Sim
from esp32tl.interfaces.console import Console
from esp32tl.interfaces.wifi import Wifi, emulated_macs
from esp32tl.units import ms, seconds

HOME, HOME_PASSWORD = "home", "homepassword"
SETUP, SETUP_PASSWORD = "setup", "setuppassword"
CLIENT = "02:53:54:41:00:01"
TRYING = r"^fallback: trying home$"
HOLDING = r"^fallback: not trying home, 1 clients on setup$"


def check_the_network_is_not_tried_while_a_client_is_there(
    board: Esp32Sim, wifi: Wifi, console: Console
) -> None:
    home = wifi.access_point(HOME, password=HOME_PASSWORD)
    home.http.serve("/", "hello\n")
    client = wifi.station(SETUP, password=SETUP_PASSWORD)
    wifi.access_point_off()
    joined = client.next_link_up()
    board.power_on()
    # the network is missing: the SoftAP comes up, and the client joins it and gets its lease
    board.wait_until(joined, within=seconds(10))
    console.expect_exact("fallback: no home, reason 201", timeout=1)
    console.expect_exact("fallback: access point setup up", timeout=1)
    console.expect_exact(f"fallback: client {CLIENT} joined", timeout=1)
    console.expect_exact(f"fallback: client {CLIENT} leased 192.168.4.2", timeout=2)
    # the network appears, and the device leaves it alone for as long as the client is there
    wifi.access_point_on()
    tried = len(console.lines(TRYING))
    board.wait(seconds(7))
    assert len(console.lines(HOLDING)) >= 3
    assert len(console.lines(TRYING)) == tried and not home.dhcp.leases
    # the client leaves: the device is told so at once, and tries the network at its next attempt
    left = client.next_link_down()
    trying = console.line(TRYING)
    wifi.station_off()
    assert board.wait_until(left, within=ms(100)).cause == "station left"
    console.expect_exact(f"fallback: client {CLIENT} left, reason 3", timeout=1)
    board.wait_until(trying, within=seconds(3))
    # the client is back before the network is joined: it stays, and takes nothing from the
    # device's station, whose DHCP, DNS and HTTP go to the network behind the access point
    joined = client.next_link_up()
    leased = home.dhcp.next_lease()
    wifi.station_on()
    back = board.wait_until(joined, within=seconds(1))
    lease = board.wait_until(leased, within=seconds(10))
    assert back.at < lease.at and lease.mac == emulated_macs(board.profile.chip).station
    console.expect_exact("fallback: joined home on channel 6", timeout=1)
    console.expect_exact("fallback: GET http://fallback.test/: 200, 1 clients", timeout=5)
    assert home.dns.asked == ["fallback.test"] and len(home.http.requests) == 1
    assert client.link_changes[-1] == back
    # the network goes again: the client stays, and the device leaves the network alone for it
    held = len(console.lines(HOLDING))
    wifi.access_point_off()
    console.expect_exact("fallback: no home, reason 3", timeout=1)
    tried = len(console.lines(TRYING))
    board.wait(seconds(5))
    assert len(console.lines(HOLDING)) >= held + 2
    assert len(console.lines(TRYING)) == tried
    assert [(c.up, c.cause) for c in client.link_changes] == [
        (True, "station joined"),
        (False, "station left"),
        (True, "station joined"),
    ]
    assert board.link.warnings == [] and board.link.error is None


@pytest.mark.app_path("../firmware/softap_fallback")
def test_the_network_is_not_tried_while_a_client_is_there(
    board: Esp32Sim, wifi: Wifi, console: Console
) -> None:
    check_the_network_is_not_tried_while_a_client_is_there(board, wifi, console)


@pytest.mark.app_path("../firmware/softap_fallback")
@pytest.mark.parametrize("power_cycle", [False, True], ids=["reset", "power-cycle"])
def test_each_role_is_as_the_test_left_it_after_a_reset(
    board: Esp32Sim, wifi: Wifi, console: Console, power_cycle: bool
) -> None:
    home = wifi.access_point(HOME, password=HOME_PASSWORD)
    home.http.serve("/", "hello\n")
    client = wifi.station(SETUP, password=SETUP_PASSWORD)
    wifi.access_point_off()

    def restart() -> None:
        if power_cycle:
            board.power_off()
            board.power_on()
        else:
            board.reset()

    board.power_on()
    board.wait_until(client.next_link_up(), within=seconds(10))
    # the access point off and the station on: the device finds no network, and the client again
    rejoined = client.next_link_up()
    missing = console.line(r"^fallback: no home, reason 201$")
    restart()
    board.wait_until(missing, within=seconds(5))
    board.wait_until(rejoined, within=seconds(5))
    down = client.link_changes[1]
    assert (down.up, down.cause) == (
        False,
        "device lost its power" if power_cycle else "device reset",
    )
    # the access point on and the station off: the device joins the network at its first attempt
    wifi.station_off()
    wifi.access_point_on()
    leased = home.dhcp.next_lease()
    restart()
    board.wait_until(leased, within=seconds(5))
    console.expect_exact("fallback: GET http://fallback.test/: 200, 0 clients", timeout=5)
    assert [c.up for c in client.link_changes] == [True, False, True, False]
    assert board.link.warnings == [] and board.link.error is None
