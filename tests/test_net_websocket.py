"""WebSocket without firmware: the RFC 6455 codec at every byte boundary and with every protocol
error, the handshake, and the test's client against a device made of handmade bytes, then of
handmade TCP segments."""

import re
import struct

import pytest
from test_net_client import MS, Device

from esp32tl import WebSocketClose, WebSocketMessage, WebSocketPong
from esp32tl.net import Internet
from esp32tl.net.client import ConnectionEnded, NotReachable, TcpConnection
from esp32tl.net.ip import ACK, FIN, ISN, PSH, RST, SYN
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
