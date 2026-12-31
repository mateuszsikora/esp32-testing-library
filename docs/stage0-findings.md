# Stage 0: unmodified ESP-IDF images on the classic ESP32 in esp32sim

The question stage 0 answered: can esp32sim run an unmodified release image of a dual-core ESP-IDF
application with PSRAM, fast enough to test against, and where does it stop? This is the evidence
behind the dependency table in the specification
([#1](https://github.com/mateuszsikora/esp32-testing-library/issues/1)). It is a record of what was
measured, so it is amended by measuring again, not by argument.

Measured on 2026-10-29, locally, on an Apple silicon Mac (arm64, macOS), which other work was
sharing.

## Inputs

| What | Version |
|---|---|
| esp32sim, upstream | `main` at [`2e36224d34decc2fc9d2bba5fa4c5fdf2171b0a6`](https://github.com/mikroverk/esp32sim/tree/2e36224d34decc2fc9d2bba5fa4c5fdf2171b0a6) (2026-10-27). Release v0.3.0 refuses `--psram-mb` on the classic ESP32 ("--psram-mb is not available on the classic ESP32") |
| esp32sim, with the revision fix | [`165f56a9cf0f211669ce282bdce9426f821b1ec4`](https://github.com/mateuszsikora/esp32sim/commit/165f56a9cf0f211669ce282bdce9426f821b1ec4): upstream plus [mikroverk/esp32sim#322](https://github.com/mikroverk/esp32sim/pull/322) |
| Mask ROM | `esp32_rev300_rom.elf` from esp-rom-elfs `20260528`, SHA-256 `920b70635440517866aab2230964a570d2cf2b676658d93c52fbac108c1cca31` |
| ESP-IDF | v5.3.6, image `espressif/idf:v5.3.6@sha256:cee52f0c4fdaf088992a7a739f5993154e95cf1d3ab61c24f5b40e6d56a3a070` |
| The production images | The production release image, of an application not in this repository: dual-core at the default 160 MHz, PSRAM, Bluetooth Classic SPP, a cellular modem over UART through esp_modem and PPP, an SD card over SPI, and deep sleep; built with `CONFIG_ESP32_REV_MIN_3`. Also its replay image, a variant that replays a recorded session from the SD card instead of using Bluetooth |
| Public firmware | ESP-IDF v5.3.6 `examples/get-started/hello_world` (as is, with `CONFIG_ESP32_REV_MIN_3=y`, and with `CONFIG_SPIRAM=y`), `examples/bluetooth/bluedroid/classic_bt/bt_spp_initiator` and `examples/storage/sd_card/sdspi` unmodified, and this repository's `tools/cryptobench` and `tools/deepsleep` |

Both esp32sim builds carry one local change, needed only because the local Rust 1.93 lacks a newer
name; it changes no behaviour:

```diff
--- a/esp-soc/src/nat.rs
+++ b/esp-soc/src/nat.rs
-        counter.try_update(Ordering::Relaxed, Ordering::Relaxed, |n| (n < MAX_CONNECTS).then_some(n + 1)).ok().map(|_| Self(counter))
+        counter.fetch_update(Ordering::Relaxed, Ordering::Relaxed, |n| (n < MAX_CONNECTS).then_some(n + 1)).ok().map(|_| Self(counter))
```

The production images are built for v3.0, so they boot only on the build with the revision fix; the
gaps below are reproduced on upstream.

## Results

Instruction counts are core 0 + core 1; the instruction rate is for both cores together, as esp32sim
reports it. Every run is deterministic: six runs of each `tools/cryptobench` build executed the same
number of instructions to the instruction.

| Run | esp32sim | Emulated | Wall | Instructions | Minsn/s | Outcome |
|---|---|---|---|---|---|---|
| `tools/cryptobench`, accelerators on | upstream | 60 s | 7.0–9.5 s | 706 833 177 + 6 232 361 | 75–102 | Every check passes; figures under "Speed" |
| `tools/cryptobench`, accelerators off | upstream | 60 s | 31.3–34.1 s | 6 176 704 088 + 6 645 135 | 181–198 | Every check passes, and every result matches the accelerated build |
| `hello_world` with `CONFIG_SPIRAM=y`, `--psram-mb 4` | upstream | 3 s | 0.2 s | 9 544 727 + 5 041 174 | 86 | PSRAM found, tested and added to the heap (below) |
| Release image, empty NVS, no card | with fix | 60 s | 1.6 s | 70 037 356 + 9 019 168 | 50 | Boots to its diagnostic runtime and stays up |
| Release image, NVS naming a Bluetooth peer | with fix | 90 s | 76.0 s | 6 935 523 763 + 523 030 753 | 98 | Panics in the Bluetooth controller: 488 panics and resets in 90 s |
| The same, with `--ble` | with fix | 90 s | 3.1 s | 138 178 241 + 12 762 501 | 49 | No panic; 12 Bluetooth starts refused, retried with backoff |
| Replay image, no card | with fix | 600 s | 5.9 s | 236 740 911 + 24 379 202 | 44 | Runs, shuts down at 180 s, goes to deep sleep with a 2000 s timer |
| Replay image, no card | with fix | 2400 s | 10.9 s | 236 740 911 + 24 379 202 | 24 | The same counts: nothing ran after the deep sleep began |

What works on the classic chip:

- The real boot chain: mask ROM, second-stage bootloader, an OTA application at `0x20000`.
- PSRAM, shown positively by `hello_world` built with `CONFIG_SPIRAM=y`, at INFO level:
  `esp_psram: Found 4MB PSRAM device`, `esp_psram: SPI SRAM memory test OK`,
  `esp_psram: Adding pool of 4096K of PSRAM memory to heap allocator`, and a minimum free heap of
  4 462 692 bytes. The release image logs at WARN only, so for it the evidence is the absence of the
  warning IDF prints when PSRAM fails, and the fact that it runs with `--psram-mb 4`.
- NVS reads, `app_main`, every task the release image starts.
- The release image's power state machine: running with nothing answering, a shutdown, a modem
  power-off through its power key, deep sleep with a 2000 s timer.
- The VHCI interception (`--ble`): Bluedroid starts against esp32sim's virtual controller instead
  of the controller blob.
- The crypto accelerator models (SHA, AES, MPI) compute correct results: every phase of
  `tools/cryptobench` hashes its result in software, and the hashes are identical with the
  accelerators on and off (see "Speed").

## Speed

**Emulated time follows the instructions executed.** `tools/cryptobench` opens with 10 million
iterations of a loop: 80 031 103 cycles counted by the guest, which at 160 MHz is the 500.19 ms the
guest's own timer reports. So emulated time is not decoupled from the work done, and times measured
in it are consistent with each other. They are not measurements of a board: esp32sim does not model
cache timing, and its accelerator models take whatever time they take.

**CPU-bound code runs at 0.3 to 1.7 times real time; idle code runs far ahead of it.** Each
benchmark phase lasts at least 100 ms of emulated time with the accelerators on, and was timed by
the guest in emulated time and by the host in wall time from the console lines that open and close
it (`tools/benchtime.py`). A phase's result is hashed after its clock stops and after its end line
is out, so the hash is in neither time. esp32sim does not model UART transmit time: the transmit
side always reads as idle
([`esp-periph/src/uart.rs:1-2`](https://github.com/mikroverk/esp32sim/blob/2e36224d34decc2fc9d2bba5fa4c5fdf2171b0a6/esp-periph/src/uart.rs#L1-L2)),
so a line's length does not delay it. esp32sim passes the console to the host in batches, at least
once every 65 536 cycles of core 0
([`esp-soc/src/machine.rs:608`](https://github.com/mikroverk/esp32sim/blob/2e36224d34decc2fc9d2bba5fa4c5fdf2171b0a6/esp-soc/src/machine.rs#L608),
[`:759`](https://github.com/mikroverk/esp32sim/blob/2e36224d34decc2fc9d2bba5fa4c5fdf2171b0a6/esp-soc/src/machine.rs#L759),
[`:797`](https://github.com/mikroverk/esp32sim/blob/2e36224d34decc2fc9d2bba5fa4c5fdf2171b0a6/esp-soc/src/machine.rs#L797)),
which is 0.41 ms of emulated time at 160 MHz. A line can reach the host up to that much emulated
time after the guest printed it, so a phase measured between two stamps can come out up to 0.41 ms
longer or shorter than it ran: about 0.4% of the shortest phase, SHA-256 on 1 KiB at 102 ms.

Six runs of each build. Emulated times per operation are identical in every run of the same build.
Between two builds of this benchmark in which a phase's own code did not change, its time still
moved by up to 0.3%. Wall times vary more: the host's load average was 4.5 to 6.3 throughout, from
other work. Load can only lengthen the time a phase takes to run, never shorten it, so the table
gives the **best** ratio, the one least disturbed, then the median and the range. The calibration
loop, the same code in both builds, shows why: its best ratios are 1.31 and 1.32, 1% apart, while
its medians are 1.29 and 1.21. A best ratio can still be slightly high: by up to about 0.4% from the
console's batching, and by however late the host read the line that opened the phase.

| Phase | Accelerators on, per op | Emulated ÷ wall: best, median (range) | Software, per op | Emulated ÷ wall: best, median (range) |
|---|---|---|---|---|
| The calibration loop | 500.2 ms | 1.31, 1.29 (1.16–1.31) | 500.2 ms | 1.32, 1.21 (0.73–1.32) |
| SHA-256, 1 KiB | 102 µs | 0.65, 0.63 (0.59–0.65) | 522 µs | 1.64, 1.62 (1.46–1.64) |
| SHA-256, 16 KiB | 1.18 ms | 0.65, 0.63 (0.54–0.65) | 7.84 ms | 1.65, 1.61 (1.41–1.65) |
| SHA-256, 64 KiB | 4.64 ms | 0.65, 0.63 (0.45–0.65) | 31.3 ms | 1.65, 1.62 (1.40–1.65) |
| AES-128-CBC, 1 KiB | 81 µs | 0.55, 0.55 (0.53–0.55) | 452 µs | 1.37, 1.33 (1.03–1.37) |
| AES-128-CBC, 16 KiB | 1.22 ms | 0.55, 0.54 (0.44–0.55) | 7.22 ms | 1.35, 1.34 (1.05–1.35) |
| AES-128-CBC, 64 KiB | 4.85 ms | 0.55, 0.54 (0.52–0.55) | 28.9 ms | 1.39, 1.32 (1.16–1.39) |
| P-256 key generation | 100.2 ms | 0.75, 0.73 (0.44–0.75) | 98.2 ms | 0.98, 0.87 (0.68–0.98) |
| P-256 ECDH | 100.4 ms | 0.75, 0.74 (0.57–0.75) | 98.2 ms | 0.98, 0.95 (0.77–0.98) |
| P-256 ECDSA sign | 109.9 ms | 0.77, 0.75 (0.73–0.77) | 107.5 ms | 1.01, 0.97 (0.76–1.01) |
| P-256 ECDSA verify | 219.2 ms | 0.76, 0.72 (0.47–0.76) | 215.7 ms | 1.00, 0.95 (0.85–1.00) |
| RSA-2048-size `x^65537 mod n`, R² mod n recomputed each time, as for a new modulus | 7.31 ms | 0.60, 0.59 (0.53–0.60) | 61.5 ms | 1.31, 1.27 (1.16–1.31) |
| The same, R² mod n kept from the first call | 0.29 ms | 0.37, 0.37 (0.20–0.37) | 56.3 ms | 1.28, 1.23 (1.16–1.28) |
| RSA-2048-size, full 2048-bit exponent without CRT | 34.8 ms | 0.34, 0.33 (0.19–0.34) | 2320 ms | 1.32, 1.26 (0.88–1.32) |

What that means for testing:

- A test that keeps the CPU busy runs between a third of real time and 1.7 times it. It is slower
  where the firmware leans on an accelerator model: every accelerated phase's best ratio is between
  0.34 and 0.77, every software phase's between 0.98 and 1.65.
- An image that mostly waits runs much faster: the release image idling did 60 s of emulated time
  in 1.6 s, because the emulator skips ahead while both cores wait for an interrupt.
- An image in deep sleep runs faster still: the replay image did 2400 s in 10.9 s.
- So tests must measure timeouts in emulated time, never in wall time. A CPU-heavy scenario can
  take longer than it would on a board, and an idle one far less.

**What is checked.** Every mbedTLS call is checked, so no phase times an error path. SHA-256 is
checked against the one-block, two-block and million-`a` vectors of FIPS 180-2, and AES-128-CBC
against NIST SP 800-38A F.2.1. ECDH is computed from both sides, ECDSA verify must accept its own
signature and reject a changed digest, and `x^65537 mod n` must match square-and-multiply; those are
consistency checks through the same code. The independent check is the comparison between builds:
inputs come from a fixed seed, every phase's result is hashed in software (FNV-1a), and the build with
the accelerators and the build without print the same hash for every phase, in each of the six pairs
of runs (`tools/benchtime.py compare`). The exception is ECDSA verify, whose result is the return code
the call check already tests.

**Where the accelerators are used.** A trace of `esp_mpi_*` calls in the accelerated build shows the
MPI multiplier in every P-256 phase: about 3 150 calls to `esp_mpi_mul_mpi_hw_op` per key
generation, ECDH or signature, and about 6 300 per verification, each wrapped in enabling and
disabling the peripheral. P-256 therefore uses the accelerator but costs the same with it as without
it in this model, and its emulated ÷ wall ratio (best 0.75–0.77, against 0.98–1.01 in software) has
the same signature as the other accelerated phases. RSA uses the modular-exponentiation hardware,
and that part is cheap: 0.29 ms per operation once R² mod n is known. With a new modulus, most of
the 7.31 ms is computing R² mod n, which IDF v5.3.6 does in software
(`components/mbedtls/port/bignum/esp_bignum.c:197-215`, `calculate_rinv`, through
`mbedtls_mpi_mod_mpi`).

**What a TLS handshake costs**, for a client verifying a two-certificate chain:

| Handshake | Steps | Accelerators on | Software |
|---|---|---|---|
| ECDHE with an ECDSA chain | key generation + ECDH + ServerKeyExchange signature + two certificates | 100.2 + 100.4 + 3 × 219.2 ≈ 858 ms | 98.2 + 98.2 + 3 × 215.7 ≈ 844 ms |
| The same, with a client certificate (mutual TLS) | + an ECDSA signature | + 109.9 ≈ 968 ms | + 107.5 ≈ 951 ms |
| ECDHE with an RSA chain | key generation + ECDH + three RSA verifications, each under a new modulus | 100.2 + 100.4 + 3 × 7.31 ≈ 223 ms | 98.2 + 98.2 + 3 × 61.5 ≈ 381 ms |

About a second of emulated time for an ECDSA chain, and 1.1 to 1.3 s of wall time at the measured
0.75 to 0.77; about a quarter of that for an RSA chain. An RSA chain is cheaper because RSA
verification with e = 65537 is cheap in itself, as on real hardware; the accelerator model roughly
halves it again. Either is affordable in a test.

**What earlier drafts of this note got wrong**, each corrected by measuring:

- *A fixed 1.2 ms floor in the accelerator models.* Read from a benchmark that checked no results.
  Times grow with the data; 1.2 ms was the real cost of SHA-256 and AES on 16 KiB.
- *"15 to 37 times faster than real time".* That measured idle cores. CPU-bound code runs at 0.3 to
  1.7 times real time.
- *"P-256 does not use the accelerator".* It does, as the trace shows; it only costs the same.
- *1.4 ms per RSA public operation.* That was an average over 8 calls with one modulus, of which only
  the first computed R² mod n. One verification under a new modulus costs 7.3 ms; with the modulus
  reused, 0.29 ms. The same draft also credited the accelerator model with making a new-modulus
  verification eight times cheaper than software, but most of that verification is software.
- *AES-128-CBC on 64 KiB at 5.04 ms.* The result hash was computed inside the timed window; outside
  it, 4.85 ms.
- *Medians of emulated ÷ wall.* Under load, a median understates the ratio, because load only
  lengthens wall time: the calibration loop's medians differed by 6% between two builds running the
  same code. The best ratio is now the headline, with the median and range beside it.
- *Console lines reach the host the moment the guest writes them.* esp32sim passes them on in
  batches, at least every 0.41 ms of emulated time, which moves a phase's measured length by about
  0.4% at most.

## Gaps

Each gap is reproduced on public firmware on upstream esp32sim, so it can be reported without the
production images.

1. **The chip reports revision v2.0.** esp32sim hard-codes revision 2 in its eFuse model, and
   `SYSCON_DATE_REG` reads 0, so the third ECO bit IDF needs for v3.0 is missing. An image built for
   v3.0 is refused by its bootloader: `hello_world` with `CONFIG_ESP32_REV_MIN_3=y` resets 799 times
   in a 3 s run (`Image requires chip rev >= v3.0, but chip is v2.0`). Every module built on the
   ESP32-D0WD-V3 chip, such as the WROVER-E and WROOM-32E, is v3.x. Fixed in
   [mikroverk/esp32sim#322](https://github.com/mikroverk/esp32sim/pull/322), merged on 2026-10-29
   as [`8c65215`](https://github.com/mikroverk/esp32sim/commit/8c652151dd5a521249a785ca147f20a9f8eda68f).
   Rechecked on 2026-10-30 on upstream at that commit, with the same `nat.rs` change. In a 3 s run
   the same `hello_world` resets once, the power-on reset (`rst:0x1 (POWERON_RESET)`), and reports
   v3.0. The production images execute exactly the instructions they do on the fix build in the
   table above: the release image with empty NVS, 70 037 356 + 9 019 168 in 60 s; with NVS naming a
   Bluetooth peer, 6 935 523 763 + 523 030 753 in 90 s, with the same 488 panics; the same with
   `--ble`, 138 178 241 + 12 762 501; and the replay image, 236 740 911 + 24 379 202 in 600 s. The
   commit also carries [mikroverk/esp32sim#300](https://github.com/mikroverk/esp32sim/pull/300),
   which changes the virtual BLE controller; the `--ble` run is unaffected.
2. **Bluetooth Classic.** Without `--ble`, `bt_spp_initiator` panics in the controller task
   (`StoreProhibited` at `0x19c` in `btdm_rom_ref_init`, called from `r_rw_pre_main`, called from
   `btdm_controller_task`): the classic chip's controller runs partly from mask ROM and expects ROM
   state the emulator does not provide. With `--ble`, `esp_bt_controller_enable(ESP_BT_MODE_CLASSIC_BT)`
   returns `ESP_ERR_INVALID_ARG`, because esp32sim's virtual controller accepts only BLE and dual mode
   ([`esp-soc/src/ble/vhci.rs:236`](https://github.com/mikroverk/esp32sim/blob/2e36224d34decc2fc9d2bba5fa4c5fdf2171b0a6/esp-soc/src/ble/vhci.rs#L236)).
   It needs BR/EDR at the VHCI boundary and HCI forwarded to an external controller. An upstream
   issue is drafted, to follow
   [mikroverk/esp32sim#325](https://github.com/mikroverk/esp32sim/issues/325). *Since #34* it runs
   unmodified, with `--ble`'s hooks and the controller outside esp32sim: the runner's `--bt`
   forwards the guest's HCI to the harness, whose `bt` fixture is the controller, on the same air as
   the test's Bluetooth devices ([runner](features/runner-user.md#give-the-guest-a-bluetooth-controller),
   [Bluetooth peer](features/bluetooth-peer-user.md#in-front-of-the-firmware-boardbluetooth)), and
   `esp_bt_controller_enable` takes mode 2 from
   [mikroverk/esp32sim#347](https://github.com/mikroverk/esp32sim/pull/347) on (issue
   [mikroverk/esp32sim#346](https://github.com/mikroverk/esp32sim/issues/346)), merged on
   2026-11-08 as
   [`c99fb28`](https://github.com/mikroverk/esp32sim/commit/c99fb286c4378fcfa6d304b754d31e542ba3035a),
   the pin since #34. There, against an `SppPeer` named `ESP_SPP_ACCEPTOR` with the PIN `1234`, it
   finds the peer, pairs, opens the channel 1.37 s after power-on and streams to it at about
   299 kbit/s of the board's time ([validation firmware](features/validation-firmware-user.md#bt_spp_initiator)).
   Without `--ble` or `--bt` nothing changed for the controller in mask ROM; that run was not made
   again.
3. **SD card over SPI.** `examples/storage/sd_card/sdspi` makes fourteen transfers on SPI2, then
   `sdmmc_card_init failed (0x107)` and `Failed to initialize the card (ESP_ERR_TIMEOUT)`: the classic
   chip has no card model on its general-purpose SPI. esp32sim has an SD card model, wired only to the
   P4's SDMMC host. *Since #32* the runner has a card on the SPI pins, and the example runs to its end
   ([runner](features/runner-user.md#put-an-sd-card-in)).
4. **Deep-sleep timer wake.** `tools/deepsleep` sleeps with a 5 s timer, and in a 60 s run it boots
   once and never wakes, which rules out a timer running up to 12 times slow. The replay image's
   runs agree: 600 s and 2400 s execute the same instruction count. The guest also calibrates its
   slow clock to the nominal value (3 495 245 in IDF's Q13.19 format, 6.667 µs per cycle, 150 kHz),
   but that is what the guest believes, not a measurement of the emulator's timer. Rechecked on
   2026-11-07 on `8c65215`, through `esp32tl-runner` with `--max-seconds 60`: the same single boot,
   `wake cause 0`, and `stop: Halted at 60.000000 s (0.2 s wall, 0 resets)`. *Since #35* it wakes:
   reported in [mikroverk/esp32sim#331](https://github.com/mikroverk/esp32sim/issues/331), from
   another firmware, and fixed in [mikroverk/esp32sim#336](https://github.com/mikroverk/esp32sim/pull/336),
   merged on 2026-11-07 as
   [`afcfba6`](https://github.com/mikroverk/esp32sim/commit/afcfba65da0da30a35fb0a7c381854c62b92e338),
   the pin since #35. Rechecked on 2026-11-08 at that commit, the same way: 12 boots, each after the
   first with `rst:0x5 (DEEPSLEEP_RESET)` and `wake cause 4` (`ESP_SLEEP_WAKEUP_TIMER`), and
   `stop: Halted at 60.000000 s (0.8 s wall, 11 resets)`. Through the harness, a test that waits
   605 s on the board's clock sees the second boot at 5.045 s and one every 5.047 s after it, 120
   in all, in 8.5 s of wall time.
5. **External attachment.** The release image's GNSS UART reports no data and its modem UART has
   nothing on it: there is no way to put a process at the far end of a UART or a GPIO line from the
   stock CLI. Proposed in [mikroverk/esp32sim#325](https://github.com/mikroverk/esp32sim/issues/325).
6. **Board wiring.** The modem's ring indicator line (GPIO 33 on the first board) reads high with no
   modem fitted, because the board's pull-down is not modelled, so the application believes a modem
   is powered and presses its power key. That belongs in esp32tl's board profile, not in the
   emulator.
7. **Minor:** `rtc_clk_init: Bogus XTAL frequency: 8 MHz` at every boot. The guest calibrates the
   slow clock to its nominal value (gap 4), and nothing seen so far depends on the XTAL detection.
8. **Bluetooth HCI from PSRAM.** Found on 2026-11-10 on a production image built with
   `CONFIG_BT_ALLOCATION_FROM_SPIRAM_FIRST`, and reproduced on public firmware with
   `bt_spp_initiator_psram`, ESP-IDF's `bt_spp_initiator` with that option and PSRAM on, on
   `lilygo-t-a7670g-r2` at the pin `c99fb28`. Bluedroid's first command, `HCI_Reset`, is 4 bytes
   at `0x3f8010cf`, in PSRAM, and esp32sim's VHCI `Send` hook takes a packet from internal DRAM
   only on the classic ESP32, so it refuses it (`[ble] rejected invalid VHCI packet pointer, length
   or controller state`) and nothing crosses the VHCI; the S3 takes mapped PSRAM already. The fix
   belongs in esp32sim: the classic ESP32's `valid_packet_range` taking PSRAM that is mapped and
   readable, as the S3's does. *Since #180* the image gets through: the fix is
   [mikroverk/esp32sim#353](https://github.com/mikroverk/esp32sim/pull/353), merged on 2026-11-13 as
   [`3bdb958`](https://github.com/mikroverk/esp32sim/commit/3bdb9582a910974e4e025d274d6ec61e5c481be6),
   the pin since #180, on which the same image pairs, opens SPP and streams at about 299 kbit/s
   ([validation firmware](features/validation-firmware-technical.md#bt_spp_initiator_psram)).

## RTC watchdog during classic ESP32 deep sleep

On 2026-11-22, a LOLIN32 board (ESP32-D0WDQ6 rev. 1.0, 40 MHz crystal,
4 MB flash) and the peerless runner (esp32sim `357b0e5`, classic rev. 3.0 ROM) ran the same
ESP-IDF v5.5.5 binaries for each watchdog action. Boot 1 armed a 10 s timer and RWDT stage 0
for 150,000 RTC slow-clock ticks, with `WDT_PAUSE_IN_SLP` cleared. Boot 2 armed only a 1 s
timer. Each line samples both registers on entry to `app_main`, before configuring the next sleep.

With `RESET_SYSTEM`, the board reached its 10 s timer wake. The simulator took cause 9 at
1.035 s. This run gives no physical cause-9 register sample. With `RESET_RTC`, the watchdog
did end the board's sleep in about 1 s (cause 16). Both bits then read zero on the board and
one in the simulator. The watchdog-free control consistently gave cause 5, timer wake 4,
`SLEEP_EN=0` and `DG_WRAP_PD_EN=1` on both targets.

From the pin `b6d2b84` (mikroverk/esp32sim#491) on, esp32sim matches the board in both runs: the
`RESET_SYSTEM` stage resets nothing and the timer wakes the chip (cause 5), and after cause 16 both
bits read zero ([runner](features/runner-technical.md#deep-sleep-on-each-chip)).

**Board UART0 (host seconds since EN reset), `RESET_SYSTEM`**

```text
0.298 PROBE boot=1 reset=1 wake=0 STATE0=0x20300000 SLEEP_EN=0 DIG_PWC=0x00020000 DG_WRAP_PD_EN=0
10.503 PROBE boot=2 reset=5 wake=4 STATE0=0x20300000 SLEEP_EN=0 DIG_PWC=0xc0020000 DG_WRAP_PD_EN=1
11.782 PROBE boot=3 reset=5 wake=4 STATE0=0x20300000 SLEEP_EN=0 DIG_PWC=0xc0020000 DG_WRAP_PD_EN=1
```

**esp32sim, `RESET_SYSTEM`**

```text
PROBE boot=1 reset=1 wake=0 STATE0=0x00000000 SLEEP_EN=0 DIG_PWC=0x00020000 DG_WRAP_PD_EN=0
esp32tl-runner: chip reset at 1.034831 s, cause 0x9
PROBE boot=2 reset=9 wake=0 STATE0=0x80000000 SLEEP_EN=1 DIG_PWC=0xc0020000 DG_WRAP_PD_EN=1
esp32tl-runner: chip reset at 2.069350 s, cause 0x5
PROBE boot=3 reset=5 wake=4 STATE0=0x00000000 SLEEP_EN=0 DIG_PWC=0xc0020000 DG_WRAP_PD_EN=1
```

**Board UART0 (host seconds since EN reset), `RESET_RTC`**

```text
0.298 PROBE boot=1 reset=1 wake=0 STATE0=0x20300000 SLEEP_EN=0 DIG_PWC=0x00020000 DG_WRAP_PD_EN=0
1.472 PROBE boot=2 reset=16 wake=0 STATE0=0x20300000 SLEEP_EN=0 DIG_PWC=0x00020000 DG_WRAP_PD_EN=0
2.750 PROBE boot=3 reset=5 wake=4 STATE0=0x20300000 SLEEP_EN=0 DIG_PWC=0xc0020000 DG_WRAP_PD_EN=1
```

**esp32sim, `RESET_RTC`**

```text
PROBE boot=1 reset=1 wake=0 STATE0=0x00000000 SLEEP_EN=0 DIG_PWC=0x00020000 DG_WRAP_PD_EN=0
esp32tl-runner: chip reset at 1.034831 s, cause 0x10
PROBE boot=2 reset=16 wake=0 STATE0=0x80000000 SLEEP_EN=1 DIG_PWC=0xc0020000 DG_WRAP_PD_EN=1
esp32tl-runner: chip reset at 2.069211 s, cause 0x5
PROBE boot=3 reset=5 wake=4 STATE0=0x00000000 SLEEP_EN=0 DIG_PWC=0xc0020000 DG_WRAP_PD_EN=1
```

## CASIC answers of an L76K

On 2026-11-25, `tools/casic_probe` ran on a LilyGO T-A7670G R2 (ESP32 rev. 3.1) and the L76K on
its `uart.gnss` route (UART2, 9600 8N1), whose `$PCAS06,0` gave `SW=URANUS5,V5.3.0.0`, indoors
and without a fix. It wrote CASIC frames to the receiver and stamped what came back, a byte at a
time, against the end of each write (`uart_wait_tx_done`); the console is in
`tools/casic_probe/l76k.txt`, without its NMEA but for the epoch of the example below. What esp32tl's GNSS receiver model answers follows from it
([models](features/models-user.md#what-it-hears)).

| Frames written | Answer, every time | First byte of the answer after the write's end |
|---|---|---|
| CFG-PRT query `BA CE 00 00 06 00 00 00 06 00`, 20 | Two CFG-PRT frames, then ACK-ACK `BA CE 04 00 05 01 06 00 00 00 0A 00 05 01` | 40.03 to 40.28 ms in the gap after an epoch's sentences; 61 to 295 ms when written during them |
| The same with a bad checksum, 5 | ACK-NAK `BA CE 04 00 05 00 06 00 00 00 0A 00 05 00` | 2.587 to 2.628 ms |
| CFG `0x06 0x7F`, which the specifications do not define, 3 | ACK-NAK | 2.587 to 2.590 ms |
| Two CFG-PRT queries in one write, 3 | Each its two CFG-PRT frames and ACK-ACK | |
| AID-INI, 56 bytes, nothing valid, 5; with the receiver's own GPS time valid, 5 | ACK-ACK `BA CE 04 00 05 01 0B 01 00 00 0F 01 05 01` | 2.576 to 2.579 ms; once 378 ms, written during an epoch |
| AID-INI with a bad checksum, 3 | ACK-NAK `BA CE 04 00 05 00 0B 01 00 00 0F 01 05 00` | 2.576 to 2.577 ms |
| MSG-GPSEPH, 72 zero bytes, 3 | ACK-ACK `BA CE 04 00 05 01 08 07 00 00 0C 07 05 01` | 2.579 to 2.580 ms |

A byte is stamped once it has been received, 1.042 ms of line time after its start bit at 9600
baud, so the answers started 1.53 to 1.59 ms after the frame's last stop bit. Written while the
receiver was sending an epoch's sentences, a frame was answered only after the last of them, the
`$GPTXT` that ends the epoch: in the example at 28.54 s of the log, the query's write ended during
`$GNRMC`, and the answer came after the `$GPTXT` three sentences later. Every frame was answered, and
each answer named the frame's class and id, then two zero bytes. The probe sends no command that
saves the receiver's configuration: no CFG-CFG, `$PCAS00` or CFG-RST.

## Idle skip on the classic ESP32

On 2026-12-13, `tools/idle_skip/measure.py` compared two builds of the same runner source (#402),
one against esp32sim `dbd421a` and one against `b6d2b84`, which has mikroverk/esp32sim#489: the
classic ESP32's idle steps go to the next deadline instead of 512 CPU cycles each
([runner](features/runner-technical.md#where-the-host-time-goes-on-the-classic-esp32)). Each
workload ran three times with each runner, in alternating pairs, on an Apple M2 Pro laptop under
other work (load average 5 to 6, 12 cores); the images are this repository's, built in the pinned
v5.3.6 container. The table gives the median of the runner's user CPU seconds over the emulated
seconds. Every run of a workload had the same guest instructions, end time, slices and console, with
either runner.

| Workload | Emulated s | Guest instructions | Slices | CPU s per emulated s, `dbd421a` | `b6d2b84` | Change |
|---|---:|---:|---:|---:|---:|---:|
| `idle`: `hello_world`, its 10 s countdown and restart over and over | 300 | 203 241 809 | 300 027 | 0.0227 | 0.0072 | −68.2 % |
| `modem`: `mqtt_session` with the modem model, PPP and an MQTT session kept alive, no `wifi` | 120 | 73 929 428 | 121 204 | 0.0227 | 0.0073 | −68.1 % |
| `bt`: `bt_spp_initiator` with `bt` and no peer: one 38.4 s inquiry, then idle | 60 | 37 976 084 | 600 031 | 0.0297 | 0.0142 | −52.2 % |
| `wifi`: `http_request` on the harness's access point, a GET every 10 s or so | 60 | 95 972 091 | 60 002 | 0.0347 | 0.0197 | −43.3 % |

- **The skip is the whole difference.** A third build at `b6d2b84` with `idle_skip_limit`
  returning 0, patched locally and not kept, used as much CPU as `dbd421a` on all four workloads
  (one pair each: 0.0236, 0.0236, 0.0308 and 0.0360 s per emulated second).
- **`wifi` gains too.** The Wi-Fi MAC keeps the 512-cycle chunk only while it is clocked, and the
  station's modem sleep gates its clock between beacons. A build that printed each write to DPORT
  `WIFI_CLK_EN` (`esp32/src/periph.rs:1145-1148`) saw 5 762 writes in the `wifi` run's 60 s, 2 298
  of them leaving the clock off.
- **With `bt` the slices bound the gain.** The peer's 100 µs `latency` makes 10 000 slices per
  emulated second, against 1 000 without it. The same `bt` run with a `latency` of 1 ms
  (`ESP32TL_IDLE_BT_LATENCY_NS=1000000`; other HCI timing, so other instructions: 37 974 941) used
  0.0108 s per emulated second at `b6d2b84` against 0.0157 with 100 µs in the run that followed
  it: the 9 000 extra slices cost about 0.5 µs each, a third of the runner's CPU on this workload.
  At 1 000 slices per second that cost would be about 7 % of the idle workload's CPU (estimated
  from it, not measured).
- #229's entry P3 gave −8.7 % for the skip, with esp32sim's chunk raised to 2²⁰ cycles, on an
  awake production image with a 1 ms Bluetooth `latency`, over 300 emulated seconds: another
  guest, with other work between its idle stretches, so the two figures do not compare. The skip
  saves only the time both cores wait.

## Native code on x86-64

On 2026-12-20, `tools/idle_skip/measure.py` compared two builds of the same runner source (#411),
one against esp32sim `85926b6` and one against `cbbc7a7`, which has mikroverk/esp32sim#502 (the
classic ESP32's and the S3's code compiled to x86-64, a block at its 32nd entry) and #503 (victim
slots for blocks the block cache would lose) ([runner](features/runner-technical.md#native-code)).
Five workloads: the four of #402 on the classic chip, and `s3`, `tools/cryptobench` built for the
ESP32-S3 with mbedTLS in software, the first 20 emulated seconds of its phases with no idle stretch.
Each ran three times with each runner, in alternating pairs, on each host, and every run of a
workload on a host had the same guest instructions, end time, slices and console with either
runner. The tables give the median of the runner's user CPU seconds over the emulated seconds,
and the blocks each runner compiled to native code (the end line's `blocks compiled`) in its first
run. Each host built its own images in the v5.3.6 container, and the guest's instructions differ a
little between the two tables; within a table every run of a workload has the same.

On CI's x86-64 runner, `ubuntu-24.04` (AMD EPYC 9V74, 4 vCPUs), in a temporary push-triggered
workflow:

| Workload | Emulated s | Guest instructions | Slices | CPU s per emulated s, `85926b6` | `cbbc7a7` | Change | Blocks compiled, `85926b6` | `cbbc7a7` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `idle` | 300 | 203 236 156 | 300 027 | 0.0108 | 0.0092 | −14.9 % | 0 | 24 526 |
| `modem` | 120 | 73 878 516 | 121 200 | 0.0108 | 0.0097 | −10.8 % | 0 | 3 051 |
| `bt` | 60 | 37 969 041 | 600 031 | 0.0195 | 0.0195 | 0.0 % | 0 | 3 417 |
| `wifi` | 60 | 96 033 039 | 60 002 | 0.0285 | 0.0247 | −13.5 % | 0 | 7 367 |
| `s3` | 20 | 4 803 101 461 | 20 000 | 3.3550 | 1.3135 | −60.8 % | 0 | 2 857 |

On an Apple M2 Pro laptop (AArch64, macOS) under other work (load average 5.5 to 7.4, 12 cores),
where both pins compile every block as it is decoded:

| Workload | Emulated s | Guest instructions | Slices | CPU s per emulated s, `85926b6` | `cbbc7a7` | Change | Blocks compiled, `85926b6` | `cbbc7a7` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `idle` | 300 | 203 241 747 | 300 027 | 0.0071 | 0.0070 | −0.9 % | 144 344 | 143 259 |
| `modem` | 120 | 73 929 428 | 121 204 | 0.0069 | 0.0065 | −6.0 % | 40 560 | 15 110 |
| `bt` | 60 | 37 975 143 | 600 031 | 0.0142 | 0.0155 | +9.4 % | 18 276 | 17 755 |
| `wifi` | 60 | 95 977 435 | 60 002 | 0.0192 | 0.0172 | −10.4 % | 75 181 | 24 681 |
| `s3` | 20 | 4 803 099 652 | 20 000 | 0.8655 | 0.8935 | +3.2 % | 10 717 | 10 651 |

- **A busy image gains the most on x86-64.** The S3 running its CPU without a pause took 61 % less
  host CPU, 2.55 times as fast, and is now 1.5 times the M2's cost instead of 3.9 times. The classic
  workloads spend most of their emulated time idle, which the skip of #402 already made cheap, so
  native code saves 11 to 15 % of what is left; `bt`'s 10 000 slices per emulated second cost
  the same with either pin.
- **On AArch64, #503 saves compiles.** Native code there is unchanged, so what moves is the victim
  slots: `modem` and `wifi` compiled about a third as many blocks as before (37 and 33 %), and the
  runner took 6 and 10 % less CPU. `idle` and `s3` compile about as many blocks as before.
- **`s3` costs about 3 % more on AArch64.** Five more pairs of `bt` and `s3` under the same load
  gave 0.0 % on `bt`, so its +9.4 % above is noise, and +3.7 % on `s3`. Builds at the merges in
  between, three pairs of `s3` each, spread it over the first-parent merges before #502 (+1.0 %),
  #502 (+1.9 %) and #503 (+1.7 %), each within about 1 % of noise. The workload never leaves the CPU, so nothing else hides the cost.
- **`XTENSA_JIT_HOT` stays at esp32sim's 32.** On the x86-64 runner, three pairs of `s3`, `wifi`
  and `idle` against 32: 0 (each block compiled as it is decoded) −2.4 %, +1.3 % and +7.3 %; 8
  −0.5 %, +2.0 % and +1.1 %; 128 +0.1 %, −1.3 % and +0.4 %. 0 compiles 3.3 to 5.8 times as many
  blocks. No value is better on every workload: 0 saves 2.4 % on `s3` and costs 7.3 % on `idle`,
  and 8 and 128 stay within about 2 % either way, so the runner leaves the variable unset.
- #229's entries P6 (+23 % runner CPU without native code, on the M2) and P1 (−7.8 % with a larger
  block cache) were measured on another guest, a production image, so the figures do not compare.

## Native loads and stores on the classic ESP32

On 2026-12-24, `tools/idle_skip/measure.py` compared the runner before and after #415, one against
esp32sim `5f5bc34` and one against `7b6559d`, which has mikroverk/esp32sim#521: compiled code on
the classic ESP32 reaches SRAM, mask ROM, RTC FAST and mapped flash through a table instead of a
helper ([runner](features/runner-technical.md#native-code)). The workloads are the four of #402 and
`crypto`, `tools/cryptobench` built for the classic chip with mbedTLS in software, the first 20
emulated seconds of its phases with no idle stretch. Each ran three times with each runner, in
alternating pairs, and every run of a workload on a host had the same guest instructions, end time,
slices and console with either runner. The tables give the median of the runner's user CPU seconds
over the emulated seconds; both runners compiled the same number of blocks.

On CI's x86-64 runner, `ubuntu-24.04` (AMD EPYC 9V45, 4 vCPUs, load average about 1), in a temporary
push-triggered workflow:

| Workload | Emulated s | Guest instructions | Slices | CPU s per emulated s, `5f5bc34` | `7b6559d` | Change | Blocks compiled |
|---|---:|---:|---:|---:|---:|---:|---:|
| `idle` | 300 | 203 236 948 | 300 027 | 0.0062 | 0.0059 | −4.8 % | 24 550 |
| `modem` | 120 | 59 082 233 | 121 204 | 0.0055 | 0.0053 | −3.0 % | 2 869 |
| `bt` | 60 | 37 968 769 | 600 031 | 0.0130 | 0.0127 | −2.6 % | 3 414 |
| `wifi` | 60 | 96 053 684 | 60 002 | 0.0187 | 0.0163 | −12.5 % | 7 362 |
| `crypto` | 20 | 3 198 795 317 | 20 000 | 0.8610 | 0.7765 | −9.8 % | 2 643 |

`scripts/check-determinism.py` on the same machine, with the runner at `7b6559d`, found its two runs
of `tests/test_determinism.py` identical.

On an Apple M2 Pro laptop (AArch64, macOS) under other work (load average 19 to 25, 12 cores):

| Workload | Emulated s | Guest instructions | Slices | CPU s per emulated s, `5f5bc34` | `7b6559d` | Change | Blocks compiled |
|---|---:|---:|---:|---:|---:|---:|---:|
| `idle` | 300 | 203 242 319 | 300 027 | 0.0085 | 0.0076 | −10.5 % | 143 261 |
| `modem` | 120 | 59 085 889 | 121 203 | 0.0067 | 0.0060 | −10.0 % | 15 025 |
| `bt` | 60 | 37 975 138 | 600 031 | 0.0175 | 0.0167 | −4.8 % | 17 755 |
| `wifi` | 60 | 95 972 019 | 60 002 | 0.0223 | 0.0213 | −4.5 % | 24 692 |
| `crypto` | 20 | 3 198 794 557 | 20 000 | 0.9225 | 0.7865 | −14.7 % | 9 626 |

- **On x86-64, `crypto` and `wifi` gain clearly.** The medians are 17.22 s of user CPU against
  15.53 s on `crypto` and 1.12 s against 0.98 s on `wifi`. `idle` gains less, 1.86 s against 1.77
  s. On `modem` and `bt` they are 0.02 s apart, two steps of the end line's resolution, so those
  two show no more than that the pin costs nothing there. The log has the medians only, not the
  single runs.
- **On the M2, `crypto`, `idle` and `modem` gain clearly.** The three runs with one runner and the
  three with the other do not overlap: 18.33 to 18.64 s of user CPU against 15.67 to 15.76 s on
  `crypto`, 2.47 to 2.60 against 2.28 to 2.32 on `idle`, 0.79 to 0.83 against 0.71 to 0.73 on
  `modem`.
- **On the M2, `wifi` gains, by an uncertain amount.** The runs do not overlap (1.31 to 1.36 s
  against 1.21 to 1.29 s), but a single pair before them, with other work beside it, gave −12.2 %.
- **On the M2, `bt` is within the noise.** The runs overlap: 0.99 to 1.10 s against 0.98 to 1.02 s.

## Idle skip on the ESP32-C3 and the ESP32-C6

On 2026-12-25, `tools/idle_skip/measure.py` compared the runner before and after #423: before, at
`9d8f36ad`, against esp32sim `7b6559d`; after, against `60e94fc`, which has mikroverk/esp32sim#526,
with a `next_deadline` on the harness's board ([runner](features/runner-technical.md#idle-time-on-the-esp32-c3-and-the-esp32-c6)),
and mikroverk/esp32sim#507, which looks the Bluetooth hooks up faster on every chip with `--bt`.
The workloads are the first 60 emulated seconds of `hello_world` (`idle`), `gatt_server` with the
Bluetooth controller on and no peer (`bt`) and `http_request` on the emulated Wi-Fi (`wifi`), each
built for both chips; and, for #507 alone, as their idle time goes as before, `gatt_server` on the S3
(`bt_s3`) and #402's `bt_spp_initiator` on the classic ESP32 (`bt`). There is no `modem` on the C3 and
the C6: `mqtt_session` is built for the classic ESP32 alone. Each ran three times with each runner,
`bt` and `bt_s3` nine times, in alternating pairs, and every run of a workload had the same guest
instructions, end time, slices and console with either runner. The table gives the median of the
runner's user CPU seconds over the emulated seconds.

On CI's x86-64 runner, `ubuntu-24.04` (4 vCPUs, load average about 1), in a temporary
push-triggered workflow, the C3 and the C6 on an Intel Xeon 6973P-C and the classic ESP32 and the S3
on an Intel Xeon 6975P-C:

| Workload | Emulated s | Guest instructions | Slices | CPU s per emulated s, `7b6559d` | `60e94fc` | Change |
|---|---:|---:|---:|---:|---:|---:|
| `idle_c3` | 60 | 20 746 999 | 60 005 | 0.1658 | 0.0043 | −97.4 % |
| `bt_c3` | 60 | 16 472 230 | 603 010 | 0.1768 | 0.0103 | −94.2 % |
| `wifi_c3` | 60 | 35 433 503 | 60 001 | 0.1835 | 0.0085 | −95.4 % |
| `idle_c6` | 60 | 20 280 987 | 60 005 | 0.0952 | 0.0040 | −95.8 % |
| `bt_c6` | 60 | 19 749 547 | 603 013 | 0.1083 | 0.0107 | −90.2 % |
| `wifi_c6` | 60 | 54 586 480 | 60 001 | 0.1113 | 0.0113 | −89.8 % |
| `bt` | 60 | 37 968 769 | 600 031 | 0.0167 | 0.0162 | −3.0 % |
| `bt_s3` | 60 | 36 743 625 | 603 010 | 0.0227 | 0.0222 | −2.2 % |

No block is compiled on the C3 and the C6 there: their native code is for AArch64 alone.

On an Apple M2 Pro laptop (AArch64, macOS) under other work (load average 14 falling to 4, 12 cores):

| Workload | Emulated s | Guest instructions | Slices | CPU s per emulated s, `7b6559d` | `60e94fc` | Change | Blocks compiled |
|---|---:|---:|---:|---:|---:|---:|---:|
| `idle_c3` | 60 | 20 748 163 | 60 005 | 0.1698 | 0.0037 | −97.8 % | 3 040 |
| `bt_c3` | 60 | 16 472 577 | 603 010 | 0.1890 | 0.0115 | −93.9 % | 2 137 |
| `wifi_c3` | 60 | 35 444 197 | 60 001 | 0.1747 | 0.0060 | −96.6 % | 3 372 |
| `idle_c6` | 60 | 20 366 296 | 60 005 | 0.0913 | 0.0028 | −96.9 % | 2 967 |
| `bt_c6` | 60 | 17 889 324 | 603 002 | 0.0997 | 0.0073 | −92.6 % | 1 995 |
| `wifi_c6` | 60 | 53 395 374 | 60 001 | 0.1020 | 0.0067 | −93.5 % | 4 062 |
| `bt` | 60 | 37 975 143 | 600 031 | 0.0133 | 0.0125 | −6.3 % | 17 755 |
| `bt_s3` | 60 | 36 743 817 | 603 010 | 0.0185 | 0.0180 | −2.7 % | 17 049 |

- **On the C3 and the C6 the gain is far outside the noise.** The closest runs are `bt_c6`'s, 5.89 to
  6.01 s of user CPU before and 0.43 to 0.44 s after.
- **It comes from the board's deadline.** A third build, at `60e94fc` with no `next_deadline` on
  `SocketBoard`, ran the same guest and saved nothing: `idle_c3` took 0.1582 s of CPU per emulated
  second against 0.1518 at `7b6559d` in the same three pairs (+4.2 %), `idle_c6` 0.0960 against
  0.0887 (+8.3 %).
- **#507 gains a little on the classic ESP32 and the S3.** Three pairs under a load average of 14 to 11
  could not tell (`bt` +6.1 %, 1.05 to 1.41 s of user CPU before and 1.01 to 1.38 s after; `bt_s3`
  −5.5 %), so the two ran nine more pairs once the load had fallen, which the table has. There `bt`
  took 0.78 to 0.82 s before and 0.75 to 0.77 s after but for one run of 0.87 s, and `bt_s3` 1.10 to
  1.15 s before and 1.07 to 1.09 s after. Nobody connects in these workloads; upstream measured more,
  −8 to −10 %, under BLE writes. The other merges between the pins are in the difference too. On
  x86-64 `bt` took 0.99 to 1.03 s before and 0.95 to 0.98 s after; `bt_s3`'s runs overlap there, 1.34
  to 1.46 s against 1.30 to 1.41 s, so its gain is within the noise.
- **The classic ESP32 pays little or nothing for the rest.** It skipped idle time already (#402), and
  now asks the board for its deadline as well. On x86-64, seven pairs of `idle` (300 s) gave 0.0073 s of
  CPU per emulated second with either runner (+0.5 %) and of `wifi` 0.0210 s (0.0 %); the deadline
  alone, against the third build, cost +1.8 % and +1.6 %, with overlapping runs. Three pairs on the
  other Xeon had given `idle` +7.0 % (0.0071 to 0.0076) and `wifi` +0.8 %, which the seven did not
  repeat.

`scripts/check-determinism.py` with the new runner found its two runs identical on each chip and each
host, over the C3's or the C6's tests of `hello_world`, `gpio_echo`, `nmea_reader`, `console_repl`,
`http_request` and `gatt_server`.

## Slices that end at an event

On 2026-12-25, `tools/idle_skip/measure.py` compared the runner before and after #424, both against
esp32sim `60e94fc`: before, at `2b44d4af`, every slice was at most the peer's `latency` long while no
event was unacknowledged; after, the guest's first event ends its slice
([runner](features/runner-technical.md#the-first-event-ends-its-slice)). The workloads are those of the
sections above. Each ran nine times with each runner, in alternating pairs; every run of a workload had
the same end time and console with either runner, and the same instructions and slices with one runner.
The table gives the median of the runner's user CPU seconds over the emulated seconds.

On CI's x86-64 runner, `ubuntu-24.04` (4 vCPUs, load average 1 to 1.5), in a temporary push-triggered
workflow, `bt` and `bt_s3` on an Intel Xeon Platinum 8370C, the other workloads of the C3 and the C6
but `wifi` on an AMD EPYC 9V45, and `idle`, `modem` and the three `wifi` on an AMD EPYC 7763:

| Workload | Emulated s | Guest instructions, before | After | Slices, before | After | CPU s per emulated s, before | After | Change |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `bt` | 60 | 37 968 769 | 37 969 156 | 600 031 | 60 061 | 0.0228 | 0.0160 | −29.9 % |
| `bt_s3` | 60 | 36 743 625 | 36 743 625 | 603 010 | 63 032 | 0.0317 | 0.0260 | −17.9 % |
| `bt_c3` | 60 | 16 472 230 | 16 472 230 | 603 010 | 63 032 | 0.0080 | 0.0052 | −35.4 % |
| `bt_c6` | 60 | 19 749 547 | 19 749 547 | 603 013 | 63 044 | 0.0087 | 0.0057 | −34.6 % |
| `idle` | 300 | 203 236 948 | 203 236 948 | 300 027 | 300 027 | 0.0118 | 0.0119 | +0.8 % |
| `modem` | 120 | 59 082 233 | 59 082 233 | 121 204 | 121 224 | 0.0104 | 0.0106 | +1.6 % |
| `wifi` | 60 | 96 053 684 | 96 053 684 | 60 002 | 60 004 | 0.0300 | 0.0305 | +1.7 % |
| `idle_c3` | 60 | 20 746 999 | 20 746 999 | 60 005 | 60 005 | 0.0040 | 0.0040 | 0.0 % |
| `wifi_c3` | 60 | 35 433 503 | 35 433 503 | 60 001 | 60 002 | 0.0135 | 0.0135 | 0.0 % |
| `idle_c6` | 60 | 20 280 987 | 20 280 987 | 60 005 | 60 005 | 0.0038 | 0.0038 | 0.0 % |
| `wifi_c6` | 60 | 54 586 480 | 54 586 480 | 60 001 | 60 002 | 0.0175 | 0.0177 | +1.0 % |

On an Apple M2 Pro laptop (AArch64, macOS) under other work (load average 9 to 60, 12 cores), three
workloads at a time:

| Workload | Emulated s | Guest instructions, before | After | Slices, before | After | CPU s per emulated s, before | After | Change |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `bt` | 60 | 37 975 143 | 37 974 564 | 600 031 | 60 061 | 0.0162 | 0.0103 | −36.1 % |
| `bt_s3` | 60 | 36 743 817 | 36 743 817 | 603 010 | 63 032 | 0.0235 | 0.0173 | −26.2 % |
| `bt_c3` | 60 | 16 472 577 | 16 472 577 | 603 010 | 63 032 | 0.0123 | 0.0080 | −35.1 % |
| `bt_c6` | 60 | 17 889 324 | 17 889 324 | 603 002 | 63 031 | 0.0077 | 0.0043 | −43.5 % |
| `idle` | 300 | 203 241 782 | 203 241 782 | 300 027 | 300 027 | 0.0074 | 0.0076 | +2.2 % |
| `modem` | 120 | 59 630 150 | 59 630 150 | 121 203 | 121 223 | 0.0052 | 0.0053 | +3.2 % |
| `wifi` | 60 | 95 977 435 | 95 977 435 | 60 002 | 60 004 | 0.0217 | 0.0220 | +1.5 % |
| `idle_c3` | 60 | 20 748 163 | 20 748 163 | 60 005 | 60 005 | 0.0040 | 0.0040 | 0.0 % |
| `wifi_c3` | 60 | 35 444 197 | 35 444 197 | 60 001 | 60 002 | 0.0075 | 0.0070 | −6.7 % |
| `idle_c6` | 60 | 20 366 296 | 20 366 296 | 60 005 | 60 005 | 0.0030 | 0.0030 | 0.0 % |
| `wifi_c6` | 60 | 53 395 374 | 53 395 374 | 60 001 | 60 002 | 0.0087 | 0.0085 | −1.9 % |

- **With `bt`, a tenth of the slices, and 18 to 35 % less CPU on x86-64, 26 to 44 % on the M2.** Of the
  10 000 slices per emulated second, about 1 000 are left, the milliseconds. On x86-64 no run after took
  as long as the shortest before, on any chip: 0.93 to 0.96 s of user CPU against 1.35 to 1.41 s for
  `bt`, 1.51 to 1.57 against 1.86 to 1.93 for `bt_s3`, 0.28 to 0.33 against 0.47 to 0.54 for `bt_c3`, 0.33
  to 0.39 against 0.50 to 0.58 for `bt_c6`. On the M2 that holds for `bt` and `bt_c6`. The host's load
  moved during its `bt_s3` and `bt_c3`, whose runs overlap (0.93 to 1.28 s against 1.14 to 1.73 s, and
  0.27 to 0.59 s against 0.49 to 0.97 s), so their percentages there are less certain; three pairs
  before these gave `bt_c3` −47.2 % and `bt_s3` +0.8 %, with one pair of `bt_s3` before those at −11.7 %.
- **Without `bt`, nothing is saved.** Their peers' `latency` is the millisecond that ends every slice
  anyway, or there is none. On x86-64 the classic chip's three may cost 1 to 2 % more: the runs overlap,
  but only just (`idle` 3.46 to 3.57 s before and 3.54 to 3.66 s after, `wifi` 1.78 to 1.82 s and 1.81 to
  1.84 s). What costs it was not looked into. On the C3 and the C6 the medians are at most 1 % apart, and
  on the M2 the runs of each overlap widely.
- **On the classic ESP32 `bt` ran a few hundred instructions more or fewer of 38 million**, 387 more
  with CI's images and 579 fewer with the M2's. A slice's end cuts the round its two cores run in, so
  fewer slices interleave them otherwise; the end time and the console are the same. On the other chips
  the counts are equal.

The suite's tests of `bt`, Wi-Fi, the modem, UART and GPIO that ran on the M2, those with
images built there, passed alike with both runners. Their logs differ by what differs between any two
runs (a `Date:` header, Wi-Fi traffic with a real server, `stop` or `signal` as a test ends at time 0)
and by the time the classic ESP32's `bt` tests end at, 1 µs later.

## Polling a slow SD card

On 2026-12-27 (#431), what a delay of the SD card costs a firmware whose driver polls the card, and what a
runner saves that has the guest's cores stand still while the card cannot answer. The workloads run ESP-IDF's
unmodified `sdspi` example to its end, whose last line is `main_task: Returned from app_main()`: `sd` without
a rule, `sd_read20` and `sd_read200` with each of its 8 block reads 20 ms and 200 ms late, `sd_write120` with
the card busy for 120 ms after each of its 11 block writes; `_240` is the example built for a CPU at 240 MHz
instead of 160, and `_s3`, `_c3` and `_c6` are it on those chips. Both runners are the source at 246fc91e
(#430), against esp32sim `60e94fc`: as it is, and with the prototype, `tools/sd_poll/stall.patch` at `9e59ed72`, turned on.
Three runs each on an Apple M2 Pro laptop (AArch64, macOS) under other work, the C6's image from a local
ESP-IDF v5.5.5. Every run with one runner was the same but for its CPU time, whose median is given.

| Workload | Last line at | Guest instructions | User CPU s | With the stall: last line at | Guest instructions | User CPU s |
|---|---:|---:|---:|---:|---:|---:|
| `sd` | 0.112 s | 6 781 328 | 0.10 | 0.112 s | 6 781 328 | 0.10 |
| `sd_read20` | 0.272 s | 32 392 681 | 0.41 | 0.272 s | 7 073 526 | 0.09 |
| `sd_read200` | 1.712 s | 262 990 642 | 3.10 | 1.712 s | 9 615 848 | 0.15 |
| `sd_write120` | 1.432 s | 218 138 569 | 2.61 | 1.432 s | 9 013 082 | 0.13 |
| `sd_240` | 0.110 s | 7 636 625 | 0.10 | 0.110 s | 7 636 625 | 0.08 |
| `sd_read20_240` | 0.270 s | 46 045 191 | 0.47 | 0.270 s | 7 935 028 | 0.08 |
| `sd_s3` | 0.075 s | 8 332 667 | 0.10 | | | |
| `sd_read20_s3` | 0.235 s | 46 736 773 | 0.42 | | | |
| `sd_c3` | 0.077 s | 4 533 109 | 0.06 | | | |
| `sd_read20_c3` | 0.237 s | 30 154 089 | 0.26 | | | |
| `sd_c6` | 0.079 s | 4 824 968 | 0.05 | | | |
| `sd_read20_c6` | 0.239 s | 30 432 848 | 0.29 | | | |

- **A second of delay costs a second of the CPU at its full rate**, an instruction per cycle of the CPU clock
  the firmware set: 160 million at 160 MHz on the classic ESP32, for reads and for writes alike, on the C3 and
  on the C6, and 240 million at 240 MHz on the classic ESP32. On the S3 it is 240 million, as esp32sim runs
  that chip at 240 MHz whatever the firmware sets (this image sets 160). An idle second costs the classic chip
  0.7 million (`idle`, above). The driver looks at the card every 7.6 µs on the classic ESP32 (5.1 at 240
  MHz), 9.1 on the S3, 11.2 on the C3 and 12.0 on the C6 (medians, by the prototype's log).
- **The prototype saves 98.9 % of what the delay adds**, in all three workloads at 160 MHz, and 99.2 % at 240:
  a second of delay then costs 1.7 to 1.9 million instructions. It stalls the classic ESP32 only. After a
  transaction that got nothing but busy or idle bytes because of a delay, the round ends, and every core's
  cycle counter and the bus go on to the card's answer, the next device deadline, the next CCOMPARE or the
  slice's end, whichever is first, with no instruction run; not while a second core runs or an interrupt is
  pending.
- **With the patch in and not turned on, every run is what it was**: the twelve workloads ran the same
  instructions and slices, and printed the same lines at the same times.

What the firmware can notice, the stall on against off, on the classic ESP32. The last five rows are
`tools/sd_poll`, which reads four blocks 100 ms late each through ESP-IDF's driver while something else
goes on, with a 1000 Hz FreeRTOS tick; twice with each runner, the two runs alike:

| Check | Without the stall | With it |
|---|---|---|
| `sdspi`: console text, `CardFault.hits`, image | | the same in every workload |
| `sdspi`: when a line came, when a hit came | | moved by 26.4 µs and 22.7 µs at most (at 160 MHz 22.0 and 20.0) |
| `sdspi`: the time from one line to the next, from one hit to the next | | moved by 11.2 µs and 3.5 µs at most |
| The driver's 1 s timeout, a read 1.5 s late | fails 1.000163 s after the read starts | 1.000376 s |
| `tests/test_sdspi.py`, 27 tests | pass | pass |
| `test_sd_card_faults` twice, by `scripts/check-determinism.py` | identical | identical |
| A task of higher priority on the same core, every 5 ms | 80 wakes, at most 43 µs late | 80, 38 µs |
| The same on the other core | 80 wakes, at most 1009 µs late | 80, 1009 µs |
| An `esp_timer` callback every 700 µs | 572, at most 7 µs late | 572, 6 µs |
| Bytes of a UART model at 9600 baud, echoed by a task | 44, echoed 18 to 19 µs after | 44, 18 to 19 µs |
| HCI commands every 5 ms, with `bt`, to their answers | 79, 985 to 991 µs | 79, 987 to 991 µs |

With a task that computes on the other core without a pause, no stall came: 151 629 639 instructions
and 388 714 units of its work either way.

**It harms a loop that polls the card once a turn and works in between.** `tools/sd_poll`'s `loop` waits
for one read 100 ms late that way, a transaction of the driver's and a fixed piece of other work per turn:

| Other work a turn | From one poll to the next | Turns in the 100 ms | With the stall | With the stall for polls at most 15 µs apart |
|---:|---:|---:|---:|---:|
| none | 7.6 µs | 12 816 | 303 | 303 |
| 0.9 µs | 8.8 µs | 11 487 | 303 | 303 |
| 2.7 µs | 10.4 µs | 9 512 | 303 | 303 |
| 9 µs | 16.8 µs | 5 940 | 303 | 5 940 |
| 27 µs | 34.8 µs | 2 866 | 203 | 2 866 |
| 90 µs | 98 µs | 1 020 | 203 | 1 020 |
| 271 µs | 278 µs | 360 | 202 | 360 |

- Stalled at every turn, a loop that did 90 µs of work a turn got a fifth of it done.
- **The distance between two polls tells a loop with real work from a driver, not a tight loop from one.**
  With a limit of 15 µs the four driver scenarios of `tools/sd_poll` still ran 10.6 to 13.9 million
  instructions instead of 72 to 74 million, or as many as before beside the busy core, and
  `tests/test_sdspi.py` passed. But ESP-IDF's driver is 5.1 to 12.0 µs from poll to poll, depending on the
  chip and its clock, and a loop with 2.7 µs of work of its own is 10.4 µs apart: it lost 97 % of its turns.
  Arduino-ESP32's `SD` library, which polls a byte at a time, was read and not measured.

The decision is in [`docs/decisions/runner.md`](decisions/runner.md#a-guest-that-polls-a-slow-sd-card-may-be-stalled-when-the-test-asks-for-it),
and the runner's `--sd-stall`, which came of it, is measured next.

## Stalling a guest that polls a slow SD card

On 2026-12-31 (#437), the runner's `--sd-stall` ([how it works](features/runner-technical.md#a-guest-that-polls-a-delayed-card))
against the runner before it, at `9d6ddcc1`, both with esp32sim `cb4bdb4`. The workloads are those of
[polling a slow SD card](#polling-a-slow-sd-card), and `sd_80` and `sd_read20_80`, the example built for a CPU at
80 MHz. Three pairs of runs each on an Apple M2 Pro laptop (AArch64, macOS), the C6's image from a local ESP-IDF
v5.5.5. Every run with one runner was the same but for its CPU time, whose median is given.

**With the stall off nothing changed**: each of the fourteen workloads ran the same instructions and slices, and
printed the same lines at the same times, as with the runner before. Those without a rule did so with it on, too.

| Workload | Guest instructions, no stall | With it | Of what the delay adds, saved | User CPU s per emulated s, no stall | With it | A line came later by | A hit came later by |
|---|---:|---:|---:|---:|---:|---:|---:|
| `sd_read20` | 32 392 685 | 7 078 578 | 98.8 % | 1.07 | 0.23 | 22.0 µs | 19.2 µs |
| `sd_read200` | 262 990 646 | 9 617 303 | 98.9 % | 1.39 | 0.06 | 18.0 µs | 16.4 µs |
| `sd_write120` | 218 138 573 | 9 012 666 | 98.9 % | 1.45 | 0.07 | 20.0 µs | 18.0 µs |
| `sd_read20_240` | 46 045 192 | 7 935 008 | 99.2 % | 1.50 | 0.27 | 26.7 µs | 22.9 µs |
| `sd_read20_80` | 18 742 360 | 6 208 071 | 97.8 % | 0.67 | 0.27 | 12.0 µs | 9.6 µs |
| `sd_read20_s3` | 46 736 770 | 8 878 043 | 98.6 % | 1.27 | 0.30 | 40.8 µs | 35.5 µs |
| `sd_read20_c3` | 30 154 088 | 4 911 966 | 98.5 % | 0.83 | 0.17 | 6.0 µs | 5.2 µs |
| `sd_read20_c6` | 30 436 270 | 5 263 507 | 98.3 % | 0.77 | 0.17 | 88.0 µs | 76.8 µs |

The shifts are the most any line or hit moved; they add up over the eight reads or eleven writes, each of which ends
within a poll of where it did. The console's text, the rule's hits and the image were the same.

**The limit is a number of CPU cycles, 2400, not a time.** ESP-IDF's driver takes the same cycles from one poll
to the next at every CPU clock, so the prototype's 15 µs, which is 2400 cycles at 160 MHz, would have stalled nothing at
80 MHz. The distances, by `tools/sd_poll/gaps.patch` with no stall:

| Driver | CPU | Median | 99 % | Longest | Median in CPU cycles |
|---|---|---:|---:|---:|---:|
| ESP-IDF's, classic ESP32 | 80 MHz | 15.20 µs | 16.00 µs | 24.80 µs | 1 216 |
| | 160 MHz | 7.60 µs | 8.00 µs | 12.40 µs | 1 216 |
| | 240 MHz | 5.07 µs | 5.33 µs | 8.27 µs | 1 216 |
| the same, a busy write | 160 MHz | 7.20 µs | 7.20 µs | 12.00 µs | 1 152 |
| ESP-IDF's, ESP32-S3 | 240 MHz | 9.07 µs | 9.07 µs | 12.80 µs | 2 176 |
| ESP-IDF's, ESP32-C3 | 160 MHz | 11.20 µs | 11.60 µs | 15.20 µs | 1 792 |
| ESP-IDF's, ESP32-C6 | 160 MHz | 12.00 µs | 12.40 µs | 16.00 µs | 1 920 |
| Arduino-ESP32's `SD`, classic ESP32 | 80 MHz | 1.60 µs | 2.40 µs | 8.80 µs | 128 |
| | 160 MHz | 0.80 µs | 1.20 µs | 4.40 µs | 128 |
| | 240 MHz | 0.53 µs | 0.80 µs | 3.20 µs | 128 |
| Arduino-ESP32's `SD`, ESP32-C3 | 160 MHz | 0.80 µs | 1.20 µs | 4.40 µs | 128 |

One limit does for the four chips. The S3's driver is the closest to it, 9 % under; a poll the FreeRTOS tick
interrupted is over it on some, and only puts the stall off to the next poll.

**A loop that works between its polls** (`tools/sd_poll`'s `loop`, one read 100 ms late), its turns without the
stall and with it. A unit of other work is 145 CPU cycles, 0.9 µs at 160 MHz:

| Other work a turn | ESP32, 160 MHz | ESP32, 80 MHz | S3 | C3 | C6 |
|---:|---:|---:|---:|---:|---:|
| none | 12 816 → 304 | 6 380 → 308 | 10 951 → 403 | 8 252 → 203 | 8 273 → 302 |
| 145 cycles | 11 487 → 303 | 5 718 → 303 | 10 275 → 403 | 7 680 → 203 | 7 698 → 302 |
| 434 cycles | 9 512 → 303 | 4 736 → 303 | 9 144 → 9 144 | 6 744 → 202 | 6 758 → 301 |
| 1 446 cycles | 5 940 → 5 940 | 2 958 → 2 958 | 6 601 → 6 601 | 4 729 → 4 729 | 4 736 → 4 736 |
| 4 340 cycles | 2 866 → 2 866 | 1 428 → 1 428 | 3 679 → 3 679 | 2 551 → 2 551 | 2 553 → 2 553 |

On every chip a loop with 1446 cycles of work a turn, 9 µs at 160 MHz, or more ran the same instructions with the
stall on. One with 434 still lost up to 97 % of its turns, so the limit does not make the stall safe to have on by
default.

**Beside the driver** (`tools/sd_poll`, four reads 100 ms late), without the stall and with it:

| Check | ESP32 | S3 | C3 | C6 |
|---|---|---|---|---|
| Guest instructions, `tasks` | 72 761 047 → 13 924 252 | 103 390 674 → 15 516 216 | 69 086 291 → 10 134 572 | 70 476 030 → 12 288 046 |
| A task of higher priority on the same core, every 5 ms: wakes, most late | 80, 44 µs → 80, 39 µs | 80, 0 → 80, 0 | 80, 0 → 80, 0 | 80, 0 → 80, 0 |
| The same on the other core | 80, 1010 µs → 80, 1010 µs | 81, 0 → 81, 0 | | |
| An `esp_timer` every 700 µs: calls, most late | 572, 5 µs → 572, 6 µs | 572, 0 → 572, 0 | 572, 1 µs → 573, 0 | 573, 1 µs → 573, 1 µs |
| Bytes of a UART model at 9600 baud: echoed after | 44, 18 to 20 µs → the same | 44, 11 to 12 → 11 µs | 44, 10 to 14 µs → the same | 44, 10 µs → the same |
| HCI commands every 5 ms, with `bt`, to their answers | 79, 985 to 992 → 988 to 991 µs | 79, 993 to 995 → 994 µs | 79, 996 → 995 to 996 µs | 79, 995 to 996 → 996 µs |
| A task that computes on the other core: units of its work | 388 713 → 388 713 | 583 781 → 583 781 | | |

**A stall that is refused still ends the slice** at the poll that asked for it. In the last check of the table, whose
second core keeps the runner from stalling, the same work took 51 893 slices instead of 704 on the ESP32, and 43 708
instead of 604 on the S3. The median user CPU of seven runs went from 0.92 to 0.96 s, and from 1.18 to 1.20 s; in a
second series from 0.93 to 0.95 s, and from 1.14 to 1.16 s.
Asking for no stall for 50 µs after a refused one took that cost away on the ESP32, but the checks the stall helps
ran more instructions: `tasks` 15.14 instead of 13.92 million and `uart` 11.95 instead of 10.58 on the ESP32,
`tasks` 16.4 instead of 15.5 on the S3. Asking for none to the slice's end made it 31.4 and 34.4 million on the ESP32.

**A timeout of the driver's comes at most a slice later**, as a stall may end only at the slice's end, a
millisecond on. From the start of a read 1.5 s late to ESP-IDF's `ESP_ERR_TIMEOUT`, whose limit is 1 s:

| | ESP32, 80 MHz | 160 MHz | 240 MHz | S3 | C3 | C6 |
|---|---:|---:|---:|---:|---:|---:|
| Without the stall | 1.000334 s | 1.000163 s | 1.000110 s | 1.000163 s | 1.000224 s | 1.000218 s |
| With it | 1.000592 s | 1.000376 s | 1.000963 s | 1.000608 s | 1.001052 s | 1.000445 s |

**Arduino-ESP32's `SD` library** 3.3.12 polls a byte at a time, 128 cycles apart, and is stalled as ESP-IDF's
driver is. `tools/sd_poll/arduino` writes a file of 4096 bytes and reads it back, each read, or each write, of the
card 20 ms late:

| Build | Reads late: guest instructions | With the stall | Writes late: guest instructions | With the stall |
|---|---:|---:|---:|---:|
| classic ESP32, 240 MHz | 69 207 578 | 7 461 911 | 64 427 138 | 7 427 910 |
| 160 MHz | 48 391 010 | 7 434 037 | 45 209 535 | 7 406 190 |
| 80 MHz | 27 585 528 | 7 422 211 | 26 004 942 | 7 397 766 |
| ESP32-C3 | 45 648 156 | 4 272 692 | 42 457 315 | 4 268 395 |

The file came back whole each time, and what the sketch timed, its mount, write and read, moved by at most 8 µs.

`scripts/check-determinism.py` on `test_sd_card_faults`, with the marker and without, found its two runs identical.

**On CI's x86-64 runner**, `ubuntu-24.04` (4 vCPUs), in a temporary push-triggered workflow, seven pairs of runs: with
the stall off each of the fourteen workloads ran the same instructions and slices as with the runner before, and those
without a rule did so with it on, too. The images were built there, the C6's with ESP-IDF v5.5.4. In the runs of the
table the classic ESP32 was on an AMD EPYC 9V45, the S3 and the C3 on an Intel Xeon 6973P-C and the C6 on an Intel Xeon
6975P-C:

| Workload | Guest instructions, no stall | With it | Of what the delay adds, saved | User CPU s per emulated s, no stall | With it | A line came later by | A hit came later by |
|---|---:|---:|---:|---:|---:|---:|---:|
| `sd_read20` | 32 392 362 | 7 076 993 | 98.8 % | 1.30 | 0.23 | 22.4 µs | 19.6 µs |
| `sd_read200` | 262 990 323 | 9 615 718 | 98.9 % | 1.81 | 0.06 | 18.4 µs | 16.4 µs |
| `sd_write120` | 218 138 250 | 9 012 196 | 98.9 % | 1.87 | 0.07 | 21.2 µs | 18.8 µs |
| `sd_read20_240` | 46 045 001 | 7 932 356 | 99.2 % | 1.80 | 0.23 | 26.1 µs | 22.7 µs |
| `sd_read20_80` | 18 742 168 | 6 208 005 | 97.8 % | 0.77 | 0.23 | 8.8 µs | 6.4 µs |
| `sd_read20_s3` | 46 736 492 | 8 877 707 | 98.6 % | 1.30 | 0.30 | 40.5 µs | 35.2 µs |
| `sd_read20_c3` | 30 153 813 | 4 911 691 | 98.5 % | 1.20 | 0.20 | 6.0 µs | 5.2 µs |
| `sd_read20_c6` | 30 657 458 | 5 473 554 | 98.3 % | 1.03 | 0.20 | 47.6 µs | 41.2 µs |

`tools/sd_poll`, built with ESP-IDF v5.3.6 for the classic ESP32, the S3 and the C3, came out as on the M2 Pro: `tasks`
went from 72.8 to 13.9 million instructions, from 103.6 to 15.8 and from 69.1 to 9.9, the other tasks, the UART's
echoes and the HCI answers kept their times within 6 µs, and the loops with 1446 cycles of work a turn or more ran the
same instructions. The refused stalls beside the busy core took the median user CPU of seven runs from 1.30 to 1.35 s on
the ESP32 (AMD EPYC 9V45) and from 1.56 to 1.59 s on the S3 (AMD EPYC 9V74), with 51 897 slices instead of 704 and
44 520 instead of 604. `scripts/check-determinism.py` on `test_sd_card_faults` found its two runs identical there too.
`tools/sd_poll` on the C6, the Arduino sketches and the driver's timeout were not measured on x86-64.

## Native code on x86-64, on the RISC-V chips too

On 2026-12-30, `tools/idle_skip/measure.py` compared two builds of the same runner source (#433), one
against esp32sim `60e94fc` and one against `b198e6e`, which has three changes to how esp32sim runs
the guest's code ([runner](features/runner-technical.md#native-code)):

- mikroverk/esp32sim#543: the RISC-V chips' code compiled to x86-64, a block after 32 runs;
- #537: on x86-64, calls, `entry`, `loop`, single-precision floating point and most of the S3's PIE
  compiled on the Xtensa chips; on both architectures, their blocks cut only at the exact addresses of
  stubs and hooks;
- #544: on both architectures, consecutive blocks of the Xtensa chips run in one call.

The thirteen workloads are those of #411, #415 and #423. Each ran in alternating pairs, and
every run of a workload on a host had the same guest instructions, end time, slices and console with
either runner. The tables give the median of the runner's user CPU seconds over the emulated seconds,
and the blocks each compiled in its first run. The P4 and the S31, which #543 compiles on x86-64 too,
were not measured.

On CI's x86-64 runner, `ubuntu-24.04` (4 vCPUs), in a temporary push-triggered workflow, seven pairs,
the C3 and the C6 on an Intel Xeon 6975P-C, the classic ESP32 on an AMD EPYC 9V45 and the S3 on an AMD
EPYC 9V74. On the C3 and the C6 the change is #543's, on the classic ESP32 and the S3 #537's and #544's together:

| Workload | Emulated s | Guest instructions | Slices | CPU s per emulated s, `60e94fc` | `b198e6e` | Change | Blocks compiled, `60e94fc` | `b198e6e` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `idle_c3` | 60 | 20 746 987 | 60 005 | 0.0047 | 0.0040 | −14.3 % | 0 | 3 043 |
| `bt_c3` | 60 | 16 472 233 | 63 032 | 0.0063 | 0.0055 | −13.2 % | 0 | 2 139 |
| `wifi_c3` | 60 | 35 433 504 | 60 002 | 0.0087 | 0.0075 | −13.5 % | 0 | 3 370 |
| `idle_c6` | 60 | 20 280 993 | 60 005 | 0.0045 | 0.0035 | −22.2 % | 0 | 2 927 |
| `bt_c6` | 60 | 19 749 548 | 63 044 | 0.0068 | 0.0060 | −12.2 % | 0 | 2 560 |
| `wifi_c6` | 60 | 54 586 480 | 60 002 | 0.0115 | 0.0092 | −20.3 % | 0 | 4 011 |
| `idle` | 300 | 203 236 156 | 300 027 | 0.0064 | 0.0058 | −9.4 % | 24 526 | 24 526 |
| `modem` | 120 | 59 066 272 | 121 225 | 0.0058 | 0.0053 | −8.6 % | 2 853 | 2 853 |
| `bt` | 60 | 37 969 538 | 60 061 | 0.0092 | 0.0063 | −30.9 % | 3 415 | 2 493 |
| `wifi` | 60 | 96 027 755 | 60 004 | 0.0195 | 0.0175 | −10.3 % | 7 368 | 7 368 |
| `crypto` | 20 | 3 198 795 317 | 20 000 | 0.8425 | 0.7415 | −12.0 % | 2 643 | 2 643 |
| `s3` | 20 | 4 803 100 120 | 20 000 | 1.3265 | 1.2115 | −8.7 % | 2 853 | 2 853 |
| `bt_s3` | 60 | 36 743 625 | 63 032 | 0.0210 | 0.0173 | −17.5 % | 3 804 | 2 815 |

On an Apple M2 Pro laptop (AArch64, macOS) under other work (load average 7 to 39, 12 cores), the images
from a local ESP-IDF v5.5.5, in 21 pairs, `crypto` and `s3` in nine. The RISC-V chips had native code
there already and #543 is for x86-64, so their rows are the control. On the Xtensa chips #537's added
instructions are for x86-64 only, but its cutting of blocks changed on both architectures:

| Workload | Emulated s | Guest instructions | Slices | CPU s per emulated s, `60e94fc` | `b198e6e` | Change | Blocks compiled, `60e94fc` | `b198e6e` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `idle` | 300 | 150 538 715 | 300 027 | 0.0059 | 0.0054 | −8.0 % | 138 588 | 138 588 |
| `modem` | 120 | 59 728 189 | 121 225 | 0.0054 | 0.0049 | −9.2 % | 15 070 | 15 070 |
| `bt` | 60 | 35 824 769 | 60 061 | 0.0090 | 0.0070 | −22.2 % | 17 655 | 12 739 |
| `wifi` | 60 | 93 347 261 | 60 004 | 0.0163 | 0.0158 | −3.1 % | 24 774 | 24 774 |
| `crypto` | 20 | 3 198 788 627 | 20 000 | 0.6935 | 0.6095 | −12.1 % | 9 693 | 9 693 |
| `s3` | 20 | 4 803 122 529 | 20 000 | 0.5645 | 0.5325 | −5.7 % | 10 401 | 10 401 |
| `bt_s3` | 60 | 33 856 752 | 63 033 | 0.0153 | 0.0135 | −12.0 % | 16 690 | 12 391 |
| `idle_c3` | 60 | 19 229 527 | 60 005 | 0.0033 | 0.0033 | 0.0 % | 2 550 | 2 550 |
| `bt_c3` | 60 | 16 215 491 | 63 032 | 0.0052 | 0.0052 | 0.0 % | 2 102 | 2 102 |
| `wifi_c3` | 60 | 35 352 465 | 60 002 | 0.0065 | 0.0068 | +5.1 % | 3 403 | 3 403 |
| `idle_c6` | 60 | 20 366 284 | 60 005 | 0.0033 | 0.0030 | −10.0 % | 2 958 | 2 958 |
| `bt_c6` | 60 | 17 889 326 | 63 031 | 0.0045 | 0.0045 | 0.0 % | 1 982 | 1 982 |
| `wifi_c6` | 60 | 53 390 359 | 60 002 | 0.0073 | 0.0073 | 0.0 % | 4 061 | 4 061 |

- **The C3 and the C6 gain 12 to 22 % on x86-64.** The seven runs before and the seven after overlap on
  `bt_c3` alone, at 0.35 s of user CPU. These images sleep most of their time, which costs little since
  #423; what is left is mostly the guest's code and the slices.
- **The classic ESP32 and the S3 gain 9 to 31 % there**, with no overlap on any workload. A run of the
  same workflow against `1cf68a6`, two merges earlier, with #537 and #543 but not #544, says roughly
  which change did it. `crypto` and `s3` read −2.4 % and +0.5 % then, so their gain is nearly all
  #544's: mbedTLS in software is integer arithmetic, loads and stores, which #502 compiled already.
  `idle`, `modem` and `wifi` read −9.0, −10.7 and −7.9 %, so theirs is mostly #537's. `bt` read −26.5 %
  and `bt_s3` −11.5 %: most of the gain is #537's there too, its added instructions and its exact cuts
  together. The classic chip's workloads ran on another CPU in that run, an Intel Xeon 6973P-C, so for
  them this is an indication and not a split.
- **Exact cuts make fewer blocks with `--bt`.** `bt` and `bt_s3` compiled about a quarter fewer blocks
  than at `60e94fc` on both hosts, while every workload without `--bt` compiled as many, within three
  blocks: only with `--bt` does esp32sim have hooks to cut blocks at.
- **The Xtensa chips gain 3 to 22 % on AArch64.** The ranges of the runs before and after overlap on
  every workload, but the new runner took less in 18 to 20 of the 21 pairs, and in eight of the nine of
  `crypto` and `s3`. `wifi` gained least.
- **On AArch64 the cuts are most of `bt`'s gain.** `1cf68a6` against `60e94fc` on the same Mac, 21 pairs,
  differs on these chips by the cuts and nothing else that is meant for speed: `bt` −18 %, `bt_s3`
  −15 %, no less than with all of the bump, as the two series differ by a few per cent. Without `--bt` it was a little slower, `wifi` by 5 % (in 19 of 21 pairs) and `modem` by 1.5 %
  (in 15), which #544 more than makes up for.
- **The control did not move.** Four of the six RISC-V medians are equal; `wifi_c3` and `idle_c6` differ
  by 0.02 s of user CPU, one up and one down, and the new runner took less in 6 to 11 of the 21 pairs. A
  first series of seven pairs of every workload, at a load average of up to 40, is not in the table: its
  control read −3 % to +17 %, and `bt` −34 %.

`scripts/check-determinism.py` with the new runner found its two runs identical everywhere it ran. On
CI's x86-64 runner: the whole of `tests/test_determinism.py` on the classic ESP32, and on the C3 and the
C6 the tests of `hello_world`, `gpio_echo`, `nmea_reader`, `console_repl`, `http_request` and
`gatt_server`. On an M2 Pro: the same six on the C6, `hello_world`, `http_request` and `gatt_server` on
the C3, and the MQTT, Wi-Fi and two SPP tests of `tests/test_determinism.py` on the classic ESP32.

## Long runs of a lone core on the classic ESP32

On 2026-12-30, `tools/idle_skip/measure.py` compared two builds of the same runner source (#435), one
against esp32sim `b198e6e` and one against `cb4bdb4`. Of the four merges between them, #542 is the one
meant for speed: while the classic ESP32's other core sleeps, the busy one runs over up to 1024
scheduling rounds in one go ([runner](features/runner-technical.md#long-runs-of-a-lone-core-on-the-classic-esp32)).
The S3's rows are the control. Every run of a workload on a host had the same guest instructions, end
time, slices and console with either runner. The tables give the median of the runner's user CPU
seconds over the emulated seconds; the blocks compiled were the same with both, within 1 %.

On CI's x86-64 runner, `ubuntu-24.04` (4 vCPUs), in a temporary push-triggered workflow, seven pairs,
the classic ESP32 on an AMD EPYC 9V74 and the S3 on an Intel Xeon Platinum 8573C, then the S3 again on
an Intel Xeon 6975P-C:

| Workload | Emulated s | Guest instructions | Slices | CPU s per emulated s, `b198e6e` | `cb4bdb4` | Change | Pairs in which `cb4bdb4` took less |
|---|---:|---:|---:|---:|---:|---:|---:|
| `idle` | 300 | 203 236 156 | 300 027 | 0.0076 | 0.0073 | −3.5 % | 7 of 7 |
| `modem` | 120 | 59 066 272 | 121 225 | 0.0063 | 0.0061 | −3.9 % | 7 of 7 |
| `bt` | 60 | 37 969 538 | 60 061 | 0.0080 | 0.0075 | −6.2 % | 6 of 7, 1 equal |
| `wifi` | 60 | 96 027 755 | 60 004 | 0.0205 | 0.0193 | −5.7 % | 7 of 7 |
| `crypto` | 20 | 3 198 795 317 | 20 000 | 0.9400 | 0.6375 | −32.2 % | 7 of 7 |
| `s3` | 20 | 4 803 100 048 | 20 000 | 1.3690 | 1.3775 | +0.6 % | 0 of 7 |
| `bt_s3` | 60 | 36 743 625 | 63 032 | 0.0207 | 0.0223 | +8.1 % | 0 of 7 |
| `s3`, again | 20 | 4 803 100 120 | 20 000 | 0.9950 | 0.9880 | −0.7 % | 7 of 7 |
| `bt_s3`, again | 60 | 36 743 625 | 63 032 | 0.0152 | 0.0158 | +4.4 % | 0 of 7 |

On an Apple M2 Pro laptop (AArch64, macOS) with little else running (load average 1.6 to 3.6), the images
from a local ESP-IDF v5.5.5, in 21 pairs, `crypto` and `s3` in nine:

| Workload | Emulated s | Guest instructions | Slices | CPU s per emulated s, `b198e6e` | `cb4bdb4` | Change | Pairs in which `cb4bdb4` took less |
|---|---:|---:|---:|---:|---:|---:|---:|
| `idle` | 300 | 150 538 803 | 300 027 | 0.0050 | 0.0049 | −2.0 % | 20 of 21 |
| `modem` | 120 | 59 701 489 | 121 225 | 0.0043 | 0.0043 | −1.9 % | 16 of 21, 4 equal |
| `bt` | 60 | 35 824 546 | 60 061 | 0.0058 | 0.0057 | −2.9 % | 16 of 21, 5 equal |
| `wifi` | 60 | 93 347 523 | 60 004 | 0.0137 | 0.0130 | −4.9 % | 21 of 21 |
| `crypto` | 20 | 3 198 788 627 | 20 000 | 0.5780 | 0.4035 | −30.2 % | 9 of 9 |
| `s3` | 20 | 4 803 122 547 | 20 000 | 0.4965 | 0.5035 | +1.4 % | 0 of 9 |
| `bt_s3` | 60 | 33 856 752 | 63 033 | 0.0123 | 0.0123 | 0.0 % | 4 of 21, 15 equal |

How much of each workload ran in long runs, from esp32sim's own counters (`Machine::vq_stats`),
which a runner patched for this printed at its end, and what they save alone: the new runner against
itself with `ESP32SIM_VQ=1`, which gives single rounds back, in seven pairs on CI's runner and nine
on the M2 Pro, again with the same guest:

| Workload | Rounds per long run, CI's images | Share of the guest's instructions | CPU against single rounds, x86-64 | Rounds per long run, M2 Pro's images | Share | CPU against single rounds, M2 Pro |
|---|---:|---:|---:|---:|---:|---:|
| `idle` | 11 | 56 % | −3.4 % | 7 | 46 % | −4.1 % |
| `modem` | 9 | 73 % | −8.8 % | 12 | 34 % | −3.8 % |
| `bt` | 8 | 63 % | −4.1 % | 6 | 55 % | −5.7 % |
| `wifi` | 18 | 58 % | −6.9 % | 16 | 61 % | −8.3 % |
| `crypto` | 753 | 99.7 % | −31.9 % | 753 | 99.7 % | −31.5 % |

- **The classic ESP32 gains on both hosts:** 32 and 30 % on `crypto`, 3.5 to 6.2 % on CI's runner
  and 2 to 5 % on the M2 Pro on the others. On `idle`, `wifi` and `crypto` the runs before and after
  do not overlap on CI's runner.
- **A core that computes gains most.** `crypto` never leaves the CPU, and its runs are 753 rounds
  long on average. The other workloads sleep most of the time, and awake they stop at a peripheral
  register every few rounds, so 34 to 73 % of their instructions are in long runs, of 6 to 18
  rounds. The two hosts' images come from two versions of ESP-IDF, and `modem` differs most between
  them.
- **`wifi` gets long runs too,** with a request every 10 s or so. An open NAT flow would keep single
  rounds, but the runner's Wi-Fi is esp32sim's relay mode, in which the harness is the network and
  esp32sim has no flow.
- **An S3 with `--bt` costs 4 to 8 % more on x86-64.** `bt_s3` took more in all 14 pairs, on two CPUs,
  and did not move on the M2 Pro. That is under 0.002 CPU seconds per emulated second. #542 gives the S3
  no long runs, but changes the run loop all chips share, and #551 and #553 change the S3's own code;
  which of them costs it on x86-64 was not measured.
- **A busy S3 costs 1 to 2 % more on the M2 Pro,** and on x86-64 `s3` moved by less than 1 %, once up and
  once down. In nine more pairs each on the M2 Pro, `s3` took 1.8 % more from `b198e6e` to `7c246e0`,
  #542's merge, slower in all nine, and 0.4 % less from there to `cb4bdb4`. So the cost there is #542's.
  What in it costs that was not looked into.
- **A firmware that keeps reading registers may pay a little.** None of these workloads is one. Upstream
  measured 2.3 % more user CPU on x86-64 for an Arduino `loop()` that reads a register in 78 % of its
  rounds, slower in 8 of 9 pairs, and 1.6 % less on an M2 Pro (esp32sim's EX285).
- **The images read no LEDC.** No validation image or example drives a PWM output, so the changed end of
  a run at a duty's wrap is esp32sim's own tests' to hold.

`scripts/check-determinism.py` with the new runner found its two runs identical on the classic ESP32: on
CI's x86-64 runner the whole of `tests/test_determinism.py` (40 files, and the link of 15 tests), on the
M2 Pro the tests of it and of `tests/test_timer_wake.py` whose images were built there (25 files, 12
tests).

## Reproducing

Build in the ESP-IDF v5.3.6 container from the table above. For an example, copy it out of
`$IDF_PATH/examples` first; for `hello_world` built for v3.0, append `CONFIG_ESP32_REV_MIN_3=y` to its
`sdkconfig.defaults`, and for the PSRAM run, `CONFIG_SPIRAM=y`. Then, with `B` the build directory
and `APP` the application image's name:

```sh
idf.py set-target esp32 build

esp32sim --chip esp32 --board none --boot rom --console uart0 --flash-mb 4 --max-seconds 3 \
  --flash-at 0x1000=$B/bootloader/bootloader.bin \
  --flash-at 0x8000=$B/partition_table/partition-table.bin \
  --flash-at 0x10000=$B/$APP.bin --elf $B/$APP.elf
```

- `hello_world` built for v3.0: as above; 799 resets in the 3 s on `2e36224`. From `8c65215` on it
  boots (gap 1).
- `hello_world` with PSRAM: add `--psram-mb 4`.
- `bt_spp_initiator` (`APP=bt_spp_initiator_demo`): `--max-seconds 2`, once as is and once with
  `--ble --trace-fn esp_bt_controller` to see the controller calls.
- `sdspi` (`APP=sdspi`): `--max-seconds 10`.
- `tools/deepsleep` (`APP=deepsleep`): `--max-seconds 60`.
- `tools/cryptobench` (`APP=cryptobench`): `--max-seconds 60`, through
  `python3 tools/benchtime.py run OUT esp32sim ...` for wall times per phase; then
  `python3 tools/benchtime.py summary OUT...` for the best ratio, the median and the range over
  several runs of one build. Add `--trace-fn esp_mpi_` to see the accelerator calls. For the
  software variant, build with
  `idf.py -B build-nohw -DSDKCONFIG=build-nohw/sdkconfig -DSDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.defaults.nohw" build`;
  `python3 tools/benchtime.py compare OUT_ACCELERATED OUT_SOFTWARE` must report that all results
  agree.

`tools/hci_probe` runs on a real board, not on esp32sim: it asks the chip's own Bluetooth controller,
through VHCI, what it reports, and prints every HCI packet both ways, `TX` and `RX` in hex, on the
USB-Serial/JTAG console. For CHIP, `esp32s3` or `esp32c6`, in the v5.3.6 container, into a build
directory of its own whose `sdkconfig` is made anew from `sdkconfig.defaults` (ESP-IDF reads the
defaults only for what an existing `sdkconfig` leaves unset, so an older one would keep its host
configuration), from the repository's root:

```sh
rm -rf tools/hci_probe/build-probe &&
docker run --rm --user "$(id -u):$(id -g)" --env HOME=/tmp -v "$PWD":/w -w /w \
  espressif/idf:v5.3.6@sha256:cee52f0c4fdaf088992a7a739f5993154e95cf1d3ab61c24f5b40e6d56a3a070 \
  idf.py -C tools/hci_probe -B tools/hci_probe/build-probe \
  -D SDKCONFIG=/w/tools/hci_probe/build-probe/sdkconfig -DIDF_TARGET=CHIP build
```

The container runs as the host's user, as `firmware/build.sh` runs it, so that the build directory
is the user's and the next `rm -rf` removes it; run as root, on a Linux host, it would not, and the
next chip's build would keep the last one's `sdkconfig`. The `&&` stops there if the removal fails.
A directory an earlier build left owned by root, on a Linux host, takes
`sudo rm -rf tools/hci_probe/build-probe` once; running as the host's user does not change what is
there already. `SDKCONFIG` is an absolute path: idf.py takes a relative one from the project's
directory, `-C`, where `tools/hci_probe/build-probe/sdkconfig` does not exist, and kconfgen fails
with `FileNotFoundError`. Then, on the host, from `tools/hci_probe/build-probe`, with esptool 5
(`python -m esptool --chip CHIP --port PORT write-flash @flash_args`; esptool 4, as ESP-IDF v5.3.6
ships, spells it `write_flash`), read the console for 20 s after a reset. On the S3 and the C3,
check that the console says `BLE_INIT: Feature Config, …, BLE_50:0, …` before comparing what
follows; the C6's controller prints no such line, and answered the same with Bluedroid
configured for BLE 5.0, and on ESP-IDF v5.5.4.
Its `sdkconfig.defaults` configure Bluedroid as ESP-IDF's BLE 4.2 examples do, without starting it,
so that the controller runs as under them; without Bluedroid in the build the S3's controller runs
with `BLE_50:1` and answers otherwise. Before its scan the probe sets the event mask Bluedroid
sets, with LE Meta: the C6's controller sends no LE event without it, and the S3's capture, made
before the probe set it, has none. The discard event of the flow control of advertising reports
comes only when more legacy advertising than the 2 credits and the lost threshold of 3 reaches the
3 s scan: a device that advertises in range, at an interval of a few hundred ms or less, is
enough; on a quiet bench the event does not come. Its count is what the scan heard and dropped,
104 in the S3's capture, not a constant. The ESP32-S3's answers, of 2026-11-19, are in
`tools/hci_probe/esp32s3.txt`, and the ESP32-C3's and the ESP32-C6's, of 2026-11-26, in
`tools/hci_probe/esp32c3.txt` and `tools/hci_probe/esp32c6.txt`, their addresses masked and the
advertising reports of the devices around left out;
`esp32tl/bluetooth/guest.py` reports them for each chip, but for two of the C6's answers, which
the link cannot carry: its LE buffer of 517 bytes, reported as 491, and its LE features
`0x1B900F017FFF`, reported as `0xFF`
([the decision](decisions/harness.md#the-esp32-c6s-controller-reports-what-a-c6-measured-within-what-the-link-carries)).
The probe asks the extended advertising commands `0x203A` and `0x203B` after the legacy `0x2007`,
which lets a controller refuse them (Vol 4, Part E, 3.1.1): the C6's `COMMAND_DISALLOWED` to both is
its answer in that order. TODO(owner): what the C6 answers to them before any legacy advertising
command.

The production images, which are not in this repository, ran with `--flash-mb 4 --psram-mb 4` and
`--flash-at` at `0x1000` (bootloader), `0x8000` (partition table), `0x10000` (otadata) and `0x20000`
(the application in `ota_0`), plus `--flash-at 0x9000=<nvs image>` for the runs that named a
Bluetooth peer, the NVS image made with IDF's `nvs_partition_gen.py`.

### Sleep reset probe (#317)

With ESP-IDF v5.5.5 active, build the default `RESET_SYSTEM` case and flash a classic ESP32.
Set `PORT` to its serial port. Reset with EN and read UART0 at 115200 baud through boot 3.

```sh
P=tools/sleep_reset_probe
B=$P/build
idf.py -C "$P" -B "$B" build
idf.py -C "$P" -B "$B" -p "$PORT" -b 115200 flash monitor
```

For the second case, use a separate configuration and build directory, then repeat the flash and
simulation with `B=$P/build-rtc`.

```sh
B=$P/build-rtc
mkdir -p "$B"
echo CONFIG_PROBE_RESET_RTC=y > "$B/sdkconfig.defaults.rtc"
idf.py -C "$P" -B "$B" -D SDKCONFIG="$PWD/$B/sdkconfig" \
  -D "SDKCONFIG_DEFAULTS=$PWD/$P/sdkconfig.defaults;$PWD/$B/sdkconfig.defaults.rtc" build
idf.py -C "$P" -B "$B" -p "$PORT" -b 115200 flash monitor
```

Run each build from the repository root with its own `B`, using the same three binaries as the
board and the classic ROM from `make rom-elf`.

```sh
(cd runner && cargo build --release --locked)
runner/target/release/esp32tl-runner --chip esp32 \
  --rom .cache/esp-rom-elfs/20260528/esp32_rev300_rom.elf \
  --flash-at 0x1000=$B/bootloader/bootloader.bin \
  --flash-at 0x8000=$B/partition_table/partition-table.bin \
  --flash-at 0x10000=$B/sleep_reset_probe.bin --max-seconds 15
```

### Idle skip (#402)

Build the four images, then the runner at each esp32sim revision from the same source. The second
build takes the pin out of `runner/Cargo.toml` and `runner/Cargo.lock` at a commit before #402
moved it (`git show 97e354f6:runner/Cargo.toml`), into a copy of `runner/` with its own target
directory:

```sh
firmware/build.sh hello_world mqtt_session bt_spp_initiator http_request
(cd runner && cargo build --release --locked) && cp runner/target/release/esp32tl-runner /tmp/after
mkdir /tmp/before-src && cp -R runner/src runner/build.rs runner/rust-toolchain.toml /tmp/before-src/
git show 97e354f6:runner/Cargo.toml > /tmp/before-src/Cargo.toml
git show 97e354f6:runner/Cargo.lock > /tmp/before-src/Cargo.lock
(cd /tmp/before-src && cargo build --release --locked) && cp /tmp/before-src/target/release/esp32tl-runner /tmp/before
.venv/bin/python tools/idle_skip/measure.py /tmp/before /tmp/after --pairs 3 idle modem bt wifi
```

The table was measured on #402's runner source on `97e354f6`, before #401 changed `runner/src` for
mikroverk/esp32sim#491. The source after it, on `16896dc7`, still builds against `dbd421a`: one pair
of each workload there, under a load average of 15, gave the same instructions, slices and consoles,
and −67.8 %, −68.1 %, −48.0 % and −43.9 %. The script prints the table above, from #424 on with the
instructions and the slices of each runner, and exits 1 if any run differs from the first of its
workload in its end time or console, or from the first with its runner in its instructions or slices,
or if two runners with the same slices ran other instructions.
`ESP32TL_IDLE_BT_LATENCY_NS=1000000` before the last command, with `bt` as its only workload, gives
the `bt` run with a 1 ms `latency`. The control without the skip makes `esp32::soc`'s
`idle_skip_limit` return 0 in a copy of esp32sim at `b6d2b84`, with the runner's esp32sim
dependencies pointing at it by `path` and `build.rs` setting `ESP32SIM_REV` to
`b6d2b8430d8d1ebff5c8bc51b3b368835c73c0db`, since the lock file then has no esp32sim source.

### Native code on x86-64 (#411)

As for the idle skip, with the pin of the "before" build taken from a commit before #411 moved it
(`git show c9d37d17:runner/Cargo.toml` and `Cargo.lock`), and with `s3`'s image built first:

```sh
docker run --rm -v "$PWD":/project -w /project/tools/cryptobench \
  espressif/idf:v5.3.6@sha256:cee52f0c4fdaf088992a7a739f5993154e95cf1d3ab61c24f5b40e6d56a3a070 \
  idf.py -B build-esp32s3 -D SDKCONFIG=build-esp32s3/sdkconfig \
  -D SDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.defaults.nohw" set-target esp32s3 build
.venv/bin/python tools/idle_skip/measure.py /tmp/before /tmp/after --pairs 3 idle modem bt wifi s3
```

`tools/cryptobench/sdkconfig.defaults.esp32s3` is the S3's part of the configuration, which
ESP-IDF reads after `sdkconfig.defaults` for that target. On CI's runner the same commands ran in
a workflow on `push` to a temporary branch, whose log was read and the branch deleted. For
`XTENSA_JIT_HOT`, the "after" runner was given a second time through a script that sets the
variable and runs it (`exec env XTENSA_JIT_HOT=0 /tmp/after "$@"`), with `s3 wifi idle` as the
workloads. The builds at the merges in between change the `rev` of every esp32sim dependency in a
copy of `runner/` and run `cargo update` for those crates there.

### Native loads and stores on the classic ESP32 (#415)

As for the native code on x86-64, with the "before" build from the runner at `f71e6505`, the commit
before #415 moved the pin, and with `crypto`'s image, `tools/cryptobench` built for the classic
ESP32:

```sh
mkdir /tmp/before-src && git archive f71e6505 runner | tar -x -C /tmp/before-src
(cd /tmp/before-src/runner && cargo build --release --locked) &&
  cp /tmp/before-src/runner/target/release/esp32tl-runner /tmp/before
(cd runner && cargo build --release --locked) && cp runner/target/release/esp32tl-runner /tmp/after
docker run --rm -v "$PWD":/project -w /project/tools/cryptobench \
  espressif/idf:v5.3.6@sha256:cee52f0c4fdaf088992a7a739f5993154e95cf1d3ab61c24f5b40e6d56a3a070 \
  idf.py -B build-esp32 -D SDKCONFIG=build-esp32/sdkconfig \
  -D SDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.defaults.nohw" set-target esp32 build
.venv/bin/python tools/idle_skip/measure.py /tmp/before /tmp/after --pairs 3 idle modem bt wifi crypto
.venv/bin/python scripts/check-determinism.py
```

### Idle skip on the ESP32-C3 and the ESP32-C6 (#423)

As for the native loads and stores, with the "before" build from the runner at `9d8f36ad`, the commit
before #423 moved the pin, and with these images:

```sh
firmware/build.sh --chips hello_world@esp32c3 gatt_server@esp32c3 http_request@esp32c3 \
  hello_world@esp32c6 gatt_server@esp32c6 http_request@esp32c6 gatt_server@esp32s3 \
  console_repl@esp32c3 gpio_echo@esp32c3 nmea_reader@esp32c3 \
  console_repl@esp32c6 gpio_echo@esp32c6 nmea_reader@esp32c6
firmware/build.sh bt_spp_initiator
.venv/bin/python tools/idle_skip/measure.py /tmp/before /tmp/after --pairs 3 \
  idle_c3 bt_c3 wifi_c3 idle_c6 bt_c6 wifi_c6
.venv/bin/python tools/idle_skip/measure.py /tmp/before /tmp/after --pairs 9 bt bt_s3
for chip in ESP32C3 ESP32C6; do
  ESP32TL_RUNNER=/tmp/after .venv/bin/python scripts/check-determinism.py --out build/det-$chip \
    tests/test_chips.py tests/test_ble.py \
    -k "$chip and (hello_world or gpio or nmea or console or http or gatt_server)"
done
```

On the M2 Pro the C6's images were built with a local ESP-IDF v5.5.5 instead of the container's
version, so their instruction counts differ from those of CI's images. The control without the board's
deadline takes `next_deadline` out of `runner/src/socket_board.rs`.

### Slices that end at an event (#424)

With the images of #402 and #423 and the "before" build from the runner at `2b44d4af`, the commit
before #424:

```sh
(cd runner && cargo build --release --locked) && cp runner/target/release/esp32tl-runner /tmp/after
mkdir /tmp/before-src && git archive 2b44d4af runner | tar -x -C /tmp/before-src
(cd /tmp/before-src/runner && cargo build --release --locked) &&
  cp /tmp/before-src/runner/target/release/esp32tl-runner /tmp/before
.venv/bin/python tools/idle_skip/measure.py /tmp/before /tmp/after --pairs 9 \
  bt bt_s3 bt_c3 bt_c6 idle modem wifi idle_c3 wifi_c3 idle_c6 wifi_c6
```

### Polling a slow SD card (#431)

The prototype went with #437, which put the stall into the runner. It fits `runner/` as it is at 246fc91e: work in a
checkout of that commit with these tools, which it does not have yet, as they were at `9e59ed72`:

```sh
git worktree add --detach ../sd-poll 246fc91e && cd ../sd-poll
git restore --source 9e59ed72 tools/idle_skip tools/sd_poll
```

With the `sdspi` images, `tools/sd_poll` built for the classic ESP32, mtools, and the runner built
without and with the prototype, which `ESP32TL_SD_STALL=1` turns on. The C6's image was built with a
local ESP-IDF v5.5.5, here in `~/esp/esp-idf`; without `IDF_LOCAL=1` it comes from the container's
v5.5.4, whose counts may differ. A local build prints the revision it was made at as its `App version`,
so the C6's counts change with the length of that line: a second build ran 3 422 instructions more with
and without the delay, and the delay added the same 25 607 880. `firmware/build.sh` removes a build of
the C6's image made the other way:

```sh
firmware/build.sh sdspi sd_remount
firmware/build.sh --chips sdspi@esp32s3 sdspi@esp32c3
(. ~/esp/esp-idf/export.sh && IDF_LOCAL=1 firmware/build.sh --chips sdspi@esp32c6)
docker run --rm -v "$PWD":/project -w /project/tools/sd_poll \
  espressif/idf:v5.3.6@sha256:cee52f0c4fdaf088992a7a739f5993154e95cf1d3ab61c24f5b40e6d56a3a070 \
  idf.py -B build -D SDKCONFIG=build/sdkconfig build
docker run --rm -v "$PWD":/project \
  espressif/idf:v5.3.6@sha256:cee52f0c4fdaf088992a7a739f5993154e95cf1d3ab61c24f5b40e6d56a3a070 sh -c '
  cp -r $IDF_PATH/examples/storage/sd_card/sdspi /tmp/sdspi && cd /tmp/sdspi &&
  echo CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ_240=y >> sdkconfig.defaults &&
  idf.py -B /project/build/sdspi-240 -D SDKCONFIG=/project/build/sdspi-240/sdkconfig build'
(cd runner && cargo build --release --locked) && cp runner/target/release/esp32tl-runner /tmp/before
git apply tools/sd_poll/stall.patch
(cd runner && cargo build --release --locked) && cp runner/target/release/esp32tl-runner /tmp/off
git apply -R tools/sd_poll/stall.patch
printf '#!/bin/sh\nexec env ESP32TL_SD_STALL=1 /tmp/off "$@"\n' > /tmp/on
printf '#!/bin/sh\nexec env ESP32TL_SD_STALL=1 ESP32TL_SD_STALL_GAP_US=15 /tmp/off "$@"\n' > /tmp/on15
chmod +x /tmp/on /tmp/on15
.venv/bin/python tools/idle_skip/measure.py /tmp/before /tmp/off sd sd_read20 sd_read200 sd_write120 \
  sd_240 sd_read20_240 sd_s3 sd_read20_s3 sd_c3 sd_read20_c3 sd_c6 sd_read20_c6
.venv/bin/python tools/idle_skip/measure.py /tmp/before /tmp/on --times-move \
  sd sd_read20 sd_read200 sd_write120 sd_240 sd_read20_240
.venv/bin/python tools/sd_poll/compare.py /tmp/before /tmp/on
.venv/bin/python tools/sd_poll/compare.py /tmp/before /tmp/on15 --out build/sd-poll-15
ESP32TL_RUNNER=/tmp/on .venv/bin/pytest tests/test_sdspi.py
ESP32TL_RUNNER=/tmp/on .venv/bin/python scripts/check-determinism.py \
  tests/test_determinism.py -k test_sd_card_faults
```

The first command measures the runner as it is, in its "before" columns, and checks that the patch
changes nothing while it is off. `--times-move` compares what the two runs printed without the times
ESP-IDF's log has in it, with what the rule met and the image, and prints on stderr how far the times
moved. Its instructions count to the turn the run ends at, up to 0.1 s of the board's time after the
last line. `compare.py` prints what the firmware of `tools/sd_poll` said, and exits 1 if two runs with
one runner differ. With `ESP32TL_SD_STALL_LOG=1` the patched runner prints on stderr at the end of the run
how far apart the polls were, stalls left out, and how often and how long it stalled, also with the
stall off. The time of the driver's timeout is `timeout.at - first.at` of
`test_a_read_slower_than_the_driver_s_timeout_fails_the_mount_on_the_board_s_clock` in
`tests/test_sdspi.py`.

### Stalling a guest that polls a slow SD card (#437)

With the images of the last section and, beside them, `sdspi` and `tools/sd_poll` for a CPU at 80 MHz,
`tools/sd_poll` for the other chips, here with a local ESP-IDF v5.5.5, and the sketches, built by PlatformIO. The
"before" runner is the one at `9d6ddcc1`:

```sh
I=espressif/idf:v5.3.6@sha256:cee52f0c4fdaf088992a7a739f5993154e95cf1d3ab61c24f5b40e6d56a3a070
docker run --rm -v "$PWD":/project $I sh -c '
  cp -r $IDF_PATH/examples/storage/sd_card/sdspi /tmp/sdspi && cd /tmp/sdspi &&
  echo CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ_80=y >> sdkconfig.defaults &&
  idf.py -B /project/build/sdspi-80 -D SDKCONFIG=/project/build/sdspi-80/sdkconfig build'
docker run --rm -v "$PWD":/project -w /project/tools/sd_poll $I sh -c '
  idf.py -B build -D SDKCONFIG=build/sdkconfig build &&
  idf.py -B build-esp32_80 -D SDKCONFIG=build-esp32_80/sdkconfig \
    -D "SDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.80mhz" build'
(. ~/esp/esp-idf/export.sh && cd tools/sd_poll && for c in s3 c3 c6; do
  idf.py -B build-esp32$c -D SDKCONFIG=build-esp32$c/sdkconfig -D IDF_TARGET=esp32$c build; done)
pio run -d tools/sd_poll/arduino
mkdir /tmp/before-src && git archive 9d6ddcc1 runner | tar -x -C /tmp/before-src
(cd /tmp/before-src/runner && cargo build --release --locked) &&
  cp /tmp/before-src/runner/target/release/esp32tl-runner /tmp/before
(cd runner && cargo build --release --locked) && cp runner/target/release/esp32tl-runner /tmp/off
cat > /tmp/on <<'SH'
#!/bin/sh
[ "$1" = --runtime-version ] && exec /tmp/off "$1"
exec /tmp/off "$@" --sd-stall
SH
chmod +x /tmp/on
W="sd sd_read20 sd_read200 sd_write120 sd_240 sd_read20_240 sd_80 sd_read20_80
  sd_s3 sd_read20_s3 sd_c3 sd_read20_c3 sd_c6 sd_read20_c6"
.venv/bin/python tools/idle_skip/measure.py /tmp/before /tmp/off $(echo $W)
.venv/bin/python tools/idle_skip/measure.py /tmp/before /tmp/on --times-move $(echo $W)
for build in esp32 esp32_80 esp32s3 esp32c3 esp32c6; do
  .venv/bin/python tools/sd_poll/compare.py /tmp/before /tmp/on --build $build
done
for build in esp32_240 esp32_160 esp32_80 esp32c3; do
  .venv/bin/python tools/sd_poll/compare.py /tmp/before /tmp/on --build $build \
    "arduino plain" "arduino read" "arduino write"
done
for build in esp32 esp32s3; do
  .venv/bin/python tools/sd_poll/compare.py /tmp/off /tmp/on --build $build --runs 7 --jobs 1 busy
done
.venv/bin/python scripts/check-determinism.py tests/test_determinism.py -k test_sd_card_faults
```

`/tmp/on` works with these tools as they always have a card slot and a peer. `tools/sd_poll/gaps.patch` makes the
runner print, with `--sd-stall`, how far apart the polls of each wait came, the stalls left out, as `SD card polls: N
after their wait's first, MIN/MEDIAN/90 %/99 %/MAX us apart` on stderr at the end of the run, which goes to
`popen-*.log` in the run's log directory. `ESP32TL_SD_LIMIT` is the limit under test in CPU cycles, `0` for no stall:

```sh
git apply tools/sd_poll/gaps.patch
(cd runner && cargo build --release --locked) && cp runner/target/release/esp32tl-runner /tmp/gaps
git apply -R tools/sd_poll/gaps.patch
```

The timeout's time is `timeout.at - first.at` in `check_read_timeout` of `tests/test_sdspi.py`.

The slices and the CPU time of the stalls refused beside a busy core are the runner's `end:` line, which the runs of
`busy` above print. The hold-off that was rejected is not in the repository: `CardWait::stalled`, given no cycles,
kept the time 50 µs on, or the slice's end, and `CardWait::poll` asked for no stall before it.

On CI's runner the `measure.py` commands ran with `--pairs 7`, on images from `firmware/build.sh` and, for `sdspi-240` and
`sdspi-80`, from the container above, and `compare.py` for `esp32`, `esp32s3` and `esp32c3`, with `/tmp/off` as the
"before" runner. They ran in a workflow on `push` to a temporary branch, whose logs were read and the branch deleted.

### Native code on x86-64, on the RISC-V chips too (#433)

With the images of #415 and #423 and the "before" build from the runner at `9e59ed72`, the commit
before #433 moved the pin:

```sh
(cd runner && cargo build --release --locked) && cp runner/target/release/esp32tl-runner /tmp/after
mkdir /tmp/before-src && git archive 9e59ed72 runner | tar -x -C /tmp/before-src
(cd /tmp/before-src/runner && cargo build --release --locked) &&
  cp /tmp/before-src/runner/target/release/esp32tl-runner /tmp/before
.venv/bin/python tools/idle_skip/measure.py /tmp/before /tmp/after --pairs 7
for chip in ESP32C3 ESP32C6; do
  ESP32TL_RUNNER=/tmp/after .venv/bin/python scripts/check-determinism.py --out build/det-$chip \
    tests/test_chips.py tests/test_ble.py \
    -k "$chip and (hello_world or gpio or nmea or console or http or gatt_server)"
done
ESP32TL_RUNNER=/tmp/after .venv/bin/python scripts/check-determinism.py
```

On CI's runner the same commands ran in a workflow on `push` to a temporary branch, the workloads of
the RISC-V chips, the classic ESP32 and the S3 in a job each, whose logs were read and the branch
deleted. On the M2 Pro the images were built with a local ESP-IDF v5.5.5 (`IDF_LOCAL=1`), and the
workloads ran with `--pairs 21`, `crypto` and `s3` with `--pairs 9`; the cuts alone were measured there
with a runner built against `1cf68a6` as `/tmp/after`.

### Long runs of a lone core on the classic ESP32 (#435)

With the images of #415 and `bt_s3`'s of #423, and the "before" build from the runner at `74a1d1e3`, the
commit before #435 moved the pin:

```sh
(cd runner && cargo build --release --locked) && cp runner/target/release/esp32tl-runner /tmp/after
mkdir /tmp/before-src && git archive 74a1d1e3 runner | tar -x -C /tmp/before-src
(cd /tmp/before-src/runner && cargo build --release --locked) &&
  cp /tmp/before-src/runner/target/release/esp32tl-runner /tmp/before
.venv/bin/python tools/idle_skip/measure.py /tmp/before /tmp/after --pairs 7 \
  idle modem bt wifi crypto s3 bt_s3
printf '#!/bin/sh\nESP32SIM_VQ=1 exec /tmp/after "$@"\n' >/tmp/single && chmod +x /tmp/single
.venv/bin/python tools/idle_skip/measure.py /tmp/single /tmp/after --pairs 7 \
  idle modem bt wifi crypto
ESP32TL_RUNNER=/tmp/after .venv/bin/python scripts/check-determinism.py
```

For the share of long runs, a build of the runner that prints `m.machine_ref().vq_stats` beside the end
line in `runner/src/main.rs`: its second number is the rounds run in long runs, each of 64 instructions,
and its first the runs. On CI's runner the same commands ran in a workflow on `push` to a temporary
branch, whose logs were read and the branch deleted. On the M2 Pro the images were built with a local
ESP-IDF v5.5.5 (`IDF_LOCAL=1`), and the pairs were 21, nine for `crypto`, `s3` and `/tmp/single`.

### CASIC probe (#333)

Build `tools/casic_probe` for the classic ESP32 in the v5.3.6 container, flash a LilyGO T-A7670G
whose L76K is fitted, and record its console from an EN reset, with `PORT` the board's serial
port. `capture.py` resets the chip through RTS, writes the whole console to the file and prints
all but the NMEA; the run ends with `casic_probe: done` after about 100 s. Power-cycle the board
afterwards, to drop the AID-INI the receiver was given.

```sh
docker run --rm -v "$PWD":/project -w /project/tools/casic_probe \
  espressif/idf:v5.3.6@sha256:cee52f0c4fdaf088992a7a739f5993154e95cf1d3ab61c24f5b40e6d56a3a070 \
  idf.py -B build-probe -D SDKCONFIG=build-probe/sdkconfig set-target esp32 build
(cd tools/casic_probe/build-probe &&
  ../../../.venv/bin/python -m esptool --chip esp32 --port "$PORT" -b 460800 write-flash @flash_args)
.venv/bin/python -I tools/casic_probe/capture.py "$PORT" casic-probe.log 180
grep -E '^(RESULT|CASIC) ' casic-probe.log
```

Each `RESULT <case> <i> <answer> <after> <busy>` line says whether the frame got ACK-ACK, ACK-NAK
or nothing within 1.5 s, the microseconds from the end of the write to the answer's first byte,
and whether the receiver was sending NMEA when the write ended.
