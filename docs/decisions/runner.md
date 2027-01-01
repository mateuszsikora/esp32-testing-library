# Runner decisions

Why the `esp32tl-runner` crate in `runner/`, its esp32sim pin and the link protocol it speaks
with the harness ([`docs/protocol.md`](../protocol.md)) are the way they are.

## esp32sim is pinned past long runs of a lone core on the classic ESP32

Status: decided (#435)

`runner/Cargo.toml` takes every esp32sim crate from `cb4bdb4c330947bb7d68f6d929421a9193b331b0`,
the merge of mikroverk/esp32sim#553 on 2026-12-30, upstream's newest merge when the pin moved.
`b198e6e..cb4bdb4` has four first-parent merges:

- **Long runs on the classic ESP32 (#542).** With the other core asleep or held in reset, a busy core
  runs over up to 1024 scheduling rounds of 64 instructions in one go, and the rounds are closed in one
  step ([long runs](../features/runner-technical.md#long-runs-of-a-lone-core-on-the-classic-esp32)). It
  is #229's entry P8 and changes nothing the guest sees. #542 also puts a board's own UART bytes in the
  FIFO after the time of the tick, so that their receive timeout comes one round later. The runner's
  bytes do not come from the board, so nothing moved for them.
- **`EE.LDXQ.32` and `EE.STXQ.32` on the S3 (#551).** The load ended the run as an instruction esp32sim
  does not implement.
- **The S3's 16 KiB data cache (#553).** ESP-IDF adds the other 16 KiB of the cache's memory to the heap
  of an image built with `CONFIG_ESP32S3_DATA_CACHE_16KB`; the first write there raised
  `StoreProhibited`. No validation image or example is built so.
- **UDP datagrams over the MTU on Windows (#550),** in esp32sim's own network, which the runner's relay
  mode leaves off.

#551 and #553 are past the merge #435 asked for. Stopping at #542 would have left the S3's own code as it
was. It was not done because firmware that needs one of the two does not run without it.

On the classic ESP32 the runner takes 32 % less host CPU for mbedTLS in software on CI's x86-64 runner and
30 % less on an M2 Pro, and 2 to 6 % less for images that sleep most of the time. The S3 pays a little: with
`--bt` 4 to 8 % more on x86-64 and nothing on the M2 Pro, busy 1.4 % more on the M2 Pro and within 1 % on
x86-64 ([stage 0 findings](../stage0-findings.md#long-runs-of-a-lone-core-on-the-classic-esp32)). The M2
Pro's cost came with #542; which merge costs x86-64 was not measured. The guest's results are the same on
every workload.

The runner needed no change. It leaves `Machine::vq_max` at esp32sim's 1024. A stop at the guest's first
event (#424) still comes within one round of it, since a long run stops in front of what makes an event,
and `runner/src/chip/tests.rs::long_runs` holds that and the receive timeout to the cycles of single
rounds.

The esp32sim lines the current documentation cites in files that changed were moved to where that
code is at `cb4bdb4`. The entries below about earlier pins keep the line numbers of the revisions
they describe.

## esp32sim is pinned past native RISC-V code on x86-64

Status: superseded (#435)

Replaced by [the pin past long runs of a lone core](#esp32sim-is-pinned-past-long-runs-of-a-lone-core-on-the-classic-esp32).
The following records the earlier pin.

`runner/Cargo.toml` takes every esp32sim crate from `b198e6ee32924bc052026513141861bb2e470c58`,
the merge of mikroverk/esp32sim#544 on 2026-12-30, upstream's newest merge when the pin moved.
`60e94fc..b198e6e` has twelve first-parent merges:

- **Native code for the RISC-V chips on x86-64 (#543).** The C3, the C6, the P4 and the S31 ran decoded
  blocks through the interpreter on x86-64 Linux and macOS, where CI and the `linux-x86_64` runtime
  run; their code is now compiled there as on AArch64, a block after 32 runs
  ([native code](../features/runner-technical.md#native-code)). #229 had it under P6 as not pursued,
  from a measurement taken before #526 let an idle C3 or C6 skip its idle time, when guest code was a
  small part of a run.
- **More native code for the classic ESP32 and the S3 on x86-64 (#537).** Calls, `entry`, `loop`,
  single-precision floating point and most of the S3's PIE no longer go through the interpreter. On
  AArch64 too, a block is now cut only at the exact addresses of stubs, hooks and probes, where it was
  cut at every address that shared a bit with one in a 64-bit filter; so a run with `--bt` compiles
  fewer blocks.
- **Consecutive blocks in one call on the classic ESP32 and the S3 (#544).** A core went back to
  `Machine::step_blocks` after every block, of 2.4 to 5.5 instructions on average. Now
  `block::run_blocks` goes on to the next one until a trap, an interrupt line that may have moved, a
  deferred device access, a sleeping core, or a stub or hook address. It is #229's entry P9, on both
  architectures, and changes nothing the guest sees.
- **The S3's HMAC peripheral and eFuse (#533).** The key and the user data come from esp32sim's command
  line alone, so in the runner no key is burnt. On the S3, the C3, the C6 and the P4 the eFuse's RD_*
  registers are read-only to the guest, as on the chips; the MAC and the chip revision in them are
  written when the machine is made, as before.
- **I2S input (#535).** TDM slots, and a slave receiver that shares its transmitter's clock, on the S3,
  the C3 and the C6. No validation image and no example uses I2S.

The others: #534 is `--uart1-link` of esp32sim's command line, whose bytes wait in a queue of their
own in each `Uart`, empty under the runner; #536 and #545 add panels to esp32sim's `--board custom`,
which the runner does not use, and #548 a Si5351 to its I2C devices; #539 and #547 are documents,
and #541 a web demo.

What it did to the runner's user CPU per emulated second (stage 0 findings, "Native code on x86-64,
on the RISC-V chips too"): on CI's x86-64 runner −12 to −22 % on the C3 and the C6, −31 % on the
classic ESP32 and −17 % on the S3 with `bt`, and −9 to −12 % on their other workloads, busy or
mostly idle. On an AArch64 Mac −3 to −22 % on the classic ESP32 and the S3, and nothing on the C3
and the C6, whose native code there is older. The guest's instructions, end time, slices and console
were the same with either pin on each host.

The runner needed no change. It leaves `RV32_JIT_HOT` at esp32sim's 32, as it does `XTENSA_JIT_HOT`.
`runner/src/chip/tests.rs::native_code` checks that a busy loop is compiled on every chip, since a
runner without native code would say nothing and only be slower.

The esp32sim lines the current documentation cites in files that changed were moved to where that
code is at `b198e6e`. The entries below about earlier pins keep the line numbers of the revisions
they describe.

## esp32sim is pinned past the C3's and the C6's idle skip

Status: superseded (#433)

Replaced by [the pin past native RISC-V code on x86-64](#esp32sim-is-pinned-past-native-risc-v-code-on-x86-64).
The following records the earlier pin.

`runner/Cargo.toml` takes every esp32sim crate from `60e94fc398c7435fa393fff00d0f5fc1f31202f5`,
the merge of mikroverk/esp32sim#507 on 2026-12-25, upstream's newest merge when the pin moved.
`7b6559d..60e94fc` has seven first-parent merges:

- **Idle time on the C3 and the C6 (#526).** A sleeping core goes to the bus's next deadline in one
  step instead of 64 cycles at a time ([idle time on the C3 and the
  C6](../features/runner-technical.md#idle-time-on-the-esp32-c3-and-the-esp32-c6)), which is #229's
  entry P7. Under the harness it needs the board to name a deadline: decision "The harness's board
  names a deadline that never comes".
- **`StopRequest` (#511).** A board's or a Bluetooth controller's callback can end `run`, which returns
  the new `Stop::Requested`. #424 ends a slice with it: decision "The guest's first event ends its
  slice, not the latency ahead of it".
- **SCL before the ACK (#529).** `I2cDevice::stretch_before_ack_ns`, 0 by default, and `I2cProxy` keeps
  it, so `--i2c-device`'s devices keep the byte times they had.
- **The S3's I2S output (#531).** A controller that only transmits says when its next frame is due, so
  frames and their interrupts come at their exact cycle, where they came up to 256 cycles late. No
  validation image and no example uses I2S.
- **Xtensa floating point (#532).** `LSIP`, `SSIP`, `LSXP` and `SSXP` access memory at the address
  before they add the offset, as the LX6 and the LX7 do, where esp32sim added it first; `RECIP0.S` and
  `RSQRT0.S` give a seed and `MADDN.S` computes, where they did nothing; the S3 has `MV.QR`. A
  classic ESP32 or S3 firmware that uses them, ESP-DSP's filters for one, got wrong numbers before.
- **Open-drain outputs (#540).** One that is HIGH no longer drives its pad, which goes to its pull, as
  PAD_DRIVER says. `SocketBoard` is told `GPIO_ENABLE` and `GPIO_OUT` as before, so no `gpio_out`
  changes; what changes is the guest's own reading of a pin pulled down with nothing else on it. The
  I2C controllers find their devices by the pins of the GPIO matrix, not by levels, and a released
  line reads 1 with the driver's pull-up and without one, so I2C is what it was. The classic ESP32
  resolves its pads in code of its own, which #540 did not touch (protocol 5.4).
- **The Bluetooth hooks' lookup (#507).** Every program counter that passed a 64-bit filter was hashed,
  nearly always for nothing; the hooks' sorted addresses now answer those. It is #229's entry P2, needs
  nothing from the runner, and changes nothing the guest sees.

The esp32sim lines the current documentation cites in files that changed were moved to where that
code is at `60e94fc`. The entries below about earlier pins keep the line numbers of the revisions
they describe.

## The harness's board names a deadline that never comes

Status: decided (#423)

`SocketBoard::next_deadline` is `Some(VirtualCycle::MAX)`. esp32sim's C3 and C6 skip idle time only
under a board that names a deadline if it has UART pins, as one that names none may answer at any cycle
(mikroverk/esp32sim#526). Nothing in the harness's board comes due by itself: the run loop holds the
peer's bytes and levels and ends a slice at each one's time, `uart_rx` returns no bytes, and the SD
card and the I2C devices act only when the guest asks them something. So the far future is the true
answer, and the slices stay what stops the guest ("The run loop works in slices
instead of BoardModel::next_deadline"). Without it the new pin alone made an idle C3 4 % and an
idle C6 8 % dearer in host CPU on an M2 Pro, and saved nothing.

**Rejected:** the end of the current slice, which says the same less simply: `max_cycles` bounds every
idle step already, the board would have to be told each slice's end, and at that cycle a deadline
that has passed makes the C3's bus poll the board at every tick
(`tick_with_pins`, `esp32c3/src/bus.rs`).

**Rejected:** asking esp32sim to take `None` as "never", because for a board that queues UART
replies and has no deadline, `None` is how it says that it must be polled.

## The board takes its clock from uart_rx as well as advance_to

Status: decided (#425)

`SocketBoard` sets its clock, which times the SD card's fault rules, from the cycle of
`BoardModel::advance_to` and from that of `BoardModel::uart_rx`, which returns no bytes. esp32sim's C3
calls the first only with I2C active, at a deadline of the board that is due, or at a read of
GPIO_IN, so the card's clock stood at 0 there and any rule ended the run; it calls the second at the
end of every tick, for a board on UART pins, which the harness's always is
([the board's clock](../features/runner-technical.md#the-boards-clock)). So the C3 has the times of
the other chips, exact to the tick, and an idle C3 still skips to its next deadline while a rule is
active.

**Rejected:** the bus's cycle given to the card before each slice, because its clock would be up to a
slice behind, 1 ms, and so would a delay's end and an operation's `at`; a deadline of the board that is
due while the card has rules, because esp32sim then goes on one cycle at a time, idle or not, and a
rule that only observes could change when interrupts come; and asking esp32sim to call `advance_to` at
every tick of the C3, because the runner has the cycle without it. That is the ask should esp32sim stop
calling `uart_rx` at every tick, which
`chip::tests::card_clock::the_card_s_clock_is_the_bus_s_on_the_c3` would show.

## esp32sim is pinned past the classic ESP32's fast_mem

Status: superseded (#423)

Replaced by [the pin past the C3's and the C6's idle skip](#esp32sim-is-pinned-past-the-c3s-and-the-c6s-idle-skip).
The following records the earlier pin.

`runner/Cargo.toml` takes every esp32sim crate from `7b6559d7c727f5fff016cb89bc402ec668623d4d`,
the merge of mikroverk/esp32sim#522 on 2026-12-24, upstream's newest merge when the pin moved.
`5f5bc34..7b6559d` has fifteen first-parent merges, of which two touch what the runner runs:

- **Compiled loads and stores on the classic ESP32 (#521).** The classic chip's bus gives native
  code a table of its memory (`Bus::fast_mem`, `esp32/src/fast_mem.rs`), as the S3's did, so that a
  compiled load of internal SRAM, mask ROM, RTC FAST or a mapped page wholly inside the flash, and
  most stores to SRAM and RTC FAST, are a host access instead of a call of a helper, except while
  the interrupt lines are dirty ([native code](../features/runner-technical.md#native-code)). It
  changes the host's work alone. The table holds pointers into the bus's buffers, taken when the
  bus is made and when `set_flash_size` replaces the flash, so nothing may replace a buffer
  afterwards. The runner does not: a power cycle clears SRAM and RTC memory through `load_bytes`,
  and `write_flash` copies into the flash in place. The runner's user CPU per emulated second fell
  by 10 % on a busy image and 12 % with `wifi` on CI's x86-64 runner, and by 15 % on the busy image
  and 10 % on `idle` and `modem` on an M2 Pro, the guest's instructions, slices and console the
  same with either pin on each host (stage 0 findings, "Native loads and stores on the classic
  ESP32").
- **I2C clock stretching (#516).** A device can hold SCL low after a byte (`I2cDevice::stretch_ns`)
  on the S3's, C3's and C6's controller, which then waits, or raises `I2C_TIME_OUT_INT` past the
  firmware's timeout. The default is 0, and `I2cProxy` keeps it, so `--i2c-device`'s devices keep
  the byte times they had. On the S3 and the C3 the I2C block's reset bit now stops a transaction
  and clears the controller's registers, where it did nothing before. The bit that starts the
  bus-clearing pulses (`SCL_SP_CONF.SCL_RST_SLV_EN`) now clears itself at once. ESP-IDF's
  `s_i2c_master_clear_bus` polls it on the C3 and the C6 (v5.3.6, v5.5.4), so `i2c_master_bus_reset`
  there no longer waits 50 ms, logs `clear bus failed.` and returns `ESP_ERR_INVALID_STATE`, with or
  without a device that stretches the clock (read in esp32sim's and ESP-IDF's code, not run).

The others: #514 turns the view of a panel for esp32sim's command line (`Machine::display_rotate`,
`None` unless that sets it; the peer's frames come from the runner's own `display.rs`); #518, #519,
#520, #522, #523 and #525 add panels and a GPIO device to esp32sim's `--board custom`, which the
runner does not use; `BoardModel`, the trait the runner's board implements, did not change; #510, #513,
#515, #517, #524 and #527 are the release, web pages, wasm and tools.

**Rejected:** asking esp32sim to compile windowed calls and `RSIL` too, the rest of #229's entry P5.
They still go through its interpreter (`h_exec`), which took 5 to 7 % of the host CPU in #521's
profiles of the classic chip. That share is the most such a change could save, and part of it would
stay.

The esp32sim lines the current documentation cites in files that changed were moved to where that
code is at `7b6559d`; three citations that were wrong before the bump were corrected with them.
The entries below about earlier pins keep the line numbers of the revisions they describe.

## esp32sim is pinned past the UART receive timeout

Status: superseded (#415)

Replaced by [the pin past the classic ESP32's fast_mem](#esp32sim-is-pinned-past-the-classic-esp32s-fast_mem).
The following records the earlier pin.

`runner/Cargo.toml` takes every esp32sim crate from `5f5bc3414096baccdae23b1a2337aec0b02520e3`,
the merge of mikroverk/esp32sim#509 on 2026-12-22, upstream's newest merge when the pin moved.
`cbbc7a7..5f5bc34` has two first-parent merges:

- **The receive timeout (#508).** `UART_RXFIFO_TOUT_INT` rises once the line has been idle for
  `rx_tout_thrhd` since the last byte entered the FIFO, as classic ESP32, S3, C3 and C6 boards
  measured, and not as soon as the FIFO holds a byte (#229's F1). ESP-IDF's driver took 873 receive
  interrupts for a burst of 1000 bytes in esp32sim and takes 9 on the boards. The S31 keeps the old
  behaviour. A firmware now sees a line shorter than its FIFO-full threshold up to about 10
  characters after the line's last byte, ESP-IDF's default timeout, where it saw each byte at once
  ([the receive timeout](../features/runner-technical.md#the-receive-timeout)). #508 also counts
  the classic bus's UART time in bus cycles whatever the CPU clock, where esp32sim's own pacing of
  queued host bytes ran 1.5 times too fast at 160 MHz. The runner queues none there and paces a
  peer's bytes itself, so their times at the FIFO did not move.
- **`--net nat,station=` (#509).** esp32sim's own virtual network and its command line; the runner
  relays Ethernet frames to the harness and runs neither.

Every esp32sim line the documentation cited then was checked at `5f5bc34` and moved where it had.

## A received byte wakes the UART's clock through an empty uart_input

Status: decided (#413)

The runner puts a peer's byte straight into the FIFO (`Uart::host_input`), which drops what does not
fit. From mikroverk/esp32sim#508 on, the receive timeout that tells the firmware about a short line
counts only while the bus ticks the UART, and the S3's, C3's, C6's and P4's buses do so only while
`uart_busy` is set, a field private to esp32sim's crates (`pub(crate)`). Without it the timeout
never came on those chips, and a console line or a modem's answer shorter than the driver's
FIFO-full threshold stayed in the FIFO. So after `host_input` the runner calls
`SocBus::uart_input(port, &[])` (`chip::uart_needs_time`), which queues nothing and sets the flag,
and on the S3 also refreshes the tick budget. The classic bus asks every UART at each tick and needs
no call.

**Rejected:** `SocBus::uart_input` with the byte itself, because it queues a byte that finds the
FIFO full and brings it later, where a wire loses it and raises `UART_RXFIFO_OVF_INT`. The byte
through `BoardModel::uart_rx`, which sets the flag, because the bus then delivers it to every UART
on the pin at its own tick, and the runner counts and warns the drops port by port before it hands a
byte over. Asking esp32sim to make the flag public or to set it in a call of its own, because the
empty call does all that is needed; it is an upstream ask only if `uart_input` stops taking an empty
slice this way, which `chip::tests::a_byte_starts_the_*_uart_receive_timeout` would show. Writing
the reset value of `UART_CONF0` (`0x1c`, 8N1), which esp32sim leaves at 0 and ESP-IDF's
`uart_driver_install` computes the timeout from, because the register's reset is esp32sim's to model
and the runner would have to write it again after every reset; until then the timeout of a UART
whose driver is installed before it is configured is 30 % short.

## esp32sim is pinned past the x86-64 JIT and the block cache's victim slots

Status: superseded (#413)

Replaced by [the pin past the UART receive timeout](#esp32sim-is-pinned-past-the-uart-receive-timeout).
The following records the earlier pin.

`runner/Cargo.toml` takes every esp32sim crate from `cbbc7a7b77b9a30ff261e078c9afec2eabfc322f`,
the merge of mikroverk/esp32sim#503 on 2026-12-20. It brings two changes to how the host runs the
guest, and none to what the guest does:

- **Native code on x86-64 (#502).** The classic ESP32's and the S3's blocks are compiled to x86-64
  on Linux and macOS, at a block's 32nd entry (`XTENSA_JIT_HOT`), as on AArch64 they were already,
  at decode. CI's `ubuntu-24.04` jobs and the `linux-x86_64` runtime ran the block interpreter
  before. The runner turns nothing off, so it gets native code with no change of its own; its end
  line now counts the blocks compiled (`B blocks compiled`), so that a run shows whether esp32sim
  compiled code for it ([native code](../features/runner-technical.md#native-code)).
- **Victim slots (#503).** On the classic ESP32's and the S3's cores (Xtensa), a block the
  direct-mapped block cache is about to drop moves into one of 16 384 extra slots per core, so
  that it is not decoded and compiled again. The RISC-V chips keep the direct-mapped table alone.

What it did to the runner's user CPU per emulated second (stage 0 findings, "Native code on
x86-64"): on CI's x86-64 runner −61 % on a busy S3 image, −11 to −15 % on the classic chip's
`idle`, `modem` and `wifi` workloads, 0 % with `bt`; on an M2 Pro −6 and −10 % on `modem` and `wifi`
from the victim slots, about +3 % on the busy S3 image. The guest's instructions, slices and console
were the same with either pin on each host.

`85926b6..cbbc7a7` has eleven first-parent merges. Besides #502 and #503: #500 makes a classic
load from the PIF window `0x5000_2000..0x6000_0000` past RTC slow memory read 0 instead of faulting
(`esp32/src/bus.rs:159-170`); nothing in the runner reads there (its own reads of the bus,
`app_elf_sha256` for `follow_app!`, are of `esp_app_desc` in DROM, and `follow_app!` puts
`last_fault` back as it was), and no test or document relies on such a fault. #490 keeps the S3's
GP-SPI GDMA TX data across SPI phases, which `tests/test_sdspi.py`'s S3 class checks in CI (the
RGB panel's frames come through LCD_CAM, not GP-SPI); #506 is RMT, which no validation image uses; #505 the S31's CLINT; #493 adds the ESP32-C5, which the runner
does not run (for #229); #460, #497, #498 and #499 are boards and panels the runner does not use.
Every esp32sim line the documentation cites was checked at `cbbc7a7` and moved where it had; the
implementation plan's, which no longer named what they cite before this pin (the plan was written
against `2e36224`), were set to where that code is at `cbbc7a7`.

**Rejected:** a CI timeout or test split changed with this pin. In the pull request's run the
longest Linux test job took 6m02s, against 7m36s and 7m38s in the two runs on `main` before it,
and `determinism` 2m01s; the 15- and 10-minute timeouts were not close before, and are less so
now ([CI](../cicd.md#native-code-on-x86-64-411)).

## The runner leaves XTENSA_JIT_HOT at esp32sim's default

Status: decided (#411)

The runner does not set `XTENSA_JIT_HOT`, the entries into a block before esp32sim's x86-64
backend compiles it, so a run takes esp32sim's 32, or what the environment gives. Measured on CI's
x86-64 runner against 32, on `s3`, `wifi` and `idle` (stage 0 findings, "Native code on x86-64"):
0, each block compiled as it is decoded, −2.4 %, +1.3 % and +7.3 %; 8 −0.5 %, +2.0 % and +1.1 %;
128 +0.1 %, −1.3 % and +0.4 %.

**Rejected:** 0, which saves 2.4 % on a busy S3 image and costs 7.3 % on an idle classic one,
compiling up to 5.8 times as many blocks; 8 and 128, within about 2 % of 32 either way, which would
add a setting of the runner's own for no measured gain. AArch64 compiles at decode whatever the
variable says, so it matters only on x86-64.

## esp32sim is pinned past the Bluetooth trampoline's flash writes

Status: superseded (#411)

`runner/Cargo.toml` takes every esp32sim crate from `85926b6c8c664081783b8dc7d30120190bc269dd`,
the merge of mikroverk/esp32sim#501 on 2026-12-17. From #501 on, on the classic ESP32, the S3, the
C3 and the C6, esp32sim does for a host what the runner did for itself on three of them and could
not do on the C6 (#229, G5):

- **A host's write under the trampoline goes into esp32sim's copy.** `SocBus::write_flash` puts
  the bytes that fall under the Bluetooth trampoline into the copy of the guest's code there
  (`esp_soc::ble::write_around_patch`, `esp-soc/src/ble.rs:38-49`), not into the array, which keeps
  the trampoline while the hooks are live; the next reset puts them in. `Guest::write_flash` is
  now `chip::fits` and `SocBus::write_flash` on every chip, and `chip::under_trampoline`, which
  wrote `Ble::original_flash` after the write on the VHCI chips, is gone. Before, at `b6d2b84`,
  `SocBus::write_flash` wrote over the trampoline itself, so the runner also had to write the copy;
  on the C6, whose copy is `pub(crate)`, a `flash_write` there was lost at the next reset.
- **New hooks put the code back first, through esp32sim.** `SocBus::enable_ble` puts back the
  code under an old trampoline once it accepts the new ELF, and a refused ELF changes nothing: the
  old hooks, their trampoline and its copy stay (`esp32/src/soc.rs:81-89`, the same on the S3, C3
  and C6). For an image no ELF has, `Guest::bt_hooks` calls the new
  `SocBus::restore_flash_patch` before it drops the `Ble`. `follow_app!` has one form again: the
  VHCI chips' `follow_app!(restore)`, which called `Ble::restore_flash` before `enable_ble` even
  when `enable_ble` then refused the ELF, and the C6's `keep_trampoline` are gone.

`runner/src/tests.rs`'s `on_the_<chip>_the_trampoline_keeps_flash_writes_and_goes_before_new_hooks`
tests hold both on the four chips (invariant 340), the C6's with esp32sim's own trampoline
(`tests::c6_trampoline`), the VHCI chips' with the trampoline set as `install` leaves it.

`b6d2b84..85926b6` has two first-parent merges, #501 and #494, the CO5300 panel's display state on
the Waveshare AMOLED 1.75 board, which the runner does not use. Every esp32sim line the current
documentation cites was checked at `85926b6` and moved where it had.

**Rejected:** upstream's newest merge when the pin moved, which adds mikroverk/esp32sim#493 (the
ESP32-C5) and #490 (SPI DMA): neither is needed here, and each would bring its own checks; the
next pin bump takes them. Keeping `follow_app!(restore)` for the VHCI chips: it restored the
flash before `enable_ble` knew whether it would accept the ELF, so a refused ELF took the old
trampoline out of the flash while its hooks, and a controller task running from it, stayed.

**Postponed:** an end-to-end run on the C6 of `tests/test_ble.py`'s `gatt_server` with a
`flash_write` under `esp_bt_controller_init` and a reset. The runner tests cover the runner's part
on each chip, and upstream's `esp32c6/tests/ble_flash_patch.rs` covers esp32sim's; a run on the
image would need the trampoline's offset in the image, and would cover no path the runner tests
leave out.

## esp32sim is pinned past the classic RTC watchdog's deep-sleep model

Status: superseded (#409)

Replaced by [the pin past the Bluetooth trampoline's flash writes](#esp32sim-is-pinned-past-the-bluetooth-trampolines-flash-writes).
The following records the earlier pin.

`runner/Cargo.toml` takes every esp32sim crate from `b6d2b8430d8d1ebff5c8bc51b3b368835c73c0db`,
the merge of mikroverk/esp32sim#492 on 2026-12-13, upstream's newest merge when the pin moved. It
is past mikroverk/esp32sim#491, merged as `8d240cf` (EX276): the classic ESP32's RTC watchdog in
deep sleep does what two ESP32-D0WDQ6 v1.0 boards with ESP-IDF v5.5.5 do. A RESET_CPU or
RESET_SYSTEM stage there resets nothing and the next stage starts counting, so the timer wakes the
chip with cause 5 (`esp-periph/src/rtc_cntl.rs:54-58`); a RESET_RTC stage ends the sleep with cause
16; `WDT_PAUSE_IN_SLP`, which ESP-IDF's `wdt_hal_init` sets, holds the watchdog through the sleep
(`esp32/src/periph.rs:771-775`); and cause 16 returns RTC_CNTL, its STORE registers and the RTC
slow-clock counter to their power-on values and keeps RTC memory (`esp32/src/soc.rs:202-212`), so
`SLEEP_EN` and `DG_WRAP_PD_EN` read 0 after it. This is #229's G8, which #317 measured on a LOLIN32
([classic RTC watchdog probe](#the-classic-rtc-watchdog-probe-leaves-reset-modelling-to-esp32sim)).

What the runner does with it:

- **`in_deep_sleep` reads esp32sim's own state.** It is `chip::rtc_cntl::asleep` on the classic
  chip's `RtcCntl`, as on the S3 and the C3: `deep_sleep`, which `enter_deep_sleep` sets from #491
  on (`esp32/src/sleep.rs:37`) and `reboot` makes anew at every reset, with both cores parked. The
  register check it replaces, `SLEEP_EN` and `DG_WRAP_PD_EN` both set, kept the cores' clause
  because a reset could leave both bits set into a boot whose cores run, and one still can: a warm
  reset from the peer in the middle of a sleep, cause 12 or 3, keeps RTC_CNTL, and ESP-IDF never
  clears `SLEEP_EN`. A reset of the RTC watchdog's own while awake after a wake, cause 9 or 13,
  cannot: the wake cleared `SLEEP_EN`. `session::tests::on_the_emulator_a_warm_reset_in_a_deep_sleep_keeps_its_bits_and_ends_it`
  holds it: both bits set after cause 12, both cores forced to wait with `intenable` 0, and no
  sleep. The cores' clause stays, as on the S3 and the C3, for the instructions between the
  `SLEEP_EN` write and `peripheral_event` parking the cores.
- **A sleep with `WDT_PAUSE_IN_SLP` set is stepped through.** `sleeps_through` takes the watchdog
  enabled with `WDT_PAUSE_IN_SLP` (bit 7 of RTC_CNTL_WDTCONFIG0) as off: it counts nothing until
  the wake, so no stage can fall in a long step. Only the classic chip: the S3's and the C3's
  `RtcCntl` ignores their `WDT_PAUSE_IN_SLP` (bit 9) and still resets at a RESET_SYSTEM stage in
  deep sleep, which upstream pins as the model alone; their silicon was not measured.
- **The peer's `"rtc_wdt"` reset (cause 16) on the classic chip** now returns RTC_CNTL and the RTC
  timer to power-on and keeps RTC memory, as on the chip, with no change in the runner: it asks
  esp32sim's `request_reset(16)`, whose `reboot` does it.

`tests/test_rtc_watchdog.py` runs the new image `firmware/rtc_watchdog` through a RESET_SYSTEM
stage and a RESET_RTC stage armed into deep sleep, one with `WDT_PAUSE_IN_SLP` set, and through
`board.reset(kind="panic")` and `board.reset(kind="rtc_wdt")`; `session::tests` checks each on
the bare machine.

`dbd421a..b6d2b84` has eleven first-parent merges. Besides #491 these reach the runner:

- **The classic chip's idle skip, mikroverk/esp32sim#489:** while every core sleeps and nothing
  untimed runs, an idle round goes to the bus's next deadline (`idle_skip_limit`,
  `esp32/src/soc.rs:147-150`) where it went 512 CPU cycles (`IDLE_CHUNK`). It is still bounded by
  `max_cycles` (`esp-soc/src/machine.rs:744`), the end of the run loop's slice, and is off under
  `--realtime` (`rt.enabled`) and in deep sleep, so the run loop's slices and its long steps
  through a sleep are as they were. Measuring what it saves in the runner is #402. CI's
  determinism job runs `scripts/check-determinism.py` on the pin.
- **The C6's Bluedroid through VHCI, mikroverk/esp32sim#492:** a C6 image whose host is Bluedroid
  gets its controller through VHCI (`esp32c6/src/ble.rs`, `install` and `init_next`, which now
  runs only steps 6, 7 and 11 for VHCI). Its two new failure lines, `VHCI initialization reached
  step N, which it does not run` and `VHCI initialization step N returned invalid result R`
  (`:257`, `:297`), are in `chip::BT_CONTROLLER_FAILURES` as `VHCI initialization `, so a C6
  Bluedroid controller esp32sim cannot start ends the run with `bt_controller_failed`, as a native
  one does. The rest of the runner's C6 Bluetooth with Bluedroid is #403.
- **TIMG on the clock its chip selects, mikroverk/esp32sim#480:** the S3's and the C3's timer
  groups count XTAL with `USE_XTAL` set, and the C6's the clock PCR selects. ESP-IDF's
  `esp_timer` counts SYSTIMER on these chips, which the runner's `uptime` reads, and no test of
  esp32tl times a timer group there.
- **New trait methods with defaults:** `BoardModel::set_rtc_epoch` (#496), which the runner's
  board does not implement, and `SocBus::idle_skip_limit` (#489).

The rest are on parts the runner does not use: the S31's `--wifi-nearby` (#484), a CRLF option for
the command line's scripts (#461), the CO5300 panel's state (#473), the PCF85063A and a BCD
calendar shared with the PCF8523 (#476, #495), and WSS on the web page (#488). Every esp32sim
line the current documentation cites was checked at `b6d2b84` and moved where it had.

**Rejected:** `8d240cf`, the merge of #491 alone, because #492 and #489 have their own issues
(#403, #402) that would each move the pin again; one bump serves the three, and the others rebase
on it. Keeping the register check of `in_deep_sleep`, because the flag esp32sim keeps is what its
own sleep reads and what `reboot` clears, where the bits outlive a warm reset.

## esp32sim is pinned past the IO_MUX reset state

Status: superseded (#401)

Replaced by [the pin past the classic RTC watchdog's deep-sleep model](#esp32sim-is-pinned-past-the-classic-rtc-watchdogs-deep-sleep-model).
The following records the earlier pin.

`runner/Cargo.toml` takes every esp32sim crate from `dbd421aef19322325c9a2def1774826ffce27e1b`,
the merge of mikroverk/esp32sim#482 on 2026-12-09, upstream's newest merge when the pin moved. It
is past mikroverk/esp32sim#472, merged as `d26ff8e`: IO_MUX and IO_MUX_PIN_CTRL of the classic
ESP32, the S3, the C3 and the C6 start at their reset values at power-up and at every chip reset,
from tables of the TRMs' pad columns checked against silicon (`IO_MUX_RESET` and `PIN_CTRL_RESET`,
`esp32/src/periph.rs:216-222`, `esp32s3/src/periph.rs:388-399`, `esp32c3/src/periph.rs:272-277`,
`esp32c6/src/periph.rs:478-484`; upstream's receipt is `docs/evidence/io-mux-reset`). U0RXD has
its input from the reset on, so the console's RX route exists without the runner: each chip's
`reset_console_rx` and its `Target::after_reset` are gone, and `chip::tests`'
`the_*_console_receives_on_gpio_*`, on the classic chip too, clear the pad's register and check
that `chip_reset`, a warm reset with the peer's cause and `power_on_reset` each give the route
back. This is #229's G3.

`f788546..dbd421a` has 21 non-merge commits, in 11 pull requests. These reach the runner:

- **The IO_MUX reset, mikroverk/esp32sim#472:** above, and on the classic ESP32 IO_MUX pulls now go
  to the GPIO model as pulls, as on the other three, not as an external drive: a pad nothing
  drives sits at its pull's level and floats high without one, GPIO 2, 4 and 12 reset pulled
  down, and a board's level wins over the pull (`ClassicGpio::sync_pull`,
  `esp32/src/periph.rs:447-450`; `Gpio::resolve`, `esp-periph/src/gpio.rs:111-119`). The runner
  reports a pad as the guest drives it, from `GPIO_ENABLE` and `GPIO_OUT` (protocol 5.4, 5.5),
  and a `release` hands the pad back to the chip's pulls as before; nothing in it read the pull as
  a drive. The harness drives a line its board profile pulls to the pull's level, which wins over
  the chip's pulls as the drive did. `firmware/gpio_echo` reads its input with the chip's pulls
  off and its output is a GPIO the firmware drives, so neither the image nor
  `tests/test_gpio_echo.py` depends on a reset pull. IO_MUX function 0 is still where a reset
  leaves every pad, and esp32sim still drives no pad through it, U0TXD on GPIO 1 included, so the
  runner's `gpio_out` after a reset is unchanged (protocol 5.5 and section 11, item 17).
- **Deep sleep on the S3, C3 and C6, mikroverk/esp32sim#487:** `esp_deep_sleep_start()` with a
  timer wake parks the cores until the RTC timer's alarm, which resets the chip with cause 5. The
  runner runs the sleep in esp32sim's idle rounds, as a classic sleep with the RTC watchdog on,
  and does not read it: `Guest::deep_sleep` stays `None` there and no `sleep` goes out, so
  `board.sleeps` stays empty; `board.wait_for_wake` returns the wake, and `board.watch_resets()`
  takes a `DEEPSLEEP_RESET` there as a wake by its cause alone. `tests/test_chips.py` now
  expects `firmware/reset_reasons`' fifth boot, the wake, on the three. The C3's `reboot` now
  keeps RTC_CNTL, the reset-reason hint's register with it (`esp32c3/src/soc.rs:185-190`), so
  the C3's `chip_reset` no longer writes the hint back, and
  `chip::tests::esp32sim_keeps_the_c3_reset_hint_but_not_the_s31_one` pins what esp32sim does.
- **The S3's wafer revision, mikroverk/esp32sim#475:** RD_MAC_SPI_SYS_3 gives it, so
  ESP-IDF's bootloader and app on the S3 report chip revision v0.2 where they said v0.0, as
  upstream's S3 goldens show. Nothing in esp32tl matches the S3's revision: `tests/test_chips.py`
  matches its `hello_world` banner up to "WiFi/BLE". The P4's RD_MAC_SYS_3 reads 0.
- **UART_REG_UPDATE, mikroverk/esp32sim#478:** in the S3's and the C3's UART_ID_REG it clears when
  written, for esp-hal's `Uart::new`; the runner does not touch the register.

The rest are on parts the runner does not use: the DRV2605L, GPIO expanders, PCF8523, SerLCD and
RDA5807M device models (#463 to #468, through #485), the custom board's FT5x06 touch input (#482),
and #475's browser benchmark workloads and C3 notes.

The S31's reset-hint workaround stays: its `reboot` still makes the register anew
(`esp32s31/src/soc.rs` did not change in the range). The S3's, C3's and C6's deep sleep is not
reported to the harness yet, which is #229's G1. Every esp32sim line the current documentation
cites was checked at `dbd421a` and moved where it had.

Checked on the branch: the runner's 310 Rust tests, clippy and fmt, `make lint`, and the Python
tests the change touches. The validation images were not built on the branch, so
`tests/test_chips.py` on the images and the full suite are CI's.

**Rejected:** `c982e77`, the merge of mikroverk/esp32sim#475, the newest when the work began,
because the next bump would then audit #487, #478 and #482 anyway, and #487 changes the C3's reset
the runner relies on; keeping `reset_console_rx` as harmless, because it would write a second copy
of the pad's reset value over esp32sim's and hide a regression of upstream's reset model.

Amended with G1: the runner now steps through the S3's, C3's and C6's deep sleep and reports it as
on the classic chip, and `board.watch_resets()` takes a wake there only after a recorded sleep, as
everywhere ([deep sleep on the S3, C3 and
C6](#deep-sleep-on-the-s3-c3-and-c6-is-stepped-through-and-reported-as-on-the-classic-chip)).

## esp32sim is pinned past the S31's flash read while the guest runs

Status: superseded (#229)

Replaced by [the pin past the IO_MUX reset state](#esp32sim-is-pinned-past-the-io_mux-reset-state).
The following records the earlier pin.

`runner/Cargo.toml` takes every esp32sim crate from `f788546f9e2a301c03c9cfb1d58c08893f4aa45b`,
the merge of mikroverk/esp32sim#471 on 2026-12-08, upstream's newest merge when the pin moved.
On the ESP32-S31 its `read_flash` reads the cache's NOR array, where the guest's SPI1 programs and
erases land while it runs, and its `write_flash` takes that array back before it writes
(`esp32s31/src/soc.rs:287-300`, `:683-689`); before, both arrays met only in `reboot()`. The
runner now reads the S31's flash there with the supply on as with it off, and needs no reset
before a dump or a write ([the S31's flash is read through esp32sim's
read_flash](#the-s31s-flash-is-read-through-esp32sims-read_flash-with-no-reset)). `runner/Cargo.lock`
changed only its git `source` lines; upstream is still edition 2021 with no `rust-version`.
`SocBus` gained `read_flash` and `flash_len`, which every chip implements, `flash_patch` and
`touch_contact_input` with defaults, and `BoardModel` gained `touch_contact` with a default
(`esp-soc/src/soc.rs:200-213`, `:258-259`, `esp-soc/src/board.rs:152`): the runner implements `BoardModel`
alone, so nothing of it changes. `SpiPins`, `HciController` and emu-core are as they were.

`2601f2a..f788546` has 24 non-merge commits, in six pull requests. These reach the runner:

- **The flash read, mikroverk/esp32sim#470:** `SocBus::read_flash`, `flash_len` and, on the
  classic ESP32, the S3, C3 and C6, `flash_patch`, which gives `Ble::original_flash` for an image
  saved without the VHCI trampoline (`esp-soc/src/flash.rs`, `guest_image`). On every chip but the
  S31, `read_flash` reads `bus.flash`, which `Guest::flash` already reads; the runner keeps its own
  `chip::flash_without_trampoline`, which until #407 read `Ble::original_flash` directly on the
  classic ESP32, the S3 and the C3, and nothing on the C6, whose `original_flash` is private to
  its crate and reachable only through `flash_patch`. Since #407 it takes `flash_patch` on all four
  chips, and the C6's `flash()` has the code too; what stays esp32sim's is writing into that copy,
  so a `flash_write` under the C6's trampoline goes at the next `reboot()` (#229, G5); from the pin
  `85926b6` on esp32sim writes it on all four chips ([the
  pin](#esp32sim-is-pinned-past-the-bluetooth-trampolines-flash-writes)). The rest of
  #470 is the command line's `--flash-file` and signal handling, in the crate the runner does not
  depend on.
- **The S31's flash, mikroverk/esp32sim#471:** `read_flash` and `write_flash` above, and
  `set_flash_size` drops the cache's array (`esp32s31/src/soc.rs:903-906`); the runner sets the
  size in `Target::new`, before any write, so that changes nothing for it.

The rest are on parts the runner does not use: the Waveshare ESP32-S3-Touch-AMOLED-1.75 board and
its CST92xx touch controller, shared now with the S31's Mosaico board, the CO5300 panel, the QMI8658
and ES7210/ES8311 presets in `esp32s3/src/i2c.rs`, and multi-contact touch scripts (#458, #459,
#474), and the PN532 device model (#469).

The reset-hint workaround stays: the C3's and the S31's `reboot` still make the reset-reason
hint's register anew; none of those files changed in the
range but the chips' `soc.rs`, by the flash read. Every esp32sim line the current documentation
cites was checked at `f788546` and moved where it had.

Checked on the branch: the runner's Rust tests, clippy and fmt, and the tests the change touches;
the full pytest suite is CI's.

## esp32sim is pinned past GP-SPI RX DMA on the S3, C3 and C6

Status: superseded (#299)

Replaced by [the pin past the S31's flash read](#esp32sim-is-pinned-past-the-s31s-flash-read-while-the-guest-runs).
The following records the earlier pin.

`runner/Cargo.toml` takes every esp32sim crate from `2601f2a6fa116a9986314118fb04863fad9a1409`,
the merge of mikroverk/esp32sim#462 on 2026-12-08, upstream's newest merge when the pin moved. It
puts GP-SPI MISO received by DMA into the GDMA IN channel of the host's trigger on the ESP32-S3,
C3 and C6 (`GpSpi::diverting_dma_rx`, `esp32s3/src/periph.rs:389`, `esp32c3/src/periph.rs:278`,
`esp32c6/src/periph.rs:459`; `gpspi_dma_rx`, `esp32s3/src/bus/dma.rs:237-256`), as on the S31, and
makes the C3's SPI INT_RAW writable, so that ESP-IDF's queued transfers start
(`esp-periph/src/gpspi.rs:54-60,76`). ESP-IDF's SD SPI driver reads every block that way: an SD
card behind `--sd-spi` now answers it on the three chips, and the harness no longer skips
`sd_card` there (#229, G2; `tests/test_sdspi.py` runs ESP-IDF's `sdspi` example on each). The P4
still leaves MISO in W0..W15, and tells the board no SPI pins anyway (G6). `runner/Cargo.lock`
changed only its git `source` lines; upstream is still edition 2021 with no `rust-version`, and
every trait it changed (`SocBus`) gained methods with defaults; `BoardModel`, `SpiPins`,
`HciController` and emu-core are as they were.

`cecd69c..2601f2a` has 160 non-merge commits, in 32 pull requests. These reach the runner:

- **Bounded host queues, mikroverk/esp32sim#406 and #417:** the USB-Serial/JTAG controller holds
  at most `RX_QUEUE_MAX`, 256 KiB counting 32 bytes more per 64-byte packet, and drops the rest of
  a transfer (`esp-periph/src/usb_serial_jtag.rs:13-15,71-78`); a UART's `host_input_queued` holds
  at most 64 KiB past its FIFO and drops the rest with RXFIFO_OVF (`esp-periph/src/uart.rs:13,
  84-90`), which the P4's UART0 console takes. The runner handed `console_rx` to both whole, and
  its protocol says no byte of it is dropped, so the run loop now keeps what does not fit and hands
  it in at the start of later slices (`Session::feed_console`, `chip::usb_takes`,
  `Guest::uart0_console_takes`, [protocol 5.23](../protocol.md#523-console_rx-ext-usb-console)).
  The S31 paces its UART0 itself, as before. Its USB now takes a write longer than one packet
  (`esp32s31/src/soc.rs:806-818`), which before kept only the first 64 bytes, into the same
  bounded queue (`UsbS31::host_send`, `esp32s31/src/periph.rs:350-358`), so the run loop paces it
  as on the other chips. The pin UARTs
  take one byte at a time through the unqueued `Uart::host_input` and are not affected.
- **The other bounds of #417:** esp32sim's console drops its older half past 16 MiB
  (`CONSOLE_ALL_MAX`, `esp-soc/src/machine.rs:41-42`), in a copy the runner does not read; the Wi-Fi air queues
  (`esp-soc/src/wifi.rs:663-669`) bound only esp32sim's own network's polling and what the relay
  never fills, one frame at a time, behind the relay's queue of 64 the runner already waits for.
- **Classic GPIO release, mikroverk/esp32sim#418:** `ClassicGpio::release_input` takes a released
  pad straight to its IO_MUX pull, or high without one (`esp32/src/periph.rs:405-410`), where it
  went high first: a released pulled-down pad no longer shows the firmware a rising edge. The
  runner's socket board releases pins, so `release` (protocol 5.4) now does what its documentation
  already said.
- **Classic UART interrupt latency, mikroverk/esp32sim#440:** an interrupt newly enabled in
  UART_INT_ENA reaches the CPU a few bus steps later, as on silicon at 40 MHz
  (`esp32/src/bus.rs:75-93`). Upstream's classic goldens, instruction counts included, did not move.
- **The access point's WPA2, mikroverk/esp32sim#450:** message 2 with a wrong MIC is dropped,
  message 1 resent each second up to four times, then a deauthentication with reason 15
  (`esp-soc/src/wifi.rs:144-175,504-517`), where message 3 used to go out under the wrong key. A
  station with a wrong password still takes no lease.
- **Bluetooth, mikroverk/esp32sim#455:** `Ble::reset` drains the session's log
  (`esp-soc/src/ble/vhci.rs:147-156`); the runner's controller never connects esp32sim's peer, so
  no new `[ble]` line comes, and those that end a run (`chip::BT_CONTROLLER_FAILURES`) are the same.
- **S31, mikroverk/esp32sim#392 and #452:** TIMG T0 and T1 count and interrupt, and SPI1 takes the
  mask ROM's DIO and QIO reads; ESP-IDF's images leave T0 and T1 off.
- **esp32sim's socket board, mikroverk/esp32sim#418, #453 and #414:** GPIO, and the S3 and the C6,
  in esp32sim's command line, which the runner does not depend on
  ([protocol §10](../protocol.md#10-relation-to-mikroverkesp32sim325)).

The rest are on parts the runner does not use: device models and custom-board panels (#407, #411,
#412, #415, #416, #423, #425, #436, #438, #441 to #447, #466), the web page, its benchmarks and
Web Bluetooth (#454, #456, #457), the raw ATT seam of #455, `--uart-tcp` (#406), script compaction
and audio (#417), and test-only changes (#448).

The reset-hint workaround stays: the C3's and the S31's `reboot` still make the reset-reason hint's
register anew (`esp32c3/src/soc.rs:159`, `esp32s31/src/soc.rs:739`), so the runner still writes it
back. Every esp32sim line the current documentation cites was checked at `2601f2a` and moved where
it had.

Checked on the branch: the runner's Rust tests, the full pytest suite with every validation image
built, and `make lint`.

**Rejected:** documenting the bounded queues as a limit of `console_rx`, because a test that types
more than the controller holds would lose bytes with nothing to say so but esp32sim's own report,
which the runner does not print; pacing each chip's console in its module, as the S31's UART0 is,
because the S3, C3, C6 and P4 are esp32sim's machines with no state of the runner's, and one queue
in the run loop serves them all.

## esp32sim is pinned past the S3, C3 and C6 virtual station

Status: superseded (8 December 2026)

`runner/Cargo.toml` takes every esp32sim crate from `cecd69c2bd4b2f44c156a601c7aabf74cfd72609`,
the merge of mikroverk/esp32sim#390 on 2026-12-01, upstream's newest merge when the pin moved. It
is past mikroverk/esp32sim#379 (merged 2026-11-23), which gives the ESP32-S3, C3, C6 and S31 the
virtual station that joins the guest's SoftAP (`SocBus::attach_wifi_station`,
`esp32s3/src/soc.rs:90-96`, `esp32c3/src/soc.rs:73-78`, `esp32c6/src/soc.rs:64-67`,
`esp32s31/src/soc.rs:589-592`): the runner takes `--wifi-sta` on the S3, C3 and C6 from this pin
on, and the harness `wifi.station(...)` there (#229, G4). The S31 stays refused: it still has no
Ethernet relay for the harness's network (G7). `runner/Cargo.lock` changed only its 22 git
`source` lines; upstream is still edition 2021 with no `rust-version`, and the runner's Rust 1.99.1
builds it.

`357b0e5..cecd69c` has 160 non-merge commits, in 28 pull requests. These reach the runner:

- **Virtual station, mikroverk/esp32sim#371 and #385:** a joined station sends a keep-alive, a null
  data frame (or a protected empty data frame where the access point requires protected
  keep-alives), once it has sent nothing for 8 s (`KEEPALIVE_US`, `esp-soc/src/wifi/sta.rs:28`),
  with the relay on too: an idle station is no longer disassociated as inactive. Its lease renewal
  runs only while it is the host, which the runner's relay never lets it be
  (`VirtualSta::set_host`, `:182-189`). `StationLink::set_relay` now calls `set_host`
  (`esp-soc/src/wifi.rs:980-984`); the runner's `clear_station_relay`, relay off then on, resets
  an exchange that is idle under the relay.
- **Receive address-match bits, mikroverk/esp32sim#379 and #389:** `StationLink::rx_match`
  (`esp-soc/src/wifi.rs:733-736`) gives a frame from the virtual station to the guest's access
  point bit 29, and every other frame bit 28 alone, on the S3, C3, C6 and S31; the classic chip's
  own does the same (`esp32/src/wifi.rs:244`). Unicast to the guest's station carried bits 28 and
  29 before, so the previous decision's "bits 28 and 29 remain" no longer holds: libpp now counts
  the station's data on its station interface, and the instruction counts of a `--wifi` run
  change (upstream's S3 station golden went from 29371317 to 29373280 instructions), the same in
  every run.
- **AP+STA, mikroverk/esp32sim#389:** `attach_station` beside access points keeps them and makes
  the station a host of its own on the guest's network. The runner takes `--wifi-sta` with `--wifi`
  on it, and a test both roles, the station for its presence alone: the relay carries the access
  points' network only, so the harness is not the host behind the station
  ([decision](harness.md#one-test-has-a-virtual-access-point-and-a-virtual-station-whose-host-is-esp32sims)).
  With no access point attached `attach_station` does what it did, now with `air` set; the
  station-alone and access-point-alone paths of `station_tx`, `next_rx`, `nothing_due` and
  `rx_meta` are the same.
- **Decoded blocks on the C3, C6 and P4, mikroverk/esp32sim#383, #374 and #335:** their buses
  version code pages, so the RISC-V cores run decoded blocks on every host and compile them on
  AArch64 only (`riscv-rv32/src/jit.rs`); upstream holds both to the interpreter's instruction
  counts, and no instruction-count golden moved. Every write of the runner's that changes code
  goes through the bus (`write_flash`, `load_bytes`) or is followed by `Core::flush_caches` (the
  C3's Bluetooth trampoline).
- **`--board socket:`, mikroverk/esp32sim#388:** esp32sim's own socket board, with a protocol of
  its own ([protocol §10](../protocol.md#10-relation-to-mikroverkesp32sim325)); it adds
  `BoardModel::guest_reset`, with a default, which every chip's `reboot` now calls and the
  runner's boards leave as it is. The runner learns of resets from `Stop::SwReset`, as before.
- **The S3's USB-OTG and SDMMC, mikroverk/esp32sim#380:** the S3's internal USB PHY is
  USB-Serial/JTAG's unless the firmware gives it to OTG through RTC_CNTL_USB_CONF
  (`Peripherals::usb_phy_to_otg`, `route_usb_phy`, `esp32s3/src/periph.rs:408-422`). esp32sim's
  `reboot` keeps that register, as a chip reset does, and routes the PHY by it again
  (`esp32s3/src/soc.rs:214`). The runner's S3 `power_on_reset` then makes a new RTC_CNTL, whose
  USB_CONF gives the PHY back to USB-Serial/JTAG, so it routes the PHY again too: without that, a
  firmware that gave the PHY to OTG kept the console disconnected through `board.power_off()`
  and `power_on()`, which a real power-on does not
  (`chip::tests::an_s3_power_on_gives_the_usb_phy_back_to_usb_serial_jtag`).

The rest are on parts the runner does not use, or new ones a firmware can reach but no esp32tl
interface drives: the demo site and web (#365, #369, #370), S31 LEDC (#367), P4 I2S1 (#368), the
Xtensa JIT's RETW and an LX106 profile (#334, #337, #375), the LEDC tick skip and fades, PCNT and
MCPWM (#301, #381), AES CFB (#377), CPENABLE's reset value on Xtensa (#373), esp32sim's command
line's host controls (#378, all unset under the runner), the BMP280 and stackable board devices
(#372, #397, #382), the NAT behind a virtual station (#386, which the runner attaches none of),
S31 WAKEUP_ENABLE (#396) and the waveshare-ros-driver board (#390).

The reset-hint workaround stays: the C3's and the S31's `reboot` still make the reset-reason hint's
register anew (`esp32c3/src/soc.rs:156`, `esp32s31/src/soc.rs:683`), so the runner still writes it
back. The `[ble]` lines that end a run (`chip::BT_CONTROLLER_FAILURES`) are the same; their
citations moved. Every esp32sim line the current documentation cites was checked at `cecd69c`
and moved where it had.

Checked on the branch: the runner's 274 Rust tests, `make lint`, and the S3's, C3's and C6's
station tests in `tests/test_chips.py` on `firmware/softap`. The full suite, on every chip, and
`scripts/check-determinism.py` are CI's, on #374's pull request.

**Rejected:** `c99159a`, the merge of mikroverk/esp32sim#388 that #374 named, since #390 merged
after it changes no crate path the runner calls and the newest merge spares the next bump an
audit.

## esp32sim is pinned at the merge commit of the virtual SoftAP station

Status: superseded (#374)

`runner/Cargo.toml` takes all four esp32sim dependencies from
`357b0e542dfe97d4c62ec4a15c01c4969164448c`, the merge of mikroverk/esp32sim#362 on
2026-11-15. `v0.4.0` now exists: its annotated tag resolves to this same commit, not a later one.
The pin remains the merge SHA. It brings `VirtualSta`, `StationLink::attach_station`
(`esp-soc/src/wifi.rs:649-654`) and `SocBus::attach_wifi_station`
(`esp32/src/soc.rs:103-106`), for a virtual station joining the guest's own access point. Exposing
runner `--wifi-sta` and harness `wifi.station(...)` belongs to the next change.

The range `3bdb958..357b0e54` contains 31 non-merge commits, grouped here in full (merge commits
only join these branches):

- **NAT relay, mikroverk/esp32sim#350:** `c3ddf1f` adds the page's queue transport and
  `StationLink::set_nat` / `SocBus::attach_nat`; `41532e8` aborts replaced flows and hands their
  closes to the page; `cb3e52f` bounds old relay records at 256 KiB while retaining closes.
  `d57fccc` and `9fc28a7` update the evidence and experiment number. The runner attaches no NAT
  and calls neither new method. `attach_new(cfg, None, debug)` and relay-mode `net_step` keep
  their existing paths; the new queue transport is compiled but never instantiated here.
- **Nearby networks, mikroverk/esp32sim#352:** `917769d` exposes the page's nearby networks through
  `SocBus::wifi_nearby`; `b3593ff`, `0471468` and `4a4ed14` rerun/update its evidence.
  The classic wrapper calls `StationLink::set_beacons`, which the runner calls directly.
  Its filtering, replacement and return values are unchanged (`esp-soc/src/wifi.rs:691-701`).
- **Virtual station, mikroverk/esp32sim#362:** `2242462` adds the station, classic MAC receive
  flags, CLI option, tests and silicon receipt; `959eb93` counts relay frames lost after the
  station leaves and rejects multiple stations and `--net` with `--wifi-sta` in the upstream CLI.
  At this revision `StationLink::station_tx`, `next_rx`, `nothing_due` and `rx_meta` branch on
  the optional station and use their previous access-point paths when none is attached
  (`esp-soc/src/wifi.rs:705-724`, `esp-soc/src/wifi.rs:783-828`,
  `esp-soc/src/wifi.rs:767-770`, `esp-soc/src/wifi.rs:667-673`). The runner attaches none.
  `receive_relay_frame` also accepts a joined virtual station now; the existing AP path keeps
  its size and queue checks (`esp-soc/src/wifi.rs:866-873`). Its no-link error now says
  `Ethernet relay requires relay mode and a virtual AP or station`; the runner's configured AP
  does not take that error path. Capture was split into two helpers, preserving the old AP FCS
  removal; the runner attaches no capture tap. Reboot restarts an optional station and otherwise
  preserves the same AP, network and relay state.
  The classic MAC's `rx_ctrl` word 0 changes only when A1 matches the nonzero address slot 1,
  distinct from slot 0: then bit 29 alone marks the guest's SoftAP
  (`esp32/src/wifi.rs:230-245`). The runner's `--wifi` path sends frames to the guest station or
  broadcasts, not that SoftAP. Upstream's `docs/evidence/wifi-softap-rx-match` records silicon
  on an ESP32 revision 1.0 with ESP-IDF v5.5.4: all 3638 frames addressed to the SoftAP had bit
  29 alone. Station unicast's existing bits 28 and 29 remain, although silicon uses 28 alone;
  the receipt says libpp accepts both. These are upstream measurements, not new esp32tl runs.
- **S31 SHA and flash, mikroverk/esp32sim#359 and #360:** `a7869bf`, `f795351`, `8326939` add
  SHA DMA, its regression and shared AES/SHA tests; `67245f4` and `eb87662` implement/test USER+PE
  erase and no-WEL no-ops. The runner does not build the S31.
- **Mosaico and browser, mikroverk/esp32sim#363:** `9e43f53` adds S31 Wi-Fi validation;
  `155144a` adds board pull-downs and LEDC pads; `6cb4f5b` adds the motor, power switch and keys;
  `dba772b` makes BMM150 follow IMU motion; `b26ea2b` adds board firmware; `4c8d105` corrects
  output inversion and latched duty. `7ed8164` adds the compass demo; `7f691d8` adds browser S31
  support and IMU motion; `01f0d43` adds its web demo; `b4dad76` selects the flash size;
  `a157ff3`, `91d9158`, `4564e9a` and `4f94661` update chip/site documentation, attribution and
  browser flash sizing. Shared `BoardModel::pull_downs` defaults to zero and is consumed by the
  S31, not the classic adapter; the runner uses neither BMM150 nor IMU motion. None changes the
  runner's classic board callbacks.
- **Release prep, mikroverk/esp32sim#364:** `ff4450b` changes the workspace version to 0.4.0.
  It changes neither the edition (2021) nor a `rust-version` requirement. Rust 1.99.1 remains
  the runner's toolchain: the release build and all 165 Rust tests pass on it. Upstream evidence
  using 1.100.0 does not itself raise the minimum.

The classic `esp32/src/periph.rs` did not change between the pins. No runner implementation
change is needed.

Current citations were checked against the pinned source, including the unchanged UART, GPIO,
Bluetooth, PSRAM and scheduler paths. Shifted citations cover `esp32/src/soc.rs`, classic Wi-Fi,
`StationLink` and the `SocBus::can_defer` default. The implementation plan also had stale references
to reset, UART routing, the board deadline, `Machine::seconds`, `Stop::Halted`, `StationLink`, the CLI's
Wi-Fi attachment and the SPI callback (in `bus.rs`, not `spi.rs`); these are corrected. Historical
pin decisions and stage-0 hyperlinks retain the line numbers of their explicitly named revisions.

The whole Python suite passes on the pin: `make test` reports 2320 passed and one skipped
(the physical GNSS check, with `ESP32TL_REAL_GNSS_PORT` unset). Both Rust test profiles pass
all 165 tests; `make lint`, including Clippy with warnings denied, and `make docs-check` pass.
The Wi-Fi, Bluetooth (including PSRAM), UART, recording and replay assertions are unchanged.

**Rejected:** a release tag as the dependency revision, so the pin keeps the convention of the
previous merges; a later commit, which is outside this audit; adding the SoftAP harness API here,
which would mix a dependency update with a new feature; removing the IO_MUX workaround, since
upstream has not fixed its cause.

The line numbers in this decision are those of `357b0e5`. The pin moved again
[past the S3, C3 and C6 virtual station](#esp32sim-is-pinned-past-the-s3-c3-and-c6-virtual-station).

## esp32sim is pinned at the merge commit of the classic VHCI PSRAM fix

Status: superseded (15 November 2026)

`runner/Cargo.toml` took `esp32`, `esp-soc`, `esp-periph` and, as a dev-dependency, `emu-core`
from git at `3bdb9582a910974e4e025d274d6ec61e5c481be6`, the merge of mikroverk/esp32sim#353
(2026-11-13), with which the classic ESP32's `valid_packet_range` takes a packet in PSRAM that is
mapped and readable as well as one in internal DRAM (`esp32/src/ble.rs:45-48`, with
`psram_readable` at `esp32/src/psram.rs:75-89`). On it `bt_spp_initiator_psram`, ESP-IDF's
`bt_spp_initiator` with Bluedroid's buffers in PSRAM, pairs with an `SppPeer`, opens SPP and
streams at about 299 kbit/s, 423 packets from the host and 432 to it;
`tests/test_bt_spp_initiator.py` keeps it so. On the previous pin the same test failed with
`NeverHappened`, every packet refused, and was a strict `xfail`
([VHCI packets in PSRAM](#vhci-packets-in-psram-are-esp32sims-to-take)).

Between `c99fb28` and `3bdb958` come 117 commits. Most are on chips or parts the runner does not
build: the ESP32-S31 (mikroverk/esp32sim#354, #358) and RISC-V JIT (#356, whose
`Bus::fetch_ahead` in `emu-core` has a default that reads nothing ahead, which the classic chip
keeps), the ROM's UART download mode on the S3, C3, C6 and P4 (#345, #348), the C3's MAC reset and
the C6's 802.15.4 (#340, #342), the Cheap Yellow Display board (#339), the browser's Bluetooth
pages (#343, #351), and Clippy's lints (#357). These are on classic paths that every firmware, or
a part of esp32tl, goes through:

- mikroverk/esp32sim#345 moves `ClassicUart`'s queue of host bytes into the shared `Uart`
  (`Uart::host_input_queued` and `Uart::advance`, `esp-periph/src/uart.rs:59-104`), and
  `uart_pin_input` hands a byte to `ClassicUart::wire_input` (`esp32/src/periph.rs:948-958`),
  which drops what does not fit, as the chip does, unless host bytes are queued. The runner
  hands each byte to `Uart::host_input` (`esp-periph/src/uart.rs:50-58`), as before: it drops
  what does not fit and raises `UART_RXFIFO_OVF_INT_RAW`; its new autobaud line does nothing on
  the classic chip, whose `UartLayout` sets `autobaud_en: 0`. `RXFIFO_FULL` now falls when
  `Uart::read` drains the FIFO below its threshold, where `ClassicUart`'s FIFO read did it before.
  `SocBus::next_deadline` also counts the next queued host byte, and the runner queues none.
- mikroverk/esp32sim#343: the virtual controller's lines go through `BleLog::note`
  (`esp-soc/src/ble/log.rs`), which prints them on stderr with `[ble]` as before unless
  `keep()` was called, which only the browser build does. The messages the documentation quotes,
  `[ble] rejected invalid VHCI packet pointer, length or controller state` among them, are the
  same.
- mikroverk/esp32sim#355: `StationLink` holds up to eight access points and a capture tap
  (`esp-soc/src/wifi.rs:530-559`). The runner attaches one and no tap; with one access point
  `station_tx`, `next_rx`, `set_beacons`, `attach` and `surviving_reboot` do what they did, and
  the relay is the same.

The evidence that none of them changes what esp32tl relies on is the whole test suite, which
passes on the pin, and every esp32sim line the documentation cites, which is still there, moved at
most; the ones whose code changed, the classic UART's delivery and `StationLink`, are described
anew ([runner](../features/runner-technical.md#received-bytes)). That revision in
`runner/Cargo.toml` is the project's esp32sim pin.

**Rejected:** a commit before #353, as there is none with the fix, and a later one, since #353's
merge was upstream's head when the pin moved. Also rejected: delivering a peer's bytes through
`ClassicUart::wire_input` now that it drops what does not fit, because the shared `Uart`'s
`host_input` already does what the runner needs and puts no byte behind esp32sim's queue; the
runner's code stays as it was.

The line numbers in this decision are those of `3bdb958`. The pin moved again for the
[virtual SoftAP station](#esp32sim-is-pinned-at-the-merge-commit-of-the-virtual-softap-station).

## esp32sim is pinned at the merge commit of the Bluetooth Classic enable

Status: superseded (#180)

`runner/Cargo.toml` took `esp32`, `esp-soc`, `esp-periph` and, as a dev-dependency, `emu-core`
from git at `c99fb286c4378fcfa6d304b754d31e542ba3035a`, the merge of mikroverk/esp32sim#347
(2026-11-08, upstream issue mikroverk/esp32sim#346), with which `esp_bt_controller_enable` takes
the mode of the config given to `esp_bt_controller_init`, as ESP-IDF does, and no other
(`esp-soc/src/ble/vhci.rs:200-217` and `:259-273`), and says on stderr that esp32sim's own
controller is LE-only when the mode is 2. On it, ESP-IDF's `bt_spp_initiator`, unmodified and
built for BR/EDR alone, enables its controller in mode 2 and, with the `bt` fixture's controller in
the harness, finds an `SppPeer`, pairs with its PIN and streams to it;
`tests/test_bt_spp_initiator.py` keeps it so. On the previous pin the `Enable` hook took mode 1
and 3 only, and the same image stopped at `enable controller failed: ESP_ERR_INVALID_ARG` and sent
no packet, as the spike of 2026-11-08 saw.

Between `afcfba6` and `c99fb28` come 14 commits, which bring three changes besides #347:

- mikroverk/esp32sim#262: the Seeed Studio XIAO ESP32-C6 board model and its browser demo, in
  `esp32c6/`, `web/`, `wasm/` and `examples/`, and a `hex` field in the web console's messages
  (`esp-soc/src/machine.rs:359-364`). Not on a path esp32tl uses: the runner builds neither the C6
  crate nor the web console.
- mikroverk/esp32sim#318, with `--hostfwd` (mikroverk/esp32sim#278) on it: the user-mode NAT's
  host side behind a transport trait (`esp-soc/src/nat.rs`, `nat/transport.rs`,
  `nat/std_transport.rs`), DNS answered by a transport that resolves names itself and SNTP answered
  locally on request (`esp-soc/src/net.rs`), and a chip reset that aborts the NAT's flows
  (`StationLink::surviving_reboot`, `esp-soc/src/wifi.rs:549-553`). The runner builds against it
  unchanged: `StationLink::attach_new(cfg, None, debug)` has the same signature, and the runner
  gives it no NAT, so `abort_all` has nothing to abort. All of it is `VirtualNet`'s, the network
  esp32sim answers for itself, which the runner never feeds: in relay mode `net_step` returns at
  once (`:641-642`) and the station's frames go to the peer.
  `tests/test_wifi.py`, `tests/test_http_request.py` and `test_wifi_http` of the determinism job
  pass.
- mikroverk/esp32sim#344 (`0437f14`): the classic ROM's UART download mode, for esptool. Its SLC
  (`ClassicSlc`) serves the ROM's download boot alone, which a run that boots from flash never
  enters. Its autobaud counters count the bytes `ClassicUart::host_input` takes while
  `UART_AUTOBAUD_EN` is set, and stand in for `RXD_CNT`, `LOWPULSE` and `HIGHPULSE` then
  (`esp32/src/periph.rs:595-601`, `:648-649`); ESP-IDF's application driver does not set it, and
  the bytes from the peer do not go through that method (below). Three changes are on every firmware's UART path: `RXFIFO_FULL`
  falls when a read leaves the FIFO below its threshold (`Uart::lower_rx_full_when_drained`,
  `esp-periph/src/uart.rs:55-61`, with `irq_dirty` from the bus's FIFO read,
  `esp32/src/bus.rs:268-281`), a byte or halfword store to a TX FIFO no longer reads the RX FIFO
  first (`:298-301`), and `TX_DONE` can be cleared and rises with the next byte written. ESP-IDF's
  `uart_wait_tx_done` clears `TX_DONE` and then returns at once, since the transmitter reads as idle
  (`components/esp_driver_uart/src/uart.c:1464-1477` in v5.3.6); the GNSS, modem and PPP tests
  over UART1 pass. The fourth change is the one the previous pin's decision rejected `0437f14`
  for: `uart_pin_input` hands a byte to `ClassicUart::host_input` (`esp32/src/periph.rs:966-976`),
  which queues what does not fit the 128-byte FIFO and releases it at the baud rate. The runner now
  delivers each byte to each port itself, through the shared `Uart` that `ClassicUart` wraps, its
  public field `.0`: `Uart::host_input` (`esp-periph/src/uart.rs:43-50`), which the previous pin's
  `uart_pin_input` called, drops a byte that finds the FIFO full and raises
  `UART_RXFIFO_OVF_INT_RAW`, and has neither the queue nor the autobaud counting
  ([runner](../features/runner-technical.md#received-bytes)). A byte that finds the FIFO full is
  lost, counted and warned (`rxfifo_ovf`, [protocol 5.8](../protocol.md#58-warn-ext)), as on the
  chip, and ESP-IDF's driver gets the interrupt it turns into `UART_FIFO_OVF`, as on the previous
  pin.
  `on_the_emulator_a_byte_into_a_full_rx_fifo_is_lost_and_raises_the_overflow_interrupt` in
  `runner/src/session/tests.rs` keeps it so, on the real `esp32::Machine`: on the runner's code of
  the previous pin, which handed `uart_pin_input` every byte, and with `ClassicUart::host_input`, it
  fails on the two bytes in esp32sim's queue.

The runner's steps through a deep sleep (#173, merged after this decision was written) drive
esp32sim code that is the same at both pins: `esp32/src/sleep.rs`, `esp32/src/soc.rs`, `emu-core`,
and the `RtcSlow` divider of 1600; `Peripherals::tick` only adds the pacing of a UART's queue,
which stays empty. `examples/periodic_wake` measures the same on both pins: pulses 900.266 s
apart, a day ending 85 525 s into the run, 192 turns.

The evidence that none of them changes what else esp32tl relies on is the whole test suite, which
passes on the pin, and every esp32sim line the documentation cites, which is still there, moved at
most; the two whose code changed, `surviving_reboot` and the `Enable` hook, are described anew.
That revision in `runner/Cargo.toml` is the project's esp32sim pin.

**Rejected:** upstream's head at the time, `88895c9`, because the project needs nothing more of it
than #347, and the merge commit of the change the project needs is the smallest step that was
checked, as with the pins before. Also rejected: a pin without #344, since every revision with #347
has it: #347's branch was built on `0437f14`. Also rejected: asking esp32sim for a way to drop a
byte instead of queueing it, since one is public at the pin: the `Uart` inside `ClassicUart`. Also
rejected: `ClassicUart::host_input` for a port with room, and `UART_RXFIFO_OVF_INT_RAW` set by the
runner for a full one, because it leans on the runner never handing over a byte that does not fit,
copies esp32sim's bit, and counts the peer's bytes as autobaud edges, which the previous pin did
not.

The line numbers above are those of `c99fb28`. The pin moved for Bluedroid's buffers in PSRAM: see
[esp32sim is pinned at the merge commit of the classic VHCI PSRAM fix](#esp32sim-is-pinned-at-the-merge-commit-of-the-classic-vhci-psram-fix).

## esp32sim is pinned at the merge commit of the deep-sleep timer wake

Status: superseded (#34)

`runner/Cargo.toml` takes `esp32`, `esp-soc`, `esp-periph` and, as a dev-dependency, `emu-core`
from git at `afcfba65da0da30a35fb0a7c381854c62b92e338`, the merge of mikroverk/esp32sim#336, with
which a classic chip in deep sleep wakes on its RTC timer
([stage 0, gap 4](../stage0-findings.md#gaps)). On it, `tools/deepsleep` boots 12 times in a 60 s
run, every boot after the first with wake cause 4 (`ESP_SLEEP_WAKEUP_TIMER`) after a
`DEEPSLEEP_RESET`; on the previous pin it boots once. `tests/test_timer_wake.py` keeps it so: it
runs `firmware/timer_wake` through two sleeps, and fails with `NeverHappened` on the previous pin.

Besides #336, these changes beyond the previous pin are on the classic chip's paths that every
firmware, or a part of esp32tl, goes through:

- mikroverk/esp32sim#314: the timer-group interrupt lines ignore `INT_ENA`. #35 was to run the
  deep-sleep validation again on it.
- mikroverk/esp32sim#290: `Timer::step` of the timer groups (`esp-periph/src/timg.rs`) skips the
  prescaler division below the divisor, on the same timer path.
- mikroverk/esp32sim#315: a received Wi-Fi frame raises MAC cause bits 24, 5 and 2
  (`EVENT_RX` in `esp32/src/wifi.rs`), the interrupt every `eth_rx` reaches the station through.
- mikroverk/esp32sim#323: `CCOUNT` restarts at a CPU reset, so also at every wake from deep sleep.
- mikroverk/esp32sim#332: IO_MUX function 0 is GPIO on the 24 pads whose ESP-IDF header says so
  (`GPIO_AT_FUNCTION_0` in `esp32/src/periph.rs`).
- mikroverk/esp32sim#313: SPI1 starts with its reset command phase, `USR_COMMAND` and an 8-bit
  command (`SpiMem::new` in `esp-periph/src/spi_mem.rs`), which the classic chip's SPI model
  wraps.
- mikroverk/esp32sim#329, which brings #316 (a sleeping classic core tests its armed timer lines
  inline) and #321 (`QUOU`, `QUOS`, `REMU` and `REMS` compiled to native AArch64 code).

The evidence that none of them changes what esp32tl relies on is the whole test suite, which
passes on the pin unchanged, and every esp32sim line the documentation cites, which is still
there, moved at most. The production images of stage 0 are not in this repository and were not
run again. That revision in `runner/Cargo.toml` is the project's esp32sim pin.

**Rejected:** upstream's head at the time, `0437f14`, because it also carries
mikroverk/esp32sim#344 (the ROM's UART download mode), which changes what a byte on a UART's RX
pin does when the 128-byte receive FIFO is full: `ClassicUart::host_input` queues it and releases
it at the baud rate instead of dropping it. The runner counts such a byte as dropped and sends
`rxfifo_ovf` ([protocol, 5.8](../protocol.md#58-warn-ext)) before it hands it over, so on that
revision it would report a drop that did not happen, and a firmware that falls behind its UART
would not lose bytes as the chip does. The merge commit is the smallest step that was checked.
The pin moved for Bluetooth Classic, and the runner keeps a full FIFO's drops itself: see
[esp32sim is pinned at the merge commit of the Bluetooth Classic enable](#esp32sim-is-pinned-at-the-merge-commit-of-the-bluetooth-classic-enable).

## esp32sim is pinned at the merge commit of the chip-revision fix

Status: superseded (#35)

`runner/Cargo.toml` took the esp32sim crates from git at
`8c652151dd5a521249a785ca147f20a9f8eda68f`, the merge of mikroverk/esp32sim#322, with which
`hello_world` built for v3.0 boots after its power-on reset only. Upstream's head at the time was
rejected because it carried mikroverk/esp32sim#314 as well, which touches the timer path M9 depends
on. The pin moved for the deep-sleep timer wake: see
[esp32sim is pinned at the merge commit of the deep-sleep timer wake](#esp32sim-is-pinned-at-the-merge-commit-of-the-deep-sleep-timer-wake).

## The esp32sim command-line crate is not a dependency

Status: decided (#45)

The runner depends on `esp32` and `esp-soc` only, although #5 listed the `esp32sim` crate as well.
`src/cli.rs` has its own parser, with esp32sim's flag names and value formats (`--chip`,
`--flash-at`, `--max-seconds`, `--rom`, `--flash-mb`, `--psram-mb`), so that a run reads the
same in both. When this was decided, switching to `esp32sim --board socket:` once
mikroverk/esp32sim#325 landed was to be a rename. It landed in mikroverk/esp32sim#388 with a
protocol of its own, UART only, on the classic ESP32 only (#374,
[protocol §10](../protocol.md#10-relation-to-mikroverkesp32sim325)): switching to it would change
the peer, not a name, and the runner stays. At the pin `2601f2a` it has GPIO too and the S3 and
the C6 (mikroverk/esp32sim#418, #453), and is still a protocol of its own.

**Rejected:** depending on the `esp32sim` crate, because the runner uses nothing from it, it would
compile the P4 and S31 models too, which the runner does not run, and its argument parser exits on
flags it does not know, so the runner could not reuse it for `--board socket:` either. The runner
depends on the S3, C3 and C6 crates itself since
[one esp32sim chip per process](#the-runner-runs-one-esp32sim-chip-per-process-chosen-by---chip).

## Cargo runs in runner/, against a pinned toolchain

Status: decided (#45)

`runner/rust-toolchain.toml` pins Rust 1.99.1, the stable release the runner was first built
with. `rust-version = "1.95"` in `Cargo.toml` records the real minimum for a toolchain not from
rustup: esp-soc at the pin calls `AtomicUsize::try_update`, stable since 1.95. rustup reads the
toolchain file only from the directory cargo runs in, so the `Makefile` and the `cargo-fmt` hook
run cargo in `runner/`. `Cargo.lock` is committed and the Makefile's builds, tests and clippy pass
`--locked`.

**Rejected:** `cargo --manifest-path runner/Cargo.toml` from the root, because cargo then uses the
default toolchain (1.93 on the machine the crate was written on) and stops at
`requires rustc 1.95`.

## The dev profile is optimised, without fat LTO

Status: decided (#45)

`[profile.dev]` has `opt-level = 3` with overflow checks and debug assertions off, and no LTO;
`[profile.release]` copies upstream's (`lto = "fat"`, `codegen-units = 1`), because the emulator's
speed depends on it. `RUNNER_PROFILE=dev` is for local iteration: after a one-line change, a
release rebuild takes 10.8 s and a dev rebuild 0.26 s.

**Rejected:** an unoptimised `dev` profile, because an unoptimised emulator is too slow to boot an
image, and turning on overflow checks, because upstream builds and tests only in release, so its
code has never run with them.

## make test-runner follows RUNNER_PROFILE

Status: decided (#45)

`make test-runner` runs `cargo test --locked --profile $(RUNNER_PROFILE)`, the profile
`build-runner` uses. In release the test binary still goes through a fat-LTO link, 5.9 s when it
was measured: that costs a link, not a rebuild.

**Rejected:** cargo's default test profile, because it would build esp32sim a second time in
another profile.

## The runner looks for the ROM the way esp32sim does

Status: decided (#45)

Without `--rom`, `find_rom` in `runner/src/main.rs` tries `$ESP32SIM_ROM_DIR`, then
`~/.espressif/tools/esp-rom-elfs/*/`, newest release first, as esp32sim does, for runs by hand.
It does not prefer the pinned release `20241011` and does not read `$IDF_TOOLS_PATH`, unlike
`scripts/fetch-rom-elf`; that does not matter for the tests, because the `esp32sim` backend always
passes `--rom`
([harness.md](harness.md#the-runner-and-rom-paths-default-to-the-checkout-with-environment-overrides)).

## A Stop variant added upstream breaks the build

Status: decided (#45)

`stop_name` in `runner/src/main.rs` is an exhaustive `match` over esp-soc's `Stop`, which names
the variant in the runner's last stderr line,
`esp32tl-runner: stop: VARIANT at T s (W s wall, N resets)`.

**Rejected:** a catch-all arm, because a variant added upstream would then be reported under
another name.

## The socket board is postponed to M1

Status: superseded (#11)

`--console socket` and `--console both` were parsed but exited 2 until `--board socket:PATH`
existed, and the runner only reported a reset's cause on stderr. #11 brought the socket board:
see [The socket board records, and the run loop does the socket work](#the-socket-board-records-and-the-run-loop-does-the-socket-work).

## The socket board records, and the run loop does the socket work

Status: decided (#11)

`SocketBoard` in `runner/src/socket_board.rs` implements `uses_uart_pins`, `uart_tx` and
`gpio_output_at` only, and pushes what they report, with its bus cycle, into a log it shares with
`Session` (`Rc<RefCell<Recorder>>`). `Session` turns the log into messages between slices, where
it has the bus for `uart_cfg`, the drop warnings and the reset routes, and sends `reset` itself
on `Stop::SwReset`. `--console socket` and `both` need `--board`, and the parser says so.

**Rejected:** writing to the socket from the board callbacks, because they get no access to the
bus and would block the emulator in the middle of an instruction on a peer that does not read.

## A signal sets a flag, and the socket never blocks longer than 20 ms

Status: decided (#11)

With `--board`, `SIGTERM` and `SIGINT` go to signal-hook's `flag::register`, preceded by
`flag::register_conditional_shutdown`, so the first signal only sets an `AtomicBool` and a second
one exits at once with `128 + N`. The socket has a 20 ms read and write timeout (`POLL` in
`runner/src/transport.rs`), after which `SocketLink` looks at the flag and at `--peer-timeout`.
The handlers go in only after the connection, so a runner stuck connecting dies of a signal as
before.

**Rejected:** a flag-only handler around blocking reads, because with `SA_RESTART` a blocked read
resumes after the signal and the backend's `SIGKILL` comes 5 s later. Also rejected: a self-pipe
with `poll(2)`, because it needs `libc` or more of signal-hook for what a 20 ms timeout already
does.

## Writes go out at sync, at 64 KiB and after 20 wall milliseconds

Status: decided (#11)

`SocketLink` queues lines and writes them out at every `sync`, when 64 KiB are queued, and from
`Link::idle` between slices once the oldest queued line has waited 20 ms of wall time. A coalesced
`uart_tx` or `console` message is closed at the first slice boundary a character time after its
last byte. When the peer reads cannot change what it reads, since outside its turn it only reads,
so this costs no determinism.

**Rejected:** writing only at `sync` and when the buffer fills, the first version, because a run
with no turns (`quiet_until` and `latency` both `null`, as a GNSS replay has) then gave the peer
the console only at the end of the run, and `--console socket` keeps it off stdout.

## The last messages of a run ignore the signal and get two seconds

Status: decided (#11)

`Session::finish` calls `Link::closing` first: from then on a write no longer gives up on the
signal flag, and gives up on a peer that does not read after 2 s (`TEARDOWN`), under the 5 s after
which the backend sends `SIGKILL`. A write cut short keeps what it has not written, so the next
one goes on from there instead of sending part of the stream twice.

**Rejected:** letting the signal interrupt the last writes too, the first version, because after a
`SIGTERM` any write that had to wait, even 20 ms, was abandoned and the peer got no `stats`. Also
rejected: `--peer-timeout` as the limit, because its default of 60 s is past the backend's
`SIGKILL`.

## A slice is at most latency long while no event is unacknowledged

Status: superseded (#424)

Replaced by [the guest's first event ends its slice](#the-guests-first-event-ends-its-slice-not-the-latency-ahead-of-it),
which keeps this bound where the event cannot end the slice. The following records the earlier rule.

Besides the slice ends of protocol 6.1, `slice_end` caps a slice at `latency` while no event is
unacknowledged ([protocol §11](../protocol.md#11-changes-from-the-plan), item 15): an event in the
slice sets `B = t + latency`, and the callback that records it cannot stop `run`. It is slow with a
small `latency`: `hello_world` runs at about 30 wall seconds per emulated second with a `latency`
of 0, 0.3 with 1 µs and 0.1 without, on an M2 Pro.

**Rejected:** slices of up to a millisecond only, because a request sent mid slice with the guest
asleep in WFI would be seen only at the next millisecond, and an answer stamped `t + latency`
would reach the chip up to that late.

## A deep sleep runs in long steps of the RTC, to just short of its alarm

Status: decided (#74)

While the chip is in deep sleep, the runner moves esp32sim's bus on itself, with `Bus::tick` in
steps of up to 2^31 bus cycles (about 9 s), and stops two RTC slow ticks before the sleep timer's
alarm; esp32sim's own idle rounds then run the last ticks and wake the chip, as they would without
the skip. A tick of the bus ticks every peripheral, the RTC among them, so the RTC timer still
wakes the chip and the firmware's clock still counts the sleep. In a sleep the runner steps through,
neither the next emulated millisecond nor `latency` ends a slice: the digital domain is off, so the
only event is the wake, which ends `run` at its cycle, and no UART route can change. Turns, queued
inputs, paced bytes and the end of the run still end it. esp32sim's idle loop advances a sleeping
chip in rounds of 512 CPU cycles (`IDLE_CHUNK`), and the RTC timer's wake is no deadline its idle
skip stops at, so the sleep's cost was esp32sim's, not the run loop's slices: a day of
15-minute sleeps took 330 s of wall time on an M2 Pro, and takes 7 s with the skip, nearly all of it
in the 96 boots; a 15-minute sleep takes 2.4 µs.

The runner tells a deep sleep by what esp32sim's `enter_deep_sleep` asks of the RTC registers,
`SLEEP_EN` and `DG_WRAP_PD_EN` both set, and by what its `peripheral_event` then does to the cores,
which wait with no interrupt enabled. From the pin `b6d2b84` on it reads the flag
`enter_deep_sleep` sets, `RtcCntl::deep_sleep`, in place of the two bits. It reads the alarm from `SLP_TIMER0`/`SLP_TIMER1` and
`WAKEUP_ENA`, as esp32sim's `sleep_ticks_left` does, and converts slow ticks to bus cycles with
esp32sim's `RtcSlow` divider, 1600, which it reads from `esp32::periph::Peripherals::CLOCKS`. It
does not step through a sleep under `--realtime`, which paces the sleep to wall time, nor with the
RTC watchdog on, which counts through the sleep in esp32sim: a stage due in a step would fire at
the step's end, up to 9 s late, with its reset. On the classic chip a watchdog held by
`WDT_PAUSE_IN_SLP` counts nothing in the sleep from the pin `b6d2b84` on, so that sleep is stepped
through ([the pin](#esp32sim-is-pinned-past-the-classic-rtc-watchdogs-deep-sleep-model)). A sleep
that is not stepped through keeps an awake chip's slice ends, so that a signal still ends its slice
within a millisecond.
The wake comes in esp32sim's first round at or after the alarm's tick either way, but the rounds end
at other cycles after a skip: a wake can come up to one round, 512 CPU cycles, from where it would
without one, a few microseconds of emulated time.

**Rejected:** leaving the sleep to esp32sim's idle rounds, because a day of the board's time costs
minutes of wall time, where a test of a day of wakes is to take seconds (#74). Setting the bus's
cycle counter forward, as the run loop does with the supply off, because the RTC would not count the
sleep: the timer would never wake the chip, and the firmware's clock after the wake would lose the
sleep. Jumping to the alarm's exact cycle, because the phase between bus cycles and slow ticks is in
esp32sim's clock tree, which the runner cannot read; two ticks short of it, esp32sim's own rounds
wake the chip at its tick. Asking esp32sim to skip a deep sleep in its idle loop, the place for it
in the end, because the runner can do it with what esp32sim exposes, and an upstream change waits
until it is shown to be needed there.

## The runner reads the socket only in the peer's turn

Status: decided (#53)

The runner reads the socket only between its `sync` and the peer's `wait`, and the peer writes
only then; every turn ends with exactly one `wait`
([protocol §11](../protocol.md#11-changes-from-the-plan), item 1).

**Rejected:** the plan's rule, which let data acknowledge an event and did not say when the runner
reads, because applying whatever had arrived by wall time would let a fast and a slow peer move
the block point, and with it the slice ends and `uart_cfg` times: the two would see different
runs.

## sync is sent only at the block point, and lateness is measured against it

Status: decided (#53)

The runner sends `sync` once per block point `B`, with `t = B`, and rule 2 measures a late `t`
against that `t` (protocol §11, items 2 and 3). The runner stops up to one CPU cycle after `B` at
every clock below 240 MHz, ESP-IDF's default 160 MHz included
([protocol §6.1](../protocol.md#61-how-the-runner-meets-the-block-point)).

**Rejected:** the plan's `sync` at every `advance_to`, at most once per emulated millisecond,
because a `sync` that hands over no turn gives the peer nothing to act on. Also rejected:
measuring lateness against where the runner stopped, because an answer at exactly
`t_req + latency` would then be late at those clocks.

## The run loop works in slices instead of BoardModel::next_deadline

Status: decided (#53)

The runner calls `Machine::run` in slices bounded by `max_cycles` and does the work that needs the
bus between them: `uart_cfg`, the drop warnings, delivering paced bytes and `adc`. `run` cuts its
last round at the ceiling (`esp-soc/src/machine.rs:691` at `8c65215`). `SocketBoard`'s callbacks
only record events (protocol §11, item 10).
Since #423 `SocketBoard` does name a `next_deadline`, one that never comes, which lets the C3 and the C6
skip idle time and stops nothing ("The harness's board names a deadline that never comes").

**Rejected:** `BoardModel::next_deadline`, as plan 4.2 had it, because `BoardModel` callbacks get
no access to the bus, and its reason (an idle guest would "jump to the next timer" past `B`) does
not hold at the pin: the idle skip is capped at 512 cycles. Also rejected:
`Machine::run_until_cycle`, which stops exactly but schedules core 0 only, while the classic chip
has two cores.

## The harness's hello names the pins to watch

Status: decided (#53)

The harness's `hello` carries `watch`, the pins whose events it wants (protocol §11, item 7).

**Rejected:** reporting every pin, because `uart_tx` fires for UART0 too, so every console byte and
every LED toggle would be an event the peer must acknowledge within `latency`.

## SIGTERM ends a run with stats and exit 0, and the esp32sim backend sends it

Status: decided (#53)

`SIGTERM` or `SIGINT` ends the slice in progress, sends the pending events and warnings and
`stats` with `end: signal`, and exits 0. The backend's `board` teardown, before the `dut` is torn
down, sends `SIGTERM`, reads the socket to end of file within a wall-time limit, waits, and sends
`SIGKILL` only after 5 s ([protocol §9](../protocol.md#9-ending-a-run)). The runner does this with
`--board` since #11, and the backend starts it with `--board` since #12.

**Rejected:** a fixed turn cadence so that `stop` always arrives soon, because tests usually end
between turns, when `console.expect` matches. Also rejected: leaving the end to pytest-embedded's
teardown, because it calls `terminate()` and `kill()` back to back
(`pytest_embedded/plugin.py:505-506` in 2.9.3) and does not know the runner process.

## Merged warnings go out only when another message is due

Status: decided (#53)

Consecutive drops of one kind on one pin and port merge into one `warn`, which goes out when any
other message is due, with no time limit. `stats` is a message too, so the last warnings still go
out before every end that sends it
([protocol §5.8](../protocol.md#58-warn-ext)).

**Rejected:** flushing at every slice end, because each paced byte ends a slice, so a frame
overflowing the RX FIFO gave one warning per byte. Also rejected: a one-millisecond window,
because it still merged nothing at 9600 baud, where a character takes 1.04 ms.

## Received bytes are paced at the uart_rx message's baud

Status: decided (#53)

Bytes of a `uart_rx` enter the RX FIFO one character time (10 bit times, 8N1) apart at the
message's `baud`, the peer's line rate (protocol §11, item 6).

**Rejected:** pacing at the route's baud, as the plan and mikroverk/esp32sim#325 have it, because
the route's baud may be unset, and a mismatch should reach the UART as the frame error it is.

## GPIO input, release and ADC are postponed to M3

Status: superseded (#23)

Until #23 the runner answered `gpio_in`, `release` and `adc` with a protocol error naming the
message (exit code 3), and sent no `gpio_out`. #23 brought GPIO and the future-input queue: see
[GPIO inputs reach the chip through the board, at the slice boundary](#gpio-inputs-reach-the-chip-through-the-board-at-the-slice-boundary).
ADC: see [adc waits for an example with an analog pin](#adc-waits-for-an-example-with-an-analog-pin).

## GPIO inputs reach the chip through the board, at the slice boundary

Status: decided (#23)

`gpio_in` and `release` go into the runner's input queue with `uart_rx`. When one comes due, the
run loop hands its levels to `SocketBoard` (`Recorder::drive`, `Recorder::release`) and has the
chip take them at once through `take_edges` and `released_inputs`, with `SocBus::gpio_set_input`
and `gpio_release_input`, as the bus's `deliver_board_inputs` would
([protocol 5.11](../protocol.md#511-gpio_in-and-release-m3), item 16 of §11).

**Rejected:** leaving them to the bus's next tick, because that tick comes after the next round
of instructions: a level would raise its interrupt up to a quantum after its time, or an idle
chunk with the guest asleep in `waiti`. Also rejected: applying them with
`SocBus::gpio_set_input` without the board, because the plan and mikroverk/esp32sim#325 put GPIO
input through the `BoardModel` trait, and a board that holds the levels can give them back through
`input_levels` when a reset attaches it again.

## After a reset, gpio_out reads the pads from GPIO_ENABLE and GPIO_OUT

Status: decided (#23)

A chip reset calls no hook, so the runner reports the watched pins itself
([protocol 5.5](../protocol.md#55-reset)): `enabled` and `output` are `GPIO_ENABLE` and
`GPIO_OUT` read from the bus (`Guest::gpio_drive`), and `changes` holds every watched pin whose
pad level differs from the one the peer last saw in `changes` (`Recorder::levels_reported`),
taking a pad as driven high where both words have its bit. That is the pad's state right after
`reboot()` at the pin, which leaves both words 0 and IO_MUX at function 0: a GPIO with its output
disabled on the pads whose function 0 is GPIO, a function through which esp32sim drives no pad on
the others; `on_the_emulator_no_pad_is_driven_after_a_chip_reset` checks it.

**Rejected:** comparing the new state with the last report's `enabled` and `output`, because
`changes` are pad levels and the two words are not: a pad UART TX drove high, with `GPIO_OUT` at
0, would never be reported low. Also rejected: the pad state itself, which esp32sim keeps private
(`ClassicGpio::driven`), because getting it means a change upstream that nothing needs at the
pin, where it would give the same answer; protocol §11, item 17 records what would change that.

## input_on_output looks at GPIO_ENABLE only

Status: decided (#23)

The runner warns `input_on_output` for a `gpio_in` level on a pin whose bit is set in
`GPIO_ENABLE` when the level comes due, one warning per pin and message
([protocol 5.8](../protocol.md#58-warn-ext)). A pad a peripheral drives with its own output
enable, or an IO_MUX function, gives no warning: which pads those drive is in esp32sim's private
`ClassicGpio::driven`.

**Rejected:** the union of `ClassicGpio::output_pins` over every output signal, which is public,
because for an IO_MUX function it ignores the output enable and would warn about pads the guest
only reads.

## adc waits for an example with an analog pin

Status: postponed (#23)

No example needs an analog pin yet, so #23 left `adc` out. The runner answers it with the
protocol error `adc is not implemented yet` (exit code 3) until it comes back as an issue of its
own, when an example needs one ([protocol §5](../protocol.md#5-messages)).

## The SD card is a model of SPI mode in the runner, not esp32sim's card

Status: decided (#32)

The card of `--sd-rw` is `runner/src/sd_card.rs`: an SD memory card in SPI mode, answering each
SPI transaction byte for byte in the board's `spi_transfer_pins`, whose `SpiPins` gives the routes
and the CS mask, so no esp32sim change is needed (plan M7). It takes only the image store from
esp32sim (`esp_periph::sdmmc::FileStore`, write-through), and copies the identity of esp32sim's own
card (CID `ES`/`SIMSD`, the serial from the size), so the two read as the same card. Validated on
ESP-IDF's unmodified `sdspi` example, whose 512-byte blocks go through the classic SPI DMA path:
esp32sim models that path, so there is nothing to file upstream about `SDSPI_DEFAULT_DMA`.

**Rejected:** driving esp32sim's `esp_periph::sdmmc::SdCard` through `SdDevice`, because it is a
card on the SD bus: in SPI mode there is no RCA, CMD2, CMD3 or CMD7, CMD9 and CMD10 send data
blocks, and its ACMD41 stays busy for the empty voltage window SPI hosts send. Also rejected:
answering the card on the socket, because every byte of a transaction is answered within it, and
the peer is a turn away; and asking upstream for an SPI mode first, because the runner shows it
works without one.

## The SD card answers at once and has no CMD6

Status: decided (#32), busy time by fault rules (#107)

Without a fault rule from the peer, the card is never busy after a write, an erase or CMD12, and
sends a data block one byte after its R1, unless a power cut left the block unreadable
([below](#a-power-cut-in-a-delayed-write-leaves-what-the-rule-says)); the image is a seek and a read
or write per block.
Without class 10 in its CSD, ESP-IDF does not send CMD6 and stays at the default 20 MHz, which
`sdspi` asks for anyway. The tests of interest are the firmware's file handling, not the card's
timing; a test that is about timing gives the card a delay
([below](#sd-faults-are-the-peers-rules-applied-by-the-card-on-the-buss-clock)).

**Postponed:** a busy time of the card's own on every write (esp32sim's card has `prg_ns` for it),
CMD6 and high speed, CMD23, and locking and write protection: each when a firmware needs it.

## SD faults are the peer's rules, applied by the card on the bus's clock

Status: decided (#107), a block lost with the power added (#445)

The peer gives the card rules as inputs, `sd_fault` and `sd_clear`, and the card applies them within
each transaction, as it answers everything else; what a rule did comes back as `sd_op`, which is not
an event ([protocol 5.20](../protocol.md#520-sd_fault-sd_clear-sd_op-and-sd_lost-ext-107-445)). A
rule names an operation (a block read, a block written, an erase), an error or a delay, its blocks
and a count. A delay is on the bus's clock: the card learns the bus cycle from
`BoardModel::advance_to`, or on the C3 from `uart_rx`
([above](#the-board-takes-its-clock-from-uart_rx-as-well-as-advance_to)), holds a read's data block
back with 0xff and stays busy with 0x00 after a write or an erase, and a firmware polling it sees
time pass between its transactions, so its own timeouts fire as on a slow card. No esp32sim change
was needed: the callbacks exist, and `bus.cycles` moves only in a tick. A delayed write or erase is
in the image when it starts; the busy is time only, unless the card loses its power in it
([below](#a-power-cut-in-a-delayed-write-leaves-what-the-rule-says)). Of the rules an operation
matches, the one given last applies, so a one-shot rule can be put on top of a lasting one. Rules
stay through a power cut, a chip reset and a change of card (#106), since they are the test's and
not the card's state: a rule lasts until it is spent or cleared, and needs no message to say a card
went. A delayed read and a busy time end with the power and with the card. The runner does not hold
a rule's blocks against a card's size, since cards of other sizes may follow; the harness checks
them at the call.

An injected read error waits 1 ms on that same clock. ESP-IDF's `sdspi` checks only for a
start token in the eight bytes clocked with the command and the two after a block's CRC.
The card sees one bus time for every byte in a transfer. A positive access time therefore
keeps the ECC token out of the transfer that starts the block, even when that transfer also
contains the previous block's data and CRC. The driver sees it later in `poll_data_token`.
We chose 1 ms to match the card's CSD (TAAC). We have no hardware measurement of ECC timing.
Sending it immediately made the driver miss it and poll for a second. Image errors and reads
past the end keep their timing because they occur without a fault rule. A read delay longer
than the driver's timeout already exercises that path.

**Rejected:** rules that go with the card, as a bad block does: the harness would have to learn of
that to keep `active` true to the runner, and a test that swaps a failing card clears the rule in
one line.

**Rejected:** a schedule of faults on the command line, because a test gives a fault after the
firmware has initialised the card, at an instant it learns only while the run goes; answering
the card's bytes from the peer, a turn away, for the reason the card is in the runner at all
([above](#the-sd-card-is-a-model-of-spi-mode-in-the-runner-not-esp32sims-card)); a cycle passed
to `spi_transfer_pins` upstream, because `advance_to` already gives it; host sleeps or the wall
clock for delays, because the run would no longer repeat; writing a delayed block only once the
busy is over, because a real card programs the block during the busy, and a firmware that gives
up first would then see a write that never landed; and the first rule given winning, because a
lasting delay would then hide every later one-shot rule.

**Postponed:** an erase that fails, and programming errors reported later in CMD13's status, which
ESP-IDF does not read after a write in SPI mode; faults of the initialisation and register
commands (CMD0 to ACMD41, CMD9, CMD10), which fail the mount, not the file handling. A block
programmed in part, as a card that loses power would leave it, was postponed here too, and came with
#445 as far as a host can tell such blocks apart
([below](#a-power-cut-in-a-delayed-write-leaves-what-the-rule-says)).

## A power cut in a delayed write leaves what the rule says

Status: decided (#445)

A card that loses its power while it programs a block may hold the old block, hold the new one, or
fail to read it, and a store written to survive that can be tested only if each of them happens. So a
rule that delays a write may have a `power_loss`, `old` or `unreadable`
([protocol 5.20](../protocol.md#520-sd_fault-sd_clear-sd_op-and-sd_lost-ext-107-445)), and a cut of the
supply or a removal of the card before the delay is over leaves that; without it the new block stays.
The outcome is the test's, given with the rule: the test knows which case it is about, before the write
comes. The block is still in the image from the start of the busy time, for the reason above, and the
runner keeps the old 512 bytes beside the busy time and puts them back at the cut. What happened goes to
the peer as `sd_lost` and not as an `sd_op` that waits for the end of the delay, so a hit still
comes when the write starts, which is what a test cuts the power on.

An unreadable block answers the same error token as an injected read error, until the guest writes the
block or erases it, which programs it too. It is the card's state, not a rule: it has no count and no
`clear`, it stays with the card, and a card with another image does not have it. The runner knows
the card by its image's name, and the image file, which has no place for it, holds the new block.

**Rejected:** an outcome chosen at random, because a run must repeat; a block half old and half new,
because a card checks each block with an error correction code and reports one it cannot correct,
so a host sees the old block, the new one or an error; `power_loss` for an erase, which
may cover gigabytes whose old content the runner would have to keep, and for a read, which changes
nothing; and a loss at a reset of the chip alone, through which the card keeps its power, or at the end
of the run, which is the test's end and not the board's.

**Postponed:** damage to blocks other than the one being written, as a card that loses its power while it
moves data of its own may do.

## The SD card's fault messages keep protocol version 1

Status: decided (#107)

`sd_fault`, `sd_clear` and `sd_op` were new message types on version 1, and `sd_lost` and the
`power_loss` of `sd_fault` (#445) came to version 2 in the same way. Harness and runner come from
one checkout and nothing else speaks the protocol yet, so there is no older peer to keep working
or to tell apart. A stale runner build fails the first rule with `unknown type "sd_fault"`, and
`make setup` fixes it.

**Rejected:** version 2, because a version tells apart peers that ship apart, and none do; and a
flag to gate the messages, for the same reason.

## The SD card slot changes its card between transactions, and a new card starts unpowered

Status: decided (#106)

`--sd-spi` is a slot (`runner/src/sd_card.rs`, `Slot`), empty unless `--sd-rw` puts a card in it,
and the peer's `sd_card` empties and fills it at a slice boundary
([protocol 5.19](../protocol.md#519-sd_card-and-sd_card_ack-ext-106)). A transaction is answered
whole in `spi_transfer_pins`, so a change never falls inside one. Taking the card out drops it,
with what it had not finished, and closes its image; every block it accepted is in the image
already, since it writes through, and stays there unless a rule says that it goes with the power
([above](#a-power-cut-in-a-delayed-write-leaves-what-the-rule-says)). A card put in is a new
`SdCard`, in SD mode until CMD0, so the firmware must initialise it as after a power-on. The board
on the pins is the runner's, so no esp32sim change is needed: there is no hook upstream lacks.

**Rejected:** writing the block on its way, or the rest of a multiple block write, when the card
comes out, because a firmware's handling of a pulled card is what the test is about; keeping the
removed card's protocol state for the next one, because a real card loses it with its power;
making `sd_card_ack` an event with a `seq`, because nothing answers it and, with a `latency` set,
it would cost a turn; and ending the run with a protocol error for an image the runner cannot
open, because that is not the peer breaking the protocol: the acknowledgement carries the error,
and the harness fails the run with it.

## Under --realtime the runner waits at each block point until wall time reaches it

Status: decided (#27)

`--realtime` sets `machine.rt.enabled`, as esp32sim's flag of the same name does, and the runner
also waits, before each `sync`, until its own wall clock reaches the block point `B`, on the
socket with the time left as the timeout ([protocol 12.2](../protocol.md#122-the-runner-waits-for-wall-time-at-the-block-point)).
The harness can then hand the device's bytes over at the turn whose time they arrived by, and a
byte is stamped within the emulated millisecond after it arrived.

**Rejected:** esp32sim's pacing alone, because it lets the guest reach `B` up to about 2.3 ms
before wall time does, and the device's bytes up to `B` would be stamped at the next turn, up to
3.3 ms late. Also rejected: pacing in the runner alone, without `machine.rt.enabled`, because
`--realtime` would then mean something other than esp32sim's flag, which the runner's flags copy
(meant, when decided, to make a switch to `esp32sim --board socket:` a rename, which
mikroverk/esp32sim#388's protocol of its own no longer allows); waiting after the peer's turn instead of
before `sync`, because the harness would then take its turn before the bytes up to `B` had
arrived; and a sleep, because the socket wait sees a peer that has gone, in the same 20 ms steps
in which it sees a signal.

## The runner starts its wall clock with esp32sim's pacing, and then follows esp32sim's resyncs

Status: decided (#27)

The runner turns on `machine.rt.enabled` at the first slice boundary at or after 2¹⁶ bus cycles,
just before it calls `run` again, and anchors its wall clock there, emulated time 0 being now, as
esp32sim's first check, in the first round of that `run`, anchors its own
([protocol 12.2](../protocol.md#122-the-runner-waits-for-wall-time-at-the-block-point)). It moves
its anchor only when `rt.resyncs` grows, to the slice boundary where it sees that. The wall time a
held turn takes is therefore caught up by running the guest flat out when it is under 500 ms, and
skipped past that, as esp32sim does with its own anchor, which is private
(`Realtime::wall_start`). `stats` reports the skips as `rt_resyncs`.

**Rejected:** turning pacing on at power-on and anchoring the runner's clock where the guest's first
instruction runs, the first version of this design, because esp32sim anchors only at its first
check, 2¹⁶ bus cycles in, and does not count that as a resync: a turn the test held in between
would set the two anchors apart by its whole length for the rest of the run, and the runner would
take the guest for behind and stop waiting at the block points.

Also rejected: moving the anchor after every turn, because each turn of a `real` source costs
harness time every emulated millisecond, and leaving it out of the clock would run the guest slower
than wall time: a 0.3 ms turn per millisecond runs it at 0.77 times real time, behind a device that
does not slow down. Also rejected: catching up every held turn whatever its length, because a test
stopped in a debugger for minutes would then race the guest through those minutes, every stamp
squeezed together; and a threshold of the runner's own, because two pacers with different
thresholds would disagree on where wall time stands.

## The network behind the access point is the peer's, over the link

Status: decided (#31)

With `--wifi` the runner attaches esp32sim's virtual access point (`StationLink::attach_new` with
no NAT) and puts the station's link in Ethernet relay mode (`SocBus::set_ethernet_relay`): the
station's frames go to the peer as `eth_tx`, and the peer's `eth_rx` frames come back to the
station. The network is the harness's, on the test's clock, as behind the modem
([harness decisions](harness.md#the-network-the-device-reaches-is-simulated-in-the-harness-in-emulated-time)),
so the runner takes no `--net`. Both hooks are public in esp32sim at the pin, so no esp32sim change
is needed (plan M7 named `attach_wifi` and `StationLink`; the relay sits in the same type).

**Rejected:** esp32sim's own network with `--net nat`, for the reasons #64 rejected NAT for the
modem: wall time, runs that do not repeat, and the device's traffic in the host's network instead
of in front of the test. Also rejected: esp32sim's own network without NAT, which gives DHCP, DNS
and NTP but refuses every TCP connection, and would be a second network, with other addresses and
services, than the one behind the modem.

## Ethernet frames are stamped at the slice boundary they are taken at

Status: decided (#31)

esp32sim's relay hands over the station's frames without the time it sent them
(`StationLink::take_relay_frames`), so `eth_tx` carries the cycle of the slice boundary the runner
takes them at, as `uart_cfg` and the drop warnings do: at most one emulated millisecond late, or
`latency` while no event is unacknowledged. The answer is then on time at `t + latency` like any
other. The peer's frames go to the link's queue of 64 when they come due, and those it has no room
for wait in the runner for the next boundary, in order: none is lost to a full queue.

**Rejected:** asking upstream for timestamps on relayed frames, because a millisecond is below
anything the station's TCP/IP stack times, and nothing yet needs them closer.

## The access point that goes off the air deauthenticates the station first

Status: decided (#31)

`wifi_ap` with `on: false` makes the access point send a station that has authenticated or
associated a deauthentication, reason 3 ("leaving"), stop beaconing, and leave once the frame is
off its queue. At the pin esp32sim's station does not notice beacons that stop coming: with the
access point simply detached, ESP-IDF's `http_request` kept its connection state for 60 emulated
seconds, and only its TCP connects failed, with `errno=113`. An access point that shuts down
deauthenticates its stations, so the station learns of it as from a real one. `on: true` attaches
a fresh access point from the same `--wifi`, as at power-on, but only once the old one has left:
attached at once, it would take the deauthentication off its queue before the station had it.

**Postponed:** an access point that goes out of range without a word, which needs the station to
time out on missing beacons in esp32sim; it comes when a firmware's test needs it and the emulator
can do it.

## The Wi-Fi messages keep the link protocol at version 1

Status: decided (#31)

`eth_tx`, `eth_rx` and `wifi_ap` pass only in a run started with `--wifi`, which only a harness
that speaks them gives the runner, and `stats.wifi` is a field an older peer ignores
([protocol §2](../protocol.md#2-framing)). No message of version 1 changes its meaning, so the
version stays, as it did when `gpio_out` came with M3.

**Rejected:** version 2, which every peer and the recording header's tools would have had to follow
for messages none of them can receive.

## A power-on reset is reboot() with SRAM and RTC memory zeroed, in the same machine

Status: decided (#105)

esp32sim has no call for a power-on reset: `reboot()` resets the cores, the digital peripherals
and PSRAM and keeps SRAM, the RTC memories and the RTC registers, as a reset with power does. For
`chip_reset` and `power` on, the runner calls `reboot()`, then writes zeros over DRAM, IRAM, the
cache's RAM and both RTC memories through `SocBus::load_bytes`, which moves on the page versions
that esp32sim's decoded-block cache checks, loads the ROM's ELF again for the data its reset
handler expects in DRAM, and puts in a new chip's RTC registers, which say `POWERON_RESET` and
start the RTC timer at 0. The machine, its flash, its bus cycle counter and its board stay, so the
run's time goes on and the guest's flash writes are kept (protocol 5.17).

**Rejected:** building a new `Machine` from the `--flash-at` files, because the flash the guest
wrote would have to be carried over, the bus cycle counter set forward on a machine whose
peripherals start at 0, and every part of `setup` run again inside the session; writing the zeros
into `SocBus`'s vectors directly, because blocks decoded from the old contents would stay valid;
`request_reset(1)` alone, which reports `POWERON_RESET` and keeps every memory; and asking
esp32sim for a power-on reset first, because the runner can do it with what esp32sim exposes, and
an upstream change waits until it is shown to be needed there.

## With the supply off the run loop idles the guest and still takes the turns

Status: decided (#105)

While the peer has the board's supply off, the runner moves the bus cycle counter from slice to
slice without running the guest, and keeps taking the peer's turns and applying its inputs at
their times. Without the guest, a slice is not cut at the next emulated millisecond: it takes no
wall time, so an hour without power is a few slices. The chip reports no route and drives no pad,
whatever its registers hold; bytes and frames for it are dropped and counted.

**Rejected:** stopping the run loop until the supply comes back, because the peer's turns, and
with them the test's waits and the models' times, would stop with it.

## The flash reaches the harness through a file, not the socket

Status: decided (#131)

The runner writes the whole flash to the file of `--flash-out`, on the peer's `flash_dump` in a turn
and on its own at the end of a run, and the harness reads the file
([protocol 5.21](../protocol.md#521-flash_dump-and-flash_dump_ack-ext-131)). `--flash-at` and the SD
card's image already assume a path both sides can read. The file is written through a rename, and
before `stats`. The flash is read whole on every turn that asks, since a read of a 4 MiB file on a
held board costs no emulated time, and a test does it a few times.

**Rejected:** base64 chunks on the socket, because that is a second mechanism beside the file the
end of a run needs: after `stats` the socket carries nothing more, and a guest that kept writing
after the last turn would be out of reach. A partition's offset and size in `flash_dump`, because the
harness has the table and the whole flash is one more `read_bytes` away.

**Rejected:** writing the file only when a test asks, by a flag the test sets before power-on, because
a test finds out after a failure what it wanted to read, and the cost is one 4 MiB write per run.

## flash_dump keeps protocol version 1

Status: decided (#131)

`flash_dump` and `flash_dump_ack` add no version, as the SD card's messages did not: the runner sends
the answer only to a peer that asked, and the two sides come from one checkout. The message has no `t`
because it goes into no queue: the runner answers it where it reads it, in the turn.

## board.flash() exchanges on the link's thread, in the turn

Status: decided (#131)

`HeldClock` makes the exchange: `turn` returns `FlashDump` to the link, which sends it and reads the
answer as any other message, then calls `dumped` to hold the turn on (`answered` since #278,
which answers `flash_write` the same way). Only the link's thread touches
the socket, and `BoardLink.run`'s one loop of reading and answering stays one loop.

**Rejected:** the test's thread writing on the socket while the link is held, because the link would
have to give up its reader for the time of an answer, and a read of a `flash_dump_ack` would race the
link's next `readline`.

## The station's frames keep the 4 bytes esp32sim leaves, and nothing goes upstream yet

Status: postponed (#143)

Every frame the station sends reaches the harness with libpp's guard word after it ([protocol
5.15](../protocol.md#515-eth_tx-and-eth_rx-ext-m7)): libpp counts 4 bytes more than the frame in its
transmit descriptor's length, taken to be its FCS, and a CCMP MIC too, while esp32sim takes that
length for the frame and cuts only the MIC. esp32sim's cut is short by those 4 bytes, and esp32sim,
which reads the descriptor, is the place to correct it. Nothing in the harness needs that now:
`Ethernet.receive` leaves the 4 bytes out and takes a frame without them alike, and a full-size
datagram fits the relay's 1518 bytes with them. What was measured covers one ESP-IDF version, the
classic ESP32, and no capture from a real board. The question goes to mikroverk/esp32sim when
something needs the station's frames to be exact, with what was measured: a 24-byte null data frame
has a descriptor length of 28, and a protected data frame one 12 bytes over its frame. Protocol 5.15
says how to measure it again. The pin then moves.

**Rejected:** cutting 4 bytes off every `eth_tx` in the runner, because the runner would hold the
arithmetic of one ESP-IDF version's libpp, and a firmware whose libpp counts its length otherwise
would lose 4 bytes of every frame without a sign. It would gain nothing: the harness takes frames
with the 4 bytes and without them alike. And the runner would no longer hand over what esp32sim
gives, which hides the very behaviour that is to go upstream.

## The guest's HCI goes over the board socket, on the board's clock

Status: decided (#34)

With `--bt`, the runner puts a controller of its own, `hci::Forwarder`, in esp32sim's VHCI session
in place of esp32sim's virtual BLE controller, and forwards every H4 packet of the guest's host to
the peer as `hci_tx`, stamped with the bus cycle the host sent it at; the peer's `hci_rx` reaches
the host as any input does, at its `t`
([protocol 5.22](../protocol.md#522-hci_tx-and-hci_rx-ext-34)). The guest's controller is then the
harness's, on the board's clock, on the same air as the Bluetooth peers, which are Bumble devices on
that clock already
([decision](harness.md#the-bluetooth-peer-runs-bumble-in-the-harness-on-the-boards-clock)). The
hooks need nothing new of esp32sim: `Session::new` and the `HciController` trait are public at the
pin. A spike on 2026-11-08 ran ESP-IDF v5.3.6's `bt_spp_initiator`, unmodified, through inquiry,
SDP, legacy pairing and an SPP channel against `SppPeer` this way, with esp32sim's `Enable` hook
taking mode 2 (mikroverk/esp32sim#347), and two runs exchanged the same packets byte for byte.

**Rejected:** an HCI transport in esp32sim to an external controller (a `--hci tcp:HOST:PORT`),
because what would sit at its other end, Root Canal or a real controller, keeps its own time in
wall time, so a run would not repeat and a test could not hold the controller while it is not
waiting; the peer the controller talks to is Bumble on the board's clock already. Also rejected: a
second socket between the runner and the harness for the HCI, because it would need an ordering of
its own against the board socket's turns, where one socket has the order of its lines.

## The Bluetooth messages keep the link protocol at version 1

Status: decided (#34)

`hci_tx` and `hci_rx` pass only in a run started with `--bt`, which only a harness that speaks them
gives the runner, as the Wi-Fi messages pass only with `--wifi`
([decision](#the-wi-fi-messages-keep-the-link-protocol-at-version-1)). No message of version 1
changes its meaning, and there is no peer of another checkout to keep apart.

**Rejected:** version 2, for the same reason as with the Wi-Fi messages.

## VHCI packets in PSRAM are esp32sim's to take

Status: decided (#188)

A Bluedroid built with `CONFIG_BT_ALLOCATION_FROM_SPIRAM_FIRST` sends its HCI packets from PSRAM,
and at the pin `c99fb28` esp32sim's `Send` hook refuses any packet outside internal DRAM on the
classic ESP32, before the runner's `Forwarder` sees it; the S3's `VhciBus` already takes mapped
PSRAM. The fix goes upstream: the classic ESP32's `valid_packet_range` taking a range whose pages
map to installed PSRAM and that the cache can read, as a load of it would. Built locally, it lets
`bt_spp_initiator_psram` pair, open SPP and stream. Until esp32sim merged it the pin stayed, and the
image's test was a strict `xfail`
([validation firmware](../features/validation-firmware-technical.md#bt_spp_initiator_psram)).
esp32sim merged it as mikroverk/esp32sim#353, and the pin moved there: see
[esp32sim is pinned at the merge commit of the classic VHCI PSRAM fix](#esp32sim-is-pinned-at-the-merge-commit-of-the-classic-vhci-psram-fix).

**Rejected:** handling it in the runner, which would mean replacing esp32sim's `Send` hook with a
copy of its own; pinning a fork of esp32sim, which would hold the runner off upstream's fixes; and
building the firmware without the option, which would test another image than the one a user
ships.

## Deep sleep on the S3, C3 and C6 is stepped through and reported as on the classic chip

Status: decided (#229, G1)

From the pin `dbd421a` (mikroverk/esp32sim#487) esp32sim puts the ESP32-S3, C3 and C6 into deep
sleep and wakes them on their RTC timer. Until this change the runner ran those sleeps in esp32sim's
idle rounds and reported none, and `board.watch_resets()` took a `DEEPSLEEP_RESET` there as a wake
by its cause alone (`UNREPORTED_WAKES`); both are gone. The runner implements `sleeps_through`,
`deep_sleep` and `sleep_until` for them as for the classic chip ([long
steps](#a-deep-sleep-runs-in-long-steps-of-the-rtc-to-just-short-of-its-alarm), protocol 5.26), from
esp32sim's public state alone: `RtcCntl::deep_sleep` on the S3 and C3,
`LpSys::deep_sleep` and `wake_ena` on the C6, with every core parked. The loop of `sleep_until`
is one function, `chip::sleep_until`, which the classic chip uses too; each chip gives it its
alarm and its step. A sleep with the RTC watchdog on is not stepped through on the S3 and the C3,
as on the classic chip; the C6's LP watchdog counts nothing in esp32sim, so its sleeps always
are. The wakes the runner reports are those a deep sleep of the chip can wake from, by ESP-IDF's
names: the S3's are the classic chip's (its ULP's RISC-V core counts as `ulp`); the C3 and the C6
wake on GPIO in deep sleep, so the protocol's `wakes` gains `gpio`, at version 2, since a harness
that does not know it only sees it from a C3 or C6 that arms it. The tests that ran on the classic
chip alone run on the three too: `firmware/timer_wake` and `reset_reasons` to its end, with
`board.sleeps`, `board.wait_for_wake`, the uptime zero and `board.watch_resets()` through the wake.

Two things differ from the classic chip, both esp32sim's: it parks only the cores, so the digital
peripherals, SYSTIMER among them, run on through the sleep (the boot's uptime zero holds, where the
classic chip's LACT stops); and the S3's bus checks the alarm when it delivers its deferred device
time, so its wake can come up to `QUIET_TICK_DEFER`, 32,768 bus cycles (137 µs), after the alarm's
tick, with or without the steps.

Because the peripherals run on, a long step could carry what they send past its time. Of what the
runner sends, only the radio's frames and the S3's RGB panel frames come from them without the CPU
(`gpio_out` follows the CPU's GPIO register writes in esp32sim, `uart_tx` its TX FIFO writes), so
the runner does not step through a sleep while the radio's transmit queue or the relay holds a
frame (`chip::radio_quiet`), as after a firmware that sends and sleeps at once, while a virtual
station of `--wifi-sta` has joined or is joining the guest's access point, since it acts on its own
time and leaves it 3,072,000 µs after the last beacon, or while the S3's RGB panel runs
(`LcdCam::lcd_running`). Such a sleep runs in esp32sim's rounds, as one with the RTC watchdog on
does.

**Rejected:** bounding the steps by the virtual station's next deadline instead of keeping a
joined station's sleep in rounds, because esp32sim keeps its beacon, DHCP and keep-alive times
private (`VirtualSta::idle_at` says only whether a step would change nothing) and the rounds last at
most until it leaves, about 3 s of the board's time; a `Profile` flag for deep sleep, because nothing on the command line asks for it and
the `Guest`'s defaults already say a chip does not sleep; ending every long step at the bus's next
device deadline, because the S3's tick budget keeps it under 32,768 bus cycles, which is no faster
than esp32sim's own rounds; stopping the S3's, C3's and C6's
peripherals in the runner at the sleep's start, as esp32sim's classic `enter_deep_sleep` does,
because that is esp32sim's model to change and would make the runner write esp32sim's private
state; sending only the classic chip's five wake names, because a C3 or C6 that arms its GPIO wake
would then report a sleep that nothing armed.

## The runner restores U0RXD's input-enabled reset state

Status: superseded (#229)

Replaced by [the pin past the IO_MUX reset state](#esp32sim-is-pinned-past-the-io_mux-reset-state):
from mikroverk/esp32sim#472 on esp32sim resets U0RXD to its reset value itself, and the runner
writes nothing to the pad. The following records the workaround until the pin `dbd421a`.

The pinned emulator initializes the classic IO_MUX to zero. A booted `hello_world` and ESP-IDF
REPL therefore have no RX route on GPIO 3: default REPL configuration leaves the pins unchanged.
The ESP32 TRM table 6.10-1 gives GPIO 3 reset configuration 3 (input and pull-up enabled).
The runner restores this pad at initial boot and after each reset. This allows the existing
`uart_rx` protocol to reach UART0 without changing firmware. Extending this workaround to every
pad is outside this console change; it should ultimately live in esp32sim's reset model.

**Rejected:** forcing UART0's route to GPIO 3 whenever none is configured, because that ignores
firmware intentionally disabling input, or rerouting it; making only the validation firmware
configure pins would conceal the missing post-boot route.

## Virtual station mode shares the Ethernet relay but has no access-point switch

Status: decided (#215)

`cli::Wifi` is an enum, with `AccessPoint` and `Station` variants. `--wifi-sta` is parsed by
esp32sim's `StaConfig::parse`, is exclusive with `--wifi` and `--wifi-nearby`, and requires
`--board`. (Since then a third variant, `Both`, takes it with `--wifi`:
[decision](harness.md#one-test-has-a-virtual-access-point-and-a-virtual-station-whose-host-is-esp32sims).) The same session path carries Ethernet and counts `stats.wifi`; `wifi_ap` in station
mode is a protocol error. Power-on reset attaches a fresh virtual station; guest resets use
esp32sim's station restart. Pending identical DHCP client frames are coalesced only in station
mode, while backpressure holds them, so retries before association do not accumulate. Other
Ethernet frames and already-delivered requests keep their ordering and counts.

**Rejected:** a boolean on an access-point configuration whose `spec` would then mean two things;
and a host network stack in the runner. The harness owns DHCP, ARP, TCP and HTTP.

`StationLink::relay_lost` stays in esp32sim's `[emu] wifi-sta:` end-of-run line, alongside its
join diagnostics. It is not added to `stats.wifi`: those five fields measure the socket relay
and receive ring, while this counter is a station-specific loss after the relay accepted a
frame. It must not be folded into `eth_rx_dropped` or `eth_tx_dropped`. The runner emits both upstream Wi-Fi diagnostic lines at teardown through the existing
captured-output path. Previously it did not call `StationLink::report()` at all. No protocol version change or compatibility shim is needed.

## Station transitions invalidate relay queues

Status: decided

Protocol v2 carries `wifi_link` before Ethernet at the same collection boundary. The runner observes public station state and join count and flushes both relay directions using `set_relay`, without advancing guest time. Future scheduled Ethernet input is discarded as well. This avoids reusing a queued request after reconnect; reducing DHCP backoff would not do so. Existing pin APIs suffice; no upstream patch is required.

## The runner runs one esp32sim chip per process, chosen by --chip

Status: decided (#236)

`--chip` takes `esp32`, `esp32s3`, `esp32c3` and `esp32c6`, the chips esp32sim models well enough
for the run loop: a board on the chip's pins with UART and GPIO hooks, an Ethernet relay behind
its access point, and, on all but the C6 at the pinned ESP-IDF, VHCI. `main` monomorphises the
setup and the run over the chip's machine type (`go::<esp32s3::Machine>`), each implementing
`chip::Target` for the setup and `session::Guest` for the run loop, in a module of its own under
`runner/src/chip/`. What the protocol needs of the chip, its name, bus clock and GPIOs, is a
`chip::Profile` selected once per process (`chip::select`, a `OnceLock`): `protocol::ns` and
`protocol::cycles` read the selected clock, and the classic chip's is the default, which the unit
tests run on.

**Rejected:** a trait object for the machine, because `esp_soc::Machine<S>` is generic over the
chip and the run loop is already generic over `Guest`, so a vtable would buy nothing; a binary per
chip, because each would link esp32sim again with fat LTO and the runtime release would carry four
executables; passing the clock to every time conversion, because the protocol module converts in
about thirty places and one process never runs two chips; depending on esp32sim's CLI crate for
its chip dispatch, for the reasons of
[the esp32sim command-line crate is not a dependency](#the-esp32sim-command-line-crate-is-not-a-dependency).

Since #233 it takes `esp32p4` and `esp32s31` too, whose boards have GPIO hooks only
([the P4 runs on the model of its images' revision](#the-p4-runs-on-the-esp32sim-model-of-the-revision-its-images-are-built-for),
[UART0's console has no pins on the P4 and the S31](#on-the-p4-and-the-s31-uart0s-console-has-no-pins)).

## What esp32sim lacks on a chip is refused at the command line

Status: decided (#236)

`chip::Profile` says what esp32sim models on the chip, and `cli::parse` refuses a flag that asks
for something it does not: `--wifi-sta` on the S3, C3 and C6
(`--wifi-sta: esp32s3 has no virtual station for a SoftAP in esp32sim`), a `--psram-mb` size the
chip does not take (`--psram-mb: the ESP32-C3 supports only 0 MiB, got "2"`), and the pins of
`--sd-spi` against the chip's GPIOs; since #233, on the P4 and the S31, `--wifi`, `--wifi-sta`,
`--bt` and `--sd-spi` (`--sd-spi: esp32p4 tells the board no SPI pins in esp32sim`), whose buses
have no Ethernet relay, no VHCI hooks and no SPI pin hook (`Profile::wifi`, `bt`, `sd_spi`).
Deep sleep and GP-SPI RX DMA cannot be refused: nothing on
the command line asks for them, and the guest decides at run time. `--sd-spi` is taken on the S3,
C3 and C6: the card answers the transactions the CPU drives, and only those through RX DMA miss
it, which ESP-IDF's SD SPI driver needs; the esp32sim backend skips `sd_card` there instead. [#229](https://github.com/mateuszsikora/esp32-testing-library/issues/229)
lists each gap; when esp32sim fills one and the pin moves past it, the `Profile` flag changes.

**Rejected:** letting esp32sim's own `Err` reach the run, because `attach_wifi_station`'s
default error would come at setup with exit 2 all the same but without naming the flag, and a
PSRAM size esp32sim takes but the chip's modules do not would boot a board that cannot exist.

Amended at #374: the S3, C3 and C6 take `--wifi-sta` from the pin `cecd69c`, whose esp32sim gives
them the virtual station (mikroverk/esp32sim#379), so the refusal quoted above is gone. A refused
`--wifi` or `--wifi-sta` now gives the chip's `Profile::no_wifi`: `has no Wi-Fi in esp32sim` on the
P4, which has no Wi-Fi of its own, and `has no Ethernet relay in esp32sim` on the S31, which has
esp32sim's access point and station but not the relay.

Amended with the pin `2601f2a`: esp32sim's S3, C3 and C6 model GP-SPI RX DMA
(mikroverk/esp32sim#462), so an SD card behind `--sd-spi` answers ESP-IDF's SD SPI driver there too
(#229, G2). Deep sleep on these chips is still the only gap no flag can be refused for.

Amended with the pin `dbd421a`: esp32sim's S3, C3 and C6 model deep sleep and its timer wake
(mikroverk/esp32sim#487, #229 G1). On the P4 and the S31 deep sleep is still a gap no flag can be
refused for: the guest decides at run time, and it never wakes.

## The runner restores U0RXD's reset state on every chip

Status: superseded (#229)

Replaced by [the pin past the IO_MUX reset state](#esp32sim-is-pinned-past-the-io_mux-reset-state):
from mikroverk/esp32sim#472 on esp32sim resets U0RXD to its reset value itself, and the runner
writes nothing to the pad. The following records the workaround until the pin `dbd421a`.

esp32sim creates the IO_MUX of the S3, the C3 and the C6 as zeroed register RAM, as it does the
classic chip's, so U0RXD has no input function after reset and the console's RX route is missing
(`unrouted_rx: uart_rx on GPIO 44, which no UART receives on` on the S3). Each chip module's
`reset_console_rx` writes the pad's reset value, function 0, `FUN_IE`, `FUN_WPU`, drive 2, to
its IO_MUX register at power-on and after every reset, as
[the runner restores U0RXD's input-enabled reset state](#the-runner-restores-u0rxds-input-enabled-reset-state)
does for GPIO 3: GPIO 44 on the S3 (`0x6000_90B4`), 20 on the C3 (`0x6000_9054`), 17 on the C6
(`0x6009_0048`). The fix belongs in esp32sim's reset model for every pad
([#229](https://github.com/mateuszsikora/esp32-testing-library/issues/229), G3).

**Rejected:** as for the classic chip, forcing UART0's route when none is configured.

## The console port is a flag of its own, `--console-port uart0|usb`

Status: decided (#248)

`--console stdout|socket|both` says where the console goes; `--console-port uart0|usb` says which
of the guest's outputs it is: UART0, the default, or the chip's USB-Serial/JTAG controller. It sets
esp32sim's `Console::mask` to bit 1 (UART0) or bit 0 (USB-Serial/JTAG) for stdout
(`esp-soc/src/machine.rs:36`), and, with `--console socket` or `both`, the source of the `console`
messages. `chip::Profile::usb_serial_jtag` is false on the classic ESP32 alone, and `cli::parse`
refuses the flag there, `--console-port usb: esp32 has no USB-Serial/JTAG controller`, exit 2, as
[what esp32sim lacks on a chip](#what-esp32sim-lacks-on-a-chip-is-refused-at-the-command-line) is.
The value names are esp32sim's own (`Console::parse_mask`, `esp-soc/src/console.rs:6-14`).

**Rejected:** new values of `--console` (`usb-socket`, `usb-both`), which would fold two choices
into one flag and double its values; and both outputs at once on the socket, which would mix two
streams that the guest writes independently into one `console` message, cut anywhere.

## The USB-Serial/JTAG console adds `console_rx` at protocol version 2

Status: decided (#248)

The controller has no pins, so the console's input cannot be `uart_rx` on a watched pin:
`console_rx` (`t`, `data`, [protocol 5.23](../protocol.md#523-console_rx-ext-usb-console)) goes into
the input queue and, when it comes due, into esp32sim's `serial_input` whole. USB has no character
time the guest can see, and esp32sim already hands the guest one 64-byte packet at a time, so the
runner paces nothing. Bytes that come due while the board's supply is off are dropped and counted
in `stats.console_rx_lost`, a field that is there only with `--console-port usb`. The output stays
`console`. The version stays 2: the runner reads the message only with `--console-port usb`, which
only a harness that sends it gives it, and an added field is ignored by a peer that does not know
it (protocol section 2). The project has no users yet, so no shim is kept either way.

**Rejected:** `uart_rx` on a pseudo pin (a GPIO number the chip does not have, or 255), which the
runner would have to special-case in `watch`, in its pin checks and in pacing, and which would
carry a `baud` that means nothing; and pacing `console_rx` at a made-up line rate.

## The USB-Serial/JTAG console's bytes are stamped with the end of their slice

Status: decided (#248)

esp32sim moves what the controller flushed into `Console::usb` inside `run`
(`Machine::drain_console`, `esp-soc/src/machine.rs:458-508`), with no cycle, and it has no pins for
the socket board to record. The runner takes the backlog at every slice boundary
(`Guest::take_usb_console`) and stamps it with the boundary's cycle: a byte's `t` is at most one
slice, 1 ms while the board is on, after the guest wrote it. Measured on `console_repl_usb`: the
help text the guest printed in one slice reaches the harness as one `console` message per line at
one `t`. esp32sim trims the backlog to its last 48 KiB once it passes 64 KiB, so more than 64 KiB
written in one slice would lose its start; no validation firmware comes near it.

**Rejected:** a hook in esp32sim for each flushed packet, with its cycle, which would need an
upstream change that no test needs yet; and draining `UsbSerialJtag::tx_out` from the runner,
which `run` empties first.

## The runner reads the esp_timer counter's registers at slice boundaries

Status: decided (#245)

Where a boot's `esp_timer` counts zero is what a test needs to put a stamp the firmware took with
`esp_timer_get_time()` on the board's clock, and `reset`'s `t` is not it: between the two lie the
ROM, the bootloader and the application's start-up. The runner reads the counter's registers at
every slice boundary and sends `uptime` with the earliest and the latest the zero can have been
([protocol 5.24](../protocol.md#524-uptime-ext-245)). It reads no guest memory, and nothing it reads
changes what the guest sees. On the ESP32-S3, -C3 and -C6 it reads SYSTIMER unit 0's count, a
public field of esp32sim's `Systimer`, and knows the zero to within a tick. On the classic ESP32
esp32sim keeps the LACT's count private (`ClassicTimer::lact`, `esp32/src/timers.rs`): the runner
sees that it counts and from what load, so the zero is known to within the slice in which it
started, at most a millisecond. A load while it counts is placed a boundary later, within two: the
boundary that sees the new LACTLOADLO and LACTLOADHI may come before the guest's LACTLOAD, a few
instructions later in the same critical section (`esp_timer_impl_set`).

**Rejected:** an esp32sim `Observer` with `Wants::MMIO`, to see the write that starts the LACT at its
instruction: any observer turns off esp32sim's round batching and virtual quanta for the whole run
(`esp-soc/src/machine.rs`, `run_unmodeled`), and observers cannot be removed. Writing LACTUPDATE
from the runner to latch the count: the latch is the guest's, and an `esp_timer_get_time()` in the
middle of its own update would read the runner's latch. Shorter slices until the counter starts:
tens of thousands of boundaries per boot, for a bound that a millisecond already meets. Estimating
the zero from what the firmware sends, the earliest arrival less the uptime it stamps: it is late
by the stamp's delay, which is what this was to remove.

A counter that stops leaves the zero sent (#307): a stop does not move it, and every stamp the
firmware took while the counter counted is still dated by it. On the classic ESP32 esp32sim's
`enter_deep_sleep` replaces both timer groups, so the boot that sleeps sees its LACT stop before the
wake's `reset`; with `null` there, the boot that slept lost its zero. `null` stays for a load that
counts from before power-on, whose zero is not known. **Rejected:** keeping `null` for a stop and
having the harness ignore it for a boot that has a zero: it puts the meaning of a stop in the
harness, which cannot tell a stop's `null` from a before-power-on load's.

**Postponed:** the classic chip's zero to within a tick, which needs esp32sim to expose the LACT's
count, a read-only accessor on `ClassicTimer`. Asked of upstream only once a test needs better than
a millisecond.
## The P4 runs on the esp32sim model of the revision its images are built for

Status: decided (#233)

esp32sim models ESP32-P4 rev < 3 and rev ≥ 3 as two machines, `Machine<Esp32p4<RevLt3>>` and
`Machine<Esp32p4<RevGe3>>`, which differ in ISA, interrupt controller, memory layout and ROM; an
image runs only on the revision it was built for. `--chip esp32p4` takes the revision from the
images' headers, as esp32sim's command line does (`p4_rev3`, `cli/src/lib.rs:941-950`), by a rule
of its own: before the setup `main` reads the header at the flash's bootloader address, 0x2000,
from the last `--flash-at` file that covers it, a bootloader file of its own or an image of the
whole flash from 0x0 (PlatformIO's `firmware.factory.bin`), and the first 24 bytes of every other
file, and `chip::esp32p4::rev3` answers rev ≥ 3 when the first of them that is a P4 image's
(magic 0xE9, chip ID 0x0012), the bootloader's first, asks for revision 3.00 or later
(`min_chip_rev_full`). esp32sim takes the first file's answer even when it holds no P4 image; the
runner passes over such a file. `main` then monomorphises over the machine of that revision and says which
on stderr (`esp32tl-runner: ESP32-P4 rev ≥ 3 (v3.1), as the images are built`). Each `--flash-at`
image goes through esp32sim's `Soc::check_image`, which refuses an image for the other revision
with esp32sim's message, exit 2. The ROM is the harness's choice, made the same way
([harness: the P4's ROM is the one of its build's revision](harness.md#the-p4s-rom-is-the-one-of-its-builds-revision)).

**Rejected:** two chip names (`esp32p4` and an `esp32p4rev3`), because ESP-IDF's target and the
chip name `hello` carries are `esp32p4` for both, and a board profile would have to say what the
build already says; a flag for the revision, which could disagree with the images; reading the
header in `Target::new`, which the images have not reached yet.

## On the P4 and the S31, UART0's console has no pins

Status: decided (#233)

esp32sim's P4 and S31 buses never call the board's UART hooks (`uart_tx`, `uart_rx`,
`uses_uart_pins`), and neither has a `uart_route`
([#229](https://github.com/mateuszsikora/esp32-testing-library/issues/229), G6 and G7).
`chip::Profile::uart_pins` is false for them, and the run loop takes the console as it takes the
USB-Serial/JTAG one ([its bytes are stamped with the end of their slice](#the-usb-serialjtag-consoles-bytes-are-stamped-with-the-end-of-their-slice)):
`Guest::take_uart0_console` takes what esp32sim drained from UART0's TX FIFO into
`Console::uart0`, at every slice boundary, and the peer's `console_rx`
([protocol 5.23](../protocol.md#523-console_rx-ext-usb-console)) goes into UART0 through
`Guest::uart0_console_input`. On the P4 that is esp32sim's `SocBus::uart_input`, which puts into
the 128-byte RX FIFO what fits and releases the rest at UART0's baud rate. The S31's takes host
bytes into the FIFO at once and drops what does not fit, so its machine is wrapped
(`chip::esp32s31::S31`), which keeps the bytes and runs the guest in pieces that end where the next
one is due: one byte per character time at UART0's baud (115200 until the guest sets one), when the
FIFO has room and UART0 takes it (`S31Bus::uart_input` refuses a byte while UART0's clock or
receiver is off); a refused byte stays queued for the next character time. Every UART route reads as having no pins (`chip::no_uart`), so a route to a model
cannot run; the esp32sim backend skips the test instead.

**Rejected:** decoding UART0's route from the P4's IO_MUX and GPIO matrix registers, the first
option of #233: it would give the console's pins, but the bytes the UART sends still never reach
the board, so the output would need the console stream all the same, and the input would gain only
a pacing that the queue already gives; every other route would still have no bytes.

## The P4's and the S31's GPIO output is reported where esp32sim does not report it

Status: decided (#233)

The P4's bus tells the board a change of a pin's driven level, `out & enable`, at its cycle
(`gpio_output_at`), but not an output enabled at the level the pad already had, so the peer would
never learn that the firmware drives a line low. After every `run`, the P4's `Guest::run_until`
hands the board the pads' enable and output words with no change: the socket board reports them only
if they differ from what it last reported, at the slice's end. esp32sim's P4 also leaves
`SocBus::gpio_release_input` to the trait's default, which does nothing, so the runner calls its
GPIO's own `release_input`.

The S31's bus calls the board's `gpio_changes` with the pads' levels and no cycle. Its wrapper turns
on esp32sim's record of pad changes (`observe_gpio`), which has the cycle of each, and after every
run hands the board each change of a pin the chip drove before the run or drives after it, at its
cycle, with the pads' output enable as it is at the end of the run (`Pads::drive`); a pin that
changes direction inside one slice is reported with the later direction. A change the peer's own
input caused is dropped (`take_gpio_inputs`).

**Rejected:** polling the pads at every slice end alone, which would lose a pulse shorter than a
slice and put every edge at the slice's end; leaving the enable-only change unreported, which
makes `lines.level` of a line the firmware drives low unknown until it first goes high.

## A power-on reset of the P4 clears what esp32sim's chip reset keeps

Status: decided (#233)

esp32sim's P4 chip reset keeps L2MEM, the TCM, the LP RAM and the LP registers (`LpAon`, the
reset cause among them). The runner's power-on reset reboots the chip, then zeroes L2MEM, the TCM
and the LP RAM through the bus, loads the ROM again and puts a new `LpAon` in place, whose cause is
POWERON. The S31's chip reset already makes its whole digital side again, SRAM and the LP memory
with it, and keeps the ROM, the efuses, the board inputs and the flash; its power-on reset is that
reset with the cause set to POWERON (`SocBus::set_reset_cause`).


## The P4 reports its uptime as the other SYSTIMER chips do, the S31 none yet

Status: decided (#233)

The P4's `esp_timer` counts on SYSTIMER unit 0, as on the S3, C3 and C6, and esp32sim's
`SystimerP4` wraps the shared `Systimer`, ticking it 2 for every 5 XTAL ticks: 22.5 bus cycles a
tick at 360 MHz. `chip::systimer_uptime` takes a whole number of bus cycles a tick, so the P4 has
its own, in half cycles, and its zero is known to within 23 bus cycles. The S31's SYSTIMER counts
at a rate set by its clock source and a divider that `SystimerS31` keeps private, so its `Guest`
keeps the trait's `uptime`, `Stopped`, and the run sends no `uptime`
([protocol 5.24](../protocol.md#524-uptime-ext-245)).

**Rejected:** a 23-cycle tick for the P4 in the shared function, which would put the zero about
2% of the count away from where it is; assuming the S31's default 16 MHz, which a firmware that
moves the source or the divider would make wrong without a word.

**Not yet:** the S31's uptime, which needs the divider from esp32sim.

## The runner puts the reset-reason hint back where esp32sim forgets it

Status: decided (#261)

On the ESP32-C3 and the ESP32-S31, esp32sim 357b0e5's chip reset makes RTC_CNTL or the S31's bus
anew, and with it zeroes `RTC_RESET_CAUSE_REG`, which the chip keeps through every reset but a
power-on. The runner's `chip_reset` reads the register before `reboot()` and writes it back after,
so that a firmware's `esp_reset_reason()` reports a panic as `ESP_RST_PANIC` there as on the chip,
and `Boot.idf_reason`, computed from the same value, agrees with it. Only this register is put
back: the rest of RTC_CNTL's and LP_SYS's store registers stay as esp32sim leaves them.

**Rejected:** sending the hint without putting it back, because the firmware under test would then
report `ESP_RST_SW` after a panic while `Boot.idf_reason` says `ESP_RST_PANIC`; and putting back
every store register, because the ROM and the bootloader read others of them (the XTAL
frequency, a wake stub and its CRC), and what they would do with them on esp32sim's C3 and S31 is
untested here.

**Not yet:** esp32sim keeping RTC_CNTL's registers through the C3's reset, and the S31's LP_STORE
registers, as it does on the other chips; the runner's write goes once it does.

Amended with the pin `dbd421a`: esp32sim's C3 keeps RTC_CNTL through a reset from
mikroverk/esp32sim#487 on, so the C3's `chip_reset` no longer writes the hint back
([the pin past the IO_MUX reset state](#esp32sim-is-pinned-past-the-io_mux-reset-state)). The
S31's still does; its LP_STORE registers are still made anew.

## The peer writes the flash in its turn, with the supply off

Status: decided (#278)

`flash_write` writes a file into the runner's flash where the runner reads it, in the turn, as
`flash_dump` reads it, and only with the board's supply off: off since an earlier turn, or switched
off by a `power` due by the bus's current cycle, which the runner applies before the guest runs
again ([protocol 5.25](../protocol.md#525-flash_write-and-flash_write_ack-ext-278)). A
`board.nvs(..., merge=True)` reads the partition with `flash_dump`, merges, and writes it back in
the same held turn, and a `board.flash()` right after it sees the new bytes, all without moving
the board's time. The bytes come through a file, as for `flash_dump` and `--flash-at`.

**Rejected:** a `flash_write` with a `t`, queued as an input and applied when the run reaches it,
because its answer would come only once the test waits: `board.nvs` could not say in the call that
the write failed, and a `board.flash()` in the same turn would read the flash before it.

**Rejected:** a write with the supply on, because the guest could read the bytes half written, or
write over them with what it had cached, and NVS on a running chip has no way to take a change from
outside; the runner refuses it as a protocol error rather than leave the check to the harness.

The harness's side, the merge and the refusal while the board is on, is
[board.nvs merges by values, before power-on and between boots](harness.md#boardnvs-merges-by-values-before-power-on-and-between-boots).

## The classic RTC watchdog probe leaves reset modelling to esp32sim

Status: decided (#317)

The [hardware measurement](../stage0-findings.md#rtc-watchdog-during-classic-esp32-deep-sleep)
found two different effects. The system-reset stage action produced cause 9 only in esp32sim.
Patching a register after that reset would still expose a boot the board never took. The
RTC-reset action produced cause 16 on both targets, with both sleep bits clear on the board
and set in esp32sim. RTC-domain reset semantics belong in the chip model, where firmware
and the runner can observe the same state. Keep the runner's existing check of both cores
while waiting for a model fix.

Amended with the pin `b6d2b84` (#401): the model fix landed as mikroverk/esp32sim#491. In deep
sleep a RESET_SYSTEM stage resets nothing and the timer wakes the chip, and cause 16 clears both
sleep bits, as on the board. `in_deep_sleep` now reads esp32sim's own `RtcCntl::deep_sleep`, which
`reboot` clears at every reset, in place of the bits; the cores' check stays, as on the S3 and the
C3, but no longer stands in for a model fix: a warm reset from the peer in a sleep still leaves
both bits set, and the flag alone ends the sleep there
([the pin](#esp32sim-is-pinned-past-the-classic-rtc-watchdogs-deep-sleep-model)).

## The Bluetooth hooks follow the app the bootloader started, by its ELF's SHA-256

Status: decided (#347)

esp32sim's VHCI hooks are at the addresses of one ELF. An app the bootloader starts from another
build, one an OTA update wrote into the other app partition, has its functions elsewhere, and the
hooks of the build's ELF patch the middle of other functions: its controller task fails, `[ble]
controller task creation failed: 0x3ffea240`, or it panics. The same image in another slot was
never the cause: the hooks are virtual addresses, and the trampoline goes where the MMU the
bootloader set maps them. `--bt` is repeatable, the application's ELF first, and at every slice
boundary the runner reads `app_elf_sha256` from the `esp_app_desc_t` mapped at the start of the
app's DROM and puts in the hooks of the ELF with that SHA-256, or none
([runner](../features/runner-technical.md#bluetooth-the-guests-hci-on-the-socket)). The harness
names the other ELFs with `board.bluetooth.add_elf`.

**Rejected:** working out at each reset which partition the bootloader will boot, from the
partition table and `otadata`, as ESP-IDF's bootloader does. That repeats the bootloader's choice:
the rollback states, `CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE`, the fallback to another slot on an
image that fails verification, the factory and test apps, and the table's offset. The descriptor
the bootloader mapped is its choice already made.

**Rejected:** installing the hooks of every ELF at once, and taking at each hook the ones of the
running app. esp32sim keeps a hook's kind in a private map, and an address that is a hook in one
ELF is an instruction in the middle of a function in another, which the hook would take; it needs
a change to esp32sim for no gain over switching the whole set.

**Rejected:** refusing a run whose application's ELF is not byte for byte the file its image was
built from, or dropping its hooks then. A single `--bt` kept them for an ELF built again or
processed after `elf2image` with the same layout, and tests that passed so would fail: the first
app the bootloader starts is the application's, and its SHA-256 becomes the application ELF's
beside the ELF's own, with a line on stderr. A first image the bootloader only checks, of another
build, then takes the application's hooks for the run; the application's own image still gets them. Checking the image in the flash before the run instead needs the runner to find
the application's partition, which a merged flash file hides.

**Rejected:** matching an ELF to the image by the other fields of `esp_app_desc_t`, its version,
project name, time and date. Two builds can share all of them and still differ in layout; the
SHA-256 of the ELF is what ESP-IDF records to say which ELF the image is.

**Postponed:** `--no-bt`, which stubs `esp_bt_controller_init` of the application's ELF alone: an
app of another build that starts its controller in a test that never looks at `board.bluetooth`
runs ESP-IDF's controller. `add_elf` gives the run `--bt` anyway. And a firmware that reads its own
image after it started its controller finds esp32sim's trampoline in it until the next reset; that
needs esp32sim to keep the trampoline out of the guest's flash reads. On the ESP32-C6, hooks that
change while the trampoline is in the flash leave it there for good: its `Ble` forgets
`original_flash` at a new `enable` and keeps it `pub(crate)`, which `flash_patch` gives read-only,
so the runner cannot put the code back as it does on the other chips; that needs esp32sim to
expose the C6's `restore_flash`. Nothing makes the hooks change while an app runs, so no run
reaches it.

Amended with the pin `85926b6` (#409): esp32sim's `SocBus::enable_ble` puts the code under an old
trampoline back once it accepts a new ELF, on all four chips, and `SocBus::restore_flash_patch`
does it for an image with no ELF, so the C6's hooks leave no trampoline either and `follow_app!`
restores through esp32sim on every chip
([the pin](#esp32sim-is-pinned-past-the-bluetooth-trampolines-flash-writes)). A firmware reading
its own image under the trampoline is still postponed.

## A Bluetooth controller esp32sim cannot start ends the run

Status: decided (#355)

Under `--bt`, when esp32sim cannot start the guest's Bluetooth controller, it notes one `[ble]` line
and gives the guest's `esp_bt_controller_init` an error: its trampoline refused or not written into
the guest's memory (`install`, `esp-soc/src/ble/vhci.rs:187-203`), its task not created (`:271`),
or on the C6 its trampoline refused (`install`, `esp32c6/src/ble.rs:244`, `:246`) or its native
initialization, or from `b6d2b84` on its VHCI one for a Bluedroid host, failed (`init_next`,
`:253-300`); lines at `60e94fc`.
The guest then runs on with no controller. A firmware that takes a missing controller as a runtime
fault, retrying or reporting its peer lost, does what it would on a board whose peer is gone, and a
test passes on that, or fails much later on a timeout that does not say why. A consumer's OTA
scenario was lost that way: the app booted from `ota_1`, of another build, ran with the hooks of the
application's ELF and never got a controller (#347, since fixed by
[hooks that follow the app](#the-bluetooth-hooks-follow-the-app-the-bootloader-started-by-its-elfs-sha-256)),
and the only trace was `[ble] controller task creation failed: 0x3ffea240` in `dut.log`. A firmware
without a controller tests nothing true of the chip, so the run ends.

The runner has esp32sim keep its `[ble]` lines (`SocBus::ble_keep_log`) from `forward_bt` on,
takes them at the end of every slice and prints each on stderr as esp32sim would have, so
`dut.log` keeps every line it had, at most one emulated millisecond later. A line that begins
with one of `chip::BT_CONTROLLER_FAILURES` ends the run at the end of that slice, as `--no-bt`
does, with `stats` `end: bt_controller_failed`, the line as `detail`, and exit code 6, the next
free one (protocol §9). The backend turns that into `esp32sim could not start the firmware's
Bluetooth controller by {time}: {line}; …`. The C6's native controller's lines are in the list
beside those of the VHCI chips: it fails the same way, and the same test would be misled.

The lines are known by their text, held in one constant beside the pin's files and lines, which a
pin bump checks again. esp32sim leaves no structural sign the run loop can read instead:
`Ble::status` is 0 after a failed init as before any init, and `Ble::task_created` is false in
both, so telling the two apart would mean hooking `esp_bt_controller_init`'s return as well.

`Ble::enable` carries the kept lines over to the `Ble` it builds
(`next.lines = std::mem::take(&mut self.lines)`, `esp-soc/src/ble/vhci.rs:144`), so `keep()`
need not come after it; the runner calls it after anyway.

The failure is not always esp32sim's alone: `xTaskCreatePinnedToCore` or the C6's `calloc` can
fail on a guest heap that is exhausted, as they would on a chip. The message therefore says that
esp32sim stands in for the chip's controller, not that a real chip cannot fail there; either way
the firmware would go on without a controller the test asked for.

**Rejected:** a `warn` on the socket and a run that goes on, because the firmware would still run
without a controller, and the test would read what it does then as its behaviour. **Rejected:**
scanning `dut.log` for `[ble]` lines at teardown, because the test would fail only after the wait
it was in had timed out, and the wait's message would not say why.

## The I2C devices sit in the runner, on its command line, and their transfers are not events

Status: decided (#378)

Nothing answered on a board's I2C buses: `SocketBoard` gave esp32sim no `i2c_devices`, so every
address of every transaction got a NACK, and a firmware whose display, touch screen or sensor sits
behind an I2C part failed at start-up. The runner now carries register devices on the chip's buses
(`runner/src/i2c.rs`): each answers the guest's transactions at once from its bytes, inside the
transaction, and the peer only hears what happened and changes the bytes between transactions
([protocol 5.27](../protocol.md#527-i2c_set-i2c_set_ack-i2c_write-and-i2c_read-ext-378)).

- **Declared on the command line, `--i2c-device`, not by a message before `power`.** esp32sim asks
  the board for its devices when the board is installed, before the handshake, and again at every
  `reboot()` (`attach_board_devices`); a device the peer named in turn 0 would reach the chip only
  at its first reset. The harness knows its devices before power-on and refuses them after, as it
  knows the SD card's pins (`--sd-spi`). The declared bytes come in a file, `contents=`, because a
  16-bit device's 65,536 bytes as hex, 131,072 characters, would pass Linux's limit of 128 KiB per
  argument (`MAX_ARG_STRLEN`), and as base64 would take two thirds of it.
- **A proxy per controller, one device behind them.** esp32sim attaches a device to one controller
  and matches it by its pins; on the classic ESP32 and the S3 the firmware may route either of the
  two controllers to the bus. The runner gives each controller a proxy of every device, and the
  proxies share the device, so its bytes are the same whichever controller the firmware uses and
  after every reset, when esp32sim takes new proxies.
- **`i2c_write` and `i2c_read` are not events.** The device has answered by the time the runner
  reports a transfer, so there is nothing for the peer to answer, and an event would set a block
  point: a firmware that polls a register every 20 ms would cost a turn every 20 ms. As `sd_op`
  (5.20), they come in `t` order before the `sync` of the turn their `t` falls before, and the test
  that waits for one sees it at its next turn, with its exact time.
- **A set waits for the device's transfer under way, and is acknowledged.** An `i2c_set` goes into
  the device at the first slice boundary at which it has none, so a firmware reading a multi-byte
  value on the S3, the C3 or the C6, whose controller clocks a byte per tick, never sees it half old
  and half new; `i2c_set_ack` says at which boundary, after every write the device took before it,
  which gives a peer that copies the devices the runner's order. A set that comes due with the
  supply off, or still waits when it goes off, is dropped and acknowledged as such: the device has
  no power, and a set kept through the power-on would leave it holding other than its declared
  bytes.
- **Power.** A device holds its declared bytes again, its pointer at 0, when the supply goes off,
  as a part on the board's supply would; an EN pulse or a warm reset resets the chip alone and
  leaves the device as it is. The transfer under way at a reset or at the switch goes out before
  the `reset`.
- **The ESP32-P4 and the ESP32-S31 refuse `--i2c-device`.** esp32sim sets no pins on their I2C
  controllers (`esp32p4/src/periph.rs`, `esp32s31/src/bus.rs` hold `I2c` controllers but call no
  `set_pins`), so a device with pins never answers there; a device without pins would answer every
  controller whatever its pins, which is not the board. The refusal names the reason; whether to
  ask esp32sim for the pins is the user's to decide (#229), and upstream is not asked until it is
  proven needed.

**Rejected:** a round trip to the peer for every byte or transaction, with the test's Python
answering. The runner would stop the guest inside a transaction for each turn, every transfer would
cost a turn of the socket, and a firmware polling a sensor would crawl; a register file answers what
a test needs first, and the test writes a part's behaviour on top of it between transactions.
**Rejected:** esp32sim's own part models (GT911, FT5x06, BMP280, TCA9554 and the rest of
`esp-soc/src/devices/` and `esp32s3/src/i2c.rs`) exposed by name. Each has inputs of its own,
touches, temperatures, ports, that would need a message each, they are board presets rather than
parts a profile places, and the part a consumer's board carries (a CH422G expander) is not among
them. **Rejected:** a `--i2c-device` without pins, which esp32sim would accept on the P4 and the S31
too: it would answer on any pins the firmware chose, a NACK a real board gives would never come.

## The RGB panel's frames cross the socket as changes, and their pixels through a file

Status: decided (#379)

esp32sim's ESP32-S3 hands the board every complete frame its LCD_CAM RGB engine assembles
(`BoardModel::lcd_frame`), and `SocketBoard` dropped them, so a test could not see what the device
shows. An RGB panel refreshes continuously: 800 x 480 at 16 bits is 768,000 bytes a frame, tens of
frames an emulated second, nearly all of them the picture before. The runner now keeps the last
frame (`runner/src/display.rs`) and reports only the frames that change it, and their pixels only
when the peer asks ([protocol 5.28](../protocol.md#528-lcd_frame-lcd_read-and-lcd_read_ack-ext-379)).

- **A change is any frame whose size or bytes differ from the frame before**, compared byte for
  byte, not by digest, so two pictures cannot be taken for one; the digest, FNV-1a of 64 bits, is
  computed only for a change, and is fixed by its definition so that one picture has one digest in
  every run and on every host.
- **Every reset of the chip forgets the frame before**, so the first frame of a boot is a change
  whatever it shows: a test that waits for the screen to come up after a reset or a power cycle
  sees it come, though the firmware draws the same splash as before.
- **`lcd_frame` is not an event.** Nothing answers it, and an event would set a block point at
  every change of an animation. As `i2c_write` (5.27), it comes in `t` order before the `sync` of
  the turn its `t` falls before, stamped with the board's last tick, since the hook is given no
  cycle.
- **`lcd_read` is a request in the turn, as `flash_dump`, and the pixels go through a file named
  in it.** It reads the last frame sent as `lcd_frame`, not the panel's last, so the pixels always
  belong to the last frame the peer knows of, though the slice may have run past the block point
  (6.1). The file's path comes in the message, as `flash_write`'s does, so no flag is needed.
- **No flag, no refusal on other chips.** Only the S3 calls the hook; elsewhere the runner sends no
  `lcd_frame` and answers `lcd_read` with no frame.

**Rejected:** every frame on the socket, as `lcd_frame` with its pixels or without them: the
refreshes would dominate the link and the turns, for pictures that do not change. **Rejected:** the
pixels in base64 in `lcd_read_ack`: 800 x 480 at 16 bits is 1,024,000 bytes of base64, at the edge
of the 1 MiB line (section 2), and a larger panel is over it. **Rejected:** a count of the refreshes
between two changes in `lcd_frame`, which the issue suggested: no test has needed it, and a field
can be added without a version change (section 2). **Postponed:** panels on SPI or on i8080, the
ST7789, ILI9341 and the like. Their frames reach the board as SPI transactions, or are not modelled
(esp32sim's `docs/peripherals.md` lists the LCD_CAM's i8080 mode as missing), and would need a
model of each controller's commands; an issue of their own when a test needs one. Touch input sits
on I2C, as the register devices of #378.

## The S31's flash is read through esp32sim's read_flash, with no reset

Status: decided (#299)

esp32sim's ESP32-S31 programs and erases in its cache's NOR array and copied it into the outer
flash, the array `Guest::flash` read, only at a chip reset, so a dump with the supply on, and the
end of a run that ended so, missed every write since the last reset. #278 reset the chip
(`Guest::sync_flash`) before a dump or a write with the supply off to get them. From the pin
`f788546` the runner reads the S31's flash through esp32sim's `read_flash`, which reads the
cache's array (mikroverk/esp32sim#471, `esp32s31/src/soc.rs:684-690`), and writes through its
`write_flash`, which takes that array back first (`:287-300`). `Guest::sync_flash` is gone.

**Rejected:** keeping the reset before a dump or a write, because a reset with the supply on would
restart the running guest, and with it off it is a second reset that only stands in for a read.

**Rejected:** reading the array through the cache's MMU (`Cache::fetch_byte_quietly`) after
mapping each page in turn, because it writes the guest's MMU entries and puts them back, state the
guest can see, where a read of esp32sim's array changes nothing.

**Rejected:** a read of the cache's array in the runner, beside esp32sim's, which the first version
of this change proposed upstream as `Cache::flash`: esp32sim's own save (`--flash-file`, #470) had
the same gap, and its `read_flash` is where both now read.

## The run loop keeps its slice bounds under esp32sim's idle skip

Status: decided (#402)

From the pin `b6d2b84` on, esp32sim's classic ESP32 skips idle time to the next deadline
(mikroverk/esp32sim#489), but never past a slice's end: `run_until` sets `max_cycles` there. An
awake slice still ends at the next millisecond of emulated time and, up to #424, while nothing was
unacknowledged, at the peer's `latency` (`slice_end`). Measured with `tools/idle_skip`
([stage 0 findings](../stage0-findings.md#idle-skip-on-the-classic-esp32)), the skip cut the
runner's CPU per emulated second by about 68 % on an idle image and on a modem session, 52 % with
`bt` and 43 % with `wifi`; with `bt`'s 100 µs latency the extra slices are about a third of what is
left, and at one slice per millisecond the boundaries would be about 7 % of an idle run's.

**Rejected:** a longer slice while the guest idles. The millisecond is what the protocol promises
the peer: a UART message whose next byte has not come goes out at the next boundary, at most 1 ms
later, stamped with its first byte's cycle (5.2); a console esp32sim keeps no time of,
USB-Serial/JTAG's or UART0's on the P4 and the S31, whose UARTs have no pins, is stamped at the end
of the slice that brought it, at most 1 ms after the guest wrote it (5.7); a route change is seen at
most 1 ms after the firmware made it (5.3); and an `uptime` load is placed between two boundaries
(5.24; [protocol 6.1](../protocol.md#61-how-the-runner-meets-the-block-point)).

Ending a slice at an event the guest makes, rather than at `latency` ahead of it, was postponed here
until esp32sim let a callback stop `run` (#229, P4), and is the decision below.

## The guest's first event ends its slice, not the latency ahead of it

Status: decided (#424)

An event sets the block point to its `t + latency`, and a slice that goes on past it makes the peer's
answer late. Up to #424 the run loop kept every slice within `latency` while no event was
unacknowledged, 10 000 slices per emulated second with `bt`'s 100 µs. From mikroverk/esp32sim#511 on
a callback can ask `run` to return at the end of the round it is called in, so the callbacks ask at the
first event (`runner/src/event_stop.rs`), and the slices are as long as their other ends let them be:
1 000 per emulated second in an idle `bt` run, for 18 to 35 % less runner CPU on CI's x86-64
runner and 26 to 44 % on an M2 Pro
([stage 0 findings](../stage0-findings.md#slices-that-end-at-an-event)).

These bounds stay:

- **The next whole millisecond, the queued inputs, the paced bytes, `quiet_until` and the end of the
  run.** The millisecond is a promise of the protocol of its own (decision above), and no event of the
  guest announces the others.
- **`latency`, where the request comes too late or not at all.** A `latency` of 384 bus cycles or less may
  pass within one round. The ESP32-S31's GPIO changes reach the board after `run`, and so does an output
  the P4 enables at the level its pad already had, so neither gives a request. With `--wifi` and
  `--wifi-sta`, esp32sim queues a station's frame and notes a join without calling the host; the run
  loop finds them at a slice's end, and `eth_tx` is promised within `latency` of the frame (protocol
  5.15). The default `latency` of a Wi-Fi run is long enough that the bound cuts no slice there, so
  keeping it costs those runs nothing; `bt` and `wifi` together keep the 100 µs slices.

`CardBoard`, which #424 also named, gets no request: it is the board of a run without a peer, which has
no block point. Nor do `SocketBoard`'s records that are no events, an `sd_op`, an I2C transfer, a frame
of the RGB panel.

**Rejected:** a stop at every recorded event, because only the first one unacknowledged sets the block
point. The later ones would cut a UART message into a slice per round, for turns that come no sooner.

**Rejected:** dropping `latency` for every run and stamping an `eth_tx` up to a millisecond late, since a
test that sets a short `latency` for the network would lose what it asked for. **Postponed:** a callback
for the relay's frames, which would be an upstream request; nothing measured needs it.

**Rejected:** the request on the P4 for the GPIO changes a callback does bring, as the issue's "every
chip" reads, because an output enabled at its level would then be stamped up to a millisecond late for
a peer with a shorter `latency`, where it was `latency` before. The slices it would save cost little
there: the P4 has no Bluetooth in the runner, and the harness's line models have a `latency` of 1 ms.

## A guest that polls a slow SD card may be stalled, when the test asks for it

Status: decided (#431), implemented (#437)

A driver that polls the card through an `sd_card.delay(...)` keeps a core
busy for all of it, 160 million guest instructions per second of delay on the classic ESP32 at 160 MHz. The
card is the runner's model and knows the cycle it answers at, so the run loop can let that time pass with no
instruction run: after a transaction that got nothing but busy or idle bytes because of the delay, the cores
and the bus go on to the card's answer, the next device deadline, the next core timer or the slice's end,
whichever is first. A prototype on the classic ESP32 was measured ([stage 0
findings](../stage0-findings.md#polling-a-slow-sd-card)), and it was worth having:

- It saves 98.9 % of the instructions a delay adds to ESP-IDF's `sdspi` example, with 20 ms and 200 ms
  reads and with 120 ms writes, and 99.2 % at 240 MHz with 20 ms reads; the bar was 80 %.
- The firmware sees the same card. In the `sdspi` example no console line and no hit moved by more than 27 µs,
  the driver's 1 s timeout came 0.2 ms later, at 1.0004 s, and tasks on both cores, an `esp_timer`, a UART
  model's bytes and HCI packets kept their times. The driver goes on polling at least once a millisecond,
  since a slice ends there, so "a firmware polling it sees time pass between its transactions" still holds
  ([above](#sd-faults-are-the-peers-rules-applied-by-the-card-on-the-buss-clock)).
- It needs nothing from esp32sim: `Machine::stop_request`, `Core::advance_cycles`,
  `SocBus::next_deadline`, `Machine::idle_chunk` and `sync_irq` are public at `60e94fc`.

**Opt-in, off by default.** A loop that polls the card once a turn and does other work in between is
stalled at every turn and gets less of that work done: with 90 µs of work a turn, a fifth. The number of SPI
transactions and the instruction count change too, for every test that delays the card. The switch is a
marker, `@pytest.mark.sd_card_stall`, for a test, its class or its module, which gives the runner an option
`--sd-stall`: whoever writes the test knows whether its firmware waits for the card in a driver or in a
loop of its own.

**Only for polls close together.** Two polls of one wait more than a limit apart, stalls left out, are not
followed by a stall. The limit is 2400 CPU cycles, one for every chip (`card_wait::LIMIT`). It does not make the
stall safe to have on by default, as a loop with 434 cycles of work a turn polls nearly as often as the driver does
and lost up to 97 % of its turns.

**What the implementation changed** ([measurements](../stage0-findings.md#stalling-a-guest-that-polls-a-slow-sd-card)):

- The prototype's limit was a time, 15 µs. ESP-IDF's driver takes 1216 cycles from poll to poll on the classic ESP32
  whatever its clock, so at 80 MHz it polls 15.2 µs apart and would never have been stalled. As 2400 cycles, which is
  15 µs at 160 MHz, the limit holds at 80, 160 and 240 MHz, on the S3 (2176 cycles), the C3 (1792) and the C6
  (1920), and with Arduino-ESP32's `SD` library (128), and leaves alone every loop with 1446 cycles of work a turn or
  more, on each chip.
- An interrupt the firmware has masked for now ends a stall as well as one it would take at once: a driver that
  polls in a critical section would take it when it leaves, and its time is part of what the test sees.
- The RISC-V chips have no CCOMPARE. In esp32sim every timer that can interrupt their core is a device's, SYSTIMER's
  among them, and `SocBus::next_deadline` has it.
- The marker does nothing on the ESP32-P4 and the ESP32-S31, which have no card slot in the runner, nor on the
  serial backend, and a test that has it is not refused there, so that one suite can run on several chips and boards.

No stall under `--realtime`, whose guest keeps pace with the wall clock and has nothing to save.

**Rejected:** a limit per chip, because one number does for all four; and one in time that follows the clock's setting
some other way, because a turn of a driver is a number of instructions, which cycles say directly.

**Rejected:** asking for no stall for a while after a refused one, which saves the 2 to 4 % of CPU time that the
slices cut in vain cost beside a busy second core, because it puts off the stalls of the firmware the marker is for: a
hold-off of 50 µs ran 9 % more instructions beside other tasks and 13 % more beside a UART model.

**Rejected:** a pytest option, or the runner's alone, because it would change every test of the run that
delays the card, and which tests can bear the stall is known test by test; and an argument of
`sd_card.delay(...)`, because the stall depends on how the firmware waits, which is the same for every
rule of the test, not on the rule.

**Rejected:** recognising the polling loop in the guest's code, because it differs per driver, version and
compiler, and the card's own transactions say the same for all of them.

**Rejected:** shortening the delay the test asked for, because the delay is what the test is about: the
firmware's timeouts, and what else it gets done meanwhile, depend on it.

**Rejected:** the stall by default with the limit on the distance alone, for the tight loops above; and the stall
behind an environment variable, because an option nobody is told of is code to keep
without a user.

**The run says how often it stalled (#441).** `stats` has `sd_stall`, the number of stalls and their time, an optional
object like `wifi`: there whenever the runner was given `--sd-stall`, zeros included, so that a marker that stalled
nothing shows in the test's report as `SD card stall: never`. Before, a run the stall had saved a minute of polling
and one it never came in looked the same but for a line of the runner's log.

**Rejected:** a total of the delays beside the stalled time, because a delay ends early with the power, with
the card or when the driver gives up, and the report already lists each rule's operations with their delays.

**Rejected:** a warning or a failure for a marker that never stalled, because one suite runs on several chips and
firmware versions, and the marker may have nothing to do on some of them.
