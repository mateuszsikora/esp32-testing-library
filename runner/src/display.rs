//! The panel on the chip's LCD_CAM RGB interface (protocol 5.28). esp32sim's ESP32-S3 assembles
//! the bytes the RGB engine takes from GDMA into frames and hands each complete one to the board
//! (`BoardModel::lcd_frame`, `esp32s3/src/bus/dma.rs`): RGB565, little-endian, `width` x
//! `height`, many times a second while the panel refreshes, mostly the same picture. A [`Panel`]
//! keeps the last one and says which frames change it: only those cross the socket, as
//! `lcd_frame` with a digest of their bytes, and their pixels only when the peer asks
//! (`lcd_read`). The other chips never call the hook.
//!
//! Every reset of the chip forgets the picture the next frame is compared with, so that the first
//! frame of each boot is a change, whatever it shows.
use std::rc::Rc;

/// A frame that changed the panel's picture: its size, the digest of its bytes and the bytes.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Frame {
    pub width: u32,
    pub height: u32,
    pub digest: u64,
    pub pixels: Rc<Vec<u8>>,
}

#[derive(Debug, Default)]
pub struct Panel {
    /// The last complete frame, which the next is compared with; `None` before the first of the
    /// boot.
    last: Option<Frame>,
}

impl Panel {
    /// A complete frame of `width` x `height` with these bytes: the frame, when it changes the
    /// picture, its size or a byte of it, or comes first in its boot; `None` when it repeats the
    /// last one.
    pub fn frame(&mut self, width: u32, height: u32, bytes: &[u8]) -> Option<Frame> {
        if let Some(last) = &self.last
            && (last.width, last.height) == (width, height)
            && last.pixels.as_slice() == bytes
        {
            return None;
        }
        let frame = Frame {
            width,
            height,
            digest: digest(bytes),
            pixels: Rc::new(bytes.to_vec()),
        };
        self.last = Some(frame.clone());
        Some(frame)
    }

    /// The chip reset: the next frame is a change, whatever it shows.
    pub fn forget(&mut self) {
        self.last = None;
    }
}

/// FNV-1a, 64 bits, of `bytes`: the `digest` of `lcd_frame` and `lcd_read_ack`. Fixed by its
/// definition, not by a library's version, so that one picture has one digest in every run.
pub fn digest(bytes: &[u8]) -> u64 {
    const OFFSET: u64 = 0xcbf2_9ce4_8422_2325;
    const PRIME: u64 = 0x0000_0100_0000_01b3;
    bytes
        .iter()
        .fold(OFFSET, |h, &b| (h ^ u64::from(b)).wrapping_mul(PRIME))
}

// In a file of its own, so that `make docs-check` tells a test-only change by its path.
#[cfg(test)]
mod tests;
