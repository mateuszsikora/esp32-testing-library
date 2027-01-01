//! Each chip's machine, on the emulator itself: what the run loop and the setup rely on that
//! differs between esp32sim's chips.
use super::*;
use crate::session::Guest;
use emu_core::Bus;
use esp_soc::SocBus;

/// An ELF32 little-endian header with no program or section headers: enough for a power-on
/// reset, which loads the ROM again, in a test that runs nothing.
fn empty_rom() -> Vec<u8> {
    let mut rom = vec![0; 52];
    rom[..6].copy_from_slice(b"\x7fELF\x01\x01");
    rom
}

#[test]
fn every_chip_is_found_by_its_name_in_any_case() {
    for profile in ALL {
        assert_eq!(by_name(profile.name), Some(profile));
        assert_eq!(by_name(&profile.name.to_ascii_uppercase()), Some(profile));
    }
    assert_eq!(by_name("s3"), None);
    assert_eq!(by_name("esp32h2"), None);
}

#[test]
fn the_profiles_say_what_esp32sim_models() {
    let names: Vec<_> = ALL.iter().map(|p| p.name).collect();
    assert_eq!(
        names,
        [
            "esp32", "esp32s3", "esp32c3", "esp32c6", "esp32p4", "esp32s31"
        ]
    );
    assert_eq!(esp32p4::PROFILE.cpu_hz, 360_000_000);
    assert_eq!(esp32s31::PROFILE.cpu_hz, 320_000_000);
    for p in [&esp32p4::PROFILE, &esp32s31::PROFILE] {
        assert!(!p.wifi_station && !p.wifi && !p.bt, "{}", p.name);
        assert!(!p.uart_pins && !p.sd_spi && p.usb_serial_jtag, "{}", p.name);
    }
    for p in &ALL[..4] {
        assert!(p.uart_pins && p.sd_spi, "{}", p.name);
    }
    assert_eq!(esp32p4::PROFILE.gpios.count_ones(), 55);
    assert_eq!(esp32s31::PROFILE.gpios.count_ones(), 60);
    assert_eq!(esp32s31::PROFILE.gpios & (1 << 29 | 1 << 41), 0);
    assert_eq!(esp32s3::PROFILE.cpu_hz, 240_000_000);
    assert_eq!(esp32c3::PROFILE.cpu_hz, 160_000_000);
    assert_eq!(esp32c6::PROFILE.cpu_hz, 160_000_000);
    for p in [&esp32s3::PROFILE, &esp32c3::PROFILE, &esp32c6::PROFILE] {
        assert!(p.wifi_station && p.wifi && p.bt, "{}", p.name);
    }
    const { assert!(esp32::PROFILE.wifi_station) };
    // a chip has both of `--wifi` and `--wifi-sta` or neither: `cli::unsupported` gives one
    // reason, `no_wifi`, for either and for the two together
    for p in ALL {
        assert_eq!(p.wifi_station, p.wifi, "{}", p.name);
        assert_eq!(p.no_wifi.is_empty(), p.wifi, "{}", p.name);
    }
    assert_eq!(esp32s3::PROFILE.psram_mb, [2, 4, 8]);
    assert!(esp32c3::PROFILE.psram_mb.is_empty() && esp32c6::PROFILE.psram_mb.is_empty());
    // the GPIO pads, as esp32sim's own pin tables have them (`esp-soc/src/pins.rs`)
    assert_eq!(esp32s3::PROFILE.gpios, esp_soc::pins::ChipPins::S3.valid);
    assert_eq!(esp32c3::PROFILE.gpios, esp_soc::pins::ChipPins::C3.valid);
    assert_eq!(esp32c6::PROFILE.gpios, esp_soc::pins::ChipPins::C6.valid);
}

/// esp32sim builds IO_MUX at its reset values (mikroverk/esp32sim#472), so U0RXD has its input
/// and the console its RX route from the start, and every reset puts the pad back however the
/// firmware left it: a chip reset (EN, one the firmware asks for), a warm reset with the peer's
/// cause, and a power-on. The runner writes nothing there.
macro_rules! console_rx_test {
    ($name:ident, $machine:ty, $rx:expr, $io_mux:expr) => {
        #[test]
        fn $name() {
            let mut m = <$machine as Target>::new(4 << 20);
            assert_eq!(Guest::uart_route(&m, 0).rx_pin, Some($rx), "at the start");
            let off = |m: &mut $machine| {
                m.bus.write32($io_mux, 0).unwrap();
                assert_eq!(Guest::uart_route(m, 0).rx_pin, None, "input disabled");
            };
            off(&mut m);
            Guest::chip_reset(&mut m);
            assert_eq!(Guest::uart_route(&m, 0).rx_pin, Some($rx), "after a reset");
            off(&mut m);
            Guest::request_reset(&mut m, 12, 0);
            Guest::chip_reset(&mut m);
            assert_eq!(
                Guest::uart_route(&m, 0).rx_pin,
                Some($rx),
                "after a warm reset"
            );
            off(&mut m);
            Guest::power_on_reset(&mut m, &empty_rom());
            assert_eq!(
                Guest::uart_route(&m, 0).rx_pin,
                Some($rx),
                "after a power-on"
            );
        }
    };
}
console_rx_test!(
    the_classic_console_receives_on_gpio_3,
    ::esp32::Machine,
    3,
    0x3ff4_9084
);
console_rx_test!(
    the_s3_console_receives_on_gpio_44,
    ::esp32s3::Machine,
    44,
    0x6000_9004 + 4 * 44
);
console_rx_test!(
    the_c3_console_receives_on_gpio_20,
    ::esp32c3::Machine,
    20,
    0x6000_9004 + 4 * 20
);
console_rx_test!(
    the_c6_console_receives_on_gpio_17,
    ::esp32c6::Machine,
    17,
    0x6009_0004 + 4 * 17
);

/// A power-on reset clears SRAM and the RTC or LP memories, keeps the flash, lets the clock run
/// on, and leaves POWERON as the cause the ROM reports.
macro_rules! power_on_test {
    ($name:ident, $machine:ty, [$($memory:expr),+]) => {
        #[test]
        fn $name() {
            let mut m = <$machine as Target>::new(4 << 20);
            let memories = [$($memory),+];
            for address in memories {
                m.bus.load_bytes(address, &[0xa5; 4]).unwrap();
            }
            m.write_flash(0x9000, b"NVS!").unwrap();
            let second = <$machine as Target>::PROFILE.cpu_hz;
            Guest::idle_until(&mut m, 8 * second);
            m.bus.request_reset(12);
            assert_eq!(Guest::power_on_reset(&mut m, &empty_rom()), 1);
            for address in memories {
                assert_eq!(m.bus.read32(address).unwrap(), 0, "{address:#x}");
            }
            assert_eq!(&m.bus.flash[0x9000..0x9004], b"NVS!");
            assert_eq!(Guest::cycles(&m), 8 * second, "the clock runs on");
            assert_eq!(SocBus::reset_cause(&m.bus), 1);
            assert!(!SocBus::sw_reset(&m.bus), "the reset asked for before is gone");
        }
    };
}
power_on_test!(
    on_the_s3_a_power_on_reset_clears_sram_and_the_rtc_memories,
    ::esp32s3::Machine,
    [
        ::esp32s3::bus::DRAM_LOW,
        ::esp32s3::bus::IRAM_LOW,
        ::esp32s3::bus::RTC_FAST_LOW,
        ::esp32s3::bus::RTC_SLOW_LOW
    ]
);
power_on_test!(
    on_the_c3_a_power_on_reset_clears_sram_and_the_rtc_memory,
    ::esp32c3::Machine,
    [
        ::esp32c3::bus::DRAM_LOW,
        ::esp32c3::bus::IRAM_LOW,
        ::esp32c3::bus::RTC_SLOW_LOW
    ]
);
power_on_test!(
    on_the_c6_a_power_on_reset_clears_sram_and_the_lp_memory,
    ::esp32c6::Machine,
    [::esp32c6::bus::SRAM_LOW, ::esp32c6::bus::LP_SRAM_LOW]
);

/// A firmware that gave the S3's internal USB PHY to USB-OTG leaves USB-Serial/JTAG without its
/// host; a power-on gives the PHY back, as RTC_CNTL_USB_CONF's reset value does on the chip.
#[test]
fn an_s3_power_on_gives_the_usb_phy_back_to_usb_serial_jtag() {
    use emu_core::Bus;
    let mut m = <::esp32s3::Machine as Target>::new(4 << 20);
    assert!(m.bus.periph.usb.connected);
    // RTC_CNTL_USB_CONF: SW_HW_USB_PHY_SEL (bit 20) and SW_USB_PHY_SEL (bit 19), the PHY to OTG
    m.bus.write32(0x6000_8120, 1 << 20 | 1 << 19).unwrap();
    assert!(m.bus.periph.usb_phy_to_otg() && !m.bus.periph.usb.connected);
    Guest::power_on_reset(&mut m, &empty_rom());
    assert!(!m.bus.periph.usb_phy_to_otg());
    assert!(
        m.bus.periph.usb.connected,
        "USB-Serial/JTAG has its host again"
    );
}

/// The C3 and the C6 have two UARTs; the run loop asks for three routes.
macro_rules! missing_uart_test {
    ($name:ident, $machine:ty) => {
        #[test]
        fn $name() {
            let mut m = <$machine as Target>::new(4 << 20);
            let route = Guest::uart_route(&m, 2);
            assert_eq!(
                (route.port, route.tx_pins, route.rx_pin, route.baud),
                (2, 0, None, None)
            );
            assert_eq!(Guest::rx_pending(&m, 2), 0);
            Guest::uart_receive(&mut m, 2, b'x');
            Guest::uart_frame_error(&mut m, 2);
            assert_eq!(Guest::rx_pending(&m, 2), 0);
        }
    };
}
missing_uart_test!(the_c3_has_no_uart2, ::esp32c3::Machine);
missing_uart_test!(the_c6_has_no_uart2, ::esp32c6::Machine);

/// A board without PSRAM has none on the S3, whose esp32sim default is 2 MiB; `--psram-mb` gives
/// it the size asked for.
#[test]
fn the_s3_has_the_psram_the_board_has() {
    let mut m = <::esp32s3::Machine as Target>::new(8 << 20);
    assert!(m.bus.psram.is_empty());
    assert_eq!(m.bus.flash.len(), 8 << 20);
    m.set_psram_size(8 << 20).unwrap();
    assert_eq!(m.bus.psram.len(), 8 << 20);
}

#[test]
fn the_c3_and_the_c6_have_no_psram() {
    assert!(
        <::esp32c3::Machine as Target>::new(4 << 20)
            .set_psram_size(2 << 20)
            .is_err()
    );
    assert!(
        <::esp32c6::Machine as Target>::new(4 << 20)
            .set_psram_size(2 << 20)
            .is_err()
    );
}

/// A byte for a matching route goes into the RX FIFO at once, as on the classic chip.
macro_rules! receive_test {
    ($name:ident, $machine:ty) => {
        #[test]
        fn $name() {
            let mut m = <$machine as Target>::new(4 << 20);
            Guest::uart_receive(&mut m, 1, b'a');
            Guest::uart_receive(&mut m, 1, b'b');
            assert_eq!(Guest::rx_pending(&m, 1), 2);
        }
    };
}
receive_test!(an_s3_uart_takes_a_byte_into_its_fifo, ::esp32s3::Machine);
receive_test!(a_c3_uart_takes_a_byte_into_its_fifo, ::esp32c3::Machine);
receive_test!(a_c6_uart_takes_a_byte_into_its_fifo, ::esp32c6::Machine);

/// A byte the run loop hands a UART starts its receive timeout (`UART_RXFIFO_TOUT_INT`), which is all
/// that tells ESP-IDF's driver about fewer bytes than its FIFO-full threshold, 120: it rises once the
/// line has been idle for `$bits` bit times since the last byte, not at once, and not never, as it
/// would on a bus that does not know a UART needs its time (esp32sim's `uart_busy`). `$enable` are
/// the writes that set the baud, the threshold and the enable bit, and the bus runs as an idle core
/// runs it, from deadline to deadline.
macro_rules! receive_timeout_test {
    ($name:ident, $machine:ty, $port:expr, $bits:expr, $baud:expr, $enable:expr, $receive:expr) => {
        #[test]
        fn $name() {
            const TOUT: u32 = 1 << 8;
            let mut m = <$machine as Target>::new(4 << 20);
            for (addr, value) in $enable {
                m.bus.write32(addr, value).unwrap();
            }
            let bit = |n: u64| n * <$machine as Target>::PROFILE.cpu_hz / $baud;
            // the timeout's cycle, or the first at `until` or after without one
            macro_rules! idle {
                ($until:expr) => {{
                    let until: u64 = $until;
                    while Guest::cycles(&m) < until && m.bus.periph.uart[$port].int_raw & TOUT == 0
                    {
                        let left = until - Guest::cycles(&m);
                        let step = SocBus::next_deadline(&m.bus).unwrap_or(left);
                        // the classic bus ticks in CPU cycles, up to 6 bus cycles each
                        Bus::tick(&mut m.bus, step.clamp(1, left.div_ceil(6).min(4096)) as u32);
                    }
                    Guest::cycles(&m)
                }};
            }
            let receive: fn(&mut $machine, u8) = $receive;
            for _ in 0..2 {
                let start = Guest::cycles(&m);
                receive(&mut m, b'a');
                // a second byte before the timeout: the count starts again
                let half = idle!(start + bit($bits / 2));
                assert_eq!(
                    m.bus.periph.uart[$port].int_raw & TOUT,
                    0,
                    "a timeout before the line was idle for long enough"
                );
                receive(&mut m, b'b');
                let due = half + bit($bits);
                let at = idle!(due + bit(100));
                assert!(
                    (due - 6..=due + bit(1)).contains(&at),
                    "RXFIFO_TOUT at {at}, due at {due}"
                );
                assert_eq!(Guest::rx_pending(&m, $port), 2);
                // the driver takes the bytes and clears the interrupt; the next line starts it again
                for byte in *b"ab" {
                    assert_eq!(m.bus.periph.uart[$port].read(0x0) as u8, byte);
                }
                m.bus.periph.uart[$port].write(0x10, TOUT); // INT_CLR
                assert_eq!(m.bus.periph.uart[$port].int_raw & TOUT, 0);
                idle!(Guest::cycles(&m) + bit(100));
                assert_eq!(
                    m.bus.periph.uart[$port].int_raw & TOUT,
                    0,
                    "nothing waits, so nothing times out"
                );
            }
        }
    };
}
// The threshold as `uart_driver_install` leaves it, 10 symbols: 13 units of 8 bit times on APB, in
// CONF1 (0x24), whose fields all reset to 0 on this chip; CONF0 (0x20) bit 27 selects APB, whose 80 MHz
// CLKDIV 8333 + 5/16 divides to 9600 baud.
receive_timeout_test!(
    a_byte_starts_the_classic_uart_receive_timeout,
    ::esp32::Machine,
    1,
    104,
    9600,
    [
        (0x3ff5_0014, 8333 | 5 << 20),
        (0x3ff5_0020, 1 << 27),
        (0x3ff5_0024, 1 << 31 | 13 << 24 | 120),
    ],
    |m, byte| Guest::uart_receive(m, 1, byte)
);
// On the others the threshold is in bit times, 10 at reset. UART1's clock is XTAL / 2, so CLKDIV
// 2083 + 5/16 is 9600 baud; the enable bit is in CONF1 (0x24) on the S3 and the C3, and in
// TOUT_CONF_SYNC (0x64), beside the threshold, on the C6.
receive_timeout_test!(
    a_byte_starts_the_s3_uart_receive_timeout,
    ::esp32s3::Machine,
    1,
    10,
    9600,
    [
        (0x6001_0078, 3 << 20 | 1 << 12),
        (0x6001_0014, 2083 | 5 << 20),
        (0x6001_0024, 1 << 23 | 120),
    ],
    |m, byte| {
        // the device time the S3's bus defers, which `run_until` hands over before a slice ends
        m.bus.flush_ticks();
        Guest::uart_receive(m, 1, byte)
    }
);
receive_timeout_test!(
    a_byte_starts_the_c3_uart_receive_timeout,
    ::esp32c3::Machine,
    1,
    10,
    9600,
    [
        (0x6001_0078, 3 << 20 | 1 << 12),
        (0x6001_0014, 2083 | 5 << 20),
        (0x6001_0024, 1 << 21 | 120),
    ],
    |m, byte| Guest::uart_receive(m, 1, byte)
);
receive_timeout_test!(
    a_byte_starts_the_c6_uart_receive_timeout,
    ::esp32c6::Machine,
    1,
    10,
    9600,
    [
        (0x6009_6010, 3 << 20 | 1 << 12),
        (0x6000_1014, 2083 | 5 << 20),
        (0x6000_1024, 120),
        (0x6000_1064, 10 << 2 | 1),
    ],
    |m, byte| Guest::uart_receive(m, 1, byte)
);
// The P4's console reaches UART0 through `uart0_console_input`; its registers are the C6's. With no
// divider written esp32sim takes 115200 baud.
receive_timeout_test!(
    a_console_byte_starts_the_p4_uart_receive_timeout,
    esp32p4::P4<::esp32p4::RevLt3>,
    0,
    10,
    115_200,
    [(0x500c_a024, 120), (0x500c_a064, 10 << 2 | 1)],
    |m, byte| Guest::uart0_console_input(m, &[byte])
);
receive_timeout_test!(
    a_byte_starts_the_p4_uart_receive_timeout,
    esp32p4::P4<::esp32p4::RevLt3>,
    0,
    10,
    115_200,
    [(0x500c_a024, 120), (0x500c_a064, 10 << 2 | 1)],
    |m, byte| Guest::uart_receive(m, 0, byte)
);

/// TIMG0's LACT on the classic chip's bus (`DR_REG_TIMERGROUP0_BASE`).
const TIMG0: u32 = 0x3ff5_f000;

#[test]
fn the_classic_lact_reads_as_counting_from_its_load_once_enabled_and_a_reset_stops_it() {
    use crate::session::Uptime;
    let mut m = <::esp32::Machine as Target>::new(4 << 20);
    assert_eq!(Guest::uptime(&mut m), Uptime::Stopped, "a new chip's");
    // what `esp_timer_impl_early_init` writes, with a load of 5 instead of 0
    m.bus.write32(TIMG0 + esp32::lact::LOAD_LO, 5).unwrap();
    m.bus.write32(TIMG0 + 0x94, 1).unwrap();
    m.bus
        .write32(
            TIMG0 + esp32::lact::CONFIG,
            esp32::lact::EN | 1 << 30 | 20 << 13,
        )
        .unwrap();
    // on the XTAL, before the ROM's switch to the PLL: APB at 40 MHz, 6 bus cycles a tick
    assert_eq!(
        Guest::uptime(&mut m),
        Uptime::Counting {
            load: 5,
            tick: 20 * 6
        }
    );
    Guest::chip_reset(&mut m);
    assert_eq!(Guest::uptime(&mut m), Uptime::Stopped);
}

/// SYSTIMER unit 0 counts from every reset, and reads zero where it was loaded.
macro_rules! systimer_uptime_test {
    ($name:ident, $machine:ty, $base:expr, $tick:expr) => {
        #[test]
        fn $name() {
            use crate::session::Uptime;
            let mut m = <$machine as Target>::new(4 << 20);
            // a count read between two ticks: the zero to within one
            let at = |latest: u64| Uptime::Zero {
                earliest: latest.saturating_sub($tick - 1),
                latest,
            };
            assert_eq!(Guest::uptime(&mut m), at(0), "counting from power-on");
            // a millisecond of the bus's time, a whole number of ticks
            Bus::tick(&mut m.bus, (1000 * $tick) as u32);
            let now = Guest::cycles(&m);
            assert_eq!(now, 1000 * $tick);
            assert_eq!(Guest::uptime(&mut m), at(0), "after 1000 ticks");
            // UNIT0_LOAD_HI and _LO, then UNIT0_LOAD: 400 ticks now
            m.bus.write32($base + 0x0c, 0).unwrap();
            m.bus.write32($base + 0x10, 400).unwrap();
            m.bus.write32($base + 0x5c, 1).unwrap();
            assert_eq!(Guest::uptime(&mut m), at(now - 400 * $tick));
            m.bus.write32($base + 0x10, 2000).unwrap();
            m.bus.write32($base + 0x5c, 1).unwrap();
            assert_eq!(
                Guest::uptime(&mut m),
                Uptime::BeforePowerOn,
                "2000 ticks in 1000"
            );
            Guest::chip_reset(&mut m);
            let reset = Guest::cycles(&m);
            let Uptime::Zero { earliest, latest } = Guest::uptime(&mut m) else {
                panic!("counting from the reset");
            };
            assert!(earliest <= reset && reset <= latest && latest - earliest < $tick);
        }
    };
}
systimer_uptime_test!(
    the_s3_systimer_reads_zero_at_its_reset_and_where_it_is_loaded,
    ::esp32s3::Machine,
    0x6002_3000,
    15
);
systimer_uptime_test!(
    the_c3_systimer_reads_zero_at_its_reset_and_where_it_is_loaded,
    ::esp32c3::Machine,
    0x6002_3000,
    10
);
systimer_uptime_test!(
    the_c6_systimer_reads_zero_at_its_reset_and_where_it_is_loaded,
    ::esp32c6::Machine,
    0x6000_a000,
    10
);
/// The P4's SYSTIMER unit 0 counts from every reset at 22.5 bus cycles a tick, and reads zero
/// where it was loaded, to within one tick.
#[test]
fn the_p4_systimer_reads_zero_at_its_reset_and_where_it_is_loaded() {
    use crate::session::Uptime;
    const BASE: u32 = 0x500e_2000;
    let mut m = <esp32p4::P4<::esp32p4::RevGe3> as Target>::new(4 << 20);
    let at = |latest: u64| Uptime::Zero {
        earliest: latest.saturating_sub(23),
        latest,
    };
    assert_eq!(Guest::uptime(&mut m), at(0), "counting from power-on");
    // 1000 ticks of 22.5 bus cycles
    Bus::tick(&mut m.bus, 22_500);
    let now = Guest::cycles(&m);
    assert_eq!(now, 22_500);
    assert_eq!(Guest::uptime(&mut m), at(0), "after 1000 ticks");
    m.bus.write32(BASE + 0x0c, 0).unwrap();
    m.bus.write32(BASE + 0x10, 400).unwrap();
    m.bus.write32(BASE + 0x5c, 1).unwrap();
    assert_eq!(Guest::uptime(&mut m), at(now - 9_000));
    m.bus.write32(BASE + 0x10, 2000).unwrap();
    m.bus.write32(BASE + 0x5c, 1).unwrap();
    assert_eq!(Guest::uptime(&mut m), Uptime::BeforePowerOn);
    Guest::chip_reset(&mut m);
    let reset = Guest::cycles(&m);
    let Uptime::Zero { earliest, latest } = Guest::uptime(&mut m) else {
        panic!("counting from the reset");
    };
    assert!(earliest <= reset && reset <= latest && latest - earliest <= 23);
}

/// The S31's SYSTIMER counts at a rate esp32sim keeps to itself: no uptime.
#[test]
fn the_s31_reports_no_uptime() {
    let mut s = <esp32s31::S31 as Target>::new(4 << 20);
    assert_eq!(Guest::uptime(&mut s), crate::session::Uptime::Stopped);
}

/// A power-on reset of the P4 clears L2MEM, the TCM and the LP RAM, which esp32sim's chip reset
/// keeps, and the LP registers with the reset cause.
macro_rules! p4_power_on_test {
    ($name:ident, $rev:ty) => {
        power_on_test!(
            $name,
            esp32p4::P4<$rev>,
            [
                ::esp32p4::bus::L2MEM_LOW,
                ::esp32p4::bus::L2MEM_HIGH - 4,
                ::esp32p4::bus::TCM_LOW,
                ::esp32p4::bus::LP_RAM_LOW
            ]
        );
    };
}
p4_power_on_test!(
    on_the_p4_a_power_on_reset_clears_l2mem_the_tcm_and_the_lp_ram,
    ::esp32p4::RevLt3
);
p4_power_on_test!(
    on_the_p4_rev3_a_power_on_reset_clears_l2mem_the_tcm_and_the_lp_ram,
    ::esp32p4::RevGe3
);

#[test]
fn a_p4_chip_reset_keeps_l2mem_and_the_cause_it_was_asked_for() {
    let mut m = <esp32p4::P4<::esp32p4::RevGe3> as Target>::new(4 << 20);
    m.bus
        .load_bytes(::esp32p4::bus::L2MEM_LOW, &[0xa5; 4])
        .unwrap();
    m.bus.request_reset(12);
    assert_eq!(Guest::chip_reset(&mut m), 12);
    assert_eq!(
        m.bus.read32(::esp32p4::bus::L2MEM_LOW).unwrap(),
        0xa5a5_a5a5
    );
}

/// The P4 has two UARTs, and esp32sim tells the board no route of either.
#[test]
fn the_p4_reports_no_uart_route_and_has_no_uart2() {
    let mut m = <esp32p4::P4<::esp32p4::RevLt3> as Target>::new(4 << 20);
    for port in 0..3 {
        let route = Guest::uart_route(&m, port);
        assert_eq!(
            (route.port, route.tx_pins, route.rx_pin, route.baud),
            (port, 0, None, None)
        );
    }
    Guest::uart_receive(&mut m, 2, b'x');
    Guest::uart_frame_error(&mut m, 2);
    assert_eq!(Guest::rx_pending(&m, 2), 0);
    Guest::uart_receive(&mut m, 1, b'a');
    assert_eq!(Guest::rx_pending(&m, 1), 1);
}

/// The console's input on the P4 goes into UART0's RX FIFO as far as it has room, and the rest
/// waits in esp32sim's queue for the baud rate: none of it is dropped.
#[test]
fn the_p4_console_input_fills_the_fifo_and_queues_the_rest() {
    let mut m = <esp32p4::P4<::esp32p4::RevLt3> as Target>::new(4 << 20);
    Guest::uart0_console_input(&mut m, b"help\n");
    assert_eq!(Guest::rx_pending(&m, 0), 5);
    assert!(!m.bus.periph.uart[0].has_queued());
    Guest::uart0_console_input(&mut m, &[b'x'; 200]);
    assert_eq!(Guest::rx_pending(&m, 0), 128);
    assert!(m.bus.periph.uart[0].has_queued());
}

/// What UART0 sent comes out of the machine's console stream, once, on the P4 and the S31.
#[test]
fn the_uart0_console_is_taken_from_the_console_stream() {
    let mut p4 = <esp32p4::P4<::esp32p4::RevGe3> as Target>::new(4 << 20);
    p4.console.uart0.extend_from_slice(b"Hello world!\n");
    assert_eq!(Guest::take_uart0_console(&mut p4), b"Hello world!\n");
    assert!(Guest::take_uart0_console(&mut p4).is_empty());
    let mut s31 = <esp32s31::S31 as Target>::new(4 << 20);
    s31.m.console.uart0.extend_from_slice(b"ok\n");
    assert_eq!(Guest::take_uart0_console(&mut s31), b"ok\n");
}

/// The P4's revision is the one the header at the bootloader's offset asks for, whether a
/// bootloader image or an image of the whole flash put it there, else the first other P4 image's;
/// anything that is no P4 image counts as rev < 3.
#[test]
fn the_p4_revision_comes_from_the_image_headers() {
    let header = |min: u16| {
        let mut h = vec![0; 24];
        h[0] = 0xE9;
        h[12] = 0x12;
        h[15..17].copy_from_slice(&min.to_le_bytes());
        h
    };
    let table = vec![0xaa, 0x50, 0, 0];
    let erased = vec![0xff; 24];
    assert!(esp32p4::rev3(Some(&header(301)), &[header(100)]));
    assert!(!esp32p4::rev3(Some(&header(100)), &[header(301)]));
    // an image of the whole flash from 0x0: erased at its start, its bootloader at 0x2000
    assert!(esp32p4::rev3(
        Some(&header(301)),
        std::slice::from_ref(&erased)
    ));
    assert!(esp32p4::rev3(Some(&erased), &[table.clone(), header(301)]));
    assert!(!esp32p4::rev3(None, &[table]));
    let mut c6 = header(301);
    c6[12] = 0x0d;
    assert!(!esp32p4::rev3(None, &[c6]));
}

/// On the S31 a power-on reset leaves POWERON as the cause the ROM reports, with esp32sim's chip
/// reset making SRAM and the LP memory again, and keeps the flash and the clock.
#[test]
fn on_the_s31_a_power_on_reset_clears_sram_and_the_lp_memory() {
    use ::esp32s31::bus::{LP_BASE, SRAM_BASE};
    let mut s = <esp32s31::S31 as Target>::new(4 << 20);
    for address in [SRAM_BASE, LP_BASE] {
        s.m.bus.load_bytes(address, &[0xa5; 4]).unwrap();
    }
    s.m.write_flash(0x9000, b"NVS!").unwrap();
    Guest::idle_until(&mut s, 8 * esp32s31::PROFILE.cpu_hz);
    s.m.bus.request_reset(12);
    assert_eq!(Guest::power_on_reset(&mut s, &empty_rom()), 1);
    for address in [SRAM_BASE, LP_BASE] {
        assert_eq!(s.m.bus.read32(address).unwrap(), 0, "{address:#x}");
    }
    assert_eq!(&s.m.bus.flash[0x9000..0x9004], b"NVS!");
    assert_eq!(Guest::cycles(&s), 8 * esp32s31::PROFILE.cpu_hz);
    assert_eq!(SocBus::reset_cause(&s.m.bus), 1);
    assert!(!SocBus::sw_reset(&s.m.bus));
}

/// The S31 has UART0 alone in esp32sim, without a route; the board's PSRAM is a board input,
/// which esp32sim applies again to the bus it makes at a chip reset (`BoardInputs::apply`).
#[test]
fn the_s31_has_uart0_alone_and_its_psram_stays_a_board_input_through_a_reset() {
    let mut s = <esp32s31::S31 as Target>::new(16 << 20);
    for port in 0..3 {
        assert_eq!(Guest::uart_route(&s, port).rx_pin, None);
    }
    Guest::uart_receive(&mut s, 1, b'x');
    assert_eq!(Guest::rx_pending(&s, 1), 0);
    s.set_psram_size(16 << 20).unwrap();
    Guest::chip_reset(&mut s);
    let inputs = s.m.bus.board_inputs.as_ref().unwrap();
    assert_eq!(inputs.psram_bytes, 16 << 20);
}

/// The console's input on the S31 waits in the runner until UART0 takes it: a byte UART0 refuses,
/// its receiver off (`S31Bus::uart_input` reads UART_CONF0 at 0x88), stays queued and is not
/// lost, and goes in once UART0 takes it; a reset empties the queue, as it does UART0.
#[test]
fn the_s31_console_input_waits_until_uart0_takes_it() {
    let mut s = <esp32s31::S31 as Target>::new(4 << 20);
    let conf = s.m.bus.inner.periph.uart0.read(0x88);
    Guest::uart0_console_input(&mut s, b"help\n");
    s.m.bus.inner.periph.uart0.write(0x88, conf & !(1 << 25));
    s.feed_console();
    assert_eq!(Guest::rx_pending(&s, 0), 0);
    assert_eq!(s.console_queued(), 5, "the byte waits");
    s.m.bus.inner.periph.uart0.write(0x88, conf);
    s.feed_console();
    assert_eq!(Guest::rx_pending(&s, 0), 1);
    assert_eq!(s.console_queued(), 4);
    Guest::chip_reset(&mut s);
    assert_eq!(s.console_queued(), 0);
}

/// The reset-reason hint the guest leaves in `RTC_RESET_CAUSE_REG` is what `reset_hint` reads,
/// before and after a chip reset, which keeps it, through esp32sim or the runner putting it back;
/// a power-on clears it.
macro_rules! reset_hint_test {
    ($name:ident, $machine:ty, $m:ident => $bus:expr, $address:expr) => {
        #[test]
        fn $name() {
            let mut $m = <$machine as Target>::new(4 << 20);
            // ESP_RST_PANIC, as `esp_reset_reason_set_hint` writes it
            let hint = 0x8004_0004;
            $bus.write32($address, hint).unwrap();
            assert_eq!(Guest::reset_hint(&mut $m), hint);
            $bus.request_reset(12);
            assert_eq!(Guest::chip_reset(&mut $m), 12);
            assert_eq!(
                Guest::reset_hint(&mut $m),
                hint,
                "kept through the chip reset"
            );
            Guest::power_on_reset(&mut $m, &empty_rom());
            assert_eq!(Guest::reset_hint(&mut $m), 0, "cleared by the power-on");
        }
    };
}
reset_hint_test!(
    the_classic_chip_keeps_its_reset_hint,
    ::esp32::Machine,
    m => m.bus,
    esp32::RESET_HINT
);
reset_hint_test!(
    the_s3_keeps_its_reset_hint,
    ::esp32s3::Machine,
    m => m.bus,
    esp32s3::RESET_HINT
);
reset_hint_test!(
    the_c3_keeps_its_reset_hint,
    ::esp32c3::Machine,
    m => m.bus,
    esp32c3::RESET_HINT
);
reset_hint_test!(
    the_c6_keeps_its_reset_hint,
    ::esp32c6::Machine,
    m => m.bus,
    esp32c6::RESET_HINT
);
reset_hint_test!(
    the_p4_keeps_its_reset_hint,
    esp32p4::P4<::esp32p4::RevGe3>,
    m => m.bus,
    esp32p4::RESET_HINT
);
reset_hint_test!(
    the_s31_keeps_its_reset_hint,
    esp32s31::S31,
    s => s.m.bus,
    esp32s31::RESET_HINT
);

/// A warm reset the peer asks for (`Guest::request_reset`, then `chip_reset`) gives the ROM its
/// cause and ESP-IDF its hint, in place of the one the guest left, and keeps the RTC memory
/// (`[]` on the S31, whose LP memory esp32sim's chip reset makes again, as for the guest's own).
macro_rules! warm_reset_test {
    ($name:ident, $machine:ty, $m:ident => $bus:expr, $hint_at:expr, [$($memory:expr),*]) => {
        #[test]
        fn $name() {
            let mut $m = <$machine as Target>::new(4 << 20);
            let memories: &[u32] = &[$($memory),*];
            for &address in memories {
                $bus.load_bytes(address, &[0xa5; 4]).unwrap();
            }
            // ESP_RST_SW, the guest's, then ESP_RST_PANIC, the peer's
            $bus.write32($hint_at, 0x8003_0003).unwrap();
            let panic = 0x8004_0004;
            Guest::request_reset(&mut $m, 12, panic);
            assert_eq!(Guest::reset_hint(&mut $m), panic);
            assert_eq!(Guest::chip_reset(&mut $m), 12);
            assert_eq!(Guest::reset_hint(&mut $m), panic, "kept through the reset");
            assert_eq!(SocBus::reset_cause(&$bus), 12);
            assert!(!SocBus::sw_reset(&$bus), "the reset asked for is done");
            for &address in memories {
                assert_eq!($bus.read32(address).unwrap(), 0xa5a5_a5a5, "{address:#x}");
            }
            // the RTC watchdog's, with no hint
            Guest::request_reset(&mut $m, 16, 0);
            assert_eq!(Guest::chip_reset(&mut $m), 16);
            assert_eq!(Guest::reset_hint(&mut $m), 0);
        }
    };
}
warm_reset_test!(
    the_classic_chip_resets_warm_with_the_peers_cause_and_hint,
    ::esp32::Machine,
    m => m.bus,
    esp32::RESET_HINT,
    [esp32::RTC_SLOW]
);
warm_reset_test!(
    the_s3_resets_warm_with_the_peers_cause_and_hint,
    ::esp32s3::Machine,
    m => m.bus,
    esp32s3::RESET_HINT,
    [::esp32s3::bus::RTC_SLOW_LOW]
);
warm_reset_test!(
    the_c3_resets_warm_with_the_peers_cause_and_hint,
    ::esp32c3::Machine,
    m => m.bus,
    esp32c3::RESET_HINT,
    [::esp32c3::bus::RTC_SLOW_LOW]
);
warm_reset_test!(
    the_c6_resets_warm_with_the_peers_cause_and_hint,
    ::esp32c6::Machine,
    m => m.bus,
    esp32c6::RESET_HINT,
    [::esp32c6::bus::LP_SRAM_LOW]
);
warm_reset_test!(
    the_p4_resets_warm_with_the_peers_cause_and_hint,
    esp32p4::P4<::esp32p4::RevGe3>,
    m => m.bus,
    esp32p4::RESET_HINT,
    [::esp32p4::bus::LP_RAM_LOW]
);
warm_reset_test!(
    the_s31_resets_warm_with_the_peers_cause_and_hint,
    esp32s31::S31,
    s => s.m.bus,
    esp32s31::RESET_HINT,
    []
);

/// The causes a warm `chip_reset` may give are the ROM's but a power-on's, and every chip has
/// those of the resets esp32tl injects: a CPU's software reset (12), the RTC watchdog's system
/// reset (16) and the digital core's software reset (3).
#[test]
fn every_chip_takes_the_causes_of_a_panic_a_watchdog_and_a_brownout() {
    for p in ALL {
        assert!(!p.reset_causes.contains(&1), "{}", p.name);
        for cause in [3, 12, 16] {
            assert!(p.reset_causes.contains(&cause), "{}: {cause}", p.name);
        }
    }
}

/// esp32sim's chip reset keeps the C3's hint register with the rest of RTC_CNTL, as the chip
/// does, and forgets the S31's: what the S31's `chip_reset` puts back there.
#[test]
fn esp32sim_keeps_the_c3_reset_hint_but_not_the_s31_one() {
    let mut c3 = <::esp32c3::Machine as Target>::new(4 << 20);
    c3.bus.write32(esp32c3::RESET_HINT, 0x8004_0004).unwrap();
    c3.reboot();
    assert_eq!(c3.bus.read32(esp32c3::RESET_HINT).unwrap(), 0x8004_0004);
    let mut s31 = <esp32s31::S31 as Target>::new(4 << 20);
    s31.m
        .bus
        .write32(esp32s31::RESET_HINT, 0x8004_0004)
        .unwrap();
    s31.m.reboot();
    assert_eq!(s31.m.bus.read32(esp32s31::RESET_HINT).unwrap(), 0);
}

/// `flash_write` (protocol 5.25): the bytes are in the flash the guest reads and `flash` gives;
/// bytes that do not fit are refused whole, and say where.
macro_rules! write_flash_test {
    ($name:ident, $machine:ty) => {
        #[test]
        fn $name() {
            let mut m = <$machine as Target>::new(4 << 20);
            Guest::write_flash(&mut m, 0x9000, b"NVS!").unwrap();
            assert_eq!(&Guest::flash(&m)[0x9000..0x9004], b"NVS!");
            let before = Guest::flash(&m).into_owned();
            assert_eq!(
                Guest::write_flash(&mut m, (4 << 20) - 2, b"NVS!"),
                Err("4 bytes at 0x3ffffe end past the flash, of 4194304 bytes".into())
            );
            assert_eq!(Guest::flash(&m), before, "nothing of it written");
            assert!(Guest::write_flash(&mut m, usize::MAX, b"x").is_err());
        }
    };
}
write_flash_test!(the_esp32_writes_its_flash_for_the_peer, ::esp32::Machine);
write_flash_test!(the_s3_writes_its_flash_for_the_peer, ::esp32s3::Machine);
write_flash_test!(the_c3_writes_its_flash_for_the_peer, ::esp32c3::Machine);
write_flash_test!(the_c6_writes_its_flash_for_the_peer, ::esp32c6::Machine);
write_flash_test!(
    the_p4_writes_its_flash_for_the_peer,
    esp32p4::P4<::esp32p4::RevGe3>
);
write_flash_test!(the_s31_writes_its_flash_for_the_peer, esp32s31::S31);

/// On the C6 the dump has the code under esp32sim's trampoline, as `SocBus::flash_patch` gives it,
/// and the flash elsewhere, from the guest's `esp_bt_controller_init` until `reboot()` puts the
/// code back (#407).
#[test]
fn the_c6_dump_has_the_code_under_the_trampoline() {
    let mut m = <::esp32c6::Machine as Target>::new(4 << 20);
    // a pattern in the flash's first 4 KiB, around the controller init
    for (i, b) in m.bus.flash[..0x1000].iter_mut().enumerate() {
        *b = i as u8;
    }
    let guest = m.bus.flash.clone();
    let offset = crate::tests::c6_trampoline(&mut m);
    assert_eq!(offset, 0x100);
    let (_, code) = SocBus::flash_patch(&m.bus).unwrap();
    assert_ne!(&m.bus.flash[..0x1000], &guest[..0x1000]);
    assert_eq!(code, &guest[offset..offset + code.len()]);
    assert_eq!(&*Guest::flash(&m), &guest[..]);
}

/// On the S31 what the guest programs and erases goes into esp32sim's cache NOR array, which
/// esp32sim copies into its outer flash only at a chip reset. `flash` reads that array while the
/// guest runs, without resetting it, and a `write_flash` with the supply off keeps the guest's
/// bytes outside its range.
#[test]
fn the_s31_flash_has_what_the_guest_wrote_before_its_next_reset() {
    use emu_core::Bus;
    let mut s = <esp32s31::S31 as Target>::new(4 << 20);
    // as a `--flash-at` file does at the start
    Guest::write_flash(&mut s, 0x10000, &[0xa5; 0x2000]).unwrap();
    // the guest's SPI1 (MSPI block 1): a write enable, then a sector erase at 0x11000 in the
    // mask ROM's form, FLASH_SE (bit 24) with FLASH_PE (bit 17)
    let spi1 = ::esp32s31::mspi::BASE + 0x1000;
    s.m.bus.write32(spi1 + 4, 0x11000).unwrap();
    s.m.bus.write32(spi1, 1 << 30).unwrap();
    s.m.bus.write32(spi1, 1 << 24 | 1 << 17).unwrap();
    let erased = |flash: &[u8]| {
        flash[0x10000..0x11000].iter().all(|&b| b == 0xa5)
            && flash[0x11000..0x12000].iter().all(|&b| b == 0xff)
    };
    assert!(erased(&Guest::flash(&s)));
    assert!(
        s.m.bus.flash[0x11000..0x12000].iter().all(|&b| b == 0xa5),
        "esp32sim's outer copy, still without the erase: no reset has been"
    );
    Guest::write_flash(&mut s, 0x9000, b"NVS!").unwrap();
    let flash = Guest::flash(&s);
    assert_eq!(&flash[0x9000..0x9004], b"NVS!");
    assert!(erased(&flash), "the guest's bytes outside the write stay");
    // and the next boot finds both
    Guest::power_on_reset(&mut s, &[]);
    let flash = Guest::flash(&s);
    assert_eq!(&flash[0x9000..0x9004], b"NVS!");
    assert!(erased(&flash) && erased(&s.m.bus.flash));
}

#[test]
fn usb_takes_what_the_controller_queues_without_dropping_and_no_more() {
    use esp_periph::usb_serial_jtag::{RX_PACKET_COST, RX_QUEUE_MAX, UsbSerialJtag};
    let mut usb = UsbSerialJtag::new(80_000_000);
    assert_eq!(super::usb_takes(&usb, 10), 10);
    // whole packets until the queue is full, each costing RX_PACKET_COST more; a transfer is cut
    // into packets from its start, so the rest waits rather than going as a shorter one
    let take = super::usb_takes(&usb, 1 << 20);
    assert_eq!(take, RX_QUEUE_MAX / (64 + RX_PACKET_COST) * 64);
    usb.host_input(&vec![b'x'; take]);
    assert_eq!(usb.rx_dropped, 0);
    // the first packet went into the FIFO at once, which gave its room back
    assert_eq!(super::usb_takes(&usb, 1 << 20), 64);
    usb.host_input(&[b'x'; 64]);
    assert_eq!(usb.rx_dropped, 0);
    assert_eq!(super::usb_takes(&usb, 1 << 20), 0);
    // a packet more is dropped
    usb.host_input(&[b'y'; 64]);
    assert_eq!(usb.rx_dropped, 64);
}

/// Every chip with the controller holds back from esp32sim what its bounded queue would drop, the
/// S31's too, whose controller wraps the same queue; the classic chip has none.
#[test]
fn each_usb_serial_jtag_controller_takes_only_what_its_queue_holds() {
    use esp_periph::usb_serial_jtag::{RX_PACKET_COST, RX_QUEUE_MAX};
    let full = RX_QUEUE_MAX / (64 + RX_PACKET_COST) * 64;
    let takes: [(&str, usize); 6] = [
        (
            "esp32s3",
            Guest::usb_console_takes(&<::esp32s3::Machine as Target>::new(4 << 20), 1 << 20),
        ),
        (
            "esp32c3",
            Guest::usb_console_takes(&<::esp32c3::Machine as Target>::new(4 << 20), 1 << 20),
        ),
        (
            "esp32c6",
            Guest::usb_console_takes(&<::esp32c6::Machine as Target>::new(4 << 20), 1 << 20),
        ),
        (
            "esp32p4",
            Guest::usb_console_takes(
                &<esp32p4::P4<::esp32p4::RevGe3> as Target>::new(4 << 20),
                1 << 20,
            ),
        ),
        (
            "esp32s31",
            Guest::usb_console_takes(&<esp32s31::S31 as Target>::new(4 << 20), 1 << 20),
        ),
        (
            "esp32",
            Guest::usb_console_takes(&<::esp32::Machine as Target>::new(4 << 20), 1 << 20),
        ),
    ];
    for (chip, take) in &takes[..5] {
        assert_eq!(*take, full, "{chip}");
    }
    assert_eq!(takes[5].1, 1 << 20);
}

/// Deep sleep on the S3, C3 and C6 (mikroverk/esp32sim#487), on the emulator: a machine whose
/// core runs `j .` and, with `alarm`, goes into deep sleep with that many slow ticks to its timer's
/// alarm and `wakes` armed (the chip's own bits), as ESP-IDF's entry writes them; the first
/// millisecond parks the cores.
trait SleepyChip: Target {
    /// Bus cycles in one RTC slow tick.
    const SLOW_TICK: u64;
    /// The most bus cycles by which esp32sim's own rounds bring the wake after its alarm's tick:
    /// on the S3, whose bus defers its devices' time, its longest deferral, `QUIET_TICK_DEFER`
    /// (`esp32s3/src/bus.rs`); on the C3 and C6, which tick them at every round, one idle round.
    const LATE: u64;
    /// The chip's bits of the timer wake source, as `arm` takes them.
    const TIMER: u32;
    /// Every bit `arm` can take, and the wakes the runner reports for them.
    const ALL_WAKES: (u32, &'static [crate::protocol::Wake]);
    fn looping() -> Self;
    fn arm(&mut self, alarm: u64, wakes: u32);
    /// Turns on the RTC watchdog, which counts through the sleep; `false` on a chip whose
    /// watchdog esp32sim does not count.
    fn watch(&mut self) -> bool;
    /// Leaves a frame in the radio's transmit queue, as a firmware that sleeps right after a send.
    /// Its descriptor address, 0, is never read: the test does not run the bus after it, and a bus
    /// that did would read the frame's DMA descriptor from there.
    fn queue_frame(&mut self);
    /// Attaches a virtual station (`--wifi-sta`), put in `state` when given.
    fn attach_station(&mut self, state: Option<esp_soc::wifi::sta::StaLink>) {
        let mut sta = esp_soc::wifi::sta::VirtualSta::new(
            esp_soc::wifi::sta::StaConfig::parse("ssid=lab").expect("a station"),
            false,
        );
        if let Some(state) = state {
            sta.state = state;
        }
        self.station_link().attach_station(sta).expect("attached");
    }
    fn station_link(&mut self) -> &mut esp_soc::wifi::StationLink;
    /// Starts what else of the chip would send through the sleep; `false` on a chip without it.
    fn start_display(&mut self) -> bool {
        false
    }
}

impl SleepyChip for ::esp32s3::Machine {
    const SLOW_TICK: u64 = esp32s3::SLOW_TICK;
    const LATE: u64 = 32_768;
    const TIMER: u32 = 1 << 3;
    const ALL_WAKES: (u32, &'static [crate::protocol::Wake]) = {
        use crate::protocol::Wake::*;
        (0x7fff, &[Ext0, Ext1, Timer, Touch, Ulp])
    };
    fn looping() -> Self {
        let mut m = <Self as Target>::new(4 << 20);
        m.bus.load_bytes(0x4038_0000, &[0x06, 0xff, 0xff]).unwrap(); // j .
        m.cores[0].pc = 0x4038_0000;
        m
    }
    fn arm(&mut self, alarm: u64, wakes: u32) {
        self.bus.flush_ticks();
        let target = self.bus.periph.rtc.slow_ticks + alarm;
        for (addr, value) in [
            (0x6000_8004, target as u32),                   // SLP_TIMER0
            (0x6000_8008, (target >> 32) as u32 | 1 << 16), // SLP_TIMER1, MAIN_TIMER_ALARM_EN
            (0x6000_803c, wakes << 15),                     // WAKEUP_STATE: WAKEUP_ENA
            (0x6000_8090, 1 << 31),                         // DIG_PWC: DG_WRAP_PD_EN
            (0x6000_8018, 1 << 31),                         // STATE0: SLEEP_EN
        ] {
            self.bus.write32(addr, value).unwrap();
        }
    }
    fn watch(&mut self) -> bool {
        self.bus.write32(0x6000_80b0, 0x50d8_3aa1).unwrap(); // WDTWPROTECT: unlocked
        self.bus.write32(0x6000_8098, 1 << 31).unwrap(); // WDTCONFIG0: enabled
        true
    }
    fn queue_frame(&mut self) {
        self.bus.periph.wifi.tx_pending.push((0, 0));
    }
    fn station_link(&mut self) -> &mut esp_soc::wifi::StationLink {
        &mut self.bus.periph.wifi.link
    }
    fn start_display(&mut self) -> bool {
        // LCD_CAM_LCD_USER.LCD_START and LCD_CAM_LCD_CTRL.LCD_RGB_MODE_EN (`LcdCam::lcd_running`)
        self.bus.periph.lcd_cam.lcd_user |= 1 << 27;
        self.bus.periph.lcd_cam.lcd_ctrl |= 1 << 31;
        true
    }
}

impl SleepyChip for ::esp32c3::Machine {
    const SLOW_TICK: u64 = esp32c3::SLOW_TICK;
    const LATE: u64 = 512;
    const TIMER: u32 = 1 << 3;
    const ALL_WAKES: (u32, &'static [crate::protocol::Wake]) = {
        use crate::protocol::Wake::*;
        (0x1ffff, &[Gpio, Timer])
    };
    fn looping() -> Self {
        let mut m = <Self as Target>::new(4 << 20);
        m.bus
            .load_bytes(0x4038_0000, &0x0000_006fu32.to_le_bytes())
            .unwrap(); // j .
        m.cores[0].pc = 0x4038_0000;
        m
    }
    fn arm(&mut self, alarm: u64, wakes: u32) {
        let target = self.bus.periph.rtc.slow_ticks + alarm;
        for (addr, value) in [
            (0x6000_8004, target as u32),                   // SLP_TIMER0
            (0x6000_8008, (target >> 32) as u32 | 1 << 16), // SLP_TIMER1, MAIN_TIMER_ALARM_EN
            (0x6000_803c, wakes << 15),                     // WAKEUP_STATE: WAKEUP_ENA
            (0x6000_8088, 1 << 31),                         // DIG_PWC: DG_WRAP_PD_EN
            (0x6000_8018, 1 << 31),                         // STATE0: SLEEP_EN
        ] {
            self.bus.write32(addr, value).unwrap();
        }
    }
    fn watch(&mut self) -> bool {
        self.bus.write32(0x6000_80a8, 0x50d8_3aa1).unwrap(); // WDTWPROTECT: unlocked
        self.bus.write32(0x6000_8090, 1 << 31).unwrap(); // WDTCONFIG0: enabled
        true
    }
    fn queue_frame(&mut self) {
        self.bus.periph.wifi.tx_pending.push((0, 0));
    }
    fn station_link(&mut self) -> &mut esp_soc::wifi::StationLink {
        &mut self.bus.periph.wifi.link
    }
}

impl SleepyChip for ::esp32c6::Machine {
    const SLOW_TICK: u64 = esp32c6::SLOW_TICK;
    const LATE: u64 = 512;
    const TIMER: u32 = 1 << 4;
    const ALL_WAKES: (u32, &'static [crate::protocol::Wake]) = {
        use crate::protocol::Wake::*;
        (0x7fff, &[Ext1, Gpio, Timer, Ulp])
    };
    fn looping() -> Self {
        let mut m = <Self as Target>::new(4 << 20);
        m.bus
            .load_bytes(0x4080_0000, &0x0000_006fu32.to_le_bytes())
            .unwrap(); // j .
        m.cores[0].pc = 0x4080_0000;
        m
    }
    fn arm(&mut self, alarm: u64, wakes: u32) {
        let target = self.bus.periph.lpsys.slow_ticks + alarm;
        for (addr, value) in [
            (0x600b_0c00, target as u32),                   // LP_TIMER_TAR0_LOW
            (0x600b_0c04, (target >> 32) as u32 | 1 << 31), // TAR0_HIGH, MAIN_TIMER_TAR_EN0
            (0x600b_0068, 1 << 31),                         // PMU_HP_SLEEP_DIG_POWER: PD_TOP_PD_EN
            (0x600b_1024, 1),                               // LP_AON_STORE9: the deep-sleep flag
            (0x600b_0128, wakes),                           // PMU_SLP_WAKEUP_CNTL2
            (0x600b_0120, 1 << 31),                         // PMU_SLP_WAKEUP_CNTL0: SLEEP_REQ
        ] {
            self.bus.write32(addr, value).unwrap();
        }
    }
    fn watch(&mut self) -> bool {
        false
    }
    fn queue_frame(&mut self) {
        self.bus.periph.wifi_mac.tx_pending.push((0, 0));
    }
    fn station_link(&mut self) -> &mut esp_soc::wifi::StationLink {
        &mut self.bus.periph.wifi_mac.link
    }
}

/// `SleepyChip::looping`, a millisecond into its run, asleep with `alarm` and `wakes` if given.
fn sleepy<M: SleepyChip>(sleep: Option<(u64, u32)>) -> M {
    let ms = M::PROFILE.cpu_hz / 1000;
    let mut m = M::looping();
    if let Some((alarm, wakes)) = sleep {
        m.arm(alarm, wakes);
    }
    assert!(matches!(Guest::run_until(&mut m, ms), Stop::Halted));
    m
}

/// `sleep_until` stops short of the alarm, and the wake that esp32sim's own rounds bring after it
/// comes where it comes without the skip: at most `LATE` after the alarm's slow tick.
fn a_skipped_sleep_wakes_at_the_tick_of_its_alarm<M: SleepyChip>() {
    let second = M::PROFILE.cpu_hz;
    // 30 s of the slow clock, armed at cycle 0: more than one step of `sleep_until`
    let alarm = 30 * second / M::SLOW_TICK;
    let due = alarm * M::SLOW_TICK;
    assert!(due > 2 * SLEEP_STEP);
    let within = |cycle: u64| (due..=due + M::LATE + M::SLOW_TICK).contains(&cycle);
    let mut through = sleepy::<M>(Some((alarm, M::TIMER)));
    assert!(through.sleeps_through());
    assert!(matches!(
        Guest::run_until(&mut through, 31 * second),
        Stop::SwReset
    ));
    assert_eq!(SocBus::reset_cause(&through.machine_ref().bus), 5);
    let woke = Guest::cycles(&through);
    assert!(within(woke), "{}: {woke}", M::PROFILE.name);

    let mut skipped = sleepy::<M>(Some((alarm, M::TIMER)));
    skipped.sleep_until(31 * second);
    let short = woke - Guest::cycles(&skipped);
    assert!(
        short > 0 && short <= (WAKE_MARGIN_TICKS + 1) * M::SLOW_TICK + M::LATE,
        "{}: {short}",
        M::PROFILE.name
    );
    assert!(skipped.sleeps_through());
    assert!(matches!(
        Guest::run_until(&mut skipped, 31 * second),
        Stop::SwReset
    ));
    let skipped_woke = Guest::cycles(&skipped);
    assert!(within(skipped_woke), "{}: {skipped_woke}", M::PROFILE.name);
}

/// An awake chip is not skipped, nor one asleep with its RTC watchdog on; one asleep without its
/// timer armed as a wake source is, to the end it is given.
fn only_a_deep_sleep_is_skipped<M: SleepyChip>() {
    let second = M::PROFILE.cpu_hz;
    let ms = second / 1000;
    let mut awake = sleepy::<M>(None);
    assert!(!awake.sleeps_through());
    assert_eq!(awake.deep_sleep(), None);
    awake.sleep_until(second);
    assert_eq!(Guest::cycles(&awake), ms);

    let mut watched = sleepy::<M>(Some((150_000, M::TIMER)));
    if watched.watch() {
        assert!(!watched.sleeps_through());
        assert_eq!(
            watched.deep_sleep(),
            Some(vec![crate::protocol::Wake::Timer])
        );
        watched.sleep_until(second);
        assert_eq!(Guest::cycles(&watched), ms);
    }

    let mut forever = sleepy::<M>(Some((1, 0)));
    assert!(forever.sleeps_through());
    assert_eq!(forever.deep_sleep(), Some(vec![]));
    forever.sleep_until(60 * second);
    let now = Guest::cycles(&forever);
    assert!((60 * second..60 * second + 16).contains(&now), "{now}");
    assert!(forever.sleeps_through());
}

/// `deep_sleep` names what the chip armed, and still does once the wake has asked for its reset,
/// until the run loop takes it; the reset is DEEPSLEEP_RESET, and after it the chip is awake.
fn a_deep_sleep_says_what_it_armed_until_its_wake_s_reset<M: SleepyChip>() {
    let (all, named) = M::ALL_WAKES;
    let m = sleepy::<M>(Some((1 << 40, all)));
    assert_eq!(m.deep_sleep().as_deref(), Some(named));
    let m = sleepy::<M>(Some((1 << 40, M::TIMER)));
    assert_eq!(m.deep_sleep(), Some(vec![crate::protocol::Wake::Timer]));

    let second = M::PROFILE.cpu_hz;
    // a few milliseconds of the slow clock
    let mut woken = sleepy::<M>(Some((1_000, M::TIMER)));
    assert!(matches!(
        Guest::run_until(&mut woken, second),
        Stop::SwReset
    ));
    assert!(!woken.sleeps_through());
    assert_eq!(woken.deep_sleep(), Some(vec![crate::protocol::Wake::Timer]));
    assert_eq!(Guest::chip_reset(&mut woken), 5);
    assert_eq!(woken.deep_sleep(), None);
    assert!(!woken.sleeps_through());
}

/// A sleep with something of the chip left to send, a frame in the radio's queue or (on the S3) a
/// running RGB panel, is not stepped through: esp32sim keeps those running, and a long step would
/// bring what they send to the peer only at its end. It is a sleep all the same.
fn a_deep_sleep_with_something_left_to_send_is_not_stepped<M: SleepyChip>() {
    let second = M::PROFILE.cpu_hz;
    let ms = second / 1000;
    let mut sending = sleepy::<M>(Some((150_000, M::TIMER)));
    assert!(sending.sleeps_through());
    sending.queue_frame();
    assert!(!sending.sleeps_through());
    assert_eq!(
        sending.deep_sleep(),
        Some(vec![crate::protocol::Wake::Timer])
    );
    sending.sleep_until(second);
    assert_eq!(Guest::cycles(&sending), ms);

    let mut showing = sleepy::<M>(Some((150_000, M::TIMER)));
    if showing.start_display() {
        assert!(!showing.sleeps_through());
        showing.sleep_until(second);
        assert_eq!(Guest::cycles(&showing), ms);
    }

    // a virtual station that has joined acts on its own time: it leaves at beacon loss
    let mut joined = sleepy::<M>(Some((150_000, M::TIMER)));
    joined.attach_station(Some(esp_soc::wifi::sta::StaLink::Joined));
    assert!(!joined.sleeps_through());
    joined.sleep_until(second);
    assert_eq!(Guest::cycles(&joined), ms);
    // one still listening for a beacon changes nothing until one comes
    let mut listening = sleepy::<M>(Some((150_000, M::TIMER)));
    listening.attach_station(None);
    assert!(listening.sleeps_through());
}

macro_rules! deep_sleep_tests {
    ($module:ident, $machine:ty) => {
        mod $module {
            #[test]
            fn a_skipped_sleep_wakes_at_the_tick_of_its_alarm() {
                super::a_skipped_sleep_wakes_at_the_tick_of_its_alarm::<$machine>();
            }
            #[test]
            fn only_a_deep_sleep_is_skipped() {
                super::only_a_deep_sleep_is_skipped::<$machine>();
            }
            #[test]
            fn a_deep_sleep_with_something_left_to_send_is_not_stepped() {
                super::a_deep_sleep_with_something_left_to_send_is_not_stepped::<$machine>();
            }
            #[test]
            fn a_deep_sleep_says_what_it_armed_until_its_wake_s_reset() {
                super::a_deep_sleep_says_what_it_armed_until_its_wake_s_reset::<$machine>();
            }
        }
    };
}
deep_sleep_tests!(deep_sleep_on_the_s3, ::esp32s3::Machine);
deep_sleep_tests!(deep_sleep_on_the_c3, ::esp32c3::Machine);
deep_sleep_tests!(deep_sleep_on_the_c6, ::esp32c6::Machine);

/// A core that waits for an interrupt adds nothing to `Guest::instructions`, whatever esp32sim
/// does with the cycles it skips: its RISC-V cores add them to `insn_count`, its Xtensa cores do
/// not. The program is one wait and a jump back to it, and nothing raises an interrupt.
macro_rules! waiting_test {
    ($name:ident, $machine:ty, $m:ident => $machine_ref:expr, $entry:expr, $program:expr) => {
        #[test]
        fn $name() {
            let mut $m = <$machine as Target>::new(4 << 20);
            $machine_ref.bus.load_bytes($entry, &$program).unwrap();
            $machine_ref.cores[0].pc = $entry;
            let ms = <$machine as Target>::PROFILE.cpu_hz / 1000;
            assert!(matches!(Guest::run_until(&mut $m, ms), Stop::Halted));
            assert!($machine_ref.cores[0].waiting);
            assert!(Guest::cycles(&$m) >= ms);
            assert_eq!(Guest::instructions(&$m), 1);
        }
    };
}
/// `waiti 0`, `j .-3`
const XTENSA_WAIT: [u8; 6] = [0x00, 0x70, 0x00, 0x46, 0xfe, 0xff];
/// `wfi`, `j .-4`
const RISCV_WAIT: [u8; 8] = [0x73, 0x00, 0x50, 0x10, 0x6f, 0xf0, 0xdf, 0xff];
waiting_test!(
    waiting_on_the_esp32_runs_no_instructions,
    ::esp32::Machine,
    m => m,
    0x4008_0000,
    XTENSA_WAIT
);
waiting_test!(
    waiting_on_the_s3_runs_no_instructions,
    ::esp32s3::Machine,
    m => m,
    0x4038_0000,
    XTENSA_WAIT
);
waiting_test!(
    waiting_on_the_c3_runs_no_instructions,
    ::esp32c3::Machine,
    m => m,
    0x4038_0000,
    RISCV_WAIT
);
waiting_test!(
    waiting_on_the_c6_runs_no_instructions,
    ::esp32c6::Machine,
    m => m,
    0x4080_0000,
    RISCV_WAIT
);
waiting_test!(
    waiting_on_the_p4_runs_no_instructions,
    esp32p4::P4<::esp32p4::RevGe3>,
    m => m,
    ::esp32p4::bus::L2MEM_LOW,
    RISCV_WAIT
);
waiting_test!(
    waiting_on_the_s31_runs_no_instructions,
    esp32s31::S31,
    m => m.m,
    ::esp32s31::bus::SRAM_BASE,
    RISCV_WAIT
);

/// On a host esp32sim has a backend for, a busy loop is compiled to native code on every chip, and
/// the end line's `blocks compiled` counts it. On x86-64 the RISC-V chips have theirs from
/// mikroverk/esp32sim#543 on; a pin or a build without it would only run slower, and say nothing.
#[cfg(all(
    any(target_arch = "aarch64", target_arch = "x86_64"),
    any(target_os = "linux", target_os = "macos")
))]
mod native_code {
    use super::*;

    macro_rules! native_code_test {
        ($name:ident, $machine:ty, $m:ident => $machine_ref:expr, $entry:expr, $program:expr) => {
            #[test]
            fn $name() {
                let mut $m = <$machine as Target>::new(4 << 20);
                $machine_ref.bus.load_bytes($entry, &$program).unwrap();
                $machine_ref.cores[0].pc = $entry;
                assert_eq!(crate::compiled(&$machine_ref), 0);
                let ms = <$machine as Target>::PROFILE.cpu_hz / 1000;
                assert!(matches!(Guest::run_until(&mut $m, ms), Stop::Halted));
                assert!(crate::compiled(&$machine_ref) > 0);
            }
        };
    }

    /// `j .`
    const XTENSA_BUSY: [u8; 3] = [0x06, 0xff, 0xff];
    /// `j .`
    const RISCV_BUSY: [u8; 4] = [0x6f, 0x00, 0x00, 0x00];

    native_code_test!(on_the_esp32, ::esp32::Machine, m => m, 0x4008_0000, XTENSA_BUSY);
    native_code_test!(on_the_s3, ::esp32s3::Machine, m => m, 0x4038_0000, XTENSA_BUSY);
    native_code_test!(on_the_c3, ::esp32c3::Machine, m => m, 0x4038_0000, RISCV_BUSY);
    native_code_test!(on_the_c6, ::esp32c6::Machine, m => m, 0x4080_0000, RISCV_BUSY);
    native_code_test!(
        on_the_p4,
        esp32p4::P4<::esp32p4::RevGe3>,
        m => m,
        ::esp32p4::bus::L2MEM_LOW,
        RISCV_BUSY
    );
    native_code_test!(on_the_s31, esp32s31::S31, m => m.m, ::esp32s31::bus::SRAM_BASE, RISCV_BUSY);
}

/// An observer of rounds, which holds esp32sim's idle steps at `Soc::IDLE_CHUNK`: the same run
/// without the skip.
struct EveryRound;
impl<S: Soc> esp_soc::Observer<S> for EveryRound {
    fn name(&self) -> &'static str {
        "every round"
    }
    fn wants(&self) -> esp_soc::Wants {
        esp_soc::Wants::ROUND
    }
}

/// Under the harness's board, its card slot and an I2C device on it too, a sleeping C3 or C6 goes
/// to its next deadline in one step (mikroverk/esp32sim#526), and what the run loop hands the chip
/// between two slices comes at the cycle it comes at in steps of 64: a level of GPIO 5, and the
/// receive timeout of a byte on UART1. The guest is one `wfi` in a loop, whose handler stores the
/// cycle of each interrupt. `$uart` are the writes that set UART1 to 9600 baud with its timeout, of
/// 10 bits, in RXFIFO_TOUT.
macro_rules! idle_skip_test {
    ($name:ident, $machine:ty, $ram:expr, $data:expr, $map:ident, $src:ident, $uart1:expr, $gpio:expr, $uart:expr) => {
        #[test]
        fn $name() {
            const LINE: u32 = 3;
            const LOG: u32 = $data + 0x1000;
            const TOUT: u32 = 1 << 8;
            const CHUNK: u64 = <<$machine as Target>::Soc as Soc>::IDLE_CHUNK;
            let ms = <$machine as Target>::PROFILE.cpu_hz / 1000;
            let edge = 5 * ms + 17;
            let byte = 12 * ms + 1;
            let run = |skips: bool| -> Vec<u64> {
                let mut m = <$machine as Target>::new(4 << 20);
                let shared = crate::socket_board::Shared::default();
                let device = i2c::Device::new(
                    &i2c::Spec {
                        sda: 8,
                        scl: 9,
                        address: 0x50,
                        pointer: 1,
                        contents: None,
                    },
                    &[],
                );
                let devices = i2c::Devices {
                    devices: vec![device.unwrap()],
                    now: 0,
                };
                let board = SocketBoard::new(shared.clone(), Some(empty_slot()))
                    .with_i2c(Rc::new(RefCell::new(devices)), 1);
                Target::install_board(&mut m, Some(Box::new(board)));
                let mut load = |at: u32, words: &[u32]| {
                    let bytes: Vec<u8> = words.iter().flat_map(|w| w.to_le_bytes()).collect();
                    m.bus.load_bytes(at, &bytes).unwrap();
                };
                load($ram, &[0x1050_0073, 0xffdf_f06f]); // wfi; j .-4
                // csrr t0, mpccr; sw t0, 0(a3); addi a3, a3, 4; sw a2, 0(a1); lw t0, 0(a6);
                // sw a4, 0(a5); mret
                let handler = [
                    0x7e20_22f3,
                    0x0056_a023,
                    0x0046_8693,
                    0x00c5_a023,
                    0x0008_2283,
                    0x00e7_a023,
                    0x3020_0073,
                ];
                load($ram + 0x100, &handler);
                let core = &mut m.cores[0];
                (core.pc, core.mtvec, core.mstatus) = ($ram, $ram + 0x100, core.mstatus | 8);
                // GPIO_STATUS_W1TC, UART1's FIFO and its INT_CLR
                (core.x[11], core.x[12]) = ($gpio + 0x4c, 1 << 5);
                (core.x[15], core.x[14], core.x[16]) = ($uart1 + 0x10, TOUT, $uart1);
                core.x[13] = LOG;
                m.bus.periph.$map.map[$src::GPIO] = LINE;
                m.bus.periph.$map.map[$src::UART1] = LINE;
                let lines = &mut m.bus.periph.intc.lines;
                (lines.enable, lines.pri[LINE as usize]) = (1 << LINE, 1);
                // GPIO_PIN5: any edge, its interrupt on
                m.bus
                    .write32($gpio + 0x74 + 4 * 5, 3 << 7 | 1 << 13)
                    .unwrap();
                for (at, value) in $uart {
                    m.bus.write32(at, value).unwrap();
                }
                m.bus.write32($uart1 + 0x0c, TOUT).unwrap(); // INT_ENA
                if !skips {
                    m.add_observer(Box::new(EveryRound));
                }
                assert_eq!(m.idle_chunk() > CHUNK, skips, "{} cycles", m.idle_chunk());
                assert!(matches!(Guest::run_until(&mut m, edge), Stop::Halted));
                shared.borrow_mut().drive(edge, 5, false);
                Guest::take_gpio_inputs(&mut m);
                assert!(matches!(Guest::run_until(&mut m, byte), Stop::Halted));
                Guest::uart_receive(&mut m, 1, b'x');
                assert_eq!(m.idle_chunk() > CHUNK, skips, "with a byte in the FIFO");
                assert!(matches!(Guest::run_until(&mut m, 30 * ms), Stop::Halted));
                assert_eq!(Guest::cycles(&m), 30 * ms);
                (LOG..m.cores[0].x[13])
                    .step_by(4)
                    .map(|at| m.bus.read32(at).unwrap().into())
                    .collect()
            };
            let woke = run(true);
            assert_eq!(woke, run(false), "the skip moved something the guest sees");
            assert_eq!(woke.len(), 2, "{woke:?}");
            assert!((edge..edge + 64).contains(&woke[0]), "{woke:?}");
            let timeout = byte + 10 * 1000 * ms / 9600;
            assert!((timeout - 64..timeout + 64).contains(&woke[1]), "{woke:?}");
        }
    };
}
mod idle_skip {
    use super::*;
    use crate::socket_board::SocketBoard;
    use crate::{i2c, sd_card};
    use ::esp32c3::periph::src as c3;
    use ::esp32c6::periph::src as c6;
    use std::cell::RefCell;
    use std::rc::Rc;

    fn empty_slot() -> sd_card::Shared {
        Rc::new(RefCell::new(sd_card::Slot::new(sd_card::Wiring {
            sclk: 6,
            mosi: 7,
            miso: 2,
            cs: 10,
        })))
    }

    idle_skip_test!(
        an_idle_c3_skips_under_the_harness_s_board_and_its_inputs_keep_their_cycles,
        ::esp32c3::Machine,
        0x4038_0000,
        0x3fc9_0000,
        intc,
        c3,
        0x6001_0000,
        0x6000_4000,
        [
            (0x6001_0078, 3 << 20 | 1 << 12),
            (0x6001_0014, 2083 | 5 << 20),
            (0x6001_0024, 1 << 21 | 120),
        ]
    );
    idle_skip_test!(
        an_idle_c6_skips_under_the_harness_s_board_and_its_inputs_keep_their_cycles,
        ::esp32c6::Machine,
        0x4080_0000,
        0x4081_0000,
        intmtx,
        c6,
        0x6000_1000,
        0x6009_1000,
        [
            (0x6009_6010, 3 << 20 | 1 << 12),
            (0x6000_1014, 2083 | 5 << 20),
            (0x6000_1024, 120),
            (0x6000_1064, 10 << 2 | 1),
        ]
    );

    /// The board of a run without a peer has no UART pins, so it needs no deadline to let them skip.
    #[test]
    fn the_card_s_board_lets_them_skip_too() {
        fn skips<T: Target>() {
            let mut m = T::new(4 << 20);
            let board = sd_card::CardBoard(empty_slot());
            m.install_board(Some(Box::new(board)));
            assert!(m.machine_ref().idle_chunk() > <T::Soc as Soc>::IDLE_CHUNK);
        }
        skips::<::esp32c3::Machine>();
        skips::<::esp32c6::Machine>();
    }
}

/// The harness's board on each chip with a card slot, on esp32sim's own bus: the card's clock is the
/// cycle of the bus's last tick, whether the guest sleeps or runs, so a rule's report is stamped with
/// the cycle its operation starts at and a delay ends at its time. The guest has no I2C and reads no
/// GPIO, which is all that makes the C3's bus call `BoardModel::advance_to`.
macro_rules! card_clock_test {
    ($name:ident, $machine:ty, $entry:expr, $asleep:expr, $busy:expr) => {
        #[test]
        fn $name() {
            let ms = <$machine as Target>::PROFILE.cpu_hz / 1000;
            for program in [&$asleep[..], &$busy[..]] {
                let mut m = <$machine as Target>::new(4 << 20);
                let shared = Shared::default();
                let slot = slot_with_a_card();
                let board = SocketBoard::new(shared.clone(), Some(slot.clone()));
                Target::install_board(&mut m, Some(Box::new(board)));
                m.bus.load_bytes($entry, program).unwrap();
                m.cores[0].pc = $entry;
                command(&mut *m.bus.board, 0, 0);
                command(&mut *m.bus.board, 8, 0x1aa);
                for _ in 0..2 {
                    command(&mut *m.bus.board, 55, 0);
                    command(&mut *m.bus.board, 41, 1 << 30);
                }
                let delay = 2_000_000;
                slot.borrow_mut().install(sd_card::Fault {
                    id: 1,
                    op: sd_card::Op::Read,
                    action: sd_card::Action::Delay(delay),
                    power_loss: None,
                    blocks: None,
                    count: None,
                });
                assert!(matches!(Guest::run_until(&mut m, 3 * ms), Stop::Halted));
                let started = Guest::cycles(&m);
                assert!(started >= 3 * ms);
                command(&mut *m.bus.board, 17, 3);
                let stamped: Vec<_> = shared.borrow().log.iter().map(Recorded::cycle).collect();
                assert_eq!(stamped, [started]);
                let ends = started + crate::protocol::cycles(delay);
                assert!(matches!(
                    Guest::run_until(&mut m, ends - ms / 10),
                    Stop::Halted
                ));
                assert_eq!(clock_out(&mut *m.bus.board, &[0xff; 4]), [0xff; 4]);
                assert!(matches!(Guest::run_until(&mut m, ends), Stop::Halted));
                assert_eq!(
                    clock_out(&mut *m.bus.board, &[0xff; 4]),
                    [0xff, 0xfe, 0, 0],
                    "the start token and the block"
                );
            }
        }
    };
}
mod card_clock {
    use super::*;
    use crate::sd_card;
    use crate::socket_board::{Recorded, Shared, SocketBoard};
    use esp_soc::board::{BoardModel, SpiPins};
    use std::cell::RefCell;
    use std::rc::Rc;

    const WIRING: sd_card::Wiring = sd_card::Wiring {
        sclk: 5,
        mosi: 4,
        miso: 6,
        cs: 1,
    };
    /// `j .`
    const XTENSA_BUSY: [u8; 3] = [0x06, 0xff, 0xff];
    const RISCV_BUSY: [u8; 4] = [0x6f, 0x00, 0x00, 0x00];

    fn slot_with_a_card() -> sd_card::Shared {
        let mut slot = sd_card::Slot::new(WIRING);
        let store = esp_periph::sdmmc::MemStore(vec![0; sd_card::UNIT as usize]);
        slot.insert("card", Box::new(store)).unwrap();
        Rc::new(RefCell::new(slot))
    }

    fn clock_out(board: &mut dyn BoardModel, tx: &[u8]) -> Vec<u8> {
        let pins = SpiPins {
            sclk: 1 << WIRING.sclk,
            mosi: 1 << WIRING.mosi,
            miso: Some(WIRING.miso),
            cs: 1 << WIRING.cs,
        };
        board.spi_transfer_pins(2, pins, tx, tx.len())
    }

    /// A command, and the eight bytes after it, which are any answer but a data block.
    fn command(board: &mut dyn BoardModel, index: u8, arg: u32) {
        let mut tx = vec![0x40 | index];
        tx.extend(arg.to_be_bytes());
        tx.push(sd_card::crc7(&tx) << 1 | 1);
        tx.resize(6 + 8, 0xff);
        clock_out(board, &tx);
    }

    card_clock_test!(
        the_card_s_clock_is_the_bus_s_on_the_esp32,
        ::esp32::Machine,
        0x4008_0000,
        XTENSA_WAIT,
        XTENSA_BUSY
    );
    card_clock_test!(
        the_card_s_clock_is_the_bus_s_on_the_s3,
        ::esp32s3::Machine,
        0x4038_0000,
        XTENSA_WAIT,
        XTENSA_BUSY
    );
    card_clock_test!(
        the_card_s_clock_is_the_bus_s_on_the_c3,
        ::esp32c3::Machine,
        0x4038_0000,
        RISCV_WAIT,
        RISCV_BUSY
    );
    card_clock_test!(
        the_card_s_clock_is_the_bus_s_on_the_c6,
        ::esp32c6::Machine,
        0x4080_0000,
        RISCV_WAIT,
        RISCV_BUSY
    );
}

/// An open-drain output that is HIGH drives nothing (mikroverk/esp32sim#540): the guest reads its
/// pad's pull, or the level the peer drives. The harness's board is still told what the GPIO
/// registers say, output enabled and latch 1, so `gpio_out` is what it was. `$pad` is GPIO 5's IO_MUX
/// register, `$pin` its GPIO_PIN5.
macro_rules! open_drain_test {
    ($name:ident, $machine:ty, $gpio:expr, $pin:expr, $pad:expr) => {
        #[test]
        fn $name() {
            use crate::socket_board::{Recorded, Shared, SocketBoard};
            const PIN: u64 = 1 << 5;
            const PULL_DOWN: u32 = 1 << 7;
            const PULL_UP: u32 = 1 << 8;
            let mut m = <$machine as Target>::new(4 << 20);
            let shared = Shared::default();
            shared.borrow_mut().watch = PIN;
            Target::install_board(
                &mut m,
                Some(Box::new(SocketBoard::new(shared.clone(), None))),
            );
            let pad = m.bus.read32($pad).unwrap() & !(PULL_UP | PULL_DOWN);
            m.bus.write32($pad, pad | PULL_DOWN).unwrap();
            m.bus.write32($pin, 1 << 2).unwrap(); // PAD_DRIVER: open drain
            m.bus.write32($gpio + 0x08, 1 << 5).unwrap(); // OUT_W1TS
            m.bus.write32($gpio + 0x24, 1 << 5).unwrap(); // ENABLE_W1TS
            let reads = |m: &mut $machine| m.bus.read32($gpio + 0x3c).unwrap() & 1 << 5 != 0;
            assert!(!reads(&mut m), "released to its pull-down");
            m.bus.write32($pad, pad | PULL_UP).unwrap();
            assert!(reads(&mut m), "released to its pull-up");
            shared.borrow_mut().drive(0, 5, false);
            Guest::take_gpio_inputs(&mut m);
            assert!(!reads(&mut m), "pulled low by the peer");
            shared.borrow_mut().release(5);
            Guest::take_gpio_inputs(&mut m);
            assert!(reads(&mut m), "released by the peer");
            m.bus.write32($gpio + 0x0c, 1 << 5).unwrap(); // OUT_W1TC
            assert!(!reads(&mut m), "driven low against the pull-up");
            let told: Vec<_> = (shared.borrow().log.iter())
                .filter_map(|r| match r {
                    Recorded::Gpio {
                        changes,
                        enabled,
                        output,
                        ..
                    } => Some((changes.clone(), *enabled, *output)),
                    _ => None,
                })
                .collect();
            assert_eq!(told.last(), Some(&(vec![(5, false)], PIN, 0)), "{told:?}");
            assert!(told.contains(&(vec![(5, true)], PIN, PIN)), "{told:?}");
        }
    };
}
/// The classic chip resolves its pads itself (`ClassicGpio::driven`), without PAD_DRIVER, and
/// mikroverk/esp32sim#540 did not change that: an open-drain output that is HIGH reads HIGH
/// whatever its pull or the peer says. When this fails, esp32sim has gained it: the chip joins the
/// three below, and docs/protocol.md 5.4 changes.
#[test]
fn the_classic_chip_still_reads_an_open_drain_high_as_driven() {
    use crate::socket_board::{Shared, SocketBoard};
    let mut m = <::esp32::Machine as Target>::new(4 << 20);
    let shared = Shared::default();
    Target::install_board(
        &mut m,
        Some(Box::new(SocketBoard::new(shared.clone(), None))),
    );
    let (gpio, pad) = (0x3ff4_4000, 0x3ff4_906c); // IO_MUX_GPIO5
    let reads = |m: &mut ::esp32::Machine| m.bus.read32(gpio + 0x3c).unwrap() & 1 << 5 != 0;
    // MCU_SEL GPIO, FUN_IE, FUN_WPD
    m.bus.write32(pad, 2 << 12 | 1 << 9 | 1 << 7).unwrap();
    assert!(!reads(&mut m), "an input, pulled down");
    m.bus.write32(gpio + 0x88 + 4 * 5, 1 << 2).unwrap(); // GPIO_PIN5: PAD_DRIVER
    m.bus.write32(gpio + 0x08, 1 << 5).unwrap(); // OUT_W1TS
    m.bus.write32(gpio + 0x24, 1 << 5).unwrap(); // ENABLE_W1TS
    assert!(reads(&mut m), "its pull-down");
    shared.borrow_mut().drive(0, 5, false);
    Guest::take_gpio_inputs(&mut m);
    assert!(reads(&mut m), "a peer that drives it low");
}
open_drain_test!(
    an_open_drain_high_reads_its_pad_on_the_s3,
    ::esp32s3::Machine,
    0x6000_4000,
    0x6000_4074 + 4 * 5,
    0x6000_9004 + 4 * 5
);
open_drain_test!(
    an_open_drain_high_reads_its_pad_on_the_c3,
    ::esp32c3::Machine,
    0x6000_4000,
    0x6000_4074 + 4 * 5,
    0x6000_9004 + 4 * 5
);
open_drain_test!(
    an_open_drain_high_reads_its_pad_on_the_c6,
    ::esp32c6::Machine,
    0x6009_1000,
    0x6009_1074 + 4 * 5,
    0x6009_0004 + 4 * 5
);

/// On the emulator: a watched GPIO the guest sets in the middle of what would be a slice of a
/// millisecond ends `run` within `STOP_WITHIN` of its cycle, on the chips that tell the board of every
/// GPIO change as it happens (the classic ESP32, the S3, the C3 and the C6), and the guest runs on as
/// in a run nothing stopped: the same records at the same cycles, the same instructions. The program counts down, writes GPIO_OUT_W1TS at `$gpio` + `$out`
/// from the registers the test sets, and waits.
macro_rules! event_stop_test {
    ($name:ident, $machine:ty, $entry:expr, $program:expr, ($gpio:expr, $enable:expr, $out:expr), $slowest:expr, $core:ident => $regs:expr) => {
        #[test]
        fn $name() {
            use crate::event_stop::{EventStop, STOP_WITHIN};
            use crate::socket_board::{Shared, SocketBoard};
            let ms = <$machine as Target>::PROFILE.cpu_hz / 1000;
            let run = |armed: bool| {
                let mut m = <$machine as Target>::new(4 << 20);
                assert!(m.quantum * $slowest <= STOP_WITHIN);
                let shared = Shared::default();
                shared.borrow_mut().watch = 1 << 5;
                let events = EventStop::new(Guest::stop_request(&m).expect("a request"));
                shared.borrow_mut().events = events.clone();
                let board = Box::new(SocketBoard::new(shared.clone(), None));
                Target::install_board(&mut m, Some(board));
                m.bus.write32($gpio + $enable, 1 << 5).unwrap();
                shared.borrow_mut().log.clear();
                m.bus.load_bytes($entry, &$program).unwrap();
                m.cores[0].pc = $entry;
                {
                    let $core = &mut m.cores[0];
                    let set: &mut dyn FnMut(u8, u32) = &mut $regs;
                    for (register, value) in [(2, $gpio + $out), (3, 1 << 5), (4, 3_000)] {
                        set(register, value);
                    }
                }
                let mut stops = Vec::new();
                events.arm(armed);
                loop {
                    match Guest::run_until(&mut m, ms) {
                        Stop::Requested => stops.push(Guest::cycles(&m)),
                        Stop::Halted => break,
                        stop => panic!("{stop:?}"),
                    }
                }
                let log = std::mem::take(&mut shared.borrow_mut().log);
                (stops, (log, Guest::instructions(&m), Guest::cycles(&m)))
            };
            let (stops, guest) = run(true);
            let (none, unstopped) = run(false);
            assert!(none.is_empty(), "{none:?}");
            assert_eq!(guest, unstopped);
            let [event] = &guest.0[..] else {
                panic!("{:?}", guest.0)
            };
            let at = event.cycle();
            assert!(at > 3_000 && at < ms / 2, "mid slice, at {at} of {ms}");
            assert_eq!(stops.len(), 1);
            assert!(
                (at..=at + STOP_WITHIN).contains(&stops[0]),
                "{at}: {stops:?}"
            );
        }
    };
}
/// `1: addi a4, a4, -1; bnez a4, 1b; s32i a3, a2, 0; memw; 2: waiti 0; j 2b`
const XTENSA_SET: [u8; 18] = [
    0x42, 0xc4, 0xff, 0x56, 0x94, 0xff, 0x32, 0x62, 0x00, 0xc0, 0x20, 0x00, 0x00, 0x70, 0x00, 0x46,
    0xfe, 0xff,
];
/// `1: addi x4, x4, -1; bnez x4, 1b; sw x3, 0(x2); 2: wfi; j 2b`
const RISCV_SET: [u8; 20] = [
    0x13, 0x02, 0xf2, 0xff, 0xe3, 0x1e, 0x02, 0xfe, 0x23, 0x20, 0x31, 0x00, 0x73, 0x00, 0x50, 0x10,
    0x6f, 0xf0, 0xdf, 0xff,
];
event_stop_test!(
    a_watched_gpio_ends_the_run_on_the_esp32,
    ::esp32::Machine,
    0x4008_0000,
    XTENSA_SET,
    (0x3ff4_4000u32, 0x24, 0x08),
    6, // bus cycles a CPU cycle, from the XTAL
    core => |r, v| core.set_ar(r, v)
);
event_stop_test!(
    a_watched_gpio_ends_the_run_on_the_s3,
    ::esp32s3::Machine,
    0x4038_0000,
    XTENSA_SET,
    (0x6000_4000u32, 0x24, 0x08),
    1,
    core => |r, v| core.set_ar(r, v)
);
event_stop_test!(
    a_watched_gpio_ends_the_run_on_the_c3,
    ::esp32c3::Machine,
    0x4038_0000,
    RISCV_SET,
    (0x6000_4000u32, 0x24, 0x08),
    1,
    core => |r, v| core.x[r as usize] = v
);
event_stop_test!(
    a_watched_gpio_ends_the_run_on_the_c6,
    ::esp32c6::Machine,
    0x4080_0000,
    RISCV_SET,
    (0x6009_1000u32, 0x24, 0x08),
    1,
    core => |r, v| core.x[r as usize] = v
);

/// The classic chip's lone busy core runs over many scheduling rounds in one go and closes them in one
/// step (`Machine::vq_max`, mikroverk/esp32sim#542). What the runner relies on between two slices
/// stays as in single rounds, `vq_max` 1.
mod long_runs {
    use super::*;
    use crate::event_stop::{EventStop, STOP_WITHIN};
    use crate::socket_board::{Shared, SocketBoard};

    const ENTRY: u32 = 0x4008_0000;
    const MS: u64 = ::esp32::periph::CPU_HZ / 1000;

    /// The harness's board on a chip whose core 0 runs `program`, core 1 held in reset as a boot
    /// leaves it, at the 40 MHz of the XTAL.
    fn busy(rounds: u64, program: &[u8]) -> (::esp32::Machine, Shared) {
        let mut m = <::esp32::Machine as Target>::new(4 << 20);
        m.vq_max = rounds;
        let shared = Shared::default();
        let board = SocketBoard::new(shared.clone(), None);
        Target::install_board(&mut m, Some(Box::new(board)));
        m.bus.load_bytes(ENTRY, program).unwrap();
        m.cores[0].pc = ENTRY;
        (m, shared)
    }

    /// A watched GPIO set in the middle of a long run: the core stops in front of the register, so the
    /// write is made in a round of its own, and `run` returns at that round's end, within
    /// `STOP_WITHIN` of the event and not at the end of up to 1024 rounds.
    #[test]
    fn a_board_event_ends_one_within_a_round_on_the_esp32() {
        const GPIO: u32 = 0x3ff4_4000;
        let run = |rounds: u64| {
            let (mut m, shared) = busy(rounds, &XTENSA_SET);
            shared.borrow_mut().watch = 1 << 5;
            m.bus.write32(GPIO + 0x24, 1 << 5).unwrap(); // GPIO_ENABLE_W1TS
            shared.borrow_mut().log.clear();
            let events = EventStop::new(Guest::stop_request(&m).expect("a request"));
            shared.borrow_mut().events = events.clone();
            for (register, value) in [(2, GPIO + 0x08), (3, 1 << 5), (4, 3_000)] {
                m.cores[0].set_ar(register, value);
            }
            events.arm(true);
            assert!(matches!(Guest::run_until(&mut m, MS), Stop::Requested));
            let [quanta, at_a_register] = [1, 2].map(|i| m.vq_stats[i]);
            if rounds > 1 {
                assert!(quanta > 50, "{quanta} rounds in long runs");
                assert!(at_a_register > 0, "none stopped at a register");
            } else {
                assert_eq!(quanta, 0);
            }
            let log = std::mem::take(&mut shared.borrow_mut().log);
            (log, Guest::cycles(&m), Guest::instructions(&m))
        };
        let single = run(1);
        assert_eq!(run(1024), single);
        let (log, stopped, _) = single;
        let [event] = &log[..] else { panic!("{log:?}") };
        let at = event.cycle();
        assert!(at < MS / 2, "mid slice, at {at} of {MS}");
        assert!(
            (at..=at + STOP_WITHIN).contains(&stopped),
            "{at}: {stopped}"
        );
    }

    /// The receive timeout of a byte the run loop put in UART1's FIFO between two slices, at 9600 baud
    /// with ESP-IDF's threshold, 13 units of 8 bit times: a long run ends where it is due, so its
    /// interrupt takes the busy core at the cycle it does in single rounds.
    #[test]
    fn a_byte_s_receive_timeout_interrupts_one_when_it_is_due_on_the_esp32() {
        const UART1: u32 = 0x3ff5_0000;
        const VECTORS: u32 = ENTRY + 0x1000;
        const SPIN: [u8; 3] = [0x06, 0xff, 0xff]; // j .
        let byte = 5 * MS;
        let run = |rounds: u64| {
            let (mut m, _) = busy(rounds, &SPIN);
            for (at, value) in [
                (UART1 + 0x14, 8333 | 5 << 20),
                (UART1 + 0x20, 1 << 27),
                (UART1 + 0x24, 1 << 31 | 13 << 24 | 120),
                (UART1 + 0x0c, 1 << 8),    // INT_ENA: RXFIFO_TOUT
                (0x3ff0_0104 + 4 * 35, 1), // DPORT_PRO_UART1_INTR_MAP: CPU interrupt 1
            ] {
                m.bus.write32(at, value).unwrap();
            }
            // the level-1 vectors: rsr a2, ccount; j .
            for vector in [0x300, 0x340] {
                let handler = [&[0x20, 0xea, 0x03][..], &SPIN].concat();
                m.bus.load_bytes(VECTORS + vector, &handler).unwrap();
            }
            let core = &mut m.cores[0];
            (core.vecbase, core.ps, core.intenable) = (VECTORS, 0, 1 << 1);
            core.set_ar(2, 0);
            assert!(matches!(Guest::run_until(&mut m, byte), Stop::Halted));
            Guest::uart_receive(&mut m, 1, b'x');
            for slice in 6..=30 {
                assert!(matches!(Guest::run_until(&mut m, slice * MS), Stop::Halted));
            }
            assert_eq!(m.vq_stats[1] > 1000, rounds > 1, "{:?}", m.vq_stats);
            // CCOUNT at 40 MHz, on the bus's 240 MHz
            (u64::from(m.cores[0].get_ar(2)) * 6, Guest::instructions(&m))
        };
        let single = run(1);
        assert_eq!(run(1024), single);
        let due = byte + 104 * 1000 * MS / 9600;
        assert!(
            (due - 6..=due + 2 * STOP_WITHIN).contains(&single.0),
            "interrupted at {}, due at {due}",
            single.0
        );
    }
}

/// esp32sim's P4 tells the board no output enabled at the level the pad already had: the board hears
/// of it once `run` has returned, at the end of the slice, so no callback can end `run` there and
/// `latency` bounds the slices (`Session::stopped_by_events`).
#[test]
fn the_p4_tells_the_board_of_an_output_enabled_at_its_level_after_the_run() {
    use crate::socket_board::{Recorded, Shared, SocketBoard};
    type P4 = esp32p4::P4<::esp32p4::RevGe3>;
    let mut m = <P4 as Target>::new(4 << 20);
    assert!(Guest::stop_request(&m).is_none());
    let shared = Shared::default();
    shared.borrow_mut().watch = 1 << 5;
    let board = Box::new(SocketBoard::new(shared.clone(), None));
    Target::install_board(&mut m, Some(board));
    let entry = ::esp32p4::bus::L2MEM_LOW;
    m.bus.load_bytes(entry, &RISCV_SET).unwrap();
    let core = &mut m.cores[0];
    core.pc = entry;
    (core.x[2], core.x[3], core.x[4]) = (0x500e_0000 + 0x24, 1 << 5, 3_000); // GPIO_ENABLE_W1TS
    let ms = <P4 as Target>::PROFILE.cpu_hz / 1000;
    assert!(matches!(Guest::run_until(&mut m, ms), Stop::Halted));
    let shared = shared.borrow();
    let [
        Recorded::Gpio {
            cycle,
            changes,
            enabled,
            ..
        },
    ] = &shared.log[..]
    else {
        panic!("{:?}", shared.log)
    };
    assert!(changes.is_empty(), "{changes:?}");
    assert_eq!((*cycle, *enabled), (ms, 1 << 5));
}

/// The S31's bus tells the board no GPIO change with its cycle (#229, G7), so nothing can end
/// `run` at one: the board hears of it, at its cycle, when the slice is over. When esp32sim does
/// call it, `Guest::stop_request` can return the request there too.
#[test]
fn the_s31_tells_the_board_of_a_gpio_change_after_the_run() {
    use crate::event_stop::EventStop;
    use crate::socket_board::{Shared, SocketBoard};
    let mut m = <esp32s31::S31 as Target>::new(4 << 20);
    assert!(Guest::stop_request(&m).is_none());
    let shared = Shared::default();
    shared.borrow_mut().watch = 1 << 8;
    let stop = m.m.stop_request();
    let events = EventStop::new(stop.clone());
    shared.borrow_mut().events = events.clone();
    let board = Box::new(SocketBoard::new(shared.clone(), None));
    Target::install_board(&mut m, Some(board));
    let (gpio, io_mux) = (0x2058_3000, 0x2058_2000);
    m.m.bus.write32(io_mux + 4 * 8, 0x1200).unwrap(); // GPIO 8: the GPIO function
    m.m.bus.write32(gpio + 0x38, 1 << 8).unwrap(); // GPIO_ENABLE_W1TS
    let entry = ::esp32s31::bus::SRAM_BASE;
    m.m.bus.load_bytes(entry, &RISCV_SET).unwrap();
    let core = &mut m.m.cores[0];
    core.pc = entry;
    (core.x[2], core.x[3], core.x[4]) = (gpio + 0x08, 1 << 8, 3_000); // GPIO_OUT_W1TS
    events.arm(true);
    let ms = esp32s31::PROFILE.cpu_hz / 1000;
    assert!(matches!(Guest::run_until(&mut m, ms), Stop::Halted));
    assert_eq!(Guest::cycles(&m), ms);
    // the board did ask for the stop, but only once `run` was over
    assert!(stop.is_requested());
    let set = |r: &crate::socket_board::Recorded| matches!(r, crate::socket_board::Recorded::Gpio { changes, .. } if changes[..] == [(8, true)]);
    let shared = shared.borrow();
    let at = shared
        .log
        .iter()
        .find(|r| set(r))
        .expect("the level")
        .cycle();
    assert!(at > 3_000 && at < ms / 2, "at {at} of {ms}");
}

/// `Guest::stall_until` on each chip with an SD card slot, its first core running code: the time
/// passes to the cycle asked for, or to what comes for the guest first, and no instruction runs.
/// `$timer` arms the chip's SYSTIMER, or on the classic chip TIMG0's timer 0, to interrupt the core
/// 1 ms on, at a line of the core that `$line` enables; `$pend` makes an interrupt wait that
/// the core masks for now.
macro_rules! stall_test {
    ($name:ident, $machine:ty, $timer:expr, $pend:expr) => {
        #[test]
        fn $name() {
            let ms = <$machine as Target>::PROFILE.cpu_hz / 1000;
            let new = || {
                let mut m = <$machine as Target>::new(4 << 20);
                m.bus.tick(1000);
                m
            };
            let mut m = new();
            let (from, ran) = (Guest::cycles(&m), Guest::instructions(&m));
            Guest::stall_until(&mut m, from + 3 * ms);
            let to = Guest::cycles(&m);
            // the classic bus ticks in CPU cycles, up to 6 bus cycles each
            assert!((from + 3 * ms..from + 3 * ms + 6).contains(&to), "{to}");
            assert_eq!(Guest::instructions(&m), ran, "no instruction");
            // a cycle that has passed moves nothing, nor does anything once a stop is asked for
            Guest::stall_until(&mut m, from);
            assert_eq!(Guest::cycles(&m), to);
            m.stop_request().request();
            Guest::stall_until(&mut m, to + ms);
            assert_eq!(Guest::cycles(&m), to);
            assert!(m.stop_request().is_requested(), "left for the run loop");

            let timer: fn(&mut $machine) = $timer;
            let mut m = new();
            timer(&mut m);
            let from = Guest::cycles(&m);
            Guest::stall_until(&mut m, from + 3 * ms);
            let at = Guest::cycles(&m) - from;
            assert!((ms - 100..ms + 600).contains(&at), "{at} of {ms}");
            // the interrupt it raised waits for the guest
            Guest::stall_until(&mut m, from + 3 * ms);
            assert_eq!(Guest::cycles(&m) - from, at);

            let pend: fn(&mut $machine) = $pend;
            let mut m = new();
            pend(&mut m);
            assert!(!emu_core::Core::irq_pending(&m.cores[0]), "masked");
            let from = Guest::cycles(&m);
            Guest::stall_until(&mut m, from + 3 * ms);
            assert_eq!(Guest::cycles(&m), from, "an interrupt waits");

            // a core asleep in `waiti` or `wfi` polls nothing
            let mut m = new();
            m.cores[0].waiting = true;
            let from = Guest::cycles(&m);
            Guest::stall_until(&mut m, from + 3 * ms);
            assert_eq!(Guest::cycles(&m), from, "no core runs");
        }
    };
}

/// SYSTIMER's comparator 0 at `base`, one shot 16,000 of its 16 MHz ticks on.
macro_rules! systimer {
    ($m:expr, $base:expr) => {
        for (offset, value) in [(0x00, 1 << 30 | 1 << 24), (0x64, 1)] {
            $m.bus.write32($base + offset, value).unwrap();
        }
        let now = $m.bus.periph.systimer.unit[0] as u32;
        for (offset, value) in [(0x20, now + 16_000), (0x50, 1)] {
            $m.bus.write32($base + offset, value).unwrap();
        }
    };
}
stall_test!(
    a_classic_guest_is_stalled_to_what_comes_first,
    ::esp32::Machine,
    |m| {
        // CCOMPARE0, 1 ms on at the 40 MHz the CPU has from reset, and CCOMPARE1 before it, off
        m.cores[0].intenable = 1 << 6;
        m.cores[0].ccompare[0] = m.cores[0].ccount.wrapping_add(40_000);
        m.cores[0].ccompare[1] = m.cores[0].ccount.wrapping_add(10_000);
    },
    |m| {
        // a software interrupt under PS.INTLEVEL
        m.cores[0].ps = 3;
        m.cores[0].intenable = 1 << 7;
        m.cores[0].interrupt = 1 << 7;
    }
);
stall_test!(
    an_s3_guest_is_stalled_to_what_comes_first,
    ::esp32s3::Machine,
    |m| {
        // INTERRUPT_CORE0: SYSTIMER target 0 to the core's line 1
        let source = ::esp32s3::periph::SRC_SYSTIMER_T0 as u32;
        m.bus.write32(0x600c_2000 + source * 4, 1).unwrap();
        m.cores[0].intenable = 1 << 1;
        systimer!(m, 0x6002_3000);
    },
    |m| {
        m.cores[0].ps = 3;
        m.cores[0].intenable = 1 << 7;
        m.cores[0].interrupt = 1 << 7;
    }
);
stall_test!(
    a_c3_guest_is_stalled_to_what_comes_first,
    ::esp32c3::Machine,
    |m| {
        m.bus.periph.intc.map[::esp32c3::periph::src::SYSTIMER_T0] = 3;
        m.bus.periph.intc.lines.enable = 1 << 3;
        m.bus.periph.intc.lines.pri[3] = 1;
        systimer!(m, 0x6002_3000);
    },
    |m| {
        // a line at the threshold, as in ESP-IDF's critical section
        m.bus.periph.intc.lines.enable = 1 << 3;
        m.bus.periph.intc.lines.pri[3] = 1;
        m.bus.periph.intc.lines.thresh = 4;
        m.bus.periph.intc.lines.edge_pending = 1 << 3;
    }
);
stall_test!(
    a_c6_guest_is_stalled_to_what_comes_first,
    ::esp32c6::Machine,
    |m| {
        m.bus.periph.intmtx.map[::esp32c6::periph::src::SYSTIMER_T0] = 3;
        m.bus.periph.intc.lines.enable = 1 << 3;
        m.bus.periph.intc.lines.pri[3] = 1;
        systimer!(m, 0x6000_a000);
    },
    |m| {
        m.bus.periph.intc.lines.enable = 1 << 3;
        m.bus.periph.intc.lines.pri[3] = 1;
        m.bus.periph.intc.lines.thresh = 4;
        m.bus.periph.intc.lines.edge_pending = 1 << 3;
    }
);

/// An NMI waits whatever INTENABLE has, and the guest takes it before its next instruction.
#[test]
fn an_nmi_ends_the_stall_of_an_xtensa_guest_that_enabled_no_interrupt() {
    fn check<M: Target + Guest>(mut m: M, raise: fn(&mut M)) {
        raise(&mut m);
        let from = Guest::cycles(&m);
        Guest::stall_until(&mut m, from + 100_000);
        assert_eq!(Guest::cycles(&m), from);
    }
    const NMI: u32 = 1 << 14;
    let classic = <::esp32::Machine as Target>::new(4 << 20);
    check(classic, |m| {
        (m.cores[0].interrupt, m.cores[0].intenable) = (NMI, 0);
    });
    let s3 = <::esp32s3::Machine as Target>::new(4 << 20);
    check(s3, |m| {
        (m.cores[0].interrupt, m.cores[0].intenable) = (NMI, 0);
    });
}

/// The S3's bus gathers its ticks. A stall that ends with some left would hand the run loop a
/// SYSTIMER behind the clock, and so an uptime whose zero moved.
#[test]
fn an_s3_stall_ends_with_the_devices_at_the_buss_time() {
    let mut m = <::esp32s3::Machine as Target>::new(4 << 20);
    let from = (Guest::cycles(&m), m.bus.periph.systimer.unit[0]);
    Guest::stall_until(&mut m, from.0 + 15 * 1_000);
    assert_eq!(Guest::cycles(&m), from.0 + 15 * 1_000);
    // 16 MHz on a bus of 240 MHz
    assert_eq!(m.bus.periph.systimer.unit[0] - from.1, 1_000);
}

/// `$start` lets the second core out of reset, its clock on.
macro_rules! second_core_test {
    ($name:ident, $machine:ty, $start:expr) => {
        #[test]
        fn $name() {
            let mut m = <$machine as Target>::new(4 << 20);
            for (address, value) in $start {
                m.bus.write32(address, value).unwrap();
            }
            let from = Guest::cycles(&m);
            Guest::stall_until(&mut m, from + 100_000);
            assert_eq!(Guest::cycles(&m), from, "the other core runs");
            // asleep, it keeps its cycle counter with the clock, and its own timer ends a stall
            m.cores[1].waiting = true;
            let count = m.cores[1].ccount;
            Guest::stall_until(&mut m, from + 60_000);
            let moved = m.cores[1].ccount - count;
            assert_eq!(u64::from(moved), SocBus::cpu_cycles_for_bus(&m.bus, 60_000));
            m.cores[1].intenable = 1 << 6;
            m.cores[1].ccompare[0] = m.cores[1].ccount + 1_000;
            Guest::stall_until(&mut m, from + 120_000);
            assert_eq!(m.cores[1].ccount - count, moved + 1_000);
        }
    };
}
second_core_test!(
    a_classic_guest_whose_other_core_runs_is_not_stalled,
    ::esp32::Machine,
    [(0x3ff0_0030, 1), (0x3ff0_002c, 0)]
);
second_core_test!(
    an_s3_guest_whose_other_core_runs_is_not_stalled,
    ::esp32s3::Machine,
    [(0x600c_0000, 2)]
);

/// `Guest::bus_cycles` follows the classic chip's CPU clock, whose bus counts 240 MHz; the others'
/// have one CPU clock in esp32sim, their bus's.
#[test]
fn the_classic_cpu_clock_scales_the_limit_of_a_stall() {
    let mut m = <::esp32::Machine as Target>::new(4 << 20);
    assert_eq!(Guest::bus_cycles(&m, 2_400), 6 * 2_400, "XTAL, at reset");
    // RTC_CNTL_CLK_CONF: SOC_CLK_SEL to the PLL; DPORT_CPU_PER_CONF: its CPUPERIOD_SEL
    m.bus.write32(0x3ff4_8070, 1 << 27).unwrap();
    for (select, cycles) in [(0, 7_200), (1, 3_600), (2, 2_400)] {
        m.bus.write32(0x3ff0_003c, select).unwrap();
        assert_eq!(Guest::bus_cycles(&m, 2_400), cycles);
    }
    let s3 = <::esp32s3::Machine as Target>::new(4 << 20);
    assert_eq!(Guest::bus_cycles(&s3, 2_400), 2_400);
}

#[test]
fn a_station_switched_off_says_what_it_did_unless_it_heard_nothing() {
    use esp_soc::wifi::sta::{StaConfig, VirtualSta};
    let mut sta = VirtualSta::new(StaConfig::parse("ssid=setup").unwrap(), false);
    assert_eq!(station_line(&sta), None);
    sta.problem = Some("wrong passphrase".into());
    let line = station_line(&sta).unwrap();
    assert!(line.starts_with("[emu] wifi-sta: 'setup' Listening, 0 joins in 0 attempts"));
    assert!(
        line.ends_with("; wrong passphrase; then switched off by the peer"),
        "{line}"
    );
    sta.problem = None;
    (sta.attempts, sta.stats.0, sta.lease) = (2, 1, Some([192, 168, 4, 2]));
    let line = station_line(&sta).unwrap();
    assert!(
        line.contains("1 joins in 2 attempts, lease 192.168.4.2"),
        "{line}"
    );
}
