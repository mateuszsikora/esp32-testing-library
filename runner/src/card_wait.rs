//! `--sd-stall`: a guest that polls an SD card that cannot answer yet is stalled, so that the wait
//! costs no instructions (`docs/features/runner-technical.md`).
//!
//! The board tells of each transaction the card had no answer to, with the cycle it has one at
//! (`sd_card::SdCard::waiting_until`). Two of them in one wait, no further apart than [`LIMIT`],
//! end the slice with their round, and before the next one the run loop lets the chip's time pass
//! (`Guest::stall_until`).

/// The most CPU cycles between two polls of one wait, the stalls left out, that a stall follows: a
/// driver that waits for the card does nothing else in between. In CPU cycles, as a driver's turn
/// is so many instructions, whatever the clock: ESP-IDF's takes 1216 on the classic ESP32, 1792 on
/// the C3, 1920 on the C6 and 2176 on the S3 (`docs/stage0-findings.md`).
pub const LIMIT: u64 = 2_400;

/// The wait the guest polls through, if it does. The default never asks for a stall.
#[derive(Debug, Default)]
pub struct CardWait {
    on: bool,
    /// [`LIMIT`] in bus cycles, at the CPU's clock (`set_limit`).
    limit: u64,
    /// The cycle the card answers at, and where the last poll of that wait came, moved on by the
    /// stalls since.
    last: Option<(u64, u64)>,
    /// A stall asked for and not begun: the cycle the card answers at.
    asked: Option<u64>,
    pub stats: Stalls,
}

/// How often the guest was stalled, and for how many bus cycles in all.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Stalls {
    pub count: u64,
    pub cycles: u64,
}

impl CardWait {
    pub fn new(on: bool) -> Self {
        Self {
            on,
            ..Self::default()
        }
    }

    /// [`LIMIT`] in bus cycles at the CPU's clock now, which the run loop gives before each slice.
    /// After a change of the clock the wait starts over: the polls before it were held to the limit
    /// of another clock.
    pub fn set_limit(&mut self, limit: u64) {
        if self.limit != limit {
            self.limit = limit;
            self.forget();
        }
    }

    /// The guest polled the card at `now`, and the card has no answer before `until`. Whether the
    /// guest is to be stalled: the slice should end.
    pub fn poll(&mut self, now: u64, until: u64) -> bool {
        if !self.on {
            return false;
        }
        let last = self.last.replace((until, now));
        let close =
            last.is_some_and(|(wait, at)| wait == until && now.saturating_sub(at) <= self.limit);
        self.asked = close.then_some(until);
        close
    }

    /// The card answers at `until`, or waits for nothing: a stall asked for in another wait, which a
    /// command has ended since, is not to come. The polls stay, as this is none.
    pub fn card_answers_at(&mut self, until: Option<u64>) {
        self.asked = self.asked.filter(|&asked| Some(asked) == until);
    }

    /// The cycle to stall the guest until, once per stall asked for.
    pub fn take(&mut self) -> Option<u64> {
        self.asked.take()
    }

    /// The guest was stalled for `cycles`, which do not count as time between two polls.
    pub fn stalled(&mut self, cycles: u64) {
        if cycles == 0 {
            return;
        }
        self.stats.count += 1;
        self.stats.cycles += cycles;
        if let Some((_, at)) = &mut self.last {
            *at += cycles;
        }
    }

    /// The chip was reset, the slot's card changed or the CPU's clock did: the wait starts over.
    pub fn forget(&mut self) {
        self.last = None;
        self.asked = None;
    }
}

// In a file of its own, so that `make docs-check` tells a test-only change by its path.
#[cfg(test)]
mod tests;
