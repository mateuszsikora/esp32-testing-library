# Models and units: how they work

The units are `esp32tl/units.py`; the GNSS receiver model is `esp32tl/sources/model/gnss.py`, the
first of `esp32tl/sources/model/`, whose `__init__.py` holds `Model`, the base of a model of the
test's in `Duration`s, the bases `ReactiveModel` and `IdleFramedModel` built on it, and its adapter
to nanoseconds ([interfaces](#interfaces)). The `gnss`
fixture's side, `Gnss` in `esp32tl/interfaces/gnss.py`, is in
[pytest-plugin-technical.md](pytest-plugin-technical.md#data-flow); the backend that gives the
receiver its clock in
[esp32sim-backend-technical.md](esp32sim-backend-technical.md#data-flow). What the user sees is in
[models-user.md](models-user.md).

## Data flow

1. **The receiver is made** by `Gnss._tell` at the first model call, after the backend's
   `asked("uart.gnss", "model")` has let it through:
   `GnssReceiver(now, world, baud=wire.baud)`, where `now` returns `HeldClock.now`, the block
   point of the turn the link was last held at (0 before power-on), `world` returns
   `Esp32Sim._utc`, the world's time at power-on, and `baud` is the route's rate, which times the
   firmware's bytes on the line (step 6). The call is made on it, and only when the call returns
   does it become the `Uart`'s `source`, of kind `model`: a refused first call leaves the route
   without a source. Reading `Gnss.position`, `Gnss.casic_frames` or `Gnss.receiver()` makes no
   receiver.
2. **The test tells it** something: each call checks its arguments, then, under the receiver's lock,
   replaces its `State` with one whose `since` is `now()`, whose `position` and `heading` are where
   it is and which way it goes at that instant (`State.at(now)`, `State.course(now)`), and which
   carries the change. A refused call raises before it replaces anything, and the route keeps the
   source it had. The test calls it while the link is held in a turn, or before power-on, so the
   link never polls the receiver in the middle of a change; the lock is there all the same.
3. **The link polls it** in every turn, after the hold has returned (`BoardLink._turn`): so a
   change the test made in the turn at `now` is in what `poll(now)` sends. `poll` computes the
   first epoch on its first call, once the run has started and `world()` is known: the first
   whole second of the world's time at least `FIRST_EPOCH`, 1 s, after power-on, from the
   microseconds of the world's time at power-on. It then takes every epoch due by `now`, in
   order, advancing `_next` by `PERIOD`, 1 s, and sends each one at its own time, `(t, epoch(t))`,
   when the receiver talks. `sent` counts the epochs sent.
4. **`quiet_until()`** returns the next epoch's time while the receiver talks, so the runner stops
   there and the epoch goes in at its time; `None` while it is silent. A silent receiver bounds no
   turn, and the run may go past several epoch times to the test's next turn without the link
   polling it; the test can resume it only in a held turn, before the link polls, and `resume`
   moves `_next` to the first epoch at or after `now`, so the epochs of the silence stay unsent
   and one at `now` goes. A talking receiver bounds every turn by its next epoch, so a runner that
   ran past it would make the link fail with `sent past its quiet_until`, not lose the epoch.
5. **`epoch(t)`** formats an RMC, a GGA and, when `State.systems` is not `None`, a GSA for each
   system (`gsa`) from the state at `t`: `State.at(t)` moves the position by
   `speed * Duration(t - since)` along the great circle (`Position.moved`), and
   `State.course(t)` is the azimuth at that point of the great circle that left `position` on
   `heading`, `atan2(sin θ cos φ, cos d cos φ cos θ − sin φ sin d)`, with `d` the angle travelled,
   `φ` the starting latitude and `θ` the starting heading. The UTC time is `world() +
   timedelta(microseconds=t // 1000)`. `fix` and `degrade` check `systems` in `_in_use`, which
   copies the mapping into a tuple of names and counts and sets `State.satellites` to their sum,
   the GGA's; `lose_fix` keeps the names with counts of 0.
6. **`receive(t, data)`** finds CASIC frames in what the firmware sends, and returns nothing:
   the answers go out from `poll`. `t` is the instant the firmware wrote the piece's first byte
   into its UART's FIFO (protocol 5.2), and the bytes reach the receiver one character time
   apart, 10 bits at `baud`, the route's (`Gnss` passes `wire.baud`): the piece starts on the line
   at `max(t, _line_free)`, after what was written before, and `_line_free` moves past it,
   `_char_ns` rounding down as the runner's `char_ns` does. The bytes come cut anywhere, so it
   appends them to `_heard` and takes out of it each frame complete there (`_frames_heard`): it
   drops what comes before `CASIC_HEADER`, waits for the 6 bytes of the header, the length, the
   class and the id, drops the first byte of a header whose length is more than
   `CASIC_MAX_PAYLOAD` and searches again, and waits for the payload and the 4 bytes of the
   checksum. A frame whose checksum does not hold takes all its bytes out, whatever they hold.
   What it drops, NMEA `$PCAS` commands and noise included, it never sees again; a last `0xBA`
   stays, since it may start a header. Each frame's `at` is the instant its last byte arrives,
   the piece's start plus its offset in the piece in character times. It goes into `_arriving` as
   a `CasicFrame` with its answer, chosen from the state as `receive` finds it, the one the last
   held turn left: none while `talking` is false; else ACK-NAK for a checksum that does not hold
   or a `(cls, id)` in `_refused`, ACK-ACK for any other. The answer,
   `casic(ACK, ACK_ACK or ACK_NAK, bytes((cls, id, 0, 0)))`, goes into `_answers` at
   `at + _answer_after + _char_ns(1, baud)`: `_answer_after` is when the answer starts on the
   line, as the L76K was measured, and an output's time is when its first byte is complete in the
   RX FIFO (protocol 5.10), a character later; do not take that character off `ACK_AFTER` again.
   Without the supply, `receive` returns at once: the receiver hears
   nothing.
   **`arrive(now)`**, which `Uart.arrive` calls at the start of every turn, before the test's
   hold (the receiver is `Arriving`, `esp32tl/interfaces/uart.py`), moves the frames of
   `_arriving` whose `at` has come into `_frames`, which `casic_frames` views: the test holding
   the turn at `at`, which `quiet_until` asks for, sees the frame. **`poll(now)`** does the same,
   for a frame `receive` found in this turn whose `at` has passed already, and sends the answers
   due, with the epochs, in time order. Each answer is
   its own output: the runner queues it on the RX line behind what it queued before (protocol §8),
   so it never splits an epoch's sentences. **`quiet_until()`** is the earliest of the next epoch,
   the next `at` in `_arriving` and the next answer, while the receiver talks and has its supply: a
   frame heard silent goes into `_frames` in whichever turn comes next.
   **`latency()`** is `_answer_after` then, `None` else: a receiver that answers makes the link
   take a turn no later than that after every transmission to it, NMEA included, and since `at`
   is no earlier than `t`, no answer is stamped before the turn that receives its frame.
   `refuse` and `answer_after` change `_refused` and `_answer_after` under the lock, in a held
   turn, before the `Wait` that carries the new latency: so bytes the firmware writes after that
   `Wait` are answered with the new ones. `go_silent` empties `_answers` and takes the answer off
   each frame of `_arriving` whose `at` is after `now`; a frame heard by then keeps the answer it
   was given, which never goes out. `_silenced` says that part of the frame at the start of
   `_heard` came while the receiver was silent: `go_silent` sets it when `_heard` holds bytes, and
   `receive` when bytes are left there while silent; the frame that begins there gets no answer
   when it ends, and `_silenced` holds only while those bytes stay. `supply(False)` clears it.
7. **`supply(on)`** is the board's supply, which the backend hands every UART's source that has
   the method (`Supplied`, `esp32tl/interfaces/uart.py`) at `board.power_off()` and at the
   `power_on()` after it. `_supplied` is apart from the state's `talking`: `poll` sends an epoch
   only with both, and `quiet_until` is `None` without either. When the supply comes back,
   `_next` moves to the first epoch at or after `now`, as `resume` does, so the epochs of the
   power cut stay unsent. The state, fix and motion included, is as the test left it. When it
   goes, the frames of `_arriving` whose `at` has come go into `_frames`, and then `_heard`,
   the rest of `_arriving` and `_answers` are emptied and `_line_free` is 0: what the receiver
   had heard of a frame, a frame still on the line and the answers not sent are lost with its
   power, so a firmware that boots again gets none meant for the boot before. The runner does not
   drop what is queued on an RX line at a power cut (`Session::power_off`), so an answer handed
   to it before could reach the next boot.

## Schema

The sentences, field by field, `sentence(body)` adding `$`, `*`, the XOR of the body's characters in
two upper-case hex digits, and CR LF; a sentence longer than `SENTENCE_MAX`, 82 characters, CR LF
included, raises `ModelError`. The talker, `GP` below, is `TALKER`, `GP`, while `State.systems` is
`None`; with systems it is `COMBINED`, `GN`, for more than one, and `System.talker` for one.

RMC with a fix: `GPRMC`, `hhmmss.cc`, `A`, latitude, `N`/`S`, longitude, `E`/`W`, speed over
ground in knots (`.2f`), course over ground in degrees (`.1f`, rounded and then taken modulo 360,
so 359.96 is `0.0`; empty while the speed is 0), `ddmmyy`, two empty magnetic-variation fields,
mode `A`. Without a fix: `GPRMC`, the time, `V`, six empty fields, the date, two empty fields,
mode `N`. With systems, either ends in one more field, the navigational status `V`.

GGA with a fix: `GPGGA`, the time, latitude, `N`/`S`, longitude, `E`/`W`, quality `1`, the
satellites (`02d`), the HDOP (`.2f`), altitude `0.0`, `M`, geoid separation `0.0`, `M`, two empty
DGPS fields. Without a fix: the time, four empty fields, quality `0`, `00`, `99.99`
(`NO_FIX_HDOP`), six empty fields.

GSA, with systems only, one for each in the order the test named them: `GNGSA`, mode `A`, fix type
`3` with a fix, whatever the number of satellites, and `1` without, 12 satellite numbers
(`GSA_SLOTS`), `System.first` and those after it, `02d`, for as many as the system has in use, the
rest empty, then PDOP, HDOP and VDOP (`.2f`), and the system ID. VDOP is `VDOP_PER_HDOP`, 1.5, times
the HDOP, PDOP the root of the sum of their squares, both from the HDOP before it is rounded, and
each at most 99.99. Without a fix the HDOP is 99.99, and so are all three. `SYSTEMS` holds the
talker, the system ID and the satellite numbers of each name, those of NMEA 0183 4.11
([where they come from](../decisions/harness.md#a-gnss-fix-names-its-satellite-systems-and-each-has-a-gsa-of-nmea-0183-411)).

A CASIC frame, as ZKW's CASIC protocol specification (V4.2.0.3, 2.2) and Quectel's L76K GNSS
protocol specification (V1.1, 3.1) give it: `0xBA 0xCE`, the payload's length (`U2`, little-endian,
the payload only), the class, the id, the payload, a multiple of 4 bytes, and the checksum (`U4`,
little-endian). Both specifications compute the checksum as

```c
ckSum = (id << 24) + (class << 16) + len;
for (i = 0; i < (len / 4); i++) { ckSum = ckSum + payload[i]; }
```

with `payload[i]` the payload's `i`-th little-endian 32-bit word, modulo 2³²: `casic_checksum`
does the same, and so counts the bytes past the last whole word of a payload that is not a
multiple of 4 only in `len`. ZKW's specification bounds the payload at "<2k bytes",
`CASIC_MAX_PAYLOAD`, 2047. ACK-ACK (`0x05 0x01`) and ACK-NAK (`0x05 0x00`) carry 4 bytes: the
answered frame's class and id, `U1` each, and a reserved `U2`, which the model sends as 0. Quectel's
specification, 3.2.2, has the CFG-PRT query `BA CE 00 00 06 00 00 00 06 00` answered with
`BA CE 04 00 05 01 06 00 00 00 0A 00 05 01`, which
`test_casic_frames_and_answers_are_those_of_quectel_s_specification` checks with three of that
section's frames.

`angle(degrees, digits, positive, negative)` writes a latitude (`digits` 2) or a longitude (3):
`round(abs(degrees) * 60 * 100_000)` units of 10⁻⁵ minute, split into whole degrees, minutes and
five decimals, so a value that rounds up to 60 minutes carries into the next degree, then the
hemisphere's letter, `negative` for a value below 0.

## Interfaces

| Name | What |
|---|---|
| `Duration(ns)` | `esp32tl/units.py`: frozen dataclass, `ns` an `int` (`TypeError` otherwise, a `Duration` checked first, with a message of its own); `+`, `-` with a `Duration`; `*`, `/` by a number (rounded to the nanosecond); `/` by a `Duration` is a `float`; `-d`, `abs`, ordering; `seconds`; `str` `12.5 s`, `repr` `seconds(12.5)` |
| `Speed(m_s)`, `Distance(m)` | Frozen dataclasses of a finite number; `+`, `-`, `*` and `/` by a number, ordering, `-`, `abs`; `Speed * Duration` is a `Distance`, `Distance / Duration` a `Speed`, `Distance / Speed` a `Duration` (`ZeroDivisionError` for 0), `Speed / Speed` and `Distance / Distance` a `float`; `km_h`, `mph`, `knots`; `km`, `miles`, `feet`; `str` `10 m/s`, `1000 m`, `repr` `m_s(10)`, `m(1000)` |
| `Heading(degrees)` | Frozen dataclass, `degrees` taken modulo 360, a result of 360.0 (`Heading(-1e-20)`) made 0; `str` `east` or `30°`, `repr` `EAST` or `Heading(30)`; `COMPASS` names the eight constants |
| `Position(lat, lon)` | Frozen dataclass, `ValueError` outside −90…90 and −180…180; `moved(heading, distance)` (longitude from −180 up to 180), `distance_to(other)`, `bearing_to(other)`; `str` `52.229677° N, 21.012233° E` |
| `about(value, *, within)` | `__eq__` true for the same kind within the tolerance, a `Position` within a `Distance`; false for any other kind; unhashable; `repr` `about(m(1000), within=m(15))` |
| `Rate(bit_s)` | Frozen dataclass of a finite number above 0 (`Rate: 0 bit/s is not above 0`, a `ValueError`); ordering; `kbit_s`, `mbit_s`; `str` `512 kbit/s`, `repr` `kbit_s(512)`. `esp32tl/net/__init__.py` is what reads it |
| `ms`, `seconds`, `minutes`, `hours`, `m_s`, `km_h`, `mph`, `knots`, `m`, `km`, `miles`, `feet`, `kbit_s`, `mbit_s` | Constructors; an `int` duration is scaled exactly, a `float` one rounded to the nanosecond. The four of a `Duration` refuse a `Duration` before `number` sees it, in `_duration` |
| `number(value, what)` | A finite `int` or `float`, not a `bool`: `TypeError` `{what}: {value!r} is not a number`, `ValueError` `{what}: {value!r} is not a finite number` |
| `shown(value)` | A number with up to six decimals, without trailing zeros, as the `str` and `repr` above write it |
| `NS_PER_S`, `EARTH_RADIUS_M`, `M_PER_MILE`, `M_PER_FOOT`, `M_PER_NAUTICAL_MILE` | `1_000_000_000`; 6371008.8, IUGG's mean radius R1; 1609.344; 0.3048; 1852 |
| `GnssReceiver(now, world, *, baud)` | `esp32tl/sources/model/gnss.py`: the test's `fix`, `move`, `stand_still`, `degrade`, `lose_fix`, `go_silent`, `resume`, `refuse`, `answer_after`, `position`, `casic_frames`; the link's `receive`, `arrive`, `poll`, `quiet_until`, `latency`, `supply`; `epoch(t)`; `sent` |
| `CasicFrame` | Frozen dataclass: `at` (a `Duration`), `cls`, `id`, `payload` (`bytes`), `answer`, `"ack"`, `"nak"` or `None` (`CasicAnswer`) |
| `CASIC_HEADER`, `CASIC_HEAD`, `CASIC_CHECKSUM`, `CASIC_MAX_PAYLOAD` | `b"\xba\xce"`; 6, the header, the length, the class and the id; 4; 2047 |
| `ACK`, `ACK_ACK`, `ACK_NAK`, `ACK_AFTER` | `0x05`, `0x01`, `0x00`: the class and ids of the answers; `ms(1.5)`, `answer_after`'s default |
| `casic_checksum(cls, id, payload)`, `casic(cls, id, payload)` | The checksum below, and the whole frame with it |
| `State` | Frozen dataclass: `since`, `position`, `heading`, `speed`, `fixed`, `hdop`, `satellites`, `systems` (a tuple of names and counts, or `None`), `talking`; `at(t)`, `course(t)`, `travelled(t)`. The first is `State(0, None, NORTH, m_s(0), False, 99.99, 0, None, True)` |
| `FIRST_EPOCH`, `PERIOD` | `seconds(1)` each |
| `HDOP`, `SATELLITES`, `NO_FIX_HDOP`, `MIN_HDOP`, `SENTENCE_MAX`, `TALKER` | `0.9`, `8`: a `fix`'s defaults; `99.99`; `0.01`, the lowest HDOP the GGA's two decimals say; `82`; `"GP"` |
| `System(talker, id, first, last)`, `SYSTEMS` | A frozen dataclass, and the one of each name `systems` takes: `gps` `("GP", 1, 1, 32)`, `glonass` `("GL", 2, 65, 96)`, `galileo` `("GA", 3, 1, 36)`, `beidou` `("GB", 4, 1, 63)`, `qzss` `("GQ", 5, 1, 10)` |
| `COMBINED`, `GSA_SLOTS`, `VDOP_PER_HDOP` | `"GN"`; 12; 1.5 |
| `gsa(talker, state, name, count)` | The body of a system's GSA |
| `sentence(body)`, `angle(degrees, digits, positive, negative)` | The sentence and coordinate formatting above |
| `ModelError` | A `ValueError`: what the receiver cannot be told |
| `Model` | `esp32tl/sources/model/__init__.py`: an `ABC`, the base of a model of the test's in `Duration`s, whose `receive(at, data)`, `poll(now)`, `quiet_until()` and `latency()` are abstract methods: a subclass without one of them raises Python's `TypeError` when it is made |
| `ReactiveModel` | A `Model` whose `poll` returns `()`, `quiet_until()` `None`, and `latency()` the instance's `answer_after`; `receive` stays abstract. Without `answer_after`, `latency()` raises `TypeError: {class} has no answer_after: set it to the shortest time it takes to answer, as ms(1)` (`_attribute`), which the link reports as the model's |
| `IdleFramedModel` | A `Model` with an abstract `on_frame(at, frame)` and the instance's `gap`. `receive(at, data)` sets `_first` to `at` when `_frame` is empty, appends `data` to `_frame`, sets `_last` to `at` and returns `()`; `quiet_until()` is `_last + gap` while `_frame` holds bytes, `None` otherwise; `poll(now)`, once `now` is at or after that, copies `_first` and `_last` to the public `frame_first_at` and `frame_last_at`, empties `_frame` and returns `on_frame(now, frame)`, so the two hold the frame's values while `on_frame` runs and until the next frame ends; `latency()` is `gap`; `drop()` empties `_frame` and sets `_first` and `_last` to `None`. `_frame`, `_first` and `_last` have class defaults, `b""`, `None` and `None`, so a subclass's `__init__` need not call the base's; `frame_first_at` and `frame_last_at` are annotated `Duration` with no default, absent before the first frame. `on_frame`'s signature is unchanged, so a subclass written for it before the two attributes existed needs no change. Without `gap`, `latency()` and every method that needs the frame's end raise `TypeError: {class} has no gap: set it to the silence that ends a frame, as ms(3.65)` |
| `Timed`, `TimedAtRate` | `tuple[Duration, bytes]` and `tuple[Duration, bytes, int]`: what a `Model`'s `receive` and `poll` return, declared `Iterable[Timed \| TimedAtRate]`; the second on a UART only, with its own line rate. `Output` in the same module is the union in nanoseconds, what `InNanoseconds` returns |
| `InNanoseconds(model, name, fail, *, rates=False)` | The `Model` as a source in nanoseconds: `receive(t, data)` and `poll(now)` give it `Duration(t)` and `Duration(now)` and return `(at.ns, bytes)`, or `(at.ns, bytes, baud)` for a triple; `quiet_until()` and `latency()` return `.ns` or `None`. It refuses, with `fail(message)`: an output that is not a `Duration` and `bytes`, `{name}.{method} returned {value!r:.80}, not a (Duration, bytes) pair`, and with `rates` (a UART's) `… not a (Duration, bytes) pair or a (Duration, bytes, baud) triple`, `baud` a positive `int` and not a `bool` (`is_baud` of `esp32tl/link/boardlink.py`); a triple without `rates`, as an `SppPeer`'s, with the first message; a `quiet_until` that is not a `Duration`, `{name}.quiet_until returned {bound!r}, not a Duration`; a `latency` that is not one, `{name} declares a latency of {bound!r}, not a Duration`, or is below 0, `{name} declares a latency of {bound}`. What the model raises goes through |
| `in_nanoseconds(model, name, fail, *, rates=False)` | An `InNanoseconds` of a class that has each of `OPTIONAL_METHODS` (`supply`, `chip_reset`, `transmitted`, `configured`, `frame_errors`) the model has as a callable attribute, and no other: each comes from a subclass of its own (`_Supply`, `_ChipReset`, `_Transmitted`, `_Configured`, `_FrameErrors`) that forwards the call with `Duration(t)` for `t`, and the class is made with `type()` from those it needs, once for each set of methods (`_KINDS`), named after them, as `InNanoseconds[supply,transmitted]`. `Supplied`, `RateBound`, `Configured` and `TakesFrameErrors` (`esp32tl/interfaces/uart.py`) find them with `isinstance`, and `Uart.chip_reset` its method with `callable(getattr(...))`, as for a source in nanoseconds, and a model without one is not taken for one. `Uart.model` passes the route's name, `LinkError` and `rates=True`, `SppPeer` `{name}: source` and its `_Misreturned` |

## Configuration

None: the receiver's rate and altitude are constants of the module, its talker and sentences follow
from the `systems` the test gives, and another constant is `ACK_AFTER`, `ms(1.5)`, the latency of
its answers until `answer_after`, measured on an L76K. The world's time at power-on is
`board.power_on(utc=...)`'s, `POWER_ON_UTC` in `esp32tl/backends/esp32sim.py` by default. The
built-in receiver gets it from the backend as `world`, `lambda: self._utc`; a `Model` of the test's
has no such argument, and asks the board it was given for `Board.utc_at(at)`, `_utc` plus `at` to
the microsecond, in its own calls
([esp32sim-backend-technical.md](esp32sim-backend-technical.md#data-flow)). Neither the receiver nor
the adapter `InNanoseconds` passes the world's time to a model's methods: they take board instants
only, and a model that needs the world's time keeps the board.

## Failure modes

| Message | Exception | Cause |
|---|---|---|
| `gnss.move: the receiver has no position to move from: give it a fix first, with gnss.fix(at=...)` | `ModelError` | `move` while `State.position` is `None` |
| `gnss.degrade: the receiver has no fix to degrade: give it one first, with gnss.fix(at=...)` | `ModelError` | `degrade` while `State.fixed` is false |
| `gnss.move: speed is {speed}, less than 0` | `ModelError` | A `Speed` below 0 |
| `{what}: hdop is {value!r}, not from 0.01 to 99.99` | `ModelError` | `fix` or `degrade` |
| `{what}: satellites is {value}, not from 1 to 99: a fix has some` | `ModelError` | `fix` or `degrade` |
| `{what}: satellites is {value!r}, not a whole number` | `TypeError` | Not an `int`, or a `bool` |
| `{what}: systems has {name!r}; the systems are gps, glonass, galileo, beidou, qzss` | `ModelError` | `fix` or `degrade`, as the five below, from `_in_use`: a key not in `SYSTEMS` |
| `{what}: systems has {count} for {name}, not from 0 to {most}` | `ModelError` | `most` is the smaller of `GSA_SLOTS` and how many numbers the system has: 10 for `qzss`, 12 for the others |
| `{what}: systems has {count!r} for {name}, not a whole number` | `TypeError` | Not an `int`, or a `bool` |
| `{what}: systems is {systems!r}, not a mapping, as {'gps': 9}` | `TypeError` | Not a `Mapping` |
| `{what}: systems has no satellite in use: a fix has some` | `ModelError` | An empty mapping, or every count 0 |
| `{what}: give it satellites= or systems=, not both` | `TypeError` | Both given |
| `gnss.degrade: the fix has systems, and its satellites are theirs: give it systems=, not satellites=` | `ModelError` | `degrade(satellites=...)` while `State.systems` is not `None` |
| `{what}: hdop: {value!r} is not a number`, `… is not a finite number` | `TypeError`, `ValueError` | From `number` |
| `gnss.fix: at is {at!r}, not a Position`, `gnss.move: heading is {heading!r}, not a Heading, as NORTH`, `gnss.move: speed is {speed!r}, not a Speed, as km_h(50)` | `TypeError` | A value without its unit |
| `gnss.degrade: give it hdop=, satellites= or systems=` | `TypeError` | `degrade()` |
| `gnss.refuse: {cls or id} is {value}, not from 0 to 255`, `gnss.refuse: {cls or id} is {value!r}, not a whole number` | `ModelError`, `TypeError` | `refuse`, from `_byte`; a `bool` is not a whole number |
| `gnss.answer_after: {duration!r} is not a Duration, as ms(1.5)`, `gnss.answer_after: {duration} is less than 0` | `TypeError`, `ModelError` | `answer_after` |
| `{line!r} is longer than NMEA's 82 characters` | `ModelError` | `sentence`; the model's own RMC is 74 characters at 999.99 knots, with both coordinates' longest fields, and 76 with systems |
| `Position: lat {lat!r} is not from -90 to 90 degrees`, `Position: lon {lon!r} is not from -180 to 180 degrees` | `ValueError` | `Position(...)` |
| `moved: heading is {heading!r}, not a Heading, as NORTH`, `moved: distance is {distance!r}, not a Distance, as km(1)`, `distance_to: {other!r} is not a Position`, `bearing_to: {other!r} is not a Position` | `TypeError` | |
| `about: {value!r} is not a Duration, a Speed, a Distance or a Position`, `about: the tolerance around {value!r} is a {kind}, not {within!r}`, `about: the tolerance {within!r} is less than 0` | `TypeError`, `ValueError` | |
| `Duration: {ns!r} is not a whole number of nanoseconds` | `TypeError` | `Duration(1.5)` |
| `Duration: {ns!r} is already a Duration; use it as it is`, `{unit}: {value!r} is already a Duration; use it as it is` | `TypeError` | `Duration(seconds(1))`; `ms`, `seconds`, `minutes` or `hours` of a `Duration`, as `seconds(seconds(1))`. Both from `_already_a_duration` |

The `SourceError`s of the first model call are the backend's and `Gnss`'s
([pytest-plugin-technical.md](pytest-plugin-technical.md#failure-modes)).

## Tests

- `tests/test_units.py`: the constructors and their conversions, arithmetic within a kind and
  across kinds where it is defined, kinds that do not mix, headings, positions and their bounds,
  great-circle movement and distance along a meridian and off it in the north-east and
  south-west quadrants, across the antimeridian and over a pole, and `about`. A `Duration` given to
  `Duration()` or to a duration's constructor says it is one already, while `Duration(3.5)` keeps
  its message about nanoseconds.
- `tests/test_gnss_model.py`: the receiver on a clock of the test's own. The sentences against
  NMEA worked out by hand, with and without a fix, in the southern and western hemispheres and
  across a new year; checksums checked independently; the epochs on whole seconds of the world's
  time; a move of 1 km north and its speed and course; the course along a great circle that
  turns; a course that rounds to 360; a lost fix that keeps moving and comes back; `degrade`;
  silence, and the epochs of a silence with no turn in it; a change at an instant, and at an
  epoch's instant; the board's supply, apart from silence
  (`test_without_the_board_s_supply_the_receiver_is_silent_and_comes_back_with_its_fix`); a
  move across the antimeridian and over the north pole, with its course;
  what is refused; the rounding of coordinates into the next degree; the 82-character limit;
  `systems`: the bytes of an epoch of three, of each one alone, of one with no satellites and
  without a fix, `degrade(systems=...)` on a moving receiver, with the satellites of each system
  counted from its GSA, what is refused, and the longest epoch at 9600 baud;
  and `Gnss`, off the link: a refused first call that leaves the route without a source, and
  `position` that makes no receiver. CASIC frames: Quectel's worked frames and ACK-ACK, and an
  ACK-NAK an AT6558 receiver sent; an AID-INI and a GPS ephemeris, the second behind the first on
  the line, heard when their last bytes arrive at 9600 baud and answered `answer_after` after;
  a frame cut over five pieces; two frames in one piece, and frames between NMEA commands, a
  `0xBA` that starts no header, noise, a header with too long a length and a last `0xBA` that
  starts the next one; a bad checksum, answered ACK-NAK; the bytes an L76K answered with; a refused
  class and id; a power cycle in the middle of a
  frame, and one between a frame and its answer
  (`test_a_power_cycle_loses_a_frame_half_heard_and_the_answers_not_sent`); silence before a
  frame, while one is on the line and between a frame and its answer; and `refuse`,
  `answer_after` and `casic_frames` on `Gnss`, as steps of the test's log, with the route's
  baud.
- `tests/test_nmea_reader_model.py`: `nmea_reader` on the real runner, fed by the model: the first
  fix and its time, the southern and western hemispheres, 1 km north at 36 km/h, a receiver of
  several systems, one of which comes on while it moves, no fix line while
  the fix is lost, the fix coming back at the epoch of its instant, silence, and a power cycle
  of the board, through which no sentence reaches the chip and after which the fresh boot gets
  its fix again. Needs `make firmware`.
- `tests/test_duration_model.py`: a `Model` and the same model in nanoseconds against one scripted
  exchange, on a `Uart` through a `BoardLink` and on an `SppPeer` on an `Air`, with the same
  messages to the runner, the same bytes on the channel at the same instants, and the same
  instants heard; a `Model` with a misspelt method, which cannot be made; a `Model` with `supply`,
  on a route and on a peer, and one without; a `Model` behind a proxy; and each thing a `Model`
  can return wrong, with its message in `Duration`s, on both, a triple behind an SPP channel
  among them.
- `tests/test_uart_rates.py` (issue #334): a `Model` that answers `AT+IPR` at the old rate and
  what follows at the new one, a source in nanoseconds whose pair goes in at the profile's rate
  and whose triple at its own, the outputs refused as neither, `transmitted` and `configured` in
  `Duration`s, the adapter's optional methods, frame errors taken in `Duration`s and in
  nanoseconds, and the `frm_err` that still fails the run without `frame_errors`. On the real
  runner, with `uart_rate_switch` (needs `make firmware`): the rate switch, the search after a
  power loss with `frame_errors`, and the same part without it failing the run. The models are in
  `tests/rate_switching.py`.
- `tests/test_chip_resets.py` (issue #443): the adapter of a `Model` with and without `chip_reset`,
  a source in nanoseconds with it, also behind a proxy, and routes without it, with an attribute of
  that name that cannot be called, or without a source; on a `BoardLink` whose resets go through
  `Esp32Sim._reset`, a banner stamped `latency()` after the reset, one stamped a nanosecond sooner
  and one of a model without a latency, which fail the run, what `chip_reset` raises, an answer
  returned from `receive` before the reset, which goes in after it, and one kept for `poll`, which
  a reset up to the instant it is due drops. On the real runner (needs `make firmware`),
  `reset_reasons` through its own four resets, through `board.reset()` of three kinds and through a
  power cycle, with the part's banner after each in the route's tap, a reset with the supply going
  off at its instant, `timer_wake`'s two wakes, and the level of a line `gpio_echo` drives, in
  `chip_reset` and in `poll`, after two kinds of reset and a power cycle. None of these reads the
  UART the part is on; `modem_at` does: after a `board.reset()` it gets the answer that a part
  answering after 500 ms owed the boot before, and only its own answer from a part that drops the
  old one, also with the reset 1 ms or 1 µs before the old one is due, or at that instant.
- `tests/test_model_bases.py`: `ReactiveModel` and `IdleFramedModel` on a `Uart` through a
  `BoardLink`, with the runner's messages scripted: the reactive model's answer and `wait`, and
  `at` equal to the `uart_tx`'s `t`; two Modbus RTU read requests at 9600 baud, one cut in two
  pieces 2 ms apart that stays one frame and ends `gap` after the second piece, and two 4 ms apart
  that are two frames; a turn that comes after the gap's end; `frame_first_at` and
  `frame_last_at` of a frame in three pieces and of the next frame, in one, apart from `at`
  (`test_on_frame_knows_when_the_frame_s_first_and_last_pieces_came`); a piece exactly `gap`
  after the last, before the turn at that instant, that continues the frame, and one a
  nanosecond later that starts the next; a subclass with only `on_frame` and argument names of
  its own; on the model alone, a frame dropped before its end, which `on_frame` never gets, and
  the next one, which it does, with no first piece left of the dropped one; and the `TypeError`
  of a model without `answer_after` or `gap`. On the real runner, with `modem_at` (needs
  `make firmware`), an `IdleFramedModel` at 115200 baud hears the escape `+++` and the first
  command as two frames, 10 ms or more apart, and each command with the CR LF the firmware writes
  in a second call as one.
- `tests/test_pytest_plugin.py`: the model's place among the sources (see
  [pytest-plugin-technical.md](pytest-plugin-technical.md#tests)).

Not covered: a receiver moving across a pole or the antimeridian on the real firmware, and a
`power_on(utc=...)` off a whole second on the real runner; `tests/test_gnss_model.py` tests the
model's side of each (`test_the_receiver_moves_across_the_antimeridian_and_over_a_pole`,
`test_epochs_fall_on_whole_seconds_of_the_world_s_time`). A receiver that starts exactly at a
pole is not tested. The CASIC answers are tested on the model only, through no firmware: no
validation firmware writes CASIC frames. What they should be was measured once, on one L76K
(`SW=URANUS5,V5.3.0.0`) with `tools/casic_probe`
([stage 0 findings](../stage0-findings.md#casic-answers-of-an-l76k)), and
`test_the_answers_are_those_an_l76k_gave` holds the model to the answers it gave; another firmware
of the receiver may answer otherwise.

## See also

- [Models and units](models-user.md)
- [Decisions: models describe the world in its own terms, in units](../decisions/harness.md#models-describe-the-world-in-its-own-terms-in-units)
- [Replay: how it works](replay-technical.md)
