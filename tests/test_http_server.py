"""The `http_server` image serves HTTP on port 80 behind the test's access point, and the test is
its client: `network.connect(80)` opens the connection, the request is written by hand and the
response read as bytes."""

import json

import pytest

from esp32tl import WebSocketConnection
from esp32tl.backends.esp32sim import Esp32Sim
from esp32tl.interfaces import NeverHappened
from esp32tl.interfaces.console import Console
from esp32tl.interfaces.wifi import Wifi
from esp32tl.net import Internet
from esp32tl.net.client import ConnectionEnded, NotReachable, TcpConnection
from esp32tl.units import ms, seconds

pytestmark = pytest.mark.app_path("../firmware/http_server")

SSID, PASSWORD = "myssid", "mypassword"


def listening(board: Esp32Sim, wifi: Wifi, console: Console) -> Internet:
    network = wifi.access_point(SSID, password=PASSWORD)
    ready = console.line(r"^http_server: listening on port 80$")
    board.power_on()
    board.wait_until(ready, within=seconds(30))
    return network


def response(
    board: Esp32Sim, connection: TcpConnection, start: int
) -> tuple[bytes, dict[str, str], bytes]:
    """The status line, the header fields and the body of the response that starts at `start` in
    what the device sent, the body read by its Content-Length."""
    head = board.wait_until(connection.next_data(until=b"\r\n\r\n", start=start), within=seconds(5))
    status, *fields = head[:-4].decode().split("\r\n")
    headers = {name.lower(): value.strip() for name, _, value in (f.partition(":") for f in fields)}
    size = int(headers["content-length"])
    body = board.wait_until(
        connection.next_data(size=size, start=start + len(head)), within=seconds(5)
    )
    return status.encode(), headers, body


def test_answers_a_get_and_closes_when_asked(board: Esp32Sim, wifi: Wifi, console: Console) -> None:
    network = listening(board, wifi, console)
    connection = network.connect(80)
    assert (connection.address, connection.local_port) == ("10.64.0.2", 49152)
    connection.write(b"GET /status HTTP/1.1\r\nHost: device\r\nConnection: close\r\n\r\n")
    established = board.wait_until(connection.established, within=seconds(1))
    closed = board.wait_until(connection.closed, within=seconds(5))
    assert established < closed
    head, _, body = connection.received.partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.1 200 OK\r\n")
    assert b"Content-Type: application/json" in head
    status = json.loads(body)
    assert status["status"] == "ok" and status["requests"] == 1
    connection.close()
    board.wait(ms(100))
    assert connection.state == "closed"
    events = [e.get("event") for e in network.events]
    assert "net: TCP 10.64.0.1:49152 → 10.64.0.2:80 connecting" in events
    assert "net: TCP 10.64.0.1:49152 → 10.64.0.2:80 established" in events
    assert "net: TCP 10.64.0.1:49152 → 10.64.0.2:80 closed" in events
    assert board.link.warnings == [] and board.link.error is None
    report = board.report()
    assert "stream device:80/1 in 474554202f737461747573" in report


def test_echoes_json_on_a_connection_kept_open(
    board: Esp32Sim, wifi: Wifi, console: Console
) -> None:
    network = listening(board, wifi, console)
    connection = network.connect(80)
    board.wait_until(connection.established, within=seconds(1))
    # Over one MSS each way, under the firmware's 2048 bytes.
    body = json.dumps({"id": 7, "text": "x" * 1800}).encode()
    connection.write(
        b"POST /echo HTTP/1.1\r\nHost: device\r\nContent-Type: application/json\r\n"
        + f"Content-Length: {len(body)}\r\n\r\n".encode()
        + body
    )
    status, headers, answer = response(board, connection, 0)
    assert status == b"HTTP/1.1 200 OK"
    assert headers["content-type"] == "application/json"
    assert json.loads(answer) == {"echo": {"id": 7, "text": "x" * 1800}, "bytes": len(body)}
    second = len(connection.received)
    # The same connection takes a second request.
    connection.write(b"POST /echo HTTP/1.1\r\nHost: device\r\nContent-Length: 3\r\n\r\n{]}")
    status, _, answer = response(board, connection, second)
    assert status == b"HTTP/1.1 400 Bad Request"
    assert json.loads(answer) == {"error": "invalid JSON"}
    connection.close()
    board.wait_until(connection.closed, within=seconds(5))
    assert board.link.warnings == [] and board.link.error is None


def test_a_port_nobody_listens_on_refuses(board: Esp32Sim, wifi: Wifi, console: Console) -> None:
    network = listening(board, wifi, console)
    connection = network.connect(8080)
    board.wait_until(connection.refused, within=seconds(1))
    assert connection.state == "refused"
    with pytest.raises(ConnectionEnded, match=r"refused by the device before it was established"):
        connection.established()
    assert "net: TCP 10.64.0.1:49152 → 10.64.0.2:8080 refused by the device" in [
        e.get("event") for e in network.events
    ]


def test_connecting_before_the_device_has_an_address_says_so(board: Esp32Sim, wifi: Wifi) -> None:
    network = wifi.access_point(SSID, password=PASSWORD)
    board.power_on()
    with pytest.raises(NotReachable) as error:
        network.connect(80)
    assert str(error.value) == (
        "network.connect(80): the device has no address yet: DHCP has acknowledged none on this"
        " link; wait for network.dhcp.next_lease(), or give address= for a static one"
    )
    assert network.connections == []


def test_a_body_over_its_limit_is_refused_without_being_read(
    board: Esp32Sim, wifi: Wifi, console: Console
) -> None:
    network = listening(board, wifi, console)
    connection = network.connect(80)
    body = b'"' + b"x" * 2100 + b'"'
    connection.write(
        b"POST /echo HTTP/1.1\r\nHost: device\r\nConnection: close\r\n"
        + f"Content-Length: {len(body)}\r\n\r\n".encode()
        + body
    )
    status, _, answer = response(board, connection, 0)
    assert status == b"HTTP/1.1 413 Content Too Large"
    assert json.loads(answer) == {"error": "body over 2048 bytes"}
    # The firmware prints its answer once it has sent it, before the test reads it.
    assert console.lines(r"^http_server: POST /echo -> 413$")


@pytest.mark.parametrize("how", ["reset", "power cycle"])
def test_a_reset_loses_the_tests_connections_until_the_device_listens_again(
    board: Esp32Sim, wifi: Wifi, console: Console, how: str
) -> None:
    network = listening(board, wifi, console)
    before = network.connect(80)
    board.wait_until(before.established, within=seconds(1))
    closed = before.closed
    if how == "reset":
        board.reset()
    else:
        board.power_off()
    with pytest.raises(ConnectionEnded, match=r"was lost when the device (reset|lost its power)"):
        board.wait_until(closed, within=seconds(1))
    assert before.state == "lost" and network.device_address is None
    with pytest.raises(NotReachable, match="the device has no address yet"):
        network.connect(80)
    listens = console.line(r"^http_server: listening on port 80$")
    if how == "power cycle":
        board.power_on()
    board.wait_until(listens, within=seconds(30))
    after = network.connect(80)
    after.write(b"GET /status HTTP/1.1\r\nHost: device\r\nConnection: close\r\n\r\n")
    board.wait_until(after.closed, within=seconds(5))
    assert (
        after.local_port == 49153
        and json.loads(after.text.partition("\r\n\r\n")[2])["requests"] == 1
    )
    assert board.link.error is None


def test_http_client_gets_status_and_posts_json(
    board: Esp32Sim, wifi: Wifi, console: Console
) -> None:
    network = listening(board, wifi, console)
    get = network.http_client.get("/status", headers={"Accept": "application/json"})
    status = board.wait_until(get.response, within=seconds(5))
    assert status.status == 200
    assert status.headers["content-type"] == "application/json"
    assert status.json()["status"] == "ok" and status.json()["requests"] == 1
    payload = {"id": 7, "text": "x" * 1800}
    post = network.http_client.post("/echo", json=payload)
    echo = board.wait_until(post.response, within=seconds(5))
    assert echo.status == 200 and echo.headers["content-type"] == "application/json"
    assert echo.json()["echo"] == payload
    assert "GET /status → 200" in board.report()
    assert "POST /echo → 200" in board.report()
    assert board.link.warnings == [] and board.link.error is None


def test_http_client_puts_and_deletes(board: Esp32Sim, wifi: Wifi, console: Console) -> None:
    network = listening(board, wifi, console)
    client = network.http_client
    payload = {"id": 7, "rate": 5}
    put = client.request("PUT", "/echo", json=payload)
    echo = board.wait_until(put.response, within=seconds(5))
    assert echo.status == 200 and echo.json() == {
        "echo": payload,
        "bytes": len(json.dumps(payload)),
    }
    deleted = client.request("DELETE", "/echo", headers={"Authorization": "x"})
    empty = board.wait_until(deleted.response, within=seconds(5))
    assert empty.status == 204 and empty.body == b""
    refused = client.request("DELETE", "/echo")
    unauthorized = board.wait_until(refused.response, within=seconds(5))
    assert unauthorized.status == 401
    assert unauthorized.headers["www-authenticate"] == "Bearer"
    assert unauthorized.json() == {"error": "unauthorized"}
    assert [e.method for e in client.exchanges] == ["PUT", "DELETE", "DELETE"]
    assert console.lines(r"^http_server: PUT /echo -> 200$")
    assert console.lines(r"^http_server: DELETE /echo -> 204$")
    assert console.lines(r"^http_server: DELETE /echo -> 401$")
    report = board.report()
    assert "http client: device:80/1 PUT /echo requested" in report
    assert "PUT /echo → 200" in report
    assert "DELETE /echo → 204" in report and "DELETE /echo → 401" in report
    assert board.link.warnings == [] and board.link.error is None


def test_a_get_sent_at_the_lease_is_answered_once_its_syn_goes_again(
    board: Esp32Sim, wifi: Wifi
) -> None:
    # The device takes the leased address only once its DHCP client's ARP check is done, about 1 s
    # after the ACK, and drops a SYN to it until then, silently: the first SYN gets no answer and
    # the one 1 s later is accepted, with no wait for a line of the firmware's.
    network = wifi.access_point(SSID, password=PASSWORD)
    lease = network.dhcp.next_lease()
    board.power_on()
    leased = board.wait_until(lease, within=seconds(15))
    get = network.http_client.get("/status")
    status = board.wait_until(get.response, within=seconds(3))
    assert status.status == 200 and status.json()["requests"] == 1
    connection = get.connection
    first, again = connection.syns
    assert 0 <= first.ns - leased.at.ns <= 1_000_000
    assert again.ns - first.ns == 1_000_000_000
    assert connection.established_at is not None and connection.established_at > again
    name = "net: TCP 10.64.0.1:49152 → 10.64.0.2:80"
    assert f"{name} SYN again, 2 of 7" in [e.get("event") for e in network.events]
    assert board.link.warnings == [] and board.link.error is None


def test_a_wait_on_a_syn_with_no_answer_yet_says_so(board: Esp32Sim, wifi: Wifi) -> None:
    # What docs/features/network-user.md quotes, at the times it quotes.
    network = wifi.access_point(SSID, password=PASSWORD)
    lease = network.dhcp.next_lease()
    board.power_on()
    board.wait_until(lease, within=seconds(15))
    get = network.http_client.get("/status")
    network.connect(8080)
    with pytest.raises(NeverHappened) as error:
        board.wait_until(get.response, within=ms(500))
    assert str(error.value) == (
        "HTTP GET /status response did not happen within 0.5 s: the SYN at 1.033 s has had no"
        " answer in 0.5 s (no SYN-ACK, no RST); waited from 1.033 s to 1.533 s of the board's time"
    )
    assert network.report()[-3:] == [
        "TCP connections the test opened:",
        "  device:80/1  TCP 10.64.0.1:49152 → 10.64.0.2:80  connecting: the SYN at 1.033 s has had"
        " no answer in 0.5 s (no SYN-ACK, no RST)",
        "  device:8080/1  TCP 10.64.0.1:49153 → 10.64.0.2:8080  connecting: the SYN at 1.033 s has"
        " had no answer in 0.5 s (no SYN-ACK, no RST)",
    ]
    # Once the device has its address, the SYNs that go again find the server, and no listener.
    assert board.wait_until(get.response, within=seconds(3)).status == 200
    assert network.report()[-2:] == [
        "  device:80/1  TCP 10.64.0.1:49152 → 10.64.0.2:80  established at 2.037 s",
        "  device:8080/1  TCP 10.64.0.1:49153 → 10.64.0.2:8080  refused at 2.037 s",
    ]


def test_a_syn_to_a_port_nobody_listens_on_is_refused_once_the_device_has_its_address(
    board: Esp32Sim, wifi: Wifi
) -> None:
    network = wifi.access_point(SSID, password=PASSWORD)
    lease = network.dhcp.next_lease()
    board.power_on()
    board.wait_until(lease, within=seconds(15))
    connection = network.connect(8080)
    refused = board.wait_until(connection.refused, within=seconds(3))
    # Dropped before the address, as on port 80; a RST once the device has it.
    assert len(connection.syns) == 2 and refused > connection.syns[1]


REFUSAL = (
    b"HTTP/1.1 429 Too Many Requests\r\nContent-Type: application/json\r\nContent-Length: 18\r\n"
    b"Retry-After: 30\r\nConnection: close\r\n\r\n"
    b'{"error":"locked"}'
)


def test_a_response_cut_off_by_the_devices_reset_names_how_far_it_got(
    board: Esp32Sim, wifi: Wifi, console: Console
) -> None:
    # POST /refuse answers 429 without reading the body and returns ESP_FAIL: esp_http_server
    # closes the socket with request bytes still in lwIP, and lwIP's close sends a RST and drops
    # the part of the response still queued behind the first send. The server reads the head in
    # 128-byte blocks, so the request goes far past 128 bytes: 336 of them, a 219-byte body.
    # What docs/features/network-user.md quotes.
    network = listening(board, wifi, console)
    post = network.http_client.post("/refuse", json={"pin": "9999", "note": "x" * 192})
    with pytest.raises(ConnectionEnded) as error:
        board.wait_until(post.response, within=seconds(5))
    received = post.connection.received
    # The first send of httpd_resp_send: the status line, Content-Type and Content-Length.
    assert received == (
        b"HTTP/1.1 429 Too Many Requests\r\nContent-Type: application/json\r\n"
        b"Content-Length: 18\r\n"
    )
    assert REFUSAL.startswith(received) and len(received) < len(REFUSAL)
    assert str(error.value) == (
        "HTTP POST /refuse: TCP 10.64.0.1:49152 → 10.64.0.2:80: reset before HTTP response"
        " completed: 84 bytes of the head, status line 'HTTP/1.1 429 Too Many Requests', no blank"
        " line yet"
    )
    assert post.connection.state == "reset"
    assert "net: TCP 10.64.0.1:49152 → 10.64.0.2:80 reset by the device" in [
        e.get("event") for e in network.events
    ]
    assert console.lines(
        r"^http_server: POST /refuse -> 429, 219 body bytes, none read by the handler$"
    )


def test_a_refusal_with_nothing_left_unread_arrives_whole(
    board: Esp32Sim, wifi: Wifi, console: Console
) -> None:
    network = listening(board, wifi, console)
    # No body; and a body of 8 bytes in a 123-byte request, which the server's first 128-byte
    # read of the head takes whole. Each on a connection of its own.
    for body, length in [(None, 0), ({"p": 1}, 8)]:
        post = network.http_client.post("/refuse", json=body)
        response = board.wait_until(post.response, within=seconds(5))
        assert post.connection.received == REFUSAL
        assert response.status == 429 and response.headers["retry-after"] == "30"
        assert response.json() == {"error": "locked"}
        assert console.lines(rf"^http_server: POST /refuse -> 429, {length} body bytes, none read")
    assert board.link.warnings == [] and board.link.error is None


# WebSocket on /ws, with network.websocket.


def websocket(board: Esp32Sim, wifi: Wifi, console: Console) -> WebSocketConnection:
    network = listening(board, wifi, console)
    ws = network.websocket("/ws")
    opened = board.wait_until(ws.opened, within=seconds(5))
    assert opened.subprotocol is None and opened.headers["upgrade"] == "websocket"
    assert console.lines(r"^http_server: ws open on socket \d+$")
    return ws


def test_a_websocket_echoes_and_a_reply_can_come_twice(
    board: Esp32Sim, wifi: Wifi, console: Console
) -> None:
    ws = websocket(board, wifi, console)
    ws.send_text("hello")
    echo = board.wait_until(ws.next_message(text="hello"), within=seconds(1))
    assert echo.data == b"hello"
    ws.send_binary(b"\x00\x01\x02")
    binary = board.wait_until(ws.next_message(), within=seconds(1))
    assert binary.text is None and binary.data == b"\x00\x01\x02"
    ws.send_text("twice")
    first = board.wait_until(ws.next_message(text="twice"), within=seconds(1))
    board.wait(ms(500))
    assert [m.text for m in ws.messages] == ["hello", None, "twice", "twice"]
    assert ws.messages[2] is first and ws.messages[3].at >= first.at
    assert console.lines(r'^http_server: ws <- text "twice"$')
    assert board.link.warnings == [] and board.link.error is None
    report = board.report()
    assert "websocket: device:80/1 GET /ws open" in report
    assert "websocket: device:80/1 → text 5 bytes" in report
    assert "websocket: device:80/1 ← text 5 bytes" in report


def test_a_late_reply_misses_a_short_deadline_and_meets_a_longer_one(
    board: Esp32Sim, wifi: Wifi, console: Console
) -> None:
    ws = websocket(board, wifi, console)
    later = ws.next_message(text="later")
    sent = board.now
    ws.send_text("later")
    with pytest.raises(NeverHappened):
        board.wait_until(later, within=seconds(1))
    message = board.wait_until(later, within=seconds(2))
    assert message.at - sent >= seconds(2)
    assert console.lines(r"^http_server: ws later to socket \d+ -> ESP_OK$")


def test_a_ping_gets_its_pong(board: Esp32Sim, wifi: Wifi, console: Console) -> None:
    ws = websocket(board, wifi, console)
    pong = ws.next_pong(b"beat")
    ws.ping(b"beat")
    assert board.wait_until(pong, within=seconds(1)).data == b"beat"
    assert ws.pongs == [pong()]


def test_the_test_closes_and_the_device_answers_and_hangs_up(
    board: Esp32Sim, wifi: Wifi, console: Console
) -> None:
    ws = websocket(board, wifi, console)
    ws.close(1000, "done")
    closed = board.wait_until(ws.closed, within=seconds(1))
    # esp_http_server answers with an empty close frame, then closes the connection.
    assert (closed.code, closed.reason) == (None, "")
    board.wait_until(ws.connection.closed, within=seconds(1))
    board.wait(ms(100))
    assert ws.connection.state == "closed"


def test_the_device_closes_with_1000_on_bye(board: Esp32Sim, wifi: Wifi, console: Console) -> None:
    ws = websocket(board, wifi, console)
    ws.send_text("bye")
    closed = board.wait_until(ws.closed, within=seconds(1))
    assert (closed.code, closed.reason) == (1000, "bye")
    # The test's close frame in answer gets esp_http_server's own, and its close.
    board.wait_until(ws.connection.closed, within=seconds(1))
    board.wait(ms(100))
    assert ws.connection.state == "closed"
    with pytest.raises(ConnectionEnded, match="the device closed it with 1000"):
        ws.send_text("again")


def test_a_reset_with_a_reply_pending_makes_the_devices_send_fail(
    board: Esp32Sim, wifi: Wifi, console: Console
) -> None:
    ws = websocket(board, wifi, console)
    pending = ws.next_message(text="later")
    received = console.line(r'^http_server: ws <- text "later"$')
    ws.send_text("later")
    board.wait_until(received, within=seconds(1))
    ws.reset()
    with pytest.raises(ConnectionEnded, match="was reset by the test before the device sent"):
        board.wait_until(pending, within=seconds(1))
    failed = console.line(r"^http_server: ws later to socket \d+ -> ESP_ERR_INVALID_ARG$")
    board.wait_until(failed, within=seconds(3))
    assert ws.connection.state == "aborted"
    assert board.link.error is None


def test_a_late_reply_never_reaches_a_session_that_took_the_socket_since(
    board: Esp32Sim, wifi: Wifi, console: Console
) -> None:
    network = listening(board, wifi, console)
    first = network.websocket("/ws")
    board.wait_until(first.opened, within=seconds(5))
    received = console.line(r'^http_server: ws <- text "later"$')
    first.send_text("later")
    board.wait_until(received, within=seconds(1))
    first.reset()
    second = network.websocket("/ws")
    board.wait_until(second.opened, within=seconds(1))
    [old, new] = console.lines(r"^http_server: ws open on socket (\d+)$")
    assert old[1] == new[1], "the new session took the socket's number"
    skipped = console.line(r"^http_server: ws later to socket \d+ -> another session, not sent$")
    board.wait_until(skipped, within=seconds(3))
    assert second.messages == []


def test_a_later_sent_again_restarts_the_delay_and_gets_one_reply(
    board: Esp32Sim, wifi: Wifi, console: Console
) -> None:
    ws = websocket(board, wifi, console)
    ws.send_text("later")
    board.wait(seconds(1))
    again = board.now
    ws.send_text("later")
    reply = board.wait_until(ws.next_message(text="later"), within=seconds(3))
    assert reply.at - again >= seconds(2)
    board.wait(seconds(3))
    assert [m.text for m in ws.messages] == ["later"]
    assert len(console.lines(r"^http_server: ws later to socket \d+ -> ESP_OK$")) == 1
