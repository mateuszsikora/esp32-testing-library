# esp32sim backend: how it works

The backend is `esp32tl/backends/esp32sim.py`, with the test's clock in
`esp32tl/backends/clock.py` and the process that forwards the runner's log in
`esp32tl/backends/log_forwarder.py`. It keeps the run's log and writes the taps of
`esp32tl/report.py` and `esp32tl/tap.py` ([run-report-technical.md](run-report-technical.md)). The
`board` fixture of the [pytest plugin](pytest-plugin-technical.md) constructs it at setup and closes
it at teardown. What the user sees is in [esp32sim-backend-user.md](esp32sim-backend-user.md).

pytest-embedded runs no service for this backend (`SERVICES["esp32sim"]` is `None`), so the dut
is pytest-embedded's base `Dut`. The runner is spawned the way `pytest-embedded-qemu` spawns QEMU,
a `DuplicateStdoutPopen` on the dut's `msg_queue`, but only at `power_on()`.

## Data flow

`Esp32Sim.__init__(dut, app_path, msg_queue, meta, profile, directory=None, skip=None,
*, build_dir=None)` keeps `profile`, the test's [board profile](board-profiles-technical.md), as
`Esp32Sim.profile`, `directory`, the test file's (the working directory when `None`), as
`Esp32Sim.directory`, and `skip`, what to call for a source this backend does not give (`refuse`,
which raises `SourceError`, when `None`; the `board` fixture passes pytest's skip). Then, in order,
without starting anything:

1. **`load_app(app_path, build_dir=build_dir)`** resolves the selected directory against the app
   (`build` when omitted) to an absolute path and reads it with `esp32tl.build.load`: an ESP-IDF
   build through `IdfApp`, with its target, encryption and missing-file checks, or a PlatformIO
   build by its file names and image headers ([builds](builds-technical.md#data-flow)). A
   `BuildError` becomes a `BackendError` with the same message. The result, a `Build`, is
   `Esp32Sim.app`.
   **`runner_flash_mb(profile, app)`** is then `Esp32Sim.flash_mb`, the flash the runner gives
   the chip, in MB, or refuses the run with a `BackendError` before anything starts. It reads
   `build.header_flash(app)`, the largest size of the bootloader's and the application's image
   headers ([builds](builds-technical.md#data-flow)). In this order it refuses a `profile.flash_mb`
   outside `RUNNER_FLASH_MB`, `(1, 2, 4, 8, 16)`, the sizes the runner's `--flash-mb` takes; a
   header above 16 MB, with or without `flash_mb`, since no profile size would let it run; and a
   header that gives more than `flash_mb`. It returns `flash_mb`, where a header that gives less
   is left, since a real board boots it too; without `flash_mb` the header's size, or `None`, the
   runner's default of 4 MB, when the build has neither header. ESP-IDF's second-stage bootloader sets the flash size from its own header
   (`update_flash_config` in `bootloader_flash_config_<chip>.c`), the application from its own
   with `CONFIG_SPI_FLASH_SIZE_OVERRIDE` (`cpu_start.c`), and `esp_flash_init_default_chip` in
   `esp_flash_spi_init.c` stops the application when the flash it detects is smaller, so the larger
   of the two is the one that must fit.
2. **`runner_path()`** and **`rom_path(profile.chip, self.app)`** resolve the runner and the board
   chip's ROM ELF ([Configuration](#configuration)): on the ESP32-P4, `rom_key` asks
   `build.p4_rev3(app)` and takes `runtime.P4_REV0`, the rev < 3 ROM, for a build that is not for
   rev ≥ 3, as the runner reads the same headers to pick the revision it runs. `load_app` before
   them takes `chip=profile.chip`, so a build for another chip than the profile's is refused.
3. **The clock, the console and the log.** A `HeldClock` (`esp32tl/backends/clock.py`, below);
   `console_output`, a `bytearray` that gets the bytes of every `console` message of the link
   until the link fails: after an error `BoardLink` reads on, but hands nothing more on;
   `console_lines`, a `ConsoleLines` (`esp32tl/interfaces/console.py`) fed the same messages with
   their times, which `console.line` and `console.lines` read; and `Esp32Sim.log`, a `RunLog`
   (`esp32tl/report.py`).
4. **The UARTs.** For every `[uart.<role>]` route of the profile, `_route` makes the route's
   `Uart` (`esp32tl/interfaces/uart.py`): `Wire(tx, rx, baud)` from the route (`route_wire`),
   `clock=Esp32Sim.clock`, `directory`, `asked=self._asked`, `log=self.log`, and `files`, one
   mapping for all of them of the files the run replays from and taps into. `uart.gnss` gets a
   `Gnss` (`esp32tl/interfaces/gnss.py`), with `now=lambda: hold.now`, the held clock's time in
   nanoseconds, and `world=lambda: self._utc`, the world's time at power-on, for the receiver
   model ([models-technical.md](models-technical.md#data-flow)). An `[sd_card]` slot becomes an
   empty `SdCard` (`esp32tl/interfaces/sd_card.py`) on the slot's `SdCardRoute`, with the same
   `directory`, `log` and `files`, `asked=self._declared` (the capability check without the
   before-power-on one), `now=lambda: hold.now`, `started=lambda: self.started` and
   `ended=lambda: hold.ended`, the `HeldClock`'s word that the run is over, after which it refuses
   fault rules; it is on the link, last, as the one interface whose `card_slot` is true. The chip's
   station becomes a
   `Wifi(now=lambda: hold.now, world=lambda: self._utc, chip=profile.chip, asked=self._asked,
   log=self.log, bridging=self._bridging)` (`esp32tl/interfaces/wifi.py`), on every profile, whose
   `wifi.station` refuses the profile's chip's `EMULATED_MACS` as its own `mac`
   ([the device's MACs](pytest-plugin-user.md#the-devices-macs)), and the chip's Bluetooth a
   `Bluetooth(asked=self._asked, log=self.log, directory=self.directory, files=self._files,
   chip=profile.chip)` (`esp32tl/interfaces/bluetooth.py`), which shares the routes' files for its
   tap and makes the firmware's controller of the profile's chip, LE only on the S3, the C3 and the
   C6 ([bluetooth-peer-technical.md](bluetooth-peer-technical.md#bluetooth-le)), with no air
   until the test asks for it ([bluetooth-peer-technical.md](bluetooth-peer-technical.md#data-flow),
   item 12).
5. **The lines.** One `Lines(profile.name, profile.lines, now, log=self.log)`
   (`esp32tl/interfaces/lines.py`) for every `[lines.<role>]` set, also on a profile with none,
   with `now` the `HeldClock`'s, so that what the test drives before power-on holds from `t = 0`
   ([pytest-plugin-technical.md](pytest-plugin-technical.md#data-flow)).
6. **`BoardLink(profile.name, [*uarts, lines, wifi, bluetooth, sd_card], chip=profile.chip,
   on_error=self._end_run, hold=clock, console=self._printed, clock=self.clock,
   on_reset=self._reset)`**, `sd_card` only with a slot, (`esp32tl/link/boardlink.py`) is the
   harness's end of the link: `Esp32Sim.link`. The harness's `hello` names the profile and its chip;
   `watch` is the pins of every UART route and every line; the `Wifi` has no pins, and is the link's
   one interface whose `ethernet` is true, which gets the station's `eth_tx` frames; the `Bluetooth`
   has none either, and is the one whose `bluetooth` is true, which gets the firmware's `hci_tx`
   packets; the `SdCard` has none either, and is the one whose `sd_card` is true, which sends the
   fault rules as `sd_fault` and `sd_clear` and gets the runner's `sd_op` and `sd_lost`
   ([pytest-plugin-technical.md](pytest-plugin-technical.md#the-sd-cards-fault-rules)). It checks
   that no two interfaces share a pin. `hold` holds every turn until the test waits; `_printed`
   appends each console message's bytes to `console_output`, feeds them to `console_lines` and hands
   them to `log.console`, in the link's thread. `_reset` puts each `reset` the runner sends into the
   run's log, `boot N: REASON, IDF_REASON (reset cause C)`, IDF_REASON the boot's `idf_reason`
   (`REASON` alone when it is `None`), through `RunLog.chip`, and calls
   `Bluetooth.chip_reset(t)`, `chip_reset` on every I2C bus and UART of the profile
   ([below](#models-that-hear-of-a-reset)), then `Internet.device_reset(t, "the device reset")` on
   every simulated network the test gave (`_networks()`: the modem's, `wifi`'s), also in the link's
   thread: the connections the test opened to the device are lost, and the device has no address
   until it takes one again ([network](network-technical.md#connections-the-test-opens)). Last,
   it judges the reset for `watch_resets()` ([unexpected resets](#unexpected-resets)).

**`Esp32Sim.nvs(namespaces, partition="nvs", *, merge=False)`** raises `BoardOff` while the board
is on, and `RunEnded` once the run has ended. It reads the build's partition table with
`Build.table()`, up to `0xC00` bytes from the last flash file that holds `app.partition_table`
(`0x8000` in a PlatformIO build: `partitions.bin`, or inside `firmware.factory.bin`), resolves the name and generates a whole NVS image through
`esp32tl.flash`; with `merge`, from the partition's values now, `_partition_now`, with the test's
keys over them. It writes `nvs-<offset in hex>.bin` beside `dut.logfile`, retaining it after
teardown. Before the first power-on, `_flash_writes` lists the test's writes as `FlashWrite(what,
offset, path)` in the order of its calls, `write_partition`'s among them; a later successful `nvs`
for the same partition drops the earlier one's entry and goes last. `runner_command(...,
extra_flash=())` appends those `--flash-at` arguments after every build file, in that order, so the
test overrides any NVS image the build supplies, and the later of two overlapping writes wins. After a
`power_off()`, the board still off, it writes `nvs-<offset in hex>-t<now>.bin` instead, and
`HeldClock.write_flash` has the runner write that file into its flash in the turn the link is held
at (`flash_write`, protocol 5.25), and the board's time does not move. The call adds
`board.nvs(partition='NAME')`, with `, merge=True` when given, to the run log, without values, and
`set_up()` includes `the NVS partition 'NAME'` for each NVS partition in `_flash_writes`, so a
passing test that never powers on fails teardown.

**`Esp32Sim.write_partition(name, data, *, offset=0)`** takes the same way with the test's bytes:
the same `BoardOff` and `RunEnded`, the same table, then `name` in it, not marked encrypted, and
`offset + len(data)` within its size. The bytes go as they are to `entry.offset + offset`, through
`_write_flash`, which `nvs` shares: before the first power-on a file `partition-<offset in hex>.bin`
(`-2`, `-3` for later writes at the same offset, each kept) appended to `_flash_writes`, after a
`power_off()` `partition-<offset in hex>-t<now>.bin` through `HeldClock.write_flash`. Nothing else
of the partition is read, erased or written. The run log gets
`board.write_partition('NAME', <N bytes>, offset=0xOFFSET)`, and `set_up()` `the partition 'NAME'`.
[Flash contents](flash-contents-technical.md) owns the formats and failures.

**`Esp32Sim.flash()`** raises `BoardOff` before the first `power_on`, reads the build's table through
`_partition_table`, the helper `nvs` shares, and asks `HeldClock.dump_flash` for the file of
`--flash-out`, `flash.bin` beside the link's socket: in a held turn the runner writes it on the link's
`flash_dump`, and once the run has ended the file is what the runner wrote at its end. A read of a
turn's file removes it, so a runner that dies later leaves no stale one. The backend passes the flag
to every run: the whole flash, `Esp32Sim.flash_mb` MB or the runner's 4 MB, written at the end of
each, gone with the socket's directory in `_close_link`.
[Flash contents](flash-contents-technical.md#data-flow) has the exchange.

**`Esp32Sim.power_on(utc=None)`** raises `BoardOff` when the supply is on
(`the board is on already: call board.power_off() first`). After a `power_off`, with the runner
started, it switches the supply back on (below), and refuses a `utc` with a `ValueError`. The
first time it raises a `TypeError` for a `utc` that is not a `datetime`, and a `ValueError` for
one without a timezone; it keeps `utc` converted to UTC,
or `POWER_ON_UTC`, for `Esp32Sim.utc`, `Esp32Sim.utc_at` and the GNSS receiver's dates, and logs
`board.power_on(), the world's time {utc}` at 0 once the runner has started. Then:

1. **`listen()`** binds a Unix stream socket at `link.sock` in a new directory from
   `tempfile.mkdtemp(prefix="esp32tl-")`, or from `mkdtemp(..., dir="/tmp")` when the first path
   is `SUN_PATH_MAX` (104) bytes or longer, and listens with a backlog of 1. It binds before the
   runner starts, because the runner connects once (protocol §1).
2. **`runner_command(runner, rom, app, HELD_MAX_SECONDS, link, held=True, flash_mb=self.flash_mb, psram_mb=profile.psram_mb)`** builds
   `[runner, "--chip", app.chip, "--rom", rom, "--max-seconds", "86400", "--console", "both", "--peer-timeout", "0", "--board", "socket:<link>", "--flash-at", "0x1000=<path>", ..., "--flash-mb", "<flash_mb>", "--psram-mb", "<psram_mb>", "--flash-out", "<beside the link>/flash.bin", "--parent-fd", "<fd>"]`,
   one `--flash-at {offset:#x}={path}` per entry of `app.flash_files`, in their order: an ESP-IDF
   build's sorted by offset, as `IdfApp` sorts them, a PlatformIO build's `firmware.factory.bin` at
   `0x0`, or `bootloader.bin`, `partitions.bin` and `firmware.bin`; the paths are absolute. `--psram-mb` is the board profile's `psram_mb`, `0` on
   `esp32-devkitc` and `4` on `lilygo-t-a7670g-r2`; a profile without `psram_mb` leaves the pair
   out, and the runner gives the chip no PSRAM, its default. `--flash-mb` is `Esp32Sim.flash_mb`,
   before `--psram-mb`, `8` on `esp32-s3-devkitc` and `4` on `esp32-devkitc`; when it is `None`
   the pair is left out and the runner's flash is its default, 4 MiB. With a slot, `sd_card=` adds
   `--sd-spi sclk=N,mosi=N,miso=N,cs=N` from the slot's route at the end, and with a card in it
   `--sd-rw <image>`, the image's absolute path, after that: the slot is there empty, so that a
   card can go in while the firmware runs. `sd_card_stall=`, `Esp32Sim`'s argument of that name, which the
   plugin sets from the `sd_card_stall` marker, adds `--sd-stall` after them when there is a slot. `i2c=`, the `I2cBus` of each `[i2c.<bus>]` of the
   profile, adds each bus's `runner_args()` after that: one
   `--i2c-device sda=N,scl=N,address=0xAA,pointer=P` per device the test declared, in order, with
   `,contents=<file>` when its declared bytes are not all zero, the file written into the bus's own
   temporary directory without the zeros after the last byte that is not, and removed by
   `I2cBus.close`, which `_release` calls at teardown. With an access point, `wifi=` adds `wifi.runner_args()` after that:
   `--wifi ssid=<ssid>,chan=<channel>[,psk=<password>][,bssid=<bssid>]` and one
   `--wifi-nearby ssid=<ssid>,chan=<channel>,rssi=<dBm>,secure=<0|1>[,bssid=<bssid>]` per network
   around. With a `bluetooth` the test used (`Bluetooth.used`), `bluetooth=` adds
   `--bt <app.elf>` after that, then `--bt <elf>` for each of `Bluetooth.elfs`, the ELFs of
   `bluetooth.add_elf` in the order given, but `app.elf` resolved; with one it did not use, `--no-bt <app.elf>`, when `app.elf` is a
   file and `CHIP_GAPS` has no `bluetooth` for the build's chip (all but `esp32p4` and
   `esp32s31`), and nothing otherwise. With `console="usb-serial-jtag"`, the profile's `console`,
   `--console-port usb` comes right after `--console both --peer-timeout 0`, before `--board`; a
   profile whose console is UART0 adds nothing. Without `held`, as the [`esp32tl` command](cli-user.md) calls
   it, the `--console` and `--peer-timeout` pairs are left out, and so is the card; the command
   passes its profile's `psram_mb` and `console` too, and no `parent_fd`. `parent_fd=` adds
   `--parent-fd <fd>` last: `power_on` makes a pipe with `os.pipe()` first, keeps its write end
   in `Esp32Sim._parent` and passes the read end's number. The runner's options are in
   [runner-user.md](runner-user.md).
3. **`RunnerPopen(msg_queue, command, meta, pass_fds=(fd,))`** starts the runner with the
   pipe's read end open at the same number, as `--parent-fd` says, and `power_on` closes its own
   copy of the read end right after, whether the start succeeded or not; anything that fails from
   the pipe's making to the start, `runner_command` included, closes the write end too, and the
   socket with its directory. `os.pipe` makes both ends non-inheritable, so no other process this
   one starts gets the write end, and when pytest ends, however it ends, the kernel closes the last
   one and the runner reads end of file
   ([runner](runner-user.md#ended-with-the-process-that-started-it)). `RunnerPopen` is
   `DuplicateStdoutPopen` with three changes: if the process cannot start (`OSError`), it closes the
   log file the parent opened before the fork, which nothing else would close; its forwarder
   (`REDIRECT_CLS`) is `LogForwarder`; and its `close` waits up to `EXIT_SECONDS` for the forwarder
   to be ready, then up to `EXIT_SECONDS` for it to end. `DuplicateStdoutPopen` writes the runner's
   stdout and stderr into one log file (`popen-<uuid>.log` in the test's log directory), and starts
   the forwarder, a process (`spawn`) that reads that file and puts what it reads on `msg_queue`.
   pytest-embedded's own forwarder, `_PopenRedirectProcess`, reads it again at once when there is
   nothing new, and every empty read is a call to the manager process that holds `msg_queue`, so the
   two of them keep a CPU each busy for the whole run. `LogForwarder` sleeps `LOG_POLL_SECONDS` when
   a read finds nothing and never puts an empty read, so the runner's lines reach the queue up to 20
   ms after they are written. Its `SIGTERM` handler only sets a flag, because a handler that took a
   lock could find it held by the code it interrupted and wait for ever; the sleep runs to its end,
   and within `LOG_POLL_SECONDS` the forwarder reads the file once more, puts what it finds and
   ends, even if something still writes to the file. It reads the file in binary, as
   pytest-embedded's does. It lives in a module of its own, `esp32tl/backends/log_forwarder.py`,
   because the process imports the module of its target as it starts: that module imports the
   standard library only, and the `__init__.py` of `esp32tl` and of `esp32tl.backends`, which run
   first, no other module of the package
   ([the public API](pytest-plugin-user.md#the-public-api)). When pytest was started by its script,
   `pytest`, `spawn` also runs that script again as the process's main module, which imports part of
   pytest; for `python -m pytest`, and in a pytest-xdist worker, it does not. Its start and its exit
   take 0.08 to 0.09 s of CPU at a test's first `power_on`, on an M2 Pro and on GitHub's x86-64
   runner, with Python 3.15 and pytest started by its script
   ([the numbers](../decisions/harness.md#the-runners-log-reaches-dutlog-through-a-forwarder-of-esp32tls-that-waits-when-it-is-idle)).
   A `SIGTERM` before its handler is in place would end it without the last read, so it sets its
   `ready` event once the handler is in place, and `RunnerPopen.close` waits for that before the
   signal, in waits of 0.05 s that end as soon as the forwarder is no longer alive, so
   one that died while starting costs no `EXIT_SECONDS`: a runner that ends while the forwarder is
   still starting keeps its last lines. `LogForwarder` passes `_forward_log` its parent's pid,
   `os.getpid()` in the process that makes it, and a read that finds nothing new compares it with
   `os.getppid()`: when they differ, pytest has died without its teardown and nobody will send
   `SIGTERM`, so the forwarder reads the file once more, puts what it finds, calls `end_manager` and
   returns, within `LOG_POLL_SECONDS` of pytest's death once the runner's log stops growing. It does
   not wait for the runner: lines the runner writes after that read, its last `end` line among them,
   stay in `popen-*.log` only. pytest-embedded's listener process takes it off the queue, prints it
   to stdout and appends it to `dut.log` (`dut.logfile`). If the start fails, the socket and its
   directory are removed before the `BackendError`. `Esp32Sim.process` is `None` until it is set
   here, and `started` says whether it is; `powered` says whether it is and the supply, `_supply`,
   set here, is on.
4. A daemon thread runs **`_serve_link`**: `accept()` with a 0.05 s timeout, in a loop that reads
   `_exited` before each attempt and gives up after a timeout that began with the runner already
   gone, so a runner that connected and then exited is still accepted, and one that exits without
   connecting (a usage error) ends the loop. Then `BoardLink.run(conn)` reads the link to end of
   file and writes the harness's turns.
5. A daemon thread runs **`_mark_end_of_run`**: `self.process.wait()`, sets `_exited`, calls the
   clock's `stop()`, so that a link held in a turn of a runner that is gone lets go, and joins the
   link thread for up to `EXIT_SECONDS`. It then reads `last_output(log)`, the end of the runner's
   log, and appends to the log, through a file object of its own opened in append mode,
   `\nesp32tl: the link failed: {link.error}\n` when the link has an error, and
   `\nesp32tl: the runner exited with code {code}\n`; the forwarder sends them on after everything
   the runner wrote. Last, it ends the clock with
   `the runner exited with code {code}; its last output:\n{output}`, prefixed with
   `the link failed: {error}; ` when the link has an error, then with `_runner_reason()` and `; `
   when the runner's `stats` say `end: bt_controller` (`NO_BT_END`), which is
   `no_bluetooth(stats.t)`, or `end: bt_controller_failed` (`BT_FAILED_END`), which is
   `bluetooth_failed(stats.t, stats.detail)`, esp32sim's line from the stats' `detail` (`""`
   without one): a waiting test gets `RunEnded` with
   that reason, and with `stats.t`, where the runner says the run ended, when it sent its stats.
   Because the clock ends only once the link has been read to its end, the reason holds the
   link's final error, and a test's last look at the console sees everything the guest printed
   that the link handed on: all of it, unless the link failed. It is the only thread that waits for the runner: `Popen.poll()` from another thread
   can miss an exit while this one is in `waitpid()`.

**Resets and the supply.** The runner runs from the first `power_on` to teardown, whatever the
board does; the test's calls go to it stamped at the held clock's `now`, through
`BoardLink.board_input`, which sends them in the harness's answer to the turn the link is held at
(the first turn, `t = 0`, when the runner has not reached it yet), when the test next waits,
first, before what the interfaces send ([protocol 5.17 and 5.18](../protocol.md#517-power-ext-105)).
Their `t` is that turn's, so `BoardLink`'s check that a board input is not stamped before its turn
cannot fail with this backend; it is there for another caller:

- `reset(kind="en")` takes the kind's `WarmReset` from `warm_reset(kind)`
  (`esp32tl/interfaces/board.py`) first, which raises `ValueError` for a kind outside
  `RESET_KINDS` and gives `None` for `"en"`. With the supply on, it resets the Bluetooth
  controller (`Bluetooth.chip_reset(now)`) and queues `ChipReset(now)` for `"en"`, logged as
  `board.reset()`, or `ChipReset(now, cause, hint)` for a warm kind, logged as
  `board.reset(kind='panic')` ([protocol 5.18](../protocol.md#518-chip_reset-ext-105)); otherwise
  `BoardOff` (`the board is off: board.reset() resets a board that is on`). `ChipReset` puts
  `cause` and `hint` on the wire only when they are not `None`. `_WARM_RESETS` beside
  `_IDF_RESET_REASONS` holds each warm kind's cause, hint and `idf_reason`, the same on every chip;
  `tests/test_reset_reasons.py` checks that `idf_reset_reason` of each row gives its `idf_reason`
  on every chip with a table.
- `power_off()`, once started and with the supply on, and `power_on()` after it, go through
  `_switch(on)`: `Power(now, on)`, `_supply`, for `power_off()`
  `Internet.device_reset(now, "the device lost its power")` on every simulated network the test
  gave, then `supply(on)` on every UART of the profile,
  which hands it to a source that is `Supplied` (`esp32tl/interfaces/uart.py`): the GNSS receiver
  model, the modem model ([models](models-technical.md), [modem](modem-technical.md)), and a model
  of the test's with a `supply(on)` method (`Uart.model`). A replay or a real source is not, and
  keeps sending. The first `power_on()` starts the runner and calls no `supply`: a model starts
  powered. The step goes into the run's log as
  `board.power_off()` or `board.power_on()`. `power_off()` before the runner has started raises
  `BoardOff: the board is off; call board.power_on() first`, and on a supply that is off
  `BoardOff: the board is off already: call board.power_on() to switch it on`.
- `boots` is `Boot(1, Duration(0), 1)`, then one `Boot(n, Duration(reset.t), reset.cause)` per
  `reset` in `BoardLink.resets`, numbered from 2; `boot` is the last (`esp32tl/interfaces/board.py`,
  which also names the causes, `RESET_REASONS`). Each `idf_reason` is
  `idf_reset_reason(profile.chip, cause, hint)`, with the `reset`'s `hint`
  ([protocol 5.5](../protocol.md#55-reset)) and 0 for the first boot, a power-on's. Each boot is built
  when its index is read, with its
  `uptime_zero` from `BoardLink.uptimes`, which keeps the last `uptime` of each boot by number
  (the boot after the `reset`s read before it, [protocol 5.24](../protocol.md#524-uptime-ext-245)):
  `UptimeZero(Duration(earliest), Duration(latest))`, or `None` for a boot that has none yet and
  for one whose last `uptime` has `null` for both, which the runner sends only for a load that
  counts from before power-on: a counter that stops, as in deep sleep, sends nothing, so the boot
  that slept keeps its zero. A `Boot` already read keeps what it had. The `reset` comes before the
  boot's first `uptime`, on the classic ESP32 some tens of milliseconds before, so the `Boot` that
  a wait on `next_boot()` or `wait_for_wake()` returns, read after the turn that brought the
  `reset`, has the zero only if that turn ran past it: `wait_for_wake()`'s ends `WAKE_LATENCY_NS`
  after the reset, before it; a turn of `wait_until` runs up to 100 ms and often past it, and one
  cut short by `within` or by `wait` may not. `Board.uptime_zero(boot)` reads `boots` again for
  it, and `next_boot(uptime_zero=True)` matches at the first poll, in the same turn or a later one,
  at which the boot's last `uptime` has its zero, not `null` (`esp32tl/interfaces/board.py`);
  neither is overridden here.
- `sleeps` is one `Sleep(boot, Duration(earliest), Duration(latest), frozenset(wakes))` per
  `sleep` in `BoardLink.sleeps`, which keeps each by the number of the boot it came in, the boot
  after the `reset`s read before it ([protocol 5.26](../protocol.md#526-sleep-ext-308)), in the
  order the link read them. The view checks `_on()` and uses `BoardLink.sleep_boots` to look up the sleep
  at the requested index. The runner sends at most one
  a boot, before the `reset` of its wake; the link takes a second one in a boot as its `error`,
  `the runner sent a second sleep in boot {n}`, and the run ends, so a `Sleep` already read never
  changes. `next_sleep()` is `Board`'s, a `FirstFrom` over `sleeps`
  from the length it has at the call, described as `the next deep sleep`; it is not overridden
  here. Nothing about a sleep goes into the run's log: its wake does, as the next boot.

`_on()`, which `now`, `utc`, `utc_at`, `boots` and every wait go through, asks only that the
runner has started, so the test can wait on a board that is off: the runner idles the guest and
still takes the turns the clock bounds. `_asked` refuses a source or a tap once the runner has
started, with or without the supply: `the board is on already` while it is on, `the board has been
on` after. `nvs` and `write_partition` refuse only while the supply is on, with `BoardOff:
board.nvs: the board is on: call board.power_off() first, and write the flash while it is off`, or
`board.write_partition: ...` alike; with the supply off they write the runner's flash for the next
boot.

A `reset()`, `power_off()` or `power_on()` once the run has ended (the runner exited, or the
link failed, and the backend has ended the clock) raises `RunEnded` at once, through
`HeldClock.check`, and changes nothing: no step in the log, no model switched, nothing queued.
`_mark_end_of_run` ends the clock only after the runner's exit and the link's last messages, so a
call in between still goes through; the next wait raises `RunEnded`.

`boots` changes only as the link reads the runner's `reset`, which comes in the turn after the
reset: right after `board.reset()`, or the `power_on()` after a `power_off()`, `boot` is still
the boot before it, until the test waits.

**The test's clock.** `HeldClock` is the link's `Hold`: `BoardLink` calls `turn(now)` at the start
of every turn until the link fails, before it polls the interfaces, from the link thread; after an
error the link answers the next `sync` with `stop` without asking. `turn` records `now`, counts the
turn, sets `_held`, wakes the test, and waits on a condition variable until the test sets `_until`,
how far the run may go, or the clock is stopped or ended. It returns `_until`, which the link adds
to the turn's bounds as `the test's clock`, or `None`, on which the link answers the turn with
`stop`. When the wait has also set `_latency`, it returns `RunTo(_until, _latency)`
(`esp32tl/link/boardlink.py`) instead, and the link folds `_latency` into the turn's `latency` with
the interfaces' ([protocol §4](../protocol.md#4-session)); `turn` clears both. So the runner stands
still in every turn for as long as the test does not wait. `turn` may also return `FlashDump`, when
the test has asked for the flash, or `FlashWrite`, when it writes a file into it: the link sends
it, and gives the answer to `answered(ack)`, which holds the same turn on, and neither moves the
board's time nor counts a turn. The test's side runs
in the test's thread:

- `wait(duration)` first waits until the link is held at a turn (from power-on to the runner's
  first `sync` the runner loads its images), then, until `now` reaches `now + duration`, sets
  `_until` to that time and waits for the next turn. The runner takes its next turn at the block
  point the `wait` message bounds (protocol §6, rule 1), so the last turn is at that time exactly.
- `wait_until(condition, within, description)` asks `condition()` in the test's thread, outside the
  lock, while the link is held: at once, then after each step to `min(deadline, now + STEP_NS)`,
  `STEP_NS` being 100 emulated milliseconds. A turn the link takes sooner for another reason, at a
  replayed event's time or an interface's latency, is asked too. It returns the condition's first
  true value, and at the deadline raises `NeverHappened`, with what the condition's `waiting` says
  (`esp32tl.interfaces.condition.waiting`, called once, outside the lock), if anything, between the
  window's length and `waited from`, and in the exception's `why`. When the run ends while it waits, or has
  ended before, it asks the condition once more and raises the `RunEnded` unless it holds. An exception from the
  condition propagates to the test, and the link stays held.
- `wait_for_event(condition, within, description, latency)` is `wait_until` without the steps: it
  asks `condition()` at once, then sets `_until` to the deadline and `_latency` to `latency`, and
  asks it again at every turn the link takes, until it holds or the deadline is reached, with the
  same `NeverHappened` and `RunEnded`. The runner sets the block point at most `latency` after
  each event (protocol §6, rule 1), so a turn comes soon after a `reset`, and a stretch without
  events, as a deep sleep, takes no turn at all. Only the waits of `wait_for_event` carry the
  latency: every other `wait` the link sends has the interfaces' alone.
- `fail(error)` is for the link's thread: an exception of the test's code it ran while the run
  went, as a broker's `on_publish` handler. The first one is kept until a wait raises it:
  `_advance`, under which every wait goes, raises it, with the traceback of where it was raised, as
  soon as the next turn has come and before it looks for the run's end, and forgets it. The link
  stays held at that turn, and a later wait goes on from it. A `RunEnded` is kept as
  `RuntimeError("a handler of the test's raised RunEnded: <message>")` with it as its cause, since
  `_wait` and the console's `pexpect.EOF` take a `RunEnded` for the end of the run.
- `now` is the block point of the last held turn, 0 until the first.
- `fail(error)` is for the link's thread: an exception of the test's code that a service of the
  network ran while the board advanced, as an HTTP handler's, which the server has answered with a
  `500` ([network](network-technical.md#a-handler-of-the-tests)). The first one is kept, and the
  wait that lets the run go raises it in the test's thread at the next turn, before it looks at
  the run's end, with the traceback of where the handler raised it. The link is not failed and
  the run goes on: the next wait lets it go as any other. A second error before that turn is
  dropped; the transcript has each as `http: … → 500, the handler failed: …`.
- `stop()` is the link's side only: the held turn, or the next, answers `stop`, and no turn is held
  after it. It returns whether the link was held at that moment. `end(reason, at=None)` is the
  run's end: the first reason is kept, with `at`, the board's time it ended at when known, and
  every wait from then on raises `RunEnded`, which says `at {at}`, else `after the turn at {now}`,
  since the runner may have gone on past its last turn, or `before its first turn`.

`Esp32Sim` takes the test's durations with `nanoseconds(value, what)`, which takes a `Duration`
(`esp32tl/units.py`) of 0 or more and returns its `ns`, and refuses anything else, naming `what`
(`board.wait`, `board.wait_until: within`, `board.wait_for_wake: within`, `board.utc_at`, and
`within` for `wait_on_clock`, whose callers pass a `Duration` they have checked). `now` is the
clock's time as a `Duration`; `utc` adds it, in microseconds, to the UTC instant at power-on.
`utc_at(at)` adds `at` the same way, checked with `nanoseconds(at, "board.utc_at")` after `_on()`:
it reads neither the clock nor the supply, so a model can call it from the link's thread, at an
instant later than `now`, and after a `power_off`. `wait`, `wait_until`, `wait_on_clock`, `now`,
`utc` and `utc_at` raise `BoardOff` before `power_on()`. `wait`, `wait_until`, `wait_for_wake` and
`wait_on_clock` first call `refuse_wait("board.<method>")` (`esp32tl/net/handlers.py`), and
`Console._expect` calls `refuse_wait("console.expect")` (`console.expect_exact`) before it reaches
`wait_on_clock`; each raises `RuntimeError` while a handler or a policy of the test's runs in the
calling thread, as the link's thread does while it runs one. `flash`, `nvs`, `write_partition`,
`reset`, `power_on` and `power_off` first call `refuse_board("board.<method>")`, which raises the
same way: from the link's thread `HeldClock._ask` would wait for a turn only that thread can bring,
and `board_input` would stamp a switch at the last turn, before the one it goes out in. Below them
`HeldClock._settle`, which every wait goes through, and `_ask`, under `dump_flash` and
`write_flash`, call `refuse_wait("the board's clock")`, so that a wait that names itself nowhere
above raises too rather than hang. The interfaces that stamp the test's input with the last held
turn refuse it the same way: `Console.write` and `sendline`, `Wifi._switch`
(`wifi.access_point_off`, `wifi.access_point_on`), `Wifi._switch_station` (`wifi.station_off`,
`wifi.station_on`) and `Lines.drive` and `release` call
`refuse_board`. `Esp32Sim` gives `HeldClock.fail` to `Wifi` and to each `Modem` as `test_error`,
which goes to every network they make. `wait_until` describes its condition as `the condition
{condition.__qualname__}`, or by its `repr` when it has no qualified name; `wait_on_clock(condition,
within, description)` takes the description from the caller, as the console does. `wait` logs
`board.wait({seconds})` at the board's time it starts from, and `the run ended while the test
waited` when it raises `RunEnded`; `wait_on_clock`, and with it `wait_until` and the console's
expects, logs `waits up to {within} for {description}`, then `{description}: happened`,
`{description}: did not happen within {within}`, followed by `: {why}` when the `NeverHappened` has
a `why`, or `{description}: the run ended first`, at the board's time it returns or raises at.

**The wait for a wake.** `wait_for_wake(*, within)` raises `BoardOff` before `power_on()`, and on
a board that is off (`the board is off: board.wait_for_wake() waits for a board that is on`):
nothing wakes a chip without its supply. It counts the link's `resets`, and calls
`HeldClock.wait_for_event` with the condition that one more has come, which returns that boot
from `boots`, the description `a wake from deep sleep`, and `WAKE_LATENCY_NS`, 1 ms. The runner
ends a slice at every whole emulated millisecond while the chip runs, and, without `--realtime`
and with the RTC watchdog off or, on the classic ESP32, held by `WDT_PAUSE_IN_SLP`, ends a deep
sleep's slices neither there nor at the latency
(protocol §6.1), so that latency adds no slice: the runner moves the RTC through the sleep in long
steps, and the test takes none of the 100 ms steps `wait_until` would take. Before the sleep it
costs more turns than `wait_until`: every event the link sends but the console's bytes,
`gpio_out`, `uart_tx`, `uart_cfg` and `eth_tx` among them, brings a turn at most 1 ms after it
(protocol rule 1). The wait returns at the turn the reset brings, at most 1 ms after it, or sooner
when an interface's latency is smaller. A boot whose `cause` is not `DEEPSLEEP_RESET` (5) raises
`AssertionError`: `board.wait_for_wake: boot {number} at {at} is {reason} (reset cause {cause}),
not a wake from deep sleep (DEEPSLEEP_RESET)`. It logs
`board.wait_for_wake(), up to {within}`, then `a wake from deep sleep: boot {number} at {at}`,
`a wake from deep sleep: boot {number} is {reason}, not a wake` before the `AssertionError`, or
the `did not happen` and `the run ended first` lines of `wait_on_clock`.

**Sources and taps.** `Uart.replay` calls `asked(Request(interface, source="replay"))` before it
reads the recording, `Gnss`'s first model call `asked(Request(interface, source="model"))` before
it makes the receiver, `Uart.tap` calls `asked(Request(interface, tap=True))` before it makes the
`Tap`, and `SdCard.insert`, `SdCard.remove` and the card builder call
`asked(Request("sd_card", source="model"))` before they act. `_asked` refuses, with
`SourceError`, a request once the board is on
(`{interface}: the board is on already: give an interface its source before board.power_on()`,
and `... tap a route before board.power_on()` for a tap), then does what `_declared` does, which
is all the slot asks, since a card goes in and out with the board on: it refuses one that
`capabilities.check` finds no backend gives, with that error's message, and otherwise, when
`capabilities.refusal(self.name, ...)` gives a reason, calls `skip(f"esp32sim: {reason}")`. Then
it looks the request up in `CHIP_GAPS`, by the profile's chip and the interface's kind (`sd_card`,
`wifi`; a role such as `wifi.station`'s is not looked up on its own); a gap skips the test with
`esp32sim: {interface} on {chip}: {reason}`. `CHIP_GAPS` holds nothing of `_GAPS` for `esp32`,
`esp32s3`, `esp32c3` and `esp32c6` (#229 G2, GP-SPI RX DMA, closed at the pin `2601f2a`); for
`esp32p4` and `esp32s31`, `uart` (no UART pin hook, #229 G6 and
G7), `sd_card` (no SPI pin hook), `i2c` (esp32sim sets no pins on their I2C controllers, so a
device with pins never answers there; the runner refuses `--i2c-device` too), `wifi` (no radio on
the P4, no Ethernet relay on the S31, G7) and `bluetooth`. `CHIP_GAPS` is built from `_GAPS`, which
names every chip of `boards.CHIPS`, the classic ESP32 with no gap of its own, and adds `display`,
`NO_DISPLAY`, to every chip but `esp32s3`: esp32sim gives the board the frames of the S3's LCD_CAM
alone. `_get_display` asks `_declared` for `Request("display", source="model")`, before or after
power-on. `I2cBus.device` asks `_declared`, as the
slot does, and refuses a device once the run has started on its own. It reads the declaration through
`capabilities.declared()` at each call, so a test can swap it. `set_up()` lists
`the {source_kind} of {interface}` for every `Uart` with a source (`the replay of uart.gnss`, `the
model of uart.gnss`) and `the tap of {interface}` for every tapped one, then `the level of {line}`
for every line the test has driven (a `LineEvent` by `"test"`; a release of a line the test does
not drive makes none), then `a card in sd_card` when the slot holds one. This is what the `board`
fixture reports for a test that never powered on.

**The link.** `BoardLink` keeps the run's `RunnerHello` (`link.runner`), its warnings, its `stats`,
the number of turns and the first `error` with its traceback. When it finds the run wrong it calls
`on_error`, once, from the link thread; `Esp32Sim._end_run` then calls `_terminate()`, which sends
`SIGTERM` unless the runner never started, has exited or has had one already, under a lock,
because a second `SIGTERM` kills the runner with 128 + 15. A mismatched handshake does not call
`on_error`: the runner finds the mismatch in the harness's `hello` and exits 3 by itself. What
`BoardLink` checks is in [the link protocol](../protocol.md) and in the docstrings of
`esp32tl/link/`.

**The recordings' clock.** `Esp32Sim.clock` is `recording.EMULATED`, `"emulated-fifo-write"`, unless
a route has a real source or a network has a bridge ([below](#a-run-with-a-real-source)), and `BoardLink` asks it as its `clock`
when the runner says hello: a runner whose `hello` names another clock fails the link
(`the runner's clock is {clock}, the backend's emulated-fifo-write`), since the UARTs check their
recordings against `Esp32Sim.clock`.

**`ended_while_waiting(error)`** walks `__cause__`, else `__context__`, from `error`, stopping at a
cycle, and says whether it meets a `RunEnded`. The plugin's `pytest_runtest_makereport` uses it to
keep the teardown quiet after a test that has reported the run's end.

**`last_output(log)`** reads the last `LAST_OUTPUT_BYTES` (2048) bytes of the runner's log and
removes colour codes (`remove_asci_color_code`). When the log is longer, the tail starts after its
first `\n`, unless nothing but whitespace follows it: a single long line ending in `\r\n` is kept,
cut at its start, rather than dropped. A log it cannot read gives
`(the log {log} cannot be read: {strerror})`.

**`Esp32Sim.close()`**, from the `board` fixture's teardown:

0. The clock's `stop()`. A board never powered on has no runner, and `close` returns. When the
   link was held at a turn, which is where a test leaves it once it stops waiting, the link answers
   that turn with `stop` at once, and `close` waits up to `EXIT_SECONDS` for the runner to exit,
   which it does with code 0, so that the `SIGTERM` of step 2 does not race the `stop` for the
   run's end.
1. Waits, for up to `EXIT_SECONDS`, until `link.runner` is set (the runner's `hello` has arrived)
   or the runner has exited. The runner registers its `SIGTERM` handler after it connects and
   before its `hello`; a signal before that kills it, so a test that ends while the runner loads
   the images would fail on `-15`.
2. `_terminate()`: `SIGTERM` with `send_signal`, not `DuplicateStdoutPopen.terminate()`, which
   closes the log before the signal; nothing if the runner has exited or `_end_run` has sent it
   already. This ends a run the link was not held in: one still loading its images, or one whose
   test's wall-time timeout broke into a wait.
3. Joins the link thread, then waits for `_exited`, both within `EXIT_SECONDS` of the signal. If
   the runner has not exited, `kill()` (`SIGKILL`) and waits for `_exited` without a timeout. It
   waits on `_exited` rather than on the waiter thread, which also waits for the link. Only then
   `_close_parent()` closes the write end of the `--parent-fd` pipe: a runner still running when
   it closed would end the run as the peer gone, exit code 4, without `stats`.
4. `_close_link()`: joins the link thread for up to `EXIT_SECONDS`; if it still reads (a process
   other than the runner holds the socket), `shutdown(SHUT_RDWR)` ends the read and the thread is
   joined. Then closes the connection and the listener and removes the socket's directory. Then
   joins the waiter thread.
5. Reads all `[emu] wifi` diagnostics, and the runner's lines on the Bluetooth hooks of an app the
   bootloader started from another ELF than the build's (`RADIO_DIAGNOSTICS`: `esp32tl-runner:
   Bluetooth controller hooks from `, `esp32tl-runner: the app the bootloader started was built
   from an ELF` and `: the app the bootloader started first was built from an ELF`), from the completed runner log into the backend report, after joining the
   waiter. Then `self.process.close()` sends the forwarder `SIGTERM`, closes the log and
   waits for the forwarder, so the runner's last lines, the backend's own `esp32tl: the runner
   exited with code N` among them, are on the queue when it returns. pytest-embedded stops its
   listener right after the dut (`_close_or_terminate`), so a line the listener has not taken off
   the queue by then is still missing from `dut.log`, as before this forwarder, but radio
   diagnostics remain available in the `Captured esp32sim link teardown` report. An `OSError`
   while opening or reading the log leaves diagnostics empty; closing the process and writing
   taps still run. Then closes
   the stdin pipe `DuplicateStdoutPopen` opens and never closes, which the runner does not read.
6. `_write_taps()`: for every `Uart` whose `tapped` is set, `Tap.recording(board=profile.name,
   source=uart.source_kind or "none", clock=self.clock, app_sha256=..., tools=...)` written with
   `recording.write` to the tap's path. `app_sha256` is the SHA-256 of `app.app_image`, the file
   `flasher_args.json` names under `app` or a PlatformIO build's `firmware.bin`, as the runner
   read it: taken at setup and again as `power_on` starts the runner, not at the write; `None`
   when the build names none or the file cannot be read; `tools` holds
   `esp32sim`, the runner's `hello`'s revision, when the runner said one, and `Tap.recording` adds
   `esp32tl`. An `OSError` from the write, or a `RecordingError` from a recording the format
   refuses, is a problem of its own, `the tap of {interface} cannot be written: {error}`, and the
   other taps are still written; the link's error and the exit code still come after it. The
   recording is written whatever the run's outcome, so a failed run leaves what crossed the wire.
   Before them, when `bt.tap` was called, the HCI tap: `Tap.recording` of `Bluetooth.tapped` with
   `source="model:bluetooth"`, the same clock, `app_sha256` and `tools`, and `extra={"devices":
   [...]}`, the name and address of each device on the air, written with
   `recording.write_btsnoop` to the tap's path and its sidecar, `the tap of bluetooth cannot be
   written: {error}` for its problem ([run-report-technical.md](run-report-technical.md#the-hci-tap)).
7. Raises one `BackendError` naming every problem, joined by `; `: a tap that cannot be written,
   the runner was killed, or its exit code is not 0, and the link has an error. The code is judged
   after the runner has stopped: a runner that crashed just before the signal keeps its own code.
   With `--board` the runner exits 0 on `stop` and on `SIGTERM`, so a signal's code never passes.

**The report.** `Esp32Sim.report(run=False)` is `build_line(app, app_sha256)`
([run-report-technical.md](run-report-technical.md#schema)), `link.report()`, then `routes:` and
one line per UART route of the profile, `  {interface}: {source}; {bytes}{tap}`: `{source}` is
`the {kind} of {detail}` (`the replay of gnss.jsonl`) or `nothing at the far end`, `{bytes}` is
`{in} bytes in, {out} out` from `log.traffic`, or `no bytes`, and `{tap}` is
`; tapped into {path}` for a tapped route. With `run`, `log.lines()` follows: the plugin passes it
for a test that failed, and for every test with `--esp32tl-show-run`. `Esp32Sim.properties()` is
`link.properties()` with `build`, `build_properties(app, app_sha256)`, and `routes`, by
interface: `source` (the kind, or `None`), `detail` (what the source was made from, as the test
named it), `bytes_in`, `bytes_out` and `tap` (the path, or `None`); then `sd_card`, `None`
without a slot, else `image` (`SdCard.held`, the card the run had at its end, or `None`),
`changes`, one `{"t_ns", "image"}` per `SdCard.changes` entry, `refused` and `not_reached`, the
same per `SdCard.refused` and `SdCard.not_reached` entry, and `faults`, `SdCard.properties()`: per
rule `id`, `call`, `t_ns`, `cleared_t_ns` and `operations` (`t_ns`, `op`, `blocks`, `action`,
`delay_ns`, `written` each); and `wifi`:
`None` without an access point, else `Wifi.properties()`, `access_point` (`ssid`, `channel`,
`secure`), `nearby` (`ssid`, `channel`, `rssi`, `secure` each), `switches` (`t_ns`, `on` each),
`network`, the network's `esp32tl_network: 1` transcript, and with a station beside the access point
`station` (`ssid`, `mac`, `secure`, its own `switches` and `network`); and `bluetooth`, `Bluetooth.properties()`,
`None` until the test used it ([bluetooth-peer-technical.md](bluetooth-peer-technical.md#data-flow),
item 12). With `bt`, `report` has `Bluetooth.report()` after the Wi-Fi's lines and before the
run. With an access point `report` has
`Wifi.report()`: `wifi: access point '<ssid>', channel <n>, <WPA2-PSK|open>`, a line
`  around: '<ssid>', channel <n>, <rssi> dBm, <WPA2-PSK|open>` per network around, then the
network's `network events:`. With a slot, the `sd_card: a card holding <path>` or
`sd_card: empty` line comes before it, followed by `SdCard.report()`: per rule
`  fault <id>: <call> at <t>[, cleared at <t>]; <n> operation(s)`, then per operation
`    <t>  <op> of block <n> failed, not written` or `<op> of blocks <first> to <last> delayed <delay>, written`.

`link.report()` has the line `SD card stall:` after `guest instructions` whenever `stats` has `sd_stall`
(`SdStallStats`), `never` for a `count` of 0, and `link.properties()` leaves the field out of `stats` when the runner
sent none, as it does `wifi`.

### Unexpected resets

`watch_resets(*, allow=())` checks `allow` with `allowed_resets` (`esp32tl/interfaces/board.py`),
which takes an iterable of `esp_reset_reason_t` names (`IDF_RESET_REASONS`) and ROM names (the
values of `RESET_REASONS`), and raises `TypeError` for a string, bytes, a non-iterable or an item
that is not a string, `ValueError` for a name of neither list; then it keeps the names, in their
order, in `_watching`, and logs `board.watch_resets()` or `board.watch_resets(allow=[...])` with
`RunLog.test` at the clock's time, 0 before power-on. `stop_watching_resets()` sets `_watching` to
`None`, calls `HeldClock.drop_interrupt()` and logs `board.stop_watching_resets()`.

Three lists, kept whether the test watches or not, let `_reset` judge each `reset` in the link's
thread, after the link has appended it to `link.resets`:

- `_asked_resets`, the board's times of the resets the test asked for whose `reset` has not come:
  `reset()` and `_switch(True)` (the `power_on()` after `power_off()`) append the clock's `now`,
  beside `_asked_reset`, before they send the input. The runner resets the chip at the time of the input (protocol 5.5), so
  `_asked_by_test(t)` pops the times up to `t` and says whether one of them is `t`: a reset at that
  time is the test's, used once; an asked time before `t` that brought no reset is dropped.
- `link.sleeps`, by boot: `_woke(boot)` holds for a boot of cause `DEEPSLEEP_RESET`, or whose
  `idf_reason` is `ESP_RST_DEEPSLEEP`, when the boot before it slept.
- `_boot_lines`, the index in `console_lines.lines` of the first line of each boot, `[0]` at
  construction: `_reset` appends the length of the list as it comes. The link delivers the console
  and the resets in `t` order, in its own thread, so the lines between the last two indexes are
  those of the boot that ended.

A reset is unexpected when `_watching` is not `None`, it is not the test's, not a wake, and
`allows(_watching, boot)` does not hold: neither `boot.reason` nor `boot.idf_reason` is in
`allow`. `_reset` then hands `HeldClock.interrupt` a function of `waiting` that logs
`boot N: not allowed by board.watch_resets(); {waiting} ends` (`the test ends` for `None`) at the
clock's time and returns `UnexpectedReset(boot, console, waiting)`, `console` the last
`CONSOLE_BEFORE_RESET` (30) lines of the boot that ended, a slice of the list taken in the link's
thread. It reads `link.resets`, `link.sleeps` and `console_lines.lines` by index only: no
`Console` cursor and no `FirstFrom` boundary moves. `_unexpected_reset_at_teardown()` takes the
interruption with `HeldClock.interrupted()` and calls it with `None`, for the `board` fixture's
teardown ([pytest plugin](pytest-plugin-technical.md#data-flow)). It is a safety net: the link
takes in a `reset` in its thread before the turn after it, and runs nothing between two waits, so
the wait under way takes every interruption, and only a `reset` taken in after `_advance` left on
the run's end could reach the teardown. A line the boot had not ended at the reset is in
`ConsoleLines`' partial line, not in the list: it goes with the next boot's first line, the ROM's
banner, and is not in the error's `console`.

`HeldClock` keeps the first interruption in `_interrupt` until a wait takes it: `_advance`, under
which every wait goes, raises `interrupt(waiting)` once the next turn has come, before a `fail`'s
error and before it looks at the run's end, so a wait whose condition the reboot made true raises
it all the same, and a run that ended after the reset gives `UnexpectedReset`, not `RunEnded`.
`waiting` is `board.wait({duration})` for `wait`, and `the wait up to {within} for
{description}` for `wait_until`, `wait_for_event` and with them every wait on a condition. The
function runs in the test's thread, holding the clock's lock, which is reentrant (the default lock
of `threading.Condition`), so it reads `now`. A second interruption before a wait takes the first is
dropped, as a second `fail` is: the first reset is the one the test is told of.

### Models that hear of a reset

`_reset` calls `Uart.chip_reset(t, boot)` on every UART of the profile, which hands it to a source
whose `chip_reset` can be called: a model of the test's with that method, its own or one a proxy's
`__getattr__` gives (`HearsResets`, `esp32tl/interfaces/uart.py`). esp32tl's own models have none,
and a replay or a real device is not told. `boot` is the `Boot` `_reset` has just made, number,
cause and `idf_reason` as `boots` gives them, and `uptime_zero` `None`, as the boot's first
`uptime` comes later. So there is one call for each entry of `boots` after the first, which is a
power-on without a `reset`. `_reset` wraps each call in the link's
`calling(uart.name, "chip_reset")`, so that what the model raises is the link's error,
`uart.aux.chip_reset raised ...`, and not `the board.on_reset raised ...`; the run ends there, and
the networks are not told of that reset.

The call comes in the link's thread as the `reset` is read, between two turns, before the
`uart_cfg` and the `gpio_out` the reset brings ([protocol 5.5](../protocol.md#55-reset)), so
`Lines.level` there is what the boot that ended drove. After a power cycle it is `None`: the
`gpio_out` of the supply going off has come before ([protocol
5.17](../protocol.md#517-power-ext-105)). A `reset` is an event, so the next turn is at `t +
latency` at the latest, and `BoardLink._end_turn` polls every interface there and asks each for its
`quiet_until()` and `latency()` again, as in every turn. An output stamped `t + latency()` of the
model's own is therefore never before its turn; one stamped sooner may be, and `BoardLink` then
fails the run. With `latency()` `None` nothing of the model's bounds that turn, and it may come as
late as the test's wait lasts.

A reset the test asks for comes back from the runner once the test waits. After `power_on()` that
puts `chip_reset` behind `supply(True)`, which `_switch` calls at once. After `reset()` and
`power_off()` with no wait between, it puts it behind `supply(False)`.

### Console taps

`Esp32Sim._console` is the `ConsoleInput` below, a `Uart` registered in `BoardLink` for the
console's input, and for tap/path handling. It shares `_files`, `_asked` and `log` with UART routes.
`tap_console(path)` delegates to its `tap`, which logs `console.tap(...)` at 0. `_printed` records
`(t, "out", data)` on its tap before feeding the console buffers and run log.
`set_up` includes `the tap of console`; `_write_taps` includes `_console` alongside `_uarts`,
with source `none`, the run's clock, and the shared `app_image_sha256` helper's hash.

When tapped, `report` adds `console: {n} bytes out; tapped into {path}` and `properties` adds
`console: {"bytes_out": n, "tap": path}`. With no console tap these fields are absent.
`report_section = "esp32sim link"` and `report_property = "esp32sim_link"` are read by the plugin.

### Modem route

The backend builds `Lines` before its UARTs and supplies it, the held clock and `lines.modem`
timing to `interfaces.modem.Modem` on `uart.modem`. A replay does not claim RI. Model selection,
GPIO responses and the command report are specified in [modem-technical.md](modem-technical.md).

### A run with a real source

`Esp32Sim.clock` is a property, `recording.WALL` while any route's `source_kind` is `real` or any
network of `_networks()` has `bridges`, else `recording.EMULATED`, so a `real` or `bridge` call that
failed moves nothing. `_networks()` gives the `Internet` of each `Modem` whose model has one and of
`wifi` once it has an access point. `_asked` calls `_refuse_replays("{route}: a real source")` for a
request with `source="real"`, which raises `SourceError` if the run is still on the emulated clock
and a route has a `Replay`. The `Modem`s and the `Wifi` get `bridging=self._bridging`, which their
networks call from `Internet.bridge` before the bridge is made: it refuses once `started`, then calls
`_refuse_replays("{call}: a bridge")`, and logs the call as a step of the test at 0. Every `Uart` and the `BoardLink` get `clock=self._run_clock`, and ask
when a replay is given and when the runner says hello; a tap's recording takes it at the end of the
run. `power_on` passes `realtime=self.clock == recording.WALL` to `runner_command`, which appends
`--realtime`. `close` closes
every `Real` and every network with a bridge (`Internet.close`) in its `finally`, through `_release`,
also for a board never powered on. `report` and `properties` add the
port and `dropped`, and `set_up` calls the source `the real device of {route}`.
[real-source-technical.md](real-source-technical.md) has the rest.

## Schema

The end-of-run lines the backend appends to the runner's log, for whoever reads `dut.log`: when
the link has an error,

```
\nesp32tl: the link failed: {error}\n
```

then

```
\nesp32tl: the runner exited with code {code}\n
```

The code is `Popen.returncode`: the exit status, or minus the signal number.

The link's messages are those of [the link protocol](../protocol.md), version 2, encoded and
decoded by `esp32tl/link/protocol.py`.

From the build, the `Build` that `esp32tl.build.load` reads from an ESP-IDF or a PlatformIO build
directory ([builds](builds-technical.md#schema)): its flash files with their offsets, the partition
table's offset, the application image, the ELF and the chip.
[validation-firmware-technical.md](validation-firmware-technical.md) describes the builds this
repository makes.

## Interfaces

| Name | What |
|---|---|
| `Esp32Sim(dut, app_path, msg_queue, meta, profile, directory=None, skip=None, *, build_dir=None)` | The board, off. Attributes: `name = "esp32sim"`, `clock` (`"emulated-fifo-write"`, or `"wall"` with a real source on a route or a bridge on a network: the clock the runner's `hello` must name, a replayed recording must be on, and a tap's recording is on), `dut`, `profile` (the `BoardProfile`), `directory`, `app` (the `Build`), `console_output` (a `bytearray`), `console_lines` (a `ConsoleLines`), `log` (the `RunLog`), `process` (the `RunnerPopen`, `None` until power-on), `link` (the `BoardLink`, complete once `close` returns) |
| `Esp32Sim.power_on(utc=None)` | The first time, starts the runner; after `power_off`, switches the supply back on (no `utc`); `BoardOff` with the supply on |
| `Esp32Sim.power_off()`, `Esp32Sim.reset(kind="en")` | The supply off; a pulse of EN, or a warm reset with the kind's cause and hint. Both at the held clock's `now`, sent with the turn the link is held at; `BoardOff` when the board is not in the state they need, `RunEnded` once the run has ended |
| `Esp32Sim.flash()` | A `FlashSnapshot` of the runner's flash at the board's time now, or as the run left it; `BoardOff` before the first `power_on` |
| `Esp32Sim.nvs(namespaces, partition="nvs", *, merge=False)` | The test's keys in the named NVS partition: for the runner's start before the first `power_on`, into its flash while the supply is off after it; with `merge`, over the partition's values now; `BoardOff` with the supply on, `RunEnded` once the run has ended |
| `Esp32Sim.write_partition(name, data, *, offset=0)` | The test's bytes at `offset` within the named partition, the rest of it as it was: for the runner's start before the first `power_on`, after the build's files and the test's earlier writes; into its flash while the supply is off after it. `BoardOff` with the supply on, `RunEnded` once the run has ended |
| `Esp32Sim.powered`, `Esp32Sim.started` | Whether the supply is on, from `power_on` to `power_off`; whether `power_on` has started the runner |
| `Esp32Sim.boots`, `Esp32Sim.boot` | The chip's boots as `Boot`s, the first at 0 with cause 1 and one per `reset` the link has read, each with the `uptime_zero` of the link's last `uptime` for it; the last. `BoardOff` before the first `power_on` |
| `Esp32Sim.uptime_zero(boot)`, `Esp32Sim.next_boot(cause=None, *, uptime_zero=False)` | `Board`'s: a held `Boot`'s `uptime_zero` read again from `boots`; the next boot, with `uptime_zero=True` only once its `uptime_zero` is known |
| `Esp32Sim.wait(duration)`, `Esp32Sim.wait_until(condition, *, within)`, `Esp32Sim.wait_on_clock(condition, within, description)` | The test's waits, each a `Duration` of the board's time, logged as steps of the test |
| `Esp32Sim.sleeps`, `Esp32Sim.next_sleep()` | The chip's deep sleeps as `Sleep`s, one per `sleep` the link has read, by the boot that went to sleep; `Board`'s condition for the next one; `BoardOff` before the first `power_on` |
| `Esp32Sim.wait_for_wake(*, within)` | Runs the board to the chip's next boot, for at most `within`, and returns its `Boot`; `AssertionError` when that boot is not a wake from deep sleep, `NeverHappened` and `RunEnded` as `wait_until`'s, `BoardOff` before `power_on` and while the supply is off |
| `Esp32Sim.now`, `Esp32Sim.utc` | The board's time since the first power-on, a `Duration`, through every reset and while the board is off; the world's time, a `datetime` in UTC |
| `Esp32Sim.uart(role)` | The `Uart` of `uart.<role>` on the link, a `Gnss` for `gnss`; `BackendError` when the profile has no such route |
| `Esp32Sim.lines` | The `Lines` of the profile's `[lines.<role>]` sets on the link; `BackendError` when the profile has none |
| `Esp32Sim.sd_card` | The `SdCard` of the profile's slot; `BackendError` when the profile has none |
| `Esp32Sim.i2c(bus)` | The `I2cBus` of the profile's `[i2c.<bus>]`, on the link from construction; `BackendError` when the profile has no such bus, `the board profile {name} has no i2c.{bus}; its interfaces are ...`. `power_off` and `power_on` call each bus's `power_off(now)` and `power_on(now)`, and each `reset` of the link its `chip_reset(t, cause)`; `report` adds each bus with devices, `i2c.{bus}: SDA GPIO N, SCL GPIO N`, and its devices' lines, and `properties` its `properties()` under `i2c`, by the bus's name |
| `Esp32Sim._get_display()`, `Esp32Sim._display_image()` | `board.display`: the `Display` made at construction over `History(link.frames.__len__, _frame_at)`, after `_declared(Request("display", source="model"))`, which skips on every chip but the S3. `image()` is `_display_image()`: `refuse_board`; `BoardOff` before the first power-on, `board.display.image(): the board has not been on: power it on first`; `RunEnded` once the run is over; `BoardOff` with the supply off, `the board is off, and the panel with it: power it on first`; `LookupError` when `link.frames` is empty or its last frame's `t` is not after the latest reset, the link's last `reset` or the one the test asked for last, `_asked_reset`, which `reset()` and `_switch(True)` set to the board's time and their call, whichever is later: `the panel has had no complete frame since power-on`, `since boot N began, at T`, `since board.reset() at T` or `since board.power_on() at T`, read with the link held, so that neither list moves; then `HeldClock.read_display(<socket's directory>/lcd.bin)`, `RunEnded` when the run ended meanwhile, `BackendError` on the runner's `error`; then the file read and removed, `board.display.image()` into the `RunLog`, and a `DisplayImage` of the acknowledgement's size and digest, `BackendError` for bytes that are not two a pixel |
| `Esp32Sim.set_up()` | What the test gave that only a run uses: `the replay of uart.gnss` or `the model of uart.gnss` per route with a source, `the tap of uart.gnss` per tapped route, `the level of modem.ri` per line the test drove, `a card in sd_card`, `the devices on i2c.main` per bus with devices, `the access point of wifi`, `the station of wifi`, `the devices on the Bluetooth air`, `the tap of console`, `the tap of bluetooth`, `the NVS partition 'nvs'` |
| `Esp32Sim.tap_console(path)` | The console `Tap`; before power-on only, shares file collision checks with UARTs and the SD card |
| `Esp32Sim.close()` | Ends the run and writes the taps; raises `BackendError` for a tap that cannot be written, a failing exit code, a killed runner or a link error |
| `Esp32Sim.report(run=False)`, `Esp32Sim.properties()` | The `esp32sim link` report section, with the run on the board's clock when `run`; the `esp32sim_link` user property's data |
| `BackendError` | What keeps the backend from starting, or a failing end |
| `HeldClock(step=STEP_NS)` | `esp32tl/backends/clock.py`: the link's `Hold`, `turn(now)`, `answered(ack)`; `stop()`, `end(reason, at=None)`, `fail(error)`, which the test's next wait raises at the next turn; `interrupt(error)`, `interrupted()` and `drop_interrupt()` ([unexpected resets](#unexpected-resets)); the test's `now`, `wait(ns)`, `wait_until(condition, within_ns, description)`, `wait_for_event(condition, within_ns, description, latency_ns)`, `dump_flash()`, which returns the runner's `FlashDumpAck`, or `None` once the run has ended, `write_flash(offset, path)`, which returns its `FlashWriteAck`, or `None` once the run has ended, and `check(step)`, which raises `RunEnded` (`the run ended {when} before {step}: {reason}`) once the run has ended. `_settle` and `_ask` refuse a call from a handler with `refuse_wait("the board's clock")` |
| `nanoseconds(value, what)`, `seconds(ns)` | `esp32tl/backends/clock.py`: a `Duration` of the board's time to nanoseconds, checked; nanoseconds shown as `12.5 s`, as `str(Duration(ns))` |
| `listen()` | The listening socket and its path, or `BackendError` |
| `runner_path()`, `rom_path(chip="esp32", app=None)` | The runner and the ROM ELF of `rom_key(chip, app)`, or `BackendError`; `esp32tl has no ROM for {chip}; the chips are esp32, esp32s3, esp32c3, esp32c6, esp32p4, esp32p4-rev0, esp32s31` for a key `runtime.ROMS` does not have |
| `rom_key(chip, app=None)` | The key of `runtime.ROMS` for `app` on `chip`: `runtime.P4_REV0` for an `esp32p4` build that `build.p4_rev3` says is not for rev ≥ 3, `chip` otherwise; a `BuildError` reading the headers becomes `BackendError` |
| `CHIP_GAPS` | What esp32sim does not model on a chip, by request: chip, then the interface's `<kind>`, then the reason the test is skipped with; the chips' titles come from `boards.CHIPS`, and every chip there has an entry, `esp32` with `display` alone: `_GAPS`, which names each chip, with `display` (`NO_DISPLAY`) added to every one but `esp32s3` (`test_every_chip_has_its_esp32sim_gaps_decided`) |
| `load_app(app_path, *, build_dir=None, backend="esp32sim", chip="esp32")` | The checked `Build` of the selected directory (default `<app_path>/build`) for `chip`, the board profile's, from `esp32tl.build.load`, its `BuildError` raised as `BackendError`; `backend` chooses target/encryption error wording |
| `profile_uart(profile, interface, *, clock, directory, asked=..., log=None, files=None)` | The `Uart` on the route the profile gives `interface` (`uart.gnss`), at its pins and baud; `BackendError` when the profile has no such route. The [`esp32tl` command](cli-user.md) makes its UARTs with it |
| `route_wire(profile, interface)` | The `Wire` of that route, or the same `BackendError`; `Esp32Sim` makes its `Uart`s and its `Gnss` on it |
| `RUNNER_FLASH_MB` | `(1, 2, 4, 8, 16)`: the flash sizes, in MB, the runner's `--flash-mb` takes |
| `runner_flash_mb(profile, app)` | The flash the runner gives the chip, in MB: `profile.flash_mb`, else the largest size the build's image headers give, else `None`; `BackendError` for a `flash_mb` outside `RUNNER_FLASH_MB`, a header that gives more than 16, whatever the profile, or a header that gives more than `flash_mb`. The constructor and the [`esp32tl` command](cli-user.md) call it before anything starts |
| `runner_command(runner, rom, app, max_seconds, link, *, held=False, flash_mb=None, psram_mb=None, sd_card=None, i2c=(), extra_flash=(), wifi=None, bluetooth=None, realtime=False, flash_out=None, console="uart0", parent_fd=None)` | The runner's argument list; with `flash_mb`, `--flash-mb` of that size; with `psram_mb`, `--psram-mb` of that size; with an `SdCard` holding a card, the runner's card on its pins; with `I2cBus`es, an `--i2c-device` per device declared on them; with a `Wifi` holding an access point, `--wifi` and `--wifi-nearby`; with a `Bluetooth` the test used, `--bt` and the application's ELF; with one it did not use, `--no-bt` and the ELF, on a chip esp32sim models Bluetooth on and for a build whose ELF is a file; with `realtime`, `--realtime`; with `flash_out`, `--flash-out`; with `console="usb-serial-jtag"`, `--console-port usb`; with `parent_fd`, `--parent-fd`, last |
| `Esp32Sim.wifi` | The chip's `Wifi`, on the link from construction |
| `Esp32Sim.bluetooth` | The chip's `Bluetooth`, on the link from construction; the first look asks `_asked` for `Request("bluetooth", source="model")`, which refuses after power-on, then checks `app.elf`, then calls `Bluetooth.use()`, which asks again |
| `RunnerPopen(msg_queue, cmd, meta, pass_fds=())` | `DuplicateStdoutPopen`, given `pass_fds` for the runner's `--parent-fd`, with `LogForwarder` as its forwarder, whose `close` waits up to `EXIT_SECONDS` for it to be ready, sends it `SIGTERM` and waits up to `EXIT_SECONDS` for it to end, and that closes its log when the start fails |
| `LogForwarder(msg_queue, logfile)` | In `esp32tl/backends/log_forwarder.py`, as `end_manager` is. A `spawn` process, daemon, running `_forward_log`: puts what the runner adds to `logfile` on `msg_queue`, sleeping `LOG_POLL_SECONDS` when there is nothing new; after `SIGTERM`, within `LOG_POLL_SECONDS`, it reads the file once more, puts what it finds and ends; it ends at once when `put` fails. `ready`, a `spawn` event, is set once its `SIGTERM` handler is in place. When its parent is no longer the process that made it, at a read that finds nothing new, it reads once more, puts what it finds, calls `end_manager(msg_queue)` and ends |
| `end_manager(msg_queue)` | Asks the server process of the `multiprocessing` manager `msg_queue` is a proxy of to shut down, through the address and key in the proxy's `_token` and `_authkey`, with `multiprocessing.managers.dispatch(connection, None, "shutdown")`, as `BaseManager.shutdown` does; does nothing for a queue that is no proxy, or a server that does not answer |
| `refuse(reason)` | Raises `SourceError(reason)`: `Esp32Sim`'s `skip` outside pytest |
| `ended_while_waiting(error)` | Whether `error`'s chain holds a `RunEnded` |
| `last_output(log)` | The end of the runner's log, whole lines without colour codes |

## Configuration

| Name | Value | Used by |
|---|---|---|
| `ESP32TL_RUNNER` | Path of the runner; unset or empty: checkout release build, otherwise verified user cache | `runner_path()`; executable with matching version and esp32sim revision |
| `ESP32TL_ROM` | Path of the classic ESP32's ROM ELF; unset or empty: checkout ROM, otherwise verified user cache | `rom_path()`; pinned checksum required |
| `ESP32TL_ROM_ESP32S3`, `ESP32TL_ROM_ESP32C3`, `ESP32TL_ROM_ESP32C6`, `ESP32TL_ROM_ESP32P4`, `ESP32TL_ROM_ESP32P4_REV0`, `ESP32TL_ROM_ESP32S31` | The same for the chip in its name; `…_ESP32P4_REV0` is the P4's rev < 3 ROM (`runtime.rom_variable`) | `rom_path(chip)`; the chip's pinned checksum required |
| `ROOT` | `Path(__file__).resolve().parents[2]`: the checkout with an editable install, `site-packages` when installed from a wheel | the two defaults |
| `ROM_RELEASE` | `runtime.ROM_RELEASE`, `"20260528"`, the esp-rom-elfs release `scripts/fetch-rom-elf` pins | `rom_path()` |
| `HELD_MAX_SECONDS` | `86400`, emulated seconds, passed as `--max-seconds` | `Esp32Sim.power_on` |
| `MAX_SECONDS` | `300`, emulated seconds: the default `--max-seconds` of the `esp32tl` command, whose clock runs free | `esp32tl/cli.py` |
| `POWER_ON_UTC` | `esp32tl.net.ntp.DEFAULT_UTC`, `datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)`: the world's time at power-on unless the test gives one | `Esp32Sim.power_on` |
| `STEP_NS` | `100_000_000`, 100 emulated milliseconds: the longest step of `wait_until` | `HeldClock` |
| `WAKE_LATENCY_NS` | `1_000_000`, 1 emulated millisecond: how soon after the chip's reset `wait_for_wake` takes a turn | `Esp32Sim.wait_for_wake` |
| `LAST_OUTPUT_BYTES` | `2048` | `last_output` |
| `LOG_POLL_SECONDS` | `0.02`, in `esp32tl/backends/log_forwarder.py`, wall seconds: how long `LogForwarder` sleeps when the runner's log has nothing new, and so how long after `SIGTERM` it may still take | `LogForwarder` |
| `NO_BT_END` | `"bt_controller"`: the runner's `stats` `end` when the firmware called `esp_bt_controller_init` under `--no-bt` (protocol §9) | `Esp32Sim._runner_reason` |
| `no_bluetooth(at)` | The reason a run under `--no-bt` ended at `at` ns, which names `board.bluetooth`, the `bt` fixture and `board.bluetooth.use()` | `Esp32Sim._runner_reason` |
| `BT_FAILED_END` | `"bt_controller_failed"`: the runner's `stats` `end` when esp32sim could not start the firmware's Bluetooth controller under `--bt`, with esp32sim's line as `detail` (protocol §9) | `Esp32Sim._runner_reason` |
| `bluetooth_failed(at, line)` | The reason a run under `--bt` ended at `at` ns for esp32sim's `line`, which quotes the line and says the failure is esp32sim's | `Esp32Sim._runner_reason` |
| `EXIT_SECONDS` | `5`, wall seconds: for the runner's exit after `stop` at teardown, for its `hello`, then for its exit after `SIGTERM`, for each join of the link thread, and for the log's forwarder to be ready and to end | `close`, `_mark_end_of_run`, `_close_link`, `RunnerPopen.close` |
| `SUN_PATH_MAX` | `104`, the longest Unix socket path on macOS with its NUL | `listen`, on Linux too; the plugin's `manager_socket_error` |
| `LINUX_SUN_PATH_MAX` | `108`, the same on Linux | The plugin's `manager_socket_error` |

The backend always passes `--rom`: the runner's own lookup prefers the newest release under
`~/.espressif` instead of the pinned one. `--peer-timeout 0` lets the runner wait in a held turn
for as long as the test body runs. A runner left behind by a harness that died reads end of file on
`--parent-fd` and exits with code 4 (protocol §9, [below](#what-a-killed-session-leaves)), so
`HELD_MAX_SECONDS` is there only because the flag is required. The comment on `MAX_SECONDS` records
that hello_world runs 12 emulated seconds in 0.3 s of wall time on an M2 Pro, and that an image that
never idles runs slower.

## Failure modes

`BackendError` messages, prefixed `esp32sim: ` by the `board` fixture when they come at setup or
teardown. The build, its flash size, the runner and the ROM ELF are checked at setup, in the order below, so only
the first problem shows; the socket and the start come at `power_on()`, in the test body, where the
`BackendError` fails the test with its own traceback:

| Message | Raised by | Cause |
|---|---|---|
| `the board profile {name} has no {interface}; its interfaces are {interfaces}` | `Esp32Sim.uart` | The `gnss` fixture on a route the profile does not have; `{interfaces}` is `BoardProfile.interfaces`, comma-separated |
| `the board profile {name} has no lines; its interfaces are {interfaces}` | `Esp32Sim.lines` | The `lines` fixture on a profile without `[lines.<role>]` sets |
| `bluetooth: {build} holds no ELF of the application, whose symbols the runner's --bt needs` | `Esp32Sim.bluetooth` | `Build.elf` is `None` or not a file: no `.elf` in an ESP-IDF build directory, no `firmware.elf` in a PlatformIO one |
| The messages of `esp32tl.build.load`, as `{build} holds no ESP-IDF or PlatformIO build: no flasher_args.json and no firmware.bin` and `{build} is built for {chip}; esp32sim runs the classic esp32` | `load_app` | The selected directory holds no build esp32sim runs ([builds](builds-technical.md#failure-modes)) |
| `{file}: the image header of the {what} gives {N} MB of flash, more than the {M} MB of board profile '{name}' (flash_mb = {M}): the application would stop at start-up; set flash_mb = {N} in the profile, or build for {M} MB of flash` | `runner_flash_mb` | The bootloader's or the application's header gives more flash than the profile's `flash_mb`; `{what}` is `bootloader at 0x1000` on the classic ESP32, `bootloader at 0x0` on the others, or `application image`, and `{file}` the file that holds it. Run anyway, the application stops at start-up with `E (…) spi_flash: Detected size(4096k) smaller than the size in the binary image header(8192k). Probe failed.` and `assert failed: __esp_system_init_fn_init_flash startup_funcs.c:118 (flash_ret == ESP_OK)`, and the chip reboots until the test's timeout |
| `{file}: the image header of the {what} gives {N} MB of flash, more than the runner's largest, 16 MB: build for 16 MB of flash or less` | `runner_flash_mb` | A header gives 32, 64 or 128 MB, with or without `flash_mb` in the profile: checked before the profile's size, so the message never asks for a `flash_mb` the runner does not have |
| `board profile '{name}' has flash_mb = {N}; the runner's flash is 1, 2, 4, 8 or 16 MB: set one of these in the profile` | `runner_flash_mb` | The profile's `flash_mb` is not in `RUNNER_FLASH_MB` |
| `cannot read the image headers of {build}: {error.strerror}` | `runner_flash_mb`, from `build.header_flash` | A flash file or the application image cannot be read |
| `no runner at {path}: run make setup in a checkout, or esp32tl runtime prepare` | `runner_path` | `ESP32TL_RUNNER` names no file; one it cannot run fails `runtime.identity` instead |
| `no runner at {path}: run make build-runner in {ROOT}` | `runner_path` | No `ESP32TL_RUNNER`, and the checkout beside the package has not built `runner/target/release/esp32tl-runner`; `prepare` would refuse its install as unreleased |
| `no rom at {path}: run make setup in a checkout, or esp32tl runtime prepare` | `rom_path` | The chip's ROM variable names no file |
| `no rom at {path}: run make rom-elf in {ROOT}` | `rom_path` | No ROM variable, and the checkout beside the package has not fetched `.cache/esp-rom-elfs/20260528/<rom>` |
| `unreleased esp32tl: installed from {source}, not from release v{version}, ...` | `runner_path`, from `runtime.cached_file` | No `ESP32TL_RUNNER` and no checkout beside the package, and pip installed esp32tl from a git commit other than the release's tag, or from a source directory (`runtime.unreleased`), so the prepared release's runner is not taken ([an unreleased commit](runtime-user.md#test-an-unreleased-commit)) |
| `runtime missing`, `invalid runtime manifest …` or `invalid checksum or missing file: {path}`, then `; set {variable} to the {rom} make rom-elf puts in a checkout's .cache/esp-rom-elfs/20260528/: esp32tl runtime prepare installs nothing for an unreleased esp32tl` | `rom_path`, from `runtime.cached_file` | No `ESP32TL_ROM` or `ESP32TL_ROM_<CHIP>` and no checkout, esp32tl is unreleased, and the cache lacks the ROM or its manifest does not match; `{variable}` is `runtime.rom_variable(chip)` |
| `cannot listen on {path}: {error.strerror}` | `listen`, from `Esp32Sim.power_on` | The socket cannot be bound |
| `cannot start {command[0]}: {error.strerror}` | `Esp32Sim.power_on` | `OSError` from the start, for example `Exec format error` |
| `the runner exited with code {code}; its output is in {self.dut.logfile}` | `Esp32Sim.close` | Exit code not 0; error at teardown, unless the call already failed on `RunEnded` |
| `the firmware started its Bluetooth controller (esp_bt_controller_init) by {time}, and the test gave the board no Bluetooth: look at board.bluetooth (or take the bt fixture) before board.power_on(); board.bluetooth.use() gives the firmware the harness's controller with no device on the air` | `no_bluetooth`, through `Esp32Sim._runner_reason`, in `RunEnded` and before `the runner exited with code 5` at teardown | The runner's `stats` say `end: bt_controller`: under `--no-bt` the firmware called `esp_bt_controller_init`; `{time}` is `stats.t` |
| `esp32sim could not start the firmware's Bluetooth controller by {time}: {line}; the failure is esp32sim's, which stands in for the chip's controller, so the run ended rather than let the firmware go on without one` | `bluetooth_failed`, through `Esp32Sim._runner_reason`, in `RunEnded` and before `the runner exited with code 6` at teardown | The runner's `stats` say `end: bt_controller_failed`: under `--bt` esp32sim noted that it could not start the controller; `{line}` is the stats' `detail`, `{time}` is `stats.t` |
| `the runner did not exit within {EXIT_SECONDS} s of SIGTERM, and was killed; its output is in {self.dut.logfile}` | `Esp32Sim.close` | No exit within `EXIT_SECONDS` of the signal |
| `the link failed: {link.error}; its output is in {self.dut.logfile}` | `Esp32Sim.close` | `BoardLink` found the run wrong; after an exit-code problem when there is one |
| `the tap of {interface} cannot be written: {error}; its output is in {self.dut.logfile}` | `Esp32Sim.close` | An `OSError` from writing the tap's recording, or a `RecordingError` from making it; first, before any other problem |

In the test body:

| Message | Exception | Cause |
|---|---|---|
| `the board is off; call board.power_on() first` | `BoardOff` | A wait, an expect, `now`, `utc`, `boots` or `power_off()` before the first `power_on()` |
| `the board is on already: call board.power_off() first` | `BoardOff` | `power_on()` with the supply on |
| `the board is off already: call board.power_on() to switch it on` | `BoardOff` | `power_off()` with the supply off |
| `the board is off: board.reset() resets a board that is on` | `BoardOff` | `reset()` before power-on or with the supply off |
| `board.reset: kind is 'en', 'panic', 'task_wdt', 'int_wdt', 'rtc_wdt' or 'brownout', not 'sw'` | `ValueError` | `reset(kind=...)` with a kind outside `RESET_KINDS`, before anything is checked or sent |
| `board.nvs: the board is on: call board.power_off() first, and write the flash while it is off` | `BoardOff` | `nvs()` with the supply on, also once the run has ended with it on, as `reset()` and `power_off()` check the supply first |
| `board.nvs: the runner cannot write the flash: {error}` | `BackendError` | The runner's `flash_write_ack` says why it wrote nothing |
| `board.nvs: the runner cannot dump the flash to merge over it: {error}` | `BackendError` | With `merge` between boots, the runner's `flash_dump_ack` says why it wrote no flash file |
| `board.write_partition: the board is on: call board.power_off() first, and write the flash while it is off` | `BoardOff` | `write_partition()` with the supply on |
| `board.write_partition: the runner cannot write the flash: {error}` | `BackendError` | The runner's `flash_write_ack` says why it wrote nothing |
| `power_on: utc is {utc!r}, not a datetime with a timezone` | `TypeError`, `ValueError` | Not a `datetime`; a naive `datetime` |
| `power_on: utc is the world's time at the first power-on; it has run on since, and the board's clock with it` | `ValueError` | A `utc` given to a `power_on()` after `power_off()` |
| `{interface}: the board is on already: give an interface its source before board.power_on()` | `SourceError` | A source after power-on, `the board has been on` once the supply is off; not a card, which goes in and out once the run has started |
| `{interface}: the board is on already: tap a route before board.power_on()` | `SourceError` | A tap after power-on; `the board has been on` once the supply is off |
| the message of `capabilities.check`, as `no backend takes a 'replay' source on uart.gnss; the sources there are model` or `no backend can tap uart.gnss` | `SourceError` | A source or a tap no backend declares |
| `esp32sim: {reason}`, as `esp32sim: uart.gnss takes no replay source on this backend, only model` or `esp32sim: uart.gnss cannot be tapped on this backend` | the `skip` given: pytest's skip under the plugin | A source or a tap this backend does not declare |
| `{what} takes a Duration, as seconds({value!r}), not {value!r}` (`as seconds(5)` for what is not a number), `{what} takes a Duration of 0 or more, not {duration}` | `TypeError`, `ValueError` | A duration that is not a `Duration`, or is below 0 |
| `{description} did not happen within {within}: waited from {start} to {end} of the board's time`, or `{description} did not happen within {within}: {why}; waited from …` when the condition's `waiting` returns `why` | `NeverHappened` | `wait_until`'s deadline, and `wait_for_wake`'s, with `a wake from deep sleep` |
| `board.wait_for_wake: boot {number} at {at} is {reason} (reset cause {cause}), not a wake from deep sleep (DEEPSLEEP_RESET)` | `AssertionError` | The chip booted again through another reset: `esp_restart()`, a watchdog |
| `{call}: called from {name}: a {handler\|policy} must not wait`, as `board.wait_until: called from the broker's on_publish handler for 'dev/+/req': a handler must not wait` | `RuntimeError` | `wait`, `wait_until`, `wait_for_wake` or `wait_on_clock`, or `console.expect`/`expect_exact`, from inside a handler or a policy of the test's, which the link's thread runs |
| `{call}: called from {name}: a {handler\|policy} must not call the board`, as `board.flash: called from the broker's on_publish handler for 'dev/+/req': a handler must not call the board` | `RuntimeError` | `flash`, `nvs`, `write_partition`, `reset`, `power_on` or `power_off` from inside a handler or a policy of the test's |
| `the board is off: board.wait_for_wake() waits for a board that is on` | `BoardOff` | `wait_for_wake` after `power_off()` |
| `the run ended {when} while the test waited {what}: {reason}` | `RunEnded` | The run ended during, or before, a wait. `{when}` is `at {time}` from the runner's `stats`, `after the turn at {time}` without them, the last held turn being only a bound, or `before its first turn`. `{what}` is `until {time}` for `wait`, `for {description}` for `wait_until`, `for a wake from deep sleep` for `wait_for_wake`; `{reason}` is `[the link failed: {error}; ][{no_bluetooth}; ][{bluetooth_failed}; ]the runner exited with code {code}; its last output:` and the tail |

Times in these messages are `seconds(ns)`: seconds without trailing zeros, `1.5 s`, `0 s`.
Anything else `IdfApp` raises for an ESP-IDF build, a `flasher_args.json` that is not JSON or has
no `flash_files` for instance, is not a `BackendError` and fails the setup with its own traceback.

`load_app(app_path, build_dir=build_dir, backend="esp32sim")` is also used by serial with
`backend="serial"`: its target and encryption errors name that backend. The default retains the
runner-specific messages above. `Esp32Sim.app_sha256` is that hash, `None` when the build has
none, for the report's `build:` line, a tap's header and
[the card cache](pytest-plugin-technical.md#the-card-cache). `Esp32Sim.__init__` takes it once
`load_app` returns, and the first `power_on` takes it again just before it starts the runner,
which reads the image then; the property returns the value held, without reading the file.
`app_image_sha256(app)` in `esp32tl/tap.py` hashes `Build.app_image` for both backends; a build
without one returns `None`, and read failures raise `OSError` (tap writing catches those).

## What a killed session leaves

pytest killed without its teardown (`SIGKILL`, an out-of-memory kill, a CI job cancelled after its
grace period, a crashed xdist worker) runs no `Esp32Sim.close` and no fixture's teardown. What its
processes then do:

| Process | Started by | After pytest's death |
|---|---|---|
| `esp32tl-runner` | `Esp32Sim.power_on` | Reads end of file on `--parent-fd`, ends the run within a slice and exits 4, after `esp32tl-runner: end: the peer at socket:… is gone: end of file on --parent-fd: the process that started the runner has ended`, the last line of its `popen-*.log` |
| `LogForwarder` | `RunnerPopen` | Finds `os.getppid()` changed at its next empty read, within `LOG_POLL_SECONDS`, puts what is left, calls `end_manager` and exits 0 |
| `MessageQueueManager`'s server (`spawn`, or the platform's default start method) | pytest-embedded's session fixture `_mp_manager` (`pytest_embedded/plugin.py:728`), which shuts it down only at the end of the session | Shut down by `end_manager`; it watches nothing of its own (`multiprocessing.managers.Server.serve_forever` waits on its stop event), so without a forwarder to ask it would stay for good |
| the dut's listener, `_listen` (`spawn`) | pytest-embedded's `_listener` fixture (`pytest_embedded/plugin.py:807`), a process `_listener_gn` makes (`pytest_embedded/dut_factory.py:109`) | Blocked in `msg_queue.get()`; once the manager is gone the call raises `EOFError` and the process ends with its traceback (`Process SpawnProcess-2:` … `EOFError`) |
| Python's `multiprocessing.resource_tracker` | the first `spawn` process of the session | Ends at end of file on its pipe, once every process holding its write end, the ones above, has ended, after it removes the session's `spawn` semaphores (pytest-embedded's `_stdout_lock`, the forwarder's `ready` among them) with `UserWarning: resource_tracker: There appear to be N leaked semaphore objects to clean up at shutdown` (6 in the run below) |

The listener's traceback and the tracker's warning go to the stderr they inherited from pytest: the
terminal with `-s`, and pytest's capture file, which nobody reads any more, otherwise.

On an M2 Pro (macOS 26, Python 3.14) all five were gone 0.16 wall seconds after `kill -9` of
pytest, in a test waiting `board.wait(seconds(3600))` on `console_repl` at its prompt; without
`--parent-fd` the runner ran on at 99 % of a core. Left on disk are the socket's directory,
`esp32tl-*` under the system's temporary directory with `link.sock` and `flash.bin`, which
`_close_link` would have removed, the test's pytest-embedded log directory, and pytest's own
temporary directories. A process the test started itself is the test's: it ends with pytest only if
it watches for that. A child pytest forks while a board is on holds a copy of the write end and
keeps the runner running for as long as it lives. A board whose run ends without a forwarder, one
with pytest-embedded's own (`REDIRECT_CLS` set back), leaves the manager and the listener for good.

## Tests

`tests/test_pytest_plugin.py::test_the_report_names_the_build_the_test_loaded` checks, with the
fake runner, that the `esp32sim link` section starts with the build the marker's `build_dir`
selected, absolute, and its image's hash, and that the `esp32sim_link` property's `build` says the
same, for an app whose own `build/` holds another build.

`tests/test_killed_session.py` checks the pieces without a runner: that `power_on` passes the
pipe's read end as `--parent-fd` and in `pass_fds`, and that a start that fails leaves neither end
open, nor does a failure before the start (`runner_command` raising), which also removes the
link's directory; that `_forward_log`, told a parent pid that is not its parent's, puts what is
left without a sleep and calls `end_manager` with its queue; that `end_manager` shuts down the
server process of a `BaseManager` from one of its proxies, and leaves a queue that is no proxy
alone. Then `test_a_killed_pytest_leaves_no_runner_forwarder_or_manager` runs a pytester session on
`console_repl` (`make firmware`) that powers the board on, waits for the prompt, writes the pids of
the runner, the forwarder, the manager, the listener and the resource tracker, and waits an emulated
hour; one wall second into the wait the outer test sends the inner pytest `SIGKILL`, and asserts
that every one of those processes is gone, by `ps` (a zombie counting as gone), within 5 wall
seconds, killing those left before it fails.

`tests/test_real_source.py` covers the run with a real source
([real-source-technical.md](real-source-technical.md#tests)), and `tests/test_http_request.py` a run
with a bridge: the wall clock in the runner's `hello`, and the refusal after power-on and after
power-off. `tests/test_pppos_client.py::test_a_bridge_refuses_a_replay_given_before_it` checks the
replay refusal, and `test_a_replay_given_after_a_bridge_takes_the_wall_clock_only` the replay after
it.
`tests/test_pytest_plugin.py::test_console_tap_preserves_emulated_output` checks the console
recording after passing and failing assertions, its path and byte count in the report and JUnit
property, and its `console.tap` step in the failure log.
`test_reference_recording_is_not_read_on_esp32sim` powers on with a nonexistent reference marker,
proving serial-only validation does not reach the simulator.

`tests/test_pytest_plugin.py`:

- `test_the_log_forwarder_s_module_loads_no_more_of_the_package` imports
  `esp32tl.backends.log_forwarder` in a fresh interpreter, and
  `test_the_log_forwarder_s_process_loads_no_more_of_the_package` starts a `LogForwarder` whose
  queue writes down `sys.modules`: of the package, each has loaded `esp32tl`, `esp32tl.backends` and
  the module only, and neither `bumble` nor `cryptography`.
- `test_runner_command_flashes_every_file_at_its_offset`: the exact command line for a fake build
  (`fake_build`), `--board socket:PATH` included.
  `test_runner_command_puts_a_card_in_the_slot_once_the_test_inserts_one`: `--sd-spi` alone for
  an empty slot, and `--sd-spi`, `--sd-rw` with the resolved path once a card is in.
  `test_runner_command_stalls_a_firmware_that_polls_only_where_there_is_a_slot`: `--sd-stall` after
  the slot's, and not without a slot.
  `test_runner_command_gives_the_chip_the_profile_s_psram`: `--psram-mb 4` for `psram_mb=4`, and
  no `--psram-mb` without it. `test_runner_command_puts_the_tests_access_point_on_the_air`: no
  `--wifi` without an access point, then `--wifi` and `--wifi-nearby` as `Wifi.runner_args()`
  gives them. `test_runner_command_forwards_the_guests_hci_once_the_test_uses_bluetooth`: `--no-bt`
  and the fake build's `app.elf` for a `Bluetooth` the test has not used, then `--bt` and the same
  ELF, without `--no-bt`.
  `test_runner_command_gives_no_bluetooth_where_esp32sim_has_none_or_the_build_no_elf`: no
  `--no-bt` for builds of `esp32p4` and `esp32s31`, nor for one without its ELF.
  `test_a_run_the_firmware_s_bluetooth_controller_ended_says_what_to_do`: the text of
  `no_bluetooth`.
  `test_the_end_of_a_bluetooth_controller_esp32sim_cannot_start_names_its_line_and_time`: the
  text of `bluetooth_failed`.
  `test_a_bluetooth_controller_esp32sim_cannot_start_fails_the_test_quoting_its_line`: a fake
  runner (`FAKE_LINK=bt_failed`) that ends the run with `end: bt_controller_failed` and exit code
  6 fails the test's wait with `RunEnded` quoting esp32sim's line and the time, and esp32sim's
  `[ble]` line in the runner's last output. No emulator test makes esp32sim fail to start a
  controller: no validation image does, now that the hooks follow the app the bootloader started
  (#347), and making one would mean an app of another build that the run gives the application's
  hooks on purpose; the runner's tests cover `forward_bt` keeping the lines on each of the four
  chips, and the run loop's end. In
  `tests/test_bt_spp_initiator.py`, `test_the_firmware_finds_pairs_with_and_streams_to_the_peer`
  also finds esp32sim's mode-2 note in the runner's output, which the runner prints for esp32sim.
  Also there,
  `test_a_test_that_gives_the_board_no_bluetooth_fails_naming_board_bluetooth` runs the issue's
  test of `bt_spp_initiator` without `board.bluetooth`: it fails with `RunEnded` naming
  `board.bluetooth` and code 5, after one boot. In `tests/test_chips.py`,
  `test_without_bt_the_controller_s_start_ends_the_run_naming_board_bluetooth` does the same with
  `gatt_server` on the ESP32-S3, the ESP32-C3 and the ESP32-C6, where the stub returns through the
  LX7's and the RISC-V cores' own `return_from_stub`.
`tests/test_flash_size.py` covers the flash size:
`test_the_runner_gets_the_profile_s_flash_else_the_header_s` the size `runner_flash_mb` returns and
the `--flash-mb` before `--psram-mb`, `test_without_a_size_the_command_has_no_flash_mb` the pair
left out, `test_a_profile_size_the_runner_does_not_have_is_refused`,
`test_a_header_that_gives_more_than_the_profile_is_refused` and
`test_a_header_that_gives_more_than_the_runner_has_is_refused` the three refusals word for word;
`test_the_backend_refuses_at_setup_and_passes_the_size_at_power_on` the refusal in the constructor
and `--flash-mb 8` at power-on. `test_an_8_mb_build_boots_on_8_and_16_mb_and_is_refused_on_4` runs
`hello_world_8mb` on each of the four chips through the plugin: it boots on profiles with
`flash_mb` 8 and 16, `board.flash()` holds 8 MiB and 16 MiB, and the board fixture refuses it on
4 with the message.

- `test_load_app_refuses_what_the_runner_cannot_run`: the four `load_app` messages of an ESP-IDF
  build; `tests/test_platformio_build.py` those of a PlatformIO one ([builds](builds-technical.md#tests)).
- `test_load_app_takes_a_build_for_the_board_s_chip`: an `esp32s3` build on `chip="esp32s3"`, its
  `--chip esp32s3` in `runner_command`, and a classic build refused there.
  `test_an_sd_card_on_a_chip_without_spi_pins_skips_the_test`: a skip of `CHIP_GAPS`, the P4's
  `sd_card`, with its message. `test_the_serial_backend_refuses_a_board_with_another_chip`.
- `tests/test_runtime.py`, `test_each_chip_has_its_rom_in_the_cache_and_its_own_override`: every
  chip's ROM in a cache, `ESP32TL_ROM_ESP32S3`, and a chip without a ROM.
- `tests/test_chips.py`: the chips' validation images through the whole backend
  ([testing guide](../guides/testing.md#what-each-test-file-needs)).
- `test_runner_and_rom_paths_name_what_is_missing`: both messages, a runner that is not
  executable, and the environment variables taking effect.
- `test_rom_is_the_one_make_setup_fetches`: `ROM_RELEASE` equals `RELEASE=` in
  `scripts/fetch-rom-elf`, and every ELF and SHA-256 of `runtime.ROMS` is a line of its `ROMS`.
- With a shell script as the runner (`FAKE_RUNNER`, through `ESP32TL_RUNNER`), which exits without
  connecting: `test_a_wait_fails_at_once_when_the_runner_has_exited` (the `RunEnded` before the
  first turn, with the tail, within 120 s of an inner run that would otherwise wait for the
  plugin's 600 s), `test_a_runner_that_fails_to_start_is_reported_once` (exit 2),
  `test_the_runner_starts_at_power_on_on_the_test_s_clock`
  (`--max-seconds 86400 --console both --peer-timeout 0`),
  `test_the_board_runs_the_profile_the_test_chose_and_starts_no_runner_unpowered`,
  `test_a_runner_that_exits_with_an_error_fails_the_test` (exit 1 and `SIGKILL`, `-9`: the call
  passes, the teardown errors), `test_a_failure_of_another_kind_does_not_hide_the_runner_s_exit`,
  `test_the_board_s_clock_and_sources_go_in_order`,
  `test_a_source_or_a_tap_the_backend_cannot_give_skips_at_the_call`,
  `test_a_test_that_sets_up_a_source_and_never_powers_on_fails_at_teardown`,
  `test_a_test_that_taps_a_route_and_never_powers_on_fails_at_teardown` and
  `test_the_lines_fixture_needs_a_profile_with_lines_and_a_drive_needs_power_on`.
- `test_the_eof_tail_is_the_runner_s_last_whole_lines_without_colour`,
  `test_the_eof_tail_keeps_a_long_last_line` (no ending, `\n`, `\r\n`, and a log that cannot be
  read): `last_output`.
- `test_ended_while_waiting_stops_at_a_cycle`.
- `test_a_runner_that_cannot_start_leaves_no_log_open`: no `ResourceWarning` after an
  `Exec format error`.
- `test_hello_world_fails_on_an_image_that_prints_something_else`: the real runner on a copy of
  `firmware/hello_world/build` whose app image prints `Hello WORLD!`, so the test can fail. It
  fails when `make firmware` has not run.
- With a Python script that speaks the link protocol as the runner (`LINK_RUNNER`, through
  `link_runner`; `$FAKE_LINK` picks how it misbehaves):
  `test_the_backend_serves_the_link_and_ends_the_run_with_stop` (the report section and the
  JSON user property in `--junitxml`), `test_every_route_and_line_of_the_profile_is_on_the_link`
  (the LilyGO profile's `watch` and its `--psram-mb 4`, both of which the script asserts, with
  `$FAKE_WATCH` and `$FAKE_PSRAM`; its pull-down in the first turn is checked in
  `tests/test_lines.py` and `tests/test_gpio_echo.py`),
  `test_the_test_s_waits_move_the_board_s_clock` (`now`, `wait`, `wait_until`, `utc`),
  `test_a_tap_records_what_crossed_the_route_both_ways` (the tap's file, header and events, with
  `FAKE_LINK=tx`, and the routes in a passing test's report),
  `test_the_report_of_a_failing_test_shows_the_run_on_the_board_s_clock` (the run, line by line,
  and the routes in the user property),
  `test_a_tap_that_cannot_be_written_fails_the_test_at_teardown`,
  `test_a_mismatched_handshake_fails_the_test_with_both_sides_reasons` (exit 3, both reasons in
  the `RunEnded`), `test_a_link_the_harness_finds_wrong_fails_the_test_after_its_expects`,
  `test_a_link_error_ends_the_run_at_once_for_a_waiting_test`,
  `test_a_runner_that_ignores_stop_and_sigterm_is_killed_and_fails_the_test` (`EXIT_SECONDS` set
  to 0.5), `test_a_hung_run_is_ended_by_the_test_s_timeout` (`--timeout 2` on the test function
  alone, `timeout_func_only`, with the runner started and at its first turn in a fixture, and the
  teardown's `SIGTERM`, the inner run killed after 60 s),
  `test_a_link_left_open_after_the_runner_exits_is_shut_down` (a child holds the socket for 300 s;
  the child still there after the run, which is killed after 60 s, then the child killed),
  `test_a_test_that_ends_while_the_runner_loads_waits_for_its_hello` (it connects after 0.5 s and
  dies of `SIGTERM` until then) and
  `test_a_held_run_whose_runner_is_gone_releases_the_link` (exit 4 in a held turn, the inner run
  killed after 120 s).

`tests/test_clock.py` tests `HeldClock`, `nanoseconds` and `seconds` against a runner thread that
feeds `BoardLink`, and that honours a `wait`'s `latency` for the resets it sends:
`wait_for_event` through an hour without events takes one turn, at the reset's latency, and only
its own waits carry the latency. `tests/test_hello_world.py`, `tests/test_nmea_reader.py` and
`tests/test_gpio_echo.py` run the real images on the real runner and ROM, `test_time_is_emulated`
with `board.now` after the tenth fix, `gpio_echo` with the LilyGO profile's pulled RI.
`tests/test_gnss_fixture.py` runs `nmea_reader` with a replay, and the ordering errors above
([replay-technical.md](replay-technical.md#tests)).
`tests/test_watch_resets.py` runs `Esp32Sim`'s `_reset`, `reset`, `_switch` and waits on the
runner thread of `test_clock.Run`, answering each `chip_reset` and `power` with a `reset` at its
time and reporting a `sleep` before a wake: an unexpected reset raises at the first turn after it
without the condition asked there, the test's resets of every kind, a power cycle and a wake after
a reported sleep do not, `allow` by either name, the console's 30 lines of the boot that ended, the
untouched cursor and `next_*` conditions, and the teardown's error; with a stand-in backend under
pytester, `esp32tl_watch_resets` and the teardown. `tests/test_chip_resets.py` runs `_reset` with a
model on a UART, alone and on the emulator, where the model is told of each of `board.boots` after
the first ([models](models-technical.md#tests)). `tests/test_reset_reasons.py` watches
`firmware/reset_reasons` on the emulator: its `esp_restart()`, then its `abort()` with the restart
allowed, and the whole run through the deep-sleep wake with every reset of its own allowed.

`tests/test_power.py` runs `firmware/persistence` through `esp_restart` and `board.reset()` without
a card, through `board.reset()` with one, and through a power cycle with one: the reset causes, NVS,
RTC and RAM counts and the card's lines the firmware prints, `boots`, `now` across the power-off,
every `BoardOff` and the `utc` refusal, `utc_at` under a given `utc`, ahead of `now`, across a
power-off and its refusals, and that the build's flash files are unchanged.
`tests/test_timer_wake.py` runs `firmware/timer_wake` through its two sleeps with
`board.wait_for_wake`, on the classic ESP32, the S3, the C3 and the C6 (`on_chip`, one class per
chip on its devkit profile): the boot it returns, the board's time at most 1 ms after it, at most
two turns of the link per sleep, `NeverHappened` once the firmware sleeps no more, the `BoardOff`
and `TypeError` refusals; and `hello_world`, whose `esp_restart()` gives the `AssertionError`.
`tests/test_deep_sleep.py` runs ESP-IDF's `system/deep_sleep` example through two of its 20 s
sleeps, each in at most two turns of the link. `examples/periodic_wake/tests/test_periodic_wake.py`
runs a day of 15-minute sleeps through `wait_for_wake` in under 60 s of wall time
([examples](examples-technical.md#periodic-wake-implementation)). `tests/test_flash_snapshot.py`
reads what the same firmware wrote, with `board.flash()`, after a reset, after a power-off and after
the end of the run.
`tests/test_modem_fixture.py::test_the_modem_keeps_its_power_through_a_reset_and_loses_it_with_the_board`,
`tests/test_nmea_reader_model.py::test_the_receiver_loses_its_power_with_the_board_and_keeps_its_fix`
and `tests/test_http_request.py::test_joins_again_after_a_reset_or_a_power_cycle` check what the
modem model, the receiver model and the station do across them.

`tests/test_boardlink.py` and `tests/test_link_protocol.py` test `BoardLink` and the codec without
a runner, `board_input`, `resets` and the line of `stats.sd_stall` among them;
`tests/test_runner_link.py` runs the real runner against a peer of its own, with the command line
from `runner_command`.

Not covered: that `_end_run` and `close` send `SIGTERM` once only is not asserted, because the
fake runner exits on the first; `listen()`'s fallback to `/tmp` and its `cannot listen` message
are not tested; the `cannot start` message is not checked through the fixture, only
`RunnerPopen`'s `OSError`; nor is a run that reaches `HELD_MAX_SECONDS`.

## See also

- [esp32sim backend](esp32sim-backend-user.md)
- [pytest plugin: how it works](pytest-plugin-technical.md)
- [Runner: how it works](runner-technical.md)
- [Plan section 3, architecture](../implementation-plan.md#3-architecture) and
  [M0](../implementation-plan.md#m0-bootstrap-console-only)
- [Link protocol](../protocol.md): what the backend's `BoardLink` and the runner speak


## Modem network reporting

The modem route receives the same lazy world-UTC callback as GNSS, so NTP uses the value supplied
at `board.power_on(utc=...)`, even when the network was selected earlier. With a selected network,
`report()` appends its full event transcript after AT history. `properties()` adds `network` to
`routes["uart.modem"]`, an `esp32tl_network: 1` transcript containing events and application
plaintext, as described in [network internals](network-technical.md). Raw UART taps still contain
PPP and TLS wire bytes. The route advertises `lossless=True`; its receive FIFO overflows fail
through `BoardLink` immediately.


`Esp32Sim` implements the public `Board` base. Its `lines`, `sd_card`, `wifi` and `bluetooth`
properties delegate to `_get_lines()`, `_get_sd_card()`, `_get_wifi()` and `_get_bluetooth()`; the
first two replace the former callable backend accessors. `set_up()` lists `the access point of wifi`
once the test has given one, and `the devices on the Bluetooth air` once the air holds a device
besides the firmware's controller, so that a test that gives one and never powers on fails teardown,
as for a source. `_switch(on)` calls `Bluetooth.supply(on)` after the UARTs' `supply`, and `reset()`
calls `Bluetooth.chip_reset(now)` before it sends `ChipReset`, so that no packet of the old host
goes out in the turn of the reset; `close()` closes the `Bluetooth`'s air in its `finally`, after
`_release`. The runner command, setup guard and reports read the slot's `image_path`. `close()`
stops and joins the runner before closing the SD slot in a `finally` block, so owned images are
removed on both successful and failed teardown. An uninserted built image is also cleaned; merely
building does not count as firmware setup for the no-power-on guard.

Console input is a `ConsoleInput` link interface with `Wire(None, rx, 115200)`, `rx` the chip's
`console_pin("rx")`, GPIO 3 on the classic ESP32. Its pending writes retain the test clock
timestamp until the next poll. UART0's RX pin is watched, its TX pin is not; output still arrives
only through `console`. The normal UART warning and report paths apply. With a profile whose
`console` is `usb-serial-jtag`, or on a chip whose `boards.Chip.uart_pins` is false (the ESP32-P4
and the ESP32-S31), `ConsoleInput` has no wire and `pinless=True`: `Interface.pinless_console` is
true, it watches no pin, and `BoardLink` sends its writes as `console_rx`, in chunks of at most
512 KiB, which the runner refuses unless it has `--console-port usb` or runs such a chip
([protocol 5.23](../protocol.md#523-console_rx-ext-usb-console)). The link's report then has the
line `console without pins: {n} bytes of console_rx lost with the board's supply off` from
`stats.console_rx_lost`.

## Virtual station networks

`Wifi.configuration` is present for either virtual radio role, and `Wifi._networks()` gives the
network of each role the test gave, two for a test with both. `_networks()` therefore discovers
station networks for clock selection and device-reset invalidation, and the report includes
`Wifi.report()` for them. The runner now emits the Wi-Fi lines from `StationLink::report()` at teardown: `[emu] wifi:`
and, in station mode, `[emu] wifi-sta:`. Previously it did not call that upstream report.
With both roles an `[emu] wifi-sta:` line also comes at each `wifi.station_off()`, for the station that
left, so a report can hold several. Both
still use stdout/stderr capture for live output and `dut.log`. After the runner and its waiter
have exited, the backend also reads diagnostics from the raw runner log and includes them
verbatim in the teardown report. Each diagnostic starts at the first `[emu] wifi` marker on its
line, even if the guest's final console fragment has no trailing newline. An unreadable log
leaves this optional diagnostic list empty without interrupting cleanup or tap recording. This keeps final radio diagnostics even
when asynchronous capture has not caught up; it does not depend on a fixed-size log tail.
`set_up()` lists `the access point of wifi` when `runner_args()` has `--wifi` and `the station of wifi`
when it has `--wifi-sta`, both when it has both.
