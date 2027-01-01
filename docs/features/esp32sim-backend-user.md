# esp32sim backend

The `esp32sim` backend runs the firmware of a test in `esp32tl-runner`, the program in `runner/`
that runs the [esp32sim](https://github.com/mikroverk/esp32sim) emulator, on the emulated clock. It
is the default backend behind the `board`, `console`, `gnss`, `lines` and `sd_card` fixtures,
with `[esp32sim]` in each test id ([pytest plugin](pytest-plugin-user.md)). A real board is selected
explicitly through the [serial backend](serial-backend-user.md). The emulator runs an unmodified
ESP-IDF or PlatformIO build for the board profile's chip: the classic ESP32, the ESP32-S3, the
ESP32-C3, the ESP32-C6, the ESP32-P4 or the ESP32-S31
([chips other than the classic ESP32](#chips-other-than-the-classic-esp32)).

## What it needs

- **The runner.** In an editable checkout, `runner/target/release/esp32tl-runner`, which `make setup` (or
  `make build-runner`) builds. `ESP32TL_RUNNER=PATH` names another, for example the
  `RUNNER_PROFILE=dev` build in `runner/target/debug/esp32tl-runner`. It must be an executable
  file.
- **The ROM ELF** of the board's chip. In an editable checkout,
  `.cache/esp-rom-elfs/20260528/esp32_rev300_rom.elf` for the classic ESP32,
  `esp32s3_rev0_rom.elf`, `esp32c3_rev3_rom.elf`, `esp32c6_rev0_rom.elf` or
  `esp32s31_rev0_rom.elf` beside it for the others, and for the ESP32-P4 the ROM of the revision
  the build is for: `esp32p4_rev300_rom.elf` for rev ≥ 3, ESP-IDF's default, `esp32p4_rev0_rom.elf`
  for a build with `CONFIG_ESP32P4_SELECTS_REV_LESS_V3=y`. `make setup` (or `make rom-elf`) puts
  them there. `ESP32TL_ROM=PATH` names another for the classic ESP32, `ESP32TL_ROM_ESP32S3`,
  `ESP32TL_ROM_ESP32C3`, `ESP32TL_ROM_ESP32C6`, `ESP32TL_ROM_ESP32P4`,
  `ESP32TL_ROM_ESP32P4_REV0` and `ESP32TL_ROM_ESP32S31` for the others. The backend
  always hands this file to the runner, so the runner's own ROM lookup is not used
  ([where the runner looks for it](runner-user.md#where-the-rom-comes-from)).
- **An ESP-IDF or a PlatformIO build** in the directory selected by
  `app_path(..., build_dir=...)`, defaulting to the app's `build/`, as `build_dir=".pio/build/esp32"`
  selects a PlatformIO one. Relative build paths are relative to the app; absolute paths work too.
  Built for the board profile's chip and finished; an ESP-IDF build without flash encryption.
  [Builds](builds-user.md) says what each kind needs and how its files reach the flash.

A wheel installation uses the verified user cache prepared by `esp32tl runtime prepare`.
Explicit `ESP32TL_RUNNER` and `ESP32TL_ROM` take priority. Both files are checked; the runner
must report the matching version and esp32sim revision. See [runtime installation](runtime-user.md).
A relative path in either resolves against pytest's working directory, not the test file's.

## How a run goes

Each test that uses `board` gets a board that is off. The test body sets up what is around it, as
`gnss.replay(path)` or `gnss.fix(at=...)` does, then calls `board.power_on()`, which starts the test's own runner with
the build's files at their offsets, every file of `flasher_args.json` for an ESP-IDF build
([builds](builds-user.md#what-each-kind-of-build-needs)); teardown stops it. A test that never calls
`power_on()` starts no runner. The chip gets the board profile's PSRAM, passed to the runner as
`--psram-mb`: 4 MB on `lilygo-t-a7670g-r2`, whose module carries 8, and none on `esp32-devkitc`
([board profiles](board-profiles-user.md#the-profiles-esp32tl-ships)). Its flash, `--flash-mb`, is
the profile's `flash_mb`, 8 MB on `esp32-s3-devkitc` and 4 MB on `esp32-devkitc`; a profile
without `flash_mb` gets the size the build's image headers give, and a build without them the
runner's 4 MB ([the flash a run gets](board-profiles-user.md#the-flash-a-run-gets)). Each device
the test declared on an I2C bus of the profile goes on the runner's board as an `--i2c-device`, with
a file of its declared bytes in a temporary directory of the bus, gone at teardown
([pytest plugin](pytest-plugin-user.md#i2c-devices)).

From power-on the run is on the test's clock: the firmware runs only while the test waits, in
`board.wait`, `board.wait_until`, `board.wait_for_wake` or a console expect, and stands still in
between, however long the test body takes. Every limit a test states, an expect's `timeout`
included, is a time on that clock ([pytest plugin](pytest-plugin-user.md#the-fixtures)). The
runner waits for the test without a limit of its own (`--peer-timeout 0`); a run that hangs is
ended by the test's wall-time timeout, 600 s by default
([the test's timeout](pytest-plugin-user.md#the-tests-timeout)). A run lasts as long as the test
waits, up to a day of emulated time (`--max-seconds 86400`), at which the runner ends it and a
waiting test gets `RunEnded`.

A handler the test gives the network, as the broker's
[`on_publish`](network-user.md#answer-the-devices-publications), runs while the test waits, in the
link's thread, at the board's instant of what it answers. What it raises fails the wait it
interrupted at the link's next turn, with its traceback, `pytest.fail`'s included, and the run goes
on. A wait on the board from inside one, `board.wait`, `board.wait_until`, `board.wait_for_wake` or
a console expect, raises `RuntimeError` at once, as `board.wait: called from the broker's on_publish
handler for 'session/reports': a handler must not wait`: the link that would run the board is the
thread that waits. So do `board.flash`, `board.nvs`, `board.write_partition`, `board.reset`,
`board.power_on` and `board.power_off`, which the link carries to the runner: `… a handler must not
call the board`, and `console.write`, `console.sendline`, `wifi.access_point_off()`,
`wifi.access_point_on()`, `wifi.station_off()`, `wifi.station_on()`, `lines.drive` and
`lines.release`, whose input would be stamped with a turn the run is past. The HTTP server's handler ([the HTTP
server](network-user.md#a-handler-computes-the-response)) follows the same rules.

While the test watches resets ([failing a wait at an unexpected
reset](pytest-plugin-user.md#failing-a-wait-at-an-unexpected-reset)), each `reset` the runner
sends is judged as it comes, in the link's thread: a reset at the board's time of the test's own
`board.reset()`, or of its `board.power_on()` after `power_off()`, which the runner resets the chip
at ([protocol 5.5](../protocol.md#55-reset)), is the test's, and a `DEEPSLEEP_RESET` after a sleep
the runner reported for the boot before is a wake; any other reset that `allow` does not name ends
the test's wait at the next turn of the link, before the wait asks its condition again. The check
reads the boots, the sleeps and the console's lines by their place in the link's lists: it moves
no console cursor, and no `next_*` condition's boundary.

One runner serves the whole test, from the first `power_on()` to teardown. `board.reset()`,
`board.reset(kind=...)`, `board.power_off()` and a `power_on()` after it go to it over the link, at
the board's time the test calls them, and the run goes on through them on the same clock ([resets
and power cycles](pytest-plugin-user.md#resets-and-power-cycles)). The flash the firmware writes to,
NVS and OTA data among them, is the runner's copy of the build's files: a power cycle keeps it, and
the build's files are never written. The test reads it with
[`board.flash()`](flash-contents-user.md#read-the-flash-of-a-run), while the board stands still and
after the run, and writes NVS into it with
[`board.nvs(...)`](flash-contents-user.md#change-nvs-between-two-boots) while the board is off
between two boots, with `merge=True` keeping what the firmware stored, and the test's own bytes into
any unencrypted partition with
[`board.write_partition(...)`](flash-contents-user.md#write-bytes-into-a-partition). The card in the
slot is the test's image file, which keeps what the firmware wrote through every reset and power
cycle, unless a rule of the test's says that a cut in the middle of a write costs the block
([pytest plugin](pytest-plugin-user.md#cutting-the-power-in-the-middle-of-a-write)); with the supply
off the card loses its power, and the firmware's driver has to mount it again. Each reset goes into
the run's log as `boot N: REASON, IDF_REASON (reset cause C)`, and into the link's statistics as one
of its `resets`. REASON is the ROM's name for the cause, and IDF_REASON the name ESP-IDF's
`esp_reset_reason()` gives the boot, `boot.idf_reason`, from the cause and the hint the runner read
with it: `ESP_RST_PANIC` rather than `ESP_RST_SW` after a panic, which the ROM reports as
`esp_restart()`'s `SW_CPU_RESET`. A warm `board.reset(kind=...)` gives the runner the kind's cause
and hint ([resets and power cycles](pytest-plugin-user.md#resets-and-power-cycles)), which the
runner writes into the chip before it resets it as after the firmware's own panic, watchdog or
brownout, so the boot reads in the log as one the firmware caused: `board.reset(kind='panic')`, then
`boot N: SW_CPU_RESET, ESP_RST_PANIC (reset cause 12)`. The firmware's handler does not run, so
nothing it would print before such a reset appears on the console. A reset, whatever caused it, and
`board.power_off()` end the TCP connections the test opened to the device, as `lost`, and leave the
device without an address on the simulated network until it takes one again
([network](network-user.md#open-a-tcp-connection-to-the-device)).

A classic ESP32, an ESP32-S3, an ESP32-C3 or an ESP32-C6 in deep sleep with a timer wake wakes on
its RTC timer, through a `DEEPSLEEP_RESET` (5), with the timer as the wake cause the firmware reads;
the P4 and the S31 do not wake ([below](#chips-other-than-the-classic-esp32)).
`board.wait_for_wake(within=...)` runs the board to that wake in one stretch: the runner moves
the chip's RTC through the sleep in long steps, up to just before the timer's alarm
([runner](runner-user.md#connect-a-peer)), and the harness takes no turn until the wake, where
`board.wait_until` would look every 100 ms of the board's time
([waking from deep sleep](pytest-plugin-user.md#waking-from-deep-sleep)). ESP-IDF's
`system/deep_sleep` example sleeps 20 s: on an M2 Pro, `wait_for_wake` takes one turn of the link
and 1.0 to 1.6 ms of wall time through it, measured around the call, and returns 1 ms after the
wake, where `wait_until` takes 200 turns and returns at its next 100 ms step. The length of the
sleep costs next to nothing: the [periodic wake example](examples-user.md#periodic-wake) runs a
day of 15-minute sleeps, 96 boots, in about 7 s on an M2 Pro, nearly all of it in the boots
([decision](../decisions/runner.md#a-deep-sleep-runs-in-long-steps-of-the-rtc-to-just-short-of-its-alarm)).
A sleep the RTC watchdog counts through is not stepped through: it runs in esp32sim's idle rounds,
at what they cost a sleep without the steps (about 3.7 s of wall time for 15 minutes on an M2 Pro,
measured with the watchdog off). On the classic ESP32, as on the chip, a stage set to reset the CPU
or the system resets nothing there, and a stage set to reset the RTC domain ends the sleep with
cause 16, which `wait_for_wake` fails as no wake from deep sleep; a watchdog held by
`WDT_PAUSE_IN_SLP`, which ESP-IDF's `wdt_hal_init` sets, counts nothing in the sleep, which is then
stepped through ([waking from deep sleep](pytest-plugin-user.md#waking-from-deep-sleep)). Under a
[real source](real-source-user.md) the run follows wall time, the sleep's included.
`board.sleeps` says when each sleep began, to within the millisecond between two of the runner's
slices, and what the firmware armed to wake it, from the runner's `sleep` messages
([waking from deep sleep](pytest-plugin-user.md#waking-from-deep-sleep)).

The console reaches the test over the link, in emulated-time order with the runner's turns
(`--console both`). The runner's stdout gets it too, and with it the runner's own lines
(`esp32tl-runner: ...`): pytest-embedded writes that stream to the test's `dut.log`, in a directory
under the system's temporary directory unless `--root-logdir` names another, and prints it with a
timestamp on each line, which pytest shows as the test's captured stdout when the test fails.

The runner's board is a link to the harness: a Unix socket the backend binds at power-on, before it
starts the runner, in a new directory under the system's temporary directory (under `/tmp` when
that path would be too long for a socket), passed as `--board socket:PATH`. The backend reads the
link in a thread for the whole run, speaking the [link protocol](../protocol.md). Every UART route
of the board profile is wired to the board from the start: the link watches its pins and carries
what the firmware transmits there and, once the test has given the route a source, what the source
sends in ([replay](replay-user.md)). A route without a source listens and says nothing. So is every
GPIO line of the profile's `[lines.<role>]` sets: the link watches it, holds a line the board pulls
at its pull from power-on, as RI on the LilyGO profile reads 0, and carries what the firmware
drives on the lines and what the test drives through `lines`
([pytest plugin](pytest-plugin-user.md#the-fixtures)).

The board profile's SD card slot is the runner's own slot, on the slot's pins, which the backend
passes as `--sd-spi sclk=N,mosi=N,miso=N,cs=N` whenever the profile has one, with
`--sd-rw IMAGE` for a card the test inserted before power-on (`sd_card.insert(image)`); the card
writes into the image file as the firmware writes ([runner](runner-user.md#put-an-sd-card-in)).
An empty slot gives the runner no card. The bytes the card and the firmware exchange do not go on
the link; the card going in and coming out does: `sd_card.remove()` and `sd_card.insert(image)`
with the board on go to the runner in the next turn, and the runner acknowledges each
([pytest plugin](pytest-plugin-user.md#taking-the-card-out-and-putting-one-in)). The slot
is on the link for the card's fault rules too: what the test gives with `sd_card.fail`,
`sd_card.delay` and `sd_card.observe` goes to the runner at the board's current instant, and what
each rule did comes back ([pytest plugin](pytest-plugin-user.md#making-the-card-fail-or-slow-down)).
For a test with the `sd_card_stall` marker the backend adds `--sd-stall`, and the runner stalls the
firmware while it polls a card a rule delays
([pytest plugin](pytest-plugin-user.md#stalling-a-firmware-that-polls-a-slow-card)); on a board without a slot
the marker adds nothing.

The chip's Wi-Fi station is on the link once the test gives it an access point
(`wifi.access_point(...)`, [pytest plugin](pytest-plugin-user.md#the-wifi-fixture)): the backend
passes it to the runner as `--wifi ssid=…,chan=…,psk=…` and each network around as
`--wifi-nearby ssid=…,chan=…,rssi=…,secure=0|1`, and the link carries the station's Ethernet frames
to the simulated network behind the access point, on the test's clock, and that network's frames
back ([network](network-user.md)). Without an access point the runner gets neither flag and the
station finds nothing to join.

### Bluetooth

The chip's Bluetooth is on the link once the test asks for it, as `board.bluetooth` or the `bt`
fixture ([Bluetooth peer](bluetooth-peer-user.md#in-front-of-the-firmware-boardbluetooth)), which it
must do before `board.power_on()`: the backend passes the runner `--bt` with the application's ELF,
the first `.elf` file in an ESP-IDF build directory, `firmware.elf` in a PlatformIO one
([runner](runner-user.md#give-the-guest-a-bluetooth-controller)), and the link carries every H4
packet the firmware's Bluetooth host sends to the firmware's controller in the harness, on the
test's clock, and the controller's packets back, 100 µs after the instant each was made. The
controller is the board profile's chip's: BR/EDR on the classic ESP32, LE only on the ESP32-S3,
the ESP32-C3 and the ESP32-C6 ([the firmware's controller](bluetooth-peer-user.md#the-firmwares-controller)).
A test that wants Bluetooth on and no device nearby calls `board.bluetooth.use()`: the harness's
controller, with nothing on the air. Without it the link carries no Bluetooth
([below](#a-firmware-that-starts-its-controller-without-boardbluetooth)). `board.power_off()` takes
the controller off the air, as a device switched off, and `board.power_on()` puts it back; a reset
of the chip, `board.reset()` or the firmware's own, restarts it. Neither tells the firmware's host
anything: it starts again with the chip. A build with no ELF fails the test where it first reaches
`board.bluetooth` ([below](#when-the-backend-cannot-start)). A firmware whose Bluedroid takes its
buffers from PSRAM (`CONFIG_BT_ALLOCATION_FROM_SPIRAM_FIRST`) gets its packets onto the link as
well, on a board profile with `psram_mb = 4`
([Bluetooth peer](bluetooth-peer-user.md#in-front-of-the-firmware-boardbluetooth)).

#### An app from another slot or another build: an OTA update

The firmware's controller starts for an app the bootloader boots from any app partition, `ota_0`,
`ota_1` or `factory`, at a power-on, a software reset and a deep-sleep wake alike: the runner's
hooks are where the bootloader mapped the app. They are the functions of one ELF, though, and an
app built from other sources or at another version has its functions elsewhere. A firmware that
updates itself over the air with another build, then needs Bluetooth from it, names that build's
ELF before `board.power_on()`:

```python
def test_spp_after_the_update(board, bt, console):
    SppPeer(bt.air, name="ESP_SPP_ACCEPTOR", pin="1234", source=Heard())
    bt.add_elf("../build-v2/app.elf")  # or the build directory, "../build-v2"
    board.power_on()
    ...
```

The backend passes the runner one more `--bt` for each, after the application's, and the runner
puts in the hooks of the ELF whose SHA-256 the booted image records
([runner](runner-user.md#an-app-from-another-build-an-ota-update)). `add_elf` takes a path relative
to the test file's directory: an ELF, or an ESP-IDF or PlatformIO build directory, whose
application ELF it takes as the backend takes the build's. It puts the firmware's controller on the
link, as `board.bluetooth.use()` does, and returns the ELF's resolved path, as
`board.bluetooth.elfs` lists it; an ELF named twice, or the build's own, gives the runner no
second `--bt`. After `board.power_on()` it is
refused as a source is: `bluetooth: the board is on already: give an interface its source before
board.power_on()`. A path that cannot be read is `FileNotFoundError: bluetooth.add_elf: cannot read
PATH: No such file or directory`, a file that is not an ELF `ValueError: bluetooth.add_elf: PATH
is not an ELF file`, a build directory without one `FileNotFoundError: bluetooth.add_elf: the
build in PATH has no ELF`, and a directory that is no build, or one of another chip, the
`BuildError` the backend gives for such a build with `bluetooth.add_elf: ` before it. The run
reads the ELF, so a tap or an SD card image that would write over it is refused, before
`add_elf` as `SourceError: bluetooth.add_elf: PATH is the tap of bluetooth` and after it as
`SourceError: bluetooth: cannot tap into PATH: PATH is the elf of bluetooth`.

Without it, an app built from another ELF than the build's gets no controller: its
`esp_bt_controller_init` runs ESP-IDF's own, which on the classic ESP32 panics with
`StoreProhibited` and boot-loops. The runner's log says so, `esp32tl-runner: the app the bootloader
started was built from an ELF of SHA-256 HEX, none of the --bt ELFs: it has no Bluetooth
controller; pass its ELF as another --bt`, and the report of a failed test ends with that line, as
it does with `esp32tl-runner: Bluetooth controller hooks from ELF, the app the bootloader started`
each time the hooks follow an app of `add_elf`. The first app the bootloader starts keeps the
build's hooks even when the build's ELF is not the file its image was built from, as a single
`--bt` always did, and the report then ends with `esp32tl-runner: --bt ELF: the app the bootloader
started first was built from an ELF of SHA-256 HEX, not this file's HEX: its hooks stay over it, as
the application's`. Before #347 the hooks stayed the build's whatever
app ran, and the firmware's controller task failed, `[ble] controller task creation failed:
0x3ffea240`, or the firmware panicked.

The firmware cannot read its own image once it has started its controller: until the next reset
esp32sim's code is over `esp_bt_controller_init` in the flash, and `esp_image_verify` of the
running partition fails with `ESP_ERR_IMAGE_INVALID`. A firmware that copies itself to the other
slot does it first ([runner](runner-user.md#give-the-guest-a-bluetooth-controller)).
[`bt_spp_ota` and `bt_spp_ota_v2`](validation-firmware-user.md#bt_spp_ota-and-bt_spp_ota_v2) are
the images of both cases.

#### A firmware that starts its controller without `board.bluetooth`

A test that never looks at `board.bluetooth` gives the runner `--no-bt` with the same ELF instead of
`--bt` ([runner](runner-user.md#a-guest-with-no-bluetooth-controller)). A firmware that links the
controller and never starts it runs as before. One that starts it, by calling
`esp_bt_controller_init`, would run ESP-IDF's own controller against Bluetooth hardware esp32sim
does not model without `--bt`: on the classic ESP32 `bt_spp_initiator` panics right after
`BTDM_INIT: Using main XTAL as clock source` (`Guru Meditation Error: Core 0 panic'ed
(StoreProhibited)`) and boot-loops, 129 boots in 15 s; on the ESP32-S3 and the ESP32-C3
`gatt_server` prints nothing after `BLE_INIT: Bluetooth MAC: …`. Either way a test of the console,
Wi-Fi or the SD card passed as if nothing were wrong. Under `--no-bt` the runner answers the call
with `ESP_ERR_NOT_SUPPORTED` and ends the run at the end of the slice it came in, and the test fails
in the wait it was in, or at teardown when the test caught that:

```text
the firmware started its Bluetooth controller (esp_bt_controller_init) by 0.117 s, and the test
gave the board no Bluetooth: look at board.bluetooth (or take the bt fixture) before
board.power_on(); board.bluetooth.use() gives the firmware the harness's controller with no device
on the air
```

then `the runner exited with code 5`. The time is the end of that slice, which ends at the next
whole emulated millisecond or sooner, at an input due before it: at most 1 ms after the call. On the
ESP32-S3 and the ESP32-C3, `gatt_server` ends the run the same way at 0.033 s. The ESP32-C6 gets
`--no-bt` too, and its ESP-IDF controller starts at the same function: `gatt_server` built with
ESP-IDF v5.5.4 ends the run the same way at 0.049 s. On the ESP32-P4 and the ESP32-S31,
where esp32sim models no Bluetooth, the runner gets neither flag, and neither does it for a build
with no ELF; there a firmware that starts its controller runs it as it did before. Why the run ends rather than giving every such firmware a controller:
[decision](../decisions/harness.md#a-firmware-that-starts-its-bluetooth-controller-without-boardbluetooth-ends-the-run).

#### A controller esp32sim cannot start

With `board.bluetooth`, esp32sim starts the firmware's controller when the firmware calls
`esp_bt_controller_init`. When it cannot, the call fails and the firmware would go on with no
controller, as on a real board whose radio never came up: a firmware that retries, or reports its
peer lost, would do what it does there, and the test would take that for the firmware's behaviour,
or time out much later without saying why. Instead the runner ends the run at the end of the slice
esp32sim said so in ([runner](runner-user.md#a-controller-esp32sim-cannot-start)), and the test
fails in the wait it was in:

```text
esp32sim could not start the firmware's Bluetooth controller by 12.345 s: controller task
creation failed: 0x3ffea240; the failure is esp32sim's, which stands in for the chip's controller,
so the run ended rather than let the firmware go on without one
```

then `the runner exited with code 6`. The time is the end of that slice, at most 1 ms after
esp32sim's line, which is quoted as esp32sim wrote it. An app that runs with the hooks of an ELF it
was not built from can get `controller task creation failed: …`, as the first app the bootloader
starts can when it keeps the build's hooks over an image of another build
([above](#an-app-from-another-slot-or-another-build-an-ota-update)). esp32sim's `[ble]` lines are
in `dut.log` as before, this one included. Why the run ends:
[decision](../decisions/runner.md#a-bluetooth-controller-esp32sim-cannot-start-ends-the-run).

A test that gives a route a [real source](real-source-user.md), as `gnss.real(port)` does, puts the
whole run on the wall clock: the runner starts with `--realtime`, every recording says `clock: wall`,
and the board's time costs its own length in wall time. The test still holds the clock, as above. A
[bridge to a real service](network-user.md#bridge-a-port-to-a-real-service), as
`network.bridge(80, ("127.0.0.1", 8080))`, does the same, and is refused after `board.power_on()`
with `network.bridge(80, ('127.0.0.1', 8080)): the board is on already: a bridge puts the run on the
wall clock, from power-on, so give it before board.power_on()` (`has been on` once the board is off
again).

## Console recordings

`console.tap(path)` captures link console messages with their emulated times and writes them at
teardown as `interface: console`, `source: none`, with the app hash and runner revision, on the run's
clock, just as UART taps do. It shares their file collision checks and no-power-on guard.

The `console.tap(...)` call appears in the run log. A tapped console also gets
`console: <n> bytes out; tapped into <path>` in the report and a `console` object containing
`bytes_out` and `tap` in the `esp32sim_link` JSON property.

## When the runner exits

Once the runner has exited, the console in `dut.log` ends with the line

```
esp32tl: the runner exited with code N
```

where `N` is the exit code, negative for a signal: `-9` when the runner was killed by `SIGKILL`.
When the harness found the link wrong, the line before it is

```
esp32tl: the link failed: {reason}
```

A test waiting on the board then gets `RunEnded` at once, and so does every wait after it. It names
the board's time the run ended at, from the runner's statistics (without them, `after the turn
at` the last turn the test saw, or `before its first turn`), what the test waited for, the exit
code, and the runner's last
output, up to 2048 bytes of its log, from the first whole line, without colour codes; part of it
may be output that earlier expects already read:

```
E   esp32tl.interfaces.RunEnded: the run ended before its first turn while the test waited for 'Hello world!' on the console: the runner exited with code 2; its last output:
E   esp32tl-runner: rom.elf: not an ELF file
```

When the harness found the link wrong, the reason starts with that:
`the link failed: {reason}; the runner exited with code N; its last output:`. A wait whose
condition holds at the run's last turn, or on what the firmware printed after it, still returns,
also when it starts after the end: the backend ends the clock only once the link has been read to
its end.

To wait for the end of the run on purpose, `console.expect(pexpect.EOF)`, with a `timeout` of the
board's time.

## How the run ends

At teardown the backend stops the run at the turn the test left it at: it answers the runner's
held turn with `stop`, waits up to 5 s for the runner to exit 0, and the report's statistics say
`(stop)` at the board's time the test last saw. A runner that is not in a held turn, because it is
still loading the images or the test's wall-time timeout broke into a wait, or that has not exited
by then, gets `SIGTERM`, once it has connected and said hello: the runner handles the signal only
from then on, and before that it would die of it. A test that ends while the runner is still
loading the images waits up to 5 s for that. On `SIGTERM` the runner sends its last warnings and
its statistics over the link and exits 0. The backend reads the link to its end and waits for the
runner; one that has not exited 5 s after the signal is killed with `SIGKILL`. It sends `SIGTERM`
once only: a second one would kill the runner, with exit code 143. Then it writes the recording of
every route the test tapped ([taps](run-report-user.md#tapping-a-route)), whatever the run's
outcome.

When the harness finds the link wrong (a message out of protocol, an interface that broke its
promises or raised, a frame error from a baud mismatch on a replayed route), it ends the run at
once with `SIGTERM`, rather than wait for the runner's next turn, which may come only at the end of
the test's wait. A test that is waiting then gets the `RunEnded` above, the reason first. A
handshake the two sides disagree on is the exception: the runner finds the mismatch itself and
exits with code 3.

A pytest killed without its teardown (`kill -9`, an out-of-memory kill, a CI job cancelled after
its grace period, a crashed xdist worker) leaves no process running beside it. The runner ends
within a few wall milliseconds, even in the middle of a long `board.wait`: it holds the read end of
a pipe whose other end only pytest holds, and the end of pytest closes it
([runner](runner-user.md#ended-with-the-process-that-started-it)). The process that copies the
runner's output to `dut.log` notices that its parent is gone within 20 ms, and ends with it
pytest-embedded's message queue process, and so its dut listener and Python's resource tracker.
Left behind are files: the link's directory (`esp32tl-*` under the system's temporary directory),
the logs, and pytest's temporary directories. The details are in
[What a killed session leaves](esp32sim-backend-technical.md#what-a-killed-session-leaves).

## When the run fails

The run passes when the runner exited with code 0, the harness found nothing wrong with the
link, and every tap was written. Anything else is an error at teardown, even when every expect of
the test passed (pytest reports `1 passed, 1 error`). The message names every problem, separated
by `; `:

```
esp32sim: the tap of uart.gnss cannot be written: {reason}; its output is in {logfile}
esp32sim: the runner exited with code {code}; its output is in {logfile}
esp32sim: the runner did not exit within 5 s of SIGTERM, and was killed; its output is in {logfile}
esp32sim: the link failed: {reason}; its output is in {logfile}
esp32sim: the runner exited with code 3; the link failed: {reason}; its output is in {logfile}
```

`{logfile}` is the path of the test's `dut.log`.

The teardown says nothing when the test has already failed on `RunEnded`: it names the code and the
link's reason already. A test that failed for any other reason still gets the teardown error.

The runner's exit codes are in [how a run ends](runner-user.md#how-a-run-ends). Two of them come
with a reason of the backend's before the code, in `RunEnded` and at teardown: 5, a firmware that
started its Bluetooth controller without `board.bluetooth`
([above](#a-firmware-that-starts-its-controller-without-boardbluetooth)), and 6, a controller
esp32sim could not start ([above](#a-controller-esp32sim-cannot-start)).

An HTTP handler of the test's that raises, or returns something other than an `HttpResponse`,
does not fail the link: the device gets `500 Internal Server Error`, the run goes on, and the
test's wait raises the handler's exception at the next turn of the link, with its traceback;
`pytest.fail` and `pytest.skip` in a handler fail or skip the test the same way. What a handler
may not call, and the `RuntimeError` it gets instead, as `board.wait: called from the HTTP
server's handler for '/': a handler must not wait`, are those of the broker's handlers, in
[how a run goes](#how-a-run-goes), and they reach the test the same way
([the HTTP server](network-user.md#a-handler-computes-the-response)).

## The link's report

Every test that uses `board` gets a report section `esp32sim link`, which pytest prints with a
failure, or for every test with `-rA`:

```
----------------------- Captured esp32sim link teardown ------------------------
build: /home/me/esp32-testing-library/firmware/hello_world/build (ESP-IDF for esp32); app_sha256 9a1f…
board esp32-devkitc, watching GPIO 4, GPIO 5
runner: protocol version 2, esp32sim cb4bdb4c330947bb7d68f6d929421a9193b331b0, clock emulated-fifo-write; 2 turns taken by the harness
stats: the run ended at 0.100000000 s (stop); 2 turns, 0 resets
  guest instructions 4_567_772
  unrouted_rx_bytes 0, inputs_on_output 0, inputs_not_applied 0, rx_bytes_not_paced 0
routes:
  uart.gnss: nothing at the far end; no bytes
```

This is `tests/test_hello_world.py`'s, the hash shortened. The first line names the build the test
loaded: its directory as an absolute path, `ESP-IDF` or `PlatformIO`, the chip it is built for and
the SHA-256 of its app image
([the run on the board's clock](run-report-user.md#the-run-on-the-boards-clock)). The next names
the test's [board profile](board-profiles-user.md#choosing-a-profile) and the pins the link
watches, those of every UART route of the profile. It lists the runner's warnings, one line
each with its emulated time, the statistics per UART port, and the harness's error with its
traceback when an interface raised. `the runner never
connected`, which is what a test that never powered on gets, and `no stats: the link ended
without them (the runner was killed, or died)` say what is missing. The statistics are those the
runner sends as the run ends, one set per test. `guest instructions` is how many instructions the
firmware ran on every core over the whole run, which is also the test's `guest_instructions` user
property and `board.guest_instructions`, and what an instruction budget bounds
([the test's cost](pytest-plugin-user.md#the-tests-cost-in-guest-instructions)). With a budget,
the section ends with how the test stood against it. With the `sd_card_stall` marker, on a board with a card slot, the
statistics have a line after `guest instructions`, `  SD card stall: 84_257 times, for 61.258161 s` or
`  SD card stall: never` ([what it says](pytest-plugin-user.md#whether-the-stall-marker-did-anything)).
`routes:` gives, for every UART route of the profile, what the test put at its far end, the bytes
that went in and came out, and the file it was tapped into. With an access point, the statistics
have a `Wi-Fi:` line, the frames the station sent and received, and the report ends with the access point
(`wifi: access point 'myssid', channel 6, WPA2-PSK`), a line per network around and the network's
events (`network events:`, as for the modem's network). With `board.bluetooth`, it then has the
Bluetooth's lines: `bluetooth: the guest's controller at 24:6F:28:00:11:24; N packets (B bytes)
from its host, M packets (B bytes) to it`, with `; tapped into {path}` after
`board.bluetooth.tap(path)`
([tapping the HCI](run-report-user.md#tapping-the-hci)), the commands the controller did not know
under `unknown commands (N):`, the firmware's pairings under `pairings (N):`,
and the devices made on the air, `devices: ESP_SPP_ACCEPTOR (00:00:00:00:5B:01)`
([Bluetooth peer](bluetooth-peer-user.md#in-front-of-the-firmware-boardbluetooth)). A test that
failed gets the run on the
board's clock after it
([the run on the board's clock](run-report-user.md#the-run-on-the-boards-clock)). The same data,
but the run, is in the test's `esp32sim_link` user property, a JSON string with `board`, `watch`,
`warnings`, `stats`, `error`, `build`, `routes`, `sd_card`, `i2c`, `wifi` and `bluetooth`, which
`--junitxml` writes as a `<property>`; `wifi` is `null` without an access point, `bluetooth` without
`board.bluetooth`, and
`sd_card`, without a slot, else the
card's `image` and its `faults`. `stats.sd_stall`, `{"count": 84257, "ns": 61258161000}`, is there only in a run that
has the `SD card stall:` line, with zeros for `never`. With a slot the report also names the card and lists each fault
rule the test gave with what it did. `i2c` has, for each bus the test put devices on, by its name,
every device's `address`, `pointer`, `writes` and `reads`, each with `t_ns`, `register` and the
bytes as hex in `data`; the report lists the bus, `i2c.main: SDA GPIO 21, SCL GPIO 22`, and a line
per device, `0x20, 0-byte pointer: 1 write, 0 reads`.
With a [real source](real-source-user.md#what-the-report-says), the statistics have a line for the
lags the run skipped, and the route's line and entry its port and the bytes it dropped.


## Chips other than the classic ESP32

A board profile whose `chip` is `esp32s3`, `esp32c3` or `esp32c6` runs on esp32sim's machine for
that chip, with the chip's ROM; esp32tl ships one profile of each, `esp32-s3-devkitc`,
`esp32-c3-devkitm` and `esp32-c6-devkitc` ([board profiles](board-profiles-user.md)). On them
the console, the UART routes, the lines, the I2C devices, `board.nvs(...)` and `board.flash()`,
`board.reset()` and the power cycle, the Wi-Fi access point with its network, the virtual station that joins the
firmware's SoftAP (`wifi.station(...)`), PSRAM on the S3, and on the S3 and the C3
the forwarding of the firmware's HCI to `bt.air` work as on the classic ESP32
([tests](../../tests/test_chips.py)), and so does an SD card (`sd_card`) in a slot of the board
profile: ESP-IDF's SD SPI driver reads it through GP-SPI RX DMA, which esp32sim models on these
chips from the pin `2601f2a` on ([tests](../../tests/test_sdspi.py)). A deep sleep with a timer
wake wakes as on the classic ESP32, and `board.wait_for_wake`, `board.sleeps` and
`board.watch_resets()` see it the same way, from the pin `dbd421a` on
([tests](../../tests/test_timer_wake.py)); esp32sim parks only the cores there, so the other
peripherals, SYSTIMER behind `esp_timer` among them, run on through the sleep, and a wake on GPIO,
EXT1, touch or the ULP is not modelled. On the S3 alone, `board.display` gives the frames the
firmware streams to an RGB panel through the LCD_CAM ([the display](#the-display)).
What esp32sim does not model on these chips, issue
[#229](https://github.com/mateuszsikora/esp32-testing-library/issues/229) tracks:

| What | On the S3, C3 and C6 |
|---|---|
| Deep sleep woken by anything but the timer | The firmware goes to sleep and never wakes: `board.wait_for_wake` raises when its time is up, and the console says nothing more; `board.sleeps` has the sleep, with what the firmware armed |
| The digital domain's power-down in deep sleep | The peripherals run on through the sleep, where on the chip they are off: a frame the firmware queued just before it slept still goes out, and the S3's RGB panel keeps refreshing (such a sleep runs at an awake chip's cost, not stepped through) |
| The display (`board.display`) | On the C3 and the C6, skipped: `esp32sim: display on esp32c3: esp32sim gives the board the frames of the ESP32-S3's LCD_CAM RGB interface only`; the classic ESP32, the P4 and the S31 skip with the same reason |
| Bluetooth on the C6 with an image older than ESP-IDF v5.5 | `bt` fails at `board.power_on()`: esp32sim's C6 hooks want v5.5.x (`--bt …: C6 BLE requires esp_app_desc.idf_ver v5.5.x, got "v5.3.6"`); one of v5.5.x runs, as `tests/test_ble.py`'s Bluedroid images do |

### The ESP32-P4 and the ESP32-S31

A board profile whose `chip` is `esp32p4` or `esp32s31` runs on esp32sim's machine for it;
esp32tl ships `esp32-p4-function-ev-board` and `esp32-s31-module`. The P4's build may be for
either silicon revision: the runner runs the one its bootloader's header asks for, and the
backend gives it that revision's ROM. On both chips the console, on UART0 or on USB-Serial/JTAG,
the lines, `board.nvs(...)` and `board.flash()`, `board.reset()` and the power cycle, and PSRAM work
as on the classic ESP32 ([tests](../../tests/test_chips.py)). The firmware needs ESP-IDF v5.5 or
later for the P4 and v6.1 for the S31.

esp32sim tells esp32tl nothing these chips' UARTs send or receive on their pins. The console on
UART0 works all the same, without its pins: what the test writes goes into the firmware's UART0
from the board's time it was written on, as fast as UART0's receive FIFO and baud rate take it,
and none of it is dropped, except what the firmware has not read yet when the chip resets, as on
a real board; the output's times are those of the runner's slices, at most 1 ms after the
firmware wrote it. What the test writes while the board's supply is off is lost, and the link's report says how much
(`console without pins: 5 bytes of console_rx lost with the board's supply off`). What does not
work is skipped at the call that asks for it:

| What | On the P4 | On the S31 |
|---|---|---|
| A UART route (`gnss`, `modem`, `board.uart(...)`) | `esp32sim: uart.gnss on esp32p4: esp32sim's ESP32-P4 tells the board nothing its UARTs send or receive on their pins (#229, G6)` | the same, `(#229, G7)` |
| An SD card (`sd_card`) | `esp32sim's ESP32-P4 tells the board no SPI pins (#229, G6)` | `esp32sim's ESP32-S31 tells the board no SPI pins (#229, G7)` |
| Wi-Fi (`wifi`) | `the ESP32-P4 has no Wi-Fi of its own, and esp32sim's co-processor for it is not in the runner` | `esp32sim's ESP32-S31 has no Ethernet relay for the test's network (#229, G7)` |
| Bluetooth (`bt`) | `the ESP32-P4 has no Bluetooth` | `esp32sim models no Bluetooth on the ESP32-S31` |
| An I2C device (`board.i2c(bus).device(...)`) | `esp32sim: i2c.main on esp32p4: esp32sim's ESP32-P4 does not tell its I2C controller its pins, so no device on the board's pins would answer` | `esp32sim's ESP32-S31 does not tell its I2C controllers their pins, so no device on the board's pins would answer` |
| The display (`board.display`) | `esp32sim: display on esp32p4: esp32sim gives the board the frames of the ESP32-S3's LCD_CAM RGB interface only` | the same |
| Deep sleep | Not modelled by esp32sim: the firmware goes to sleep and never wakes. `firmware/reset_reasons`, which sleeps with a 100 ms timer wake, prints nothing more and has no other boot in the 3 s of the board's time after its sleep, measured in a run of the runner without a peer at the esp32sim pin `357b0e5` | the same |

On the S3, the C3 and the C6, `bt` is the firmware's controller: a BLE host gets through its
start-up and advertises (`bt.unknown_commands()` stays empty), `bt.tap(path)` records its HCI, and
the test's `BleCentral` and `BlePeripheral` scan for the firmware, connect to it and pair
([Bluetooth LE](bluetooth-peer-user.md#bluetooth-le-bleperipheral-and-blecentral)). A boot's reason
names the chip's reset cause with the classic ESP32's names (`boot N: SW_CPU_RESET, ESP_RST_SW
(reset cause 12)`): the numbers 1, 3, 5 and 12 mean the same on every chip, a power-on, a software system
reset, a wake from deep sleep and `esp_restart()`. Its `idf_reason` follows the chip's own ESP-IDF
table ([pytest plugin](pytest-plugin-user.md#resets-and-power-cycles)), and on every chip it is
what the firmware's `esp_reset_reason()` reads: esp32sim keeps the hint register through a reset,
the C3's included, except on the S31, where it forgets it and the runner puts it back
([runner](runner-user.md#chips)).

### The display

On the ESP32-S3, esp32sim hands the runner's board every complete frame of the LCD_CAM's RGB
engine. The runner compares each with the one before and sends the link only those that change the
picture, and the first of each boot, with a digest of their bytes; the pixels cross the link only
when the test calls `board.display.image()`, which has the runner write them to `lcd.bin` beside
the link's socket in the turn the test holds, the board's time not moving, and removes the file once
read ([protocol 5.28](../protocol.md#528-lcd_frame-lcd_read-and-lcd_read_ack-ext-379)). The image is
that of the last frame the link has brought, so `image().digest` is always that of
`board.display.frames[-1]`, and only one of the boot under way: between a reset of the chip and the
new boot's first frame, and with the supply off, there is no image. Each call is a step of the
run's log, `board.display.image()`. A frame's `at` is the board's time of the step in which
esp32sim's LCD_CAM sent its last active byte and raised `LCD_VSYNC_INT`; esp32sim paces the bytes
by the frame's length that the LCD_CAM's timing and clock registers give, so the frames, and the
firmware's VSYNCs, come at the panel's period, a fraction of a percent long at the esp32sim pin
with or without PSRAM and bounce buffers
([measured](validation-firmware-technical.md#frame-timing)), and the backend leaves `at` as it is.
What a test does with it: [pytest plugin](pytest-plugin-user.md#the-display). On the classic ESP32
and the other chips, `board.display` skips the test (`CHIP_GAPS`), and so does it on the serial
backend.

### A console on USB-Serial/JTAG

With `console = "usb-serial-jtag"` in the board profile
([board profiles](board-profiles-user.md#a-console-on-usb-serialjtag)), on the S3, C3, C6, P4 or S31, the
console is the chip's USB-Serial/JTAG controller: the backend starts the runner with
`--console-port usb`, `board.console` reads what the firmware writes there and `write`, `sendline`
and the expects work as on UART0, and `board.console_output` and `console.lines()` are its bytes.
What the test writes reaches the firmware whole, at the board's time it was written: USB has no
baud, and a line longer than one 64-byte USB packet arrives whole (`tests/test_usb_console.py`,
Arduino's HWCDC). What the test writes while the board's supply is off is lost, as on a real
board with no USB device there, and the link's report says how much:
`console without pins: 5 bytes of console_rx lost with the board's supply off`. The output's
times are those of the runner's slices, at most 1 ms after the firmware wrote it
([protocol 5.7](../protocol.md#57-console)).

What `console_output` holds from power-on, measured with `firmware/console_repl_usb` on each chip:
the ROM's banner, from `ESP-ROM:` to `entry 0x…`, then the second-stage bootloader and the
application. The ROM prints its banner on UART0 too, and nothing else goes there; that copy is
seen through a route on UART0's pins, which a USB console leaves free, as `uart.uart0` of
`tests/boards/esp32-s3-usb.toml` taps it. A firmware whose console is UART0 also copies its
output to the controller by default (ESP-IDF's `CONFIG_ESP_CONSOLE_SECONDARY_USB_SERIAL_JTAG=y`),
so a profile with the USB console on such a firmware shows its log but cannot type into its REPL
([decision](../decisions/harness.md#on-the-s3-c3-and-c6-the-rom-prints-on-uart0-and-on-usb-serialjtag)).

A tap of the console records what crossed the controller both ways, in the same format as a UART0
console's ([console recordings](#console-recordings)): a recording says nothing of a baud.

## When the backend cannot start

Unless the table says otherwise, the test gets an error at setup and its body does not run, and
the message starts with `esp32sim: `. The two that come at `board.power_on()` fail the test in
its body instead, as `BackendError: cannot ...`, without the prefix:

| Message | What to do |
|---|---|
| `the board profile {profile} has no {interface}; its interfaces are {interfaces}` | The test uses `gnss` on a profile without `uart.gnss`, or `sd_card` on one without a slot; choose a profile that has it. Through `board.gnss` or `board.sd_card` it fails the test in its body instead, as `BackendError: the board profile ...`, without the prefix ([where it fails](pytest-plugin-user.md#one-board-and-its-interfaces)) |
| `{build} holds no ESP-IDF or PlatformIO build: no flasher_args.json and no firmware.bin` | Build the app (`make firmware` for this repository's firmware), or fix the `app_path` marker and its `build_dir` keyword; no other build is tried |
| `{build} is built for {target}; the board's chip is {chip}: build for {chip} or choose a board profile with that chip` | Build for the profile's chip, or choose a profile whose `chip` is the build's target, as `esp32-s3-devkitc` for an `esp32s3` build |
| `{build} asks for flash encryption, which the runner does not do` | Build without flash encryption |
| `{build} is not a finished build, missing {files}` | Finish the build; `{files}` is a comma-separated list |
| `{file}: the image header of the {bootloader at 0x0, application image} gives {N} MB of flash, more than the {M} MB of board profile '{profile}' (flash_mb = {M}): the application would stop at start-up; set flash_mb = {N} in the profile, or build for {M} MB of flash` | The build is for a larger flash than the profile's: set `flash_mb` to the board's flash, or build for the profile's. Run anyway, its application would stop in `spi_flash` at start-up and the chip reboot until the test's timeout |
| `{file}: the image header of the {bootloader at 0x0, application image} gives {N} MB of flash, more than the runner's largest, 16 MB: build for 16 MB of flash or less` | The build is for 32 MB or more, whatever the profile's `flash_mb`; the runner has at most 16 |
| `board profile '{profile}' has flash_mb = {N}; the runner's flash is 1, 2, 4, 8 or 16 MB: set one of these in the profile` | The profile's `flash_mb` is a size the runner does not have, as 0 or 32 |
| The other messages of [a build that cannot be loaded](builds-user.md#when-the-build-cannot-be-loaded) | As that table says |
| `no runner at {path}: run make setup in a checkout, or esp32tl runtime prepare` | `ESP32TL_RUNNER` names a missing file: point it at an executable runner |
| `no runner at {path}: run make build-runner in {checkout}` | esp32tl runs from a checkout that has not built its runner: run `make build-runner` there |
| `no rom at {path}: run make setup in a checkout, or esp32tl runtime prepare` | `ESP32TL_ROM` (or the chip's `ESP32TL_ROM_<CHIP>`) names a missing file: point it at the chip's ROM ELF |
| `no rom at {path}: run make rom-elf in {checkout}` | esp32tl runs from a checkout that has not fetched the ROM ELFs: run `make rom-elf` there |
| `unreleased esp32tl: installed from {source}, not from release v{version}, ...` | esp32tl comes from a git commit other than the release's tag, or from a source directory, and the backend would take the prepared release's runner: build the commit's runner and point `ESP32TL_RUNNER` at it, or install its checkout editable ([an unreleased commit](runtime-user.md#test-an-unreleased-commit)) |
| `…; set {variable} to the {rom} make rom-elf puts in a checkout's .cache/esp-rom-elfs/20260528/: esp32tl runtime prepare installs nothing for an unreleased esp32tl` | The ROM of the board's chip is not in the prepared cache of an unreleased esp32tl, or the cache does not match it: set the variable named, as `ESP32TL_ROM_ESP32S3` ([an unreleased commit](runtime-user.md#test-an-unreleased-commit)) |
| `bluetooth: {build} holds no ELF of the application, whose symbols the runner's --bt needs` | At the `bt` fixture, or in the test body at the first `board.bluetooth`, without the prefix: the build directory has no `.elf` file, or a PlatformIO one no `firmware.elf`; build the app again, or keep its ELF beside the image |
| `cannot listen on {path}: {reason}` | At `board.power_on()`, which raises `BackendError` in the test body: the backend cannot bind the link's socket in a new directory under the system's temporary directory or `/tmp`; check that it is writable |
| `cannot start {runner}: {reason}` | At `board.power_on()`, which raises `BackendError` in the test body: the runner exists but the system cannot run it, for example `Exec format error` |

`{build}` is the selected build directory, the app's `build/` by default; `{file}` the file of
that header, `bootloader/bootloader.bin` of an ESP-IDF build, `bootloader.bin` or
`firmware.factory.bin` of a PlatformIO one, with the bootloader at `0x1000` on the classic ESP32. The build is checked first, then its flash size, then the runner and the ROM
ELF, so only the first problem is reported; the socket and the runner's start come at power-on.
The profile's routes are checked when the test asks for `gnss`, and its slot when it asks for
`sd_card`. `sd_card.insert` checks the image; one that changes after it so that the runner's
card cannot open it, removed or made read-only, stops the runner at power-on with exit code 2,
which the test sees as `RunEnded` or at teardown ([when the runner exits](#when-the-runner-exits)).
One inserted while the board is on is refused by the runner instead, which fails the link:
`sd_card: the runner refused the card at T ns: PATH: ERROR`.

## See also

- [esp32sim backend: how it works](esp32sim-backend-technical.md)
- [pytest plugin](pytest-plugin-user.md)
- [Runner](runner-user.md)
- [Development setup](../guides/development.md)


### Requests absent from a replay

A replay with unknown requests adds `unseen requests: {count}` under its route in the report,
then one `  {count} x {request}` line per normalised request, in first-seen order. Bytes are
escaped and long requests abbreviated as in the run log. The route in the JSON properties also
gets `unseen_requests`, a list of `{"request_hex": "...", "count": 2}` objects; hex preserves
all normalised bytes.

After the counts, `unseen request events:` lists every occurrence in arrival order as
`      0.000000100 s  AT+UNKNOWN\r`, with its request-completion time and full escaped raw frame.
These lines are not abbreviated; case, whitespace, terminators and binary bytes are retained.
The route's JSON adds `unseen_request_events`, a list of
`{"t_ns": 100, "request_hex": "41542b554e4b4e4f574e0d"}` objects. Repeated requests remain separate
entries even at the same time. Both JSON fields are absent when there are no unknown requests.

The occurrence history is independent of the rolling log and is retained for the whole run;
long runs with many unknown requests therefore use more memory and produce larger reports.
Unknown commands alone do not fail the test; their protocol supplies a fallback response
([matching](matching-user.md)), and a silent fallback still creates a history entry.

## Joining a device SoftAP

`wifi.station(...)` configures `--wifi-sta` before power-on. The backend includes its network in
reset notifications, recording properties and the run report, like `wifi.access_point(...)`.
With `wifi.access_point(...)` before it, the runner gets `--wifi` too, and the test has
[both roles](pytest-plugin-user.md#both-roles-in-one-test).
The prepared-world description calls it `the station of wifi`. The runner's captured stderr
includes esp32sim's `[emu] wifi-sta:` line with join diagnostics, including a wrong passphrase.
See [joining the device's own access point](network-user.md#joining-the-devices-own-access-point)
for DHCP, supported security modes and the limitations on long idle runs and lease renewal.

## Installed runtime

The backend resolves explicit environment paths first, checkout files second when running from
source, and the verified user cache otherwise. It never downloads. Runner version and esp32sim
revision must match; ROM checksums are checked too. Run `make setup` for a checkout or
`esp32tl runtime prepare` for a wheel. See [runtime installation](runtime-user.md).


Cache checks follow the selection per file: an explicit runner does not depend on the unused
cached runner when the ROM comes from cache, and an explicit ROM does not depend on the unused
cached ROM. The selected cached file and its manifest are verified. Runtime preparation still
requires a complete, valid installation.
