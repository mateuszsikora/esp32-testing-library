//! esp32tl-runner: runs an unmodified ESP32 image in esp32sim with the esp32tl harness attached
//! (plan §4.2). The guest's console, UART0 unless `--console-port usb`, goes to stdout, and only
//! it, so that whoever reads stdout gets the guest's output as the guest wrote it; everything the
//! runner says goes to stderr. Under the
//! backend the two meet again: pytest-embedded's `DuplicateStdoutPopen` writes both into one log.
//! With `--board socket:PATH` or `tcp:HOST:PORT` the chip's pins are wired to a peer on that
//! socket, which speaks the link protocol of `docs/protocol.md`; `--console socket` or `both`
//! sends the console to the peer as well, and `socket` keeps it off stdout. `--console-port usb`
//! makes the chip's USB-Serial/JTAG controller the console in place of UART0, on stdout and on
//! the socket alike; UART0 then goes nowhere but to a peer that watches its TX pin.
//!
//! Without `--board`, a run the emulator ends prints one line on stderr,
//! `esp32tl-runner: stop: VARIANT at T s (W s wall, N resets)`, naming the `Stop` that ended it
//! (T: emulated seconds, six decimals; W: wall seconds, one decimal). With `--board`, every end of
//! a run that starts, a failed connection included, prints
//! `esp32tl-runner: end: CAUSE at T s (W s wall, N resets, K turns, I instructions, S slices, U s
//! user CPU, B blocks compiled)` instead: I counts the guest's instructions on every core, S the
//! run loop's slices, U the runner's user CPU time, B the blocks esp32sim compiled to the host's
//! machine code on every core since the run started, regions on the RISC-V chips (0 where it has
//! no native code for the chip on this host). The
//! exit codes
//! (protocol §9):
//!
//! - 0: the run reached `--max-seconds` (`Stop::Halted`); with `--board` also a `stop` from the
//!   peer, or `SIGTERM` or `SIGINT`;
//! - 1: the emulator stopped for any other reason; without `--board` a second line gives the stop
//!   with its fields, with it the end line does;
//! - 3: a protocol error by the peer;
//! - 4: the peer is gone, or never answered the connection; with `--parent-fd`, also the process
//!   that started the runner (see [`parent`]);
//! - 5: under `--no-bt`, the guest started its Bluetooth controller;
//! - 6: under `--bt`, esp32sim could not start the guest's Bluetooth controller.
//!
//! With `--bt ELF` the guest's Bluetooth controller is the peer's: esp32sim's VHCI hooks, over the
//! symbols of `ELF`, hand the guest's H4 packets to the [`hci::Forwarder`], and the run loop sends
//! them to the peer as `hci_tx` and gives the guest the peer's `hci_rx` (protocol 5.22).
//! esp32sim keeps its `[ble]` lines for the run loop, which prints them on stderr at the end of
//! each slice as esp32sim would, and ends the run at the end of the slice in which one says it
//! could not start the controller (`chip::BT_CONTROLLER_FAILURES`), with `stats`
//! `end: bt_controller_failed`, the line as `detail`, and exit code 6 (protocol §9).
//!
//! With `--no-bt ELF` the guest has no Bluetooth controller: a stub at ELF's
//! `esp_bt_controller_init` returns `ESP_ERR_NOT_SUPPORTED` in place of ESP-IDF's controller,
//! which esp32sim does not model, and the run loop ends the run at the end of the slice the guest
//! called it in, with `stats` `end: bt_controller` and exit code 5 (protocol §9).
//!
//! With `--flash-out PATH` the end of the run writes the whole flash to `PATH` (protocol 5.21),
//! unless the connection failed, the process panicked or a signal killed it.
//!
//! A usage error, or an input that cannot be loaded, exits 2 before the run starts, without the
//! stop line. esp32sim exits 2 on a usage error too, but not on every bad input: it panics on a
//! ROM ELF it cannot load.
//!
//! A panic, in the runner or in esp32sim during the run, exits 101 with Rust's panic message and
//! no stop line.
//!
//! Without `--board` the runner installs no signal handler, so a signal ends the run where it is,
//! without the stop line, and the process dies of it: a shell sees 128 + the signal's number,
//! Python's `Popen` its negative. That is how a test run ends unless the test waited for the end
//! of the run: `Esp32Sim.close` (`esp32tl/backends/esp32sim.py`) sends a runner still running
//! `SIGTERM` at teardown, then `SIGKILL` after 5 s. With `--board`, once the connection is made,
//! `SIGTERM` and `SIGINT` end the run with `stats` and exit 0 (protocol §9), and a second one ends
//! the process at once, with 128 + the signal's number.
mod card_wait;
mod chip;
mod cli;
mod display;
mod event_stop;
mod hci;
mod i2c;
mod parent;
mod protocol;
mod sd_card;
mod session;
mod socket_board;
mod transport;

use chip::Target;
use esp_soc::Stop;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::sync::Arc;
use std::sync::atomic::AtomicBool;

/// `Console::mask` bit for the USB-Serial/JTAG controller.
const CONSOLE_USB: u32 = 1;
/// `Console::mask` bit for UART0.
const CONSOLE_UART0: u32 = 2;

fn main() -> ExitCode {
    if std::env::args().nth(1).as_deref() == Some("--runtime-version") {
        println!("{} {}", env!("CARGO_PKG_VERSION"), env!("ESP32SIM_REV"));
        return ExitCode::SUCCESS;
    }
    let opts = match cli::parse(std::env::args().skip(1)) {
        Ok(opts) => opts,
        Err(cli::Error::Help) => {
            eprint!("{}", cli::USAGE);
            return ExitCode::SUCCESS;
        }
        Err(cli::Error::Usage(message)) => return usage_error(&message),
    };
    chip::select(opts.chip);
    match opts.chip.name {
        "esp32" => go::<esp32::Machine>(&opts),
        "esp32s3" => go::<esp32s3::Machine>(&opts),
        "esp32c3" => go::<esp32c3::Machine>(&opts),
        "esp32c6" => go::<esp32c6::Machine>(&opts),
        "esp32p4" => match p4_rev3(&opts) {
            Ok(true) => go::<chip::esp32p4::P4<esp32p4::RevGe3>>(&opts),
            Ok(false) => go::<chip::esp32p4::P4<esp32p4::RevLt3>>(&opts),
            Err(message) => fail(&message),
        },
        "esp32s31" => go::<chip::esp32s31::S31>(&opts),
        name => unreachable!("--chip {name} has no machine"),
    }
}

/// Whether the P4 of this run is the rev ≥ 3 model, as the images' headers ask
/// (`chip::esp32p4::rev3`): the header at the flash's bootloader offset, from the last
/// `--flash-at` file that covers it, and each file's own first bytes. Says which on stderr.
fn p4_rev3(opts: &cli::Opts) -> Result<bool, String> {
    use std::io::{Read, Seek, SeekFrom};
    let header = |path: &Path, at: u64| -> Result<Vec<u8>, String> {
        let mut head = Vec::with_capacity(24);
        std::fs::File::open(path)
            .and_then(|mut f| {
                f.seek(SeekFrom::Start(at))?;
                f.take(24).read_to_end(&mut head)
            })
            .map_err(|e| format!("{}: {e}", path.display()))?;
        Ok(head)
    };
    let boot = chip::esp32p4::BOOTLOADER_OFFSET;
    let mut bootloader = None;
    let mut others = Vec::new();
    for (offset, path) in &opts.flash_at {
        if *offset != boot {
            others.push(header(path, 0)?);
        }
        let len = std::fs::metadata(path)
            .map_err(|e| format!("{}: {e}", path.display()))?
            .len() as usize;
        if *offset <= boot && boot < offset + len {
            bootloader = Some(header(path, (boot - offset) as u64)?);
        }
    }
    let rev3 = chip::esp32p4::rev3(bootloader.as_deref(), &others);
    eprintln!(
        "esp32tl-runner: ESP32-P4 {}, as the images are built",
        if rev3 {
            "rev ≥ 3 (v3.1)"
        } else {
            "rev < 3 (v1.0)"
        }
    );
    Ok(rev3)
}

/// The run on the chip `T`, from the setup to the line that ends it.
fn go<T: Target>(opts: &cli::Opts) -> ExitCode {
    let shared = opts.board.as_ref().map(|_| socket_board::Shared::default());
    let card = match opts
        .sd_card
        .as_ref()
        .map(|(image, wiring)| slot(image.as_deref(), *wiring))
    {
        Some(Ok(card)) => Some(card),
        Some(Err(message)) => return fail(&message),
        None => None,
    };
    let devices = match i2c_devices(&opts.i2c) {
        Ok(devices) => devices,
        Err(message) => return fail(&message),
    };
    let hci = (!opts.bt.is_empty()).then(hci::Shared::default);
    let board = shared.clone().map(|shared| {
        let board = socket_board::SocketBoard::new(shared, card.clone());
        match &devices {
            Some(devices) => board.with_i2c(devices.clone(), opts.chip.i2c_buses),
            None => board,
        }
    });
    let (mut m, rom, images) = match setup::<T>(opts, board, card.clone(), hci.clone()) {
        Ok(loaded) => loaded,
        Err(message) => return fail(&message),
    };
    if let (Some(board), Some(shared)) = (&opts.board, shared) {
        let bt = hci.zip(images);
        let carried = Carried { card, i2c: devices };
        return run_with_board(opts, board, shared, carried, bt, &mut m, &rom);
    }
    let wall = std::time::Instant::now();
    let stop = chip::run_free(&mut m);
    report_card(card.as_ref());
    if let Some(path) = &opts.flash_out {
        session::write_flash_at_end(path, &session::Guest::flash(&m));
    }
    eprintln!(
        "esp32tl-runner: stop: {} at {:.6} s ({:.1} s wall, {} resets)",
        stop_name(&stop),
        m.machine_ref().seconds(),
        wall.elapsed().as_secs_f64(),
        m.machine_ref().reboots
    );
    match stop {
        Stop::Halted => ExitCode::SUCCESS,
        stop => {
            eprintln!("esp32tl-runner: the emulator stopped before --max-seconds: {stop:?}");
            ExitCode::from(1)
        }
    }
}

fn usage_error(message: &str) -> ExitCode {
    eprintln!("esp32tl-runner: {message}");
    eprintln!("run esp32tl-runner --help for the usage");
    ExitCode::from(2)
}

fn fail(message: &str) -> ExitCode {
    eprintln!("esp32tl-runner: {message}");
    ExitCode::from(2)
}

/// What the socket board carries besides the peer's pins: the SD card slot of `--sd-spi` and the
/// devices of `--i2c-device`.
struct Carried {
    card: Option<sd_card::Shared>,
    i2c: Option<i2c::Shared>,
}

/// The run with a peer on the socket: connect, then the session of `docs/protocol.md`.
fn run_with_board<T: Target>(
    opts: &cli::Opts,
    board: &cli::Board,
    shared: socket_board::Shared,
    Carried { card, i2c }: Carried,
    bt: Option<(hci::Shared, hci::Images)>,
    m: &mut T,
    rom: &[u8],
) -> ExitCode {
    let signal = Arc::new(AtomicBool::new(false));
    // Before the connection: a parent that ends meanwhile ends the run at the handshake.
    let parent_gone = Arc::new(AtomicBool::new(false));
    if let Some(fd) = opts.parent_fd
        && let Err(message) = parent::watch(fd, parent_gone.clone(), signal.clone())
    {
        return fail(&message);
    }
    let link = match board {
        cli::Board::Socket(path) => transport::SocketLink::unix(path, signal.clone()),
        cli::Board::Tcp(address) => {
            transport::SocketLink::tcp(address, opts.peer_timeout, signal.clone())
        }
    };
    let mut link = match link {
        Ok(link) => link,
        Err(e) => {
            eprintln!("esp32tl-runner: end: cannot connect to the peer at {board}: {e}");
            return ExitCode::from(4);
        }
    };
    // From here SIGTERM and SIGINT end the run with `stats` (protocol §9): the handlers only set
    // the flag, which the run loop reads between slices and the socket between short blocking
    // waits. Until the connection is made, they kill the process as usual. A second signal kills
    // it all the same, with 128 + the signal's number, as a shell reports it.
    for sig in [signal_hook::consts::SIGTERM, signal_hook::consts::SIGINT] {
        let registered =
            signal_hook::flag::register_conditional_shutdown(sig, 128 + sig, signal.clone())
                .and_then(|_| signal_hook::flag::register(sig, signal.clone()));
        if let Err(e) = registered {
            return fail(&format!("cannot handle signal {sig}: {e}"));
        }
    }
    link.set_write_timeout(opts.peer_timeout);
    let wall = std::time::Instant::now();
    let session = session::Session::new(
        m,
        &mut link,
        shared.clone(),
        session::Options {
            end_cycle: end_cycle(opts),
            console: opts.console != cli::Console::Stdout,
            usb_console: opts.console_port == cli::ConsolePort::Usb,
            uart0_stream: opts.console_port == cli::ConsolePort::Uart0 && !opts.chip.uart_pins,
            peer_timeout: opts.peer_timeout,
            signal: &signal,
            parent_gone: opts.parent_fd.map(|_| &*parent_gone),
            wifi: opts.wifi.as_ref(),
            rom,
            card: card.clone(),
            i2c,
            realtime: opts.realtime,
            sd_stall: opts.sd_stall,
            flash_out: opts.flash_out.as_deref(),
            hci: bt.as_ref().map(|(hci, _)| hci.clone()),
            bt_images: bt.map(|(_, images)| images),
            no_bt: opts.no_bt.is_some(),
        },
    );
    let (end, stats) = session.run();
    // whatever the guest printed before the end comes out before what the runner says
    m.machine().drain_console();
    report_card(card.as_ref());
    if opts.sd_stall {
        let stalls = shared.borrow().card_wait.stats;
        eprintln!(
            "esp32tl-runner: SD card: the guest stalled {} times, for {:.6} s",
            stalls.count,
            protocol::ns(stalls.cycles) as f64 / 1e9
        );
    }
    // Retain upstream's radio diagnostics, including why a virtual station never joined.
    // Its private network is inactive in relay mode, so do not print that network's counters.
    if opts.wifi.is_some() {
        for line in m
            .wifi_report()
            .lines()
            .filter(|line| line.starts_with("[emu] wifi"))
        {
            eprintln!("{line}");
        }
    }
    let cause = match &end {
        session::End::MaxSeconds => "max_seconds".to_string(),
        session::End::Stop => "stop from the peer".to_string(),
        session::End::Signal => "signal".to_string(),
        session::End::Emulator(stop) => {
            format!("the emulator stopped before --max-seconds: {stop:?}")
        }
        session::End::Protocol(detail) => {
            format!("protocol error by the peer at {board}: {detail}")
        }
        session::End::PeerGone(detail) => format!("the peer at {board} is gone: {detail}"),
        session::End::BtController => format!(
            "the guest called {BT_CONTROLLER_INIT}, and the run has no --bt: it has no Bluetooth controller"
        ),
        session::End::BtControllerFailed(line) => {
            format!("esp32sim could not start the guest's Bluetooth controller: {line}")
        }
    };
    // tools/idle_skip/measure.py and tools/sd_poll/compare.py read this line: a change to its
    // format changes their `END` too
    eprintln!(
        "esp32tl-runner: end: {cause} at {:.6} s ({:.1} s wall, {} resets, {} turns, {} instructions, {} slices, {:.2} s user CPU, {} blocks compiled)",
        m.machine_ref().seconds(),
        wall.elapsed().as_secs_f64(),
        stats.resets,
        stats.turns,
        stats.instructions,
        session::SLICES.load(std::sync::atomic::Ordering::Relaxed),
        user_cpu(),
        compiled(m.machine_ref())
    );
    ExitCode::from(end.exit_code())
}

/// The blocks esp32sim compiled to native code on every core since the run started, across
/// resets and power cycles, which keep the cores and their counters; on the RISC-V chips the
/// regions it compiled. From the counters its own command line prints at the end of a run: 0
/// where the host has no backend for the chip's cores (docs/features/runner-technical.md).
fn compiled<S: esp_soc::Soc>(m: &esp_soc::Machine<S>) -> u64 {
    use emu_core::Core;
    m.cores
        .iter()
        .filter_map(|core| core.code_cache_stats())
        .map(|(_, _, compiled, _)| compiled)
        .sum()
}

/// The user CPU time this process has had, all its threads together, in seconds.
fn user_cpu() -> f64 {
    // SAFETY: `libc::rusage` is plain integers, for which all zeroes is a valid value
    let mut usage = unsafe { std::mem::zeroed::<libc::rusage>() };
    // SAFETY: `usage` is a valid, writable `rusage`
    if unsafe { libc::getrusage(libc::RUSAGE_SELF, &mut usage) } != 0 {
        return 0.0;
    }
    usage.ru_utime.tv_sec as f64 + usage.ru_utime.tv_usec as f64 / 1e6
}

/// `--max-seconds` in bus cycles.
fn end_cycle(opts: &cli::Opts) -> u64 {
    (opts.max_seconds * opts.chip.cpu_hz as f64) as u64
}

/// The devices of `--i2c-device`, each holding its contents file from byte 0; `None` without
/// any.
fn i2c_devices(specs: &[i2c::Spec]) -> Result<Option<i2c::Shared>, String> {
    if specs.is_empty() {
        return Ok(None);
    }
    let mut devices = i2c::Devices::default();
    for spec in specs {
        let contents = match &spec.contents {
            Some(path) => read(path)?,
            None => Vec::new(),
        };
        let device = i2c::Device::new(spec, &contents)?;
        eprintln!(
            "esp32tl-runner: I2C device {spec}: {} bytes, a {}-byte register pointer{}",
            device.size(),
            spec.pointer,
            spec.contents
                .as_ref()
                .map_or(String::new(), |path| format!(", from {}", path.display()))
        );
        devices.devices.push(device);
    }
    Ok(Some(std::rc::Rc::new(std::cell::RefCell::new(devices))))
}

/// The SD card slot of `--sd-spi`, with a card writing through to `image` in it when `--sd-rw`
/// gives one.
fn slot(image: Option<&Path>, wiring: sd_card::Wiring) -> Result<sd_card::Shared, String> {
    let mut slot = sd_card::Slot::new(wiring);
    match image {
        Some(image) => {
            let name = image
                .to_str()
                .ok_or_else(|| format!("--sd-rw {}: not a UTF-8 path", image.display()))?;
            let len = slot
                .insert_file(name)
                .map_err(|e| format!("--sd-rw {name}: {e}"))?;
            eprintln!(
                "esp32tl-runner: SD card on {wiring}: {name} ({} KiB, write-through)",
                len >> 10
            );
        }
        None => eprintln!("esp32tl-runner: SD card slot on {wiring}: empty"),
    }
    Ok(std::rc::Rc::new(std::cell::RefCell::new(slot)))
}

/// What the run did with the cards in the slot, before the line that ends the run.
fn report_card(card: Option<&sd_card::Shared>) {
    let Some(card) = card else { return };
    let slot = card.borrow();
    let s = slot.stats();
    let errors = if s.errors > 0 {
        format!(", {} image errors", s.errors)
    } else {
        String::new()
    };
    let faults = if s.faults > 0 {
        format!(", {} operations faulted", s.faults)
    } else {
        String::new()
    };
    let observed = if s.observed > 0 {
        format!(", {} operations observed", s.observed)
    } else {
        String::new()
    };
    let changes = if slot.inserted + slot.removed > 0 {
        format!(
            "; while it ran, cards put in: {}, taken out: {}",
            slot.inserted, slot.removed
        )
    } else {
        String::new()
    };
    eprintln!(
        "esp32tl-runner: SD card: {} commands, {} blocks read, {} blocks written{errors}{faults}{observed}{changes}",
        s.commands, s.blocks_read, s.blocks_written
    );
}

/// The machine with its ROM and flash loaded, at the reset vector, and the ROM's ELF, which a
/// power-on reset loads again. With `socket`, the socket board is on its pins, with the SD card
/// slot and the I2C devices it carries; with `card` and no `socket`, the SD card slot, on a board
/// of its own; with `hci`, the forwarder of
/// `--bt` is the guest's Bluetooth controller, and the `--bt` ELFs come back with it.
fn setup<T: Target>(
    opts: &cli::Opts,
    socket: Option<socket_board::SocketBoard>,
    card: Option<sd_card::Shared>,
    hci: Option<hci::Shared>,
) -> Result<(T, Vec<u8>, Option<hci::Images>), String> {
    let mut m = T::new(opts.flash_mb << 20);
    if opts.psram_mb != 0 {
        m.set_psram_size(opts.psram_mb << 20)?;
    }
    // without a board or a card, esp32sim's `--board none`
    let board: Option<Box<dyn esp_soc::board::BoardModel>> = match (socket, card) {
        (Some(socket), _) => Some(Box::new(socket)),
        (None, Some(card)) => Some(Box::new(sd_card::CardBoard(card))),
        (None, None) => None,
    };
    m.install_board(board);
    if let Some(wifi) = &opts.wifi {
        m.attach_wifi(wifi)?;
        let ap = wifi.access_point();
        if let Some(sta) = wifi.station() {
            eprintln!(
                "esp32tl-runner: virtual station for '{}' ({}), {}",
                sta.ssid,
                esp_soc::wifi::mac_str(&sta.mac),
                if ap.is_some() {
                    "esp32sim's own host on the guest's network"
                } else {
                    "its network on the socket"
                }
            );
        }
        if let Some(ap) = ap {
            eprintln!(
                "esp32tl-runner: Wi-Fi access point '{}' bssid {} channel {} ({}), its network on the socket",
                ap.ssid,
                esp_soc::wifi::mac_str(&ap.bssid),
                ap.channel,
                if ap.psk.is_some() { "WPA2-PSK" } else { "open" }
            );
            for b in wifi.nearby() {
                eprintln!(
                    "esp32tl-runner: Wi-Fi network around: '{}' bssid {} channel {} {} dBm ({})",
                    b.ssid,
                    esp_soc::wifi::mac_str(&b.bssid),
                    b.channel,
                    b.rssi,
                    if b.secure { "WPA2-PSK" } else { "open" }
                );
            }
        }
    }

    let rom_name = <T::Soc as esp_soc::Soc>::ROM_ELF;
    let rom = opts
        .rom
        .clone()
        .or_else(|| find_rom(rom_name))
        .ok_or_else(|| format!("no {rom_name} found: pass --rom, or set ESP32SIM_ROM_DIR"))?;
    let elf = read(&rom)?;
    m.machine()
        .load_rom(&elf)
        .map_err(|e| format!("{}: {e}", rom.display()))?;
    eprintln!("esp32tl-runner: ROM {}", rom.display());
    for (offset, path) in &opts.flash_at {
        let data = read(path)?;
        // esp32sim's refusal of an image built for another revision of the chip (the P4's)
        <T::Soc as esp_soc::Soc>::check_image(&data)
            .map_err(|e| format!("--flash-at {offset:#x}={}: {e}", path.display()))?;
        m.machine()
            .write_flash(*offset, &data)
            .map_err(|e| format!("--flash-at {offset:#x}={}: {e}", path.display()))?;
        eprintln!(
            "esp32tl-runner: flash {offset:#x}: {} ({} bytes)",
            path.display(),
            data.len()
        );
    }
    let images = match hci {
        Some(hci) => Some(bluetooth(&mut m, &opts.bt, hci)?),
        None => None,
    };
    if let Some(path) = &opts.no_bt {
        no_bluetooth(&mut m, path)?;
    }

    m.after_reset();
    let machine = m.machine();
    machine.boot_rom();
    machine.console.mask = match (opts.console, opts.console_port) {
        (cli::Console::Socket, _) => 0,
        (_, cli::ConsolePort::Uart0) => CONSOLE_UART0,
        (_, cli::ConsolePort::Usb) => CONSOLE_USB,
    };
    machine.max_cycles = end_cycle(opts);
    Ok((m, elf, images))
}

/// `--bt`: the application's ELF, then esp32sim's VHCI hooks over its symbols, as its `--ble`
/// installs them, with the forwarder in place of esp32sim's virtual controller. The ELFs of the
/// other images the guest may boot are read and checked too, for the run loop to put in their
/// hooks when the bootloader starts one of them (`hci::Images`).
fn bluetooth<T: Target>(
    m: &mut T,
    paths: &[PathBuf],
    hci: hci::Shared,
) -> Result<hci::Images, String> {
    let mut images = Vec::new();
    for path in paths {
        let at = |e: String| format!("--bt {}: {e}", path.display());
        let bytes = read(path)?;
        let elf = esp_soc::elf::parse(&bytes).map_err(at)?;
        images.push(hci::Image {
            path: path.clone(),
            sha256: hci::sha256(&bytes),
            elf,
        });
    }
    let at = |e: String| format!("--bt {}: {e}", paths[0].display());
    m.forward_bt(&images[0].elf, hci).map_err(at)?;
    let images = hci::Images::new(images);
    images.check(m)?;
    for image in &images.images {
        eprintln!(
            "esp32tl-runner: Bluetooth controller on the socket, VHCI hooks from {}",
            image.path.display()
        );
    }
    Ok(images)
}

/// ESP-IDF's entry to its Bluetooth controller, on every chip esp32sim's VHCI hooks take: the
/// call that starts the controller, as `esp_bt_controller_init` (`components/bt/controller/*/bt.c`).
const BT_CONTROLLER_INIT: &str = "esp_bt_controller_init";
/// `ESP_ERR_NOT_SUPPORTED`, what the stub at it returns (`components/esp_common/include/esp_err.h`).
const ESP_ERR_NOT_SUPPORTED: u32 = 0x106;

/// `--no-bt`: a stub at the application's `esp_bt_controller_init`, which returns
/// `ESP_ERR_NOT_SUPPORTED` at once. Without esp32sim's VHCI hooks the guest's own controller
/// would run against Bluetooth hardware esp32sim does not model, and crash; the run loop ends the
/// run at the end of the slice the guest called it in (`Guest::bt_controller_inits`). An ELF
/// without the symbol has no controller to start, and gets no stub.
fn no_bluetooth<T: Target>(m: &mut T, path: &Path) -> Result<(), String> {
    let elf = esp_soc::elf::parse(&read(path)?)
        .map_err(|e| format!("--no-bt {}: {e}", path.display()))?;
    match elf.by_name.get(BT_CONTROLLER_INIT) {
        Some(&at) => {
            // `Guest::bt_controller_inits` counts every stub's hits as calls to this one
            assert!(
                m.machine().stubs.is_empty(),
                "--no-bt's stub must be the run's only one"
            );
            m.machine().stubs.insert(at, ESP_ERR_NOT_SUPPORTED);
            eprintln!(
                "esp32tl-runner: no Bluetooth controller: the guest's call to {BT_CONTROLLER_INIT} ({at:#x}, from {}) ends the run",
                path.display()
            );
        }
        None => eprintln!(
            "esp32tl-runner: --no-bt: {} has no {BT_CONTROLLER_INIT}, nothing to stop",
            path.display()
        ),
    }
    Ok(())
}

fn read(path: &Path) -> Result<Vec<u8>, String> {
    std::fs::read(path).map_err(|e| format!("{}: {e}", path.display()))
}

/// esp32sim's ROM lookup: `$ESP32SIM_ROM_DIR`, then `~/.espressif/tools/esp-rom-elfs/*/`, newest
/// release first, for runs by hand. As esp32sim has it, except that an entry of `esp-rom-elfs/`
/// must hold the ROM as a file (esp32sim takes any path there that exists) and `HOME` need not be
/// valid UTF-8. The plan pins release `20260528` (M0), which this lookup does not prefer, so the
/// esp32sim backend (#9) must pass `--rom`.
fn find_rom(name: &str) -> Option<PathBuf> {
    if let Some(p) = std::env::var_os("ESP32SIM_ROM_DIR")
        .map(|d| PathBuf::from(d).join(name))
        .filter(|p| p.is_file())
    {
        return Some(p);
    }
    let home = std::env::var_os("HOME")?;
    let mut dirs: Vec<PathBuf> =
        std::fs::read_dir(Path::new(&home).join(".espressif/tools/esp-rom-elfs"))
            .ok()?
            .flatten()
            .map(|e| e.path())
            .collect();
    dirs.sort();
    dirs.into_iter()
        .rev()
        .map(|d| d.join(name))
        .find(|p| p.is_file())
}

/// The variant's name alone, without its fields. Exhaustive, so that a variant added upstream
/// fails the build here instead of being reported under another name.
pub(crate) fn stop_name(stop: &Stop) -> &'static str {
    match stop {
        Stop::MaxInsns => "MaxInsns",
        Stop::Halted => "Halted",
        Stop::Breakpoint(..) => "Breakpoint",
        Stop::Unimplemented(..) => "Unimplemented",
        Stop::SwReset => "SwReset",
        Stop::Simcall(..) => "Simcall",
        Stop::Ebreak(..) => "Ebreak",
        Stop::Watch(..) => "Watch",
        Stop::Exceptions(..) => "Exceptions",
        Stop::CostModel { .. } => "CostModel",
        Stop::CostModelLifecycle { .. } => "CostModelLifecycle",
        Stop::Requested => "Requested",
    }
}

// In a file of its own, so that `make docs-check` tells a test-only change by its path.
#[cfg(test)]
mod tests;
