# Writing tests for your firmware

This page describes the esp32tl of the commit it is in, and on `main` that may be ahead of the
release you installed. For your version, open the page at the release's tag,
`https://github.com/mateuszsikora/esp32-testing-library/blob/vX.Y.Z/docs/guides/writing-tests.md`,
with the number `esp32tl --version` prints in place of `X.Y.Z`.

For someone who has an ESP-IDF project and wants to test the firmware it builds, unmodified,
through its wires. It goes from the first test to a suite that runs in CI. Each section shows the
idea and links to the feature document that has the details, and to the example in
[`examples/`](../../examples/README.md) that shows it in a whole project. Working on esp32tl itself
is [development.md](development.md).

A test sets up the world around the board, powers the board on, and waits on the board's own
clock for what the firmware does on its wires: its console, its pins, the bytes on its UARTs, the
files on its SD card, and what reaches the services it talks to. Nothing in the firmware changes
for the test, and the test reads nothing inside the firmware
([decision](../decisions/harness.md#tests-observe-the-device-from-outside-and-product-knowledge-stays-in-the-consumers-tests)).

## Where the tests go

Put them beside the project, as the examples do:

```text
my_project/
  CMakeLists.txt
  main/
  sdkconfig.defaults
  build/            # what idf.py build leaves; the tests run it
  tests/
    boards/my-board.toml
    test_my_project.py
```

A test file names the app and the board it runs on:

```python
import pytest

pytestmark = [
    pytest.mark.app_path(".."),
    pytest.mark.board_profile(path="boards/my-board.toml"),
]
```

- `app_path("..")` is the project, relative to the test file. The tests run the build in its
  `build/` directory, or the one `build_dir=` names. esp32tl never builds it: build it first, for
  the `esp32` target, without flash encryption
  ([the `app_path` marker](../features/pytest-plugin-user.md#writing-a-test)).
- A PlatformIO project names its build directory:
  `pytest.mark.app_path("..", build_dir=".pio/build/esp32")` runs what `pio run -e esp32` left,
  as it is, on esp32sim ([builds](../features/builds-user.md)).
- The board profile says which UART and pins each part of your board uses. esp32tl ships four
  (`esp32-devkitc`, the default, `gps-alarm-clock`, `sd-data-logger`, `lilygo-t-a7670g-r2`); for
  your own wiring, write a TOML file beside the tests and select it with `path=`
  ([a project-local profile](../features/board-profiles-user.md#a-project-local-profile)).
- Each example has a profile of its own for its assembly: the
  [GPS alarm clock](../features/examples-user.md#gps-alarm-clock) uses `gps-alarm-clock`, and the
  [periodic wake](../features/examples-user.md#periodic-wake) keeps its own in
  `tests/boards/periodic-wake.toml`, selected with `path=`.

When every test file runs the same app on the same board, say so once in the project's
`pyproject.toml` instead of a `pytestmark` in each file:

```text
my_project/
  pyproject.toml
  platformio.ini
  src/
  .pio/build/esp32/   # what pio run -e esp32 leaves
  tests/
    boards/my-board.toml
    test_console.py
    test_wifi.py
```

```toml
[tool.pytest.ini_options]
addopts = ["-ra", "--strict-markers"]
testpaths = ["tests"]
esp32tl_app_path = "."
esp32tl_build_dir = ".pio/build/esp32"
esp32tl_board_profile_path = "tests/boards/my-board.toml"
```

```python
# tests/test_console.py: no pytestmark
def test_prints_its_version(board):
    board.power_on()
    board.console.expect_exact("version 1.4")
```

`esp32tl_app_path` and `esp32tl_board_profile_path` are relative to the directory of the file
that holds them, and `esp32tl_build_dir` to the app, so the selection does not depend on where
pytest starts: `pytest` or `pytest tests/test_console.py` from `my_project/`, and
`pytest /path/to/my_project/tests` from any other directory, run the same build on the same board.
An ESP-IDF project leaves out `esp32tl_build_dir` and gets the app's `build/`;
`esp32tl_board_profile = "esp32-devkitc"` names a bundled profile instead of a file. A marker still
wins for its test, class or module: `pytest.mark.board_profile("lilygo-t-a7670g-r2")` on one test
changes only its profile, and `pytest.mark.app_path("../bootloader_test")` its app, with that
app's own `build/` unless the marker's `build_dir=` names another
([project defaults](../features/pytest-plugin-user.md#project-defaults)).

pytest loads the plugin by itself once esp32tl is installed ([In CI](#in-ci) says how). In your
`pyproject.toml`, `-ra` shows why a test was skipped, as above. `--strict-markers` there makes a
misspelt marker, or one newer than the esp32tl you installed, an error instead of a warning
([why](../features/pytest-plugin-user.md#a-marker-the-installed-version-does-not-know)).

## Power-on

```python
from esp32tl import Board


def test_boots(board: Board) -> None:
    board.power_on()
    board.console.expect_exact("my_project: ready")
```

Every interface of the board is an attribute of `board`: `board.console`, `board.gnss`,
`board.modem`, `board.lines`, `board.sd_card`, `board.wifi`, `board.bluetooth`, and
`board.uart(role)` for any other route of the profile. This guide and the examples write them so,
and a test asks for `board` alone. The plugin's `console`, `gnss`, `bt` and other fixtures are
shortcuts to the same objects, for tests written with them; a missing interface fails differently
through them, at setup
([one board and its interfaces](../features/pytest-plugin-user.md#one-board-and-its-interfaces)).

`board` is off until the test calls `board.power_on()`, which starts the run at 0 on the board's
clock. From then on the firmware runs only while the test waits, and stands still while the test
body runs: a test can read anything between two waits without the firmware moving under it.
`board.power_on(utc=datetime(...))` sets the world's time at power-on, `2026-01-01T12:00:00Z`
unless given; the GNSS receiver model's sentences, NTP and the modem's `AT+CCLK?` all tell it.

`board.reset()`, `board.power_off()` and `board.power_on()` again restart the board within the
same run, and `board.boots` says why each boot happened
([resets and power cycles](../features/pytest-plugin-user.md#resets-and-power-cycles)). The
[periodic wake](../../examples/periodic_wake/tests/test_periodic_wake.py) resets and power-cycles
its board in `test_the_count_survives_deep_sleep_but_not_a_reset_or_a_power_cycle`; the
[SD data logger](../../examples/sd_data_logger/tests/test_logger.py) cuts the power between two
rows in `test_a_power_cut_keeps_the_rows_before_it_and_logging_resumes_after_it`, then reads the
card: the rows from before the cut are there, none from while the power was off, and the next fix
after it is appended. The GNSS receiver is on the board's supply, so it sends nothing while the
board is off.

## The world before power-on

What is at the far end of each wire is what the test does with it, and most of it comes before
the first `board.power_on()`:

- A UART route's source (a model, a replay or a real device), the Wi-Fi access point and a bridge
  are given before it. One given later is refused with `SourceError`, and so is a second source on
  the same route.
- `board.nvs(...)` is written before it too, or later while the board is off after
  `board.power_off()`; while the board is on it raises
  `BoardOff: board.nvs: the board is on: call board.power_off() first, and write the flash while it is off`.
  A second call for the same partition replaces the first, or with `merge=True` goes over it and
  over what the build or the firmware left ([flash
  contents](../features/flash-contents-user.md#change-nvs-between-two-boots)).
- `board.write_partition(name, data, offset=0)` too, with the same `BoardOff` under its own name.
  Its bytes go over that part of the partition only, and it and `board.nvs` apply in the order the
  test calls them ([write bytes into a
  partition](../features/flash-contents-user.md#write-bytes-into-a-partition)).
- A card in the SD card slot and the levels on the lines can be given before power-on, and changed
  at any time after it.

A test that sets something up and never powers on fails at teardown, since it ran no firmware.

| Your board has | The test gives it | Shown in |
|---|---|---|
| Configuration in NVS | `board.nvs({"namespace": {"key": value}})`, integers with their width, `u16(8883)` from `esp32tl` ([flash contents](../features/flash-contents-user.md)) | `configure_alarm` in the [GPS alarm clock](../../examples/gps_alarm_clock/tests/test_alarm.py), `configure_tracker` in the [position tracker](../../examples/position_tracker/tests/tracker_support.py) |
| Bytes in a partition: part of an OTA image, a file system image | `board.write_partition("ota_1", data, offset=0)` ([write bytes into a partition](../features/flash-contents-user.md#write-bytes-into-a-partition)) | `tests/test_partition_write.py` |
| A GNSS receiver | `board.gnss.fix(at=...)`, `fix(at=..., systems={"gps": 9, "beidou": 7})` for one of several satellite systems, `move(...)`, `lose_fix()`: a receiver the test describes ([models](../features/models-user.md#the-gnss-receiver)); `replay(path)`: a recording ([replay](../features/replay-user.md)); `real(port)`: a device on a host serial port ([real source](../features/real-source-user.md)) | The model in the [GPS alarm clock](../../examples/gps_alarm_clock/tests/test_alarm.py); a replay in the [SD data logger](../../examples/sd_data_logger/tests/test_logger.py) |
| An SD card | `board.sd_card.image(size_mb=32).with_text(name, text).build()`, then `board.sd_card.insert(card)`; nothing, for an empty slot ([SD card](../features/pytest-plugin-user.md#the-fixtures)) | [SD data logger](../../examples/sd_data_logger/tests/test_logger.py) |
| A cellular modem | `board.modem.signal(dbm=...)`, `register()`, `power_off()` and the model's other calls ([modem](../features/modem-user.md)); `board.modem.network()` for the network behind it | The network in the [position tracker](../../examples/position_tracker/tests/tracker_support.py); the model's calls in `tests/test_modem_fixture.py` |
| Wi-Fi | `board.wifi.access_point(ssid, password=...)`, which returns the network behind it ([the wifi fixture](../features/pytest-plugin-user.md#the-wifi-fixture)) | `tests/test_http_request.py` |
| Services on the network | The network's broker, HTTP server, DNS and NTP, all there by default; `network.listen(port, service, tls=ca)` for TLS or a service of your own; `network.bridge(port, to=...)` for a real one ([network](../features/network-user.md)) | [Position tracker](../../examples/position_tracker/tests/tracker_support.py) |
| Bluetooth Classic devices | `SppPeer(board.bluetooth.air, name=..., pin=..., source=model)`, whose model answers what the firmware writes on SPP; `BluetoothDevice(...)` for one with no SPP; before power-on or after it ([Bluetooth peer](../features/bluetooth-peer-user.md)) | The adapter in the [OBD-II reader](../../examples/obd_reader/tests/test_obd_reader.py) |
| Inputs on GPIO lines | `board.lines.drive(line, level)`, which holds from power-on when called before it ([lines](../features/pytest-plugin-user.md#the-fixtures)) | `tests/test_gpio_echo.py` |

Until the test gives an interface a source, it listens and says nothing: a UART route hears what
the firmware sends and answers nothing, and the SD card slot is empty. The models (the GNSS
receiver, the modem, the network and the card) take changes after power-on too, at the board's
current instant: `board.gnss.lose_fix()` in the middle of a test is the receiver losing its fix
then.

## Making the world fail

What the firmware meets when something goes wrong is a call of the test's too, before power-on or
at the board's current instant after it. Each row names the calls of an area and links to the
section that says what each does; a call with an undoing names it after a slash.

| Area | The test makes it go wrong with | Documented in |
|---|---|---|
| The network's path | `network.set_path(rtt=..., downlink=..., uplink=...)` for a slow path; `network.set_path(drop=True)` drops every datagram, a call without it restores the path; `network.block(port, how="drop")` or `how="refuse"` / `network.unblock(port)` for one TCP port | [Network: a round trip and a rate](../features/network-user.md#give-the-network-a-round-trip-and-a-rate), [drop every datagram](../features/network-user.md#drop-every-datagram-and-restore-the-path), [block a TCP port](../features/network-user.md#block-a-tcp-port) |
| The MQTT broker | `broker.connection_policy = lambda connect: ConnackCode.SERVER_UNAVAILABLE`, or any policy of the test's / `None`; `broker.subscription_policy = lambda client, topic_filter: topic_filter != "devices/1/ctrl"`, `0x80` in SUBACK for a filter, / `None`; `broker.puback = "hold"` or a `Duration`, then `publication.release()`; `broker.disconnect(client_id)`; `broker.forget_session(client_id)` for a broker that lost a session | [Reject MQTT connections](../features/network-user.md#reject-mqtt-connections-and-check-credentials), [refuse a subscription](../features/network-user.md#refuse-a-subscription), [withhold PUBACK and disconnect a client](../features/network-user.md#withhold-puback-and-disconnect-a-client), [the broker's calls](../features/network-user.md#exchange-mqtt-messages-behind-the-modem) |
| The HTTP server | Any final status from 200 to 599: `network.http.serve(path, HttpResponse(429, headers={"Retry-After": "30"}))`, `serve(path, body, status=503)`, or a handler that returns one; `HttpResponse(..., after=seconds(30))` for a slow server; `serve(path, HttpHangUp())`, or `HttpHangUp(how="reset", after=...)` from a handler, for a server that reads the request and ends the connection with no response | [Any final status](../features/network-user.md#any-final-status), [a slow server](../features/network-user.md#a-slow-server), [a server that hangs up](../features/network-user.md#a-server-that-hangs-up) |
| DNS and NTP | `network.dns.unknown(name)` / `known(name)`; `network.ntp.go_silent()` / `resume()`, `network.ntp.unsynchronised()` / `synchronised()` | [A name that does not resolve](../features/network-user.md#a-name-that-does-not-resolve), [DNS, time and services](../features/network-user.md#dns-time-and-services) |
| TLS | `CertificateAuthority(names, server_not_before=..., server_not_after=...)`, a server certificate out of its dates, given to `network.listen(port, service, tls=ca)` | [DNS, time and services](../features/network-user.md#dns-time-and-services) |
| Wi-Fi | `board.wifi.access_point_off()` / `access_point_on()`; beside an access point, a client of the device's SoftAP with `station_off()` / `station_on()` | [The wifi fixture](../features/pytest-plugin-user.md#the-wifi-fixture), [both roles in one test](../features/pytest-plugin-user.md#both-roles-in-one-test) |
| The modem | `board.modem.hang(pwrkey=...)`, `drop_call(terminate=...)`, `refuse_ppp("lcp")` or `"ipcp"` / `accept_ppp()`, `lose_registration()` / `register()`, `signal(dbm=...)`, `power_off()`, `lose_power()` / `restore_power()`, `clock_not_set(reads=...)` | [Modem: set up the modem](../features/modem-user.md#set-up-the-modem), [a hung modem](../features/modem-user.md#a-hung-modem-and-reset), [a dropped data call](../features/modem-user.md#a-dropped-data-call), [a refused PPP negotiation](../features/modem-user.md#a-refused-ppp-negotiation), [power changes](../features/modem-user.md#power-changes), [clock and operator](../features/modem-user.md#clock-and-operator) |
| Bluetooth | `peer.switch_off()` / `switch_on()`, `out_of_range()` / `in_range()`, `forget_keys()`, `peer.rssi = -90`, `peer.disconnect()`; an `SppPeer` of another `pin`; on BLE the same calls but `disconnect()`, which only `central.disconnect()` has | [Bluetooth: a peer that leaves](../features/bluetooth-peer-user.md#a-peer-that-leaves), [the peer hangs up](../features/bluetooth-peer-user.md#the-peer-hangs-up-disconnect), [BLE: leaving](../features/bluetooth-peer-user.md#leaving) |
| The SD card | `board.sd_card.fail("read")` or `"write"`, `delay(op, by)`, `observe(op)`, each with `count` and `blocks`, / `clear_faults()`; `delay("write", by, on_power_loss="old")` or `"unreadable"` and a `board.power_off()` in the delay, for a block the card loses with its power; `remove()` / `insert(card)` | [Making the card fail or slow down](../features/pytest-plugin-user.md#making-the-card-fail-or-slow-down), [cutting the power in the middle of a write](../features/pytest-plugin-user.md#cutting-the-power-in-the-middle-of-a-write), [taking the card out](../features/pytest-plugin-user.md#taking-the-card-out-and-putting-one-in) |
| The GNSS receiver | `board.gnss.lose_fix()` / `fix(at=...)` (with the `systems` the receiver had, if any), `degrade(hdop=..., satellites=...)`, `degrade(systems={"gps": 9, "glonass": 0})` for a satellite system that loses its satellites, `go_silent()` / `resume()`, `refuse(cls, id)`, `answer_after(duration)` | [The GNSS receiver](../features/models-user.md#the-gnss-receiver) |
| A UART model of the test's | Outputs `(at, bytes, baud)` at a rate the firmware does not read, which it meets as frame errors, and `frame_errors(at, count, baud)` to take them | [A model that changes its line rate](../features/models-user.md#a-model-that-changes-its-line-rate) |
| The board | `board.power_off()` / `power_on()`, `board.reset()`; `board.nvs(..., merge=True)` while it is off, between two boots; `board.lines.drive(line, level)` / `release(line)` | [Resets and power cycles](../features/pytest-plugin-user.md#resets-and-power-cycles), [change NVS between two boots](../features/flash-contents-user.md#change-nvs-between-two-boots), [the fixtures](../features/pytest-plugin-user.md#the-fixtures) |

## Waiting for the device's reactions

Every wait is on the board's clock, and every limit a test states is part of what it tests:

| To wait for | Write | It returns |
|---|---|---|
| Time to pass | `board.wait(seconds(5))` | At exactly that instant: `board.now` moved by 5 s |
| Text on the console | `board.console.expect_exact("ready", timeout=seconds(10))` | The `re.Match`, on bytes, as in pytest-embedded: `.group().decode()` for the text; after `expect(pattern)`, `.group(1).decode()` for a group |
| A console line, with its time | `board.wait_until(board.console.line(r"^fix lat=(?P<lat>\S+)"), within=seconds(2))` | A `ConsoleLine`, with `at`, `text` and the groups |
| A pin | `buzzer = board.lines.output("alarm.buzzer")`, then `board.wait_until(buzzer.is_on, within=seconds(2))` | `True` |
| A message at the broker | `board.wait_until(broker.next_message("tracker/position"), within=seconds(60))` | The message, with `at` |
| The wake from a deep sleep | `board.wait_for_wake(within=minutes(35))` | The wake's `Boot` |
| The start of a deep sleep | `board.wait_until(board.next_sleep(), within=seconds(2))` | The `Sleep`, with `earliest`, `latest` and `wakes` |
| The boot after a reset or a power cycle | `booted = board.next_boot(POWERON_RESET)` before `board.reset()`, then `board.wait_until(booted, within=seconds(1))` | The `Boot` |
| Anything else | `board.wait_until(lambda: ..., within=...)`, any function of no arguments | What it returned, once true |
| Anything else, in your words | `board.wait_until(condition(find, "a trip/end from the device"), within=...)`, with `from esp32tl import condition` | What `find` returned, once true |

- `board.wait_until` asks the condition at once, then at least every 100 ms of the board's time. A
  condition that never holds raises `NeverHappened` when `within` runs out
  ([the fixtures](../features/pytest-plugin-user.md#the-fixtures)).
- A firmware that sleeps between its reports, with a timer wake, is run through each sleep by
  `board.wait_for_wake`, at no cost of turns however long the sleep; then expect what it prints
  once awake. A restart or a watchdog in its place fails the test, and so does a chip that never
  wakes ([waking from deep sleep](../features/pytest-plugin-user.md#waking-from-deep-sleep)). The
  [periodic wake](../../examples/periodic_wake/tests/test_periodic_wake.py) runs a day of
  15-minute sleeps that way in seconds on the classic ESP32, and the S3, C3 and C6 are stepped
  through the same way. To check the interval it armed, take the sleep from `board.sleeps`, or wait
  on `board.next_sleep()`: `wake.at - sleep.latest` is the time it slept, where the last line
  before the sleep comes some unknown time before it. On the P4 and the S31 nothing wakes a deep
  sleep and `board.sleeps` stays empty.
- Every `next_*` condition but `connection.next_data(start=…)`, which counts from the offset into
  `received` it is given, sees only what happens after the call that makes it: the network's,
  `board.next_boot()`, `board.next_sleep()`, a line's `next_change` (`output.next_change()` and
  `lines.next_change()`), the modem's `next_power_change()` and `next_mode_change()`, and the
  Bluetooth peers' (`SppPeer.next_write()` and `next_written_line()`, and the BLE peers'
  `next_connection()`, `next_disconnection()`, `next_pairing()`, `next_write()`,
  `next_advertisement()` and `next_notification()`). Each starts from the history there is at the
  call, consumes nothing and can be asked any time later, so it finds an event anywhere between
  the call and the question, even one that polling would miss. `console.line()` starts at its
  call too, but consumes what it finds: asked again after a match, it looks for the next line.
  Make a condition before the action that causes the event, as `test_reports_on_connect` in the
  position tracker does with `network.broker.next_connection()`
  ([history, next events and current state](../features/network-user.md#history-next-events-and-current-state)).
  A condition made while the chip sleeps finds what the next wake does, as
  `test_a_change_made_while_asleep_finds_the_pulse_of_the_next_wake` in the
  [periodic wake](../../examples/periodic_wake/tests/test_periodic_wake.py) does, with
  `INTERVAL`, `TOLERANCE` and `BOOT_TIME` the constants of that file:

  ```python
  pin = board.lines.output("wake.pulse")
  board.power_on()
  # Before the sleep: when a wait for the console's count returns, the chip may sleep already.
  slept = board.next_sleep()
  board.wait_until(slept, within=seconds(1))

  # Asleep: the pulse of the next wake is after this call.
  pulse = pin.next_change(on=True)
  slept = board.next_sleep()
  wake = board.wait_for_wake(within=INTERVAL + TOLERANCE)
  board.wait_until(slept, within=seconds(1))
  rise = pulse()
  assert rise is not None  # 20 ms high: a wait on `pin.is_on` could miss it.
  assert wake.at < rise.t < wake.at + BOOT_TIME
  ```

  For an event that already happened, read the history (`board.sleeps`, `pin.events()`), not a
  `next_*` made after it, which waits for the next one
  ([reading a history](#reading-a-history)).
- A `next_*` condition finds the first matching event. To check that it happened exactly once,
  save the history position before the action and count the matching events at the end of the
  interval. The [redial example](../features/network-user.md#when-the-link-comes-up-and-goes-down)
  checks the link-ups in `network.link_changes` since the call was dropped.
- To check a state over a whole interval, not only at its end, keep the instant it started and
  assert on the line's history: `buzzer.assert_stayed_off(since=off_since)` fails on a pulse the
  waits did not see ([named output conditions](../features/pytest-plugin-user.md#named-output-conditions)).
  `test_losing_the_fix_turns_it_off` in the GPS alarm clock does that.
- Files on the SD card are read with `card.read_text(name)` after a wait long enough for the
  firmware to have closed them; the SD data logger waits half a fix interval past the last fix
  (`WRITE_MARGIN`).
- Time a step from the instant the world changed, not from power-on: the GPS alarm clock works out
  when the receiver crosses the radius, waits until one fix before it, checks the old state, and
  only then starts the reaction deadline.
- A time the device stamped itself, with `esp_timer_get_time()` or a clock made from it, counts from
  its own boot's counter, not from the board's clock or from `board.boot.at`: between the reset and
  the counter's zero lie the ROM, the bootloader and the application's start-up, some tens of
  milliseconds on the classic ESP32. `board.boot.uptime_zero` is where the counter counted zero on
  the board's clock, `earliest` to `latest`: a stamp of `uptime` was taken between
  `zero.earliest + uptime` and `zero.latest + uptime`, so "taken after the stimulus at `t`" holds
  when `zero.earliest + uptime > t`, and "before" when `zero.latest + uptime < t`. The two are at
  most a millisecond apart on the classic ESP32, two after a load while the counter counts, 60
  ns on the ESP32-S3, -C3 and -C6 and 65 ns on the ESP32-P4; on the ESP32-S31 the zero is not known
  ([boots](../features/pytest-plugin-user.md#resets-and-power-cycles)). For a record of an earlier
  boot, use `board.boots[n - 1].uptime_zero`, boot `n`'s, or `board.uptime_zero(boot)` for a `Boot`
  the test holds. It is `None` while the zero is not known, before the counter starts and for a
  load that counts from before power-on, and a `Boot` read then keeps `None`; a boot that went to
  deep sleep keeps the zero it had, so a stamp it took is dated after the wake too: wait on
  `board.next_boot(uptime_zero=True)` for a boot that has it.

The board's time and the wall clock are apart. A test also has a wall-time timeout, 600 s unless
pytest-timeout's options set another, which says only that something is stuck
([the test's timeout](../features/pytest-plugin-user.md#the-tests-timeout)). A run with a real
source or a bridge to a real service runs on the wall clock instead.

## Reading a history

A plural history attribute is a read-only view that sees later records. For example, keep
`asked = network.dns.asked` before powering on the board and check `asked[-1]` after the device
makes a query. Use `list(asked)` or `asked[:]` to freeze the names at that instant.
Iteration visits the records present when iteration began. Query methods such as
`broker.find_messages()`, `console.lines()` and `lines.events()` return a new list at each call.

What there is to read, by area: a plural attribute is a live history unless its row says it is a
count, a list or a tuple, a call with parentheses returns a new list, a condition is asked or
waited on as any other, and a state is what holds at the read.

| Area | Histories and conditions | Documented in |
|---|---|---|
| The board | `board.boots`, `board.boot`, `board.sleeps`; `board.flash()`, with `nvs()`, `ota()` and `partition(name)` | [Resets and power cycles](../features/pytest-plugin-user.md#resets-and-power-cycles), [waking from deep sleep](../features/pytest-plugin-user.md#waking-from-deep-sleep), [read the flash of a run](../features/flash-contents-user.md#read-the-flash-of-a-run) |
| The console | `console.lines(pattern)` | [Typing on the console](../features/pytest-plugin-user.md#typing-on-the-console) |
| GPIO lines | `board.lines.events()`, `output.events()`; `output.assert_stayed_on(since=...)`, `assert_stayed_off(since=...)` | [The fixtures](../features/pytest-plugin-user.md#the-fixtures), [named output conditions](../features/pytest-plugin-user.md#named-output-conditions) |
| The MQTT broker | `messages`, `clients`, `received_packets`, `connection_ends`, `connection_attempts`, `subscribe_requests`, `deliveries`; `find_messages(...)`, `find_message(...)`, `find_connection(...)`, `find_delivery(...)`; `is_subscribed(topic)` | [History, next events and current state](../features/network-user.md#history-next-events-and-current-state), [received control packets](../features/network-user.md#received-control-packets), [how each connection ended](../features/network-user.md#how-each-connection-ended), [every SUBSCRIBE and UNSUBSCRIBE](../features/network-user.md#every-subscribe-and-unsubscribe) |
| The network | `network.link_changes`, `network.events`, `network.connections`, `network.dhcp.leases`; a `TcpConnection`'s `received`, `syns`, and `unanswered()` for what its SYNs got | [When the link comes up and goes down](../features/network-user.md#when-the-link-comes-up-and-goes-down), [addresses behind the access point](../features/network-user.md#addresses-behind-the-access-point), [open a TCP connection to the device](../features/network-user.md#open-a-tcp-connection-to-the-device) |
| HTTP | `network.http.requests`, `find_request(path)`; `network.http_client.exchanges` | [The HTTP server](../features/network-user.md#the-http-server), [call the device's HTTP API](../features/network-user.md#call-the-devices-http-api) |
| DNS and NTP | `network.dns.questions`, `asked`; `network.ntp.exchanges`, `requests` (a count) | [When the device asked for the time and for a name](../features/network-user.md#when-the-device-asked-for-the-time-and-for-a-name) |
| TLS | A listener's `handshake_started` and `handshake_completed` | [DNS, time and services](../features/network-user.md#dns-time-and-services) |
| Wi-Fi | `board.wifi.events`; the `link_changes` of the network `wifi.station(...)` returned | [The wifi fixture](../features/pytest-plugin-user.md#the-wifi-fixture), [both roles in one test](../features/pytest-plugin-user.md#both-roles-in-one-test) |
| The modem | `board.modem.commands`, `mode_changes`, `restarts`, `power_changes`; its state now: `powered`, `registered`, `data_mode`, `hung` | [AT dialogue](../features/modem-user.md#at-dialogue), [mode changes and dials](../features/modem-user.md#mode-changes-and-dials), [a hung modem](../features/modem-user.md#a-hung-modem-and-reset), [power changes](../features/modem-user.md#power-changes) |
| Bluetooth Classic | An `SppPeer`'s `events`, `refused`, `pairings`, `written_lines()`; `board.bluetooth.pairings()`, `devices()`, `unknown_commands()`, `packets_from_host` (a count) | [The model that answers](../features/bluetooth-peer-user.md#the-model-that-answers), [putting a peer on the air](../features/bluetooth-peer-user.md#putting-a-peer-on-the-air), [Secure Simple Pairing](../features/bluetooth-peer-user.md#secure-simple-pairing), [reading the device's writes as lines](../features/bluetooth-peer-user.md#reading-the-devices-writes-as-lines), [`board.bluetooth`](../features/bluetooth-peer-user.md#in-front-of-the-firmware-boardbluetooth) |
| Bluetooth LE | A device's `events`, `connections`, `disconnections`, `pairings`; a `BlePeripheral`'s `writes`, `subscriptions`, `notifications`; a `BleCentral`'s `advertisements`, `notifications` | [Bluetooth LE](../features/bluetooth-peer-user.md#bluetooth-le-bleperipheral-and-blecentral) |
| What the firmware's Bluetooth host sent | `board.bluetooth.tap(path).events`, decoded with Bumble | [Tapping the HCI](../features/run-report-user.md#tapping-the-hci) |
| The SD card | `board.sd_card.changes`, `refused`, `not_reached` (a list, at each read), `faults` (a tuple, at each read), `faulted`, a fault's `hits`; a card's `read_text(name)`, `list_files()` | [Taking the card out](../features/pytest-plugin-user.md#taking-the-card-out-and-putting-one-in), [making the card fail or slow down](../features/pytest-plugin-user.md#making-the-card-fail-or-slow-down) |
| The GNSS receiver | `board.gnss.casic_frames`, `position` | [The GNSS receiver](../features/models-user.md#the-gnss-receiver) |
| A route's bytes | A tap's `events`: `board.gnss.tap(path)`, `board.modem.tap(path)`, `console.tap(path)` | [Taps and the run report](../features/run-report-user.md#tapping-a-route) |

## Which shape a condition has

Every condition esp32tl hands out takes its name and its shape from what it waits for, so a test
can be written from memory:

| It waits for | Name | Shape | For example |
|---|---|---|---|
| The next event, after the call | `next_<event>` | A method, with or without arguments: the call is where it starts looking | `broker.next_message(topic)`, `board.next_boot()`, `network.next_lease()`, `connection.next_data(until=b"\n")` |
| A state that holds now, and can stop holding | `is_<state>` | A property; a method when the state takes an argument | `buzzer.is_on`, `peer.is_open`, `device.is_connected`, `network.is_leased`; `broker.is_subscribed(topic)`, `peripheral.is_subscribed(uuid)` |
| What has happened, once and for good | Named for it, without `is_` | A property; a method when it takes an argument | `connection.established`, `.closed`, `.refused`, `.reset`, `.timed_out`, which return when it happened; `tls.handshake_completed` |
| The outcome of an action | The action's name | The action's method, which acts at the call | `central.read(uuid)`, `central.disconnect()`, `network.accepting(port)`; `http_client.get(path).response` |

An `is_` condition can be false again later, as `buzzer.is_on` is once the buzzer stops; a condition
without `is_` cannot, as a connection is established once at most. A property hands out a new
condition at each read, so pass it on as it is: `board.wait_until(connection.established,
within=seconds(1))`, and call it, `connection.established()`, to ask it once.
`console.line(pattern)` is the one condition for the next event without the prefix, beside
pytest-embedded's `expect`
([decision](../decisions/harness.md#a-conditions-shape-says-what-it-waits-for)).

## Units

Every quantity a test states carries its unit, from `esp32tl.units`: `seconds(2.5)`, `ms(70)`,
`km_h(36)`, `m(100)`, `Position(52.229677, 21.012233)`, `NORTH`. A plain number where a unit
belongs raises `TypeError`, as in `board.wait takes a Duration, as seconds(2.5), not 2.5`. Physics
works across kinds: `(m(150) - m(100)) / km_h(36)` is the `Duration` the receiver takes to cover
50 m, which is how the [GPS alarm clock](../../examples/gps_alarm_clock/tests/test_alarm.py)
times its crossings. Compare with a tolerance through `about`:

```python
assert report.position.distance_to(expected) == about(m(0), within=m(15))
assert report.received_at == about(deadline, within=seconds(0.25))
```

[Models and units](../features/models-user.md#units) lists every unit and what mixes with what.

## What to import

Three modules are public, and a test imports from them only:

- `esp32tl`: every class, exception and constant a test names, from `Board`, `Boot` and
  `condition` to `Message`, `TEST_CLIENT`, `SppPeer`, `ChannelEvent`, `Refusal`, `u16` and
  `NeverHappened`. `esp32tl.__all__` lists them.
- `esp32tl.units`: the units and their constructors, `Duration`, `seconds`, `km_h`, `Position`,
  `NORTH`, `about`.
- `esp32tl.recording`: the recording format, for a test that reads or writes a recording itself.

```python
from esp32tl import TEST_CLIENT, Broker, Message
from esp32tl.units import Duration


def from_the_device(broker: Broker, since: Duration) -> list[Message]:
    return [m for m in broker.messages if m.client != TEST_CLIENT and m.at >= since]
```

The other modules are the package's own, and a name in them may move. A type that a test meets,
as the argument or result of a method, an attribute or a field, is always importable from one of
the three ([the public API](../features/pytest-plugin-user.md#the-public-api)).

## What a failure tells you

- **`NeverHappened`** says what the test waited for, how long, and from when to when on the board's
  clock: `alarm.buzzer is on (GPIO 18, level 1) did not happen within 2 s`, then the window. A
  function or a lambda is named by its qualified name, `the condition test_x.<locals>.<lambda>`;
  wrap it in `esp32tl.condition(find, "a tracker report with a position")` and the message names
  it in your words, as `Reports` in the
  [position tracker's support module](../../examples/position_tracker/tests/tracker_support.py)
  does. Such a condition also raises
  `TypeError` on `assert reports.when_received()`, where a plain function would pass unasked
  ([described conditions](../features/pytest-plugin-user.md#described-conditions)).
- **The run on the board's clock.** A failed test's `esp32sim link` report section ends with every
  step of the test and the last 200 entries of the console, the routes and the lines, in the order
  they happened ([the run on the board's clock](../features/run-report-user.md#the-run-on-the-boards-clock)).
  Behind a modem or an access point it also has the network's transcript: DNS lookups, TCP
  connections, TLS and MQTT ([failures and reports](../features/network-user.md#failures-and-reports)).
  `pytest -rA` prints the section for a test that passed too, without the run on the board's
  clock. To see why a test passed, run that one test with `--esp32tl-show-run -rA`: its section
  ends with the run as a failed test's does.
- **`RunEnded`**: the runner exited while the test waited, with its exit code and its last output
  ([when the runner exits](../features/esp32sim-backend-user.md#when-the-runner-exits)).
- **A skip** names the backend and what it cannot give, such as
  `serial: uart.gnss takes no replay source on this backend, only real`
  ([when a backend cannot give it](../features/board-profiles-user.md#when-a-backend-cannot-give-it)).
- **An error at setup** starting with `esp32sim: ` is about the build, the runner or the ROM ELF,
  with what to do ([when the backend cannot start](../features/esp32sim-backend-user.md#when-the-backend-cannot-start)).
- **`BackendError: the board profile {name} has no {interface}`** in the test body: the test
  reached `board.gnss`, `board.lines` or another interface the profile does not have; a fixture of
  the same interface makes it an error at setup that starts with `esp32sim: `
  ([where it fails](../features/pytest-plugin-user.md#one-board-and-its-interfaces)).
- **A tap** keeps what crossed a route as a recording: `board.gnss.tap(path)` before power-on
  writes it when the run ends, and `replay(path)` plays it back in a later test
  ([replaying a tap](../features/run-report-user.md#replaying-a-tap)).

## Knowledge of your product stays in your tests

esp32tl knows protocols (NMEA, AT, PPP, MQTT, HTTP) and the ESP-IDF platform (its partition table,
NVS), never what your product means by them. Which NVS keys hold your configuration, which topic
carries your report and what its JSON says belong to small helpers in your own tests, written in
your product's words:

- `configure_alarm(board, target=..., radius=...)` in the
  [GPS alarm clock](../../examples/gps_alarm_clock/tests/test_alarm.py) turns a `Position` and a
  `Distance` into the firmware's NVS keys.
- `serve_broker(board)`, `configure_tracker(board, trusted_ca=...)` and `Reports(network.broker)` in
  the [position tracker's support module](../../examples/position_tracker/tests/tracker_support.py)
  serve the broker over TLS, write the NVS schema, and turn MQTT messages into `Report`s with a
  `Position` and a UTC time. Its conditions, made with `esp32tl.condition`, reject a malformed
  report rather than skip it, and raise `TypeError` when used as a boolean without being called.

Keep `board` the only clock and power control: a helper prepares the world or reads what happened,
and leaves the waiting to the test. The examples' own documents say why each helper looks the way
it does ([examples](../features/examples-user.md)).

## Writing a model

A model answers the device the way the real part would, from what the test told it. The GNSS
receiver and the modem esp32tl ships are models; so is anything a test writes in the same shape.
Where a test can put a model of its own today:

- **A service on the simulated network.** `network.listen(port, service)` puts it on a TCP port of
  every address, and `tls=CertificateAuthority([...])` wraps it in TLS, so the service sees the
  plaintext. A service makes a connection for each one the device opens; the connection gets the
  device's bytes and answers through `write`:

  ```python
  class SilentBroker:
      """Takes every connection and answers nothing, as a broker hung before its CONNACK."""

      def __init__(self) -> None:
          self.connections: list[Connection] = []
          self.open_when_accepted: list[int] = []  # Connections still open at each accept.

      def accept(
          self, peer: tuple[str, int], write: Callable[[bytes], None], close: Callable[[], None]
      ) -> "Connection":
          self.open_when_accepted.append(sum(not c.closed for c in self.connections))
          self.connections.append(Connection())
          return self.connections[-1]


  class Connection:
      def __init__(self) -> None:
          self.heard = bytearray()
          self.closed = False

      def on_data(self, data: bytes) -> None:
          self.heard += data

      def on_close(self) -> None:
          self.closed = True


  def test_a_broker_that_never_answers_gets_tried_again(board: Board) -> None:
      network = board.modem.network()
      broker = SilentBroker()
      ca = CertificateAuthority([BROKER_HOST])
      network.listen(BROKER_PORT, broker, tls=ca)
      configure_tracker(board, trusted_ca=ca.ca_pem)
      board.power_on(utc=WORLD)

      board.wait_until(lambda: broker.connections and broker.connections[0].heard, within=STARTUP)
      connect = bytes(broker.connections[0].heard)  # The whole CONNECT: it comes in one TLS record.
      assert connect[0] == 0x10  # MQTT CONNECT
      assert b"position-tracker" in connect
      board.wait_until(lambda: len(broker.connections) > 1, within=RECONNECT_WINDOW)
      assert broker.open_when_accepted[1] == 0  # The first was closed before the second opened.
  ```

  This is the [position tracker](../../examples/position_tracker/tests/test_tracker.py)'s, on port
  8883 over TLS; the constants, `Callable` and `configure_tracker` come from that file and its
  `tracker_support.py`. The firmware's MQTT client sends its CONNECT, hears nothing, closes the
  connection, and connects again.
  `write(bytes)` answers the device and `close()` ends the connection. UDP services go in
  `network.ip.udp[port]`, with `on_datagram(bytes)`, which returns the reply or `None`. The
  callbacks run inside the test's waits, while the board's clock advances, so they must not block
  or wait on the wall clock
  ([DNS, time and services](../features/network-user.md#dns-time-and-services)).
- **The far end of a Bluetooth SPP channel.** `SppPeer(board.bluetooth.air, name=..., pin=...,
  source=...)` takes a model with `receive(at, data)`, `poll(now)`, `quiet_until()` and
  `latency()` ([the model that answers](../features/bluetooth-peer-user.md#the-model-that-answers)).
  Subclass `esp32tl.Model` and every time it takes and returns is a `Duration` on
  the board's clock, as in the rest of the test; a source in nanoseconds, `int`s, is taken too
  ([a model of the test's, in Durations](../features/models-user.md#a-model-of-the-tests-in-durations)).
  The [OBD-II reader](../../examples/obd_reader/tests/test_obd_reader.py) puts its adapter on the
  air that way: `Elm327` in its [`tests/elm327.py`](../../examples/obd_reader/tests/elm327.py)
  answers each command line the firmware writes, for a `Vehicle` the test describes, and keeps
  every command it heard with its time, which the tests read. `test_elm327.py` beside it checks
  the model on its own, without a board.
- **The far end of a UART.** `board.uart(role).model(source)`, before power-on, puts a model of
  your own on any `uart.<role>` route of the profile, for a sensor, a display controller or a
  second modem esp32tl has no model for. The model has the same four methods as an SPP peer's;
  what it returns from `receive` and `poll` goes into the chip at its own time. A part that only
  answers what it hears starts from `ReactiveModel`, which needs `receive` and `answer_after`, the
  shortest time it takes to answer, and sends nothing unprompted:

  ```python
  class AtResponder(ReactiveModel):
      """Answers every command line with OK, answer_after its CR LF."""

      answer_after = ms(1)

      def __init__(self) -> None:
          self.lines: list[bytes] = []
          self._heard = b""

      def receive(self, at: Duration, data: bytes) -> Iterable[Timed]:
          self._heard += data
          answers = []
          while b"\r\n" in self._heard:
              line, _, self._heard = self._heard.partition(b"\r\n")
              self.lines.append(line)
              answers.append((at + self.answer_after, b"\r\nOK\r\n"))
          return answers


  def test_the_firmware_talks_to_the_test_s_model_on_its_own_uart(board: Board) -> None:
      part = board.uart("aux").model(AtResponder())
      board.power_on()
      board.console.expect_exact("modem_at: dialogue complete", timeout=seconds(5))
      assert part.lines[1] == b"ATE0"
  ```

  The route is one your profile names, `boards/my-board.toml` of the test file's `pytestmark`
  ([where the tests go](#where-the-tests-go)), with the UART's port, pins and baud:

  ```toml
  [uart.aux]
  port = 1
  tx = 26                   # ESP32 TX → the part's RX
  rx = 27
  baud = 115200
  ```

  This is esp32tl's own `tests/test_uart_model.py`, shortened, where `Iterable` comes from
  `collections.abc`, `ReactiveModel` and `Timed` from `esp32tl`, and `Duration`,
  `ms` and `seconds` from `esp32tl.units`: its firmware, `modem_at`, writes AT commands to
  `uart.aux` of `tests/boards/aux-uart.toml` and reads the answers. No example has a part on a
  UART that esp32tl has no model for; the OBD-II reader's `Elm327`, above, is a `ReactiveModel`
  too, and a longer model of a part that answers command lines.

  `at` is the instant the firmware wrote the first byte of `data`; what it writes in one go comes
  at about one instant, not one character time per byte, and `data` comes cut anywhere, so the
  model finds a request by its terminator. A part that frames by silence, as a Modbus RTU slave
  does, starts from `IdleFramedModel` instead: it sets `gap`, the silence that ends a frame
  (`ms(3.65)` for RTU at 9600 baud, 8N1), and gets each frame in `on_frame(at, frame)`
  ([the bases](../features/models-user.md#a-model-that-only-answers)). `at` is when the silence
  showed the frame had ended; `self.frame_first_at` is when the firmware wrote the frame's first
  byte, for a test of when the firmware starts to send:

  ```python
  class Meter(IdleFramedModel):
      gap = ms(3.65)  # Modbus RTU at 9600 baud, 8N1

      def __init__(self) -> None:
          self.requests: list[tuple[Duration, bytes]] = []

      def on_frame(self, at: Duration, frame: bytes) -> Iterable[Timed]:
          self.requests.append((self.frame_first_at, frame))
          return [(at + ms(5), answer_to(frame))]


  def test_the_first_poll_starts_two_seconds_after_power_on(board: Board) -> None:
      meter = board.uart("rs485").model(Meter())
      board.power_on()
      board.wait_until(lambda: meter.requests, within=seconds(5))
      first_at, _ = meter.requests[0]
      assert first_at == about(seconds(2), within=ms(50))
  ```

  `answer_to` is the test's own, and `about` comes from `esp32tl.units`.

  A part that also sends unprompted, as a sensor reporting every second, subclasses `Model` and
  defines all four methods; one that lacks one of them, or misspells it, raises `TypeError` when
  it is made. `latency()` is the shortest time the model takes to answer, and the board runs that
  far ahead of it; an answer stamped sooner fails the run. `poll(now)` and `quiet_until()` are for
  what the part sends unprompted: `quiet_until()` says when the next report is due, and `poll`
  returns it then. Add
  `supply(on)` for a part on the board's supply: `board.power_off()` and the `power_on()` after it
  call it, as they switch the GNSS receiver and the modem.

  Add `chip_reset(at, boot)` for a part that restarts with the chip: it is called at each reset,
  whether the test or the firmware caused it, and not at the first power-on. It returns nothing; the
  model notes when the part is ready again, and `poll` sends what it says then. A sensor whose
  reset line is on the board's EN, and which prints a banner 200 ms after each start:

  ```python
  class Sensor(ReactiveModel):
      answer_after = ms(1)

      def __init__(self) -> None:
          self._banner_at: Duration | None = ms(200)  # it starts with the board

      def receive(self, at: Duration, data: bytes) -> Iterable[Timed]:
          return [(at + self.answer_after, b"OK\r\n")]

      def chip_reset(self, at: Duration, boot: Boot) -> None:
          if boot.cause == POWERON_RESET:  # a panic or a wake does not move EN
              self._banner_at = at + ms(200)

      def quiet_until(self) -> Duration | None:
          return self._banner_at

      def poll(self, now: Duration) -> Iterable[Timed]:
          if self._banner_at is None or now < self._banner_at:
              return []
          banner_at, self._banner_at = self._banner_at, None
          return [(banner_at, b"SENSOR READY\r\n")]
  ```

  `Boot` and `POWERON_RESET` come from `esp32tl` too. Without the condition it prints its banner
  after every reset. An answer that `receive` has returned goes in at its time, also after a reset.
  This sensor's are due 1 ms after the request, long before a firmware that restarts listens again;
  a part that answers late, and forgets the answer when it restarts, keeps it until it is due,
  returns it from `poll` and drops it in `chip_reset` ([a part that the chip's reset
  restarts](../features/pytest-plugin-user.md#a-part-that-the-chips-reset-restarts)).

  `model` returns the source, so the test reads what it heard; the details and what the call
  refuses are in [a UART's own model](../features/pytest-plugin-user.md#a-uarts-own-model).

  Instead of a model, `board.uart(role).replay(path)` gives the route a recording: requests in AT,
  PMTK or UBX get their recorded answers, and a recording with no requests plays at its recorded
  times ([replay](../features/replay-user.md), [matching](../features/matching-user.md)). An
  ordinary run takes a recording on the emulated clock only, written to the
  [recording format](../recording-format.md) as `scripts/generate-gnss-recordings.py` writes those
  of `uart.gnss`. What a `tap` records while a `real(port)` device is on the route is on the wall
  clock, and replays only in a run on the wall clock
  ([real source](../features/real-source-user.md#recording-what-crosses-the-route)).

- **A part on an I2C bus.** `board.i2c(bus).device(address, pointer=..., contents=...)`, before
  power-on, puts a register file at an address of the profile's `i2c.<bus>`; what the part does on
  top of its registers is the test's, from `writes` and `reads` and with `set`
  ([I2C devices](../features/pytest-plugin-user.md#i2c-devices)). A touch controller, with a press,
  the action it causes and a release, is written out for a GT911 in
  [a touch controller](../features/pytest-plugin-user.md#a-touch-controller); an expander's ports
  are the example before it.

A model belongs in your tests when it speaks your product's vocabulary, as a service that answers
your backend's API does; one that speaks only a protocol or a part's datasheet belongs in esp32tl.

## In CI

A job that runs tests needs Python 3.11 or newer, esp32tl, and your already built firmware.
Neither Rust nor a checkout is required:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install esp32tl
.venv/bin/esp32tl runtime prepare
.venv/bin/pytest my_project/tests
```

For reproducible CI, pin `esp32tl` to your chosen published version. A wheel downloaded from
GitHub Releases is an alternative to PyPI; the matching runtime release must be published. See [runtime installation](../features/runtime-user.md)
for supported systems, version matching and offline reuse. Developers can still
use `make setup` in an editable checkout.

- The SD card's image builder needs mtools: `sudo apt-get install mtools`.
- Your build needs `flasher_args.json` and every file it lists; a CI job that builds the firmware in
  one job and tests it in another hands over the files at the top of `build/`,
  `config/sdkconfig.json` and the `.bin` and `.elf` files of `bootloader/` and `partition_table/`,
  as esp32tl's own CI does ([`firmware`](../cicd.md#firmware)). That is how the tests in
  [`examples/`](../../examples/README.md) run there: built in one job, tested in others from the
  files it handed over ([examples in CI](../cicd.md#examples)).
- A PlatformIO build needs `firmware.bin` and either `firmware.factory.bin` or `bootloader.bin` and
  `partitions.bin`, with `firmware.elf` for the `bt` fixture; a job that tests it elsewhere hands
  over those files of `.pio/build/<env>/` ([builds](../features/builds-user.md)).
- A firmware built for several chips runs the suite once per chip, in a matrix job per build and
  board profile ([one suite on several chips](../features/pytest-plugin-user.md#one-suite-on-several-chips)).
- The path of the temporary directory must be short, at most 71 bytes on macOS and 75 on Linux, and
  CI workspaces and per-run directories often are not: see [the length of
  `TMPDIR`](#the-length-of-tmpdir).

What to cache, and on what key:

| What | Key | Without it |
|---|---|---|
| `~/.cache/esp32tl` | Package version, OS and architecture | `esp32tl runtime prepare` downloads and verifies the runtime |
| Your firmware's build | Its sources and `sdkconfig.defaults` | It is built again |
| `.pytest_cache/d/esp32tl-card-cache/`, if you use `card_cache` | Any: each card is kept under its name and the SHA-256 of the app image, so a new build misses by itself | Each card is prepared again ([keeping a prepared card](../features/pytest-plugin-user.md#keeping-a-prepared-card)) |

A run on esp32sim without a real source or a bridge repeats on one machine: the board's clock
moves only while the test waits, and everything the far ends send comes from a model or a
recording ([determinism](testing.md#determinism)). esp32tl checks that one machine runs a test the
same way twice, not that two machines agree ([`determinism`](../cicd.md#determinism)): a failure in
CI is a run to reproduce locally from the same build and the same esp32tl commit, not one known
to repeat there.

### The length of TMPDIR

Keep the path of the temporary directory to 71 bytes on macOS and 75 on Linux: that works on every
Python. A letter outside ASCII counts as two bytes or more.

The limit comes from pytest-embedded, which starts a `multiprocessing` manager once per session, and
in each xdist worker. The manager listens on a Unix socket in the temporary directory, at
`$TMPDIR/pymp-XXXXXXXX/listener-XXXXXXXX` on Python 3.11, and the system limits the whole path.
With a longer directory:

- Python 3.11, 3.12 and 3.13.0 to 3.13.5 cannot start the manager.
- Python 3.13.6, 3.14.0 and newer put the socket in `/tmp` instead, but not for every directory that
  needs it. On Linux most releases up to 3.13.18, 3.14.9 and 3.15.1 miss some lengths from 76 to 80
  bytes, and every release counts characters, not bytes, so a path with letters outside ASCII can
  still be too long.

When the manager could not start and a selected test uses `board`, on either backend, the run stops
before any test with exit code 4 and one line:

```text
ERROR: the temporary directory {path} is {n} bytes long, and pytest-embedded's sockets need at most {max} on this Python: set TMPDIR to a shorter directory
```

Set `TMPDIR` for the test step alone, as `TMPDIR=/tmp pytest tests/`. `--collect-only` starts no
manager and is not stopped. Neither is a run in which no selected test uses `board`, but
pytest-embedded starts its manager there too: every test of it then gets a bare `EOFError` at setup,
with `OSError: AF_UNIX path too long` in the captured stderr, or on Linux from Python 3.14 that
`OSError` itself. The remedy is the same.

## See also

- [Runnable examples](../features/examples-user.md): the five projects this guide links to.
- [pytest plugin](../features/pytest-plugin-user.md): every fixture, marker and message.
- [Serial backend](../features/serial-backend-user.md): the same tests on a real board.
- [Decisions](../decisions/README.md): why esp32tl works the way it does.

## Installation in your project and CI

A release wheel needs no checkout or Rust: install it with pip, run `esp32tl runtime prepare`,
then run your tests against an already built firmware. See [exact installation commands and CI
cache configuration](../features/runtime-user.md). Preparation is an explicit network step;
pytest reuses the verified runtime offline.

## Running tests in parallel

Independent tests on the esp32sim backend support pytest-xdist:

```sh
python -m pip install pytest-xdist
esp32tl runtime prepare
pytest tests/ -n auto
```

Build firmware before starting pytest. Each test owns its runner, simulated clock and network;
workers do not share board state. Use test-local paths (for example `tmp_path`) for taps,
recordings and other output. Session fixtures run once per worker, not once for the whole suite.
Tests that depend on execution order or share external services need their own coordination.

Start with `-n 2` on a memory-constrained machine. Each active test adds a native runner and a
Python worker, including its protocol models, captured output and pytest-embedded processes.
Memory per runner depends on the firmware, flash/PSRAM sizes and collected data; there is no
measured universal RSS budget. Measure peak memory for your workload before using all CPUs.
With N workers and similarly sized independent tests, the ideal test-body time approaches
serial time / N, plus worker startup and reporting; CPU contention, memory pressure and one long
test limit the gain. Issue #227 reported 125 s serial versus 46 s with five workers for five
consumer tests on macOS arm64; this is an observation, not a performance guarantee.

Runner sockets use unique temporary directories, falling back to `/tmp` when the system
temporary path is too long for a Unix socket. pytest-embedded's own socket, one per worker, does
not on every Python: see [the length of `TMPDIR`](#the-length-of-tmpdir).

The shared `card_cache` locks complete operations across workers; each retrieval is a private clone.
A cache miss followed by preparation and `put` is not one locked operation: workers may repeat
preparation. Give different content different cache names. The runtime cache is read-only during
tests. Prepare it before launching workers: pytest never downloads a missing runtime. Concurrent
explicit preparations stage in separate directories and accept another install only after
verification.

`--junitxml=results.xml` produces one merged report, including each test's JSON
`esp32sim_link` property. Compare results by test name, not XML order. The default board
wall-time timeout and explicit pytest-timeout settings apply in each worker; heavy host load
can require a larger timeout without changing simulated time.

The serial backend cannot use xdist workers, even with `-n 1`: one physical board must have one
owner. Selecting `--esp32tl-backend serial` with distributed execution fails before opening or
flashing a port, with `serial backend cannot run in pytest-xdist workers; use -n 0`.
Run those tests separately with `-n 0`. Independent pytest invocations and external programs
are not covered by this guard; do not point them at the same board concurrently.
