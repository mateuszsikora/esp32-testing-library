"""PPP against independently framed control packets, including corrupt and split frames."""

import struct

import pytest

from esp32tl.net.ppp import MAX_CONFIGURE, RESTART_NS, Ppp, fcs16


def frame(protocol: int, payload: bytes, *, compressed: bool = False) -> bytes:
    body = (
        bytes([protocol]) if compressed else b"\xff\x03" + struct.pack(">H", protocol)
    ) + payload
    # Bitwise reference implementation, deliberately independent of the table in the peer.
    crc = 0xFFFF
    for byte in body:
        crc ^= byte
        for _ in range(8):
            crc = crc >> 1 ^ (0x8408 if crc & 1 else 0)
    body += struct.pack("<H", crc ^ 0xFFFF)
    return (
        b"\x7e"
        + b"".join(bytes([125, b ^ 32]) if b < 32 or b in (125, 126) else bytes([b]) for b in body)
        + b"\x7e"
    )


def unframe(data: bytes) -> bytes:
    out = bytearray()
    escaped = False
    for byte in data[1:-1]:
        if escaped:
            out.append(byte ^ 32)
            escaped = False
        elif byte == 125:
            escaped = True
        else:
            out.append(byte)
    assert fcs16(bytes(out)) == 0xF0B8
    return bytes(out[4:-2])


def control(protocol: int, code: int, ident: int, data: bytes = b"") -> bytes:
    return frame(protocol, struct.pack(">BBH", code, ident, 4 + len(data)) + data)


def opened() -> tuple[Ppp, list[bytes], list[bytes]]:
    sent: list[bytes] = []
    received: list[bytes] = []
    ppp = Ppp(sent.append, received.append)
    ppp.receive(control(0xC021, 1, 7))
    assert unframe(sent[0]) == b"\x01\x01\x00\x04"
    assert unframe(sent[1]) == b"\x02\x07\x00\x04"
    ppp.receive(control(0xC021, 2, 1))
    assert ppp.lcp_open
    options = b"\x03\x06\x0a\x40\x00\x01"
    assert unframe(sent[-1]) == b"\x01\x02\x00\x0a" + options
    ppp.receive(control(0x8021, 2, 2, options))
    ppp.receive(control(0x8021, 1, 8, b"\x03\x06\0\0\0\0\x81\x06\0\0\0\0"))
    assert unframe(sent[-1]) == b"\x03\x08\x00\x10\x03\x06\x0a\x40\0\x02\x81\x06\x0a\x40\0\x01"
    ppp.receive(control(0x8021, 1, 9, b"\x03\x06\x0a\x40\0\x02\x81\x06\x0a\x40\0\x01"))
    assert ppp.ipcp_open
    return ppp, sent, received


def test_fcs_reference_and_compressed_frames_at_every_split() -> None:
    assert fcs16(b"123456789") == 0x6F91
    for split in range(25):
        ppp, sent, received = opened()
        packet = frame(0x21, b"a\x7e\x7d\0+++z", compressed=True)
        ppp.receive(packet[:split])
        ppp.receive(packet[split:])
        assert received == [b"a\x7e\x7d\0+++z"]
        ppp.send_ip(b"reply")
        assert unframe(sent[-1]) == b"reply"


def test_ack_must_match_request_and_ipcp_waits_for_lcp() -> None:
    ppp = Ppp(lambda b: None, lambda b: None)
    ppp.receive(control(0x8021, 1, 1))
    assert not ppp.ipcp_open
    ppp.receive(control(0xC021, 1, 1))
    ppp.receive(control(0xC021, 2, 55))
    ppp.receive(control(0xC021, 2, 1, b"\x07\x02"))
    assert not ppp.lcp_open
    ppp.receive(control(0xC021, 2, 1))
    assert ppp.lcp_open


@pytest.mark.parametrize("options", [b"\x03\x04\xc0\x23", b"\x63\x02"])
def test_authentication_and_unknown_options_are_rejected(options: bytes) -> None:
    sent: list[bytes] = []
    ppp = Ppp(sent.append, lambda b: None)
    ppp.receive(control(0xC021, 1, 12, options))
    assert unframe(sent[-1]) == bytes([4, 12, 0, 4 + len(options)]) + options
    assert not ppp.lcp_open


def test_echo_terminate_and_corrupt_frames() -> None:
    ppp, sent, received = opened()
    ppp.receive(control(0xC021, 9, 20, b"1234data"))
    assert unframe(sent[-1]) == b"\x0a\x14\0\x0c\0\0\0\0data"
    ppp.receive(b"\x7eBAD\x7e")
    ppp.receive(frame(0x21, b"ignored")[:-1] + b"\x7d\x7e")
    ppp.receive(control(0xC021, 1, 20, b"\x01\0"))
    assert received == []
    ppp.receive(control(0xC021, 5, 21))
    assert unframe(sent[-1]) == b"\x06\x15\0\x04"
    assert not ppp.lcp_open and not ppp.ipcp_open
    ppp.receive(frame(0x21, b"ignored"))
    assert received == []


def test_renegotiation_and_termination_invalidate_old_acknowledgments() -> None:
    ppp, sent, received = opened()
    ppp.receive(control(0xC021, 5, 50))
    ppp.receive(control(0xC021, 2, 1))  # stale ACK from the previous link
    ppp.receive(control(0xC021, 1, 51))
    assert not ppp.lcp_open
    request = unframe(sent[-2])
    ppp.receive(control(0xC021, 2, request[1], request[4:]))
    assert ppp.lcp_open and not ppp.ipcp_open
    ppp.receive(frame(0x21, b"not yet"))
    assert received == []
    ppp, _, _ = opened()
    ppp.receive(control(0xC021, 1, 52))
    assert not ppp.ipcp_open and not ppp.lcp_open


def test_the_far_end_offers_to_terminate_an_open_link_only() -> None:
    ppp, sent, _ = opened()
    assert ppp.lcp_open
    sent.clear()
    ppp.terminate()
    assert len(sent) == 1
    assert sent[0].startswith(b"\x7e")
    # LCP, Terminate-Request (RFC 1661, section 5.5), no data
    body = unframe(sent[0])
    assert body[0] == 5 and struct.unpack(">H", body[2:4])[0] == 4 and len(body) == 4
    # and it waits for the device: it still counts as open until it answers
    assert ppp.lcp_open
    closed = Ppp(sent.append, lambda datagram: None)
    sent.clear()
    closed.terminate()
    assert sent == []


def test_a_far_end_refusing_lcp_answers_no_configure_request_and_ends_at_the_terminate() -> None:
    sent: list[bytes] = []
    logged: list[str] = []
    ppp = Ppp(sent.append, lambda datagram: None, refuse="lcp", log=logged.append)
    ppp.start()
    assert sent == [] and ppp.quiet_until() is None  # the far end asks nothing either, ever
    for ident in (1, 2, 3):
        ppp.receive(control(0xC021, 1, ident, b"\x01\x04\x05\xdc"))
    assert sent == [] and not ppp.lcp_open and not ppp.negotiation_failed
    assert logged == ["ppp: refusing LCP: the device's Configure-Requests go unanswered"]
    # the device gives up: its Terminate-Request is acknowledged, and the negotiation is over
    ppp.receive(control(0xC021, 5, 4))
    assert [unframe(data) for data in sent] == [b"\x06\x04\x00\x04"]
    assert ppp.negotiation_failed and not ppp.lcp_open


def test_a_far_end_refusing_ipcp_opens_lcp_and_ends_it_at_the_first_ipcp_request() -> None:
    sent: list[bytes] = []
    ended: list[str] = []
    ppp = Ppp(sent.append, lambda datagram: None, refuse="ipcp", ended=ended.append)
    ppp.start()
    ppp.receive(control(0xC021, 1, 7))
    assert unframe(sent[0]) == b"\x01\x01\x00\x04"
    ppp.receive(control(0xC021, 2, 1))
    assert ppp.lcp_open
    # no IPCP Configure-Request of the far end's: the last frame is the device's Configure-Ack
    assert [unframe(data)[0] for data in sent] == [1, 2]
    sent.clear()
    ppp.receive(control(0x8021, 1, 8, b"\x03\x06\0\0\0\0"))
    [terminate] = [unframe(data) for data in sent]
    assert terminate[0] == 5 and terminate[2:] == b"\x00\x04"  # LCP Terminate-Request, no data
    # a second IPCP request gets nothing; a Terminate-Ack of another identifier changes nothing
    ppp.receive(control(0x8021, 1, 9, b"\x03\x06\0\0\0\0"))
    ppp.receive(control(0xC021, 6, (terminate[1] + 1) & 0xFF))
    assert len(sent) == 1 and ppp.lcp_open and not ppp.ipcp_open
    assert not ppp.negotiation_failed
    ppp.receive(control(0xC021, 6, terminate[1]))
    assert ppp.negotiation_failed and not ppp.lcp_open and not ppp.ipcp_open
    assert ended == ["far end terminated"] and ppp.ipcp_opened == 0


def test_a_device_that_terminates_a_refused_ipcp_first_ends_the_negotiation_too() -> None:
    sent: list[bytes] = []
    ppp = Ppp(sent.append, lambda datagram: None, refuse="ipcp")
    ppp.start()
    ppp.receive(control(0xC021, 1, 7))
    ppp.receive(control(0xC021, 2, 1))
    ppp.receive(control(0xC021, 5, 8))
    assert unframe(sent[-1]) == b"\x06\x08\x00\x04"
    assert ppp.negotiation_failed


def test_a_device_terminate_request_with_no_refusal_is_no_failed_negotiation() -> None:
    ppp, _, _ = opened()
    ppp.receive(control(0xC021, 5, 21))
    assert not ppp.negotiation_failed


class FarEnd:
    """A far end on a clock of its own: `turn` runs it at its next deadline."""

    def __init__(self) -> None:
        self.now = 0
        self.sent: list[bytes] = []
        self.logged: list[str] = []
        self.ppp = Ppp(
            self.sent.append, lambda datagram: None, log=self.logged.append, now=lambda: self.now
        )

    def turn(self) -> list[bytes]:
        """What the far end sends at its next deadline, unframed."""
        due = self.ppp.quiet_until()
        assert due is not None
        self.now = due - 1
        self.sent.clear()
        self.ppp.poll()
        assert self.sent == []  # not before it
        self.now = due
        self.ppp.poll()
        return [unframe(data) for data in self.sent]


def test_the_far_end_waits_for_the_devices_configure_request_before_its_own() -> None:
    far = FarEnd()
    far.ppp.start()
    # Right behind CONNECT the device may still read a command's answer: nothing to lose there.
    assert far.sent == [] and far.ppp.quiet_until() == RESTART_NS
    far.now = 25_000_000
    far.ppp.receive(control(0xC021, 1, 7))
    assert [unframe(data) for data in far.sent] == [b"\x01\x01\x00\x04", b"\x02\x07\x00\x04"]
    far.ppp.receive(control(0xC021, 2, 1))
    assert far.ppp.lcp_open
    # An answered request is not sent again: what is left to time is the IPCP one.
    [ipcp] = far.turn()
    assert far.now == 25_000_000 + RESTART_NS and ipcp[4:] == b"\x03\x06\x0a\x40\x00\x01"


def test_a_device_that_waits_for_the_far_end_is_asked_after_the_restart_timer() -> None:
    far = FarEnd()
    far.ppp.start()
    assert far.turn() == [b"\x01\x01\x00\x04"]
    assert far.now == RESTART_NS
    assert far.logged == ["ppp: no LCP Configure-Request from the device: the far end asks first"]
    far.ppp.receive(control(0xC021, 2, 1))
    far.ppp.receive(control(0xC021, 1, 7))
    assert far.ppp.lcp_open


@pytest.mark.parametrize("lost", ["lcp", "ipcp"])
def test_a_lost_configure_request_goes_again_until_the_device_answers(lost: str) -> None:
    far = FarEnd()
    far.ppp.start()
    far.ppp.receive(control(0xC021, 1, 7))
    if lost == "ipcp":
        far.ppp.receive(control(0xC021, 2, 1))
    request = unframe(far.sent[0 if lost == "lcp" else -1])
    # The same request each time, identifier and options, so an answer to any of them counts.
    assert far.turn() == [request] and far.now == RESTART_NS
    assert far.turn() == [request] and far.now == 2 * RESTART_NS
    assert far.logged[-1] == f"ppp: {lost.upper()} Configure-Request unanswered, sent again"
    if lost == "lcp":
        far.ppp.receive(control(0xC021, 2, request[1]))
        assert far.ppp.lcp_open
        return
    far.ppp.receive(control(0x8021, 2, request[1], request[4:]))
    assert far.ppp.quiet_until() is None
    far.ppp.receive(control(0x8021, 1, 9, b"\x03\x06\x0a\x40\0\x02"))
    assert far.ppp.ipcp_open


@pytest.mark.parametrize("lost", ["lcp", "ipcp"])
def test_the_far_end_gives_up_after_max_configure_and_starts_over_at_the_devices_next(
    lost: str,
) -> None:
    far = FarEnd()
    far.ppp.start()
    far.ppp.receive(control(0xC021, 1, 7))
    if lost == "ipcp":
        far.ppp.receive(control(0xC021, 2, 1))
    request = unframe(far.sent[0 if lost == "lcp" else -1])
    for _ in range(MAX_CONFIGURE - 1):
        assert far.turn() == [request]
    assert far.turn() == [] and far.ppp.quiet_until() is None
    assert far.now == MAX_CONFIGURE * RESTART_NS
    assert far.logged[-1] == f"ppp: gave up: 10 {lost.upper()} Configure-Requests unanswered"
    # The device's next Configure-Request gets its answer behind a new request of the far end's.
    far.sent.clear()
    protocol = 0xC021 if lost == "lcp" else 0x8021
    options = b"" if lost == "lcp" else b"\x03\x06\x0a\x40\0\x02"
    far.ppp.receive(control(protocol, 1, 8, options))
    again, ack = [unframe(data) for data in far.sent]
    assert again == bytes([1, request[1] + 1]) + request[2:]
    assert ack == struct.pack(">BBH", 2, 8, 4 + len(options)) + options
    far.ppp.receive(control(protocol, 2, again[1], again[4:]))
    assert far.ppp.lcp_open and far.ppp.ipcp_open is (lost == "ipcp")


def test_the_end_of_the_link_stops_the_restart_timers() -> None:
    far = FarEnd()
    far.ppp.start()
    far.ppp.receive(control(0xC021, 1, 7))
    assert far.ppp.quiet_until() is not None
    far.ppp.receive(control(0xC021, 5, 8))
    assert far.ppp.quiet_until() is None
