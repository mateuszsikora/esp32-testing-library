# esp32tl-runner

`esp32tl-runner` runs an unmodified image for the classic ESP32, the ESP32-S3, the ESP32-C3, the
ESP32-C6, the ESP32-P4 or the ESP32-S31 in the esp32sim emulator, on the emulated clock, and prints the guest's UART0 console on
stdout. [Chips](#chips) says what esp32sim models on each of them. With `--board`, it connects to a
peer, the harness or any program that speaks [the link protocol](../protocol.md), and wires the
chip's pins to it: the peer sees what the guest sends on its UARTs and the levels it drives on
the pins the peer watches, and sends bytes and levels back. With `--sd-spi`, an SD card slot sits
on four of the chip's pins, with or without `--board`, holding a card with the image file of
`--sd-rw`; with `--board` the peer can take the card out and put one in while the guest runs. With
`--wifi`, a Wi-Fi access point is on the air for the chip's station, and the network behind it is
the peer's. With `--bt`, the guest's Bluetooth controller is the peer's; with `--no-bt`, the guest
has none, and its call to start one ends the run.
The `esp32sim` backend of the pytest plugin starts it, with `--board socket:PATH` and itself as
the peer, for every test that uses `board` or `console`. This document is for running it by hand, to watch an image boot,
to drive it from a peer of your own, or to see why a run ended the way it did.

## Build it

`make setup` builds it, and `make build-runner` builds it alone
([development guide](../guides/development.md)). The binary is
`runner/target/release/esp32tl-runner`; `make build-runner RUNNER_PROFILE=dev` builds it without
fat LTO, quicker to link, into `runner/target/debug/esp32tl-runner`. The first build needs
network access to GitHub, where cargo fetches esp32sim.

## Run an image

Every file of the image's `flasher_args.json` goes in with `--flash-at`, at its offset. For the
`hello_world` validation image ([validation firmware](validation-firmware-user.md)), with the ROM
ELF that `make setup` fetches:

```sh
B=firmware/hello_world/build
runner/target/release/esp32tl-runner --chip esp32 \
  --rom .cache/esp-rom-elfs/20260528/esp32_rev300_rom.elf \
  --flash-at 0x1000=$B/bootloader/bootloader.bin \
  --flash-at 0x8000=$B/partition_table/partition-table.bin \
  --flash-at 0x10000=$B/hello_world.bin \
  --max-seconds 5
```

The same image built for the ESP32-S3 (`firmware/build.sh --chips hello_world@esp32s3`) has its
bootloader at 0x0, as on the ESP32-C3 and the ESP32-C6; the ESP32-P4's and the ESP32-S31's is at
0x2000, the classic ESP32's and the S2's at 0x1000:

```sh
B=firmware/hello_world/build-esp32s3
runner/target/release/esp32tl-runner --chip esp32s3 \
  --rom .cache/esp-rom-elfs/20260528/esp32s3_rev0_rom.elf \
  --flash-at 0x0=$B/bootloader/bootloader.bin \
  --flash-at 0x8000=$B/partition_table/partition-table.bin \
  --flash-at 0x10000=$B/hello_world.bin \
  --max-seconds 5
```

For the ESP32-P4, built for rev ≥ 3 as ESP-IDF builds by default, with the ROM of that revision:

```sh
B=firmware/hello_world/build-esp32p4
runner/target/release/esp32tl-runner --chip esp32p4 \
  --rom .cache/esp-rom-elfs/20260528/esp32p4_rev300_rom.elf \
  --flash-at 0x2000=$B/bootloader/bootloader.bin \
  --flash-at 0x8000=$B/partition_table/partition-table.bin \
  --flash-at 0x10000=$B/hello_world.bin \
  --max-seconds 5
```

`esp32tl-runner --help` (or `-h`) prints the usage on stderr and exits 0:

```text
usage: esp32tl-runner --chip CHIP --flash-at OFFSET=FILE... --max-seconds S [options]

  --chip CHIP           the chip: esp32 (the classic ESP32), esp32s3, esp32c3, esp32c6,
                        esp32p4 (rev < 3 or rev >= 3, as the images are built) or
                        esp32s31
  --flash-at OFFSET=FILE   write FILE into flash at OFFSET (hex, 0x optional); repeatable
  --max-seconds S       stop after S emulated seconds: the normal end of a run
  --rom F               the mask ROM ELF; default, as esp32sim's: $ESP32SIM_ROM_DIR,
                        then ~/.espressif/tools/esp-rom-elfs/*/ (newest release first,
                        not the pinned 20260528: whoever runs the tests passes --rom)
  --flash-mb N          flash size in MiB: 1, 2, 4, 8 or 16 (default 4)
  --psram-mb N          PSRAM size in MiB (default 0): 0 or 4 on the classic ESP32,
                        0, 2, 4 or 8 on the ESP32-S3, 0, 16 or 32 on the ESP32-P4,
                        0 or 16 on the ESP32-S31, 0 on the ESP32-C3 and ESP32-C6
  --board socket:PATH   connect to the peer on the Unix socket PATH (docs/protocol.md);
  --board tcp:HOST:PORT   or over TCP. Without --board the chip has nothing on its pins
  --peer-timeout S      how long, in wall seconds, a turn of the peer may take before the
                        run fails with exit code 4 (default 60; 0 waits for ever)
  --parent-fd N         the read end of a pipe, inherited as file descriptor N, whose write
                        end the process that started the runner holds: at its end of file
                        the run ends as with the peer gone (exit code 4); needs --board
  --console stdout|socket|both   where the console goes (default stdout); socket and both
                        need --board
  --console-port uart0|usb   which of the guest's outputs is the console (default uart0):
                        UART0, or the USB-Serial/JTAG controller of the ESP32-S3,
                        ESP32-C3, ESP32-C6, ESP32-P4 and ESP32-S31, whose input is the
                        peer's console_rx; so is UART0's on the ESP32-P4 and ESP32-S31,
                        whose UARTs have no pins in esp32sim
  --sd-spi sclk=N,mosi=N,miso=N,cs=N   an SD card slot on these GPIOs, in SPI mode; empty
                        unless --sd-rw puts a card in it, and the peer's sd_card can
                        put one in or take it out while the guest runs
  --sd-rw IMAGE         an SD card holding IMAGE, a whole number of 512 KiB units, in the
                        slot of --sd-spi from power-on; the guest's writes go into the file
  --sd-stall            a guest that polls the card while a delay of the peer's, or a read
                        it fails, keeps it from answering is stalled until it can: that
                        costs no instructions, and a loop that does other work between its
                        polls gets less of it done; not under --realtime; needs --sd-spi
                        and --board
  --wifi ssid=…,psk=…,chan=…,bssid=…   esp32sim's virtual access point, every key
                        optional; the network behind it is the peer's, over the
                        socket (eth_tx, eth_rx): needs --board
  --wifi-sta ssid=…[,psk=…][,mac=…]   a virtual station joining the guest's
                        access point, the peer the host behind it; needs --board. With --wifi
                        both are on the air: the network stays the access point's, and the
                        station is esp32sim's own host, which the peer switches (wifi_sta)
  --wifi-nearby ssid=…,chan=…,rssi=…,secure=0|1,bssid=…   a network around the
                        station that a scan lists and nothing can join; repeatable,
                        needs --wifi
  --realtime            pace the run to wall time, for a real device at the peer's end
                        of a route (docs/protocol.md, section 12): needs --board
  --flash-out PATH      write the whole flash to PATH when the peer's flash_dump asks for
                        it, and at the end of the run (docs/protocol.md, section 5.21)
  --bt ELF              the guest's Bluetooth controller is the peer's, over the socket
                        (hci_tx, hci_rx): esp32sim's VHCI hooks take their symbols from
                        ELF, the application's; needs --board; repeatable, the first the
                        application's: each ELF of another image the guest may boot, such
                        as an OTA update, and the hooks follow the app the bootloader
                        started, by the app_elf_sha256 of its esp_app_desc_t; a controller
                        esp32sim cannot start ends the run (end bt_controller_failed, exit
                        code 6)
  --no-bt ELF           the guest has no Bluetooth controller: its call to
                        esp_bt_controller_init, at that symbol of ELF, the application's,
                        ends the run (end bt_controller, exit code 5); needs --board,
                        exclusive with --bt
```

| Flag | Default | Accepts |
|---|---|---|
| `--chip` | none, required | `esp32`, `esp32s3`, `esp32c3`, `esp32c6`, `esp32p4` or `esp32s31`, in any case: `--chip esp32h2: not one of esp32, esp32s3, esp32c3, esp32c6, esp32p4, esp32s31` otherwise |
| `--flash-at OFFSET=FILE` | none, at least one required | `OFFSET` in hex, with or without a lowercase `0x`; `FILE` is everything after the first `=`. Repeatable; files are written in the order given |
| `--max-seconds S` | none, required | a finite number above 0; fractions are fine |
| `--rom F` | the lookup below | a path to the mask ROM ELF |
| `--flash-mb N` | `4` | `1`, `2`, `4`, `8` or `16` |
| `--psram-mb N` | `0` | `0`, or a size the chip takes: `4` on the classic ESP32; `2`, `4` or `8` on the ESP32-S3; `16` or `32` on the ESP32-P4; `16` on the ESP32-S31; none on the ESP32-C3 and ESP32-C6. Otherwise `--psram-mb: the ESP32-S3 supports only 0, 2, 4 or 8 MiB, got "3"`, naming the chip |
| `--board` | none: nothing on the chip's pins | `socket:PATH`, a Unix socket path that is not empty, or `tcp:HOST:PORT`, with a host that is not empty and a port from 0 to 65535 (`tcp:[::1]:7000` for IPv6) |
| `--peer-timeout S` | `60` | `0`, to wait for ever, or a positive number of seconds; fractions are fine. A value that rounds to 0 ns, or is too large for a Rust `Duration` (`1e20`), is a usage error |
| `--parent-fd N` | none: only the socket tells the runner its peer is gone | A file descriptor the runner inherits open, from 0: the read end of a pipe whose write end the process that started the runner holds ([below](#ended-with-the-process-that-started-it)). Only with `--board`: `--parent-fd ends a run with a peer when the process that started it is gone: it needs --board`; another value, `--parent-fd: expected a file descriptor, a number from 0, got "x"`; a descriptor that is not open, `--parent-fd 9: not an open file descriptor: Bad file descriptor (os error 9)`; one that is not a pipe, a file or `/dev/null`, `--parent-fd 5: not a pipe; the process that starts the runner keeps the write end of one` (exit 2, before the connection) |
| `--console` | `stdout` | `stdout`; `socket` and `both` only with `--board` |
| `--console-port` | `uart0` | `uart0`, or `usb` on the ESP32-S3, ESP32-C3, ESP32-C6, ESP32-P4 and ESP32-S31: the console is the chip's USB-Serial/JTAG controller ([below](#a-console-on-usb-serialjtag)). On the classic ESP32, `--console-port usb: esp32 has no USB-Serial/JTAG controller` (exit 2); another value, `--console-port: expected uart0 or usb, got "uart1"` |
| `--sd-rw IMAGE` | none: an empty slot | a path, valid UTF-8, to an image file of a whole number of 512 KiB units, from 512 KiB to 2 TiB; only with `--sd-spi` |
| `--sd-spi sclk=N,mosi=N,miso=N,cs=N` | none: no slot | the four pins in any order, each once, four different GPIOs of the chip ([Chips](#chips)); `sclk`, `mosi` and `cs` not input-only (34 to 39 on the classic ESP32) |
| `--sd-stall` | off: the guest polls through the peer's delays | Stalls a guest that polls a card the peer delays ([below](#a-guest-that-polls-a-delayed-card)). Only with `--sd-spi` and `--board`: `--sd-stall stalls a guest that polls a card the peer delays: it needs --sd-spi and --board` (exit 2) |
| `--wifi SPEC` | none: no access point | esp32sim's `key=value,...`, every key optional, an empty `SPEC` included: `ssid` (default `esp32sim`), `psk` (also `password` or `pass`; WPA2-PSK with it, open without), `chan` (also `channel` or `ch`; 1 to 14, default 6), `bssid` (default `02:53:49:4d:00:01`, not all zeros). `epoch` is refused. Only with `--board` |
| `--wifi-nearby SPEC` | none | esp32sim's `key=value,...`: `ssid` (1 to 32 bytes, required), `chan` (1 to 14, default 1), `rssi` in dBm (-128 to 127, default -60), `secure` (`0` or `1`, also `false`/`true` or `no`/`yes`; default `1`), `bssid` (default: one derived from the SSID, the same every run). Repeatable, at most 32, each on a BSSID of its own and not the access point's SSID or BSSID. Only with `--wifi` |
| `--realtime` | off: the guest runs as fast as it can | Paces the run to wall time. Only with `--board`: `--realtime paces a run for the peer's real device: it needs --board` |
| `--flash-out PATH` | none: the flash stays in the runner | A file to write the whole flash to, created or replaced; its directory must exist. With or without `--board` |
| `--bt ELF` | none: the guest has no Bluetooth controller | The application's ELF, from the same build as its image, with the controller's symbols in it (`esp_bt_controller_init` and the others of esp32sim's `--ble`). Repeatable: after the application's, the ELF of each other image the guest may boot, such as one an OTA update writes ([below](#an-app-from-another-build-an-ota-update)). Only with `--board`: `--bt makes the peer the guest's Bluetooth controller: it needs --board` |
| `--no-bt ELF` | none: the guest's call to `esp_bt_controller_init` runs ESP-IDF's own controller | The application's ELF, from the same build as its image ([below](#a-guest-with-no-bluetooth-controller)). Only with `--board`: `--no-bt ends the run for the peer when the guest starts its Bluetooth controller: it needs --board`; not with `--bt`: `--bt with --no-bt: the guest's controller is the peer's, or there is none`; on the ESP32-P4 and the ESP32-S31, `--no-bt: esp32p4 has no Bluetooth in esp32sim` |

A flag given twice keeps its last value, except `--flash-at` and `--wifi-nearby`, which add one
each time. Flags
take their value as the next argument: `--flash-mb=8` is an unknown argument.

### Where the ROM comes from

Without `--rom`, the runner looks for the chip's ROM ELF ([Chips](#chips)) in `$ESP32SIM_ROM_DIR`, then in
`~/.espressif/tools/esp-rom-elfs/*/`, the last directory in name order first, which for the dated
release directories is the newest. That is esp32sim's own lookup. It does not prefer release
`20260528`, the one the project pins and `make setup` puts in `.cache/esp-rom-elfs/20260528/`, and
it does not read `$IDF_TOOLS_PATH`. Pass `--rom` when the result has to match a test run: the
backend always does.

## Connect a peer

The peer listens first and the runner connects once, at start: bind the socket, then start the
runner with `--board socket:PATH`. Keep `PATH` short: `sun_path` holds 104 bytes on macOS and
108 on Linux. `--board tcp:HOST:PORT` is for a runner in a Linux container, where a Unix socket
does not cross Docker Desktop's file sharing on macOS.

What goes over the socket, and the rules the peer has to keep, are in
[the link protocol](../protocol.md): the handshake, the turns, the messages and how a run ends. In
short, the runner sends `hello`, the peer answers with its own `hello` and the pins it is wired to
(`watch`), and the runner sends `sync` with `t = 0` before the guest's first instruction. From
then on the peer answers each `sync` with its inputs and one `wait`; between its turns it only
reads.

The bytes the peer sends to a UART's RX pin reach its receive FIFO at the line's rate, as on the
chip: a byte that finds the 128-byte FIFO full is lost, and the UART raises its overflow interrupt
(`UART_RXFIFO_OVF_INT`, which ESP-IDF's driver reports as `UART_FIFO_OVF`); nothing brings it
later. The runner tells the peer with an `rxfifo_ovf` warning and counts it in `stats`
([protocol, 5.8](../protocol.md#58-warn-ext)), as it does a byte lost to a baud that is not the
UART's (`frm_err`).

### When the firmware reads the bytes

A firmware's driver takes the bytes from the FIFO when the chip's would. ESP-IDF's does so when a
threshold of them are there, 120 by default, or once the line has been idle for its receive timeout,
10 characters by default: a short line reaches `uart_read_bytes` about 10 characters after its last
byte, 10.4 ms at 9600 baud and 0.9 ms at 115200, as on a board. While bytes keep coming with no such
pause between them, it reads them 120 at a time. A firmware or a library changes them with
`uart_set_rx_full_threshold` and `uart_set_rx_timeout`: `esp_modem` sets 64 bytes and 1 character,
and Arduino-ESP32's `Serial` asks for a timeout of its own. Two exceptions. A firmware that calls
`uart_driver_install` before `uart_param_config` gets about 7 characters instead, since esp32sim's
UART does not reset to 8N1 as the chip's does ([why](runner-technical.md#the-receive-timeout)). And
ESP-IDF's console on the classic ESP32 gets a line within 0.03 ms, there as ESP-IDF sets the timeout
for a UART on REF_TICK. On the ESP32-S31 esp32sim does not model the timeout, and the driver takes
bytes as soon as they are in the FIFO.

With `--console socket` the guest's console, UART0 unless `--console-port usb`, goes to the peer
as `console` messages and not to stdout; with `--console both` it goes to both. On the ESP32-P4
and the ESP32-S31 UART0 has no pins ([Chips](#chips)): the console comes and goes as on
USB-Serial/JTAG, below. Messages written
outside the peer's turn reach the socket within about 20 wall milliseconds, so a peer can read the
console as it comes.

### A console on USB-Serial/JTAG

With `--console-port usb` the console is the chip's USB-Serial/JTAG controller, where an ESP-IDF
firmware with `CONFIG_ESP_CONSOLE_USB_SERIAL_JTAG=y`, or an Arduino-ESP32 3.x one for the ESP32-S3
with `ARDUINO_USB_CDC_ON_BOOT=1` and `ARDUINO_USB_MODE=1`, has `printf` and `Serial`:

- stdout gets what the guest writes to the controller, not UART0; with `--console socket` or
  `both`, so does the peer, as `console` messages, one per line, each stamped with the end of the
  slice the guest wrote it in, at most 1 ms late ([protocol 5.7](../protocol.md#57-console));
- the peer's `console_rx` messages are what a USB host types, given to the controller when they
  come due, with no line rate, as far as esp32sim's 256 KiB packet queue has room, and the rest at
  the start of a later slice, once the guest has read room for it, so none is dropped
  ([protocol 5.23](../protocol.md#523-console_rx-ext-usb-console));
  those that come due with the board's supply off are lost and counted in `stats` as
  `console_rx_lost`;
- UART0 is no console any more: its bytes go only to a peer that watches its TX pin, as
  `uart_tx`. The ROM prints its banner on both, so that peer sees the banner, and stdout too.
- On the ESP32-S3, a firmware that gives the internal USB PHY to USB-OTG (TinyUSB) takes it from
  USB-Serial/JTAG, which then has no host, as on the chip; a power-on (`power`) gives it back.

```sh
esp32tl-runner --chip esp32s3 --rom .cache/esp-rom-elfs/20260528/esp32s3_rev0_rom.elf \
  --flash-at 0x0=firmware/console_repl_usb/build-esp32s3/bootloader/bootloader.bin \
  --flash-at 0x8000=firmware/console_repl_usb/build-esp32s3/partition_table/partition-table.bin \
  --flash-at 0x10000=firmware/console_repl_usb/build-esp32s3/console_repl_usb.bin \
  --max-seconds 2 --console-port usb
```

prints the ROM's banner, the bootloader, the application and the REPL's `console_repl>` prompt;
the same command with `--console-port uart0` prints the ROM's 11 lines alone.

The peer can also switch the board's supply off and on (`power`) and pulse the chip's EN pin
(`chip_reset`), as a test does with `board.power_off()`, `board.power_on()` and `board.reset()`
([pytest plugin](pytest-plugin-user.md#resets-and-power-cycles)). The run goes on through both:
the chip comes back through a power-on reset, with what the firmware wrote to flash, and the
run's time does not restart. While the supply is off the guest runs nothing, and the run's time
still passes from one turn of the peer to the next. The flash is the runner's copy of the
`--flash-at` files: the files are read once, at the start, and never written.
[The protocol](../protocol.md#517-power-ext-105) says what a power cycle keeps and what it clears.
A `chip_reset` with a `cause` is a warm reset instead, as `board.reset(kind=...)` gives one: the
chip resets as after its own panic, watchdog or brownout, keeping SRAM, the RTC memories and the
RTC registers, with the peer's cause for the ROM and its reset-reason hint for ESP-IDF
([protocol 5.18](../protocol.md#518-chip_reset-ext-105)).

A chip in deep sleep runs nothing either, and its RTC goes on: on the classic ESP32, the S3, the C3
and the C6 the runner moves the RTC through the sleep in long steps, up to just before the alarm of
a timer wake, and the chip wakes at the alarm's tick through a `reset` with cause 5 (on the S3 up to
137 µs after it, when esp32sim's bus next checks its deferred device time). On the S3, C3 and C6
esp32sim parks only the cores: their other peripherals, the SYSTIMER behind `esp_timer` among them,
run on through the sleep, so while the radio still has a frame to send, or the S3's RGB panel runs,
the runner does not step through the sleep, and what they send comes at its time. A 15-minute sleep
takes a few microseconds of wall time on an M2 Pro, so a day of 15-minute wakes takes about 7 s,
nearly all of it in the boots. Under `--realtime` the sleep follows wall time like the rest of the
run ([protocol 6.1](../protocol.md#61-how-the-runner-meets-the-block-point)). A sleep with the RTC
watchdog on (the C6's is not modelled) is not stepped through, unless on the classic ESP32
`WDT_PAUSE_IN_SLP` holds it through the sleep: it runs in esp32sim's idle rounds, at what they cost
a sleep without the steps (about 3.7 s of wall time for 15 minutes on an M2 Pro, measured with the
watchdog off), and the watchdog counts through it, so a stage that resets before the timer's alarm
ends the sleep in that reset; on the classic ESP32, as on the chip, only a stage set to reset the
RTC domain does (cause 16), and one set to reset the CPU or the system resets nothing in the
sleep
([decision](../decisions/runner.md#a-deep-sleep-runs-in-long-steps-of-the-rtc-to-just-short-of-its-alarm)).
On the S3, C3 and C6 a sleep the runner does not step through (the RTC watchdog on, a frame left to
send, the S3's RGB panel running) costs what esp32sim's idle rounds cost: a 15-minute sleep took
about 6 s of wall time on the S3, 88 s on the C6 and 150 s on the C3 on an M2 Pro, measured before
the runner stepped through these chips' sleeps ([waking from deep
sleep](pytest-plugin-user.md#waking-from-deep-sleep)).

The peer also learns when each sleep began and what the firmware armed to wake it, without asking:
on the classic ESP32, the S3, the C3 and the C6 the first slice boundary that finds the chip in deep
sleep sends `sleep`, with that boundary and the one before it, a millisecond apart at most and a few
nanoseconds more, as the earliest and the latest time the sleep can have begun, and the wake
sources the firmware armed that a deep sleep of the chip wakes from, by ESP-IDF's names: `ext0`,
`ext1`, `timer`, `touch` and `ulp` on the classic ESP32 and the S3, `gpio` and `timer` on the C3,
`ext1`, `gpio`, `timer` and `ulp` on the C6. A sleep that its wake ends within the
same slice is sent at the wake's `reset`, just before it. A sleep the RTC watchdog counts through
is sent as well, and so is one under `--realtime`. The wake's `reset` gives the rest: for a timer wake, its
time less the sleep's latest is the interval the firmware armed, to within about a millisecond and a
half: ESP-IDF counts it from `esp_deep_sleep_start()` less a fixed 400 µs at 160 MHz, the sleep
begins up to 1 ms before `latest`, and the RTC's slow clock runs a little late on esp32sim. esp32sim
wakes the classic chip on the timer and on EXT0 only, and the S3, C3 and C6 on the timer only, so a
sleep armed for any other source alone never wakes; the `sleep` still says what was armed. On the
P4 and the S31 the runner sends no `sleep`.
[The protocol](../protocol.md#526-sleep-ext-308) says what the runner reads.

The peer also learns where each boot's `esp_timer` counts zero on the run's clock, without asking:
the runner reads the counter `esp_timer_get_time()` reads at every slice boundary and sends
`uptime`, with the earliest and the latest time the zero can have been. On the classic ESP32 the two
are up to a millisecond apart, the slice in which ESP-IDF started the counter, some tens of
milliseconds after the boot's `reset`, and up to two after a load while the counter counts; on the
ESP32-S3, -C3 and -C6 they are 60 ns apart at most, and on the ESP32-P4 65 ns, around the boot's
`reset` itself. On the ESP32-S31 the runner sends no `uptime`: esp32sim keeps the rate of its
counter to itself. A stamp the
firmware took from its uptime then has a time on the run's clock. When the zero it sent no longer
holds, because the counter counts from a zero that may lie before power-on, it sends `uptime` with
neither. A counter that stops, as the classic ESP32's does in deep sleep, sends nothing: the zero
sent still dates every stamp taken before the stop, so the boot that slept keeps it. [The
protocol](../protocol.md#524-uptime-ext-245) says what the runner reads on each chip.

With `--flash-out PATH` what the firmware wrote can be read: the file holds the whole flash, as big
as `--flash-mb` says, once the run has ended, however it ended short of a panic. A peer can also ask
for it in a turn, with `flash_dump`, as often as it likes: the guest does not run, and the run's time
does not move. [The protocol](../protocol.md#521-flash_dump-and-flash_dump_ack-ext-131) has the rules;
the `esp32sim` backend's way in is [`board.flash()`](flash-contents-user.md#read-the-flash-of-a-run).

While the board's supply is off, the peer can write a file into the flash in its turn, with
`flash_write` and an offset, without `--flash-out`: the guest finds the bytes at its next boot, and
the run's time does not move. With the supply on the message is a protocol error, `flash_write with
the supply on`, and the run ends with exit code 3.
[The protocol](../protocol.md#525-flash_write-and-flash_write_ack-ext-278) has the rules; the
`esp32sim` backend's ways in are [`board.nvs(...)` between two
boots](flash-contents-user.md#change-nvs-between-two-boots) and
[`board.write_partition(...)`](flash-contents-user.md#write-bytes-into-a-partition).

With `--realtime` the run follows wall time, for a peer with a real device at the far end of a
route: its `hello` says `clock: wall`, it waits for wall time at each block point before the peer's
turn, and its `stats` carries `rt_resyncs`, the lags it skipped. The times on the socket stay emulated
nanoseconds, and the run does not repeat, whatever the peer does.
[The protocol](../protocol.md#12-wall-time---realtime-and-the-real-source-m5) has the rules; the
`esp32sim` backend passes the flag when a test gives a route a
[real source](real-source-user.md).

`--peer-timeout` bounds, in wall time, how long the runner waits for the peer's turn to end, counted
again after each answer to `flash_dump` and `flash_write`, and
how long a write to the socket may make no progress because the peer does not read; for `tcp:` it
also bounds each connection attempt, though not the name lookup before it. A peer that hangs then
fails the run with exit code 4 instead of hanging a CI job.

## Put an SD card in

`--sd-rw IMAGE --sd-spi sclk=N,mosi=N,miso=N,cs=N` wires a card holding the image file to those
GPIOs: an SD memory card in SPI mode, as a driver such as ESP-IDF's `sdspi` talks to it. For the
`sdspi` validation image, which takes ESP-IDF's default pins for the ESP32, with a FAT image made
by mtools:

```sh
truncate -s 32m card.img
MTOOLS_SKIP_CHECK=1 mformat -i card.img -T 65536 -h 64 -s 32 ::
B=firmware/sdspi/build
runner/target/release/esp32tl-runner --chip esp32 \
  --rom .cache/esp-rom-elfs/20260528/esp32_rev300_rom.elf \
  --flash-at 0x1000=$B/bootloader/bootloader.bin \
  --flash-at 0x8000=$B/partition_table/partition-table.bin \
  --flash-at 0x10000=$B/sd_card.bin \
  --sd-spi sclk=14,mosi=15,miso=2,cs=13 --sd-rw card.img \
  --max-seconds 5
MTOOLS_SKIP_CHECK=1 mtype -i card.img ::foo.txt
```

- The card writes through: every block the guest writes is in the file when the write's data
  response goes back, and stays there after the run, unless a rule of the peer's has the old block
  come back when the card loses its power (below, with `--board`). Copy the image first to keep it as
  it was.
- The card's size is the image's. It is a high capacity card, SDHC up to 32 GiB and SDXC above:
  block addresses, 512-byte blocks, default speed. Its CID names it `SIMSD`, by OEM `ES`, so
  ESP-IDF's `sdmmc_card_print_info` prints `Name: SIMSD`.
- The card hears a transaction only while its CS pin is a low output and its SCLK pin carries the
  master's clock; the guest reads its answers only when the master's MISO comes from the card's
  pin. A guest that routes the bus to other pins finds no card, as it would on the board.
- The card stays through chip resets: it keeps its state, as a powered card does, until the guest
  sends CMD0.
- `--sd-spi` without `--sd-rw` is an empty slot: every byte the guest reads from it is `0xff`, as
  from a slot with nothing in it, and ESP-IDF's driver times out (`ESP_ERR_TIMEOUT`).
- With `--board`, the peer takes the card out and puts one in with `sd_card`, and the runner says
  what the slot holds after each with `sd_card_ack`
  ([protocol 5.19](../protocol.md#519-sd_card-and-sd_card_ack-ext-106)). The change comes between
  two of the guest's SPI transactions. A card taken out keeps in its image every block it took, but
  for one a rule of the peer's has lost with the power (below), and the image is closed; the guest
  reads `0xff` from then on. A card put in starts unpowered, in SD mode, and the guest has to
  initialise it again. It can change with the board's supply off as well. Without `--board` the card
  stays in from power-on to the end of the run.
- With `--board`, the peer can make the card fail reads and writes, or take longer over reads,
  writes and erases, or only watch them, from an instant it chooses, on chosen blocks, for so many
  operations or until it clears the rule, and hears back what each rule did
  ([protocol 5.20](../protocol.md#520-sd_fault-sd_clear-sd_op-and-sd_lost-ext-107-445)). Delays are on the
  emulated clock: the guest polls the card for them as it would a slow card, and its own timeouts
  run on the same clock. A rule that only watches changes nothing the guest sees. A rule that delays
  a write can also say what is left of the block when the card loses its power before the delay is
  over, with the board's supply or taken out of the slot: the new block, unless the rule says the
  old one or one that cannot be read until the guest writes or erases it. Without `--board`
  the card always answers at once. The harness's way to give the rules is `sd_card.fail`,
  `sd_card.delay` and `sd_card.observe`
  ([pytest plugin](pytest-plugin-user.md#making-the-card-fail-or-slow-down)).

What the card does and does not model is in
[the technical side](runner-technical.md#the-sd-card).

### A guest that polls a delayed card

A driver that asks the card again and again until a delay is over keeps a core busy for all of it: a
second of delay is 160 million guest instructions at 160 MHz. With `--sd-stall` the runner lets that time pass
with no instruction run: after a transaction in which the card could only answer "not yet", the clock and every
core's cycle counter go on to the card's answer, or to what comes for the guest first: a timer, a device, an
interrupt, the peer's input. The millisecond a read the peer fails takes to its error passes in the
same way. The guest sees the same card, and time that passed between two of its polls. With
ESP-IDF's `sdspi` example that saves 98 to 99 % of the instructions a delay adds, on every chip that has a card
slot: the classic ESP32, the S3, the C3 and the C6
([measurements](../stage0-findings.md#stalling-a-guest-that-polls-a-slow-sd-card)).

What it changes for the guest:

- It polls less often, at least once an emulated millisecond, and so notices the card's answer up to one poll
  later or earlier, and its own timeout up to a millisecond later.
- **A loop of the guest's that does other work between two polls gets less of it done** if its polls are at most
  2400 CPU cycles apart, 15 µs at 160 MHz. One with more work than that in between is not stalled. Leave the
  option off for such a guest.
- The shifts of the first point are per operation and can add up over a run, and the guest's own scheduling can turn
  them into whole ticks and, where several of its tasks use the card, into another order of the card's operations
  ([what that means for a test](pytest-plugin-user.md#stalling-a-firmware-that-polls-a-slow-card)).

There is no stall while another core has instructions to run, while an interrupt waits, or under `--realtime`. At the
end of the run the runner says how often it stalled the guest and for how long, `0 times` included: on stderr
([what it prints](#what-it-prints)) and to the peer, as `sd_stall` in `stats`
([protocol 5.9](../protocol.md#59-stats-ext)).

The harness passes the option for a test with the `sd_card_stall` marker
([pytest plugin](pytest-plugin-user.md#stalling-a-firmware-that-polls-a-slow-card)).

## I2C devices

`--i2c-device sda=N,scl=N,address=A,pointer=P[,contents=FILE]`, once for each device, puts a
register device on the chip's I2C bus of those GPIOs, as a part on the board's bus would be: the
guest's `i2c_master` transactions to its 7-bit address, 0x08 to 0x77, decimal or `0x` hex, reach it,
and every other address gets a NACK, which ESP-IDF's driver returns as `ESP_ERR_INVALID_STATE`. It
needs `--board`: the peer sees what the guest wrote to the device and read from it, and changes its
bytes ([protocol 5.27](../protocol.md#527-i2c_set-i2c_set_ack-i2c_write-and-i2c_read-ext-378)).

- `pointer` is how many bytes of each write the device takes as its register pointer, big-endian:
  `1`, a part with 8-bit registers, 256 bytes; `2`, one with 16-bit addresses, as an EEPROM, 65,536
  bytes; `0`, one without, as an I/O expander's port, 256 bytes that every transfer starts at byte 0
  of. A write stores its data from the pointer on, a read reads from it; both go on a byte at a time
  and wrap at the end.
- `contents` is a file of the device's bytes at power-on, from byte 0, at most the device's size;
  without it the device holds zeros. Keep it the last key: the path may hold commas.
- The device answers at once from its bytes. It keeps them through the guest's resets and the
  peer's `chip_reset`, and goes back to the contents file, its pointer to 0, when the peer switches
  the supply off.
- The runner refuses a key it does not know or one given twice, a pin the chip does not have or
  cannot drive, `sda` equal to `scl`, a reserved address, a pointer other than 0, 1 or 2 and a second
  device at an address of the same bus, with a usage error (exit 2), for example
  `--i2c-device sda=21,scl=21,address=0x20,pointer=1: sda and scl must differ`; and a contents file
  it cannot read, or one longer than the device, before the run starts (exit 2):
  `the contents of I2C device 0x20 on SDA GPIO 8, SCL GPIO 9 are 257 bytes; one with a 1-byte
  pointer holds 256`.

```sh
B=firmware/i2c_devices/build
runner/target/release/esp32tl-runner --chip esp32 \
  --rom .cache/esp-rom-elfs/20260528/esp32_rev300_rom.elf \
  --flash-at 0x1000=$B/bootloader/bootloader.bin \
  --flash-at 0x8000=$B/partition_table/partition-table.bin \
  --flash-at 0x10000=$B/i2c_devices.bin \
  --board socket:/tmp/esp32tl.sock --console both --peer-timeout 0 \
  --i2c-device sda=21,scl=22,address=0x20,pointer=0 \
  --i2c-device sda=21,scl=22,address=0x50,pointer=2,contents=eeprom.bin \
  --i2c-device sda=21,scl=22,address=0x68,pointer=1 \
  --max-seconds 5
```

The harness declares the devices with `board.i2c(bus).device(...)`
([pytest plugin](pytest-plugin-user.md#i2c-devices)). The runner refuses the flag on the ESP32-P4
and the ESP32-S31 ([Chips](#chips)). How the devices sit on esp32sim's controllers is in
[the technical side](runner-technical.md#i2c-devices).

## An RGB panel

On the ESP32-S3, a guest that streams a frame buffer to an RGB (DPI) panel through the LCD_CAM, as
ESP-IDF's `esp_lcd_new_rgb_panel` does, has its frames on the socket, with no flag: each complete
frame that changes the picture, its size or a byte of it, and the first frame of each boot, goes to
the peer as `lcd_frame`, with its size and a digest of its bytes; a frame that repeats the one
before sends nothing, however often the panel refreshes. The peer's `lcd_read` has the runner write
the pixels of the last frame it sent, RGB565, little-endian, row by row, to the file the message
names, in the turn
([protocol 5.28](../protocol.md#528-lcd_frame-lcd_read-and-lcd_read_ack-ext-379)). The other chips
send no frame: esp32sim models no RGB panel interface on them. The harness reads it as
`board.display` ([pytest plugin](pytest-plugin-user.md#the-display)).

## Put a Wi-Fi access point on the air

`--wifi SPEC` puts esp32sim's virtual access point on the air for the chip's Wi-Fi station, from
power-on, and makes the peer the network behind it. It needs `--board`: esp32sim's own network
behind the access point (its DHCP server, DNS, NTP and NAT to the host) is not used, and esp32sim's
`--net` flag is not taken. For the `http_request` validation image, which joins the SSID `myssid`
with the passphrase `mypassword`, ESP-IDF's defaults for its examples:

```sh
B=firmware/http_request/build
runner/target/release/esp32tl-runner --chip esp32 \
  --rom .cache/esp-rom-elfs/20260528/esp32_rev300_rom.elf \
  --flash-at 0x1000=$B/bootloader/bootloader.bin \
  --flash-at 0x8000=$B/partition_table/partition-table.bin \
  --flash-at 0x10000=$B/http_request.bin \
  --board socket:/tmp/peer.sock \
  --wifi ssid=myssid,psk=mypassword \
  --wifi-nearby ssid=cafe,chan=3,rssi=-70,secure=0 \
  --max-seconds 10
```

- The station sees what esp32sim's access point does: it answers scans, takes authentication and
  association, runs the WPA2 handshake when `psk` is set, and beacons on its channel. A station
  with another passphrase does not finish the handshake: ESP-IDF's example prints
  a log line with `Wi-Fi disconnected` in it, and gets no address.
- Each `--wifi-nearby` adds a network around the station: a scan lists it, with its channel, signal
  and security, and nothing can join it.
- Once the station has joined, every Ethernet frame it sends goes to the peer as an `eth_tx`
  message, and every `eth_rx` the peer sends reaches the station as a frame from the network: the
  peer answers DHCP, ARP and whatever the firmware sends after that
  ([protocol, 5.15](../protocol.md#515-eth_tx-and-eth_rx-ext-m7)). A peer that answers nothing
  leaves the station joined but without an address.
- The peer can take the access point off the air and put it back with `wifi_ap`
  ([protocol, 5.16](../protocol.md#516-wifi_ap-ext-m7)). Off, the access point deauthenticates the
  station, as one that shuts down does, and the networks around go with it; back on, it is a fresh
  access point, and the station has to join it again.
- The final `stats` has a `wifi` object with the frames each way and the drops
  ([protocol, 5.9](../protocol.md#59-stats-ext)).

The harness does all of this for a test through `board.wifi`; running it by hand needs a peer that
speaks the three messages.

The command line refuses, with exit code 2:

- `--wifi puts the peer's network behind the access point: it needs --board`, for `--wifi` without
  `--board`;
- `--wifi-nearby needs the access point of --wifi`;
- `--wifi: epoch sets esp32sim's own network's clock; the network here is the peer's`, for `epoch=`
  in `--wifi`;
- `--wifi: MESSAGE` and `--wifi-nearby: MESSAGE`, with esp32sim's own message for a spec it
  refuses, such as `--wifi: invalid WiFi channel '15': expected 1 through 14` or
  `--wifi-nearby: a nearby network needs an ssid of 1 to 32 bytes`;
- `--wifi-nearby ssid=SSID: a network around with the access point's SSID would be the access
  point` (or `BSSID`), where esp32sim's own command line would leave that network out with a line
  on stderr.

## Give the guest a Bluetooth controller

`--bt ELF` makes the peer the guest's Bluetooth controller. esp32sim installs its VHCI hooks over
the controller functions of the application's ELF, as its own `--ble` does, and the runner puts
itself where esp32sim's virtual BLE controller would be: each H4 packet the guest's Bluetooth host
sends goes to the peer as an `hci_tx` message, at the time the host sent it, and each `hci_rx` the
peer sends reaches the host as a packet from its controller
([protocol, 5.22](../protocol.md#522-hci_tx-and-hci_rx-ext-34)). esp32sim's own controller, its
`--ble-nearby` devices and its script's `ble` commands are not there.

For an ESP-IDF project `app` built in `build/`, the ELF from the same build as the image:

```sh
runner/target/release/esp32tl-runner --chip esp32 \
  --rom .cache/esp-rom-elfs/20260528/esp32_rev300_rom.elf \
  --flash-at 0x1000=build/bootloader/bootloader.bin \
  --flash-at 0x8000=build/partition_table/partition-table.bin \
  --flash-at 0x10000=build/app.bin \
  --board socket:/tmp/peer.sock \
  --bt build/app.elf \
  --max-seconds 20
```

The validation image `bt_spp_initiator`, ESP-IDF's example unmodified, runs this way under the
harness's `board.bluetooth` ([validation firmware](validation-firmware-user.md#bt_spp_initiator)).

What the guest sees:

- `esp_bt_controller_init`, `esp_bt_controller_enable` and the VHCI functions answer as esp32sim's
  `--ble` makes them answer. `esp_bt_controller_enable` takes the mode the config given to
  `esp_bt_controller_init` names, and no other, as ESP-IDF does: mode 1 (BLE), 2 (Classic alone,
  `CONFIG_BTDM_CTRL_MODE_BR_EDR_ONLY`) or 3 (dual mode). Another mode gets `ESP_ERR_INVALID_ARG`.
- At an enable in mode 2 esp32sim prints `[ble] the virtual controller is LE-only: enabled in mode
  2 (BR/EDR), its commands get Unknown HCI Command`, which the runner prints on stderr. With
  `--bt` it is not so: the controller is the peer. The runner prints the line as esp32sim would
  have, and it ends nothing.
- The host reads the peer's packets at its controller task's VHCI polls, not at the instant the
  peer stamped them: at most one packet a FreeRTOS tick, 10 ms at ESP-IDF's default
  `CONFIG_FREERTOS_HZ=100`, while packets wait.
- A packet is 1 to 496 bytes either way, what esp32sim's VHCI buffer carries. A peer's controller
  that sizes its ACL buffer to 491 bytes lets the host fill each packet.
- A chip reset or a power-on reset loses the packets the host has not read yet.

The harness's side is `board.bluetooth` (the `bt` fixture), which passes `--bt` and puts the
guest's controller on the air of the test's Bluetooth devices
([Bluetooth peer](bluetooth-peer-user.md#in-front-of-the-firmware-boardbluetooth)); running the
runner by hand needs a peer that speaks the two messages and is a controller.

The command line refuses `--bt` without `--board`, with exit code 2. An ELF esp32sim refuses, one
that is not an ELF or lacks a symbol the hooks need, ends the run before it starts with exit code
2 and esp32sim's message after the path: `esp32tl-runner: --bt ELF: BLE requires ELF symbol
esp_bt_controller_init`. One that cannot be read does too, as `esp32tl-runner: ELF: ERROR`. esp32sim
checks the rest when the firmware calls `esp_bt_controller_init`, which installs its controller
task and creates it. A failure there fails the call and would leave the firmware with no
controller, so the runner ends the run instead.

### A controller esp32sim cannot start

With `--bt`, the runner takes esp32sim's `[ble]` lines from esp32sim rather than letting esp32sim
print them, and prints each on stderr, as esp32sim would have, at the end of the slice it came in:
the runner's output has the same lines as before, at most one emulated millisecond later. When one
of them says esp32sim could not start the controller, the run ends at the end of that slice:
`stats` with `end: bt_controller_failed` and esp32sim's line as `detail`
([protocol, section 9](../protocol.md#9-ending-a-run)), then

```text
[ble] controller task creation failed: 0x3ffea240
esp32tl-runner: end: esp32sim could not start the guest's Bluetooth controller: controller task creation failed: 0x3ffea240 at T s (W s wall, N resets, K turns, I instructions, S slices, U s user CPU, B blocks compiled)
```

and exit code 6. What the guest did in the rest of that slice still reaches the peer. The lines
that end the run are, on the classic ESP32, the ESP32-S3 and the ESP32-C3:

- `BLE controller init does not match the guest calling convention`
- `BLE controller init crosses a noncontiguous flash mapping`
- `BLE cannot read trampoline memory`
- `load: address ADDRESS not mapped`, or on the classic ESP32's PSRAM `load: address ADDRESS:
  FAULT`: esp32sim could not write its trampoline into the guest's memory
- `controller task creation failed: RESULT`, `RESULT` what `xTaskCreatePinnedToCore` returned,
  which an app running with the hooks of an ELF it was not built from can get

and on the ESP32-C6:

- `BLE init is not mapped to flash`
- `BLE init crosses a noncontiguous flash mapping`
- `native initialization step N failed: RESULT`
- `native initialization step N returned invalid result RESULT`
- `VHCI initialization reached step N, which it does not run` and `VHCI initialization step N
  returned invalid result RESULT`, for a Bluedroid host, which esp32sim's C6 serves through VHCI

Every other `[ble]` line goes to stderr and ends nothing: the LE-only note above, `rejected invalid
VHCI packet pointer, length or controller state`, `rejected oversized or unmapped controller
packet`, the C6's notes of packets and allocations, and `dropped=N`, which stands for N lines
esp32sim had to drop after it had kept 1024 the runner had not taken yet.

With `--flash-out`, the file holds the flash as the firmware has it, although esp32sim has written
its controller task's code over `esp_bt_controller_init` in the emulated flash: the runner puts
the function's own code back in the copy it writes.

The firmware itself does not see that copy: from its call to `esp_bt_controller_init` until the
next reset, a read of its own image, through `esp_partition_read` or `esp_image_verify`, finds
esp32sim's code there, and `esp_image_verify` fails with `ESP_ERR_IMAGE_INVALID`. A firmware that
copies or checks its running image does it before it starts its controller, as
[`bt_spp_ota`](validation-firmware-user.md#bt_spp_ota-and-bt_spp_ota_v2) does.

### An app from another build: an OTA update

esp32sim's hooks are at the addresses of one ELF. An app that the bootloader starts from another
build, one an OTA update wrote into the other app partition, has its functions elsewhere, and the
hooks of the build's ELF would patch the middle of other functions: the firmware then panics, or
its controller task fails as `[ble] controller task creation failed: 0x3ffea240`. Give the ELF of
every image the guest may boot, the application's first:

```sh
  --bt build/app.elf --bt update/build/app.elf
```

At every slice boundary the runner reads the `esp_app_desc_t` where the ELFs have `esp_app_desc`,
at the start of the app's DROM, and takes its `app_elf_sha256`, the SHA-256 of the ELF the image
was built from, which ESP-IDF writes into every image. When it changes, the hooks become those of
the ELF of that SHA-256; the forwarder stays the guest's controller. Until the bootloader has
mapped an app the hooks are the application's. The first app the bootloader starts is taken for
the application's own image: when its SHA-256 is none of the `--bt` ELFs', the application's ELF
is not byte for byte the file its image was built from (built again since, or processed after),
and its hooks stay, as a single `--bt` always kept them, with a line on stderr (below); an app of
the ELF's own SHA-256 still gets them. A later
app the bootloader started from an image whose ELF none of the `--bt` names gets no hooks, and the runner says so on stderr (below); its
`esp_bt_controller_init` then runs ESP-IDF's own controller, which on the classic ESP32 panics
with `StoreProhibited`. An image whose `app_elf_sha256` is all zeros, one built without
`elf2image --elf-sha256-offset`, keeps the hooks it has. The same image in another slot is the
same ELF and needs nothing more: an app booted from `ota_1` gets its controller at a power-on, a
software reset and a deep-sleep wake as from `ota_0`. The bootloader maps at the same address
each image it checks, so between a reset and its handing over the hooks, and the lines on stderr,
may follow an image it checks and then does not start, as after a failed check or a rollback,
before they follow the one it starts.

Every `--bt` ELF is checked before the run: one that esp32sim refuses ends it with exit code 2,
as for the application's, `esp32tl-runner: --bt ELF: BLE requires ELF symbol
esp_bt_controller_init`.

## A guest with no Bluetooth controller

Without `--bt`, esp32sim installs no VHCI hooks, and a firmware that starts its controller runs
ESP-IDF's own against Bluetooth hardware esp32sim does not model. On the classic ESP32,
`bt_spp_initiator` crashes there and boot-loops: it prints `BTDM_INIT: Using main XTAL as clock
source`, then `Guru Meditation Error: Core  0 panic'ed (StoreProhibited)` with `EXCVADDR:
0x0000019c`, 129 boots in 15 emulated seconds. On the ESP32-S3 and the ESP32-C3, `gatt_server`
prints nothing after `BLE_INIT: Bluetooth MAC: …`, and the run takes about 2.4 wall seconds for
each emulated one. A peer that does not watch for either sees nothing wrong.

`--no-bt ELF` gives the peer a reason instead. The runner puts an esp32sim stub at the address of
`esp_bt_controller_init` in the application's ELF, ESP-IDF's entry to its controller on every chip
the runner gives Bluetooth to; the stub returns `ESP_ERR_NOT_SUPPORTED` (`0x106`) at once, without
running the function. When the slice the call came in ends, at the next whole emulated millisecond
or sooner ([protocol, 6.1](../protocol.md#61-how-the-runner-meets-the-block-point)), the runner ends
the run: `stats` with `end: bt_controller` ([protocol, section 9](../protocol.md#9-ending-a-run)),
then

```text
esp32tl-runner: end: the guest called esp_bt_controller_init, and the run has no --bt: it has no Bluetooth controller at 0.117000 s (0.1 s wall, 0 resets, 1 turns, I instructions, S slices, U s user CPU, B blocks compiled)
```

and exit code 5. What the guest did in the rest of that slice, as `bt_spp_initiator`'s
`app_main initialize controller failed: ESP_ERR_NOT_SUPPORTED`, still reaches the peer. The same
holds on the ESP32-S3 and the ESP32-C3, where `gatt_server` ends the run at 0.033 s, and on the
ESP32-C6, where `gatt_server` built with ESP-IDF v5.5.4 ends it at 0.049 s. A guest that never
calls the function runs as it would without the flag, and an ELF without the symbol gets no stub
and the line `esp32tl-runner: --no-bt: ELF has no esp_bt_controller_init, nothing to stop`.

On the ESP32-C3 and the ESP32-C6 a stub ends a block at every address of its bucket of esp32sim's
64-bit bloom of hooked PCs, which costs the host a little time; a guest that calls the function pays
it until the call. On the classic ESP32 and the ESP32-S3 a stub ends a block at its own address only,
from the pin `b198e6e` (mikroverk/esp32sim#537). Before it, on `bt_spp_initiator`'s boot loop without
`--bt`, a stub at an address the guest never runs took the median of six free runs of 15 emulated s
from 13.95 to 14.85 wall seconds on an M2 Pro.

The `esp32sim` backend passes `--no-bt` with the application's ELF whenever the test has not
looked at `board.bluetooth`, on every chip but the ESP32-P4 and the ESP32-S31 ([esp32sim
backend](esp32sim-backend-user.md#a-firmware-that-starts-its-controller-without-boardbluetooth)).

## What it prints

stdout carries the guest's console output, UART0's or with `--console-port usb` the
USB-Serial/JTAG controller's, and nothing else, unless `--console socket` sends it to the peer
instead. Everything the runner says goes to stderr, on lines that start with
`esp32tl-runner: `:

- `esp32tl-runner: SD card on SCLK GPIO N, MOSI GPIO N, MISO GPIO N, CS GPIO N: IMAGE (K KiB,
  write-through)` first, with `--sd-rw`, or
  `esp32tl-runner: SD card slot on SCLK GPIO N, MOSI GPIO N, MISO GPIO N, CS GPIO N: empty` with
  `--sd-spi` alone;
- `esp32tl-runner: Wi-Fi access point 'SSID' bssid BSSID channel N (WPA2-PSK), its network on the
  socket` with `--wifi`, `(open)` without `psk`; then, for each `--wifi-nearby`,
  `esp32tl-runner: Wi-Fi network around: 'SSID' bssid BSSID channel N RSSI dBm (open)`, or
  `(WPA2-PSK)` for one that is `secure`. For the example above:

  ```text
  esp32tl-runner: Wi-Fi access point 'myssid' bssid 02:53:49:4d:00:01 channel 6 (WPA2-PSK), its network on the socket
  esp32tl-runner: Wi-Fi network around: 'cafe' bssid 02:28:90:58:e8:90 channel 3 -70 dBm (open)
  ```

- `esp32tl-runner: I2C device 0xAA on SDA GPIO N, SCL GPIO N: S bytes, a P-byte register
  pointer` for each `--i2c-device`, with `, from FILE` when it has a contents file;
- `esp32tl-runner: ROM PATH` once the ROM ELF is loaded;
- `esp32tl-runner: flash 0x1000: PATH (N bytes)` for each `--flash-at` file, offset in hex;
- `esp32tl-runner: Bluetooth controller on the socket, VHCI hooks from ELF` with `--bt`, once for
  each `--bt` ELF, once they are loaded and checked;
- `esp32tl-runner: Bluetooth controller hooks from ELF, the app the bootloader started` with `--bt`,
  each time the app the bootloader started is another `--bt` ELF's than the one whose hooks were in
  place ([above](#an-app-from-another-build-an-ota-update));
- `esp32tl-runner: the app the bootloader started was built from an ELF of SHA-256 HEX, none of
  the --bt ELFs: it has no Bluetooth controller; pass its ELF as another --bt` with `--bt`, HEX the
  image's `app_elf_sha256`, when it is none of their ELFs;
- `esp32tl-runner: --bt ELF: the app the bootloader started first was built from an ELF of
  SHA-256 HEX, not this file's HEX: its hooks stay over it, as the application's` with `--bt`,
  ELF the application's, when the first app the bootloader starts records another SHA-256 than
  the file and than every `--bt` ELF;
- `esp32tl-runner: no Bluetooth controller: the guest's call to esp_bt_controller_init (ADDRESS,
  from ELF) ends the run` with `--no-bt`, ADDRESS in hex, or `esp32tl-runner: --no-bt: ELF has no
  esp_bt_controller_init, nothing to stop` for an ELF without it;
- `esp32tl-runner: chip reset at T s, cause CAUSE` each time the firmware resets the chip, as
  `esp_restart()` does: T in emulated seconds with six decimals, CAUSE the reset cause the ROM
  reports, in hex (`0x...`). The runner restarts the guest from the ROM, as the chip would, and
  the run goes on. With `--board`, the peer gets a `reset` message as well. The same line, with
  cause `0x1`, follows the peer's `chip_reset` and its `power` that switches the supply back on,
  and, with the peer's cause, its warm `chip_reset`;
- `esp32tl-runner: power off at T s` when the peer switches the board's supply off.
  the run goes on. With `--board`, the peer gets a `reset` message as well.
- `esp32tl-runner: cannot write the flash: PATH: ERROR` when the end of the run cannot write the
  file of `--flash-out`; the exit code stays what the end of the run says.
- `esp32tl-runner: SD card out at T s: IMAGE`, `esp32tl-runner: SD card in at T s: IMAGE (K KiB,
  write-through)` and `esp32tl-runner: SD card refused at T s: IMAGE: ERROR` when the peer's
  `sd_card` takes the card out, puts one in, or puts in one the slot cannot take; T in emulated
  seconds with six decimals.
- `esp32tl-runner: SD card: N commands, R blocks read, W blocks written` at the end of a run with
  `--sd-spi`, just before the line that ends it, counting every card the slot held; with
  `, E image errors` added when reads, writes or erases of an image file failed, `, F operations
  faulted` when the peer's fault rules failed or delayed any, `, B operations observed` when its
  rules that only watch met any, and
  `; while it ran, cards put in: I, taken out: O` when the peer changed the card. Each such failure also prints
  `esp32tl-runner: SD card: reading block N: ERROR` (or `writing block N`, or
  `erasing blocks LO to HI`) when it happens, and the guest gets the error a card reports for it.
  `esp32tl-runner: SD card: putting block N back: ERROR` comes at a power cut whose old block the
  image does not take, and the new block stays.
- `esp32tl-runner: SD card: the guest stalled N times, for S s` after it, with `--sd-stall`; S in emulated
  seconds with six decimals. `0 times` when nothing was delayed, the guest's polls were too far apart,
  another core had instructions to run at each of them, or the run was paced.

esp32sim can print lines of its own on stderr; it does with its debug switches set
([technical side](runner-technical.md#configuration)).

## How a run ends

Without `--board`, a run that gets past loading and that the emulator ends, not a signal, ends
with one line on stderr:

```text
esp32tl-runner: stop: VARIANT at T s (W s wall, N resets)
```

`VARIANT` is the name of the esp32sim `Stop` that ended it, T the emulated seconds (six decimals),
W the wall-clock seconds the run took after loading (one decimal), N the number of chip resets.

With `--board`, every run that gets past loading ends with one line naming its cause instead,
whatever ended it but a second signal:

```text
esp32tl-runner: end: CAUSE at T s (W s wall, N resets, K turns, I instructions, S slices, U s user CPU, B blocks compiled)
```

W counts from the connection, K is the number of turns the peer had, I the instructions the guest
ran on all its cores, without the time they wait for an interrupt (also `stats.instructions` on the
socket, [protocol 5.9](../protocol.md#59-stats-ext)), S the slices the run loop ran (see "Where the
host time goes" in [the technical
document](runner-technical.md#where-the-host-time-goes-on-the-classic-esp32)), U the user CPU
seconds of the runner's process, all its threads (`getrusage`, two decimals), and B the blocks of
guest code esp32sim compiled to the host's machine code on all the chip's cores since the run
started, through every reset and power cycle (regions of blocks on the RISC-V chips), 0 where it has
no native code for the chip on this host ([native code](runner-technical.md#native-code)). On the
emulated clock (no `--realtime`, no real source on a route, no bridge on a network), I and S are the
same in every run of the same test, on any host; W, U and B are the host's. A run that cannot
connect prints `esp32tl-runner: end: cannot connect to the peer at BOARD: ERROR`, with `BOARD` as
given to `--board`, and nothing after it.

| Exit code | Meaning | What stderr shows last |
|---|---|---|
| 0 | the run reached `--max-seconds`: `stop: Halted`, the normal end | the stop line, or `end: max_seconds at ...` |
| 0 | with `--board`: the peer sent `stop` | `end: stop from the peer at ...` |
| 0 | with `--board`: `SIGTERM` or `SIGINT` | `end: signal at ...` |
| 1 | the emulator stopped for any other reason | the stop line, then `esp32tl-runner: the emulator stopped before --max-seconds: STOP`, the stop with its fields; with `--board`, `end: the emulator stopped before --max-seconds: STOP at ...` |
| 2 | a usage error | `esp32tl-runner: MESSAGE`, then `run esp32tl-runner --help for the usage` |
| 2 | an input that cannot be loaded: no ROM found, a file that cannot be read, a ROM that is not an ELF, an image that does not fit in flash, a `--bt` ELF that is not an ELF or lacks the controller's symbols, a `--no-bt` ELF that is not an ELF, an SD card image that cannot be opened for writing or is not a whole number of 512 KiB units | `esp32tl-runner: MESSAGE`, no stop line |
| 3 | with `--board`: a protocol error by the peer, such as a malformed line, a version or chip mismatch, an input stamped before its turn's `sync`, an `eth_rx` without `--wifi` or `--wifi-sta`, `wifi_ap` without `--wifi` (including station mode), `wifi_sta` without both `--wifi` and `--wifi-sta`, an `hci_rx` on a run without `--bt` or outside 1 to 496 bytes, an `sd_card` on a run without `--sd-spi` | `end: protocol error by the peer at BOARD: WHAT: LINE at ...`, `LINE` cut after 200 characters |
| 4 | with `--board`: the connection failed, or the peer is gone: it closed the socket, a read or write failed, `--peer-timeout` ran out, or `--parent-fd` reached end of file | `end: cannot connect to the peer at ...`, or `end: the peer at BOARD is gone: WHY at ...` |
| 5 | with `--no-bt`: the guest called `esp_bt_controller_init` | `end: the guest called esp_bt_controller_init, and the run has no --bt: it has no Bluetooth controller at ...` |
| 6 | with `--bt`: esp32sim could not start the guest's Bluetooth controller ([above](#a-controller-esp32sim-cannot-start)) | `end: esp32sim could not start the guest's Bluetooth controller: LINE at ...`, `LINE` esp32sim's |
| 101 | a panic, in the runner or in esp32sim during the run | Rust's panic message, no stop line |
| 128 + N | with `--board`: a second `SIGTERM` or `SIGINT` (signal number N) | whatever came before it |

The variants other than `Halted` are `MaxInsns`, `Breakpoint`, `Unimplemented`, `SwReset`,
`Simcall`, `Ebreak`, `Watch`, `Exceptions`, `CostModel`, `CostModelLifecycle` and `Requested`, which
nothing in the runner asks esp32sim for. `SwReset` is
handled as a chip reset and never ends a run. With `--board`, the peer also gets a final `stats`
message for every end but a vanished peer and a second signal
([protocol, section 9](../protocol.md#9-ending-a-run)). Every message, with its cause, is in
[Failure modes](runner-technical.md#failure-modes).

### Ended by a signal

Without `--board`, the runner handles no signal. `SIGINT` (Ctrl-C) or `SIGTERM` ends it at once,
wherever the run is, without the stop line and with none of the exit codes above: the process dies
of the signal, so a shell reports 128 plus its number (130 for `SIGINT`, 143 for `SIGTERM`) and
Python's `Popen` its negative.

With `--board`, once the runner has connected, `SIGTERM` or `SIGINT` ends the run at the end of
the slice in progress, at most one emulated millisecond, or the rest of a deep sleep, which takes
a few wall microseconds, or at once if the runner is waiting for the peer. The peer gets the
events not yet sent and `stats` with `end: signal`, and the runner exits 0. Those last messages
get two wall seconds; a peer that does not read them by then is given up on, and the exit code
stays 0. A second `SIGTERM` or `SIGINT` ends the process at once, with 128 plus the signal's
number. Before the connection is made, a signal ends the process as it does
without `--board`. A test run usually ends otherwise: the backend starts the runner with
`--max-seconds 86400 --console both --peer-timeout 0` at `board.power_on()`, holds it in a turn
whenever the test is not waiting, and at teardown answers that turn with `stop`. A runner in no
held turn then, or still running 5 s later, gets one `SIGTERM` once it has said hello, then
`SIGKILL` 5 s after that ([esp32sim backend](esp32sim-backend-user.md#how-the-run-ends)).

### Ended with the process that started it

The runner finds a peer gone at its next read or write on the socket, and a peer that gives it a
long window to run in (a test's `board.wait(seconds(3600))`, on a guest that does little) may leave
it running at full speed, alone, for that long after the peer's process died. `--parent-fd N`
ends such a run at once: the process that starts the runner makes a pipe, keeps its write end and
lets the runner inherit its read end as descriptor `N`. The runner reads it on a thread of its own
and ignores what comes; at end of file, which comes once every write end is closed, as the kernel
does for a process that ends however it ends (`SIGKILL` included), the run ends as with a
signal, at the end of the slice in progress, but as the peer gone: no `stats`, the line

```text
esp32tl-runner: end: the peer at BOARD is gone: end of file on --parent-fd: the process that started the runner has ended at T s (W s wall, N resets, K turns, I instructions, S slices, U s user CPU, B blocks compiled)
```

and exit code 4. With `--flash-out` the flash is written first, as for any end. The runner ends
within what a signal takes, a slice of at most one emulated millisecond, a few wall milliseconds,
or one 20 ms poll of the socket when it is waiting for the peer, plus the write of the flash:
`tests/test_killed_session.py` holds it, on macOS and on Linux, to 5 wall seconds after
`SIGKILL`. On an M2 Pro (macOS 26), in a long wait on `console_repl` at its prompt, it was gone
0.16 wall seconds after its parent's `SIGKILL`; without `--parent-fd` it ran on at 99 % of a core.
Whoever starts the runner must keep the write end out of every other process: one that holds a
copy, a child it forks, keeps the runner running. Python's `os.pipe` makes both ends
non-inheritable, so `subprocess` passes only the read end, with `pass_fds`; the
[esp32sim backend](esp32sim-backend-user.md#how-the-run-ends) does so.

## Chips

`--chip` selects one of esp32sim's machines. Everything above works on each of them, except what
the last column lists: esp32sim does not model it on that chip. Where a flag asks for it
(`--wifi-sta`, a PSRAM size, and on the P4 and the S31 `--wifi`, `--bt`, `--sd-spi` and
`--i2c-device`), the runner refuses the flag with a usage error (exit 2), for example
`--sd-spi: esp32p4 tells the board no SPI pins in esp32sim` and `--i2c-device: esp32s31 tells its I2C
controllers no pins in esp32sim, so no device on the board's pins would answer`; deep sleep
is the guest's to use, and no flag asks for it. [Issue #229](https://github.com/mateuszsikora/esp32-testing-library/issues/229)
tracks each gap.

| `--chip` | esp32sim's machine | Bus clock | GPIOs | UARTs | ROM ELF | Not modelled |
|---|---|---|---|---|---|---|
| `esp32` | `esp32` (two LX6 cores) | 240 MHz | 0 to 39 but 24 and 28 to 31; 34 to 39 input only | 3 | `esp32_rev300_rom.elf` | |
| `esp32s3` | `esp32s3` (two LX7 cores) | 240 MHz | 0 to 21 and 26 to 48 | 3 | `esp32s3_rev0_rom.elf` | the digital peripherals' power-down in deep sleep, and wakes other than the timer |
| `esp32c3` | `esp32c3` (one RISC-V core) | 160 MHz | 0 to 21 | 2 | `esp32c3_rev3_rom.elf` | as the S3, and PSRAM |
| `esp32c6` | `esp32c6` (one RISC-V core) | 160 MHz | 0 to 30 | 2 | `esp32c6_rev0_rom.elf` | as the C3; `--bt` needs an image built with ESP-IDF v5.5.x, which esp32sim checks, and takes NimBLE's native transport or Bluedroid's VHCI, whichever the ELF links |
| `esp32p4` | `esp32p4`, rev < 3 or rev ≥ 3 as the images are built (two RISC-V cores) | 360 MHz | 0 to 54 | 2 | `esp32p4_rev300_rom.elf` for rev ≥ 3, `esp32p4_rev0_rom.elf` for rev < 3 | deep sleep; the pins of every UART, so no UART route, and UART0's console without its pins; `--sd-spi`; the pins of its I2C controller, so `--i2c-device`; `--wifi`, `--wifi-sta` and `--bt`: the chip has no radio |
| `esp32s31` | `esp32s31` (two RISC-V cores) | 320 MHz | 0 to 61 but 29 and 41 | 1 (UART0) | `esp32s31_rev0_rom.elf` | as the P4, with no Wi-Fi relay and no Bluetooth in esp32sim |

- **The SD card.** `--sd-spi` and `--sd-rw` are taken on the classic ESP32, the S3, the C3 and
  the C6. ESP-IDF's SD SPI driver reads every block through GP-SPI RX DMA, which esp32sim models
  on the S3, C3 and C6 from the pin `2601f2a` on (mikroverk/esp32sim#462): ESP-IDF's `sdspi`
  example, unmodified, mounts the card, writes and reads its files on all three
  (`tests/test_sdspi.py`). Before it, those reads never reached memory and the card's
  initialisation timed out (`sdmmc_card_init failed (0x107)`). The peer's fault rules (`sd_fault`)
  work on all four chips, at the same precision: an operation's time is the cycle of the bus's last
  tick, and a delay ends at its cycle.
- **I2C devices.** `--i2c-device` works on the classic ESP32 and the S3, whose two I2C
  controllers each find the device when the guest routes them to its pins, and on the C3 and the
  C6, with one controller. esp32sim's P4 and S31 set no pins on their I2C controllers, so a device
  on pins never answers there, and the runner refuses the flag.
- **Deep sleep.** On the S3, C3 and C6, from the pin `dbd421a` (mikroverk/esp32sim#487), a deep
  sleep with a timer wake wakes on its RTC timer, through `DEEPSLEEP_RESET` and the timer as the
  wake cause the firmware reads, and the runner steps through it and sends `sleep` as on the
  classic chip. esp32sim parks only the cores: the digital peripherals (SYSTIMER, the timer
  groups, LEDC, the UARTs, the radio, the GPIO outputs a board sees) run on through the sleep,
  where on silicon the digital domain is off; and a light sleep, or a wake on GPIO, EXT1, touch or
  the ULP, is not modelled. On the P4 and the S31, `esp_deep_sleep_start()` puts the guest to sleep
  and nothing wakes it: the run goes on to its end without another boot, and the runner sends no
  `sleep` (protocol 5.26); `firmware/reset_reasons` with a 100 ms timer wake had no other boot in
  the 3 s after its sleep, measured in a run without a peer at the esp32sim pin `357b0e5`.
- **The console's input.** esp32sim starts IO_MUX at each pad's reset value on the classic ESP32,
  the S3, the C3 and the C6, at power-on and after every reset, so U0RXD (GPIO 3, 44, 20 and 17)
  takes the console's input from the start; what the firmware writes there afterwards stays.
- **UART0 without pins on the P4 and the S31.** esp32sim tells the board nothing these chips'
  UARTs send or receive, so no UART has a route the peer can watch: `uart_cfg` never comes, and a
  `uart_rx` finds no UART. With `--console-port uart0`, the default, the console is what the guest
  wrote to UART0, on stdout as on the other chips and, with `--console socket` or `both`, as
  `console` messages stamped with the end of the slice it was written in, at most 1 ms late. The
  peer's `console_rx` is UART0's input: on the P4 what fits into its 128-byte RX FIFO goes in
  when the message comes due and the rest at UART0's baud rate, past esp32sim's 64 KiB queue at
  the start of a later slice, on the S31 one byte per character
  time at its baud (115200 until the guest sets one) as long as the FIFO has room and UART0 takes
  it: while its clock or its receiver is off the byte waits. None of it is dropped. Bytes that come due with the board's supply off, or that wait in the runner's queue at
  a reset, are lost; the first are counted in `stats` as `console_rx_lost`.
- **The P4's revision.** ESP-IDF v5.5 builds for ESP32-P4 rev ≥ 3 unless
  `CONFIG_ESP32P4_SELECTS_REV_LESS_V3=y`, and esp32sim models both revisions, which do not run
  each other's images. The runner reads the image header at the bootloader's flash address,
  0x2000, from the last `--flash-at` file that covers it (a bootloader of its own, or an image of
  the whole flash from 0x0), or else the first other file that starts with a P4 image header, and
  runs the revision it asks for; it says which on stderr:
  `esp32tl-runner: ESP32-P4 rev ≥ 3 (v3.1), as the images are built` or
  `esp32tl-runner: ESP32-P4 rev < 3 (v1.0), as the images are built`. An image for the other
  revision is refused with esp32sim's message, exit 2, for example
  `--flash-at 0x10000=hello_world.bin: was built for ESP32-P4 rev < v3.0 (max_chip_rev_full=199); this model is rev ≥ 3 (v3.1). Rebuild without CONFIG_ESP32P4_SELECTS_REV_LESS_V3, or run a bootloader and app both built for rev < 3.`
  Pass the ROM of that revision with `--rom`: with the other one the guest does not boot.
- **GPIO on the P4 and the S31.** The peer sees every change of a pin the guest drives at its
  cycle, as on the other chips. A pin made an output at the level it already had, and on the S31
  a pin's output enable, are reported at the end of the slice they changed in.
- **USB-Serial/JTAG.** The S3, C3, C6, P4 and S31 have the controller, and `--console-port usb`
  reads and writes it; the classic ESP32 has none. On each of the S3, C3 and C6 the ROM prints
  its banner on UART0 and on the controller alike.
- **Reset causes** are the chip's numbers, as its ROM prints them: 1 is a power-on reset, 5 a
  wake from deep sleep, 12 a software CPU reset (`esp_restart()`), on every chip.
- **The reset-reason hint.** ESP-IDF's panic handler and its watchdogs leave the reason of the
  software reset they make in an RTC register the chip keeps through the reset,
  `RTC_RESET_CAUSE_REG`, where the next boot's `esp_reset_reason()` reads it: `ESP_RST_PANIC`
  rather than `ESP_RST_SW` after a panic, whose ROM cause, 12, is `esp_restart()`'s. esp32sim
  keeps the register on the classic ESP32, the S3, the C3, the C6 and the P4, and zeroes it at a
  reset on the S31; there the runner writes it back, so that the firmware reads what it would on
  the chip. The peer gets it in every `reset` message, as `hint`
  ([protocol 5.5](../protocol.md#55-reset)).
- **Timer-group watchdogs on the classic ESP32.** esp32sim's timer groups have no watchdog
  (`esp-periph/src/timg.rs`): ESP-IDF's task watchdog and interrupt watchdog never fire, and a
  firmware that starves either runs on. The RTC watchdog resets the chip, with causes 9, 13 and 16
  ([protocol 5.5](../protocol.md#55-reset)).
- **Images for the P4 and the S31** need ESP-IDF v5.5 or later for the P4 and v6.1 for the S31
  (`idf.py --preview set-target esp32s31`): the validation images are built with v5.5.4 and v6.1
  ([validation firmware](validation-firmware-user.md)).
- **Native code per host.** esp32sim compiles the guest's code to the host's machine code on
  AArch64 and x86-64 Linux and macOS for every chip: on x86-64 from the pin `cbbc7a7`
  (mikroverk/esp32sim#502) for the classic ESP32 and the S3, and from the pin `b198e6e`
  (mikroverk/esp32sim#543) for the C3, C6, P4 and S31. The guest runs the same instructions
  either way; only the host's CPU differs. On CI's x86-64 runner a busy S3 image takes 61 % less
  host CPU than without it, the classic chip's mostly idle runs 11 to 15 % less, the C3's and the
  C6's 12 to 22 % less. The end line's
  `B blocks compiled` says whether esp32sim compiled any code for a run (not how much of the guest
  ran through it):
  [the technical document](runner-technical.md#native-code).
- **Idle time on the classic ESP32.** From the pin `b6d2b84` (mikroverk/esp32sim#489), while both
  cores wait for an interrupt the classic chip's time moves straight to the next timer or input
  instead of 512 CPU cycles at a time: an idle image takes about 68 % less host CPU per emulated
  second, a run with `--bt` about 52 % less, the guest running the same instructions. `--realtime`
  keeps the 512-cycle steps, and so does `--wifi` or `--wifi-sta` while the guest's Wi-Fi MAC is
  clocked, a firmware's I2S stream, MCPWM or RTC watchdog while it runs. What runs get which, and
  what the slices cost:
  [the technical document](runner-technical.md#where-the-host-time-goes-on-the-classic-esp32).
- **A lone busy core on the classic ESP32.** From the pin `cb4bdb4` (mikroverk/esp32sim#542), while
  one core works and the other waits, the busy one runs over up to 1024 rounds of 64 instructions in
  one go, instead of ending each round as if both were busy. A firmware that computes without a
  pause, mbedTLS in software, takes 30 to 32 % less host CPU, and one that sleeps most of the time 2
  to 6 % less. One that reads peripheral registers all the time gains nothing: esp32sim's own
  measurement of such an Arduino `loop()` gave 2.3 % more on x86-64. The guest runs the same
  instructions at the same times. `ESP32SIM_VQ=1` in the environment turns it off, and `--realtime`
  does too. What ends such a run: [the technical
  document](runner-technical.md#long-runs-of-a-lone-core-on-the-classic-esp32).
- **A run with `--bt`.** The peer's 100 µs `latency` no longer cuts the run into slices that short, so an
  idle image with `--bt` and without `--wifi` or `--wifi-sta` takes less host CPU: on CI's x86-64
  runner 30 % less on the classic ESP32, 18 % on the S3 and 35 % on the C3 and the C6; on an M2 Pro 36,
  26, 35 and 44 %, the S3's the least certain. With `--wifi` or `--wifi-sta` as well the slices stay at 100 µs, and nothing
  is saved: [the technical document](runner-technical.md#the-first-event-ends-its-slice).
- **Idle time on the ESP32-C3 and the ESP32-C6.** From the pin `60e94fc` (mikroverk/esp32sim#526) the
  two chips' time moves the same way while the core waits, instead of 64 CPU cycles at a time, with
  `--wifi` and `--bt` too: on an M2 Pro and on CI's x86-64 runner an idle image takes 96 to 98 % less
  host CPU per emulated second, the guest running the same instructions. `--realtime` keeps the
  64-cycle steps, and so do a firmware's I2S input, an LEDC overflow interrupt, the C3's RTC watchdog
  and the C6's MCPWM while they run
  ([the technical document](runner-technical.md#idle-time-on-the-esp32-c3-and-the-esp32-c6)).
  The other chips step through idle time as before: 512 CPU cycles at a time on the S3, 64 on the P4
  and the S31.

## See also

- [runner-technical.md](runner-technical.md): how it works, every message, the pins and profiles.
- [Link protocol](../protocol.md): what goes over the socket, for whoever writes a peer.
- [esp32sim-backend-user.md](esp32sim-backend-user.md): how tests start the runner, and
  `ESP32TL_RUNNER` / `ESP32TL_ROM` to use another build.
- [Stage 0 findings, Speed](../stage0-findings.md#speed): how emulated time relates to wall time.

## Join a guest access point

`--wifi-sta ssid=NAME[,psk=PASSPHRASE][,mac=xx:xx:xx:xx:xx:xx]` attaches esp32sim's virtual
station, with the harness as its Ethernet host. `--board` is required. `mac` defaults to
`02:53:54:41:00:01`; omit `psk` for an open AP. The start-up line is:

```text
esp32tl-runner: virtual station for 'SSID' (MAC), its network on the socket
```

The runner parses the spec with `StaConfig::parse` and prefixes its errors with `--wifi-sta: `.
It refuses `--wifi-sta` twice, or alongside `--wifi-nearby` without `--wifi` (those networks need a
virtual AP). `eth_tx`, `eth_rx` and `stats.wifi` use the existing relay; without `--wifi`, `wifi_ap`
is a protocol error because there is no virtual AP to switch. Identical DHCP requests held before association occupy one pending queue entry;
once handed to esp32sim, subsequent retries are separate requests.

The classic ESP32, the ESP32-S3, the ESP32-C3 and the ESP32-C6 have the virtual station; on the
ESP32-P4 and the ESP32-S31 `--wifi-sta` is a usage error, as `--wifi` is, with the same reason:
`--wifi-sta: esp32p4 has no Wi-Fi in esp32sim`, and `--wifi-sta: esp32s31 has no Ethernet relay in
esp32sim` (the S31's station exists in esp32sim, but not the Ethernet relay the harness's network
needs). Open and WPA2-PSK are supported; explicit leave/rejoin controls, hidden
SSID probes, WPA3-SAE and required PMF are not, and wait on upstream support. An access point that
asks for WPA3-SAE alone, or requires PMF, is not joined: esp32sim's `[emu] wifi-sta:` line says
why, as `'myssid' is WPA3-SAE only, which the station does not take: not joining`. The station
sends the access point a keep-alive, a null data frame, once it has sent nothing for 8 s, so the
device does not disassociate an idle station as inactive; it leaves after 3 s without a beacon and
joins again when the beacons come back. DHCP and lease expiry belong to the harness, not the
runner: in relay mode esp32sim's station neither takes nor renews a lease of its own. esp32sim's `[emu] wifi-sta:` diagnostic remains in stderr,
including frames accepted by the relay but lost because the station subsequently left.

In relay mode the upstream diagnostic's `lease none` refers to esp32sim's disabled DHCP host,
not to the harness: read `network.lease` for the address the test acquired. A last join failure
is shown while the station is listening between attempts; during a new handshake the line
shows `Handshake` and its attempt count instead.

### With an access point as well

`--wifi` and `--wifi-sta` together put both roles on the air, for a guest in AP+STA: its station can
join the access point while the virtual station joins the guest's own. The start-up lines are:

```text
esp32tl-runner: virtual station for 'SSID' (MAC), esp32sim's own host on the guest's network
esp32tl-runner: Wi-Fi access point 'SSID' bssid BSSID channel N (WPA2-PSK), its network on the socket
```

The network on the socket is the access point's alone: `eth_tx` and `eth_rx` are the frames of the
guest's station. The virtual station is esp32sim's own host on the guest's network, which takes a
lease from the guest's DHCP server and answers ARP, so here `[emu] wifi-sta:` names its lease. None of its
frames reaches the peer, which has its joins and leaves as `wifi_link`. `wifi_ap` and `wifi_sta` switch the two apart
([protocol, 5.29](../protocol.md#529-wifi_sta-ext-apsta)): the station stays joined while the access
point leaves and comes back, and tells the guest when it leaves itself. `--wifi-nearby` is allowed.

A station that is switched off has its `[emu] wifi-sta:` line then, with its joins, its lease and why it
never joined, ending `; then switched off by the peer`, unless it never heard the guest's access point.
The line at the end of the run is for the time since it was last switched on, or, with the station off,
for what stands in its place: `'SSID (off the air, as the peer switched it)' Listening, 0 joins in 0
attempts`. The access point's counts in `[emu] wifi:` are of the whole time since power-on.

A `mac` that is the access point's BSSID is a usage error: `--wifi-sta: its MAC 02:53:49:4d:00:01 is
the access point's BSSID`. The chips are those that have each role, the classic ESP32, the S3, the
C3 and the C6; on the P4 and the S31 the run is refused with the reason for `--wifi`
([decision](../decisions/harness.md#one-test-has-a-virtual-access-point-and-a-virtual-station-whose-host-is-esp32sims)).
