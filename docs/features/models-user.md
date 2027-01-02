# Models and units

A test describes the world around the board in that world's own terms: a GNSS receiver that has a
fix at a place, moves north at 36 km/h, loses its fix and finds it again. esp32tl turns that into
what the receiver would send the firmware. Every quantity the test states carries its unit, so
`seconds(10)`, `km_h(36)` and `m(15)` say what they are, and `about(km(1), within=m(15))` compares
with a tolerance.

## Units

Everything below is in `esp32tl.units`.

| Kind | Made by | Reads as | Kept in |
|---|---|---|---|
| `Duration` | `ms(x)`, `seconds(x)`, `minutes(x)`, `hours(x)` | `.seconds`, `.ns` | whole nanoseconds |
| `Speed` | `m_s(x)`, `km_h(x)`, `mph(x)`, `knots(x)` | `.m_s`, `.km_h`, `.mph`, `.knots` | metres per second |
| `Rate` | `kbit_s(x)`, `mbit_s(x)`, of 1000 and 1000000 bits per second | `.bit_s`, `.kbit_s`, `.mbit_s` | bits per second; above 0, else `ValueError`. It compares and has no arithmetic: [`network.set_path`](network-user.md#give-the-network-a-round-trip-and-a-rate) is what it is for |
| `Distance` | `m(x)`, `km(x)`, `miles(x)`, `feet(x)` | `.m`, `.km`, `.miles`, `.feet` | metres |
| `Heading` | `NORTH`, `NORTH_EAST`, `EAST`, `SOUTH_EAST`, `SOUTH`, `SOUTH_WEST`, `WEST`, `NORTH_WEST`, `Heading(degrees)` | `.degrees`, from 0 up to 360 | degrees clockwise from true north |
| `Position` | `Position(lat, lon)`, decimal degrees, north and east positive | `.lat`, `.lon` | degrees |

`x` is an `int` or a `float`, finite; anything else raises `TypeError` or `ValueError`, as in
`seconds: '1' is not a number`. A `Duration` is not one: `Duration(line.at)` raises `TypeError:
Duration: seconds(3.7116536) is already a Duration; use it as it is`, and `seconds(line.at)` the
same with `seconds:` in front, where `Duration(1.5)` says `Duration: 1.5 is not a whole number of
nanoseconds`. A time a history gives is a `Duration` already, so a test written when they were
nanoseconds drops the wrapping. A mile is the statute mile, 1609.344 m; a knot is 1852 m an hour; a
foot is 0.3048 m. `Heading(-90)` is `WEST`.

- A `Duration` is also an instant on the board's clock: `board.now` is one, the time since
  power-on, and so is a console line's `at`. `line.at - back_at` is a `Duration`.
- Durations, speeds and distances of one kind add, subtract, compare and sort; a number scales
  them, as in `seconds(2) * 1.5` and `km_h(36) / 2`; one divided by another of its kind is a
  number. Kinds do not mix, so `seconds(1) + m(1)` raises `TypeError`, except where physics says
  what comes out: `km_h(36) * seconds(100) == km(1)`, `km(1) / seconds(100) == m_s(10)`, and
  `km(1) / km_h(36) == seconds(100)`. Headings and positions only compare equal.
- They print in their base unit: `str(ms(12_500))` is `12.5 s`, `str(km(1))` is `1000 m`, and
  `repr` writes the constructor, `seconds(12.5)`, `m(1000)`, which is what pytest shows when an
  assertion fails.
- `position.moved(heading, distance)` is where the great circle that leaves `position` on
  `heading` is after `distance`; `position.distance_to(other)` is the great-circle distance, by the
  haversine; `position.bearing_to(other)` the heading the great circle to `other` leaves on.
  Positions are on a sphere of the Earth's mean radius, 6371008.8 m: distances differ from the
  WGS 84 ellipsoid's by less than 0.6 %.

### Comparing with a tolerance

`about(value, within=tolerance)` equals what is no further from `value` than `tolerance`:

```python
assert line.at - back_at == about(ms(125), within=ms(5))
assert reported.distance_to(WARSAW) == about(km(1), within=m(15))
assert reported == about(WARSAW.moved(NORTH, km(1)), within=m(0.2))
```

`value` is a `Duration`, a `Speed`, a `Distance`, or a `Position`, whose tolerance is a
`Distance`; the tolerance is of `value`'s kind otherwise. A tolerance of another kind raises
`TypeError: about: the tolerance around m(1000) is a Distance, not seconds(1)`, one below 0
`ValueError`. Anything of another kind is never about it: `m(1) == about(seconds(1), within=seconds(1))`
is false.

## A model of the test's, in Durations

A test that needs a part esp32tl has no model of writes one: at the far end of a UART, with
`board.uart(role).model(...)` ([a UART's own model](pytest-plugin-user.md#a-uarts-own-model)), or
behind an SPP channel, as an `SppPeer`'s `source`
([the model that answers](bluetooth-peer-user.md#the-model-that-answers)). Subclassing
`esp32tl.Model` lets it state every time as a `Duration`, as the rest of a test does:

```python
from esp32tl import Model
from esp32tl.units import ms


class Echo(Model):
    def receive(self, at, data):
        return [(at + ms(50), data)]

    def poll(self, now):
        return ()

    def quiet_until(self):
        return None

    def latency(self):
        return ms(50)
```

- `receive(at, data)`, `poll(now)`, `quiet_until()` and `latency()` take and return `Duration`s:
  `at` and `now` are instants on the board's clock, each answer is an `(instant, bytes)` pair,
  `Timed` in `esp32tl`, and `quiet_until` and `latency` return a `Duration` or `None`.
  All four are abstract: a subclass that lacks one, or misspells it, raises `TypeError` when it is
  made.
- On a UART, `receive`'s `at` is the instant the firmware wrote the first byte of `data` into the
  UART's TX FIFO; each byte after it came within one character time of the one before, at the
  route's baud. esp32sim does not pace a UART's transmission at the baud: what the firmware writes
  in one go comes at about one instant, not one character time per byte, and `data` may be cut
  anywhere, so a model finds a request by its protocol's terminator or by the silence after it
  ([`uart_tx`](../protocol.md#52-uart_tx)). Behind an SPP channel, `at` is the instant `data`
  arrived.
- On a UART, what it sends goes in at the route's `baud` from the board profile, or at the rate
  an output gives ([below](#a-model-that-changes-its-line-rate)), one character time per byte,
  queued behind what went in on that pin before it: an answer stamped at `at` starts at `at`, or
  once the bytes before it have gone in, whichever is later. Nothing on the line is
  dropped, so a model that sends more in its period than the line carries in that time falls
  later with every period, and the bytes of answers already due that are still queued when the
  run ends are counted as `rx_bytes_not_paced` in the link's report
  ([the link's report](esp32sim-backend-user.md#the-links-report),
  [`stats`](../protocol.md#59-stats-ext)). A model of a part whose output overruns its line, a
  receiver with more sentences than its baud carries, decides itself what it drops or defers, as
  the part does. What the firmware does not read in time overflows the chip's 128-byte RX FIFO,
  as on a real chip, and is the firmware's to handle.
- It may read the board from inside its calls, given the board in its constructor:
  `board.utc_at(...)`, `board.lines.level(...)` and `board.now`, and must not call anything that
  waits or changes the run
  ([what a model may read](pytest-plugin-user.md#a-uarts-own-model)).
- A `supply(on)` method puts it on the board's supply, as for any source. On a UART,
  `chip_reset(at, boot)` tells it each reset of the chip, for a part that restarts with it ([a part
  that the chip's reset restarts](pytest-plugin-user.md#a-part-that-the-chips-reset-restarts)), and
  `transmitted`, `configured` and `frame_errors` tell it the firmware's rates and the frame errors
  its bytes met, and an answer may be an `(instant, bytes, baud)` triple, `TimedAtRate`, that goes
  in at its own rate ([a model that changes its line rate](#a-model-that-changes-its-line-rate)).
  Behind an SPP channel there is no line rate: a triple fails the air with `bench: source.receive
  returned (seconds(0), b'text', 9600), not a (Duration, bytes) pair`.
- The route and the peer call it in nanoseconds, converting at the edge: it puts the same bytes on
  the wire at the same instants as the same model written with `int` nanoseconds, which both
  accept as well, and is checked the same way, with the messages in `Duration`s, as
  `uart.aux.quiet_until returned 1.5, not a Duration`.

### A model that dates what it sends

A part that reports wall-clock time, an RTC chip, a modem that answers `AT+CCLK?`, a GNSS receiver
of the test's own, dates what it sends by the world's time. The model takes the board in its
constructor and asks `board.utc_at(at)` for the instant its answer goes in at, or
`board.utc_at(now)` in `poll`. Shortened from `tests/test_uart_model.py`, where `modem_at` asks
`uart.aux` for `AT+CCLK?` and prints the answer
([validation firmware](validation-firmware-user.md#modem_at)):

```python
from datetime import UTC, datetime

import pytest

from esp32tl import ReactiveModel
from esp32tl.units import ms, seconds


class RealTimeClock(ReactiveModel):
    """+CCLK: with the world's time to AT+CCLK?, OK to every command line."""

    answer_after = ms(1)

    def __init__(self, board):
        self.board = board
        self._heard = b""

    def receive(self, at, data):
        self._heard += data
        answers = []
        while b"\r\n" in self._heard:
            line, _, self._heard = self._heard.partition(b"\r\n")
            answer, clock = at + self.answer_after, b""
            if line == b"AT+CCLK?":
                utc = self.board.utc_at(answer)
                clock = f'\r\n+CCLK: "{utc:%y/%m/%d,%H:%M:%S}+00"\r\n'.encode()
            answers.append((answer, clock + b"\r\nOK\r\n"))
        return answers


@pytest.mark.app_path("../firmware/modem_at")
@pytest.mark.board_profile(path="boards/aux-uart.toml")
def test_a_model_dates_what_it_sends(board):
    board.uart("aux").model(RealTimeClock(board))
    board.power_on(utc=datetime(2031, 7, 4, 9, 30, tzinfo=UTC))
    line = board.wait_until(board.console.line(r'\+CCLK: "'), within=seconds(5))
    assert '+CCLK: "31/07/04,09:30:' in line.text
```

- `board.utc_at(at)` is the UTC instant at the first power-on plus `at`: the test's
  `board.power_on(utc=...)`, or `2026-01-01T12:00:00Z` without one. It is the same world's time
  the GNSS receiver and the modem date their output by.
- The model is made before `board.power_on()`, when the board has no world's time yet: it keeps
  the board and asks in its calls, which all come after the power-on. Asked before it,
  `board.utc_at` raises `BoardOff: the board is off; call board.power_on() first`.
- `at` may be later than `board.now`: an answer stamped `answer_after` ahead is dated at its own
  instant. In `receive`, `board.now` is the instant of the link's last turn, earlier than `at`, so
  `board.utc` there is not the time of the answer.

### A model that only answers

Most parts answer what they hear and send nothing unprompted, and their `poll`, `quiet_until` and
`latency` say only that. `esp32tl.ReactiveModel` says it for them: a subclass
defines `receive` and sets `answer_after`, the shortest time it takes to answer, as a class
attribute or in `__init__`:

```python
from esp32tl import ReactiveModel
from esp32tl.units import ms


class Echo(ReactiveModel):
    answer_after = ms(50)

    def receive(self, at, data):
        return [(at + self.answer_after, data)]
```

`latency()` returns `answer_after`, `poll` returns nothing and `quiet_until()` `None`.
`answer_after = None` is a model that answers nothing. On a UART, one without `answer_after` fails
the run at its first turn, with `uart.aux.latency raised TypeError: Echo has no answer_after: set
it to the shortest time it takes to answer, as ms(1)`. The OBD-II reader's `Elm327` is one
([OBD-II reader](examples-user.md#obd-ii-reader-over-bluetooth-classic)).

### A model of a part that frames by silence

A Modbus RTU slave, and many binary sensors, take the bytes up to a silence on the line as one
frame: 3.5 character times for RTU. `esp32tl.IdleFramedModel` cuts what the model
hears into such frames: a subclass sets `gap`, the silence, and defines `on_frame(at, frame)`,
which returns the answers, each at `at` or later:

```python
from esp32tl import IdleFramedModel
from esp32tl.units import ms


class Slave(IdleFramedModel):
    gap = ms(3.65)  # 3.5 characters of 10 bits (8N1) at 9600 baud

    def __init__(self):
        self.frames = []

    def on_frame(self, at, frame):
        self.frames.append((at, frame))
        return [(at + ms(5), answer(frame))]
```

- `on_frame` is called at the turn that comes once `gap` has passed since the frame's last piece
  came: `at` is that piece's `at` plus `gap`, or less than a CPU cycle later. A piece that comes
  within `gap` of the one before goes into the same frame, however the link cut what the firmware
  wrote; so does one that comes exactly `gap` after it, which the link delivers before the turn
  at that instant. One that comes later starts the next frame.
- `at` is when the silence showed the frame had ended, not when its data came. While `on_frame`
  runs, the model also has the frame's data instants: `self.frame_first_at`, the `at` of the frame's
  first piece, and `self.frame_last_at`, the `at` of its last piece. For a frame of one piece they
  are equal. They are what `receive` got as `at`, so they mean what it does there: on a UART, the
  instant the firmware wrote the piece's first byte into the TX FIFO; behind an `SppPeer` channel,
  the instant the piece arrived, which says nothing of when the firmware wrote it. On a UART, a test
  of when the firmware starts a request, as "the first poll starts 2 s after power-on", reads
  `frame_first_at`; `at` would add `gap` and the time the firmware took to write the frame. Neither
  is the instant of any byte after a piece's first: the link stamps a piece once, at its first byte,
  and `frame_last_at` is not when the frame's last byte was written. Both keep the frame's values
  until the next frame ends; before the first frame the model has neither, and reading one is an
  `AttributeError`. A subclass that defines only `on_frame(at, frame)` works as before and need not
  read them.
- The gap counts from the `at` of the last piece. On a UART that is the instant the firmware wrote
  its first byte: what it writes in one go comes at about one instant (above), so the gap is the
  firmware's own pause between writes. Behind an `SppPeer` channel it is the instant the piece
  arrived, so the gap is a pause in what arrived, not in what the firmware wrote. A frame the
  firmware writes in pieces less than a character time apart, but over more than `gap` in all, ends
  `gap` after its first byte: the link reports such bytes as one piece, at the first one's instant,
  so the model sees the pieces, not the line. `gap` is a `Duration` the test computes from the
  route's baud: the model is told the firmware's rate only if it asks, with `configured`
  ([below](#a-model-that-changes-its-line-rate)). 3.5 characters are `ms(3.65)` at 9600 baud with 10
  bits a character, as 8N1, and `ms(4.02)` with the 11 bits (parity, or two stop bits) the Modbus
  specification asks for.
- `latency()` is `gap`, so that the board stops when a frame may have ended, and `quiet_until()`
  the end of the frame heard so far; the model sends nothing else unprompted. On a UART, a model
  without `gap` fails the run at its first turn, with `uart.aux.latency raised TypeError: Slave has
  no gap: set it to the silence that ends a frame, as ms(3.65)`.
- A frame not ended when the board's supply goes off is not dropped: it ends, and `on_frame` gets
  it, `gap` after its last piece, as any other. A model of a part that loses what it heard with its
  power calls `drop()` from its `supply(on)` when `on` is false: the frame heard so far is
  forgotten, and `on_frame` never gets it. A reset of the chip does not drop it either; a model of a
  part that restarts with the chip calls `drop()` from its `chip_reset(at, boot)`.

### A model that changes its line rate

A modem told `AT+IPR=115200`, a GNSS receiver told `$PCAS01,5` or u-blox `CFG-PRT`, a bootloader
that switches rate: the part answers the command at the old rate and sends everything after at the
new one. A model does the same by giving each answer its rate, `(at, bytes, baud)`; a pair goes in
at the profile's `baud`. Shortened from `tests/rate_switching.py`, the part
`firmware/uart_rate_switch` is tested against
([validation firmware](validation-firmware-user.md#uart_rate_switch)):

```python
from esp32tl import ReactiveModel
from esp32tl.units import ms


class RateSwitchingModem(ReactiveModel):
    answer_after = ms(1)

    def __init__(self):
        self.rate = 9600
        self.dropped = []
        self._heard_at = None
        self._line = b""

    def transmitted(self, at, baud):
        self._heard_at = baud  # the rate of what receive gets next

    def receive(self, at, data):
        echo = [(at + self.answer_after, data, self.rate)]
        if self._heard_at is None or abs(self._heard_at - self.rate) > self.rate * 0.03:
            return echo  # garbage at this rate: echoed, and no command
        self._line += data
        while b"\r\n" in self._line:
            line, _, self._line = self._line.partition(b"\r\n")
            echo.append((at + self.answer_after, b"\r\nOK\r\n", self.rate))
            if line.startswith(b"AT+IPR="):
                self.rate = int(line.removeprefix(b"AT+IPR="))  # from the next output on
        return echo

    def frame_errors(self, at, count, baud):
        self.dropped.append((at, count, baud))  # the firmware listened at another rate

    def supply(self, on):
        if not on:
            self.rate = 9600  # a power loss puts the part back at its default
```

- Each output goes in at its own rate, after what is already on the line: the `OK` to `AT+IPR`
  goes in at 9600, and the next answer at 115200, however close together they are.
- `transmitted(at, baud)` comes before each `receive`, with the rate the firmware's UART
  transmitted at, `None` with none set. A model listening at 9600 tells from it that a command
  came at 115200. The runner takes a byte as read at the right rate within 3 % of it, and a model
  that compares rates does the same: the firmware's rate comes from its UART's clock divider, so it
  need not be the round number the firmware asked for.
- `configured(at, baud, transmits, receives)` comes at each change of the firmware's routes on the
  wire, for a model that follows the rate the firmware receives at. Following it is the model's
  choice: a pair goes in at the profile's `baud` whatever the firmware sets, so that a firmware
  that sets the wrong rate meets the frame errors it would meet on a board.
- `frame_errors(at, count, baud)` takes the frame errors the model's bytes met, and the run goes
  on: here a firmware back from a power loss tries 115200 first, gets no answer, and falls back to
  9600. Without the method, the first frame error fails the run with `uart.aux sends at 9600 baud
  on GPIO 27, and the firmware's UART1 receives there at 115201 baud: 4 bytes dropped as frame
  errors (frm_err)`: 115201 is what the ESP32's UART clock divider makes of 115200, and what the
  runner reports.
- Return types: a model that returns triples declares `receive` and `poll` as returning
  `Iterable[Timed | TimedAtRate]`, which is what `Model` declares. A tap of the route records the
  bytes without their rates, so a replay of that recording sends everything at the profile's `baud`
  ([taps](run-report-user.md#what-a-tap-writes)).

## The GNSS receiver

`gnss` becomes a receiver the test describes at the first of these calls that succeeds, which must
come before `board.power_on()`; one that is refused leaves `gnss` as it was. Every call after it but
`position` and `casic_frames`, before or after power-on, changes the receiver from the board's
current instant, `board.now`, until the test says something else, as the world does: time passes
only while the test waits.

```python
from esp32tl.units import NORTH, Position, km_h, minutes, seconds

WARSAW = Position(52.229677, 21.012233)


def test_follows_the_receiver_as_it_moves(board):
    board.gnss.fix(at=WARSAW)
    board.power_on()
    board.wait(seconds(10))

    board.gnss.move(heading=NORTH, speed=km_h(36))  # 10 m/s
    board.wait(minutes(1) + seconds(40))  # 1 km
    ...
```

| Call | What the receiver does from now on |
|---|---|
| `gnss.fix(at=position, *, hdop=0.9, satellites=None, systems=None)` | Has a fix at `position`, standing still, of that HDOP with that many satellites in use, 8 unless given; or, with `systems`, with that many of each satellite system ([several satellite systems](#several-satellite-systems)) |
| `gnss.move(*, heading, speed)` | Moves from where it is now, on the great circle that leaves on `heading`, at `speed`: a `Heading` and a `Speed` of 0 or more. It needs a position, from a `fix` before; it moves with or without a fix |
| `gnss.stand_still()` | Stands where it is |
| `gnss.degrade(*, hdop=None, satellites=None, systems=None)` | Keeps its fix with another HDOP, another number of satellites or other `systems`: worse, or better. It needs a fix, and one with `systems` takes no `satellites` |
| `gnss.lose_fix()` | Has no fix, until the next `fix`; it goes on moving as it did |
| `gnss.go_silent()` | Sends nothing, until `resume` |
| `gnss.resume()` | Sends again, from the epoch at this instant on, if one falls here, or else from the next |
| `gnss.refuse(cls, id)` | Answers each CASIC frame of class `cls` and id `id`, whole numbers from 0 to 255, with ACK-NAK instead of ACK-ACK ([what it hears](#what-it-hears)) |
| `gnss.answer_after(duration)` | Answers each CASIC frame `duration` after its last byte reached the receiver, a `Duration` of 0 or more: `ms(1.5)`, as an L76K, until the test says otherwise |
| `gnss.position` | Where it is now, fix or not, a `Position`; `None` until its first fix. Reading it changes nothing and makes no receiver: before any other call it raises `SourceError` |
| `gnss.casic_frames` | Each CASIC frame it heard, a `CasicFrame`, in the order it heard them: a live, read-only view, which a reference kept goes on filling. Reading it makes no receiver either |

`hdop` is a number from 0.01 to 99.99, which the GGA writes to two decimals; `satellites` a whole
number from 1 to 99. Until its first `fix`, as after a `lose_fix`, the receiver talks but has no
fix, as one does after a cold start. A `fix` puts the receiver at `at` and stops it: to get the fix
back where a moving receiver is, and keep it moving, say `gnss.fix(at=gnss.position)` and
`gnss.move(...)` again. Each `fix` says all there is to say of it: one without `hdop`,
`satellites` or `systems` has 0.9, 8 and none, whatever the fix before it had. So a receiver of
[several satellite systems](#several-satellite-systems) needs its `systems` in that `fix` too,
`gnss.fix(at=gnss.position, systems=...)`: without them it comes back as the GPS-only one, with the
talker `GP` and no GSA.

### Several satellite systems

Without `systems` the receiver is a GPS-only one. With them it is one that says which satellite
systems it uses, and how many satellites of each are in its solution:

```python
def test_counts_the_satellites_of_each_system(board):
    board.gnss.fix(at=WARSAW, systems={"gps": 9, "glonass": 0})
    board.power_on()
    board.wait(seconds(10))

    # The firmware has asked its receiver for BeiDou by now, and the receiver finds it.
    board.gnss.degrade(systems={"gps": 9, "glonass": 0, "beidou": 7})
    board.wait(seconds(2))
    ...
```

- `systems` maps a system's name, `gps`, `glonass`, `galileo`, `beidou` or `qzss`, to how many of
  its satellites are in use: a whole number from 0 to 12, the most one GSA sentence holds, and to 10
  for `qzss`, which has no more satellite numbers. At least one system must have a satellite. The
  GGA's number of satellites is their sum, so `satellites` cannot be given too.
- A system with 0 is one that is switched on and has no satellite in use: it has its GSA, an empty
  one. A system left out is off.
- `degrade(systems=...)` replaces all of them and keeps the position and the motion; it gives
  `systems` to a fix that had none, too. The receiver does not change them by itself when the
  firmware configures it ([what it hears](#what-it-hears)): the test does.
- After `lose_fix()` the systems stay, without satellites in use, until the next `fix`, which has
  only those it names. To have a receiver of several systems without a fix from power-on, call `fix`
  with `systems` and then `lose_fix()` before `board.power_on()`.

### What it sends

One epoch a second, at every whole second of the world's time, the first one at least a second after
power-on: an RMC, then a GGA, with the same UTC time, NMEA 0183 with the talker `GP` unless the fix
has `systems`, each sentence `$…*hh` and CR LF, at the route's baud. With the default world's time,
which starts on a whole second, the epochs are at 1 s, 2 s, 3 s of the board's time. A fix at Warsaw
at 1 s, on 1 January 2026:

```
$GPRMC,120001.00,A,5213.78062,N,02100.73398,E,0.00,,010126,,,A*4D
$GPGGA,120001.00,5213.78062,N,02100.73398,E,1,08,0.90,0.0,M,0.0,M,,*64
```

and without a fix:

```
$GPRMC,120001.00,V,,,,,,,010126,,,N*7B
$GPGGA,120001.00,,,,,0,00,99.99,,,,,,*64
```

With `systems` the sentences are those of NMEA 0183 4.11, and a GSA for each system follows the
GGA, in the mapping's order. With `systems={"gps": 9, "glonass": 5, "beidou": 7}`:

```
$GNRMC,120001.00,A,5213.78062,N,02100.73398,E,0.00,,010126,,,A,V*29
$GNGGA,120001.00,5213.78062,N,02100.73398,E,1,21,0.90,0.0,M,0.0,M,,*71
$GNGSA,A,3,01,02,03,04,05,06,07,08,09,,,,1.62,0.90,1.35,1*0B
$GNGSA,A,3,65,66,67,68,69,,,,,,,,1.62,0.90,1.35,2*0A
$GNGSA,A,3,01,02,03,04,05,06,07,,,,,,1.62,0.90,1.35,4*0F
```

and after `lose_fix()`:

```
$GNRMC,120001.00,V,,,,,,,010126,,,N,V*1F
$GNGGA,120001.00,,,,,0,00,99.99,,,,,,*7A
$GNGSA,A,1,,,,,,,,,,,,,99.99,99.99,99.99,1*33
$GNGSA,A,1,,,,,,,,,,,,,99.99,99.99,99.99,2*30
$GNGSA,A,1,,,,,,,,,,,,,99.99,99.99,99.99,4*36
```

- Positions are in degrees and minutes to five decimals of a minute, under 2 cm.
- The RMC's speed over ground is in knots, two decimals; its course is the heading along the
  great circle where the receiver is now, to 0.1°, and empty while it stands. Heading east from
  52° N, the course is 91.2° after 100 km, as the great circle turns towards the equator.
- The GGA has fix quality 1 and the HDOP to two decimals with a fix; quality 0, `00` satellites
  and an HDOP of `99.99` without one. Its altitude and geoid separation are `0.0`: the model has
  no altitude.
- With `systems` the talker is `GN` when more than one system is named, one with 0 satellites
  included, and the system's own when there is one:

  | System | Talker alone | System ID | Satellite numbers |
  |---|---|---|---|
  | `gps` | `GP` | 1 | from 01 |
  | `glonass` | `GL` | 2 | from 65 |
  | `galileo` | `GA` | 3 | from 01 |
  | `beidou` | `GB` | 4 | from 01 |
  | `qzss` | `GQ` | 5 | from 01 |

  Receivers that follow an older NMEA 0183, or their own, differ: an L76K alone on BeiDou talks as
  `BD`, and numbers QZSS satellites from 193.
- A GSA has mode `A`, the fix type, 3 with a fix and 1 without, 12 places for satellite numbers, the
  system's lowest ones, then PDOP, HDOP and VDOP, which are the whole solution's and so the same in
  each GSA, and the system ID. The model has no 2D fix, type 2: the type is 3 however few satellites
  are in use. The test gives the HDOP; VDOP is 1.5 times it and PDOP the root of the sum of their
  squares, neither more than `99.99`. The RMC ends with the navigational status `V`, not given,
  which the sentence has since NMEA 0183 4.10.
- The longest epoch below 1000 knots, of five systems with as many satellites as each can have, is
  500 bytes, 521 ms at 9600 baud. At 4800 baud an epoch of more than 480 bytes does not fit into its
  second, and the epochs after it fall behind.
- Times and dates come from the world's time: `board.power_on(utc=datetime(...))`, a `datetime`
  with a timezone, `2026-01-01T12:00:00Z` unless given, plus the board's time. A power-on at
  12:00:00.25 has its first epoch at 1.75 s of the board's time, at 12:00:02.
- A change at an epoch's instant is in that epoch: a test that waits 25 s and then calls
  `gnss.fix(...)` has the fix in the epoch at 25 s.
- While silent, the receiver skips its epochs; it does not catch up when it resumes.
- The receiver is on the board's supply. While the board is off (`board.power_off()`) it sends
  nothing, as if silent, and from `board.power_on()` it sends again, from the epoch at that instant
  on, with the fix, the motion and the silence the test gave it: there is no time to a first fix.
  `go_silent` and `resume` and the supply are apart, so a receiver the test silenced stays silent
  when the power comes back. `board.reset()` does not touch it
  ([resets and power cycles](pytest-plugin-user.md#resets-and-power-cycles)).
- It answers the CASIC frames the firmware sends it ([what it hears](#what-it-hears)), and nothing
  else: an NMEA command, as `$PCAS03`, gets no answer. It does not act on what it hears either: its
  output stays what the test made it, one epoch a second, whatever the firmware asks for. A test
  whose firmware switches a satellite system on or off calls `gnss.degrade(systems=...)`. One whose
  firmware needs another configuration to take effect (another sentence set, another rate), or that
  depends on what a real receiver's full output does to the line, writes its own `Model` on
  `uart.gnss` ([a model of the test's](#a-model-of-the-tests-in-durations)), dated with
  `board.utc_at(...)` ([a model that dates what it sends](#a-model-that-dates-what-it-sends)), and
  for another line rate sending at the rate it was told ([a model that changes its line
  rate](#a-model-that-changes-its-line-rate)).

### What it hears

An L76K, the receiver on `uart.gnss` of the `lilygo-t-a7670g-r2` profile, takes CASIC binary
frames as well as NMEA: a firmware writes assistance data (AID-INI, with time and position, and
ephemerides) or configuration to it one frame at a time, and waits for each frame's answer. The
receiver answers each CASIC frame the firmware sends it, as an L76K did
([stage 0 findings](../stage0-findings.md#casic-answers-of-an-l76k)):

- ACK-ACK, class `0x05`, id `0x01`, for a frame of any class and id;
- ACK-NAK, class `0x05`, id `0x00`, for one whose checksum does not hold, and for one whose class
  and id the test refused with `gnss.refuse(cls, id)`.

The answer carries the frame's class and id, then two zero bytes, and starts `answer_after` after
the frame's last byte reached the receiver: `ms(1.5)` unless the test says otherwise with
`gnss.answer_after(...)`, as the L76K started its answers 1.53 to 1.59 ms after the frame at 9600
baud. The answer's first byte is in the firmware's UART a character later, 1.04 ms at 9600 baud,
2.54 ms after the frame, as the L76K's first bytes came 2.58 to 2.63 ms after it. The firmware
writes a frame into its UART's FIFO at about one instant, and the bytes leave at the route's baud,
one after another, after those it wrote before: at the profile's 9600 baud an AID-INI frame, 66
bytes, takes 68.75 ms on the line, so its answer starts 70.25 ms after the write, and its first
byte is in at 71.29 ms. The
answer goes out after the bytes the receiver was sending, so it never splits an epoch's sentences;
the L76K, too, held its answers until the end of the epoch it was sending. A firmware that sends
AID-INI again when the receiver refuses it, up to three times:

```python
from esp32tl.units import seconds

AID_INI = (0x0B, 0x01)


def test_retries_assistance_the_receiver_refuses(board):
    board.gnss.refuse(*AID_INI)
    board.power_on()
    board.wait(seconds(5))
    frames = [f for f in board.gnss.casic_frames if (f.cls, f.id) == AID_INI]
    assert [f.answer for f in frames] == ["nak", "nak", "nak"]
```

- `gnss.casic_frames` holds a `CasicFrame(at, cls, id, payload, answer)` for each frame, once its
  last byte has reached the receiver: `at`, a `Duration`, the board's time it did; `payload`, its
  bytes; `answer`, `"ack"`, `"nak"` or `None`, no answer. While the receiver talks, a test that
  waits for a frame sees it in the turn at `at`; silent, the board does not stop there for it, and
  the frame is there from the next turn that comes. `answer` is what the receiver chose when the
  firmware wrote the frame, not what it sent: an answer still to come when the receiver goes silent
  or loses its supply is never sent, and the frame keeps it. What did go out is in the route's tap,
  `gnss.tap(path)`.
- The receiver only answers: it acts on no frame. A CFG frame that sets the rate or the sentences,
  or turns the receiver off, changes nothing in what it sends; an assistance frame gives no fix.
  A test whose firmware switches a satellite system on or off calls `gnss.degrade(systems=...)`
  ([several satellite systems](#several-satellite-systems)); one whose firmware needs another
  configuration to take effect writes its own model, as [what it sends](#what-it-sends) says.
- A frame is `0xBA 0xCE`, the payload's length in two little-endian bytes, the class, the id, the
  payload and a 4-byte checksum. Whatever lies between frames, NMEA and noise, the receiver drops,
  and a header that says more than 2047 bytes of payload is noise too. A frame with a bad checksum
  takes as many bytes as its header says, the frames among them included: noise that looks like a
  header, `0xBA 0xCE` and a length, takes up to 2057 bytes, which get one ACK-NAK, and their frames
  none.
- Where the model and the L76K part: the L76K answers a query, as the CFG-PRT query `BA CE 00 00 06
  00 00 00 06 00`, with the data it asks for, two CFG-PRT frames, and then ACK-ACK; the model sends
  the ACK-ACK alone. And the L76K answered ACK-NAK to a class and id the specification does not
  define, CFG `0x06 0x7F`; the model answers ACK-ACK to every frame with a good checksum, of any
  class and id. A test whose firmware sends one the receiver does not know says so with
  `gnss.refuse(cls, id)`.
- `refuse` and `answer_after` hold from the board's current instant, for each frame the firmware
  finishes writing after it, and can come before power-on or after.
- Silent, after `go_silent`, the receiver sends nothing, answers included, even one due to a frame
  heard before: it hears the frames and records them with no answer, a frame still on the line
  when it went silent too, and one the firmware was writing, or began to write, while it was
  silent, though it ends once the receiver talks again. Without the board's supply it hears nothing, and what it had heard of a
  frame when the power went, a frame still on the line and the answers not sent yet are lost: a
  firmware that boots again gets no answer meant for the one before.
- Each answer makes the board stop soon after every write to the receiver, NMEA included, so that
  the answer can go in on time: a firmware that writes to the receiver often runs a little slower
  on the host.

## When the test gets it wrong

| Message | Exception | When |
|---|---|---|
| `uart.gnss: the board is on already: give an interface its source before board.power_on()` | `SourceError` | The first model call comes after `board.power_on()`; `the board has been on` once `board.power_off()` has switched it off again |
| `uart.gnss replays a recording: it has no receiver to describe; one source per test` | `SourceError` | A model call after `gnss.replay` |
| `uart.gnss has its source already: one per test` | `SourceError` | `gnss.replay` after a model call |
| `uart.gnss has no receiver: give it one with gnss.fix(at=...)` | `SourceError` | `gnss.position` or `gnss.casic_frames` before any model call |
| `gnss.move: the receiver has no position to move from: give it a fix first, with gnss.fix(at=...)` | `ModelError` | `move` before any `fix` |
| `gnss.degrade: the receiver has no fix to degrade: give it one first, with gnss.fix(at=...)` | `ModelError` | `degrade` without a fix |
| `gnss.move: speed is -1 m/s, less than 0` | `ModelError` | A negative speed |
| `gnss.fix: hdop is 0, not from 0.01 to 99.99` | `ModelError` | An HDOP out of range, also from `degrade` |
| `gnss.degrade: satellites is 0, not from 1 to 99: a fix has some` | `ModelError` | A number of satellites out of range, also from `fix` |
| `gnss.fix: systems has 'GPS'; the systems are gps, glonass, galileo, beidou, qzss` | `ModelError` | A system the receiver does not know, also from `degrade`, as the four below are |
| `gnss.fix: systems has 13 for gps, not from 0 to 12`, `gnss.fix: systems has 11 for qzss, not from 0 to 10` | `ModelError` | More satellites of a system than a GSA holds, or than it has numbers for, or fewer than 0 |
| `gnss.fix: systems has no satellite in use: a fix has some` | `ModelError` | No system named, or each with 0 satellites |
| `gnss.fix: systems has 4.0 for gps, not a whole number`, `gnss.fix: systems is ['gps'], not a mapping, as {'gps': 9}` | `TypeError` | A count that is not an `int`, or `systems` that is not a mapping |
| `gnss.fix: give it satellites= or systems=, not both` | `TypeError` | Both: the satellites are the sum of the systems' |
| `gnss.degrade: the fix has systems, and its satellites are theirs: give it systems=, not satellites=` | `ModelError` | `degrade(satellites=...)` on a fix with `systems` |
| `gnss.move: heading is 90, not a Heading, as NORTH`, `gnss.move: speed is 10, not a Speed, as km_h(50)`, `gnss.fix: at is (52, 21), not a Position` | `TypeError` | A plain number or tuple where a unit belongs |
| `gnss.degrade: give it hdop=, satellites= or systems=` | `TypeError` | `degrade()` with none of them |
| `gnss.refuse: cls is 256, not from 0 to 255`, `gnss.refuse: id is True, not a whole number` | `ModelError`, `TypeError` | A class or an id that is not a byte |
| `gnss.answer_after: 10 is not a Duration, as ms(1.5)`, `gnss.answer_after: -0.001 s is less than 0` | `TypeError`, `ModelError` | A plain number, or a negative `Duration` |
| `esp32sim: the test set up the model of uart.gnss and never called board.power_on(): it ran no firmware` | error at teardown | A test that described a receiver and never powered on |

`ModelError` is a `ValueError` and `SourceError` an `Exception`, both from `esp32tl`. A call that is refused changes nothing. A backend that cannot give a model
skips the test at the first model call, as for a replay
([board profiles](board-profiles-user.md#when-a-backend-cannot-give-it)); `esp32sim` gives it.

## See also

- [Models and units: how they work](models-technical.md)
- [pytest plugin](pytest-plugin-user.md): `board.wait`, `console.line`, the `gnss` fixture
- [Replay](replay-user.md): a recorded receiver instead of a described one
- [Validation firmware](validation-firmware-user.md): `nmea_reader`, which the model is tested on
