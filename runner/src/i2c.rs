//! Register devices on the board's I2C buses (`--i2c-device`, protocol 5.27). esp32sim's I2C
//! controller clocks each byte of the guest's command list to the devices the board attached to it
//! (`BoardModel::i2c_devices`), and ACKs the address byte only if a device whose pins are the
//! controller's SDA and SCL takes it; without one, the guest's driver gets a NACK. A [`Device`]
//! here is the runner's model of one part: `cells` bytes, a register pointer the master sets with
//! the first `pointer` bytes of each write, big-endian, and reads and writes that go on from the
//! pointer, one cell per byte, wrapping at the end. With `pointer` 0 there is no pointer: every
//! transfer starts at cell 0.
//!
//! The device answers at once, from its cells, within the guest's transaction: it never waits for
//! the peer. What the guest did with it goes to the peer after each transfer, one message per
//! write or read with its bytes (`i2c_write`, `i2c_read`); the peer changes the cells between two
//! transactions (`i2c_set`). The cells go back to the declared contents, and the pointer to 0,
//! when the board's supply goes off; a chip reset leaves them, since the part keeps its power.
use std::cell::RefCell;
use std::path::PathBuf;
use std::rc::Rc;

/// The lowest and highest 7-bit address a device may have: the others are reserved by the I2C
/// specification (UM10204, section 3.1.12), for general calls, 10-bit addressing and the like.
pub const ADDRESS_MIN: u8 = 0x08;
pub const ADDRESS_MAX: u8 = 0x77;

/// How many bytes a device with a `pointer` of 0, 1 or 2 bytes holds.
pub fn cells(pointer: u8) -> usize {
    if pointer == 2 { 1 << 16 } else { 1 << 8 }
}

/// One device of `--i2c-device`: its bus's pins, its address, the length of its register pointer
/// and the file of its contents at power-on, if any.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Spec {
    pub sda: u8,
    pub scl: u8,
    pub address: u8,
    pub pointer: u8,
    pub contents: Option<PathBuf>,
}

impl std::fmt::Display for Spec {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(
            f,
            "{:#04x} on SDA GPIO {}, SCL GPIO {}",
            self.address, self.sda, self.scl
        )
    }
}

/// What the guest did with a device in one transfer: a write's data bytes, after the pointer's,
/// or a read's bytes, from `register` on (`None` for a device without a pointer). Reported when the
/// transfer ends: at its STOP, at the next START on the bus, or when the board takes the transfers
/// under way (a reset, the supply going off).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Transfer {
    pub cycle: u64,
    pub sda: u8,
    pub scl: u8,
    pub address: u8,
    pub read: bool,
    pub register: Option<u32>,
    pub data: Vec<u8>,
}

/// A transfer under way: the bytes of the pointer so far, and the register the data started at.
#[derive(Debug)]
struct Phase {
    read: bool,
    pointer: Vec<u8>,
    register: Option<u32>,
    data: Vec<u8>,
}

#[derive(Debug)]
pub struct Device {
    pub sda: u8,
    pub scl: u8,
    pub address: u8,
    pub pointer: u8,
    declared: Vec<u8>,
    cells: Vec<u8>,
    /// The cell the next byte reads or writes.
    at: usize,
    phase: Option<Phase>,
    pub writes: u64,
    pub reads: u64,
}

impl Device {
    /// A device of `spec` holding `contents` from cell 0 on, the rest zero. Refused when the
    /// contents are longer than the device.
    pub fn new(spec: &Spec, contents: &[u8]) -> Result<Self, String> {
        let size = cells(spec.pointer);
        if contents.len() > size {
            return Err(format!(
                "the contents of I2C device {spec} are {} bytes; one with a {}-byte pointer holds \
                 {size}",
                contents.len(),
                spec.pointer
            ));
        }
        let mut declared = contents.to_vec();
        declared.resize(size, 0);
        Ok(Self {
            sda: spec.sda,
            scl: spec.scl,
            address: spec.address,
            pointer: spec.pointer,
            cells: declared.clone(),
            declared,
            at: 0,
            phase: None,
            writes: 0,
            reads: 0,
        })
    }

    /// How many bytes the device holds.
    pub fn size(&self) -> usize {
        self.cells.len()
    }

    /// Whether a transfer is under way: the peer's `i2c_set` waits for its end.
    pub fn busy(&self) -> bool {
        self.phase.is_some()
    }

    /// The cells from `register` on, `length` of them, for the tests.
    #[cfg(test)]
    pub fn contents(&self, register: usize, length: usize) -> &[u8] {
        &self.cells[register..register + length]
    }

    /// A START on the device's bus at `cycle`, addressed to it or not: it ends the transfer under
    /// way, which the result is, and, when `addressed`, begins one, a read or a write.
    pub fn start(&mut self, cycle: u64, addressed: bool, read: bool) -> Option<Transfer> {
        let ended = self.end(cycle);
        if addressed {
            if self.pointer == 0 {
                self.at = 0;
            }
            self.phase = Some(Phase {
                read,
                pointer: Vec::new(),
                register: (read && self.pointer > 0).then_some(self.at as u32),
                data: Vec::new(),
            });
        }
        ended
    }

    /// A byte the master wrote: a byte of the pointer, until it has them all, then a cell.
    pub fn write(&mut self, byte: u8) {
        let pointer = usize::from(self.pointer);
        let Some(phase) = self.phase.as_mut().filter(|p| !p.read) else {
            return;
        };
        if phase.pointer.len() < pointer {
            phase.pointer.push(byte);
            if phase.pointer.len() == pointer {
                let value = phase
                    .pointer
                    .iter()
                    .fold(0usize, |v, &b| v << 8 | usize::from(b));
                self.at = value % self.cells.len();
            }
            return;
        }
        if phase.data.is_empty() && self.pointer > 0 {
            phase.register = Some(self.at as u32);
        }
        phase.data.push(byte);
        self.cells[self.at] = byte;
        self.at = (self.at + 1) % self.cells.len();
    }

    /// The byte the master reads: the cell at the pointer, which moves on.
    pub fn read(&mut self) -> u8 {
        let byte = self.cells[self.at];
        if let Some(phase) = self.phase.as_mut().filter(|p| p.read) {
            phase.data.push(byte);
            self.at = (self.at + 1) % self.cells.len();
        }
        byte
    }

    /// Ends the transfer under way, at `cycle`: what it carried, if anything. A write of the
    /// pointer alone, a write whose pointer is not whole and a read of no byte carry nothing.
    pub fn end(&mut self, cycle: u64) -> Option<Transfer> {
        let phase = self.phase.take()?;
        if phase.data.is_empty() {
            return None;
        }
        if phase.read {
            self.reads += 1;
        } else {
            self.writes += 1;
        }
        Some(Transfer {
            cycle,
            sda: self.sda,
            scl: self.scl,
            address: self.address,
            read: phase.read,
            register: phase.register,
            data: phase.data,
        })
    }

    /// The peer's `i2c_set`: `data` into the cells from `register` on. Refused when it runs past
    /// the last cell.
    pub fn set(&mut self, register: usize, data: &[u8]) -> Result<(), String> {
        if register + data.len() > self.cells.len() {
            return Err(format!(
                "register {register} and {} bytes run past the device's {} bytes",
                data.len(),
                self.cells.len()
            ));
        }
        self.cells[register..register + data.len()].copy_from_slice(data);
        Ok(())
    }

    /// The board's supply went off: the part forgets what it was doing, and holds its declared
    /// contents again, its pointer at 0, when the supply comes back.
    pub fn power_off(&mut self) {
        self.phase = None;
        self.cells.copy_from_slice(&self.declared);
        self.at = 0;
    }
}

/// Every device of the run, and the board's clock as it last told them (`SocketBoard::tick`).
#[derive(Debug, Default)]
pub struct Devices {
    pub devices: Vec<Device>,
    pub now: u64,
}

impl Devices {
    /// The device at `address` on the bus of `sda` and `scl`.
    pub fn find(&mut self, sda: u8, scl: u8, address: u8) -> Option<&mut Device> {
        self.devices
            .iter_mut()
            .find(|d| (d.sda, d.scl, d.address) == (sda, scl, address))
    }

    /// Ends every transfer under way at the current cycle: what they carried.
    pub fn end_all(&mut self) -> Vec<Transfer> {
        let now = self.now;
        self.devices.iter_mut().filter_map(|d| d.end(now)).collect()
    }
}

pub type Shared = Rc<RefCell<Devices>>;

// In a file of its own, so that `make docs-check` tells a test-only change by its path.
#[cfg(test)]
mod tests;
