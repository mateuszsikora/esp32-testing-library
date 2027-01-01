use super::*;
use esp_periph::sdmmc::MemStore;

const WIRING: Wiring = Wiring {
    sclk: 14,
    mosi: 15,
    miso: 2,
    cs: 13,
};

/// The routes of a transaction to the card, with its CS low or high.
fn pins(selected: bool) -> SpiPins {
    SpiPins {
        sclk: 1 << 14,
        mosi: 1 << 15,
        miso: Some(2),
        cs: if selected { 1 << 13 } else { 0 },
    }
}

/// A card holding `units` 512 KiB units, its blocks numbered: block n starts with n.
fn card(units: u64) -> SdCard {
    let mut image = vec![0; (units * UNIT) as usize];
    for (n, block) in image.chunks_mut(BLOCK).enumerate() {
        block[..8].copy_from_slice(&(n as u64).to_be_bytes());
    }
    SdCard::new(WIRING, Box::new(MemStore(image))).unwrap()
}

fn xfer(card: &mut SdCard, tx: &[u8]) -> Vec<u8> {
    card.transfer(pins(true), tx, tx.len())
}

fn frame(index: u8, arg: u32) -> [u8; 6] {
    let mut f = [0x40 | index, 0, 0, 0, 0, 0];
    f[1..5].copy_from_slice(&arg.to_be_bytes());
    f[5] = crc7(&f[..5]) << 1 | 1;
    f
}

/// A command and `answer` more bytes, as one transaction; what came back after the command.
fn command(card: &mut SdCard, index: u8, arg: u32, answer: usize) -> Vec<u8> {
    let mut tx = frame(index, arg).to_vec();
    tx.resize(6 + answer, 0xff);
    xfer(card, &tx).split_off(6)
}

/// The R1 in an answer: the first byte with its top bit clear.
fn r1(answer: &[u8]) -> (usize, u8) {
    let at = answer.iter().position(|b| b & 0x80 == 0).expect("no R1");
    (at, answer[at])
}

/// CMD0 twice, CMD8, CMD59 and ACMD41 until ready: what sdspi does.
fn init(card: &mut SdCard) {
    xfer(card, &[0xff; 10]);
    command(card, 0, 0, 8);
    assert_eq!(r1(&command(card, 0, 0, 8)), (1, IDLE));
    command(card, 8, 0x1aa, 8);
    assert_eq!(r1(&command(card, 59, 1, 8)).1, IDLE);
    for _ in 0..=INIT_POLLS {
        command(card, 55, 0, 8);
        command(card, 41, OCR_CCS, 8);
    }
    assert!(card.ready);
}

/// What follows the R1 of an answer.
fn after_r1(mut answer: Vec<u8>) -> Vec<u8> {
    let (at, _) = r1(&answer);
    answer.split_off(at + 1)
}

/// The data block that starts in `answer`, or later, polled for as sdspi does.
fn data_block(card: &mut SdCard, mut answer: Vec<u8>, len: usize) -> Vec<u8> {
    while !answer.contains(&START_BLOCK) {
        assert!(answer.iter().all(|&b| b == 0xff), "{answer:?}");
        answer = xfer(card, &[0xff; 8]);
    }
    let start = answer.iter().position(|&b| b == START_BLOCK).unwrap();
    let mut data = answer.split_off(start + 1);
    let rest = len + 2 - data.len().min(len + 2);
    data.extend(xfer(card, &vec![0xff; rest]));
    let crc = u16::from_be_bytes([data[len], data[len + 1]]);
    data.truncate(len);
    assert_eq!(crc16(&data), crc, "the block's CRC16");
    data
}

#[test]
fn an_image_is_whole_512_kib_units() {
    let made = |len| SdCard::new(WIRING, Box::new(MemStore(vec![0; len]))).map(|c| c.len());
    assert_eq!(made(UNIT as usize), Ok(UNIT));
    for len in [0, BLOCK, UNIT as usize + BLOCK] {
        let error = made(len).unwrap_err();
        assert!(error.contains("whole number of 512 KiB units"), "{error}");
    }
}

#[test]
fn the_crcs_are_the_sd_specifications() {
    // SD spec §4.5: CMD0's CRC7 is 0x4a, and 512 bytes of 0xff have CRC16 0x7fa1
    assert_eq!(crc7(&[0x40, 0, 0, 0, 0]), 0x4a);
    assert_eq!(crc16(&[0xff; 512]), 0x7fa1);
}

#[test]
fn a_card_not_selected_or_not_clocked_hears_nothing() {
    let mut card = card(2);
    let mut tx = frame(0, 0).to_vec();
    tx.resize(14, 0xff);
    assert_eq!(card.transfer(pins(false), &tx, 14), [0xff; 14]);
    let unclocked = SpiPins {
        sclk: 1 << 18,
        ..pins(true)
    };
    assert_eq!(card.transfer(unclocked, &tx, 14), [0xff; 14]);
    assert!(!card.spi);
    // selected, it enters SPI mode on that CMD0
    assert_eq!(r1(&xfer(&mut card, &tx)[6..]), (1, IDLE));
}

#[test]
fn without_miso_the_chip_reads_high_but_the_card_listens() {
    let mut card = card(2);
    let mut tx = frame(0, 0).to_vec();
    tx.resize(14, 0xff);
    let elsewhere = SpiPins {
        miso: Some(12),
        ..pins(true)
    };
    assert_eq!(card.transfer(elsewhere, &tx, 14), [0xff; 14]);
    assert!(card.spi);
}

#[test]
fn initialises_as_an_sd_2_high_capacity_card() {
    let mut card = card(2);
    command(&mut card, 0, 0, 8);
    // CMD8 echoes its check pattern and accepts 2.7-3.6 V
    let answer = command(&mut card, 8, 0x1aa, 12);
    let (at, r) = r1(&answer);
    assert_eq!((at, r), (1, IDLE));
    assert_eq!(answer[at + 1..at + 5], [0, 0, 1, 0xaa]);
    // a command for later is illegal while the card initialises
    assert_eq!(r1(&command(&mut card, 17, 0, 8)).1, IDLE | ILLEGAL);
    // the OCR is not ready, and ACMD41 answers idle once, then ready
    let ocr = command(&mut card, 58, 0, 12);
    assert_eq!(ocr[2..6], OCR_VOLTAGE.to_be_bytes());
    let mut idle = vec![];
    for _ in 0..3 {
        command(&mut card, 55, 0, 8);
        idle.push(r1(&command(&mut card, 41, OCR_CCS, 8)).1 & IDLE != 0);
    }
    assert_eq!(idle, [true, false, false]);
    let ocr = command(&mut card, 58, 0, 12);
    assert_eq!(r1(&ocr).1, 0);
    assert_eq!(ocr[2..6], (OCR_READY | OCR_CCS | OCR_VOLTAGE).to_be_bytes());
}

#[test]
fn stays_idle_for_a_host_without_hcs_or_cmd8() {
    let mut card = card(2);
    command(&mut card, 0, 0, 8);
    for _ in 0..3 {
        command(&mut card, 55, 0, 8);
        assert_eq!(r1(&command(&mut card, 41, OCR_CCS, 8)).1, IDLE);
    }
    command(&mut card, 8, 0x1aa, 8);
    for _ in 0..3 {
        command(&mut card, 55, 0, 8);
        assert_eq!(r1(&command(&mut card, 41, 0, 8)).1, IDLE);
    }
}

#[test]
fn checks_crcs_of_cmd0_and_cmd8_always_and_of_the_rest_after_cmd59() {
    let mut card = card(2);
    let mut bad = frame(0, 0);
    bad[5] ^= 2;
    let mut tx = bad.to_vec();
    tx.resize(14, 0xff);
    // in SD mode a CMD0 with a bad CRC is not one
    assert_eq!(xfer(&mut card, &tx), [0xff; 14]);
    command(&mut card, 0, 0, 8);
    let mut bad = frame(8, 0x1aa);
    bad[5] ^= 2;
    let mut tx = bad.to_vec();
    tx.resize(14, 0xff);
    assert_eq!(r1(&xfer(&mut card, &tx)[6..]).1, IDLE | COM_CRC);
    let mut bad = frame(58, 0);
    bad[5] ^= 2;
    let mut tx = bad.to_vec();
    tx.resize(14, 0xff);
    assert_eq!(r1(&xfer(&mut card, &tx)[6..]).1, IDLE);
    command(&mut card, 59, 1, 8);
    assert_eq!(r1(&xfer(&mut card, &tx)[6..]).1, IDLE | COM_CRC);
}

#[test]
fn its_registers_say_its_size_and_name() {
    let mut card = card(64);
    init(&mut card);
    let answer = command(&mut card, 9, 0, 10);
    let csd = u128::from_be_bytes(
        data_block(&mut card, after_r1(answer), 16)
            .try_into()
            .unwrap(),
    );
    assert_eq!(csd >> 126, 1, "CSD version 2.0");
    assert_eq!(csd >> 48 & 0x3f_ffff, 63, "C_SIZE: 64 units");
    assert_eq!(csd >> 84 & 0xfff, CCC);
    assert_eq!(csd as u8 >> 1, crc7(&csd.to_be_bytes()[..15]));
    let answer = command(&mut card, 10, 0, 10);
    let cid = data_block(&mut card, after_r1(answer), 16);
    assert_eq!(cid[1..8], *b"ESSIMSD");
    command(&mut card, 55, 0, 8);
    let answer = command(&mut card, 51, 0, 10);
    assert_eq!(data_block(&mut card, after_r1(answer), 8), scr(false));
    // ACMD13 answers R2: R1, then a status byte
    command(&mut card, 55, 0, 8);
    let answer = command(&mut card, 13, 0, 10);
    assert_eq!(answer[1..3], [0, 0]);
    assert_eq!(data_block(&mut card, answer[3..].to_vec(), 64), ssr());
    assert_eq!(r1(&command(&mut card, 13, 0, 8)), (1, 0));
    assert_eq!(command(&mut card, 13, 0, 8)[2], 0);
}

#[test]
fn reads_a_block_by_its_block_address() {
    let mut card = card(2);
    init(&mut card);
    let answer = command(&mut card, 17, 1000, 10);
    let block = data_block(&mut card, after_r1(answer), BLOCK);
    assert_eq!(block[..8], 1000u64.to_be_bytes());
    assert_eq!(card.stats.blocks_read, 1);
    // nothing follows
    assert_eq!(xfer(&mut card, &[0xff; 8]), [0xff; 8]);
    // out of range
    assert_eq!(r1(&command(&mut card, 17, 2048, 8)).1, PARAMETER);
}

#[test]
fn reads_blocks_until_cmd12_as_sdspi_does() {
    let mut card = card(2);
    init(&mut card);
    let answer = command(&mut card, 18, 7, 16);
    let mut blocks = vec![data_block(&mut card, after_r1(answer), BLOCK)];
    for _ in 0..2 {
        let answer = xfer(&mut card, &[0xff; 2]);
        blocks.push(data_block(&mut card, answer, BLOCK));
    }
    let firsts: Vec<_> = blocks.iter().map(|b| b[7]).collect();
    assert_eq!(firsts, [7, 8, 9]);
    // CMD12: sdspi ignores the byte where R1 would be and finds it after the stuff byte
    let answer = command(&mut card, 12, 0, 9);
    assert_eq!(answer[..3], [0xff, 0xff, 0]);
    assert_eq!(xfer(&mut card, &[0xff; 4]), [0xff; 4]);
    assert_eq!(card.stats.blocks_read, 3, "no block begun for the CMD12");
}

#[test]
fn a_read_past_the_end_ends_with_an_out_of_range_token() {
    let mut card = card(1);
    init(&mut card);
    let answer = command(&mut card, 18, 1023, 16);
    data_block(&mut card, after_r1(answer), BLOCK);
    assert_eq!(xfer(&mut card, &[0xff; 4]), [0xff, ERROR_RANGE, 0xff, 0xff]);
}

/// A block as sdspi writes it: the token, the data alone, then the CRC and the data response.
fn write_block(card: &mut SdCard, token: u8, data: &[u8], crc: u16) -> u8 {
    card.transfer(pins(true), &[token], 0);
    card.transfer(pins(true), data, 0);
    let [hi, lo] = crc.to_be_bytes();
    let response = xfer(card, &[hi, lo, 0xff]);
    assert_eq!(response[..2], [0xff, 0xff]);
    response[2]
}

#[test]
fn writes_a_block_and_checks_its_crc() {
    let mut card = card(2);
    init(&mut card);
    let data = [0x5a; BLOCK];
    assert_eq!(r1(&command(&mut card, 24, 3, 10)).1, 0);
    assert_eq!(
        write_block(&mut card, START_BLOCK, &data, 0),
        DATA_CRC_ERROR
    );
    assert_eq!(r1(&command(&mut card, 24, 3, 10)).1, 0);
    assert_eq!(
        write_block(&mut card, START_BLOCK, &data, crc16(&data)),
        DATA_ACCEPTED
    );
    // not busy
    assert_eq!(xfer(&mut card, &[0xff; 2]), [0xff; 2]);
    let answer = command(&mut card, 17, 3, 10);
    assert_eq!(data_block(&mut card, after_r1(answer), BLOCK), data);
    assert_eq!(card.stats.blocks_written, 1);
}

#[test]
fn writes_blocks_until_the_stop_token() {
    let mut card = card(2);
    init(&mut card);
    assert_eq!(r1(&command(&mut card, 25, 10, 10)).1, 0);
    for n in 0..3u8 {
        let data = [n; BLOCK];
        let response = write_block(&mut card, START_MULTI_WRITE, &data, crc16(&data));
        assert_eq!(response, DATA_ACCEPTED);
    }
    card.transfer(pins(true), &[STOP_TRAN, 0xff], 0);
    command(&mut card, 55, 0, 8);
    let answer = command(&mut card, 22, 0, 10);
    assert_eq!(
        data_block(&mut card, after_r1(answer), 4),
        3u32.to_be_bytes()
    );
    for n in 0..3u8 {
        let answer = command(&mut card, 17, 10 + u32::from(n), 10);
        assert_eq!(data_block(&mut card, after_r1(answer), BLOCK), [n; BLOCK]);
    }
}

#[test]
fn erases_blocks_to_zeros() {
    let mut card = card(2);
    init(&mut card);
    assert_eq!(r1(&command(&mut card, 38, 0, 8)).1, ERASE_SEQ);
    command(&mut card, 32, 5, 8);
    command(&mut card, 33, 6, 8);
    assert_eq!(r1(&command(&mut card, 38, 0, 8)).1, 0);
    for (lba, first) in [(4, 4), (5, 0), (6, 0), (7, 7)] {
        let answer = command(&mut card, 17, lba, 10);
        assert_eq!(data_block(&mut card, after_r1(answer), BLOCK)[7], first);
    }
}

#[test]
fn a_command_after_a_chip_reset_finds_the_card_where_it_was() {
    let mut card = card(2);
    init(&mut card);
    // the card keeps its power, and with it CRC checking and its state, until CMD0
    let mut bad = frame(58, 0);
    bad[5] ^= 2;
    let mut tx = bad.to_vec();
    tx.resize(14, 0xff);
    assert_eq!(r1(&xfer(&mut card, &tx)[6..]).1, COM_CRC);
    assert_eq!(r1(&command(&mut card, 52, 0, 8)).1, ILLEGAL);
    init(&mut card);
}

#[test]
fn after_a_power_cut_the_card_is_uninitialised_and_keeps_its_whole_blocks() {
    let mut card = card(2);
    init(&mut card);
    let data = [0xa5; BLOCK];
    assert_eq!(r1(&command(&mut card, 25, 7, 10)).1, 0);
    let response = write_block(&mut card, START_MULTI_WRITE, &data, crc16(&data));
    assert_eq!(response, DATA_ACCEPTED);
    // the next block is cut short by the power going off
    card.transfer(pins(true), &[START_MULTI_WRITE], 0);
    card.transfer(pins(true), &[0x3c; 100], 0);
    assert_eq!(card.power_off(0), None);
    assert!(!card.ready);
    // out of SPI mode: nothing answers until CMD0 with CS low
    assert_eq!(command(&mut card, 58, 0, 8), [0xff; 8]);
    init(&mut card);
    let answer = command(&mut card, 17, 7, 10);
    assert_eq!(data_block(&mut card, after_r1(answer), BLOCK), data);
    let answer = command(&mut card, 17, 8, 10);
    assert_eq!(data_block(&mut card, after_r1(answer), BLOCK)[7], 8);
}

/// An image the test still sees once the card holding it is out of the slot.
struct SharedStore(Rc<RefCell<Vec<u8>>>);

impl SdStore for SharedStore {
    fn len(&self) -> u64 {
        self.0.borrow().len() as u64
    }
    fn read(&mut self, lba: u64, buf: &mut [u8; BLOCK]) -> std::io::Result<()> {
        let at = lba as usize * BLOCK;
        buf.copy_from_slice(&self.0.borrow()[at..at + BLOCK]);
        Ok(())
    }
    fn write(&mut self, lba: u64, data: &[u8; BLOCK]) -> std::io::Result<()> {
        let at = lba as usize * BLOCK;
        self.0.borrow_mut()[at..at + BLOCK].copy_from_slice(data);
        Ok(())
    }
}

#[test]
fn a_power_cut_reaches_the_card_in_the_slot_and_nothing_else() {
    let mut slot = Slot::new(WIRING);
    assert_eq!(slot.power_off(0), None);
    assert_eq!(slot.image(), None, "an empty slot stays empty");
    slot.insert("a", Box::new(MemStore(vec![0; UNIT as usize])))
        .unwrap();
    let mut reset = frame(0, 0).to_vec();
    reset.resize(14, 0xff);
    assert_eq!(
        r1(&slot.transfer(pins(true), &reset, 14)[6..]),
        (1, IDLE),
        "in SPI mode"
    );
    assert_eq!(slot.power_off(0), None);
    assert_eq!(slot.image(), Some("a"), "the card stays in the slot");
    let mut status = frame(13, 0).to_vec();
    status.resize(14, 0xff);
    assert_eq!(
        slot.transfer(pins(true), &status, 14),
        [0xff; 14],
        "back in SD mode: nothing answers until CMD0"
    );
}

#[test]
fn an_empty_slot_answers_nothing_and_takes_one_card_at_a_time() {
    let mut slot = Slot::new(WIRING);
    let mut tx = frame(0, 0).to_vec();
    tx.resize(14, 0xff);
    assert_eq!(slot.transfer(pins(true), &tx, 14), [0xff; 14]);
    assert_eq!(slot.image(), None);
    assert_eq!(slot.remove(0), None, "nothing to take out");
    let error = slot
        .insert("short", Box::new(MemStore(vec![0; BLOCK])))
        .unwrap_err();
    assert!(error.contains("whole number of 512 KiB units"), "{error}");
    assert_eq!(slot.image(), None, "a card it refused is not in it");
    let len = slot.insert("a", Box::new(MemStore(vec![0; UNIT as usize])));
    assert_eq!(len, Ok(UNIT));
    let error = slot
        .insert("b", Box::new(MemStore(vec![0; UNIT as usize])))
        .unwrap_err();
    assert_eq!(error, "the slot holds a already");
    assert_eq!(slot.image(), Some("a"));
}

#[test]
fn a_card_taken_out_mid_write_keeps_the_blocks_it_accepted_and_comes_back_unpowered() {
    let image = Rc::new(RefCell::new(vec![0u8; 2 * UNIT as usize]));
    let mut slot = Slot::new(WIRING);
    slot.insert("card", Box::new(SharedStore(image.clone())))
        .unwrap();
    let x = |slot: &mut Slot, tx: &[u8]| slot.transfer(pins(true), tx, tx.len());
    // initialise and start a multiple block write at block 8, as sdspi does
    x(&mut slot, &[0xff; 10]);
    for (index, arg) in [
        (0, 0),
        (8, 0x1aa),
        (55, 0),
        (41, OCR_CCS),
        (55, 0),
        (41, OCR_CCS),
    ] {
        let mut tx = frame(index, arg).to_vec();
        tx.resize(14, 0xff);
        x(&mut slot, &tx);
    }
    let mut tx = frame(25, 8).to_vec();
    tx.resize(16, 0xff);
    assert_eq!(r1(&x(&mut slot, &tx)[6..]).1, 0);
    let first = [0x11; BLOCK];
    x(&mut slot, &[START_MULTI_WRITE]);
    x(&mut slot, &first);
    let [hi, lo] = crc16(&first).to_be_bytes();
    assert_eq!(x(&mut slot, &[hi, lo, 0xff])[2], DATA_ACCEPTED);
    // the second block is on its way when the card goes
    x(&mut slot, &[START_MULTI_WRITE]);
    x(&mut slot, &[0x22; BLOCK]);
    let commands = slot.stats().commands;
    let removed = slot.remove(0).unwrap();
    assert_eq!((removed.image.as_str(), removed.lost), ("card", None));
    // the data response, and the end of the busy time, read as the pull-up's 0xff
    assert_eq!(x(&mut slot, &[0, 0, 0xff, 0xff]), [0xff; 4]);
    {
        let image = image.borrow();
        assert_eq!(image[8 * BLOCK..9 * BLOCK], first, "accepted: in the image");
        assert_eq!(
            image[9 * BLOCK..10 * BLOCK],
            [0; BLOCK],
            "not finished: never written"
        );
    }
    // the same image again: a card just powered, in SD mode until CMD0, its work counted on
    slot.insert("card", Box::new(SharedStore(image.clone())))
        .unwrap();
    let mut read = frame(17, 8).to_vec();
    read.resize(16, 0xff);
    assert_eq!(x(&mut slot, &read), [0xff; 16]);
    let mut reset = frame(0, 0).to_vec();
    reset.resize(14, 0xff);
    assert_eq!(r1(&x(&mut slot, &reset)[6..]), (1, IDLE));
    assert_eq!(r1(&x(&mut slot, &read)[6..]).1, IDLE | ILLEGAL);
    assert_eq!(slot.stats().commands, commands + 2);
}

fn rule(id: u64, op: Op, action: Action, blocks: Option<(u64, u64)>, count: Option<u64>) -> Fault {
    Fault {
        id,
        op,
        action,
        power_loss: None,
        blocks,
        count,
    }
}

/// A rule that delays writes by 3 ms and leaves `left` of a block the power goes in.
fn losing(id: u64, left: Left, count: Option<u64>) -> Fault {
    Fault {
        power_loss: Some(left),
        ..rule(id, Op::Write, Action::Delay(3_000_000), None, count)
    }
}

/// One bus millisecond.
const MS: u64 = esp32::periph::CPU_HZ / 1000;

#[test]
fn without_a_rule_nothing_is_faulted_and_the_card_never_waits() {
    let mut card = card(2);
    init(&mut card);
    card.advance(5 * MS);
    let data = [0x11; BLOCK];
    command(&mut card, 24, 4, 10);
    assert_eq!(
        write_block(&mut card, START_BLOCK, &data, crc16(&data)),
        DATA_ACCEPTED
    );
    assert_eq!(xfer(&mut card, &[0xff; 2]), [0xff; 2], "not busy");
    let answer = after_r1(command(&mut card, 17, 4, 10));
    assert_eq!(answer[..2], [0xff, START_BLOCK], "one byte of access time");
    assert!(card.take_faulted().is_empty());
    assert_eq!(card.stats.faults, 0);
}

#[test]
fn a_failed_read_is_an_ecc_error_token_and_a_failed_write_leaves_the_block() {
    let mut card = card(2);
    init(&mut card);
    card.install(rule(1, Op::Read, Action::Error, None, Some(1)));
    card.install(rule(2, Op::Write, Action::Error, Some((3, 3)), None));
    card.advance(7 * MS);
    let answer = after_r1(command(&mut card, 17, 9, 10));
    assert_eq!(answer, [0xff; 8]);
    card.advance(8 * MS - 1);
    assert_eq!(xfer(&mut card, &[0xff; 8]), [0xff; 8]);
    card.advance(8 * MS);
    assert_eq!(xfer(&mut card, &[0xff]), [ERROR_ECC]);
    assert_eq!(
        xfer(&mut card, &[0xff; 4]),
        [0xff; 4],
        "nothing after the token"
    );
    // one-shot: the next read is the block
    let answer = command(&mut card, 17, 9, 10);
    assert_eq!(data_block(&mut card, after_r1(answer), BLOCK)[7], 9);

    let data = [0x5a; BLOCK];
    command(&mut card, 24, 3, 10);
    assert_eq!(
        write_block(&mut card, START_BLOCK, &data, crc16(&data)),
        DATA_WRITE_ERROR
    );
    let answer = command(&mut card, 17, 3, 10);
    assert_eq!(
        data_block(&mut card, after_r1(answer), BLOCK)[7],
        3,
        "as it was"
    );
    // the rule is on block 3 only
    command(&mut card, 24, 4, 10);
    assert_eq!(
        write_block(&mut card, START_BLOCK, &data, crc16(&data)),
        DATA_ACCEPTED
    );
    assert_eq!(
        card.take_faulted(),
        [
            Faulted {
                cycle: 7 * MS,
                fault: 1,
                op: Op::Read,
                blocks: (9, 9),
                action: Action::Error,
                written: false,
            },
            Faulted {
                cycle: 8 * MS,
                fault: 2,
                op: Op::Write,
                blocks: (3, 3),
                action: Action::Error,
                written: false,
            },
        ]
    );
    assert_eq!((card.stats.faults, card.stats.blocks_written), (2, 1));
}

#[test]
fn a_delayed_read_holds_its_block_back_on_the_bus_clock() {
    let mut card = card(2);
    init(&mut card);
    card.install(rule(1, Op::Read, Action::Delay(2_000_000), None, None));
    card.advance(10 * MS);
    let answer = after_r1(command(&mut card, 17, 5, 10));
    assert!(answer.iter().all(|&b| b == 0xff), "{answer:?}");
    // however many bytes the host clocks meanwhile
    assert_eq!(xfer(&mut card, &[0xff; 600]), vec![0xff; 600]);
    card.advance(11 * MS);
    assert_eq!(xfer(&mut card, &[0xff; 8]), [0xff; 8]);
    card.advance(12 * MS);
    let answer = xfer(&mut card, &[0xff; 8]);
    assert_eq!(answer[..2], [0xff, START_BLOCK]);
    assert_eq!(data_block(&mut card, answer, BLOCK)[7], 5);
    // a command ends a read that waits, as it ends one under way
    command(&mut card, 17, 6, 10);
    card.advance(20 * MS);
    let answer = command(&mut card, 13, 0, 4);
    assert_eq!(r1(&answer), (1, 0));
    assert_eq!(xfer(&mut card, &[0xff; 8]), [0xff; 8]);
}

#[test]
fn each_block_of_a_multiple_block_read_is_one_operation() {
    let mut card = card(2);
    init(&mut card);
    // the second block fails, then the rule is spent
    card.install(rule(1, Op::Read, Action::Error, Some((8, 8)), Some(1)));
    let answer = command(&mut card, 18, 7, 16);
    assert_eq!(data_block(&mut card, after_r1(answer), BLOCK)[7], 7);
    card.advance(5 * MS);
    assert_eq!(xfer(&mut card, &[0xff; 2]), [0xff; 2], "after the CRC");
    card.advance(6 * MS - 1);
    assert_eq!(xfer(&mut card, &[0xff]), [0xff]);
    card.advance(6 * MS);
    assert_eq!(xfer(&mut card, &[0xff; 4]), [ERROR_ECC, 0xff, 0xff, 0xff]);
    let faulted = card.take_faulted();
    assert_eq!(faulted.len(), 1);
    assert_eq!(faulted[0].blocks, (8, 8));
    assert_eq!(faulted[0].cycle, 5 * MS);
}

#[test]
fn stopping_a_failed_read_cancels_the_token_but_keeps_the_hit() {
    for stop in [Some(12), Some(0), None] {
        let mut card = card(2);
        init(&mut card);
        card.install(rule(1, Op::Read, Action::Error, None, Some(1)));
        assert_eq!(after_r1(command(&mut card, 18, 7, 10)), [0xff; 8]);
        card.advance(MS / 2);
        if let Some(cmd) = stop {
            assert_eq!(
                r1(&command(&mut card, cmd, 0, 9)).1,
                if cmd == 0 { IDLE } else { 0 }
            );
        } else {
            assert_eq!(card.power_off(0), None);
        }
        assert!(card.access.is_none());
        card.advance(MS);
        assert_eq!(xfer(&mut card, &[0xff; 8]), [0xff; 8]);
        assert_eq!(card.take_faulted().len(), 1);
    }
}

/// What `sdspi` clocks for `blocks` blocks of a CMD18: the last block's CRC with no byte after it,
/// the others' with the two bytes where it looks for the next start token.
fn read_blocks(card: &mut SdCard, lba: u32, blocks: usize) -> Vec<Vec<u8>> {
    let mut answer = after_r1(command(card, 18, lba, 8));
    (0..blocks)
        .map(|i| {
            let block = data_block(card, std::mem::take(&mut answer), BLOCK);
            if i + 1 < blocks {
                answer = xfer(card, &[0xff; 2]);
            }
            block
        })
        .collect()
}

#[test]
fn a_rule_is_not_met_by_the_block_a_cmd12_ends_before_it_begins() {
    let mut card = card(2);
    init(&mut card);
    // on the block right after the read, which the host never asks for
    card.install(rule(1, Op::Read, Action::Error, Some((8, 8)), Some(1)));
    let blocks = read_blocks(&mut card, 6, 2);
    assert_eq!((blocks[0][7], blocks[1][7]), (6, 7));
    assert_eq!(r1(&command(&mut card, 12, 0, 9)).1, 0);
    assert!(card.take_faulted().is_empty());
    assert_eq!(card.stats.faults, 0);
    // it is still there for the read of that block
    let answer = after_r1(command(&mut card, 17, 8, 10));
    assert_eq!(answer, [0xff; 8]);
    card.advance(MS);
    assert_eq!(xfer(&mut card, &[0xff]), [ERROR_ECC]);
    assert_eq!(card.take_faulted()[0].blocks, (8, 8));

    // and a lasting one meets as many blocks as the host read
    card.install(rule(2, Op::Read, Action::Delay(1), None, None));
    card.advance(MS);
    let blocks = {
        let mut answer = after_r1(command(&mut card, 18, 3, 8));
        card.advance(2 * MS);
        answer.extend(xfer(&mut card, &[0xff; 8]));
        let start = answer.iter().position(|&b| b == START_BLOCK).unwrap();
        data_block(&mut card, answer.split_off(start), BLOCK)
    };
    assert_eq!(blocks[7], 3);
    command(&mut card, 12, 0, 9);
    let faulted = card.take_faulted();
    assert_eq!(faulted.len(), 1, "{faulted:?}");
    assert_eq!(faulted[0].blocks, (3, 3));
}

#[test]
fn a_delayed_write_keeps_the_card_busy_and_deaf_until_it_is_done() {
    let mut card = card(2);
    init(&mut card);
    card.install(rule(4, Op::Write, Action::Delay(3_000_000), None, Some(1)));
    card.advance(MS);
    let data = [0x77; BLOCK];
    command(&mut card, 24, 2, 10);
    assert_eq!(
        write_block(&mut card, START_BLOCK, &data, crc16(&data)),
        DATA_ACCEPTED
    );
    // written at once: the busy is time only
    assert_eq!(card.stats.blocks_written, 1);
    assert_eq!(xfer(&mut card, &[0xff; 3]), [BUSY; 3]);
    // a command meanwhile is not heard, and MISO stays low
    let busy = card.transfer(pins(true), &frame(13, 0), 6);
    assert_eq!(busy, [BUSY; 6]);
    // deselected, the card lets go of MISO
    assert_eq!(card.transfer(pins(false), &[0xff; 2], 2), [0xff; 2]);
    card.advance(4 * MS - 1);
    assert_eq!(xfer(&mut card, &[0xff]), [BUSY]);
    card.advance(4 * MS);
    assert_eq!(xfer(&mut card, &[0xff; 2]), [0xff; 2]);
    let answer = command(&mut card, 17, 2, 10);
    assert_eq!(data_block(&mut card, after_r1(answer), BLOCK), data);
    let faulted = card.take_faulted();
    assert_eq!(faulted.len(), 1);
    assert_eq!(
        (faulted[0].cycle, faulted[0].action, faulted[0].written),
        (MS, Action::Delay(3_000_000), true)
    );
    // spent: the next write is not busy
    command(&mut card, 24, 2, 10);
    write_block(&mut card, START_BLOCK, &data, crc16(&data));
    assert_eq!(xfer(&mut card, &[0xff; 2]), [0xff; 2]);
}

#[test]
fn a_failed_block_of_a_multiple_block_write_waits_for_the_stop_token() {
    let mut card = card(2);
    init(&mut card);
    card.install(rule(1, Op::Write, Action::Error, Some((11, 11)), Some(1)));
    command(&mut card, 25, 10, 10);
    let responses: Vec<u8> = (0..3u8)
        .map(|n| {
            let data = [n + 1; BLOCK];
            write_block(&mut card, START_MULTI_WRITE, &data, crc16(&data))
        })
        .collect();
    // the card stays at block 11 after the error, as for an image it cannot write
    assert_eq!(responses, [DATA_ACCEPTED, DATA_WRITE_ERROR, DATA_ACCEPTED]);
    card.transfer(pins(true), &[STOP_TRAN, 0xff], 0);
    for (lba, first) in [(10, 1), (11, 3)] {
        let answer = command(&mut card, 17, lba, 10);
        assert_eq!(data_block(&mut card, after_r1(answer), BLOCK)[0], first);
    }
}

#[test]
fn an_erase_meets_a_rule_on_any_block_of_its_range_and_is_busy_after_its_r1() {
    let mut card = card(2);
    init(&mut card);
    card.install(rule(
        1,
        Op::Erase,
        Action::Delay(1_000_000),
        Some((6, 9)),
        None,
    ));
    command(&mut card, 32, 2, 8);
    command(&mut card, 33, 6, 8);
    let answer = command(&mut card, 38, 0, 8);
    let (at, r1) = r1(&answer);
    assert_eq!(r1, 0);
    assert!(answer[at + 1..].iter().all(|&b| b == BUSY), "{answer:?}");
    card.advance(MS);
    assert_eq!(xfer(&mut card, &[0xff; 2]), [0xff; 2]);
    let faulted = card.take_faulted();
    assert_eq!(
        (faulted[0].fault, faulted[0].blocks, faulted[0].written),
        (1, (2, 6), true)
    );
    let answer = command(&mut card, 17, 2, 10);
    assert_eq!(
        data_block(&mut card, after_r1(answer), BLOCK)[7],
        0,
        "erased"
    );
}

#[test]
fn the_rule_given_last_applies_and_cleared_rules_apply_no_more() {
    let mut card = card(2);
    init(&mut card);
    card.install(rule(1, Op::Read, Action::Delay(1), None, None));
    card.install(rule(2, Op::Read, Action::Error, Some((0, 3)), Some(1)));
    let read = |card: &mut SdCard, lba| {
        command(card, 17, lba, 10);
        xfer(card, &[0xff; BLOCK + 8]);
        card.take_faulted()[0].fault
    };
    assert_eq!(read(&mut card, 2), 2, "the later rule");
    assert_eq!(read(&mut card, 2), 1, "the later one is spent");
    assert_eq!(read(&mut card, 9), 1);
    card.clear(Some(&[1, 7]));
    command(&mut card, 17, 2, 10);
    assert!(card.take_faulted().is_empty());
    card.install(rule(3, Op::Read, Action::Error, None, None));
    card.install(rule(4, Op::Write, Action::Error, None, None));
    card.clear(None);
    command(&mut card, 17, 2, 10);
    assert!(card.take_faulted().is_empty());
}

/// Every byte the card answers to a fixed exchange from `init` on, at fixed bus cycles: a write,
/// a multiple block write, reads of the blocks written, a multiple block read and an erase.
fn exchange(card: &mut SdCard) -> Vec<Vec<u8>> {
    let mut out = Vec::new();
    let mut send = |card: &mut SdCard, cycle: u64, tx: &[u8]| {
        card.advance(cycle);
        out.push(xfer(card, tx));
    };
    let with = |index, arg| {
        let mut tx = frame(index, arg).to_vec();
        tx.resize(16, 0xff);
        tx
    };
    let block = |token: u8, fill: u8| {
        let data = [fill; BLOCK];
        let mut tx = vec![token];
        tx.extend(data);
        tx.extend(crc16(&data).to_be_bytes());
        tx.extend([0xff; 4]);
        tx
    };
    send(card, MS, &with(24, 3));
    send(card, MS, &block(START_BLOCK, 0x33));
    send(card, 2 * MS, &with(25, 10));
    send(card, 2 * MS, &block(START_MULTI_WRITE, 0x10));
    send(card, 2 * MS, &block(START_MULTI_WRITE, 0x11));
    send(card, 2 * MS, &[STOP_TRAN, 0xff, 0xff, 0xff]);
    for (n, lba) in [3, 10, 11].into_iter().enumerate() {
        send(card, (3 + n as u64) * MS, &with(17, lba));
        send(card, (3 + n as u64) * MS, &[0xff; BLOCK + 8]);
    }
    send(card, 7 * MS, &with(18, 2));
    send(card, 7 * MS, &[0xff; 2 * (BLOCK + 4) + 8]);
    send(card, 7 * MS, &with(12, 0));
    send(card, 8 * MS, &with(32, 5));
    send(card, 8 * MS, &with(33, 6));
    send(card, 8 * MS, &with(38, 0));
    send(card, 9 * MS, &with(17, 5));
    send(card, 9 * MS, &[0xff; BLOCK + 8]);
    out
}

/// A card as `card(units)` makes it, on an image the test can read whole afterwards.
fn shared_card(units: u64) -> (SdCard, Rc<RefCell<Vec<u8>>>) {
    let mut image = vec![0; (units * UNIT) as usize];
    for (n, block) in image.chunks_mut(BLOCK).enumerate() {
        block[..8].copy_from_slice(&(n as u64).to_be_bytes());
    }
    let image = Rc::new(RefCell::new(image));
    let store = Box::new(SharedStore(image.clone()));
    (SdCard::new(WIRING, store).unwrap(), image)
}

#[test]
fn a_rule_that_observes_changes_nothing_and_reports_what_it_meets() {
    let (mut plain, plain_image) = shared_card(2);
    init(&mut plain);
    let without = exchange(&mut plain);
    let (mut card, image) = shared_card(2);
    init(&mut card);
    card.install(rule(1, Op::Write, Action::Observe, None, None));
    card.install(rule(2, Op::Read, Action::Observe, Some((3, 10)), None));
    card.install(rule(3, Op::Erase, Action::Observe, None, Some(1)));
    // the same answers, byte for byte and at the same cycles, and the same image, whole
    assert_eq!(exchange(&mut card), without);
    assert!(
        *image.borrow() == *plain_image.borrow(),
        "the images differ"
    );
    let block = |n: usize| image.borrow()[n * BLOCK..(n + 1) * BLOCK].to_vec();
    assert_eq!(
        (block(5), block(6)),
        (vec![0; BLOCK], vec![0; BLOCK]),
        "erased"
    );
    assert_eq!(block(10), vec![0x10; BLOCK], "written");
    let met: Vec<_> = card
        .take_faulted()
        .into_iter()
        .map(|f| (f.cycle, f.fault, f.op, f.blocks, f.action, f.written))
        .collect();
    let observe = Action::Observe;
    assert_eq!(
        met,
        [
            (MS, 1, Op::Write, (3, 3), observe, true),
            (2 * MS, 1, Op::Write, (10, 10), observe, true),
            (2 * MS, 1, Op::Write, (11, 11), observe, true),
            (3 * MS, 2, Op::Read, (3, 3), observe, false),
            (4 * MS, 2, Op::Read, (10, 10), observe, false),
            // blocks 2 and 11 are out of its range; the CMD18's 3 and 4 are in it
            (7 * MS, 2, Op::Read, (3, 3), observe, false),
            (7 * MS, 2, Op::Read, (4, 4), observe, false),
            (8 * MS, 3, Op::Erase, (5, 6), observe, true),
            (9 * MS, 2, Op::Read, (5, 5), observe, false),
        ]
    );
    assert_eq!((card.stats.faults, card.stats.observed), (0, 9));
    assert_eq!(
        plain.stats,
        Stats {
            observed: 0,
            ..card.stats
        }
    );
}

#[test]
fn every_rule_that_observes_an_operation_reports_it_beside_the_one_that_acts() {
    let mut card = card(2);
    init(&mut card);
    card.install(rule(1, Op::Write, Action::Observe, None, Some(2)));
    card.install(rule(2, Op::Write, Action::Error, Some((3, 3)), Some(1)));
    // given after the error: it does not take the write away from it
    card.install(rule(3, Op::Write, Action::Observe, Some((3, 3)), None));
    let data = [0x44; BLOCK];
    let write = |card: &mut SdCard, lba| {
        command(card, 24, lba, 10);
        write_block(card, START_BLOCK, &data, crc16(&data))
    };
    assert_eq!(write(&mut card, 3), DATA_WRITE_ERROR);
    let met = |card: &mut SdCard| -> Vec<_> {
        card.take_faulted()
            .into_iter()
            .map(|f| (f.fault, f.action, f.written))
            .collect()
    };
    assert_eq!(
        met(&mut card),
        [
            (1, Action::Observe, false),
            (2, Action::Error, false),
            (3, Action::Observe, false),
        ],
        "each rule its own, in the order given; the observers see the write fail"
    );
    assert_eq!(write(&mut card, 3), DATA_ACCEPTED, "the error is spent");
    assert_eq!(
        met(&mut card),
        [(1, Action::Observe, true), (3, Action::Observe, true)]
    );
    // the first observer is spent, the other is on block 3 only
    assert_eq!(write(&mut card, 4), DATA_ACCEPTED);
    assert!(card.take_faulted().is_empty());
    assert_eq!((card.stats.faults, card.stats.observed), (1, 2));
    // a delay applies under an observer as without it
    card.install(rule(4, Op::Write, Action::Delay(1_000_000), None, Some(1)));
    card.install(rule(5, Op::Write, Action::Observe, None, None));
    assert_eq!(write(&mut card, 5), DATA_ACCEPTED);
    assert_eq!(xfer(&mut card, &[0xff; 2]), [BUSY; 2]);
    assert_eq!(
        met(&mut card),
        [
            (4, Action::Delay(1_000_000), true),
            (5, Action::Observe, true)
        ]
    );
}

#[test]
fn a_power_cut_ends_a_delay_and_leaves_the_rules() {
    let mut card = card(2);
    init(&mut card);
    card.install(rule(1, Op::Write, Action::Delay(3_000_000), None, Some(2)));
    card.install(rule(
        2,
        Op::Read,
        Action::Delay(3_000_000),
        Some((5, 5)),
        Some(2),
    ));
    let data = [0x77; BLOCK];
    command(&mut card, 24, 2, 10);
    write_block(&mut card, START_BLOCK, &data, crc16(&data));
    assert_eq!(xfer(&mut card, &[0xff]), [BUSY]);
    assert_eq!(card.power_off(0), None);
    // no longer busy at the same instant: the card answers its CMD0 and is initialised again
    init(&mut card);
    command(&mut card, 17, 5, 10);
    assert_eq!(card.take_faulted().len(), 2);
    assert_eq!(card.power_off(0), None);
    init(&mut card);
    // the read that waited is gone with the power, and the rules are as they were, one use left
    assert_eq!(xfer(&mut card, &[0xff; 8]), [0xff; 8]);
    command(&mut card, 17, 5, 10);
    command(&mut card, 24, 2, 10);
    write_block(&mut card, START_BLOCK, &data, crc16(&data));
    let faulted: Vec<_> = card.take_faulted().iter().map(|f| f.fault).collect();
    assert_eq!(faulted, [2, 1]);
    assert!(card.faults.is_empty(), "both spent");
}

#[test]
fn rules_stay_through_a_change_of_card_and_a_delay_goes_with_the_card() {
    let mut slot = Slot::new(WIRING);
    let store = || Box::new(MemStore(vec![0; UNIT as usize]));
    slot.insert("a", store()).unwrap();
    slot.advance(MS);
    slot.install(rule(1, Op::Write, Action::Delay(3_000_000), None, Some(1)));
    slot.install(rule(2, Op::Read, Action::Error, None, None));
    let card = slot.card.as_mut().unwrap();
    init(card);
    let data = [0x77; BLOCK];
    command(card, 24, 2, 10);
    write_block(card, START_BLOCK, &data, crc16(&data));
    assert_eq!(xfer(card, &[0xff]), [BUSY]);
    assert_eq!(slot.take_faulted().len(), 1);
    assert_eq!(slot.remove(MS).unwrap().lost, None);
    // a rule given with the slot empty, and one cleared then, reach the next card too
    slot.install(rule(3, Op::Erase, Action::Delay(1), None, None));
    slot.clear(Some(&[3]));
    assert!(slot.take_faulted().is_empty());
    slot.advance(2 * MS);
    slot.insert("b", store()).unwrap();
    let card = slot.card.as_mut().unwrap();
    // not busy, though the delay had 2 ms to go: that card is out
    init(card);
    let answer = after_r1(command(card, 17, 5, 10));
    assert_eq!(answer, [0xff; 8]);
    card.advance(3 * MS);
    assert_eq!(xfer(card, &[0xff]), [ERROR_ECC], "rule 2, on the new card");
    let faulted = slot.take_faulted();
    assert_eq!(
        (faulted[0].fault, faulted[0].cycle),
        (2, 2 * MS),
        "on the slot's clock"
    );
    assert_eq!(
        slot.card.as_ref().unwrap().faults.len(),
        1,
        "rule 1 spent, rule 3 cleared"
    );
    assert_eq!(slot.stats().faults, 2, "counted over both cards");
}

#[test]
fn cleared_rules_act_no_more_but_a_running_delay_runs_out() {
    let mut card = card(2);
    init(&mut card);
    card.install(rule(1, Op::Write, Action::Delay(1_000_000), None, None));
    card.install(rule(2, Op::Read, Action::Delay(1_000_000), None, None));
    let data = [0x33; BLOCK];
    command(&mut card, 24, 3, 10);
    write_block(&mut card, START_BLOCK, &data, crc16(&data));
    card.clear(None);
    assert_eq!(xfer(&mut card, &[0xff; 2]), [BUSY; 2], "still programming");
    card.advance(MS);
    assert_eq!(xfer(&mut card, &[0xff; 2]), [0xff; 2]);
    assert_eq!(card.take_faulted().len(), 1);
    // a read the rule met, before the rule goes
    card.install(rule(3, Op::Read, Action::Delay(1_000_000), None, None));
    let answer = after_r1(command(&mut card, 17, 3, 8));
    assert!(answer.iter().all(|&b| b == 0xff), "{answer:?}");
    card.clear(Some(&[3]));
    assert_eq!(xfer(&mut card, &[0xff; 8]), [0xff; 8], "still waiting");
    card.advance(2 * MS);
    let answer = xfer(&mut card, &[0xff; 8]);
    assert_eq!(data_block(&mut card, answer, BLOCK), data);
    assert_eq!(card.take_faulted().len(), 1);
    // Clearing a lasting rule leaves the pending error due at its original time.
    card.install(rule(4, Op::Read, Action::Error, None, None));
    assert_eq!(after_r1(command(&mut card, 17, 3, 10)), [0xff; 8]);
    card.advance(2 * MS + MS / 2);
    card.clear(Some(&[4]));
    assert_eq!(xfer(&mut card, &[0xff; 2]), [0xff; 2]);
    card.advance(3 * MS);
    assert_eq!(xfer(&mut card, &[0xff; 2]), [ERROR_ECC, 0xff]);
    assert_eq!(card.take_faulted().len(), 1);
    // and with no rule left, nothing more waits or is reported
    let answer = after_r1(command(&mut card, 17, 3, 8));
    assert_eq!(answer[..2], [0xff, START_BLOCK]);
    assert!(card.take_faulted().is_empty());
}

#[test]
fn each_next_block_of_cmd18_waits_from_where_the_host_clocks_on_for_it() {
    let mut card = card(2);
    init(&mut card);
    card.install(rule(1, Op::Read, Action::Delay(1_000_000), None, None));
    let answer = after_r1(command(&mut card, 18, 7, 2));
    assert!(answer.iter().all(|&b| b == 0xff), "{answer:?}");
    card.advance(MS);
    let answer = xfer(&mut card, &[0xff; 2]);
    assert_eq!(data_block(&mut card, answer, BLOCK)[7], 7);
    card.advance(10 * MS);
    assert_eq!(
        xfer(&mut card, &[0xff; 2]),
        [0xff; 2],
        "block 8 begins here"
    );
    card.advance(11 * MS - 1);
    assert_eq!(xfer(&mut card, &[0xff; 2]), [0xff; 2]);
    card.advance(11 * MS);
    let answer = xfer(&mut card, &[0xff; 2]);
    assert_eq!(data_block(&mut card, answer, BLOCK)[7], 8);
    command(&mut card, 12, 0, 9);
    let faulted: Vec<_> = card
        .take_faulted()
        .iter()
        .map(|f| (f.blocks.0, f.cycle))
        .collect();
    assert_eq!(faulted, [(7, 0), (8, 10 * MS)]);
}

#[test]
fn a_chip_reset_in_a_cmd18_uses_up_no_rule_when_the_host_starts_again_with_cmd0() {
    let mut card = card(2);
    init(&mut card);
    card.install(rule(1, Op::Read, Action::Error, Some((8, 8)), Some(1)));
    let blocks = read_blocks(&mut card, 7, 1);
    assert_eq!(blocks[0][7], 7);
    // the chip resets and the card keeps its power: the driver clocks with CS high, then CMD0
    assert_eq!(card.transfer(pins(false), &[0xff; 10], 10), [0xff; 10]);
    assert_eq!(r1(&command(&mut card, 0, 0, 8)).1, IDLE);
    assert!(card.take_faulted().is_empty());
    // still there for the read of that block, once the driver has initialised the card again
    command(&mut card, 8, 0x1aa, 8);
    for _ in 0..=INIT_POLLS {
        command(&mut card, 55, 0, 8);
        command(&mut card, 41, OCR_CCS, 8);
    }
    let answer = after_r1(command(&mut card, 17, 8, 10));
    assert_eq!(answer, [0xff; 8]);
    card.advance(MS);
    assert_eq!(xfer(&mut card, &[0xff]), [ERROR_ECC]);
    assert_eq!(card.take_faulted().len(), 1);
}

#[test]
fn a_transaction_that_only_waited_says_when_the_card_answers() {
    let mut card = card(2);
    init(&mut card);
    assert_eq!(card.waiting_until(), None, "no delay, no wait");
    card.install(rule(1, Op::Read, Action::Delay(2_000_000), None, Some(1)));
    card.install(rule(2, Op::Write, Action::Delay(3_000_000), None, Some(1)));
    card.advance(10 * MS);
    // the command's own transaction brings its R1, whatever follows it
    command(&mut card, 17, 5, 10);
    assert_eq!(card.waiting_until(), None);
    xfer(&mut card, &[0xff; 8]);
    assert_eq!(card.waiting_until(), Some(12 * MS));
    // one that reads nothing, has another device's CS, or no MISO, polls nothing
    card.transfer(pins(true), &[0xff; 8], 0);
    assert_eq!(card.waiting_until(), None);
    card.transfer(pins(false), &[0xff; 8], 8);
    assert_eq!(card.waiting_until(), None);
    let unrouted = SpiPins {
        miso: None,
        ..pins(true)
    };
    card.transfer(unrouted, &[0xff; 8], 8);
    assert_eq!(card.waiting_until(), None);
    // nor does the transaction that brings the answer
    card.advance(12 * MS);
    let answer = xfer(&mut card, &[0xff; 8]);
    assert_eq!(card.waiting_until(), None);
    data_block(&mut card, answer, BLOCK);
    assert_eq!(card.waiting_until(), None);
    // a write's busy
    let data = [0x77; BLOCK];
    command(&mut card, 24, 2, 10);
    write_block(&mut card, START_BLOCK, &data, crc16(&data));
    xfer(&mut card, &[0xff]);
    assert_eq!(card.waiting_until(), Some(15 * MS));
    card.advance(15 * MS);
    xfer(&mut card, &[0xff]);
    assert_eq!(card.waiting_until(), None);
}

#[test]
fn a_command_to_a_card_that_waits_is_no_poll_unless_the_card_is_deaf() {
    let mut card = card(2);
    init(&mut card);
    card.install(rule(1, Op::Read, Action::Delay(2_000_000), None, None));
    card.install(rule(2, Op::Write, Action::Delay(3_000_000), None, None));
    command(&mut card, 17, 5, 10);
    let now = card.now;
    assert_eq!(card.delayed_until(), Some(now + 2 * MS));
    // it ends the read
    xfer(&mut card, &frame(13, 0));
    assert_eq!(card.waiting_until(), None);
    assert_eq!(card.delayed_until(), None);
    xfer(&mut card, &[0xff; 8]);
    let data = [0x77; BLOCK];
    command(&mut card, 24, 2, 10);
    write_block(&mut card, START_BLOCK, &data, crc16(&data));
    let now = card.now;
    // a busy card hears none
    xfer(&mut card, &frame(13, 0));
    assert_eq!(card.waiting_until(), Some(now + 3 * MS));
    // another device's transaction polls nothing, and the card is as busy as before
    card.transfer(pins(false), &[0xff; 8], 8);
    assert_eq!(card.waiting_until(), None);
    assert_eq!(card.delayed_until(), Some(now + 3 * MS));
    card.advance(now + 3 * MS);
    assert_eq!(card.delayed_until(), None);
}

/// Writes `fill` to block `lba` with CMD24.
fn write_single(card: &mut SdCard, lba: u32, fill: u8) -> u8 {
    assert_eq!(r1(&command(card, 24, lba, 10)).1, 0);
    let data = [fill; BLOCK];
    write_block(card, START_BLOCK, &data, crc16(&data))
}

/// The block at `lba`, read with CMD17 at `at`; `None` for the error token, 1 ms later.
fn read_single(card: &mut SdCard, lba: u32, at: u64) -> Option<Vec<u8>> {
    card.advance(at);
    let answer = after_r1(command(card, 17, lba, 10));
    if answer.contains(&START_BLOCK) {
        return Some(data_block(card, answer, BLOCK));
    }
    assert!(answer.iter().all(|&b| b == 0xff), "{answer:?}");
    card.advance(at + MS);
    assert_eq!(xfer(card, &[0xff; 2]), [ERROR_ECC, 0xff]);
    None
}

fn block_of(image: &Rc<RefCell<Vec<u8>>>, n: usize) -> Vec<u8> {
    image.borrow()[n * BLOCK..(n + 1) * BLOCK].to_vec()
}

#[test]
fn a_power_cut_inside_the_delay_leaves_the_old_block_where_the_rule_says_so() {
    for (cut, left) in [
        (MS, Some(Left::Old)),
        (4 * MS - 1, Some(Left::Old)),
        // at its end, and after it, the block is programmed
        (4 * MS, None),
        (5 * MS, None),
    ] {
        let (mut card, image) = shared_card(1);
        let before = image.borrow().clone();
        init(&mut card);
        card.install(losing(7, Left::Old, None));
        card.advance(MS);
        assert_eq!(write_single(&mut card, 3, 0x77), DATA_ACCEPTED);
        assert_eq!(block_of(&image, 3), [0x77; BLOCK], "in the image at once");
        // nobody polls: the card's last transaction is at 1 ms whenever the power goes
        let lost = left.map(|left| Lost {
            fault: 7,
            block: 3,
            left,
        });
        assert_eq!(card.power_off(cut), lost, "cut at {cut}");
        if left.is_some() {
            assert!(*image.borrow() == before, "the image as before the write");
        } else {
            assert_eq!(block_of(&image, 3), [0x77; BLOCK]);
        }
        // lost once: a second cut finds nothing under way
        assert_eq!(card.power_off(cut), None);
        init(&mut card);
        let read = read_single(&mut card, 3, 6 * MS).expect("readable");
        assert_eq!(read, block_of(&image, 3));
        assert_eq!(card.take_faulted().len(), 1);
    }
}

#[test]
fn a_cut_leaves_the_new_block_without_power_loss_and_the_rule_that_acts_decides() {
    let (mut card, image) = shared_card(1);
    init(&mut card);
    card.install(losing(1, Left::Old, None));
    card.install(rule(2, Op::Write, Action::Delay(3_000_000), None, Some(1)));
    card.install(rule(3, Op::Write, Action::Observe, None, None));
    write_single(&mut card, 3, 0x77);
    assert_eq!(card.power_off(1), None, "rule 2, given last, applied");
    assert_eq!(block_of(&image, 3), [0x77; BLOCK]);
    init(&mut card);
    write_single(&mut card, 4, 0x78);
    // the write keeps what it met, though the rule is gone
    card.clear(None);
    let lost = card.power_off(1).unwrap();
    assert_eq!((lost.fault, lost.block, lost.left), (1, 4, Left::Old));
    assert_eq!(block_of(&image, 4)[7], 4);
}

#[test]
fn a_cut_in_an_erase_loses_no_block_of_a_write_before_it() {
    let (mut card, image) = shared_card(1);
    init(&mut card);
    card.install(losing(1, Left::Old, None));
    card.install(rule(2, Op::Erase, Action::Delay(3_000_000), None, None));
    write_single(&mut card, 3, 0x77);
    card.advance(3 * MS);
    for (index, lba) in [(32, 5), (33, 6), (38, 0)] {
        assert_eq!(r1(&command(&mut card, index, lba, 8)).1, 0);
    }
    assert_eq!(xfer(&mut card, &[0xff]), [BUSY]);
    assert_eq!(card.power_off(4 * MS), None);
    assert_eq!(block_of(&image, 3), [0x77; BLOCK]);
    assert_eq!(block_of(&image, 5), [0; BLOCK]);
}

#[test]
fn a_cut_in_a_multiple_block_write_loses_only_the_block_under_way() {
    for left in [Left::Old, Left::Unreadable] {
        let (mut card, image) = shared_card(1);
        init(&mut card);
        card.install(losing(1, left, None));
        assert_eq!(r1(&command(&mut card, 25, 10, 10)).1, 0);
        for n in 0..3u8 {
            card.advance(u64::from(n) * 3 * MS);
            let data = [0x50 + n; BLOCK];
            let response = write_block(&mut card, START_MULTI_WRITE, &data, crc16(&data));
            assert_eq!(response, DATA_ACCEPTED);
        }
        let lost = card.power_off(7 * MS).unwrap();
        assert_eq!((lost.block, lost.left), (12, left));
        init(&mut card);
        for n in 0..2u8 {
            let read = read_single(&mut card, 10 + u32::from(n), 8 * MS);
            assert_eq!(read.unwrap(), [0x50 + n; BLOCK]);
        }
        let last = read_single(&mut card, 12, 9 * MS);
        assert_eq!(last.map(|b| b[7]), (left == Left::Old).then_some(12));
        assert_eq!(block_of(&image, 13)[7], 13);
    }
}

#[test]
fn an_unreadable_block_fails_each_read_until_it_is_written_or_erased() {
    let (mut card, _image) = shared_card(1);
    init(&mut card);
    card.install(losing(1, Left::Unreadable, Some(1)));
    write_single(&mut card, 3, 0x77);
    let lost = card.power_off(MS).unwrap();
    assert_eq!((lost.block, lost.left), (3, Left::Unreadable));
    init(&mut card);
    card.take_faulted();
    let errors = card.stats.errors;
    assert_eq!(read_single(&mut card, 3, 2 * MS), None);
    assert!(read_single(&mut card, 2, 4 * MS).is_some(), "only that one");
    // it outlives another cut, and a multiple block read ends there
    assert_eq!(card.power_off(5 * MS), None);
    init(&mut card);
    card.advance(6 * MS);
    let answer = command(&mut card, 18, 2, 16);
    assert_eq!(
        data_block(&mut card, after_r1(answer), BLOCK)[7],
        2,
        "the block before"
    );
    assert_eq!(xfer(&mut card, &[0xff; 4]), [0xff; 4]);
    card.advance(7 * MS);
    assert_eq!(xfer(&mut card, &[0xff; 4]), [ERROR_ECC, 0xff, 0xff, 0xff]);
    // no rule met it, and the image has no error
    assert!(card.take_faulted().is_empty());
    assert_eq!(card.stats.errors, errors);
    // a failed write leaves it as it is, a good one makes it readable
    card.install(rule(2, Op::Write, Action::Error, None, Some(1)));
    assert_eq!(write_single(&mut card, 3, 0x78), DATA_WRITE_ERROR);
    assert_eq!(read_single(&mut card, 3, 8 * MS), None);
    assert_eq!(write_single(&mut card, 3, 0x79), DATA_ACCEPTED);
    assert_eq!(read_single(&mut card, 3, 10 * MS).unwrap(), [0x79; BLOCK]);
    // and so does an erase
    card.install(losing(3, Left::Unreadable, Some(1)));
    write_single(&mut card, 3, 0x7a);
    assert!(card.power_off(11 * MS).is_some());
    init(&mut card);
    assert_eq!(read_single(&mut card, 3, 12 * MS), None);
    for (index, lba) in [(32, 3), (33, 3), (38, 0)] {
        command(&mut card, index, lba, 8);
    }
    assert_eq!(read_single(&mut card, 3, 14 * MS).unwrap(), [0; BLOCK]);
}

#[test]
fn a_delayed_read_of_an_unreadable_block_fails_when_the_delay_is_over() {
    let mut card = card(1);
    init(&mut card);
    card.install(losing(1, Left::Unreadable, None));
    card.install(rule(2, Op::Read, Action::Delay(3_000_000), None, None));
    write_single(&mut card, 3, 0x77);
    assert!(card.power_off(1).is_some());
    init(&mut card);
    command(&mut card, 17, 3, 10);
    card.advance(3 * MS - 1);
    assert_eq!(xfer(&mut card, &[0xff; 2]), [0xff; 2]);
    card.advance(3 * MS);
    assert_eq!(xfer(&mut card, &[0xff; 2]), [ERROR_ECC, 0xff]);
}

#[test]
fn a_cut_write_over_an_unreadable_block_leaves_it_unreadable_where_the_old_block_stays() {
    let mut card = card(1);
    init(&mut card);
    card.install(losing(1, Left::Unreadable, Some(1)));
    write_single(&mut card, 3, 0x77);
    assert!(card.power_off(1).is_some());
    init(&mut card);
    card.install(losing(2, Left::Old, Some(1)));
    write_single(&mut card, 3, 0x78);
    assert_eq!(card.power_off(1).unwrap().left, Left::Old);
    init(&mut card);
    assert_eq!(read_single(&mut card, 3, MS), None, "as before the write");
}

#[test]
fn a_card_taken_out_mid_write_loses_the_block_and_keeps_what_it_cannot_read() {
    for left in [Left::Old, Left::Unreadable] {
        let (card, image) = shared_card(1);
        let store = || Box::new(SharedStore(image.clone()));
        drop(card);
        let mut slot = Slot::new(WIRING);
        slot.insert("a", store()).unwrap();
        slot.install(losing(1, left, Some(1)));
        slot.advance(MS);
        let card = slot.card.as_mut().unwrap();
        init(card);
        write_single(card, 3, 0x77);
        let removed = slot.remove(2 * MS).unwrap();
        let lost = removed.lost.unwrap();
        assert_eq!((lost.fault, lost.block, lost.left), (1, 3, left));
        if left == Left::Old {
            assert_eq!(block_of(&image, 3)[7], 3, "back before the removal is over");
        }
        // another card reads that block, and the same one put back does as it was left
        for (image, readable) in [("b", true), ("a", left == Left::Old), ("b", true)] {
            slot.insert(image, store()).unwrap();
            let card = slot.card.as_mut().unwrap();
            init(card);
            let read = read_single(card, 3, 3 * MS);
            assert_eq!(read.is_some(), readable, "card {image}, {left:?}");
            assert_eq!(slot.remove(5 * MS).unwrap().lost, None);
        }
    }
}

/// An image that refuses each access while it is told to.
struct FailingStore {
    inner: SharedStore,
    reads: Rc<RefCell<bool>>,
    writes: Rc<RefCell<bool>>,
}

impl SdStore for FailingStore {
    fn len(&self) -> u64 {
        self.inner.len()
    }
    fn read(&mut self, lba: u64, buf: &mut [u8; BLOCK]) -> std::io::Result<()> {
        if *self.reads.borrow() {
            return Err(std::io::Error::other("no read"));
        }
        self.inner.read(lba, buf)
    }
    fn write(&mut self, lba: u64, data: &[u8; BLOCK]) -> std::io::Result<()> {
        if *self.writes.borrow() {
            return Err(std::io::Error::other("no write"));
        }
        self.inner.write(lba, data)
    }
}

#[test]
fn a_block_the_image_does_not_take_is_not_lost() {
    let (_, image) = shared_card(1);
    let (reads, writes) = (Rc::new(RefCell::new(false)), Rc::new(RefCell::new(false)));
    let store = FailingStore {
        inner: SharedStore(image.clone()),
        reads: reads.clone(),
        writes: writes.clone(),
    };
    let mut card = SdCard::new(WIRING, Box::new(store)).unwrap();
    init(&mut card);
    card.install(losing(1, Left::Unreadable, Some(1)));
    card.install(losing(2, Left::Old, Some(3)));
    // the write fails in the image: no busy time, and nothing to lose
    *writes.borrow_mut() = true;
    assert_eq!(write_single(&mut card, 3, 0x77), DATA_WRITE_ERROR);
    assert_eq!(xfer(&mut card, &[0xff]), [0xff], "not busy");
    assert_eq!(card.power_off(1), None);
    *writes.borrow_mut() = false;
    init(&mut card);
    // the old block cannot be kept: the write is refused, and the block stays
    *reads.borrow_mut() = true;
    assert_eq!(write_single(&mut card, 3, 0x77), DATA_WRITE_ERROR);
    *reads.borrow_mut() = false;
    assert_eq!(block_of(&image, 3)[7], 3);
    // the old block cannot go back: the new one stays, and is not said to be lost
    assert_eq!(write_single(&mut card, 3, 0x77), DATA_ACCEPTED);
    *writes.borrow_mut() = true;
    assert_eq!(card.power_off(1), None);
    assert_eq!(block_of(&image, 3), [0x77; BLOCK]);
    *writes.borrow_mut() = false;
    assert_eq!(card.stats.errors, 3);
    // the rule for unreadable blocks reads nothing first
    init(&mut card);
    *reads.borrow_mut() = true;
    assert_eq!(write_single(&mut card, 4, 0x77), DATA_ACCEPTED);
    assert_eq!(card.power_off(1).unwrap().left, Left::Unreadable);
}
