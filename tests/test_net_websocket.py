"""WebSocket without firmware: the RFC 6455 codec at every byte boundary and with every protocol
error, the handshake, and the test's client against a device made of handmade bytes, then of
handmade TCP segments."""

import re
import struct

import pytest
from test_net_client import MS, Device
from test_net_ip import tcp

from esp32tl import (
    HttpResponse,
    WebSocketClose,
    WebSocketMessage,
    WebSocketPeer,
    WebSocketPong,
)
from esp32tl.net import Internet
from esp32tl.net.client import ConnectionEnded, NotReachable, TcpConnection
from esp32tl.net.handlers import refuse_wait
from esp32tl.net.http import HttpServer
from esp32tl.net.ip import ACK, FIN, ISN, PSH, RST, SYN, Network
from esp32tl.net.websocket import (
    BINARY,
    CLOSE,
    CONTINUATION,
    MAX_MESSAGE,
    PING,
    PONG,
    TEXT,
    Frame,
    FrameDecoder,
    KeySequence,
    MessageReader,
    ProtocolError,
    Received,
    WebSocketConnection,
    accept_value,
    encode_frame,
    open_websocket,
)
from esp32tl.units import Duration

# RFC 6455 §5.7's examples, and the key of its key 0x37fa213d.
HELLO = bytes.fromhex("810548656c6c6f")
HELLO_MASKED = bytes.fromhex("818537fa213d7f9f4d5158")
HEL_LO = bytes.fromhex("010348656c") + bytes.fromhex("80026c6f")
PING_HELLO = bytes.fromhex("890548656c6c6f")
PONG_HELLO_MASKED = bytes.fromhex("8a8537fa213d7f9f4d5158")
KEY = bytes.fromhex("37fa213d")


def decode(data: bytes, *, masked: bool = False) -> list[Received]:
    reader = MessageReader()
    return [
        r
        for frame in FrameDecoder(masked=masked).feed(data)
        if (r := reader.take(frame)) is not None
    ]


def test_the_handshake_accept_value_is_rfc_6455_s_example() -> None:
    assert accept_value("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="


def test_frames_encode_as_rfc_6455_s_examples() -> None:
    assert encode_frame(TEXT, b"Hello") == HELLO
    assert encode_frame(TEXT, b"Hello", key=KEY) == HELLO_MASKED
    assert encode_frame(TEXT, b"Hel", fin=False) + encode_frame(CONTINUATION, b"lo") == HEL_LO
    assert encode_frame(PING, b"Hello") == PING_HELLO
    assert encode_frame(PONG, b"Hello", key=KEY) == PONG_HELLO_MASKED
    # 7, 16 and 64 bits: the least that holds the length.
    assert encode_frame(BINARY, bytes(125))[:2] == b"\x82\x7d"
    assert encode_frame(BINARY, bytes(126))[:4] == b"\x82\x7e\x00\x7e"
    assert encode_frame(BINARY, bytes(256))[:4] == b"\x82\x7e\x01\x00"
    assert encode_frame(BINARY, bytes(65535))[:4] == b"\x82\x7e\xff\xff"
    assert encode_frame(BINARY, bytes(65536))[:10] == b"\x82\x7f" + struct.pack(">Q", 65536)
    with pytest.raises(ValueError, match="at most 125 bytes, unfragmented"):
        encode_frame(PING, bytes(126))
    with pytest.raises(ValueError, match="at most 125 bytes, unfragmented"):
        encode_frame(CLOSE, b"", fin=False)
    with pytest.raises(ValueError, match="opcode 0x3 is reserved"):
        encode_frame(3, b"")


def test_rfc_6455_s_examples_decode() -> None:
    assert decode(HELLO) == [Received("text", b"Hello", "Hello")]
    assert decode(HELLO_MASKED, masked=True) == [Received("text", b"Hello", "Hello")]
    assert decode(HEL_LO) == [Received("text", b"Hello", "Hello")]
    assert decode(PING_HELLO) == [Received("ping", b"Hello")]
    assert decode(PONG_HELLO_MASKED, masked=True) == [Received("pong", b"Hello")]


# Text in fragments with a ping between them and a character split across them, a binary
# message with a 16-bit length, an empty text message, a pong and a close with a reason.
STREAM = (
    encode_frame(TEXT, "zażó".encode()[:4], fin=False)
    + encode_frame(PING, b"p")
    + encode_frame(CONTINUATION, "zażó".encode()[4:], fin=False)
    + encode_frame(CONTINUATION, b"!")
    + encode_frame(BINARY, bytes(range(200)))
    + encode_frame(TEXT, b"")
    + encode_frame(PONG, b"")
    + encode_frame(CLOSE, struct.pack(">H", 1001) + "żegnaj".encode())
)
EXPECTED = [
    Received("ping", b"p"),
    Received("text", "zażó!".encode(), "zażó!"),
    Received("binary", bytes(range(200))),
    Received("text", b"", ""),
    Received("pong", b""),
    Received("close", struct.pack(">H", 1001) + "żegnaj".encode(), "żegnaj", 1001),
]


def test_the_codec_reads_a_stream_split_at_every_byte_boundary() -> None:
    for split in range(len(STREAM) + 1):
        decoder, reader = FrameDecoder(masked=False), MessageReader()
        frames = decoder.feed(STREAM[:split]) + decoder.feed(STREAM[split:])
        assert [r for f in frames if (r := reader.take(f)) is not None] == EXPECTED, split
    # And a byte at a time, masked as a client sends it.
    masked = b"".join(
        encode_frame(f.opcode, f.payload, fin=f.fin, key=bytes([n, 1, 2, 3]))
        for n, f in enumerate(FrameDecoder(masked=False).feed(STREAM))
    )
    decoder, reader = FrameDecoder(masked=True), MessageReader()
    frames = [frame for byte in masked for frame in decoder.feed(bytes([byte]))]
    assert [r for f in frames if (r := reader.take(f)) is not None] == EXPECTED


def test_a_64_bit_length_is_read_across_every_header_boundary() -> None:
    wire = encode_frame(BINARY, bytes(70_000), key=KEY)
    assert wire[1] == 0x80 | 127
    for split in range(16):
        decoder = FrameDecoder(masked=True)
        assert decoder.feed(wire[:split]) == []
        assert decoder.feed(wire[split:]) == [Frame(BINARY, bytes(70_000))]


@pytest.mark.parametrize(
    ("wire", "masked", "reason", "code"),
    [
        (b"\xc1\x00", False, "reserved bits 0b100 set, with no extension", 1002),
        (b"\x91\x00", False, "reserved bits 0b001 set, with no extension", 1002),
        (b"\x83\x00", False, "reserved opcode 0x3", 1002),
        (b"\x8b\x00", False, "reserved opcode 0xb", 1002),
        (HELLO, True, "an unmasked frame from a client", 1002),
        (HELLO_MASKED, False, "a masked frame from a server", 1002),
        (b"\x89\x7e\x00\x7e", False, "a ping frame over 125 bytes", 1002),
        (b"\x08\x00", False, "a fragmented close frame", 1002),
        (b"\x82\x7f\x80" + bytes(7), False, "a 64-bit length with its most significant bit", 1002),
        (
            b"\x82\x7f" + struct.pack(">Q", MAX_MESSAGE + 1),
            False,
            "a binary frame of 1048577 bytes exceeds 1048576 bytes",
            1009,
        ),
        (encode_frame(CONTINUATION, b"x"), False, "a continuation frame with no message", 1002),
        (
            encode_frame(TEXT, b"a", fin=False) + encode_frame(BINARY, b"b"),
            False,
            "a binary frame inside a fragmented text message",
            1002,
        ),
        (
            encode_frame(BINARY, bytes(MAX_MESSAGE), fin=False) + encode_frame(CONTINUATION, b"x"),
            False,
            "a message exceeds 1048576 bytes",
            1009,
        ),
        (encode_frame(TEXT, b"\xc3("), False, "invalid UTF-8 in a text message at byte 0", 1007),
        (encode_frame(TEXT, b"\xed\xa0\x80"), False, "invalid UTF-8 in a text message", 1007),
        (encode_frame(CLOSE, b"\x03"), False, "a close frame with a 1-byte payload", 1002),
        (encode_frame(CLOSE, b"\x03\xed"), False, "close code 1005, which is not sent", 1002),
        (encode_frame(CLOSE, b"\x03\xe7"), False, "close code 999, which is not sent", 1002),
        (encode_frame(CLOSE, b"\x07\xd0"), False, "close code 2000, which is not sent", 1002),
        (encode_frame(CLOSE, b"\x13\x88"), False, "close code 5000, which is not sent", 1002),
        (encode_frame(CLOSE, b"\x03\xe8\xff"), False, "invalid UTF-8 in a close reason", 1007),
    ],
)
def test_every_protocol_error_names_its_reason_and_close_code(
    wire: bytes, masked: bool, reason: str, code: int
) -> None:
    with pytest.raises(ProtocolError, match=re.escape(reason)) as error:
        decode(wire, masked=masked)
    assert isinstance(error.value, ValueError) and error.value.code == code


@pytest.mark.parametrize(
    ("header", "masked", "reason"),
    [
        (HELLO[:2], True, "an unmasked frame from a client"),
        (b"\x89\x7e", False, "a ping frame over 125 bytes"),
        (b"\x82\x7f" + struct.pack(">Q", MAX_MESSAGE + 1), False, "exceeds 1048576 bytes"),
    ],
)
def test_a_frame_s_header_is_checked_before_its_payload_arrives(
    header: bytes, masked: bool, reason: str
) -> None:
    with pytest.raises(ProtocolError, match=reason):
        FrameDecoder(masked=masked).feed(header)


def test_a_decoder_takes_nothing_after_its_error() -> None:
    decoder = FrameDecoder(masked=False)
    with pytest.raises(ProtocolError, match="reserved opcode"):
        decoder.feed(b"\x83\x00" + HELLO)
    with pytest.raises(ProtocolError, match="reserved opcode"):
        decoder.feed(HELLO)


def test_close_codes_from_the_registry_and_the_private_range_are_read() -> None:
    for code in (1000, 1003, 1007, 1011, 1014, 3000, 4999):
        assert decode(encode_frame(CLOSE, struct.pack(">H", code))) == [
            Received("close", struct.pack(">H", code), "", code)
        ]
    assert decode(encode_frame(CLOSE, b"")) == [Received("close")]


def test_keys_and_masks_come_from_the_connection_s_identity() -> None:
    one, again, other = KeySequence("device:80/1"), KeySequence("device:80/1"), KeySequence("x")
    assert one.handshake == again.handshake != other.handshake
    assert len(one.handshake) == 24 and one.handshake.endswith("==")
    masks = [one.next() for _ in range(5)]
    assert masks == [again.next() for _ in range(5)]
    assert len(set(masks)) == 5 and all(len(m) == 4 for m in masks)


# The client against handmade bytes.


class Wire:
    """A TCP connection that keeps what the test writes, and an `Internet` for the log."""

    def __init__(self) -> None:
        self.now = 1_000_000
        self.network = Internet(lambda: self.now)
        self.connection = TcpConnection(
            "10.64.0.2", 80, "10.64.0.1", "device:80/1", lambda: self.now, lambda d, b: None
        )
        self.sent: list[bytes] = []
        self.closes: list[bool] = []

        def close(*, reset: bool = False) -> None:
            self.closes.append(reset)

        self.connection._opened(49152, self.sent.append, close)
        self.connects = 0

    def open(
        self,
        path: str = "/ws",
        *,
        headers: dict[str, str] | None = None,
        subprotocols: tuple[str, ...] = (),
    ) -> WebSocketConnection:
        def connect(port: int) -> TcpConnection:
            self.connects += 1
            return self.connection

        call = f"network.websocket({path!r})"
        return open_websocket(connect, self.network.log, call, path, 80, headers, subprotocols)

    def switching(self, extra: bytes = b"", *, accept: str | None = None) -> bytes:
        """The device's 101 to the request the test sent."""
        key = re.search(rb"Sec-WebSocket-Key: (\S+)\r\n", self.sent[0])
        assert key is not None
        accept = accept or accept_value(key[1].decode())
        return (
            b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            + f"Sec-WebSocket-Accept: {accept}\r\n".encode()
            + extra
            + b"\r\n"
        )

    def frames(self) -> list[Frame]:
        """The frames the test sent after its request, unmasked: they must all be masked."""
        return FrameDecoder(masked=True).feed(b"".join(self.sent[1:]))

    def events(self) -> list[str]:
        return [str(e["event"]) for e in self.network.events if "websocket" in str(e.get("event"))]


@pytest.fixture
def wire() -> Wire:
    return Wire()


def opened(wire: Wire, **kwargs: object) -> WebSocketConnection:
    ws = wire.open(**kwargs)  # type: ignore[arg-type]
    wire.connection.on_established()
    wire.connection.on_data(wire.switching())
    assert ws.opened() is not None
    return ws


def test_the_upgrade_request_and_the_101(wire: Wire) -> None:
    ws = wire.open("/ws?v=1", headers={"Origin": "http://test"}, subprotocols=("chat", "v2"))
    key = KeySequence("device:80/1").handshake
    assert wire.sent == [
        b"GET /ws?v=1 HTTP/1.1\r\nHost: 10.64.0.2:80\r\nOrigin: http://test\r\n"
        b"Upgrade: websocket\r\nConnection: Upgrade\r\n"
        + f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n".encode()
        + b"Sec-WebSocket-Protocol: chat, v2\r\n\r\n"
    ]
    assert ws.opened() is None
    # The 101 and a first message in one segment, the head split at every byte.
    answer = wire.switching(b"Sec-WebSocket-Protocol: v2\r\n") + HELLO
    for split in range(len(answer) + 1):
        fresh = Wire()
        ws = fresh.open(subprotocols=("chat", "v2"))
        fresh.connection.on_data(answer[:split])
        fresh.connection.on_data(answer[split:])
        open_ = ws.opened()
        assert open_ is not None and open_.subprotocol == "v2" and open_.at == Duration(1_000_000)
        assert open_.headers["upgrade"] == "websocket"
        assert ws.messages == [WebSocketMessage(Duration(1_000_000), "Hello", b"Hello")]
    assert fresh.events() == [
        "websocket: device:80/1 GET /ws requested",
        "websocket: device:80/1 GET /ws open, subprotocol 'v2'",
        "websocket: device:80/1 ← text 5 bytes",
    ]


@pytest.mark.parametrize(
    ("answer", "error", "message"),
    [
        (
            b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n",
            ConnectionEnded,
            "the device answered the upgrade with 404 Not Found, not 101 Switching Protocols",
        ),
        (
            b"HTTP/1.1 400 Bad Request\r\n\r\n",
            ConnectionEnded,
            "the device answered the upgrade with 400 Bad Request, not 101 Switching Protocols",
        ),
        (b"nonsense\r\n\r\n", ValueError, "malformed status line: 'nonsense'"),
    ],
)
def test_an_answer_that_is_not_a_101_fails_the_upgrade(
    wire: Wire, answer: bytes, error: type[Exception], message: str
) -> None:
    ws = wire.open()
    wire.connection.on_data(answer)
    with pytest.raises(error, match=re.escape(message)):
        ws.opened()
    with pytest.raises(error, match=re.escape(message)):
        ws.next_message()()
    assert wire.closes == [False]
    assert f"websocket: device:80/1 failed: WebSocket device:80/1 /ws: {message}" in "\n".join(
        wire.events()
    )


@pytest.mark.parametrize(
    ("extra", "accept", "message"),
    [
        (b"", "x", "101 with Sec-WebSocket-Accept 'x', not '"),
        (b"Sec-WebSocket-Protocol: other\r\n", None, "Sec-WebSocket-Protocol 'other'; the test"),
        (b"Sec-WebSocket-Extensions: permessage-deflate\r\n", None, "the test offered none"),
    ],
)
def test_a_wrong_101_is_a_value_error(
    wire: Wire, extra: bytes, accept: str | None, message: str
) -> None:
    ws = wire.open(subprotocols=("chat",))
    wire.connection.on_data(wire.switching(extra, accept=accept))
    with pytest.raises(ValueError, match=re.escape(message)):
        ws.opened()
    assert wire.closes == [False]


def test_a_101_without_its_upgrade_fields_is_a_value_error() -> None:
    for head, message in (
        (b"HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\n", "Upgrade None"),
        (b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: WebSocket\r\n", "Connection None"),
    ):
        wire = Wire()
        ws = wire.open()
        wire.connection.on_data(head + b"\r\n")
        with pytest.raises(ValueError, match=re.escape(message)):
            ws.opened()


def test_a_101_head_over_64_kib_fails_even_when_it_arrives_whole(wire: Wire) -> None:
    ws = wire.open()
    wire.connection.on_data(wire.switching(b"X-Pad: " + b"a" * 65_536 + b"\r\n") + HELLO)
    with pytest.raises(ValueError, match="answer to the upgrade exceeds 65536 bytes"):
        ws.opened()
    assert ws.messages == []


def test_websocket_takes_a_static_address_and_names_it_in_its_errors() -> None:
    network = Internet(lambda: 0)
    with pytest.raises(
        NotReachable, match=re.escape("network.websocket('/ws', address='10.64.0.9'): ")
    ):
        network.websocket("/ws", address="10.64.0.9")
    with pytest.raises(
        ValueError,
        match=re.escape("network.websocket('/ws', port=81, address='x'): 'x' is not an IPv4"),
    ):
        network.websocket("/ws", port=81, address="x")


def test_a_101_head_of_exactly_64_kib_opens_with_its_blank_line_split(wire: Wire) -> None:
    ws = wire.open()
    fields = wire.switching()[:-2]  # the status line and the fields, each with its CRLF
    head = fields + b"X-Pad: " + b"a" * (65_536 - len(fields) - len(b"X-Pad: "))
    assert len(head) == 65_536
    # The blank line comes a byte or two at a time: its start does not count against the limit.
    for piece in (head, b"\r", b"\n\r"):
        wire.connection.on_data(piece)
        assert ws.opened() is None
    wire.connection.on_data(b"\n" + HELLO)
    assert ws.opened() is not None
    assert [m.text for m in ws.messages] == ["Hello"]


def test_an_end_before_the_101_is_a_connection_ended(wire: Wire) -> None:
    ws = wire.open()
    wire.connection.on_data(b"HTTP/1.1 101")
    wire.connection.on_end("reset", None)
    with pytest.raises(ConnectionEnded, match="was reset by the device before the device answered"):
        ws.opened()


@pytest.mark.parametrize(
    ("call", "message"),
    [
        (lambda w: w.open("ws"), "the path is ASCII starting with /"),
        (lambda w: w.open("/a b"), "the path is ASCII starting with /"),
        (lambda w: w.open("/a#b"), "the path is ASCII starting with /"),
        (lambda w: w.open(headers={"Upgrade": "h2c"}), "the client writes Upgrade itself"),
        (
            lambda w: w.open(headers={"sec-websocket-protocol": "a"}),
            "the client writes sec-websocket-protocol itself",
        ),
        (lambda w: w.open(headers={"Bad Name": "x"}), "invalid request header"),
        (lambda w: w.open(subprotocols=("a b",)), "subprotocol 'a b' is not a token"),
        (lambda w: w.open(subprotocols=("a", "a")), "name one twice"),
        (lambda w: w.open(subprotocols="chat"), "a sequence of names, not one name"),
        (
            lambda w: w.open(headers={"Host": "one.test", "host": "two.test"}),
            "headers name host more than once",
        ),
    ],
)
def test_what_is_wrong_is_refused_before_a_connection_opens(
    wire: Wire, call: object, message: str
) -> None:
    with pytest.raises((ValueError, TypeError), match=re.escape(message)):
        call(wire)  # type: ignore[operator]
    assert wire.connects == 0 and wire.sent == []


def test_messages_are_recorded_on_receipt_and_sends_are_masked(wire: Wire) -> None:
    ws = opened(wire)
    early = ws.next_message()
    wire.now = 2_000_000
    wire.connection.on_data(HEL_LO + encode_frame(BINARY, b"\x00\x01"))
    later = ws.next_message()
    assert early() == WebSocketMessage(Duration(2_000_000), "Hello", b"Hello")
    assert later() is None
    assert ws.messages[1] == WebSocketMessage(Duration(2_000_000), None, b"\x00\x01")
    ws.send_text("zażółć")
    ws.send_binary(b"\xff" * 300)
    ws.ping(b"hi")
    frames = wire.frames()
    assert frames == [
        Frame(TEXT, "zażółć".encode()),
        Frame(BINARY, b"\xff" * 300),
        Frame(PING, b"hi"),
    ]
    # Every frame has its own mask, from the connection's sequence.
    keys = KeySequence("device:80/1")
    assert [s[2:6] if s[1] & 0x7F < 126 else s[4:8] for s in wire.sent[1:]] == [
        keys.next() for _ in range(3)
    ]
    wire.connection.on_data(encode_frame(PONG, b"hi"))
    assert ws.pongs == [WebSocketPong(Duration(2_000_000), b"hi")]
    assert wire.events()[2:] == [
        "websocket: device:80/1 ← text 5 bytes",
        "websocket: device:80/1 ← binary 2 bytes",
        "websocket: device:80/1 → text 10 bytes",
        "websocket: device:80/1 → binary 300 bytes",
        "websocket: device:80/1 → ping 2 bytes",
        "websocket: device:80/1 ← pong 2 bytes",
    ]


def test_next_message_matches_text_or_a_pattern(wire: Wire) -> None:
    ws = opened(wire)
    exact, pattern = ws.next_message(text="done"), ws.next_message(text=re.compile(r"^n=\d+$"))
    assert repr(exact) == "the next message on WebSocket device:80/1 /ws saying 'done'"
    assert repr(pattern) == r"the next message on WebSocket device:80/1 /ws matching '^n=\\d+$'"
    wire.connection.on_data(encode_frame(BINARY, b"done") + encode_frame(TEXT, b"not done"))
    assert exact() is None and pattern() is None
    wire.connection.on_data(encode_frame(TEXT, b"n=42") + encode_frame(TEXT, b"done"))
    found = exact()
    assert found is not None and found.text == "done" and found is ws.messages[3]
    matched = pattern()
    assert matched is not None and matched.text == "n=42"
    with pytest.raises(TypeError, match="call the WebSocket condition"):
        bool(exact)
    with pytest.raises(TypeError, match="not str or a pattern"):
        ws.next_message(text=b"x")  # type: ignore[arg-type]


def test_a_ping_from_the_device_is_answered_at_once(wire: Wire) -> None:
    opened(wire)
    wire.connection.on_data(PING_HELLO)
    assert wire.frames() == [Frame(PONG, b"Hello")]
    assert wire.events()[-2:] == [
        "websocket: device:80/1 ← ping 5 bytes",
        "websocket: device:80/1 → pong 5 bytes",
    ]


def test_sending_before_the_101_is_refused(wire: Wire) -> None:
    ws = wire.open()
    with pytest.raises(ValueError, match="send_text before the device accepted the upgrade"):
        ws.send_text("x")
    with pytest.raises(ValueError, match="close before the device accepted the upgrade"):
        ws.close()
    with pytest.raises(ValueError, match="at most 125 bytes"):
        ws.ping(bytes(126))


def test_the_test_closes_and_the_device_answers(wire: Wire) -> None:
    ws = opened(wire)
    closed = ws.closed
    assert repr(closed) == "WebSocket device:80/1 /ws closed by the device"
    ws.close(1001, "going")
    ws.close()  # once is enough
    assert wire.frames() == [Frame(CLOSE, struct.pack(">H", 1001) + b"going")]
    with pytest.raises(ValueError, match=r"send_text after close\(\)"):
        ws.send_text("x")
    # The device may still send before its close, and its ping is still answered (§5.5.2).
    wire.connection.on_data(HELLO + PING_HELLO)
    assert closed() is None and ws.messages[-1].text == "Hello"
    assert wire.frames()[1:] == [Frame(PONG, b"Hello")]
    wire.now = 3_000_000
    # esp_http_server answers with an empty close frame; a ping after it gets nothing.
    wire.connection.on_data(encode_frame(CLOSE, b"") + PING_HELLO)
    assert closed() == WebSocketClose(Duration(3_000_000), None, "")
    assert len(wire.frames()) == 2
    with pytest.raises(ConnectionEnded, match="the device closed it before the device sent"):
        ws.next_message()()
    with pytest.raises(ConnectionEnded, match="the device closed it: nothing more reaches"):
        ws.send_text("x")
    assert wire.events()[2:] == [
        "websocket: device:80/1 → close 1001",
        "websocket: device:80/1 ← text 5 bytes",
        "websocket: device:80/1 ← ping 5 bytes",
        "websocket: device:80/1 → pong 5 bytes",
        "websocket: device:80/1 ← close",
    ]


def test_the_device_closes_and_the_test_echoes_its_code(wire: Wire) -> None:
    ws = opened(wire)
    wire.connection.on_data(
        encode_frame(CLOSE, struct.pack(">H", 1000) + b"bye") + HELLO + encode_frame(CLOSE, b"")
    )
    assert ws.closed() == WebSocketClose(Duration(1_000_000), 1000, "bye")
    assert wire.frames() == [Frame(CLOSE, struct.pack(">H", 1000))]
    assert ws.messages == [], "what follows the close frame is not read"
    ws.close()  # nothing more
    assert len(wire.frames()) == 1
    assert wire.events()[2:] == [
        "websocket: device:80/1 ← close 1000 'bye'",
        "websocket: device:80/1 → close 1000",
    ]


@pytest.mark.parametrize(
    ("end", "how"),
    [
        (lambda c: c.on_close(), "was closed by the device"),
        (lambda c: c.on_end("reset", None), "was reset by the device"),
        (lambda c: c.on_end("lost", "the device reset"), "was lost when the device reset"),
    ],
)
def test_an_end_with_no_close_frame_is_a_connection_ended(
    wire: Wire, end: object, how: str
) -> None:
    ws = opened(wire)
    pending = ws.next_message()
    end(wire.connection)  # type: ignore[operator]
    with pytest.raises(ConnectionEnded, match=re.escape(f"{how} before the device sent a close")):
        ws.closed()
    with pytest.raises(ConnectionEnded, match=re.escape(f"{how} before the device sent the mess")):
        pending()
    assert wire.events()[-1].startswith("websocket: device:80/1 ended with no close frame: TCP")


def test_a_protocol_error_fails_the_connection_with_its_close_code(wire: Wire) -> None:
    ws = opened(wire)
    pending = ws.next_message()
    wire.connection.on_data(encode_frame(TEXT, b"\xff"))
    assert ws.opened() is not None, "it was open"
    for condition in (ws.closed, pending):
        with pytest.raises(ValueError, match="invalid UTF-8 in a text message") as error:
            condition()
        assert not isinstance(error.value, ConnectionEnded)
    assert wire.frames() == [Frame(CLOSE, struct.pack(">H", 1007))]
    assert wire.closes == [False]
    with pytest.raises(ValueError, match="invalid UTF-8"):
        ws.send_text("x")
    ws.close()  # nothing more
    assert wire.events()[-2:] == [
        "websocket: device:80/1 failed: WebSocket device:80/1 /ws: invalid UTF-8 in a text"
        " message at byte 0",
        "websocket: device:80/1 → close 1007",
    ]


def test_close_takes_a_code_an_endpoint_sends(wire: Wire) -> None:
    ws = opened(wire)
    for code in (1005, 1006, 999, 2000, 5000, True):
        with pytest.raises(ValueError, match="is not one an endpoint sends"):
            ws.close(code)
    with pytest.raises(ValueError, match="a close reason needs a code"):
        ws.close(None, "why")
    with pytest.raises(ValueError, match="at most 123 bytes"):
        ws.close(1000, "x" * 124)
    ws.close(None)
    assert wire.frames() == [Frame(CLOSE, b"")]
    assert wire.events()[-1] == "websocket: device:80/1 → close"


# The client over the network's TCP, against a device of handmade segments.


def handshake(device: Device) -> tuple[WebSocketConnection, int, int]:
    """A WebSocket on port 80, open: the connection, and the device's next seq and ack."""
    ws = device.net.websocket("/ws")
    [syn] = device.poll()
    device.now += MS
    request = b"".join(s.data for s in device.send(80, syn.sport, 1000, ISN + 1, SYN | ACK))
    key = re.search(rb"Sec-WebSocket-Key: (\S+)\r\n", request)
    assert key is not None
    answer = (
        b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
        + f"Sec-WebSocket-Accept: {accept_value(key[1].decode())}\r\n\r\n".encode()
    )
    device.now += MS
    device.send(80, syn.sport, 1001, ISN + 1 + len(request), ACK | PSH, answer)
    assert ws.opened() is not None
    return ws, 1001 + len(answer), ISN + 1 + len(request)


@pytest.fixture(params=["ppp", "ethernet"])
def device(request: pytest.FixtureRequest) -> Device:
    return Device(request.param).up()


def test_a_reset_by_the_test_sends_a_rst_and_ends_the_connection(device: Device) -> None:
    ws, seq, _ = handshake(device)
    pending = ws.next_message()
    ws.send_text("later")
    [data] = device.poll()
    device.now += MS
    ws.reset()
    [rst] = device.poll()
    assert (rst.flags, rst.seq, rst.ack) == (RST | ACK, data.seq + len(data.data), seq)
    assert ws.connection.state == "aborted"
    with pytest.raises(ConnectionEnded, match=re.escape("was reset by the test before the dev")):
        pending()
    with pytest.raises(ConnectionEnded, match="reset by the test: nothing more reaches"):
        ws.send_text("x")
    ws.reset()  # nothing more
    assert device.poll() == []
    events = device.events()
    assert "websocket: device:80/1 reset by the test" in events
    assert "net: TCP 10.64.0.1:49152 → 10.64.0.2:80 reset by the test" in events
    # The test's own reset is one WebSocket event, not two.
    assert not [e for e in events if "ended with no close frame" in str(e)]
    assert "aborted at" in "\n".join(device.net.report())


def test_a_reset_while_connecting_forgets_the_connection_with_no_rst(device: Device) -> None:
    ws = device.net.websocket("/ws")
    device.poll()
    ws.reset()
    assert device.poll() == [] and ws.connection.state == "aborted"
    with pytest.raises(ConnectionEnded, match="abandoned by the test before the device answered"):
        ws.opened()
    assert (
        "net: TCP 10.64.0.1:49152 → 10.64.0.2:80 abandoned by the test before it was established"
        in (device.events())
    )


def test_a_whole_exchange_puts_the_same_bytes_on_the_wire_in_two_runs() -> None:
    def run() -> list[object]:
        device = Device("ethernet").up()
        ws, seq, ack = handshake(device)
        ws.send_text("hello")
        ws.ping(b"p")
        ws.send_binary(bytes(2000))
        sent = device.poll()
        echo = encode_frame(TEXT, b"hello")
        device.now += MS
        device.send(80, 49152, seq, ack + sum(len(s.data) for s in sent), ACK | PSH, echo)
        ws.close()
        sent += device.poll()
        return [e for e in device.net.events if "stream" in e or "websocket" in str(e)]

    first, second = run(), run()
    assert first == second
    assert sum(1 for e in first if isinstance(e, dict) and e.get("direction") == "in") >= 5


def test_the_device_s_close_and_fin_end_the_websocket_cleanly(device: Device) -> None:
    ws, seq, ack = handshake(device)
    close = encode_frame(CLOSE, struct.pack(">H", 1000) + b"bye")
    device.now += MS
    _, reply = device.send(80, 49152, seq, ack, ACK | PSH, close)
    assert FrameDecoder(masked=True).feed(reply.data) == [Frame(CLOSE, struct.pack(">H", 1000))]
    assert ws.closed() == WebSocketClose(Duration(device.now), 1000, "bye")
    device.send(80, 49152, seq + len(close), ack + len(reply.data), FIN | ACK)
    assert ws.connection.closed() is not None
    assert ws.closed() == WebSocketClose(Duration(device.now), 1000, "bye")
    assert not [e for e in device.events() if "ended with no close frame" in str(e)]


def test_frames_before_a_protocol_error_in_the_same_bytes_are_returned() -> None:
    decoder = FrameDecoder(masked=False)
    assert decoder.feed(HELLO + b"\x83\x00") == [Frame(TEXT, b"Hello")]
    assert decoder.failed is not None and "reserved opcode 0x3" in str(decoder.failed)
    with pytest.raises(ProtocolError, match="reserved opcode 0x3"):
        decoder.feed(b"")


def test_a_message_before_a_bad_frame_in_one_segment_is_recorded(wire: Wire) -> None:
    ws = opened(wire)
    hello, other = ws.next_message(text="Hello"), ws.next_message(text="other")
    wire.connection.on_data(HELLO + b"\x83\x00")
    assert [m.text for m in ws.messages] == ["Hello"]
    # A condition made before the error returns its match from before it, and raises with none.
    found = hello()
    assert found is not None and found.text == "Hello"
    with pytest.raises(ValueError, match="reserved opcode 0x3"):
        other()
    with pytest.raises(ValueError, match="reserved opcode 0x3"):
        ws.closed()
    assert wire.frames() == [Frame(CLOSE, struct.pack(">H", 1002))]
    assert wire.events()[2] == "websocket: device:80/1 ← text 5 bytes"


def test_what_follows_the_devices_close_frame_in_one_segment_is_not_read(wire: Wire) -> None:
    ws = opened(wire)
    wire.connection.on_data(encode_frame(CLOSE, struct.pack(">H", 1000)) + b"\x83\x00")
    assert ws.closed() == WebSocketClose(Duration(1_000_000), 1000, "")
    assert wire.frames() == [Frame(CLOSE, struct.pack(">H", 1000))]


def test_next_pong_sees_the_pongs_after_its_call(wire: Wire) -> None:
    ws = opened(wire)
    wire.connection.on_data(encode_frame(PONG, b"old"))
    any_pong, beat = ws.next_pong(), ws.next_pong(b"beat")
    assert repr(beat) == "the next pong on WebSocket device:80/1 /ws with b'beat'"
    assert any_pong() is None and beat() is None
    wire.connection.on_data(encode_frame(PONG, b"x") + encode_frame(PONG, b"beat"))
    assert any_pong() == WebSocketPong(Duration(1_000_000), b"x")
    assert beat() == WebSocketPong(Duration(1_000_000), b"beat")
    assert ws.next_pong(bytearray(b"x")).description == (
        "the next pong on WebSocket device:80/1 /ws with b'x'"
    )
    wire.connection.on_end("reset", None)
    with pytest.raises(ConnectionEnded, match="before the device sent the pong"):
        ws.next_pong()()


# The server's end of the device's client: `network.http.websocket(path)`, against a device
# client made of handmade bytes on the HTTP server's side of a connection.

KEY_SAMPLE = "dGhlIHNhbXBsZSBub25jZQ=="  # RFC 6455 §1.3's key, and its accept value below
UPGRADE = (
    b"GET /ws HTTP/1.1\r\nHost: 10.64.0.1\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
    + f"Sec-WebSocket-Key: {KEY_SAMPLE}\r\nSec-WebSocket-Version: 13\r\n".encode()
)


class DeviceClient:
    """The device's side of one connection to the network's HTTP server: what it sends goes to
    the server's `on_data`, what the server writes and how it ends the connection are kept."""

    def __init__(self, network: Internet, port: int = 49153) -> None:
        self.network = network
        self.received = bytearray()
        # How the server ended the connection: `"close"` or `"reset"`, `None` while it is open.
        self.ended: str | None = None
        self.connection = network.http.accept(("10.64.0.2", port), self.received.extend, self.end)

    def end(self, *, reset: bool = False) -> None:
        if self.ended is None:
            self.ended = "reset" if reset else "close"

    def send(self, *chunks: bytes) -> None:
        for chunk in chunks:
            self.connection.on_data(chunk)

    def upgrade(self, extra: bytes = b"") -> bytes:
        """Send the upgrade with `extra` header fields; the server's answer, whole."""
        self.send(UPGRADE + extra + b"\r\n")
        return bytes(self.received)

    def frames(self) -> list[Frame]:
        """The frames the server sent after its 101: none may be masked."""
        _, _, rest = bytes(self.received).partition(b"\r\n\r\n")
        return FrameDecoder(masked=False).feed(rest)


class Server:
    """An `Internet` on a clock the test moves, and the events of its log."""

    def __init__(self) -> None:
        self.now = 1_000_000
        self.network = Internet(lambda: self.now)
        self.errors: list[BaseException] = []

    def client(self, port: int = 49153) -> DeviceClient:
        return DeviceClient(self.network, port)

    def events(self, word: str = "websocket") -> list[str]:
        return [str(e["event"]) for e in self.network.events if word in str(e.get("event"))]


@pytest.fixture
def server() -> Server:
    return Server()


def masked(opcode: int, payload: bytes, n: int = 1, **kwargs: bool) -> bytes:
    """A frame as the device's client sends it: masked with a key of its own."""
    return encode_frame(opcode, payload, key=bytes([n, 0x5A, 0xA5, 0x0F]), **kwargs)


def test_an_upgrade_gets_a_101_with_rfc_6455_s_accept_value(server: Server) -> None:
    endpoint = server.network.http.websocket("/ws")
    arrived = endpoint.next_connection()
    requested = server.network.http.next_request("/ws")
    assert arrived() is None
    client = server.client()
    answer = client.upgrade()
    assert answer == (
        b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
        b"Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=\r\n\r\n"
    )
    assert client.ended is None
    peer = arrived()
    assert peer is not None and list(endpoint.connections) == [peer]
    # The upgrade is recorded as any request.
    request = requested()
    assert request is not None and peer.request is request and request.at.ns == 1_000_000
    assert (peer.path, peer.subprotocol, peer.name) == (
        "/ws",
        None,
        "WebSocket 10.64.0.2:49153 /ws",
    )
    assert server.events("GET /ws") == [
        "http: GET /ws → 101",
        "websocket: 10.64.0.2:49153 GET /ws open",
    ]


@pytest.mark.parametrize(
    ("offered", "chosen"),
    [
        (b"Sec-WebSocket-Protocol: v1, chat\r\n", "chat"),
        (b"Sec-WebSocket-Protocol: v1\r\nSec-WebSocket-Protocol: chat\r\n", "chat"),
        (b"Sec-WebSocket-Protocol: v1\r\n", None),
        (b"", None),
    ],
)
def test_the_subprotocol_goes_only_when_the_device_offered_it(
    server: Server, offered: bytes, chosen: str | None
) -> None:
    endpoint = server.network.http.websocket("/ws", subprotocol="chat")
    answer = server.client().upgrade(offered + b"Sec-WebSocket-Extensions: permessage-deflate\r\n")
    head = answer.decode().split("\r\n")
    assert ("Sec-WebSocket-Protocol: chat" in head) == (chosen is not None)
    # No extension is accepted: the device falls back to none.
    assert not any(line.lower().startswith("sec-websocket-extensions") for line in head)
    assert endpoint.connections[0].subprotocol == chosen


@pytest.mark.parametrize(
    ("request_bytes", "why"),
    [
        (UPGRADE.replace(b"GET", b"POST"), "the method is POST, not GET"),
        (UPGRADE.replace(b"HTTP/1.1", b"HTTP/1.0"), "the version is HTTP/1.0, not HTTP/1.1"),
        (UPGRADE.replace(b"Host: 10.64.0.1\r\n", b""), "no Host"),
        (UPGRADE + b"Host: 10.64.0.9\r\n", "2 Host fields, not one"),
        (
            UPGRADE.replace(b"Host: 10.64.0.1", b"Host: bad host"),
            "Host 'bad host' is not a host and an optional port",
        ),
        (
            UPGRADE.replace(b"Host: 10.64.0.1", b"Host:"),
            "Host '' is not a host and an optional port",
        ),
        (
            UPGRADE.replace(b"Host: 10.64.0.1", b"Host: bad%zz"),
            "Host 'bad%zz' is not a host and an optional port",
        ),
        (
            UPGRADE.replace(b"Host: 10.64.0.1", b"Host: bad%4"),
            "Host 'bad%4' is not a host and an optional port",
        ),
        (
            UPGRADE.replace(b"Host: 10.64.0.1", b"Host: [:::]"),
            "Host '[:::]' is not a host and an optional port",
        ),
        (
            UPGRADE.replace(b"Host: 10.64.0.1", b"Host: [fe80::1%eth0]"),
            "Host '[fe80::1%eth0]' is not a host and an optional port",
        ),
        (
            UPGRADE.replace(b"Host: 10.64.0.1", b"Host: [v1.]"),
            "Host '[v1.]' is not a host and an optional port",
        ),
        (
            UPGRADE.replace(b"Host: 10.64.0.1", b"Host: [1.2.3.4]"),
            "Host '[1.2.3.4]' is not a host and an optional port",
        ),
        (
            UPGRADE.replace(b"Host: 10.64.0.1", b"Host: a/b"),
            "Host 'a/b' is not a host and an optional port",
        ),
        (
            UPGRADE.replace(b"Host: 10.64.0.1", b"Host: host:8o"),
            "Host 'host:8o' is not a host and an optional port",
        ),
        (
            UPGRADE + b"Sec-WebSocket-Protocol: chat, chat\r\n",
            "Sec-WebSocket-Protocol names chat more than once",
        ),
        (
            UPGRADE + b"Sec-WebSocket-Protocol: chat\r\nSec-WebSocket-Protocol: v1, chat\r\n",
            "Sec-WebSocket-Protocol names chat more than once",
        ),
        (
            UPGRADE + b"Sec-WebSocket-Protocol: chat, v[1]\r\n",
            "Sec-WebSocket-Protocol names 'v[1]', which is not a token",
        ),
        (UPGRADE.replace(b"Upgrade: websocket\r\n", b""), "no Upgrade: websocket"),
        (UPGRADE.replace(b"Upgrade: websocket", b"Upgrade: h2c"), "no Upgrade: websocket"),
        (
            UPGRADE.replace(b"Connection: Upgrade", b"Connection: keep-alive"),
            "no Connection: Upgrade",
        ),
        (
            UPGRADE.replace(f"Sec-WebSocket-Key: {KEY_SAMPLE}\r\n".encode(), b""),
            "0 Sec-WebSocket-Key fields, not one",
        ),
        (
            UPGRADE + f"Sec-WebSocket-Key: {KEY_SAMPLE}\r\n".encode(),
            "2 Sec-WebSocket-Key fields, not one",
        ),
        (
            UPGRADE.replace(KEY_SAMPLE.encode(), b"c2hvcnQ="),
            "Sec-WebSocket-Key 'c2hvcnQ=' is not 16 bytes in base64",
        ),
        (UPGRADE.replace(b"Version: 13", b"Version: 8"), "Sec-WebSocket-Version '8', not 13"),
        (
            UPGRADE.replace(b"Sec-WebSocket-Version: 13\r\n", b""),
            "Sec-WebSocket-Version none, not 13",
        ),
    ],
)
def test_a_request_for_the_path_that_is_no_valid_upgrade_gets_400(
    server: Server, request_bytes: bytes, why: str
) -> None:
    endpoint = server.network.http.websocket("/ws")
    client = server.client()
    client.send(request_bytes + b"\r\n")
    head, _, body = bytes(client.received).partition(b"\r\n\r\n")
    lines = head.decode().split("\r\n")
    assert lines[0] == "HTTP/1.1 400 Bad Request" and client.ended == "close"
    assert body == f"not a WebSocket upgrade: {why}\n".encode()
    assert ("Sec-WebSocket-Version: 13" in lines) == why.startswith("Sec-WebSocket-Version")
    assert endpoint.connections == [] and len(server.network.http.requests) == 1
    method = request_bytes.split(b" ")[0].decode()
    assert server.events(" → 400") == [f"http: {method} /ws → 400"]
    assert server.events("refused") == [
        f"websocket: 10.64.0.2:49153 {method} /ws refused with 400: {why}"
    ]


def test_a_refused_upgrade_gets_the_test_s_response_and_is_recorded(server: Server) -> None:
    endpoint = server.network.http.websocket(
        "/ws", refuse=HttpResponse(401, "no token\n", headers={"WWW-Authenticate": "Bearer"})
    )
    client = server.client()
    head, _, body = client.upgrade().partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.1 401 Unauthorized\r\n") and b"WWW-Authenticate: Bearer" in head
    assert body == b"no token\n" and client.ended == "close"
    assert endpoint.connections == []
    assert server.network.http.find_request("/ws") is not None
    assert server.events("GET /ws") == [
        "websocket: 10.64.0.2:49153 GET /ws refused with 401",
        "http: GET /ws → 401",
    ]
    # Served again without `refuse`, the path accepts the device's next attempt; the endpoint
    # that refused records nothing more.
    accepting = server.network.http.websocket("/ws")
    assert server.client(49154).upgrade().startswith(b"HTTP/1.1 101 ")
    assert endpoint.connections == [] and len(accepting.connections) == 1


def test_serve_and_websocket_on_one_path_replace_each_other(server: Server) -> None:
    http = server.network.http
    http.serve("/ws", "plain\n")
    endpoint = http.websocket("/ws")
    assert server.client(1).upgrade().startswith(b"HTTP/1.1 101 ")
    http.serve("/ws", "plain again\n")
    answer = server.client(2).upgrade()
    assert answer.startswith(b"HTTP/1.1 200 OK\r\n") and answer.endswith(b"plain again\n")
    assert len(endpoint.connections) == 1 and len(http.requests) == 2


def test_the_device_s_messages_are_recorded_and_the_server_s_frames_are_unmasked(
    server: Server,
) -> None:
    endpoint = server.network.http.websocket("/ws")
    client = server.client()
    client.upgrade()
    peer = endpoint.connections[0]
    next_hello = peer.next_message(text="hello")
    hello = masked(TEXT, b"hel", fin=False) + masked(PING, b"p", 2) + masked(CONTINUATION, b"lo", 3)
    stream = hello + masked(BINARY, bytes(range(200)), 4) + masked(PONG, b"beat", 5)
    # A byte at a time, each at a time of its own: a message is stamped with its last frame's.
    for byte in stream:
        server.now += 1000
        client.send(bytes([byte]))
    assert next_hello() == WebSocketMessage(
        Duration(1_000_000 + 1000 * len(hello)), "hello", b"hello"
    )
    assert [m.data for m in peer.messages] == [b"hello", bytes(range(200))]
    assert peer.pongs == [WebSocketPong(Duration(1_000_000 + 1000 * len(stream)), b"beat")]
    peer.send_text("zażółć")
    peer.send_binary(b"\x00\x01")
    peer.ping(b"x")
    # The pong to the device's ping first, then the test's frames, none masked.
    assert client.frames() == [
        Frame(PONG, b"p"),
        Frame(TEXT, "zażółć".encode()),
        Frame(BINARY, b"\x00\x01"),
        Frame(PING, b"x"),
    ]
    assert bytes(client.received).endswith(b"\x89\x01x")
    assert server.events("10.64.0.2:49153 ") == [
        "websocket: 10.64.0.2:49153 GET /ws open",
        "websocket: 10.64.0.2:49153 ← ping 1 bytes",
        "websocket: 10.64.0.2:49153 → pong 1 bytes",
        "websocket: 10.64.0.2:49153 ← text 5 bytes",
        "websocket: 10.64.0.2:49153 ← binary 200 bytes",
        "websocket: 10.64.0.2:49153 ← pong 4 bytes",
        "websocket: 10.64.0.2:49153 → text 10 bytes",
        "websocket: 10.64.0.2:49153 → binary 2 bytes",
        "websocket: 10.64.0.2:49153 → ping 1 bytes",
    ]


@pytest.mark.parametrize(
    "host",
    [
        "10.64.0.1:80",
        "hub.local",
        "example.com:",
        "caf%C3%A9.example",
        "[fe80::1]:8080",
        "[::ffff:10.64.0.1]",
        "[v7.fe80::a+en1]",
    ],
)
def test_a_host_with_or_without_a_port_is_accepted(server: Server, host: str) -> None:
    endpoint = server.network.http.websocket("/ws")
    client = server.client()
    client.send(UPGRADE.replace(b"Host: 10.64.0.1", f"Host: {host}".encode()) + b"\r\n")
    assert bytes(client.received).startswith(b"HTTP/1.1 101 Switching Protocols\r\n")
    assert len(endpoint.connections) == 1


def test_a_frame_right_behind_the_upgrade_is_read(server: Server) -> None:
    endpoint = server.network.http.websocket("/ws")
    server.client().send(UPGRADE + b"\r\n" + masked(TEXT, b"early"))
    assert [m.text for m in endpoint.connections[0].messages] == ["early"]


def test_an_unmasked_frame_from_the_device_fails_the_connection_with_1002(server: Server) -> None:
    endpoint = server.network.http.websocket("/ws")
    client = server.client()
    client.upgrade()
    peer = endpoint.connections[0]
    later = peer.next_message()
    client.send(masked(TEXT, b"ok") + encode_frame(TEXT, b"bare"))
    # The message before the bad frame is kept; the server's close carries 1002, then its FIN.
    assert [m.text for m in peer.messages] == ["ok"]
    assert client.frames() == [Frame(CLOSE, struct.pack(">H", 1002))]
    assert client.ended == "close"
    message = "WebSocket 10.64.0.2:49153 /ws: an unmasked frame from a client"
    assert later() is not None
    with pytest.raises(ValueError, match=f"^{message}$"):
        peer.closed()
    with pytest.raises(ValueError, match=f"^{message}$"):
        peer.send_text("more")
    client.connection.on_close()
    assert server.events("failed") == [f"websocket: 10.64.0.2:49153 failed: {message}"]
    assert server.events("ended") == []


def test_the_device_closes_and_the_server_answers_then_closes_tcp(server: Server) -> None:
    endpoint = server.network.http.websocket("/ws")
    client = server.client()
    client.upgrade()
    peer = endpoint.connections[0]
    server.now += 5
    client.send(masked(CLOSE, struct.pack(">H", 1001) + b"away") + masked(TEXT, b"after"))
    assert peer.closed() == WebSocketClose(Duration(1_000_005), 1001, "away")
    assert client.frames() == [Frame(CLOSE, struct.pack(">H", 1001))]
    assert client.ended == "close" and peer.messages == []
    with pytest.raises(ConnectionEnded, match="the device closed it with 1001: nothing more"):
        peer.send_text("x")
    peer.close()  # does nothing once the device has closed
    assert len(client.frames()) == 1
    client.connection.on_close()
    assert server.events("10.64.0.2:49153 ")[-2:] == [
        "websocket: 10.64.0.2:49153 ← close 1001 'away'",
        "websocket: 10.64.0.2:49153 → close 1001",
    ]


def test_the_test_closes_and_the_server_closes_tcp_on_the_device_s_answer(server: Server) -> None:
    endpoint = server.network.http.websocket("/ws")
    client = server.client()
    client.upgrade()
    peer = endpoint.connections[0]
    peer.close(1001, "going")
    assert client.frames() == [Frame(CLOSE, struct.pack(">H", 1001) + b"going")]
    assert client.ended is None
    with pytest.raises(ValueError, match="send_text after close"):
        peer.send_text("x")
    # Its messages still land until its close frame, and its pings get their pong.
    client.send(masked(TEXT, b"last") + masked(PING, b"q", 2))
    client.send(masked(CLOSE, struct.pack(">H", 1001), 3))
    assert [m.text for m in peer.messages] == ["last"]
    assert client.frames()[1:] == [Frame(PONG, b"q")]
    closed = peer.closed()
    assert closed is not None and closed.code == 1001
    assert client.ended == "close"


def test_a_reset_by_the_test_ends_the_connection_with_a_rst(server: Server) -> None:
    endpoint = server.network.http.websocket("/ws")
    client = server.client()
    client.upgrade()
    peer = endpoint.connections[0]
    waiting = peer.next_message()
    peer.reset()
    assert client.ended == "reset"
    client.connection.on_close()  # the network's notice of the end it made
    peer.reset()  # nothing more
    message = "WebSocket 10.64.0.2:49153 /ws: its TCP connection was reset by the test"
    with pytest.raises(ConnectionEnded, match=f"^{message}: nothing more reaches the device$"):
        peer.send_text("x")
    with pytest.raises(ConnectionEnded, match=f"^{message} before the device sent the message$"):
        waiting()
    assert server.events("10.64.0.2:49153 ")[-1] == "websocket: 10.64.0.2:49153 reset by the test"
    assert server.events("ended") == []


def test_a_peer_s_end_with_no_close_frame_is_a_connection_ended(server: Server) -> None:
    endpoint = server.network.http.websocket("/ws")
    client = server.client()
    client.upgrade()
    peer = endpoint.connections[0]
    client.connection.on_close()
    with pytest.raises(ConnectionEnded, match="its TCP connection ended before the device sent a"):
        peer.closed()
    assert server.events("ended") == [
        "websocket: 10.64.0.2:49153 ended with no close frame: its TCP connection ended"
    ]


def test_on_message_answers_each_message_once_at_its_arrival(server: Server) -> None:
    calls: list[tuple[str | None, int]] = []

    def answer(message: WebSocketMessage, peer: WebSocketPeer) -> None:
        calls.append((message.text, server.now))
        assert message in peer.messages  # recorded before the handler runs
        if message.text == "ping-app":
            peer.send_text("pong-app")

    endpoint = server.network.http.websocket("/ws", on_message=answer)
    client = server.client()
    client.upgrade()
    server.now += 7
    client.send(masked(TEXT, b"ping-app") + masked(TEXT, b"other", 2))
    server.now += 7
    client.send(masked(PING, b"", 3))
    assert calls == [("ping-app", 1_000_007), ("other", 1_000_007)]
    # The answer goes in the same instant, before the pong to the later ping.
    assert client.frames() == [Frame(TEXT, b"pong-app"), Frame(PONG, b"")]
    assert endpoint.connections[0].messages[0].at == Duration(1_000_007)


def test_an_on_message_error_goes_to_the_test_and_the_connection_goes_on() -> None:
    errors: list[BaseException] = []
    clock = [0]
    http = HttpServer(lambda: clock[0], test_error=errors.append)

    def wrong(message: WebSocketMessage, peer: WebSocketPeer) -> str:
        if message.text == "wait":
            refuse_wait("board.wait_until")
        return "answer"

    endpoint = http.websocket("/ws", on_message=wrong)  # type: ignore[arg-type]
    received = bytearray()
    connection = http.accept(("10.64.0.2", 1), received.extend, lambda *, reset=False: None)
    connection.on_data(UPGRADE + b"\r\n")
    connection.on_data(masked(TEXT, b"hi") + masked(TEXT, b"wait", 2))
    assert [str(e) for e in errors] == [
        "http.websocket: the on_message handler for '/ws' returned 'answer', not None: send the"
        " answer with the peer's send_text or send_binary",
        "board.wait_until: called from the WebSocket endpoint's on_message handler for '/ws':"
        " a handler must not wait",
    ]
    assert [type(e) for e in errors] == [TypeError, RuntimeError]
    # Both messages are recorded, and the connection still carries the test's frames.
    peer = endpoint.connections[0]
    assert [m.text for m in peer.messages] == ["hi", "wait"]
    peer.send_text("still")


def test_without_a_board_a_handler_s_error_is_raised_once_the_bytes_are_read() -> None:
    http = HttpServer(lambda: 0)

    def fail(message: WebSocketMessage, peer: WebSocketPeer) -> None:
        raise KeyError(message.text)

    endpoint = http.websocket("/ws", on_message=fail)
    connection = http.accept(("10.64.0.2", 1), lambda data: None, lambda *, reset=False: None)
    connection.on_data(UPGRADE + b"\r\n")
    with pytest.raises(KeyError, match="first"):
        connection.on_data(masked(TEXT, b"first") + masked(TEXT, b"second", 2))
    assert [m.text for m in endpoint.connections[0].messages] == ["first", "second"]


def test_websocket_checks_what_it_is_given() -> None:
    http = HttpServer(lambda: 0)
    with pytest.raises(ValueError, match=r"^http.websocket: 'ws' is not a path, which starts"):
        http.websocket("ws")
    with pytest.raises(ValueError, match=r"^http.websocket: '/ws\?a' holds a query"):
        http.websocket("/ws?a")
    with pytest.raises(ValueError, match=r"^http.websocket: subprotocol 'a b' is not a token$"):
        http.websocket("/ws", subprotocol="a b")
    with pytest.raises(TypeError, match=r"^http.websocket: refuse is an HttpResponse, not 401$"):
        http.websocket("/ws", refuse=401)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match=r"^http.websocket: on_message 'x' is not callable$"):
        http.websocket("/ws", on_message="x")  # type: ignore[arg-type]


def test_through_tcp_the_handler_answers_in_the_segment_s_turn_and_reset_sends_a_rst() -> None:
    sent: list[bytes] = []
    net = Network(sent.append)
    http = HttpServer(lambda: 0)

    def answer(message: WebSocketMessage, peer: WebSocketPeer) -> None:
        if message.text == "ping-app":
            peer.send_text("pong-app")

    endpoint = http.websocket("/ws", on_message=answer)
    net.tcp[1883] = http
    net.receive(tcp(100, 0, SYN))
    net.receive(tcp(101, ISN + 1, ACK))
    upgrade = UPGRADE + b"\r\n"
    net.receive(tcp(101, ISN + 1, ACK | PSH, upgrade))
    assert sent[-1][40:].startswith(b"HTTP/1.1 101 Switching Protocols\r\n")
    head = len(sent[-1]) - 40
    ping = masked(TEXT, b"ping-app")
    net.receive(tcp(101 + len(upgrade), ISN + 1 + head, ACK | PSH, ping))
    # The answer goes in the turn of the segment that completed the message.
    assert sent[-1][40:] == b"\x81\x08pong-app"
    endpoint.connections[0].reset()
    assert sent[-1][33] & RST and not sent[-1][33] & FIN


def test_a_reset_in_the_handler_ends_the_reading_of_its_segment(server: Server) -> None:
    calls: list[str | None] = []

    def vanish(message: WebSocketMessage, peer: WebSocketPeer) -> None:
        calls.append(message.text)
        if message.text == "a":
            peer.reset()
        else:
            peer.send_text("answer")

    endpoint = server.network.http.websocket("/ws", on_message=vanish)
    client = server.client()
    client.upgrade()
    # `b` and a bad frame behind `a` in the same data: neither is read once `a`'s handler reset it.
    client.send(masked(TEXT, b"a") + masked(TEXT, b"b", 2) + encode_frame(TEXT, b"bare"))
    peer = endpoint.connections[0]
    assert calls == ["a"] and [m.text for m in peer.messages] == ["a"]
    assert client.ended == "reset" and client.frames() == []
    assert server.events("failed") == []
