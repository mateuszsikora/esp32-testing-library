use super::*;

fn spec(pointer: u8) -> Spec {
    Spec {
        sda: 8,
        scl: 9,
        address: 0x20,
        pointer,
        contents: None,
    }
}

/// A write of `bytes` to `device`, START to STOP, at `cycle`.
fn write(device: &mut Device, cycle: u64, bytes: &[u8]) -> Option<Transfer> {
    assert!(device.start(cycle, true, false).is_none());
    for &b in bytes {
        device.write(b);
    }
    device.end(cycle)
}

/// A read of `n` bytes from `device`, START to STOP, at `cycle`.
fn read(device: &mut Device, cycle: u64, n: usize) -> (Vec<u8>, Option<Transfer>) {
    assert!(device.start(cycle, true, true).is_none());
    let bytes = (0..n).map(|_| device.read()).collect();
    (bytes, device.end(cycle))
}

#[test]
fn a_device_holds_256_or_65536_cells_by_its_pointer() {
    assert_eq!(cells(0), 256);
    assert_eq!(cells(1), 256);
    assert_eq!(cells(2), 65536);
    assert_eq!(Device::new(&spec(2), &[]).unwrap().size(), 65536);
    let error = Device::new(&spec(1), &[0; 257]).unwrap_err();
    assert_eq!(
        error,
        "the contents of I2C device 0x20 on SDA GPIO 8, SCL GPIO 9 are 257 bytes; one with a \
         1-byte pointer holds 256"
    );
}

#[test]
fn an_8_bit_pointer_selects_the_register_and_reads_and_writes_go_on_from_it() {
    let mut d = Device::new(&spec(1), &[0xa0, 0xa1, 0xa2, 0xa3]).unwrap();
    let wrote = write(&mut d, 7, &[0x10, 1, 2]).unwrap();
    assert_eq!(
        wrote,
        Transfer {
            cycle: 7,
            sda: 8,
            scl: 9,
            address: 0x20,
            read: false,
            register: Some(0x10),
            data: vec![1, 2],
        }
    );
    assert_eq!(d.contents(0x10, 3), [1, 2, 0]);
    // the pointer alone, then a read from it: only the read is a transfer
    assert!(write(&mut d, 8, &[0x01]).is_none());
    let (bytes, done) = read(&mut d, 9, 3);
    assert_eq!(bytes, [0xa1, 0xa2, 0xa3]);
    let done = done.unwrap();
    assert_eq!(
        (done.read, done.register, done.data),
        (true, Some(1), bytes)
    );
    // a read without a pointer goes on from where the last one ended
    assert_eq!(read(&mut d, 10, 1).1.unwrap().register, Some(4));
    assert_eq!((d.writes, d.reads), (1, 2));
}

#[test]
fn a_16_bit_pointer_is_big_endian_and_the_cells_wrap() {
    let mut d = Device::new(&spec(2), &[]).unwrap();
    let wrote = write(&mut d, 1, &[0xff, 0xff, 0xaa, 0xbb]).unwrap();
    assert_eq!(wrote.register, Some(0xffff));
    assert_eq!(d.contents(0xffff, 1), [0xaa]);
    assert_eq!(d.contents(0, 1), [0xbb]);
    assert!(write(&mut d, 2, &[0x12, 0x34]).is_none());
    assert_eq!(read(&mut d, 3, 1).1.unwrap().register, Some(0x1234));
    // half a pointer changes nothing and is no transfer
    assert!(write(&mut d, 4, &[0x00]).is_none());
    assert_eq!(read(&mut d, 5, 1).1.unwrap().register, Some(0x1235));
}

#[test]
fn without_a_pointer_every_transfer_starts_at_cell_0() {
    let mut d = Device::new(&spec(0), &[0x5a, 0x6b]).unwrap();
    let wrote = write(&mut d, 1, &[0x01, 0x02]).unwrap();
    assert_eq!((wrote.register, wrote.data), (None, vec![1, 2]));
    let (bytes, done) = read(&mut d, 2, 3);
    assert_eq!(bytes, [1, 2, 0]);
    assert_eq!(done.unwrap().register, None);
    assert_eq!(read(&mut d, 3, 1).0, [1]);
    // an address-only probe carries nothing
    assert!(write(&mut d, 4, &[]).is_none());
}

#[test]
fn a_start_on_the_bus_ends_the_transfer_under_way() {
    let mut d = Device::new(&spec(1), &[]).unwrap();
    assert!(d.start(1, true, false).is_none());
    d.write(0x02);
    d.write(0x77);
    // a repeated START to another device
    let ended = d.start(5, false, false).unwrap();
    assert_eq!((ended.cycle, ended.data), (5, vec![0x77]));
    assert!(d.end(6).is_none(), "nothing under way");
    // bytes for no transfer of the device's change nothing
    d.write(0x01);
    assert_eq!(d.read(), 0x00);
    assert_eq!(d.contents(2, 1), [0x77]);
}

#[test]
fn the_peers_set_changes_the_cells_and_power_off_restores_the_declared_ones() {
    let mut d = Device::new(&spec(1), &[1, 2, 3]).unwrap();
    d.set(1, &[9, 9]).unwrap();
    assert_eq!(d.contents(0, 4), [1, 9, 9, 0]);
    assert_eq!(
        d.set(255, &[1, 2]).unwrap_err(),
        "register 255 and 2 bytes run past the device's 256 bytes"
    );
    write(&mut d, 1, &[0x40, 7]);
    assert!(d.start(2, true, false).is_none());
    d.write(0x80);
    d.power_off();
    assert!(d.end(3).is_none(), "the transfer under way is gone");
    assert_eq!(d.contents(0, 4), [1, 2, 3, 0]);
    assert_eq!(d.contents(0x40, 1), [0]);
    assert_eq!(read(&mut d, 4, 1).1.unwrap().register, Some(0));
}

#[test]
fn the_devices_find_by_bus_and_address_and_end_what_is_under_way() {
    let mut devices = Devices::default();
    devices.devices.push(Device::new(&spec(1), &[]).unwrap());
    let other = Spec {
        address: 0x21,
        ..spec(0)
    };
    devices.devices.push(Device::new(&other, &[]).unwrap());
    assert!(devices.find(8, 9, 0x21).is_some());
    assert!(devices.find(9, 8, 0x21).is_none());
    devices.devices[1].start(0, true, false);
    devices.devices[1].write(3);
    devices.now = 42;
    let ended = devices.end_all();
    assert_eq!(ended.len(), 1);
    assert_eq!((ended[0].cycle, ended[0].address), (42, 0x21));
}
