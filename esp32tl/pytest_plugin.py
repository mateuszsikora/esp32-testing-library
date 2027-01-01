"""The esp32tl pytest plugin, loaded through the `pytest11` entry point.

It provides the `board`, `console`, `gnss`, `modem`, `broker`, `lines`, `sd_card`, `card_cache`,
`wifi` and `bt` fixtures on top of pytest-embedded's classes (plan §3).
The board runs a board profile: the one the `board_profile` marker names, else the project's
`esp32tl_board_profile` or `esp32tl_board_profile_path`, else `esp32-devkitc` (plan §4.5).

A test that uses `board` is parametrised over the backends by `pytest_generate_tests`, in one
`metafunc.parametrize` over `board`, `embedded_services`, `app_path` and `build_dir`, so they always
travel together under one id. pytest-embedded's `--embedded-services`, `--app-path` and
`--build-dir` are refused when a test uses `board`: an empty `embedded_services` parameter falls
back to the command line, and a session started with `--embedded-services esp` would make the
`esp32sim` case open a serial port. The app comes from the `app_path` marker instead, its build
from its `build_dir` keyword (relative to the app), or `build/` in it by default.
`--count` above 1 is refused too: a test has one board.

A project sets its defaults once in its pytest configuration: `esp32tl_app_path`,
`esp32tl_build_dir`, and `esp32tl_board_profile` or `esp32tl_board_profile_path`. The paths are
relative to the configuration file's directory, as pytest's own `paths` options are (the
invocation directory without one), and `esp32tl_build_dir` to the app, as the keyword is. The
closest `app_path` marker replaces the app and build defaults together, and the closest
`board_profile` marker the profile default (`ProjectDefaults`).

The test body sets up what is around the board, as `gnss.replay(path)`, `gnss.fix(at=...)` and
`gnss.tap(path)` do, then calls `board.power_on()`, which starts the run; from there the board's
clock moves only while the test waits on it (`board.wait`, `board.wait_until`, `console.expect`)
on esp32sim. Serial is opt-in, uses esp,idf and runs continuously on wall time; power_on resets it.
A source or a tap that the backend's capability declaration (`esp32tl.boards.capabilities`) does not
give skips the test at the call that asks for it.

The report gets the `esp32sim link` or `serial console` section for its backend, with the run
on the board's clock after it when the test failed.

Every test that uses `board` on esp32sim reports the instructions its firmware ran as the
`guest_instructions` user property. `esp32tl_instruction_budget`, or the closest
`instruction_budget` marker, bounds them: a test that ran more fails at the end of its teardown,
after its body and every fixture, so that a failure of its own is reported first
(`InstructionBudget`).

The `sd_card_stall` marker has esp32sim stall a firmware that polls the SD card while a rule of the
test delays it (`sd_card_stall`).

Every test that uses `board` gets pytest-timeout's `timeout` marker of `DEFAULT_TIMEOUT` seconds of
wall time, unless the session or the test sets a timeout of its own: the runner waits for the test
for as long as the body runs, so this is what ends a run that hangs.

Before each test, the TLS certificate authorities are numbered from 0 again, skipping the numbers of
CAs still held, so that a test's own CAs get the same keys alone as in the suite
(`esp32tl.net.tls`).
"""

import json
import multiprocessing.connection
import os
import sys
from collections.abc import Generator, Iterator
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NoReturn

import pytest
import pytest_timeout
from pytest_embedded.dut import Dut
from pytest_embedded.log import MessageQueue
from pytest_embedded.utils import Meta
from pytest_embedded_idf.dut import IdfDut

from esp32tl import boards, build
from esp32tl.backends import SERVICES
from esp32tl.backends.esp32sim import (
    LINUX_SUN_PATH_MAX,
    SUN_PATH_MAX,
    BackendError,
    Esp32Sim,
    ended_while_waiting,
)
from esp32tl.backends.serial import Artifact, PlatformioApp, Serial, check_artifact
from esp32tl.boards import CHIPS, DEFAULT_PROFILE, BoardProfile, ProfileError
from esp32tl.interfaces.bluetooth import Bluetooth
from esp32tl.interfaces.board import Board as Board
from esp32tl.interfaces.card_cache import CARD_CACHE_MIB, CardCache
from esp32tl.interfaces.console import Console
from esp32tl.interfaces.gnss import Gnss
from esp32tl.interfaces.lines import Lines
from esp32tl.interfaces.modem import Modem
from esp32tl.interfaces.sd_card import SdCard
from esp32tl.interfaces.wifi import Wifi
from esp32tl.net.mqtt import Broker
from esp32tl.net.tls import number_authorities_from_zero

# The wall-time timeout of a test that uses `board`, in seconds, unless one is configured: 600 s
# covers at least three minutes of the board's busiest work, at the 0.3 times real time stage 0
# measured for CPU-bound code (docs/stage0-findings.md), and far more of an idle board.
DEFAULT_TIMEOUT = 600

CARD_CACHE_LIMIT = "esp32tl_card_cache_mib"
# The project's defaults for every test that uses `board`, which the markers override.
APP_PATH = "esp32tl_app_path"
BUILD_DIR = "esp32tl_build_dir"
PROFILE_NAME = "esp32tl_board_profile"
PROFILE_PATH = "esp32tl_board_profile_path"
# Has every test that uses `board` call `board.watch_resets()` before its body runs.
WATCH_RESETS = "esp32tl_watch_resets"
# The most guest instructions a test that uses `board` may run, unless its marker says otherwise.
INSTRUCTION_BUDGET = "esp32tl_instruction_budget"
BUDGET_MARKER = "instruction_budget"
STALL_MARKER = "sd_card_stall"
# The user property that carries them, for code to read.
GUEST_INSTRUCTIONS = "guest_instructions"
# Shows the run on the board's clock in the report of a test that passed too.
SHOW_RUN_OPTION = "--esp32tl-show-run"
# The board of the test that is running, for the session's `card_cache`.
RUNNING_BOARD = pytest.StashKey[Board]()


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("esp32tl")
    group.addoption(
        "--esp32tl-backend",
        choices=list(SERVICES),
        help="run board tests on this backend (default: esp32sim; serial is opt-in)",
    )
    group.addoption(
        SHOW_RUN_OPTION,
        action="store_true",
        help="show the run on the board's clock in the report of every test, also one that"
        " passed (pytest shows it with -rA)",
    )
    parser.addini(
        CARD_CACHE_LIMIT,
        "the most disk the card_cache fixture's cards take, in MiB",
        default=str(CARD_CACHE_MIB),
    )
    parser.addini(
        APP_PATH,
        "the app of every test that uses board without an app_path marker, relative to the"
        " configuration file's directory (default: the test file's directory)",
        default="",
    )
    parser.addini(
        BUILD_DIR,
        f"the build directory of {APP_PATH}'s app, relative to that app or absolute"
        " (default: build); an app_path marker replaces it",
        default="",
    )
    parser.addini(
        PROFILE_NAME,
        f"the bundled board profile of every test without a board_profile marker"
        f" (default: {DEFAULT_PROFILE})",
        default="",
    )
    parser.addini(
        PROFILE_PATH,
        "a local board profile file for every test without a board_profile marker, relative to"
        f" the configuration file's directory; not with {PROFILE_NAME}",
        default="",
    )
    parser.addini(
        INSTRUCTION_BUDGET,
        "the most guest instructions a test that uses board may run on esp32sim, a whole number;"
        f" a test that runs more fails at its teardown; an {BUDGET_MARKER} marker replaces it"
        " (default: no budget)",
        default="",
    )
    parser.addini(
        WATCH_RESETS,
        "true: every test that uses board calls board.watch_resets() before its body, so that a"
        " reset the firmware causes fails the wait it interrupts (default: false)",
        default="false",
    )


def watch_resets(config: pytest.Config) -> bool:
    """`esp32tl_watch_resets`: `true` or `false`, in any case."""
    raw = config.getini(WATCH_RESETS)
    value = str(raw).strip().lower()
    if value not in ("true", "false"):
        raise pytest.UsageError(f"{WATCH_RESETS} must be true or false, not {str(raw).strip()!r}")
    return value == "true"


def instruction_budget_option(config: pytest.Config) -> int | None:
    """`esp32tl_instruction_budget`: a whole number of guest instructions above 0, with `_`
    between digits as a Python literal has them, or `None` when it is empty."""
    raw = str(config.getini(INSTRUCTION_BUDGET)).strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value < 1:
        raise pytest.UsageError(
            f"{INSTRUCTION_BUDGET} must be a whole number of guest instructions above 0, such as"
            f" 5_000_000_000, not {raw!r}"
        )
    return value


@dataclass(frozen=True)
class InstructionBudget:
    """The most guest instructions a test may run, `None` for no limit, and what set it: the
    closest `instruction_budget` marker, else `esp32tl_instruction_budget`.

    The count is the runner's `stats.instructions` (protocol 5.9): every instruction on every
    core over the whole run, its resets and power cycles included. A test has one board and so
    one run; a test run again is held to the budget each time on its own. The serial backend
    counts none, and no budget applies there."""

    instructions: int | None
    source: str

    def exceeded(self, ran: int) -> str | None:
        """The failure of a test that ran `ran` instructions, or `None` within the budget."""
        if self.instructions is None or ran <= self.instructions:
            return None
        return (
            f"the test ran {ran:_} guest instructions, over its instruction budget of"
            f" {self.instructions:_} ({self.source}): make it cheaper, or raise the budget with"
            f" @pytest.mark.{BUDGET_MARKER}(N) on the test, or {INSTRUCTION_BUDGET} for every"
            f" test; @pytest.mark.{BUDGET_MARKER}(None) takes it off"
        )

    def unchecked(self) -> str:
        """The failure of a test whose run should have a count and ended without one."""
        return (
            f"the run ended without the runner's stats, so the test's instruction budget of"
            f" {self.instructions:_} ({self.source}) cannot be checked"
        )

    def line(self, ran: int | None) -> str:
        """The line of the report section that says how the test stood against the budget."""
        if ran is None:
            return (
                f"instruction budget: {self.instructions:_} ({self.source}), not checked: the run"
                " has no count of guest instructions"
            )
        verdict = "over" if self.exceeded(ran) else "within"
        return (
            f"instruction budget: {ran:_} guest instructions, {verdict} the budget of"
            f" {self.instructions:_} ({self.source})"
        )


def instruction_budget(item: pytest.Item) -> InstructionBudget:
    """The budget of `item`: its closest `instruction_budget` marker's, else the project's.
    Raises `MarkerError` for a marker that gives no whole number above 0 nor `None`."""
    marker = item.get_closest_marker(BUDGET_MARKER)
    if marker is None:
        value = item.config.stash.get(BUDGET, None)
        return InstructionBudget(value, f"{INSTRUCTION_BUDGET} = {value:_}" if value else "")
    if marker.kwargs or len(marker.args) != 1:
        raise MarkerError(
            f"{BUDGET_MARKER} takes one argument, the whole number of guest instructions or None,"
            f" not {marker.args!r} {marker.kwargs!r}"
        )
    (value,) = marker.args
    if value is not None and (type(value) is not int or value < 1):
        raise MarkerError(
            f"{BUDGET_MARKER} takes a whole number of guest instructions above 0, or None for no"
            f" budget, not {value!r}"
        )
    return InstructionBudget(value, f"{BUDGET_MARKER}({value:_})" if value else "")


def sd_card_stall(item: pytest.Item) -> bool:
    """Whether the runner stalls the firmware of `item` while it polls an SD card that a rule of
    the test delays: the `sd_card_stall` marker on the test, its class or its module. Raises
    `MarkerError` for a marker with an argument. The serial backend's card is a real one, and the
    marker does nothing there."""
    marker = item.get_closest_marker(STALL_MARKER)
    if marker is not None and (marker.args or marker.kwargs):
        raise MarkerError(
            f"{STALL_MARKER} takes no argument, not {marker.args!r} {marker.kwargs!r}"
        )
    return marker is not None


def card_cache_limit(config: pytest.Config) -> int:
    """`esp32tl_card_cache_mib`, in bytes."""
    value = str(config.getini(CARD_CACHE_LIMIT)).strip()
    if not value.isdecimal() or int(value) < 1:
        raise pytest.UsageError(f"{CARD_CACHE_LIMIT} must be a whole number of MiB, not {value!r}")
    return int(value) << 20


@dataclass(frozen=True)
class ProjectDefaults:
    """What the project's configuration sets for the tests that use `board`: the app, absolute,
    its build directory as given (relative to the app or absolute), and the board profile, a
    bundled name or an absolute path. `None` is what is not set: the test file's directory,
    `build` and `DEFAULT_PROFILE`."""

    app_path: Path | None
    build_dir: str | None
    profile: str | Path | None


DEFAULTS = pytest.StashKey[ProjectDefaults]()
# `esp32tl_watch_resets`, read once, at configure.
WATCHING = pytest.StashKey[bool]()
# `esp32tl_instruction_budget`, read once, at configure.
BUDGET = pytest.StashKey[int | None]()
# What the budget fails the test with, once its whole teardown has passed; `None` for nothing.
BUDGET_FAILURE = pytest.StashKey[str | None]()


def project_defaults(config: pytest.Config) -> ProjectDefaults:
    """The `esp32tl_*` ini options, with their paths resolved against the configuration file's
    directory, the base pytest's `paths` options use; the invocation directory without one."""
    base = config.inipath.parent if config.inipath is not None else config.invocation_params.dir
    # The options `-o` gave: their values come from the command line, not from the file.
    overridden = {item.partition("=")[0].strip() for item in config.getoption("override_ini") or ()}

    def value(name: str) -> str | None:
        raw = config.getini(name)
        if not isinstance(raw, str):
            raise pytest.UsageError(f"{name} must be a string, not {raw!r}")
        value = raw.strip()
        # An ini file keeps quotes in a string value; TOML has taken its own off already.
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            from_ini_file = (
                config.inipath is not None
                and config.inipath.suffix != ".toml"
                and name not in overridden
            )
            note = "; an ini file keeps the quotes" if from_ini_file else ""
            raise pytest.UsageError(
                f"{name} is {value}, in quotes: write it without them"
                f" ({name} = {value[1:-1]}){note}"
            )
        return value or None

    def resolved(name: str, raw: str) -> Path:
        try:
            return (base / raw).resolve()
        except (OSError, RuntimeError, ValueError) as error:
            raise pytest.UsageError(f"{name}: cannot resolve {raw!r}: {error}") from None

    app_path, build_dir = value(APP_PATH), value(BUILD_DIR)
    name, path = value(PROFILE_NAME), value(PROFILE_PATH)
    if name is not None and path is not None:
        raise pytest.UsageError(
            f"{PROFILE_NAME} and {PROFILE_PATH} are both set: set the bundled name or the file"
        )
    profile: str | Path | None = name
    if path is not None:
        profile = resolved(PROFILE_PATH, path)
    return ProjectDefaults(
        app_path=None if app_path is None else resolved(APP_PATH, app_path),
        build_dir=build_dir,
        profile=profile,
    )


def pytest_configure(config: pytest.Config) -> None:
    card_cache_limit(config)
    config.stash[DEFAULTS] = project_defaults(config)
    config.stash[WATCHING] = watch_resets(config)
    config.stash[BUDGET] = instruction_budget_option(config)
    # pytest applies later filters first: keep the consumer's ini and -W choices authoritative.
    config.getini("filterwarnings").insert(
        0,
        "ignore:^record_xml_attribute is an experimental feature$:"
        "pytest.PytestExperimentalApiWarning",
    )
    if config.getoption("esp32tl_backend") == Serial.name and (
        config.getoption("numprocesses", 0)
        or config.getoption("dist", "no") != "no"
        or hasattr(config, "workerinput")
    ):
        raise pytest.UsageError("serial backend cannot run in pytest-xdist workers; use -n 0")
    config.addinivalue_line(
        "markers",
        "app_path(path, build_dir='build'): the app, relative to the test file's directory (the"
        " default app); build_dir, an ESP-IDF or a PlatformIO build directory, is relative to the"
        f" app or absolute; replaces {APP_PATH} and {BUILD_DIR}",
    )
    config.addinivalue_line(
        "markers",
        "app_recording(path): on serial, require the recording app_sha256 to match the artifact",
    )
    config.addinivalue_line(
        "markers",
        "board_profile(name) or board_profile(path=...): a bundled name or a local profile path"
        f" relative to the test file's directory; replaces {PROFILE_NAME} and {PROFILE_PATH},"
        f" {DEFAULT_PROFILE} without them",
    )
    config.addinivalue_line(
        "markers",
        f"{BUDGET_MARKER}(n): the most guest instructions the test may run on esp32sim, a whole"
        f" number, or None for no budget; replaces {INSTRUCTION_BUDGET}",
    )
    config.addinivalue_line(
        "markers",
        f"{STALL_MARKER}: on esp32sim, the firmware stands still while it polls an SD card that"
        " sd_card.delay(), or a failed read, keeps from answering, so the wait"
        " costs next to no host CPU; not for a firmware that does other work between its polls",
    )


class MarkerError(Exception):
    """A marker of esp32tl's used another way than its registration says."""


def profile_reference(node: pytest.Item) -> str | Path:
    """A bundled name or an absolute local path: the closest marker's, relative to the test file,
    else the project's default, else `DEFAULT_PROFILE`."""
    marker = node.get_closest_marker("board_profile")
    if marker is None:
        default = node.config.stash[DEFAULTS].profile
        return DEFAULT_PROFILE if default is None else default
    if len(marker.args) == 1 and not marker.kwargs and isinstance(marker.args[0], str):
        return marker.args[0]
    if not marker.args and marker.kwargs.keys() == {"path"}:
        path = marker.kwargs["path"]
        # Path("") is Path("."), which str() turns into a non-empty "."
        if isinstance(path, str | Path) and str(path).strip() and Path(path) != Path():
            try:
                return (node.path.parent / path).resolve()
            except (OSError, RuntimeError, ValueError) as error:
                raise MarkerError(f"cannot resolve board_profile path {path!r}: {error}") from None
    raise MarkerError(
        "the board_profile marker takes one bundled name or path= (str or pathlib.Path),"
        f' as in @pytest.mark.board_profile("{DEFAULT_PROFILE}") or'
        ' @pytest.mark.board_profile(path="boards/test-board.toml"); do not combine them'
    )


# Local profiles are snapshots for this pytest session, keyed by their full path, not name.
LOCAL_PROFILES = pytest.StashKey[dict[Path, BoardProfile]]()


def load_profile(
    config: pytest.Config, reference: str | Path, *, from_marker: bool = True
) -> BoardProfile:
    """Load a bundled profile by name, or a local one once per session by its full path. A name
    that looks like a path gets a hint at the marker's `path=`, or at `esp32tl_board_profile_path`
    for the project's default."""
    if isinstance(reference, str):
        try:
            return boards.profile(reference)
        except ProfileError as error:
            if "/" in reference or reference.endswith(".toml"):
                hint = (
                    f'use board_profile(path="{reference}")'
                    if from_marker
                    else f"set {PROFILE_PATH} to {reference}"
                )
                raise ProfileError(f"{error}; for a local file, {hint}") from None
            raise
    profiles = config.stash.setdefault(LOCAL_PROFILES, {})
    if reference not in profiles:
        try:
            profiles[reference] = boards.load(reference)
        except ProfileError as error:
            raise ProfileError(f"{reference}: {error}") from None
    return profiles[reference]


@dataclass(frozen=True)
class BoardMarkers:
    """The markers read at collection, with the selected profile's reference and snapshot."""

    app_path: tuple[object, ...] | None
    app_kwargs: dict[str, object]
    profile: str | Path
    app_recording: tuple[object, ...] | None
    loaded_profile: BoardProfile


# What pytest_generate_tests read for each test that uses `board`, by the nodeid of its
# definition: pytest_collection_modifyitems compares it with what each of its items carries.
READ = pytest.StashKey[dict[str, BoardMarkers]]()


def collected_board_markers(config: pytest.Config, node: pytest.Item) -> BoardMarkers | None:
    """Find the collection snapshot for a definition or one of its parametrised items."""
    callspec = getattr(node, "callspec", None)
    nodeid = node.nodeid.removesuffix(f"[{callspec.id}]") if callspec is not None else node.nodeid
    return config.stash.get(READ, {}).get(nodeid)


def board_profile(node: pytest.Item) -> BoardProfile:
    """The profile pytest_generate_tests validated for this test, as it was at collection."""
    read = collected_board_markers(node.config, node)
    # `board` gets its parameter only from pytest_generate_tests, which saves READ first.
    assert read is not None, node.nodeid
    return read.loaded_profile


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "board" not in metafunc.fixturenames:
        return
    defaults = metafunc.config.stash[DEFAULTS]
    app_path = defaults.app_path or metafunc.definition.path.parent
    build_dir: str | Path = defaults.build_dir or "build"
    marker = metafunc.definition.get_closest_marker("app_path")
    if marker is not None:
        if (
            len(marker.args) != 1
            or not isinstance(marker.args[0], str | Path)
            or marker.kwargs.keys() - {"build_dir"}
            or not isinstance(marker.kwargs.get("build_dir", "build"), str | Path)
            or marker.kwargs.get("build_dir") == ""
        ):
            pytest.fail(
                f"{metafunc.definition.nodeid}: the app_path marker takes one path,"
                " and optionally build_dir as a non-empty path,"
                ' as in @pytest.mark.app_path("../firmware/hello_world", build_dir="build")',
                pytrace=False,
            )
        # The marker replaces the project's app and its build together, as the closest marker
        # does a more distant one's.
        app_path = metafunc.definition.path.parent / marker.args[0]
        build_dir = marker.kwargs.get("build_dir", "build")
    marked = metafunc.definition.get_closest_marker("board_profile") is not None
    try:
        profile = profile_reference(metafunc.definition)
        loaded_profile = load_profile(metafunc.config, profile, from_marker=marked)
    except (MarkerError, ProfileError) as error:
        # from None: raised inside the handler, the failure would show the error twice
        message = f"{metafunc.definition.nodeid}: {error}"
        if not marked and defaults.profile is not None:
            # Without a marker, only the project's default can be wrong: say which option it is.
            option = PROFILE_PATH if isinstance(defaults.profile, Path) else PROFILE_NAME
            message += f" (from {option})"
        raise pytest.fail.Exception(message, pytrace=False) from None
    reference = metafunc.definition.get_closest_marker("app_recording")
    if reference is not None and (
        len(reference.args) != 1
        or reference.kwargs
        or not isinstance(reference.args[0], str | Path)
    ):
        pytest.fail(
            f"{metafunc.definition.nodeid}: the app_recording marker takes one path,"
            ' as in @pytest.mark.app_recording("hello-console.jsonl")',
            pytrace=False,
        )
    read = BoardMarkers(
        app_path=marker.args if marker else None,
        app_kwargs=dict(marker.kwargs) if marker else {},
        profile=profile,
        app_recording=reference.args if reference else None,
        loaded_profile=loaded_profile,
    )
    metafunc.config.stash.setdefault(READ, {})[metafunc.definition.nodeid] = read
    chosen = metafunc.config.getoption("esp32tl_backend")
    backends = [chosen] if chosen else [Esp32Sim.name]
    params = [
        pytest.param(
            backend,
            SERVICES[backend],
            str(app_path.resolve()),
            str((app_path / build_dir).resolve()),
            id=backend,
        )
        for backend in backends
    ]
    metafunc.parametrize(
        ("board", "embedded_services", "app_path", "build_dir"), params, indirect=True
    )


PORT_REQUIRED = (
    "serial requires an explicit --port (or a parametrised port) without wildcards:"
    " automatic port discovery is disabled"
)
PORT_CONFLICT = "serial requires ESPPORT to be unset, empty or equal to the explicit port"
CACHED_PORT_CONFLICT = "serial requires pytest-embedded's cached port to match the explicit port"
FLASH_PORT_UNSUPPORTED = (
    "serial does not support --flash-port: use one port for flashing and console"
)


def explicit_port(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and "*" not in value


def serial_port_error(port: object, flash_port: object, override: object) -> str | None:
    if not explicit_port(port):
        return PORT_REQUIRED
    if override and override != port:
        return PORT_CONFLICT
    if flash_port is not None:
        return FLASH_PORT_UNSUPPORTED
    return None


def manager_socket() -> str:
    """A path as CPython chooses it for the socket of pytest-embedded's manager:
    `pymp-XXXXXXXX/<name>` in the temporary directory, or in /tmp on a Python that falls back to
    it. Makes the `pymp-` directory, which the manager then inherits and this process removes."""
    # CPython's own, and not in its documentation or in typeshed.
    return str(multiprocessing.connection.arbitrary_address("AF_UNIX"))  # type: ignore[attr-defined]


def manager_socket_error(socket: str, platform: str) -> str | None:
    """Why pytest-embedded's manager cannot listen at the path `socket` on `platform`
    (`sys.platform`'s name), or None when it can. Without this the test gets an EOFError, since
    the manager binds in a child process, or an OSError on Linux from Python 3.14, and neither names
    the directory. The system counts bytes."""
    longest = (LINUX_SUN_PATH_MAX if platform == "linux" else SUN_PATH_MAX) - 1
    over = len(os.fsencode(socket)) - longest
    if over <= 0:
        return None
    directory = os.path.dirname(os.path.dirname(socket))
    length = len(os.fsencode(directory))
    return (
        f"the temporary directory {directory} is {length} bytes long, and pytest-embedded's sockets"
        f" need at most {length - over} on this Python: set TMPDIR to a shorter directory"
    )


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Refuses the options esp32tl sets itself, and a temporary directory too long for
    pytest-embedded's sockets, when a selected test uses `board`: last, after -k and -m have
    deselected theirs. Here rather than in pytest_generate_tests: raised there, a
    UsageError (or pytest.exit) is a collection error, with a traceback through pluggy and exit
    code 2; here it is one line and exit code 4."""
    if not any("board" in getattr(item, "fixturenames", ()) for item in items):
        return
    for option in ("embedded_services", "app_path", "build_dir"):
        if config.getoption(option, None):
            raise pytest.UsageError(
                f"--{option.replace('_', '-')} is set: esp32tl chooses it for every test that uses"
                " `board` (the backend through --esp32tl-backend, the app through the app_path"
                f" marker or {APP_PATH}, the build through that marker's build_dir keyword,"
                f" {BUILD_DIR} or the app's build/ directory)"
            )
    if config.getoption("count", 1) != 1:
        raise pytest.UsageError("--count is set: esp32tl runs one board in a test")
    # Listing the tests starts no manager.
    if not config.option.collectonly:
        error = manager_socket_error(manager_socket(), sys.platform)
        if error:
            raise pytest.UsageError(error)
    for item in items:
        callspec = getattr(item, "callspec", None)
        if callspec is not None and callspec.params.get("board") == Serial.name:
            port = callspec.params.get("port") or config.getoption("port", None)
            flash_port = callspec.params.get("flash_port") or config.getoption("flash_port", None)
            error = serial_port_error(port, flash_port, os.environ.get("ESPPORT"))
            if error:
                raise pytest.UsageError(f"{item.nodeid}: {error}")
        if "board" in getattr(item, "fixturenames", ()):
            try:
                instruction_budget(item)
                sd_card_stall(item)
            except MarkerError as error:
                raise pytest.UsageError(f"{item.nodeid}: {error}") from None
        late = late_board_marker(config, item)
        if late is not None:
            raise pytest.UsageError(
                f"{item.nodeid}: {late} reached the test after esp32tl read it, from a"
                " pytest.param or a hook: put it on the test, its class or its module"
            )
    if not timeout_configured(config):
        for item in items:
            if "board" in getattr(item, "fixturenames", ()) and not item.get_closest_marker(
                "timeout"
            ):
                item.add_marker(pytest.mark.timeout(DEFAULT_TIMEOUT))


def timeout_configured(config: pytest.Config) -> bool:
    """Whether the session sets pytest-timeout's timeout, 0 included: --timeout, then the
    PYTEST_TIMEOUT environment variable, then the `timeout` ini option, as pytest-timeout reads
    them. With pytest-timeout disabled (`-p no:timeout`) there is no timeout to give."""
    if not config.pluginmanager.has_plugin("timeout"):
        return True
    # pytest-timeout leaves it unannotated.
    settings = pytest_timeout.get_env_settings(config)  # type: ignore[no-untyped-call]
    return settings.timeout is not None


def late_board_marker(config: pytest.Config, item: pytest.Item) -> str | None:
    """Which board marker `item` carries otherwise than its definition did, if one does. A
    pytest.param's marks and those a hook adds reach the item but not the definition
    pytest_generate_tests reads, so a profile there would reach `board` unchecked."""
    callspec = getattr(item, "callspec", None)
    if callspec is None or "board" not in getattr(item, "fixturenames", ()):
        return None
    read = collected_board_markers(config, item)
    if read is None:
        return None
    reference = item.get_closest_marker("app_recording")
    if read.app_recording != (reference.args if reference else None):
        return "the app_recording marker"
    # The definition's markers were read without an error, so an error here is a new marker's.
    app_path = item.get_closest_marker("app_path")
    if read.app_path != (app_path.args if app_path else None) or read.app_kwargs != (
        app_path.kwargs if app_path else {}
    ):
        return "the app_path marker"
    try:
        if profile_reference(item) != read.profile:
            return "the board_profile marker"
    except MarkerError:
        return "the board_profile marker"
    return None


# Set on a test whose call failed on RunEnded, waiting on a run that ended: its error names the
# exit code and the link's error already.
CALL_SAW_RUN_END = pytest.StashKey[bool]()
# Set on a test whose setup or call did not pass (failed, skipped, xfailed): a board it never
# powered on is then not reported on top of that.
DID_NOT_PASS = pytest.StashKey[bool]()
# Set on a test whose setup or call failed: its report shows the run on the board's clock.
FAILED = pytest.StashKey[bool]()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    if report.when in ("setup", "call") and not report.passed:
        item.stash[DID_NOT_PASS] = True
    if report.when in ("setup", "call") and report.failed:
        item.stash[FAILED] = True
    if (
        report.when == "call"
        and call.excinfo is not None
        and ended_while_waiting(call.excinfo.value)
    ):
        item.stash[CALL_SAW_RUN_END] = True
    return report


# Cached before pytest-embedded's app fixture, which serial/dut depend on: a test may also
# request dut directly, in which case checking only inside board would be too late.
SERIAL_ARTIFACT = pytest.StashKey[Artifact]()


def serial_artifact(request: pytest.FixtureRequest) -> Artifact:
    node: pytest.Item = request.node
    callspec = getattr(node, "callspec", None)
    if callspec is not None and int(callspec.params.get("count", 1)) != 1:
        pytest.fail("count is above 1: esp32tl runs one board in a test", pytrace=False)
    profile = board_profile(node)
    serial_chip(profile)
    port = request.getfixturevalue("port")
    port_error = serial_port_error(
        port, request.getfixturevalue("flash_port"), os.environ.get("ESPPORT")
    )
    if port_error:
        pytest.fail(port_error, pytrace=False)
    # pytest-embedded snapshots ESPPORT into these kwargs before app setup. Check that
    # snapshot too: a later fixture may have restored the environment in the meantime.
    options = request.getfixturevalue("_fixture_classes_and_options").kwargs.get("serial")
    if options is None:
        backend_failed(
            BackendError("the serial backend requires pytest-embedded's esp,idf services"),
            Serial.name,
        )
    if options.get("port") != port:
        pytest.fail(CACHED_PORT_CONFLICT, pytrace=False)
    port_error = serial_port_error(port, options.get("flash_port"), None)
    if port_error:
        pytest.fail(port_error, pytrace=False)
    if SERIAL_ARTIFACT not in node.stash:
        reference = request.node.get_closest_marker("app_recording")
        path = request.path.parent / reference.args[0] if reference else None
        try:
            node.stash[SERIAL_ARTIFACT] = check_artifact(
                request.getfixturevalue("app_path"),
                path,
                build_dir=request.getfixturevalue("build_dir"),
                chip=profile.chip,
            )
        except BackendError as error:
            backend_failed(error, Serial.name)
    return node.stash[SERIAL_ARTIFACT]


# The chips the serial backend runs besides the classic ESP32, each with the console it has been
# measured with on a real board: the ESP32-S3 and the ESP32-C3 on their USB-Serial/JTAG port
# (docs/decisions/harness.md, "The serial backend runs an ESP32-S3 through its USB-Serial/JTAG
# port", "The serial backend runs an ESP32-C3 through its USB-Serial/JTAG port too").
SERIAL_CHIPS = {"esp32s3": boards.USB_SERIAL_JTAG, "esp32c3": boards.USB_SERIAL_JTAG}


def serial_chip(profile: BoardProfile) -> None:
    """Fails the test, before the port is checked or the build loaded, on a board profile whose
    chip the serial backend does not run with that console; skips it on one whose console is
    USB-Serial/JTAG on a chip no real board has validated it on."""
    if profile.chip == "esp32" or SERIAL_CHIPS.get(profile.chip) == profile.console:
        return
    title = CHIPS[profile.chip].title
    if profile.console == boards.USB_SERIAL_JTAG:
        skip_at_the_test(
            f"serial: the board profile {profile.name} has its console on the {title}'s"
            " USB-Serial/JTAG controller, which the serial backend has been validated on with the"
            " ESP32-S3 and the ESP32-C3 only"
        )
    backend_failed(
        BackendError(
            f"the board profile {profile.name} carries an {title} with its console on UART0;"
            " the serial backend runs the classic ESP32, and the ESP32-S3 and the ESP32-C3 with"
            " their console on USB-Serial/JTAG"
        ),
        Serial.name,
    )


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    number_authorities_from_zero()
    # A plugin that runs the test again keeps the item, and with it how the last attempt ended.
    item.stash[CALL_SAW_RUN_END] = False
    item.stash[DID_NOT_PASS] = False
    item.stash[FAILED] = False
    item.stash[BUDGET_FAILURE] = None


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item) -> Iterator[None]:
    """Fails a test for its instruction budget after every fixture's teardown, `board`'s and the
    test's own, and only when none of them failed: `yield` raises what one did."""
    yield
    if (failure := item.stash.get(BUDGET_FAILURE, None)) is not None:
        pytest.fail(failure, pytrace=False)


@pytest.hookimpl(tryfirst=True)
def pytest_fixture_setup(
    fixturedef: pytest.FixtureDef[object], request: pytest.FixtureRequest
) -> None:
    callspec = getattr(request.node, "callspec", None)
    if (
        fixturedef.argname == "app"
        and callspec is not None
        and callspec.params.get("board") == Serial.name
        # pytest-embedded's IdfApp reads the files to flash from flasher_args.json, which a
        # PlatformIO build has none of: its own app class gives IdfSerial the build's files.
        and serial_artifact(request).build.kind == build.PLATFORMIO
    ):
        classes = request.getfixturevalue("_fixture_classes_and_options").classes
        classes["app"] = PlatformioApp.for_chip(board_profile(request.node).chip)


@pytest.fixture
def board(
    request: pytest.FixtureRequest,
    app_path: str,
    build_dir: str,
    msg_queue: MessageQueue,
    _meta: Meta,
) -> Iterator[Board]:
    """The firmware in `app_path`, on the backend this test is parametrised with, on the board
    profile the test chose; off until the test calls `board.power_on()`."""
    name = request.param
    assert name in SERVICES, name
    artifact = serial_artifact(request) if name == Serial.name else None
    # Resolve only after serial's artifact/recording check: dut opens and may flash the port.
    dut = request.getfixturevalue("dut")
    if not isinstance(dut, Dut):
        # `count` parametrised above 1 in the test: pytest-embedded made a dut per count.
        pytest.fail("count is above 1: esp32tl runs one board in a test", pytrace=False)
    profile = board_profile(request.node)
    try:
        backend: Esp32Sim | Serial
        if artifact is not None:
            if not isinstance(dut, IdfDut):
                raise BackendError("the serial backend requires pytest-embedded's esp,idf services")
            reference = request.node.get_closest_marker("app_recording")
            backend = Serial(
                dut,
                profile,
                msg_queue,
                artifact=artifact,
                directory=request.path.parent,
                reference=request.path.parent / reference.args[0] if reference else None,
                skip=skip_at_the_test,
            )
        else:
            backend = Esp32Sim(
                dut,
                app_path,
                msg_queue,
                _meta,
                profile,
                directory=request.path.parent,
                skip=skip_at_the_test,
                build_dir=build_dir,
                sd_card_stall=sd_card_stall(request.node),
            )
    except BackendError as error:
        backend_failed(error, name)
    # Whether the teardown fails the test: its report then shows the run, as for a failed call.
    failing = True
    request.config.stash[RUNNING_BOARD] = backend
    try:
        if request.config.stash.get(WATCHING, False):
            backend.watch_resets()
        yield backend
    finally:
        del request.config.stash[RUNNING_BOARD]
        try:
            backend.close()
        except BackendError as error:
            # A test that waited on the run when it ended has reported it already, with its code
            # and what the link found.
            if not request.node.stash.get(CALL_SAW_RUN_END, False):
                backend_failed(error, name)
            failing = False
        else:
            # A test that set up a source and never powered on ran no firmware: it would pass
            # whatever the firmware does.
            set_up = backend.set_up()
            if set_up and not backend.started and not request.node.stash.get(DID_NOT_PASS, False):
                pytest.fail(
                    f"{name}: the test set up {' and '.join(set_up)} and never called"
                    " board.power_on(): it ran no firmware",
                    pytrace=False,
                )
            # A reset no wait raised, as one after the test's last wait returned; a test that
            # failed already, or saw the run end, has its error.
            unexpected = backend._unexpected_reset_at_teardown()
            if unexpected is not None and not request.node.stash.get(DID_NOT_PASS, False):
                raise unexpected
            failing = False
        finally:
            # The link's warnings, the run's stats and the bytes on each route, in the report of
            # every test, and the run on the board's clock in that of a test that failed, or of
            # every test with --esp32tl-show-run. A section for people, which pytest shows with a
            # failure or -rA, and a user property for code, as a JSON string, because JUnit XML
            # writes a property's str().
            ran = backend.guest_instructions
            budget = instruction_budget(request.node)
            over = None
            if ran is not None:
                over = budget.exceeded(ran)
            elif (
                budget.instructions is not None
                and isinstance(backend, Esp32Sim)
                and backend.started
                and not request.node.stash.get(DID_NOT_PASS, False)
            ):
                # The runner exited 0 and its stats never came: the test would pass unchecked.
                over = budget.unchecked()
            # Raised by pytest_runtest_teardown, once the other fixtures are torn down too.
            request.node.stash[BUDGET_FAILURE] = over
            run = (
                failing
                or over is not None
                or request.node.stash.get(FAILED, False)
                or bool(request.config.getoption(SHOW_RUN_OPTION))
            )
            report = backend.report(run=run)
            if budget.instructions is not None:
                report += "\n" + budget.line(ran)
            request.node.add_report_section("teardown", backend.report_section, report)
            request.node.user_properties.append(
                (
                    backend.report_property,
                    json.dumps(backend.properties()),
                )
            )
            if ran is not None:
                request.node.user_properties.append((GUEST_INSTRUCTIONS, ran))


def skip_at_the_test(reason: str) -> NoReturn:
    """Skips the test from its body, reported at the test, as a skip marker's skip is, rather
    than at the line of esp32tl's that raised it."""
    raise pytest.skip.Exception(reason, _use_item_location=True)


def backend_failed(error: BackendError, name: str) -> NoReturn:
    # from None: the message says it all, and the chained error would say it twice
    raise pytest.fail.Exception(f"{name}: {error}", pytrace=False) from None


@pytest.fixture
def console(board: Board) -> Console:
    """The firmware's console, read on the board's clock: `console.expect` lets the board run
    until a pattern appears."""
    return board.console


@pytest.fixture
def gnss(board: Board) -> Gnss:
    """The far end of the board profile's `uart.gnss` route: `gnss.replay(path)`, before
    `board.power_on()`, replays a recording into it; `gnss.fix(at=...)` or another call of the
    receiver model makes it a receiver the test describes; and `gnss.tap(path)` records what
    crosses it."""
    try:
        return board.gnss
    except BackendError as error:
        backend_failed(error, board.name)


@pytest.fixture
def modem(board: Board) -> Modem:
    """The profile's uart.modem route; select its model or replay before power-on."""
    try:
        return board.modem
    except BackendError as error:
        backend_failed(error, board.name)


@pytest.fixture
def lines(board: Board) -> Lines:
    """The board profile's GPIO lines, `[lines.<role>]`: `lines.drive(line, level)` and
    `lines.release(line)` at the board's current instant, `lines.level(line)` what the firmware
    drives, `lines.events()` every change with its time."""
    try:
        return board.lines
    except BackendError as error:
        backend_failed(error, board.name)


@pytest.fixture
def sd_card(board: Board) -> SdCard:
    """The board profile's SD card slot, empty until the test calls `sd_card.insert(image)`:
    before `board.power_on()` the card is in from power-on; after it, `sd_card.remove()` and
    `sd_card.insert(image)` take the card out and put one in at the board's current instant."""
    try:
        return board.sd_card
    except BackendError as error:
        backend_failed(error, board.name)


@pytest.fixture(scope="session")
def card_cache(request: pytest.FixtureRequest) -> Iterator[CardCache]:
    """Prepared SD cards, kept between tests and sessions for the running test's application:
    `card_cache.get(name)` is a clone of one for the test to insert, or `None`, and
    `card_cache.put(name, image)` keeps a copy of the image, with the board off."""
    config = request.config
    limit = card_cache_limit(config)

    def running() -> Board | None:
        return config.stash.get(RUNNING_BOARD, None)

    cache = getattr(config, "cache", None)
    if cache is not None:
        yield CardCache(cache.mkdir("esp32tl-card-cache"), limit, running)
        return
    # -p no:cacheprovider: nothing outlives the session.
    with TemporaryDirectory(prefix="esp32tl-card-cache-") as directory:
        yield CardCache(Path(directory), limit, running)


@pytest.fixture
def broker(modem: Modem) -> Broker:
    """An MQTT 3.1.1 broker at port 1883 behind the selected modem model."""
    return modem.network().broker


@pytest.fixture
def wifi(board: Board) -> Wifi:
    """The chip's Wi-Fi station: `wifi.access_point(ssid, password=...)`, before
    `board.power_on()`, puts an access point on the air and returns the simulated network behind
    it; `wifi.access_point_off()` and `wifi.access_point_on()` switch it at the board's current
    instant. `wifi.station(ssid, password=...)` joins the device's own SoftAP; after
    `wifi.access_point`, as a client that only joins and leaves."""
    return board.wifi


@pytest.fixture
def bt(board: Board) -> Bluetooth:
    """The chip's Bluetooth: its controller on `bt.air`, on the board's clock, where the test puts
    the devices around the board, as `SppPeer(bt.air, ...)` and `BluetoothDevice(bt.air, ...)`,
    and switches them at the board's current instant. The run forwards the firmware's HCI to it."""
    try:
        return board.bluetooth
    except BackendError as error:
        backend_failed(error, board.name)
