//! The ESP32-C6 (`--chip esp32c6`): esp32sim's `esp32c6` crate, one RISC-V core at 160 MHz.
use super::{Profile, Target};
use crate::cli;
use crate::hci;
use crate::session::Guest;
use esp_soc::board::BoardModel;
use esp_soc::uart::UartRoute;
use esp_soc::{Machine, SocBus, Stop, StopRequest};
use std::borrow::Cow;

pub const PROFILE: Profile = Profile {
    name: "esp32c6",
    title: "the ESP32-C6",
    cpu_hz: esp32c6::periph::CPU_HZ,
    // GPIO 0 to 30 (ESP32-C6 datasheet, section 2.3).
    gpios: (1 << 31) - 1,
    input_only: 0,
    uarts: 2,
    uart_pins: true,
    sd_spi: true,
    i2c_buses: 1,
    wifi_station: true,
    wifi: true,
    no_wifi: "",
    bt: true,
    usb_serial_jtag: true,
    psram_mb: &[],
    reset_causes: &[3, 5, 6, 7, 8, 9, 11, 12, 13, 15, 16, 17, 18, 20, 21, 22, 24],
};

/// The MAC esp32sim gives the C6 (`cli/src/lib.rs`, `setup_c6`).
pub const MAC: [u8; 6] = [0xdc, 0x1e, 0xd5, 0x6e, 0x8c, 0xdc];

impl Target for esp32c6::Machine {
    type Soc = esp32c6::C6;
    const PROFILE: &'static Profile = &PROFILE;
    fn new(flash_size: usize) -> Self {
        let mut m = esp32c6::machine(MAC, flash_size);
        // the JEDEC capacity the guest reads follows the size, as in esp32sim
        m.bus.set_flash_size(flash_size);
        m
    }
    fn machine(&mut self) -> &mut Machine<esp32c6::C6> {
        self
    }
    fn machine_ref(&self) -> &Machine<esp32c6::C6> {
        self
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
        self.bus.periph.wifi_mac.link.report()
    }
}

/// LP_AON_STORE6, `RTC_RESET_CAUSE_REG` of ESP-IDF's `esp_rom/esp32c6/include/esp32c6/rom/rtc.h`:
/// `DR_REG_LP_AON_BASE + 0x18` (v5.3.6 `soc/esp32c6/include/soc/lp_aon_reg.h`). esp32sim's reset
/// keeps it with the rest of the LP domain (`esp32c6/src/soc.rs`, `reboot`).
pub(crate) const RESET_HINT: u32 = 0x600b_1018;

/// Bus cycles in one tick of the 16 MHz SYSTIMER, `ClockDomain::Systimer` of esp32sim's clock
/// tree.
const SYSTIMER_TICK: u64 = super::clock_divider(
    &esp32c6::periph::Peripherals::CLOCKS,
    emu_core::ClockDomain::Systimer,
);

/// Deep sleep on the C6, from mikroverk/esp32sim#487: esp32sim's `pmu_sleep_request` enters it at
/// PMU_SLP_WAKEUP_CNTL0.SLEEP_REQ with PMU_HP_SLEEP_DIG_POWER.PD_TOP_PD_EN and bit 0 of
/// LP_AON_STORE9 set, keeps PMU_SLP_WAKEUP_CNTL2, the wake sources, in `LpSys::wake_ena`, and sets
/// `LpSys::deep_sleep` until the reset of its wake (`esp32c6/src/bus.rs`, `esp32c6/src/periph.rs`).
/// LP_TIMER's alarm 0 wakes it: the target in LP_TIMER_TAR0_LOW and TAR0_HIGH, bits 15:0, armed by
/// MAIN_TIMER_TAR_EN0, bit 31 of TAR0_HIGH (ESP-IDF v5.5 `components/soc/esp32c6/register/soc/
/// lp_timer_reg.h`), at the start of LP_TIMER in `LpSys`'s register RAM.
mod pmu {
    use esp32c6::periph::LpSys;
    pub const TAR0_LOW: u32 = LpSys::TIMER;
    pub const TAR0_HIGH: u32 = LpSys::TIMER + 0x04;
    pub const TAR_EN0: u32 = 1 << 31;
}

/// Bus cycles in one RTC slow tick, `ClockDomain::RtcSlow` of esp32sim's clock tree, which
/// `LpSys` counts: 1067, for about 150 kHz.
pub(crate) const SLOW_TICK: u64 = super::clock_divider(
    &esp32c6::periph::Peripherals::CLOCKS,
    emu_core::ClockDomain::RtcSlow,
);

/// PMU_SLP_WAKEUP_CNTL2's bits for the sources a C6's deep sleep wakes from, as ESP-IDF v5.5
/// names them in `components/esp_hw_support/port/esp32c6/private_include/pmu_bit_defs.h:13-24`:
/// PMU_EXT1_WAKEUP_EN, PMU_GPIO_WAKEUP_EN, PMU_LP_TIMER_WAKEUP_EN and, for the ULP, its LP core's
/// PMU_LP_CORE_WAKEUP_EN. Its others wake a light sleep only; the C6 has no EXT0 and no touch.
const WAKES: [(u32, crate::protocol::Wake); 4] = {
    use crate::protocol::Wake;
    [
        (1 << 1, Wake::Ext1),
        (1 << 2, Wake::Gpio),
        (esp32c6::periph::LpSys::LP_TIMER_WAKEUP, Wake::Timer),
        (1 << 11, Wake::Ulp),
    ]
};

/// Whether the C6 is in deep sleep: entered, and the core parked as esp32sim's
/// `peripheral_event` leaves it.
fn in_deep_sleep(m: &esp32c6::Machine) -> bool {
    m.bus.periph.lpsys.deep_sleep && m.cores.iter().all(|c| c.waiting)
}

impl Guest for esp32c6::Machine {
    super::follow_app!();
    super::stall_riscv!();
    fn cycles(&self) -> u64 {
        self.bus.cycles
    }
    fn run_until(&mut self, cycle: u64) -> Stop {
        self.max_cycles = cycle;
        self.run(u64::MAX)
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
        use esp32c6::bus::*;
        self.reboot();
        // SRAM and the LP SRAM, through the bus, so that the code decoded from them is decoded
        // again
        for (low, high) in [(SRAM_LOW, SRAM_HIGH), (LP_SRAM_LOW, LP_SRAM_HIGH)] {
            self.bus
                .load_bytes(low, &vec![0; (high - low) as usize])
                .expect("the chip's memories are mapped");
        }
        self.load_rom(rom)
            .expect("the ROM loaded at the start of the run");
        // the LP_SYS registers and timer, and the reset cause, as a new chip has them: POWERON
        self.bus.periph.lpsys = esp32c6::periph::LpSys::new();
        esp_periph::rtc_cntl::RST_POWERON
    }
    fn idle_until(&mut self, cycle: u64) {
        self.bus.cycles = cycle;
    }
    fn uart_route(&self, port: usize) -> UartRoute {
        if port >= PROFILE.uarts {
            return super::no_uart(port);
        }
        self.bus.periph.uart_route(port)
    }
    fn rx_pending(&self, port: usize) -> usize {
        self.bus.periph.uart.get(port).map_or(0, |u| u.rx_pending())
    }
    fn uart_receive(&mut self, port: usize, byte: u8) {
        // straight into the RX FIFO, which drops what does not fit and raises RXFIFO_OVF; not
        // `uart_input`, which queues it and releases it at the baud rate
        if let Some(uart) = self.bus.periph.uart.get_mut(port) {
            uart.host_input(&[byte]);
            self.bus.irq_dirty = true;
            super::uart_needs_time(&mut self.bus, port);
        }
    }
    fn uart_frame_error(&mut self, port: usize) {
        if let Some(uart) = self.bus.periph.uart.get_mut(port) {
            uart.int_raw |= esp_periph::uart::INT_FRM_ERR;
            self.bus.irq_dirty = true;
        }
    }
    fn take_usb_console(&mut self) -> Vec<u8> {
        // esp32sim's `drain_console`, inside `run`, has moved what the controller flushed there
        std::mem::take(&mut self.console.usb)
    }
    fn usb_console_input(&mut self, data: &[u8]) {
        SocBus::serial_input(&mut self.bus, data);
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
        super::station_state(&self.bus.periph.wifi_mac.link)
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
        SocBus::receive_ethernet_frame(&mut self.bus, frame).is_ok()
    }
    fn wifi_access_point(&mut self, wifi: &cli::Wifi) {
        // a fresh access point, as at power-on: the station must join it again
        if wifi.access_point().is_some() {
            super::ap_on_air(&mut self.bus.periph.wifi_mac.link, wifi, &self.bus.debug);
        }
        // after it, as esp32sim's `attach` drops a station
        self.station_on(wifi);
    }
    fn wifi_back(&mut self, wifi: &cli::Wifi) {
        super::ap_back(&mut self.bus.periph.wifi_mac.link, wifi, &self.bus.debug);
    }
    fn wifi_hush(&mut self) {
        super::ap_hush(&mut self.bus.periph.wifi_mac.link);
    }
    fn station_on(&mut self, wifi: &cli::Wifi) {
        if let Some(cfg) = wifi.station() {
            SocBus::attach_wifi_station(&mut self.bus, cfg).expect("checked by cli::parse");
        }
    }
    fn station_leaves(&mut self) {
        let now_us = self.bus.cycles / (esp32c6::periph::CPU_HZ / 1_000_000);
        super::station_leaves(&mut self.bus.periph.wifi_mac.link, now_us);
    }
    fn station_off(&mut self, wifi: &cli::Wifi) -> bool {
        let gone = super::station_gone(&mut self.bus.periph.wifi_mac.link);
        if gone && let Some(cfg) = wifi.station() {
            SocBus::attach_wifi_station(&mut self.bus, super::absent(cfg))
                .expect("checked by cli::parse");
        }
        gone
    }
    fn wifi_leave(&mut self) -> bool {
        let now_us = self.bus.cycles / (esp32c6::periph::CPU_HZ / 1_000_000);
        super::ap_leave(&mut self.bus.periph.wifi_mac.link, now_us)
    }
    fn wifi_drops(&self) -> (u64, u64) {
        let link = &self.bus.periph.wifi_mac.link;
        (link.rx_dropped(), link.tx_dropped())
    }
    fn wifi_forget(&mut self) {
        self.bus.periph.wifi_mac.link.attach(None, None);
    }
    fn start_pacing(&mut self) {
        self.rt.enabled = true;
    }
    fn resyncs(&self) -> u64 {
        self.rt.resyncs
    }
    fn instructions(&self) -> u64 {
        // not `Machine::insns`, whose RISC-V counter also has the cycles skipped in WFI
        let cores = &Target::machine_ref(self).cores;
        cores.iter().map(|core| core.retired_count).sum()
    }
    fn flash(&self) -> Cow<'_, [u8]> {
        super::flash_without_trampoline(&self.bus.flash, SocBus::flash_patch(&self.bus))
    }
    fn write_flash(&mut self, offset: usize, data: &[u8]) -> Result<(), String> {
        super::fits(self.bus.flash.len(), offset, data.len())?;
        esp_soc::SocBus::write_flash(&mut self.bus, offset, data)
    }
    fn sleeps_through(&self) -> bool {
        // the C6's LP watchdog is register RAM in esp32sim, which counts nothing; its radio runs on
        // in deep sleep (`chip::radio_quiet`)
        let p = &self.bus.periph;
        in_deep_sleep(self)
            && !p.lpsys.sw_reset
            && super::radio_quiet(&p.wifi_mac.tx_pending, &p.wifi_mac.link)
    }
    fn deep_sleep(&self) -> Option<Vec<crate::protocol::Wake>> {
        let lp = &self.bus.periph.lpsys;
        let woken = lp.sw_reset && lp.reset_cause == esp_periph::RST_DEEPSLEEP;
        if !in_deep_sleep(self) && !woken {
            return None;
        }
        Some(super::armed(lp.wake_ena, &WAKES))
    }
    fn sleep_until(&mut self, cycle: u64) {
        super::sleep_until(
            self,
            cycle,
            SLOW_TICK,
            |m| {
                // what `LpSys::timer_wake` checks at every slow tick of the sleep
                let lp = &m.bus.periph.lpsys;
                let high = lp.ram.read(pmu::TAR0_HIGH);
                if lp.wake_ena & esp32c6::periph::LpSys::LP_TIMER_WAKEUP == 0
                    || high & pmu::TAR_EN0 == 0
                {
                    return None;
                }
                let target = u64::from(high & 0xffff) << 32 | u64::from(lp.ram.read(pmu::TAR0_LOW));
                Some(target.saturating_sub(lp.slow_ticks))
            },
            |m, step| super::tick_bus(&mut m.bus, step),
        );
    }
}
