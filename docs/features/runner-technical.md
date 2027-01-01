# esp32tl-runner: how it works

The crate is `runner/`, package `esp32tl-runner`:

| Module | What it does |
|---|---|
| `runner/src/main.rs` | setup, the run without a peer, and the start and report of the run with one, generic over the chip |
| `runner/src/chip.rs`, `runner/src/chip/{esp32,esp32s3,esp32c3,esp32c6,esp32p4,esp32s31}.rs` | the chips of `--chip` ([below](#chips)): each one's `Profile`, its `Target` for the setup and its `Guest` for the run loop |
| `runner/src/cli.rs` | the command line |
| `runner/src/socket_board.rs` | `SocketBoard`, the `BoardModel` on the chip's pins with `--board`: it records what the guest does, with its bus cycle, for the run loop, holds the GPIO levels the peer drives for the chip to take, hands SPI transactions to the SD card slot, gives it [the board's clock](#the-boards-clock), and records what the peer's fault rules did |
| `runner/src/sd_card.rs` | `SdCard`, an SD card in SPI mode, with the peer's fault rules; `Slot`, the slot of `--sd-spi` and the card in it, which the peer's `sd_card` empties and fills; and `CardBoard`, the board that holds the slot alone without `--board` |
| `runner/src/session.rs` | `Session`, the run loop with a peer: slices, turns, coalescing, pacing, warnings, the Wi-Fi station's Ethernet frames and access point with `--wifi`, the SD card going in and out with `--sd-spi`, `stats` |
| `runner/src/event_stop.rs` | `EventStop`, the request the board's and the forwarder's callbacks make to end the slice at the guest's first event, and `STOP_WITHIN`, how far past the event `run` may go |
| `runner/src/card_wait.rs` | `CardWait`, whether the guest polls a card that cannot answer yet closely enough to be stalled, with `--sd-stall` ([below](#a-guest-that-polls-a-delayed-card)) |
| `runner/src/hci.rs` | `Forwarder`, the `HciController` of `--bt` in esp32sim's VHCI session: it keeps the guest's H4 packets with their bus cycle for the run loop and hands the guest the peer's; `Images`, the `--bt` ELFs, whose hooks follow the app the bootloader started; `sha256`, of each ELF file |
| `runner/src/protocol.rs` | the wire format: time conversion, base64, parsing the peer's messages and writing the runner's |
| `runner/src/transport.rs` | `SocketLink`, the Unix or TCP socket: buffered NDJSON writes, line reads, the signal flag and the time limits |
| `runner/src/parent.rs` | `watch`, the thread of `--parent-fd`: at end of file on the parent's pipe it sets the signal flag, so that the run ends as with the peer gone ([below](#interfaces)) |

Each module's unit tests are in a `tests.rs` of its own: `runner/src/tests.rs` for `main.rs`,
`runner/src/<module>/tests.rs` for the others. It drives esp32sim through its chip crates,
`esp32` (the classic chip), `esp32s3`, `esp32c3`, `esp32c6`, `esp32p4` and `esp32s31`, and `esp-soc` (the machine, `Soc`, `Stop`, `BoardModel`, `SpiPins`,
`UartRoute`, the Wi-Fi access point and station link of `esp_soc::wifi`, the VHCI session and
`HciController` of `esp_soc::ble`, and the JSON parser
`esp_soc::json` the protocol module reads with), and takes the
SD card's image store from a third, `esp-periph` (`esp_periph::sdmmc::{SdStore, FileStore}`). esp32sim lines below are at
its pin, `cb4bdb4`.

## Data flow

`main` runs these steps in order:

1. **Parse.** `cli::parse` reads the arguments after the program name into `cli::Opts`, or
   returns `cli::Error::Help` (usage on stderr, exit 0) or `cli::Error::Usage` (exit 2 through
   `usage_error`). Flags are read in order; the first bad one is reported. After the loop it
   checks, in this order, that `--chip` was given and names a chip of `chip::ALL`, that
   `--max-seconds` was given,
   that there is at least one `--flash-at`, that `--sd-rw` comes with `--sd-spi`, that `--sd-stall`
   comes with `--sd-spi` and `--board`, that
   `--wifi` comes with `--board` and its `--wifi-nearby` specs parse and differ from the access
   point (`--wifi-nearby` without `--wifi` is refused there too), that `--bt` comes with
   `--board`, that `--bt` and `--no-bt` are not both given, that `--no-bt` comes with `--board`,
   that `--realtime` does, that `--console socket` or `both` comes with `--board`, that
   `--psram-mb` is a size of the chip's `Profile::psram_mb` or 0, and last (`unsupported`) that
   the chip has `--wifi`, `--wifi-sta`, `--bt`, `--no-bt`, `--sd-spi` and `--i2c-device` when
   they are given. The pins of `--sd-spi` are checked against the chip's `Profile::gpios` and
   `Profile::input_only` once the chip is known. Right after the `--sd-stall` check come the
   `--i2c-device` specs, each against the same masks (`i2c_device`), then that no two devices
   share an address on one bus, and that `--i2c-device` comes with `--board`.
   A `--wifi` spec is checked as the flag is read (`access_point`: esp32sim's `ApConfig::parse`,
   then no `epoch`); `cli::Wifi` keeps the spec as given, since
   `ApConfig` has no `PartialEq`, and `Wifi::access_point` parses it again each time a fresh access
   point is made. The `--wifi-nearby` specs become `BeaconAp`s through `BeaconAp::parse_all`.
2. **Make the slot**, with `--sd-spi` (`slot`): an empty `Slot` on the wiring; with `--sd-rw`,
   `Slot::insert_file` opens the image for reading and writing with `FileStore::write_through`,
   `SdCard::new` checks its size, and the `SD card on` line goes to stderr, else the
   `SD card slot on ...: empty` line. The slot is a `sd_card::Shared` (`Rc<RefCell<Slot>>`),
   which the board, the session (`Options::card`) and `main` hold. With `--i2c-device`,
   `i2c_devices` reads each contents file, makes an `i2c::Device` of it (refused, exit 2, when it is
   longer than the device), prints the `I2C device` line, and shares the devices as an
   `i2c::Shared` (`Rc<RefCell<i2c::Devices>>`), which the socket board
   (`SocketBoard::with_i2c`, with the chip's `Profile::i2c_buses`) and the session
   (`Options::i2c`) hold.
3. **Set up.** `main` selects the chip's `Profile` (`chip::select`) and calls `go::<T>` with the
   chip's machine type, `esp32::Machine`, `esp32s3::Machine`, `esp32c3::Machine`,
   `esp32c6::Machine`, `chip::esp32p4::P4<RevGe3>` or `P4<RevLt3>` (`main::p4_rev3` reads the
   header at flash address 0x2000 from the last `--flash-at` file that covers it and the first
   24 bytes of every other file, and asks `chip::esp32p4::rev3`), or
   `chip::esp32s31::S31`; `setup::<T>` returns the machine at the reset vector. The steps below are
   the classic chip's; [Chips](#chips) says where the others differ.
   - `Target::new(flash_size)`: `esp32::machine(MAC, flash_size)` with `MAC` =
     `24:6f:28:00:11:22`, the MAC esp32sim's CLI gives the classic chip (`cli/src/lib.rs`), so a
     run here and the same run in esp32sim agree. `esp32::machine` also reads esp32sim's debug
     switches from the environment.
   - `m.bus.set_flash_size(flash_mb << 20)`: the JEDEC capacity the guest reads follows the size,
     as in esp32sim. The CLI allows only powers of two, because the guest reads the capacity as
     one (`esp32/src/soc.rs`, `set_flash_size` stores `trailing_zeros`); any other size would boot
     into a flash-size mismatch instead of failing at the command line.
   - `m.bus.set_psram_size(psram_mb << 20)` when `--psram-mb` is not 0.
   - With `--board`, `m.bus.board` becomes a `SocketBoard` holding a `socket_board::Shared`
     (`Rc<RefCell<Recorder>>`) that the run loop holds too, and the slot if there is one; without
     `--board` it becomes a `CardBoard` holding the slot, or with no slot stays the machine's
     default board, esp32sim's `--board none`. Then `m.bus.attach_board_devices()`, which reads
     `uses_uart_pins` and so makes the bus call `uart_tx` on every TX FIFO write.
   - With `--wifi` ([below](#wi-fi)): `Guest::wifi_access_point` attaches the access point and the
     networks around, `m.bus.set_ethernet_relay(true)` puts the station link in relay mode, and
     the `Wi-Fi access point` line, then one `Wi-Fi network around` line per `--wifi-nearby`, go
     to stderr.
   - The ROM: `--rom`, else `find_rom` (below). `m.load_rom`, then the `ROM` line on stderr.
   - Each `--flash-at` file, in command-line order: read whole, `m.write_flash(offset, data)`,
     then the `flash` line. Nothing checks that files overlap; a later one overwrites.
   - With `--bt` ([below](#bluetooth-the-guests-hci-on-the-socket)): `bluetooth` parses each ELF
     and takes its SHA-256, installs esp32sim's VHCI hooks over the first's symbols, puts the
     `Forwarder` in esp32sim's session, has esp32sim keep its `[ble]` lines for the run loop,
     checks that esp32sim takes the hooks of every other ELF (`Images::check`), and prints the
     `Bluetooth controller on the socket` line for each.
   - With `--no-bt` ([below](#no-bluetooth-controller---no-bt)): `no_bluetooth` parses the ELF and
     puts an esp32sim stub at its `esp_bt_controller_init`, or prints that it has none.
   - `m.boot_rom()` (core 0 to the reset vector); `m.console.mask = CONSOLE_UART0` (`2`, bit 1 of
     `Console::mask`: UART0 only to stdout, not USB-CDC or UART1/2), `CONSOLE_USB` (`1`, bit 0:
     the USB-Serial/JTAG controller only) with `--console-port usb`, or `0` with
     `--console socket`; and
     `m.max_cycles = (max_seconds * opts.chip.cpu_hz as f64) as u64`. `cpu_hz` is the chip's
     `Soc::CPU_HZ`, 240 000 000 on the classic chip (`esp32/src/periph.rs`), the fixed reference
     `bus.cycles()` counts at, so `max_cycles` is emulated time whatever clock the guest switches
     to.
4. **Run.** Without `--board`, `chip::run_free`: the wall clock starts here, after setup. `m.run(u64::MAX)`
   runs until a `Stop`; `m.drain_console()` then flushes what the guest printed, so it comes out
   before the runner's own line. On `Stop::SwReset` the runner calls `Guest::chip_reset`, which
   is `m.reboot()` and what the chip's reset leaves wrong in esp32sim put right (the S31's
   [reset-reason hint](#the-reset-reason-hint)), prints the `chip reset` line with the
   cause `reboot()` returns, and runs again, from the reset vector as
   the chip would. Any other `Stop` returns. `Stop::Halted` is what `Machine::run` returns once
   `bus.cycles() >= max_cycles` (`esp-soc/src/machine.rs`).

   With `--board`, `run_with_board`: with `--parent-fd N` it first starts `parent::watch(N)`,
   which fails with exit 2 when `N` is not an open descriptor or not a pipe; then it connects with
   `SocketLink::unix(path)` or `SocketLink::tcp(address, --peer-timeout)`, which tries every address
   the name resolves to with `connect_timeout` and sets `TCP_NODELAY`; a failure prints the
   `end: cannot connect` line and exits 4. Only then does it install the signal handlers (see Interfaces)
   and make `--peer-timeout` the write limit, and the wall clock starts. Then
   `session::Session::run` ([below](#the-session)), and `m.drain_console()`.
5. **Report.** With a slot, its `SD card:` line first, from `Slot::stats` and the counts of
   cards put in and taken out. Without `--board`, the stop line, with `stop_name(&stop)`, `m.seconds()` (bus
   cycles / `CPU_HZ`), the wall time and `m.reboots`; `Halted` exits 0, anything else prints the
   stop's `Debug` and exits 1. With `--board`, the `end` line, with the cause from `session::End`,
   `m.seconds()`, the wall time, `stats.resets` and `stats.turns`, and the exit code of
   `End::exit_code`.

`find_rom(name)` follows esp32sim's lookup (`cli/src/lib.rs`, `find_rom`), with two differences: an
entry of `esp-rom-elfs/` must hold `name` as a file, where esp32sim takes any path there that
exists, and `HOME` is read with `var_os`, so it need not be valid UTF-8. The lookup:
`$ESP32SIM_ROM_DIR/name` if that is a file, as in esp32sim; otherwise every entry of
`$HOME/.espressif/tools/esp-rom-elfs/`, sorted by path and tried last first, the first one with
`name` in it as a file. No `HOME`, or no such directory, is no ROM. `name` is the chip's
`Soc::ROM_ELF`: `esp32_rev300_rom.elf`, `esp32s3_rev0_rom.elf`, `esp32c3_rev3_rom.elf`,
`esp32c6_rev0_rom.elf`, `esp32p4_rev300_rom.elf` (P4 rev ≥ 3), `esp32p4_rev0_rom.elf` (P4 rev < 3)
or `esp32s31_rev0_rom.elf`.

## Chips

`chip::Profile` is what the protocol and the run loop need to know of a chip: `name` (`--chip` and
`chip` in `hello`), `title` (in messages), `cpu_hz`, `gpios` and `input_only` (masks), `uarts`,
`uart_pins` (whether esp32sim tells the board UART bytes and routes), and what esp32sim models on it
that a flag asks for (`sd_spi`, `wifi_station`, `wifi`, `bt`, `usb_serial_jtag`, `psram_mb`), with
`no_wifi`, why a chip without `wifi` refuses `--wifi` and `--wifi-sta`. Deep sleep is no flag: a
chip whose `Guest` does not step through it (`sleeps_through`, `false` by default) has it as
esp32sim does, which on the P4 and the S31 never wakes; the classic ESP32, the S3, the C3 and the C6
step through it and report it ([below](#deep-sleep-on-each-chip)). `chip::ALL` lists the six. One
process runs one chip, so `main` selects its profile once (`chip::select`, a `OnceLock`) before
anything reads it, and `chip::selected()` is the classic chip's until then, as in the unit tests:
`protocol::ns`, `protocol::cycles` and
`protocol::hello` read the selected chip's clock and name, and the session checks the peer's
`hello` and `watch` against it.

`chip::Target` is the setup of a chip's machine, implemented for each esp32sim `Machine` type: `new`
(the MAC esp32sim's CLI gives the chip, the flash size), `set_psram_size`, `install_board`,
`attach_wifi`, `forward_bt`, `wifi_report` and `after_reset` (which only the S31 implements);
`machine()` reaches the
`esp_soc::Machine` the chips share (`load_rom`, `write_flash`, `boot_rom`, `run`, `reboot`,
`console`, `max_cycles`). `Guest`, for the run loop, is implemented for each machine type too.
`chip::ap_on_air`, `chip::ap_leave` and `chip::flash_without_trampoline` hold what the four chips
with a radio share, and each of their `Guest`s calls them: all four use esp_soc's `StationLink`
and, but for the C6, esp_soc's VHCI `Ble`, so the classic chip's tests of the access point leaving and of the flash
dump in `runner/src/session/tests.rs` cover the code the others run. `flash_without_trampoline`
takes what `SocBus::flash_patch` gives on each of the four, the offset of the trampoline and the
code under it (`Ble::original_flash`: `esp32/src/soc.rs:204`, `esp32s3/src/soc.rs:162`,
`esp32c3/src/soc.rs:138`, `esp32c6/src/soc.rs:125`); on the C6 that is the only way to the copy,
which its crate keeps `pub(crate)`. The runner touches that copy on none of them, and esp32sim
handles it the same way on all four: `SocBus::write_flash` puts a host's bytes that fall under the
trampoline into the copy, and `SocBus::restore_flash_patch` writes the copy back into the flash and
drops it.

| | `esp32` | `esp32s3` | `esp32c3` | `esp32c6` |
|---|---|---|---|---|
| MAC (`Target::new`) | `24:6f:28:00:11:22` | `44:1b:f6:75:dc:e0` | `60:55:f9:00:11:22` | `dc:1e:d5:6e:8c:dc` |
| UART type | `ClassicUart` around esp_periph's `Uart` | esp_periph's `Uart` × 3 | `Uart` × 2 | `Uart` × 2 |
| Wi-Fi link | `periph.wifi.link` | `periph.wifi.link` | `periph.wifi.link` | `periph.wifi_mac.link` |
| What `power_on_reset` zeroes | DRAM, IRAM, cache RAM, RTC fast and slow | `DRAM_LOW..DRAM_HIGH`, `IRAM_LOW..IRAM_HIGH`, RTC fast and slow (`esp32s3::bus`) | DRAM, IRAM, RTC memory (`esp32c3::bus`) | `SRAM_LOW..SRAM_HIGH`, `LP_SRAM_LOW..LP_SRAM_HIGH` (`esp32c6::bus`) |
| Its RTC registers after `power_on_reset` | a new `ClassicRtc` | a new `RtcCntl`, keeping the board's analog inputs; then `Peripherals::route_usb_phy`, which gives the internal USB PHY back to USB-Serial/JTAG, as the new RTC_CNTL_USB_CONF says, where esp32sim's `reboot` had routed it by the old one | a new `RtcCntl`, keeping the board's analog inputs | a new `LpSys` |
| The reset-reason hint (`RESET_HINT`, [below](#the-reset-reason-hint)) | `0x3ff4_80b8`, kept by `reboot` | `0x6000_80c8`, kept | `0x6000_80c0`, kept | `0x600b_1018`, kept |
| Deep sleep: what says the chip is in it | `RtcCntl::deep_sleep` of its `ClassicRtc`, both cores parked (`chip::esp32::in_deep_sleep`) | `RtcCntl::deep_sleep`, both cores parked (`chip::rtc_cntl`) | `RtcCntl::deep_sleep`, the core parked | `LpSys::deep_sleep`, the core parked |
| Deep sleep: what keeps it from long steps | RTC_CNTL_WDTCONFIG0 (`0x8c`) enabled without `WDT_PAUSE_IN_SLP` | RTC_CNTL_WDTCONFIG0 (`0x98`), a frame in the radio's queue or the relay, a running RGB panel | RTC_CNTL_WDTCONFIG0 (`0x90`), a frame in the radio's queue or the relay | a frame in the radio's queue or the relay; esp32sim's LP watchdog counts nothing |
| Deep sleep: the alarm `sleep_until` stops short of | SLP_TIMER0/1 with `RTC_TIMER_TRIG_EN` in WAKEUP_ENA, a target of 0 never written | SLP_TIMER0/1 with MAIN_TIMER_ALARM_EN and `RTC_TIMER_TRIG_EN` | the same | LP_TIMER_TAR0_LOW/HIGH with MAIN_TIMER_TAR_EN0 and `PMU_LP_TIMER_WAKEUP_EN` in `LpSys::wake_ena` |
| `deep_sleep()`: the wakes | WAKEUP_ENA, `chip::esp32::rtc::WAKES`: `ext0`, `ext1`, `timer`, `touch`, `ulp` | WAKEUP_ENA, `chip::esp32s3::WAKES`: `ext0`, `ext1`, `timer`, `touch`, `ulp` (ULP FSM or RISC-V) | WAKEUP_ENA, `chip::esp32c3::WAKES`: `gpio`, `timer` | PMU_SLP_WAKEUP_CNTL2 as entry kept it (`LpSys::wake_ena`), `chip::esp32c6::WAKES`: `ext1`, `gpio`, `timer`, `ulp` (LP core) |
| `flash()` without the trampoline | yes | yes | yes | yes |
| `write_flash()` into the code under the trampoline | yes | yes | yes | yes |
| `uptime()` | TIMG0's LACTCONFIG and LACTLOAD through `Device::read` on `periph.timg[0]` (`chip::esp32::lact`): `Counting`, LACTLOAD's 64 bits and a tick of LACT_DIVIDER times `lact::apb_tick`, 3 or 6 bus cycles | `chip::systimer_uptime` on `periph.systimer`, 15 bus cycles a tick | the same, 10 a tick | the same, 10 a tick |

The ESP32-P4 and the ESP32-S31 (`chip::esp32p4`, `chip::esp32s31`) have no radio in esp32sim's
models that the runner can use, and their buses call none of the board's UART or SPI pin hooks:

| | `esp32p4` | `esp32s31` |
|---|---|---|
| Machine | `chip::esp32p4::P4<R>`, `esp_soc::Machine<esp32p4::Esp32p4<R>>`, `R` = `RevLt3` or `RevGe3` by the images' headers (`chip::esp32p4::rev3`) | `chip::esp32s31::S31`, a struct around `esp32s31::Machine` with the console's input queue and the pads last reported |
| MAC (`Target::new`) | `30:ed:a0:00:11:22` | `10:20:30:40:50:60` |
| Setup in `Target::new` | `machine_rev::<R>`, `set_flash_size` | `set_flash_size`, `BoardInputs::devkit_sized(flash)` (a W25Q part of the flash's size; without it ESP-IDF aborts at start-up), strap `0x10` (SPI_FAST_FLASH_BOOT), `observe_gpio(true)` |
| `set_psram_size` | `SocBus::set_psram_size` | `S31Bus::set_psram_size`, and the board inputs' `psram_bytes`, which esp32sim applies again after every reset |
| UARTs | `periph.uart` × 2; every `uart_route` is `chip::no_uart` | `periph.uart0` alone; every `uart_route` is `chip::no_uart` |
| The console's output (`take_uart0_console`) | `Console::uart0`, which `drain_console` fills inside `run` | the same |
| The console's input (`uart0_console_input`) | `SocBus::uart_input(0, …)`: into the RX FIFO as far as it has room, the rest in esp32sim's queue, released at the baud rate; `uart0_console_takes` is `SocBus::uart_input_room(0)`, so that the run loop keeps what that 64 KiB queue would drop | kept in `S31::rx`; `run_until` runs to where the next byte is due and `feed_console` puts it into the FIFO through `S31Bus::uart_input` if the FIFO has room (`RX_FIFO`, 128) and UART0 takes it (it refuses with its clock or receiver off, and the byte stays), then waits a character time, ten bits at `uart_baud()` (`DEFAULT_BAUD` 115200 without one); a reset empties it |
| GPIO output to the board | the bus's `gpio_output_at` at each level change; after every `run`, `run_until` also hands it the pads' `enable` and `out` with no change, which the socket board reports only if they differ | after every `run`, `report_gpio` hands it each change of `take_gpio_events` (cycle, pin, level) of a pin the chip drove before or drives after, with `Pads::drive` at the run's end, then the enable and output if they changed |
| `take_gpio_inputs` | `gpio_set_input`, and the GPIO's own `release_input` (the P4's `SocBus::gpio_release_input` is the trait's no-op) | `gpio_set_input`, `gpio_release_input`, then drops the pad events they caused |
| What `power_on_reset` zeroes | `L2MEM_LOW..L2MEM_HIGH`, `TCM_LOW..TCM_HIGH`, `LP_RAM_LOW..LP_RAM_HIGH` (`esp32p4::bus`), after `reboot`, which keeps them; the ROM is loaded again | nothing more: esp32sim's `reboot` makes `S31Bus` again, SRAM and LP memory with it, and reloads the ROM it kept |
| Its LP registers after `power_on_reset` | a new `LpAon`, reset cause POWERON | `SocBus::set_reset_cause(1)` |
| The reset-reason hint (`RESET_HINT`, [below](#the-reset-reason-hint)) | `0x5011_0044`, kept by `reboot` | `0x2070_0044`, zeroed by `reboot`: `chip_reset` writes it back |
| `uptime()` | `esp32p4::systimer_uptime` on `periph.systimer.st`: as `chip::systimer_uptime`, at 22.5 bus cycles a tick (`SYSTIMER_HALF_TICK`, the XTAL divider of the clock tree times 5, in half cycles), the zero to within 23 | `Stopped`, the trait's default: `SystimerS31` keeps its divider private, so the runner sends no `uptime` |
| Refused at the command line | `--wifi`, `--wifi-sta`, `--bt`, `--no-bt`, `--sd-spi` | the same |
| `--psram-mb` | 16 or 32 | 16 |

Every `--flash-at` image goes through `Soc::check_image` before it is written: the P4's refuses an
image for the other revision (`esp32p4::soc::check_image`), the other chips' take every image.

With `Profile::uart_pins` false, `main` sets `session::Options::uart0_stream` unless
`--console-port usb`: the run loop then takes the console from `Guest::take_uart0_console` at
every slice boundary into an `Item::StreamConsole` stamped with the boundary's cycle, as it does
the USB-Serial/JTAG console's, and accepts `console_rx`, which goes to
`Guest::uart0_console_input` when it comes due, as far as `Guest::uart0_console_takes` allows and
the rest before later slices, or to `stats.console_rx_lost` with the supply off.

The S3's bus defers device time (`tick_pending`, `flush_ticks`): its `Guest::run_until` calls
`flush_ticks` after `run`, so that what the run loop reads at a slice boundary (routes, GPIO,
Ethernet frames) is current, and whatever the run loop hands the peripherals (a byte, a frame, the
access point) is followed by `refresh_tick_budget`, as esp32sim's own host inputs are
(`esp32s3/src/soc.rs`, `uart_input`, `gpio_set_input`). The C3's and the C6's buses do not defer.
On the C3 and the C6, which have two UARTs, `uart_route(2)` is a route without pins or baud
(`chip::no_uart`), and a byte or a frame error for UART2 is dropped; the run loop's arrays stay
three wide (`session::PORTS`).

`stop_name` matches every `Stop` variant explicitly, with no catch-all arm, so a variant added
upstream fails the build instead of being reported under another name.

### The SD card

esp32sim's classic SPI masters hand each transaction to the board: once its command, address and
MOSI bytes are known, from the W registers or the DMA out-link, `run_gp_spi`
(`esp32/src/bus.rs:598-662`) calls `spi_transfer_pins(host, pins, tx, rx_len)` on a board whose
`uses_spi_pins` is true, and puts the bytes it returns into the W registers or the DMA in-link.
`SpiPins` carries the routes at that moment: the pads the master's SCLK and MOSI signals drive,
the pad its MISO signal is read from, and as `cs` every low, enabled output among GPIO 0 to 33,
which is how a software CS, a GPIO the driver sets low, shows (`esp32/src/periph.rs:460-473`).
`SocketBoard` and `CardBoard` answer `uses_spi_pins` with true when they hold a slot and pass the
transaction to `Slot::transfer`, which hands it to `SdCard::transfer` when the slot holds a card
and returns 0xff for every byte when it is empty. With `uses_spi_pins` false, esp32sim's default
`spi_transfer` returns 0xff too, so an empty slot and no slot look the same to the guest.

`SdCard::transfer` returns 0xff for every byte unless the card's SCLK pin is in `sclk` and its CS
pin in `cs`. It then clocks `max(tx.len(), rx_len)` bytes through `exchange`, MOSI 0xff past the
end of `tx` or when the card's MOSI pin is not in `mosi`, and keeps the card's bytes only when
`miso` is the card's MISO pin. Byte `i` of the answer is the card's byte while byte `i` of `tx`
comes in: a transaction is taken as full duplex, as ESP-IDF's `spi_master` makes one by default.
A half-duplex read (MOSI phase, then MISO phase) would see the card's bytes one phase early; no
SD driver uses one.

`exchange` sends the next byte of `out`, the card's queue, 0xff when it is empty, then takes the
byte that came in according to `phase`:

| Phase | What an incoming byte does |
|---|---|
| `Command` | Starts or continues a 6-byte command; a first byte must have `01` in its top bits. A whole command runs `command` |
| `Reading { next }` | As `Command`; when `out` runs dry and the byte coming in neither starts nor continues a command, block `next` is queued (CMD18) |
| `Awaiting { lba, multi }` | 0xfe (CMD24) or 0xfc (CMD25) starts a block, 0xfd ends a CMD25; a command byte as in `Command` |
| `Receiving { lba, multi, buf }` | Collects 512 data bytes and 2 CRC bytes, then writes the block and queues the data response |

`command` checks the CRC7 of CMD0 and CMD8 always and of every command once CMD59 has turned
checking on, and answers a bad one with R1 `COM_CRC_ERROR`. Until the first CMD0 with a good CRC
the card is in SD mode and answers nothing. Every command clears `out` and returns the phase to
`Command`, which ends a read in progress (CMD12) and a write still waiting for its token. The
answer starts with one 0xff (N<sub>CR</sub>), then R1, with `IDLE` set until ACMD41 has finished.

| Command | Answer |
|---|---|
| CMD0 | R1 `IDLE`; initialisation, CRC checking and the erase range start over |
| CMD8 | R7: R1, then `00 00 VCA PATTERN`, VCA 1 when VHS is 1 (2.7-3.6 V), else 0 |
| CMD55, then ACMD41 | R1; with CMD8 accepted and HCS (bit 30) set, the first ACMD41 answers `IDLE` and the next one finishes initialisation (`INIT_POLLS` = 1, as esp32sim's card); without them the card stays idle |
| CMD58 | R3: R1, then the OCR, `0x00FF8000` before initialisation and `0xC0FF8000` (ready, CCS) after |
| CMD59 | R1; bit 0 of the argument turns CRC checking on or off |
| Any other command before initialisation | R1 `IDLE \| ILLEGAL_COMMAND` |
| CMD9, CMD10 | R1, then the CSD or the CID as a data block |
| CMD12 | a stuff byte, then R1 (ESP-IDF looks for R1 after the stuff byte) |
| CMD13 | R2: R1, then 0 |
| CMD16 | R1: blocks are 512 bytes whatever the argument |
| CMD17, CMD18 | R1, then the block at the argument (a block address) as a data block; CMD18 goes on to the next block until a command comes, and a block past the end is an error token `0x08`; a start past the end is R1 `PARAMETER_ERROR` |
| CMD24, CMD25 | R1, then `Awaiting`; a start past the end is R1 `PARAMETER_ERROR` |
| CMD32, CMD33, CMD38 | R1; CMD38 erases the range to zeros (`SdStore::erase`), or answers `ERASE_SEQ_ERROR` without one, `PARAMETER_ERROR` for an end before the start |
| ACMD13 | R2, then the SD status as a 64-byte data block |
| ACMD22 | R1, then the number of blocks the last CMD24 or CMD25 wrote |
| ACMD23, ACMD42 | R1 |
| ACMD51 | R1, then the SCR as an 8-byte data block |
| Anything else, CMD5, CMD52 and CMD6 among them | R1 `ILLEGAL_COMMAND` |

A data block is one 0xff (N<sub>AC</sub>), the token 0xfe, the data and its CRC16, big-endian.
An application command index the card does not define is taken as the standard command of that
index. A block that comes in is answered with its data response, `0x05` accepted, `0x0b` with a
bad CRC16 while checking is on, `0x0d` past the end or when the image cannot be written, on the
byte after its CRC; without a fault rule the card is never busy after it. A CMD25 waits for the
next token after any of them.

The registers (SD Physical Layer Simplified Specification, chapter 5):

| Register | Contents |
|---|---|
| CID | MID 0, OID `ES`, PNM `SIMSD`, PRV 1.0, PSN from the image's size (esp32sim's formula), MDT 2024-01, CRC7 |
| CSD | version 2.0: TAAC 1 ms, NSAC 0, TRAN_SPEED 25 MHz, CCC `0x135` (classes 0, 2, 4, 5 and 8), READ_BL_LEN 9, C_SIZE from the image, ERASE_BLK_EN 1, SECTOR_SIZE 127, R2W_FACTOR 4, WRITE_BL_LEN 9, CRC7 |
| SCR | structure 1.0, SD_SPEC 2 with SD_SPEC3, DATA_STAT_AFTER_ERASE 0, security 2.00 (SDHC) or 3.00 (SDXC, above 32 GiB), bus widths 1 and 4, no CMD23 |
| SD status | bus width 1, speed class 10, AU 4 MiB, erase fields 0 |

Without class 10 in CCC, ESP-IDF's `sdmmc_enable_hs_mode` does not send CMD6, and the card stays at
default speed. The image goes through esp32sim's `FileStore::write_through`: each 512-byte block
is a seek and a read or write of the file, with no cache, so the file holds every accepted block
at once.

`SdCard::power_off`, which the session reaches through `Slot::power_off` when the peer switches
the board's supply off
([protocol 5.17](../protocol.md#517-power-ext-105)), puts the card back as it was when it was
inserted: out of SPI mode, uninitialised, CRC checking off, no erase range, `Command` phase, the
command in progress and `out` emptied. A block in `Receiving` is dropped with its phase; every
block written before it is in the image, but for one still under a delay whose rule has the old
block come back ([below](#a-write-the-power-goes-in)). `power_off` takes the cycle of the cut for
that, and returns the block the card lost, if any. `Slot::remove` calls it too: a card taken out has
no power. A reset of the chip alone (`chip_reset`, or one the guest asks for) leaves the card as it
is, and the host's CMD0 finds it where it was. A pending read response (`access`) and a busy time
(`busy`) end with the power and survive a chip reset; the peer's fault rules stay through both
([below](#fault-rules)).

#### Fault rules

With `--board`, the peer's `sd_fault` and `sd_clear`
([protocol 5.20](../protocol.md#520-sd_fault-sd_clear-sd_op-and-sd_lost-ext-107-445)) reach the slot
through the run loop's input queue: `Session::apply_inputs` calls `Slot::install(Fault)` and
`Slot::clear(Option<&[u64]>)` at the slice boundary where they come due, which pass them to the card
in the slot, or keep them while it is empty. `Slot::remove` takes the rules back from the card that
goes, and `Slot::insert` hands them to the next one, with the slot's clock: the rules are the
test's, and stay until spent or cleared. A delayed read and a busy time are the card's own, and end
with its power. A `Fault` is the rule's `id`, `op` (`Op::Read`, `Op::Write`, `Op::Erase`), `action`
(`Action::Error`, `Action::Delay(ns)` or `Action::Observe`), `power_loss` (`Option<Left>`,
`Left::Old` or `Left::Unreadable`, for a delayed write), `blocks` (`Option<(first, last)>`) and
`count` (`Option<u64>`, operations left). `install` appends it to `faults`; `clear` removes the ones
with those ids, or all.

`SdCard::meet(op, lo, hi)` is asked when an operation starts and returns the rules it meets
(`Met`): of the rules in `faults` with that `op` whose `blocks` overlap `lo..=hi`, the last one
whose action is not `Observe` (`rposition`), and every one whose action is `Observe`, each as its
`id` and action, in their order in `faults`, which is the order the peer gave them. It counts the
operation down in each, removes a rule when its count reaches 0, adds to `stats.faults` when a
rule that fails or delays met it and to `stats.observed` when one or more that observe did.
`Met::action` is the action of the rule that fails or delays, if any: what the card does, and
`Met::power_loss` that rule's `id` and `power_loss`, if it has one. An `Observe` rule never takes an
operation away from a rule that fails or delays it, whichever was given last, and changes nothing
the card sends or when: the bytes and the image are those of the card without it
(`a_rule_that_observes_changes_nothing_and_reports_what_it_meets`). The operations and where they
ask:

| Operation | Where | With `Error` | With `Delay(ns)` |
|---|---|---|---|
| Read | `start_read(lba)`: CMD17, CMD18's first block, and `next_block` for each next one, which `exchange` does not call for a byte of a command, so that a CMD12 begins no block and meets no rule | sets `access` to send `ReadResponse::EccError` (`0x04`) after 1 ms and stops CMD18 from advancing (`Phase::Command`) | sets `access = (now + cycles(ns), ReadResponse::Block(lba))`; `next_block` reads and queues the block once `now` has reached it, and `out` stays empty, so MISO reads 0xff, until then |
| Write | `block_in`, after the CRC and range checks | data response `0x0d`, the image not written | the block is written (`write_block`), then `busy = Busy { until: now + cycles(ns), programming }` if it was accepted |
| Erase | CMD38, over `lo..=hi` | none: the protocol refuses it | the range is erased, then `busy` as for a write, with nothing in `programming` |

With `Observe` alone, or no rule, each goes on as the card always does: the read queues its block,
the write and the erase go to the image. The read of a block that a power cut left unreadable is the
exception in each column, and with no rule: it ends in the error token
([below](#a-write-the-power-goes-in)).

`exchange` checks `busy_until()`, the `until` of `busy` while `now` is before it, when `out` is empty:
until then it returns `0x00` (`BUSY`) and drops the byte that came in, so a command sent meanwhile is
not heard; once `now` has reached it, it clears `busy`. A card not selected returns 0xff from
`transfer` before `exchange`, as before. Every command clears `access` along with `out`, as it ends
a read under way.

`now` is the card's clock, in bus cycles: `SocketBoard::tick(cycle)` passes [the board's
clock](#the-boards-clock) through `Slot::advance` to `SdCard::advance`. At the register write that
starts a transaction (`run_gp_spi`, `esp32/src/bus.rs:395-398`; `deliver_spi2_transfer`,
`esp32c3/src/bus.rs:247-252`) `now` is `bus.cycles`. `CardBoard`, without `--board`, keeps no clock:
no rule can reach its card.

#### A write the power goes in

For a rule with `power_loss`, `write_block` keeps what a power cut undoes, in the write's `Busy`, as
`Programming`: the rule's `id`, the block and an `Undo`. For `Left::Old` it reads the block before it
overwrites it, and refuses the write, with the image as it was, when that read fails; the 512 bytes
stay in `Undo::Old` until the busy time is over. For `Left::Unreadable`, and without `power_loss`, it
reads nothing first. So the image holds the new block from the data response on in every case, and
only a cut touches it again.

`SdCard::power_off(cycle)` compares `Busy::until` with the cut's `cycle`, not with `now`, which is the
clock of the board's last tick, and takes the block as programmed once `cycle` has reached it. A
chip reset and the end of the run call neither it nor `lose`. Before the end, `lose` writes the old
bytes back, or adds the block to `unreadable`, a set of block numbers. An old block that was in that
set before the write goes back into it. It returns a `Lost` (`fault`, `block`, `left`), or `None` when
the image refuses the old bytes, counted in `stats.errors`. `start_read` answers a block in
`unreadable` as an injected failure, `ReadResponse::EccError` after the longer of 1 ms and the delay
of the rule it met, whatever rule that is; `write_block` and CMD38 take the blocks they have written
out of the set. The image file holds the new block all the while.

The set stays with the card through `power_off`. `Slot::remove` keeps it under the image's name
(`Slot::unreadable`), and `insert` gives it to the next card of that name, so another card does not
get it. The session puts each `Lost` on `pending` as `Item::SdLost` at the cut's cycle, in
`Session::power_off` after the slice's own records, and in `change_card` before the `Item::SdCard`;
`process_pending` sends it as `sd_lost`.

#### The board's clock

`SocketBoard::tick` sets the clock of the card, of the I2C devices and of the RGB panel's frames. Two
of esp32sim's callbacks call it, because no single one comes at every tick of the devices on every chip:

| Callback | Classic ESP32 | S3 | C3 | C6 | P4, S31 |
|---|---|---|---|---|---|
| `advance_to(cycle)`, on a board with GPIO edges | every tick (`deliver_board_inputs`, `esp32/src/bus.rs:437-448`, `:740`) | every flush of its ticks (`tick_impl`, `esp32s3/src/bus.rs:1054`) | only a tick with the I2C controller active or a deadline of the board due, which `SocketBoard`'s never is (`tick_with_pins`, `esp32c3/src/bus.rs:643-645`), and a read of GPIO_IN (`:182`) | every tick (`esp32c6/src/bus.rs:733`) | every tick |
| `uart_rx(cycle)`, on a board with UART pins | every tick (`deliver_board_uart`, `:744`, `:450-452`) | every flush (`:1060`) | every tick, at its end (`:654`, `:383`) | every tick (`:742`) | never |

`uart_rx` returns no bytes, since the run loop delivers them; it is there for the C3, whose card had
a clock that stood at 0 without it, so that any fault rule ended the run (#425). Where both come in
a tick they give the same `bus.cycles`. On the S31 `advance_to` counts nanoseconds, but the P4 and
the S31 have no card slot and no I2C devices here ([chips](#chips)), so nothing reads the clock
there.

At a transaction the clock is `bus.cycles` on each of the four. `bus.cycles` changes only in `tick`,
which on the classic ESP32, the C3 and the C6 reaches the board each time. The S3's `tick` only counts
the cycles, until 256 of them have gathered with a device active and up to 32 768 with none
(`MAX_TICK_DEFER`, `QUIET_TICK_DEFER`, `esp32s3/src/bus.rs:171-177`, `:955-963`), so the clock lies
behind in between; but the bus flushes them before every read and write of a device's register
(`:528`, `:566`), and `Guest::run_until` does at the end of a slice (`runner/src/chip/esp32s3.rs`).

ESP-IDF's `sdspi` scans the bytes it clocked with a command, and the two after a block's CRC, for
the start token alone (`start_command_read_blocks`), and only `poll_data_token` looks at anything
else. For an injected failure, `start_read` reports the hit immediately. Until 1 ms has passed
on the bus clock, `exchange` returns `0xff` in place of data. Then `next_block` releases one
`ERROR_ECC` byte for `poll_data_token`, so ESP-IDF returns `ESP_ERR_INVALID_RESPONSE` (`0x108`).
An image read error (`ERROR_CC`) or CMD18 past the end (`ERROR_RANGE`) still takes one idle byte.

Each operation a rule met is a `Faulted` (`cycle`, `fault`, `op`, `blocks`, `action`, `written`)
in `faulted`, one for each rule in `Met`, in its order, once the outcome is known (`report`);
`SocketBoard::spi_transfer_pins` takes them after the transaction (`take_faulted`) and pushes each
into the `Recorder`'s log as `Recorded::Sd`, after whatever the guest did before it, and the session
sends it as `sd_op`, not an event (`process_pending`, after `close_open`). `written` is whether the
image changed: `true` for a write accepted and an erase carried out, delayed or observed, `false`
for a read, a failed write and a write or erase the image refused. A rule that observes a write
another rule fails gets `false`, as that one does.

`Slot` holds the wiring, the card (`Option<SdCard>`) and the image's name as the run gave it.
`insert(image, store)` refuses a slot that holds a card (`the slot holds {held} already`) and a
store `SdCard::new` refuses, and leaves the slot as it was; `insert_file(image)` opens the file
first, so an error opening it comes back as `io::Error`'s text. `remove(cycle)` ends the card's power
there and drops it, which closes its file, and returns a `Removed`, the image's name and the block
lost, or `None` for an empty slot. A card dropped mid-transfer takes its `phase` and `out` with it:
a block in `Receiving` is never written, and every block it answered `DATA_ACCEPTED` for was written
before the answer, and stays unless the card [lost it with its power](#a-write-the-power-goes-in).
The next card is a fresh `SdCard::new`, in SD mode (`spi` false) and not `ready`. `stats()` adds the
counts of the cards that left (`retired`) to the current card's; `inserted` and `removed` count the
peer's changes.

#### A guest that polls a delayed card

With `--sd-stall`, and not under `--realtime`, the run loop lets the time of a delay pass for a guest that polls
through it ([decision](../decisions/runner.md#a-guest-that-polls-a-slow-sd-card-may-be-stalled-when-the-test-asks-for-it)).
Four parts do it:

1. **The card says that it was only polled.** `SdCard::transfer` asks `held` of every byte: the cycle the card
   answers at, if all it has for the byte is busy (`busy_until()`) or idle (`access`, a read's data
   or error token not due) and the byte is none it would hear as a command. When that is so of the
   whole transaction, MISO is routed and the master reads, `waiting_until` gives the cycle until the
   next transaction. The 1 ms a failed read takes to its token is a wait like a delay's.
2. **`CardWait` decides.** `SocketBoard::spi_transfer_pins` hands `CardWait::poll` the transaction's time and that
   cycle. A poll of the same wait as the last one, at most `LIMIT`, 2400 CPU cycles, after it, the stalls since
   left out, asks for a stall, and the board for the end of the slice (`EventStop::stop`), which comes with the round.
   The cycle the card answers at is what tells one wait from another. After a transaction that was no poll the
   board tells `CardWait::card_answers_at` where the card's delay ends (`SdCard::delayed_until`), so a stall asked for in the
   same round comes to nothing when a command has ended the read since. `Session` sets the limit
   before each slice (`CardWait::set_limit`), and a change of it, which is one of the CPU's clock, starts the wait
   over. It is `LIMIT` in bus cycles by `Guest::bus_cycles`: six, three, one and a half or one bus cycle per CPU
   cycle on the classic ESP32, whose CPU runs at 40, 80, 160 or 240 MHz on a bus counted at 240, one on the others.
3. **The run loop stalls the guest.** After the boundary, where what the poll's slice brought goes out and the
   peer may take its turn, `Session::stall_for_card` calls `Guest::stall_until` with the card's answer or the
   slice's end, whichever is first, and runs a slice only if the clock has not reached the slice's end. A stall that
   ended there goes on with the guest's next poll, so the guest polls at least once a millisecond.
   A device can change a watched pin meanwhile, an LEDC duty or an RMT level, with no instruction run. That is an
   event like any other, so the stall is armed as a slice is ([below](#the-first-event-ends-its-slice)), and one
   that an event ended goes back to the boundary, which sets the block point before the guest goes on.
4. **The chip lets the time pass** (`chip::stall_until`): in steps, it moves the cycle counter of every core that
   is on (`Core::advance_cycles`) and the bus (`Bus::tick`), and derives the interrupts again when the bus says so
   (`sync_irq`). Before each step it checks that nothing has asked for a stop (`StopRequest::is_requested`, which
   leaves the request for the run loop), that exactly one core has instructions to run and that no
   interrupt waits, also one the guest masks for now, and otherwise returns. A step ends at the
   first of:

   | Bound | Classic ESP32, S3 | C3, C6 |
   |---|---|---|
   | the cycle asked for | yes | yes |
   | the bus's next deadline (`SocBus::next_deadline`) | the timer groups, the UARTs, LEDC, RMT, the S3's SYSTIMER | the same, SYSTIMER among them: FreeRTOS's tick and `esp_timer` |
   | a timer of a core's own | CCOMPARE0 to 2, those enabled in INTENABLE, of either core | none: esp32sim's RISC-V core has no timer of its own |
   | `Machine::idle_chunk` | the longest step esp32sim takes with every core asleep; 512 cycles on the S3 | as the classic ESP32's |
   | an interrupt that waits | INTERRUPT and INTENABLE, whatever PS.INTLEVEL masks | an enabled line of the interrupt controller with a priority above 0, whatever the threshold or `mstatus.MIE` masks |

   These are the bounds of esp32sim's own idle rounds, so a device acts at the cycle it would act at with an idle
   core. The P4 and the S31 have no card slot and keep the trait's default, which does nothing.

A poll asks for its stall before anything knows whether the chip will allow it, so a stall that is refused, as beside a
second core that runs, still ends the slice at the poll. That costs up to 4 % of the CPU time while the card
delays ([measured](../stage0-findings.md#stalling-a-guest-that-polls-a-slow-sd-card)).

`CardWait::stalled` counts the stalls that moved the clock, and their bus cycles, in `CardWait::stats`, which neither a
reset nor another card clears. `Session::finish` puts them in `Stats::sd_stall`, the cycles as nanoseconds
(`protocol::ns`): `Some` whenever the option was given, zeros and a run under `--realtime` included, and `None` without
it. `protocol::stats` writes it last, and `main.rs` prints its line from the same field, also for a run that ends
without `stats` because the peer is gone.

On the S3, whose bus gathers its devices' ticks, a stall ends with `flush_ticks` as `run_until` does, so that the
boundary after it reads SYSTIMER, and from it the firmware's uptime, at the bus's time. On the Xtensa chips an NMI ends a
stall whatever INTENABLE has (`Core::irq_pending`).

The runner does not know which core polled: `BoardModel::spi_transfer_pins` does not say. A core that went to sleep in
the 64 instructions after its poll, while the other one ran, would have the other stalled instead, once and up to the
slice's end. A driver that polls does not sleep between its polls, and FreeRTOS takes longer than that to
switch to its idle task.

`CardWait::forget` drops the wait at a reset of the chip and when the peer changes the card.

### I2C devices

`runner/src/i2c.rs` models the devices of `--i2c-device`; `runner/src/socket_board.rs` puts them on
esp32sim's I2C controllers. esp32sim asks the board for its devices whenever it attaches the
board's devices, at `install_board` and in every `reboot()` (`attach_board_devices`, for example
`esp32s3/src/bus.rs:356-364`), and attaches each `(bus, address, device)` to that controller,
replacing one with the same address and pins. `SocketBoard::i2c_devices` returns an `I2cProxy` of
every device on each of the first `Profile::i2c_buses` controllers: 2 on the classic ESP32 and the
S3, 1 on the C3 and the C6, where esp32sim attaches bus 0 only, and 0 on the P4 and the S31, where
`cli::unsupported` refuses the flag. The proxies of one device share it through the `i2c::Shared`,
so the device is the same whichever controller the guest routes to its pins, and the same after a
reset. Before it returns them, `i2c_devices` ends the transfers under way, as a reset does.

A proxy's `pins` is `Some((sda, scl))`. esp32sim's controller sets its own pins from the GPIO matrix
when a command list starts (`esp32/src/periph.rs:1099`, `esp32s3/src/periph.rs:522`,
`esp32c3/src/periph.rs:358`, `esp32c6/src/periph.rs:544`), and offers the address byte only to the
devices whose pins are its own (`esp-periph/src/i2c.rs:291-310`): `start_address` of each of them,
which the proxy overrides. A START addressed elsewhere ends the device's transfer under way, as a
STOP would: a repeated START to another address reaches every device but never calls `stop` on the
one before. The device ACKs every data byte and gives the master its bytes in a read; with no device
taking the address, the controller raises its NACK interrupt, and ESP-IDF's `i2c_master` returns
`ESP_ERR_INVALID_STATE` (`components/esp_driver_i2c/i2c_master.c:667-668` in v5.3.6, `:725-729` in
v5.5.5). From mikroverk/esp32sim#516 on, the S3's, C3's and C6's controller asks each addressed
device after every byte how long it holds SCL low (`I2cDevice::stretch_ns`). The proxy keeps the
trait's 0, so no device of `--i2c-device` stretches the clock and the firmware's SCL timeout never
runs out on one. From mikroverk/esp32sim#529 on it also asks, after each byte the device receives, how
long the device holds SCL before the ACK (`stretch_before_ack_ns`), where the proxy keeps the
trait's 0 too.

`i2c::Device` holds `cells`, 256 bytes or 65,536 with a 2-byte pointer, the declared bytes it goes
back to, `at`, the cell the next byte reads or writes, and the transfer under way (`Phase`). `start`
ends the transfer under way and, when addressed, begins one: a device without a pointer moves `at`
to 0, a read records `at` as its register. `write` collects the pointer's bytes first, big-endian,
and moves `at` to their value once it has them all, modulo the cells; every later byte goes into
`cells[at]`, the first of them recording `at` as the write's register, and `at` moves on, wrapping.
`read` gives `cells[at]` and moves on. `end` returns the transfer as an `i2c::Transfer` with the
cycle it is given, unless it carried no data byte: a write of the pointer alone, or of part of it,
and a read of no byte, are no transfer. `set` copies the peer's bytes in, refusing what runs past
the end, which `Session::take_turn` checked already; `power_off` drops the transfer under way and
restores the declared cells and `at` 0.

Every transfer the proxy ends goes into the board's log as `Recorded::I2c` (`Recorder::i2c`), at the
cycle `SocketBoard::tick` last gave `i2c::Devices::now`, raised to the cycle of the last entry in
the log and to `Recorder::taken_at`, the slice boundary `Session::collect` last took the log at, so
that the messages stay in the order of the bus's time even when esp32sim recorded a UART byte later
in the same tick, or the guest started a transaction before the first tick of a slice.
`SocketBoard::tick` ([the board's clock](#the-boards-clock)) comes before the I2C controller's own
work in every tick of the devices in which the controller is active. The run loop sends each as
`i2c_write` or `i2c_read` (`protocol::i2c_transfer`); neither is an event. Before every reset, the
guest's own, an EN pulse, a warm reset, and before the supply goes off, `Session::end_i2c` ends the
transfers under way at the bus's current cycle, so they go out before the `reset`; `power_off` then
restores each device. The peer's `i2c_set` is an `Input::I2cSet` (a `HeldSet`): `apply_inputs` drops
it with the supply off, else queues it in `Session::held_sets`, and `apply_held_sets`, at the start
of every `apply_inputs` and after each new set, puts each into its device when `Device::busy` is
false and no earlier set for the device still waits. Each set ends in an `Item::I2cSetAck`,
`applied` or not, at the boundary's cycle, sent as `i2c_set_ack`; `power_off` drops the sets still
waiting, after `end_i2c` and the restore.

### The RGB panel

`runner/src/display.rs` keeps the panel on the ESP32-S3's LCD_CAM RGB interface. esp32sim's S3 calls
`BoardModel::lcd_frame(w, h, rgb565)` from `dma_lcd_step` each time `w * h * bpp` bytes have come
out of the FIFO the engine fills from GDMA (`esp32s3/src/bus/dma.rs:713-763`), with `bpp` 2 for a
16-bit bus and 1 for an 8-bit one, and raises `LCD_VSYNC_INT`; the other chips never call it.
`SocketBoard::lcd_frame` hands the frame to `Recorder::lcd_frame` with the cycle of the board's last
tick, `SocketBoard::now`, which `SocketBoard::tick` sets: the hook is given no cycle, and esp32sim
calls `advance_to` at every flush of the S3's ticks, before the peripherals' work in it
(`esp32s3/src/bus.rs:1054`). `display::Panel::frame` compares the frame with the last one, its size
and its bytes, and returns a `display::Frame` (`width`, `height`, `digest`, `pixels` in an
`Rc<Vec<u8>>`) only for one that differs, or the first since `Panel::forget`; the digest,
`display::digest`, is FNV-1a of 64 bits, computed for a change only. `Recorder::lcd_frame` logs it
as `Recorded::Lcd`, its cycle raised to the log's last and to `taken_at`, as an I2C transfer's
(`Recorder::no_earlier`). `Session::process_pending` sends each as `lcd_frame`
(`protocol::lcd_frame`), not an event, and keeps the frame in `Session::shown`. `Session::reset`,
which every reset goes through, the power-on of the supply's return among them, calls
`Panel::forget`.

`Session::take_turn` answers `lcd_read { path }` where it reads it, as `flash_dump`: with a frame in
`shown`, `write_whole` writes its pixels to `path.partial` and renames it; `protocol::lcd_read_ack`
goes out at the turn's `b` with the frame's size and digest, or three `null`s without one, and the
error's text if there is one, flushed, and the loop goes on reading the same turn with a new
deadline. `shown` is the last frame sent, not the panel's last: `process_pending` sends nothing past
the block point before the turn
([protocol 5.28](../protocol.md#528-lcd_frame-lcd_read-and-lcd_read_ack-ext-379)).

### The session

With `--sd-spi`, `Session::take_turn` queues each `sd_card` as `Input::SdCard(image)` (a
protocol error without the slot), and `apply_inputs` hands it to `change_card` when it comes due,
at a slice boundary: `Slot::insert_file` or `Slot::remove`, the `SD card in`, `out` or `refused`
line on stderr, and an `Item::SdCard { cycle, image, error }` on `pending`, after the `Item::SdLost`
of a block the removal lost, which `process_pending` sends as `sd_card_ack` in its `t` order, with
no `seq` ([protocol 5.19](../protocol.md#519-sd_card-and-sd_card_ack-ext-106)).

With `--flash-out`, `Options.flash_out` is the path. `Session::take_turn` answers `flash_dump` where
it reads it, without queueing anything: `write_whole` writes `Guest::flash` to `PATH.partial` and
renames it, and `protocol::flash_dump_ack` goes out at the turn's `b`, flushed, with the error's text
if there is one; the loop goes on reading the same turn, with a new deadline, since the write was
not the peer's time. No slice runs, and
what the turn has read so far stays unapplied until its `wait`. Without the flag it is a protocol
error. `Session::run` calls `write_flash_at_end` after `drive` has returned and before `finish` sends
`stats`, whatever `End` it holds, `End::PeerGone` included; `main` does the same after a run without
`--board`. It logs a failure to stderr and returns nothing, so the exit code stays the first cause's
([protocol 5.21](../protocol.md#521-flash_dump-and-flash_dump_ack-ext-131)).

`Session::take_turn` answers `flash_write { offset, path }` where it reads it too, with or without
`--flash-out`. `off_once_due(&inputs)` first folds the `power` inputs due by the bus's current
cycle, those queued in `self.inputs` from earlier turns and then those of this turn read so far
(`inputs`), each in time order, over `self.off`: the supply as the next `apply_inputs` leaves it,
before the guest runs again. With the supply on that is a protocol error, `flash_write with the
supply on`. Otherwise `std::fs::read(path)` and `Guest::write_flash(offset, &data)`, and
`protocol::flash_write_ack` at the turn's `b`, flushed, with `PATH: ERROR` when either failed; the
loop goes on reading the same turn, with a new deadline
([protocol 5.25](../protocol.md#525-flash_write-and-flash_write_ack-ext-278)). Each chip's
`Guest::write_flash` checks with `chip::fits` that the bytes fit in `bus.flash`, since esp32sim's
own refusal, `flash image too large`, does not say where, then calls `esp_soc::SocBus::write_flash`
on the bus, which `--flash-at` uses too: on the classic ESP32 it lets go of the code decoded from
the pages it writes, on the S3 of the flash it writes (`note_written`), on the S31 of all of it,
and on the C3, the C6 and the P4 of none. On the classic ESP32, the S3, the C3 and the C6, from
mikroverk/esp32sim#501 on, the bytes that fall under esp32sim's Bluetooth trampoline go into its
copy of the code there (`Ble::original_flash`, through `esp_soc::ble::write_around_patch`), not
into `bus.flash`, which keeps the trampoline the guest runs; `Guest::flash` shows them, and the
next `reboot()` puts them in the flash, so the next boot runs them. The P4 and the S31 have no
trampoline. The default, a scripted guest's, has no flash and refuses every write.

The S31's esp32sim model keeps the guest's program and erase results in its cache's NOR array and
copies that array into `bus.flash` only in `reboot()`. The S31's `Guest::flash` therefore reads
through esp32sim's `Machine::read_flash` over `flash_len()` bytes, which on the S31 reads the
cache's array once anything has given it one (the first `--flash-at` file, through `write_flash`)
and `bus.flash` before (`esp32s31/src/soc.rs:684-690`): a `flash_dump` and the end of the run have
what the guest wrote since its last reset, with the supply on or off, and reset nothing. Its
`Guest::write_flash` checks the bytes against `flash_len()` and calls esp32sim's `write_flash`,
which takes the cache's array back into `bus.flash` before it writes and gives the cache the result
whole (`esp32s31/src/soc.rs:287-300`): the guest's bytes outside the write stay. The other chips
keep `bus.flash` as their one array and read it directly.

With `--console-port usb`, `Options.usb_console` is set. `collect`, at every slice boundary and
before every reset, takes `Guest::take_usb_console` (on the S3, C3 and C6 `std::mem::take` of
esp-soc's `Console::usb`, the backlog `Machine::drain_console` fills inside `run`, trimmed by
esp-soc to its last 48 KiB once it passes 64 KiB) and, with `--console socket` or `both`, pushes it
as `Item::StreamConsole { cycle, data }` at the bus's cycle, after the board's log of the slice.
`process_pending` closes the open message and sends `data` as `console` messages, cut after every
`\n` and at `MAX_DATA`, all at that `t`; UART0's bytes then go out as `console` no more, only as
`uart_tx` to a peer that watches the TX pin. `take_turn` queues `console_rx` as
`Input::Console(data)` (a protocol error without the flag, unless `Options.uart0_stream`), and
`apply_inputs` appends it, when it comes due, to `Session::console_rx`, which `feed_console` empties
then and again before every slice into `Guest::usb_console_input` as far as
`Guest::usb_console_takes` allows: on the S3, C3, C6, P4 and S31 `chip::usb_takes`, the whole 64-byte
packets that fit esp32sim's `RX_QUEUE_MAX` with `RX_PACKET_COST` each, since esp32sim drops the
rest of a transfer; elsewhere all of it. `usb_console_input` calls esp-soc's `SocBus::serial_input` (with
`flush_ticks` and `refresh_tick_budget` around it on the S3). `reset` and `power_off` empty
`console_rx`, as esp32sim's reset empties the controller's queue. With the supply off
`apply_inputs` adds the length to `Stats::console_rx_lost` instead, which is `Some(0)` from the start with the flag and `None`
without, so `stats` has the field only with it
([protocol 5.23](../protocol.md#523-console_rx-ext-usb-console)). With `Options.uart0_stream`, on
a chip whose UARTs have no pins ([Chips](#chips)), the same goes for UART0: `collect` takes
`Guest::take_uart0_console` (`Console::uart0`), and `console_rx` goes to
`Guest::uart0_console_input` as far as `Guest::uart0_console_takes` allows; `stats` has
`console_rx_lost` then too.

`Session` runs the protocol over two traits, `Guest` (the machine: cycles, `run_until`,
`chip_reset`, `reset_hint`, whose default is a guest that writes no hint, `request_reset`,
`power_on_reset`, `idle_until`, `uart_route`, `rx_pending`, `uart_receive`, `uart_frame_error`,
`gpio_drive`, `take_gpio_inputs`, for `--console-port usb` `take_usb_console`,
`usb_console_input` and `usb_console_takes`, whose defaults are a chip without the controller, for a UART0 without pins
`take_uart0_console`, `uart0_console_input` and `uart0_console_takes`, whose defaults are a chip whose UART0 has them, and for Wi-Fi `take_eth_frames`, `eth_input`,
`wifi_access_point`, `wifi_leave`, `wifi_drops` and `wifi_forget`, whose defaults are a chip
without Wi-Fi: no frames, nothing taken, nothing attached, left at once, no drops, nothing to
forget, and `flash`, for `--flash-out`, whose default is an empty slice and which reads `bus.flash`
on the machine, `uptime`, the counter `esp_timer` reads, whose default is a counter that never
counts, and `deep_sleep`, whose default is a chip that never sleeps) and
`Link` (the socket: `send`, `flush`, `idle`, `closing`, `recv`), so that its tests drive it with a
scripted guest and a fake peer. `impl Guest for esp32::Machine` sets `max_cycles` and calls
`run(u64::MAX)`, calls `reboot()` for `chip_reset`, reads `bus.periph.uart_route(port)` and
`uart[port].rx_pending()`, delivers a byte to one port with `uart[port].0.host_input` and
`irq_dirty = true`, raises `UART_FRM_ERR_INT_RAW` in that port's `int_raw` for a byte at a baud
that does not match and `irq_dirty = true`, reads `GPIO_ENABLE` and `GPIO_OUT` (`bus.periph.gpio.gpio.enable` and `.out`)
for `gpio_drive`, and for `take_gpio_inputs` does what the bus's `deliver_board_inputs` does at
its tick: `SocBus::gpio_set_input` for each of the board's `take_edges`, then
`SocBus::gpio_release_input` for each of its `released_inputs`. `idle_until` sets `bus.cycles`
and runs nothing; `wifi_forget` detaches the access point (`StationLink::attach(None, None)`).
The S3's, the C3's and the C6's `Guest` do the same on their own peripherals ([Chips](#chips)),
on esp_periph's `Uart` directly, whose `host_input` and `int_raw` are the ones `ClassicUart`
wraps; after a byte they also tell the bus that the UART needs time ([the receive
timeout](#the-receive-timeout)).

#### Where each boot's esp_timer starts

`Session::boundary` calls `watch_uptime(now)` after `collect` and the boundary's routes, and it does
nothing while the supply is off. It asks `Guest::uptime`, which answers a `session::Uptime`:
`Stopped`; `Counting { load, tick }`, counting from `load` at `tick` bus cycles a count, where the
count itself is not to be read; `Zero { earliest, latest }`, the bus cycles between which it read
zero; or `BeforePowerOn`. `UptimeWatch` holds, for the boot that runs, `since`, the last boundary,
the reset's cycle at first (`reset` sets it); `load`, the raw load the last boundary read the
counter counting from, if it did; `reload`, a load seen while it counted, with the boundary before
the one that saw it; and `sent`, what the boot's last `uptime` said, a `Sent`: `Nothing`,
`Zero(earliest, latest)` or `Unknown`. Every boundary moves `since` to `now`. `Counting` after a
boundary that did not read it counting places its start from `since`; with another `load` than the
last boundary read it keeps `(since, load)` in `reload` and gives nothing; with the same `load` it
places a `reload` of that load from its boundary, and gives nothing otherwise, whatever `tick` is.
Placing gives `(from − load × tick, now − load × tick)`, or `None` when `load × tick` is more than
`from`. `Zero` gives its two cycles unless they overlap a `Sent::Zero`; `BeforePowerOn` gives
`None`; `Stopped` gives nothing and leaves `sent` as it was, so that a `Zero` read after it is
compared with the zero sent before the stop, and a start after it that counts from before power-on
still sends `null` once; a `Counting` start that places a zero sends it, as after any stop. Both
drop `load` and `reload`. `None` goes out only to replace a `Sent::Zero`. What
it gives goes on `pending` as `Item::Uptime { cycle: now, zero }`, and `process_pending` sends it as
`protocol::uptime`, with no `seq`, its `earliest` through `protocol::ns` and its `latest` through
`protocol::ns_up`, rounded up, and `null` for both when `zero` is `None`
([protocol 5.24](../protocol.md#524-uptime-ext-245)).

#### When each boot goes into deep sleep

`Session::boundary` calls `watch_sleep(now)` after `watch_uptime`, and `Session::drive` calls it
after `collect` at a `Stop::SwReset`, before `reset_hint` and `chip_reset`; it does nothing while
the supply is off. `SleepWatch` holds, for the boot that runs, `since`, the last boundary, the
reset's cycle at first (`reset` sets it), and `sent`, whether the boot's `sleep` has gone out. Every
call moves `since` to `now`; while `sent` is false it asks `Guest::deep_sleep`, and on `Some(wakes)`
sets `sent` and puts `Item::Sleep { cycle: now, since, wakes }` on `pending`, which
`process_pending` sends as `protocol::sleep`, with no `seq`, `earliest` through `protocol::ns` and
`latest` through `protocol::ns_up` ([protocol 5.26](../protocol.md#526-sleep-ext-308)). At a
`Stop::SwReset` the item comes before the `Item::Reset`, at the same cycle. `protocol::Wake` is a
wake source by ESP-IDF's name, `Ext0`, `Ext1`, `Gpio`, `Timer`, `Touch` or `Ulp`, whose `name()` is
what the message says; `chip::armed` gives the wakes of a chip's table whose bits a register has,
sorted in that order and once each.

#### Deep sleep on each chip

Each chip that esp32sim puts into deep sleep implements `Guest::sleeps_through`, `deep_sleep` and
`sleep_until`; the P4 and the S31 keep the trait's defaults, a chip that never sleeps. The loop of
`sleep_until` is `chip::sleep_until`, shared: while `sleeps_through`, it moves the bus's clock on
towards the slice's end in steps of at most `chip::SLEEP_STEP` bus cycles (2³¹) and stops
`chip::WAKE_MARGIN_TICKS` (2) RTC slow ticks short of the alarm that the chip's closure finds
armed; each chip's step is `chip::tick_bus`, `Bus::tick` with the CPU cycles of the step, and on
the S3 also `flush_ticks`, since its bus defers its devices' time and the next step reads the RTC.
The table in [Chips](#chips) says what each chip reads.

The S3 and the C3 share esp32sim's `RtcCntl` (`esp-periph/src/rtc_cntl.rs`, from
mikroverk/esp32sim#487): `SLEEP_EN` written with `DG_WRAP_PD_EN` set enters deep sleep, and
`RtcCntl::deep_sleep` says so until the reset of its wake makes the peripherals anew;
`chip::rtc_cntl` reads it, with every core waiting (and on the S3 with `intenable` 0), as
`asleep`. `sleeps_through` adds no reset pending, the chip's RTC watchdog off (the S3's and the
C3's model ignores their `WDT_PAUSE_IN_SLP`) and `quiet`;
`deep_sleep` is `Some` while `asleep`, or while `sw_reset` is set with `reset_cause` 5, and its
wakes are WAKEUP_ENA, RTC_CNTL_WAKEUP_STATE's bits 31:15, through the chip's `WAKES`. The alarm is
SLP_TIMER0/1 with MAIN_TIMER_ALARM_EN (SLP_TIMER1 bit 16) and RTC_TIMER_TRIG_EN (WAKEUP_ENA bit 3)
both set, against `RtcCntl::slow_ticks`, as esp32sim's `timer_wake` checks it. The C6 reads
`LpSys` (`esp32c6/src/periph.rs`): `deep_sleep`, set by `pmu_sleep_request` at SLEEP_REQ with
`PD_TOP_PD_EN` and bit 0 of LP_AON_STORE9, and `wake_ena`, PMU_SLP_WAKEUP_CNTL2 as entry kept it;
its alarm is LP_TIMER_TAR0_LOW/HIGH with MAIN_TIMER_TAR_EN0 and `PMU_LP_TIMER_WAKEUP_EN`, against
`LpSys::slow_ticks`. The C6's LP watchdog is register RAM in esp32sim, so no watchdog keeps its
sleep from long steps. On all three, `quiet` is `chip::radio_quiet`, the radio's `tx_pending` empty,
`StationLink::eth_tx_pending` 0 and the virtual station of `--wifi-sta`, if there is one, at
`StaLink::Listening`, and on the S3 also `LcdCam::lcd_running` false: what esp32sim keeps running
through the sleep and would otherwise send within a long step, reaching the peer only at its end. A
station that has joined the guest's access point acts on its own time through the sleep: it sends
keep-alives and DHCP, and leaves 3,072,000 µs after the last beacon (`BEACON_LOSS_US` in
`esp-soc/src/wifi/sta.rs`), which a long step would report as `wifi_link` only at its end; once it
listens again, its `VirtualSta::step` changes nothing until a beacon comes. A sleep that is not
quiet runs in esp32sim's rounds with an awake chip's slices.

esp32sim parks only the cores in deep sleep on these three chips: their digital peripherals,
SYSTIMER among them, run on through the sleep, as upstream's pull request says
(mikroverk/esp32sim#487, "Not covered"), and `uptime` reads SYSTIMER counting through it. The S3's
wake can come up to `QUIET_TICK_DEFER` (32,768 bus cycles, 137 µs) after its alarm's tick, since
its bus checks the alarm when it delivers its deferred device time; the C3's and the C6's within
one of esp32sim's idle rounds.

For `esp32::Machine`, `in_deep_sleep` is `chip::rtc_cntl::asleep` on its `ClassicRtc`'s
`RtcCntl`: `deep_sleep`, which esp32sim's own `enter_deep_sleep` sets when `SLEEP_EN` is written
with `DG_WRAP_PD_EN` set (`esp32/src/sleep.rs:37`, from mikroverk/esp32sim#491 on) and which
`reboot` makes anew, false, at every reset, with every core waiting with `intenable` 0. It is what
`sleeps_through` reads of the chip without its two other clauses, no reset pending and the RTC
watchdog not counting through the sleep: RTC_CNTL_WDTCONFIG0's `WDT_EN` (bit 31) clear, or
`WDT_PAUSE_IN_SLP` (bit 7) set, which ESP-IDF's `wdt_hal_init` sets and which holds the watchdog
in deep sleep (`ClassicRtc::tick`, `esp32/src/periph.rs:778-782`); a sleep the watchdog counts
through is a sleep too. `deep_sleep` is `Some` while `in_deep_sleep`, or while `rtc.sw_reset` is
set with `rtc.reset_cause` 5, `DEEPSLEEP_RESET`, which esp32sim's `wake` sets after it has
cleared `SLEEP_EN`; `reboot` clears `sw_reset`, so after `chip_reset` it is `None`. Its wakes are
the bits of `rtc::WAKES` set in `WAKEUP_ENA`, the register RAM's `0x34`, which esp32sim's wake
leaves in place: bit 11 `Ext0`, 12 `Ext1`, 14 `Timer`, 19 `Touch` and 20 `Ulp`.

The runner does not read `SLEEP_EN` and `DG_WRAP_PD_EN` themselves: esp32sim's `reboot` keeps
RTC_CNTL at every reset but the RTC watchdog's RTC reset (16), and only its `wake` clears
`SLEEP_EN`, and ESP-IDF v5.5.5 sets `SLEEP_EN` and never clears it (`port/esp32/rtc_sleep.c`). So a
warm reset from the peer in the middle of a sleep, cause 12 or 3, leaves both bits set through the
next boot, whose cores run. `session::tests::on_the_emulator_a_warm_reset_in_a_deep_sleep_keeps_its_bits_and_ends_it`
checks that `deep_sleep` is `None` and `sleeps_through` false there, both cores parked or not. A
reset of the RTC watchdog's own while the chip is awake after a wake, cause 9 or 13, finds
`SLEEP_EN` cleared by that wake.

From mikroverk/esp32sim#491 (EX276) on, esp32sim's classic RTC watchdog does in deep sleep what two
ESP32-D0WDQ6 v1.0 boards do: a RESET_CPU (2) or RESET_SYSTEM (3) stage resets nothing and the next
stage starts counting, so the timer still wakes the chip with cause 5; a RESET_RTC (4) stage ends
the sleep with cause 16, after which RTC_CNTL, its STORE registers and the RTC slow-clock counter
are at their power-on values, `SLEEP_EN` and `DG_WRAP_PD_EN` read 0, and RTC memory is kept;
`WDT_PAUSE_IN_SLP` holds the watchdog until the wake (`esp-periph/src/rtc_cntl.rs:54-58`,
`esp32/src/periph.rs:778-782`, `esp32/src/soc.rs:229-239`). The model's power-on values differ
from silicon in about twenty RTC_CNTL registers (`STATE0` among them), and SENS and RTC_IO keep
their contents through cause 16, which was not measured on the chip. The S3's and the C3's
`RtcCntl` still resets at a RESET_CPU or RESET_SYSTEM stage in deep sleep and ignores their
`WDT_PAUSE_IN_SLP`; their silicon was not measured. Before #491 a RESET_SYSTEM stage ended the
classic sleep with cause 9 and esp32sim kept both sleep bits through cause 16, where the boards
slept on to the timer and cleared both ([boot logs](../stage0-findings.md#rtc-watchdog-during-classic-esp32-deep-sleep)).
`tests/test_rtc_watchdog.py` runs `firmware/rtc_watchdog` through both stages and
`WDT_PAUSE_IN_SLP`.

#### The reset-reason hint

After `Stop::SwReset`, `Session::drive` asks `Guest::reset_hint` before `Guest::chip_reset`, and
`Session::reset(cause, hint)` puts both on `pending` as `Item::Reset`, which `process_pending`
sends as `protocol::reset` ([protocol 5.5](../protocol.md#55-reset)). `power_on_reset` passes 0:
the chip's power-on, and the runner's, makes the RTC registers anew. Each chip's `reset_hint` is
`chip::read_reset_hint`, a `read32_unpriced` of its bus at the chip module's `RESET_HINT`,
`RTC_RESET_CAUSE_REG` of ESP-IDF's `esp_rom/<chip>/include/<chip>/rom/rtc.h`: through the bus,
so that the classic chip's `ClassicRtc`, which keeps its registers at other offsets than the bus's
(`esp32/src/periph.rs`, `ClassicRtc::off`), answers as the guest reads it.

The chip keeps the register through every reset but a power-on and the RTC watchdog's RTC reset
(cause 16), after which ESP-IDF reads no hint. esp32sim b6d2b84's `reboot` keeps it on the classic
chip (but at cause 16, which returns RTC_CNTL to its power-on values there from
mikroverk/esp32sim#491 on, and keeps it at cause 16 on the other chips), the S3 and the C3 (RTC_CNTL's `ram`, which the C3's keeps from
mikroverk/esp32sim#487 on), the C6 (`lpsys`) and the P4 (`lp`), and makes it anew, zero, on the
S31, whose `reboot` makes a new `S31Bus`, its `lp_store` with it. The S31's `chip_reset` reads
the register before `reboot` and writes it back after, with `chip::write_reset_hint`, so that the
firmware's `esp_reset_reason()` reads what it would on the chip; nothing else of LP_SYS is put
back. `chip::run_free`, the run without a peer, resets the chip through `Guest::chip_reset` too.
`chip::tests` checks each chip's register before and after a chip reset and after a power-on, and
that esp32sim alone keeps it on the C3 and forgets it on the S31.

#### A warm reset from the peer

`protocol::parse` turns a `chip_reset` into `Incoming::ChipReset { t, cause, hint }`: `cause`
`None` is the EN pulse, and `hint` is 0 when absent. It refuses a `hint` without a `cause`, cause
1 and a value over 32 bits; `Session::take_turn` refuses a cause outside the chip's
`Profile::reset_causes`, the causes of ESP-IDF's `components/soc/<chip>/include/soc/
reset_reasons.h` but 1 ([protocol 5.18](../protocol.md#518-chip_reset-ext-105)), and queues
`Input::ChipReset(Some((cause, hint)))`. When it comes due with the supply on, `apply_inputs`
calls `Session::warm_reset`: `collect` and `count_wifi_drops`, as before any reset, then
`Guest::request_reset(cause, hint)`, then the steps of a `Stop::SwReset`, `reset_hint`,
`chip_reset` and `Session::reset(cause, hint)`, so that the `reset` the peer gets has the cause
`reboot` returned and the hint read back. Each chip's `request_reset` writes `hint` at its
`RESET_HINT` with `chip::write_reset_hint` and calls esp32sim's `SocBus::request_reset(cause)`,
the board's reset button, which sets the chip's `sw_reset` and its reset cause; `reboot`, through
`chip_reset`, takes that cause (`rtc.reset_cause`, `lpsys.reset_cause`, `lp.reset_cause`, the
S31's `reset_cause`) and clears `sw_reset` with the peripherals it makes again, so the guest does
not stop at the next round. On the S31, `chip_reset` reads the peer's hint before `reboot` and
writes it back after, as it does the guest's.

The reset keeps what `reboot` keeps: SRAM, the RTC memories and the RTC registers on the classic
chip, the S3, the C3, the C6 and the P4. On the S31 esp32sim's `reboot` makes `S31Bus` again,
SRAM and LP memory with it, as at every chip reset there, the guest's own included; only the hint
is put back. A cause-16 reset (the RTC watchdog's, which resets the RTC domain on the chip) returns
the classic chip's RTC_CNTL, its STORE registers and the RTC slow-clock counter to their power-on
values and keeps its RTC memory, as the chip does: esp32sim's `reboot` tells cause 16 apart there
from mikroverk/esp32sim#491 on (`esp32/src/soc.rs:229-239`), and the hint register reads 0, which
is also the peer's hint for it. On the S3, the C3, the C6 and the P4 esp32sim's `reboot` does not
tell the causes apart, so cause 16 keeps the RTC registers and the RTC timer there. `chip::tests`
resets each chip warm with cause 12 and a panic's hint and checks the cause, the hint and its RTC
or LP memory (none on the S31), then with cause 16 and hint 0;
`session::tests::on_the_emulator_the_rtc_watchdog_s_warm_reset_returns_the_rtc_registers_to_power_on`
checks on the classic chip that cause 12 keeps `RTC_CNTL_STORE0` and the slow-clock counter, and
cause 16 returns both to power-on and keeps RTC slow memory; `session::tests` checks the run
loop's `request_reset` and `reset` and the refusals.

#### Received bytes

`deliver` takes, for each paced byte now due, each port whose route has its pin as the RX pin:
a route whose baud does not match the message's (`UartRoute::matches_baud`) loses it as a frame
error (`frm_err`, `Guest::uart_frame_error`); otherwise the port gets it (`Guest::uart_receive`),
counted as `rxfifo_ovf` when its FIFO already holds 128 bytes (`rx_pending()` against `RX_FIFO`),
which the UART then drops, and as `rx_bytes` otherwise. A byte no route has is `unrouted_rx` and
reaches no port. With the supply off the counts and warnings are the same and the guest is told
nothing.

The run loop goes to each port itself, so that it counts a drop before it hands the byte over, and
it does not go through `ClassicUart`. esp32sim's own call,
`esp32::periph::Peripherals::uart_pin_input` (`esp32/src/periph.rs:1011-1021`), hands a byte to
`ClassicUart::wire_input` (`:640-644`), which drops what does not fit as the chip does, but puts
it behind any host bytes still queued; `ClassicUart::host_input` (`:634-639`) queues what does not
fit, up to 64 KiB, and releases it at the baud rate as the guest reads (`Uart::host_input_queued` and
`Uart::advance`, `esp-periph/src/uart.rs:124-230`), for esptool's download mode, whose host waits on
the line. Both count each byte as nine autobaud edges while `UART_AUTOBAUD_EN` is set. A peer's
line does not wait. So the runner calls the `host_input` of the shared `Uart` that `ClassicUart`
wraps, its public field `.0`: it drops a byte that finds the FIFO full and raises
`UART_RXFIFO_OVF_INT_RAW` (bit 4), as the chip does (`esp-periph/src/uart.rs:113-123`), queues
nothing, and counts no autobaud edge on the classic chip, whose `UartLayout` has none
(`autobaud_en: 0`); `irq_dirty` makes the core see the line. ESP-IDF's driver takes
that interrupt as `UART_FIFO_OVF`: it resets the RX FIFO and posts the event
(`components/esp_driver_uart/src/uart.c:1323-1335` in v5.3.6), which the firmware sees as it would
on the chip. A frame error raises `UART_FRM_ERR_INT_RAW` (`esp_periph::uart::INT_FRM_ERR`), as
esp32sim's `uart_pin_input` does; `int_raw` is a public field of that `Uart`.

#### The receive timeout

A driver learns of fewer bytes than its FIFO-full threshold (120 by default in ESP-IDF) from
`UART_RXFIFO_TOUT_INT`. From mikroverk/esp32sim#508 on esp32sim raises it as boards do: with the
timeout enabled, once the line has been idle for `rx_tout_thrhd` since the last byte entered the
FIFO, while bytes are still in it (`ToutRegs` and `Uart::advance`, `esp-periph/src/uart.rs:80-100`,
`:196-230`; esp32sim's `docs/uart.md`). Before, it rose as soon as the FIFO held a byte, so ESP-IDF's
driver took an interrupt for nearly every byte. The count is the UART's own work in the bus's tick,
and a bus ticks a UART only when it knows that it needs time (`Uart::needs_time`). What tells it
after the runner's `Uart::host_input`:

| Chip | What `Guest::uart_receive` does after `host_input` |
|---|---|
| Classic ESP32 | `irq_dirty`; nothing for the count, since `Peripherals::tick` and `uart_input_deadline` ask every UART (`esp32/src/periph.rs:1183-1188`, `:1255-1259`) |
| S3, C3, C6, P4 | `irq_dirty` and `chip::uart_needs_time`: `SocBus::uart_input(port, &[])`, which queues nothing and sets the bus's `uart_busy`, private to esp32sim's crates, without which the bus neither counts nor ends an idle skip at the timeout (`esp32s3/src/bus.rs:1012`, `:1058`, `esp32c3/src/bus.rs:579`, `:604`, `esp32c6/src/bus.rs:712`, `:738`, `esp32p4/src/bus.rs:579`, `:601`); on the S3 it refreshes the tick budget as well (`esp32s3/src/soc.rs:261-268`) |
| S31 | nothing: esp32sim keeps the old behaviour there (`rx_tout: None`, `esp32s31/src/periph.rs:435`), the interrupt up while the FIFO holds bytes |

The P4's console, the one input its UARTs get, goes in through `uart_input` itself, which sets the
flag. The count starts at the slice boundary the byte is delivered at, and each byte starts it
again. The runner paces the bytes themselves (`Session::deliver`), so when a byte reaches the FIFO
does not depend on esp32sim's own pacing, whose classic clock #508 also corrected (it ran 1.5 times
too fast at 160 MHz).

What moved with the pin, with the images of `firmware/` on both (#413): `nmea_reader` prints the fix
of a sentence at 9600 baud 9.0 ms later on the classic ESP32 and 8.7 ms later on the S3 and the C6;
`console_repl` answers a line about 1 ms later on the S3, the C6 and the P4 (10 characters at 115200
baud are 0.87 ms). On the classic ESP32 it answers 0.026 ms later: ESP-IDF's console clocks UART0
from REF_TICK there, for which `uart_ll_set_rx_tout` writes the 100 bit times times 8, 800, into the
7 bits of `rx_tout_thrhd` (`components/hal/esp32/include/hal/uart_ll.h:949-965` in v5.3.6), which
keep 32: 25.6 us at CLKDIV 8. Without `uart_needs_time` the S3's and the C6's `console_repl` never
answered, and `nmea_reader` printed each fix a second late, once later sentences had filled the FIFO
to 120 bytes.

A firmware that installs the driver before it configures the UART, as `nmea_reader` and ESP-IDF's
own examples do, gets a shorter timeout than on the chip: `uart_driver_install` computes it from the
frame length in `UART_CONF0`, whose data and stop bits reset to 8 and 1 on the chip (`0x1c`) and to
0 in esp32sim, which `uart_hal_get_symb_len` (`components/hal/uart_hal.c:137-150` in v5.3.6) reads
as 7 bits a character. The timeout is then 70 bit times instead of 100 (72 instead of 104 on the
classic chip), 3.1 ms less at 9600 baud: with `0x1c` put there in an experiment, `nmea_reader`
printed its fixes 3.125 ms later on the S3 and the C6. The runner leaves the register as esp32sim
resets it.

From the pin `cb4bdb4` on (mikroverk/esp32sim#542) the classic bus takes a board's bytes, those
`BoardModel::uart_rx` returns, after the devices have had the time of the tick, so their timeout comes
one scheduling round later than before. That moves nothing in the runner: `SocketBoard::uart_rx`
returns none, and `uart_receive` puts each byte in the FIFO between two calls of `run`, when no time
is pending. The tests below that were there before pass unchanged on both pins, and a modem session on
UART1 has the same console, instructions and slices.

`chip::tests::a_byte_starts_the_*_uart_receive_timeout` and
`a_console_byte_starts_the_p4_uart_receive_timeout` check each chip, on a bus run from deadline to
deadline as an idle core runs it, and
`chip::tests::long_runs::a_byte_s_receive_timeout_interrupts_one_when_it_is_due_on_the_esp32` the
classic chip with a busy core, whose [long run](#long-runs-of-a-lone-core-on-the-classic-esp32) ends
where the timeout is due.

`power_on_reset` is the chip's power-on reset, which esp32sim has no call for: `reboot()` resets
the cores (core 1 held), the digital peripherals and PSRAM, but keeps SRAM, the RTC memories and
the RTC registers, as a reset with power does. The runner then writes zeros over what a chip
without power loses, through `SocBus::load_bytes`, which moves the page versions of esp32sim's
decoded-block cache on, so that no block decoded from the old contents runs again: DRAM from
`DRAM_HIGH - dram.len()` (the ROM's data at `0x3ffadafc` included), IRAM from `IRAM_LOW`, the
cache's RAM at `0x40070000`, RTC fast memory at `0x3ff80000` and RTC slow memory at `0x50000000`.
It loads the ROM's ELF again (`Machine::load_rom`), so that DRAM holds the ROM's initialised data
as the first boot found it, and puts in the RTC registers of a new chip
(`Peripherals::new(mac).rtc`): `RESET_STATE` says `POWERON_RESET` for both cores, and the RTC timer
(`slow_ticks`) and watchdog start from 0. It returns 1. The ROM's ELF is the one `setup` read,
which `main` keeps and passes in `Options::rom`.

`SocketBoard` and `Session` share a `socket_board::Recorder`: the peer's `watch`, the log of what
the guest did, the watched pins' enable and latch as last reported (`reported`) and their pad
levels as last reported in `changes` (`levels_reported`), both of which the run loop sets after
a chip reset, and the peer's GPIO levels. `Recorder::drive` and `Recorder::release`
queue a level or a release for `take_edges` and `released_inputs` and keep the driven levels that
`input_levels` returns; since the chip takes edges before releases, a level drops a release of the
same pin queued before it. `uses_gpio_edges` is `true`; it changes nothing on the classic bus,
where `uses_uart_pins` already turns the board's callbacks on (`esp32/src/bus.rs:512`).

The order of a run, as [the protocol, section 6.1](../protocol.md#61-how-the-runner-meets-the-block-point)
specifies it:

1. `hello` out, the peer's `hello` in (version, chip, `watch`), the power-on routes, then turn 0
   at `t = 0` before the guest's first instruction.
2. A loop of slices. At each boundary `boundary()` takes the board's log and, with `--wifi`, the
   station's Ethernet frames (`collect`), reads the
   three UART routes, turns what was recorded into messages up to the block point
   (`process_pending`), takes every turn whose block point is already behind the guest
   (`take_turn`), and, before the end of the run, closes a coalesced message whose character time
   has passed (`close_after_gap`), asks an access point on its way off the air whether it has
   left (`leave`), applies the inputs now due (`apply_inputs`: received bytes onto their lines;
   GPIO levels and releases to the `Recorder`, then `take_gpio_inputs`, with an
   `input_on_output` warning for a level on a pin set in `GPIO_ENABLE`; Ethernet frames and
   access point switches, [below](#wi-fi); the SD card's rules to the card,
   [above](#fault-rules)),
   delivers the paced bytes now due (`deliver`, which counts and warns about drops against the
   routes it read, [below](#received-bytes)), offers the station's link the Ethernet frames it has not taken yet
   (`deliver_eth`), and lets the link write what has waited (`Link::idle`). Then `slice_end`
   picks the earliest of the block point, the next whole emulated millisecond, the next queued
   input, the next paced byte and the end of the run, and `run_until` runs to it, or to the end of
   the round of the guest's first event ([below](#the-first-event-ends-its-slice)), where it returns
   `Stop::Requested`. `Stop::SwReset` first takes the board's log and the
   station's frames (`collect`) and adds up the station link's drops (`count_wifi_drops`), then
   queues a `reset` with the cause from
   `chip_reset`, the routes after it and, while `watch` is not empty, a `gpio_out` of the watched
   pins as `gpio_drive` reads them, with a change for every pin whose `GPIO_ENABLE & GPIO_OUT` bit
   differs from `levels_reported` (`reset_gpio`); any other stop but `Halted` and `Requested` ends
   the run.

   `apply_inputs` also takes the peer's `power` and `chip_reset`
   ([protocol 5.17 and 5.18](../protocol.md#517-power-ext-105)). `power` off (`power_off`)
   collects what the guest did, sets `off`, calls `Slot::power_off` on the slot in
   `Options::card`, queues the block the card lost, if any, forgets the access point, and queues the
   routes and the pins as the chip leaves them: while `off`, `routes` reads no UART routed and
   `pads` no pad driven, whatever the machine's registers hold. `power` on and `chip_reset`
   (`power_on_reset`) clear `off`, call `Guest::power_on_reset`, put a fresh access point on the air
   when the peer has it on (or forget it), and queue the `reset` and what follows it as for
   `Stop::SwReset`. A `chip_reset` while `off`, and a `power` to the state the supply is in, do
   nothing. After any of them `boundary` goes round again before the guest runs: the `reset` sets
   the block point, and with a latency of 0 the peer's turn at the reset's own `t` comes before the
   guest's next instruction. While `off`, the loop calls `idle_until` instead of `run_until`, with a
   slice end that leaves out the next whole millisecond, so that an hour without power is a few
   slices; `deliver` drops the bytes it paces, as `unrouted_rx`, without handing them to the
   machine, and `deliver_eth` the frames, as `eth_rx_dropped`; `switch_access_point` only sets
   `ap_on`, which the power-on reset then follows.

   While the chip is in a deep sleep the loop steps through (`Guest::sleeps_through`), `slice_end`
   leaves out the next whole millisecond and the `latency` bound, and the loop calls
   `Guest::sleep_until` with the slice's end before `run_until`; without `--realtime` only. For
   `esp32::Machine`, `sleeps_through` is esp32sim's `RtcCntl::deep_sleep`, which its
   `enter_deep_sleep` sets when `SLEEP_EN` is written with `DG_WRAP_PD_EN` set, with every core
   waiting and `intenable` 0, as its `peripheral_event` leaves them, no reset pending, and the RTC
   watchdog off (`RTC_CNTL_WDTCONFIG0`, bit 31) or held in the sleep (`WDT_PAUSE_IN_SLP`, bit 7):
   a sleep the watchdog counts through keeps an awake chip's slice ends. `sleep_until` calls `emu_core::Bus::tick`
   on the bus in steps of at most `SLEEP_STEP`, 2^31 bus cycles, converted with
   `cpu_cycles_for_bus`, until the slice's end or `WAKE_MARGIN_TICKS`, 2, RTC slow ticks before
   the alarm, at `SLOW_TICK` bus cycles each, the `RtcSlow` divider of
   `esp32::periph::Peripherals::CLOCKS`, 1600 at the pin: the alarm is `SLP_TIMER0` and the low
   16 bits of `SLP_TIMER1`, when `WAKEUP_ENA` has `RTC_TIMER_TRIG_EN` and the target is not 0,
   less the RTC's `slow_ticks`, and it checks `sleeps_through` before each step. `run_until` then
   runs the last ticks in esp32sim's idle rounds, which raise the wake's `Stop::SwReset`; when
   `sleep_until` has reached the slice's end, the loop goes to the next boundary without it
   ([decision](../decisions/runner.md#a-deep-sleep-runs-in-long-steps-of-the-rtc-to-just-short-of-its-alarm)).
   With `--sd-stall`, `stall_for_card` comes next, in the same way
   ([above](#a-guest-that-polls-a-delayed-card)).
3. `finish` calls `Link::closing`, puts `Guest::instructions` in `Stats::instructions` and, with
   `--sd-stall`, the stalls in `Stats::sd_stall`, both also for a run whose peer is gone and gets no
   `stats`, sends what is left where the end calls for it (after a last `collect` for `max_seconds`,
   a signal and an emulator stop), adds up the station link's drops, and sends `stats`, then
   `Link::close`.
   `Guest::instructions` is, on the classic ESP32 and the S3, `esp_soc::Machine::insns` of the
   machine (`Target::machine_ref`), the sum of every core's `insn_count`. On the C3, C6, P4 and S31
   it is the sum of every core's `retired_count`: their `insn_count` also takes the cycles
   esp32sim skips while the core waits in `wfi` (`idle_advance`, `riscv-rv32/src/core.rs`), which
   Xtensa's does not in `waiti`. `retired_count` leaves out an instruction that traps and an
   interrupt's entry as well. esp32sim sets both to 0 only when it makes the core, so they count
   the whole run through resets and power cycles; the `end` line prints the same value. The trait's
   default, 0, is a scripted guest's ([protocol 5.9](../protocol.md#59-stats-ext)).

Times on the socket are nanoseconds, from `protocol::ns` (cycles to ns, rounded down) and
`protocol::cycles` (ns to cycles, rounded up), in 128-bit arithmetic.

### The first event ends its slice

An event sets the block point to its `t + latency`, and the slice it happens in must not carry the
guest past it ([protocol 6.1](../protocol.md#61-how-the-runner-meets-the-block-point)).
`Session::new` takes the machine's `StopRequest` through `Guest::stop_request`, puts it into an
`EventStop` and gives clones of it to the board's `Recorder` and to the `Hci` of `--bt`. Before each
`run_until` the loop calls `EventStop::arm`, on if the peer has a `latency` and no event is
unacknowledged; that also withdraws a request the last slice ended without returning for. The
callbacks call `EventStop::event` where they record an event: `SocketBoard::uart_tx` for a byte on a
watched TX pin or on a route the peer has not been sent (`SentRoutes::is_news`, which `route_seen`
asks too), `gpio_output_at` for a watched pin's change, and `Forwarder::send_h4` for a packet. The first
of them asks esp32sim to stop, and disarms: later ones of the slice change no block point. `run`
looks at the request between two rounds only, so no round is cut, and returns `Stop::Requested`
within `STOP_WITHIN`, 384 bus cycles, of the event.

That holds in the classic chip's [long runs](#long-runs-of-a-lone-core-on-the-classic-esp32) as
well, though `run` looks at nothing for up to 1024 rounds there. Most of these callbacks come from a
register the guest writes or from a VHCI hook, and a long run stops in front of both; the
instruction then runs in a single round, at whose end `run` returns, at the cycle it returns at
without long runs (`chip::tests::long_runs::a_board_event_ends_one_within_a_round_on_the_esp32`).
The others come from the tick, when a device changes a watched pad of itself: an LEDC duty at its
wrap, an RMT level (`sync_ledc_outputs`, `sync_rmt_outputs`, `esp32/src/periph.rs:1204-1205`). A
long run ends with the round in which such a change is due, and `run` returns there; no test of the
runner drives a real LEDC or RMT through it. Only a request from another host thread could wait for the end of a long
run, and the runner makes none: `EventStop` is an `Rc`, which stays on the run loop's thread.

What the board records that is no event asks for no stop: a byte on the console alone, the SD card's
`sd_op`, an I2C transfer, a frame of the RGB panel. With `--sd-stall` a poll of a card that cannot answer yet asks
for one that is not an event's, by `EventStop::stop`, which leaves the arming as it is
([above](#a-guest-that-polls-a-delayed-card)), and the loop arms once more before the stall, which an event ends as
it does a slice (`EventStop::requested`). `CardBoard` has no `EventStop`, as it runs without
a peer.

`Session::stopped_by_events` says whether that holds for a run; where it does not, `slice_end` also
ends a slice at `latency` after now while no event is unacknowledged:

- the `latency` is `STOP_WITHIN` or less;
- `Guest::stop_request` is `None`, on a chip with an event the board hears of only after `run`: the
  ESP32-S31, whose GPIO changes `report_gpio` finds there, and the ESP32-P4, where `run_until` finds an
  output enabled at the level its pad already had. Neither has Bluetooth or Wi-Fi in the runner, and
  the harness's line models declare a `latency` of 1 ms, so the bound cuts no slice there;
- `--wifi` or `--wifi-sta`: a station's frames and its joins are found at a slice's end, with no
  callback, and `eth_tx` is promised within `latency`.

A route change without a byte is found at a slice's end on every chip, and needs no more than the
millisecond ([protocol 5.3](../protocol.md#53-uart_cfg-ext)).

On the classic ESP32 a slice's end cuts the round of its two cores, so where the slices end moves how
the cores interleave: a run counts a few hundred more or fewer guest instructions of tens of millions
than with other slices, with the same console. It is the same on every run with the same peer. On the
other chips the counts do not depend on the slices in what was measured (stage 0 findings, "Slices
that end at an event").

### Wi-Fi

With `--wifi`, the chip's station joins esp32sim's `VirtualAp`, and the network behind it is the
peer's ([protocol, 5.15 and 5.16](../protocol.md#515-eth_tx-and-eth_rx-ext-m7)). esp32sim's
`StationLink` (`esp-soc/src/wifi.rs:597-651`) holds the access points, up to eight, of which the
runner attaches one, the network behind them and the relay mode. It can also hold a virtual station
for a guest SoftAP, which the runner attaches instead of the access point under `--wifi-sta`
([below](#virtual-station-relay)), or beside it with both ([below](#both-virtual-roles)); what follows is the access point's path. `setup` attaches a fresh
access point through `Guest::wifi_access_point`, which calls `StationLink::attach_new(cfg, None,
debug)` (`:695-701`: the access point, and esp32sim's `VirtualNet` behind it without NAT) and then
sets the networks around with `set_beacons` (`:855-866`), and turns the relay on
(`SocBus::set_ethernet_relay(true)`, `esp32/src/soc.rs:122-125`). In relay mode
`StationLink::net_step` does nothing (`esp-soc/src/wifi.rs:1056-1058`), so esp32sim's own network,
with its DHCP server, DNS, NTP and NAT, never answers; the frames the access point passes on as data
stay in the relay's queue, at most 64 of at most 1518 bytes (`RELAY_QUEUE`, `RELAY_FRAME_MAX`,
`:657-658`; `station_tx`, `:870-895`, counts the rest in `tx_dropped`). `SocBus::attach_wifi`
(`esp32/src/soc.rs:116-119`) does the same `attach_new` on the classic chip; the runner calls
`attach_new` on the link directly. `Wifi::access_point` refuses no spec at run time: `cli::parse`
has checked it, and an unparsable one is a panic.

**Frames from the station.** `collect`, at every slice boundary, right before a chip reset and in
`finish`, calls `Guest::take_eth_frames` (`SocBus::take_ethernet_frames`, `esp32/src/soc.rs:126`,
which is `StationLink::take_relay_frames`, `esp-soc/src/wifi.rs:1107-1109`). The relay keeps no
time, so every frame taken becomes an `Item::Eth` stamped with the cycle it was taken at, after the
board's log of the same slice. `process_pending` turns each into an `eth_tx` event, counted in
`stats.wifi.eth_tx`, and the event sets the block point as any other. The slice rules of the
protocol (6.1) bound the stamp: at most one emulated millisecond after the station sent the frame,
and at most `latency` while no event is unacknowledged, the bound `slice_end` keeps with `--wifi` and
`--wifi-sta` for this ([above](#the-first-event-ends-its-slice)). A slice ends for no Wi-Fi reason of
its own.

**Frames for the station.** An `eth_rx` goes into the input queue as `Input::Eth`; when it comes
due, `apply_inputs` appends it to `Session::eth`, the runner's own queue, and calls `deliver_eth`,
which hands the frames at its front to `Guest::eth_input` (`SocBus::receive_ethernet_frame`,
`esp32/src/soc.rs:127-129`, which is `StationLink::receive_relay_frame`,
`esp-soc/src/wifi.rs:1112-1119`) in order, until one is refused because esp32sim's queue holds 64
already. The rest wait in `Session::eth` and are offered again at every slice boundary (`boundary`
calls `deliver_eth` after `deliver`). Each frame taken counts in `stats.wifi.eth_rx`. esp32sim then
puts the frames on the air one at a time, at least `RX_GAP_US` (400 µs) apart, and only when the
access point has nothing of its own due, management frames before beacons (`StationLink::next_rx`,
`:988-1041`); a frame that comes off the queue while the station is not associated is discarded by
`VirtualAp::data_from_ds` (`:543-544`), uncounted. While the access point is off the air (`ap_on`
false), `deliver_eth` drops every frame in `Session::eth` and counts it in
`stats.wifi.eth_rx_dropped`.

**The access point leaving.** `wifi_ap` goes into the input queue as `Input::WifiAp`;
`switch_access_point` ignores a switch to the state `ap_on` already holds. Before it switches it
runs `deliver_eth`, so the frames already due meet the access point as it was. Off sets `ap_on` false and
`leaving`, and calls `leave`, which calls `Guest::wifi_leave` with the link's drop counts read
just before. On the machine, `wifi_leave`:

- with no access point attached, returns `true`;
- when the access point's `state` is not `StaState::Idle` (a station has authenticated or
  associated), removes every frame but beacons from its queue, queues a deauthentication to the
  station at the current microsecond (`session::deauthentication`: frame control `0xc0`, the
  station, the BSSID twice, the access point's next sequence number, reason 3, "the sending
  station is leaving", IEEE 802.11-2020 9.3.3.12 and Table 9-49), sets `state` to `Idle` and
  `next_beacon_us` to `u64::MAX`, so it beacons no more and holds no station, and returns `false`.
  Nothing stops it answering what the station sends meanwhile (`VirtualAp::on_station_tx`); a
  station that authenticates again before the detach is deauthenticated again at the next call;
- otherwise returns `false` while anything but beacons is in its queue: the deauthentication, or
  answers queued before (probe responses, with no station joined);
- otherwise detaches the access point, and with it the networks around, which esp32sim keeps on
  the access point (`StationLink::attach(None, None)`, `esp-soc/src/wifi.rs:678-680`, which also
  empties the link's queues and starts its counts again), and returns `true`.

While `leaving`, `boundary` calls `leave` at every slice boundary, before `apply_inputs`; on `true`
it adds the drop counts it read to `stats.wifi` and clears `leaving`. The access point thus leaves
at the first boundary after esp32sim has put the deauthentication on the air. Switching on sets
`ap_on` true and, unless the old access point is still `leaving`, calls `Guest::wifi_access_point`,
which attaches a fresh `VirtualAp` from the same spec with `attach_new`, so the station must scan,
authenticate, associate and run the WPA2 handshake again; the relay mode stays (`attach`,
`esp-soc/src/wifi.rs:678-680`). While the old one is leaving, `leave` does that once `wifi_leave`
returns `true`: attaching at once would replace the queue that holds the deauthentication, and the
station, never told, would keep sending to an access point that has forgotten it (an `off` and an
`on` at one instant did exactly that, and the station's TCP connects failed with errno 113 for a
minute). `deliver_eth` drops frames while `leaving` as well as while off. No drop counts are read on
the way on: the old access point's were added as it left, and a fresh one starts from none. After
the switch `deliver_eth` runs again: going off, it drops the frames the link did not take.

Why the deauthentication: at the pin esp32sim's station does not notice beacons that stop coming.
Measured with ESP-IDF's `http_request` example: with the access point merely detached, the
firmware kept its connection state for 60 emulated seconds, and only its TCP connects failed, with
errno 113. The deauthentication is what an access point that shuts down sends, and ESP-IDF's
station acts on it: `http_request` prints `Wi-Fi disconnected 3` within an emulated second of the
switch and joins again once the access point is back (`tests/test_http_request.py`).

**Counts.** `stats.wifi` is `Some` from the start with `--wifi` (`protocol::WifiStats`), and
`protocol::stats` writes it after `rx_bytes_not_paced`, only then. esp32sim's `rx_dropped` and
`tx_dropped` start again whenever the link is attached anew (`attach`) and at a chip reset
(`surviving_reboot`, `esp-soc/src/wifi.rs:727-738`, from `reboot`, `esp32/src/soc.rs:225`), so
`Guest::wifi_drops` is read and added up just before each: before `chip_reset`, before a fresh
access point, in `leave` before the detach, and in `finish`. `eth_tx`, `eth_rx` and
`eth_rx_dropped` are the runner's own counts.

A chip reset keeps the access point, its state and the relay mode (`surviving_reboot`); it
empties esp32sim's two relay queues, so frames for the station that the link had taken are lost
there, while those still in `Session::eth` stay.

### Bluetooth: the guest's HCI on the socket

With `--bt ELF`, the guest's Bluetooth controller is the peer's
([protocol, 5.22](../protocol.md#522-hci_tx-and-hci_rx-ext-34)). esp32sim's classic chip has no
radio model for Bluetooth: its `--ble` hooks the controller functions of ESP-IDF's
`components/bt` (`esp_bt_controller_init`, `esp_bt_controller_enable`, the VHCI functions and the
others `Ble::enable` lists, `esp-soc/src/ble/vhci.rs:101-147`) and runs a controller task of its own
in the guest, which hands H4 packets between the host and a boxed `HciController`
(`esp-soc/src/ble.rs:21-27`) in `Ble::session`, an `esp_soc::ble::peer::Session`
(`esp-soc/src/ble/peer.rs:792-838`). The runner uses the hooks and the task and replaces the
controller.

**Setup.** `main::bluetooth` reads the ELF, parses it with `esp_soc::elf::parse`, and calls
`SocBus::enable_ble` (`esp32/src/soc.rs:88-96`), which takes the symbols and the size of
`esp_bt_controller_init`. Only then does it set `m.bus.ble.session` to
`Session::new(Box::new(Forwarder(hci)), Link::default())`: `Ble::enable` builds a fresh `Ble` and
replaces the whole of it, its default session with esp32sim's virtual controller included
(`*self = next`, `esp-soc/src/ble/vhci.rs:145`). The `Link` is the session's packet link to
esp32sim's scripted peer, which nothing drives here: that peer reacts only to what esp32sim's own
controller puts on the link. Every error of the two calls ends the run before it starts, exit 2,
as `--bt {path}: {error}`, `{error}` esp32sim's: `not an ELF file`, `BLE requires ELF symbol
{name}`, `BLE controller init has no room for the guest task trampoline`, `BLE controller BSS is
too small or outside DRAM`. A file that cannot be read is `{path}: {error}`, as for the other
inputs. After the session, `forward_bt` calls `SocBus::ble_keep_log` (`esp32/src/soc.rs:100`), so
that esp32sim keeps its `[ble]` lines in `Ble::lines` (`BleLog`, `esp-soc/src/ble/log.rs`, at most
1024, then one `dropped=N` line for those lost) rather than print them. `Ble::enable` carries the
lines over to the `Ble` it builds (`next.lines = std::mem::take(&mut self.lines)`, `:144`), so the
order of the two calls does not matter for them. `Guest::bt_hooks`, which puts in the hooks of
the app the bootloader started (`follow_app!`), moves `Ble::lines` into the new `Ble` too, so the
lines stay kept whatever app runs. The classic ESP32, the S3, the C3 and the C6 do this alike; the
C6's `Ble` is its own native controller's (`esp32c6/src/ble.rs`) with the same `BleLog`.

esp32sim checks the rest only when the guest calls `esp_bt_controller_init`, which installs the
controller task's trampoline (`install`, `esp-soc/src/ble/vhci.rs:182-205`) and creates its task. A
failure there gives the guest's call an error (`u32::MAX`, `:258-272`) and leaves it with no
controller. At the end of every slice the run loop takes every kept line (`Guest::take_bt_line`,
`SocBus::ble_log_take`) and prints it on stderr as `[ble] {line}`, as esp32sim would have, so the
runner's output keeps every line it had before, a slice (at most one emulated millisecond) later. A
line that begins with one of `chip::BT_CONTROLLER_FAILURES` ends the run at the end of that slice,
as `--no-bt` does: events not yet sent, then `stats` with `end: bt_controller_failed` and the first
such line as `detail`, then the socket closes, exit code 6 (`End::BtControllerFailed`, protocol §9).
The lines, at the pin, are `BLE controller init does not match the guest calling convention`, `BLE
controller init crosses a noncontiguous flash mapping` and `BLE cannot read trampoline memory`
(`install`'s refusals, `:187`, `:191`, `:197`), the errors of `install`'s three `load_bytes`
(`:201-203`), `load: address {a:#010x} not mapped` (`esp32/src/bus.rs:678`,
`esp32s3/src/bus.rs:768`, `esp32c3/src/bus.rs:541`) or, into the classic chip's PSRAM, `load:
address {a:#010x}: {fault:?}` (`esp32/src/bus.rs:673`), which no other `[ble]` line begins as,
`controller task creation failed: {arg:#x}` (the `Created` hook, `esp-soc/src/ble/vhci.rs:271`,
`arg` the result of `xTaskCreatePinnedToCore`, which an app running with the hooks of another
build's ELF can get), and on the C6 `BLE init is not mapped to flash`, `BLE init crosses a
noncontiguous flash mapping` (`esp32c6/src/ble.rs:244`, `:246`), `native initialization step {step}
failed: {result:#x}` and `native initialization step {step} returned invalid result {result:#x}`
(`:264`, `:299`), and for a Bluedroid host through VHCI (mikroverk/esp32sim#492) `VHCI
initialization reached step {step}, which it does not run` and `VHCI initialization step {step}
returned invalid result {result:#x}` (`:259`, `:299`). They are known by their text: esp32sim leaves
no other sign the run loop can read (`Ble::status` stays 0 after a failed init, as before any init).
A pin bump checks them again. Other lines end nothing: the LE-only note of a mode-2 enable, the
`Send` and `Poll` hooks' refusals (protocol 5.22), the C6's packet and allocation notes, and the
session's own `t=…s` lines.

The run loop takes the lines right after `run_until`, before the `--no-bt` check and before it
looks at the `Stop`: a failure in a slice that also reset the chip ends the run without the
`reset`, as `--no-bt` does. All the slice's lines are printed, the later ones too; the first
failure is the `detail`. `finish` collects and sends what the guest did up to the end of the slice,
as for `MaxSeconds`. A chip without the hooks, and a run without `--bt`, keeps nothing, and
`take_bt_line` is `None`: without `--bt` esp32sim installs no hooks and notes nothing.

**The flash.** `install` writes the trampoline over `esp_bt_controller_init`'s code. When that is in
flash, the bus writes into `m.bus.flash` itself and esp32sim keeps the code it covered in
`Ble::original_flash`, which `reboot()` puts back (`Ble::restore_flash`, `esp32/src/soc.rs:215`).
`Guest::flash`, which `flash_dump` and the end of the run write (protocol 5.21), returns a copy
with the code in place while `original_flash` holds it, and the flash itself otherwise; the guest
goes on running the trampoline. `Guest::flash` reads the copy through `SocBus::flash_patch`,
which gives it on the C6 too (`esp32c6/src/soc.rs:125`, its `install` at
`esp32c6/src/ble.rs:242-252`).
`Guest::write_flash`, for `flash_write` (protocol 5.25), calls `SocBus::write_flash`, which puts
the bytes that fall under the trampoline into that copy and leaves the trampoline in the flash, so
that `reboot()` puts the peer's bytes there, on all four chips (mikroverk/esp32sim#501).

**The app the bootloader started.** The hooks are at the addresses of one ELF, and an app built
from another, one an OTA update wrote into another app partition, has its functions elsewhere:
there the `Init` hook still fires when `esp_bt_controller_init` did not move, and the trampoline
calls the old ELF's `xTaskCreatePinnedToCore`, whose address is now another function's, so that
the `Created` hook gets a pointer, `[ble] controller task creation failed: 0x3ffea240`; or the
guest panics. The same image in another slot is the same ELF and runs as from `ota_0`: the hooks
are virtual addresses, and `install` writes the trampoline where the MMU the bootloader set maps
them (`flash_off`, `esp32/src/bus.rs:248-260`). `--bt` takes the ELFs of every image the guest may
boot, the application's first. `hci::Images` keeps them with the SHA-256 of each file, and
`Session::run` calls `Images::follow` at every slice boundary, before `run_until`. It reads
`esp_app_desc_t` where the ELFs link `esp_app_desc`, at the start of the app's DROM
(`Guest::running_app`, `chip::app_elf_sha256`): the magic word `0xabcd5432`, then
`app_elf_sha256` at offset 144, which esptool's `elf2image --elf-sha256-offset` writes into the
image, the SHA-256 of the ELF file. The read goes through the bus as the runner reads it; an
unmapped read records the fault in the bus's `last_fault`, which `follow_app!` puts back as it
was. When the hash differs from the one read last, and is not all zeros, `Guest::bt_hooks` puts in
the hooks of the ELF of that hash, or none (`Ble::default()`) when no ELF has it, keeping the
session, the forwarder in it, and the `[ble]` lines, and flushes what the cores decoded, so that
no cached block runs past a hook it did not have; esp32sim builds its hook filter from
`Ble::hooks` at the start of every `run` (`collect_boundaries`,
`esp-soc/src/machine.rs:557-564`). The first hash that is not all zeros is the application's image's: when no ELF has it, `follow` gives it to the application's
ELF beside the ELF's own (`Images::started`, `Images::alias`), which keeps its hooks, and an app of
the ELF's own SHA-256 still matches it, as when the bootloader only checked that first image, so that an ELF that is not byte for byte the file
`elf2image` read, built again or processed after, keeps the hooks a single `--bt` always gave it.
A new `Ble` starts with no `original_flash`, and `reboot()` would leave an old trampoline in the
flash for good, so the code under it goes back first, the same on all four chips:
`SocBus::enable_ble` puts it back once it accepts the new ELF, and a refused ELF changes nothing,
the old hooks, their trampoline and its copy staying (from mikroverk/esp32sim#501 on); for an
image no ELF has, `bt_hooks` calls `SocBus::restore_flash_patch` before it puts in
`Ble::default()`. Both let go of the code the bus decoded from those bytes. The bootloader maps at DROM's
start each image it checks (`bootloader_mmap`), and the app keeps its own descriptor mapped for as
long as it runs (`esp_partition_mmap` takes other pages), so the hooks change only between a reset
and the next handing over, long before the app calls `esp_bt_controller_init`: a slice is at most
1 ms of the board's time while the guest is awake. In that time they may follow an image the
bootloader checks and then does not start, after a failed check or for a rollback, and the runner
says so on stderr, before they follow the one it starts; the trampoline is not in the flash then.
`follow_app!` gives the classic chip, the S3, the C3 and the C6 the two methods; the others keep
`Guest`'s defaults, `None` and nothing.

**The forwarder.** `hci::Hci`, shared as `hci::Shared` (`Rc<RefCell<Hci>>`) by the `Forwarder` in
the machine and the session (`Options::hci`), holds `tx`, the host's packets with their bus cycle,
and `rx`, the peer's packets that have come due. esp32sim's hooks move the controller to the bus's
cycle before anything else (`intercept`, `esp-soc/src/ble/vhci.rs:240-241`, then
`Session::send`, `esp-soc/src/ble/peer.rs:831-834`), so `advance_to` stores the cycle and
`send_h4` pushes each packet with it. `poll_h4` pops the front of `rx`. `next_deadline` is `None`:
esp32sim does not schedule a wake from it anyway (`esp-soc/src/ble.rs:12-14`), and the peer's
packets come due at slice boundaries. `reset` clears `rx` and keeps `tx`. esp32sim's `reboot()`
calls `Ble::reset` (`esp32/src/soc.rs:211-216`), which resets the session and so the forwarder,
and keeps the session itself and drains its log (`esp-soc/src/ble/vhci.rs:149-158`); the runner's chip reset and its
power-on reset both go through `reboot()` (`Guest::power_on_reset` calls it first). The guest's
`esp_bt_controller_deinit` resets the session too (`:295-307`).

**Packets from the host.** `collect` takes `tx` with the board's log, at every slice boundary, right
before a chip reset or a power-on reset, before the supply goes off, and in `finish`. Each packet
becomes an `Item::Hci` at its own cycle, unlike the relay's Ethernet frames; the board's log and
the packets are each in order, and a stable sort of the batch by cycle merges them, the board's
item first at the same cycle, so that the messages stay in non-decreasing `t` (protocol §4).
`process_pending` sends each as an `hci_tx` event, which carries `seq` and sets the block point as
any other. A packet sent in the slice that the block point ends goes out before the turn when its
`t` is not after `B`, after it otherwise, like a UART byte. Nothing counts the packets in `stats`.

**Packets for the host.** `take_turn` takes an `hci_rx` as an input, after the check of `t`; without
`--bt` it is a protocol error, `hci_rx without --bt`. `protocol::parse` has refused one outside 1 to
`HCI_MAX` bytes. The input waits in the queue by `t` like any other, so a slice ends at its time,
and `apply_inputs` pushes the packet onto `rx`. The guest's host reads it at its controller task's
next VHCI poll: esp32sim's task polls, delivers at most one packet a poll and then makes its next
poll return nothing (`yield_to_host`), and sleeps one FreeRTOS tick when a poll returns nothing
(`vTaskDelay(1)`; the trampoline, `esp-soc/src/ble/vhci.rs:18-20`, and the `Poll` hook, `:343-366`).
At ESP-IDF's default `CONFIG_FREERTOS_HZ=100` that is one packet every 10 ms at most while packets
wait; the runner changes nothing in that. A packet pushed while the supply is off waits in `rx` and
is cleared by the power-on reset.

The `Init` hook keeps the mode of the config the firmware hands `esp_bt_controller_init`
(`take_mode`, `esp-soc/src/ble/vhci.rs:207-224`, reading `mode` at offset 20 of
`esp_bt_controller_config_t` on the classic chip, `esp32/src/ble.rs:23`), and the `Enable` hook
takes that mode and no other, as ESP-IDF does (`esp-soc/src/ble/vhci.rs:275-289`, from
mikroverk/esp32sim#347): a firmware built for BR/EDR alone enables mode 2 and
reaches the forwarder, as `bt_spp_initiator` does
([validation firmware](validation-firmware-technical.md#bt_spp_initiator)). Before the pin had it the
hook took mode 1 and 3 only, and such a firmware got `ESP_ERR_INVALID_ARG` (0x102). The runner needed
no change for it. At an enable in mode 2 esp32sim prints `[ble] the virtual controller is LE-only:
enabled in mode 2 (BR/EDR), its commands get Unknown HCI Command` on stderr, also with `--bt`, where
it does not hold: the hook does not know that the runner replaced its controller, and the runner
cannot keep the line from its stderr.

Why the socket, and not an HCI transport in esp32sim:
[decision](../decisions/runner.md#the-guests-hci-goes-over-the-board-socket-on-the-boards-clock).

### No Bluetooth controller: `--no-bt`

Without `--bt`, `m.bus.ble.hooks` is empty and esp32sim intercepts nothing of `components/bt`: a
guest that calls `esp_bt_controller_init` runs ESP-IDF's own controller, `btdm_controller_init` on
the classic chip, against registers esp32sim does not model. `bt_spp_initiator` panics there with
`StoreProhibited` at `EXCVADDR: 0x0000019c` and boot-loops, 128 chip resets in 15 emulated seconds
(measured in a free run on an M2 Pro, 14.0 s wall). With `--no-bt ELF`, `main::no_bluetooth` parses
the ELF with `esp_soc::elf::parse` and inserts `Machine::stubs[addr] = ESP_ERR_NOT_SUPPORTED`
(`0x106`), `addr` the ELF's `esp_bt_controller_init` (`Elf::by_name`), the one symbol ESP-IDF's
controller starts at on every chip whose `Profile::bt` is true. It asserts first that `stubs` is
empty: `Guest::bt_controller_inits` counts every stub's hits as calls to this one. esp32sim tests a
stub at the start of a block (`step_blocks`, `esp-soc/src/machine.rs:577-591`) and returns from it
with the value, `return_from_stub` of the Xtensa and RISC-V cores, without running the function;
`reboot()` keeps `stubs`. On the RISC-V chips a stub is a block boundary for every PC of its bucket of
esp32sim's 64-bit bloom (`pc_bit`, `emu-core/src/core.rs:227`; `riscv-rv32/src/block.rs:214`, `:360`).
On the classic ESP32 and the S3 it was one too until the pin `b198e6e` (mikroverk/esp32sim#537), from
which on a block ends only at the stub's own PC (`cuts_block`, `xtensa-lx7/src/block.rs:627-630`).
Before it, on `bt_spp_initiator`'s boot loop, a stub at `0x40200000`, which the guest never runs, took
the median of six free runs of 15 emulated s from 13.95 to 14.85 wall seconds (M2 Pro), measured with
a build that put the stub in without `--no-bt`.

`Guest::bt_controller_inits` is esp32sim's `stub_hits` on the four chips with Bluetooth (the runner
puts in no other stub, which `no_bluetooth` asserts), 0 on the others and by default. The run loop
reads it after every `run_until` when `Options::no_bt` is set, before it looks at the `Stop`: a call
in the slice ends the run with `End::BtController`, even when the guest went on to reset the chip in
the same slice, which then sends no `reset`. `finish` collects and sends what the guest did up to
the end of the slice, as for `MaxSeconds`, then `stats` with `end: bt_controller` at the bus's
cycle, and `End::exit_code` is 5. The slice ends at the next whole emulated millisecond or earlier
([the session](#the-session)), so `t` is at most 1 ms after the call. An ELF without the symbol gets
no stub, and the run goes on as without the flag. On the ESP32-S3 (LX7) and the ESP32-C3 (RISC-V),
`gatt_server` ends the run this way at 0.033 s (`tests/test_chips.py`); no image here starts the
controller on the ESP32-C6.

### The socket

`SocketLink` sets a 20 ms read and write timeout on the socket (`POLL`), so that no read or write
blocks longer before it looks at the signal flag and the time limits. Lines are queued in a write
buffer and written out at every `sync`, when the buffer reaches 64 KiB (`WRITE_BUFFER`), and from
`idle` once the oldest queued line has waited 20 ms (`LIVE`). A write that stops part way keeps
what is left for the next one. A read past 1 MiB without a newline, or a line that is not UTF-8,
is a protocol error. After `closing`, a write no longer gives up on a signal and has 2 s
(`TEARDOWN`) to finish. `close` shuts the write side, then reads and drops whatever the peer sent
that the runner has not read, until a read would block or the peer closes its end. A run that ends
in the peer's turn, on a protocol error or a `stop`, leaves the rest of that turn unread, and on
Linux a Unix socket closed with unread input resets the connection: the peer's read to end of file
then fails with `ECONNRESET` instead of returning `stats`.

### Native code

esp32sim runs the guest's code in blocks, and on some hosts compiles a block to the host's machine
code. Nothing in `runner/src` turns that off (esp32sim's own `--no-jit` is a command-line option of
its CLI, which the runner does not use, and the runner attaches no observer, which would), so the
runner gets native code wherever esp32sim has it, from the pin `b198e6e` on
(mikroverk/esp32sim#543) for every chip on both architectures:

| Host | Classic ESP32, S3 (Xtensa) | C3, C6, P4, S31 (RISC-V) |
|---|---|---|
| AArch64, Linux or macOS (CI's `macos-15`, the `macos-arm64` runtime) | native, each block compiled as it is decoded | native, a block compiled after 32 runs (`RV32_JIT_HOT`) |
| x86-64, Linux or macOS (CI's `ubuntu-24.04`, the `linux-x86_64` runtime) | native, a block compiled at its 32nd entry (`XTENSA_JIT_HOT`), from the pin `cbbc7a7` on (mikroverk/esp32sim#502) | native, a block compiled after 32 runs (`RV32_JIT_HOT`), from the pin `b198e6e` on (mikroverk/esp32sim#543); before, the block interpreter only |
| other architectures | the block interpreter | the block interpreter |

The `linux-x86_64` runtime is a plain `cargo build --release` for `x86_64-unknown-linux-gnu` on
`ubuntu-22.04` ([runtime releases](../cicd.md#runtime-releases)), which is a target esp32sim's
x86-64 backends are built for. The end line's `B blocks compiled` ([runner](runner-user.md)) is the
sum over the cores of `Core::code_cache_stats`'s third field, the blocks compiled on an Xtensa
core and the regions compiled on a RISC-V one, counted from the start of the run (the cores and
their counters outlive resets and power cycles, and a flush of the cache does not clear them). It
counts compilations, not what ran natively: more than 0 shows that esp32sim compiled code for the
run, not how many of the guest's instructions went through it. A compiled block can still run on the
interpreter: on the S3, while the bus has a deferred virtual quantum armed (`defer_armed`,
`esp32s3/src/bus.rs:939`), esp32sim runs every block there (`xtensa-lx7/src/block.rs:833-834`); on
the classic ESP32 a long run is such a quantum too, but its bus refuses a register access itself
(`refuses_deferred`, `esp32/src/bus.rs:728`), so native code runs in it
([long runs](#long-runs-of-a-lone-core-on-the-classic-esp32)).
Native code changes only the host's work: the guest's instructions, its times and
its console are the interpreter's, bit for bit (esp32sim's differential test), and the end line's
instructions and slices are the same on every host.

The runner sets neither `XTENSA_JIT_HOT` nor `RV32_JIT_HOT`, so a run takes esp32sim's defaults, or
what the environment gives: on CI's x86-64 runner no other `XTENSA_JIT_HOT` was better on every
workload (decision "The runner leaves XTENSA_JIT_HOT at esp32sim's default"). From the pin
`cbbc7a7` (mikroverk/esp32sim#503), on the classic ESP32's and the S3's cores (Xtensa), a block the
direct-mapped block cache is about to drop moves into one of 16 384 victim slots per core, probed
after a miss, so that it is not decoded, and on x86-64 compiled, again; the RISC-V chips keep the
direct-mapped table alone. What both did to the runner's user CPU per emulated second, measured with
`tools/idle_skip` (stage 0 findings, "Native code on x86-64"): on CI's x86-64 runner, 61 % less on
a busy S3 image and 11 to 15 % less on the classic chip's idle, modem and Wi-Fi workloads, the same
with `bt`; on an M2 Pro, where native code was there before, 6 and 10 % less on the modem and Wi-Fi
workloads from the victim slots, and about 3 % more on the busy S3 image.

From the pin `b198e6e` on (mikroverk/esp32sim#544) an Xtensa core runs consecutive blocks in one call,
compiled or not (`run_blocks`, `xtensa-lx7/src/block.rs:479-488`), as the RISC-V cores did, and goes
back to `Machine::step_blocks` only where esp32sim has something to do between two blocks: a trap, an
interrupt line that may have moved, a deferred device access, a sleeping core, or the address of a stub
or a hook. Before, it went back after every block.

What the pin `b198e6e` did (stage 0 findings, "Native code on x86-64, on the RISC-V chips too"): on
CI's x86-64 runner, 12 to 22 % less on the C3's and the C6's idle, `bt` and Wi-Fi workloads, from
native code; 31 % less on the classic ESP32's and 17 % less on the S3's with `bt`, whose blocks are
also no longer cut where an address only shares a filter bit with a Bluetooth hook; and 9 to 12 %
less on both chips' other workloads, busy or mostly idle. On an AArch64 Mac the classic ESP32 and
the S3 take 3 to 22 % less, and the C3 and the C6, which had native code there before, the same.

What a compiled load or store does depends on the bus. Where the bus gives esp32sim a table of its
memory (`Bus::fast_mem`), it is a lookup and one host access; elsewhere it calls a helper that goes
through the bus. The S3's bus had the table before; the classic ESP32's has it from the pin
`7b6559d` on (mikroverk/esp32sim#521, `esp32/src/fast_mem.rs`):

| Classic ESP32 memory | Compiled loads and stores |
|---|---|
| internal SRAM (DRAM from `0x3ffa_e000`, IRAM, the cache RAM), RTC FAST | in the table, but a store into the first 3 bytes of a 256-byte page or across its end goes through a helper |
| mask ROM, flash pages the PRO CPU's MMU maps wholly inside the flash | loads in the table, stores through a helper |
| registers, PSRAM, RTC SLOW, the ROM's data below `0x3ffa_e000` | through a helper |

While the interrupt lines are dirty (`irq_dirty`) a block gets an empty table, so every access of it
takes the helper, which ends the block there as before. The table is filled when the bus is made,
when `set_flash_size` replaces the flash, and at each write of the PRO MMU's table, and holds
pointers into the bus's buffers: the runner may change the memories' contents, as a power cycle and
`flash_write` do through `load_bytes` and `write_flash`, but must not replace a buffer.
On CI's x86-64 runner the runner took 10 % less user CPU per emulated second on a busy classic image,
12 % less with `wifi` and 5 % less on the idle workload; on an M2 Pro 15 % less on the busy image,
10 % less on the idle and modem workloads, and less with `wifi` by an amount the runs do not settle.
With `bt` the difference is small on both, on the M2 within the noise (stage 0 findings, "Native
loads and stores on the classic ESP32").

### Where the host time goes on the classic ESP32

While both cores wait in `waiti`, esp32sim's `Machine::run` moves time on in idle steps, each
followed by the bus's `after_round`. A step is at most `Machine::idle_chunk` CPU cycles
(`esp-soc/src/machine.rs:787`), and never past `max_cycles`, which `run_until` sets to the slice's
end. On the classic ESP32, from the pin `b6d2b84` on (mikroverk/esp32sim#489), that bound is the
bus's `idle_skip_limit` (`esp32/src/soc.rs:154-157`), 2³¹ − 1 bus cycles in CPU cycles, instead of
`IDLE_CHUNK`, 512 CPU cycles (`esp32/src/soc.rs:24`): the step goes straight to the bus's
`next_deadline` (timer groups, LEDC, RMT, queued UART input, the board), so an idle stretch is one
step instead of one per 512 cycles. `idle_skip_limit` is 0, which keeps the 512-cycle chunk, in deep
sleep and while `untimed_activity` holds (`esp32/src/periph.rs:1268-1276`): an MCPWM unit clocked,
an I2S port streaming, the RTC watchdog enabled (WDTCONFIG0 bit 31), or the Wi-Fi MAC clocked with
something attached to the air side. `idle_chunk` also keeps the chunk while the machine has an
observer, real-time pacing or esp32sim's web UI (`esp-soc/src/machine.rs:1129-1133`). The C3 and the
C6 have a limit of their own ([below](#idle-time-on-the-esp32-c3-and-the-esp32-c6)). The other chips
have none (the default is 0, `esp-soc/src/soc.rs:240`) and keep their chunk: 512 CPU cycles on the S3
(`esp32s3/src/soc.rs:23`), 64 on the P4 and the S31.

What that means for each configuration of the runner on the classic chip:

| Configuration | Idle steps | Why |
|---|---|---|
| no `--wifi`, `--wifi-sta` or `--realtime`, whatever else: `--board` with `watch` and `uart_cfg`, UART models, `--sd-spi`, `--i2c-device`, `--bt`, `--no-bt`, `--flash-out` | to the next deadline | the runner adds no observer (`add_observer`), function probe or web UI in any mode. The board's hooks (`SocketBoard`, `CardBoard`) and the `--no-bt` stub (`Machine::stubs`) are not observers. `SocketBoard`'s `next_deadline` is the far future: what the peer drives reaches the chip at a slice boundary, and a slice ends at each input's time (`slice_end`) |
| `--wifi` or `--wifi-sta` | 512 cycles while the guest's Wi-Fi MAC is clocked; to the next deadline while it is not | `attach_wifi` attaches esp32sim's access point and the Ethernet relay, so the link is never detached. A station in modem sleep, ESP-IDF's default `WIFI_PS_MIN_MODEM`, gates the MAC's clock between beacons (DPORT `WIFI_CLK_EN`, `esp32/src/periph.rs:1151-1154`): in `http_request`'s first 60 s, 2 298 of the guest's writes to those registers left the clock off |
| `--realtime` | 512 cycles, from `PACING_FROM` on | `start_pacing` turns on esp32sim's pacing (`rt.enabled`) |
| firmware that streams I2S, clocks MCPWM, or keeps the RTC watchdog on | 512 cycles while it does | `untimed_activity`. ESP-IDF's startup disables the RTC watchdog unless `CONFIG_BOOTLOADER_WDT_DISABLE_IN_USER_CODE` is set; no validation image or example sets it, nor do the Arduino-ESP32 3.3.4 libraries (`sdkconfig`) |
| deep sleep | not `run` at all while `sleeps_through` holds; 512 cycles while it does not (the RTC watchdog on) | the run loop steps through the sleep with `sleep_until` ([Deep sleep on each chip](#deep-sleep-on-each-chip)); esp32sim's `idle_skip_limit` is 0 in deep sleep |
| the supply off | not `run` at all | `idle_until` sets the bus's cycle |

The skip never goes past a slice's end, so how long the slices are bounds what it saves. An awake
slice ends at the next millisecond of emulated time at the latest (`slice_end`); up to #424 it also
ended at the peer's `latency` while nothing was unacknowledged, 100 µs with the `bt` fixture. Each slice costs the runner its
boundary (`boundary`, `feed_console`) and one `run_until`. The end line counts the slices
(`session::SLICES`): one per boundary that starts a `run_until`, an `idle_until` with the supply off
or a `sleep_until` in deep sleep, so not the boundary that ends the run. Measured with
`tools/idle_skip` (stage 0 findings, "Idle skip on the classic ESP32"): the skip cut the runner's
user CPU per emulated second by about 68 % on an idle image and on a modem session, 52 % with `bt`
and 43 % with `wifi`, with the guest's instructions and console unchanged. With `bt` the 100 µs
bound was about a third of what was left, which ending a slice at an event instead has saved (stage 0
findings, "Slices that end at an event"). The millisecond stays, and why: decision "The run loop keeps
its slice bounds under esp32sim's idle skip".

### Long runs of a lone core on the classic ESP32

The two cores of the classic chip take turns, 64 instructions each (`QUANTUM`), and after each round of
turns the devices get the time, and the interrupt lines are looked at. Most of the
time one core waits in `waiti`, or is still held in reset, and the turns interleave nothing. From the
pin `cb4bdb4` on (mikroverk/esp32sim#542) the busy core then runs over many rounds in one go, up to
`Machine::vq_max`, 1024 (`VQ_DEFAULT`, `esp32/src/soc.rs:26`), and the rounds it completed are closed
in one step (`vq_run`, `vq_close_rounds`, `esp-soc/src/machine.rs:942-977`, `:1010-1020`). It is only
speed: the guest's instructions, its times and its console are those of single rounds. The other
chips do not do it natively.

A long run ends before anything could fall due in it (`vq_quanta`, `:988-1005`, `run_ahead_limit`,
`esp32/src/soc.rs:164-175`): at `max_cycles`, so never past the slice; at the bus's next deadline, a
UART's receive timeout and an RMT level among them; at the wrap at which an LEDC duty changes; at
the next beacon or timer of the Wi-Fi link; where the sleeping core wakes. And it stops in front of
an instruction that accesses a peripheral register, and in front of a VHCI hook, which then run in a
single round. So a firmware that reads a register every few instructions gains nothing, and may pay
a little: upstream measured 2.3 % more CPU on x86-64 for an Arduino `loop()` that reads one in 78 %
of its rounds. In the runner:

| Configuration | Rounds of a lone busy core | Why |
|---|---|---|
| any without `--realtime`: `--board`, UART models, `--sd-spi`, `--i2c-device`, `--bt`, `--no-bt` | long runs | `SocketBoard` names a `next_deadline`, the far future, without which a board on UART pins keeps single rounds; `CardBoard` has no UART pins. The `Forwarder` of `--bt` has no deadline either, but the bus asks it for none: the guest polls it. The stub of `--no-bt` ends a block, not a run |
| `--wifi`, `--wifi-sta` | long runs, to the link's next time; single rounds while a frame waits for the guest's receive ring or to be sent | esp32sim's NAT, whose open flows keep single rounds, does not exist in the runner's relay mode (`StationLink::quiet_until`, `esp-soc/src/wifi.rs:967-975`): the network is the peer's |
| `--realtime` | single, from `PACING_FROM` on | esp32sim's pacing (`rt.enabled`) |
| firmware that streams I2S, clocks MCPWM, or keeps the RTC watchdog on | single while it does | `untimed_device` (`esp32/src/periph.rs:1272-1276`) |
| deep sleep | none | no core runs |

`ESP32SIM_VQ=1` in the runner's environment gives single rounds back. Long runs held 34 to 73 % of
the instructions of images that sleep most of the time, with and without `--bt` and `--wifi`, and
99.7 % of mbedTLS in software (stage 0 findings, "Long runs of a lone core on the classic ESP32").

Against the pin before, `b198e6e`, the runner takes 32 % less host CPU for mbedTLS in software on CI's
x86-64 runner and 30 % less on an M2 Pro, and 2 to 6 % less for the images that sleep most of the time.
The S3, which has no long runs, takes 4 to 8 % more with `--bt` on x86-64 (stage 0 findings).

### Idle time on the ESP32-C3 and the ESP32-C6

From the pin `60e94fc` on (mikroverk/esp32sim#526) the two chips' buses have an `idle_skip_limit` too
(`esp32c3/src/soc.rs:120-128`, `esp32c6/src/soc.rs:104-114`): a core in `wfi` goes to the bus's
`next_deadline` in one step, where it went 64 cycles at a time (`IDLE_CHUNK`), about 2 500 steps for
a slice of 1 ms at 160 MHz. The step still ends at `max_cycles`, the slice's end. The guest sees the
same interrupts at the same cycles.

**The board's deadline.** The two buses keep the chunk under a board on UART pins that names no
`next_deadline`, since it may answer at any cycle (`untimed_uart_board`, `esp32c3/src/soc.rs:308`;
`esp32c6/src/soc.rs:109`). The harness's board is one, so `SocketBoard::next_deadline` is
`Some(VirtualCycle::MAX)`: never. That is true of it because nothing waits in the board while `run`
runs. The peer's bytes and levels wait in `Session` and reach the chip at the boundary they come due
at (`deliver`, `take_gpio_inputs`), where a slice ends; `uart_rx` returns no bytes;
and the SD card and the I2C devices have nothing to raise: they act only in a transaction the guest
starts, and a delay of the card is a time it compares with [its clock](#the-boards-clock) then, which
goes on without a deadline. With `None` instead,
the new pin alone saves nothing under the harness and costs 4 to 8 % more on an idle guest (stage 0
findings, "Idle skip on the ESP32-C3 and the ESP32-C6"). A board that comes to hold something back
between two slices must count it in the deadline. On the other chips the far future changes nothing:
they take the earliest of their own deadlines and the board's, and the P4 does not ask the board.
`CardBoard`, without `--board`, has no UART pins and needs none.

What else decides how far a step goes, in the runner's configurations:

| Configuration | Idle steps | Why |
|---|---|---|
| no `--wifi`, `--wifi-sta` or `--realtime`, whatever else, `--bt` included | to the next deadline | nothing below runs. The forwarder of `--bt` has no deadline of its own either: the guest's controller task polls it |
| `--wifi` or `--wifi-sta` | to the next deadline, or at least 64 cycles short of the link's next beacon or timer, in whole steps of 64 (`StationLink::quiet_until`, `esp-soc/src/wifi.rs:967-975`) | esp32sim's own network, whose open flows or `--hostfwd` would keep the chunk, does not run under the Ethernet relay (`host_may_answer`, `esp-soc/src/wifi.rs:957-959`). While a frame waits, for the station's ring or for the run loop to take it, the chunk stays |
| `--realtime` | 64 cycles, from `PACING_FROM` on | `rt.enabled` |
| firmware that receives I2S, or has an LEDC overflow or plain duty-update interrupt enabled; on the C3 the RTC watchdog on; on the C6 MCPWM clocked | 64 cycles while it does | `untimed_activity` (`esp32c3/src/periph.rs:397-400`, `esp32c6/src/periph.rs:583-585`). ESP-IDF's startup disables the RTC watchdog, as on the classic chip |
| firmware that enables the USB-Serial/JTAG start-of-frame interrupt | at least 64 cycles short of the next one, every 250 µs | `UsbSerialJtag::sof_due` |
| deep sleep | not `run` at all while `sleeps_through` holds; 64 cycles while it does not | as on the classic chip |

esp32sim's link controller of `--ble full` keeps the chunk for an event it has queued; the runner never
enables it. Measured with `tools/idle_skip`, the runner's user CPU per emulated second fell by 97.8 %
(`idle_c3`), 93.9 % (`bt_c3`), 96.6 % (`wifi_c3`), 96.9 % (`idle_c6`), 92.6 % (`bt_c6`) and 93.5 %
(`wifi_c6`) on an M2 Pro, and by 97.4, 94.2, 95.4, 95.8, 90.2 and 89.8 % on CI's x86-64 runner, with
the guest's instructions, end time, slices and console unchanged (stage 0 findings, as above).

## --realtime

`--realtime` sets `Options.realtime`, and needs `--board`. Without it nothing below happens: no wall
clock is read, the guest is not paced, and the `hello` says `emulated-fifo-write`.

- `Session::handshake` sends `protocol::hello(protocol::WALL)`.
- `Session::start_pacing`, called in `drive` just before `run_until`, at the first slice boundary at
  or after `PACING_FROM`, 2¹⁶ bus cycles, calls `Guest::start_pacing`, which sets `rt.enabled`, and
  sets `anchor` to `(Instant::now(), 0)`: that instant is emulated time 0, esp32sim's convention. It
  comes after any turn taken at that boundary, so a turn held before does not count. A slice with
  the supply off calls neither: it does not run the guest, and esp32sim would take its anchor only
  when it next does.
- `Session::follow_resyncs`, at the start of `boundary`, moves `anchor` to `(Instant::now(), ns(now))`
  when `Guest::resyncs`, `rt.resyncs`, has grown. esp32sim's own anchor is private, so this is the
  only way to learn it moved.
- `Session::wait_for_wall_time`, before each `take_turn` in `boundary`, calls `Link::wait_until` with
  `anchor + (b - at)`. A guest behind wall time gets an instant already past, and goes on at once.
  Turn 0 in `drive` does not come here, and nothing waits before `anchor` is set.
- `SocketLink::wait_until` reads the socket in `POLL` steps, keeping what it reads for `recv`, while
  more than `POLL` is left, then sleeps what remains. A signal is `LinkError::Signal` and end of file
  `LinkError::Gone`, as in `recv`.
- `Session::finish` puts `Guest::resyncs` in `Stats::rt_resyncs`, which `protocol::stats` writes.

esp32sim's pacing itself is `Machine::rt_pace`
([protocol 12.1](../protocol.md#121-the-runner-under---realtime)).

## Interfaces

The command line and the usage text: [runner-user.md](runner-user.md#run-an-image).

- stdin: not read.
- `--parent-fd N`: a descriptor the runner inherits, read on a thread of its own named
  `parent-fd` (`parent::watch`) and never written. `watch` first calls `libc::fstat` on it and
  refuses, without taking it, a descriptor that is not open or not a FIFO (`S_IFIFO`): a file or
  `/dev/null` would end the run at once, a terminal would lose its input. Then it takes it with
  `File::from_raw_fd`. What the read returns is dropped; at end of file, or a
  read that fails but for `EINTR`, the thread sets the run's `parent_gone` flag, then the signal
  flag below, both `SeqCst`, and ends. The run loop and `SocketLink` see the signal flag where
  they see a signal's, relaxed, and `Session::run` turns the `End::Signal` that follows into
  `End::PeerGone(parent::GONE)` when an acquire load of the signal flag, then `parent_gone`, find
  both set, before `--flash-out` and `finish`: no `stats`, exit 4. The acquire load is what makes
  the store of `parent_gone` visible there. Because the signal
  flag is set, a `SIGTERM` or `SIGINT` after that ends the process at once with `128 + N`.
- stdout: the guest's console, UART0 or with `--console-port usb` the USB-Serial/JTAG
  controller, and nothing else, written by esp-soc's `Machine::drain_console`, so
  that whoever reads stdout alone gets the guest's output as the guest wrote it; nothing with
  `--console socket`. The runner's own lines go to stderr. Under the backend the two meet again: pytest-embedded's
  `DuplicateStdoutPopen` writes stdout and stderr into one log, `dut.log`; the test's console
  expects read the `console` messages of `--console both` instead.
- stderr, from the runner (formats from `main.rs` and `sd_card.rs`):
  - `esp32tl-runner: SD card on SCLK GPIO {sclk}, MOSI GPIO {mosi}, MISO GPIO {miso}, CS GPIO
    {cs}: {image} ({KiB} KiB, write-through)` with `--sd-rw`, else `esp32tl-runner: SD card slot
    on SCLK GPIO {sclk}, MOSI GPIO {mosi}, MISO GPIO {miso}, CS GPIO {cs}: empty`
  - `esp32tl-runner: Wi-Fi access point '{ssid}' bssid {bssid} channel {channel} ({security}),
    its network on the socket`, with `--wifi`; `{security}` is `WPA2-PSK` with a `psk`, else
    `open`, and `{bssid}` is lowercase hex with colons (`esp_soc::wifi::mac_str`)
  - `esp32tl-runner: Wi-Fi network around: '{ssid}' bssid {bssid} channel {channel} {rssi} dBm
    ({security})`, one per `--wifi-nearby`, `WPA2-PSK` when it is `secure`
  - `esp32tl-runner: ROM {path}`
  - `esp32tl-runner: flash {offset:#x}: {path} ({len} bytes)`
  - `esp32tl-runner: Bluetooth controller on the socket, VHCI hooks from {path}`, with `--bt`
  - `esp32tl-runner: no Bluetooth controller: the guest's call to esp_bt_controller_init
    ({addr:#x}, from {path}) ends the run`, with `--no-bt`, or `esp32tl-runner: --no-bt: {path}
    has no esp_bt_controller_init, nothing to stop` for an ELF without it
  - `esp32tl-runner: chip reset at {seconds:.6} s, cause {cause:#x}`
  - `esp32tl-runner: SD card: reading block {lba}: {error}`, `writing block {lba}: {error}` and
    `erasing blocks {lo} to {hi}: {error}`, when the image file fails, and
    `putting block {block} back: {error}`, when it does at a power cut
  - `esp32tl-runner: SD card out at {seconds:.6} s: {image}`, `esp32tl-runner: SD card in at
    {seconds:.6} s: {image} ({KiB} KiB, write-through)` and `esp32tl-runner: SD card refused at
    {seconds:.6} s: {image}: {error}`, as the peer's `sd_card` comes due
  - `esp32tl-runner: SD card: {commands} commands, {read} blocks read, {written} blocks
    written`, with `, {errors} image errors` when there were any, `, {faults} operations faulted`
    when a rule that fails or delays met any (`Stats::faults`), `, {observed} operations
    observed` when a rule that observes met any (`Stats::observed`), and `; while it ran, cards put
    in: {inserted}, taken out: {removed}` when the peer changed the card, before the stop or end
    line
  - `esp32tl-runner: SD card: the guest stalled {count} times, for {seconds:.6} s` after it, with
    `--sd-stall` (`Stats::sd_stall`)
  - `esp32tl-runner: stop: {VARIANT} at {seconds:.6} s ({wall:.1} s wall, {reboots} resets)`
  - `esp32tl-runner: the emulator stopped before --max-seconds: {stop:?}`
  - with `--board`, instead of the last two: `esp32tl-runner: end: {cause} at {seconds:.6} s
    ({wall:.1} s wall, {resets} resets, {turns} turns, {instructions} instructions, {slices}
    slices, {cpu:.2} s user CPU, {compiled} blocks compiled)`, with `Stats::instructions`,
    `session::SLICES`, `user_cpu` (`getrusage(RUSAGE_SELF)`'s `ru_utime`) and `compiled`, the sum
    over the cores of the third field of esp32sim's `Core::code_cache_stats` ([native
    code](#native-code)), and
    `esp32tl-runner: end: cannot connect to the peer at {board}: {error}` when the connection
    fails
- The socket, with `--board`: NDJSON both ways, as [the protocol](../protocol.md) specifies;
  `protocol.rs` writes and parses every message, `session.rs` decides when each goes.
- Exit codes: 0 for `Stop::Halted`, and with `--board` for `stop` from the peer and for
  `SIGTERM` or `SIGINT`; 1 for any other stop; 2 for usage errors and inputs that cannot be
  loaded; 3 for a protocol error by the peer; 4 when the connection fails, the peer is gone, or
  `--parent-fd` reaches end of file;
  `128 + N` for a second signal with `--board`. esp32sim also exits 2 on a usage error, but panics (exit 101) on a ROM ELF it
  cannot load. 0 and 1 follow the stop line; 2 comes before the run starts, without it. A panic,
  in the runner or in esp32sim during the run, exits 101 with Rust's panic message and no stop
  line: `[profile.release]` does not set `panic = "abort"`. The backend reports it as any other
  exit code.
- Signals, without `--board`: none handled; `main` and `run` install no handler. A signal ends
  the process with its default action, wherever the run is, with no stop line and none of the
  codes above: `Popen.returncode` is minus the signal's number (`-15` for `SIGTERM`).
- Signals, with `--board`: once connected, `run_with_board` registers, for `SIGTERM` and
  `SIGINT`, signal-hook's `flag::register_conditional_shutdown` with status `128 + N` and then
  `flag::register` on one `AtomicBool`. The first signal only sets the flag, which the run loop
  reads before each slice and `SocketLink` after each blocked read or write of at most 20 ms;
  the run then ends as [the protocol, section 9](../protocol.md#9-ending-a-run) says, with
  `stats` and exit 0. A second one finds the flag set and exits the process at once with
  `128 + N`, without `stats`. Before the connection, signals keep their default action. The
  handlers are registered before the session sends its `hello`, so `Esp32Sim.close`, which starts
  the runner with `--board`, waits for that `hello` before its `SIGTERM`, sends one only, and
  passes exit code 0 alone ([esp32sim-backend-technical.md](esp32sim-backend-technical.md)).

The flag names copy esp32sim's ([plan, 4.2](../implementation-plan.md#42-runner-crate)), so that a
run reads the same in both. A switch to `esp32sim --board socket:` would not be a rename:
mikroverk/esp32sim#388 landed that board with a protocol of its own, for the UARTs and, at the pin
`b6d2b84`, the GPIOs, on the classic ESP32, the S3 and the C6
([protocol §10](../protocol.md#10-relation-to-mikroverkesp32sim325)).

## Configuration

| Name | Read by | Effect |
|---|---|---|
| `ESP32SIM_ROM_DIR` | `find_rom` | first place to look for `esp32_rev300_rom.elf` when `--rom` is absent |
| `HOME` | `find_rom` | `$HOME/.espressif/tools/esp-rom-elfs/*/` is the second place |
| `ESP_EMU_DEBUG`, `ESP_EMU_DEBUG_<AREA>`, `ESP_EMU_RT_LOG`, `ESP_EMU_LOG_ALL` | `esp32::machine`, through esp-soc's `DebugFlags::from_env` (`esp-soc/src/debug.rs`) | esp32sim's debug output on stderr |

`$IDF_TOOLS_PATH` is not read: `scripts/fetch-rom-elf` honours it, `find_rom` does not.

The socket's limits are constants, not options:

| Constant | Value | Effect |
|---|---|---|
| `transport::POLL` | 20 ms | longest a read or write blocks before the signal flag and the time limits are looked at |
| `transport::WRITE_BUFFER` | 64 KiB | queued output at which a `send` writes out |
| `transport::LIVE` | 20 ms (wall) | how long a queued line waits before `idle` writes it out between slices |
| `transport::TEARDOWN` | 2 s (wall) | how long the last messages of a run may take to write |
| `protocol::MAX_LINE` | 1 MiB | the longest line from the peer; a longer one is a protocol error |
| `session::MAX_DATA` | 48 KiB | the most bytes one `uart_tx` or `console` message carries |
| `session::RX_FIFO` | 128 | the RX FIFO's size on all four chips: a byte that finds it full is lost, and counted as `rxfifo_ovf` |

**Wi-Fi** is configured on the command line only: `--wifi` and `--wifi-nearby`
([runner-user.md](runner-user.md#put-a-wi-fi-access-point-on-the-air)). The frame limits are
`protocol::ETH_MIN` (14) and `protocol::ETH_MAX` (1518), an Ethernet frame without FCS as esp32sim's
relay takes it. The relay's own limit, `RELAY_FRAME_MAX` (`esp-soc/src/wifi.rs:657`), counts the 4
bytes of libpp's guard word that end every frame from the station, so a 1500-byte datagram's frame,
1518 bytes with them, is the longest it passes ([protocol
5.15](../protocol.md#515-eth_tx-and-eth_rx-ext-m7)). The 64-frame queues and the 400 µs between
received frames are esp32sim's (`esp-soc/src/wifi.rs:657-660`). esp32sim's `wifi-frames` debug area
(`ESP_EMU_DEBUG=wifi-frames`, or `ESP_EMU_DEBUG_WIFI_FRAMES`) logs the access point's frames on
stderr, `[wifi] AP -> …`: `attach_new` takes the machine's debug flags. It also logs each frame
the station sends, `[wifi] TX queue {queue} desc {address} {length} bytes …`, with its transmit
descriptor's length (`esp32/src/wifi.rs:183-204`).

**The SD card's image** comes from `esp-periph`, the esp32sim crate of the peripheral models,
pinned like the others: its `SdStore` trait and `FileStore`, the store of esp32sim's own
`--sd-rw`; the unit tests use its `MemStore`.

**Dependencies besides esp32sim.** `signal-hook` 0.4 (`default-features = false`) for the signal
handlers: std cannot install one. `libc` 0.2, already in the lock file through `signal-hook`, for
the `fstat` of `--parent-fd`'s descriptor before the runner takes it: std's `metadata` needs a
`File`, which would own a descriptor that may not be open. JSON goes through esp-soc's own parser
(`esp_soc::json`, which its Cooja link uses) and `esp_soc::web::json_escape`, so the crate adds no
JSON crate.

**The esp32sim pin.** esp32sim is not on crates.io, so `runner/Cargo.toml` takes the chip crates
`esp32`, `esp32s3`, `esp32c3`, `esp32c6`, `esp32p4` and `esp32s31`, `esp-soc` (and `emu-core`, for
the `Bus` trait whose `tick` runs a deep sleep in long steps and for
`Stop::CostModelLifecycle` in a test) from
`https://github.com/mikroverk/esp32sim`, with `esp-periph` for the SD card's image store, each at
`rev = "cb4bdb4c330947bb7d68f6d929421a9193b331b0"`: the merge of mikroverk/esp32sim#553, with which
an S3 image built for a 16 KiB data cache (`CONFIG_ESP32S3_DATA_CACHE_16KB`) can use the 16 KiB
ESP-IDF adds to its heap at `0x3c000000`, where it panicked; past mikroverk/esp32sim#551, which gives
the S3 `EE.LDXQ.32` and `EE.STXQ.32`; past mikroverk/esp32sim#542, with which a lone busy core of the
classic ESP32 runs over many scheduling rounds in one go ([long
runs](#long-runs-of-a-lone-core-on-the-classic-esp32)); past mikroverk/esp32sim#544, with which
a classic ESP32 or S3 core runs consecutive blocks in one call; past mikroverk/esp32sim#543, which
runs the RISC-V chips' code as native x86-64 code, and mikroverk/esp32sim#537, which runs more of
the Xtensa chips' code so and ends their blocks at the exact addresses of stubs and hooks ([native
code](#native-code)); past mikroverk/esp32sim#535, with which the I2S input of the S3, the C3 and
the C6 takes TDM slots and a slave that shares the transmitter's clock; past mikroverk/esp32sim#533,
which gives the S3 an HMAC peripheral, whose keys only esp32sim's command line burns, and makes the
eFuse's RD_* registers read-only to the guest on the S3, the C3, the C6 and the P4;
past mikroverk/esp32sim#507, with
which the chips look a program counter up in the sorted addresses of the Bluetooth hooks before the
hash map ([Bluetooth](#bluetooth-the-guests-hci-on-the-socket)); past mikroverk/esp32sim#540, with
which an open-drain output that is HIGH leaves its pad to the pull or the board, on every chip but the
classic ESP32 ([protocol](../protocol.md#54-gpio_out-m3)); past mikroverk/esp32sim#532, which corrects
floating-point instructions of the Xtensa cores (`LSIP`, `SSIP`, `LSXP` and `SSXP` add their
offset after the access, `RECIP0.S` and `RSQRT0.S` give a seed, `MADDN.S` computes) and adds the S3's
`MV.QR`; past mikroverk/esp32sim#531, with which the frames the S3's I2S transmits, and their
interrupts, come at their exact cycle and not up to 256 cycles late; past mikroverk/esp32sim#529, with
which an I2C device can hold SCL before the ACK too ([I2C devices](#i2c-devices)); past
mikroverk/esp32sim#511, whose `StopRequest` lets a board end `run` (`Stop::Requested`,
[the first event ends its slice](#the-first-event-ends-its-slice)); past mikroverk/esp32sim#526, which lets the C3's and the C6's idle rounds skip to the
bus's next deadline ([idle time on the C3 and the C6](#idle-time-on-the-esp32-c3-and-the-esp32-c6));
past mikroverk/esp32sim#521, with which the classic ESP32's compiled loads and stores reach most of its
memory without a helper ([native code](#native-code)); past mikroverk/esp32sim#516, with which an
I2C device can hold SCL low on the S3, C3 and C6 ([I2C devices](#i2c-devices)); past
mikroverk/esp32sim#508, with which a UART raises its receive timeout after the idle line the firmware
asked for instead of at the first byte ([the receive timeout](#the-receive-timeout)); past
mikroverk/esp32sim#503, which
keeps a block its block-cache slot loses in victim slots on the Xtensa cores, past mikroverk/esp32sim#502, which runs
the classic ESP32's and the S3's code as native x86-64 code ([native code](#native-code)); past
mikroverk/esp32sim#501, with which a host's `write_flash` under the Bluetooth trampoline goes into esp32sim's copy of the code
there and `enable_ble` puts that code back once it accepts a new ELF, on the classic ESP32, the S3,
the C3 and the C6 ([Bluetooth](#bluetooth-the-guests-hci-on-the-socket)); past mikroverk/esp32sim#492, with
which the ESP32-C6's BLE hooks take Bluedroid's VHCI functions (`esp_vhci_host_send_packet`,
`esp_vhci_host_register_callback`) when the ELF links no NimBLE transport, for ESP-IDF v5.5.x images
only (`supported_idf`, `esp32c6/src/ble.rs:195`), so that ESP-IDF's Bluedroid GATT examples run on
the C6 as on the S3 and C3 ([Bluetooth on the C6](runner-user.md#chips)); past
mikroverk/esp32sim#491, which makes the classic chip's RTC watchdog in deep sleep and its RTC reset
(cause 16) what two ESP32-D0WDQ6 boards measured ([deep sleep on each
chip](#deep-sleep-on-each-chip)), and mikroverk/esp32sim#489, which lets the classic chip's idle
rounds skip to the bus's next deadline, still never past `max_cycles`, the end of the run loop's
slice. It retains mikroverk/esp32sim#472, which starts IO_MUX at its reset values on the classic ESP32, the S3, the
C3 and the C6, so that the console has its RX route after every reset without the runner
([UART0 RX reset state](#uart0-rx-reset-state)), and mikroverk/esp32sim#487, which wakes the S3,
C3 and C6 from deep sleep on their RTC timer, which the runner steps through and reports as on
the classic chip ([deep sleep on each chip](#deep-sleep-on-each-chip)), and keeps the C3's
RTC_CNTL, the reset-reason hint with it, through a reset
([the reset-reason hint](#the-reset-reason-hint)). It retains
mikroverk/esp32sim#471, whose S31 `read_flash` reads the flash the guest wrote since its last
reset ([the session](#the-session)), and mikroverk/esp32sim#462, which
puts GP-SPI MISO received by DMA into GDMA on the ESP32-S3, C3 and C6, so that ESP-IDF's SD SPI
driver reads the card of `--sd-spi` there. It bounds the host input its USB-Serial/JTAG controller
and its queued UARTs hold (mikroverk/esp32sim#406, #417), which the run loop paces
([the session](#the-session)). It retains mikroverk/esp32sim#379, which gives the ESP32-S3, C3 and
C6 the virtual station that joins a guest SoftAP (`--wifi-sta`), mikroverk/esp32sim#371, whose
station sends a keep-alive after 8 s without sending, and
mikroverk/esp32sim#353, with which the classic ESP32's VHCI takes a packet from PSRAM that is
mapped and readable, so that a Bluedroid allocating from PSRAM gets its HCI through ([stage 0, gap 8](../stage0-findings.md#gaps)).
`esp_bt_controller_enable` takes the mode of init's config from mikroverk/esp32sim#347 on, so that
a firmware for Bluetooth Classic alone gets its controller (gap 2); a deep sleep wakes on its RTC
timer from mikroverk/esp32sim#336 on (gap 4), and images built for chip revision v3.0 boot from
mikroverk/esp32sim#322 on
([plan, findings 3 and 5](../implementation-plan.md#1-findings-that-amend-the-specification)).
Since mikroverk/esp32sim#344 the classic UART queues host bytes that do not fit the RX FIFO; the
run loop hands each byte to the `Uart` inside it, which drops it ([the session](#the-session)).
Why this revision:
[decisions](../decisions/runner.md#esp32sim-is-pinned-past-long-runs-of-a-lone-core-on-the-classic-esp32).
Every esp32sim crate is pinned to the same revision, and `runner/Cargo.lock` resolves all of them
from that one source; the Makefile builds with `--locked`. This revision is the project's esp32sim
pin: changing it here changes it everywhere.

**Toolchain.** `runner/rust-toolchain.toml` pins channel `1.99.1`, profile `minimal`, with
`clippy` and `rustfmt`: the release the runner was first built with
([plan, section 8](../implementation-plan.md#8-environment-checked-on-this-machine-2026-10-29)).
`rust-version = "1.95"` in `Cargo.toml` is the real minimum, for a toolchain that ignores
`rust-toolchain.toml` (one not from rustup): at the pin, `esp-soc/src/nat/std_transport.rs` calls
`AtomicUsize::try_update`, stable since 1.95. rustup reads `rust-toolchain.toml` from the
directory cargo runs in, not from `--manifest-path`, so the Makefile runs cargo in `runner/`.

**Profiles.** `make build-runner` and `make test-runner` take `RUNNER_PROFILE` (default `release`;
[development guide](../guides/development.md)). Dependencies take their profile from the top
crate, not from esp32sim's workspace, so the profiles here decide how fast the emulator is:

| Profile | Settings | Why |
|---|---|---|
| `release` | `opt-level = 3`, `debug = 1`, `lto = "fat"`, `codegen-units = 1` | a copy of esp32sim's release profile: what tests run, into `target/release/` |
| `dev` | `opt-level = 3`, `debug-assertions = false`, `overflow-checks = false` | local iteration, into `target/debug/`. After a change to the runner, a release build links everything again with fat LTO, about 10 s on an M2 Pro against 0.3 s in dev. Optimised all the same, because an unoptimised emulator is too slow to boot an image; checks off as upstream, which builds and tests only in release |

`make test-runner` uses the same profile as `make build-runner`, so the tests reuse its build of
esp32sim; in release the test binary still costs a fat-LTO link, not a rebuild.

## Failure modes

Every message starts with `esp32tl-runner: `. Usage errors exit 2 and add a second line,
`run esp32tl-runner --help for the usage`:

| Message | Cause |
|---|---|
| `{flag} needs a value` | a flag that takes a value is the last argument |
| `unknown argument {flag:?}` | anything not in the usage, `--flash-mb=8` included |
| `--chip is required (esp32, esp32s3, esp32c3, esp32c6, esp32p4, esp32s31)` | no `--chip` |
| `--chip {c}: not one of esp32, esp32s3, esp32c3, esp32c6, esp32p4, esp32s31` | another chip; `c` is lowercased |
| `--max-seconds is required` | no `--max-seconds` |
| `--max-seconds: expected a positive number of seconds, got {v:?}` | not a number, 0 or less, `inf` or `NaN` |
| `nothing to run: give the images with --flash-at OFFSET=FILE` | no `--flash-at` |
| `--flash-at {spec}: expected OFFSET=FILE` | no `=`, or a valid offset with nothing after it (`zz=` gets the next message) |
| `--flash-at {spec}: bad hex offset {offset:?}` | the offset is not hex after every leading `0x` is trimmed (`0x0x1000` is `0x1000`; `0X` is not trimmed) |
| `--flash-mb: the flash takes 1, 2, 4, 8 or 16 MiB, got {v:?}` | any other value |
| `--psram-mb: {title} supports only {sizes} MiB, got {v:?}` | a size the chip's `Profile::psram_mb` does not list, nor 0: `the classic ESP32 supports only 0 or 4`, `the ESP32-S3 supports only 0, 2, 4 or 8`, `the ESP32-C3 supports only 0`, `the ESP32-P4 supports only 0, 16 or 32`, `the ESP32-S31 supports only 0 or 16` |
| `--wifi: {chip} {no_wifi}`, `--wifi-sta: {chip} {no_wifi}`, `--bt: {chip} has no VHCI hooks in esp32sim`, `--no-bt: {chip} has no Bluetooth in esp32sim`, `--sd-spi: {chip} tells the board no SPI pins in esp32sim` | the flag on a chip whose `Profile` says esp32sim lacks it: each of them on `esp32p4` and `esp32s31`. `{no_wifi}` is the chip's `Profile::no_wifi`: `has no Wi-Fi in esp32sim` on the P4, as esp32sim's own CLI says of it, and `has no Ethernet relay in esp32sim` on the S31, which has esp32sim's access point and station but not the relay the peer's network goes through (#229, G7). `Profile::wifi_station` is `Profile::wifi` on every chip, and `no_wifi` is empty exactly where they are true (`chip::tests`) |
| `--console: expected stdout, socket or both, got {v:?}` | any other value |
| `--console-port: expected uart0 or usb, got {v:?}` | any other value |
| `--console-port usb: {chip} has no USB-Serial/JTAG controller` | `--console-port usb` on a chip whose `Profile::usb_serial_jtag` is false: `esp32` |
| `--console socket and both send the console to the peer: they need --board` | `--console socket` or `both` without `--board` |
| `--board {spec}: expected socket:PATH or tcp:HOST:PORT` | neither prefix (`--board none`), an empty path, an empty host, or a port that is not a number from 0 to 65535 |
| `--peer-timeout: expected a number of seconds, 0 for none, got {v:?}` | not a number, negative, `inf` or `NaN`, too large for a `Duration` (`1e20`), or above 0 but rounding to 0 ns (`1e-10`) |
| `--sd-rw needs --sd-spi: the card's pins` | `--sd-rw` without `--sd-spi`; `--sd-spi` alone is an empty slot |
| `--sd-stall stalls a guest that polls a card the peer delays: it needs --sd-spi and --board` | `--sd-stall` without one of them |
| `--sd-spi {spec}: expected sclk=N,mosi=N,miso=N,cs=N` | a part without `=`, or one of the four missing |
| `--sd-spi {spec}: {name:?} is not sclk, mosi, miso or cs` | another name |
| `--sd-spi {spec}: {pin:?} is not a GPIO of {title}` | not a GPIO of the chip's `Profile::gpios` (on the classic ESP32: not 0 to 39, or 24, or 28 to 31) |
| `--sd-spi {spec}: GPIO {pin} is input only` | `sclk`, `mosi` or `cs` on an input-only pin, 34 to 39 on the classic ESP32 |
| `--sd-spi {spec}: {name} is given twice` | a name repeated |
| `--sd-spi {spec}: the four pins must differ` | two names on one GPIO |
| `--wifi: {error}` | esp32sim's `ApConfig::parse` refuses the spec: `invalid WiFi option '{entry}': expected key=value`, `invalid WiFi channel '{value}': expected 1 through 14`, `unknown WiFi option '{key}'`, or a bad `bssid` |
| `--wifi: epoch sets esp32sim's own network's clock; the network here is the peer's` | `epoch=` in the spec |
| `--wifi: bssid 00:00:00:00:00:00 names no access point` | that `bssid` in the spec: no access point has it, and the runner marks one off the air beside `--wifi-sta` with it |
| `--wifi-sta: its MAC {mac} is the access point's BSSID` | `--wifi-sta` with a `mac` that is the `bssid` of `--wifi` |
| `--wifi puts the peer's network behind the access point: it needs --board` | `--wifi` without `--board` |
| `--wifi-nearby needs the access point of --wifi` | `--wifi-nearby` without `--wifi` |
| `--wifi-nearby: {error}` | esp32sim's `BeaconAp::parse_all` refuses the specs: `invalid nearby-network option '{entry}': expected key=value`, `a nearby network needs an ssid of 1 to 32 bytes`, `more than 32 nearby networks`, `nearby networks '{a}' and '{b}' share the BSSID {bssid}`, and the like for a bad `chan`, `rssi`, `secure` or `bssid` |
| `--bt makes the peer the guest's Bluetooth controller: it needs --board` | `--bt` without `--board` |
| `--parent-fd ends a run with a peer when the process that started it is gone: it needs --board` | `--parent-fd` without `--board` |
| `--parent-fd: expected a file descriptor, a number from 0, got {v:?}` | not a whole number, or below 0 |
| `--bt with --no-bt: the guest's controller is the peer's, or there is none` | both flags |
| `--no-bt ends the run for the peer when the guest starts its Bluetooth controller: it needs --board` | `--no-bt` without `--board` |
| `--wifi-nearby ssid={ssid}: a network around with the access point's SSID would be the access point` (or `BSSID`) | a nearby network with the access point's SSID, or its BSSID; esp32sim's own CLI leaves it out with `[emu] --wifi-nearby '{ssid}' left out: it has {why}` on stderr instead (`cli/src/lib.rs:761-767`) |

Inputs that cannot be loaded exit 2 through `fail`, with no second line and no stop line:

| Message | Cause |
|---|---|
| `no esp32_rev300_rom.elf found: pass --rom, or set ESP32SIM_ROM_DIR` | no `--rom` and `find_rom` found nothing |
| `{path}: {error}` | the ROM or a flash file cannot be read; `error` is the OS error, e.g. `No such file or directory (os error 2)` |
| `{rom}: {error}` | esp32sim cannot load the ROM ELF, e.g. `not an ELF file`, `need ELF32 little-endian` (`esp-soc/src/elf.rs`) |
| `--no-bt {path}: {error}` | the ELF of `--no-bt` is not one `esp_soc::elf::parse` takes: `not an ELF file` and its other errors |
| `--bt {path}: {error}` | esp32sim refuses the ELF of `--bt`: `not an ELF file` and the other errors of `esp_soc::elf::parse`, or `Ble::enable`'s `BLE requires ELF symbol {name}`, `BLE controller init has no room for the guest task trampoline`, `BLE controller BSS is too small or outside DRAM` |
| `--flash-at {offset:#x}={path}: flash image too large` | the file does not fit in `--flash-mb` from its offset (`esp32/src/bus.rs`, `write_flash`) |
| `--sd-rw {image}: not a UTF-8 path` | esp32sim's `FileStore` takes a `&str` |
| `--sd-rw {image}: {error}` | the image cannot be opened for reading and writing, e.g. `No such file or directory (os error 2)` |
| `--sd-rw {image}: an SD card image is a whole number of 512 KiB units (CSD C_SIZE), this one has {len} bytes` | an empty image, or one whose size is not a multiple of 512 KiB |
| `--sd-rw {image}: an SD card image is at most 2 TiB (CSD C_SIZE)` | above 2^22 units |
| `classic PSRAM supports 0 or 4194304 bytes` | esp32sim's own check (`esp32/src/psram.rs`); the CLI refuses those sizes first, so it is not reached |

`cannot handle signal {sig}: {error}` also exits 2 through `fail`, if signal-hook cannot install
a handler after the connection, and so do, before the connection,
`--parent-fd {fd}: not an open file descriptor: Bad file descriptor (os error 9)`, when `fstat`
fails, `--parent-fd {fd}: not a pipe; the process that starts the runner keeps the write end of
one`, for a file, `/dev/null` or a terminal, and
`--parent-fd {fd}: cannot start the thread that reads it: {error}`.

Exit 1: the stop line, then `the emulator stopped before --max-seconds: {stop:?}`, for every
`Stop` but `Halted` and `SwReset`.

With `--board`, the `end` line's `{cause}` names how the run ended. Protocol errors and a vanished
peer come from `session.rs` and `transport.rs`:

| Exit | `{cause}` | When |
|---|---|---|
| 0 | `max_seconds` | the run reached `--max-seconds` |
| 0 | `stop from the peer` | the peer's turn ended with `stop` |
| 0 | `signal` | the first `SIGTERM` or `SIGINT` |
| 1 | `the emulator stopped before --max-seconds: {stop:?}` | any `Stop` but `Halted` and `SwReset` |
| 3 | `protocol error by the peer at {board}: {what}: {line}` | `{what}` is one of: `version {v}, the runner speaks version 1`, `chip {chip:?}, the runner runs {name:?}` (the selected chip's), `watch holds GPIO {pin}, which the {name} does not have` (a pin outside the chip's `Profile::gpios`; on the classic ESP32 any pin but 0 to 39 without 24 and 28 to 31), `expected hello`, `hello after the handshake`, a parse error of `protocol::parse` (`not JSON: …`, `not a JSON object`, `no "type"`, `unknown type …`, `{type}: "{field}" is missing`, `… is not an integer`, `… is negative`, `… is not a GPIO number`, `uart_rx: bad base64 character …`, and the like), `t {t} is before this turn's sync at {b} (rule 2)`, `GPIO {pin} is not in the peer's watch`, `a baud of 0`, `ack {ack}, but the last event before this sync was seq {seq}`, `quiet_until {q} is not after this turn's sync at {b}`, `adc is not implemented yet`, `eth_rx without --wifi`, `wifi_ap without --wifi` (after the check of `t`), `eth_rx: an Ethernet frame of {n} bytes; one without FCS has 14 to 1518`, `eth_rx: bad base64 character …`, `hci_rx without --bt` (after the check of `t`), `hci_rx: an H4 packet of {n} bytes; esp32sim's VHCI carries 1 to 496`, `console_rx without --console-port usb, on a UART0 with pins` (after the check of `t`), `console_rx: bad base64 character …`, `wifi_ap: "on" is not true or false`, `sd_card without --sd-spi` (after the check of `t`), `sd_card: "image" is not a string`. `{line}` is the peer's line, cut after 200 characters with `...` |
| 3 | `protocol error by the peer at {board}: a line longer than 1 MiB` or `…: a line that is not UTF-8` | from the socket, without the line |
| 4 | `the peer at {board} is gone: {why}` | `{why}` is `the peer closed the socket`, `read failed: {error}`, `write failed: {error}`, `the socket accepts no more data`, `the peer's turn took longer than --peer-timeout`, `the peer read nothing for longer than --peer-timeout` or, while the last messages are written, `the peer did not read the last messages in time`; with `--parent-fd`, `end of file on --parent-fd: the process that started the runner has ended` (`parent::GONE`), for which no `stats` is sent |
| 5 | `the guest called esp_bt_controller_init, and the run has no --bt: it has no Bluetooth controller` | under `--no-bt`, the stub answered the call (`End::BtController`) |
| 6 | `esp32sim could not start the guest's Bluetooth controller: {line}` | under `--bt`, one of esp32sim's `[ble]` lines begins with one of `chip::BT_CONTROLLER_FAILURES` (`End::BtControllerFailed`, [Bluetooth](#bluetooth-the-guests-hci-on-the-socket)); `{line}` is esp32sim's, without its `[ble]` prefix |

A failure to write the last messages does not change the exit code: the first cause decides it.

## Tests

`make test-runner` runs the Rust tests (`cargo test --locked`). `--realtime` is covered
by `realtime_needs_a_board` in `runner/src/cli/tests.rs`; the `wait_until` tests in
`runner/src/transport/tests.rs`, with a real socket pair; and, in `runner/src/session/tests.rs`,
against a `FakePeer` whose `wait_until` returns at once and records the instant asked for:
`realtime_says_wall_in_hello_and_rt_resyncs_in_stats`,
`stats_carry_the_instructions_the_guest_ran_until_the_end` (a `FakeGuest` that runs one
instruction a cycle: `stats.instructions` is its cycle count at the end; for a peer that is gone,
`a_peer_that_goes_away_ends_the_run_with_nothing_more` checks the count `run` returns),
`without_realtime_the_clock_is_emulated_and_nothing_waits_for_wall_time`,
`pacing_starts_at_the_first_boundary_past_2_16_cycles_after_the_turn_there`,
`a_turn_held_before_pacing_starts_does_not_count_against_the_wall_clock`,
`a_resync_moves_the_wall_clock_to_the_boundary_it_is_seen_at`,
`a_board_switched_off_before_pacing_starts_starts_it_when_the_guest_runs_again` and
`a_signal_or_the_peer_gone_ends_the_wait_for_wall_time`. `--flash-out` is covered in
`runner/src/session/tests.rs` by `a_flash_dump_writes_the_flash_of_the_turn_and_the_turn_goes_on`,
a guest that programs a byte between two dumps;
`a_flash_dump_moves_no_time_and_runs_no_guest`;
`each_flash_dump_ack_starts_the_peer_timeout_again`;
`a_flash_dump_that_cannot_be_written_says_why_and_the_run_goes_on`;
`a_flash_dump_without_flash_out_is_a_protocol_error`; and
`every_end_of_a_run_leaves_the_flash_in_the_file`, with exit codes 0, 1, 3 and 4; and in
`tests/test_runner_link.py`, against the real binary, which also checks that the file is there once
`stats` has come, and that a run without `--board` writes it. `flash_write` is covered in
`runner/src/session/tests.rs` by `a_flash_write_with_the_supply_off_is_in_the_flash_at_the_next_boot`,
in the turn of the `power` that switched the supply off and in a later one;
`a_flash_write_with_the_supply_on_is_a_protocol_error`, from the start and after the supply came
back in the same turn; and `a_flash_write_that_cannot_be_done_says_why_and_the_run_goes_on`; in
`runner/src/chip/tests.rs` by `the_<chip>_writes_its_flash_for_the_peer` for each chip and
`the_c6_dump_has_the_code_under_the_trampoline` (esp32sim's C6 `Ble` enabled with Bluedroid's VHCI
symbols and its init hook run, `tests::c6_trampoline`: the dump has the code under the
trampoline); in `runner/src/tests.rs` by
`on_the_<chip>_the_trampoline_keeps_flash_writes_and_goes_before_new_hooks` for the classic
ESP32, the S3, the C3 and the C6 (on the VHCI chips the trampoline set as `install` leaves it,
on the C6 esp32sim's own: a write across the trampoline is in `Guest::flash` while `bus.flash`
keeps the trampoline, and in `bus.flash` after a chip reset; an ELF esp32sim refuses leaves the
flash, the copy and the hooks; another app's hooks, and an app with no ELF, leave no trampoline);
and in `tests/test_runner_link.py` against the real binary. The rest:

- `runner/src/chip/tests.rs`: each chip's machine on the emulator itself.
  `waiting_on_the_<chip>_runs_no_instructions`, on all six chips: a millisecond in `waiti` or `wfi`
  leaves `Guest::instructions` at 1, the wait itself.
  `every_chip_is_found_by_its_name_in_any_case` and `the_profiles_say_what_esp32sim_models` check
  `chip::ALL` and the profiles against esp32sim's own pin tables; for the S3, the C3 and the C6,
  `the_*_console_receives_on_gpio_*` checks, on the classic chip too, that esp32sim gives U0RXD
  its input at the start and that `chip_reset`, a warm reset and `power_on_reset` give it back
  after the pad's register was cleared; `on_the_*_a_power_on_reset_clears_*`
  that a power-on reset zeroes SRAM and the RTC or LP memories, keeps the flash and the clock, and
  leaves POWERON as the cause; `the_c3_has_no_uart2` and `the_c6_has_no_uart2` that UART2 is a route
  without pins and takes nothing; `the_s3_has_the_psram_the_board_has` and
  `the_c3_and_the_c6_have_no_psram` the PSRAM sizes; `*_takes_a_byte_into_its_fifo` that a byte goes
  into the RX FIFO at once; `the_*_keeps_its_reset_hint` that the reset-reason hint the guest wrote
  is what `reset_hint` reads before and after `chip_reset`, and 0 after `power_on_reset`, and
  `esp32sim_keeps_the_c3_reset_hint_but_not_the_s31_one` that `reboot` alone keeps it on the C3
  and zeroes it on the S31. Deep sleep on the S3, the C3 and the C6, in the modules
  `deep_sleep_on_the_s3`, `deep_sleep_on_the_c3` and `deep_sleep_on_the_c6`, on a core running
  `j .` with the registers written as ESP-IDF's entry writes them (the `SleepyChip` trait):
  `a_skipped_sleep_wakes_at_the_tick_of_its_alarm` (a 30 s alarm, more than two steps of
  `sleep_until`, which stops short of the wake by at most three slow ticks and the chip's lateness,
  and both wakes, with and without the skip, come with `DEEPSLEEP_RESET` within the chip's
  lateness and a slow tick of the alarm's tick: 32,768 bus cycles on the S3, a 512-cycle round on
  the C3 and C6), `only_a_deep_sleep_is_skipped` (an awake chip and, on the S3 and C3, one with the
  RTC watchdog on are not moved; one without the timer armed goes to the end it is given, still
  asleep), `a_deep_sleep_with_something_left_to_send_is_not_stepped` (a frame in the radio's
  transmit queue, a joined virtual station, and on the S3 a running RGB panel, keep the sleep from
  long steps; it is still a sleep; a virtual station still listening does not) and `a_deep_sleep_says_what_it_armed_until_its_wake_s_reset` (every bit of the wake
  register set gives the chip's deep-sleep wakes alone, the timer alone gives `timer`, and the
  wake is `Some` until `chip_reset`, cause 5, and `None` after). Idle time on the C3 and the C6, in the
  module `idle_skip`, on a core that waits in `wfi` and logs its interrupts:
  `an_idle_c3_skips_under_the_harness_s_board_and_its_inputs_keep_their_cycles` and
  `an_idle_c6_skips_under_the_harness_s_board_and_its_inputs_keep_their_cycles` (with a `SocketBoard`
  that has an empty SD card slot and an I2C device, a wait goes further than `IDLE_CHUNK` in one step,
  also with a byte in the FIFO, and a GPIO edge and the receive timeout of a UART byte interrupt the
  core at the cycles they do on a machine held to the chunk) and
  `the_card_s_board_lets_them_skip_too` (`CardBoard`).
  Open-drain outputs, under a `SocketBoard`: `an_open_drain_high_reads_its_pad_on_the_s3`, `_c3` and
  `_c6` (HIGH, the guest reads the pull or the level the peer drives, and the board is told output
  enabled and latch 1 as before; LOW, it reads 0) and
  `the_classic_chip_still_reads_an_open_drain_high_as_driven`.
  The guest's first event: `a_watched_gpio_ends_the_run_on_the_<chip>`, on the classic ESP32, the S3, the C3 and the C6, runs
  a program that sets a watched pin in the middle of a millisecond and checks that `run` returns
  `Stop::Requested` once, within `STOP_WITHIN` of the change, and that the run that goes on from there
  has the same change at the same cycle, and the same instructions, as one that was not stopped;
  `long_runs::a_board_event_ends_one_within_a_round_on_the_esp32` that on the classic chip `run`
  returns there at the same cycle with long runs of the core and with single rounds;
  `the_s31_tells_the_board_of_a_gpio_change_after_the_run` and
  `the_p4_tells_the_board_of_an_output_enabled_at_its_level_after_the_run` that these two give no
  request, and what the board hears of late.
- The uptime counter: in `runner/src/chip/tests.rs`,
  `the_classic_lact_reads_as_counting_from_its_load_once_enabled_and_a_reset_stops_it` and
  `the_s3_systimer_reads_zero_at_its_reset_and_where_it_is_loaded`, with the C3's and the C6's,
  read it as `esp_timer_impl_early_init` sets it up, as a load moves it and after a reset; in
  `runner/src/session/tests.rs`,
  `a_counter_seen_counting_is_placed_between_the_boundary_before_and_the_one_that_saw_it` and
  `a_counter_read_at_its_zero_is_sent_again_only_when_its_zero_moves` and
  `a_load_that_counts_from_before_power_on_has_no_zero_on_the_classic_chip` check when `uptime`
  goes out and what it says.
- `runner/src/cli/tests.rs`: `cli::parse` only. `every_chip_esp32sim_models_is_taken_in_any_case`,
  `a_chip_the_runner_does_not_emulate_is_named_with_those_it_does`,
  `what_esp32sim_lacks_on_a_chip_is_a_usage_error` and `the_sd_card_s_pins_are_the_chip_s` check
  `--chip` and what it allows. `minimal_command_line` checks the defaults
  (`rom: None`, flash 4 MiB, PSRAM 0, console `Stdout`, no board, `--peer-timeout` 60 s);
  `flash_at_offsets_are_hex_with_or_without_prefix` checks hex offsets with and without `0x`,
  repeated `--flash-at` in order, a path that contains `=`, `--chip ESP32` in upper case and a
  fractional `--max-seconds`; `options` checks `--rom`, `--flash-mb`, `--psram-mb` and
  `--console both`; `boards_and_peer_timeout` checks `socket:`, `tcp:` with IPv6 and a host name,
  and `--peer-timeout` 2.5 and 0; `help` checks that `--help` returns `Error::Help`;
  `usage_errors` checks that 28 bad command lines return `Error::Usage`, among them a missing
  `--chip`, `--max-seconds` or `--flash-at`, `--max-seconds 0` and `inf`, the flash sizes 0, 3, 32
  and 17592186044416 (which would overflow `<< 20`), `--board none`, `socket:`, `tcp:host`,
  `tcp::7000` and `tcp:h:99999`, `--peer-timeout -1`, `nan`, `1e20`, `inf` and `1e-10`, and
  `--console socket` and `both` without `--board`.
  `parent_fd_names_a_descriptor_and_needs_a_board` checks `--parent-fd 0`, its refusal without
  `--board`, `-1`, `x` and `3.0`, and that it is `None` by default.
  `console_port_selects_uart0_or_the_usb_serial_jtag_controller` checks `--console-port`'s
  default, `usb` on the S3, C3 and C6, its refusal on the classic ESP32 and another value.
  In `runner/src/session/tests.rs`,
  `with_the_console_on_usb_its_output_goes_out_as_console_and_uart0_stays_off_it` checks the
  `console` messages of a USB console, one per line at the slice's end, and that UART0's bytes are
  none of them; `console_rx_reaches_the_usb_console_when_it_comes_due_and_is_lost_with_the_supply_off`
  checks `console_rx`'s time and `console_rx_lost`; `console_rx_needs_the_console_on_usb` the
  protocol error without the flag. `runner/src/protocol/tests.rs` parses `console_rx` and writes
  `console_rx_lost`. `console.mask` itself, set in `main.rs`'s `setup`, is checked on the real
  binary by `test_the_runner_prints_the_console_port_it_is_given_on_stdout` in
  `tests/test_runner_link.py`: without a peer, stdout holds the bootloader and the REPL's prompt
  with `--console-port usb`, and the ROM's banner alone with `uart0`, on the S3, C3 and C6.
  `--console socket` with `--console-port usb`, mask 0, has no test of its own.
  `an_sd_card_slot_takes_its_pins_in_any_order_and_a_card_from_power_on` checks `--sd-rw` with
  `--sd-spi` in either order, `--sd-spi` alone, and an input-only MISO; `sd_card_usage_errors`
  checks the text of each `--sd-rw` and `--sd-spi` usage error, and `sd_stall_needs_a_slot_and_a_peer`
  `--sd-stall` and its own. `wifi_takes_esp32sims_access_point_and_the_networks_around` checks
  `--wifi` with `ssid`, `psk` and `chan`, two `--wifi-nearby` with their values and defaults, and
  a spec with every other key left out (channel 6);
  `wifi_refuses_what_esp32sim_refuses_and_what_needs_another_flag` checks the text of the usage
  errors: `--wifi` without `--board`, `--wifi-nearby` without `--wifi`, a channel of 15, an entry
  without `=`, `epoch`, a nearby network without `ssid`, and one with the access point's SSID or
  BSSID. `bt_names_the_application_elf_and_needs_a_board` checks `--bt` with `--board`, without
  it, and without a value. `no_bt_names_the_application_elf_needs_a_board_and_excludes_bt`
  checks `--no-bt` with `--board`, without it, with `--bt`, and on `esp32p4` and `esp32s31`.
- `runner/src/hci/tests.rs`: the `Forwarder` in an esp32sim `Session`, as the hooks drive it:
  `a_packet_the_host_sends_keeps_the_cycle_the_hook_moved_the_controller_to`,
  `the_host_reads_what_came_due_one_packet_a_poll_in_order`, and
  `a_chip_reset_loses_what_the_host_has_not_read_and_keeps_the_forwarder`, which puts the session
  in a real `esp32::Machine` and calls `reboot()`; and
  `a_packet_from_the_host_asks_esp32sim_to_stop_the_slice`.
- `runner/src/tests.rs`: `stop_names_are_the_variant_names` builds every `Stop` variant and
  checks that `stop_name` is the start of its `Debug` text, followed by nothing, a space or `(`,
  so that `CostModelLifecycle` reported as `CostModel` fails.
  `forward_leaves_the_forwarder_as_the_guests_controller` runs `forward` on a real
  `esp32::Machine` with an ELF that has the controller's symbols, as esp32sim's own tests give
  them, and checks that a packet the hooks send reaches `tx` and that nothing answers it, as
  esp32sim's controller would; `forward_refuses_an_elf_without_the_controller` checks esp32sim's
  message. `the_bluetooth_hooks_follow_the_app_the_bootloader_started` gives a real
  `esp32::Machine` two such ELFs, the second's hooks 0x20 further, maps an `esp_app_desc_t` at
  DROM's first page through the PRO CPU's MMU entry, as the bootloader does, and checks that the
  hooks are the application's until a descriptor is mapped, with no fault left on the bus, then
  the second's for its SHA-256, the forwarder still the controller, the first's again, none for a
  SHA-256 of neither, and none still for an image that records all zeros;
  `the_first_app_keeps_the_application_s_hooks_when_its_elf_is_not_the_image_s` checks that a
  single ELF keeps its hooks for a first app of another SHA-256, after one that records zeros,
  none for a later app of a third, and its hooks again for that first SHA-256 and for its own; the
  `on_the_<chip>_the_trampoline_keeps_flash_writes_and_goes_before_new_hooks` tests (above) check
  that `bt_hooks` leaves no trampoline in the flash on all four chips; `a_bt_elf_without_the_controller_is_refused_before_the_run` checks `Images::check`'s message;
  `sha256_gives_the_digests_of_the_standard_s_examples` checks `hci::sha256` against FIPS 180-4's
  examples and a million `a`.
- `runner/src/protocol/tests.rs`: time conversion in both directions and past 76 emulated
  seconds, character times, base64 against RFC 4648's vectors and malformed input, parsing every
  message the peer may send and refusing malformed ones (`eth_rx` of 13 bytes or without `t`,
  `wifi_ap` with `on` of `1` or missing, `power` without `on` or `t` or with `on` a string,
  `chip_reset` without `t` or with a negative one, `sd_card` without `t` or with an `image` that
  is not a string; 1518 bytes taken and 1519 refused), the exact text of the runner's messages,
  `eth_tx`, `sd_card_ack` and `stats` with `instructions`, `wifi` and `sd_stall` (zeros too) among them, `hci_rx` with
  an empty `data`, bad base64 or no `t`, and `hci_packets_both_ways_and_the_limits_of_the_vhci` (the text of
  `hci_tx`, 1 and 496 bytes taken, 0 and 497 refused with their message),
  and `the_esp32sim_revision_is_the_one_cargo_builds`, which checks that the revision `hello`
  reports is the one in `runner/Cargo.toml`.
- A guest that polls a delayed card: `runner/src/card_wait/tests.rs` has the limit, one wait and the next, a
  stall left out of the distance, the limit in bus cycles, a change of the CPU's clock, a stall asked for in a wait
  that is over, a reset or another card, and the option off. `runner/src/socket_board/tests.rs` has
  `a_command_that_ends_a_delayed_read_takes_back_the_stall_its_polls_asked_for`.
  In `runner/src/sd_card/tests.rs`, `a_transaction_that_only_waited_says_when_the_card_answers` and
  `a_command_to_a_card_that_waits_is_no_poll_unless_the_card_is_deaf`. In `runner/src/session/tests.rs`, with
  a scripted guest: `a_guest_that_polls_a_delayed_card_is_stalled_to_its_answer` (the first stall from the end
  of the second poll's round, one per slice, and the token at the poll it comes to without a stall),
  `a_stall_ends_where_something_comes_for_the_guest_and_the_next_poll_asks_again`,
  `a_guest_with_other_work_between_two_polls_is_not_stalled` (at the limit and a cycle past it, at two CPU
  clocks, with the slices of a run without the option), `a_paced_run_stalls_no_guest` and
  `stats_carry_the_stalls_with_the_option_only_zeros_included`. In `runner/src/chip/tests.rs`, on the four machines,
  `a_classic_guest_is_stalled_to_what_comes_first` and the S3's, C3's and C6's: to the cycle asked for with no
  instruction run, to a CCOMPARE or a SYSTIMER alarm, and not at all with a masked interrupt waiting or the core asleep;
  `an_nmi_ends_the_stall_of_an_xtensa_guest_that_enabled_no_interrupt`;
  `an_s3_stall_ends_with_the_devices_at_the_buss_time`;
  `a_classic_guest_whose_other_core_runs_is_not_stalled` and the S3's, whose other core, asleep, keeps its counter and
  its own CCOMPARE; and `the_classic_cpu_clock_scales_the_limit_of_a_stall`. On the emulator,
  `tests/test_sdspi.py` runs ESP-IDF's example with the marker and without on each of the four.
- `runner/src/sd_card/tests.rs`: `SdCard` through `transfer`, against a host in the test that
  sends what ESP-IDF's `sdspi` sends: the image size rule, CRC7 and CRC16 against the SD
  specification's examples, a card not selected or not clocked, a MISO routed elsewhere, the
  initialisation (CMD0, CMD8, ACMD41 idle once, the OCR before and after) and a host without HCS
  or CMD8, the CRC checks before and after CMD59, the CSD, CID, SCR and SD status, a single and a
  multiple block read ended by CMD12 as `sdspi` reads it, a read past the end, a single block
  write with a bad and a good CRC, a multiple block write with its stop token and ACMD22, an
  erase, the state a chip reset finds, and
  `after_a_power_cut_the_card_is_uninitialised_and_keeps_its_whole_blocks`: a multiple block
  write cut inside its second block, after which the card answers nothing before CMD0, the first
  block is in the image and the second is not. `Slot`: an empty slot that answers 0xff and takes
  one card at a time, refusing one of a bad size; a card taken out in the middle of a multiple
  block write, through a store the test still reads afterwards: the block it accepted is in the
  image, the one on its way is not, the data response and the busy poll read 0xff, and the same
  image put back is a card in SD mode that needs CMD0 and its initialisation again, its commands
  added to the slot's; and a power cut, which reaches the card in the slot and does nothing to
  an empty one. The fault rules, with the clock set by `advance`: no
  rule, no wait. A failed read returns `0x04` after 1 ms, including on the second block of CMD18.
  `stopping_a_failed_read_cancels_the_token_but_keeps_the_hit` covers CMD12, CMD0 and power loss.
  Clearing the rule leaves the token due at the same time. A failed write returns `0x0d`
  and leaves its block unchanged. Tests also cover one-shot rules, block filters, a delayed
  read that sends 0xff until its deadline or a new command, each block of a CMD18 as one
  operation; a rule on the block after a CMD18's
  last, as `sdspi` clocks it, not met by the CMD12 and still there for that block's read; a
  delayed write busy and deaf to a command until its time, MISO let go with CS high, the block in
  the image at once; a failed block of a CMD25 that waits for the next token; an erase delayed by
  a rule on any block of its range; the rule given last first, and rules cleared by id and all; a
  clear that leaves a read and a write under way their delay; each next block of a CMD18 delayed
  from where the host clocks on for it; a chip reset in a CMD18, whose CMD0 meets no rule; a
  power cut that ends a busy time and a delayed read and leaves the rules; rules that stay through a
  change of card, while the delay goes with the card;
  `a_rule_that_observes_changes_nothing_and_reports_what_it_meets`, the same exchange of writes,
  reads and an erase with and without rules that observe, byte for byte at the same cycles, the
  two images whole, and what they met; and
  `every_rule_that_observes_an_operation_reports_it_beside_the_one_that_acts`, a write met by two
  rules that observe and one that fails it, each with its own report in the order given, an
  observer given after the error that does not take the write away from it, counts spent per rule,
  and a delay under an observer. What a cut leaves of a delayed write: the old block inside the
  delay, up to its last cycle, and the new one from its end on, with no transaction since the write;
  the new one without `power_loss`; the last block of a CMD25 alone; a delayed erase after a write,
  which loses nothing; an unreadable block through another cut, in a CMD18, over a failed write, a
  good one and an erase, and read under a delay; an old block that was unreadable; a card taken out
  and put back, and another in between; and an image that refuses the write, the read of the old
  block or its return.
- `runner/src/protocol/tests.rs` also parses `sd_fault` and `sd_clear`, refuses each `sd_fault`
  5.20 does not allow with its message, and writes `sd_op` for an error, a delay and an observe, and
  `sd_lost` for both outcomes.
- `runner/src/socket_board/tests.rs`: what `SocketBoard` records: every UART byte, and only the
  GPIO changes of watched pins, enable-only changes included; and the peer's levels and releases
  it hands the chip, in order, with `input_levels` after them; which records ask for the slice's end
  (`only_the_first_event_of_a_slice_asks_esp32sim_to_stop`); and, with a card in the slot, the
  bus cycle from `advance_to` on a rule's report, which goes into the log.
  `runner/src/chip/tests.rs::card_clock` runs the card's clock on esp32sim's own buses, on the
  classic ESP32, the S3, the C3 and the C6, with a guest that sleeps and one that runs, neither with
  I2C or a read of GPIO: a delayed read is stamped with the bus's cycle, and its block comes at the
  delay's end and not before.
- `runner/src/transport/tests.rs`: lines both ways over a socket pair, a line over 1 MiB, the
  `--peer-timeout` on a read and on a write the peer does not read, a signal ending a blocked
  read, a write cut short by a signal that goes on once `closing` is called, the teardown limit,
  `stats` still read to end of file after a close that leaves part of a turn unread,
  a line written out by `idle` after `LIVE`, and TCP.
- `runner/src/parent/tests.rs`: `watch` on a real pipe leaves both flags clear while the write
  end is open, a byte written on it included, and sets them within a wall second of its close; a
  descriptor that is not open (`1 << 20`, far above any a test opens) is refused with
  `--parent-fd {fd}: not an open file descriptor: …`, and `/dev/null` with `not a pipe`, left
  open. In `runner/src/session/tests.rs`,
  `the_parent_s_end_ends_the_run_as_the_peer_gone_without_stats` checks that a signal flag set with
  `parent_gone` ends the run as `End::PeerGone(parent::GONE)`, exit code 4, and sends no `stats`;
  `a_signal_while_the_parent_lives_ends_the_run_with_stats` that the same flag with `parent_gone`
  clear, a backend's `SIGTERM`, ends it with `stats`, `end: signal` and exit 0.
  `tests/test_killed_session.py` kills a pytest in a long wait and checks that the runner is gone
  within 5 wall seconds ([esp32sim backend](esp32sim-backend-technical.md#tests)).
- `runner/src/session/tests.rs`: the run loop against `FakeGuest`, a scripted guest that can
  return a few cycles past a slice's end as `run` does below 240 MHz, and `FakePeer`, which checks
  that `seq` grows by one and `t` never decreases. It covers turn 0 before the first instruction,
  the handshake errors, pacing and the busy line, the block point mid slice and with the guest
  idle, an event that ends its slice
  (`an_event_ends_its_slice_and_the_latency_shortens_no_other`: one short slice, and an answer at
  `t + latency` in time) and the `latency` bound where none does
  (`where_the_board_hears_of_an_event_after_the_slice_the_latency_bounds_it`,
  `a_latency_shorter_than_a_round_still_bounds_the_slices`), a late answer, events held after the block point, a block point
  already behind the guest, coalescing and its ends, the console, resets and the reset routes,
  each kind of `warn`, the protocol errors of a turn, each end of a run and its `stats`,
  `latency` 0, `gpio_out` for watched pins as an event, `gpio_in` and `release` queued and applied
  at their time in arrival order, a `watch` with a pin the chip does not have refused at the
  handshake, `input_on_output`, and the
  `gpio_out` after a reset, also for a pad a peripheral drove high with `GPIO_OUT` at 0. The
  board's supply and EN: `with_the_supply_off_the_guest_runs_nothing_and_its_time_goes_on` (no
  slice of the guest while off, a few idle slices, a byte sent meanwhile unrouted, the routes
  cleared at the switch, `reset` with cause 1 when the supply comes back);
  `en_resets_the_chip_with_power_on_as_its_cause_and_does_nothing_without_power` (a `chip_reset`
  while off and a second `power` of either state change nothing);
  `the_reset_from_the_peer_goes_out_before_the_guest_runs_again` (with a latency of 0, the turn at
  the reset's own `t` follows it at once); `with_the_supply_off_no_pad_is_driven` (a `gpio_out`
  that clears the driven pin, and the peer's level kept); and
  `the_station_loses_its_access_point_with_the_power_and_finds_a_fresh_one_after` (`wifi_forget`
  at the switch, a frame dropped while off, a fresh access point when the supply comes back);
  and `an_access_point_switched_with_the_supply_off_is_as_the_peer_left_it_at_power_on` (no
  switch reaches the link while off, and the power-on reset follows the last `wifi_ap`).
  `on_the_emulator_a_power_on_reset_clears_sram_and_the_rtc_and_keeps_the_flash` runs
  `power_on_reset` on the real `esp32::Machine` with a ROM of no segments: DRAM, IRAM, the
  cache's RAM and both RTC memories read 0, the flash keeps what was written, the cycle count
  stays, and the RTC registers say `POWERON_RESET` with the RTC timer at 0.
  `on_the_emulator_the_slices_stop_a_guest_asleep_in_waiti_at_the_block_point` runs the real
  `esp32::Machine` on a few instructions in IRAM that write one byte to UART1 and sleep in
  `waiti`, at the 40 MHz the core starts at;
  `on_the_emulator_a_byte_into_a_full_rx_fifo_is_lost_and_raises_the_overflow_interrupt` sends
  130 bytes to UART1 of a guest that never reads them: 128 in the FIFO, two counted and warned as
  `rxfifo_ovf`, `UART_RXFIFO_OVF_INT_RAW` raised, nothing in `ClassicUart`'s queue, and, once the
  FIFO is read empty and 10 ms more have run, still nothing in it (with `ClassicUart::host_input`,
  or `uart_pin_input` as before this pin, it fails at the queue);
  `on_the_emulator_gpio_in_reaches_the_guest_and_its_output_comes_back_as_gpio_out` runs a loop
  that copies GPIO 33, which the fake peer drives, to GPIO 4, and checks the two `gpio_out`s;
  `on_the_emulator_no_pad_is_driven_after_a_chip_reset` drives GPIO 4 as a plain GPIO and GPIO 26
  from UART1's TX signal, and checks that after `reboot()` no output signal drives any pad and
  `GPIO_ENABLE` and `GPIO_OUT` are 0, which `reset_gpio` relies on.
  Deep sleep: `a_deep_sleep_is_one_slice_to_its_wake` (a `FakeGuest` asleep from 1 ms to its
  reset at 10 s, with the 1 ms latency of `wait_for_wake`: one `sleep_until` to a cycle before the
  wake, no slice ending in the sleep, the `reset` at its cycle and the turn 1 ms after it);
  `a_deep_sleep_without_a_wake_goes_on_to_the_block_point` (two `sleep_until`s, to each turn);
  `a_deep_sleep_the_run_loop_cannot_step_through_keeps_its_slices` (no `sleep_until`, a slice to
  each millisecond, the `reset` at its cycle);
  `realtime_paces_a_deep_sleep_like_any_other_stretch` (no `sleep_until`, a slice to each
  millisecond). On the real `esp32::Machine`, with a core in `waiti` and the RTC registers written
  as ESP-IDF writes them for a timer wake:
  `on_the_emulator_a_skipped_sleep_wakes_at_the_tick_of_its_alarm` (a 20 s alarm, more than two
  steps of `sleep_until`, which stops at most three slow ticks before the wake, and the wake after
  it, like the one without the skip, comes in the first idle round, 512 CPU cycles, at or after
  the alarm's tick) and `on_the_emulator_only_a_deep_sleep_is_skipped` (an awake chip and one with
  the RTC watchdog on are not moved, and one without an alarm goes to the end it is given, still
  asleep); from mikroverk/esp32sim#491 on,
  `on_the_emulator_a_sleep_whose_rtc_watchdog_pauses_is_stepped_through_to_the_timer_wake` (a
  RESET_RTC stage due 1,000 slow ticks into a 20 s sleep, `WDT_PAUSE_IN_SLP` set: stepped to the
  alarm, and the wake is cause 5),
  `on_the_emulator_the_rtc_watchdog_s_system_reset_stage_does_not_end_a_deep_sleep` (a
  RESET_SYSTEM stage 0.1 s into a 1 s sleep: not stepped, still a sleep, and the wake comes at the
  alarm's round with cause 5),
  `on_the_emulator_the_rtc_watchdog_s_rtc_reset_ends_a_deep_sleep_and_clears_its_bits` (a
  RESET_RTC stage: cause 16 before the alarm, both sleep bits read 0 after `chip_reset`, and no
  sleep) and `on_the_emulator_a_warm_reset_in_a_deep_sleep_keeps_its_bits_and_ends_it` (cause 12
  in a sleep: both bits still set, both cores forced to wait with `intenable` 0, and no sleep). `sleep`: `each_deep_sleep_is_sent_once_between_the_boundary_before_and_the_one_that_saw_it`
  (a `FakeGuest` that sleeps four times, armed for the timer, EXT0, both, and a sleep that begins
  and wakes within one slice: nothing while it is awake, one `sleep` per sleep with the boundary
  before it and the one that saw it, or the wake's reset, each before its `reset` and with no
  `seq`); `a_deep_sleep_the_rtc_watchdog_counts_through_is_a_sleep_too` (one `sleep`, though every
  millisecond's boundary sees it); on the real machine
  `on_the_emulator_a_deep_sleep_says_what_it_armed_until_its_wake_s_reset` (the wakes as
  `WAKEUP_ENA` arms them, the light-sleep bits left out, a sleep with the watchdog on, and a wake
  that is `Some` until `chip_reset` and `None` after); and in `runner/src/protocol/tests.rs`
  `sleep_names_the_wakes_in_esp_idf_s_words`.
  Wi-Fi runs against `WifiGuest`, a `FakeGuest` with a scripted relay and a link that takes a
  given number of frames between two slices:
  `the_station_frames_go_out_as_eth_tx_events_stamped_at_the_slice_boundary` (two frames stamped
  at the boundary the `latency` bound sets, consecutive `seq`, the answer taken at `t + latency`,
  and `stats.wifi`); `eth_rx_waits_for_room_in_the_link_and_goes_off_the_air_with_the_access_point`
  (frames that wait for room, an access point that leaves a boundary after it is asked, a frame
  dropped while it is off, a second `on` that is no switch, and the drop counts added up as it
  leaves and at the end); `eth_rx_and_wifi_ap_without_wifi_are_protocol_errors`;
  `an_access_point_put_back_while_it_is_leaving_comes_back_once_it_has_left` (an `off` and an
  `on` at one instant: the fresh one only once the old one has left, and a frame due meanwhile
  dropped).
  Bluetooth, with a `FakeGuest` whose script sends through a `Forwarder` and polls it as esp32sim's
  hooks do: `each_hci_packet_goes_out_as_an_hci_tx_at_its_own_cycle_in_order_of_t` (packets among
  `console` and `uart_tx` bytes of the same slice, one at the cycle of a byte, after it);
  `an_hci_tx_sets_the_block_point_at_its_t_plus_latency`;
  `an_hci_rx_reaches_the_guests_host_at_its_time_and_not_before` (a poll a cycle before finds
  nothing, two polls at the time read the two packets in order);
  `a_chip_reset_loses_the_hci_packets_the_host_has_not_read` (and the host's packet from before
  the reset goes out before `reset`);
  `a_power_on_reset_loses_the_hci_packets_the_host_has_not_read`;
  `hci_rx_needs_bt_and_fits_the_vhci` (without `--bt`, 497 bytes, and 496 taken);
  `on_the_emulator_the_flash_read_has_the_code_esp32sims_trampoline_covers` (`Guest::flash` on a
  real `esp32::Machine` with `original_flash` set: the code in the copy, the trampoline in the
  flash).
  `under_no_bt_the_guests_call_to_its_bluetooth_controller_ends_the_run_at_the_slice_end` (what
  the guest sent after the call in the same slice goes out, nothing later; `stats` with `end:
  bt_controller` at the next whole millisecond; exit code 5) and
  `under_no_bt_a_guest_that_never_starts_its_controller_runs_to_the_end`.
  The I2C devices:
  `the_guests_i2c_transfers_reach_the_peer_and_its_i2c_set_changes_the_bytes_between_them` (a
  write with its register, a pointer write that sends nothing, a NACK nobody reports, a read of
  the peer's bytes, no `seq`), `the_devices_hold_their_declared_bytes_again_when_the_supply_goes_off`,
  `a_reset_ends_the_transfer_under_way_before_the_reset_goes_out`,
  `an_i2c_set_waits_for_the_transfer_under_way_and_is_acknowledged_after_it`,
  `a_set_for_an_idle_device_does_not_wait_for_another_devices_transfer`,
  `an_i2c_set_that_comes_due_with_the_supply_off_is_dropped` and
  `i2c_set_needs_a_device_there_and_room_for_its_bytes`, on a `FakeGuest` that clocks transactions
  to the proxies of a real `SocketBoard`. `runner/src/i2c/tests.rs` covers the pointer arithmetic,
  the wrapping, the device without a pointer, a START that ends the transfer under way, `set` and
  `power_off`; `runner/src/socket_board/tests.rs` a proxy on each controller and the order of the
  log (`every_controller_gets_a_proxy_of_each_device_and_their_transfers_go_into_the_log`) and
  `asked_again_after_a_reset_the_board_ends_the_transfer_under_way` and
  `a_transfer_goes_into_the_log_no_earlier_than_where_the_run_loop_last_took_it`;
  `runner/src/cli/tests.rs` the
  flag, its errors and its refusal on the P4 and the S31; `runner/src/protocol/tests.rs` the three
  messages.
  The SD card slot: `the_peer_takes_the_card_out_and_puts_cards_in_at_their_times` (a card out,
  another in, then out and the first in again at one instant, each acknowledged at its time in
  the order sent, no `seq`, no turn of their own);
  `a_card_the_slot_cannot_take_is_refused_and_the_slot_stays_as_it_was` (a removal from an empty
  slot, a missing and a short image, a second card for a full slot);
  `the_card_changes_with_the_supply_off_too`;
  `sd_card_without_a_slot_is_a_protocol_error`. They open real image files under the system's
  temporary directory.
  `on_the_emulator_the_access_point_deauthenticates_the_station_before_it_leaves` runs
  `wifi_access_point` and `wifi_leave` on the real `esp32::Machine`: with no station the access
  point leaves at once; with an associated one it queues the deauthentication (frame control,
  addresses, reason 3), stops beaconing, stays until its queue is empty, then leaves, and a fresh
  one comes back.
  The SD card runs as a real `SdCard` on a `FakeGuest` that sends it SPI transactions from its
  script through `SocketBoard`, after `advance_to`:
  `an_sd_fault_comes_due_on_the_card_and_what_it_did_goes_out_as_sd_op` (a rule queued for 1 ms
  meets only the read at 2 ms. The runner reports one `sd_op` without `seq` at 2 ms and the
  card sends the token at 3 ms. Reads at 0.5 and 4 ms succeed).
  `a_chip_reset_preserves_the_pending_sd_error_and_its_deadline` starts a failed read at
  0.5 ms and resets the chip at 1 ms. Without CMD0, the host still reads `0xff` one cycle
  before the original deadline and receives `0x04` at 1.5 ms.
  `a_power_cut_inside_a_delayed_write_goes_out_as_sd_lost` cuts the power inside and after the delay
  of a write the guest never polls for, resets the chip inside it, and does both, and
  `a_block_lost_by_a_removal_goes_out_before_the_slot_is_empty` takes the card out.
  `sd_fault_and_sd_clear_need_the_slot_and_an_id_is_used_once` checks both messages without
  `--sd-spi` and a repeated rule id.

`tests/test_runner_link.py` runs the real binary on `hello_world` with `--board socket:`, against a
minimal peer in Python: a run to `--max-seconds` with `--console socket` (the console on the socket
and not on stdout, `stats`, the `end` line), two runs of it to compare `stats.instructions`
(`test_stats_count_the_guest_s_instructions_the_same_on_every_run`: more than a million, the same as
the `end` line's `I instructions`, and the same in both runs), `SIGTERM` while the runner waits for
the peer under `--peer-timeout 0`, which nothing else would end (exit 0 with `stats`, `end: signal`,
at the turn's 200 ms), a late input and a version mismatch (exit 3 with `stats`), a peer that does
not answer within `--peer-timeout 0.2` (exit 4, nothing more), and no peer listening (exit 4).
Without a peer, `test_the_runner_prints_the_console_port_it_is_given_on_stdout` runs
`console_repl_usb` on the S3, C3 and C6 with `--console-port usb` and `uart0` and reads stdout.

Not covered: the text of the usage messages but those of the SD card and of Wi-Fi
(`usage_errors` checks only the error kind),
`setup`, `find_rom`, the `SwReset` path and an exit 1 of the real runner, a second signal,
`--board tcp:` and `--console both` on the real binary, GPIO on a real image (no validation image
uses a pin yet), and on the real machine a whole run through a reset: the `gpio_out` after it and
the peer's levels kept across it. Without `--board`, the pytest suite runs
the real binary on `hello_world` (`tests/test_hello_world.py`, and
`test_hello_world_fails_on_an_image_that_prints_something_else` in `tests/test_pytest_plugin.py`),
which shows that a run boots and prints, but checks no runner line and no exit code;
`tests/test_pytest_plugin.py::test_a_runner_that_exits_with_an_error_fails_the_test` checks how
the backend handles an exit 1, from a stand-in runner. `tests/test_sdspi.py` runs the real binary
with the card on ESP-IDF's `sdspi` example, through the backend: a FAT image the example mounts,
writes and reads, one without a file system, and an empty slot; `tests/test_sd_remount.py` takes
the card out of `sd_remount` and puts cards in while it runs. They check no runner line either;
the card's image errors and its lines on stderr are not covered.
`examples/sd_data_logger/tests/test_logger.py` runs the fault rules on the real binary through the
backend: a failed read and a failed write, a write busy within ESP-IDF's timeout and one busy past
it, with the firmware's timeouts on the board's clock; `tests/test_sdspi.py`, reads held on that
clock, a slow and a failed read that fail the mount, and rules that outlast a power cycle and a chip
reset, and on the S3, the C3 and the C6 a rule of each kind; `tests/test_sd_remount.py`, a rule that
stays through a change of card, and the power cut in a delayed write, with what the next boot
reads. An erase rule and a multiple block operation on a real image are not covered: what `sdspi`
clocks around a CMD18 comes from its source at ESP-IDF v5.3.6, in the unit test above.
`tests/test_http_request.py` runs the real binary with `--wifi` on ESP-IDF's `http_request` example,
through the backend and the harness's network: a fetch, a rejoin after the access point goes off and
comes back, no access point, a wrong passphrase. It checks no runner line either; the `Wi-Fi` lines
on stderr, the `--wifi-nearby` networks in a real scan, frames dropped by the relay or the receive
ring, and an access point that leaves during a chip reset are not covered. No test runs the real
binary with `--bt`: at esp32sim's pin the Classic firmware the harness's controller (the `bt`
fixture, [bluetooth-peer-technical.md](bluetooth-peer-technical.md)) is for cannot enable its
controller (above). The `Bluetooth controller` line on stderr is not covered.

## See also

- [runner-user.md](runner-user.md): running it by hand.
- [esp32sim-backend-technical.md](esp32sim-backend-technical.md): the command line the backend
  builds and how it reads the exit.
- [Link protocol](../protocol.md): the contract the session implements, and in section 6.1 how
  the runner meets the block point.
- [Implementation plan, 4.2 Runner crate](../implementation-plan.md#42-runner-crate).
- [CI](../cicd.md): the `runner` job.

### UART0 RX reset state

From esp32sim revision `dbd421a` on (mikroverk/esp32sim#472), each chip builds IO_MUX at its reset
values at power-up and at every chip reset (`IO_MUX_RESET` and `PIN_CTRL_RESET` in
`esp32/src/periph.rs:216-222`, `esp32s3/src/periph.rs:391-402`, `esp32c3/src/periph.rs:272-277`,
`esp32c6/src/periph.rs:479-485`). U0RXD has function 0, input and pull-up enabled and drive
strength 2 there: GPIO 3 on the classic chip, 44 on the S3, 20 on the C3, 17 on the C6. The console's
`uart_rx` reaches UART0 after a boot that leaves the pins as they are, ESP-IDF's default REPL
among them, and the runner writes nothing to the pad: what the firmware writes there, an input
disabled or a route through the GPIO matrix, is what UART0 has. `chip::tests` checks the route
after every kind of reset on the four chips, `runner/src/session/tests.rs` the firmware's
disabling and rerouting on the classic chip, and `tests/test_console_input.py` the post-boot FIFO
overflow and the ESP-IDF UART driver.

## Virtual station relay

`cli::Wifi` distinguishes `AccessPoint { spec, nearby }` from `Station { spec }`, and `Both { spec, nearby,
station }` for the two at once ([below](#both-virtual-roles)). `Station` uses `StaConfig::parse` and `SocBus::attach_wifi_station`; both modes enable
`set_ethernet_relay(true)`. The session reuses Ethernet collection, queue backpressure and the
five Wi-Fi counters. `wifi_ap` is not allowed for `Station`, and `wifi_sta` only for `Both`. Power-on reset
reattaches the selected radio role, and power-off clears it.

The classic ESP32, the S3, the C3 and the C6 have the station (`Profile::wifi_station`). Each
chip's `Guest::wifi_access_point` attaches it through its own `SocBus::attach_wifi_station`, which
on the S3 flushes the deferred ticks first and refreshes the tick budget after, and on the C3
refreshes the peripherals' work; `Guest::station_state` reads `chip::station_state` of the chip's
`StationLink` (`periph.wifi.link`, the C6's `periph.wifi_mac.link`); `Guest::clear_station_relay`
empties the relay's queues, on the classic chip by switching the link's relay off and on, on the
others through `SocBus::set_ethernet_relay(false)` and `(true)`, which on the S3 flushes the
deferred ticks first. The P4 and the S31 refuse `--wifi-sta` at the command line.

`receive_relay_frame` refuses frames until association: the session retains the head of its
queue. For station mode only, identical pending IPv4 UDP 68-to-67 frames are coalesced before
insertion. This bounds pending DHCP retransmissions without an association event or a second
DHCP implementation in Rust. Ordinary Ethernet traffic is not coalesced. `relay_lost` is kept in
upstream's stderr diagnostic rather than conflated with socket/ring counters; see the
[decision](../decisions/runner.md#virtual-station-mode-shares-the-ethernet-relay-but-has-no-access-point-switch).

## Both virtual roles

`cli::Wifi::Both` is `--wifi` with `--wifi-sta`. Each chip's `Guest::wifi_access_point` attaches the
access point (`chip::ap_on_air`) and then the station (`SocBus::attach_wifi_station`), in that order,
because `StationLink::attach` replaces everything in the link and `attach_station` beside an access
point (`esp-soc/src/wifi.rs:759-769`) keeps it, its network and its relay, and sets `station.host`.
The runner never calls `set_nat`, which with a station attached would put the NAT behind the station.
The relay carries the frames of the guest's station interface only, so in this mode the session:

- does not empty the queues or call `Guest::clear_station_relay` when `Guest::station_state` changes,
  and sends `wifi_link` all the same;
- does not drop an `eth_rx` because the virtual station is not joined (`deliver_eth`).

**The access point leaves and comes back.** `StationLink` removes an access point only by `attach`,
which would take the station with it. So `chip::ap_leave`, once the deauthentication is on its way,
puts another in its place (`chip::ap_silent`): BSSID `00:00:00:00:00:00`, an empty SSID, no beacon, no
network around. It still answers a probe request, 1500 µs later (`VirtualAp::on_station_tx`): any of
them, since esp32sim reads the 4 zero bytes of the frame's FCS slot as an empty SSID element.
`Guest::wifi_hush` (`chip::ap_hush`), called at every slice boundary, takes those answers out of its
queue; a slice of a guest that is awake lasts 1 ms at most, so none is delivered. `Guest::wifi_back`
(`chip::ap_back`) replaces the silent one with a fresh access point in place. The link's drop counts go
on, as the link does, so `leave` adds them to `stats.wifi` in the other modes only.

The counts of the access point (`VirtualAp::stats`) pass from one to the next, without the answers taken
back, so that esp32sim's `[emu] wifi:` line covers them all.

**The station leaves and comes back.** `Input::WifiSta` goes to `switch_station`. Off calls
`Guest::station_leaves` (`chip::station_leaves`): a deauthentication from the station to the guest's
BSSID, reason 3, pushed into the access point's queue, whose frames reach the same radio.
`StationLink::rx_match` marks a frame by its addresses, so the guest's MAC takes this one on its access
point interface. A station still `Listening` has nobody to tell. `Guest::station_off`
(`chip::station_gone`), asked at once and at every slice boundary while `sta_leaving`, waits until the
frame has left the queue and prints the station's line, which would go with it (`chip::station_line`).
The chip then replaces the station with one that never joins (`chip::absent`: esp32sim replaces a
station but does not remove one, and an SSID over 32 bytes is no beacon's). On attaches a fresh station (`Guest::station_on`). `ap_leave` and `ap_back` keep the station's frame when
they clear the access point's queue.

`power_on_reset` attaches both and takes off what the peer had off; the reset of a powered chip leaves
the link's roles as they are.

`runner/src/session/tests.rs` checks the session's part on a fake guest and
`on_the_emulator_each_chip_switches_the_two_roles_apart` the four chips' links.

## Distribution identity

`--runtime-version` prints the Cargo package version and full esp32sim revision separated by a
space, then exits successfully without loading firmware. `runner/build.rs` derives the revision
from Cargo.lock. The Python runtime installer checks this before executing firmware. Release
packaging also checks Cargo.toml against the Python package version and pinned revision.

Protocol v2 reports virtual station readiness from the pinned esp32sim public `StationLink::station()` API (`StaLink::Joined`, `stats.0`). The relay sends pending authentication frames before Ethernet. With `--wifi-sta` alone, state transitions flush the runner Ethernet queue, future Ethernet inputs and emulator relay queues. No upstream dependency change is required.
