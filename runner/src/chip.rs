//! The chips the runner emulates (`--chip`): each one is an esp32sim machine with a [`Guest`]
//! for the run loop and a [`Target`] for the setup before it. One process runs one chip, so what
//! the protocol says about it (its name in `hello`, its bus clock, its GPIOs) is the [`Profile`]
//! selected once at the start, before anything reads it.
pub mod esp32;
pub mod esp32c3;
pub mod esp32c6;
pub mod esp32p4;
pub mod esp32s3;
pub mod esp32s31;

use crate::cli;
use crate::hci;
use crate::session::Guest;
use esp_soc::board::BoardModel;
use esp_soc::{Machine, Soc, Stop};
use std::sync::OnceLock;

/// What the protocol and the run loop need to know of a chip.
#[derive(Debug, PartialEq, Eq)]
pub struct Profile {
    /// ESP-IDF's target name, `--chip` and `chip` in `hello` (protocol 5.1).
    pub name: &'static str,
    /// The chip in a message: "the classic ESP32".
    pub title: &'static str,
    /// The bus clock esp32sim counts cycles in, `Soc::CPU_HZ`: the protocol's times are
    /// nanoseconds of it (protocol §3).
    pub cpu_hz: u64,
    /// The GPIOs the chip has, as a mask: a pin of `watch` outside it is refused.
    pub gpios: u64,
    /// Its input-only GPIOs, as a mask: none of the chip's outputs may be one.
    pub input_only: u64,
    /// How many UARTs it has: routes of the others are never enabled.
    pub uarts: usize,
    /// Whether esp32sim tells the board every byte a UART sends, with its route, and the run
    /// loop reads every route (`uart_tx`, `uart_route`). Without them no UART has pins: the
    /// console on UART0 is the bytes esp32sim drains from its TX FIFO, stamped with the end of
    /// the slice they were sent in, and the peer's `console_rx` goes into its RX FIFO without
    /// being dropped: as far as the FIFO has room at once and the rest at UART0's baud rate on the
    /// P4, a byte per character time on the S31 (`Guest::take_uart0_console`,
    /// `Guest::uart0_console_input`).
    pub uart_pins: bool,
    /// Whether `--sd-spi`, an SD card slot on the board's SPI pins, is there: esp32sim tells
    /// the board the pins of each SPI transaction (`spi_transfer_pins`).
    pub sd_spi: bool,
    /// How many of the chip's I2C controllers match the board's devices by their pins, the buses
    /// `--i2c-device` puts each device on: esp32sim sets a controller's SDA and SCL from the GPIO
    /// matrix as a transaction starts on the classic ESP32 and the ESP32-S3 (two controllers), the
    /// ESP32-C3 and the ESP32-C6 (one); on the ESP32-P4 and the ESP32-S31 it does not, and a
    /// device with pins would never answer there, so `--i2c-device` is refused.
    pub i2c_buses: u8,
    /// Whether `--wifi-sta`, a virtual station joining the guest's access point, is there.
    pub wifi_station: bool,
    /// Whether `--wifi`, a virtual access point, is there.
    pub wifi: bool,
    /// Why neither `--wifi` nor `--wifi-sta` is there, after the chip's name in their usage
    /// error; empty on a chip that has them.
    pub no_wifi: &'static str,
    /// Whether `--bt`, esp32sim's VHCI hooks, is there.
    pub bt: bool,
    /// Whether the chip has a USB-Serial/JTAG controller, which `--console-port usb` reads and
    /// writes: esp32sim's `UsbSerialJtag`, the first of the streams `console_take` returns.
    pub usb_serial_jtag: bool,
    /// The sizes, in MiB, `--psram-mb` can give the chip besides 0; none if esp32sim gives it
    /// no PSRAM.
    pub psram_mb: &'static [usize],
    /// The reset causes its ROM reports but a power-on's, ESP-IDF's `soc_reset_reason_t` of
    /// `components/soc/<chip>/include/soc/reset_reasons.h`: the causes the peer's `chip_reset` may
    /// give a warm reset (protocol 5.18).
    pub reset_causes: &'static [u32],
}

/// Every chip `--chip` takes, in the order the usage lists them.
pub const ALL: [&Profile; 6] = [
    &esp32::PROFILE,
    &esp32s3::PROFILE,
    &esp32c3::PROFILE,
    &esp32c6::PROFILE,
    &esp32p4::PROFILE,
    &esp32s31::PROFILE,
];

/// The chip named `name`, in any case.
pub fn by_name(name: &str) -> Option<&'static Profile> {
    let name = name.to_ascii_lowercase();
    ALL.into_iter().find(|p| p.name == name)
}

static SELECTED: OnceLock<&'static Profile> = OnceLock::new();

/// Selects the chip of this run, once, before the run reads it; a second call changes nothing.
pub fn select(profile: &'static Profile) {
    let _ = SELECTED.set(profile);
}

/// The chip of this run: the classic ESP32 until [`select`] names another, as in the unit tests.
pub fn selected() -> &'static Profile {
    SELECTED.get().copied().unwrap_or(&esp32::PROFILE)
}

/// A chip's machine, as the setup before the run needs it: what differs between esp32sim's
/// chips. What they share is `esp_soc::Machine`, reached through [`Target::machine`].
pub trait Target: Guest + Sized {
    type Soc: Soc;
    const PROFILE: &'static Profile;
    /// A machine with `flash_size` bytes of flash and the MAC esp32sim gives the chip.
    fn new(flash_size: usize) -> Self;
    fn machine(&mut self) -> &mut Machine<Self::Soc>;
    fn machine_ref(&self) -> &Machine<Self::Soc>;
    fn set_psram_size(&mut self, _bytes: usize) -> Result<(), String> {
        Err(format!("{} has no PSRAM in esp32sim", Self::PROFILE.name))
    }
    /// Puts `board` on the chip's pins, or none, as esp32sim's `--board none`.
    fn install_board(&mut self, board: Option<Box<dyn BoardModel>>);
    /// `--wifi`: esp32sim's access point or virtual station, with the network behind it on the
    /// socket.
    fn attach_wifi(&mut self, wifi: &cli::Wifi) -> Result<(), String>;
    /// `--bt`: esp32sim's VHCI hooks over the symbols of `elf`, with the forwarder in place of
    /// esp32sim's virtual controller.
    fn forward_bt(&mut self, elf: &esp_soc::elf::Elf, hci: hci::Shared) -> Result<(), String>;
    /// esp32sim's `[emu] wifi` lines at the end of the run.
    fn wifi_report(&self) -> String {
        String::new()
    }
    /// What the chip's reset leaves wrong in esp32sim, put right after every reset.
    fn after_reset(&mut self) {}
}

/// Runs to the end without a peer: through every chip reset the firmware asks for, as the ROM
/// would after one, until `--max-seconds` or a stop of any other kind.
pub fn run_free<T: Target>(t: &mut T) -> Stop {
    loop {
        let stop = t.machine().run(u64::MAX);
        // whatever the guest printed before the stop comes out before what the runner says
        t.machine().drain_console();
        match stop {
            Stop::SwReset => {
                let cause = t.chip_reset();
                eprintln!(
                    "esp32tl-runner: chip reset at {:.6} s, cause {cause:#x}",
                    t.machine_ref().seconds()
                );
            }
            stop => return stop,
        }
    }
}

/// `Guest::reset_hint` on a chip whose reset-reason hint register is at `address` of its bus:
/// read there as the runner reads the bus, without a CPU's cost.
pub(crate) fn read_reset_hint(bus: &mut impl emu_core::Bus, address: u32) -> u32 {
    bus.read32_unpriced(address)
        .expect("the reset-reason hint register is mapped")
}

/// Writes the reset-reason hint `hint` at `address`, as the runner writes the bus: what ESP-IDF's
/// `esp_reset_reason()` reads at the next boot (`components/esp_system/port/soc/<chip>/
/// reset_reason.c`). Puts the hint back after a reset of esp32sim that makes the register anew,
/// which the chip keeps through every reset but a power-on, and writes the one a warm
/// `chip_reset` of the peer gives (`Guest::request_reset`).
pub(crate) fn write_reset_hint(bus: &mut impl emu_core::Bus, address: u32, hint: u32) {
    bus.write32_unpriced(address, hint)
        .expect("the reset-reason hint register is mapped");
}

/// `Guest::wifi_access_point` on a chip whose Wi-Fi is esp32sim's shared `StationLink`: a fresh
/// access point, as at power-on, with the networks around it.
pub(crate) fn ap_on_air(
    link: &mut esp_soc::wifi::StationLink,
    wifi: &cli::Wifi,
    debug: &esp_soc::DebugFlags,
) {
    let cfg = wifi.access_point().expect("asked with --wifi only");
    link.attach_new(cfg, None, debug);
    link.set_beacons(wifi.nearby().to_vec());
}

/// `Guest::wifi_back` on such a chip. Without a virtual station beside it the access point is
/// attached afresh. With one it takes the silent one's place in the link (`ap_silent`), as
/// esp32sim's `attach` would drop the station, and with it the guest's client.
pub(crate) fn ap_back(
    link: &mut esp_soc::wifi::StationLink,
    wifi: &cli::Wifi,
    debug: &esp_soc::DebugFlags,
) {
    let Some(mac) = link.station().map(|s| s.cfg.mac) else {
        return ap_on_air(link, wifi, debug);
    };
    let cfg = wifi.access_point().expect("asked with --wifi only");
    let mut fresh = esp_soc::wifi::VirtualAp::new(cfg, debug.has("wifi-frames"));
    let ap = link
        .ap_mut()
        .expect("attached with the station beside it (`attach_wifi`)");
    fresh.stats = ap.stats;
    fresh.queue = std::mem::take(&mut ap.queue);
    fresh.queue.retain(|f| sent_by(&f.frame, mac));
    *ap = fresh;
    link.set_beacons(wifi.nearby().to_vec());
}

/// Puts an access point in the link's first place that no guest hears: no beacon, and a BSSID and
/// an SSID no frame names, so that only a probe request gets an answer (esp32sim reads the frame's
/// empty FCS slot as an empty SSID, so any of them), which `ap_hush` takes back before it is due.
/// esp32sim removes an access point only together with the virtual station (`StationLink::attach`),
/// which has to stay. The counts of esp32sim's line at the end of the run go on with the one that
/// comes back (`ap_back`).
fn ap_silent(ap: &mut esp_soc::wifi::VirtualAp) {
    let mut cfg = ap.cfg.clone();
    (cfg.ssid, cfg.bssid, cfg.psk) = (String::new(), SILENT, None);
    let stats = ap.stats;
    *ap = esp_soc::wifi::VirtualAp::new(cfg, false);
    ap.stats = stats;
    (ap.next_beacon_us, ap.wake_us) = (u64::MAX, u64::MAX);
}

/// The BSSID of `ap_silent`'s access point, which `cli::parse` takes for no other.
pub(crate) const SILENT: [u8; 6] = [0; 6];

/// `Guest::wifi_hush` on such a chip: takes back what the silent access point of `ap_silent`
/// answered in the slice that ended. A probe response is due 1500 µs after its probe
/// (`VirtualAp::on_station_tx`), and a slice of a guest that is awake lasts 1 ms at most
/// (`Session::slice_end`), so none is delivered, and none counts as an answer.
pub(crate) fn ap_hush(link: &mut esp_soc::wifi::StationLink) {
    let Some(mac) = link.station().map(|s| s.cfg.mac) else {
        return;
    };
    if let Some(ap) = link.ap_mut().filter(|ap| ap.cfg.bssid == SILENT) {
        let answered = ap.queue.len();
        ap.queue.retain(|f| sent_by(&f.frame, mac));
        let taken = (answered - ap.queue.len()) as u64;
        ap.stats.1 = ap.stats.1.saturating_sub(taken);
    }
}

/// Whether the 802.11 frame's transmitter address (A2) is `mac`: of the frames an access point's
/// queue holds, the virtual station's deauthentication (`station_leaves`).
fn sent_by(frame: &[u8], mac: [u8; 6]) -> bool {
    frame.get(10..16) == Some(&mac[..])
}

/// `Guest::station_leaves` on such a chip, at `now_us` of the bus's time: the virtual station
/// tells the guest's access point that it is leaving, as a phone whose Wi-Fi is switched off does.
/// esp32sim's station has no such call and lets nobody at its queue, so the frame goes through the
/// queue of the access point beside it, whose frames reach the same radio; the link marks it by
/// its addresses as one for the guest's access point (`StationLink::rx_match`). One that is not
/// joined or joining has nobody to tell.
pub(crate) fn station_leaves(link: &mut esp_soc::wifi::StationLink, now_us: u64) {
    let Some((mac, bssid)) = link
        .station()
        .filter(|s| s.state != esp_soc::wifi::sta::StaLink::Listening)
        .map(|s| (s.cfg.mac, s.bssid()))
    else {
        return;
    };
    if let Some(ap) = link.ap_mut() {
        ap.queue.push(esp_soc::wifi::AirFrame {
            at_us: now_us,
            frame: crate::session::deauthentication(bssid, mac, bssid, 0),
        });
    }
}

/// `Guest::station_off` on such a chip: whether the virtual station's deauthentication is on its
/// way, or has nobody to go to any more, as the station lost the guest's access point meanwhile.
/// Then nothing of it is left in the queue, and the caller takes it off the air.
pub(crate) fn station_gone(link: &mut esp_soc::wifi::StationLink) -> bool {
    let Some((mac, listening)) = link.station().map(|s| {
        let listening = s.state == esp_soc::wifi::sta::StaLink::Listening;
        (s.cfg.mac, listening)
    }) else {
        return true;
    };
    let Some(ap) = link.ap_mut() else {
        return true;
    };
    if listening {
        ap.queue.retain(|f| !sent_by(&f.frame, mac));
    }
    let gone = !ap.queue.iter().any(|f| sent_by(&f.frame, mac));
    if gone && let Some(line) = link.station().and_then(station_line) {
        eprintln!("{line}");
    }
    gone
}

/// esp32sim's line on a virtual station that is about to be replaced, and its counts, its lease
/// and why it never joined with it: what the end of the run prints of one still in the link
/// (`Target::wifi_report`). `None` for one that never heard the guest's access point.
pub(crate) fn station_line(sta: &esp_soc::wifi::sta::VirtualSta) -> Option<String> {
    (sta.attempts > 0 || sta.problem.is_some())
        .then(|| format!("{}; then switched off by the peer", sta.report()))
}

/// What stands in the link for the virtual station while it is off the air: esp32sim replaces a
/// station beside access points, but does not remove one. Its SSID is longer than the 32 bytes a
/// beacon's can be, so it never joins, and a station that is not joined sends nothing.
pub(crate) fn absent(mut cfg: esp_soc::wifi::sta::StaConfig) -> esp_soc::wifi::sta::StaConfig {
    cfg.ssid = format!("{} (off the air, as the peer switched it)", cfg.ssid);
    cfg
}

/// `Guest::station_state` on a chip whose Wi-Fi is esp32sim's shared `StationLink`: whether the
/// virtual station has joined the guest's access point, and how many joins it has completed;
/// `None` without a virtual station.
pub(crate) fn station_state(link: &esp_soc::wifi::StationLink) -> Option<(bool, u64)> {
    link.station()
        .map(|s| (s.state == esp_soc::wifi::sta::StaLink::Joined, s.stats.0))
}

/// `Guest::wifi_leave` on such a chip, at `now_us` of the bus's time. esp32sim's station does not
/// notice beacons that stop coming, so the access point tells it it is leaving, as one that shuts
/// down does: a deauthentication ahead of anything it had queued but beacons, then no more
/// beacons. Until it has left it still answers a station that tries again, which the next slice
/// boundary deauthenticates again; it goes off the air once the deauthentication, or what it
/// answered before it, is on its way. With a virtual station beside it, it leaves a silent one in
/// its place (`ap_silent`).
pub(crate) fn ap_leave(link: &mut esp_soc::wifi::StationLink, now_us: u64) -> bool {
    use esp_soc::wifi::{self, StaState};
    let mac = link.station().map(|s| s.cfg.mac);
    let Some(ap) = link.ap_mut() else {
        return true;
    };
    if ap.state != StaState::Idle {
        let bssid = ap.cfg.bssid;
        let deauth = crate::session::deauthentication(ap.sta, bssid, bssid, ap.seq);
        ap.seq = ap.seq.wrapping_add(1);
        ap.queue
            .retain(|f| wifi::is_beacon(&f.frame) || mac.is_some_and(|mac| sent_by(&f.frame, mac)));
        ap.queue.push(wifi::AirFrame {
            at_us: now_us,
            frame: deauth,
        });
        ap.state = StaState::Idle;
        ap.next_beacon_us = u64::MAX;
        return false;
    }
    if ap.queue.iter().any(|f| !wifi::is_beacon(&f.frame)) {
        return false;
    }
    if mac.is_some() {
        ap_silent(ap);
    } else {
        link.attach(None, None);
    }
    true
}

/// How esp32sim's `[ble]` lines begin when it could not start the guest's Bluetooth controller,
/// at the pin, `cb4bdb4`: a line that begins with one of these ends a run under `--bt`
/// (`Guest::take_bt_line`, protocol §9). The guest's `esp_bt_controller_init` has had an error
/// then, and goes on with no controller.
///
/// The classic ESP32, the S3 and the C3, `esp-soc/src/ble/vhci.rs`: `install`'s three refusals
/// (`:187`, `:191`, `:197`) and the errors of its three `load_bytes` (`:201-203`), the bus's
/// `load: address {a:#010x} not mapped` (`esp32/src/bus.rs:678`, `esp32s3/src/bus.rs:768`,
/// `esp32c3/src/bus.rs:541`) or on the classic chip's PSRAM `load: address {a:#010x}: {fault:?}`
/// (`esp32/src/bus.rs:673`), all of which the `Init` hook notes (`:258-261`); and the `Created`
/// hook's `controller task creation failed: {arg:#x}` (`:271`). The C6, `esp32c6/src/ble.rs`:
/// `install`'s two refusals (`:244`, `:246`), which the `Init` hook notes (`:469-471`), and
/// `init_next`'s `native initialization step {step} failed: {result:#x}` (`:264`), and for a
/// Bluedroid host through VHCI (mikroverk/esp32sim#492) `VHCI initialization reached step {step},
/// which it does not run` (`:259`); its `{adapter} initialization step {step} returned invalid
/// result {result:#x}` (`:299`) begins with `native` or `VHCI`. Other `[ble]` lines, the LE-only
/// note of mode 2 or a refused packet, do not end it.
pub const BT_CONTROLLER_FAILURES: &[&str] = &[
    "BLE controller init does not match the guest calling convention",
    "BLE controller init crosses a noncontiguous flash mapping",
    "BLE cannot read trampoline memory",
    // no other `[ble]` line at the pin begins so: only `install` loads into the bus
    "load: address ",
    "controller task creation failed: ",
    "BLE init is not mapped to flash",
    "BLE init crosses a noncontiguous flash mapping",
    "native initialization step ",
    // both of the C6's VHCI initialization failures; its other VHCI lines begin otherwise
    "VHCI initialization ",
];

/// Whether `line`, one of esp32sim's `[ble]` lines without the prefix, says it could not start
/// the guest's Bluetooth controller ([`BT_CONTROLLER_FAILURES`]).
pub fn bt_controller_failed(line: &str) -> bool {
    BT_CONTROLLER_FAILURES
        .iter()
        .any(|start| line.starts_with(start))
}

/// `Guest::flash` on a chip whose Bluetooth is esp32sim's: with `--bt`, from the guest's
/// `esp_bt_controller_init` until the next `reboot()`, esp32sim's trampoline sits in the flash
/// over the function's code (`install`: `esp-soc/src/ble/vhci.rs:182-205` on the VHCI chips,
/// `esp32c6/src/ble.rs:242-252` on the C6), which the guest never wrote. `patch` is what
/// `SocBus::flash_patch` gives: the offset of the trampoline and the code it covers, which every
/// chip with a trampoline keeps in its `Ble::original_flash` (`esp32/src/soc.rs:204`,
/// `esp32s3/src/soc.rs:162`, `esp32c3/src/soc.rs:138`, `esp32c6/src/soc.rs:125`).
pub(crate) fn flash_without_trampoline<'a>(
    flash: &'a [u8],
    patch: Option<(usize, &[u8])>,
) -> std::borrow::Cow<'a, [u8]> {
    let Some((offset, code)) = patch else {
        return std::borrow::Cow::Borrowed(flash);
    };
    let mut copy = flash.to_vec();
    copy[offset..offset + code.len()].copy_from_slice(code);
    std::borrow::Cow::Owned(copy)
}

/// `ESP_APP_DESC_MAGIC_WORD`, the first word of an image's `esp_app_desc_t`
/// (`components/esp_app_format/include/esp_app_desc.h`).
const APP_DESC_MAGIC: u32 = 0xabcd_5432;
/// Where `app_elf_sha256` is in `esp_app_desc_t`: after the magic word, `secure_version`,
/// `reserv1[2]`, `version[32]`, `project_name[32]`, `time[16]`, `date[16]` and `idf_ver[32]`.
const APP_ELF_SHA256: u32 = 144;

/// The `app_elf_sha256` of the `esp_app_desc_t` at `desc` of the bus: the SHA-256 of the ELF the
/// image was built from, which esptool's `elf2image` writes into the image. `None` where `desc` is
/// unmapped or holds no descriptor. Read as the runner reads the bus; an unmapped read records the
/// fault in the bus, which `follow_app!` puts back as it was.
pub(crate) fn app_elf_sha256(bus: &mut impl emu_core::Bus, desc: u32) -> Option<[u8; 32]> {
    if bus.read32_unpriced(desc).ok()? != APP_DESC_MAGIC {
        return None;
    }
    let mut hash = [0; 32];
    for (at, byte) in (desc + APP_ELF_SHA256..).zip(&mut hash) {
        *byte = bus.read8_unpriced(at).ok()?;
    }
    Some(hash)
}

/// `Guest::running_app` and `Guest::bt_hooks` on a chip whose Bluetooth is esp32sim's VHCI or the
/// C6's NimBLE adapter: its bus keeps the address of its last fault in `last_fault`, its `Ble`
/// keeps the session and the `[ble]` lines in `session` and `lines`, and `enable_ble` puts in a
/// new `Ble` over an ELF's symbols. `bt_hooks` keeps the session, the forwarder in it, and the
/// lines, and flushes what the cores decoded, so that no block runs past a hook it did not have.
/// The code under esp32sim's trampoline goes back in the flash before new hooks, which would
/// otherwise forget it and `reboot()` never restore it: `enable_ble` puts it back once it accepts
/// the ELF, and keeps the old hooks, their trampoline and its copy when it refuses one
/// (`esp-soc/src/soc.rs`, `SocBus::enable_ble`, from mikroverk/esp32sim#501 on); for an app with
/// no ELF `bt_hooks` puts it back itself (`SocBus::restore_flash_patch`) before it drops the `Ble`.
macro_rules! follow_app {
    () => {
        fn running_app(&mut self, desc: u32) -> Option<[u8; 32]> {
            let fault = self.bus.last_fault;
            let hash = super::app_elf_sha256(&mut self.bus, desc);
            self.bus.last_fault = fault;
            hash
        }
        fn bt_hooks(&mut self, elf: Option<&esp_soc::elf::Elf>) -> Result<(), String> {
            let session = std::mem::take(&mut self.bus.ble.session);
            let lines = std::mem::take(&mut self.bus.ble.lines);
            let result = match elf {
                Some(elf) => esp_soc::SocBus::enable_ble(&mut self.bus, elf),
                None => {
                    esp_soc::SocBus::restore_flash_patch(&mut self.bus);
                    self.bus.ble = Default::default();
                    Ok(())
                }
            };
            self.bus.ble.session = session;
            self.bus.ble.lines = lines;
            for core in &mut self.cores {
                emu_core::Core::flush_caches(core);
            }
            result
        }
    };
}
pub(crate) use follow_app;

/// Whether `len` bytes at `offset` fit in a flash of `flash` bytes, as `Guest::write_flash` asks
/// before it writes any: esp32sim's own refusal does not say where (protocol 5.25).
pub(crate) fn fits(flash: usize, offset: usize, len: usize) -> Result<(), String> {
    match offset.checked_add(len) {
        Some(end) if end <= flash => Ok(()),
        _ => Err(format!(
            "{len} bytes at {offset:#x} end past the flash, of {flash} bytes"
        )),
    }
}

/// How many RTC slow ticks before the alarm `sleep_until` stops: esp32sim's clock tree carries a
/// phase between bus cycles and slow ticks that the runner cannot read, so the last ticks go
/// through esp32sim's own idle rounds, which wake the chip at the tick its alarm is due.
pub(crate) const WAKE_MARGIN_TICKS: u64 = 2;
/// The longest step of `sleep_until`, in bus cycles, about 9 s on the classic chip: `Bus::tick`
/// takes a `u32` of CPU cycles, and the CPU's clock is at most the bus's.
pub(crate) const SLEEP_STEP: u64 = 1 << 31;

/// `Guest::sleep_until` on any chip: while `guest.sleeps_through()`, moves the bus's clock on
/// towards `cycle` with `step`, at most `SLEEP_STEP` bus cycles at a time, and stops
/// `WAKE_MARGIN_TICKS` slow ticks of `slow_tick` bus cycles short of the alarm that
/// `alarm_ticks_left` gives, the slow ticks still to go to the RTC timer's alarm when one is armed
/// to wake the chip.
pub(crate) fn sleep_until<G: Guest>(
    guest: &mut G,
    cycle: u64,
    slow_tick: u64,
    alarm_ticks_left: impl Fn(&G) -> Option<u64>,
    mut step: impl FnMut(&mut G, u64),
) {
    while guest.sleeps_through() {
        let now = guest.cycles();
        let mut stop = cycle;
        if let Some(left) = alarm_ticks_left(guest) {
            if left <= WAKE_MARGIN_TICKS {
                return;
            }
            stop = stop.min(now + (left - WAKE_MARGIN_TICKS) * slow_tick);
        }
        if now >= stop {
            return;
        }
        step(guest, (stop - now).min(SLEEP_STEP));
    }
}

/// `step` of [`sleep_until`] on a chip whose bus ticks its devices at once: `bus_cycles` of the
/// bus through `Bus::tick`, in the CPU's cycles at its clock.
pub(crate) fn tick_bus<B: esp_soc::SocBus + emu_core::Bus>(bus: &mut B, bus_cycles: u64) {
    let cpu = bus.cpu_cycles_for_bus(bus_cycles);
    emu_core::Bus::tick(
        bus,
        u32::try_from(cpu).expect("a step of SLEEP_STEP at most"),
    );
}

/// `Guest::stall_until` on any chip with an SD card slot: while exactly one core has instructions to
/// run and nothing `waits` for a core, moves every running core's cycle counter and the bus on
/// towards `cycle`, and runs no instruction. Each step ends, as a step of esp32sim's idle rounds
/// does (`Machine::idle_budget`, `esp-soc/src/machine.rs`), at the bus's next deadline
/// (`SocBus::next_deadline`), at the next interrupt `core_timer` says a core's own timer raises, or
/// after `Machine::idle_chunk` at most, so that a device acts at its own cycle and the interrupt it
/// raises, or the stop the board asks for as it changes a watched pin, ends the stall there. `waits`
/// also has to tell of an interrupt that is masked for now: the guest would take it once it got to
/// unmask it.
pub(crate) fn stall_until<S: Soc>(
    m: &mut Machine<S>,
    cycle: u64,
    waits: impl Fn(&S::Bus, &S::Core) -> bool,
    core_timer: impl Fn(&S::Core) -> Option<u64>,
) {
    use emu_core::{Bus, Core};
    use esp_soc::SocBus;
    // what the run loop handed the chip since the last round, as `run` begins
    m.sync_irq();
    let stop = m.stop_request();
    let on = |bus: &S::Bus, i| matches!(S::core_state(bus, i), esp_soc::soc::CoreState::Running);
    while m.bus.cycles() < cycle && !m.bus.sw_reset() && !stop.is_requested() {
        let mut busy = 0;
        let mut step = m
            .idle_chunk()
            .min(m.bus.cpu_cycles_for_bus(cycle - m.bus.cycles()))
            .min(u64::from(u32::MAX >> 1));
        for (i, core) in m.cores.iter().enumerate() {
            if !on(&m.bus, i) {
                continue;
            }
            if waits(&m.bus, core) {
                return;
            }
            busy += usize::from(!core.waiting());
            step = step.min(core_timer(core).map_or(u64::MAX, |left| left.max(1)));
        }
        if busy != 1 {
            return;
        }
        let deadline = SocBus::next_deadline(&m.bus).map_or(u64::MAX, |left| left.max(1));
        let step = step.min(deadline) as u32;
        for i in 0..m.cores.len() {
            if on(&m.bus, i) {
                m.cores[i].advance_cycles(step);
            }
        }
        let ticked = Bus::tick(&mut m.bus, step) != 0;
        if ticked || *m.bus.irq_dirty() {
            m.sync_irq();
        }
    }
}

/// `Guest::stall_until` on the two Xtensa chips, whose cores keep an interrupt that waits in
/// INTERRUPT whatever PS.INTLEVEL masks, and raise one of their own at each CCOMPARE enabled in
/// INTENABLE. An NMI needs no bit of INTENABLE and is taken whatever masks the others, which
/// `irq_pending` tells. `$done` ends the stall, as the end of the chip's `run_until` does a slice. A
/// macro, as the two crates do not name the core's type for another.
macro_rules! stall_xtensa {
    ($done:expr) => {
        fn stall_until(&mut self, cycle: u64) {
            super::stall_until(
                self,
                cycle,
                |_, core| emu_core::Core::irq_pending(core) || core.interrupt & core.intenable != 0,
                |core| super::ccompare_left(core.ccount, core.intenable, &core.ccompare),
            );
            let done: fn(&mut Self) = $done;
            done(self);
        }
    };
}
pub(crate) use stall_xtensa;

/// `Guest::stall_until` on the RISC-V chips, whose core has no timer of its own in esp32sim: every
/// one that can interrupt it is a device's, SYSTIMER's among them, and in the bus's next deadline.
/// An interrupt that waits is a line of the interrupt controller, whatever the threshold or
/// `mstatus.MIE` masks.
macro_rules! stall_riscv {
    () => {
        fn stall_until(&mut self, cycle: u64) {
            super::stall_until(
                self,
                cycle,
                |bus, core| {
                    emu_core::Core::irq_pending(core) || super::line_waits(&bus.periph.intc.lines)
                },
                |_| None,
            );
        }
    };
}
pub(crate) use stall_riscv;

/// The CPU cycles to the next CCOMPARE of an Xtensa core that interrupts it: CCOMPARE0 to 2 raise
/// interrupts 6, 15 and 16 (`TIMER_INTERRUPT`, `xtensa-lx7/src/state.rs`). One that CCOUNT stands at
/// has fired, and comes again after a whole turn of the counter.
pub(crate) fn ccompare_left(ccount: u32, intenable: u32, ccompare: &[u32; 3]) -> Option<u64> {
    ccompare
        .iter()
        .zip([6, 15, 16])
        .filter(|&(_, irq)| intenable & 1 << irq != 0)
        .map(|(at, _)| match at.wrapping_sub(ccount) {
            0 => 1 << 32,
            left => u64::from(left),
        })
        .min()
}

/// Whether an enabled line with a priority is asserted, also one below the threshold, which
/// `Lines::pending` leaves out: ESP-IDF raises the threshold in a critical section.
pub(crate) fn line_waits(lines: &esp_periph::intmtx::Lines) -> bool {
    let waiting = (lines.level | lines.edge_pending) & lines.enable & !1;
    (1..32).any(|line| waiting & 1 << line != 0 && lines.pri[line] != 0)
}

/// Whether the guest's radio has nothing left to send or to change, for a deep sleep the run loop
/// steps through on the S3, C3 and C6, whose radio esp32sim keeps running through the sleep: no
/// frame in the MAC's transmit queue (`tx_pending`, which the bus's next tick sends), none the
/// relay holds for the run loop (`StationLink::eth_tx_pending`), and no virtual station of
/// `--wifi-sta` past `StaLink::Listening`. A frame sent within a long step would reach the peer
/// only at the step's end, stamped there; a station that has joined the guest's access point acts
/// on its own time, leaving it 3,072,000 µs after the last beacon (`BEACON_LOSS_US`) and sending
/// keep-alives and DHCP, so its link change would be seen only at the step's end too. A listening
/// station's `VirtualSta::step` changes nothing until a beacon comes.
pub(crate) fn radio_quiet(tx_pending: &[(u8, u32)], link: &esp_soc::wifi::StationLink) -> bool {
    tx_pending.is_empty()
        && link.eth_tx_pending() == 0
        && link
            .station()
            .is_none_or(|s| s.state == esp_soc::wifi::sta::StaLink::Listening)
}

/// Deep sleep on the RTC_CNTL that esp32sim's ESP32-S3 and ESP32-C3 share (`esp_periph::RtcCntl`,
/// from mikroverk/esp32sim#487): SLEEP_EN, bit 31 of RTC_CNTL_STATE0, written with DG_WRAP_PD_EN
/// set in RTC_CNTL_DIG_PWC enters it, and `RtcCntl::deep_sleep` says so until the reset of its
/// wake makes RTC_CNTL's state anew (`esp-periph/src/rtc_cntl.rs`, `enter_deep_sleep`). Offsets
/// into its register RAM, which are the bus's, ESP-IDF v5.5's
/// `components/soc/esp32s3/register/soc/rtc_cntl_reg.h` and `esp32c3/register/soc/rtc_cntl_reg.h`.
pub(crate) mod rtc_cntl {
    use crate::protocol::Wake;
    use esp_periph::RtcCntl;

    /// SLP_TIMER0 and SLP_TIMER1: the alarm's target, 48 bits of RTC slow ticks, and in
    /// SLP_TIMER1 MAIN_TIMER_ALARM_EN, bit 16, which arms it (`rtc_cntl_ll_set_wakeup_timer`).
    const SLP_TIMER0: u32 = 0x04;
    const SLP_TIMER1: u32 = 0x08;
    const ALARM_EN: u32 = 1 << 16;
    /// RTC_CNTL_WAKEUP_STATE: WAKEUP_ENA is its bits 31:15.
    const WAKEUP_STATE: u32 = 0x3c;
    const WAKEUP_ENA_SHIFT: u32 = 15;
    /// RTC_TIMER_TRIG_EN, bit 3 of WAKEUP_ENA on both chips.
    const TIMER_TRIG_EN: u32 = 1 << 3;

    /// Whether the chip is in deep sleep: entered, with every core parked as esp32sim's
    /// `peripheral_event` leaves them (`esp32s3/src/soc.rs`, `esp32c3/src/soc.rs`). The classic
    /// chip's `ClassicRtc` wraps the same `RtcCntl`, whose `deep_sleep` its own `enter_deep_sleep`
    /// sets from mikroverk/esp32sim#491 on (`esp32::in_deep_sleep`).
    pub fn asleep(rtc: &RtcCntl, cores_parked: bool) -> bool {
        rtc.deep_sleep && cores_parked
    }

    /// `Guest::sleeps_through`: asleep, no reset asked for, the RTC watchdog, whose
    /// RTC_CNTL_WDTCONFIG0 is at `wdt_config0`, off, since it counts through the sleep, and
    /// `quiet`, nothing of the chip's left running that would send within a long step.
    pub fn sleeps_through(
        rtc: &RtcCntl,
        cores_parked: bool,
        wdt_config0: u32,
        quiet: bool,
    ) -> bool {
        asleep(rtc, cores_parked)
            && quiet
            && !rtc.sw_reset
            && rtc.ram.read(wdt_config0) & 1 << 31 == 0
    }

    /// `Guest::deep_sleep`: what WAKEUP_ENA armed, by `wakes`' bits of it, while asleep or once
    /// the wake has asked for its reset, DEEPSLEEP_RESET, which the run loop takes after the slice.
    pub fn deep_sleep(
        rtc: &RtcCntl,
        cores_parked: bool,
        wakes: &[(u32, Wake)],
    ) -> Option<Vec<Wake>> {
        let woken = rtc.sw_reset && rtc.reset_cause == esp_periph::RST_DEEPSLEEP;
        if !asleep(rtc, cores_parked) && !woken {
            return None;
        }
        let armed = rtc.ram.read(WAKEUP_STATE) >> WAKEUP_ENA_SHIFT;
        Some(super::armed(armed, wakes))
    }

    /// The slow ticks to the alarm, when the RTC timer is armed and enabled as a wake source: what
    /// esp32sim's `RtcCntl::timer_wake` checks at every slow tick of the sleep.
    pub fn alarm_ticks_left(rtc: &RtcCntl) -> Option<u64> {
        let timer1 = rtc.ram.read(SLP_TIMER1);
        let ena = rtc.ram.read(WAKEUP_STATE) >> WAKEUP_ENA_SHIFT;
        if ena & TIMER_TRIG_EN == 0 || timer1 & ALARM_EN == 0 {
            return None;
        }
        let target = u64::from(timer1 & 0xffff) << 32 | u64::from(rtc.ram.read(SLP_TIMER0));
        Some(target.saturating_sub(rtc.slow_ticks))
    }
}

/// The wakes of `table` whose bit is set in `armed`, in the protocol's order (5.26).
pub(crate) fn armed(
    armed: u32,
    table: &[(u32, crate::protocol::Wake)],
) -> Vec<crate::protocol::Wake> {
    let mut wakes: Vec<_> = table
        .iter()
        .filter(|&&(bit, _)| armed & bit != 0)
        .map(|&(_, wake)| wake)
        .collect();
    wakes.sort();
    wakes.dedup();
    wakes
}

/// The bus cycles in one tick of `domain`, as a chip's clock tree divides them
/// (`Peripherals::CLOCKS` of its `device_set!`). A pin without the domain fails the build where
/// a constant asks for it.
pub(crate) const fn clock_divider(
    clocks: &[(emu_core::ClockDomain, u64)],
    domain: emu_core::ClockDomain,
) -> u64 {
    let mut i = 0;
    loop {
        if clocks[i].0 as u8 == domain as u8 {
            return clocks[i].1;
        }
        i += 1;
    }
}

/// `Guest::uptime` on a chip whose `esp_timer` counts on SYSTIMER unit 0
/// (`SYSTIMER_COUNTER_ESPTIMER` in ESP-IDF's `esp_timer_impl_systimer.c`), at `now`, with `tick`
/// bus cycles to one of its 16 MHz ticks: the unit counts while TIMER_UNIT0_WORK_EN, bit 30 of
/// CONF, is set (`esp-periph/src/systimer.rs`), and read zero `unit[0]` ticks before now, less
/// the part of a tick it has counted since its last, which esp32sim's clock tree keeps to itself.
pub(crate) fn systimer_uptime(
    systimer: &esp_periph::Systimer,
    now: u64,
    tick: u64,
) -> crate::session::Uptime {
    use crate::session::Uptime;
    if systimer.conf & 1 << 30 == 0 {
        return Uptime::Stopped;
    }
    match systimer.unit[0]
        .checked_mul(tick)
        .and_then(|counted| now.checked_sub(counted))
    {
        Some(latest) => Uptime::Zero {
            earliest: latest.saturating_sub(tick - 1),
            latest,
        },
        // loaded with more than the run has lasted: a zero before power-on, which has no time
        None => Uptime::BeforePowerOn,
    }
}

/// The route of a UART the chip does not have: no pins, no baud.
pub(crate) fn no_uart(port: usize) -> esp_soc::uart::UartRoute {
    esp_soc::uart::UartRoute::new(port, 0, None, None)
}

/// Tells the bus that `port`'s UART needs time, after `Uart::host_input` put a byte in its FIFO:
/// its receive timeout (`UART_RXFIFO_TOUT_INT`) counts from that byte. The S3's, C3's, C6's and
/// P4's buses tick their UARTs, and end an idle skip at the timeout, only while `uart_busy` is
/// set, which is esp32sim's own; its `uart_input` sets it, and with no data does nothing else to
/// the UART.
pub(crate) fn uart_needs_time(bus: &mut impl esp_soc::SocBus, port: usize) {
    bus.uart_input(port, &[]);
}

/// How many of the first `len` bytes of the host's input esp32sim's USB-Serial/JTAG controller
/// queues now without dropping any: it cuts them into packets of `USB_PACKET` (64) bytes, each
/// costing `RX_PACKET_COST` more, and drops the rest of a transfer past `RX_QUEUE_MAX`
/// (`UsbSerialJtag::host_input`).
pub(crate) fn usb_takes(usb: &esp_periph::usb_serial_jtag::UsbSerialJtag, len: usize) -> usize {
    use esp_periph::usb_serial_jtag::{RX_PACKET_COST, RX_QUEUE_MAX, USB_PACKET};
    let mut room = RX_QUEUE_MAX.saturating_sub(usb.rx_queued);
    let mut take = 0;
    while take < len {
        let packet = (len - take).min(USB_PACKET);
        if packet + RX_PACKET_COST > room {
            break;
        }
        room -= packet + RX_PACKET_COST;
        take += packet;
    }
    take
}

// In a file of its own, so that `make docs-check` tells a test-only change by its path.
#[cfg(test)]
mod tests;
