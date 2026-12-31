//! How an event of the guest ends the slice it happens in (protocol 6.1): the board's and the
//! forwarder's callbacks, which get no access to the machine, ask esp32sim to stop at the first
//! event the run loop has to see within the peer's `latency`, through `Machine::stop_request`
//! (mikroverk/esp32sim#511), and `run` returns `Stop::Requested` at the end of the scheduling
//! round the event happened in. No round is cut short for it, so the guest runs as if it had not
//! been stopped, and the event keeps its cycle.
use esp_soc::StopRequest;
use std::cell::Cell;
use std::rc::Rc;

/// The most bus cycles `run` goes on past the event that asked it to stop: the rest of a round of
/// 64 instructions (`QUANTUM`, `esp-soc/src/machine.rs:191`), one CPU cycle each, and a CPU cycle
/// is at most 6 bus cycles, on the classic ESP32 at its 40 MHz XTAL (`cpu_scale_half`,
/// `esp32/src/periph.rs:1223-1228`). The classic chip's lone busy core may run over many rounds in one
/// go (mikroverk/esp32sim#542), but not past an event: it stops in front of a register access or a VHCI
/// hook, which then has a single round, and it ends with the round in which a device changes a pad of
/// itself, an LEDC duty at its wrap or an RMT level (`run_ahead_limit`, `esp32/src/soc.rs:164-175`). A
/// `latency` no longer than this still bounds the slices.
pub const STOP_WITHIN: u64 = 64 * 6;

/// The run loop's request to be stopped at the next event, which it shares with the callbacks
/// that record events. Each clone is the same request.
#[derive(Clone, Debug, Default)]
pub struct EventStop {
    armed: Rc<Cell<bool>>,
    stop: StopRequest,
}

impl EventStop {
    pub fn new(stop: StopRequest) -> Self {
        Self {
            armed: Rc::default(),
            stop,
        }
    }

    /// Before a slice, and before a stall: whether the first event in it ends it. A request the last
    /// slice did not return for, because it ended of itself in the same round, is withdrawn: the run
    /// loop has taken what was recorded.
    pub fn arm(&self, on: bool) {
        self.stop.clear();
        self.armed.set(on);
    }

    /// Ends the slice with its round for something that is no event: a poll of a card that cannot
    /// answer yet (`card_wait`).
    pub fn stop(&self) {
        self.stop.request();
    }

    /// Whether an event, or `stop`, has asked for the slice's end and nothing has taken the request
    /// yet: something the run loop has to see before the guest's time goes on.
    pub fn requested(&self) -> bool {
        self.stop.is_requested()
    }

    /// A callback recorded an event. Only the first of a slice asks for the stop: it alone sets
    /// the block point, which then bounds the slices.
    pub fn event(&self) {
        if self.armed.take() {
            self.stop.request();
        }
    }
}
