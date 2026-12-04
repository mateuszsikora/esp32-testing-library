"""Device HTTP responses may arrive across arbitrary TCP boundaries."""

import pytest

from esp32tl.net import Internet
from esp32tl.net.client import ConnectionEnded, TcpConnection
from esp32tl.net.http_client import HttpClient

ClientFixture = tuple[HttpClient, TcpConnection, list[bytes], Internet]


@pytest.fixture
def client() -> tuple[HttpClient, TcpConnection, list[bytes], Internet]:
    network = Internet(lambda: 42)
    connection = TcpConnection(
        "10.64.0.2", 80, "10.64.0.1", "device:80/1", lambda: 42, lambda direction, data: None
    )
    sent: list[bytes] = []
    connection._opened(49152, sent.append, lambda *, reset=False: None)
    return HttpClient(lambda port: connection, network.log), connection, sent, network


@pytest.mark.parametrize(
    "wire",
    [
        b'HTTP/1.1 200 OK\r\nContent-Length: 11\r\n\r\n{"ok":true}',
        b'HTTP/1.1 200 OK\r\n\r\n{"ok":true}',
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
        b'5;test=yes\r\n{"ok"\r\n6\r\n:true}\r\n0\r\nX-Trailer: value\r\n\r\n',
    ],
)
def test_framing_at_every_split(client: ClientFixture, wire: bytes) -> None:
    # A fresh exchange for every possible packet boundary, including within CRLF.
    for split in range(len(wire) + 1):
        http, connection, sent, network = client
        connection._received.clear()
        connection._observers.clear()
        connection.closed_at = None
        connection._closing = False
        exchange = http.get("/status", headers={"Accept": "application/json"})
        connection.on_data(wire[:split])
        connection.on_data(wire[split:])
        if b"Content-Length" not in wire and b"chunked" not in wire:
            assert exchange.response() is None
        connection.on_close()
        response = exchange.response()
        assert response is not None
        assert response.status == 200 and response.json() == {"ok": True}
        assert response.text == '{"ok":true}' and response.body == b'{"ok":true}'
        assert exchange.response() is response
    assert "Connection: close\r\n" in sent[0].decode()
    assert "http client: device:80/1 GET /status → 200" in "\n".join(network.report())
    assert network.transcript()["events"] == network.events


@pytest.mark.parametrize(
    ("wire", "error"),
    [
        (b"nonsense\r\n\r\n", "malformed status line"),
        (b"HTTP/1.1 200 OK\r\nBad header\r\n\r\n", "malformed header"),
        (b"HTTP/1.1 200 OK\r\nContent-Length: -1\r\n\r\n", "invalid Content-Length"),
        (b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\na", "body completed"),
        (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nz\r\n", "chunk size"),
        (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n1\r\naXX", "CRLF"),
        (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n", "body completed"),
        (
            b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nTransfer-Encoding: chunked\r\n\r\n",
            "both Content-Length",
        ),
        (b"HTTP/1.1 200 OK\r\nConnection: keep-alive\r\n\r\n", "keep-alive"),
        (b"HTTP/1.1 200 OK\r\nContent-Length: 1048577\r\n\r\n", "exceeds"),
        (b"HTTP/1.1", "head completed"),
    ],
)
def test_malformed_responses_fail_the_condition(
    client: ClientFixture, wire: bytes, error: str
) -> None:
    http, connection, _, network = client
    exchange = http.get("/")
    connection.on_data(wire)
    connection.on_close()
    for _ in range(2):
        with pytest.raises(ValueError, match=error):
            exchange.response()
    assert error in "\n".join(network.report())


def test_post_json_and_no_content(client: ClientFixture) -> None:
    http, connection, sent, _ = client
    exchange = http.post("/echo", json={"value": "ż"})
    head, body = sent[0].split(b"\r\n\r\n")
    assert b"Content-Type: application/json" in head
    assert f"Content-Length: {len(body)}".encode() in head
    assert body.decode() == '{"value": "ż"}'
    connection.on_data(b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 204 No Content\r\n\r\n")
    response = exchange.response()
    assert response is not None
    assert response.status == 204
    assert response.body == b""


@pytest.mark.parametrize("kind", ["refused", "reset", "lost"])
def test_connection_failure(client: ClientFixture, kind: str) -> None:
    http, connection, _, _ = client
    exchange = http.get("/")
    connection.on_end(kind)
    with pytest.raises(ConnectionEnded, match=kind):
        exchange.response()


@pytest.mark.parametrize(
    "headers",
    [
        {"Connection": "keep-alive"},
        {"X-Test": "a\r\nb"},
        {"Content-Length": "123"},
        {"Bad Name": "a"},
    ],
)
def test_invalid_request_opens_no_connection(
    client: ClientFixture, headers: dict[str, str]
) -> None:
    http, _, sent, _ = client
    with pytest.raises(ValueError):
        http.get("/", headers=headers)
    assert not sent and not http.exchanges


def test_tls_and_body_conflict_refused(client: ClientFixture) -> None:
    http, _, sent, _ = client
    with pytest.raises(ValueError, match="TLS"):
        http.get("https://device/status")
    with pytest.raises(ValueError, match="body or json"):
        http.post("/", "body", json={})
    assert not sent


@pytest.mark.parametrize(
    "partial",
    [
        b"HTTP/1.1 200 OK\r\n\r\npartial",
        b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\npartial",
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n7\r\npartial\r\n",
    ],
)
def test_reset_is_not_a_body_delimiter(client: ClientFixture, partial: bytes) -> None:
    http, connection, _, _ = client
    exchange = http.get("/")
    connection.on_data(partial)
    assert exchange.response() is None
    connection.on_end("reset")
    with pytest.raises(ConnectionEnded, match="reset"):
        exchange.response()


@pytest.mark.parametrize(
    ("wire", "error"),
    [
        (b"HTTP/1.1 101 Switching Protocols\r\n\r\n", "protocol switching"),
        (b"HTTP/1.1 100 Continue\r\n\r\n" * 17, "informational responses"),
        (
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n0\r\nbad\r\n\r\n",
            "malformed header",
        ),
        (b"HTTP/1.1 200 OK\r\nConnection: upgrade,keep-alive\r\n\r\n", "keep-alive"),
    ],
)
def test_unsupported_and_malformed_metadata(client: ClientFixture, wire: bytes, error: str) -> None:
    http, connection, _, _ = client
    exchange = http.get("/")
    connection.on_data(wire)
    with pytest.raises(ValueError, match=error):
        exchange.response()


@pytest.mark.parametrize("section", ["head", "chunk size", "trailers"])
@pytest.mark.parametrize("extra", [0, 1])
@pytest.mark.parametrize("split", [0, 1, 2, 3, 4])
def test_metadata_limits_ignore_partial_delimiters(
    client: ClientFixture, section: str, extra: int, split: int
) -> None:
    http, connection, _, _ = client
    exchange = http.get("/")
    chunked = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
    if section == "head":
        prefix = b""
        field = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nX-Pad: "
        delimiter, suffix = b"\r\n\r\n", b""
    elif section == "chunk size":
        prefix, field = chunked, b"1;pad="
        delimiter, suffix = b"\r\n", b"x\r\n0\r\n\r\n"
    else:
        prefix, field = chunked + b"0\r\n", b"X-Pad: "
        delimiter, suffix = b"\r\n\r\n", b""
    field += b"a" * (65536 + extra - len(field))
    connection.on_data(prefix + field + delimiter[:split])
    if not extra and split < len(delimiter):
        assert exchange.response() is None
    connection.on_data(delimiter[split:] + suffix)
    if extra:
        with pytest.raises(ValueError, match="exceeds 65536 bytes"):
            exchange.response()
    else:
        response = exchange.response()
        assert response is not None and response.status == 200
        assert response.body == (b"x" if section == "chunk size" else b"")


@pytest.mark.timeout(5)
def test_many_small_chunks_do_not_stall_network_callbacks(client: ClientFixture) -> None:
    # The previous repeated decoding took ~19 s for this 32 KiB response; incremental
    # parsing takes well below a second. The generous timeout catches that regression
    # without asserting a machine-specific benchmark ratio.
    http, connection, _, _ = client
    exchange = http.get("/")
    wire = (
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
        + b"1\r\nx\r\n" * 32000
        + b"0\r\n\r\n"
    )
    for offset in range(0, len(wire), 1460):
        connection.on_data(wire[offset : offset + 1460])
    response = exchange.response()
    assert response is not None and response.body == b"x" * 32000


def test_get_and_post_send_the_bytes_they_always_sent(client: ClientFixture) -> None:
    http, _, sent, _ = client
    http.get("/status", headers={"Accept": "application/json"})
    http.post("/echo", json={"id": 7})
    http.post("/echo", "plain")
    assert sent == [
        b"GET /status HTTP/1.1\r\nHost: 10.64.0.2:80\r\nAccept: application/json\r\n"
        b"Connection: close\r\nContent-Length: 0\r\n\r\n",
        b"POST /echo HTTP/1.1\r\nHost: 10.64.0.2:80\r\nContent-Type: application/json\r\n"
        b'Connection: close\r\nContent-Length: 9\r\n\r\n{"id": 7}',
        b"POST /echo HTTP/1.1\r\nHost: 10.64.0.2:80\r\n"
        b"Connection: close\r\nContent-Length: 5\r\n\r\nplain",
    ]


def test_request_sends_any_method_as_post_sends_its_body(client: ClientFixture) -> None:
    http, connection, sent, network = client
    put = http.request("PUT", "/config", json={"rate": 5})
    assert sent[-1] == (
        b"PUT /config HTTP/1.1\r\nHost: 10.64.0.2:80\r\nContent-Type: application/json\r\n"
        b'Connection: close\r\nContent-Length: 11\r\n\r\n{"rate": 5}'
    )
    assert put.method == "PUT" and http.exchanges == [put]
    http.request("DELETE", "/config", headers={"Authorization": "x"})
    http.request("PATCH", "/config", b"\x00\x01", headers={"Content-Type": "x/y"})
    http.request("purge", "/cache", "text")
    assert sent[1:] == [
        b"DELETE /config HTTP/1.1\r\nHost: 10.64.0.2:80\r\nAuthorization: x\r\n"
        b"Connection: close\r\nContent-Length: 0\r\n\r\n",
        b"PATCH /config HTTP/1.1\r\nHost: 10.64.0.2:80\r\nContent-Type: x/y\r\n"
        b"Connection: close\r\nContent-Length: 2\r\n\r\n\x00\x01",
        # Methods are case-sensitive: sent as given.
        b"purge /cache HTTP/1.1\r\nHost: 10.64.0.2:80\r\n"
        b"Connection: close\r\nContent-Length: 4\r\n\r\ntext",
    ]
    assert [e.method for e in http.exchanges] == ["PUT", "DELETE", "PATCH", "purge"]
    # Every exchange reads the one connection of the fixture: answer them all at once.
    connection.on_data(b"HTTP/1.1 204 No Content\r\n\r\n")
    response = put.response()
    assert response is not None and response.status == 204 and response.body == b""
    report = "\n".join(network.report())
    assert "http client: device:80/1 PUT /config requested" in report
    assert "http client: device:80/1 PUT /config → 204" in report
    assert "http client: device:80/1 DELETE /config requested" in report
    assert network.transcript()["events"] == network.events


@pytest.mark.parametrize(
    ("method", "error"),
    [
        ("", "http_client.request: invalid method ''"),
        ("GET /", "http_client.request: invalid method 'GET /'"),
        ("PÓST", "http_client.request: invalid method 'PÓST'"),
        ("GET\r\n", "http_client.request: invalid method 'GET\\r\\n'"),
        (
            "CONNECT",
            "http_client.request: CONNECT opens a tunnel, which the client does not support",
        ),
    ],
)
def test_request_refuses_a_method_before_connecting(
    client: ClientFixture, method: str, error: str
) -> None:
    http, _, sent, _ = client
    opened: list[int] = []
    http._connect = lambda port: opened.append(port)  # type: ignore[assignment,return-value]
    with pytest.raises(ValueError) as refused:
        http.request(method, "/")
    assert str(refused.value) == error
    assert not opened and not sent and not http.exchanges


def test_request_names_itself_in_its_body_messages(client: ClientFixture) -> None:
    http, _, sent, _ = client
    with pytest.raises(ValueError, match=r"^http_client\.request takes body or json, not both$"):
        http.request("PUT", "/", "body", json={})
    with pytest.raises(TypeError, match=r"^http_client\.request body must be bytes or str$"):
        http.request("PUT", "/", 5)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match=r"^http_client\.post takes body or json, not both$"):
        http.post("/", "body", json={})
    with pytest.raises(TypeError, match=r"^http_client\.post body must be bytes or str$"):
        http.post("/", 5)  # type: ignore[arg-type]
    assert not sent


@pytest.mark.parametrize(
    "head",
    [
        b"HTTP/1.1 200 OK\r\nContent-Length: 1234\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n",
        b"HTTP/1.1 200 OK\r\n\r\n",
        b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 200 OK\r\nContent-Length: 1234\r\n\r\n",
    ],
)
def test_a_response_to_head_ends_at_its_head(client: ClientFixture, head: bytes) -> None:
    http, connection, sent, network = client
    exchange = http.request("HEAD", "/firmware.bin")
    assert sent[0].startswith(b"HEAD /firmware.bin HTTP/1.1\r\n")
    connection.on_data(head)
    response = exchange.response()
    assert response is not None and response.status == 200 and response.body == b""
    if b"1234" in head:
        assert response.headers["content-length"] == "1234"
    assert "http client: device:80/1 HEAD /firmware.bin → 200" in "\n".join(network.report())


LENGTH = b'HTTP/1.1 429 Too Many Requests\r\nContent-Length: 18\r\n\r\n{"error":"locked"}'
CHUNKED = (
    b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
    b"5\r\nhello\r\n6\r\n world\r\n0\r\nX-T: v\r\n\r\n"
)
CONTINUE = b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"
STATUS = "'HTTP/1.1 429 Too Many Requests'"
HEAD, BODY = "head", "body"


# Every cut at which the parser's progress changes: in the status line, at its CRLF, before the
# blank line, at the start, middle and end of a body, of a chunk's size line, data and CRLF, and of
# the trailers.
@pytest.mark.parametrize(
    ("wire", "cut", "part", "progress"),
    [
        (LENGTH, 0, HEAD, "no response bytes"),
        (LENGTH, 1, HEAD, "1 byte of the head, no blank line yet"),
        (LENGTH, 30, HEAD, "30 bytes of the head, no blank line yet"),
        (LENGTH, 31, HEAD, "31 bytes of the head, no blank line yet"),
        (LENGTH, 32, HEAD, f"32 bytes of the head, status line {STATUS}, no blank line yet"),
        (LENGTH, 53, HEAD, f"53 bytes of the head, status line {STATUS}, no blank line yet"),
        (LENGTH, 54, BODY, "429 with Content-Length 18, 0 body bytes"),
        (LENGTH, 55, BODY, "429 with Content-Length 18, 1 body byte"),
        (LENGTH, 71, BODY, "429 with Content-Length 18, 17 body bytes"),
        (CHUNKED, 47, BODY, "200 chunked, 0 chunks, 0 body bytes so far"),
        (CHUNKED, 49, BODY, "200 chunked, 0 chunks, 0 body bytes so far"),
        (CHUNKED, 50, BODY, "200 chunked, 0 chunks, 0 body bytes so far"),
        (CHUNKED, 51, BODY, "200 chunked, 0 chunks, 1 body byte so far"),
        (CHUNKED, 55, BODY, "200 chunked, 0 chunks, 5 body bytes so far"),
        (CHUNKED, 56, BODY, "200 chunked, 0 chunks, 5 body bytes so far"),
        (CHUNKED, 57, BODY, "200 chunked, 1 chunk, 5 body bytes so far"),
        (CHUNKED, 68, BODY, "200 chunked, 2 chunks, 11 body bytes so far"),
        (CHUNKED, 70, BODY, "200 chunked, 2 chunks, 11 body bytes so far"),
        (CHUNKED, 71, BODY, "200 chunked, 2 chunks, 11 body bytes, trailers incomplete"),
        (CHUNKED, 79, BODY, "200 chunked, 2 chunks, 11 body bytes, trailers incomplete"),
        (
            CONTINUE,
            25,
            HEAD,
            "after 1 informational response, 0 bytes of the head, no blank line yet",
        ),
        (
            CONTINUE,
            42,
            HEAD,
            "after 1 informational response, 17 bytes of the head, status line"
            " 'HTTP/1.1 200 OK', no blank line yet",
        ),
    ],
)
@pytest.mark.parametrize("end", ["reset", "fin"])
def test_an_early_end_names_how_far_the_response_got(
    client: ClientFixture, wire: bytes, cut: int, part: str, progress: str, end: str
) -> None:
    http, connection, _, network = client
    exchange = http.get("/")
    connection.on_data(wire[:cut])
    assert exchange.response() is None
    if end == "reset":
        connection.on_end("reset")
        expected = (
            f"HTTP GET /: {connection.name}: reset before HTTP response completed: {progress}"
        )
        error: type[Exception] = ConnectionEnded
    else:
        connection.on_close()
        expected = f"HTTP GET /: connection closed before the response {part} completed: {progress}"
        error = ValueError
    with pytest.raises(error) as raised:
        exchange.response()
    assert type(raised.value) is error and str(raised.value) == expected
    assert f"http client: device:80/1 {expected}" in "\n".join(network.report())


def test_an_unframed_body_cut_by_a_reset_names_its_length(client: ClientFixture) -> None:
    # A FIN ends such a body, so only a reset, a loss or a timeout cuts it short.
    http, connection, _, _ = client
    exchange = http.get("/")
    connection.on_data(b"HTTP/1.1 200 OK\r\n\r\npartial")
    connection.on_end("reset")
    with pytest.raises(ConnectionEnded, match=r": 200 with no Content-Length, 7 body bytes$"):
        exchange.response()


@pytest.mark.parametrize("kind", ["refused", "lost"])
def test_an_end_before_any_byte_says_so(client: ClientFixture, kind: str) -> None:
    http, connection, _, _ = client
    exchange = http.get("/")
    connection.on_end(kind)
    with pytest.raises(ConnectionEnded) as error:
        exchange.response()
    assert str(error.value).endswith(f": {kind} before HTTP response completed: no response bytes")


def test_a_long_status_line_is_quoted_to_80_characters(client: ClientFixture) -> None:
    http, connection, _, _ = client
    exchange = http.get("/")
    status = "HTTP/1.1 200 " + "x" * 100
    connection.on_data(status.encode() + b"\r\n")
    connection.on_end("reset")
    with pytest.raises(ConnectionEnded) as error:
        exchange.response()
    assert str(error.value).endswith(
        f": 115 bytes of the head, status line {status[:80]!r}, no blank line yet"
    )


def test_a_complete_response_followed_by_a_reset_still_completes(client: ClientFixture) -> None:
    http, connection, _, _ = client
    exchange = http.get("/")
    connection.on_data(LENGTH)
    connection.on_end("reset")
    response = exchange.response()
    assert (
        response is not None and response.status == 429 and response.json() == {"error": "locked"}
    )
