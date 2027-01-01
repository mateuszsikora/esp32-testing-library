//! `SocketBoard`, the board on the runner's socket (protocol 6.1). Its callbacks get no access to
//! the bus, so they do no socket work: they record what the guest did, with its bus cycle, into a
//! log the run loop takes between slices, and at the first one that is an event of the protocol
//! ask esp32sim to end the slice there ([`EventStop`]). Received bytes do not go through the board either
//! (`uart_rx` returns none): the run loop delivers them to each port itself, where it can see the
//! route and the FIFO, and decides and reports what is dropped. Nor does the board stop the guest
//! for them: the run loop's slices do, and for the block point (protocol 11.10), so its
//! `next_deadline` is the far future. GPIO inputs do go through it: the run loop hands the peer's
//! `gpio_in` and `release` to the board when they come due, and the chip takes them through
//! `take_edges` and `released_inputs`. With `--sd-spi`, the SD card slot is on its pins as well: the
//! card in it answers the chip's SPI transactions in the board, which gives it the board's clock
//! (`tick`) for the delays of the peer's fault rules. Of the card, only the peer's `sd_card`,
//! `sd_fault` and `sd_clear` and the runner's `sd_card_ack`, `sd_op` and `sd_lost` go on the socket;
//! an `sd_op` is recorded after the transaction it happened in, and an `sd_lost` comes from the run
//! loop, which cuts the card's power.
//!
//! The board's clock is the bus cycle of the last tick of the devices. esp32sim gives it in two
//! callbacks, and no single one comes at every such tick of every chip: `advance_to` does not on the
//! C3, whose bus calls it only in a tick with I2C active or a board deadline due and at a read of
//! GPIO_IN, and `uart_rx`, which asks a board on UART pins for received bytes at the end of every
//! tick there, does not come on the P4 and the S31. Both set the clock. Where both come in a tick,
//! they give the same cycle. The S3 gathers its ticks, so the clock may lie behind the bus there, but
//! it catches up before every access to a device's register, and so before a transaction.
//!
//! With `--i2c-device`, the board's I2C devices are on its buses: `i2c_devices` gives esp32sim a
//! proxy of each, on every controller of the chip that matches devices by their pins, and the
//! proxies share the devices, so a chip reset, after which esp32sim asks for the devices again,
//! finds them as they were. A proxy answers the controller from its device at once, and records
//! each transfer the device ends, with the board's clock, as an `i2c_write` or `i2c_read` for the
//! peer (protocol 5.27).
//!
//! On the ESP32-S3 the panel on the LCD_CAM RGB interface is the board's too (`lcd_frame`): the
//! board's [`display::Panel`] keeps the last complete frame, and records each frame that changes
//! it, with the board's clock, as an `lcd_frame` for the peer (protocol 5.28). The run loop keeps
//! the pixels of the last one it sent, for the peer's `lcd_read`.
use crate::card_wait::CardWait;
use crate::display;
use crate::event_stop::EventStop;
use crate::i2c;
use crate::sd_card;
use crate::session::PORTS;
use esp_periph::i2c::I2cDevice;
use esp_soc::board::{BoardEdge, BoardModel, SpiPins, VirtualCycle};
use esp_soc::uart::{UartInput, UartRoute};
use std::cell::RefCell;
use std::rc::Rc;

/// What a board callback saw, in the order it happened.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Recorded {
    /// A byte the guest wrote into a TX FIFO, with the route at the write. Every port, console
    /// included: what goes on the socket is the run loop's choice.
    UartTx {
        cycle: VirtualCycle,
        route: UartRoute,
        byte: u8,
    },
    /// An output change on a watched pin (`gpio_out`): the changes of watched pins, and the
    /// watched pins' output enable and latch after it.
    Gpio {
        cycle: VirtualCycle,
        changes: Vec<(u8, bool)>,
        enabled: u64,
        output: u64,
    },
    /// A block operation of the SD card that one of the peer's fault rules applied to (`sd_op`).
    Sd(sd_card::Faulted),
    /// A write or a read of an I2C device, once it ended (`i2c_write`, `i2c_read`).
    I2c(i2c::Transfer),
    /// A complete frame of the RGB panel that changed its picture (`lcd_frame`).
    Lcd {
        cycle: VirtualCycle,
        frame: display::Frame,
    },
}

impl Recorded {
    pub fn cycle(&self) -> VirtualCycle {
        match self {
            Recorded::UartTx { cycle, .. }
            | Recorded::Gpio { cycle, .. }
            | Recorded::Sd(sd_card::Faulted { cycle, .. })
            | Recorded::I2c(i2c::Transfer { cycle, .. })
            | Recorded::Lcd { cycle, .. } => *cycle,
        }
    }
}

/// Per port, the route of the last `uart_cfg` the peer was sent; before the first, every port
/// counts as having no pins and no baud.
#[derive(Debug)]
pub struct SentRoutes([UartRoute; PORTS]);

impl Default for SentRoutes {
    fn default() -> Self {
        Self(std::array::from_fn(crate::chip::no_uart))
    }
}

impl SentRoutes {
    /// Whether `route` is news to a peer with this `watch`, a `uart_cfg`: it differs from the
    /// last one sent for its port, and either touches a watched pin.
    pub fn is_news(&self, route: &UartRoute, watch: u64) -> bool {
        let last = &self.0[route.port];
        route != last && (touches(route, watch) || touches(last, watch))
    }

    pub fn sent(&mut self, route: UartRoute) {
        self.0[route.port] = route;
    }
}

/// Whether `route` has a pin of the mask `watch`.
pub fn touches(route: &UartRoute, watch: u64) -> bool {
    route.tx_pins & watch != 0
        || route
            .rx_pin
            .is_some_and(|pin| pin < 64 && watch & 1 << pin != 0)
}

/// The state the board and the run loop share.
#[derive(Debug, Default)]
pub struct Recorder {
    /// The peer's `watch`, as a mask.
    pub watch: u64,
    /// The routes the peer knows: a byte sent on another one is an event.
    pub routes: SentRoutes,
    /// Ends the slice at an event.
    pub events: EventStop,
    /// The guest's polls of a card that cannot answer yet, which end the slice for a stall.
    pub card_wait: CardWait,
    pub log: Vec<Recorded>,
    /// Watched pins' output enable and latch as last reported, to see enable-only changes. The
    /// run loop sets them after a chip reset, which calls no hook.
    pub reported: (u64, u64),
    /// Watched pins' pad levels as last reported in `changes`, an undriven pad at 0: what the
    /// peer last saw of each pin, for the report after a chip reset.
    pub levels_reported: u64,
    /// The bus cycle the run loop last took the log at: what goes into it after that is no
    /// earlier, even when the board's clock for it lies behind.
    pub taken_at: VirtualCycle,
    /// The panel on the LCD_CAM RGB interface, whose frames the board compares.
    pub panel: display::Panel,
    /// Levels the peer drives that the chip has not taken yet (`take_edges`).
    edges: Vec<BoardEdge>,
    /// Pins the peer released that the chip has not taken yet (`released_inputs`).
    released: Vec<u8>,
    /// The pins the peer drives, and their levels (`input_levels`).
    driving: u64,
    levels: u64,
}

impl Recorder {
    /// From now on the peer drives `pin` to `level` (`gpio_in`).
    pub fn drive(&mut self, cycle: VirtualCycle, pin: u8, level: bool) {
        // the chip takes the edges before the releases: a release this one follows is void
        self.released.retain(|&p| p != pin);
        self.edges.push(BoardEdge { cycle, pin, level });
        self.driving |= 1 << pin;
        self.levels = self.levels & !(1 << pin) | u64::from(level) << pin;
    }

    /// I2C transfers that ended, into the log. The board's clock for them is the cycle it was last
    /// told, which may lie behind a byte the log has already, or behind the slice boundary the log
    /// was last taken at: they go in no earlier than either, so the messages stay in the order of
    /// the bus's time.
    pub fn i2c(&mut self, transfers: impl IntoIterator<Item = i2c::Transfer>) {
        for mut transfer in transfers {
            transfer.cycle = self.no_earlier(transfer.cycle);
            self.log.push(Recorded::I2c(transfer));
        }
    }

    /// A complete frame of the RGB panel at `cycle`, the board's clock for it: into the log when it
    /// changes the picture, no earlier than what the log has already, as an I2C transfer.
    pub fn lcd_frame(&mut self, cycle: VirtualCycle, width: u32, height: u32, bytes: &[u8]) {
        if let Some(frame) = self.panel.frame(width, height, bytes) {
            let cycle = self.no_earlier(cycle);
            self.log.push(Recorded::Lcd { cycle, frame });
        }
    }

    /// `cycle`, or the last cycle the log has, or the slice boundary it was last taken at, the
    /// latest of the three: a record from a clock that may lie behind keeps the log in order.
    fn no_earlier(&self, cycle: VirtualCycle) -> VirtualCycle {
        let last = self.log.last().map_or(self.taken_at, Recorded::cycle);
        cycle.max(last).max(self.taken_at)
    }

    /// From now on the peer stops driving `pin` (`release`).
    pub fn release(&mut self, pin: u8) {
        self.released.push(pin);
        self.driving &= !(1 << pin);
        self.levels &= !(1 << pin);
    }
}

pub type Shared = Rc<RefCell<Recorder>>;

pub struct SocketBoard {
    shared: Shared,
    card: Option<sd_card::Shared>,
    /// The I2C devices, and how many of the chip's controllers match devices by their pins: the
    /// buses `i2c_devices` puts each on.
    i2c: Option<(i2c::Shared, u8)>,
    /// The board's clock (`tick`): the time of a panel's frame, which its hook is not told.
    now: VirtualCycle,
}

impl SocketBoard {
    pub fn new(shared: Shared, card: Option<sd_card::Shared>) -> Self {
        Self {
            shared,
            card,
            i2c: None,
            now: 0,
        }
    }

    /// The bus has reached `cycle`: the slot's clock, for the delays of fault rules, the I2C
    /// devices', for the times of their transfers, and the panel's, for those of its frames.
    fn tick(&mut self, cycle: VirtualCycle) {
        self.now = cycle;
        if let Some(slot) = &self.card {
            slot.borrow_mut().advance(cycle);
        }
        if let Some((devices, _)) = &self.i2c {
            devices.borrow_mut().now = cycle;
        }
    }

    /// The board with `devices` on the chip's first `buses` I2C controllers.
    pub fn with_i2c(mut self, devices: i2c::Shared, buses: u8) -> Self {
        self.i2c = Some((devices, buses));
        self
    }
}

/// One device on one of the chip's I2C controllers, as esp32sim holds it: what it is told goes to
/// the device the proxies of every controller share.
struct I2cProxy {
    devices: i2c::Shared,
    index: usize,
    pins: (u8, u8),
    shared: Shared,
}

impl I2cProxy {
    fn record(&self, transfer: Option<i2c::Transfer>) {
        if transfer.is_some() {
            self.shared.borrow_mut().i2c(transfer);
        }
    }
}

impl I2cDevice for I2cProxy {
    fn pins(&self) -> Option<(u8, u8)> {
        Some(self.pins)
    }
    /// Every START on the bus reaches every device on it: one addressed to another device ends
    /// this one's transfer, as a STOP would.
    fn start_address(&mut self, configured: u8, address: u8, read: bool) -> bool {
        let addressed = configured == address;
        let ended = {
            let mut devices = self.devices.borrow_mut();
            let now = devices.now;
            devices.devices[self.index].start(now, addressed, read)
        };
        self.record(ended);
        addressed
    }
    fn write(&mut self, b: u8) -> bool {
        self.devices.borrow_mut().devices[self.index].write(b);
        true
    }
    fn read(&mut self) -> u8 {
        self.devices.borrow_mut().devices[self.index].read()
    }
    fn stop(&mut self) {
        let ended = {
            let mut devices = self.devices.borrow_mut();
            let now = devices.now;
            devices.devices[self.index].end(now)
        };
        self.record(ended);
    }
}

impl BoardModel for SocketBoard {
    fn name(&self) -> &'static str {
        "socket"
    }
    fn uses_gpio_edges(&self) -> bool {
        true
    }
    fn uses_uart_pins(&self) -> bool {
        true
    }
    /// Never: the board does nothing of its own, and between two calls of `run` nothing waits in it.
    /// The run loop paces the peer's bytes and levels itself and hands each to the chip at the slice
    /// boundary it comes due at, so a slice's end is what stops the guest for it; the card and the
    /// I2C devices act only when the guest asks them something, and the card's clock goes on without a
    /// deadline (`uart_rx`).
    /// The far future, not `None`: on the C3 and the C6 esp32sim takes a board on UART pins that
    /// names no deadline for one that may answer at any cycle, and steps through idle time 64 cycles
    /// at a time (`untimed_uart_board`, `esp32c3/src/soc.rs`, mikroverk/esp32sim#526). On the classic
    /// ESP32 such a board keeps a lone busy core to single rounds (`run_ahead_limit`,
    /// `esp32/src/soc.rs:164-175`, mikroverk/esp32sim#542).
    fn next_deadline(&self) -> Option<VirtualCycle> {
        Some(VirtualCycle::MAX)
    }
    fn uses_spi_pins(&self) -> bool {
        self.card.is_some()
    }
    fn spi_transfer_pins(&mut self, _host: u8, pins: SpiPins, tx: &[u8], rx_len: usize) -> Vec<u8> {
        let Some(slot) = &self.card else {
            return vec![0xff; rx_len];
        };
        let mut slot = slot.borrow_mut();
        let rx = slot.transfer(pins, tx, rx_len);
        let mut shared = self.shared.borrow_mut();
        if let Some(until) = slot.waiting_until() {
            if shared.card_wait.poll(self.now, until) {
                shared.events.stop();
            }
        } else {
            shared.card_wait.card_answers_at(slot.delayed_until());
        }
        drop(shared);
        let faulted = slot.take_faulted();
        if !faulted.is_empty() {
            let log = &mut self.shared.borrow_mut().log;
            log.extend(faulted.into_iter().map(Recorded::Sd));
        }
        rx
    }
    fn advance_to(&mut self, cycle: VirtualCycle) {
        self.tick(cycle);
    }
    /// No bytes: the run loop delivers them. What counts is the call, which the C3's bus makes at
    /// the end of every tick (`tick_with_pins`, `esp32c3/src/bus.rs:642-656`).
    fn uart_rx(&mut self, cycle: VirtualCycle) -> Vec<UartInput> {
        self.tick(cycle);
        Vec::new()
    }
    /// A proxy of each device on each of the first `buses` controllers. esp32sim asks again after
    /// every reset of the chip, which ends the transfers under way.
    fn i2c_devices(&mut self) -> Vec<(u8, u8, Box<dyn I2cDevice>)> {
        let Some((devices, buses)) = &self.i2c else {
            return Vec::new();
        };
        let ended = devices.borrow_mut().end_all();
        self.shared.borrow_mut().i2c(ended);
        let list: Vec<(usize, u8, (u8, u8))> = devices
            .borrow()
            .devices
            .iter()
            .enumerate()
            .map(|(index, d)| (index, d.address, (d.sda, d.scl)))
            .collect();
        let mut attached: Vec<(u8, u8, Box<dyn I2cDevice>)> = Vec::new();
        for bus in 0..*buses {
            for &(index, address, pins) in &list {
                let proxy = I2cProxy {
                    devices: devices.clone(),
                    index,
                    pins,
                    shared: self.shared.clone(),
                };
                attached.push((bus, address, Box::new(proxy)));
            }
        }
        attached
    }
    /// A complete frame of the LCD_CAM RGB interface, which only the ESP32-S3 gives: the panel's.
    fn lcd_frame(&mut self, width: u32, height: u32, rgb565: &[u8]) {
        self.shared
            .borrow_mut()
            .lcd_frame(self.now, width, height, rgb565);
    }
    fn uart_tx(&mut self, cycle: VirtualCycle, route: UartRoute, byte: u8) {
        let shared = &mut *self.shared.borrow_mut();
        shared.log.push(Recorded::UartTx { cycle, route, byte });
        // `uart_tx`, or the `uart_cfg` before it; a byte of the console alone is no event
        if route.tx_pins & shared.watch != 0 || shared.routes.is_news(&route, shared.watch) {
            shared.events.event();
        }
    }
    fn gpio_output_at(
        &mut self,
        cycle: VirtualCycle,
        changes: &[(u8, bool)],
        enabled: u64,
        output: u64,
    ) {
        let mut shared = self.shared.borrow_mut();
        let watch = shared.watch;
        let reported = (enabled & watch, output & watch);
        let changes: Vec<(u8, bool)> = changes
            .iter()
            .copied()
            .filter(|&(pin, _)| pin < 64 && watch & 1 << pin != 0)
            .collect();
        if changes.is_empty() && reported == shared.reported {
            return;
        }
        shared.reported = reported;
        for &(pin, level) in &changes {
            shared.levels_reported = shared.levels_reported & !(1 << pin) | u64::from(level) << pin;
        }
        shared.log.push(Recorded::Gpio {
            cycle,
            changes,
            enabled: reported.0,
            output: reported.1,
        });
        shared.events.event();
    }
    /// What the peer drives, for the chip to take again after a reset.
    fn input_levels(&self) -> Vec<(u8, bool)> {
        let shared = self.shared.borrow();
        (0..64)
            .filter(|&pin| shared.driving & 1 << pin != 0)
            .map(|pin| (pin, shared.levels & 1 << pin != 0))
            .collect()
    }
    fn take_edges(&mut self) -> Vec<BoardEdge> {
        std::mem::take(&mut self.shared.borrow_mut().edges)
    }
    fn released_inputs(&mut self) -> Vec<u8> {
        std::mem::take(&mut self.shared.borrow_mut().released)
    }
}

// In a file of its own, so that `make docs-check` tells a test-only change by its path.
#[cfg(test)]
mod tests;
