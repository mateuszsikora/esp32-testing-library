"""WebSocket, RFC 6455: the frame codec, which either side uses, what both ends the network holds
share (`_WebSocket`), and the test's client of the device's server, `Internet.websocket(path)`,
layered on a `TcpConnection` as `HttpExchange` is. The server's end of the device's own client,
`HttpServer.websocket(path)`, is in `esp32tl.net.websocket_server`.

The codec: `encode_frame` builds one frame, masked with a key when given; `FrameDecoder` takes the
bytes of one direction as they arrive, at any boundary, and returns each frame once it is whole;
`MessageReader` reassembles fragmented messages from those frames, passes control frames on as they
come, inside a fragmented message too, and checks text and close payloads. A protocol error raises
`ProtocolError`, a `ValueError` with the reason and the close code it calls for: 1002, 1007 for
invalid UTF-8, 1009 for a message over `MAX_MESSAGE`.

The client's handshake key and masking keys come from `KeySequence`, a sequence derived from the
connection's identity, `device:80/1`: two runs of a test put the same bytes on the wire. RFC 6455
asks for unpredictable masking keys, against proxies that would cache what a client sends; the
simulated network has no proxy.
"""

import base64
import hashlib
import re
import struct
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from re import Pattern

from esp32tl.interfaces.condition import Condition, FirstFrom
from esp32tl.interfaces.history import History
from esp32tl.net.client import ConnectionEnded, TcpConnection
from esp32tl.net.http import MAX_BODY, MAX_HEAD
from esp32tl.net.http_client import TOKEN, _fields
from esp32tl.units import Duration

CONTINUATION, TEXT, BINARY, CLOSE, PING, PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA
OPCODES = {
    CONTINUATION: "continuation",
    TEXT: "text",
    BINARY: "binary",
    CLOSE: "close",
    PING: "ping",
    PONG: "pong",
}
# A message, whole or reassembled, and a frame's payload, as the HTTP client's bodies.
MAX_MESSAGE = MAX_BODY
MAX_CONTROL = 125  # a control frame's payload (RFC 6455 §5.5)
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"  # RFC 6455 §1.3
# Close codes, RFC 6455 §7.4 and IANA's registry: the codes an endpoint sends, the rest of
# 1000 to 2999 being reserved, and 1005, 1006 and 1015 never on the wire.
CLOSE_CODES = frozenset({1000, 1001, 1002, 1003, *range(1007, 1015)})
PROTOCOL_ERROR, INVALID_DATA, TOO_BIG = 1002, 1007, 1009


class ProtocolError(ValueError):
    """A frame or a message that breaks RFC 6455: the reason, and the close code to fail the
    connection with."""

    def __init__(self, reason: str, code: int = PROTOCOL_ERROR) -> None:
        super().__init__(reason)
        self.code = code


def accept_value(key: str) -> str:
    """`Sec-WebSocket-Accept` for `key`, `Sec-WebSocket-Key` (RFC 6455 §1.3, §4.2.2)."""
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def is_close_code(code: int) -> bool:
    """Whether `code` may be sent in a close frame (RFC 6455 §7.4)."""
    return code in CLOSE_CODES or 3000 <= code <= 4999


def mask(payload: bytes, key: bytes) -> bytes:
    """`payload` XORed with the 4-byte `key`, repeated: masking and unmasking alike (§5.3)."""
    if not payload:
        return b""
    n = len(payload)
    keys = (key * (n // 4 + 1))[:n]
    return (int.from_bytes(payload, "big") ^ int.from_bytes(keys, "big")).to_bytes(n, "big")


def encode_frame(
    opcode: int, payload: bytes, *, fin: bool = True, key: bytes | None = None
) -> bytes:
    """One frame: FIN when `fin`, the length in 7, 16 or 64 bits, the least that holds it, and the
    payload masked with `key`, 4 bytes, when given (a client's frame) or as it is (a server's)."""
    if opcode not in OPCODES:
        raise ValueError(f"websocket: opcode {opcode:#x} is reserved")
    if opcode >= CLOSE and (len(payload) > MAX_CONTROL or not fin):
        raise ValueError(
            f"websocket: a {OPCODES[opcode]} frame takes at most 125 bytes, unfragmented"
        )
    if key is not None and len(key) != 4:
        raise ValueError(f"websocket: a masking key is 4 bytes, not {len(key)}")
    first = (0x80 if fin else 0) | opcode
    masked = 0x80 if key is not None else 0
    n = len(payload)
    if n < 126:
        head = struct.pack(">BB", first, masked | n)
    elif n < 1 << 16:
        head = struct.pack(">BBH", first, masked | 126, n)
    else:
        head = struct.pack(">BBQ", first, masked | 127, n)
    if key is None:
        return head + payload
    return head + key + mask(payload, key)


def close_payload(code: int | None, reason: str = "") -> bytes:
    """A close frame's payload: nothing without a code, else the code and the reason in UTF-8."""
    if code is None:
        return b""
    return struct.pack(">H", code) + reason.encode()


@dataclass(frozen=True)
class Frame:
    """One frame as it arrived: its opcode, FIN, and the payload, unmasked."""

    opcode: int
    payload: bytes
    fin: bool = True


class FrameDecoder:
    """Frames from one direction's bytes, as they arrive at any boundary. `masked` says whether
    every frame must be masked, as a client's to a server, or none, as a server's to a client
    (RFC 6455 §5.1). A frame is checked as soon as its header has arrived, before its payload:
    a reserved bit (no extension is negotiated) or opcode, a control frame fragmented or over 125
    bytes, the wrong masking, a 64-bit length with its top bit set, and a payload over `limit`.
    The frames whole before a `ProtocolError` in the same bytes are returned, and the error kept
    in `failed`, raised by the next `feed`; with none before it, `feed` raises it at once. After it
    the decoder takes nothing more."""

    def __init__(self, *, masked: bool, limit: int = MAX_MESSAGE) -> None:
        self._masked = masked
        self._limit = limit
        self._buffer = bytearray()
        self._failed: ProtocolError | None = None

    @property
    def failed(self) -> ProtocolError | None:
        """The protocol error that ended the decoding, once there is one."""
        return self._failed

    def feed(self, data: bytes) -> list[Frame]:
        if self._failed is not None:
            raise self._failed
        self._buffer += data
        frames: list[Frame] = []
        offset = 0
        try:
            while (parsed := self._frame(offset)) is not None:
                frame, offset = parsed
                frames.append(frame)
        except ProtocolError as error:
            self._failed = error
            if not frames:
                raise
        finally:
            del self._buffer[:offset]
        return frames

    def _frame(self, at: int) -> tuple[Frame, int] | None:
        buffer = self._buffer
        if len(buffer) - at < 2:
            return None
        first, second = buffer[at], buffer[at + 1]
        fin, opcode = bool(first & 0x80), first & 0x0F
        if first & 0x70:
            raise ProtocolError(f"reserved bits {(first & 0x70) >> 4:#05b} set, with no extension")
        if opcode not in OPCODES:
            raise ProtocolError(f"reserved opcode {opcode:#x}")
        name = OPCODES[opcode]
        masked = bool(second & 0x80)
        if masked != self._masked:
            raise ProtocolError(
                "an unmasked frame from a client"
                if self._masked
                else "a masked frame from a server"
            )
        length, end = second & 0x7F, at + 2
        if opcode >= CLOSE:
            if not fin:
                raise ProtocolError(f"a fragmented {name} frame")
            if length > MAX_CONTROL:
                raise ProtocolError(f"a {name} frame over 125 bytes")
        if length == 126:
            if len(buffer) - end < 2:
                return None
            (length,) = struct.unpack_from(">H", buffer, end)
            end += 2
        elif length == 127:
            if len(buffer) - end < 8:
                return None
            (length,) = struct.unpack_from(">Q", buffer, end)
            if length >> 63:
                raise ProtocolError("a 64-bit length with its most significant bit set")
            end += 8
        if length > self._limit:
            raise ProtocolError(
                f"a {name} frame of {length} bytes exceeds {self._limit} bytes", TOO_BIG
            )
        key = b""
        if masked:
            if len(buffer) - end < 4:
                return None
            key = bytes(buffer[end : end + 4])
            end += 4
        if len(buffer) - end < length:
            return None
        payload = bytes(buffer[end : end + length])
        return Frame(opcode, mask(payload, key) if masked else payload, fin), end + length


@dataclass(frozen=True)
class Received:
    """What `MessageReader` makes of a frame: a whole message, `"text"` with `text` or
    `"binary"`, its bytes in `data`; a `"ping"` or a `"pong"` with its payload; or a `"close"`
    with its `code`, `None` for an empty one, and `text`, its reason."""

    kind: str
    data: bytes = b""
    text: str | None = None
    code: int | None = None


class MessageReader:
    """Messages from frames, in order: a fragmented message is reassembled, up to `limit` bytes,
    with control frames passed on as they come between its fragments (RFC 6455 §5.4). A
    continuation with no message to continue, a new message before the last one's final frame,
    invalid UTF-8 in a text message or a close reason, a 1-byte close payload and a close code
    that is not sent on the wire raise `ProtocolError`."""

    def __init__(self, *, limit: int = MAX_MESSAGE) -> None:
        self._limit = limit
        self._opcode: int | None = None  # the opcode of the fragmented message in progress
        self._parts = bytearray()

    def take(self, frame: Frame) -> Received | None:
        """The message, control frame or close `frame` completes, or `None` for a fragment."""
        opcode = frame.opcode
        if opcode == CLOSE:
            return self._close(frame.payload)
        if opcode in (PING, PONG):
            return Received(OPCODES[opcode], frame.payload)
        if opcode == CONTINUATION:
            if self._opcode is None:
                raise ProtocolError("a continuation frame with no message to continue")
        elif self._opcode is not None:
            raise ProtocolError(
                f"a {OPCODES[opcode]} frame inside a fragmented {OPCODES[self._opcode]} message"
            )
        else:
            self._opcode = opcode
        if len(self._parts) + len(frame.payload) > self._limit:
            raise ProtocolError(f"a message exceeds {self._limit} bytes", TOO_BIG)
        self._parts += frame.payload
        if not frame.fin:
            return None
        kind, data = self._opcode, bytes(self._parts)
        self._opcode = None
        self._parts.clear()
        if kind == TEXT:
            return Received("text", data, _utf8(data, "a text message"))
        return Received("binary", data)

    @staticmethod
    def _close(payload: bytes) -> Received:
        if not payload:
            return Received("close")
        if len(payload) == 1:
            raise ProtocolError("a close frame with a 1-byte payload")
        (code,) = struct.unpack_from(">H", payload)
        if not is_close_code(code):
            raise ProtocolError(f"close code {code}, which is not sent on the wire")
        return Received("close", payload, _utf8(payload[2:], "a close reason"), code)


def _utf8(data: bytes, what: str) -> str:
    try:
        return data.decode()
    except UnicodeDecodeError as error:
        raise ProtocolError(
            f"invalid UTF-8 in {what} at byte {error.start}", INVALID_DATA
        ) from None


class KeySequence:
    """The keys of one client connection, from its identity, `device:80/1`: `handshake` is its
    `Sec-WebSocket-Key`, 16 bytes in base64, and each `next()` the next frame's masking key. The
    same identity gives the same keys in every run."""

    def __init__(self, identity: str) -> None:
        self._identity = identity
        self._count = 0
        self.handshake = base64.b64encode(self._digest("key")[:16]).decode()

    def _digest(self, what: str) -> bytes:
        return hashlib.sha256(f"esp32tl websocket {what} {self._identity}".encode()).digest()

    def next(self) -> bytes:
        self._count += 1
        return self._digest(f"mask {self._count}")[:4]


# The test's client.


@dataclass(frozen=True)
class WebSocketOpen:
    """The device's `101 Switching Protocols`: when it arrived, its header fields with lowercase
    names, and the subprotocol the device chose, `None` for none."""

    at: Duration
    headers: dict[str, str]
    subprotocol: str | None


@dataclass(frozen=True)
class WebSocketMessage:
    """A whole message from the device, reassembled when it came in fragments: when its last frame
    arrived, `text` for a text message (`None` for a binary one), and `data`, its bytes, the text's
    in UTF-8."""

    at: Duration
    text: str | None
    data: bytes


@dataclass(frozen=True)
class WebSocketPong:
    """A pong from the device: when it arrived and its payload."""

    at: Duration
    data: bytes


@dataclass(frozen=True)
class WebSocketClose:
    """The device's close frame: when it arrived, its `code` (`None` for an empty one, as
    esp_http_server's answer to the test's close) and its `reason`."""

    at: Duration
    code: int | None
    reason: str


_STATUS = re.compile(r"HTTP/1\.[01] ([1-5][0-9]{2}) ?([\t\x20-\x7e\x80-\xff]*)")


class _WebSocket:
    """What both ends the network holds of a WebSocket share: the test's client of the device's
    server (`WebSocketConnection`) and the server's peer of the device's client
    (`WebSocketPeer`, in `esp32tl.net.websocket_server`). What the device sends is fed to
    `_feed` as it arrives and recorded whether or not the test polls: whole messages in
    `messages`, pongs in `pongs`, the device's close frame, which `closed` returns. A ping from
    the device is answered at once with a pong (RFC 6455 §5.5.2), and its close with a close frame
    carrying its code (§5.5.1). A protocol error from the device fails the connection: a close
    frame with 1002, 1007 or 1009 goes, the network's end of the TCP connection closes, and every
    condition raises the `ValueError`. `masked` says whether the device's frames must be masked,
    as a client's are; the network's own are masked with `_key()` when it gives one."""

    def __init__(self, log: Callable[[str], None], *, masked: bool) -> None:
        self._log = log
        self._decoder = FrameDecoder(masked=masked)
        self._reader = MessageReader()
        self._error: ValueError | ConnectionEnded | None = None
        self._messages: list[WebSocketMessage] = []
        self._pongs: list[WebSocketPong] = []
        self._device_close: WebSocketClose | None = None
        self._close_sent = False  # the network's close frame, its own or its answer, has gone
        self._ended = False  # the end of the TCP connection is logged
        self._reset = False  # the test reset the connection, which `reset()` logged

    # What each end supplies.

    @property
    def name(self) -> str:
        raise NotImplementedError

    @property
    def _identity(self) -> str:
        """What the transcript's events name the connection by, as `device:80/1`."""
        raise NotImplementedError

    def _now(self) -> int:
        raise NotImplementedError

    def _write(self, data: bytes) -> None:
        raise NotImplementedError

    def _key(self) -> bytes | None:
        """The masking key of the next frame the network sends, `None` for an unmasked one."""
        raise NotImplementedError

    def _over_tcp(self) -> str | None:
        """How the TCP connection ended or the device closed its end, or `None`."""
        raise NotImplementedError

    def _end_tcp(self) -> None:
        """Close the network's end of the TCP connection, after a protocol error."""
        raise NotImplementedError

    def _ready(self, what: str) -> None:
        """Raise when the connection cannot carry `what` yet: before the handshake."""

    def _unanswered(self) -> str | None:
        """Why a wait on a condition of the connection found nothing: see `Condition.waiting`."""
        return None

    def _closed_by_device(self) -> None:
        """Called once the device's close frame has been recorded and answered."""

    def _received_message(self, message: WebSocketMessage) -> None:
        """Called with each message from the device once it is in `messages`."""

    def __repr__(self) -> str:
        return f"<{self.name}>"

    @property
    def messages(self) -> Sequence[WebSocketMessage]:
        """Every message the device sent, in order, as each arrived whole."""
        return History(self._messages)

    @property
    def pongs(self) -> Sequence[WebSocketPong]:
        """Every pong the device sent, in order."""
        return History(self._pongs)

    # The test's side.

    def send_text(self, text: str) -> None:
        """Send `text` as one text frame, in UTF-8."""
        if not isinstance(text, str):
            raise TypeError(f"{self.name}: send_text takes str, not {text!r}")
        self._send("send_text", TEXT, text.encode())

    def send_binary(self, data: bytes | bytearray | memoryview) -> None:
        """Send `data` as one binary frame."""
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError(f"{self.name}: send_binary takes bytes, not {data!r}")
        self._send("send_binary", BINARY, bytes(data))

    def ping(self, data: bytes | bytearray | memoryview = b"") -> None:
        """Send a ping with `data`, at most 125 bytes; its pong lands in `pongs`."""
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError(f"{self.name}: ping takes bytes, not {data!r}")
        if len(data) > MAX_CONTROL:
            raise ValueError(f"{self.name}: a ping carries at most 125 bytes, not {len(data)}")
        self._send("ping", PING, bytes(data))

    def close(self, code: int | None = 1000, reason: str = "") -> None:
        """Send a close frame with `code` and `reason` (`code=None` sends an empty one) and wait,
        with `closed`, for the device's. Once is enough: a later call, and a call once the device
        has closed, the connection has ended or a protocol error has failed it, does nothing."""
        if code is not None:
            if isinstance(code, bool) or not isinstance(code, int) or not is_close_code(code):
                raise ValueError(
                    f"{self.name}: close code {code!r} is not one an endpoint sends:"
                    " 1000 to 1003, 1007 to 1014 or 3000 to 4999"
                )
        elif reason:
            raise ValueError(f"{self.name}: a close reason needs a code")
        if not isinstance(reason, str) or len(reason.encode()) > MAX_CONTROL - 2:
            raise ValueError(f"{self.name}: a close reason is text of at most 123 bytes in UTF-8")
        if self._close_sent or self._error is not None or self._over() is not None:
            return
        self._writable("close")
        self._close_sent = True
        self._frame(CLOSE, close_payload(code, reason))

    def _send(self, what: str, opcode: int, payload: bytes) -> None:
        self._writable(what)
        if self._close_sent:
            raise ValueError(f"{self.name}: {what} after close()")
        self._frame(opcode, payload)

    def _writable(self, what: str) -> None:
        if self._error is not None:
            raise self._error
        over = self._over()
        if over is not None:
            raise ConnectionEnded(f"{self.name}: {over}: nothing more reaches the device")
        self._ready(what)

    def _frame(self, opcode: int, payload: bytes) -> None:
        self._write(encode_frame(opcode, payload, key=self._key()))
        what = OPCODES[opcode]
        if opcode == CLOSE:
            what += "" if not payload else f" {struct.unpack_from('>H', payload)[0]}"
        else:
            what += f" {len(payload)} bytes"
        self._log(f"websocket: {self._identity} → {what}")

    def _over(self) -> str | None:
        """Why the device can send nothing more, or `None`: its close frame, or the end of TCP."""
        if self._device_close is not None:
            code = self._device_close.code
            return "the device closed it" + (f" with {code}" if code is not None else "")
        return self._over_tcp()

    # Conditions.

    @property
    def closed(self) -> Condition[WebSocketClose | None]:
        """A condition returning the device's close frame, whoever closed first. Raises
        `ConnectionEnded` once the TCP connection ended without one, and the protocol error that
        failed the connection."""

        def find() -> WebSocketClose | None:
            if self._device_close is not None:
                return self._device_close
            self._check("a close frame")
            return None

        return Condition(find, f"{self.name} closed by the device", "WebSocket", self._unanswered)

    def next_message(
        self, *, text: str | Pattern[str] | None = None
    ) -> Condition[WebSocketMessage | None]:
        """A condition returning the first message the device sends after this call: with `text`,
        the first text message equal to it, or for a compiled pattern, that the pattern finds a
        match in (`re.search`). Raises `ConnectionEnded` once the device can send no more and has
        not sent it, and the protocol error that failed the connection."""
        if text is not None and not isinstance(text, (str, Pattern)):
            raise TypeError(f"{self.name}: next_message's text is {text!r}, not str or a pattern")
        saying = (
            ""
            if text is None
            else f" saying {text!r}"
            if isinstance(text, str)
            else f" matching {text.pattern!r}"
        )

        def wanted(message: WebSocketMessage) -> bool:
            if text is None:
                return True
            if isinstance(text, str) or message.text is None:
                return message.text == text
            return text.search(message.text) is not None

        first = FirstFrom(lambda: self.messages, len(self._messages), wanted)

        def find() -> WebSocketMessage | None:
            found = first()
            if found is None:
                self._check(f"the message{saying}")
            return found

        return Condition(
            find, f"the next message on {self.name}{saying}", "WebSocket", self._unanswered
        )

    def next_pong(
        self, data: bytes | bytearray | memoryview | None = None
    ) -> Condition[WebSocketPong | None]:
        """A condition returning the first pong the device sends after this call, with `data` as
        its payload when given. Raises `ConnectionEnded` once the device can send no more and has
        not sent it, and the protocol error that failed the connection."""
        if data is not None and not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError(f"{self.name}: next_pong's data is {data!r}, not bytes")
        payload = bytes(data) if data is not None else None
        saying = f" with {payload!r}" if payload is not None else ""
        first = FirstFrom(
            lambda: self.pongs,
            len(self._pongs),
            lambda pong: payload is None or pong.data == payload,
        )

        def find() -> WebSocketPong | None:
            found = first()
            if found is None:
                self._check(f"the pong{saying}")
            return found

        return Condition(
            find, f"the next pong on {self.name}{saying}", "WebSocket", self._unanswered
        )

    def _check(self, what: str) -> None:
        """Raise when `what` can no longer come: the connection failed, or it is over."""
        if self._error is not None:
            raise self._error
        over = self._over()
        if over is not None:
            raise ConnectionEnded(f"{self.name}: {over} before the device sent {what}")

    # The network's side.

    def _feed(self, data: bytes) -> None:
        """Read `data`, the device's next bytes after the handshake, up to its close frame, or up
        to the frame whose handler reset the connection; raises the `ProtocolError` of a frame that
        breaks RFC 6455, once the frames before it are taken."""
        if self._device_close is not None or self._reset or not data:
            return
        for frame in self._decoder.feed(data):
            received = self._reader.take(frame)
            if received is not None:
                self._on(received)
            if self._device_close is not None or self._reset:
                # What follows its close frame is not read (RFC 6455 §5.5.1), nor what follows the
                # message whose handler reset the connection: the RST went before it.
                break
        # An error behind the frames it returned, unless a close frame or a reset came first.
        if self._device_close is None and not self._reset and self._decoder.failed is not None:
            raise self._decoder.failed

    def _note_end(self) -> None:
        """Log, once, an end of the TCP connection that came with no close frame, unless the
        test's `reset()` ended it, which logged its own event."""
        over = self._over()
        if self._device_close is None and not self._ended and not self._reset and over is not None:
            self._ended = True
            self._log(f"websocket: {self._identity} ended with no close frame: {over}")

    def _fail(self, error: ValueError | ConnectionEnded, code: int | None) -> None:
        self._error = error
        self._log(f"websocket: {self._identity} failed: {error}")
        if code is not None and not self._close_sent and self._over() is None:
            self._close_sent = True
            self._frame(CLOSE, close_payload(code))
        self._end_tcp()

    def _on(self, received: Received) -> None:
        at = Duration(self._now())
        kind = received.kind
        if kind == "close":
            self._device_close = WebSocketClose(at, received.code, received.text or "")
            shown = f" {received.code}" if received.code is not None else ""
            if received.text:
                shown += f" {received.text!r}"
            self._log(f"websocket: {self._identity} ← close{shown}")
            if not self._close_sent and self._over_tcp() is None:
                # Its code echoed, as RFC 6455 §5.5.1 has it.
                self._close_sent = True
                self._frame(CLOSE, close_payload(received.code))
            self._closed_by_device()
            return
        self._log(f"websocket: {self._identity} ← {kind} {len(received.data)} bytes")
        if kind == "ping":
            # Answered until the device's close frame, the network's own close sent or not
            # (§5.5.2).
            if self._over_tcp() is None:
                self._frame(PONG, received.data)
        elif kind == "pong":
            self._pongs.append(WebSocketPong(at, received.data))
        else:
            message = WebSocketMessage(at, received.text, received.data)
            self._messages.append(message)
            self._received_message(message)


class WebSocketConnection(_WebSocket):
    """One WebSocket the test opened to the device's server, on `connection`, its TCP connection.

    The upgrade request goes at once; `opened` returns the `101`. From then on the test sends with
    `send_text`, `send_binary`, `ping` and `close`, and what the device sends is recorded as it
    arrives, whether or not the test polls: whole messages in `messages`, pongs in `pongs`, and
    the device's close frame, which `closed` returns. A ping from the device is answered at once
    with a pong (RFC 6455 §5.5.2), and its close with a close frame carrying its code (§5.5.1).
    A protocol error from the device fails the connection: a close frame with 1002, 1007 or 1009
    goes, the test's end of the TCP connection closes, and every condition raises the
    `ValueError`. Before `opened` holds, `send_text`, `send_binary`, `ping` and `close` raise
    `ValueError`."""

    def __init__(
        self,
        connection: TcpConnection,
        path: str,
        subprotocols: tuple[str, ...],
        keys: KeySequence,
        log: Callable[[str], None],
    ) -> None:
        super().__init__(log, masked=False)
        self.connection, self.path, self.subprotocols = connection, path, subprotocols
        self._keys = keys
        self._accept = accept_value(keys.handshake)
        # How far `connection.received` has been read: searched for the end of the 101's head,
        # then fed to the decoder.
        self._fed = 0
        self._open: WebSocketOpen | None = None
        connection._observers.append(self._update)

    @property
    def name(self) -> str:
        """`WebSocket device:80/1 /ws`, as conditions and errors name it."""
        return f"WebSocket {self.connection.identity} {self.path}"

    @property
    def _identity(self) -> str:
        return self.connection.identity

    def _now(self) -> int:
        return self.connection._now()

    def _write(self, data: bytes) -> None:
        self.connection.write(data)

    def _key(self) -> bytes | None:
        return self._keys.next()

    def _end_tcp(self) -> None:
        self.connection.close()

    def _unanswered(self) -> str | None:
        return self.connection.unanswered()

    def _ready(self, what: str) -> None:
        if self._open is None:
            raise ValueError(
                f"{self.name}: {what} before the device accepted the upgrade; wait for opened"
            )

    def reset(self) -> None:
        """End the TCP connection with a RST at once, with no close frame, as a client that
        vanishes: the device's next send on it fails. Nothing once it has ended."""
        if self.connection._end is not None:
            return
        self._reset = True
        self._log(f"websocket: {self.connection.identity} reset by the test")
        self.connection._abort()

    def _over_tcp(self) -> str | None:
        c = self.connection
        if c._end is not None:
            return f"{c.name} was {c._how}"
        if c.closed_at is not None:
            return f"{c.name} was closed by the device"
        return None

    @property
    def opened(self) -> Condition[WebSocketOpen | None]:
        """A condition returning the device's `101`. Raises `ConnectionEnded` once the device
        answered another status or the connection ended first, and `ValueError` for a `101` that
        is wrong: its `Sec-WebSocket-Accept`, `Upgrade` or `Connection`, a subprotocol the test did
        not offer, or an extension."""

        def find() -> WebSocketOpen | None:
            if self._open is not None:
                return self._open
            if self._error is not None:
                raise self._error
            return None

        return Condition(find, f"{self.name} opened", "WebSocket", self.connection.unanswered)

    # The network's side, on the TCP connection's notifications.

    def _update(self) -> None:
        if self._error is not None:
            return
        c = self.connection
        try:
            if self._open is None and not self._handshake():
                if c._end is not None or c.closed_at is not None:
                    raise ConnectionEnded(
                        f"{c.name} was {c._how if c._end is not None else 'closed by the device'}"
                        " before the device answered the upgrade"
                    )
                return
            if len(c._received) > self._fed:
                data = bytes(c._received[self._fed :])
                self._fed = len(c._received)
                self._feed(data)
            self._note_end()
        except ProtocolError as error:
            self._fail(ValueError(f"{self.name}: {error}"), error.code)
        except (ValueError, ConnectionEnded) as error:
            self._fail(type(error)(f"{self.name}: {error}"), None)

    def _handshake(self) -> bool:
        """Read the device's answer to the upgrade once its head has arrived: True once open."""
        c = self.connection
        received = c._received
        end = received.find(b"\r\n\r\n", max(0, self._fed - 3))
        if end < 0:
            self._fed = len(received)
            # The end may be the start of the blank line, which the limit does not count.
            pending = next((n for n in (3, 2, 1) if received.endswith(b"\r\n\r\n"[:n])), 0)
            if len(received) - pending > MAX_HEAD:
                raise ValueError(f"the device's answer to the upgrade exceeds {MAX_HEAD} bytes")
            return False
        if end > MAX_HEAD:
            raise ValueError(f"the device's answer to the upgrade exceeds {MAX_HEAD} bytes")
        status_line, *lines = received[:end].decode("latin-1").split("\r\n")
        matched = _STATUS.fullmatch(status_line)
        if matched is None:
            raise ValueError(f"malformed status line: {status_line[:80]!r}")
        status = int(matched[1])
        if status != 101:
            reason = f" {matched[2]}" if matched[2] else ""
            raise ConnectionEnded(
                f"the device answered the upgrade with {status}{reason}, not 101 Switching"
                " Protocols"
            )
        headers = _fields(lines)
        if headers.get("upgrade", "").strip().lower() != "websocket":
            raise ValueError(f"101 with Upgrade {headers.get('upgrade')!r}, not websocket")
        if "upgrade" not in {v.strip().lower() for v in headers.get("connection", "").split(",")}:
            raise ValueError(f"101 with Connection {headers.get('connection')!r}, not Upgrade")
        accept = headers.get("sec-websocket-accept")
        if accept != self._accept:
            raise ValueError(f"101 with Sec-WebSocket-Accept {accept!r}, not {self._accept!r}")
        if "sec-websocket-extensions" in headers:
            raise ValueError(
                f"101 with Sec-WebSocket-Extensions {headers['sec-websocket-extensions']!r};"
                " the test offered none"
            )
        chosen = headers.get("sec-websocket-protocol")
        if chosen is not None and chosen not in self.subprotocols:
            offered = ", ".join(self.subprotocols) or "none"
            raise ValueError(
                f"101 with Sec-WebSocket-Protocol {chosen!r}; the test offered {offered}"
            )
        self._open = WebSocketOpen(Duration(c._now()), headers, chosen)
        self._fed = end + 4
        self._log(
            f"websocket: {c.identity} GET {self.path} open"
            + (f", subprotocol {chosen!r}" if chosen is not None else "")
        )
        return True


# Header fields the client writes itself: the upgrade's, and the framing it never sends.
_CONTROLLED = frozenset(
    {
        "connection",
        "upgrade",
        "sec-websocket-key",
        "sec-websocket-version",
        "sec-websocket-protocol",
        "sec-websocket-extensions",
        "content-length",
        "transfer-encoding",
    }
)


def open_websocket(
    connect: Callable[[int], TcpConnection],
    log: Callable[[str], None],
    call: str,
    path: str,
    port: int,
    headers: dict[str, str] | None,
    subprotocols: Iterable[str],
) -> WebSocketConnection:
    """`Internet.websocket`, `call` naming it in errors: everything is checked before the
    connection opens."""
    if (
        not isinstance(path, str)
        or not path.startswith("/")
        or any(ord(c) <= 32 or ord(c) >= 127 for c in path)
        or "#" in path
    ):
        raise ValueError(
            f"{call}: the path is ASCII starting with /, with no whitespace or fragment;"
            " wss:// is unsupported"
        )
    if isinstance(subprotocols, str):
        raise TypeError(f"{call}: subprotocols is a sequence of names, not one name")
    offered = tuple(subprotocols)
    for name in offered:
        if not isinstance(name, str) or not TOKEN.fullmatch(name):
            raise ValueError(f"{call}: subprotocol {name!r} is not a token")
    if len(set(offered)) != len(offered):
        raise ValueError(f"{call}: subprotocols {offered!r} name one twice")
    fields = dict(headers or {})
    for name, value in fields.items():
        if (
            not isinstance(name, str)
            or not isinstance(value, str)
            or not TOKEN.fullmatch(name)
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
        ):
            raise ValueError(f"{call}: invalid request header: {name!r}: {value!r}")
        if name.lower() in _CONTROLLED:
            raise ValueError(f"{call}: the client writes {name} itself")
    names = [name.lower() for name in fields]
    twice = sorted({name for name in names if names.count(name) > 1})
    if twice:
        raise ValueError(f"{call}: headers name {', '.join(twice)} more than once")
    extra = "".join(f"{k}: {v}\r\n" for k, v in fields.items()).encode("latin-1")
    connection = connect(port)
    keys = KeySequence(connection.identity)
    host = (
        b""
        if any(k.lower() == "host" for k in fields)
        else f"Host: {connection.address}:{port}\r\n".encode()
    )
    protocol = f"Sec-WebSocket-Protocol: {', '.join(offered)}\r\n".encode() if offered else b""
    request = (
        f"GET {path} HTTP/1.1\r\n".encode()
        + host
        + extra
        + b"Upgrade: websocket\r\nConnection: Upgrade\r\n"
        + f"Sec-WebSocket-Key: {keys.handshake}\r\nSec-WebSocket-Version: 13\r\n".encode()
        + protocol
        + b"\r\n"
    )
    websocket = WebSocketConnection(connection, path, offered, keys, log)
    log(f"websocket: {connection.identity} GET {path} requested")
    connection.write(request)
    return websocket
