# pytest plugin

This page describes the esp32tl of the commit it is in, and on `main` that may be ahead of the
release you installed. For your version, open the page at the release's tag,
`https://github.com/mateuszsikora/esp32-testing-library/blob/vX.Y.Z/docs/features/pytest-plugin-user.md`,
with the number `esp32tl --version` prints in place of `X.Y.Z`.

esp32tl ships a pytest plugin that runs an ESP-IDF firmware image, lets a test read what the
firmware prints, puts a GNSS receiver on the firmware's GNSS UART, a recording replayed or a
receiver the test describes, records what crosses it, drives and reads the board's GPIO lines,
puts an SD card holding an image file in the board's slot, and puts a Wi-Fi access point with a
simulated network behind it on the chip's air. A test asks for the
`board` fixture, names the app with the `app_path` marker, sets up what is around the board,
powers it on, and waits on the board's own clock for what the firmware does. It runs once on
the selected backend, esp32sim by default. pytest loads the plugin by itself once esp32tl is
installed; it builds on
[pytest-embedded](https://github.com/espressif/pytest-embedded), which esp32tl installs with it.

## Writing a test

```python
import pytest

pytestmark = pytest.mark.app_path("../firmware/hello_world")


def test_hello_world(board):
    board.power_on()
    board.console.expect("Hello world!")
```

This is `tests/test_hello_world.py`. `pytestmark` puts the marker on every test of the file; it
can also decorate one test or a class, and the closest one wins.

A test with a GNSS recording, from `tests/test_nmea_reader.py`:

```python
def test_reports_a_fix(board):
    board.gnss.replay("../recordings/gnss-generated-1.jsonl")
    board.power_on()
    board.console.expect_exact("fix acquired lat=52.229677 lon=21.012233", timeout=30)
```

The body first sets up what is at the far end of the board's wires, here a replay, then calls
`board.power_on()`, which starts the run. From there the firmware runs only while the test waits:
in `board.wait`, `board.wait_until` or a console expect. The `timeout=30` is 30 seconds of the
board's time, not of the wall clock.

A test with a receiver it describes instead, adapted from `tests/test_nmea_reader_model.py`:

```python
from esp32tl.units import NORTH, Position, about, km, km_h, m, minutes, seconds

WARSAW = Position(52.229677, 21.012233)
FIX = r"^fix lat=(?P<lat>\S+) lon=(?P<lon>\S+)$"


def test_follows_the_receiver_as_it_moves(board):
    board.gnss.fix(at=WARSAW)
    board.power_on()
    board.wait(seconds(10))

    board.gnss.move(heading=NORTH, speed=km_h(36))  # 10 m/s
    board.wait(minutes(1) + seconds(40))  # 1 km

    latest = board.wait_until(board.console.line(FIX), within=seconds(2))
    reported = Position(float(latest["lat"]), float(latest["lon"]))
    assert reported.distance_to(WARSAW) == about(km(1), within=m(15))
```

What the receiver can be told, and the units, are in [models and units](models-user.md).

- The path is relative to the directory of the test file. Without the marker, the app is the
  project's `esp32tl_app_path` when it is set ([project defaults](#project-defaults)), else that
  directory itself.
- By default, the backend runs the build in the app's `build/` directory: an ESP-IDF build,
  every file `flasher_args.json` lists flashed at its offset, or a PlatformIO build
  ([builds](builds-user.md)). For this repository's firmware, `make firmware` builds it
  ([validation firmware](validation-firmware-user.md)).
- The marker takes exactly one positional path (`str` or `pathlib.Path`), plus an optional
  `build_dir` keyword of the same types. An empty build string, another type, an unknown keyword
  or the wrong number of positional arguments is a collection error that names the test (the
  check sees text only: `Path("")` is `Path(".")`, so it selects the application directory itself):
  `test_bad.py::test_bare: the app_path marker takes one path, and optionally build_dir as a non-empty path, as in @pytest.mark.app_path("../firmware/hello_world", build_dir="build")`.
  The error is the whole module's, and like any collection error it stops the session before any
  test runs (`Interrupted: 1 error during collection`, exit code 2), unless pytest runs with
  `--continue-on-collection-errors`.

To select an existing build outside the application, use:

```python
@pytest.mark.app_path("../firmware", build_dir="../CI builds/debug")
def test_debug(board):
    board.power_on()
    board.console.expect("Hello world!")
```

`build_dir` is relative to the resolved **application directory**, or absolute. In this example,
with a test in `project/tests/`, it selects `project/CI builds/debug/`, independently of pytest's
working directory. The directory itself must hold an ESP-IDF build, with `flasher_args.json`,
or a PlatformIO build, as `build_dir=".pio/build/esp32"` selects ([builds](builds-user.md)), on
either backend. Paths with spaces
work without special handling in Python. The closest `app_path` marker wins as a whole (test,
then class, then module); omitting `build_dir` on that marker selects its application's `build/`,
without inheriting a more distant marker's keyword.

Both backends use the resolved absolute directory, including serial preflight, flashing and
recording hash checks. A missing or invalid build fails: esp32tl never searches another build,
rebuilds it, moves its artifacts or edits the application's sources. The same target, encryption
and missing-file checks apply. Repository validation firmware still has its separate provenance
checks; this selector does not bypass them or require external builds to carry repository stamps.

pytest-embedded's raw `--build-dir` remains refused for selected `board` tests, even when it names
the same directory. Use the marker in pytest and `esp32tl run --build-dir` or
`esp32tl replay --build-dir` at the CLI. Do not parametrise `build_dir` yourself: esp32tl supplies
it together with `app_path`; a second parametrisation is a collection error. A change to the
marker's keyword after collection has read it is refused like a late `app_path` argument.

### Project defaults

A project whose tests all run one app on one board sets them once, in its pytest configuration,
instead of a `pytestmark` in every file:

```toml
# pyproject.toml, beside firmware/ and tests/
[tool.pytest.ini_options]
esp32tl_app_path = "firmware"
esp32tl_build_dir = ".pio/build/esp32"
esp32tl_board_profile_path = "tests/boards/my-board.toml"
```

| Option | What it sets | Relative to | Without it |
|---|---|---|---|
| `esp32tl_app_path` | The app of a test without an `app_path` marker | The configuration file's directory | The test file's directory |
| `esp32tl_build_dir` | That app's build directory | The app, as `build_dir=` is; or absolute | `build` |
| `esp32tl_board_profile` | The bundled profile of a test without a `board_profile` marker | (a name) | `esp32-devkitc` |
| `esp32tl_board_profile_path` | A local profile file for a test without a `board_profile` marker | The configuration file's directory | `esp32-devkitc` |
| `esp32tl_watch_resets` | `true`: [`board.watch_resets()`](#failing-a-wait-at-an-unexpected-reset) for every test that uses `board`, before its body | (`true` or `false`, in any case) | `false` |

The options go wherever pytest reads its configuration: `[tool.pytest.ini_options]` in
`pyproject.toml`, `pytest.ini`, `tox.ini` or `setup.cfg`, or `-o NAME=VALUE` on the command line.
TOML takes the quotes off its strings; an ini file keeps them, so there the values go without
quotes: `esp32tl_app_path = firmware`. The configuration file's directory is pytest's `inipath`'s,
the base pytest uses for its own `paths` options: the paths name the same directories whichever
directory pytest is started from, `pytest`, `pytest tests/` or `pytest /path/to/project/tests`
alike. A value given with `-o` is resolved against the same directory; pytest started with no
configuration file at all resolves it against the invocation directory. Absolute paths are taken as
they are. An empty value is the same as no value.

Each test's selection, closest first:

1. **The app and its build:** the closest `app_path` marker (test, class, module), whose path is
   relative to the test file and whose `build_dir`, without the keyword, is that app's `build/`.
   A marker replaces both project defaults: `esp32tl_build_dir` belongs to `esp32tl_app_path`'s
   app, not to another app a marker names. Then `esp32tl_app_path` with `esp32tl_build_dir`.
   Then the test file's directory with `esp32tl_build_dir`, or with `build`.
2. **The board profile:** the closest `board_profile` marker, a name or `path=` relative to the
   test file. Then `esp32tl_board_profile` or `esp32tl_board_profile_path`. Then
   `esp32-devkitc`.

Each marker keeps only the selection it controls. A test with both markers runs what it ran
before, with or without the options; a test with an `app_path` marker alone takes the project's
profile default, and one with a `board_profile` marker alone the project's app and build. The
options are read once per session, when pytest configures; a profile file is loaded and checked
at collection, as `board_profile(path=...)`'s is, and is a snapshot for the session.

Errors:

- A value in quotes, as `esp32tl_app_path = "firmware"` in `pytest.ini`:
  `ERROR: esp32tl_app_path is "firmware", in quotes: write it without them (esp32tl_app_path = firmware); an ini file keeps the quotes`,
  exit code 4, before collection. The last clause comes only with a value read from an ini file:
  a value still in quotes after TOML took its own off, as `esp32tl_app_path = "'firmware'"`, and
  one given in quotes with `-o`, with or without a configuration file, get the same error
  without it.
- `esp32tl_watch_resets` that is not `true` or `false`, as `yes`:
  `ERROR: esp32tl_watch_resets must be true or false, not 'yes'`, exit code 4, before collection.
- Both profile options set:
  `ERROR: esp32tl_board_profile and esp32tl_board_profile_path are both set: set the bundled name or the file`,
  exit code 4, before collection.
- A default profile that does not load fails collection of each test that reads it, with the
  option named at the end, as
  `tests/test_app.py::test_boots: no board profile named 'boards/my-board.toml'; the profiles are esp32-c3-devkitm, esp32-c6-devkitc, esp32-devkitc, esp32-s3-devkitc, gps-alarm-clock, lilygo-t-a7670g-r2, sd-data-logger; for a local file, set esp32tl_board_profile_path to boards/my-board.toml (from esp32tl_board_profile)`
  or `tests/test_app.py::test_boots: /path/to/project/tests/boards/missing.toml: missing.toml: [Errno 2] No such file or directory: '/path/to/project/tests/boards/missing.toml' (from esp32tl_board_profile_path)`.
  A test with its own `board_profile` marker does not read the default and is not affected.
- A default app or build that does not exist fails at the test's setup, as the marker's does.

pytest-embedded's `--app-path` and `--build-dir` stay refused, also in `addopts`
([options esp32tl refuses](#options-esp32tl-refuses)): they are command-line options relative to
the working directory, with no board profile beside them.

On esp32sim, before `board.power_on()`, `board.nvs({"config": {"broker_host": "broker.test"}})`
can replace a named NVS partition from the build's table, and `merge=True` puts the keys over what
the partition holds instead. After `board.power_off()`, while the board is off, it writes the
runner's flash for the next boot, with `merge=True` over what the firmware left; while the board is
on it raises `BoardOff`. Integer values require a width,
for example `u16(8883)` from `esp32tl`. On serial, `board.nvs(...)` skips without writing
a replacement partition. See [flash contents](flash-contents-user.md).
`board.write_partition("ota_1", data, offset=0)` writes the test's bytes, as they are, into a named
partition at the same moments, the rest of the partition as it was; writes and `board.nvs` calls
apply in the order the test made them. On serial it skips. See [write bytes into a
partition](flash-contents-user.md#write-bytes-into-a-partition).
A test that supplies NVS or writes a partition and passes without calling `board.power_on()` fails
teardown: it ran no firmware.

From `board.power_on()` on, `board.flash()` returns an immutable copy of the flash: a partition by
name, NVS in the shape `board.nvs` takes, and the OTA state. Reading it moves none of the board's
time, works with the board off, and works after `RunEnded`. On serial it skips.
See [read the flash of a run](flash-contents-user.md#read-the-flash-of-a-run).

What the backend needs besides the build, the runner and the ROM ELF, is in
[the esp32sim backend](esp32sim-backend-user.md#what-it-needs).

### One suite on several chips

A firmware built for several chips, one PlatformIO environment or ESP-IDF build directory per
chip, runs its suite once per chip: one pytest session for each pair of a build and a board
profile, with the [project defaults](#project-defaults) overridden by `-o`. esp32tl has no targets
of its own: no option lists the chips, and a test id does not name one
([why](../decisions/harness.md#one-suite-runs-on-several-chips-as-one-pytest-session-per-build-and-profile)).

The PlatformIO project of [writing tests](../guides/writing-tests.md#where-the-tests-go), with
a second environment for an ESP32-S3 and a profile file per chip, `tests/boards/esp32.toml` and
`tests/boards/esp32-s3.toml`:

```ini
; platformio.ini
[env:esp32]
platform = espressif32
board = esp32dev
framework = espidf

[env:esp32-s3]
platform = espressif32
board = esp32-s3-devkitc-1
framework = espidf
```

```toml
# pyproject.toml, beside platformio.ini and tests/
[tool.pytest.ini_options]
addopts = ["-ra", "--strict-markers"]
testpaths = ["tests"]
esp32tl_app_path = "."
esp32tl_build_dir = ".pio/build/esp32"
esp32tl_board_profile_path = "tests/boards/esp32.toml"
```

In GitHub Actions, a matrix job per chip:

```yaml
jobs:
  test:
    name: test (${{ matrix.name }})
    runs-on: ubuntu-latest
    strategy:
      fail-fast: false
      matrix:
        include:
          - name: esp32
            env: esp32
            # Relative to the app, esp32tl_app_path, here the project's directory.
            build: .pio/build/esp32
            # Relative to the directory of pyproject.toml, the configuration file.
            profile: tests/boards/esp32.toml
          - name: esp32-s3
            env: esp32-s3
            build: .pio/build/esp32-s3
            profile: tests/boards/esp32-s3.toml
    steps:
      - uses: actions/checkout@v7
      - uses: actions/setup-python@v7
        with:
          python-version: "3.12"
      # mtools builds the SD card's image, for the tests that use one.
      - run: sudo apt-get install -y mtools
      - run: python -m pip install esp32tl platformio
      - run: esp32tl runtime prepare
      - run: pio run -e ${{ matrix.env }}
      - run: >-
          pytest tests
          -o esp32tl_build_dir=${{ matrix.build }}
          -o esp32tl_board_profile_path=${{ matrix.profile }}
          --junitxml=junit-${{ matrix.name }}.xml
      - uses: actions/upload-artifact@v7
        if: ${{ !cancelled() }}
        with:
          name: junit-${{ matrix.name }}
          path: junit-${{ matrix.name }}.xml
```

The two paths have different bases, as in the configuration file:

- `esp32tl_build_dir` is relative to the app. With `esp32tl_app_path = "."` that is the
  directory of `pyproject.toml`. Without `esp32tl_app_path` the app is each test file's
  directory, and `.pio/build/esp32-s3` names `tests/.pio/build/esp32-s3`, which holds no build.
- `esp32tl_board_profile_path` is relative to the configuration file's directory, whether it comes
  from the file or from `-o`.

Neither is relative to the directory pytest starts in. An absolute path avoids the question:
`-o esp32tl_build_dir=$GITHUB_WORKSPACE/.pio/build/esp32-s3`.

`-o` sets the project defaults, and a marker still wins over them for its test, class or module
([the selection, closest first](#project-defaults)). A test with an `app_path` marker runs the
marker's app and its build, the marker's `build_dir` or that app's `build/`, in every job, whatever
`esp32tl_build_dir` the job sets; one with a `board_profile` marker runs the marker's profile, and
skips what that profile's chip lacks, whatever `esp32tl_board_profile_path` the job sets. A
marker can so select another build or profile than the job names, and with them another chip; a
build and a profile of different chips, one from a marker and one from the job, give the test an
error at setup, as below. Keep both markers out of the tests that follow the matrix.

The board profile's `chip` is the chip esp32sim runs, and the build is checked against it. A
matrix entry whose build and profile name different chips gives each test an error at setup, as
`esp32sim: /path/to/project/.pio/build/esp32-s3 is built for esp32s3; the board's chip is esp32: build for esp32 or choose a board profile with that chip`
([when the build cannot be loaded](builds-user.md#when-the-build-cannot-be-loaded)): a wrong pair
fails rather than being skipped.

A job may take a bundled profile instead of a file, as `esp32-s3-devkitc`. When `pyproject.toml`
sets `esp32tl_board_profile_path`, the job empties it as it names the profile, since an empty value
is no value:

```sh
pytest tests -o esp32tl_build_dir=.pio/build/esp32-s3 \
             -o esp32tl_board_profile=esp32-s3-devkitc -o esp32tl_board_profile_path=
```

Without `-o esp32tl_board_profile_path=`, both options are set and pytest stops before collection:
`ERROR: esp32tl_board_profile and esp32tl_board_profile_path are both set: set the bundled name or the file`.

Each job writes its own JUnit file and uploads it under its own name, so the reports of two chips
never mix: the test ids are the same in both, and the job's name and the file's say which chip
ran. `-o junit_suite_name=${{ matrix.name }}`, a pytest option, also puts the name in the
report's `testsuite` element. Each test's run report starts with the build it loaded, as
`build: /path/to/project/.pio/build/esp32-s3 (PlatformIO for esp32s3); app_sha256 {sha256}`, and
names its board profile by the profile's `name` on the next line, as
`board my-s3-board, watching …`, so a test that ran another build or profile than its matrix entry
names shows it
([the link's report](esp32sim-backend-user.md#the-links-report)).

Within one job, `-n auto` runs the session's tests in parallel as usual, with pytest-xdist
installed beside esp32tl ([parallel execution](#parallel-execution)). On the serial backend each job is one board on its own `--port`, on a runner the board is attached
to; the chips that backend runs, and the profiles it refuses, are in
[builds and flashing](serial-backend-user.md#builds-and-flashing).

A test that asks for what esp32sim does not model on a chip, a display on the C3 for example, is
skipped in that chip's job with the reason
([chips other than the classic ESP32](esp32sim-backend-user.md#chips-other-than-the-classic-esp32)),
and runs in the jobs whose chip esp32sim models it on, the S3's alone for a display. `-ra`, in `addopts` above, lists each job's skips with their reasons, so
a job's skip list is its chip's. Two gaps that table names fail instead of skipping, since nothing
asks for them before the firmware reaches them: a deep sleep that only a source other than the
timer would wake, where `board.wait_for_wake` raises when its time is up (on the P4 and the S31 no
deep sleep wakes), and Bluetooth on the C6 with an image built with an ESP-IDF older than v5.5, which fails at
`board.power_on()`.

On your machine, the same with a shell loop, which fails when any chip's session fails:

```sh
status=0
for chip in esp32 esp32-s3; do
  pio run -e "$chip" || { status=1; continue; }
  pytest tests -o esp32tl_build_dir=".pio/build/$chip" \
               -o esp32tl_board_profile_path="tests/boards/$chip.toml" \
               --junitxml="junit-$chip.xml" || status=1
done
test "$status" -eq 0
```

or with pytest's `PYTEST_ADDOPTS`, which pytest reads as options before the command line's, for a
shell that stays on one chip:

```sh
export PYTEST_ADDOPTS="-o esp32tl_build_dir=.pio/build/esp32-s3 -o esp32tl_board_profile_path=tests/boards/esp32-s3.toml"
pytest tests
pytest tests/test_console.py
```

A `-o` on the command line comes after `PYTEST_ADDOPTS` and wins over it for the same option.

## One board and its interfaces

Annotate tests with `from esp32tl import Board` and request just `board: Board`:

```python
from esp32tl import Board


def test_hello_world(board: Board):
    board.power_on()
    board.console.expect_exact("Hello world!")
```

`board.console`, `board.gnss`, `board.modem`, `board.lines`, `board.sd_card`, `board.wifi` and
`board.bluetooth` expose the profile's interfaces, `board.i2c(bus)` its I2C buses, and
`board.display` the panel on the chip's RGB interface ([the display](#the-display)). Access does not power on the board or select a
UART source, with one exception: the first access to `board.bluetooth` puts the firmware's
controller on the air, so it must come before `board.power_on()`. Missing profile interfaces fail
when accessed; serial capabilities still skip unsupported calls.

Write `board.<interface>`: it is the one way the documentation and the examples use, and a test
that asks for `board` alone needs nothing else. The `console`, `gnss`, `modem`, `lines`,
`sd_card`, `wifi` and `bt` fixtures are shortcuts to these same objects, kept for tests that
already use them and not deprecated ([decision](../decisions/harness.md#tests-reach-the-interfaces-through-board-and-the-fixtures-stay-as-shortcuts)).
Mixing the two styles shares state, including the console's match cursor.

The two styles differ in where a missing interface fails. `board.gnss` on a board profile without
`uart.gnss`, and so `board.modem`, `board.lines` and `board.sd_card` on one without theirs, and
`board.bluetooth` with a build that holds no ELF, raises `BackendError` where the test body reaches
it: the test fails there, after what the body did before, with a traceback through the backend and
the message without a prefix, as
`esp32tl.backends.esp32sim.BackendError: the board profile esp32-devkitc has no lines; its interfaces are console, uart.gnss, sd_card, i2c.main, wifi, bluetooth, display`.
The `gnss`, `modem`, `lines`, `sd_card` and `bt` fixtures turn the same `BackendError` into an
error at setup, before the body runs, with no traceback and the backend's name before the message:
`esp32sim: the board profile esp32-devkitc has no lines; its interfaces are console, uart.gnss, sd_card, i2c.main, wifi, bluetooth, display`.
A skip on the serial backend is a skip in either style, at the fixture or where the body reaches
the interface.

For MQTT, use
`board.modem.network().broker`: `network()` explicitly selects the modem's simulated network before
power-on. The `broker` fixture is a shortcut to that service. There is no
`board.broker` property that implicitly configures a network. `board.uart(role)` remains available
for arbitrary UART roles.

For code using backend accessors directly, replace `board.lines()` with `board.lines` and
`board.sd_card()` with `board.sd_card`. The inserted image's host path is now
`board.sd_card.image_path`; `image(...)` starts the builder. Existing fixture-based tests using
`sd_card.insert(path)` need no change.

### The public API

A test imports from three modules, and from no other:

| Module | What it holds |
|---|---|
| `esp32tl` | Every class, exception and constant a test names: the board (`Board`, `Boot`, `UptimeZero`, `Sleep`, `POWERON_RESET`, `DEEPSLEEP_RESET`, `RESET_REASONS`, `Condition`, `condition`), its profile (`BoardProfile`, `UartRoute`, `LineRoute`, `SdCardRoute`, `I2cRoute`), the interfaces and what they return (`Console`, `ConsoleLine`, `Uart`, `Gnss`, `Modem`, `Lines`, `OutputLine`, `LineEvent`, `SdCard`, `CardImage`, `CardLayout`, `I2cBus`, `I2cDevice`, `I2cWrite`, `I2cRead`, `Display`, `DisplayFrame`, `DisplayImage`, `Wifi`, `EmulatedMacs` and `emulated_macs`, `Bluetooth`, `Tap`, ...), the sources and models (`Replay`, `Real`, `Model`, `ReactiveModel`, `IdleFramedModel`, `Timed`, `TimedAtRate`, `GnssReceiver`, `CasicFrame`, `ModemModel`, `ModemCommand`, `ModemRestart`, `ModemPower`, `ModeChange`, `Protocol`, `AT`, `PMTK`, `UBX`, `GNSS`), the build and the flash (`Build`, `FlashSnapshot`, `Namespaces`, `Typed`, `u8` to `i64`), the network and its services (`Internet`, `LinkChange`, `Broker`, `Message`, `MqttClient`, `ConnectionEnd`, `TEST_CLIENT`, `Publication`, `Registration`, `HttpServer`, `HttpRequest`, `HttpResponse`, `HttpHangUp`, `NtpExchange`, `DnsQuestion`, `TcpConnection`, `WebSocketConnection`, `WebSocketOpen`, `WebSocketMessage`, `WebSocketPong`, `WebSocketClose`, `WebSocketEndpoint`, `WebSocketPeer`, `StreamService`, `StreamClose`, `CertificateAuthority`, ...), Bluetooth (`Air`, `SppPeer`, `BluetoothDevice`, `ChannelEvent`, `WrittenLine`, `Refusal`, `Pairing`, `BlePeripheral`, `BleCentral`, `BleDevice`, `GattService`, `GattCharacteristic`, `Advertisement`, `LeConnection`, `Disconnection`, `GattRead`, `GattWrite`, `Notification`, `Subscription`, `LePairing`, `Discovery`, `DiscoveredService`, `DiscoveredCharacteristic`, `LeEvent`, ...) and the exceptions (`NeverHappened`, `UnexpectedReset`, `RunEnded`, `BoardOff`, `SourceError`, `BackendError`, `PeerError`, `AirError`, `BleError`, `ConnectionEnded`, `NotReachable`, ...). `esp32tl.__all__` lists them all |
| `esp32tl.units` | The units: `Duration`, `Speed`, `Distance`, `Rate`, `Heading`, `Position`, their constructors (`ms`, `seconds`, `km_h`, `m`, ...), the compass points and `about` ([units](models-user.md#units)) |
| `esp32tl.recording` | The recording format: reading and writing a recording, and its `Recording`, `Header`, `Event` and `ClockSwitch` ([the recording format](../recording-format.md)) |

```python
from esp32tl import ChannelEvent, SppPeer
from esp32tl.units import Duration


def answered_within(peer: SppPeer, limit: Duration) -> list[ChannelEvent]:
    return [event for event in peer.events if event.at <= limit]
```

A type a test meets is importable from one of the three: the argument or the result of a public
method or property, or the type of a public attribute or field, of anything `esp32tl` exports,
the methods a test writes for a `Model`, a `Source` or a `StreamService` among them. What the
backend alone calls, an interface's side of the link (`receive`, `poll`, `quiet_until`, ...) and
the constructors of what the backend makes, is the package's own. The other modules,
`esp32tl.interfaces.board`, `esp32tl.net.mqtt`, `esp32tl.bluetooth.peer`, `esp32tl.flash` and the
rest, are where the package keeps the names, which may move between them:
`from esp32tl.net.mqtt import Message` works today, but only `from esp32tl import Message` is
promised.

`import esp32tl` by itself imports no other module of the package. A name is imported from its
module at its first use, by `from esp32tl import Boot` or `esp32tl.Boot`, and `esp32tl.units` and
`esp32tl.recording` at theirs, so `import esp32tl` followed by `esp32tl.units.ms(5)` works. Any
other module has to be imported by its own name before it is used. `dir(esp32tl)` lists the public
names whether or not they have been used, type checkers see all of them, and a name that is not
there is an `AttributeError`, or an `ImportError` from `from esp32tl import ...`.
`esp32tl.__version__`, a `str`, is read from the installed package's metadata at its first use.

Each name is the class's own, and says what it belongs to where a bare one would not: `ConsoleLine`
beside `LineRoute`, the board profile's GPIO line; `HttpRequest`, what the HTTP
server was asked, `HttpResponse`, what it answers, and `HttpHangUp`, the end of a connection it does not answer; `StreamClose`, how a `StreamService` ends its connection; `MqttClient` of the broker, beside `TcpClient`, the test's side of a TCP connection it
opens; `ConnectionEnd`, how an MQTT connection ended, beside `ConnectionEnded`, the exception a
TCP connection the test opened raises once it has ended; `ModemCommand`, `ModemRestart`,
`ModemPower` and `ModeChange` of the modem's model. The model itself is a class named
`Modem`, exported as `ModemModel`, since `Modem` is the board's modem interface.

## The fixtures

`board` is the board, off until the test powers it on. The details below describe esp32sim.
On [serial](serial-backend-user.md#power-on-time-and-console), power-on is a reset, the clock
advances continuously in wall time, waits poll the running board, and UTC comes from the host.
Setup may already have flashed and booted the hardware.

On esp32sim, the boot and sleep histories (`board.boots`, `board.sleeps`) and the SD card histories
(`changes`, `refused`, `faulted` and each fault's `hits`) are
[read-only views that see later records](../guides/writing-tests.md#reading-a-history).

- `board.power_on(utc=None)` starts the run: the runner starts, the firmware boots, and the
  board's clock starts at 0, where it stays until the test waits. `utc`, a `datetime` with a
  timezone, is the world's time at power-on, `2026-01-01T12:00:00Z` unless given: `board.utc` and
  the GNSS receiver model's sentences are dated from it. On a board that is on it raises
  `BoardOff: the board is on already: call board.power_off() first`. After `board.power_off()` it
  switches the supply back on ([resets and power cycles](#resets-and-power-cycles)).
- `board.reset()` and `board.power_off()` reset the chip, through EN or warm as a panic, a
  watchdog or a brownout would (`kind`), and switch the board's supply off, at the board's time
  now; `board.boots` and `board.boot` are the chip's boots
  ([resets and power cycles](#resets-and-power-cycles)).
- `board.powered` is whether the supply is on, from `power_on()` to `power_off()`;
  `board.started`, whether the test has called `power_on()` at all.
- `board.wait(duration)` lets the board run for `duration` of its own time, and returns at
  exactly that instant: `board.wait(seconds(2.5))` moves `board.now` by 2.5 s.
- `board.wait_until(condition, within=duration)` lets the board run until `condition()`, a
  function of no arguments, returns something true, for at most `within` of the board's
  time, and returns what it returned. The condition is asked at once, then at every turn of the
  link: at least every 100 ms of the board's time, and at every other turn the link takes, such
  as the one at which a replayed sentence goes in. It runs in the test's thread while the board stands still, so it can
  read anything the test can. When `within` runs out it raises `NeverHappened`, an
  `AssertionError`, which names the condition by its description when it is a
  [described condition](#described-conditions), by `repr` when it is an object without a
  `__qualname__`, and otherwise by its qualified name:
  `the condition test_x.<locals>.<lambda> did not happen within 2 s: waited from 10 s to 12 s of the board's time`.
- `board.wait_for_wake(within=duration)` lets the board run to the chip's next boot, which must be
  a wake from deep sleep, and returns its `Boot`; `board.sleeps` are the chip's deep sleeps, when
  each began and what it armed to wake it, and `board.next_sleep()` a described condition for the
  next one ([waking from deep sleep](#waking-from-deep-sleep)).
- `board.next_boot(cause=None, *, uptime_zero=False)` is a [described condition](#described-conditions)
  for the chip's next boot, of any cause or of `cause` only, with `uptime_zero=True` only once its
  `uptime_zero` is known, for `board.wait_until`; `board.uptime_zero(boot)` is a held `Boot`'s
  `uptime_zero` as the backend knows it now
  ([resets and power cycles](#resets-and-power-cycles)).
- `board.now` is the board's time since the first power-on, a `Duration`; `board.utc` the
  world's time, the UTC instant at the first power-on plus `board.now`. Neither restarts at a
  reset or a power cycle.
- `board.utc_at(at)` is the world's time at the board's instant `at`, a `Duration`: the UTC
  instant at the first power-on plus `at`, so `board.utc_at(board.now) == board.utc`. `at` may be
  later than `board.now`, for a [model](#a-uarts-own-model) that dates what it sends ahead of the
  board. Like `board.now` and `board.utc`, it does not restart at a reset or a power cycle, and it
  answers after `board.power_off()` too, since the world's time runs on. It refuses an
  `at` that is not a `Duration` with
  `TypeError: board.utc_at takes a Duration, as seconds(5), not …`, as
  `board.utc_at takes a Duration, as seconds(2), not 2` for `2`, and one below 0 with
  `ValueError: board.utc_at takes a Duration of 0 or more, not -1 s`.
- Waiting, or reading `board.now`, `board.utc`, `board.utc_at(...)` or `board.boots`, before the
  first `board.power_on()` raises `BoardOff: the board is off; call board.power_on() first`. A
  board switched off by `board.power_off()` can be waited on.
- When the run ends while the test waits, because the runner exited or the harness found the link
  wrong, the wait raises `RunEnded`, which says when, as far as the harness knows, and why
  ([when the run ends](#what-a-failure-looks-like)).
- `board.app` is the `Build` (from `esp32tl`) the runner flashes, with its `directory`,
  `kind`, `flash_files`, `partition_table`, `app_image`, `elf` and `chip`
  ([builds](builds-technical.md#interfaces)).
- `board.profile` is the board profile the test runs on: `esp32-devkitc`, unless the
  `board_profile` marker selects another by bundled name or by
  `@pytest.mark.board_profile(path="boards/test-board.toml")`. A relative path starts at the test
  file's directory, also for inherited markers; strings and `pathlib.Path` are accepted.
  Name and path cannot be combined ([board profiles](board-profiles-user.md#choosing-a-profile)).
  A test that only reads it needs no `power_on()`, and no runner starts for it.
- `board.console_output` is every byte the firmware has printed on its console so far.
- `board.dut` is pytest-embedded's `Dut`, the same object as its `dut` fixture; its log,
  `dut.log`, still gets the runner's output. Do not call `dut.expect`: it waits in wall time while
  the board stands still, and times out.
- `dut.app`, from pytest-embedded's `dut` or `app` fixture, is pytest-embedded's base `App`,
  without `flash_files` or `target`: the backend runs no pytest-embedded service, so
  pytest-embedded builds nothing more. Use `board.app`.

Durations are `Duration`s, made by `ms()`, `seconds()`, `minutes()` and `hours()` from
`esp32tl.units` ([models and units](models-user.md#units)), 0 or more. A plain number raises
`TypeError`, as in `board.wait takes a Duration, as seconds(2.5), not 2.5`, and one below 0
`ValueError`, as in `board.wait takes a Duration of 0 or more, not -1 s`. An expect's `timeout` is
the exception: it takes a `Duration`, or a number of seconds as in pytest-embedded.

### Described conditions

`esp32tl.condition(find, description)` makes a condition for `board.wait_until` that speaks in the
test's words. `find` is a function of no arguments, as for any condition; `description` names
the event:

```python
from esp32tl import Condition, condition


def trip_end(broker: Broker, device: str) -> Condition[Message | None]:
    start = len(broker.messages)
    topic = f"fleet/{device}/trip/end"
    return condition(
        lambda: next((m for m in broker.messages[start:] if m.topic == topic), None),
        f"a trip/end from {device}",
    )


end = board.wait_until(trip_end(broker, "car-1"), within=minutes(3))
```

- Called, the condition calls `find` and returns what it returns. `repr` is the description,
  and `board.wait_until` names the condition by it, on both backends: in the run report,
  `waits up to 180 s for a trip/end from car-1`, and when it times out,
  `NeverHappened: a trip/end from car-1 did not happen within 180 s: waited from …`.
- It refuses to be read as a boolean, before and after a match:
  `assert trip_end(broker, "car-1")` raises
  `TypeError: call the condition 'a trip/end from car-1' with (), or pass it to board.wait_until`
  instead of passing on the truth of a function. The optional `service=` names it there instead
  of the description: `condition(find, "the next MQTT message", service="MQTT")` raises
  `TypeError: call the MQTT condition with (), or pass it to board.wait_until`.
- The optional `waiting=`, a function of no arguments, says why the event has not happened yet.
  It is called once, when a wait on the condition times out, on both backends, in the test's
  thread, as `find` is. On esp32sim the board is held while it runs; the serial backend's board
  keeps running, so what it reads may change meanwhile. What it returns, unless `None`, goes after the
  window's length, followed by `; `, and is the exception's `why`. With
  `waiting=lambda: None if broker.messages else "the broker has no message"`, the wait above times
  out as `NeverHappened: a trip/end from car-1 did not happen within 180 s: the broker has no
  message; waited from …`, and the run report has `: the broker has no message` after `did not
  happen within 180 s`. The TCP and HTTP
  conditions of the network use it to name the SYNs the device has not answered
  ([network](network-user.md#open-a-tcp-connection-to-the-device)).
- It is a frozen `esp32tl.Condition`, generic in what `find` returns, for annotating helpers.
  The conditions of the network's services, of TLS, of `lines.output(...).is_on`, `.is_off`
  and `.next_change()`, `lines.next_change()`, and `board.next_boot()` are the same type, and
  are annotated so: `broker.next_message(...)` is a `Condition[Message | None]`, which a helper
  typed `def wait(c: Condition[Message | None])` accepts.
- The package's own conditions take their shape from what they wait for: a `next_*` method for
  the next event, an `is_<state>` property for a state that holds now (`buzzer.is_on`), a
  property named for what has happened (`connection.established`), a method when the state takes
  an argument (`broker.is_subscribed(topic)`), and an action's method for its outcome
  (`central.read(uuid)`): [which shape a condition
  has](../guides/writing-tests.md#which-shape-a-condition-has).
- What it checks is up to `find`: the condition itself keeps nothing and consumes nothing; `find`
  may keep what it likes, as the package's own do. Capture a boundary, as `start` above, when the
  condition makes it, so that a message already received does not satisfy it. A wait on esp32sim
  calls `find` at every turn of the link, at least every 100 ms of the board's time, so a `find`
  that reads the whole history since `start` at each call costs, over a long wait on a busy
  history, time that grows with the square of its records. The package's own `next_*` conditions
  look at each poll only at what came since their last poll, including `board.next_boot()` on esp32sim.
- `find` that is not callable, a `description` that is not non-empty text, or an empty
  `service` raises `TypeError` at once, as
  `condition: description is '', not text naming the event`.

### Resets and power cycles

A test can reset the board and switch it off and on, as many times as it likes, in one run on one
clock:

```python
from esp32tl import Board
from esp32tl.units import minutes


def test_the_count_survives_a_power_cut(board: Board):
    board.power_on()
    board.console.expect_exact("boots: 1")
    board.power_off()
    board.wait(minutes(5))
    board.power_on()
    board.console.expect_exact("boots: 2")
    assert board.boot.reason == "POWERON_RESET"
```

- `board.reset()` pulses the chip's EN pin, as a board's reset button does: the ESP32 alone
  restarts, through a power-on reset, and the rest of the board keeps its power. On a board that
  is off it raises `BoardOff: the board is off: board.reset() resets a board that is on`.
- `board.reset(kind=...)` resets the chip warm instead, as the event `kind` names would, at the
  board's time now: the chip restarts as after its own panic, watchdog or brownout, and SRAM and
  the RTC memories (`RTC_NOINIT_ATTR`) keep what the firmware wrote there, and so do the RTC
  registers, but after `"rtc_wdt"` on the classic ESP32. The
  next boot finds the reset cause and the reset-reason hint ESP-IDF's own path leaves, so its
  `esp_reset_reason()` and `board.boot.idf_reason` are the kind's. `kind="en"`, the default, is
  the EN pulse above. A crash counter or a boot-loop guard in RTC memory, a clock carried across
  the reset, an OTA image that must roll back after it crashes, a report of the reset reason: a
  test reaches each of them without making the firmware panic or hang.

  | `kind` | ESP-IDF's path | Cause (the ROM's) | Hint | `boot.idf_reason` |
  |---|---|---|---|---|
  | `"en"` | the EN pin | 1, `POWERON_RESET` | 0 | `ESP_RST_POWERON` |
  | `"panic"` | the panic handler | 12, `SW_CPU_RESET` | `ESP_RST_PANIC` | `ESP_RST_PANIC` |
  | `"task_wdt"` | the task watchdog's panic | 12 | `ESP_RST_TASK_WDT` | `ESP_RST_TASK_WDT` |
  | `"int_wdt"` | the interrupt watchdog's panic | 12 | `ESP_RST_INT_WDT` | `ESP_RST_INT_WDT` |
  | `"rtc_wdt"` | the RTC watchdog, as the bootloader arms it | 16, `RTCWDT_RTC_RESET` | none, 0 | `ESP_RST_WDT` |
  | `"brownout"` | the brownout handler (`CONFIG_ESP_BROWNOUT_DET`) | 3, `SW_RESET` | `ESP_RST_BROWNOUT` | `ESP_RST_BROWNOUT` |

  The causes are the same on every chip esp32tl emulates (`RESET_REASON_CPU0_SW`,
  `RESET_REASON_SYS_RTC_WDT` and `RESET_REASON_CORE_SW` of each chip's
  `components/soc/<chip>/include/soc/reset_reasons.h`), and so is each kind's `idf_reason`. The
  hint is written as ESP-IDF writes it, `h | h << 16 | 0x80000000`. The firmware's handler does
  not run: the console shows no backtrace, no `Rebooting...` and no `Brownout detector was
  triggered`, and nothing the firmware does before such a reset, its shutdown handlers included,
  happens. `esp_restart()` is no kind for that reason: a test that wants it makes the firmware
  call it. The run's log says `board.reset(kind='panic')`. On the ESP32-S31, esp32sim makes SRAM
  and the LP memory again at every reset of the chip, the firmware's own too, so nothing in RAM
  or RTC memory survives one there. `"rtc_wdt"` is a reset of the RTC domain on the chip, which
  returns its registers and its timer to their power-on values and keeps RTC memory. On the
  classic ESP32 esp32sim does the same, as two ESP32-D0WDQ6 boards measured it
  (mikroverk/esp32sim#491): after `"rtc_wdt"` RTC_CNTL, its STORE registers and the RTC timer read
  as at power-on, and RTC memory, `RTC_NOINIT_ATTR` included, keeps what the firmware wrote
  ([`tests/test_rtc_watchdog.py`](../../tests/test_rtc_watchdog.py)). esp32sim's power-on values of
  about twenty RTC_CNTL registers differ from the chip's (`RTC_CNTL_STATE0` among them), and SENS
  and RTC_IO keep their contents, which was not measured on the chip. On the ESP32-S3, C3, C6 and
  P4 esp32sim's chip reset does not tell `"rtc_wdt"` from the others, so there the RTC registers
  and the RTC timer keep what they had, all but the hint register, which reads 0 as on the chip,
  and a firmware that reads an RTC register or the RTC timer after `ESP_RST_WDT` sees what it would
  not on the chip. Any other `kind` raises
  `ValueError: board.reset: kind is 'en', 'panic', 'task_wdt', 'int_wdt', 'rtc_wdt' or 'brownout',
  not 'sw'`, and resets nothing.

  ```python
  def test_a_panic_counts_in_rtc_memory(board: Board):
      board.power_on()
      board.console.expect_exact("crashes: 0")
      board.reset(kind="panic")
      board.console.expect_exact("crashes: 1")
      assert board.boot.idf_reason == "ESP_RST_PANIC"
  ```
- `board.power_off()` switches the board's supply off. The chip stops; the SD card in the slot,
  and the parts of the board a model stands for, the GNSS receiver and the modem, lose their power
  with it. The board's clock runs on: `board.wait` and `board.wait_until` work as before, and the
  world around the board, a broker or an access point, goes on in that time. Before the first
  `power_on()` it raises `BoardOff: the board is off; call board.power_on() first`, and on a board
  that is off already `BoardOff: the board is off already: call board.power_on() to switch it on`.
- `board.power_on()` after `power_off()` switches the supply back on at the board's time now, and
  the chip boots through a power-on reset. `utc` cannot be given again: `ValueError: power_on: utc
  is the world's time at the first power-on; it has run on since, and the board's clock with it`.
- Sources and taps are still given before the first `power_on()` only:
  `SourceError: uart.gnss: the board has been on: give an interface its source before
  board.power_on()`. `board.nvs()` is not: with the board off it writes the NVS the next boot
  finds, `merge=True` keeping what the firmware stored
  ([flash contents](flash-contents-user.md#change-nvs-between-two-boots)), and with the board on it
  raises `BoardOff: board.nvs: the board is on: call board.power_off() first, and write the flash
  while it is off`. `board.write_partition()` is not either, and raises the same with its own
  name while the board is on. What the firmware wrote to flash, a test reads with
  [`board.flash()`](flash-contents-user.md#read-the-flash-of-a-run), through both.
- `board.boots` is the chip's boots, in order, as `Boot`s (from `esp32tl`): `number`,
  1 for the first; `at`, the board's time the boot started, a `Duration`; `cause`, the reset cause
  the ROM reports for it (`RESET_REASON` in ESP-IDF's `esp32/rom/rtc.h`); and `reason`, its name,
  as the ROM prints it, such as `POWERON_RESET` (1) or `SW_CPU_RESET` (12, `esp_restart()`). The
  first boot is at 0 with cause 1; every reset adds one, whoever caused it: `board.reset()` and
  `power_on()` give cause 1, `board.reset(kind=...)` its kind's, the firmware and its watchdogs
  their own. `board.boot` is the last.
  A boot is there once the board has run into it: right after `board.reset()`, or the
  `power_on()` that follows a `power_off()`, `board.boot` is still the one before, until the test
  lets the board run, for as little as `board.wait(ms(1))`. A boot's `at` is the reset, before the ROM
  and the bootloader run, so what they write to flash, such as the OTA data, comes later
  ([when the bootloader writes the OTA data](flash-contents-user.md#read-the-flash-of-a-run)).
- `boot.idf_reason` is what ESP-IDF's `esp_reset_reason()` reports for the boot, by name:
  `ESP_RST_POWERON`, `ESP_RST_SW`, `ESP_RST_PANIC`, `ESP_RST_TASK_WDT`, `ESP_RST_DEEPSLEEP` and
  the rest of `esp_reset_reason_t`. It is what an ESP-IDF application, an Arduino-ESP32 one
  included, built with ESP-IDF v5.3 to v6.1 reports, not a property of the chip:
  `get_reset_reason()` of each chip's `components/esp_system/port/soc/<chip>/reset_reason.c`,
  the same in v5.3.6 (the classic ESP32, the S3 and C3), v5.5.4 (the C6 and P4) and v6.1 (the S31),
  the versions the validation images are built with. It needs more than `cause`: the ROM reports
  12 (`SW_CPU_RESET`) alike for `esp_restart()` and for a panic, and only the hint the boot before
  left in an RTC register (`RTC_RESET_CAUSE_REG`, `RTC_CNTL_STORE6` on the classic ESP32) tells
  them apart, as `ESP_RST_SW` and `ESP_RST_PANIC`. After a reset of cause 3 or 12 the hint gives
  `ESP_RST_PANIC`, `ESP_RST_INT_WDT`, `ESP_RST_TASK_WDT` or `ESP_RST_BROWNOUT`, and anything else,
  no hint included, gives `ESP_RST_SW`; every other cause gives the same name whatever the
  register holds. On esp32sim the runner reads the register at each reset
  ([protocol 5.5](../protocol.md#55-reset)), and on the classic ESP32, the S3, the C3 and the C6
  `firmware/reset_reasons` checks five of them against what the firmware printed: a power-on,
  `esp_restart()`, a panic, a task watchdog's panic and a wake from deep sleep, and each warm kind
  of `board.reset(kind=...)` too. A cause ESP-IDF does not map is
  `ESP_RST_UNKNOWN`, as `esp_reset_reason()` reports it: on the classic ESP32 4 (`OWDT_RESET`), 10
  (`INTRUSION_RESET`) and 14 (`EXT_CPU_RESET`, the APP CPU reset by the PRO CPU), on the S3 and
  the C3 6, 19 and 23 among others, on the P4 6, 8, 17, 21 and 27 among others. Where a chip's tables differ:

  | Cause | ESP32 | ESP32-S3 | ESP32-C3 | ESP32-C6 | ESP32-P4 | ESP32-S31 |
  |---|---|---|---|---|---|---|
  | 6 | `ESP_RST_SDIO` | `ESP_RST_UNKNOWN` | `ESP_RST_UNKNOWN` | `ESP_RST_SDIO` | `ESP_RST_UNKNOWN` | `ESP_RST_DEEPSLEEP` |
  | 7 | `ESP_RST_TASK_WDT` | `ESP_RST_TASK_WDT` | `ESP_RST_TASK_WDT` | `ESP_RST_TASK_WDT` | `ESP_RST_WDT` | `ESP_RST_TASK_WDT` |
  | 8 | `ESP_RST_INT_WDT` | `ESP_RST_INT_WDT` | `ESP_RST_INT_WDT` | `ESP_RST_INT_WDT` | `ESP_RST_UNKNOWN` | `ESP_RST_INT_WDT` |
  | 17 | `ESP_RST_UNKNOWN` | `ESP_RST_WDT` | `ESP_RST_WDT` | `ESP_RST_WDT` | `ESP_RST_UNKNOWN` | `ESP_RST_UNKNOWN` |
  | 18 | `ESP_RST_UNKNOWN` | `ESP_RST_WDT` | `ESP_RST_WDT` | `ESP_RST_WDT` | `ESP_RST_WDT` | `ESP_RST_WDT` |
  | 19 | `ESP_RST_UNKNOWN` | `ESP_RST_UNKNOWN` | `ESP_RST_UNKNOWN` | `ESP_RST_UNKNOWN` | `ESP_RST_PWR_GLITCH` | `ESP_RST_PWR_GLITCH` |
  | 20 | `ESP_RST_UNKNOWN` | `ESP_RST_UNKNOWN` | `ESP_RST_POWERON` | `ESP_RST_EFUSE` | `ESP_RST_EFUSE` | `ESP_RST_EFUSE` |
  | 21 | `ESP_RST_UNKNOWN` | `ESP_RST_USB` | `ESP_RST_USB` | `ESP_RST_USB` | `ESP_RST_UNKNOWN` | `ESP_RST_UNKNOWN` |
  | 22 | `ESP_RST_UNKNOWN` | `ESP_RST_USB` | `ESP_RST_USB` | `ESP_RST_USB` | `ESP_RST_USB` | `ESP_RST_USB` |
  | 23 | `ESP_RST_UNKNOWN` | `ESP_RST_UNKNOWN` | `ESP_RST_UNKNOWN` | `ESP_RST_UNKNOWN` | `ESP_RST_USB` | `ESP_RST_USB` |
  | 24 | `ESP_RST_UNKNOWN` | `ESP_RST_UNKNOWN` | `ESP_RST_UNKNOWN` | `ESP_RST_JTAG` | `ESP_RST_JTAG` | `ESP_RST_JTAG` |
  | 26 | `ESP_RST_UNKNOWN` | `ESP_RST_UNKNOWN` | `ESP_RST_UNKNOWN` | `ESP_RST_UNKNOWN` | `ESP_RST_CPU_LOCKUP` | `ESP_RST_CPU_LOCKUP` |

  On every chip 1 is `ESP_RST_POWERON`, 3 and 12 the software resets above, 5 `ESP_RST_DEEPSLEEP`,
  15 `ESP_RST_BROWNOUT`, and 9, 11, 13 and 16 `ESP_RST_WDT`. On the P4 an eFuse CRC reset, 20, is
  `ESP_RST_EFUSE` from chip revision v0.1 on, every revision esp32sim models; ESP-IDF says
  `ESP_RST_DEEPSLEEP` for it on v0.0, which esp32tl does not tell apart. `idf_reason` is
  `None` for a chip esp32tl has no table for, which no board profile names, and on the serial
  backend, which skips `board.boots`. It takes no part in comparing two boots, as `uptime_zero`.

  For a firmware that panics, the next boot:

  ```python
  booted = board.next_boot()
  boot = board.wait_until(booted, within=seconds(5))
  assert (boot.reason, boot.idf_reason) == ("SW_CPU_RESET", "ESP_RST_PANIC")
  ```

- `boot.uptime_zero` is where the boot's uptime counter, the one `esp_timer_get_time()` reads,
  counted zero on the board's clock, an `UptimeZero` (from `esp32tl`) of two
  `Duration`s, `earliest` and `latest`; `None` until the backend has seen the counter count, for a
  firmware that never starts it, and again once it counts from a zero that may lie before
  power-on, as a load of more than the run has lasted gives. A counter that stops keeps its zero,
  which still dates every stamp taken before the stop: a boot that went to deep sleep keeps the
  `uptime_zero` it had, and the wake's boot gets its own. A load while it counts, as ESP-IDF makes
  after a light sleep, gives the boot a new `uptime_zero`. A stamp of `uptime` the firmware took
  from the counter, an `esp_timer_get_time()` it sent, was taken between `earliest + uptime` and
  `latest + uptime` on the board's clock, the clock of `board.now`, the console's lines and the
  run's log. On esp32sim the runner reads the counter at every slice boundary ([protocol
  5.24](../protocol.md#524-uptime-ext-245)). On the classic ESP32 the zero is known to within a
  millisecond, the slice in which ESP-IDF started the counter, after the ROM, the bootloader and
  the application's start-up, some tens of milliseconds after `boot.at`: for
  `firmware/persistence`'s first boot, between 48 and 49 ms after power-on. A
  load while it counts is known to within two milliseconds. On the ESP32-S3, -C3 and -C6 the zero is
  known to within 60 ns, on the ESP32-P4 within 65 ns, and `earliest ≤ boot.at ≤ latest`: esp32sim does not model the
  application's reset of the counter, which counts from the reset; on the chip the zero comes at the
  application's start, as on the classic ESP32. On the ESP32-S31 `uptime_zero` stays `None`: the
  runner cannot tell the rate its counter counts at. After a load while the counter counts, `uptime_zero`
  is still the zero from before the load for up to two slices of the run, a millisecond each: a
  stamp the firmware sent in them, put on the board's clock with it, is off by what the load
  changed, for ESP-IDF's load after a light sleep, which makes up for the time asleep, by what the
  making up got wrong. `boot.uptime_zero` takes no part in comparing two boots.

  A `Boot` is a record of what was known when it was read, and frozen: one read before the zero
  was seen keeps `None`, and one read before a load keeps the zero from before it. The boot that
  `board.wait_until(board.next_boot(), ...)` and `board.wait_for_wake()` return was read at the
  first poll that saw the boot. On the classic ESP32 the counter counts some tens of milliseconds
  after the reset, so whether that `Boot` has the zero depends on where the link's turn that
  brought the reset ended: `board.wait_for_wake()`'s ends within a millisecond of it, so its boot
  has `None` for good; a turn of `board.wait_until` may run past the zero or stop before it, as
  at the end of a short `within` or of a `board.wait`. There are two ways to be sure of the zero:

  - `board.next_boot(uptime_zero=True)` returns the boot only once its zero is known, so the `Boot`
    the wait returns has it (below).
  - `board.uptime_zero(boot)` is the zero of a `Boot` the test holds, as the backend knows it now:
    the same as `board.boots[boot.number - 1].uptime_zero`, `None` while it is not known. Use it
    for the boot of a wake from deep sleep, for a stamp of an older boot, or after a load. A
    `boot` that is not a `Boot` raises `TypeError: board.uptime_zero: boot is 2, not a Boot from
    board.boots, board.next_boot() or board.wait_for_wake()`, and one whose `number`, `at` or
    `cause` is not that of this board's boot of its number raises `ValueError:
    board.uptime_zero: boot 3 at 2.5 s (reset cause 1) is not one of this board's 2 boots`.

  ```python
  from esp32tl.units import ms, seconds

  booted = board.next_boot(uptime_zero=True)
  printed = console.line(r"uptime_ms=(\d+)")
  board.reset()
  boot = board.wait_until(booted, within=seconds(1))
  line = board.wait_until(printed, within=seconds(5))
  zero = boot.uptime_zero
  assert zero is not None
  uptime = ms(int(line[1]))
  assert zero.earliest + uptime <= line.at <= zero.latest + uptime + ms(2)
  ```

  Both conditions are made before the reset: `console.line` matches only a line that ends after
  it is made, and the firmware may print its line in the same turn of the link that brought the
  zero. The firmware printed its uptime in whole milliseconds, rounded down, so the stamp can be up to
  1 ms early; the second millisecond is room for the time from its read of the counter to the end
  of the line, which `line.at` is the time of. A stamp in microseconds, read just before the line,
  needs less.

  Serial skips it with `board.boots` (the backend does not see the chip's resets).
- `board.next_boot(cause=None, *, uptime_zero=False)` is a [described condition](#described-conditions), a
  `Condition[Boot | None]`, for the first boot after the call: of any cause, or of `cause` only,
  a reset cause as a number such as `POWERON_RESET` (from `esp32tl`). A boot of
  another cause does not satisfy it, and a later one of `cause` still can; to check that the very
  next boot had a cause, wait on `board.next_boot()` and assert on its `reason`. It consumes
  nothing, and returns the same `Boot` each time it is asked. Make it before the call that causes
  the boot, as any `next_*` condition: before `board.reset()`, before `board.power_on()` (while the
  board is off is fine), or before what makes the firmware restart.

  ```python
  from esp32tl import POWERON_RESET

  booted = board.next_boot(POWERON_RESET)
  pressed = board.now
  board.reset()
  boot = board.wait_until(booted, within=seconds(1))
  assert boot.at == pressed
  ```

  A timeout names it, `NeverHappened: the next boot (POWERON_RESET) did not happen within 1 s:
  waited from …`, and so does the run report: `waits up to 1 s for the next boot (POWERON_RESET)`.
  Without `cause` it is `the next boot`; a cause `RESET_REASONS` does not name reads
  `the next boot (reset cause 42)`. With `uptime_zero=True` it returns the boot only while its
  `uptime_zero` is known, read again at each poll, and `None` before; it still waits on the first
  boot after the call (of `cause`), not on a later one whose zero is known. Its description ends
  `, with its uptime zero`: a boot whose zero never comes, on a firmware that never starts the
  counter, on the ESP32-S31, or a boot that resets again before its counter counts, times out as
  `NeverHappened: the next boot, with its uptime zero did not happen within 1 s: waited from …`.
  An `uptime_zero` that is not `True` or `False` raises `TypeError: board.next_boot: uptime_zero is
  1, not True or False`. A `cause` that is not a number raises `TypeError:
  board.next_boot: cause is 'POWERON_RESET', not a reset cause as a number, such as
  POWERON_RESET`, and before the first `power_on()` it raises `BoardOff` as `board.boots` does.
  `board.reset()` and `board.power_on()` return `None`, not this condition
  ([the decision](../decisions/harness.md#the-next-boot-is-a-condition-the-test-makes-reset-and-power_on-return-nothing)).
  For a wake from deep sleep use `board.wait_for_wake`, which takes no turn of the link through
  the sleep and fails on a boot that is no wake; `board.next_boot(DEEPSLEEP_RESET)` would be asked
  every 100 ms of the sleep and pass over other boots. The sleep before the wake is in
  `board.sleeps` ([waking from deep sleep](#waking-from-deep-sleep)): `wake.at` less the sleep's
  `latest` is the time the chip slept.
- Once the backend has the run's end, `board.reset()`, `board.power_off()` and
  `board.power_on()` raise `RunEnded` without waiting, as a wait does, and change nothing. In the
  moment between the runner's exit and the backend learning of it, a call still goes into the
  run's log, and the next wait raises `RunEnded`:
  `RunEnded: the run ended at 12 s before board.reset(): the runner exited with code 0; …`.
- Times stay on the board's clock: `board.now`, the console's lines, the run's log in a failed
  test's report and every tap's recording go on from the first power-on through every boot. What
  the firmware counts from its own boot, `esp_timer_get_time()` or the ESP-IDF log's
  milliseconds, starts again at each one: `board.now - board.boot.at` is the board's time since.
  `board.boot.at` is when the chip reset, not when its `esp_timer` counted zero; to put an
  `esp_timer_get_time()` the firmware sent on the board's clock, add it to
  `board.boot.uptime_zero`.

What each kind of restart keeps, on esp32sim:

| | The firmware restarts (`esp_restart()`, a watchdog), or `board.reset(kind=...)` | `board.reset()` | `board.power_off()`, `board.power_on()` |
|---|---|---|---|
| Reset cause | the firmware's, 12 for `esp_restart()`; the kind's | 1, `POWERON_RESET` | 1, `POWERON_RESET` |
| Flash: the app, NVS, OTA data, what the firmware wrote | kept | kept | kept |
| RAM, `.noinit` (`__NOINIT_ATTR`) included | kept, but on the ESP32-S31 | zeroed | zeroed |
| RTC memory (`RTC_NOINIT_ATTR`) | kept, but on the ESP32-S31 | zeroed | zeroed |
| PSRAM | zeroed | zeroed | zeroed |
| The RTC timer | runs on; after `"rtc_wdt"` it starts at 0 on the classic ESP32, as on the chip, and runs on on the other chips | starts at 0 | starts at 0 |
| SD card: its files | kept | kept | kept, but for a block whose delayed write the power went in, if its rule says so ([below](#cutting-the-power-in-the-middle-of-a-write)) |
| SD card: its state | kept | kept | uninitialised: the driver mounts it again |
| GNSS receiver model | sends on | sends on | silent while off; then sends again, with the fix the test gave it |
| Modem model | keeps its state | keeps its state | off: PPP and its TCP sessions end; it starts again on a PWRKEY pulse, or the test's `modem.power_on()` |
| A test's own model on a UART | goes on; its `chip_reset` tells it of the reset ([a part that restarts](#a-part-that-the-chips-reset-restarts)) | the same | goes on, also while off; its `supply` tells it of the supply, and its `chip_reset` of the reset at `power_on()` |
| Wi-Fi station | the access point keeps its side of the link | joins a fresh access point again | joins a fresh access point again |
| Simulated network: broker, HTTP server, DHCP | goes on | goes on | goes on |
| The test's levels on the lines | kept | kept | kept |
| `board.now`, `board.utc` | run on | run on | run on, also while off |

`RTC_DATA_ATTR` variables are no exception: ESP-IDF's bootloader loads them from the image at every
boot but a wake from deep sleep. The build's files are never written: the flash the firmware
writes to is the runner's copy, and
lasts as long as the run. esp32sim carries out each flash program and erase command whole, so a
power cut falls between two of them: torn writes are not modelled, nor is what a real chip's RAM
holds after a reset, which is zero here. A replay or a real device at the far end of a route is not
on the board's supply, and keeps sending. Bytes that reach the chip while it is off, or after a
reset before the firmware has set up its UART again, are lost, each such drop an `unrouted_rx`
warning in the link's report: from a replay or a real device, and from a model too, an answer or
a sentence that was on the line when the chip reset or the power went. An answer that a test's own
model has returned and that is due later than that reaches the new boot ([a part that
restarts](#a-part-that-the-chips-reset-restarts)). Every interface of a board profile is on the
board's supply ([board profiles](board-profiles-user.md#the-profiles-esp32tl-ships)).

On [serial](serial-backend-user.md#power-on-time-and-console), `board.reset()` pulses EN through
the adapter, and `board.reset(kind=...)` with any kind but `"en"`, `board.power_off()`,
`board.boots`, `board.next_boot()`, `board.wait_for_wake()`, `board.sleeps` and
`board.next_sleep()` skip the test.

### Failing a wait at an unexpected reset

When the firmware panics, overflows a task's stack, trips a watchdog or calls `esp_restart()` in
the middle of a test, a wait for what the firmware would have done next only runs to its deadline,
and fails with `NeverHappened` for something that was never going to come; a condition that the
reboot makes true, a line going off and on, may even pass. `board.watch_resets()` has the wait
fail where it happened instead:

```python
from esp32tl import Board


def test_the_edit_mode_expires(board: Board):
    board.watch_resets()
    board.power_on()
    board.console.expect_exact("edit mode expired", timeout=65)
```

```text
esp32tl.interfaces.board.UnexpectedReset: boot 2 at 10.812 s is SW_CPU_RESET, ESP_RST_PANIC: a reset the firmware caused, which board.watch_resets() does not allow; it interrupted the wait up to 65 s for 'edit mode expired' on the console. The console before it:
  10.803114000 s  ***ERROR*** A stack overflow in task ui has been detected.
  …
  10.811960000 s  Rebooting...
```

- `board.watch_resets(*, allow=())` may be called before or after `board.power_on()`. From the
  call on, every boot the firmware causes that `allow` does not name makes the test's wait raise
  `UnexpectedReset` (from `esp32tl`): the firmware runs only while the test waits, so a reset
  always comes during a wait, and that wait raises it.
  Called again, it replaces `allow`. `board.stop_watching_resets()` ends it, and drops an error no
  wait has raised yet.
- Never unexpected, without `allow`: a boot from the test's own `board.reset()`, of any `kind`;
  the power-on reset after the test's `board.power_on()` that follows a `power_off()`; and a wake
  from deep sleep (`DEEPSLEEP_RESET`) after a sleep `board.sleeps` holds for the boot before it,
  on every chip.
- `allow` names the resets the test expects of its firmware, by what `esp_reset_reason()` reports,
  matched against [`boot.idf_reason`](#resets-and-power-cycles): `"ESP_RST_SW"` for
  `esp_restart()`, `"ESP_RST_PANIC"`, `"ESP_RST_TASK_WDT"`, `"ESP_RST_INT_WDT"`, `"ESP_RST_WDT"`,
  `"ESP_RST_BROWNOUT"` and the rest of `esp_reset_reason_t`; or by the ROM's name, matched
  against `boot.reason`, as `"SW_CPU_RESET"` (any name of `RESET_REASONS`), which allows every
  boot of that cause: `esp_restart()` and a panic alike. A name that is neither raises
  `ValueError: board.watch_resets: 'ESP_RST_FOO' is not a reset reason; allow takes esp_reset_reason() names, as ESP_RST_SW, or the ROM's, as SW_CPU_RESET`,
  and a string instead of a list of them raises `TypeError`. Either leaves watching as it was.
- The error comes at the first turn of the link after the reset, before the wait asks its
  condition again: a condition the reboot made true does not hide it. For a wait on a condition,
  `board.wait_until`, `board.wait_on_clock`, the console's `expect` and `expect_exact`, and the
  waits of the network, the broker and the Bluetooth peers, that is within 100 ms of the board's
  time after the reset; for `board.wait_for_wake()` within 1 ms; a `board.wait(duration)` raises
  it at its end, or at an earlier turn something else gave. Only the first such reset before a
  wait raises: the wait that raised it took it, and the next wait goes on.
- `UnexpectedReset` is an `AssertionError`, as `NeverHappened` is. `error.boot` is the new boot, a
  [`Boot`](#resets-and-power-cycles); `error.console` the lines the boot before it printed, the
  last 30 at most, as `ConsoleLine`s: what carries `Guru Meditation Error`, `***ERROR*** A stack
  overflow in task …`, `abort() was called at PC 0x…` and the backtrace, which come from ESP-IDF,
  not from esp32tl; and `error.waiting` the wait it interrupted, as `the wait up to 65 s for 'edit
  mode expired' on the console`, `board.wait(5 s)` or `the wait up to 5 s for a wake from deep
  sleep`. The message, above, names all three, each line with its board's time as the run on the
  board's clock shows it, or ends `Boot 1 printed no line on the console before it.` The run's log
  says `board.watch_resets()`, or `board.watch_resets(allow=['ESP_RST_SW'])`, as a test step, and
  `boot 2: not allowed by board.watch_resets(); the wait up to 65 s for 'edit mode expired' on the console ends`
  where the wait ended.
- The check consumes nothing: no console cursor moves, `console.expect` still finds what the boot
  before printed, and a `board.next_boot()` or `board.next_sleep()` made before the reset still
  returns what came after it.
- `board.wait_for_wake()` while watching: a wake stays expected; a boot through another reset that
  `allow` does not name raises `UnexpectedReset` instead of its `AssertionError: board.wait_for_wake:
  boot 2 at … is SW_CPU_RESET (reset cause 12), not a wake from deep sleep (DEEPSLEEP_RESET)`, which
  it still raises for one `allow` names.
- A safety net at the `board` fixture's teardown: a reset the harness takes in after the test's
  last wait returned, which the link does not do while it holds the run, fails the test there with
  the same `UnexpectedReset`, `waiting` `None`, its message ending `no wait of the test's raised it
  before the test ended.` Only the end of the run can bring one, and a test that waited then got
  its own error already: a test that has failed gets no second error.

A test about its firmware's restart allows it, and still fails on a panic:

```python
from esp32tl import Board


def test_the_settings_apply_after_the_restart(board: Board):
    board.watch_resets(allow=["ESP_RST_SW"])
    board.power_on()
    board.console.write("set mode=2\n")
    board.console.expect_exact("restarting to apply")
    board.console.expect_exact("mode=2")
```

For a whole suite, `esp32tl_watch_resets = true` in the [project defaults](#project-defaults) calls
`board.watch_resets()` for every test that uses `board`, before its body runs; a test that expects a
reset of its firmware calls `board.watch_resets(allow=[...])` itself, or
`board.stop_watching_resets()`.

On [serial](serial-backend-user.md#power-on-time-and-console), which does not see the chip's resets,
`board.watch_resets()` checks `allow` and watches nothing: it does not skip the test, so that a
suite that watches runs on hardware too, and the backend's report says so once:
`serial: the backend does not see the chip's resets; board.watch_resets() watches nothing`.

### The console

`console` is the firmware's console, read and written on the board's clock: its UART0, or the
chip's USB-Serial/JTAG controller on a board profile with `console = "usb-serial-jtag"`
([board profiles](board-profiles-user.md#a-console-on-usb-serialjtag)), with the same methods either
way. On the ESP32-P4 and the ESP32-S31, UART0 is the console without its pins: what the test writes
goes into the firmware's UART0 from the board's time it wrote it on, as fast as UART0 takes it,
and the output's times are those of the runner's slices, at most 1 ms late ([esp32sim backend](esp32sim-backend-user.md#the-esp32-p4-and-the-esp32-s31)):

- `console.expect(pattern, timeout=30, *, return_what_before_match=False)` lets the board run until
  `pattern` appears on the console after the last match, for at most `timeout` of the board's time,
  a `Duration` or a number of seconds, and returns the `re.Match`, on bytes, for a pattern given as
  text too, as pytest-embedded's does: `match.group(1)` is `bytes`, and `.decode()` makes it text.
  For a value printed on a line, `console.line(pattern)`, below, matches the line's text and gives
  `str` groups. `pattern` is a regular
  expression, as a string, bytes or a compiled pattern, or a list of them, which matches whichever
  appears first. A string or bytes compiles with `re.DOTALL`, as pexpect compiles it, so `.` matches
  across lines, and `^` matches where the last match ended. A compiled pattern keeps its own flags,
  where pexpect drops them from a compiled string pattern. With `return_what_before_match=True` it
  returns the bytes between the last match and this one. These are pytest-embedded's names, its
  search from the end of the last match and its return values.
- `console.expect_exact(pattern, ...)` is the same with strings or bytes found as they are, not as
  regular expressions.
- `console.expect(pexpect.EOF)` waits for the end of the run and returns what the console printed
  after the last match, without trailing whitespace; `pexpect.EOF` may also be one pattern of a
  list.
- A pattern that does not appear within `timeout` raises `NeverHappened`:
  `'fix' on the console did not happen within 30 s: waited from 0 s to 30 s of the board's time`.
  A run that ends first raises `RunEnded`.
- An expect before `board.power_on()` raises `BoardOff`.
- An expect from inside a handler of the network's, as the broker's
  [`on_publish`](network-user.md#answer-the-devices-publications) or the HTTP server's
  [handler](network-user.md#a-handler-computes-the-response), raises `RuntimeError` at once:
  `console.expect: called from the broker's on_publish handler for 'dev/+/req': a handler must not
  wait` (`console.expect_exact: …` for the other). `console.write` and `console.sendline` from one
  raise `RuntimeError` too, ending `a handler must not call the board`, and so do `lines.drive`,
  `lines.release`, `wifi.access_point_off()`, `wifi.access_point_on()`, `wifi.station_off()` and
  `wifi.station_on()`.
- `console.line(pattern)` is a condition for `board.wait_until`: the first console line that
  ends from now on and matches `pattern`, a regular expression on the line's text, as a string or
  compiled. `board.wait_until(console.line(r"^fix lat=(?P<lat>\S+)"), within=seconds(2))` returns
  a `ConsoleLine`, whose `at` is the board's time its line ending came at, `text` the line without its
  line ending and without ESP-IDF's colour codes, and `line["lat"]` or `line[1]` a group of the
  match. One that does not come raises
  `NeverHappened: a console line matching '^fix lat=(?P<lat>\\S+)' did not happen within 2 s: …`,
  the pattern as Python's `repr` writes it, its backslashes doubled.
  Once it has found a line, the same condition looks after it, so asking it again in a loop
  finds the next one.
- `console.lines(pattern=None, *, since=None)` is the list of lines printed so far, those that
  ended at `since` or later when it is given, and those that match `pattern` when it is given:
  `console.lines(since=lost_at) == []` says nothing was printed since. A line not ended yet is not
  in it. `line` and `lines` do not move `expect`'s search, nor it theirs.
- pytest-embedded's `expect_all` and `not_matching` are not there.

### Typing on the console

After `board.power_on()`, `board.console.write(data)` accepts bytes or UTF-8 text.
`board.console.sendline(line)` accepts the same types and appends LF (`\n`). Neither waits for
an answer; use `expect_exact` or `expect` afterwards:

```python
board.power_on()
board.console.expect_exact("console_repl>")
board.console.sendline("help")
board.console.expect_exact("Print the summary of all registered commands")
```

On esp32sim writes enter GPIO 3 at the current board instant in the next link poll, paced at
115200 baud. The board advances when the test waits. The rate does not follow the guest's UART
configuration: mismatches raise `frm_err`; FIFO overflow and missing routes retain the existing
UART warnings in the report. On serial, writes go directly to the open port at its configured
baud. Console taps include both test input (`in`) and firmware output (`out`).

### The UART routes

`gnss` is the far end of the board profile's `uart.gnss` route:

- `gnss.replay(path)` replays a recording into it, at the recording's times, from power-on. It
  must come before `board.power_on()`. The path is relative to the test file's directory. What it
  does, and what it refuses, is in [replay](replay-user.md).
- `gnss.fix(at=...)`, `gnss.move(...)`, `gnss.lose_fix()` and the receiver model's other calls put a
  receiver the test describes there instead, a GPS-only one, or with `fix(systems=...)` one of
  [several satellite systems](models-user.md#several-satellite-systems). The first of them that
  succeeds makes the receiver, and must come before `board.power_on()`; every later one changes it
  from the board's current instant ([models and units](models-user.md#the-gnss-receiver)). Reading
  `gnss.position` or `gnss.casic_frames` makes no receiver.
- `gnss.real(port)` puts a device on a host serial port there, and the whole run on the wall clock
  ([real source](real-source-user.md)). Only on `esp32sim`: `serial` skips the test at the call.
- One source per test: a model call after `gnss.replay`, or a replay after a model call, raises
  `SourceError`.
- `gnss.tap(path)` records what crosses the route from power-on, both ways, and writes it to
  `path` as a recording once the run has ended. It must come before `board.power_on()` too, and
  goes with a replay, a receiver or nothing at the far end. What it writes is in
  [taps and the run report](run-report-user.md).
- Until the test gives it a source, the route is on the link, listening and silent. So is every
  other UART route of the profile.
- On a board profile without `uart.gnss`, `board.gnss` raises
  `BackendError: the board profile {name} has no uart.gnss; its interfaces are {interfaces}` where
  the test body reaches it, and the `gnss` fixture is an error at setup with the same message after
  `esp32sim: ` ([where it fails](#one-board-and-its-interfaces)). Both profiles esp32tl ships have
  the route.

`board.uart(role)` is the same for any `uart.<role>` route of the profile: `gnss` is
`board.uart("gnss")`. It takes `replay(path)`, `real(port)` and `tap(path)` as `gnss` does, and
`model(source)`, a model the test wrote ([a UART's own model](#a-uarts-own-model)).

### The SD card

`board.sd_card` (also the `sd_card` fixture) is the profile's slot, empty until insertion.
For a test running `firmware/sdspi`, prepare and inspect its FAT contents through the library:

```python
def test_the_example_writes_its_files_into_the_image(board: Board):
    card = (
        board.sd_card.image(size_mb=32)
        .with_text("foo.txt", "from the test\n")
        .with_bytes("config.bin", b"\x01\x02")
        .build()
    )
    board.sd_card.insert(card)
    board.power_on()
    board.console.expect_exact("example: Card unmounted", timeout=5)
    assert card.read_text("foo.txt") == "Hello SIMSD!\n"
    assert card.read_bytes("config.bin") == b"\x01\x02"
```

- `image(size_mb=32, cluster_kb=None)` starts a builder. `size_mb` is a whole number from 1 to
  1048576 MiB (1 TiB), or `ValueError`: `size_mb must be a whole number from 1 to 1048576 (MiB)`.
  `insert` takes larger images, up to 2 TiB, made elsewhere. The image is sparse: a card of 32 GiB
  with 32 KiB clusters takes 8 MiB of disk until the firmware writes to it, and one of 1 TiB 256 MiB.
- `cluster_kb` is the size of the clusters, without it mformat's choice (4 KiB at 512 MiB, 32 KiB
  from 32 GiB on), or `ValueError`: `cluster_kb must be one of 1, 2, 4, 8, 16, 32, 64 (KiB)`. From
  512 MiB on the card is FAT32, and a FAT32 file system has 65525 to 268435445 clusters, so that a
  cluster too large for the card, or too small, is refused:
  `a FAT32 card of 512 MiB with 64 KiB clusters has 8190 clusters; FAT32 takes 65525 to 268435445: choose another size_mb or cluster_kb`.
  Below 512 MiB mformat chooses the FAT that suits the count. `minfo -i IMAGE ::` shows them.
  `with_text(name, contents, encoding="utf-8")` and `with_bytes(name, contents)` declare initial
  files and return the same builder. Subdirectories are created automatically. Paths are relative
  with `/` separators; traversal, wildcards (`*`, `?`, `[` and `]`), FAT-invalid characters and
  case-insensitive file collisions are refused with `ValueError`. Readers and listings reject
  the same path syntax, including literal names containing brackets created outside this API.
- `build()` creates a fresh FAT image each time, without inserting it, before power-on or after
  it, for a card to put in while the firmware runs. Existing builds are unaffected by later
  builder changes. The same builds in the same order give the same bytes in every run, whatever
  the host's clock and time zone say: every file and directory the builder writes, with its `.`
  and `..`, is dated 1980-01-01 00:00, the earliest FAT holds, and the volume serial number of
  the n-th card a slot builds is `E32D` followed by n in four hex digits, `E32D-0001` for the
  first, as `mdir` shows it, so that two cards of one test still differ. The builder uses mtools
  (`mformat`, `mcopy`, `mtype`, `mdir`); install it with `brew install mtools` or
  `sudo apt-get install mtools`. Missing commands raise `SourceError`, for example
  `sd_card: missing mformat, mcopy, mtype, mdir; install mtools`.
- `card.read_text(name, encoding="utf-8")` and `card.read_bytes(name)` reopen the current image
  every time, so they see firmware writes. Text decoding preserves line endings, including CRLF.
  Wait for firmware to finish and close a write before reading: the readers never mount the image
  or keep its FAT between calls, and a file the firmware has not closed may not be on the card
  yet, whether the card is in the slot or has been taken out
  ([safe image inspection](#taking-the-card-out-and-putting-one-in)). Missing paths raise
  `FileNotFoundError`; reading a directory raises `IsADirectoryError`. Passing a file as a parent
  directory raises `NotADirectoryError`. `card.list_files(directory="")` returns sorted immediate
  filenames, excluding subdirectories, at the root or a specified relative directory; a file
  argument raises `NotADirectoryError`, and a missing directory raises `FileNotFoundError`.
  These exceptions carry the card-relative path in `filename`. Tool failures, including an
  unreadable FAT filesystem, remain `SourceError` naming the command and its stderr.
- `card.blocks(name)` returns the card blocks that hold the file or directory `name` on the image
  as it is at the call, as a tuple of `range`s of 512-byte blocks, the numbers `fail`, `delay` and
  `observe` take in `blocks=` ([below](#making-the-card-fail-or-slow-down)): the file's clusters
  in the order of its cluster chain, neighbouring clusters merged into one range. A file's last
  cluster is whole, also where the file ends before it. `""` or `"/"` is the root directory: on
  FAT12 and FAT16 its fixed region, on FAT32 its cluster chain. An empty file holds no cluster and
  gives `()`. The name matches case-insensitively, by its long name or by its 8.3 name, as FatFs
  on the firmware does: `blocks("ALONGN~1.TXT")` finds the file `A Long Name.txt`, which
  `read_bytes` finds by its long name only. A missing path raises `FileNotFoundError`, a file used
  as a parent `NotADirectoryError`, and a path the readers refuse `ValueError`, as they do.
- The result is a tuple, and a rule's `blocks=` takes one `range`: give a rule for each range,
  each with its own `count`. A fragmented file, a directory of more than one cluster, FAT32's root
  and the two copies of the FAT are more than one range; the copies lie next to each other, so
  `range(layout.fats[0].start, layout.fats[-1].stop)` covers both.
- `card.layout` is a `CardLayout`, the regions of the file system in blocks: `fats`, one `range`
  per copy of the FAT, which is where a cluster is allocated and freed; `root`, the fixed root
  region of FAT12 and FAT16, or `None` on FAT32; `data`, from the first data block to the end of
  the file system; and `cluster_blocks`, the blocks of a cluster. Below `fats[0].start` are the
  boot sector and, on FAT32, its FSInfo sector and the backup boot sector. The builder's cards are
  FAT12 on the smallest sizes, FAT16 at the default 32 MiB and FAT32 from 512 MiB.
- Both read the image file itself and need no tool. They take the file system to start at block
  0, without a partition table, as the builder makes it. An image that starts with a partition
  table, as ESP-IDF writes when the firmware formats the card (`format_if_mount_failed`,
  `esp_vfs_fat_sdcard_format`), raises `SourceError`:
  `sd_card: PATH holds no FAT file system at block 0: it starts with a partition table`; one with
  no FAT boot sector there names what is wrong, as
  `sd_card: PATH holds no FAT file system at block 0: its boot sector has no 55 AA signature`.
  A broken cluster chain raises `sd_card: the cluster chain of NAME on the card is broken`.
- **What the blocks can tell, and what they cannot.** The mapping is the image's at the moment of
  the call, not a file's future. A file the firmware has not created yet has no blocks, and the
  clusters it gets are allocated as it writes. Its directory entry and the FAT may reach the card
  only when the firmware syncs or closes the file: ESP-IDF's FatFs keeps one sector of the FAT or
  of a directory in its window and writes it when it moves to another sector, and at `f_sync` and
  `f_close` (`sync_window`, `move_window`, `sync_fs` in `components/fatfs/src/ff.c`, ESP-IDF
  v5.3.6). So the card never reports file events, a file created, resized, renamed or deleted:
  the card sees blocks, and the instant a block is written is not the instant of the file
  operation. What does work:
  - aim a rule at the blocks of a directory, where a file's entry is created, its size updated,
    and the entry renamed or deleted;
  - aim one at the blocks of a file that already exists, for an overwrite, or at the FAT;
  - map the hits of an `observe` to files after the run, from the final image. A run is
    deterministic, so the same writes come at the same positions in the next run, and a later
    test can cut the power at the k-th write of a given file.

  ```python
  def test_power_lost_while_the_log_is_created(board: Board):
      card = board.sd_card.image(size_mb=32).build()
      board.sd_card.insert(card)
      (root,) = card.blocks("")  # FAT16: the fixed root region
      entry = board.sd_card.observe("write", blocks=root, count=1)
      board.power_on()
      board.wait_until(lambda: entry.hits, within=seconds(5))
      board.power_off()  # right after the firmware wrote the new file's entry
      assert "LOG.TXT" in card.list_files()
  ```
- `card.path` is the host image path; the object also supports `os.fspath`. Images created by the
  builder are removed when the board closes, even when never inserted or when the test fails.
  Read or copy results before teardown. Later reader/builder calls raise
  `sd_card: the board is closed`. Externally supplied image paths are never deleted.
- On serial, starting a builder skips just like inserting a model card. These APIs prepare the
  simulator's storage; they do not format a physical card.

- `sd_card.insert(image)` puts a card holding the image file in the empty slot, and returns the
  image's absolute path. Before `board.power_on()` the card is in from power-on; after it, from
  the board's current instant ([below](#taking-the-card-out-and-putting-one-in)). The path is relative to the test
  file's directory. The image is a whole number of 512 KiB units, up to 2 TiB, readable and
  writable; what is in it is the test's,
  usually a FAT file system made with mtools (`mformat`, `mcopy`).
- On `esp32sim` the card is the runner's model of an SD card in SPI mode, on the slot's pins
  ([runner](runner-user.md#put-an-sd-card-in)). It writes what the firmware writes into the file
  as it goes, so the test reads the image back with `CardImage` or mtools once the firmware
  is done. Builder-owned images remain available until the board closes; external images also
  survive teardown. Copy the image first to keep it as it was.
- Without `insert`, the slot is empty, as a board with no card in it: ESP-IDF's driver times out
  (`ESP_ERR_TIMEOUT`).
- `insert` refuses, with `SourceError`: a slot that holds a card
  (`sd_card has a card already: remove it first`), an image that is not there
  (`sd_card: no image at PATH: No such file or directory`) or not a file
  (`sd_card: PATH is not a file`), one of another size
  (`sd_card: PATH has N bytes; an SD card image is a whole number of 512 KiB units`), one above
  2 TiB (`sd_card: PATH has N bytes; an SD card image is at most 2 TiB`), and one the test cannot
  read and write (`sd_card: PATH cannot be read and written: the card writes into it`), and a
  file a route replays from or is tapped into
  (`sd_card: cannot hold PATH: it is the tap of uart.gnss`). A tap into the card's image is
  refused the same way ([taps](run-report-user.md#when-the-test-gets-it-wrong)).
- The report of the run names the card the run had in the slot at its end,
  `sd_card: a card holding PATH`, or `sd_card: empty`, then each change the runner applied while
  the board was on, as `  0.300000000 s  taken out` and `  0.800000000 s  PATH put in`, then a
  card the runner refused, as `  0.900000000 s  refused: PATH put in`, then each change the test
  made that the run ended before, as `  0.900000000 s  not reached: taken out`. The
  `esp32sim_link` property has `sd_card`, `{"image": PATH, "changes": [{"t_ns": T, "image": PATH
  or None}, ...], "refused": [...], "not_reached": [...], "faults": [...]}`
  ([the run report](run-report-user.md)).
- On a board profile without a slot, `board.sd_card` raises `BackendError` where the test body
  reaches it, and the `sd_card` fixture is an error at setup
  ([where it fails](#one-board-and-its-interfaces)), with the message after `esp32sim: `:
  `esp32sim: the board profile gps-alarm-clock has no sd_card; its interfaces are console, uart.gnss, lines.alarm, wifi, bluetooth, display`.

#### Keeping a prepared card

Firmware that prepares a card on its first mount, preallocating files say, spends that time on every
fresh card: 56 s of the board's time and 20 s of wall time on one firmware and a 2048 MiB card. The
`card_cache` fixture keeps the card a test prepared, for the tests after it and the sessions after
this one:

```python
def test_logs_to_a_prepared_card(board, card_cache):
    card = card_cache.get("first-mount")
    if card is None:
        card = board.sd_card.image(size_mb=32768, cluster_kb=32).build()
        board.sd_card.insert(card)
        board.power_on()
        board.console.expect_exact("logger: card ready")
        board.power_off()
        card_cache.put("first-mount", card)
    else:
        board.sd_card.insert(card)
    board.power_on()
    ...
```

- `card_cache.get(name)` returns a `CardImage`, a clone of the card kept as `name` for this
  application, in the same temporary directory as the builder's images and gone when the board
  closes; or `None`, when no card is kept: never put, evicted, or put by another build. The key is
  the name and the SHA-256 of the app image, so a new build of the firmware starts again. Anything
  else that shapes the card, its size, the board profile or what `board.nvs(...)` gave the firmware,
  belongs in the name.
- The clone is the test's own. The image in the slot still writes through, and what the firmware
  writes reaches that clone only: not the cache, nor another clone.
- `card_cache.put(name, image)` keeps a copy of the image, a `CardImage` or a path relative to the
  test file's directory, in place of one kept before. What the firmware writes to the image after
  that is not kept. Power the board off first, or take the card out: a card in the slot of a board
  that is on is refused, because the firmware may have files open on it:
  `card_cache: 'first-mount': PATH is in the slot of a board that is on: call board.power_off() first`.
  Nor is a missing image kept (`card_cache: 'first-mount': no image at PATH`).
  After a power cut [in the middle of a write](#cutting-the-power-in-the-middle-of-a-write) that a
  rule with `on_power_loss="old"` delays, call `board.wait(ms(1))` before `put`: until the board runs
  again the image holds the new block, and that is what `put` would keep, without an error. A block
  that the cut left `"unreadable"` is not kept as one: in the clone it is the new block, and can be
  read.
- **A miss costs one more boot.** A test that counts boots, or reads `board.boots`, allows for the
  boot that prepares the card, or powers the board off and asserts on what comes after. The cache
  holds the card alone: NVS and the rest of the flash start as they always do.
- The cards take at most `esp32tl_card_cache_mib` MiB of disk, an ini option, 4096 by default,
  counted from what the files have allocated rather than from their size. When a card needs room,
  those least recently used go first, and using one with `get` counts. A card that alone is above
  the limit is refused, and evicts nothing:
  `card_cache: 'first-mount' needs N bytes on disk; the limit is M: raise esp32tl_card_cache_mib`,
  with both in bytes. Anything but a whole number of MiB from 1 is a usage error:
  `esp32tl_card_cache_mib must be a whole number of MiB, not 'none'`.
- The cards are in pytest's cache, `.pytest_cache/d/esp32tl-card-cache/`, which `--cache-clear`
  empties. Under `-p no:cacheprovider` they last for the session. A card appears whole under its
  name, and pytest-xdist's workers, or another session, may share the directory.
- `card_cache` is a session fixture that works on the test's board: a test that uses it without
  `board` gets `card_cache: no board is running: use it in a test that uses board`.
- On serial the fixture works and `sd_card.insert` skips, as it does for any other image.

#### Taking the card out and putting one in

`sd_card.remove()` takes the card out of the slot and returns its image's absolute path;
`sd_card.insert(image)` puts one in. Before `board.power_on()`, `remove()` takes back an
`insert`, so that the slot is empty at power-on. After it, both act at the board's current
instant, `board.now`, as a hand would: the firmware sees the change the next time it talks to the
card. They return at once; the change reaches the firmware when the test next waits.

```python
def test_writes_go_on_on_the_card_put_in(board: Board):
    first = board.sd_card.image(size_mb=32).build()
    board.sd_card.insert(first)
    board.power_on()
    board.console.expect_exact("sd_remount: wrote 3", timeout=10)
    board.sd_card.remove()
    board.console.expect_exact("sd_remount: write failed", timeout=10)
    second = board.sd_card.image(size_mb=32).build()
    board.sd_card.insert(second)
    board.console.expect_exact("sd_remount: mounted 2", timeout=10)
```

- The change happens between two of the chip's SPI transactions, never inside one. With the slot
  empty, every byte the firmware reads from the card is `0xff`, as on a board whose MISO line is
  pulled up with nothing on it: a command gets no answer and ESP-IDF's driver times out, and a
  file system call on the mounted card fails with an I/O error (`EIO`). The firmware learns of
  the removal that way only: the slot has no card-detect line.
- What the card had written stays in its image: every block the card took before it came out, but for
  one that a rule of the test's still delayed and
  [lost with the power](#cutting-the-power-in-the-middle-of-a-write). What the firmware had not
  finished, a file not closed, a block on its way, a directory entry not updated yet, is not written
  for it. The file system on the image is as the firmware left it at that instant, which need not be
  consistent. A firmware that closes each file before it moves on leaves only closed files.
- A card that goes in is a card just powered: the firmware must initialise and mount it again
  (`esp_vfs_fat_sdspi_mount`), as after a power-on. A firmware that latches its first storage
  error, as the `sd_data_logger` example does, stays latched. The same image can go in again
  after it came out, and so can another; two images of the same size read as the same card (the
  card's identity comes from its size).
- `remove()` and `insert(image)` also work between `board.power_off()` and the next
  `board.power_on()`, as a hand swaps a card on a board that is off: the firmware that boots then
  finds the card that is in the slot. They act at `board.now`, which runs on while the board is
  off, and reach the run when the test next waits.
- Every insertion checks the image as before power-on, and that no route replays from it or taps
  into it. The image is the card's while it is in the slot; once it is out, the test may read it,
  change it or delete it: the runner has closed it before the firmware runs on. Only with a write
  under way that a rule with `on_power_loss="old"` delays, wait first, until `sd_card.changes` shows
  the removal: the runner puts the old block back when the board next runs.
- `remove()` refuses an empty slot with `SourceError` (`sd_card is empty: there is no card to
  remove`).
- `sd_card.changes` lists what the slot held after each change made with the board on, as
  `CardChange(t, image)`, `image` `None` for an empty slot, once the runner has applied it: the
  test reads it after a wait. `t` is the first slice boundary at or after the instant the test
  made the change, at most an emulated millisecond later. `sd_card.held` is the image of the
  card the run has, from those changes; `sd_card.refused` is the change the runner refused, and
  `sd_card.not_reached` the changes it has not applied yet, both as `CardChange(t, image)` too;
  `sd_card.image_path` is the card as the test last put it. A change made just before the test
  ends, without a wait after it, never reaches the run. The runner refuses a card it cannot
  open, as when the image was deleted after `insert`; the run then fails with
  `sd_card: the runner refused the card at T ns: PATH: ERROR`.
- **Reading a card safely.** `CardImage.read_bytes`, `read_text` and `list_files` read the image
  as it is on the host when they are called, whether the card is in or out. While the test is
  not waiting the firmware does not run, so the image does not change under a read; but it holds
  only what the firmware has written. Wait until the firmware has closed its file, by its console
  or a line it drives, before you read; taking the card out does not finish a write. After a power
  cut in a write that a rule with `on_power_loss="old"` delays, wait once more, `board.wait(ms(1))`:
  only then is the old block back ([below](#cutting-the-power-in-the-middle-of-a-write)).

#### Making the card fail or slow down

On `esp32sim` the test can make the card in the slot fail or slow down at block level, or only
watch what the firmware does with it, from the board's current instant on, and see what each rule
did:

```python
def test_a_failed_write_raises_the_error_pin(board: Board):
    card = board.sd_card.image(size_mb=32).build()
    board.sd_card.insert(card)
    board.power_on()
    board.wait(seconds(2.5))  # the firmware has mounted the card and written to it
    fault = board.sd_card.fail("write", count=1)
    board.wait_until(board.console.line("SD card write failed"), within=seconds(1))
    (write,) = fault.hits
    assert not write.written  # the card left the block as it was
    board.wait(seconds(1))
    assert not fault.active  # spent: the next write goes through
```

- `sd_card.fail(op, *, count=None, blocks=None)`, `op` `"read"` or `"write"`: a read gets the
  data error token "card ECC failed" instead of its data, a write the data response "write error",
  and its block on the image stays as it was. ESP-IDF's driver returns `ESP_FAIL` for the write at
  once. For a read the hit records the start of the block. The card sends the token after 1 ms
  on the board's clock and ESP-IDF reports `ESP_ERR_INVALID_RESPONSE` (`0x108`) within a few
  milliseconds of the hit.

  **Migrating from 0.10.0.** If your test uses `sd_card.fail("read")`, update assertions for
  `0x107` and the 1 s wait to expect `0x108` and allow earlier retries. To exercise
  `ESP_ERR_TIMEOUT` (`0x107`), use `sd_card.delay("read", seconds(2))` with the same `blocks`
  and `count`. When switching to `delay`, update hit assertions from `action == "error"` to
  `action == "delay"`.
- `sd_card.delay(op, by, *, count=None, blocks=None, on_power_loss="new")`, `op` `"read"`, `"write"` or
  `"erase"`, `by` a `Duration` from 1 ns to 10 s: a read's data comes `by` after the read starts,
  and after a write or an erase the card is busy for `by`, hearing nothing meanwhile. The time is
  the board's: firmware that polls the card sees it pass, and gives up when its own timeout does.
  ESP-IDF waits 1 s for a read's data and 5 s for a busy write, then returns `ESP_ERR_TIMEOUT`. A
  delayed write is in the image when it starts, also when the firmware gives up on it.
  `on_power_loss` says what the card holds of the block if it loses its power before the delay is
  over ([below](#cutting-the-power-in-the-middle-of-a-write)).

  **A delay the firmware polls through costs guest instructions, and so host time.** ESP-IDF's
  `sdspi` driver and Arduino-ESP32's `SD` library ask the card again and again until it answers, so
  the core never sleeps: each second of delay the firmware waits through is about one
  instruction per cycle of the CPU clock the firmware set: 160 million at 160 MHz, 240 million at
  240 MHz, and on the ESP32-S3 always 240 million, as esp32sim runs it at 240 MHz whatever the
  firmware sets. An idle second on the ESP32 is under a million (all with ESP-IDF's driver:
  [measurements](../stage0-findings.md#polling-a-slow-sd-card)). A rule that delays every read of
  a mount pays that for each block. To keep such a test cheap, delay only the operations it is
  about, with `count=` and `blocks=`, give the rule after the mount rather than before
  `board.power_on()` if the mount is not the point, and make the delay no longer than the behaviour
  under test needs. The firmware's own timeout bounds the wait: a read delayed by 2 s costs
  ESP-IDF's driver the 1 s after which it gives up, for each time it tries. Or have the firmware
  [stalled while it polls](#stalling-a-firmware-that-polls-a-slow-card), which saves nearly all of it.
- `sd_card.observe(op, *, count=None, blocks=None)`, `op` `"read"`, `"write"` or `"erase"`:
  changes nothing. The firmware sees the same card, the same answers at the same times and the
  same image as without the rule, and the rule's `hits` list the operations it met, with their
  blocks, their time and whether the card wrote them:

  ```python
  writes = board.sd_card.observe("write")
  board.power_on()
  board.wait_until(board.console.line("log closed"), within=seconds(5))
  assert writes.hits, "the firmware wrote to the card"
  assert all(hit.written for hit in writes.hits)
  written = sorted({hit.blocks.start for hit in writes.hits})  # the blocks the driver wrote
  ```
- `count` is how many operations the rule applies to, 1 to 2**63 - 1; `None`, the default, every
  one until it is cleared. `blocks` is a block number or a `range` of them (512-byte blocks, as the
  driver addresses the card), `None` for any; a read or a write meets a rule on its block, an
  erase one whose blocks overlap its range. Each block of a multiple block read or write counts
  as one operation, and a read that fails sends nothing more. A multiple block read reaches only
  the blocks the firmware's driver clocks on for: ESP-IDF's sends its stop command right after the
  last block it wants, so a rule on the next block waits for a read of that block.
- Of the rules that fail or delay an operation matches, the one given last applies:
  `fail("write", count=1)` after `delay("write", ms(300))` fails the next write, and the writes
  after it are slow again. Every rule that observes an operation matches meets it as well, given
  before or after the others, and each gets its own hit, counted against its own `count`: an
  `observe("write")` given after a `fail("write")` does not stop the failure, and its hit says
  `written` false. An
  operation under way when a rule is given or cleared keeps what it met when it started. Rules stay
  through `board.power_off()`, `board.reset()` and a change of card: a rule lasts until it is spent
  or cleared, so clear it when the next card should be a good one. An operation under way ends with
  the power and with the card, and goes on through a reset of the chip alone. A write
  under way when its rule is cleared keeps the rule's `on_power_loss`.
- All three return a `CardFault`: `hits`, the operations it met so far; `active`, whether it
  still applies (not cleared, with operations left); `clear()`, which removes it from the board's
  current instant on and does nothing to a rule already spent or cleared; and `id`, `op`, `action`
  (`"error"`, `"delay"` or `"observe"`), `delay` (`None` but for a delay), `count`, `blocks`,
  `on_power_loss` (`"new"` unless the test gave another), `at` (when it was given) and `cleared_at`.
  `sd_card.clear_faults()` removes every rule, `sd_card.faults` lists them in order, and
  `sd_card.faulted` lists what all of them did: an operation two rules met is there twice, once for
  each, in the order the test gave them.
- Each operation is a `FaultedOperation`: `at`, its start on the board's clock (a read at its
  command, or for the next block of a multiple block read when the driver clocks on for it; a
  write at its data response; an erase at its command); `fault`, the rule; `op`; `blocks`, a
  `range`; `action` and `delay`; `written`, whether the card wrote the image: never for a
  read or a failed write, always for a write or erase it carried out, delayed or observed; and
  `power_loss`, `"old"` or `"unreadable"` once the card has lost the block with its power, else
  `None`. An observed write says so too when another rule's delay was what the power went in.
- A rule is given before power-on, from the first instruction, or while the board is on; a rule
  given before the firmware has initialised the card can fail the mount. `fail`, `delay` and
  `observe` refuse, at the call: an empty slot, as the test last left it (`SourceError`:
  `sd_card.fail: the slot is empty: insert a card first`), an `op` the method does not take, a
  delay that is not a `Duration` or outside 1 ns to 10 s
  (`sd_card.delay: a delay of 10.5 s; one is 1 ns to 10 s`), another `on_power_loss`
  (`sd_card.delay: on_power_loss 'half' is not 'new', 'old' or 'unreadable'`) or one but `"new"` for
  a read or an erase (`sd_card.delay: on_power_loss 'old' is for a write, not 'erase'`), a `count`
  out of range, a run that has ended (`RunEnded`:
  `sd_card.fail: the run has ended: no rule reaches the card any more`), and blocks the card does
  not have (`sd_card.fail: blocks range(2048, 2049), and the card has blocks 0 to 2047`) or a range
  that is empty or steps.
- Read the image as above, between the firmware's writes: it holds every block the card
  accepted, delayed ones included, and none of a failed write, so it is never a block written in
  part. The one accepted block it does not hold is a delayed one that a power cut or the card's
  removal took back, under a rule with `on_power_loss="old"`. What a failed write does to the
  file system is the firmware's: in `examples/sd_data_logger`, a row whose data block fails leaves
  the file as it was before the row, but a firmware that writes on after an error can leave a file
  system that mtools reads differently, or refuses (`SourceError` naming the command). A modeled
  block error is never on the image itself: read on the host, the block is what the card last
  accepted, or the old block after such a cut. That goes for a block a cut left unreadable too: the
  firmware cannot read it, and the host reads the new one.
- The report of the run lists each rule under `sd_card:`, with what it did
  (`fault 1: sd_card.fail('write', count=1) at 2.5 s; 1 operation`, then
  `3.0681844 s  write of block 541 failed, not written`; for a rule that observes,
  `3.0681844 s  write of block 541 observed, written`; for a block lost with the power,
  `3.0681844 s  write of block 541 delayed 0.5 s, written, lost with the power: the old block stays`
  or `..., written, lost with the power, cannot be read`), and `fail`, `delay`, `observe`, `clear`
  and `clear_faults` are steps of the run. The `esp32sim_link` property's `sd_card` has `faults`,
  one entry per rule with its operations.

#### Cutting the power in the middle of a write

A real card that loses its power while it programs a block may hold the old block afterwards, or the
new one, or fail to read it. A store that is meant to survive that is tested by cutting the power in
each case. `sd_card.delay("write", ...)` keeps the card in the write long enough to cut there, and its
`on_power_loss` says what the next boot finds of the block:

| `on_power_loss` | After a cut before the delay is over |
|---|---|
| `"new"`, the default | The new block |
| `"old"` | The block as it was before the write |
| `"unreadable"` | Each read of the block fails as with `sd_card.fail("read")`, `ESP_ERR_INVALID_RESPONSE` in ESP-IDF, until the firmware has written the block again, or erased it |

```python
def test_a_power_cut_in_a_write_of_the_directory(board: Board):
    card = board.sd_card.image(size_mb=32).build()
    board.sd_card.insert(card)
    (root,) = card.blocks("")  # FAT16: the fixed root region
    board.power_on()
    board.wait_until(board.console.line("log closed"), within=seconds(5))
    before = card.read_bytes("LOG.TXT")  # as long as the file's directory entry says
    held = board.sd_card.delay("write", seconds(1), count=1, blocks=root, on_power_loss="old")
    board.wait_until(lambda: held.hits, within=seconds(5))
    board.power_off()  # the card is still busy with the block
    board.wait(ms(1))  # the runner applies the cut
    (write,) = held.hits
    assert write.power_loss == "old"
    assert card.read_bytes("LOG.TXT") == before
    board.power_on()
    board.wait_until(board.console.line("log recovered"), within=seconds(5))
```

- Assert on what the lost write would have changed. Here the firmware appends to `LOG.TXT`, and the
  directory's block gives the file its new length. `card.list_files()` returns names alone, so after
  an append it is the same whether the old block came back or the new one stayed.
- The card loses its power at `board.power_off()` and at `sd_card.remove()`. `board.reset()`, a reset
  of the firmware's own and the end of the test leave the block as written.
- The outcome holds for a cut before the delay is over. From then on the block is programmed, and the
  card keeps the new one. Of a multiple block write only the block under way is lost, and the blocks
  before it stay.
- **The runner applies the cut when the board next runs.** Right after `board.power_off()` the image
  still holds the new block and the hit's `power_loss` is still `None`. Wait first: `board.wait(ms(1))`
  is enough, with the board off, and so is the wait after the next `board.power_on()`.
- Make the delay longer than the wait that finds the hit. A `board.wait_until` on a function of the
  test's, as above, looks at least every 100 ms of the board's time, so the cut comes up to 100 ms
  after the write started.
- `write.written` stays `True`: the card took the block. `power_loss` says that it lost it, and stays
  `None` when it did not: after the delay, and with `"new"`.
- Only the block being written is lost. The card does not damage others, as some real ones do, and
  it does not leave a block half old and half new.
- An unreadable block is the card's, not the file's. It stays so through further power cycles, and when
  the same image goes out of the slot and in again, even if the test has rewritten the file
  meanwhile. The image file holds the new block, so `card.read_bytes` and mtools read it, and so does
  the firmware from a copy of the file, a clone from [`card_cache`](#keeping-a-prepared-card) included.

#### Stalling a firmware that polls a slow card

The marker `sd_card_stall` has the firmware stand still while it polls a card that `sd_card.delay` keeps from
answering, so that the delay costs next to no host CPU:

```python
@pytest.mark.sd_card_stall
def test_a_slow_card_is_reported(board, sd_card, console):
    sd_card.insert(sd_card.image(size_mb=32).build())
    sd_card.delay("read", seconds(2), count=1)
    board.power_on()
    console.expect_exact("sdmmc_read_blocks failed (0x107)")
```

It goes on a test, its class, its module (`pytestmark = pytest.mark.sd_card_stall`) or a `pytest.param`, and takes no
argument. Without it nothing is stalled; there is no option that turns it on for a whole run, as it depends on the
firmware a test runs.

**Use it when the firmware waits for the card in a driver**: ESP-IDF's `sdspi` and Arduino-ESP32's `SD` both poll
without a pause. The runner then lets the time pass from one poll to the card's answer without running
an instruction, and stops for whatever else is due before that: a timer, a device, a byte the test sends. The
firmware sees the same card, the delay is as long as before, the millisecond before the error of a read that
`sd_card.fail` fails passes in the same way, and tasks and timers beside the driver keep
their own times, but not the instant at which the firmware's card work lets them run. With ESP-IDF's `sdspi`
example it saved 98 to 99 % of the instructions a delay adds
([measurements](../stage0-findings.md#stalling-a-guest-that-polls-a-slow-sd-card)). What the stall itself moves:

- a console line, or the time of a rule's hit (`CardFault.hits`), after a delayed operation, by up to a poll of the driver's per operation,
  5 to 15 µs each;
- a timeout of the driver's own, by up to 1 ms: ESP-IDF's 1 s read timeout came between 1.0004 and 1.0011 s;
- the number of times the firmware polls, and `guest_instructions`, which is the point.

**The firmware can make more of it.** Those microseconds are per operation and can add up over a run, and the
firmware's scheduling can amplify them. A `vTaskDelay`, or another wait rounded to a FreeRTOS tick, that starts a
little sooner or later can end a whole tick sooner or later, 10 ms at 100 Hz. Where several tasks use the card,
another one can then get it first, and from there on the operations can come in another order, and a hit can move by
as long as whole operations take. The more operations a test delays, the likelier that is. The run with the marker
and the run without it are both valid runs of that firmware, and each repeats exactly.

So an assertion on which block is written when, or on how much has been sent at an instant, can pass without the
marker and fail with it, or the other way round. What the test does at an operation it counts to, with a rule's
`count` or a power cut at the k-th write, can meet another operation than before, and the test may still pass while
it checks another case. Add the marker while you write the test, or check such assertions and counts again when you
add it to a test you have. Where one test takes a position from another's hits, give both the marker or neither.
Assert on the outcome, or on an order the firmware guarantees.

**Do not use it when the firmware does other work between its polls**, in a loop of its own that looks at
the card once a turn. If its polls are at most 2400 CPU cycles apart, 15 µs at 160 MHz, such a loop is stalled at every
turn and gets as little as 3 % of its work done during the delay. With more work a turn than that it is not
stalled, and the marker does nothing. Nor does the runner stall a firmware while its other core has something to
run, or a run paced by a [`real` source](real-source-user.md).

The marker works on the ESP32, the ESP32-S3, the ESP32-C3 and the ESP32-C6. On a board without a card slot, those of
the ESP32-P4 and the ESP32-S31 among them, and on the [serial backend](serial-backend-user.md), whose card is a real
one, it does nothing, and the test runs all the same. A marker with an argument is a usage error,
`ERROR: {test id}: sd_card_stall takes no argument, not (False,) {}`.

#### Whether the stall marker did anything

The test's `esp32sim link` section ([the link's report](esp32sim-backend-user.md#the-links-report)), which pytest
prints for a failed test or with `-rA`, has a line for it after `guest instructions`:

```
  SD card stall: 84_257 times, for 61.258161 s
```

The `esp32sim_link` user property has the same as `stats.sd_stall`, `{"count": 84257, "ns": 61258161000}`. Both
cover the whole run, resets and power cycles included. The time is the emulated time the firmware did not have to run
through; set it against the delays the test asked for. The count is not one of delayed operations: a stall lasts an
emulated millisecond at most, so one delay can take many.

`  SD card stall: never`, zeros in the property, says that the firmware was not stalled once, so the marker saved
nothing. It fails nothing, because one suite can run on several chips and firmware versions. It can mean that:

- no operation was delayed, and no read failed: the firmware never did what the rule is for, or the test has no
  such rule;
- the firmware's polls were more than 2400 CPU cycles apart, or it did not poll again before the delay was over;
- the other core had something to run, or an interrupt waited, at every poll;
- a [`real` source](real-source-user.md) paced the run.

A test without the marker, and one on a board without a card slot, has neither the line nor `stats.sd_stall`. Nor
has one whose run left no statistics, such as a test that never powered the board on.

### The GPIO lines

`lines` is every GPIO line of the board profile's `[lines.<role>]` sets, wires to the board's
other parts; the console's lines of text, `console.line` and `console.lines()` above, are another
thing. On the `lilygo-t-a7670g-r2` profile, `modem.pwrkey` on GPIO 4 and `modem.ri` on GPIO 33,
which the board pulls down ([board profiles](board-profiles-user.md#the-profiles-esp32tl-ships)).
Shortened from `tests/test_gpio_echo.py`, where `gpio_echo` drives PWRKEY to the level it reads on
RI ([validation firmware](validation-firmware-user.md)):

```python
from esp32tl.units import seconds


@pytest.mark.board_profile("lilygo-t-a7670g-r2")
@pytest.mark.app_path("../firmware/gpio_echo")
def test_the_firmware_follows_ri_and_drives_pwrkey(board):
    board.power_on()
    board.console.expect_exact("in=0")
    board.wait(seconds(1))
    board.lines.drive("modem.ri", 1)
    board.console.expect_exact("in=1", timeout=1)
    assert board.wait_until(lambda: board.lines.level("modem.pwrkey") == 1, within=seconds(1))
```

- A line is named as `<role>.<line>`, `"modem.ri"`, or by its GPIO number, `33`.
- `lines.drive(line, level)` drives the line to `level`, 0 or 1 (`True` and `False` count), from
  the board's current instant, `board.now`, until the test drives it again or releases it. Called
  before `board.power_on()`, the level holds from power-on.
- `lines.release(line)` stops driving the line, from the board's current instant. A line the
  profile pulls, as `ri = { pin = 33, pull = "down" }`, goes back to its pull; any other to what
  the chip makes of an undriven pad: in esp32sim the chip's own pull, if the firmware set one, else
  1. GPIO 34 to 39 have no pulls on the chip, and a pad on the RTC mux takes none from IO_MUX, so
  those read 1.
- An open-drain output the firmware sets HIGH drives nothing on a board. On the ESP32-S3, the C3 and
  the C6 the firmware reads such a pin as the chip's pull or the level the test drives. In esp32sim the
  classic ESP32 reads it as 1 even while the test drives it to 0, so firmware that bit-bangs an
  open-drain bus there does not see the other side pull the line low. `lines` counts the pin as the
  firmware's, at 1, on every chip.
- The board's pulls hold from power-on in every test on the profile, whether it uses `lines` or
  not, so RI reads 0 with no modem at the far end. A pull is weaker than the firmware's own
  output: where the firmware drives a pulled line, `lines` has the firmware's level. The firmware
  itself reads that level back on the classic ESP32 alone; on the ESP32-S3, the C3 and the C6 it reads
  the pull, 0 from a line it drives to 1 with `pull = "down"`. That is because the harness puts a pull
  on the line as a level it drives, which esp32sim puts before any output there. For the same reason
  the release of a pulled line that the firmware drives as an output is reported as an
  `input_on_output` warning in [the link's report](esp32sim-backend-user.md#the-links-report), as a
  drive of it is.
- `lines.level(line)` is what the firmware drives the line to, 0 or 1, or `None` while its output
  is off; it is a condition for `board.wait_until`, as above. A change on a line takes no turn of
  the link of its own, so `wait_until` sees it at its next look, within 100 ms of the board's
  time; `lines.events()` has the exact time. A line counts as driven while the firmware's output
  on it is enabled, or while its pad is high: a peripheral that drives the pad through the GPIO
  matrix with its own output enable shows as 1 when high and `None` when low.
- `lines.events()` is every change on the lines so far, by either end, in the order of the board's
  time, as a list of `LineEvent(t, name, pin, by, level)`: `t` a `Duration`, an instant of the
  board's time as `board.now` is; `name` as `modem.ri`; `by` `"firmware"` or `"test"`; `level` 0 or
  1, or `None` for a line no longer driven. A drive to the level the test drives the line to
  already, or a release of a line the test does not drive, is no change, and sends nothing. A drive
  after the run has ended is still listed, though it reaches no board.
- `lines.next_change(line, level="any", *, by="firmware")` is a condition for the line's next
  change after the call ([the next change of a line](#the-next-change-of-a-line)).
- A line that is not one of the profile's raises `ValueError`:
  `GPIO 5 is no line of the board profile lilygo-t-a7670g-r2; its lines are modem.pwrkey (GPIO 4), modem.ri (GPIO 33)`.
  A level other than 0 or 1 raises `ValueError: lines.drive: level 2 is not 0 or 1`, or
  `TypeError` with the same message for one that is not an integer.
- On a board profile without lines, `board.lines` raises `BackendError` where the test body
  reaches it, and the `lines` fixture is an error at setup
  ([where it fails](#one-board-and-its-interfaces)), with the message after `esp32sim: `:
  `esp32sim: the board profile esp32-devkitc has no lines; its interfaces are console, uart.gnss, sd_card, i2c.main, wifi, bluetooth, display`.

`LineEvent` is imported from `esp32tl` ([the public API](#the-public-api)).

### I2C devices

`board.i2c(bus)` is the profile's I2C bus `[i2c.<bus>]`, its SDA and SCL pins
([board profiles](board-profiles-user.md#i2c-buses)). Nothing answers on it until the test puts a
device there: before `board.power_on()`, `bus.device(address, pointer=1, contents=b"")` declares a
register device at the 7-bit `address`, and the firmware's transactions to that address reach it
from power-on. Every other address gets a NACK, as on a board where nothing answers it, and
ESP-IDF's `i2c_master` returns `ESP_ERR_INVALID_STATE`. A device is a register file, not a
particular part: what an expander, [a touch controller](#a-touch-controller) or a sensor does on
top of its registers is the test's to write, from what the firmware wrote and with `set`, as a
model of a UART is.

- `pointer` is how many bytes of each write the device takes as its register pointer, big-endian:
  `1`, a part with 8-bit registers, 256 bytes; `2`, one with 16-bit addresses, as an EEPROM, 65,536
  bytes; `0`, one without, as an expander's port, 256 bytes whose every transfer starts at byte 0.
  A write stores its data from the pointer on, a read reads from it, a byte at a time, wrapping at
  the end. The pointer stays where a transfer left it.
- `contents` is what the device holds at power-on, zeros elsewhere: bytes from byte 0, or bytes by
  the register they start at, `{0x0100: b"\x01\x02"}`.
- `device.writes` and `device.reads` are every write and read of the firmware's, oldest first, as
  `I2cWrite` and `I2cRead`: `at`, on the board's clock, when the transfer ended; `register`, where
  its data started, the pointer the write set or the one it found, `None` for a device without a
  pointer; `data`, the bytes after the pointer's or the bytes read; and a read's `length`. A write of
  the pointer alone, as before a read, is none: the read says where it started.
- `device.next_write(register=None)` is a [described condition](#described-conditions) for the first
  write after the call, or the first that starts at `register`.
- `device.contents(register, length=1)` reads the device's bytes as the run has them now: the
  declared ones, then the firmware's writes and the test's `set`s in the order the runner put them
  into the device, as far as the link has brought them, then the test's `set`s the runner has not
  taken yet, in the order made.
- `device.set(register, data)` puts bytes into the device from the board's current instant; before
  the first `board.power_on()`, into what it holds at power-on. The runner puts them in once the
  device has no transfer under way, so a transfer of the firmware's sees them whole or not at all,
  on every chip. With the board's supply off it raises `BoardOff`
  (`i2c.main 0x20.set(0x0, b'\x07'): the board is off, and the device with it: call
  board.power_on() first`), and a `set` made in the turn that `board.power_off()` ends is dropped:
  the device lost its power with the board.
- The device answers the firmware at once: nothing waits for the test, and the run takes no turn
  for a transfer. The test sees a transfer at the next turn after it.
- When the board's supply goes off (`board.power_off()`) every device holds its declared bytes again,
  its pointer at 0: the part loses its power with the board. `board.reset()`, of any kind, resets
  the chip alone, and the devices keep what they hold.

An I/O expander whose output port switches a display's backlight, and whose input port the firmware
reads, as a test writes it on top of a device without a pointer:

```python
from esp32tl import Board
from esp32tl.units import seconds


def test_the_backlight_comes_on_and_the_button_is_read(board: Board):
    expander = board.i2c("main").device(0x20, pointer=0, contents=b"\xff")
    board.power_on()
    # the output port: what the firmware last wrote
    lit = board.wait_until(expander.next_write(), within=seconds(2))
    assert lit.data[0] & 0x01, "backlight off"
    # the input port: what the firmware reads next, a button pulled low
    expander.set(0, b"\xfe")
    board.console.expect_exact("button pressed", timeout=1)
```

What it refuses:

- An unknown bus raises `BackendError` where the test body reaches it, with the profile's
  interfaces: `the board profile gps-alarm-clock has no i2c.main; its interfaces are console,
  uart.gnss, lines.alarm, wifi, bluetooth, display`.
- A device after the first `board.power_on()`, `SourceError: I2cBus.device: declare a device before
  power_on()`; a second one at an address, `SourceError: i2c.main.device: i2c.main has a device at
  0x20 already`; an address outside 0x08 to 0x77, `ValueError: i2c.main.device: address 0x78 is not
  a 7-bit address from 0x08 to 0x77`; a pointer other than 0, 1 or 2; contents past the device's
  end, or overlapping, `ValueError: i2c.main.device: contents at 0x1 overlaps the bytes before`.
- `set` and `contents` past the end raise `ValueError`, as `i2c.main 0x20.set: 2 bytes from
  register 0xff run past the device's 256 bytes`, and `set` once the run has ended `RunEnded`.
  `next_write(register)` on a device without a pointer raises `ValueError`: its writes have no
  register.
- On the serial backend a device skips the test: `serial: i2c.main takes no model source on this
  backend` ([serial backend](serial-backend-user.md)). On the ESP32-P4 and the ESP32-S31 the
  esp32sim backend skips it too, with the reason
  ([esp32sim backend](esp32sim-backend-user.md#chips-other-than-the-classic-esp32)).

The report of a test that has devices lists each with its writes and reads, under
`i2c.<bus>: SDA GPIO N, SCL GPIO N`, and `user_properties` has them under `i2c`
([esp32sim backend](esp32sim-backend-user.md)).

#### A touch controller

A capacitive touch controller is a register device whose touch report the test writes. This is a
recipe for one family, the GT911 as Espressif's `esp_lcd_touch_gt911` 1.2.2 reads it, and not a
model of the part: esp32tl has none
([decision](../decisions/harness.md#a-test-puts-register-devices-on-a-profiles-i2c-bus-and-writes-a-parts-behaviour-on-top)).
Other controllers, the FT6x36, the CST816 and the rest, follow the same pattern with their own
registers, read from their drivers.

The driver reads the status at `0x814E`. When its bit 7, "a report is ready", is clear, the driver
writes `0x00` back and keeps the points it read last; when it is set, it drops its points, takes
the number of points from bits 0 to 3, reads that many 8-byte points from `0x814F` on, and writes
`0x00` to `0x814E` to clear the report. A count of 0, or more than 5, leaves it with no points.
So a press is a ready status with one point, and a release a ready status with none, `0x80`:
`0x00` says that nothing new has happened, and the driver goes on reporting the press. The 7-bit
address is `0x5D` (`ESP_LCD_TOUCH_IO_I2C_GT911_ADDRESS`), or `0x14` on a board that strapped the
part to its backup address; the registers have 16-bit addresses, so `pointer=2`. Press, action,
release, against a firmware that prints `touch ready` once it has made the driver, waits 20 ms
between polls, prints `menu opened` for a press on its button and `released` when the points go:

```python
from esp32tl import Board, I2cDevice
from esp32tl.units import ms, seconds

STATUS = 0x814E  # bit 7: a report is ready; bits 0-3: how many points, 0 to 5
# The points from the byte after STATUS on, so that one set writes both; 8 bytes a point:
# track id, x, y, size (little-endian), reserved.
POINT = 0x814F


def report(board: Board, touch: I2cDevice, status: int, points: bytes = b"") -> None:
    """Puts a touch report in and returns once the driver has read it; puts it in again, a
    millisecond on, when the driver's clear wiped it before the driver read it."""
    for _ in range(5):
        start = len(touch.reads)
        cleared = touch.next_write(register=STATUS)  # armed before the set
        touch.set(STATUS, bytes([status]) + points)  # the status and its points in one set
        board.wait_until(cleared, within=seconds(1))
        if any(r.register == STATUS and r.data[0] == status for r in touch.reads[start:]):
            return
        board.wait(ms(1))
    raise AssertionError(f"{touch.name}: the driver cleared the report 5 times unread")


def press(board: Board, touch: I2cDevice, x: int, y: int) -> None:
    point = bytes([0]) + x.to_bytes(2, "little") + y.to_bytes(2, "little") + b"\x10\x00\x00"
    report(board, touch, 0x81, point)  # ready, one point


def release(board: Board, touch: I2cDevice) -> None:
    report(board, touch, 0x80)  # ready, no points: not 0x00, which says nothing new


def test_a_tap_on_the_button_opens_the_menu(board: Board):
    touch = board.i2c("main").device(0x5D, pointer=2, contents={0x8140: b"911"})
    board.power_on()
    board.console.expect_exact("touch ready", timeout=5)

    press(board, touch, 120, 40)
    board.console.expect_exact("menu opened", timeout=1)

    release(board, touch)
    board.console.expect_exact("released", timeout=1)
```

- **`report` arms `next_write(register=STATUS)` before the `set`.** A condition's boundary is its
  call, so a write the driver made before the report was in cannot satisfy it. The driver's clear
  after it is a sign that the driver has looked, not that it took the report: this driver writes
  `0x00` to `0x814E` at every poll, ready or not. So `report` also checks the driver's reads since
  the `set` for the status it set, `0x81` for the press and `0x80` for the release, not for bit 7
  alone, so that a ready status left from another report cannot stand for this one; the read comes
  before its clear, so by the time the clear is in `writes` the read is in `reads`. A read of the
  same byte from a report put in earlier and not yet read would satisfy it too: each `report`
  returns only once the driver has read its report and cleared it, so there is none, but a test that
  also sets the status itself keeps to that. The status and the point after it go in one `set`,
  which the device takes whole between two transfers of the firmware's, so the driver never reads a
  ready status without its point.
- **A `set` that lands between the driver's read of the status and its clear is wiped by the
  clear**, as a report the part raised there would be. In the image below the driver's read of the
  status and its clear are 122 µs apart, once a poll, and a wait ends on the link's turns, so a
  test's instant falls in that gap now and then, and at the same point of the poll for as long as
  the turns and the polls keep their periods: 2 of 800 reports in a sweep of the image below. Hence
  the check, and the millisecond `report` lets the board run before it puts the report in again: a
  real GT911 raises its report again at its next scan while a finger stays down. Without the check,
  a test that waits for the clear alone passes without the driver having read the report, and the
  action it expects does not come.
- **The registers the driver reads at init go into `contents`.** `esp_lcd_touch_new_i2c_gt911`
  reads the product ID, 3 bytes at `0x8140`, and the configuration version, 1 byte at `0x8047`,
  and logs them (`TouchPad_ID:0x39,0x31,0x31`, `TouchPad_Config_Version:0`); it reads no
  resolution and checks neither, so without `contents` it logs zeros and goes on. A driver that
  checks the ID, or reads a resolution, needs those bytes declared.
- **Bit 4 of the status stays clear.** Built with `CONFIG_ESP_LCD_TOUCH_MAX_BUTTONS` above 0, the
  driver reads a ready status with bit 4 set as the touch keys at `0x8093`, not as points.
- **A polling driver needs nothing more. A driver that waits on the controller's interrupt pin**
  (`int_gpio_num` with an `interrupt_callback`) needs the test to pulse that pin in `report`, after
  the `set` and before the wait, with `board.lines.drive(line, level)` on a line the project's
  profile names: to the active level, then `board.wait(...)` for as long as the part holds it, then
  back. Two `drive`s with no wait between them are at one instant of the board's, a pulse of no
  width. The driver takes the edge that `levels.interrupt` names, rising when it is 1, falling when
  0. With both `rst_gpio_num` and `int_gpio_num` and an `esp_lcd_touch_io_gt911_config_t`, the
  driver drives the interrupt pin itself during the reset to choose the address, so the test drives
  it only after the driver has made it an input. `TODO(owner): the interrupt case has not been run
  against firmware, only the polling one has; whether esp32sim raises the GPIO interrupt for a
  pulse, and from which width, is not checked.`

The example ran against an ESP32-S3 image built for the check only, not kept in `firmware/`: ESP-IDF
v5.3.6, `esp_lcd_touch_gt911` 1.2.2 (with `esp_lcd_touch` 1.2.1) on `esp_lcd_new_panel_io_i2c` with
`ESP_LCD_TOUCH_IO_I2C_GT911_CONFIG()`, the bus on SDA GPIO 8 and SCL GPIO 9, no reset or interrupt
pin, on the `esp32-s3-devkitc` profile's `i2c.main`.

### The display

`board.display` is the panel on the chip's RGB (DPI) interface, which the firmware streams its
frame buffer to through the LCD_CAM peripheral, as ESP-IDF's `esp_lcd_new_rgb_panel` does. Only the
esp32sim backend gives it, and only on the ESP32-S3: esp32sim gives the board the frames of the S3's
LCD_CAM alone. The panel refreshes many times a second, nearly always with the picture it showed
before, so the board keeps only the changes:

- `display.frames` is every frame that changed the picture, oldest first, as `DisplayFrame`: `at`,
  on the board's clock, when the frame ended; `width` and `height` in pixels; `digest`, FNV-1a of 64
  bits of the frame's RGB565 bytes as 16 lowercase hexadecimal digits: a fingerprint of the bytes
  alone, so compare the size too. Two frames with one size and one digest show one picture, short
  of a collision of the hash; a 160x120 and a 120x160 frame of the same bytes share a digest. A
  frame that repeats the one before adds nothing, however often the panel
  refreshes; the first frame of every boot is an entry, whatever it shows, so a test sees the screen
  come up again after `board.reset()` or a power cycle.
- `display.next_frame()` is a [described condition](#described-conditions), `the next frame on the
  display`, for the first entry after the call.
- `display.image()` is the pixels of the last of `frames`, read from the runner without the board's
  time moving, and only a frame of the boot under way: from a reset of the chip to the new boot's
  first frame, and while the board is off, the panel shows nothing, and `image()` raises (below),
  also right after `board.reset()` or `board.power_on()`, before the run has reached the reset they
  asked for. It is a `DisplayImage`: `width`, `height`,
  `digest`, that frame's, and `rgb565`, the bytes row by row from the top left, two a pixel,
  little-endian. `image.pixel(x, y)` reads one as 8-bit `(red, green, blue)`, each channel scaled up
  with its top bits repeated, so `0xf800` is `(255, 0, 0)`; `image.save_png(path)` writes the
  picture as a PNG, 8-bit RGB, and returns the path, a relative one the working directory's, for a
  test that compares it with a reference image of its own. Only `image()` brings the pixels over the
  link.

What a frame's time means: on esp32sim, a frame ends when the LCD_CAM has sent its last active
byte, and the firmware's VSYNC interrupt comes at that same instant of the board's time, so `at` is
when the firmware sees the frame end, give or take its interrupt's latency. Frames come at the
period of the panel's timings: the clocks of a line, HSYNC pulse and porches included, times the
lines of a frame, VSYNC pulse and porches included, over the pixel clock the LCD_CAM divides to,
which may be a rounding of the one the firmware asks for. At the esp32sim pin the period is a
fraction of a percent long, with the frame buffers in internal RAM, in PSRAM, or in PSRAM behind
bounce buffers ([measured](validation-firmware-technical.md#frame-timing)).
The blanking is spread over the frame rather than kept at its end, which moves where in the period
a frame ends but not the period. The harness corrects none of it: `at` is the board's time, which is
the firmware's. What esp32sim does not model is the PSRAM's bandwidth: a pixel clock too fast for
the PSRAM to feed, which drifts on a real panel without bounce buffers, still comes whole and on
time here.

```python
from pathlib import Path

from esp32tl import Board
from esp32tl.units import seconds


def test_the_screen_turns_blue_on_fill(board: Board, tmp_path: Path):
    first = board.display.next_frame()
    board.power_on()
    board.wait_until(first, within=seconds(1))
    assert board.display.image().pixel(0, 0) == (255, 0, 0)
    board.console.expect_exact("rgb_panel>")
    changed = board.display.next_frame()
    board.console.sendline("fill 001f")
    board.wait_until(changed, within=seconds(1))
    board.display.image().save_png(tmp_path / "screen.png")
```

What it refuses:

- `image()` before the panel's first complete frame raises `LookupError: board.display.image(): the
  panel has had no complete frame since power-on: wait for board.display.next_frame() first`, and
  after a reset of the chip, before the new boot's first frame, `... since boot 2 began, at 1.204 s:
  ...`, or, before the run has reached the reset, `... since board.reset() at 1.2 s: ...` and `...
  since board.power_on() at 1.2 s: ...`; before `board.power_on()`, `BoardOff`, and with the board's supply off `BoardOff:
  board.display.image(): the board is off, and the panel with it: power it on first`; once the run
  has ended, `RunEnded: board.display.image(): the run has ended, and the panel's pixels with the
  runner: read them before the run ends`.
- The panel must be on a 16-bit data bus, two bytes a pixel. esp32sim cuts a panel on an 8-bit bus,
  RGB565 in two clocks a pixel, into frames of one byte a pixel, whose bytes are half a picture:
  `board.display.frames` has them, and `image()` raises `BackendError: board.display.image(): a
  frame of 160x120 RGB565 pixels is 38400 bytes, not 19200`.
- `pixel` outside the frame raises `IndexError`, as `pixel: x is 160, outside the frame's 160x120`,
  and a coordinate that is not a whole number `TypeError`.
- On a chip other than the ESP32-S3 `board.display` skips the test: `esp32sim: display on esp32c3:
  esp32sim gives the board the frames of the ESP32-S3's LCD_CAM RGB interface only`. On the serial
  backend it skips with `serial: board.display: a real board's panel cannot be read back`.

`firmware/rgb_panel` is a firmware that does this
([validation firmware](validation-firmware-user.md)). A panel on SPI or on i8080, an ST7789 or an
ILI9341, is not read: its frames reach the board as SPI transactions, or are not modelled
([decision](../decisions/runner.md#the-rgb-panels-frames-cross-the-socket-as-changes-and-their-pixels-through-a-file)).

### Waking from deep sleep

A firmware that goes to deep sleep with a timer wake (`esp_sleep_enable_timer_wakeup()`, then
`esp_deep_sleep_start()`) wakes on the board's clock, through a boot of its own with cause 5,
`DEEPSLEEP_RESET` (`esp32tl.DEEPSLEEP_RESET`). `board.wait_for_wake` runs the
board through the sleep to that boot:

```python
from esp32tl import Board
from esp32tl.units import seconds


def test_reports_after_its_sleep(board: Board):
    board.power_on()
    asleep = board.wait_until(board.console.line("^Entering deep sleep$"), within=seconds(2))
    wake = board.wait_for_wake(within=seconds(21))
    assert wake.at - asleep.at >= seconds(20)
    board.console.expect(r"Time spent in deep sleep: 2\d{4}ms", timeout=1)
```

- `board.wait_for_wake(within=duration)` lets the board run until the chip boots again, for at
  most `within` of the board's time, and returns that boot, the new `board.boot`. The board's
  clock then stands at most 1 ms after the boot's `at`: what the firmware prints after its wake is
  still to come, and the test expects it on the console as usual.
- It takes no 100 ms steps, as `board.wait_until` does: nothing happens in a deep sleep, so the
  board runs to the wake in one stretch, and an hour's sleep costs no more of the test's turns
  than a second's, and on esp32sim's classic ESP32 next to no more wall time, with the RTC
  watchdog off: a day of 15-minute sleeps takes about 7 s, the boots' time
  ([periodic wake example](examples-user.md#periodic-wake)), and also with it on but held in the
  sleep by `WDT_PAUSE_IN_SLP`, which ESP-IDF's `wdt_hal_init` sets; with it counting through the
  sleep, the sleep is not stepped through
  ([esp32sim backend](esp32sim-backend-user.md#how-a-run-goes)). There, as on the chip, a stage
  set to reset the CPU or the system resets nothing and the timer still wakes the chip, and a
  stage set to reset the RTC domain ends the sleep with `RTCWDT_RTC_RESET` (16), a boot that is no
  wake. The S3, C3 and C6 are stepped
  through as the classic chip is, but not while their RTC watchdog is on (the S3's and C3's), a
  frame waits in the radio's queue, or the S3's RGB panel runs: such a sleep's wall time grows
  with its length, and on two of them by much more than on the classic chip. A 15-minute sleep
  of the [periodic wake example](examples-user.md#periodic-wake), built for each chip with
  ESP-IDF v5.5.5, took 5.8 to 6.8 s of wall time on the S3, 88 to 89 s on the C6 and 147 to
  152 s on the C3 without the steps, three sleeps each on an M2 Pro. It works
  the same when the firmware is still awake at the call: the wait goes on through whatever comes
  before the sleep, with a turn of the link at most 1 ms after each event on it (a level on a
  line of the profile, a byte on a watched UART, a frame of the station), where `wait_until`
  takes at least one every 100 ms. The console's bytes bring no turn. When the firmware is busy
  before its sleep, wait for the sleep's last line first, then for the wake.
- A boot through another reset, `esp_restart()` or a watchdog, fails the test with an
  `AssertionError`:
  `board.wait_for_wake: boot 2 at 11.0429706 s is SW_CPU_RESET (reset cause 12), not a wake from deep sleep (DEEPSLEEP_RESET)`.
- A chip that does not boot within `within` raises `NeverHappened`:
  `a wake from deep sleep did not happen within 21 s: waited from 1.2 s to 22.2 s of the board's time`.
  A run that ends first raises `RunEnded`, as one does that reaches its limit, a day of the
  board's time: a chip that never wakes fails the test rather than passing it in silence.
- Before the first `power_on()` it raises
  `BoardOff: the board is off; call board.power_on() first`, and after `power_off()`
  `BoardOff: the board is off: board.wait_for_wake() waits for a board that is on`.
- ESP-IDF's `system/deep_sleep` arms EXT1 on two pins and two touch pads beside its timer, and on
  esp32sim only the timer wakes it ([`deep_sleep`](validation-firmware-user.md#deep_sleep)):
  esp32sim wakes a classic ESP32's deep sleep on its RTC timer and on EXT0 only (`timer_wake` and
  `ext0_wake` in its `esp32/src/sleep.rs`), not on EXT1, a touch pad or the ULP, and an S3's, a
  C3's or a C6's on its RTC timer only (mikroverk/esp32sim#487). On those three it parks only the
  cores: the other peripherals run on through the sleep, so `esp_timer`'s SYSTIMER counts on and
  the boot's uptime zero (`board.uptime_zero`) holds through it.

When each sleep began, and what the firmware armed to wake it, is in `board.sleeps`, so a test can
check the interval the firmware armed rather than infer the sleep from the last line it printed,
which comes some time before it:

```python
from esp32tl import Board
from esp32tl.units import ms, seconds


def test_sleeps_for_the_two_seconds_it_armed(board: Board):
    board.power_on()
    sleep = board.wait_until(board.next_sleep(), within=seconds(1))
    assert sleep.wakes == {"timer"}
    wake = board.wait_for_wake(within=seconds(3))
    assert seconds(2) - ms(2) <= wake.at - sleep.latest <= seconds(2) + ms(1)
```

- `board.sleeps` are the chip's deep sleeps, oldest first, a read-only view of `Sleep`s (from `esp32tl`),
  at most one per boot, since the wake is a reset. A `Sleep` is a frozen record: `boot`, the
  `number` of the boot that went to sleep, as in `board.boots`; `earliest` and `latest`, the
  `Duration`s between which the sleep began on the board's clock, 1 ms apart at most and a few
  nanoseconds more; and `wakes`, a `frozenset` of what the firmware armed, by ESP-IDF's names, of
  the sources a deep sleep of the chip wakes from: `"ext0"`, `"ext1"`, `"timer"`, `"touch"` and
  `"ulp"` on the classic ESP32 and the S3, `"gpio"` and `"timer"` on the C3, `"ext1"`, `"gpio"`,
  `"timer"` and `"ulp"` on the C6, empty for a sleep that armed none of them. esp32sim wakes the
  S3, the C3 and the C6 on the timer only, and the classic ESP32 on the timer and EXT0: a sleep
  armed for `"gpio"` alone, say, is recorded and never wakes, and `board.wait_for_wake` raises
  `NeverHappened` when its time is up.
  The wake, when it comes, is the next boot, `board.boots[sleep.boot]`, a `DEEPSLEEP_RESET`. For a
  timer wake, `wake.at - sleep.latest` is the interval `d` the firmware armed, give or take what
  ESP-IDF and the emulator add. ESP-IDF counts the interval from `esp_deep_sleep_start()`, not from
  `esp_sleep_enable_timer_wakeup()`, which only keeps it, so what the firmware does between the two
  changes nothing; it takes a fixed `DEEP_SLEEP_TIME_OVERHEAD_US` off it, `250 + 100 * 240 /
  CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ` µs, 400 µs at the default 160 MHz
  (`components/esp_hw_support/sleep_modes.c`, the same in ESP-IDF v5.3.6 and v5.5.5). The sleep
  begins somewhat after that count starts, up to 1 ms before `latest`, and the chip's RTC runs some
  200 to 250 ppm slow on esp32sim, which makes a sleep late by as much
  ([`tests/test_deep_sleep.py`](../../tests/test_deep_sleep.py)). So `wake.at - sleep.latest` lies
  between about `d - 0.4 ms - 1 ms` and `d` plus the RTC's lag, as the example above checks with a
  margin. On the S3 the wake can come up to 137 µs later still, where esp32sim's bus next checks
  its deferred device time. A sleep armed for any other source than the timer (or, on the classic
  ESP32, EXT0) alone is recorded with what it armed and never wakes on esp32sim. A sleep the RTC
  watchdog counts through is a sleep too.
- `board.next_sleep()` is a [described condition](#described-conditions), a
  `Condition[Sleep | None]`, for the first sleep after the call. It consumes nothing, and returns
  the same `Sleep` each time it is asked. A timeout names it: `NeverHappened: the next deep sleep
  did not happen within 2 s: waited from …`.
- Before the first `power_on()` both raise `BoardOff` as `board.boots` does. On esp32sim the
  classic ESP32's, the S3's, the C3's and the C6's sleeps are recorded; the P4 and the S31 sleep,
  nothing wakes them, and `board.sleeps` stays empty ([esp32sim
  backend](esp32sim-backend-user.md#chips-other-than-the-classic-esp32)). Serial skips both: the
  backend does not see the chip's deep sleeps.

### Named output conditions

`lines.output(line, active=1)` returns a read-only `OutputLine` for a profile line, named by
its role or GPIO number. It observes what the firmware drives; it neither configures the chip
nor drives the input. The default is high means on. Pass `active=0` for an active-low output;
this is explicit test-side polarity, independent of the profile's model `active` field.

```python
buzzer = lines.output("alarm.buzzer")  # on the gps-alarm-clock profile
board.power_on()
board.wait_until(buzzer.is_on, within=seconds(2))
buzzer.assert_on()
```

`is_on` and `is_off` are callable conditions, like `console.line(...)`. Pass the condition
without parentheses to `board.wait_until`, or call it to check the current state without
advancing time. Both return false while the firmware leaves the output undriven: unknown is
not off. A condition reads the current level every time; it does not remember an earlier match.
`assert buzzer.is_on` without `()` raises `TypeError: call the output condition with (), or
pass it to board.wait_until`, rather than silently passing on the condition object's truthiness.

The wait's log and `NeverHappened` message name the line, state, pin and level, for example
`alarm.buzzer is on (GPIO 18, level 1) did not happen within 2 s`, followed by the time window.
`buzzer.events()` returns only that line's events, retaining the same `LineEvent` fields and
all three origins (`firmware`, `test`, `model`) as `lines.events()`. It can catch short pulses
between waits. The handle also exposes `name`, `pin` and `active`.

Use `buzzer.assert_on()` and `buzzer.assert_off()` for assertions about the current state.
Failures name the line, GPIO, expected level and observed level (or `undriven/unknown`).
They do not advance time. To check an entire interval, save its starting instant:

```python
board.wait_until(buzzer.is_off, within=seconds(2))
off_since = board.now
board.wait(seconds(3))
buzzer.assert_stayed_off(since=off_since)
```

`assert_stayed_on(since=...)` and `assert_stayed_off(since=...)` inspect recorded firmware
transitions through `board.now`, including pulses between waits. The starting state is the
last firmware event at or before `since`; every subsequent transition up to and including
`board.now` must match. Unknown or undriven states fail, including an unknown starting state.
Events from test/model input writes do not count. These assertions neither wait nor drive GPIO.
For example, a recovered pulse can still fail with
`alarm.buzzer expected off (GPIO 18, level 0) at 2 s during [1, 4] s; observed level 1`.
`since` must be a `Duration` on the board's clock between zero and `board.now` (inclusive).
A wrong type raises `TypeError: since must be a Duration on the board's clock`; an out-of-range
instant raises `ValueError: since must be between zero and board.now`.

Names are checked when the handle is created, with the same errors as `lines.level`.
An invalid polarity raises `ValueError: lines.output: active 2 is not 0 or 1`, or
`TypeError: lines.output: active '1' is not 0 or 1` for a non-integer; booleans count as 0/1,
as in `lines.drive`. Existing `drive`, `release`, `level` and `events` calls remain available.

### The next change of a line

`is_on` holds as long as the level does, so a wait on it returns at once while PWRKEY is still
held. `next_change` waits for the line's next change instead, as for "the firmware's next press of
this pin". Shortened from `tests/test_modem_recovery.py`, where `modem_recovery` presses PWRKEY
twice to bring a hung modem back
([validation firmware](validation-firmware-user.md#modem_recovery)):

```python
key = lines.output("modem.pwrkey")
modem.hang(pwrkey=True)
first = board.wait_until(key.next_change(on=True), within=seconds(120))
second = board.wait_until(key.next_change(on=True), within=seconds(30))
assert second.t - first.t > seconds(10)
```

- `output.next_change(*, on=None, by="firmware")` is a [described condition](#described-conditions)
  for the line's first change after the call: with `on=True` a change to its active level, with
  `on=False` one to the other level, and with `on=None` any change, to undriven too. It returns
  the `LineEvent` of that change, with its exact `t`, though `board.wait_until` sees it at its
  next look, within 100 ms of the board's time.
- `lines.next_change(line, level="any", *, by="firmware")` is the same by the line's name or
  GPIO number, in pin levels: `level` is 0 or 1 (`True` and `False` count), `None` for a change
  to undriven, or `"any"` for any change.
- `by` is who makes the change, as in `LineEvent.by`: `"firmware"`, the default, `"test"` or
  `"model"`, or `None` for any of them. A change the test or a model makes on the line does not
  match `by="firmware"`.
- The boundary is the line's changes when the condition is made: a change before it does not
  count, however recent, and a level that holds is no change. Polling never moves the boundary,
  and nothing is consumed: the condition returns the same event every time it is asked, so the
  second press needs a second `next_change`, made after the first one matched. Make it before
  what makes the firmware change the line.
- A timeout names the line, the level and who was to change it:
  `the next change of modem.pwrkey (GPIO 4) to on (level 1) by the firmware did not happen within 30 s`,
  followed by the time window; without `on`,
  `the next change of modem.pwrkey (GPIO 4) by the firmware`, and from `lines`,
  `the next change of modem.ri (GPIO 33) to level 0 by a model` or
  `the next change of modem.ri (GPIO 33) to undriven by the firmware`. `by=None` reads
  `by the firmware, the test or a model`.
- `bool()` of it raises `TypeError: call the output condition with (), or pass it to board.wait_until`,
  or `call the lines condition` for one from `lines.next_change`.
- A line that is not one of the profile's raises `ValueError` as `lines.level` does. Anything else
  is refused when the condition is made: `ValueError: lines.next_change: level 2 is not 0, 1, None or "any"`,
  or `TypeError` with the same message for a level that is not an integer;
  `ValueError: lines.next_change: by 'fw' is not "firmware", "test", "model" or None`, or
  `TypeError` with the same message for a `by` that is not text, and `output.next_change: …`
  from the handle; and
  `TypeError: output.next_change: on 1 is not True, False or None`.

### A UART's own model

`board.uart(role).model(source)` puts a model the test wrote at the far end of a route, for a part
esp32tl ships no model for. Shortened from `tests/test_uart_model.py`, where `modem_at` writes AT
commands to `uart.aux` of a local profile and reads the answers
([validation firmware](validation-firmware-user.md#modem_at)):

```python
from collections.abc import Iterable

from esp32tl import ReactiveModel, Timed
from esp32tl.units import Duration, ms, seconds


class AtResponder(ReactiveModel):
    """OK to every command line, answer_after its CR LF."""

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


@pytest.mark.app_path("../firmware/modem_at")
@pytest.mark.board_profile(path="boards/aux-uart.toml")
def test_the_firmware_talks_to_the_test_s_model_on_its_own_uart(board):
    part = board.uart("aux").model(AtResponder())
    board.power_on()
    board.console.expect_exact("modem_at: dialogue complete", timeout=seconds(5))
    assert part.lines[1] == b"ATE0"
```

- `model(source)` returns `source`, so the test keeps it to read what it heard. It must come
  before `board.power_on()`, and is the route's one source, as a replay or a real device is.
- `source` is a subclass of `esp32tl.Model`, whose times are `Duration`s on the
  board's clock, or any object with the four methods of `esp32tl.Source`, whose
  times are nanoseconds as `int`s. The methods are the same four, with the same names:

  | Method | Called | Returns |
  |---|---|---|
  | `receive(at, data)` | When the firmware's bytes cross the wire. `at` is the instant the firmware wrote the first byte of `data` into the TX FIFO; each byte after came within one character time of the one before. esp32sim does not pace the transmission at the baud, so what the firmware writes in one go comes at about one instant. The bytes come cut anywhere: find a request by its terminator, or by the silence after it with `IdleFramedModel` | The answers, `(at, bytes)` pairs (a `Timed`), each stamped `latency()` or more after `at` |
  | `poll(now)` | At every turn of the link | What the part sends unprompted, each stamped `now` or later |
  | `quiet_until()` | After `poll(now)` | The next time it sends unprompted, later than `now`; `None` for nothing scheduled |
  | `latency()` | At every turn | The shortest time in which it answers; `None` when it answers nothing |

  A model that only answers starts from `ReactiveModel`, as `AtResponder` above does: it defines
  `receive` and sets `answer_after`, and the base answers the other three. One of a part that
  frames by silence, as a Modbus RTU slave, starts from `IdleFramedModel`, which gets each frame
  in `on_frame(at, frame)` ([the bases](models-user.md#a-model-that-only-answers)). A `Model`
  subclass defines all four: they are abstract, so one that lacks one, or misspells it,
  cannot be made (`TypeError: Can't instantiate abstract class Part without an
  implementation for abstract method 'poll'`, as Python 3.12 on words it), rather than be a model
  that silently says nothing. A source in nanoseconds has the same four, takes `t: int` and
  `now: int`, and returns `(t, bytes)` pairs with `t` an `int`, an `Output` of
  `esp32tl.link.boardlink`; the run is the same, to the nanosecond and the byte. Prefer it for a
  source that exists already, for one that is itself a proxy of another (a `Model` behind a proxy
  is not a `Model`, and is called in nanoseconds), and for one whose own cost matters: a `Model`
  costs a `Duration` for every instant it is given and every one it returns, and a check of each.
  Everywhere else, a `Model` keeps the unit arithmetic out of the test.

  The board runs ahead of the model by up to `latency()` and up to `quiet_until()`: an answer
  stamped sooner than its latency, or something sent before the `quiet_until()` it gave, ends the
  run, with the link's error in the table below. A model that answers nothing returns `[]` from
  `receive`, and `None` from `latency()`.
- What a model sends goes into the chip at the profile's `baud` for the route. An output may give
  its own line rate as a third item, `(at, bytes, baud)` (a `TimedAtRate`, `(Duration, bytes,
  int)`; `(t, bytes, baud)` in nanoseconds), with `baud` a positive `int`, and goes in at that rate.
  Each output has its own rate, so a model can answer a rate command such as `AT+IPR=115200` at the
  old rate and send its next output at the new one: the runner sends each `uart_rx` at its own
  rate, after what is already on the line. A model's rate is never the firmware's unless it says
  so: a pair always goes in at the profile's `baud`, so a firmware that sets the wrong rate still
  meets the frame errors it would meet on a board. Declare `receive` and `poll` as returning
  `Iterable[Timed | TimedAtRate]` when they return triples.
- A model may define any of these optional methods, of either kind; each is called only when the
  model has it, as `supply` is. A `Model` gets `Duration`s, a source in nanoseconds `int`s:

  | Method | Called | What it is for |
  |---|---|---|
  | `supply(on)` | `board.power_off()` calls `supply(False)`, and the `power_on()` after it `supply(True)`, at the board's time. It starts with power: the first `power_on()` calls nothing | A part on the board's supply, as the GNSS receiver and the modem are. A model without it keeps going through a power cycle; what it sends while the chip is off is lost |
  | `chip_reset(at, boot)` | At each reset of the chip, `at` its instant and `boot` the `Boot` that starts there, an `esp32tl.Boot` of both kinds of source: once for each of [`board.boots`](#resets-and-power-cycles) after the first, whether `board.reset()` of any kind, the firmware, a watchdog or a wake from deep sleep caused it. The first `power_on()` is no reset and calls nothing; a `power_on()` after a `power_off()` calls `supply(True)`, then `chip_reset` once the test waits. A `chip_reset` that a proxy's `__getattr__` gives is called too; an attribute of that name that cannot be called is ignored | A part that restarts with the chip, or says something again when the chip comes back ([below](#a-part-that-the-chips-reset-restarts)) |
  | `transmitted(at, baud)` | Before each `receive` on a UART, with the rate of the transmission whose bytes `receive` gets: the firmware's UART's rate, `None` while it has none set | A part that listens at one rate and must tell that a command came at another, to ignore it or take it as garbage |
  | `configured(at, baud, transmits, receives)` | When the firmware's routes on the wire change: `transmits` whether a UART's TX reaches the route's `tx`, `receives` whether a UART's RX listens on its `rx`, `baud` the route's rate, `None` while unset; the receiving route's when two ports share the wire | A part that follows the rate the firmware receives at |
  | `frame_errors(at, count, baud)` | When `count` bytes the model sent were dropped as frame errors on the route's RX pin (the runner's `frm_err` warning, merged), `at` the first drop; `baud` is the firmware's rate there, `None` with none set | A part, or a test, that searches for the firmware's rate, or a firmware that searches for the part's. In the chip each dropped byte raises the UART's frame-error interrupt and never reaches the FIFO, which is how the firmware sees the wrong rate. Without this method a `frm_err` fails the run (below) |

  Raising in any of them fails the run, as raising in `receive` does. The warning goes into the
  test report either way. A model that changes its rate in `tests/test_uart_rates.py`:
  [models](models-user.md#a-model-that-changes-its-line-rate).
- The model is called from the link's thread, inside the test's waits, while the runner waits for
  its answer: it must not block, and must not wait on the wall clock.
- What a model may read from the board inside its calls, given the board in its constructor:
  - `board.utc_at(at)`, the world's time at an instant: `board.utc_at(now)` in `poll(now)`, and
    `board.utc_at(at)`, or the instant of the answer, in `receive(at, data)`. This is how a model of
    a part that reports wall-clock time (a GNSS receiver of its own, an RTC chip, a modem
    answering `AT+CCLK?`) dates what it sends, and it is right under `board.power_on(utc=...)`
    ([a model that dates what it sends](models-user.md#a-model-that-dates-what-it-sends)).
  - `board.lines.level(line)`, what the firmware drives the line to: in `poll(now)`, the level
    the firmware drove up to `now`.
  - `board.now`, the instant of the link's last turn: in `poll(now)` it is `now`; in
    `receive(at, data)` and `chip_reset(at, boot)`, which run between two turns, it is the turn
    before, no later than `at`. Date by `at` and `now`, not by `board.now`.

  It must not call anything that waits, `board.wait`, `board.wait_until`, `board.wait_for_wake`
  or `console.expect`, nor anything that changes the run, `board.power_on`, `board.power_off` or
  `board.reset`: the board stands still while the model runs, and the link is the thread that
  would move it.
- What it refuses, at the call: an object without one of the methods, or with one that cannot be
  called, with
  `TypeError: uart.aux.model: <...> is not a Source: it has no poll, quiet_until, latency`; a
  second source, `SourceError: uart.aux has its source already: one per test`; and a model after
  power-on, `SourceError: uart.aux: the board is on already: give an interface its source before
  board.power_on()`. On `uart.gnss` or `uart.modem` it goes in place of esp32tl's model, whose
  calls then raise `SourceError` (`uart.gnss has a model of the test's: it has no receiver to
  describe; one source per test`, `uart.modem has a model of the test's: it has no modem to
  describe; one source per test`). The
  `serial` backend skips the test at the call: `serial: uart.aux takes no model source on this
  backend, only real`.
- What the model does wrong during the run ends the run, as a link error: a test that waits gets
  `RunEnded`, which names it, and the teardown `the link failed: ...`. The run's log has what
  crossed the wire until then. The checks are the same for both kinds; a `Model` is told in
  `Duration`s, as `str` writes them (`0.0020005 s`), a source in nanoseconds in `int`s:

  | The model | A `Model`'s error | A source in nanoseconds' error |
  |---|---|---|
  | Raises in a method | `uart.aux.receive raised ValueError: ...`, and so for `poll`, `quiet_until` and `latency` | The same |
  | Is a `Model` behind a proxy, which is called in nanoseconds | — | `uart.aux.receive raised TypeError: unsupported operand type(s) for +: 'int' and 'Duration'`, or whatever the model's arithmetic on an `int` raises: give the route the `Model` itself, or a proxy whose `__class__` is the model's, which `isinstance` sees |
  | Returns from `receive` or `poll` something that is not a `(t, bytes)` pair or a `(t, bytes, baud)` triple, `baud` a positive `int` | `uart.aux.receive returned (2000500, b'OK'), not a (Duration, bytes) pair or a (Duration, bytes, baud) triple`; `uart.aux.poll returned (seconds(0.001), b'OK', 0), not a (Duration, bytes) pair or a (Duration, bytes, baud) triple` | `uart.aux.receive returned [1, 2], not a (t_ns, bytes) pair or a (t_ns, bytes, baud) triple`, `t` not an `int` |
  | Sends bytes the firmware's UART drops as frame errors, and has no `frame_errors` | `uart.aux sends at 9600 baud on GPIO 27, and the firmware's UART1 receives there at 115201 baud: 4 bytes dropped as frame errors (frm_err)`: of the rates the model's bytes went in at by then, the last the firmware's does not read (more than 3 % off), or the last of all; the firmware's as its UART's clock divider gives it. A warning without its count of bytes ends the run so even for a model with `frame_errors` | The same |
  | Raises in `frame_errors`, `chip_reset`, `transmitted` or `configured` | `uart.aux.frame_errors raised ValueError: 4 bytes lost`, and so for the other three | The same |
  | Stamps an answer sooner than its `latency()`, or sends before the `quiet_until()` it gave | `uart.aux sent bytes stamped 0.0020005 s in the turn at 0.0030005 s: it answered sooner than its latency, or sent past its quiet_until` | `uart.aux sent bytes stamped {t} ns in the turn at {now} ns: ...`, the rest the same |
  | Returns from `quiet_until()` what is not of its kind | `uart.aux.quiet_until returned 1.5, not a Duration` | `uart.aux.quiet_until returned 1.5, not nanoseconds` |
  | Returns from `quiet_until()` a time not after the turn | `uart.aux is quiet until 0.002 s, not after the turn at 0.002 s: what it sends by then belongs in this turn` | `uart.aux is quiet until {t} ns, not after the turn at {now} ns: ...`, the rest the same |
  | Returns from `latency()` what is not of its kind, or below 0 | `uart.aux declares a latency of 1000000, not a Duration`; `uart.aux declares a latency of -0.001 s` | `uart.aux declares a latency of -1 ns`, for anything but an `int` of 0 or more |

- The report names it by its class, `uart.aux: the model of AtResponder; 156 bytes in, 233 out`,
  the run's log has the step `uart.aux.model(AtResponder)`, and a tap of the route records it as
  `model:AtResponder` ([taps](run-report-user.md#what-a-tap-writes)).

#### A part that the chip's reset restarts

`chip_reset(at, boot)` tells a model of each reset, also of the ones the firmware causes, so the
test need not call the model after `board.reset()` or watch `board.boots` for it. It returns
nothing: the model notes the instant, `quiet_until()` says when the part is ready again, and `poll`
sends what it sends then. [Writing a model](../guides/writing-tests.md#writing-a-model) has one that
prints its banner again.

- What the model sends because of a reset may be stamped `latency()` after `at`, or later: the
  board stops to ask the model no later than that, and asks its `quiet_until()` again then. A model
  whose `latency()` is `None` may be asked at any time after the reset, and a banner it then
  stamps before `now` ends the run.
- Bytes that go in before the firmware has set its UART up again are lost, and counted in
  `unrouted_rx_bytes` in the link's report.
- What the model has returned already still goes in at its time, also after the reset: `chip_reset`
  cannot take it back. An answer due once the firmware has set its UART up again reaches the new
  boot, which never asked for it. A part that forgets a pending answer when it restarts keeps it
  instead of returning it from `receive`: `quiet_until()` gives the instant it is due, `poll`
  returns it then, and `chip_reset` drops it. Its `latency()` is still no longer than the part
  takes to answer.
- Which parts restart is the board's wiring, and `boot` says what kind of reset it was. A panic, a
  watchdog, `esp_restart()` and a wake from deep sleep do not move the chip's EN pin, so a part
  whose reset line is on EN restarts only when `boot.cause` is `POWERON_RESET`, which
  `board.reset()` without a `kind` and `board.power_on()` give. A part held in reset by a GPIO reads
  `board.lines.level(line)` in `poll(now)`: after a reset it is `None` until the firmware drives the
  line again. Do not read it in `chip_reset`: there it is still what the boot that ended drove, or,
  after a power cycle, `None`, since the chip let go of its pins when the supply went off.
- A `board.reset()` comes with the test's next wait, as its `Boot` does. With a
  `board.power_off()` right after it and no wait between them, `supply(False)` comes first: a
  model on the supply that has both methods remembers that it has no power.

### The modem fixture

`modem` is the profile's `uart.modem`, available on `lilygo-t-a7670g-r2`. Select its model with
`modem.signal(dbm=-73)` or another model call before `board.power_on()`, or select a recording with
`modem.replay(path)`. `modem.tap(path)` records both directions. A selected model responds to AT,
reads PWRKEY and drives RI through `lines`; the test can inspect all GPIO events, but cannot drive
or release the model's RI. Model changes use `by="model"` in `lines.events()`; `level()` continues
to read only the firmware side. The model adds a 1 ms response latency to the lines interface.

See [the modem guide](modem-user.md) for signal, registration, power, clock and operator, a hung
modem and RESET, command history and limits.
There is no default modem route on `esp32-devkitc`: `board.modem` there raises
`BackendError: the board profile esp32-devkitc has no uart.modem; its interfaces are console, uart.gnss, sd_card, i2c.main, wifi, bluetooth, display`
where the test body reaches it, and the `modem` fixture is an error at setup with the same message
after `esp32sim: ` ([where it fails](#one-board-and-its-interfaces)).

### The wifi fixture

`wifi` is the chip's Wi-Fi air, which every board profile has: every chip a profile may name has
the radio. `access_point(...)` gives the device a network to join; `station(...)` joins the device's
own SoftAP ([below](#a-virtual-station-joins-the-devices-softap)). Until the test configures one,
there is no virtual peer on the air. From `tests/test_http_request.py`, where ESP-IDF's unmodified `http_request`
example joins with ESP-IDF's default SSID and passphrase and fetches a page
([validation firmware](validation-firmware-user.md)):

```python
from esp32tl.units import seconds

pytestmark = pytest.mark.app_path("../firmware/http_request")


def test_joins_and_fetches_from_the_tests_server(board):
    network = board.wifi.access_point("myssid", password="mypassword")
    network.http.serve("/", "hello from the test\n")
    board.power_on()
    request = board.wait_until(network.http.next_request("/"), within=seconds(30))
    assert request.header("Host") == "example.com:80"
```

- `wifi.access_point(ssid, *, password=None, channel=6, bssid=None)`, before `board.power_on()`,
  puts an access point on the air from power-on: open without a password, WPA2-PSK with one, on
  `channel` 1 to 14, at `bssid` (`02:53:49:4d:00:01`, esp32sim's, unless given). It returns the
  simulated network behind it, an `Internet`: a DHCP server gives the station `10.64.0.2`, and DNS,
  NTP, the MQTT broker on 1883 and an HTTP server on 80 answer, all on the board's clock
  ([the network](network-user.md)). Once per test; `wifi.network` returns the same network later.
- `wifi.nearby(ssid, *, channel=1, rssi=-60, secure=True, bssid=None)`, before `board.power_on()`
  and after `access_point`, adds a network around the station: a scan lists it on `channel` at
  `rssi` dBm, WPA2-PSK when `secure`, and nothing can join it. At most 32.
- `wifi.access_point_off()` takes the access point, and the networks around, off the air from the
  board's current instant, as one that shuts down: a station that has joined gets a
  deauthentication with reason 3, "leaving" (ESP-IDF's examples print `Wi-Fi disconnected 3`).
  The network behind it loses the TCP connections the test opened and the replies it had
  queued; the device's connections stay open at the network's end until their service gives up,
  the broker at its keepalive ([the Will](network-user.md#a-lost-link-and-the-will)).
  `wifi.access_point_on()` puts a fresh access point back on the air from the board's current
  instant, and the station must join it again, DHCP included. A switch to the state the access
  point is in already does nothing. Both after `board.power_on()`, or before it to start off the
  air ([the runner](runner-user.md)).
- `wifi.on_air`, `wifi.configuration` (the `AccessPoint` given, or `None`), `wifi.around` (the
  `Nearby` networks) and `wifi.events` (each switch, an `AirEvent(t, on)` with `t` in nanoseconds
  of the board's time) describe what the test set up.
- The parameters are checked when called: `ValueError` for an SSID that is not 1 to 32 bytes
  (`wifi.access_point: an SSID has 1 to 32 bytes, '' has 0`), a WPA2 password that is not 8 to 63
  bytes (`wifi.access_point: a WPA2 password has 8 to 63 bytes`), a comma in either
  (`a comma cannot reach esp32sim's access point`), a channel outside 1 to 14, a BSSID that is not
  six hexadecimal octets or is `00:00:00:00:00:00`, and a network around with the access point's SSID or BSSID
  (`wifi.nearby: 'myssid' would be the access point`). `SourceError` for a second access point
  (`wifi has its access point already: one per test`), `nearby` before `access_point`
  (`wifi.nearby: the networks around need wifi.access_point() first`), a switch or `wifi.network`
  without an access point (`wifi has no access point: give it with wifi.access_point()`), and
  `access_point` or `nearby` after `board.power_on()`
  (`wifi: the board is on already: give an interface its source before board.power_on()`).
- On [serial](serial-backend-user.md) the access points are whatever is around the real board:
  `access_point` and `nearby` skip with `serial: wifi takes no model source on this backend, only real`.
- The report of the run has `wifi: access point 'myssid', channel 6, WPA2-PSK`, a line per network
  around, then the network's events; the `esp32sim_link` property has `wifi`
  ([the esp32sim backend](esp32sim-backend-user.md#the-links-report)).

### The bt fixture

`board.bluetooth`, also the `bt` fixture, is the chip's Bluetooth, which every board profile has, as
every chip a profile may name does. On the classic ESP32 the peers are Bluetooth Classic devices,
`SppPeer` and `BluetoothDevice`; on a chip whose controller is LE only (the ESP32-S3, the C3 and the
C6) the firmware's controller is LE only too, of the profile's chip,
and the peers are `BlePeripheral` and `BleCentral`, with their GATT databases, advertising and
pairing ([Bluetooth LE](bluetooth-peer-user.md#bluetooth-le-bleperipheral-and-blecentral)). On
esp32sim it puts the firmware's controller on an air around the board, on the board's clock, where
the test puts the devices the firmware talks to or finds, and the run forwards the firmware's HCI to
that controller:

```python
from esp32tl import SppPeer
from esp32tl.units import seconds


def test_the_firmware_opens_spp(board):
    peer = SppPeer(board.bluetooth.air, name="ESP_SPP_ACCEPTOR", pin="1234", source=model)
    board.power_on()
    board.wait_until(lambda: peer.channel_open, within=seconds(20))
```

- `board.bluetooth` is asked for the first time before `board.power_on()`, as the `bt` fixture is:
  the runner then gets `--bt` and the application's ELF. Asked for the first time after it, it
  raises `SourceError: bluetooth: the board is on already: give an interface its source before
  board.power_on()`.
- `board.bluetooth.add_elf(path)` before `board.power_on()` names the ELF of another image the
  firmware may boot, one an OTA update writes into another app partition, built from other
  sources or at another version: the firmware's controller then starts in that app too. `path`,
  relative to the test file's directory, is the ELF or a build directory, whose application ELF it
  takes; it returns the ELF's resolved path, and `board.bluetooth.elfs` lists them, each once. The backend passes
  the runner one more `--bt` for each ([esp32sim backend](esp32sim-backend-user.md#an-app-from-another-slot-or-another-build-an-ota-update)).
  After `board.power_on()` it raises as `board.bluetooth` does then; a file that is not an ELF
  raises `ValueError: bluetooth.add_elf: PATH is not an ELF file`, and a directory that is no
  build a `BuildError` that starts `bluetooth.add_elf: `. The same image in another slot
  needs nothing: it is the build's ELF.
- A build with no ELF of the application: `board.bluetooth` raises `BackendError: bluetooth: BUILD
  holds no ELF of the application, whose symbols the runner's --bt needs` where the test body
  reaches it, and the `bt` fixture is an error at setup with the same message after `esp32sim: `
  ([where it fails](#one-board-and-its-interfaces)).
- Time on `board.bluetooth.air` is the board's: the test waits through the board, and what it does
  on the air, making a device, switching one off, setting its `rssi`, happens at the board's
  current instant. Its `wait`, `advance` and `run` raise `AirError`.
- The firmware's controller answers its host 100 µs of board time after the instant the packet it
  answers was sent. The host reads the answer at a later poll of the VHCI: its controller task
  hands it at most one packet a poll, and after a packet the next poll returns nothing, so an
  answer waits behind those before it ([protocol 5.22](../protocol.md#522-hci_tx-and-hci_rx-ext-34)).
- Bluetooth histories use `Duration` on the board's clock: `peer.events` contains
  `ChannelEvent(at, direction, data)` named tuples, `peer.refused` contains `Refusal(at, why)`,
  `peer.pairings` and `bt.pairings()` contain frozen `Pairing` records with `t: Duration`, and
  `bt.unknown_commands()` contains `UnknownCommand(t, op_code, name)` named tuples with
  `t: Duration`. These times compare directly with GPIO `LineEvent.t` and MQTT `Message.at`.
  A peer on standalone `Air()` instead uses that air's clock starting at creation.
  The report and integer `t_ns` fields in `esp32sim_link` JSON are unchanged.
- On [serial](serial-backend-user.md) the test skips where it first reaches `board.bluetooth`, at
  setup for the `bt` fixture: `serial: bluetooth takes no model source on this backend`.
- `board.bluetooth.tap(path)` before `board.power_on()` records the HCI between the firmware's host
  and its controller, every packet both ways, and writes it at teardown as a btsnoop file, with its
  header in `path` with `.json` added ([tapping the HCI](run-report-user.md#tapping-the-hci)).
- What the devices are, what the firmware's controller does and what the report says are in
  [Bluetooth peer](bluetooth-peer-user.md#in-front-of-the-firmware-boardbluetooth).

## The test's timeout

The board's time and the wall clock are apart: the board stands still while the test body runs,
and the runner waits for it for as long as that takes. What ends a test whose run hangs, in the
harness or in the emulator, is its timeout in wall time, from
[pytest-timeout](https://github.com/pytest-dev/pytest-timeout), which esp32tl installs with it.

Every test that uses `board` gets 600 s (`DEFAULT_TIMEOUT` in `esp32tl/pytest_plugin.py`) unless
the session or the test sets a timeout: `--timeout`, the `PYTEST_TIMEOUT` environment variable,
the `timeout` ini option, or a `@pytest.mark.timeout(...)` marker. A timeout of 0 set that way
turns the limit off, and is kept. A test that runs out fails with
`Failed: Timeout (>600.0s) from pytest-timeout.`, and its teardown ends the runner. pytest-timeout
turns itself off while a debugger such as pdb runs, unless `--timeout-disable-debugger-detection`
is given. With `-p no:timeout` there is no timeout.

The limits a test states, `within=` and `timeout=`, are part of what it tests, on the board's
clock; the wall-time timeout says only that something is stuck.

## The test's cost in guest instructions

On esp32sim every test that uses `board` reports how many instructions its firmware ran, on every
core of the chip, from power-on to the end of the run: its resets, power cycles and deep sleeps
included, since the run keeps going through them. The time a core waits for an interrupt, as an idle
FreeRTOS task does, adds nothing. A wait the firmware polls through counts in full, though, as any
other code does: a driver that asks a slow SD card again and again runs about one instruction per
CPU cycle for all of `sd_card.delay(...)`, 160 million a second at 160 MHz and 240 million at 240
MHz ([how to keep that small](#making-the-card-fail-or-slow-down)), unless the test has
[the `sd_card_stall` marker](#stalling-a-firmware-that-polls-a-slow-card). That count is what the test cost
the emulator, and unlike wall time or CPU time it is the same on every run and every host for one
image and one test, so it can be bounded in CI without allowing for a busy machine
([decision](../decisions/harness.md#a-tests-emulation-cost-is-bounded-in-guest-instructions-not-in-time)).

That holds while the test's inputs come at the same emulated times on every run. A test with a
[`real` source](real-source-user.md) or a [network bridge](network-user.md) runs on the wall clock
and does not repeat: its count is reported and its budget checked, and both can come out differently
from one run to the next, so give such a test a budget with room, or `None`.

It is in four places:

- the `guest_instructions` user property, an integer, which `--junitxml` writes as
  `<property name="guest_instructions" value="4567772"/>` for `tests/test_hello_world.py`;
- `stats.instructions` in the `esp32sim_link` user property, beside the run's other counts
  ([the link's report](esp32sim-backend-user.md#the-links-report));
- the `esp32sim link` report section, as `  guest instructions 4_567_772` under the `stats:` line;
- `board.guest_instructions` once the run has ended, for a fixture of the project's own that runs
  after the board's teardown; `None` before then and on serial.

A test with a board it never powers on ran no instructions and has no count. A test on the serial
backend has none either: a real chip counts nothing for the harness.

### An instruction budget

A budget fails a test that runs more instructions than it allows. `esp32tl_instruction_budget` sets
one for every test that uses `board`, a whole number, with `_` between digits if you like, as in a
Python literal:

```toml
# pyproject.toml
[tool.pytest.ini_options]
esp32tl_instruction_budget = "5_000_000_000"
```

The closest `instruction_budget` marker replaces it for one test, its class or its module: a whole
number, or `None` for no budget at all.

```python
import pytest


@pytest.mark.instruction_budget(30_000_000_000)  # the OTA download takes most of it
def test_update_over_the_air(board): ...


@pytest.mark.instruction_budget(None)  # a soak test: as long as it takes
def test_a_day_on_the_road(board): ...
```

Without either, no test has a budget. A test that runs more than its budget fails at the end of its
teardown, after its body and every fixture, as an error, and its report shows the run as any failed
test's does:

```
the test ran 25_131_004_982 guest instructions, over its instruction budget of 5_000_000_000 (esp32tl_instruction_budget = 5_000_000_000): make it cheaper, or raise the budget with @pytest.mark.instruction_budget(N) on the test, or esp32tl_instruction_budget for every test; @pytest.mark.instruction_budget(None) takes it off
```

The source in brackets is `instruction_budget(N)` when the marker set it. The test's own failure
comes first: a test whose body failed and that also ran over its budget is reported as `FAILED`, with
its own error, and then as `ERROR` at teardown, with this one; in JUnit XML its `<failure>` comes
before the `<error>`. A teardown that fails for another reason, as a runner that exited with an
error or a fixture of the test's own that raised, reports that instead of the budget. A test has one
board, and so one run, whose count already holds every boot; a test that a plugin runs again after a
failure is held to its budget each time on its own. Since waiting for an interrupt adds nothing to
the count, a budget does not catch a test that only idles for longer.

With a budget, the `esp32sim link` section ends with how the test stood against it, also when it
passed: `instruction budget: 4_567_772 guest instructions, within the budget of 5_000_000_000
(esp32tl_instruction_budget = 5_000_000_000)`, or `over the budget`. Where there is no count, on
serial or for a board never powered on, the budget does not apply, and the section says so:
`instruction budget: 5_000_000_000 (esp32tl_instruction_budget = 5_000_000_000), not checked: the
run has no count of guest instructions`.

A run on esp32sim that should have a count and ended without one, as when the runner could not
write its stats before it exited, does not pass unchecked. A test that passed until then fails with
`the run ended without the runner's stats, so the test's instruction budget of 5_000_000_000
(esp32tl_instruction_budget = 5_000_000_000) cannot be checked`.

A budget that is not a whole number above 0 stops the run before any test, with exit code 4:
`ERROR: esp32tl_instruction_budget must be a whole number of guest instructions above 0, such as
5_000_000_000, not 'lots'`, or for a marker, `ERROR: {test id}: instruction_budget takes a whole
number of guest instructions above 0, or None for no budget, not 0`; a marker given anything but
one argument, `instruction_budget takes one argument, the whole number of guest instructions or
None, not ...`.

To pick a budget, run the suite once and read the `guest_instructions` of each test from the JUnit
XML; give the project a budget a little above the dearest ordinary test, and a marker to each test
that is meant to cost more. A test that goes over it later has grown dearer, and the reviewer sees
it in the pull request rather than weeks later in the suite's duration.

## Tapping the console

`console.tap(path)` before `board.power_on()` records the console on either backend. It returns
a `Tap` and writes at teardown, with paths relative to the test file, one tap per console, and the
same file collision checks as `gnss.tap`. Its clock is `emulated-fifo-write` on esp32sim, `wall` in
a run with a [real source](real-source-user.md), and `wall` on serial, stamped after reader polls with polling, USB, driver and scheduling delays.
See [taps](run-report-user.md).

## Backends and test ids

A test that uses `board`, directly or through another fixture, runs once on the selected backend,
with its name in the id: `test_hello_world[esp32sim]` or `test_hello_world[serial]`. Tests without
`board` in their fixture dependencies are not parametrised.

`--esp32tl-backend NAME` chooses `esp32sim` or `serial`. Serial also requires an exact `--port`
(or an indirectly parametrised `port` ); missing, blank or wildcard ports are refused before
setup. The default is **esp32sim only**; serial requires explicit selection so ordinary test
runs never claim a USB board. [esp32sim](esp32sim-backend-user.md) runs on emulated time;
[serial](serial-backend-user.md) uses pytest-embedded's `esp,idf` services, `--port`, autoflash
and
`--skip-autoflash y`, and wall time. An unknown backend is a usage error (exit code 4):
`--esp32tl-backend: invalid choice: 'qemu'`.

`--esp32tl-show-run` puts [the run on the board's clock](run-report-user.md#the-run-on-the-boards-clock)
in the report section of every test that uses `board`, also one that passed, where without it
only a test that failed has it. pytest shows a passing test's section with `-rA`, so select the
test you are looking into by its node id, `pytest FILE::TEST --esp32tl-show-run -rA`, as
`pytest tests/test_gnss.py::test_assist --esp32tl-show-run -rA` in a project with such a test.
The flag changes nothing else: the user property, the taps and the outcome stay as they are.

`@pytest.mark.app_recording(path)` optionally checks a reference recording's `app_sha256` against
the artifact before serial opens its port, including with skip-autoflash. It takes one path,
relative to the test file or absolute, and is ignored on esp32sim. See
[builds and flashing](serial-backend-user.md#builds-and-flashing) for its guarantees and errors.

What is at the far end of an interface is what the test does with it before power-on, as
`gnss.replay(path)`, and so is whether it is tapped, as `gnss.tap(path)`; a backend that cannot
give that source or tap skips the test at the call, with the reason, and one that no backend gives
is an error there. Both are described in
[board profiles](board-profiles-user.md#saying-what-a-test-needs).

## Options esp32tl refuses

esp32tl chooses the backend, the app and the build of every test that uses `board`, so when at
least one selected test uses it, these options stop the run before any test, with exit code 4 and
one line. So does a temporary directory too long for pytest-embedded's sockets:

| Option or setting | Message |
|---|---|
| `--embedded-services`, `--app-path`, `--build-dir` | ``ERROR: --{option} is set: esp32tl chooses it for every test that uses `board` (the backend through --esp32tl-backend, the app through the app_path marker or esp32tl_app_path, the build through that marker's build_dir keyword, esp32tl_build_dir or the app's build/ directory)`` |
| `--count` with any value but 1 | `ERROR: --count is set: esp32tl runs one board in a test` |
| An `app_path` or `board_profile` marker in a `pytest.param(..., marks=...)`, or added by a hook | `ERROR: {test id}: the {marker} marker reached the test after esp32tl read it, from a pytest.param or a hook: put it on the test, its class or its module` |
| A temporary directory (`TMPDIR`) too long for the Python that runs the tests, never one of at most 71 bytes on macOS or 75 on Linux ([the length of `TMPDIR`](../guides/writing-tests.md#the-length-of-tmpdir)); not with `--collect-only` | `ERROR: the temporary directory {path} is {n} bytes long, and pytest-embedded's sockets need at most {max} on this Python: set TMPDIR to a shorter directory` |

A test is selected when `-k` and `-m` leave it in the run: `-k test_two --app-path elsewhere`
passes when `test_two` does not use `board`. In that case the options go to pytest-embedded as
usual.

A test that parametrises pytest-embedded's `count` itself above 1, as in
`@pytest.mark.parametrize("count", [2], indirect=True)`, gets an error at setup:
`count is above 1: esp32tl runs one board in a test`.

## What a failure looks like

- The backend cannot give a source or a tap the test asks for: the test is skipped on it, at the
  call ([board profiles](board-profiles-user.md#when-a-backend-cannot-give-it)). Serial skips
  models, replays and taps on UART peripherals, and SD-card models.
- The backend cannot start (no runner, no ROM ELF, no usable build): an error at setup, the test
  body does not run, and the message starts with the backend name, `esp32sim: ` or `serial: `.
  See [esp32sim](esp32sim-backend-user.md#when-the-backend-cannot-start) and
  [serial](serial-backend-technical.md#failure-modes) for their setup errors.
- A source or a tap given after `board.power_on()`, or a second one on the same route, or a card
  for a slot that holds one: the test fails with `SourceError`; an object given to
  `board.uart(role).model` that is not a `Source` with `TypeError`; a recording that cannot be replayed fails it with `RecordingError` or
  `ReplayError` ([replay](replay-user.md#what-a-replay-refuses)), a tap into a directory that
  does not exist with `FileNotFoundError` ([taps](run-report-user.md#when-the-test-gets-it-wrong)),
  and the receiver model told what it cannot be with `ModelError`
  ([models and units](models-user.md#when-the-test-gets-it-wrong)).
- A test that set up a source or a tap, or drove a line, and passed without calling
  `board.power_on()` gets an error at teardown, since it ran no firmware:
  `esp32sim: the test set up the replay of uart.gnss and never called board.power_on(): it ran no firmware`,
  `the model of uart.gnss` for a receiver, `the level of modem.ri` for a line, or
  `a card in sd_card` for a card.
- A wait or an expect whose condition does not hold in its time: `NeverHappened`.
- A reset the firmware caused while the test watches resets, which `allow` does not name:
  `UnexpectedReset` at the first turn after it, from the wait it interrupted, naming the boot, its
  reasons, the wait and the console lines before it; at teardown when no wait raised it
  ([failing a wait at an unexpected reset](#failing-a-wait-at-an-unexpected-reset)).
- The run ends while the test waits: `RunEnded`, which names the board's time it ended at (from
  the runner's statistics; without them, `after the turn at` the last turn the test saw, or
  `before its first turn`), what
  the test waited for, the runner's exit code and its last output, and first what the harness found
  wrong with the link, if anything
  ([when the runner exits](esp32sim-backend-user.md#when-the-runner-exits)):
  `RunEnded: the run ended before its first turn while the test waited for 'Hello world!' on the console: the runner exited with code 2; its last output:`
  followed by the output.
- The runner exited with an error, had to be killed, or the harness found the link to it wrong:
  an error at teardown, even when every expect passed
  ([esp32sim backend](esp32sim-backend-user.md#when-the-run-fails)). A test that failed on
  `RunEnded` has said so already, and gets no second error.
- The test runs out of its wall-time timeout: `Failed: Timeout (>600.0s) from pytest-timeout.`
  ([the test's timeout](#the-tests-timeout)).
- The test ran more guest instructions than its budget allows: an error at teardown, after the
  test's own outcome, `the test ran N guest instructions, over its instruction budget of B (...)`
  ([an instruction budget](#an-instruction-budget)).

Every test that uses `board` also reports what the run told: a section `esp32sim link`, which
pytest prints with a failure or with `-rA`, and the `esp32sim_link` user property, a JSON string
that `--junitxml` writes into the report
([the link's report](esp32sim-backend-user.md#the-links-report)). Its first line names the build
the test loaded, `build: {directory} ({kind} for {chip}); app_sha256 {sha256}`, so that a build
directory other than the intended one shows
([the run on the board's clock](run-report-user.md#the-run-on-the-boards-clock)). For a test that
failed, the section ends with the run on the board's clock: what the test did, what the firmware
printed and the bytes on every route, in the order they happened
([the run on the board's clock](run-report-user.md#the-run-on-the-boards-clock)).

esp32tl automatically filters the exact warning
`PytestExperimentalApiWarning: record_xml_attribute is an experimental feature`, caused by
pytest-embedded's `app_path` fixture for every test. No consumer configuration is needed.
Other experimental API warnings remain visible. This also silences the same warning from your
own use of `record_xml_attribute`: pytest emits it when setting up the shared fixture and does
not distinguish its callers. Your `filterwarnings` ini settings, `-W` options and
`@pytest.mark.filterwarnings` take precedence; for example, `filterwarnings = ["error"]` or
`pytest -W error` turns it into an error again.

Revisit this filter if pytest-embedded stops requesting the fixture or pytest makes the API
stable ([decision](../decisions/harness.md#filter-the-xml-attribute-warning-as-an-overridable-default)).

## Names the plugin takes

- **`board`, `console`, `gnss`, `lines`, `sd_card`, `card_cache`, `wifi`**: the plugin's fixtures; a project's own fixture of one of these
  names overrides it, as pytest has it.
- **`board`**: esp32tl parametrises every test that asks for a fixture of that name, matched by
  name. A project's own `board` fixture, in a session where esp32tl is installed, gets the
  backend's id (`test_mine[esp32sim]`) and the plugin's parameters as well.
- **The `app_path`, `board_profile`, `instruction_budget` and `sd_card_stall` markers**: esp32tl registers them
  and reads them on every test that uses `board`. A project's own marker of one of these names
  means esp32tl's there. An older esp32tl may not know all of them
  ([a marker the installed version does not know](#a-marker-the-installed-version-does-not-know)).
- **The `guest_instructions` user property**: esp32tl's, on every test whose run on esp32sim
  ended with the runner's stats ([the test's cost](#the-tests-cost-in-guest-instructions)).
- **The `esp32tl_instruction_budget` ini option**: esp32tl's, for
  [an instruction budget](#an-instruction-budget).
- **The `esp32tl_card_cache_mib` ini option**: esp32tl's, for [`card_cache`](#keeping-a-prepared-card).
- **The `esp32tl_app_path`, `esp32tl_build_dir`, `esp32tl_board_profile` and
  `esp32tl_board_profile_path` ini options**: esp32tl's, for [project defaults](#project-defaults).
- **`pytest_runtest_setup`**: esp32tl's runs first and numbers the TLS certificate authorities
  from 0 again, skipping the numbers of CAs still held, so that a test's own CAs have the same
  keys alone as in the suite ([TLS](network-user.md#dns-time-and-services)).
- **The `timeout` marker**: pytest-timeout's; esp32tl adds it to a test that uses `board` and has
  none, unless the session sets a timeout.
- **`app_path`, `build_dir` and `embedded_services`**: esp32tl parametrises them for a test that
  uses `board`. A test that also parametrises one of them itself is a collection error:
  `duplicate parametrization of 'app_path'`.

### A marker the installed version does not know

A marker newer than the esp32tl you installed is to pytest a name nobody registered, like a
misspelt one. By default the test runs as if the marker were not there, and the only sign is a
warning in the summary. For `sd_card_stall` on esp32tl 0.11.0, which does not have it, that begins
`PytestUnknownMarkWarning: Unknown pytest.mark.sd_card_stall - is this a typo?`.

With `--strict-markers` it is an error while pytest collects the file,
``'sd_card_stall' not found in `markers` configuration option``, and by default no test of the
session runs. We recommend it, set once for the project, beside what its `addopts` already has:

```toml
# pyproject.toml
[tool.pytest.ini_options]
addopts = ["-ra", "--strict-markers"]
```

The project's own markers then need registering too, in pytest's `markers` option.
`pytest --markers` lists the markers the installed version has.

`--strict-markers` does not cover the `esp32tl_*` ini options: one the installed version does not
know has no effect beyond the warning `PytestConfigWarning: Unknown config option: {name}`, which
pytest's `--strict-config` turns into an error. For an option given with `-o`, pytest 8 gives
neither the warning nor the error.

## See also

- [pytest plugin: how it works](pytest-plugin-technical.md)
- [esp32sim backend](esp32sim-backend-user.md)
- [Board profiles](board-profiles-user.md)
- [Replay](replay-user.md)
- [Taps and the run report](run-report-user.md)
- [Models and units](models-user.md)
- [Validation firmware](validation-firmware-user.md)
- [Testing this repository](../guides/testing.md)


### Selecting a replay protocol

`gnss.replay(path, protocol=...)` and `board.uart(role).replay(path, protocol=...)` accept a
`Protocol` from `esp32tl`: `AT`, `PMTK`, `UBX`, or `GNSS` (mixed PMTK/UBX).
Omitting it detects the protocol from recorded requests; a recording with no requests stays
passive. The returned replay exposes `sent`, `unseen_count` and `unseen`, a mapping of normalised
request bytes to occurrence counts. See [matching](matching-user.md) for timing and defaults.


## MQTT broker fixture

`broker` selects the modem model and its simulated network before power-on and returns its
MQTT 3.1.1 broker on port 1883. It requires a profile with `uart.modem`, such as
`lilygo-t-a7670g-r2`. Use `board.wait_until(broker.next_message(topic), within=seconds(...))`,
`broker.is_subscribed(topic)`, `broker.next_connection()` and `broker.publish(topic, payload)`.
`broker.find_message(topic)` and `broker.find_connection()` query recorded history; TLS
listeners add `next_handshake_started()` and `next_handshake_completed()`. Create a `next_*`
condition before the action that may produce its event. The
[network guide](network-user.md#history-next-events-and-current-state) defines the boundaries.
`modem.network()` gives the underlying network for DNS, NTP and TLS service configuration.
On serial, both `broker` and `modem.network()` skip because a modem model is unsupported.
The package exports `ReceivedPacket` and `PacketKind` for the records in
[`broker.received_packets`](network-user.md#received-control-packets).
`broker.on_publish(topic_filter, handler)` answers each device publication on a topic as it is
routed, during any wait, and returns a `Registration`, which the package exports too
([answer the device's publications](network-user.md#answer-the-devices-publications)).
See [the network guide](network-user.md) for complete examples and condition semantics.

### A virtual station joins the device's SoftAP

`wifi.station(ssid, *, password=None, mac=None)` returns the network behind a virtual station,
before `board.power_on()`, once per test. The SSID has 1 to 32 UTF-8 bytes and no comma; passwords
have 8 to 63 ASCII bytes and no comma, matching esp32sim's parser. Without a password the AP must
be open. The MAC defaults to `02:53:54:41:00:01`, must be six hexadecimal octets, unicast, and must
differ from the device's station and SoftAP MACs on esp32sim, those of the profile's chip
([the device's MACs](#the-devices-macs)): `24:6f:28:00:11:22` and `24:6f:28:00:11:23` on the
classic ESP32. Either raises `ValueError: wifi.station: mac must differ from the device's station
and SoftAP MACs, 24:6f:28:00:11:22 and 24:6f:28:00:11:23`, with the chip's two MACs, in any case of
hexadecimal digits.

#### The device's MACs

A firmware that names its SoftAP or its hostname after its MAC needs the device's MAC before
power-on, to give `wifi.station` the SSID or to check the name. `esp32tl.emulated_macs(chip)` gives
the emulated device's two Wi-Fi MACs on esp32sim for a profile's chip, as an `EmulatedMacs` with
`station` and `softap`, lowercase and colon-separated:

```python
from esp32tl import emulated_macs
from esp32tl.units import seconds


def test_a_phone_joins_the_setup_network(board, wifi):
    # The firmware names its SoftAP "setup-" and the last two octets of its station MAC.
    station = emulated_macs(board.profile.chip).station
    suffix = station.replace(":", "")[-4:].upper()
    network = wifi.station(f"setup-{suffix}")
    board.power_on()
    board.wait_until(network.is_leased, within=seconds(20))
```

The same test runs on every chip with Wi-Fi: `board.profile.chip` is the profile's, and the
function needs no board, so it also serves a module-level table or a parametrization. It raises
`ValueError: emulated_macs: the ESP32-P4 has no Wi-Fi` on `esp32p4`, and `ValueError:
emulated_macs: 'esp32s2' is not one of esp32, esp32s3, esp32c3, esp32c6, esp32p4, esp32s31` on a
chip esp32tl does not run.

| `chip` | `station` | `softap` | Checked against a running firmware |
|---|---|---|---|
| `esp32` | `24:6f:28:00:11:22` | `24:6f:28:00:11:23` | The station's |
| `esp32s3` | `44:1b:f6:75:dc:e0` | `44:1b:f6:75:dc:e1` | The station's |
| `esp32c3` | `60:55:f9:00:11:22` | `60:55:f9:00:11:23` | The station's |
| `esp32c6` | `dc:1e:d5:6e:8c:dc` | `dc:1e:d5:6e:8c:dd` | The station's |
| `esp32p4` | none | none | The chip has no Wi-Fi |
| `esp32s31` | `10:20:30:40:50:60` | `12:20:30:40:50:60` | Neither |

Where each value comes from:

- `station` is the base MAC the runner gives the chip's machine, `MAC` in
  `runner/src/chip/<chip>.rs`, the one esp32sim's CLI gives the chip. `tests/test_wifi.py` reads
  each `MAC` and compares.
- `softap` is derived from it as ESP-IDF's `esp_read_mac(…, ESP_MAC_WIFI_SOFTAP)` derives it with
  the chip's default `CONFIG_<CHIP>_UNIVERSAL_MAC_ADDRESSES`
  (`components/esp_hw_support/mac_addr.c` and `port/<chip>/Kconfig.mac`, the same in ESP-IDF
  v5.3.6, v5.5.4 and v6.1, the versions of the validation images). The classic ESP32, the S3, the
  C3 and the C6 default to four universal MACs (station, SoftAP, Bluetooth, Ethernet), so the SoftAP
  gets the base with one added to its last octet. The S31 defaults to two, so the SoftAP gets a
  locally administered MAC, the base with bit 1 of its first octet set (`esp_derive_local_mac`). A
  firmware built with another `UNIVERSAL_MAC_ADDRESSES`, or one that sets its own base MAC, has
  other MACs; an Arduino or PlatformIO build takes the setting its framework's libraries were built
  with. No firmware in this repository prints its SoftAP MAC, so no test reads one from a running
  firmware.
- "The station's" means that `tests/test_http_request.py` (the classic ESP32) and
  `tests/test_chips.py` (the S3, C3 and C6) run the `http_request` validation image against
  `wifi.access_point` and check that the DHCP lease's `Lease.mac` is `station`. The S31's station
  has no such test: esp32sim's S31 has no Ethernet relay for the test's network (#229, G7).

| Address | Value | Whose |
|---|---|---|
| `emulated_macs(chip).station` | in the table above | The emulated device's Wi-Fi station interface |
| `emulated_macs(chip).softap` | in the table above | The emulated device's SoftAP interface |
| `wifi.station(mac=...)` | `02:53:54:41:00:01` unless given | The harness's virtual station, the client that joins the device's SoftAP |
| `wifi.access_point(bssid=...)` | `02:53:49:4d:00:01` unless given | The harness's virtual access point, which the device's station joins |

The harness's own two addresses have no function: a test that checks either names it, as
`wifi.station(mac=...)` or `wifi.access_point(bssid=...)`, so that what it checks is in the test.

The emulated MACs are the same in every run and on every board profile of the chip. They are not
a physical board's: on the serial backend the MACs come from the board's eFuses, nothing in esp32tl
reads them, and `wifi.station` there refuses no MAC for being the device's. A firmware that reads
the station MAC while its station interface does not exist (Arduino's `WiFi.macAddress()` in
`WIFI_AP` mode) can get something else, on esp32sim as on hardware. The classic ESP32, the S3, the
C3 and the C6 have a virtual station to join their SoftAP; on the S31 `wifi.station` checks the
`mac` against the chip's MACs and then skips with the chip's `wifi` gap, and on the P4 it only skips
([chips other than the classic ESP32](esp32sim-backend-user.md#chips-other-than-the-classic-esp32)).

A second call raises `wifi has its station already: one per test`. Without an access point,
`wifi.nearby(...)` raises `wifi.nearby requires a virtual access point, not wifi.station`,
`access_point_off()` and `access_point_on()` raise `wifi.access_point_off(): wifi.station has no
virtual access point to switch` and the corresponding `wifi.access_point_on()` message, and the
station cannot be switched either: `wifi.station_off(): esp32sim switches a virtual station only
beside wifi.access_point(); alone it is on the air for the whole run`. With an access point,
[below](#both-roles-in-one-test), what follows about traffic does not hold.

Wait for `network.is_leased` after power-on, then use `network.connect(80)` or
`network.http_client.get("/status")`. The lease and host-side services are described in
[the network guide](network-user.md#joining-the-devices-own-access-point). Serial does not supply virtual air; Wi-Fi replay is not a supported source. The classic ESP32,
the ESP32-S3, the ESP32-C3 and the ESP32-C6 have the virtual station; on the ESP32-P4 and the
ESP32-S31, which have no `wifi` in esp32sim's backend, `wifi.station(...)` skips the test as
every `wifi` request does there ([what is not modelled](esp32sim-backend-user.md#the-esp32-p4-and-the-esp32-s31)).
Open and WPA2-PSK are supported; there is no WPA3-SAE, required PMF or hidden SSID probing. esp32sim's station sends the access point a keep-alive, a null data frame, once it has sent nothing for 8 s, so an idle station is not disassociated as inactive (ESP-IDF's SoftAP takes 10 s as its shortest inactive time). Lease renewal is not implemented:
expiry clears the address and connections and starts DHCP again. Radio extensions await upstream
support, and renewal awaits a DHCP client extension.

`board.wifi.station(...)` may be configured before power-on, including for a device that starts its SoftAP much later. DHCP begins when the emulator reports the data link ready, after the WPA2 key exchange where applicable. `network.is_leased` remains a current-state condition and becomes false after link loss; `network.leases` keeps every lease the host got, and `network.next_lease()` waits for the next one.

#### Both roles in one test

For a device in AP+STA a test gives the access point its station joins, and then the station that
joins its SoftAP:

```python
home = wifi.access_point("home", password="homepassword")
client = wifi.station("setup", password="setuppassword")
```

- `wifi.access_point(...)` comes first: after `wifi.station(...)` it raises `wifi.access_point: give
  it before wifi.station(), whose network carries no traffic beside an access point`.
- `home` is the network of a test with the access point alone, and so are `wifi.network`,
  `wifi.on_air`, `wifi.configuration`, `wifi.events` and the access point's switches.
- `client` only joins and leaves. The host behind it is esp32sim's own, which takes a lease from the
  device and answers ARP; no traffic goes between it and the test. It has `link_changes`,
  `next_link_up()` and `next_link_down()`, and raises `SourceError` with the reason for whatever
  carries traffic, as `connect`, `http_client` or `is_leased`
  ([the network](network-user.md#a-devices-station-beside-a-client-of-its-softap)).
- `wifi.station_off()` takes the station off the air from the board's current instant, as a phone
  whose Wi-Fi is switched off: the device gets a deauthentication with reason 3, and
  `client.next_link_down()` holds once the station has left. `wifi.station_on()` puts it back, and it
  joins again once it hears the SoftAP. A switch to the state it is in does nothing. Both also before
  `board.power_on()`, and what was switched last holds through `board.reset()` and a power cycle.
  Without a station they raise `wifi.station_off(): wifi has no station: give it with wifi.station()`.
- The station stays on the device's SoftAP while the access point goes off the air and comes back. When
  the device's station joins an access point on another channel, the SoftAP moves there, as ESP-IDF
  does it, and esp32sim's station stays joined.
- `mac` may not be the access point's BSSID either: `ValueError: wifi.station: mac 02:53:49:4d:00:01
  is the access point's BSSID`.

It works on the chips that have each role. Why the station has no traffic, and what it waits for:
[the decision](../decisions/harness.md#one-test-has-a-virtual-access-point-and-a-virtual-station-whose-host-is-esp32sims).

## Parallel execution

The esp32sim backend supports independent board tests under pytest-xdist; see
[Running tests in parallel](../guides/writing-tests.md#running-tests-in-parallel) for installation,
resource costs, shared caches, reports and timeout handling. Selecting the serial backend with
xdist workers is rejected during configuration, before collection or fixture setup:
`serial backend cannot run in pytest-xdist workers; use -n 0`.
