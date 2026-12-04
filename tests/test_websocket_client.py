"""The `websocket_client` image's esp_websocket_client connects to `ws://10.64.0.1/ws`, the
network's HTTP server, behind the test's access point: `network.http.websocket("/ws")` accepts it,
pushes to it, answers it with `on_message`, refuses it, closes and resets it, on the board's
clock."""

from collections.abc import Callable

import pytest

from esp32tl import HttpResponse, WebSocketEndpoint, WebSocketMessage, WebSocketPeer, condition
from esp32tl.backends.esp32sim import Esp32Sim
from esp32tl.interfaces.console import Console
from esp32tl.interfaces.wifi import Wifi
from esp32tl.net import Internet
from esp32tl.units import ms, seconds

pytestmark = pytest.mark.app_path("../firmware/websocket_client")

SSID, PASSWORD = "myssid", "mypassword"
# esp_websocket_client's reconnect_timeout_ms in the image, and the main task's delay before it
# starts the client again after a close.
RECONNECT = seconds(2)
# The component connects again once more than reconnect_timeout_ms has passed, which it checks
# every half of it: by 3 s after it gave the connection up, the time it took to notice the drop on
# top.
RECONNECT_BY = seconds(3) + ms(100)


def connected(
    board: Esp32Sim,
    wifi: Wifi,
    console: Console,
    on_message: Callable[[WebSocketMessage, WebSocketPeer], None] | None = None,
) -> tuple[Internet, WebSocketEndpoint, WebSocketPeer]:
    """Power on behind the access point and wait for the device's first connection to `/ws`,
    served with `on_message`, and for its `hello` on it."""
    network = wifi.access_point(SSID, password=PASSWORD)
    endpoint = network.http.websocket("/ws", on_message=on_message)
    arrived = endpoint.next_connection()
    board.power_on()
    peer = board.wait_until(arrived, within=seconds(30))
    hello = condition(
        lambda: peer.messages[0] if peer.messages else None, "the device's first message"
    )
    assert board.wait_until(hello, within=seconds(5)).text == "hello"
    return network, endpoint, peer


def identity(peer: WebSocketPeer) -> str:
    """`10.64.0.2:<port>`, as the transcript names the connection."""
    return peer.name.split()[1]


def test_the_device_connects_and_says_hello(board: Esp32Sim, wifi: Wifi, console: Console) -> None:
    network, _, peer = connected(board, wifi, console)
    assert [m.text for m in peer.messages] == ["hello"]
    request = peer.request
    assert (request.method, request.path, request.version) == ("GET", "/ws", "HTTP/1.1")
    assert request.header("Upgrade") == "websocket" and request.header("Host") == "10.64.0.1:80"
    assert network.http.find_request("/ws") is request
    assert request.at < peer.messages[0].at
    events = [str(e.get("event")) for e in network.events]
    assert "http: GET /ws → 101" in events
    assert f"websocket: {identity(peer)} GET /ws open" in events
    assert f"websocket: {identity(peer)} ← text 5 bytes" in events
    assert board.link.warnings == [] and board.link.error is None
    assert f"websocket: {identity(peer)} ← text 5 bytes" in board.report()


def test_a_push_from_the_test_is_printed_and_a_duplicate_twice(
    board: Esp32Sim, wifi: Wifi, console: Console
) -> None:
    network, _, peer = connected(board, wifi, console)
    printed = console.line(r'^websocket_client: <- text "temp=21"$')
    peer.send_text("temp=21")
    board.wait_until(printed, within=seconds(1))
    # The same message twice: the device prints it twice, as a firmware that does not drop a
    # duplicate would act on it twice.
    first = console.line(r'^websocket_client: <- text "on"$')
    peer.send_text("on")
    peer.send_text("on")
    board.wait_until(first, within=seconds(1))
    board.wait(seconds(1))
    assert len(console.lines(r'^websocket_client: <- text "on"$')) == 2
    events = [str(e.get("event")) for e in network.events]
    assert events.count(f"websocket: {identity(peer)} → text 2 bytes") == 2


def test_on_message_answers_the_device_as_its_messages_arrive(
    board: Esp32Sim, wifi: Wifi, console: Console
) -> None:
    seen: list[WebSocketMessage] = []

    def answer(message: WebSocketMessage, peer: WebSocketPeer) -> None:
        seen.append(message)
        if message.text == "hello":
            peer.send_text("welcome")
        elif message.text == "pong-app":
            peer.send_text("done")

    welcome = console.line(r'^websocket_client: <- text "welcome"$')
    _, _, peer = connected(board, wifi, console, answer)
    board.wait_until(welcome, within=seconds(1))
    # The device answers the application's ping-app with pong-app, which the handler answers.
    done = console.line(r'^websocket_client: <- text "done"$')
    peer.send_text("ping-app")
    board.wait_until(done, within=seconds(1))
    assert [m.text for m in seen] == ["hello", "pong-app"]
    assert [m.text for m in peer.messages] == ["hello", "pong-app"]
    # Handled once each, with no wait of the test's between the message and its answer.
    assert console.lines(r"^websocket_client: sent pong-app$")


def test_a_refused_handshake_is_tried_again_after_2_s(
    board: Esp32Sim, wifi: Wifi, console: Console
) -> None:
    network = wifi.access_point(SSID, password=PASSWORD)
    network.http.websocket("/ws", refuse=HttpResponse(401, headers={"WWW-Authenticate": "Bearer"}))
    refused = console.line(r"^websocket_client: error, handshake status 401$")
    first = network.http.next_request("/ws")
    board.power_on()
    request = board.wait_until(first, within=seconds(30))
    board.wait_until(refused, within=seconds(1))
    # Accepted from now on: the device's next attempt opens.
    endpoint = network.http.websocket("/ws")
    arrived = endpoint.next_connection()
    peer = board.wait_until(arrived, within=seconds(5))
    assert RECONNECT <= peer.request.at - request.at < RECONNECT_BY
    assert [r.path for r in network.http.requests] == ["/ws", "/ws"]
    events = [str(e.get("event")) for e in network.events]
    assert any(e.endswith("GET /ws refused with 401") for e in events)
    assert "http: GET /ws → 401" in events


def test_a_reset_drops_the_connection_and_the_device_reconnects(
    board: Esp32Sim, wifi: Wifi, console: Console
) -> None:
    network, endpoint, peer = connected(board, wifi, console)
    arrived = endpoint.next_connection()
    disconnected = console.line(r"^websocket_client: disconnected$")
    peer.reset()
    reset_at = board.now
    board.wait_until(disconnected, within=seconds(15))
    again = board.wait_until(arrived, within=seconds(5))
    assert RECONNECT <= again.request.at - reset_at < RECONNECT_BY
    assert list(endpoint.connections) == [peer, again]
    assert again.name != peer.name
    events = [str(e.get("event")) for e in network.events]
    assert f"websocket: {identity(peer)} reset by the test" in events


def test_a_close_with_1001_is_answered_and_the_device_starts_again(
    board: Esp32Sim, wifi: Wifi, console: Console
) -> None:
    network, endpoint, peer = connected(board, wifi, console)
    arrived = endpoint.next_connection()
    printed = console.line(r"^websocket_client: <- close 1001$")
    peer.close(1001, "going away")
    board.wait_until(printed, within=seconds(1))
    # esp_websocket_client echoes the close with an empty one; the server then closes the TCP.
    close = board.wait_until(peer.closed, within=seconds(2))
    assert close.code is None
    board.wait_until(console.line(r"^websocket_client: closed$"), within=seconds(3))
    again = board.wait_until(arrived, within=seconds(5))
    # vTaskDelay counts FreeRTOS's 10 ms ticks: the 2 s may end up to one tick early.
    assert RECONNECT - ms(10) <= again.request.at - close.at < RECONNECT + ms(100)
    events = [str(e.get("event")) for e in network.events]
    assert f"websocket: {identity(peer)} → close 1001" in events
    assert f"websocket: {identity(peer)} ← close" in events
