//! The link protocol's wire format (`docs/protocol.md`, version 2): time in nanoseconds, base64,
//! the messages the peer sends and the lines the runner writes. JSON is parsed with esp32sim's own
//! parser (`esp_soc::json`, which its Cooja NDJSON link uses), so the runner adds no JSON crate.
use crate::i2c::Transfer;
use crate::sd_card::{Action, Fault, Faulted, Left, Lost, Op};
use esp_soc::json::{Json, parse_json};
use esp_soc::uart::UartRoute;
use std::fmt::Write;

pub const VERSION: i64 = 2;
/// What the times of `uart_tx` mean (protocol 5.1): emulated time, at the FIFO write.
pub const CLOCK: &str = "emulated-fifo-write";
/// The same times under `--realtime`, paced to wall time (protocol 12.1).
pub const WALL: &str = "wall";
/// The esp32sim revision of the `[dependencies]` in Cargo.toml, for the recording header's
/// `tools`. A test checks that the two agree.
pub const ESP32SIM: &str = "cb4bdb4c330947bb7d68f6d929421a9193b331b0";
/// The longest line either side may send (protocol §2).
pub const MAX_LINE: usize = 1 << 20;
/// An Ethernet frame without FCS, as esp32sim's relay takes and gives it (5.15): a header, and at
/// most 1504 bytes of payload. The station's frames end in 4 bytes more, libpp's guard word, which
/// the relay's limit counts: a 1500-byte datagram's frame is 1518 bytes with them.
pub const ETH_MIN: usize = 14;
pub const ETH_MAX: usize = 1518;
/// The longest H4 packet esp32sim's VHCI carries either way (5.22): its buffer, `BUFFER_SIZE`
/// 512 bytes, less the 16 before the packet, which hold its length word and the controller task's
/// name (`esp-soc/src/ble/vhci.rs`).
pub const HCI_MAX: usize = 496;
/// The longest delay an `sd_fault` may give (5.20): 10 emulated seconds, twice ESP-IDF's longest
/// SD timeout, its 5 s for a write.
pub const SD_DELAY_MAX: u64 = 10_000_000_000;

/// The most bytes one `i2c_set` carries (5.27): a device's 65536, the most a device holds.
pub const I2C_SET_MAX: usize = 1 << 16;

/// The bus clock of the chip this run emulates (`chip::Profile::cpu_hz`).
fn cpu_hz() -> u128 {
    u128::from(crate::chip::selected().cpu_hz)
}
const NS_PER_S: u128 = 1_000_000_000;

/// Bus cycles to nanoseconds, rounded down (protocol §3): an event is reported at or before its
/// exact time.
pub fn ns(cycles: u64) -> u64 {
    (cycles as u128 * NS_PER_S / cpu_hz()) as u64
}

/// Bus cycles to nanoseconds, rounded up: the latest time a span that ends at the cycle can be
/// said to end at (protocol 5.24).
pub fn ns_up(cycles: u64) -> u64 {
    (cycles as u128 * NS_PER_S).div_ceil(cpu_hz()) as u64
}

/// Nanoseconds to bus cycles, rounded up (protocol §3): an input takes effect at the first cycle
/// at or after its time.
pub fn cycles(ns: u64) -> u64 {
    (ns as u128 * cpu_hz())
        .div_ceil(NS_PER_S)
        .min(u64::MAX as u128) as u64
}

/// One character on the wire at `baud`, 8N1, in nanoseconds: 10 bit times.
pub fn char_ns(k: u64, baud: u32) -> u64 {
    (k as u128 * 10 * NS_PER_S / baud as u128) as u64
}

const B64: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

/// Base64 with padding (RFC 4648, section 4).
pub fn base64(data: &[u8]) -> String {
    let mut out = String::with_capacity(data.len().div_ceil(3) * 4);
    for chunk in data.chunks(3) {
        let b = [
            chunk[0],
            *chunk.get(1).unwrap_or(&0),
            *chunk.get(2).unwrap_or(&0),
        ];
        let n = u32::from(b[0]) << 16 | u32::from(b[1]) << 8 | u32::from(b[2]);
        for i in 0..4 {
            if i <= chunk.len() {
                out.push(B64[(n >> (18 - 6 * i)) as usize & 63] as char);
            } else {
                out.push('=');
            }
        }
    }
    out
}

/// The inverse of [`base64`], strict: padding is required and nothing else is accepted.
pub fn unbase64(text: &str) -> Result<Vec<u8>, String> {
    let s = text.as_bytes();
    if !s.len().is_multiple_of(4) {
        return Err("base64 length is not a multiple of 4".into());
    }
    let value = |c: u8| B64.iter().position(|&b| b == c).map(|v| v as u32);
    let mut out = Vec::with_capacity(s.len() / 4 * 3);
    for (i, quad) in s.chunks(4).enumerate() {
        let last = i == s.len() / 4 - 1;
        let pad = quad.iter().rev().take_while(|&&c| c == b'=').count();
        if pad > 2 || (pad > 0 && !last) {
            return Err("misplaced base64 padding".into());
        }
        let mut n = 0u32;
        for &c in &quad[..4 - pad] {
            n = n << 6 | value(c).ok_or_else(|| format!("bad base64 character {:?}", c as char))?;
        }
        n <<= 6 * pad as u32;
        out.extend_from_slice(&n.to_be_bytes()[1..4 - pad]);
    }
    Ok(out)
}

/// A message from the peer.
#[derive(Debug, PartialEq)]
pub enum Incoming {
    Hello {
        version: i64,
        chip: String,
        watch: Vec<u8>,
    },
    UartRx {
        t: u64,
        pin: u8,
        baud: u32,
        data: Vec<u8>,
    },
    GpioIn {
        t: u64,
        levels: Vec<(u8, bool)>,
    },
    Release {
        t: u64,
        pins: Vec<u8>,
    },
    /// An Ethernet frame for the station, behind the access point of `--wifi` (5.15).
    EthRx {
        t: u64,
        data: Vec<u8>,
    },
    /// Bytes from the host into the guest's USB-Serial/JTAG console, with `--console-port usb`
    /// (5.23).
    ConsoleRx {
        t: u64,
        data: Vec<u8>,
    },
    /// An H4 packet for the guest's Bluetooth host, from the controller of `--bt` (5.22).
    HciRx {
        t: u64,
        data: Vec<u8>,
    },
    /// The access point of `--wifi` on the air or off it (5.16).
    WifiAp {
        t: u64,
        on: bool,
    },
    /// The virtual station of `--wifi-sta`, beside `--wifi`, on the air or off it (5.29).
    WifiSta {
        t: u64,
        on: bool,
    },
    /// The board's supply switched off or on (5.17).
    Power {
        t: u64,
        on: bool,
    },
    /// The chip's EN pin pulsed, a power-on reset of the chip alone; with `cause`, a warm reset
    /// with that cause for the ROM and `hint` in the reset-reason hint register (5.18).
    ChipReset {
        t: u64,
        cause: Option<u32>,
        hint: u32,
    },
    /// A fault rule for the SD card of `--sd-rw` (5.20).
    SdFault {
        t: u64,
        fault: Fault,
    },
    /// The SD card's rules with these ids, or all of them, gone (5.20).
    SdClear {
        t: u64,
        ids: Option<Vec<u64>>,
    },
    /// A card holding the image file `image` into the slot of `--sd-spi`, or, with `None`, the
    /// card out of it (5.19).
    SdCard {
        t: u64,
        image: Option<String>,
    },
    /// `data` into the cells of the I2C device at `address` on the bus of `sda` and `scl`, from
    /// `register` on (5.27).
    I2cSet {
        t: u64,
        sda: u8,
        scl: u8,
        address: u8,
        register: u32,
        data: Vec<u8>,
    },
    /// The whole flash into the file of `--flash-out`, now, in this turn (5.21).
    FlashDump,
    /// The bytes of the file `path` into the flash at `offset`, now, in this turn, with the
    /// board's supply off (5.25).
    FlashWrite {
        offset: u64,
        path: String,
    },
    /// The pixels of the panel's last frame the peer was told of into the file `path`, now, in
    /// this turn (5.28).
    LcdRead {
        path: String,
    },
    Wait {
        ack: u64,
        quiet_until: Option<u64>,
        latency: Option<u64>,
    },
    Stop,
    /// `adc`: a valid message the runner does not implement yet.
    NotYet(&'static str),
}

/// One line from the peer. An error is a protocol error, said for the stderr line.
pub fn parse(line: &str) -> Result<Incoming, String> {
    let msg = parse_json(line).map_err(|e| format!("not JSON: {e}"))?;
    if !matches!(msg, Json::Obj(_)) {
        return Err("not a JSON object".into());
    }
    let kind = msg
        .get("type")
        .ok_or("no \"type\"")?
        .as_str()
        .ok_or("\"type\" is not a string")?;
    let field = |key: &'static str| Field {
        msg: &msg,
        kind,
        key,
    };
    Ok(match kind {
        "hello" => Incoming::Hello {
            version: field("version").int()?,
            chip: field("chip").string()?,
            watch: field("watch").pins()?,
        },
        "uart_rx" => Incoming::UartRx {
            t: field("t").time()?,
            pin: field("pin").pin()?,
            baud: u32::try_from(field("baud").int()?)
                .map_err(|_| "uart_rx: \"baud\" out of range".to_string())?,
            data: unbase64(&field("data").string()?).map_err(|e| format!("uart_rx: {e}"))?,
        },
        "wait" => Incoming::Wait {
            ack: field("ack").time()?,
            quiet_until: field("quiet_until").optional()?,
            latency: field("latency").optional()?,
        },
        "gpio_in" => Incoming::GpioIn {
            t: field("t").time()?,
            levels: field("levels").levels()?,
        },
        "release" => Incoming::Release {
            t: field("t").time()?,
            pins: field("pins").pins()?,
        },
        "eth_rx" => {
            let data = unbase64(&field("data").string()?).map_err(|e| format!("eth_rx: {e}"))?;
            if !(ETH_MIN..=ETH_MAX).contains(&data.len()) {
                return Err(format!(
                    "eth_rx: an Ethernet frame of {} bytes; one without FCS has {ETH_MIN} to \
                     {ETH_MAX}",
                    data.len()
                ));
            }
            Incoming::EthRx {
                t: field("t").time()?,
                data,
            }
        }
        "console_rx" => Incoming::ConsoleRx {
            t: field("t").time()?,
            data: unbase64(&field("data").string()?).map_err(|e| format!("console_rx: {e}"))?,
        },
        "hci_rx" => {
            let data = unbase64(&field("data").string()?).map_err(|e| format!("hci_rx: {e}"))?;
            if !(1..=HCI_MAX).contains(&data.len()) {
                return Err(format!(
                    "hci_rx: an H4 packet of {} bytes; esp32sim's VHCI carries 1 to {HCI_MAX}",
                    data.len()
                ));
            }
            Incoming::HciRx {
                t: field("t").time()?,
                data,
            }
        }
        "wifi_ap" => Incoming::WifiAp {
            t: field("t").time()?,
            on: field("on").boolean()?,
        },
        "wifi_sta" => Incoming::WifiSta {
            t: field("t").time()?,
            on: field("on").boolean()?,
        },
        "power" => Incoming::Power {
            t: field("t").time()?,
            on: field("on").boolean()?,
        },
        "chip_reset" => chip_reset(&field)?,
        "sd_fault" => Incoming::SdFault {
            t: field("t").time()?,
            fault: sd_fault(&field)?,
        },
        "sd_clear" => Incoming::SdClear {
            t: field("t").time()?,
            ids: field("ids").numbers()?,
        },
        "sd_card" => Incoming::SdCard {
            t: field("t").time()?,
            image: field("image").optional_string()?,
        },
        "i2c_set" => i2c_set(&field)?,
        "flash_dump" => Incoming::FlashDump,
        "flash_write" => Incoming::FlashWrite {
            offset: field("offset").time()?,
            path: field("path").string()?,
        },
        "lcd_read" => Incoming::LcdRead {
            path: field("path").string()?,
        },
        "stop" => Incoming::Stop,
        "adc" => Incoming::NotYet("adc"),
        _ => return Err(format!("unknown type {kind:?}")),
    })
}

/// A `chip_reset`: EN without `cause` and `hint`, a warm reset with a `cause`, the ROM's, and the
/// `hint` it leaves, 0 when absent (5.18). Whether the chip's ROM has the cause is the session's
/// to check: it knows the chip.
fn chip_reset<'a>(field: &impl Fn(&'static str) -> Field<'a>) -> Result<Incoming, String> {
    let t = field("t").time()?;
    let word = |key: &'static str| -> Result<Option<u32>, String> {
        let f = field(key);
        f.optional()?
            .map(|v| u32::try_from(v).map_err(|_| f.error("is over 32 bits")))
            .transpose()
    };
    let (cause, hint) = (word("cause")?, word("hint")?);
    match (cause, hint) {
        (None, Some(_)) => Err("chip_reset: a \"hint\" without a \"cause\"".into()),
        (Some(1), _) => Err(
            "chip_reset: cause 1 is a power-on's; a chip_reset without a \"cause\" is one".into(),
        ),
        (cause, hint) => Ok(Incoming::ChipReset {
            t,
            cause,
            hint: hint.unwrap_or(0),
        }),
    }
}

/// An `i2c_set`, checked as far as it can be without the device (5.27): whether there is one
/// there, and whether the bytes fit it, is the session's to check.
fn i2c_set<'a>(field: &impl Fn(&'static str) -> Field<'a>) -> Result<Incoming, String> {
    let address = field("address");
    let register = field("register");
    let data = unbase64(&field("data").string()?).map_err(|e| format!("i2c_set: {e}"))?;
    if !(1..=I2C_SET_MAX).contains(&data.len()) {
        return Err(format!(
            "i2c_set: {} bytes of data; one sets 1 to {I2C_SET_MAX}",
            data.len()
        ));
    }
    Ok(Incoming::I2cSet {
        t: field("t").time()?,
        sda: field("sda").pin()?,
        scl: field("scl").pin()?,
        address: u8::try_from(address.int()?)
            .ok()
            .filter(|&a| a < 0x80)
            .ok_or_else(|| address.error("is not a 7-bit address"))?,
        register: u32::try_from(register.int()?)
            .ok()
            .filter(|&r| r < 1 << 16)
            .ok_or_else(|| register.error("is not a register from 0 to 65535"))?,
        data,
    })
}

/// The rule of an `sd_fault`, checked as far as it can be without the card (5.20).
fn sd_fault<'a>(field: &impl Fn(&'static str) -> Field<'a>) -> Result<Fault, String> {
    let op = match field("op").string()?.as_str() {
        "read" => Op::Read,
        "write" => Op::Write,
        "erase" => Op::Erase,
        op => {
            return Err(format!(
                "sd_fault: \"op\" {op:?} is not read, write or erase"
            ));
        }
    };
    let delay = field("delay").optional()?;
    let action = match (field("action").string()?.as_str(), delay) {
        ("error", None) if op == Op::Erase => {
            return Err("sd_fault: an erase cannot fail, only be delayed".into());
        }
        ("error", None) => Action::Error,
        ("error", Some(_)) => return Err("sd_fault: an error takes no \"delay\"".into()),
        ("delay", Some(ns @ 1..=SD_DELAY_MAX)) => Action::Delay(ns),
        ("delay", Some(ns)) => {
            return Err(format!(
                "sd_fault: a delay of {ns} ns; one is 1 ns to {SD_DELAY_MAX} ns (10 s)"
            ));
        }
        ("delay", None) => return Err("sd_fault: a delay takes \"delay\"".into()),
        ("observe", None) => Action::Observe,
        ("observe", Some(_)) => return Err("sd_fault: an observe takes no \"delay\"".into()),
        (action, _) => {
            return Err(format!(
                "sd_fault: \"action\" {action:?} is not error, delay or observe"
            ));
        }
    };
    let power_loss = match field("power_loss").optional_string()?.as_deref() {
        None => None,
        Some(_) if op != Op::Write || !matches!(action, Action::Delay(_)) => {
            return Err("sd_fault: \"power_loss\" goes with a delayed write only".into());
        }
        Some("old") => Some(Left::Old),
        Some("unreadable") => Some(Left::Unreadable),
        Some(left) => {
            return Err(format!(
                "sd_fault: \"power_loss\" {left:?} is not old or unreadable"
            ));
        }
    };
    let count = match field("count").optional()? {
        Some(0) => return Err("sd_fault: a \"count\" of 0".into()),
        count => count,
    };
    let blocks = match field("blocks").numbers()?.as_deref() {
        None => None,
        Some(&[first, last]) if first <= last => Some((first, last)),
        Some(&[first, last]) => {
            return Err(format!(
                "sd_fault: \"blocks\" {first} to {last}: the last before the first"
            ));
        }
        Some(_) => return Err("sd_fault: \"blocks\" is not [first, last]".into()),
    };
    Ok(Fault {
        id: field("id").time()?,
        op,
        action,
        power_loss,
        blocks,
        count,
    })
}

struct Field<'a> {
    msg: &'a Json,
    kind: &'a str,
    key: &'a str,
}

impl Field<'_> {
    fn error(&self, what: &str) -> String {
        format!("{}: \"{}\" {what}", self.kind, self.key)
    }
    /// `None` for an absent field or `null` (protocol §2: the two mean the same).
    fn value(&self) -> Option<&Json> {
        self.msg.get(self.key).filter(|v| **v != Json::Null)
    }
    fn int(&self) -> Result<i64, String> {
        match self.value() {
            Some(Json::Int(v)) => Ok(*v),
            Some(_) => Err(self.error("is not an integer")),
            None => Err(self.error("is missing")),
        }
    }
    fn boolean(&self) -> Result<bool, String> {
        match self.value() {
            Some(Json::Bool(v)) => Ok(*v),
            Some(_) => Err(self.error("is not true or false")),
            None => Err(self.error("is missing")),
        }
    }
    fn time(&self) -> Result<u64, String> {
        u64::try_from(self.int()?).map_err(|_| self.error("is negative"))
    }
    fn optional(&self) -> Result<Option<u64>, String> {
        self.value().map(|_| self.time()).transpose()
    }
    fn string(&self) -> Result<String, String> {
        match self.value() {
            Some(Json::Str(s)) => Ok(s.clone()),
            Some(_) => Err(self.error("is not a string")),
            None => Err(self.error("is missing")),
        }
    }
    /// `None` for an absent field or `null`.
    fn optional_string(&self) -> Result<Option<String>, String> {
        self.value().map(|_| self.string()).transpose()
    }
    fn pin(&self) -> Result<u8, String> {
        pin(self.int()?).ok_or_else(|| self.error("is not a GPIO number"))
    }
    /// An array of non-negative integers; `None` when absent or `null`.
    fn numbers(&self) -> Result<Option<Vec<u64>>, String> {
        let Some(value) = self.value() else {
            return Ok(None);
        };
        let items = value
            .as_arr()
            .ok_or_else(|| self.error("is not an array"))?;
        items
            .iter()
            .map(|v| match v {
                Json::Int(n) => u64::try_from(*n).ok(),
                _ => None,
            })
            .collect::<Option<_>>()
            .map(Some)
            .ok_or_else(|| self.error("holds something other than non-negative integers"))
    }
    /// A pin set; absent or `null` is the empty set.
    fn pins(&self) -> Result<Vec<u8>, String> {
        let Some(value) = self.value() else {
            return Ok(Vec::new());
        };
        let items = value
            .as_arr()
            .ok_or_else(|| self.error("is not an array"))?;
        items
            .iter()
            .map(|v| match v {
                Json::Int(p) => pin(*p),
                _ => None,
            })
            .collect::<Option<_>>()
            .ok_or_else(|| self.error("holds something other than GPIO numbers"))
    }
    /// `[pin, level]` pairs, a level being 0 or 1.
    fn levels(&self) -> Result<Vec<(u8, bool)>, String> {
        let items = match self.value() {
            Some(value) => value
                .as_arr()
                .ok_or_else(|| self.error("is not an array"))?,
            None => return Err(self.error("is missing")),
        };
        items
            .iter()
            .map(|pair| match pair.as_arr() {
                Some([Json::Int(p), Json::Int(level @ (0 | 1))]) => {
                    pin(*p).map(|p| (p, *level == 1))
                }
                _ => None,
            })
            .collect::<Option<_>>()
            .ok_or_else(|| self.error("holds something other than [pin, level] pairs"))
    }
}

fn pin(v: i64) -> Option<u8> {
    u8::try_from(v).ok().filter(|&p| p < 64)
}

/// A pin set as a JSON array, lowest pin first.
fn pins(mask: u64) -> String {
    let list: Vec<String> = (0..64)
        .filter(|p| mask & 1 << p != 0)
        .map(|p| p.to_string())
        .collect();
    format!("[{}]", list.join(","))
}

fn opt<T: std::fmt::Display>(v: Option<T>) -> String {
    v.map_or("null".into(), |v| v.to_string())
}

fn escape(s: &str) -> String {
    esp_soc::web::json_escape(s)
}

pub fn hello(clock: &str) -> String {
    let chip = crate::chip::selected().name;
    format!(
        r#"{{"type":"hello","version":{VERSION},"chip":"{chip}","clock":"{clock}","esp32sim":"{ESP32SIM}"}}"#
    )
}

pub fn sync(t: u64) -> String {
    format!(r#"{{"type":"sync","t":{t}}}"#)
}

pub fn uart_tx(seq: u64, t: u64, route: &UartRoute, data: &[u8]) -> String {
    format!(
        r#"{{"type":"uart_tx","seq":{seq},"t":{t},"port":{},"tx_pins":{},"baud":{},"data":"{}"}}"#,
        route.port,
        pins(route.tx_pins),
        opt(route.baud),
        base64(data)
    )
}

pub fn uart_cfg(seq: u64, t: u64, route: &UartRoute) -> String {
    format!(
        r#"{{"type":"uart_cfg","seq":{seq},"t":{t},"port":{},"tx_pins":{},"rx_pin":{},"baud":{}}}"#,
        route.port,
        pins(route.tx_pins),
        opt(route.rx_pin),
        opt(route.baud)
    )
}

pub fn gpio_out(seq: u64, t: u64, changes: &[(u8, bool)], enabled: u64, output: u64) -> String {
    let changes: Vec<String> = changes
        .iter()
        .map(|&(pin, level)| format!("[{pin},{}]", u8::from(level)))
        .collect();
    format!(
        r#"{{"type":"gpio_out","seq":{seq},"t":{t},"changes":[{}],"enabled":{},"output":{}}}"#,
        changes.join(","),
        pins(enabled),
        pins(output)
    )
}

/// `reset` (5.5): `cause` the ROM's reset reason, `hint` the reset-reason hint register as the
/// guest left it.
pub fn reset(seq: u64, t: u64, cause: u32, hint: u32) -> String {
    format!(r#"{{"type":"reset","seq":{seq},"t":{t},"cause":{cause},"hint":{hint}}}"#)
}

pub fn eth_tx(seq: u64, t: u64, data: &[u8]) -> String {
    format!(
        r#"{{"type":"eth_tx","seq":{seq},"t":{t},"data":"{}"}}"#,
        base64(data)
    )
}

/// An H4 packet the guest's Bluetooth host sent its controller, with its packet-type byte (5.22).
pub fn hci_tx(seq: u64, t: u64, data: &[u8]) -> String {
    format!(
        r#"{{"type":"hci_tx","seq":{seq},"t":{t},"data":"{}"}}"#,
        base64(data)
    )
}

/// What one of the peer's rules did to the SD card (5.20): not an event.
pub fn sd_op(t: u64, f: &Faulted) -> String {
    let (action, delay) = match f.action {
        Action::Error => ("error", "null".to_string()),
        Action::Delay(ns) => ("delay", ns.to_string()),
        Action::Observe => ("observe", "null".to_string()),
    };
    format!(
        r#"{{"type":"sd_op","t":{t},"fault":{},"op":"{}","blocks":[{},{}],"action":"{action}","delay":{delay},"written":{}}}"#,
        f.fault,
        f.op.name(),
        f.blocks.0,
        f.blocks.1,
        f.written
    )
}

/// The SD card lost its power at `t` in the middle of a write that a rule of the peer's delayed, and
/// what is left of the block is not what the guest wrote (5.20): not an event.
pub fn sd_lost(t: u64, lost: &Lost) -> String {
    format!(
        r#"{{"type":"sd_lost","t":{t},"fault":{},"block":{},"left":"{}"}}"#,
        lost.fault,
        lost.block,
        lost.left.name()
    )
}

/// A write or a read of one of the board's I2C devices, once it ended (5.27): `i2c_write` with
/// the data the guest wrote after the pointer, `i2c_read` with the bytes it read. Not an event:
/// the device has answered already.
pub fn i2c_transfer(t: u64, x: &Transfer) -> String {
    format!(
        r#"{{"type":"{}","t":{t},"sda":{},"scl":{},"address":{},"register":{},"data":"{}"}}"#,
        if x.read { "i2c_read" } else { "i2c_write" },
        x.sda,
        x.scl,
        x.address,
        opt(x.register),
        base64(&x.data)
    )
}

/// The peer's `i2c_set` for the device at `address` on the bus of `sda` and `scl` is in its
/// cells from `t` on, or, with `applied` false, never will be: the supply went off first (5.27).
/// Not an event: nothing answers it.
pub fn i2c_set_ack(t: u64, sda: u8, scl: u8, address: u8, applied: bool) -> String {
    format!(
        r#"{{"type":"i2c_set_ack","t":{t},"sda":{sda},"scl":{scl},"address":{address},"applied":{applied}}}"#
    )
}

/// What the slot holds after the peer's `sd_card`, and why the change was refused, if it was
/// (5.19).
pub fn sd_card_ack(t: u64, image: Option<&str>, error: Option<&str>) -> String {
    let quoted = |v: Option<&str>| v.map_or("null".into(), |v| format!(r#""{}""#, escape(v)));
    format!(
        r#"{{"type":"sd_card_ack","t":{t},"image":{},"error":{}}}"#,
        quoted(image),
        quoted(error)
    )
}

/// The file of `--flash-out` holds the flash of the turn at `t`, unless `error` says why it does
/// not (5.21). Not an event: the turn it answers is still going on.
pub fn flash_dump_ack(t: u64, error: Option<&str>) -> String {
    let error = error.map_or("null".into(), |e| format!(r#""{}""#, escape(e)));
    format!(r#"{{"type":"flash_dump_ack","t":{t},"error":{error}}}"#)
}

/// The flash holds the file of the peer's `flash_write` in the turn at `t`, unless `error` says
/// why it does not (5.25). Not an event: the turn it answers is still going on.
pub fn flash_write_ack(t: u64, error: Option<&str>) -> String {
    let error = error.map_or("null".into(), |e| format!(r#""{}""#, escape(e)));
    format!(r#"{{"type":"flash_write_ack","t":{t},"error":{error}}}"#)
}

/// A digest as it goes on the socket: 16 lowercase hexadecimal digits, a string, since a JSON
/// number loses precision above 2^53 in some parsers (5.28).
fn hex64(digest: u64) -> String {
    format!(r#""{digest:016x}""#)
}

/// A complete frame of the RGB panel changed its picture at `t`: its size and the digest of its
/// bytes (5.28). Not an event: nothing answers it.
pub fn lcd_frame(t: u64, width: u32, height: u32, digest: u64) -> String {
    format!(
        r#"{{"type":"lcd_frame","t":{t},"width":{width},"height":{height},"digest":{}}}"#,
        hex64(digest)
    )
}

/// The file of the peer's `lcd_read` holds the pixels of `frame`, the last `lcd_frame` sent, in
/// the turn at `t`; with no frame sent yet, nothing was written and the three are `null`; `error`
/// says why the file could not be written (5.28). Not an event: the turn it answers is still going
/// on.
pub fn lcd_read_ack(t: u64, frame: Option<(u32, u32, u64)>, error: Option<&str>) -> String {
    let (width, height, digest) = frame.map_or(
        ("null".into(), "null".into(), "null".into()),
        |(w, h, d)| (w.to_string(), h.to_string(), hex64(d)),
    );
    let error = error.map_or("null".into(), |e| format!(r#""{}""#, escape(e)));
    format!(
        r#"{{"type":"lcd_read_ack","t":{t},"width":{width},"height":{height},"digest":{digest},"error":{error}}}"#
    )
}

/// Where the boot's uptime counter, the one `esp_timer_get_time()` reads, counted zero: no
/// sooner than the first time, no later than the second; `null` for both when the runner no
/// longer knows (5.24). Not an event: nothing answers it.
pub fn uptime(t: u64, zero: Option<(u64, u64)>) -> String {
    let (earliest, latest) = zero.map_or(("null".into(), "null".into()), |(e, l)| {
        (e.to_string(), l.to_string())
    });
    format!(r#"{{"type":"uptime","t":{t},"earliest":{earliest},"latest":{latest}}}"#)
}

/// A wake source a deep sleep armed, by ESP-IDF's name for it (5.26): `esp_sleep_enable_*_wakeup`'s
/// `*`, the sources a deep sleep of one of the chips can wake from, in the order `sleep` gives
/// them.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Wake {
    Ext0,
    Ext1,
    Gpio,
    Timer,
    Touch,
    Ulp,
}

impl Wake {
    pub fn name(self) -> &'static str {
        match self {
            Wake::Ext0 => "ext0",
            Wake::Ext1 => "ext1",
            Wake::Gpio => "gpio",
            Wake::Timer => "timer",
            Wake::Touch => "touch",
            Wake::Ulp => "ulp",
        }
    }
}

/// The boot went into deep sleep no sooner than `earliest` and no later than `latest`, with
/// `wakes` armed to wake it (5.26). Not an event: nothing answers it.
pub fn sleep(t: u64, earliest: u64, latest: u64, wakes: &[Wake]) -> String {
    let wakes: Vec<String> = wakes.iter().map(|w| format!(r#""{}""#, w.name())).collect();
    format!(
        r#"{{"type":"sleep","t":{t},"earliest":{earliest},"latest":{latest},"wakes":[{}]}}"#,
        wakes.join(",")
    )
}

pub fn console(t: u64, data: &[u8]) -> String {
    format!(r#"{{"type":"console","t":{t},"data":"{}"}}"#, base64(data))
}

/// What the emulator dropped or refused (protocol 5.8).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum WarnKind {
    RxFifoOvf,
    FrmErr,
    UnroutedRx,
    /// `gpio_in` on a pin the guest drives: one per pin and message, never merged, no `bytes`.
    InputOnOutput,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Warn {
    pub t: u64,
    pub kind: WarnKind,
    /// `None` for `unrouted_rx`, where no UART received the bytes, and for `input_on_output`.
    pub port: Option<usize>,
    pub pin: u8,
    /// The route's baud, for `frm_err`.
    pub baud: Option<u32>,
    pub bytes: u64,
}

pub fn warn(w: &Warn) -> String {
    let (kind, detail) = match w.kind {
        WarnKind::RxFifoOvf => (
            "rxfifo_ovf",
            format!(
                "UART{} RX FIFO full (128 bytes) on GPIO {}: {} bytes dropped",
                w.port.unwrap_or_default(),
                w.pin,
                w.bytes
            ),
        ),
        WarnKind::FrmErr => (
            "frm_err",
            format!(
                "UART{} on GPIO {} runs at {}, not at the sender's baud: {} bytes dropped as frame errors",
                w.port.unwrap_or_default(),
                w.pin,
                w.baud.map_or("no baud".into(), |b| format!("{b} baud")),
                w.bytes
            ),
        ),
        WarnKind::UnroutedRx => (
            "unrouted_rx",
            format!(
                "uart_rx on GPIO {}, which no UART receives on: {} bytes dropped",
                w.pin, w.bytes
            ),
        ),
        WarnKind::InputOnOutput => (
            "input_on_output",
            format!(
                "gpio_in on GPIO {}, which the guest drives as an output: the level is applied all the same",
                w.pin
            ),
        ),
    };
    let mut out = format!(r#"{{"type":"warn","t":{},"kind":"{kind}""#, w.t);
    if let Some(port) = w.port {
        let _ = write!(out, r#","port":{port}"#);
    }
    let _ = write!(out, r#","pin":{}"#, w.pin);
    if w.kind == WarnKind::FrmErr {
        let _ = write!(out, r#","baud":{}"#, opt(w.baud));
    }
    if w.kind != WarnKind::InputOnOutput {
        let _ = write!(out, r#","bytes":{}"#, w.bytes);
    }
    let _ = write!(out, r#","detail":"{}"}}"#, escape(&detail));
    out
}

/// Per UART port, for `stats`.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct PortStats {
    /// Whether the port carried a watched route during the run: only those are reported.
    pub watched: bool,
    pub tx_bytes: u64,
    pub rx_bytes: u64,
    pub rxfifo_ovf: u64,
    pub frm_err: u64,
}

/// The Wi-Fi station's link, for `stats` with `--wifi` (5.9).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct WifiStats {
    /// `eth_tx` messages: Ethernet frames the station sent.
    pub eth_tx: u64,
    /// `eth_rx` frames the station's link took.
    pub eth_rx: u64,
    /// `eth_rx` frames that came due while the access point was off the air, or that it still
    /// held when it went off.
    pub eth_rx_dropped: u64,
    /// Frames from the air the station's receive ring had no descriptor for (esp32sim's
    /// `StationLink::rx_dropped`), beacons included.
    pub rx_dropped: u64,
    /// Frames the station sent that the relay dropped: longer than 1518 bytes, or more than 64
    /// in one slice (`StationLink::tx_dropped`).
    pub eth_tx_dropped: u64,
}

/// The stalls of a guest that polls a delayed SD card, for `stats` with `--sd-stall` (5.9).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct SdStallStats {
    pub count: u64,
    /// How long they took in all, in emulated nanoseconds.
    pub ns: u64,
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Stats {
    pub resets: u64,
    pub turns: u64,
    /// The guest's instructions on every core over the whole run (`Guest::instructions`).
    pub instructions: u64,
    pub uart: [PortStats; 3],
    pub unrouted_rx_bytes: u64,
    /// `gpio_in` levels on a pin the guest drove as an output, one per `input_on_output` warning.
    pub inputs_on_output: u64,
    pub inputs_not_applied: u64,
    pub rx_bytes_not_paced: u64,
    /// With `--wifi` only.
    pub wifi: Option<WifiStats>,
    /// With `--realtime` only: how many times esp32sim skipped a lag behind wall time.
    pub rt_resyncs: Option<u64>,
    /// With `--console-port usb` only: the bytes of `console_rx` that came due while the board's
    /// supply was off, which no USB device took.
    pub console_rx_lost: Option<u64>,
    /// With `--sd-stall` only.
    pub sd_stall: Option<SdStallStats>,
}

/// `end` and its extra fields: `stop` and `detail` for `emulator`, `detail` for `protocol_error`.
pub fn stats(t: u64, end: &str, extra: &[(&str, &str)], s: &Stats) -> String {
    let mut out = format!(r#"{{"type":"stats","t":{t},"end":"{end}""#);
    for (key, value) in extra {
        let _ = write!(out, r#","{key}":"{}""#, escape(value));
    }
    let uart: Vec<String> = (0..3)
        .filter(|&port| s.uart[port].watched)
        .map(|port| {
            let p = &s.uart[port];
            format!(
                r#"{{"port":{port},"tx_bytes":{},"rx_bytes":{},"rxfifo_ovf":{},"frm_err":{}}}"#,
                p.tx_bytes, p.rx_bytes, p.rxfifo_ovf, p.frm_err
            )
        })
        .collect();
    let _ = write!(
        out,
        r#","resets":{},"turns":{},"uart":[{}],"unrouted_rx_bytes":{},"inputs_on_output":{},"inputs_not_applied":{},"rx_bytes_not_paced":{},"instructions":{}"#,
        s.resets,
        s.turns,
        uart.join(","),
        s.unrouted_rx_bytes,
        s.inputs_on_output,
        s.inputs_not_applied,
        s.rx_bytes_not_paced,
        s.instructions
    );
    if let Some(w) = &s.wifi {
        let _ = write!(
            out,
            r#","wifi":{{"eth_tx":{},"eth_tx_dropped":{},"eth_rx":{},"eth_rx_dropped":{},"rx_dropped":{}}}"#,
            w.eth_tx, w.eth_tx_dropped, w.eth_rx, w.eth_rx_dropped, w.rx_dropped
        );
    }
    if let Some(resyncs) = s.rt_resyncs {
        let _ = write!(out, r#","rt_resyncs":{resyncs}"#);
    }
    if let Some(lost) = s.console_rx_lost {
        let _ = write!(out, r#","console_rx_lost":{lost}"#);
    }
    if let Some(stall) = s.sd_stall {
        let _ = write!(
            out,
            r#","sd_stall":{{"count":{},"ns":{}}}"#,
            stall.count, stall.ns
        );
    }
    out.push('}');
    out
}

// In a file of its own, so that `make docs-check` tells a test-only change by its path.
#[cfg(test)]
mod tests;

/// A virtual station transition, sequenced before Ethernet at the same boundary.
pub fn wifi_link(seq: u64, t: u64, ready: bool) -> String {
    format!(r#"{{"type":"wifi_link","seq":{seq},"t":{t},"ready":{ready}}}"#)
}
