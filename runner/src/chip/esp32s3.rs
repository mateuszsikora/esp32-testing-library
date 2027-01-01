//! The ESP32-S3 (`--chip esp32s3`): esp32sim's `esp32s3` crate, two LX7 cores at 240 MHz.
//!
//! The S3's bus defers device time (`tick_pending`, delivered by `flush_ticks`), so whatever the
//! run loop reads or changes of the peripherals between slices goes through `flush_ticks` first,
//! and whatever it hands them is followed by `refresh_tick_budget`, as esp32sim's own host inputs
//! are (`esp32s3/src/soc.rs`, `uart_input`, `gpio_set_input`).
use super::{Profile, Target};
use crate::cli;
use crate::hci;
use crate::session::Guest;
use esp_soc::board::BoardModel;
use esp_soc::uart::UartRoute;
use esp_soc::{Machine, SocBus, Stop, StopRequest};
use std::borrow::Cow;

pub const PROFILE: Profile = Profile {
    name: "esp32s3",
    title: "the ESP32-S3",
    cpu_hz: esp32s3::periph::CPU_HZ,
    // GPIO 0 to 21 and 26 to 48 (ESP32-S3 datasheet, section 2.3.1): 22 to 25 are not bonded.
    gpios: ((1 << 49) - 1) & !(0xf << 22),
    input_only: 0,
    uarts: 3,
    uart_pins: true,
    sd_spi: true,
    i2c_buses: 2,
    wifi_station: true,
    wifi: true,
    no_wifi: "",
    bt: true,
    usb_serial_jtag: true,
    // quad or octal PSRAM; esp32sim's MR2 reports the density (`--psram-mb`)
    psram_mb: &[2, 4, 8],
    reset_causes: &[
        3, 5, 7, 8, 9, 11, 12, 13, 15, 16, 17, 18, 19, 20, 21, 22, 23,
    ],
};

/// The MAC esp32sim gives the S3 (`cli/src/lib.rs`, `setup_s3`).
pub const MAC: [u8; 6] = [0x44, 0x1b, 0xf6, 0x75, 0xdc, 0xe0];

impl Target for esp32s3::Machine {
    type Soc = esp32s3::S3;
    const PROFILE: &'static Profile = &PROFILE;
    fn new(flash_size: usize) -> Self {
        // esp32sim's S3 starts with 8 MiB of flash and 2 MiB of PSRAM; the board's sizes replace
        // both, and a board without PSRAM has none
        let mut m = esp32s3::machine(MAC);
        m.bus.set_flash_size(flash_size);
        SocBus::set_psram_size(&mut m.bus, 0).expect("the S3 has PSRAM");
        m
    }
    fn machine(&mut self) -> &mut Machine<esp32s3::S3> {
        self
    }
    fn machine_ref(&self) -> &Machine<esp32s3::S3> {
        self
    }
    fn set_psram_size(&mut self, bytes: usize) -> Result<(), String> {
        SocBus::set_psram_size(&mut self.bus, bytes)
    }
    fn install_board(&mut self, board: Option<Box<dyn BoardModel>>) {
        if let Some(board) = board {
            self.bus.board = board;
        }
        self.bus.attach_board_devices();
    }
    fn attach_wifi(&mut self, wifi: &cli::Wifi) -> Result<(), String> {
        // esp32sim's access point or virtual station, with the network behind it on the socket,
        // as on the classic chip (`chip::esp32`)
        Guest::wifi_access_point(self, wifi);
        SocBus::set_ethernet_relay(&mut self.bus, true)
    }
    fn forward_bt(&mut self, elf: &esp_soc::elf::Elf, hci: hci::Shared) -> Result<(), String> {
        SocBus::enable_ble(&mut self.bus, elf)?;
        self.bus.ble.session = esp_soc::ble::peer::Session::new(
            Box::new(hci::Forwarder(hci)),
            esp_soc::ble::Link::default(),
        );
        // its `[ble]` lines go to the run loop (`Guest::take_bt_line`), not to stderr: `enable_ble`
        // carries them over, so this may come before or after it
        SocBus::ble_keep_log(&mut self.bus);
        Ok(())
    }
    fn wifi_report(&self) -> String {
        self.bus.periph.wifi.link.report()
    }
}

/// RTC_CNTL_STORE6, `RTC_RESET_CAUSE_REG` of ESP-IDF's `esp_rom/esp32s3/include/esp32s3/rom/rtc.h`:
/// `DR_REG_RTCCNTL_BASE + 0xc8` (v5.3.6 `soc/esp32s3/include/soc/rtc_cntl_reg.h`). esp32sim's
/// reset keeps it with the rest of RTC_CNTL (`esp32s3/src/soc.rs`, `reboot`).
pub(crate) const RESET_HINT: u32 = 0x6000_80c8;

/// Bus cycles in one tick of the 16 MHz SYSTIMER, `ClockDomain::Systimer` of esp32sim's clock
/// tree.
const SYSTIMER_TICK: u64 = super::clock_divider(
    &esp32s3::periph::Peripherals::CLOCKS,
    emu_core::ClockDomain::Systimer,
);

/// RTC_CNTL_WDTCONFIG0, the RTC watchdog's, enabled with bit 31: at 0x98 of RTC_CNTL on the S3
/// (ESP-IDF v5.5 `components/soc/esp32s3/register/soc/rtc_cntl_reg.h`; esp32sim's `RtcCntl::new`).
const RTC_WDTCONFIG0: u32 = 0x98;

/// Bus cycles in one RTC slow tick, `ClockDomain::RtcSlow` of esp32sim's clock tree: 1600, for
/// 150 kHz.
pub(crate) const SLOW_TICK: u64 = super::clock_divider(
    &esp32s3::periph::Peripherals::CLOCKS,
    emu_core::ClockDomain::RtcSlow,
);

/// WAKEUP_ENA's bits for the sources an S3's deep sleep wakes from, as ESP-IDF v5.5 names them in
/// `components/esp_hw_support/port/esp32s3/include/soc/rtc.h:675-689`: RTC_EXT0_TRIG_EN,
/// RTC_EXT1_TRIG_EN, RTC_TIMER_TRIG_EN, RTC_TOUCH_TRIG_EN, and for the ULP RTC_ULP_TRIG_EN (its
/// FSM) or RTC_COCPU_TRIG_EN and RTC_COCPU_TRAP_TRIG_EN (its RISC-V core), which
/// `esp_sleep_enable_ulp_wakeup` sets. Its others, GPIO, SDIO, Wi-Fi, the UARTs, Bluetooth and
/// USB, wake a light sleep only.
const WAKES: [(u32, crate::protocol::Wake); 7] = {
    use crate::protocol::Wake;
    [
        (1 << 0, Wake::Ext0),
        (1 << 1, Wake::Ext1),
        (1 << 3, Wake::Timer),
        (1 << 8, Wake::Touch),
        (1 << 9, Wake::Ulp),
        (1 << 11, Wake::Ulp),
        (1 << 13, Wake::Ulp),
    ]
};

/// Whether both cores are parked, as esp32sim's `peripheral_event` leaves them in deep sleep.
fn cores_parked(m: &esp32s3::Machine) -> bool {
    m.cores.iter().all(|c| c.waiting && c.intenable == 0)
}

impl Guest for esp32s3::Machine {
    super::follow_app!();
    // the bus defers its devices' time, which the run loop reads next, as in `run_until`
    super::stall_xtensa!(|m| m.bus.flush_ticks());
    fn cycles(&self) -> u64 {
        self.bus.cycles
    }
    fn run_until(&mut self, cycle: u64) -> Stop {
        self.max_cycles = cycle;
        let stop = self.run(u64::MAX);
        // the devices' time up to the bus's, so that what the run loop reads now is current
        self.bus.flush_ticks();
        stop
    }
    fn stop_request(&self) -> Option<StopRequest> {
        Some(Machine::stop_request(self))
    }
    fn chip_reset(&mut self) -> u32 {
        self.reboot()
    }
    fn reset_hint(&mut self) -> u32 {
        super::read_reset_hint(&mut self.bus, RESET_HINT)
    }
    fn request_reset(&mut self, cause: u32, hint: u32) {
        super::write_reset_hint(&mut self.bus, RESET_HINT, hint);
        esp_soc::SocBus::request_reset(&mut self.bus, cause);
    }
    fn power_on_reset(&mut self, rom: &[u8]) -> u32 {
        use esp32s3::bus::*;
        self.reboot();
        // SRAM, one array behind its instruction and its data windows, and the RTC memories,
        // through the bus, so that the code decoded from them is decoded again
        let bus = &mut self.bus;
        for (low, high) in [
            (DRAM_LOW, DRAM_HIGH),
            (IRAM_LOW, IRAM_HIGH),
            (RTC_FAST_LOW, RTC_FAST_HIGH),
            (RTC_SLOW_LOW, RTC_SLOW_HIGH),
        ] {
            bus.load_bytes(low, &vec![0; (high - low) as usize])
                .expect("the chip's memories are mapped");
        }
        self.load_rom(rom)
            .expect("the ROM loaded at the start of the run");
        // the RTC registers, the RTC timer and RESET_STATE as a new chip has them: POWERON;
        // the analog inputs are the board's, not the chip's
        let mut rtc = esp32s3::periph::Peripherals::new(self.mac).rtc;
        std::mem::swap(&mut rtc.analog, &mut self.bus.periph.rtc.analog);
        self.bus.periph.rtc = rtc;
        // the internal USB PHY back to USB-Serial/JTAG, as RTC_CNTL_USB_CONF's reset value gives
        // it: esp32sim's `reboot` keeps the register and routes the PHY by it, so a firmware that
        // gave the PHY to USB-OTG would otherwise keep the console disconnected through the power
        // cycle (`esp32s3/src/soc.rs`, `reboot`; `Peripherals::route_usb_phy`)
        self.bus.periph.route_usb_phy();
        self.bus.refresh_tick_budget();
        esp_periph::rtc_cntl::RST_POWERON
    }
    fn idle_until(&mut self, cycle: u64) {
        self.bus.flush_ticks();
        self.bus.cycles = cycle;
        self.bus.refresh_tick_budget();
    }
    fn uart_route(&self, port: usize) -> UartRoute {
        self.bus.periph.uart_route(port)
    }
    fn rx_pending(&self, port: usize) -> usize {
        self.bus.periph.uart[port].rx_pending()
    }
    fn uart_receive(&mut self, port: usize, byte: u8) {
        // straight into the RX FIFO, which drops what does not fit and raises RXFIFO_OVF; not
        // `uart_input`, which queues it and releases it at the baud rate
        let uart = &mut self.bus.periph.uart[port];
        uart.host_input(&[byte]);
        self.bus.irq_dirty = true;
        // refreshes the tick budget too, to end at the receive timeout
        super::uart_needs_time(&mut self.bus, port);
    }
    fn uart_frame_error(&mut self, port: usize) {
        self.bus.periph.uart[port].int_raw |= esp_periph::uart::INT_FRM_ERR;
        self.bus.irq_dirty = true;
    }
    fn take_usb_console(&mut self) -> Vec<u8> {
        // esp32sim's `drain_console`, inside `run`, has moved what the controller flushed there
        std::mem::take(&mut self.console.usb)
    }
    fn usb_console_input(&mut self, data: &[u8]) {
        self.bus.flush_ticks();
        SocBus::serial_input(&mut self.bus, data);
        self.bus.refresh_tick_budget();
    }
    fn usb_console_takes(&self, len: usize) -> usize {
        super::usb_takes(&self.bus.periph.usb, len)
    }
    fn bt_controller_inits(&self) -> u64 {
        // the stub of `--no-bt` is the only one the runner puts in
        self.stub_hits
    }
    fn take_bt_line(&mut self) -> Option<String> {
        SocBus::ble_log_take(&mut self.bus)
    }
    fn uptime(&mut self) -> crate::session::Uptime {
        super::systimer_uptime(&self.bus.periph.systimer, self.cycles(), SYSTIMER_TICK)
    }
    fn gpio_drive(&self) -> (u64, u64) {
        let gpio = &self.bus.periph.gpio;
        (gpio.enable, gpio.out)
    }
    fn take_gpio_inputs(&mut self) {
        for edge in self.bus.board.take_edges() {
            SocBus::gpio_set_input(&mut self.bus, edge.pin, edge.level);
        }
        for pin in self.bus.board.released_inputs() {
            SocBus::gpio_release_input(&mut self.bus, pin);
        }
    }
    fn station_state(&self) -> Option<(bool, u64)> {
        super::station_state(&self.bus.periph.wifi.link)
    }
    fn clear_station_relay(&mut self) {
        // the relay's queues, through esp32sim's own calls, as the classic chip clears them
        SocBus::set_ethernet_relay(&mut self.bus, false).expect("the relay is there");
        SocBus::set_ethernet_relay(&mut self.bus, true).expect("the relay is there");
    }
    fn take_eth_frames(&mut self) -> Vec<Vec<u8>> {
        SocBus::take_ethernet_frames(&mut self.bus)
    }
    fn eth_input(&mut self, frame: &[u8]) -> bool {
        let taken = SocBus::receive_ethernet_frame(&mut self.bus, frame).is_ok();
        self.bus.refresh_tick_budget();
        taken
    }
    fn wifi_access_point(&mut self, wifi: &cli::Wifi) {
        // a fresh access point, as at power-on: the station must join it again
        if wifi.access_point().is_some() {
            self.bus.flush_ticks();
            super::ap_on_air(&mut self.bus.periph.wifi.link, wifi, &self.bus.debug);
            self.bus.refresh_tick_budget();
        }
        // after it, as esp32sim's `attach` drops a station
        self.station_on(wifi);
    }
    fn wifi_back(&mut self, wifi: &cli::Wifi) {
        self.bus.flush_ticks();
        super::ap_back(&mut self.bus.periph.wifi.link, wifi, &self.bus.debug);
        self.bus.refresh_tick_budget();
    }
    fn wifi_hush(&mut self) {
        super::ap_hush(&mut self.bus.periph.wifi.link);
    }
    fn station_on(&mut self, wifi: &cli::Wifi) {
        if let Some(cfg) = wifi.station() {
            SocBus::attach_wifi_station(&mut self.bus, cfg).expect("checked by cli::parse");
        }
    }
    fn station_leaves(&mut self) {
        self.bus.flush_ticks();
        let now_us = self.bus.cycles / (esp32s3::periph::CPU_HZ / 1_000_000);
        super::station_leaves(&mut self.bus.periph.wifi.link, now_us);
        self.bus.refresh_tick_budget();
    }
    fn station_off(&mut self, wifi: &cli::Wifi) -> bool {
        let gone = super::station_gone(&mut self.bus.periph.wifi.link);
        if gone && let Some(cfg) = wifi.station() {
            SocBus::attach_wifi_station(&mut self.bus, super::absent(cfg))
                .expect("checked by cli::parse");
        }
        gone
    }
    fn wifi_leave(&mut self) -> bool {
        self.bus.flush_ticks();
        let now_us = self.bus.cycles / (esp32s3::periph::CPU_HZ / 1_000_000);
        let left = super::ap_leave(&mut self.bus.periph.wifi.link, now_us);
        self.bus.refresh_tick_budget();
        left
    }
    fn wifi_drops(&self) -> (u64, u64) {
        let link = &self.bus.periph.wifi.link;
        (link.rx_dropped(), link.tx_dropped())
    }
    fn wifi_forget(&mut self) {
        self.bus.flush_ticks();
        self.bus.periph.wifi.link.attach(None, None);
        self.bus.refresh_tick_budget();
    }
    fn start_pacing(&mut self) {
        self.rt.enabled = true;
    }
    fn resyncs(&self) -> u64 {
        self.rt.resyncs
    }
    fn instructions(&self) -> u64 {
        Target::machine_ref(self).insns()
    }
    fn flash(&self) -> Cow<'_, [u8]> {
        super::flash_without_trampoline(&self.bus.flash, SocBus::flash_patch(&self.bus))
    }
    fn write_flash(&mut self, offset: usize, data: &[u8]) -> Result<(), String> {
        super::fits(self.bus.flash.len(), offset, data.len())?;
        esp_soc::SocBus::write_flash(&mut self.bus, offset, data)
    }
    // `run_until` and each step of `sleep_until` flush the devices' time, so the RTC's state read
    // here is current.
    fn sleeps_through(&self) -> bool {
        // esp32sim keeps the S3's peripherals running in deep sleep: a frame of the radio, or an
        // RGB panel's refresh, would reach the peer only at the end of a long step
        let p = &self.bus.periph;
        let quiet =
            super::radio_quiet(&p.wifi.tx_pending, &p.wifi.link) && !p.lcd_cam.lcd_running();
        super::rtc_cntl::sleeps_through(&p.rtc, cores_parked(self), RTC_WDTCONFIG0, quiet)
    }
    fn deep_sleep(&self) -> Option<Vec<crate::protocol::Wake>> {
        super::rtc_cntl::deep_sleep(&self.bus.periph.rtc, cores_parked(self), &WAKES)
    }
    fn sleep_until(&mut self, cycle: u64) {
        super::sleep_until(
            self,
            cycle,
            SLOW_TICK,
            |m| super::rtc_cntl::alarm_ticks_left(&m.bus.periph.rtc),
            |m, step| {
                super::tick_bus(&mut m.bus, step);
                m.bus.flush_ticks();
            },
        );
    }
}
