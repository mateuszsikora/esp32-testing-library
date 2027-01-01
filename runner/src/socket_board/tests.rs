use super::*;

#[test]
fn records_every_uart_byte_and_watched_gpio_changes_only() {
    let shared = Shared::default();
    shared.borrow_mut().watch = 1 << 4;
    let mut board = SocketBoard::new(shared.clone(), None);
    let route = UartRoute::new(0, 1 << 1, Some(3), Some(115_200));
    board.uart_tx(10, route, b'x');
    board.gpio_output_at(11, &[(2, true)], 1 << 2, 1 << 2);
    board.gpio_output_at(12, &[(4, true), (2, false)], 1 << 4 | 1 << 2, 1 << 4);
    // an enable-only change on a watched pin: an open-drain line released
    board.gpio_output_at(13, &[], 1 << 2, 0);
    board.gpio_output_at(14, &[], 1 << 2, 0);
    assert_eq!(
        shared.borrow().log,
        vec![
            Recorded::UartTx {
                cycle: 10,
                route,
                byte: b'x'
            },
            Recorded::Gpio {
                cycle: 12,
                changes: vec![(4, true)],
                enabled: 1 << 4,
                output: 1 << 4
            },
            Recorded::Gpio {
                cycle: 13,
                changes: vec![],
                enabled: 0,
                output: 0
            },
        ]
    );
}

#[test]
fn hands_the_peers_levels_to_the_chip_in_order_and_remembers_them() {
    let shared = Shared::default();
    let mut board = SocketBoard::new(shared.clone(), None);
    assert!(board.uses_gpio_edges());
    shared.borrow_mut().drive(5, 33, true);
    shared.borrow_mut().drive(5, 4, false);
    assert_eq!(board.input_levels(), [(4, false), (33, true)]);
    assert_eq!(
        board.take_edges(),
        [
            BoardEdge {
                cycle: 5,
                pin: 33,
                level: true
            },
            BoardEdge {
                cycle: 5,
                pin: 4,
                level: false
            },
        ]
    );
    assert!(board.take_edges().is_empty());
    // the chip takes edges before releases, so a level after a release voids it
    shared.borrow_mut().release(33);
    shared.borrow_mut().release(4);
    shared.borrow_mut().drive(6, 33, false);
    assert_eq!(board.released_inputs(), [4]);
    assert_eq!(board.take_edges().len(), 1);
    assert_eq!(board.input_levels(), [(33, false)]);
}

/// A command to the card on the board's SPI hook, with `answer` more bytes clocked out.
fn command(board: &mut SocketBoard, index: u8, arg: u32, answer: usize) -> Vec<u8> {
    let mut tx = vec![0x40 | index];
    tx.extend(arg.to_be_bytes());
    tx.push(sd_card::crc7(&tx) << 1 | 1);
    tx.resize(6 + answer, 0xff);
    let pins = SpiPins {
        sclk: 1 << 14,
        mosi: 1 << 15,
        miso: Some(2),
        cs: 1 << 13,
    };
    board.spi_transfer_pins(2, pins, &tx, tx.len()).split_off(6)
}

/// A card that has been initialised, in the board's slot.
fn board_with_card() -> (SocketBoard, sd_card::Shared, Shared) {
    let wiring = sd_card::Wiring {
        sclk: 14,
        mosi: 15,
        miso: 2,
        cs: 13,
    };
    let mut slot = sd_card::Slot::new(wiring);
    let store = esp_periph::sdmmc::MemStore(vec![0; sd_card::UNIT as usize]);
    slot.insert("card", Box::new(store)).unwrap();
    let slot = Rc::new(RefCell::new(slot));
    let shared = Shared::default();
    let mut board = SocketBoard::new(shared.clone(), Some(slot.clone()));
    assert!(board.uses_spi_pins());
    command(&mut board, 0, 0, 2);
    command(&mut board, 8, 0x1aa, 6);
    for _ in 0..2 {
        command(&mut board, 55, 0, 2);
        command(&mut board, 41, 1 << 30, 2);
    }
    (board, slot, shared)
}

#[test]
fn a_command_that_ends_a_delayed_read_takes_back_the_stall_its_polls_asked_for() {
    let (mut board, slot, shared) = board_with_card();
    shared.borrow_mut().card_wait = CardWait::new(true);
    shared.borrow_mut().card_wait.set_limit(1_000);
    slot.borrow_mut().install(sd_card::Fault {
        id: 1,
        op: sd_card::Op::Read,
        action: sd_card::Action::Delay(3_000_000),
        power_loss: None,
        blocks: None,
        count: None,
    });
    let pins = |cs| SpiPins {
        sclk: 1 << 14,
        mosi: 1 << 15,
        miso: Some(2),
        cs,
    };
    let asked = |board: &mut SocketBoard| {
        command(board, 17, 3, 4);
        for _ in 0..2 {
            board.spi_transfer_pins(2, pins(1 << 13), &[0xff], 1);
        }
    };
    asked(&mut board);
    // a transaction with another device leaves the card waiting
    board.spi_transfer_pins(2, pins(1 << 5), &[0xff], 1);
    assert!(shared.borrow_mut().card_wait.take().is_some());
    asked(&mut board);
    command(&mut board, 0, 0, 2);
    assert_eq!(shared.borrow_mut().card_wait.take(), None);
}

#[test]
fn the_card_hears_the_bus_cycle_and_its_reports_go_into_the_log() {
    let (mut board, slot, shared) = board_with_card();
    slot.borrow_mut().install(sd_card::Fault {
        id: 1,
        op: sd_card::Op::Read,
        action: sd_card::Action::Error,
        power_loss: None,
        blocks: None,
        count: Some(1),
    });
    board.advance_to(500);
    command(&mut board, 17, 3, 4);
    let log = &shared.borrow().log;
    let [Recorded::Sd(faulted)] = &log[..] else {
        panic!("{log:?}")
    };
    assert_eq!(
        (faulted.cycle, faulted.blocks, faulted.action),
        (500, (3, 3), sd_card::Action::Error)
    );
    assert!(
        slot.borrow_mut().take_faulted().is_empty(),
        "the board took it"
    );
}

#[test]
fn every_controller_gets_a_proxy_of_each_device_and_their_transfers_go_into_the_log() {
    let spec = i2c::Spec {
        sda: 8,
        scl: 9,
        address: 0x20,
        pointer: 0,
        contents: None,
    };
    let mut devices = i2c::Devices::default();
    devices
        .devices
        .push(i2c::Device::new(&spec, &[0x42]).unwrap());
    let devices = Rc::new(RefCell::new(devices));
    let shared = Shared::default();
    let mut board = SocketBoard::new(shared.clone(), None).with_i2c(devices.clone(), 2);
    let mut attached = board.i2c_devices();
    assert_eq!(
        attached
            .iter()
            .map(|(bus, address, device)| (*bus, *address, device.pins()))
            .collect::<Vec<_>>(),
        [(0, 0x20, Some((8, 9))), (1, 0x20, Some((8, 9)))]
    );
    // a write on bus 0, a byte on the UART after it, then a read on bus 1 of what it wrote
    board.advance_to(100);
    let (_, _, bus0) = &mut attached[0];
    assert!(!bus0.start_address(0x20, 0x21, false), "another address");
    assert!(bus0.start_address(0x20, 0x20, false));
    assert!(bus0.write(0x07));
    bus0.stop();
    board.uart_tx(150, UartRoute::new(1, 1 << 4, None, None), b'x');
    // the board was last told cycle 120: the read goes in after the byte at 150, at 150
    board.advance_to(120);
    let (_, _, bus1) = &mut attached[1];
    assert!(bus1.start_address(0x20, 0x20, true));
    assert_eq!(bus1.read(), 0x07);
    bus1.stop();
    let log = &shared.borrow().log;
    let cycles: Vec<u64> = log.iter().map(Recorded::cycle).collect();
    assert_eq!(cycles, [100, 150, 150]);
    let Recorded::I2c(read) = &log[2] else {
        panic!("{log:?}")
    };
    assert_eq!(
        (read.read, read.register, &read.data[..]),
        (true, None, &[0x07][..])
    );
}

#[test]
fn asked_again_after_a_reset_the_board_ends_the_transfer_under_way() {
    let spec = i2c::Spec {
        sda: 8,
        scl: 9,
        address: 0x20,
        pointer: 1,
        contents: None,
    };
    let mut devices = i2c::Devices::default();
    devices.devices.push(i2c::Device::new(&spec, &[]).unwrap());
    let devices = Rc::new(RefCell::new(devices));
    let shared = Shared::default();
    let mut board = SocketBoard::new(shared.clone(), None).with_i2c(devices.clone(), 1);
    let mut attached = board.i2c_devices();
    board.advance_to(10);
    let (_, _, device) = &mut attached[0];
    device.start_address(0x20, 0x20, false);
    device.write(0x00);
    device.write(0x99);
    assert!(shared.borrow().log.is_empty());
    assert_eq!(board.i2c_devices().len(), 1);
    assert!(matches!(&shared.borrow().log[..], [Recorded::I2c(w)] if w.data == [0x99]));
}

#[test]
fn a_transfer_goes_into_the_log_no_earlier_than_where_the_run_loop_last_took_it() {
    let shared = Shared::default();
    shared.borrow_mut().taken_at = 500;
    let transfer = i2c::Transfer {
        cycle: 400,
        sda: 8,
        scl: 9,
        address: 0x20,
        read: false,
        register: None,
        data: vec![1],
    };
    shared.borrow_mut().i2c([transfer]);
    assert_eq!(shared.borrow().log[0].cycle(), 500);
}

#[test]
fn records_the_panels_frames_that_change_its_picture_at_the_last_tick() {
    let shared = Shared::default();
    let mut board = SocketBoard::new(shared.clone(), None);
    board.advance_to(100);
    board.lcd_frame(2, 1, &[1, 2, 3, 4]);
    board.advance_to(200);
    // the panel refreshes the same picture: nothing new
    board.lcd_frame(2, 1, &[1, 2, 3, 4]);
    board.advance_to(300);
    board.lcd_frame(2, 1, &[9, 9, 9, 9]);
    let log = &shared.borrow().log;
    let frames: Vec<(u64, u64)> = log
        .iter()
        .map(|r| match r {
            Recorded::Lcd { cycle, frame } => (*cycle, frame.digest),
            other => panic!("not a frame: {other:?}"),
        })
        .collect();
    assert_eq!(
        frames,
        [
            (100, display::digest(&[1, 2, 3, 4])),
            (300, display::digest(&[9, 9, 9, 9]))
        ]
    );
}

#[test]
fn a_frame_goes_into_the_log_no_earlier_than_what_it_holds() {
    let shared = Shared::default();
    let mut board = SocketBoard::new(shared.clone(), None);
    board.uart_tx(50, UartRoute::new(0, 1 << 1, Some(3), Some(115_200)), b'x');
    // the board was last told cycle 40, behind the byte
    board.advance_to(40);
    board.lcd_frame(1, 1, &[0, 0]);
    assert_eq!(shared.borrow().log[1].cycle(), 50);
    shared.borrow_mut().log.clear();
    shared.borrow_mut().taken_at = 70;
    board.lcd_frame(1, 1, &[1, 0]);
    assert_eq!(shared.borrow().log[0].cycle(), 70);
}

/// What the run loop has to see within the peer's `latency` asks for the stop, once per slice, and
/// what is no event of the protocol does not.
#[test]
fn only_the_first_event_of_a_slice_asks_esp32sim_to_stop() {
    let stop = esp_soc::StopRequest::default();
    let shared = Shared::default();
    shared.borrow_mut().watch = 1 << 4 | 1 << 26 | 1 << 27;
    shared.borrow_mut().events = EventStop::new(stop.clone());
    let events = shared.borrow().events.clone();
    let mut board = SocketBoard::new(shared.clone(), None);
    let console = UartRoute::new(0, 1 << 1, Some(3), Some(115_200));
    let modem = UartRoute::new(1, 1 << 26, Some(27), Some(115_200));
    let receive_only = UartRoute::new(2, 0, Some(27), Some(9600));

    events.arm(true);
    board.uart_tx(1, console, b'x');
    board.gpio_output_at(2, &[(2, true)], 1 << 2, 1 << 2);
    assert!(!stop.is_requested(), "nothing the peer watches");
    board.gpio_output_at(3, &[(4, true)], 1 << 4, 1 << 4);
    assert!(stop.take(), "a watched pin's level");
    board.gpio_output_at(4, &[(4, false)], 1 << 4, 0);
    board.uart_tx(5, modem, b'A');
    assert!(!stop.is_requested(), "the first alone sets the block point");

    events.arm(true);
    board.uart_tx(6, modem, b'A');
    assert!(stop.is_requested(), "a byte on a watched pin");
    // the slice ended of itself in that round
    events.arm(true);
    assert!(!stop.is_requested(), "withdrawn");
    // a byte whose route, on a pin watched for RX alone, is a `uart_cfg` the peer has not had
    board.uart_tx(7, receive_only, b'A');
    assert!(stop.take());
    shared.borrow_mut().routes.sent(receive_only);
    events.arm(true);
    board.uart_tx(8, receive_only, b'A');
    assert!(!stop.is_requested(), "a route it has had");

    // with an event unacknowledged, or no `latency`
    events.arm(false);
    board.uart_tx(9, modem, b'T');
    assert!(!stop.is_requested());
    assert_eq!(shared.borrow().log.len(), 8, "all of it is recorded");
}
