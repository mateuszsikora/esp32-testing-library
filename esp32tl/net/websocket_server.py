"""The network's HTTP server as the server of the device's WebSocket client, RFC 6455 §4.2:
`HttpServer.websocket(path)` returns a `WebSocketEndpoint`, which answers a valid upgrade request
for `path` with `101 Switching Protocols`, or with the test's `refuse`, and an invalid one with
`400 Bad Request`. Each connection it accepts is a `WebSocketPeer`, which takes the `_Exchange`'s
stream from the 101 on and reads the device's frames with the codec of `esp32tl.net.websocket`, as
the test's own client does: the same histories, conditions and sends, with the server's frames
unmasked and the device's required masked. An `on_message` handler answers each message as it is
routed, at its time on the board's clock.
"""

import base64
import binascii
import ipaddress
import re
from collections.abc import Callable, Sequence

from esp32tl.interfaces.condition import Condition, FirstFrom
from esp32tl.interfaces.history import History
from esp32tl.net.handlers import handling, reraise
from esp32tl.net.http import HttpRequest, HttpResponse, Switch, Upgrading, served_path
from esp32tl.net.http_client import TOKEN
from esp32tl.net.ip import StreamClose
from esp32tl.net.websocket import (
    ProtocolError,
    WebSocketMessage,
    _WebSocket,
    accept_value,
)

# A Host field's value (RFC 9112 3.2): RFC 3986's `host [ ":" port ]` (3.2.2, 3.2.3), an IP literal
# in brackets or a reg-name, which covers an IPv4 address too; never empty for an origin-form
# target. A reg-name is unreserved and sub-delims characters and well-formed percent escapes; an IP
# literal is an IPv6 address, checked by `ipaddress`, or an IPvFuture.
_REG_NAME = r"(?:[A-Za-z0-9\-._~!$&'()*+,;=]|%[0-9A-Fa-f]{2})+"
_HOST = re.compile(rf"(?:\[(?P<literal>[^\]]*)\]|{_REG_NAME})(?::[0-9]*)?")
_IPVFUTURE = re.compile(r"v[0-9A-Fa-f]+\.[A-Za-z0-9\-._~!$&'()*+,;=:]+")


def _is_host(value: str) -> bool:
    """Whether `value` is RFC 3986's `host [ ":" port ]`, as a Host field holds it."""
    matched = _HOST.fullmatch(value)
    if matched is None:
        return False
    literal = matched["literal"]
    if literal is None or _IPVFUTURE.fullmatch(literal):
        return True
    # RFC 3986 has no zone identifier, which `ipaddress` would take after a `%`.
    if "%" in literal:
        return False
    try:
        ipaddress.IPv6Address(literal)
    except ValueError:
        return False
    return True


def _fields(request: HttpRequest, name: str) -> list[str]:
    """Every value of the fields called `name`, whatever its case, in order."""
    return [value for key, value in request.headers if key.lower() == name]


def _tokens(request: HttpRequest, name: str) -> list[str]:
    """The comma-separated elements of every field called `name`, stripped, empty ones left out."""
    return [
        part.strip()
        for value in _fields(request, name)
        for part in value.split(",")
        if part.strip()
    ]


def invalid_upgrade(request: HttpRequest) -> tuple[str, dict[str, str]] | None:
    """What makes `request` no WebSocket opening handshake (RFC 6455 §4.2.1), and the header
    fields its `400` carries, or `None` for one that is: a `GET` in HTTP/1.1 with one `Host`,
    `Upgrade` naming `websocket`, `Connection` naming `Upgrade`, one `Sec-WebSocket-Key` of 16 bytes
    in base64, the subprotocols it offers, if any, tokens named once, and
    `Sec-WebSocket-Version: 13`. A wrong version's `400` names the version the server takes
    (§4.2.2)."""
    why = _invalid(request)
    if why is not None:
        return why, {}
    versions = _fields(request, "sec-websocket-version")
    if [version.strip() for version in versions] != ["13"]:
        shown = ", ".join(repr(version) for version in versions) or "none"
        return f"Sec-WebSocket-Version {shown}, not 13", {"Sec-WebSocket-Version": "13"}
    return None


def _invalid(request: HttpRequest) -> str | None:
    """What makes `request` no opening handshake but its version, or `None`."""
    if request.method != "GET":
        return f"the method is {request.method}, not GET"
    if request.version != "HTTP/1.1":
        return f"the version is {request.version}, not HTTP/1.1"
    hosts = _fields(request, "host")
    if len(hosts) != 1:
        # RFC 9112 3.2: a request with no Host, more than one, or an invalid one gets 400.
        return "no Host" if not hosts else f"{len(hosts)} Host fields, not one"
    if not _is_host(hosts[0]):
        return f"Host {hosts[0]!r} is not a host and an optional port"
    if "websocket" not in {token.lower() for token in _tokens(request, "upgrade")}:
        return "no Upgrade: websocket"
    if "upgrade" not in {token.lower() for token in _tokens(request, "connection")}:
        return "no Connection: Upgrade"
    keys = _fields(request, "sec-websocket-key")
    if len(keys) != 1:
        return f"{len(keys)} Sec-WebSocket-Key fields, not one"
    try:
        nonce = base64.b64decode(keys[0].strip(), validate=True)
    except (binascii.Error, ValueError):
        nonce = b""
    if len(nonce) != 16:
        return f"Sec-WebSocket-Key {keys[0]!r} is not 16 bytes in base64"
    offered = _tokens(request, "sec-websocket-protocol")
    for name in offered:
        if not TOKEN.fullmatch(name):
            return f"Sec-WebSocket-Protocol names {name!r}, which is not a token"
    if len(set(offered)) != len(offered):
        # RFC 6455 §4.1: the subprotocols a client offers are unique.
        twice = sorted({name for name in offered if offered.count(name) > 1})
        return f"Sec-WebSocket-Protocol names {', '.join(twice)} more than once"
    return None


class WebSocketPeer(_WebSocket):
    """One WebSocket the device's client opened to the endpoint at `path`: `request` is its
    upgrade, `subprotocol` the one the server chose, `None` for none.

    What the device sends is recorded as it arrives, whether or not the test polls, as on the
    test's own client: whole messages in `messages`, pongs in `pongs`, the device's close frame,
    which `closed` returns; a ping is answered with a pong and a close frame with one carrying its
    code, after which the server closes the TCP connection, as RFC 6455 §7.1.1 has the server
    close first. The test sends with `send_text`, `send_binary`, `ping` and `close`, unmasked, at
    the board's current instant, and `reset()` ends the TCP connection with a RST. Every frame
    from the device must be masked: an unmasked one, as any protocol error, fails the connection
    with a close frame carrying its code (1002, 1007 or 1009) and the server's FIN."""

    def __init__(
        self,
        request: HttpRequest,
        subprotocol: str | None,
        identity: str,
        write: Callable[[bytes], None],
        close: StreamClose,
        *,
        now: Callable[[], int],
        log: Callable[[str], None],
        on_message: Callable[[WebSocketMessage, "WebSocketPeer"], None] | None,
        test_error: Callable[[BaseException], None],
    ) -> None:
        super().__init__(log, masked=True)
        self.request = request
        self.path = request.path
        self.subprotocol = subprotocol
        self._id = identity
        self._write_out = write
        self._close = close
        self._clock = now
        self._handler = on_message
        self._test_error = test_error
        self._failures: list[BaseException] = []
        # How the TCP connection ended, as the errors say it, or `None` while it is open.
        self._tcp: str | None = None

    @property
    def name(self) -> str:
        """`WebSocket 10.64.0.2:49153 /ws`: the device's address and port, and the path."""
        return f"WebSocket {self._id} {self.path}"

    @property
    def _identity(self) -> str:
        return self._id

    def _now(self) -> int:
        return self._clock()

    def _write(self, data: bytes) -> None:
        self._write_out(data)

    def _key(self) -> bytes | None:
        return None  # a server's frames are not masked (RFC 6455 §5.1)

    def _over_tcp(self) -> str | None:
        return self._tcp

    def _end_tcp(self) -> None:
        self._close()

    def _closed_by_device(self) -> None:
        # Both close frames have crossed, whichever went first: the server closes the TCP
        # connection (RFC 6455 §7.1.1).
        self._close()

    def reset(self) -> None:
        """End the TCP connection with a RST at once, with no close frame, as a server that
        vanishes: the device's next send on it fails. Nothing once it has ended."""
        if self._tcp is not None:
            return
        self._reset = True
        self._tcp = "its TCP connection was reset by the test"
        self._log(f"websocket: {self._id} reset by the test")
        self._close(reset=True)

    def _received_message(self, message: WebSocketMessage) -> None:
        if self._handler is None:
            return
        try:
            with handling(f"the WebSocket endpoint's on_message handler for {self.path!r}"):
                answer = self._handler(message, self)
            if answer is not None:
                raise TypeError(
                    f"http.websocket: the on_message handler for {self.path!r} returned"
                    f" {answer!r}, not None: send the answer with the peer's send_text or"
                    " send_binary"
                )
        except BaseException as error:
            # pytest.fail and pytest.skip too, as for the HTTP server's handler: the run goes on,
            # and the test's wait raises it.
            self._log(f"websocket: {self._id} on_message failed: {type(error).__name__}: {error}")
            self._failures.append(error)

    # The `Connection` of the TCP connection, from the 101 on.

    def on_data(self, data: bytes) -> None:
        if self._error is not None:
            return
        try:
            self._feed(data)
        except ProtocolError as error:
            self._fail(ValueError(f"{self.name}: {error}"), error.code)
        finally:
            failures, self._failures = self._failures, []
            for failure in failures:
                self._test_error(failure)

    def on_close(self) -> None:
        if self._tcp is None:
            self._tcp = "its TCP connection ended"
        if self._error is None:
            self._note_end()


# An `on_message` handler: called with each whole message from the device and the peer it came on.
MessageHandler = Callable[[WebSocketMessage, WebSocketPeer], None]


class WebSocketEndpoint(Upgrading):
    """What `HttpServer.websocket(path, ...)` serves at `path`: each valid upgrade request gets
    `101 Switching Protocols`, with `subprotocol` when the device offered it, and its connection is
    a `WebSocketPeer` in `connections`; with `refuse`, every upgrade gets that response instead. A
    request for the path that is no valid upgrade gets `400 Bad Request`. Every request for it is
    recorded in `HttpServer.requests`."""

    def __init__(
        self,
        path: str,
        *,
        subprotocol: str | None = None,
        refuse: HttpResponse | None = None,
        on_message: MessageHandler | None = None,
        now: Callable[[], int],
        log: Callable[[str], None] = lambda line: None,
        test_error: Callable[[BaseException], None] = reraise,
    ) -> None:
        self.path = served_path(path, "http.websocket")
        if subprotocol is not None and (
            not isinstance(subprotocol, str) or not TOKEN.fullmatch(subprotocol)
        ):
            raise ValueError(f"http.websocket: subprotocol {subprotocol!r} is not a token")
        if refuse is not None and not isinstance(refuse, HttpResponse):
            raise TypeError(f"http.websocket: refuse is an HttpResponse, not {refuse!r}")
        if on_message is not None and not callable(on_message):
            raise TypeError(f"http.websocket: on_message {on_message!r} is not callable")
        self.subprotocol = subprotocol
        self.refuse = refuse
        self.on_message = on_message
        self._now = now
        self._log = log
        self._test_error = test_error
        self._connections: list[WebSocketPeer] = []

    def __repr__(self) -> str:
        return f"<WebSocket endpoint {self.path!r}>"

    @property
    def connections(self) -> Sequence[WebSocketPeer]:
        """Every connection the endpoint accepted, in order, as each opened."""
        return History(self._connections)

    def next_connection(self) -> Condition[WebSocketPeer | None]:
        """A condition returning the first connection the endpoint accepts after this call."""
        first = FirstFrom(lambda: self.connections, len(self._connections), lambda peer: True)
        return Condition(first, f"the next WebSocket connection to {self.path!r}", "WebSocket")

    def _upgrade(self, request: HttpRequest, peer: tuple[str, int]) -> HttpResponse | Switch:
        identity = f"{peer[0]}:{peer[1]}"
        what = f"websocket: {identity} {request.method} {request.target}"
        invalid = invalid_upgrade(request)
        if invalid is not None:
            why, headers = invalid
            self._log(f"{what} refused with 400: {why}")
            return HttpResponse(400, f"not a WebSocket upgrade: {why}\n", headers=headers)
        if self.refuse is not None:
            self._log(f"{what} refused with {self.refuse.status}")
            return self.refuse
        chosen = (
            self.subprotocol
            if self.subprotocol in _tokens(request, "sec-websocket-protocol")
            else None
        )
        key = _fields(request, "sec-websocket-key")[0].strip()
        lines = [
            "HTTP/1.1 101 Switching Protocols",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Accept: {accept_value(key)}",
            *([f"Sec-WebSocket-Protocol: {chosen}"] if chosen is not None else []),
        ]

        def open_(write: Callable[[bytes], None], close: StreamClose) -> WebSocketPeer:
            connection = WebSocketPeer(
                request,
                chosen,
                identity,
                write,
                close,
                now=self._now,
                log=self._log,
                on_message=self.on_message,
                test_error=self._test_error,
            )
            self._connections.append(connection)
            self._log(f"{what} open" + (f", subprotocol {chosen!r}" if chosen is not None else ""))
            return connection

        return Switch(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"), open_)
