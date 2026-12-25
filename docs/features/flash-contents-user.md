# Flash contents from a test

`board.nvs()` gives the firmware configuration before it boots, or while the board is off between
two boots, `board.write_partition()` puts the test's own bytes into any unencrypted partition at the
same moments, and `board.flash()` reads back what the firmware has written. The test names a
partition in the build's own table and supplies or reads namespaces and keys, or bytes. esp32tl
knows their NVS types, not what those keys or bytes mean to a product.

## Supply NVS before power-on

```python
from esp32tl import u16


def test_connects(board):
    board.nvs(
        {
            "config": {
                "broker_host": "broker.test",
                "broker_port": u16(8883),
                "broker_ca": b"certificate bytes",
            },
        }
    )
    board.power_on()
    board.console.expect_exact("connected")  # the firmware's own message
```

The app still comes from the [`app_path` marker](pytest-plugin-user.md). The partition table is
the one the build flashes: the `partition-table` entry of an ESP-IDF build's `flasher_args.json`,
or the table at `0x8000` of a PlatformIO build, in `partitions.bin` or `firmware.factory.bin`
([builds](builds-user.md)). `board.nvs(namespaces, partition="nvs", *, merge=False)` resolves
`partition` by name in that table; use `partition="settings"` for another NVS partition.
No flash offset belongs in the test.

Without `merge`, each call supplies a **whole partition**: the partition holds the test's keys and
nothing else, replacing any image supplied by the build. A later successful call for the same
partition replaces the earlier call. With `merge=True` the test's keys go **over what the partition
holds now**, and every namespace and key the test does not name keeps its value: before the first
power-on, what the build flashes there and what earlier `board.nvs` calls gave; after a power-off,
what the firmware left in the flash. A key the test names takes the test's value and type. Calls for
different partitions are independent. An empty mapping creates empty NVS, or, with `merge`, leaves
the keys as they are. The source build is never edited; each run gets its own image beside its
`dut.log`, `nvs-9000.bin` for a partition at `0x9000`, retained after teardown. A write between two
boots gets a file of its own, named by the board's time in nanoseconds, `nvs-9000-t2000000000.bin`,
and `nvs-9000-t2000000000-2.bin` for a second write in the same instant, so the image the run
started with stays as it was.
Firmware changes to emulated flash are not saved back to that image:
[read them with `board.flash()`](#read-the-flash-of-a-run).

A merge keeps the values, not how the firmware laid them out: the partition is written anew, so NVS
items move, erased entries and old copies of a key are gone, and a blob the firmware wrote in the
old single-entry format comes back in the chunked one, which `nvs_get_blob` reads alike. NVS keeps
a key written with two types as two keys, `config/port` as a `u16` and as a string, and the new
partition holds one value a key, so a merge that does not name such a key is refused before it
writes anything; naming it replaces both.

`board.nvs(...)` is supported on esp32sim only. On serial it skips with
`serial: NVS contents cannot be configured on this backend`, without generating or writing a
replacement partition.

## Change NVS between two boots

After `board.power_off()` the board stays off until `board.power_on()`, and `board.nvs(...)` writes
into its flash meanwhile, for the firmware's next boot to read. So a test provisions one key while
keeping what the firmware stored on its first boot, a counter, a calibration or a pairing, or
changes a setting between two boots of the same run:

```python
from esp32tl import u32


def test_keeps_its_count_through_a_new_setting(board):
    board.power_on()
    board.console.expect_exact("persistence: done")  # the firmware's own message
    board.power_off()
    board.nvs({"persistence": {"note": "from the test"}}, merge=True)
    assert board.flash().nvs()["persistence"] == {"boots": u32(2), "note": "from the test"}
    board.power_on()
    board.console.expect_exact("persistence: note=from the test")
```

The write takes none of the board's time: `board.now` stands where it was, in the instant of the
`power_off()` or after a wait with the board off. `board.flash()` reads the new partition at once.
While the board is on, `board.nvs(...)` is refused: the firmware could be writing the same flash.

## Write bytes into a partition

`board.write_partition(name, data, *, offset=0)` writes `data`, as it is, into the partition `name`
of the build's table, `offset` bytes from the partition's start: the first part of an app image in
an OTA slot, a file system image, a calibration block, or an NVS image made elsewhere. It works when
`board.nvs` does: before the first power-on, and while the board is off after `board.power_off()`.

```python
from esp32tl import u32


def test_resumes_the_download(board, image_bytes, checkpoint):
    # the slot holds what a download wrote up to its checkpoint, and NVS says how far it got
    board.write_partition("ota_1", image_bytes[:checkpoint])
    board.nvs({"ota": {"written": u32(checkpoint)}}, merge=True)
    board.power_on()
    board.console.expect_exact("ota: resuming at")  # the firmware's own message
```

Only the bytes of `data` change. The rest of the partition keeps what it holds: before the first
power-on, what the build flashes there and what the test wrote before; after a power-off, what the
firmware left in the flash. Nothing is erased around the bytes, so a write that should leave the
rest of a partition erased writes the `0xff` bytes itself, for example
`data.ljust(size, b"\xff")` with `size` the partition's size in the build's table
(`partitions.csv`); after the first power-on `board.flash().table[name].size` gives it too.

Writes apply in the order the test makes them, `board.nvs` and `board.write_partition` alike: where
two overlap, the later one's bytes are there. A `board.nvs` call writes its whole partition, so it
goes over every earlier `write_partition` into that partition; a `write_partition` after it goes over
part of the NVS image, and a `board.nvs(..., merge=True)` after a `write_partition` reads the values
of the NVS that write left. Before the first power-on, the runner starts with the build's files, then
each write in that order; a later `board.nvs` for the same partition takes the place of the earlier
one, at the end of the order. After a power-off each write goes into the flash at the call, takes
none of the board's time, and `board.flash()` reads it at once.

Each write before the first power-on gets a file of its own beside `dut.log`, named by its offset
from the flash's start, `partition-210000.bin` for the start of a partition at `0x210000`, then
`partition-210000-2.bin` for a second write at the same offset. A write between two boots gets
`partition-210000-t2000000000.bin`, by the board's time, as `board.nvs` does. The build's own files
are never edited. A test that writes a partition and never powers on fails teardown, as one that
supplies NVS does: `esp32sim: the test set up the partition 'ota_1' and never called
board.power_on(): it ran no firmware`. The run report records the call with the size and offset
and without the bytes: `board.write_partition('ota_1', <1048576 bytes>, offset=0x0)`.

An app image from another build that the firmware is to boot needs its ELF named with
`board.bluetooth.add_elf(path)` on a run with the [`bt` fixture](bluetooth-peer-user.md), as after an
update the firmware downloads itself. A slot boots once the OTA data selects it, which a test can
write too, into the `otadata` partition; [`board.flash().ota()`](#read-the-flash-of-a-run) reads it
back.

`board.write_partition(...)` is supported on esp32sim only. On serial it skips with
`serial: partition contents cannot be written on this backend`.

### Errors when writing bytes

- While the board is on: `BoardOff: board.write_partition: the board is on: call board.power_off() first, and write the flash while it is off`.
- Once the run has ended: `RunEnded`, which says when and why.
- Missing partition: `BackendError: the build has no partition 'ota_1': it has nvs, phy_init, factory`.
- More bytes than the partition holds from `offset`: `BackendError: board.write_partition: 3 bytes at 0x5ffe end past partition 'settings', of 0x6000 bytes`.
- A partition the table marks encrypted: `BackendError: board.write_partition: partition 'NAME' is marked encrypted, and esp32tl writes unencrypted partitions only`.
  A read-only one is written: the flag stops the firmware, not the flasher.
- Empty `data`: `ValueError: board.write_partition: no bytes to write`; a negative `offset`:
  `ValueError: board.write_partition: offset -1 is before the partition`.
- `data` that is not `bytes`, `bytearray` or `memoryview`: `TypeError: board.write_partition: data must be bytes, not str`;
  an `offset` that is not an `int`: `TypeError: board.write_partition: offset must be an int, not float`.
- On an ESP32-P4, bytes before the first power-on that start with an app image for the chip's other
  silicon revision: the runner refuses the file as it starts, so the run ends there, with
  `was built for ESP32-P4 rev` in its last output. After a power-off the runner writes them
  unchecked.
- From a handler of the test's, as the broker's `on_publish`: `RuntimeError`, as for the
  [board's other calls](esp32sim-backend-user.md).
- The runner refused the write: `BackendError: board.write_partition: the runner cannot write the flash: ERROR`.

A refused write leaves nothing for the runner and writes nothing into the flash of a run.

## Choose the type the firmware reads

Import the integer constructors from `esp32tl`:

| Python value | NVS type | Accepted values |
|---|---|---|
| `str` | string (`nvs_get_str`) | UTF-8, including multiline text; no NUL |
| `bytes` | binary blob (`nvs_get_blob`) | Arbitrary bytes |
| `u8(value)` | unsigned 8-bit integer | 0 to 255 |
| `i8(value)` | signed 8-bit integer | -128 to 127 |
| `u16(value)` | unsigned 16-bit integer | 0 to 65535 |
| `i16(value)` | signed 16-bit integer | -32768 to 32767 |
| `u32(value)` | unsigned 32-bit integer | 0 to 4294967295 |
| `i32(value)` | signed 32-bit integer | -2147483648 to 2147483647 |
| `u64(value)` | unsigned 64-bit integer | 0 to 18446744073709551615 |
| `i64(value)` | signed 64-bit integer | -9223372036854775808 to 9223372036854775807 |

A bare `int` is refused: NVS stores an integer's width, and the firmware must read that same
type. Booleans, floats, `None` and other objects are refused too. The constructors check their
range and accept only integers, excluding booleans.

Namespace and key names take 1 to 15 UTF-8 bytes, without NUL, CR or LF. Names are literal:
`sta.ssid` and `sta.pswd`, for example, store exactly the supplied values and add no other keys.
The partition must be unencrypted, writable NVS, at least 12288 bytes and a multiple of 4096 bytes.
The generator reports
values too large to fit. Blobs larger than 64 KiB are supported when they fit in the partition.
It is installed with esp32tl; no local ESP-IDF install is needed.

## Errors

- While the board is on: `BoardOff: board.nvs: the board is on: call board.power_off() first, and write the flash while it is off`.
- Once the run has ended: `RunEnded`, which says when and why.
- The runner refused the write: `BackendError: board.nvs: the runner cannot write the flash: ERROR`,
  `ERROR` the image's path and why; with `merge` between boots, the runner could not give the
  flash to merge over: `BackendError: board.nvs: the runner cannot dump the flash to merge over it: ERROR`.
- Missing partition: `BackendError: the build has no partition 'settings': it has nvs, phy_init, factory`
  (the available names come from that build).
- Wrong partition type or flags: `BackendError: board.nvs: partition 'factory' must be unencrypted, writable NVS`.
- Bare integer or unsupported value at `config/key`:
  `TypeError: config/key: use str, bytes, u8(), i8(), u16(), i16(), u32(), i32(), u64() or i64(); a bare int has no NVS width`.
- A generator failure raises `ValueError` with `NVS generator failed: ERROR` and the generator's
  exception message.
- A string that is not UTF-8, as `board.flash().nvs()` reads one the firmware wrote, and so as a
  merge would write it back: `ValueError: config/key: an NVS string is written as UTF-8, and this one holds bytes that are not (surrogates): give the key a value of its own`.
  Naming the key in the merge replaces it.
- A merge over a key the firmware wrote with two types, which the test does not name:
  `BackendError: board.nvs: config/port holds a u16 and a string in partition 'nvs', which a merge cannot keep both of: give config/port a value in the test's keys, or write without merge`.

A failed validation or generation leaves a previous successful image for that partition intact,
and writes nothing into the flash of a run. A passing test that sets up NVS without powering on
fails teardown, for example: `esp32sim: the test set up the NVS partition 'nvs' and never called
board.power_on(): it ran no firmware`. The run report records the call, the partition's name and
`merge=True` when it is given, without the configuration values: `board.nvs(partition='nvs',
merge=True)`.

## Read the flash of a run

`board.flash()` returns a `FlashSnapshot`, an immutable copy of the whole flash at this instant,
as large as the board's flash ([the flash a run gets](board-profiles-user.md#the-flash-a-run-gets)),
from which the test reads a partition by name, NVS by namespace and key, and the OTA state:

```python
from esp32tl import u32


def test_counts_its_boots(board):
    board.power_on()
    board.console.expect_exact("ready")  # the firmware's own message
    snapshot = board.flash()
    assert snapshot.nvs()["persistence"]["boots"] == u32(2)
    settings = snapshot.partition("storage")  # the bytes of a partition in the build's table
    assert snapshot.ota().boot_partition == "ota_0"
```

A test can read it at any time from `board.power_on()` on, as often as it likes:

- **While the board stands still.** The board's time does not move, and neither does `board.now`:
  the runner writes its flash in the turn the test holds it at. At time 0, before the firmware's
  first instruction, the flash holds the build and the NVS and bytes the test wrote.
- **After `board.reset()` or `board.power_off()`.** The flash keeps what the firmware wrote through
  both, and reads the same with the supply off. `power_off()` comes into effect at the next wait,
  and a read in between sees the same flash.
- **At the end of a run.** After `RunEnded`, or with the runner gone for any reason short of a crash
  of its own, `board.flash()` reads what the run left, which covers what the firmware wrote after
  the test last looked. In a fixture's teardown it works until the `board` fixture's own teardown
  has run.

The firmware may be a little ahead of what the test has seen: the board stops at the end of a slice
of emulated time, up to a millisecond past the console line the test just read. So order a test on
what the firmware prints after it writes, not before.

`partition(name)` gives the bytes of a partition of the build's own table, whatever is in it.

`nvs(partition="nvs")` gives a new mapping each time, in the shape `board.nvs(...)` takes: strings as
`str`, blobs as `bytes`, integers as `Typed` with the type the firmware wrote them with, so
`u32(2)` is not `u8(2)`. A namespace with no key left reads as an empty mapping. What was erased is
gone. A power cut leaves a key written twice, or half-written, and `nvs` reads what `nvs_get_*`
would find on the next boot: the later write when it is whole, and never a string's or blob's data
as if it were entries. Two exceptions to `nvs_get_*`: NVS
keeps a key written with two types as two keys, and `nvs` reads the later one; and a string that is
not UTF-8 keeps its bytes as surrogates (`surrogateescape`) rather than failing the read of the
others; `board.nvs(...)` cannot write such a string back.

`ota()` gives the two entries of the OTA data partition, in their order, and the app partition they
select now, as `esp_ota_get_boot_partition()` finds it:

| `OtaData` / `OtaEntry` field | What |
|---|---|
| `boot_partition` | The name of the app partition the entries select, as `esp_ota_get_boot_partition()` finds it: the slot of the highest valid `seq`; with no valid entry, the `factory` app, else the first OTA slot |
| `entries` | Two `OtaEntry`s, one for each sector of the partition |
| `seq` | `ota_seq`; `4294967295` when the sector is erased |
| `state` | `new`, `pending_verify`, `valid`, `invalid`, `aborted` or `undefined` (`esp_ota_img_states_t`); a value it does not know, in hex |
| `valid` | `bootloader_common_ota_select_valid`: its `seq` is set, its CRC holds, and its state is neither `invalid` nor `aborted` |

`boot_partition` is not always what boots next. With rollback on
(`CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE`), the bootloader marks an entry still `pending_verify` as
`aborted` when it starts, before it selects. So a reset before the new app has confirmed itself boots
the slot before it, though `ota()` named the new one just before that reset; read it again after the
boot to see the rollback. Likewise an entry `new` reads as `pending_verify` once the next boot's
bootloader has run.

With rollback on, the bootloader writes the OTA data during the boot, not at the reset: an entry
`new` becomes `pending_verify`, and one still `pending_verify` becomes `aborted`, once the ROM has
handed over to the bootloader and it has read the OTA data, a few milliseconds of the board's time
after the reset (some 5 ms with `firmware/ota_state` on the classic ESP32). A boot starts at the
reset ([`board.boots`](pytest-plugin-user.md#resets-and-power-cycles)), so a read right after the
reset sees the OTA data as the boot before left it: `new`, or `pending_verify` about to be aborted.
Right after `board.reset()` the board has not run at all. A test that waits `board.wait(ms(1))` at a
time until `board.boots` has the boot reads within a millisecond of the reset, before the
bootloader. When `board.wait_until(board.next_boot(), ...)` returns, the board is at the link's
first turn after the reset, which can be up to 100 ms later, so that read sees either. Read the
result after something the new boot does, such as a line the app prints. A console expect matches
only output after what the test last matched, so match a line the old app prints before it restarts,
then the new app's:

```python
board.console.expect_exact("ota_state: updated running=factory", timeout=30)  # the old app restarts
board.console.expect_exact("ota_state: booted running=ota_0", timeout=30)  # printed by the new boot
assert board.flash().ota().entries[0].state == "pending_verify"
```

The partition table comes from the build, and a firmware that rewrites its own table is not followed.
`board.flash()` is supported on esp32sim only. On serial it skips with
`serial: flash contents cannot be read on this backend`: esptool would put the chip in download mode
and break the run ([decision](../decisions/harness.md#a-real-board-does-not-read-its-flash-the-test-skips)).

### Errors when reading

- Before power-on: `BoardOff: board.flash: read the flash after board.power_on(): until then it holds the build and what the test wrote into it`.
- Missing partition: `ValueError: the build has no partition 'x': it has nvs, phy_init, factory`, as
  `board.nvs` says it. `ota()` on a build without one: `ValueError: the build has no OTA data partition: it has nvs, phy_init, factory`.
- `nvs()` on another kind of partition, or an encrypted one: `ValueError: board.flash: partition 'factory' is not unencrypted NVS`.
- A page of a newer NVS format than ESP-IDF v5.3.6 writes: `ValueError: NVS page at 0x1000: format 0xfd is newer than version 2`.
- The runner could not write the file: `BackendError: board.flash: the runner cannot write the flash: PATH: ERROR`.
- A runner that crashed and left no file, or a read after the `board` fixture's teardown:
  `BackendError: board.flash: the run left no flash to read: No such file or directory; its output is in LOG`.

Each read adds `board.flash()` to the run's report, without what it read.

## See also

- [Flash contents: how it works](flash-contents-technical.md).
- [Validation firmware](validation-firmware-user.md#ota_state): the firmware used to test OTA.
- [Validation firmware](validation-firmware-user.md#nvs_reader): the firmware used to test NVS.
- [The raw-write decision](../decisions/harness.md#boardwrite_partition-writes-raw-bytes-into-a-named-partition-in-the-order-of-the-tests-writes).
- [The partition-name decision](../decisions/harness.md#flash-contents-besides-the-build-go-into-a-partition-of-the-builds-own-table-by-name).
