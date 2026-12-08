//! The ESP32-C3 (`--chip esp32c3`): esp32sim's `esp32c3` crate, one RISC-V core at 160 MHz.
use super::{Profile, Target};
use crate::cli;
use crate::hci;
use crate::session::Guest;
use esp_soc::board::BoardModel;
use esp_soc::uart::UartRoute;
use esp_soc::{Machine, SocBus, Stop};
use std::borrow::Cow;

pub const PROFILE: Profile = Profile {
    name: "esp32c3",
    title: "the ESP32-C3",
    cpu_hz: esp32c3::periph::CPU_HZ,
    // GPIO 0 to 21 (ESP32-C3 datasheet, section 2.2).
    gpios: (1 << 22) - 1,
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
    reset_causes: &[
        3, 5, 7, 8, 9, 11, 12, 13, 15, 16, 17, 18, 19, 20, 21, 22, 23,
    ],
};

/// The MAC esp32sim gives the C3 (`cli/src/lib.rs`, `setup_c3`).
pub const MAC: [u8; 6] = [0x60, 0x55, 0xf9, 0x00, 0x11, 0x22];

impl Target for esp32c3::Machine {
    type Soc = esp32c3::C3;
    const PROFILE: &'static Profile = &PROFILE;
    fn new(flash_size: usize) -> Self {
        let mut m = esp32c3::machine(MAC, flash_size);
        // the JEDEC capacity the guest reads follows the size, as in esp32sim
        m.bus.set_flash_size(flash_size);
        m
    }
    fn machine(&mut self) -> &mut Machine<esp32c3::C3> {
        self
    }
    fn machine_ref(&self) -> &Machine<esp32c3::C3> {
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
        self.bus.periph.wifi.link.report()
    }
    fn after_reset(&mut self) {
        reset_console_rx(self);
    }
}

/// RTC_CNTL_STORE6, `RTC_RESET_CAUSE_REG` of ESP-IDF's `esp_rom/esp32c3/include/esp32c3/rom/rtc.h`:
/// `DR_REG_RTCCNTL_BASE + 0xc0` (v5.3.6 `soc/esp32c3/include/soc/rtc_cntl_reg.h`). esp32sim 2601f2a's
/// reset makes RTC_CNTL anew, its registers zero (`esp32c3/src/soc.rs`, `reboot`), where the chip
/// keeps them: `chip_reset` puts this one back.
pub(crate) const RESET_HINT: u32 = 0x6000_80c0;

/// Work around esp32sim 2601f2a's zeroed IO_MUX reset state on U0RXD, GPIO 20, as on the
/// classic chip (`chip::esp32::reset_console_rx`): the ESP32-C3 TRM, table 5.13-1, gives it function 0, U0RXD, input and
/// pull-up enabled, drive strength 2. Set only at reset; what the firmware writes afterwards stays.
pub(crate) fn reset_console_rx(machine: &mut esp32c3::Machine) {
    use emu_core::Bus;
    machine
        .bus
        .write32(0x6000_9000 + 4 + 4 * 20, (2 << 10) | (1 << 9) | (1 << 8))
        .expect("U0RXD IO_MUX is mapped");
}

/// Bus cycles in one tick of the 16 MHz SYSTIMER, `ClockDomain::Systimer` of esp32sim's clock
/// tree.
const SYSTIMER_TICK: u64 = super::clock_divider(
    &esp32c3::periph::Peripherals::CLOCKS,
    emu_core::ClockDomain::Systimer,
);

impl Guest for esp32c3::Machine {
    super::follow_app!(restore);
    fn cycles(&self) -> u64 {
        self.bus.cycles
    }
    fn run_until(&mut self, cycle: u64) -> Stop {
        self.max_cycles = cycle;
        self.run(u64::MAX)
    }
    fn chip_reset(&mut self) -> u32 {
        let hint = self.reset_hint();
        let cause = self.reboot();
        reset_console_rx(self);
        super::write_reset_hint(&mut self.bus, RESET_HINT, hint);
        cause
    }
    fn reset_hint(&mut self) -> u32 {
        super::read_reset_hint(&mut self.bus, RESET_HINT)
    }
    fn request_reset(&mut self, cause: u32, hint: u32) {
        super::write_reset_hint(&mut self.bus, RESET_HINT, hint);
        esp_soc::SocBus::request_reset(&mut self.bus, cause);
    }
    fn power_on_reset(&mut self, rom: &[u8]) -> u32 {
        use esp32c3::bus::*;
        self.reboot();
        reset_console_rx(self);
        // SRAM and the RTC memory, through the bus, so that the code decoded from them is decoded
        // again
        for (low, high) in [
            (DRAM_LOW, DRAM_HIGH),
            (IRAM_LOW, IRAM_HIGH),
            (RTC_SLOW_LOW, RTC_SLOW_HIGH),
        ] {
            self.bus
                .load_bytes(low, &vec![0; (high - low) as usize])
                .expect("the chip's memories are mapped");
        }
        self.load_rom(rom)
            .expect("the ROM loaded at the start of the run");
        // the RTC registers and timer, and the reset cause, as a new chip has them: POWERON
        let mut rtc = esp32c3::periph::Peripherals::new(self.mac).rtc;
        std::mem::swap(&mut rtc.analog, &mut self.bus.periph.rtc.analog);
        self.bus.periph.rtc = rtc;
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
        SocBus::receive_ethernet_frame(&mut self.bus, frame).is_ok()
    }
    fn wifi_access_point(&mut self, wifi: &cli::Wifi) {
        if let Some(cfg) = wifi.station() {
            SocBus::attach_wifi_station(&mut self.bus, cfg)
                .expect("exclusive Wi-Fi mode checked by CLI");
            return;
        }
        super::ap_on_air(&mut self.bus.periph.wifi.link, wifi, &self.bus.debug);
    }
    fn wifi_leave(&mut self) -> bool {
        let now_us = self.bus.cycles / (esp32c3::periph::CPU_HZ / 1_000_000);
        super::ap_leave(&mut self.bus.periph.wifi.link, now_us)
    }
    fn wifi_drops(&self) -> (u64, u64) {
        let link = &self.bus.periph.wifi.link;
        (link.rx_dropped(), link.tx_dropped())
    }
    fn wifi_forget(&mut self) {
        self.bus.periph.wifi.link.attach(None, None);
    }
    fn start_pacing(&mut self) {
        self.rt.enabled = true;
    }
    fn resyncs(&self) -> u64 {
        self.rt.resyncs
    }
    fn flash(&self) -> Cow<'_, [u8]> {
        super::flash_without_trampoline(&self.bus.flash, &self.bus.ble.original_flash)
    }
    fn write_flash(&mut self, offset: usize, data: &[u8]) -> Result<(), String> {
        super::fits(self.bus.flash.len(), offset, data.len())?;
        esp_soc::SocBus::write_flash(&mut self.bus, offset, data)?;
        super::under_trampoline(&mut self.bus.ble.original_flash, offset, data);
        Ok(())
    }
}
