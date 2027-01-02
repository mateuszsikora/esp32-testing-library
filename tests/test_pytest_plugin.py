"""The esp32tl plugin's parametrisation, the `esp32sim` backend's command line, and the board's
power-on, clock and teardown against fake runners (plan §3, M0).

The tests that run pytest inside pytest do it in a subprocess: pytest-embedded starts a
multiprocessing manager for every session.
"""

import contextlib
import gc
import hashlib
import importlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import warnings
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import cast
from xml.etree import ElementTree

import pytest
from esptool.bin_image import LoadFirmwareImage
from pytest_embedded.log import MessageQueue
from pytest_embedded.utils import Meta

import esp32tl
from esp32tl import boards, pytest_plugin, recording, runtime
from esp32tl.backends import esp32sim, log_forwarder
from esp32tl.backends.esp32sim import BackendError
from esp32tl.boards import I2cRoute, SdCardRoute
from esp32tl.interfaces import RunEnded
from esp32tl.interfaces.bluetooth import Bluetooth
from esp32tl.interfaces.i2c import I2cBus
from esp32tl.interfaces.sd_card import SdCard
from esp32tl.interfaces.wifi import Wifi

ROOT = Path(__file__).resolve().parent.parent
HELLO_WORLD_BUILD = ROOT / "firmware" / "hello_world" / "build"

# A `board` that shows what the plugin parametrised it with, in place of the real one.
SHOW_PARAMS = """
import pytest

@pytest.fixture
def board(request, embedded_services, app_path, build_dir):
    return request.param, embedded_services, app_path
"""


def test_board_is_parametrised_with_the_backend_its_services_and_the_app(
    pytester: pytest.Pytester,
) -> None:
    pytester.makeconftest(SHOW_PARAMS)
    pytester.makepyfile(
        test_params="""
        from pathlib import Path

        import pytest

        HERE = Path(__file__).parent

        @pytest.mark.app_path("../firmware/app")
        def test_marked(board, request):
            assert request.node.name == "test_marked[esp32sim]"
            assert board == ("esp32sim", None, str(HERE.parent / "firmware" / "app"))

        def test_unmarked(board):
            assert board == ("esp32sim", None, str(HERE))

        def test_without_board(request):
            assert not hasattr(request.node, "callspec")
        """
    )
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=3)


def test_xml_attribute_warning_is_silent_without_consumer_filters(
    pytester: pytest.Pytester,
) -> None:
    pytester.makeconftest(SHOW_PARAMS)
    pytester.makepyfile("""
        def test_board(board):
            assert board[0] == "esp32sim"

        def test_own_attribute(record_xml_attribute):
            record_xml_attribute("consumer", "value")
    """)
    result = pytester.runpytest_subprocess("-q")
    result.assert_outcomes(passed=2)
    result.stdout.no_fnmatch_line("*PytestExperimentalApiWarning*")


def test_xml_attribute_filter_keeps_other_warnings(pytester: pytest.Pytester) -> None:
    pytester.makepyfile("""
        import warnings
        import pytest

        def test_warnings():
            warnings.warn("another experimental API", pytest.PytestExperimentalApiWarning)
            warnings.warn("record_xml_attribute is an experimental feature extended",
                          pytest.PytestExperimentalApiWarning)
            warnings.warn("record_xml_attribute is an experimental feature", UserWarning)
    """)
    result = pytester.runpytest_subprocess("-q")
    result.assert_outcomes(passed=1, warnings=3)
    result.stdout.fnmatch_lines(
        [
            "*PytestExperimentalApiWarning: another experimental API*",
            "*PytestExperimentalApiWarning: "
            "record_xml_attribute is an experimental feature extended*",
            "*UserWarning: record_xml_attribute is an experimental feature*",
        ]
    )


@pytest.mark.parametrize("override", ["ini", "cli", "marker"])
def test_consumer_can_override_xml_attribute_filter(
    pytester: pytest.Pytester, override: str
) -> None:
    pytester.makeconftest(SHOW_PARAMS)
    marker = '@pytest.mark.filterwarnings("error")' if override == "marker" else ""
    pytester.makepyfile(f"""
        import pytest

        {marker}
        def test_board(board):
            pass
    """)
    if override == "ini":
        pytester.makeini("[pytest]\nfilterwarnings = error\n")
    args = ["-W", "error"] if override == "cli" else []
    result = pytester.runpytest_subprocess("-q", *args)
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(
        ["*PytestExperimentalApiWarning: record_xml_attribute is an experimental feature*"]
    )


def test_backend_option_takes_a_backend_name_only(pytester: pytest.Pytester) -> None:
    pytester.makeconftest(SHOW_PARAMS)
    pytester.makepyfile("def test_one(board): pass")
    result = pytester.runpytest_subprocess(
        "-p", "no:cacheprovider", "--collect-only", "-q", "--esp32tl-backend", "esp32sim"
    )
    result.stdout.fnmatch_lines(
        ["test_backend_option_takes_a_backend_name_only.py::test_one[esp32sim]"]
    )
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "--esp32tl-backend", "qemu")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*--esp32tl-backend: invalid choice: 'qemu'*"])


@pytest.mark.parametrize(
    "option",
    [
        ("--embedded-services", "esp"),
        ("--app-path", "firmware/hello_world"),
        ("--build-dir", "elsewhere"),
    ],
)
def test_pytest_embedded_options_are_refused_for_tests_with_a_board(
    pytester: pytest.Pytester, option: tuple[str, str]
) -> None:
    pytester.makepyfile("def test_one(board): pass\n\ndef test_two(): pass")
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", *option)
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(
        [f"ERROR: {option[0]} is set: esp32tl chooses it for every test that uses `board`*"]
    )
    result.stdout.no_fnmatch_line("*Traceback*")


def test_more_than_one_dut_is_refused(pytester: pytest.Pytester) -> None:
    pytester.makepyfile("def test_one(board): pass")
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "--count", "2")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["ERROR: --count is set: esp32tl runs one board in a test"])


def test_a_parametrised_count_above_one_is_refused(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        """
        import pytest

        @pytest.mark.parametrize("count", [2], indirect=True)
        def test_two_duts(board):
            pass
        """
    )
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*count is above 1: esp32tl runs one board in a test"])


def test_options_are_allowed_when_no_selected_test_uses_board(pytester: pytest.Pytester) -> None:
    pytester.makepyfile("def test_one(board): pass\n\ndef test_two(): pass")
    result = pytester.runpytest_subprocess(
        "-p", "no:cacheprovider", "-k", "test_two", "--app-path", "elsewhere"
    )
    result.assert_outcomes(passed=1, deselected=1)


# The longest temporary directory pytest-embedded's manager can listen under on every Python:
# some CPythons name the socket shorter, or fall back to /tmp.
LONGEST_TMPDIR = {"darwin": 71, "linux": 75}


@pytest.mark.parametrize("platform", ["darwin", "linux"])
@pytest.mark.parametrize(
    ("name", "shorter"), [("listener-XXXXXXXX", 0), ("sock-XXXXXXXXXXXX", 0), ("sock-XXXXXXXX", 4)]
)
def test_a_manager_socket_is_refused_only_past_the_limit(
    platform: str, name: str, shorter: int
) -> None:
    longest = LONGEST_TMPDIR[platform] + shorter
    directory = "/" + "t" * (longest - 1)
    refusal = pytest_plugin.manager_socket_error
    assert refusal(f"{directory}/pymp-XXXXXXXX/{name}", platform) is None
    assert refusal(f"{directory}t/pymp-XXXXXXXX/{name}", platform) == (
        f"the temporary directory {directory}t is {longest + 1} bytes long, and pytest-embedded's"
        f" sockets need at most {longest} on this Python: set TMPDIR to a shorter directory"
    )
    # The system counts bytes: as many characters, one of them of two bytes, are one too many.
    assert refusal(f"{directory[:-1]}ż/pymp-XXXXXXXX/{name}", platform) is not None


@pytest.fixture
def make_tmpdir(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., str]]:
    """Makes a directory whose path is that many characters long, ending in `fill`, and the TMPDIR
    of the processes the test starts."""
    with tempfile.TemporaryDirectory(prefix="e32-", dir="/tmp") as root:

        def make(length: int, fill: str = "t") -> str:
            directory = f"{root}/".ljust(length, fill)
            os.mkdir(directory)
            monkeypatch.setenv("TMPDIR", directory)
            return directory

        yield make


# The socket's path as CPython 3.11 chooses it, whichever Python runs the suite.
AS_ON_PYTHON_3_11 = """
import tempfile

from esp32tl import pytest_plugin

pytest_plugin.manager_socket = lambda: f"{tempfile.gettempdir()}/pymp-XXXXXXXX/listener-XXXXXXXX"
"""


def test_a_long_temporary_directory_is_refused_for_tests_with_a_board(
    pytester: pytest.Pytester, make_tmpdir: Callable[..., str]
) -> None:
    directory = make_tmpdir(93)
    pytester.makeconftest(AS_ON_PYTHON_3_11)
    pytester.makepyfile("def test_one(board): pass")
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    assert [line for line in result.errlines if line] == [
        f"ERROR: the temporary directory {directory} is 93 bytes long, and pytest-embedded's"
        f" sockets need at most {LONGEST_TMPDIR[sys.platform]} on this Python: set TMPDIR to a"
        " shorter directory"
    ]
    result.stdout.no_fnmatch_line("*Traceback*")
    # Listing the tests starts no manager, and is not refused.
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "--collect-only", "-q")
    assert result.ret == pytest.ExitCode.OK
    result.stdout.fnmatch_lines(["*::test_one[[]esp32sim[]]"])


def test_the_longest_temporary_directory_that_fits_runs_a_test_with_a_board(
    pytester: pytest.Pytester, make_tmpdir: Callable[..., str]
) -> None:
    make_tmpdir(LONGEST_TMPDIR[sys.platform])
    pytester.makeconftest(SHOW_PARAMS)
    pytester.makepyfile("def test_one(board): pass")
    pytester.runpytest_subprocess("-p", "no:cacheprovider").assert_outcomes(passed=1)


def test_a_long_temporary_directory_is_not_refused_without_a_board(
    pytester: pytest.Pytester, make_tmpdir: Callable[..., str]
) -> None:
    make_tmpdir(93)
    # pytest-embedded starts its manager for every session, also one without a board, and on
    # Python 3.11 it fails there by itself: what is tested is esp32tl's refusal.
    pytester.makeconftest(
        AS_ON_PYTHON_3_11
        + """
import pytest

@pytest.fixture(scope="session", autouse=True)
def _mp_manager():
    pass
"""
    )
    pytester.makepyfile("def test_one(board): pass\n\ndef test_two(): pass")
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "-k", "test_two")
    result.assert_outcomes(passed=1, deselected=1)


@pytest.mark.parametrize(
    ("over", "fill"), [(0, "t"), (1, "t"), (4, "t"), (5, "t"), (18, "t"), (-9, "ż")]
)
def test_a_socket_is_refused_exactly_when_a_real_manager_cannot_listen(
    tmp_path: Path, make_tmpdir: Callable[..., str], over: int, fill: str
) -> None:
    """On the Python that runs the suite. CPython's own fallback to /tmp leaves gaps that differ
    between its releases: one to five characters over the limit on Linux, and a path whose bytes
    are more than its characters."""
    script = tmp_path / "manager.py"
    script.write_text("""
import json
import sys
from multiprocessing.managers import BaseManager

from esp32tl.pytest_plugin import manager_socket, manager_socket_error

if __name__ == "__main__":
    error = manager_socket_error(manager_socket(), sys.platform)
    manager = BaseManager()
    try:
        manager.start()
    except (EOFError, OSError) as failure:
        # An OSError where the start method is forkserver, whose own socket this process binds.
        print(failure, file=sys.stderr)
        listens = False
    else:
        listens = True
        manager.shutdown()
    print(json.dumps([error, listens]))
""")
    directory = make_tmpdir(LONGEST_TMPDIR[sys.platform] + over, fill)
    run = subprocess.run(
        [sys.executable, str(script)], capture_output=True, text=True, timeout=60, check=True
    )
    error, listens = json.loads(run.stdout)
    assert (error is None) == listens, (error, run.stderr)
    if over == 0:
        assert listens
    elif sys.version_info < (3, 13):
        assert not listens
    if error is not None:
        assert f"the temporary directory {directory} is {len(os.fsencode(directory))} " in error
        assert "AF_UNIX path too long" in run.stderr


def test_app_path_marker_needs_one_path(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        """
        import pytest

        @pytest.mark.app_path
        def test_bare(board):
            pass
        """
    )
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(
        ["test_app_path_marker_needs_one_path.py::test_bare: the app_path marker takes one path,*"]
    )


@pytest.mark.parametrize(
    ("marks", "message"),
    [
        ("@pytest.mark.board_profile", "the board_profile marker takes one bundled name or *"),
        (
            '@pytest.mark.board_profile("esp32-wrover-kit")',
            "no board profile named 'esp32-wrover-kit';*",
        ),
    ],
)
def test_a_marker_no_backend_can_satisfy_is_a_collection_error(
    pytester: pytest.Pytester, marks: str, message: str
) -> None:
    pytester.makeconftest(SHOW_PARAMS)
    pytester.makepyfile(test_marks=f"import pytest\n\n{marks}\ndef test_one(board):\n    pass\n")
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    assert result.ret == pytest.ExitCode.INTERRUPTED
    result.stdout.fnmatch_lines([f"*test_marks.py::test_one: {message}"])
    result.stdout.no_fnmatch_line("*During handling of the above exception*")


def test_markers_on_a_class_or_a_module_count(pytester: pytest.Pytester) -> None:
    pytester.makeconftest(SHOW_PARAMS)
    pytester.makepyfile(
        test_levels="""
        import pytest

        pytestmark = pytest.mark.board_profile("lilygo-t-a7670g-r2")

        @pytest.mark.board_profile("esp32-wrover-kit")
        class TestModem:
            def test_one(self, board):
                pass
        """
    )
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    assert result.ret == pytest.ExitCode.INTERRUPTED
    # The class's marker is closer than the module's.
    result.stdout.fnmatch_lines(
        ["*::TestModem::test_one: no board profile named 'esp32-wrover-kit'*"]
    )


@pytest.mark.parametrize(
    "arguments",
    [
        '"esp32-devkitc", path="board.toml"',
        'name="esp32-devkitc"',
        'path="board.toml", extra=True',
        '"one", "two"',
        "42",
        "Path('board.toml')",
        "path=None",
        "path=42",
        "path=''",
        "path=Path('')",
    ],
)
def test_board_profile_rejects_ambiguous_arguments(
    pytester: pytest.Pytester, arguments: str
) -> None:
    pytester.makepyfile(f"""
        from pathlib import Path
        import pytest
        @pytest.mark.board_profile({arguments})
        def test_profile(board): pass
    """)
    result = pytester.runpytest_subprocess("-q")
    assert result.ret == pytest.ExitCode.INTERRUPTED
    result.stdout.fnmatch_lines(
        [
            "*::test_profile: the board_profile marker takes one bundled name or path=*"
            "*do not combine them"
        ]
    )


@pytest.mark.parametrize("name", ["boards/local.toml", "local.toml"])
def test_a_bundled_name_that_looks_like_a_path_suggests_path(
    pytester: pytest.Pytester, name: str
) -> None:
    pytester.makepyfile(f"""
        import pytest
        @pytest.mark.board_profile("{name}")
        def test_profile(board): pass
    """)
    result = pytester.runpytest_subprocess("-q")
    assert result.ret == pytest.ExitCode.INTERRUPTED
    result.stdout.fnmatch_lines(
        [
            f"*::test_profile: no board profile named '{name}'; the profiles are *;"
            f' for a local file, use board_profile(path="{name}")'
        ]
    )


@pytest.mark.parametrize(
    ("contents", "message"),
    [
        (None, "*No such file or directory*"),
        ("name = [", "*Invalid value*"),
        (b'name = "local"\nchip = "esp32"\n# \xff\n', "*'utf-8' codec can't decode byte*"),
        ('name = "wrong"\nchip = "esp32"', "*name: 'wrong' is not the file's name, 'local'*"),
        ('name = "local"', "*missing chip*"),
        (
            'name = "local"\nchip = "esp32h2"',
            "*chip: 'esp32h2' is not one of esp32, esp32s3, esp32c3, esp32c6, esp32p4, esp32s31*",
        ),
        (
            'name = "local"\nchip = "esp32"\n[uart.gnss]\nport = 1\ntx = 4\nrx = 4\nbaud = 9600',
            "*GPIO 4 is uart.gnss.tx already*",
        ),
        (
            'name = "local"\nchip = "esp32"\n[uart.gnss]\nport = 0\ntx = 4\nrx = 5\nbaud = 9600',
            "*UART0 is console's*",
        ),
        (
            'name = "local"\nchip = "esp32"\nconsole = "usb-serial-jtag"',
            "*console: the ESP32 has no USB-Serial/JTAG controller; use uart0*",
        ),
    ],
)
def test_invalid_local_profiles_fail_at_collection(
    pytester: pytest.Pytester, contents: str | bytes | None, message: str
) -> None:
    path = pytester.path / "local.toml"
    if contents is not None:
        path.write_bytes(contents.encode() if isinstance(contents, str) else contents)
    pytester.makepyfile("""
        import pytest
        @pytest.mark.board_profile(path="local.toml")
        def test_profile(board): pass
    """)
    result = pytester.runpytest_subprocess("-q")
    assert result.ret == pytest.ExitCode.INTERRUPTED
    result.stdout.fnmatch_lines([f"*::test_profile: {path}: {message}"])
    result.stdout.no_fnmatch_line("*Traceback*")
    result.stdout.no_fnmatch_line("*UnicodeDecodeError*")


# A `board` that shows the app, the build and the profile the plugin selected for the test.
SHOW_SELECTION = """
import pytest
from esp32tl.pytest_plugin import board_profile

@pytest.fixture
def board(request, app_path, build_dir):
    return app_path, build_dir, board_profile(request.node).name
"""

LOCAL_PROFILE = 'name = "local"\nchip = "esp32"\npsram_mb = 4\n'


def project(root: Path, options: str) -> Path:
    """A project at `root` whose pyproject.toml sets `options` in [tool.pytest.ini_options],
    with a local profile in tests/boards/ and SHOW_SELECTION in tests/conftest.py."""
    (root / "tests" / "boards").mkdir(parents=True)
    (root / "tests" / "boards" / "local.toml").write_text(LOCAL_PROFILE)
    (root / "tests" / "conftest.py").write_text(SHOW_SELECTION)
    (root / "pyproject.toml").write_text(f"[tool.pytest.ini_options]\n{options}")
    return root / "tests"


def test_project_defaults_resolve_against_the_configuration_file_from_any_directory(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = pytester.path / "project"
    tests = project(
        root,
        'esp32tl_app_path = "firmware"\n'
        'esp32tl_build_dir = ".pio/build/esp32"\n'
        'esp32tl_board_profile_path = "tests/boards/local.toml"\n',
    )
    (tests / "deep").mkdir()
    (tests / "deep" / "test_defaults.py").write_text(f"""
from pathlib import Path
import pytest

ROOT = Path({str(root.resolve())!r})

def test_unmarked(board):
    assert board == (
        str(ROOT / "firmware"), str(ROOT / "firmware" / ".pio/build/esp32"), "local"
    )

@pytest.mark.app_path("../../other")
def test_marker_replaces_the_app_and_its_build(board):
    # The project's build directory belongs to the project's app: a marker without
    # build_dir keeps its own default, build/.
    assert board == (str(ROOT / "other"), str(ROOT / "other" / "build"), "local")

@pytest.mark.app_path("../../other", build_dir="out")
def test_marker_build_dir(board):
    assert board[:2] == (str(ROOT / "other"), str(ROOT / "other" / "out"))

@pytest.mark.board_profile("lilygo-t-a7670g-r2")
class TestProfile:
    def test_class_marker_replaces_the_profile(self, board):
        assert board == (
            str(ROOT / "firmware"),
            str(ROOT / "firmware" / ".pio/build/esp32"),
            "lilygo-t-a7670g-r2",
        )

    @pytest.mark.board_profile(path="../boards/local.toml")
    def test_test_marker_is_closer(self, board):
        assert board[2] == "local"
""")
    elsewhere = pytester.path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "-q", str(tests))
    result.assert_outcomes(passed=5)


def test_project_defaults_take_a_bundled_profile_and_absolute_paths(
    pytester: pytest.Pytester,
) -> None:
    app = pytester.path / "builds" / "app"
    tests = project(
        pytester.path / "project",
        f"esp32tl_app_path = {str(app)!r}\n"
        f"esp32tl_build_dir = {str(pytester.path / 'out')!r}\n"
        'esp32tl_board_profile = "gps-alarm-clock"\n',
    )
    (tests / "test_defaults.py").write_text(f"""
def test_unmarked(board):
    assert board == ({str(app)!r}, {str(pytester.path / "out")!r}, "gps-alarm-clock")
""")
    pytester.runpytest_subprocess("-p", "no:cacheprovider", "-q", str(tests)).assert_outcomes(
        passed=1
    )


def test_a_build_directory_alone_applies_to_the_test_file_s_directory(
    pytester: pytest.Pytester,
) -> None:
    tests = project(pytester.path, 'esp32tl_build_dir = ".pio/build/esp32"\n')
    (tests / "test_defaults.py").write_text(f"""
def test_unmarked(board):
    assert board == (
        {str(tests)!r}, {str(tests / ".pio/build/esp32")!r}, "esp32-devkitc"
    )
""")
    pytester.runpytest_subprocess("-p", "no:cacheprovider", "-q", str(tests)).assert_outcomes(
        passed=1
    )


def test_an_override_on_the_command_line_resolves_against_the_configuration_file(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = pytester.path / "project"
    tests = project(root, 'esp32tl_app_path = "firmware"\n')
    (tests / "test_defaults.py").write_text(f"""
def test_unmarked(board):
    assert board[0] == {str(root.resolve() / "elsewhere")!r}
""")
    monkeypatch.chdir(tests)
    result = pytester.runpytest_subprocess(
        "-p", "no:cacheprovider", "-q", "-o", "esp32tl_app_path=elsewhere", "."
    )
    result.assert_outcomes(passed=1)


def test_both_profile_defaults_are_a_usage_error(pytester: pytest.Pytester) -> None:
    tests = project(
        pytester.path,
        'esp32tl_board_profile = "esp32-devkitc"\n'
        'esp32tl_board_profile_path = "tests/boards/local.toml"\n',
    )
    (tests / "test_defaults.py").write_text("def test_unmarked(board): pass\n")
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", str(tests))
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(
        [
            "ERROR: esp32tl_board_profile and esp32tl_board_profile_path are both set:"
            " set the bundled name or the file"
        ]
    )


@pytest.mark.parametrize("value", ['"firmware"', "'firmware'"])
def test_a_quoted_value_in_an_ini_file_is_a_usage_error(
    pytester: pytest.Pytester, value: str
) -> None:
    pytester.makeini(f"[pytest]\nesp32tl_app_path = {value}\n")
    pytester.makepyfile("def test_unmarked(board): pass\n")
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(
        [
            f"ERROR: esp32tl_app_path is {value}, in quotes: write it without them"
            " (esp32tl_app_path = firmware); an ini file keeps the quotes"
        ]
    )


def test_a_quoted_value_in_toml_is_a_usage_error_without_the_ini_note(
    pytester: pytest.Pytester,
) -> None:
    # TOML took its own quotes off: what is left was written inside them.
    tests = project(pytester.path, "esp32tl_app_path = \"'firmware'\"\n")
    (tests / "test_defaults.py").write_text("def test_unmarked(board): pass\n")
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", str(tests))
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(
        [
            "ERROR: esp32tl_app_path is 'firmware', in quotes: write it without them"
            " (esp32tl_app_path = firmware)"
        ]
    )
    result.stderr.no_fnmatch_line("*an ini file keeps the quotes*")


@pytest.mark.parametrize("ini", [True, False], ids=["ini-file", "no-config"])
def test_a_quoted_value_from_the_command_line_gets_no_ini_note(
    pytester: pytest.Pytester, ini: bool
) -> None:
    if ini:
        pytester.makeini("[pytest]\n")
    pytester.makepyfile("def test_unmarked(board): pass\n")
    result = pytester.runpytest_subprocess(
        "-p", "no:cacheprovider", "-o", 'esp32tl_app_path="firmware"'
    )
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(
        [
            'ERROR: esp32tl_app_path is "firmware", in quotes: write it without them'
            " (esp32tl_app_path = firmware)"
        ]
    )
    result.stderr.no_fnmatch_line("*an ini file keeps the quotes*")


def test_an_ini_file_takes_the_values_without_quotes(pytester: pytest.Pytester) -> None:
    pytester.makeini(
        "[pytest]\nesp32tl_app_path = firmware\nesp32tl_board_profile = gps-alarm-clock\n"
    )
    pytester.makeconftest(SHOW_SELECTION)
    app = pytester.path.resolve() / "firmware"
    pytester.makepyfile(f"""
def test_unmarked(board):
    assert board == ({str(app)!r}, {str(app / "build")!r}, "gps-alarm-clock")
""")
    pytester.runpytest_subprocess("-p", "no:cacheprovider", "-q").assert_outcomes(passed=1)


@pytest.mark.parametrize(
    ("option", "message"),
    [
        (
            'esp32tl_board_profile = "boards/local.toml"',
            "no board profile named 'boards/local.toml'; the profiles are *;"
            " for a local file, set esp32tl_board_profile_path to boards/local.toml"
            " (from esp32tl_board_profile)",
        ),
        (
            'esp32tl_board_profile_path = "tests/boards/missing.toml"',
            "*missing.toml: *No such file or directory* (from esp32tl_board_profile_path)",
        ),
    ],
)
def test_a_wrong_profile_default_names_its_option(
    pytester: pytest.Pytester, option: str, message: str
) -> None:
    tests = project(pytester.path, option + "\n")
    (tests / "test_defaults.py").write_text(
        "import pytest\n\n"
        "def test_unmarked(board): pass\n\n"
        '@pytest.mark.board_profile("esp32-devkitc")\n'
        "def test_marked(board): pass\n"
    )
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "-q", str(tests))
    assert result.ret == pytest.ExitCode.INTERRUPTED
    result.stdout.fnmatch_lines([f"*::test_unmarked: {message}"])
    # The marked test does not read the default, so it is not the one that fails.
    result.stdout.no_fnmatch_line("*::test_marked: *")


def test_local_profiles_are_test_relative_and_inherited(fake_runner: pytest.Pytester) -> None:
    suite = fake_runner.path / "suite"
    suite.mkdir()
    (suite / "local.toml").write_text('name = "local"\nchip = "esp32"\npsram_mb = 4')
    (suite / "test_local.py").write_text("""
from pathlib import Path
import pytest

pytestmark = [
    pytest.mark.app_path(".."),
    pytest.mark.board_profile(path="local.toml"),
]

def test_module(board):
    assert board.profile.name == "local"
    assert board.profile.psram_mb == 4

@pytest.mark.board_profile("lilygo-t-a7670g-r2")
class TestNamed:
    def test_class(self, board):
        assert board.profile.name == "lilygo-t-a7670g-r2"

    @pytest.mark.board_profile(path=Path(__file__).parent / "local.toml")
    def test_absolute_override(self, board):
        assert board.profile.name == "local"

@pytest.mark.board_profile(path=Path("local.toml"))
class TestLocal:
    def test_class(self, board):
        assert board.profile.name == "local"
""")
    # Invocation directory is the parent of suite; only the test-relative file exists.
    fake_runner.runpytest_subprocess("-q", str(suite)).assert_outcomes(passed=4)


def test_local_profiles_with_the_same_name_keep_separate_snapshots(
    fake_runner: pytest.Pytester,
) -> None:
    for directory, pin in (("one", 18), ("two", 19)):
        folder = fake_runner.path / directory
        folder.mkdir()
        (folder / "esp32-devkitc.toml").write_text(
            f'name = "esp32-devkitc"\nchip = "esp32"\n[lines.test]\noutput = {pin}\n'
        )
        (folder / "test_profile.py").write_text(f"""
import pytest

pytestmark = [pytest.mark.app_path(".."), pytest.mark.board_profile(path="esp32-devkitc.toml")]

def test_local(board):
    assert board.profile.name == "esp32-devkitc"
    assert board.profile.lines["test"]["output"].pin == {pin}
    assert board.profile.uart == {{}}

@pytest.mark.board_profile("esp32-devkitc")
def test_bundled(board):
    assert board.profile.uart["gnss"].tx == 4
    assert board.profile.lines == {{}}
""")
    fake_runner.makeconftest("""
def pytest_collection_modifyitems(items):
    # The validated snapshot must reach setup even if its file disappears after collection.
    for directory in ("one", "two"):
        (items[0].config.rootpath / directory / "esp32-devkitc.toml").unlink()
""")
    fake_runner.runpytest_subprocess("-q", "--import-mode=importlib", "one", "two").assert_outcomes(
        passed=4
    )


def test_local_profile_snapshot_survives_retargeting_a_symlink(
    fake_runner: pytest.Pytester,
) -> None:
    for directory, size in (("one", 4), ("two", 8)):
        folder = fake_runner.path / directory
        folder.mkdir()
        (folder / "local.toml").write_text(f'name = "local"\nchip = "esp32"\npsram_mb = {size}')
    (fake_runner.path / "local.toml").symlink_to("one/local.toml")
    fake_runner.makeconftest("""
def pytest_runtest_setup(item):
    link = item.path.parent / "local.toml"
    link.unlink()
    link.symlink_to("two/local.toml")
    (item.path.parent / "one/local.toml").unlink(missing_ok=True)
""")
    fake_runner.makepyfile(
        test_fake="""
        import pytest

        @pytest.mark.board_profile(path="local.toml")
        @pytest.mark.parametrize("case", [1, 2])
        def test_snapshot(board, case):
            assert board.profile.name == "local"
            assert board.profile.psram_mb == 4
    """
    )
    fake_runner.runpytest_subprocess("-q").assert_outcomes(passed=2)


@pytest.mark.parametrize("late", ["param", "hook"])
def test_late_local_profile_switch_with_the_same_name_is_refused(
    pytester: pytest.Pytester, late: str
) -> None:
    for directory in ("one", "two"):
        folder = pytester.path / directory
        folder.mkdir()
        (folder / "local.toml").write_text('name = "local"\nchip = "esp32"')
    pytester.makeconftest(
        SHOW_PARAMS
        + (
            """
def pytest_collection_modifyitems(items):
    items[0].add_marker(pytest.mark.board_profile(path="two/local.toml"), append=False)
"""
            if late == "hook"
            else ""
        )
    )
    pytester.makepyfile(
        """
import pytest
pytestmark = pytest.mark.board_profile(path="one/local.toml")
"""
        + (
            """
@pytest.mark.parametrize("x", [
    pytest.param(1, marks=pytest.mark.board_profile(path="two/local.toml"))
])
"""
            if late == "param"
            else '@pytest.mark.parametrize("x", [1])\n'
        )
        + """
def test_local(board, x): pass
"""
    )
    result = pytester.runpytest_subprocess("-q")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*the board_profile marker reached the test after*"])


@pytest.mark.parametrize(
    "marker",
    ['board_profile("lilygo-t-a7670g-r2")', 'app_path("elsewhere")', 'app_recording("r.jsonl")'],
)
def test_a_board_marker_in_a_pytest_param_is_refused(
    pytester: pytest.Pytester, marker: str
) -> None:
    pytester.makeconftest(SHOW_PARAMS)
    pytester.makepyfile(
        test_param=f"""
        import pytest

        @pytest.mark.parametrize("x", [1, pytest.param(2, marks=pytest.mark.{marker})])
        def test_p(board, x):
            pass
        """
    )
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    name = marker.partition("(")[0]
    result.stderr.fnmatch_lines(
        [
            f"ERROR: test_param.py::test_p[[]esp32sim-2[]]: the {name} marker reached the test"
            " after esp32tl read it, from a pytest.param or a hook: put it on the test, its class"
            " or its module"
        ]
    )


@pytest.mark.parametrize(
    ("items", "node", "profile"),
    [
        ("items[:1]", "item", '"lilygo-t-a7670g-r2"'),
        # One that names no profile at all.
        ("items[:1]", "item", ""),
        # The class's node, whose markers are not in the class's own pytestmark.
        ("items[:1]", "item.parent", '"lilygo-t-a7670g-r2"'),
        # The module's node, once per item.
        ("items", "item.parent.parent", '"lilygo-t-a7670g-r2"'),
    ],
)
def test_a_board_marker_a_hook_adds_is_refused(
    pytester: pytest.Pytester, items: str, node: str, profile: str
) -> None:
    pytester.makeconftest(
        SHOW_PARAMS
        + f"""
def pytest_collection_modifyitems(items):
    for item in {items}:
        {node}.add_marker(pytest.mark.board_profile({profile}))
"""
    )
    pytester.makepyfile(test_hook="class TestA:\n    def test_one(self, board):\n        pass\n")
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(
        [
            "ERROR: test_hook.py::TestA::test_one[[]esp32sim[]]: the board_profile marker reached"
            " the test after*"
        ]
    )


# The SHA-256 of `fake_build`'s empty app image.
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


def fake_build(
    app: Path, target: str = "esp32", encrypted: bool = False, *, build_dir: str = "build"
) -> Path:
    """An ESP-IDF build directory with what `IdfApp` reads, its images empty."""
    build = app / build_dir
    files = {
        "0x1000": "bootloader/bootloader.bin",
        "0x8000": "partition_table/partition-table.bin",
        "0x10000": "app.bin",
    }
    for name in files.values():
        (build / name).parent.mkdir(parents=True, exist_ok=True)
        (build / name).touch()
    (build / "app.elf").touch()
    (build / "config").mkdir()
    (build / "config" / "sdkconfig.json").write_text(json.dumps({"IDF_TARGET": target}))
    flasher_args = {
        "flash_settings": {"flash_mode": "dio", "flash_size": "2MB", "flash_freq": "40m"},
        "flash_files": files,
        "partition-table": {
            "offset": "0x8000",
            "file": "partition_table/partition-table.bin",
            "encrypted": "false",
        },
        "app": {"offset": "0x10000", "file": "app.bin", "encrypted": str(encrypted).lower()},
    }
    (build / "flasher_args.json").write_text(json.dumps(flasher_args))
    return build


def test_runner_command_flashes_every_file_at_its_offset(tmp_path: Path) -> None:
    build = fake_build(tmp_path)
    app = esp32sim.load_app(str(tmp_path))
    command = esp32sim.runner_command(
        Path("/r/runner"), Path("/r/rom.elf"), app, 300, Path("/tmp/l/link.sock")
    )
    assert command == [
        "/r/runner",
        "--chip",
        "esp32",
        "--rom",
        "/r/rom.elf",
        "--max-seconds",
        "300",
        "--board",
        "socket:/tmp/l/link.sock",
        "--flash-at",
        f"0x1000={build.resolve()}/bootloader/bootloader.bin",
        "--flash-at",
        f"0x8000={build.resolve()}/partition_table/partition-table.bin",
        "--flash-at",
        f"0x10000={build.resolve()}/app.bin",
    ]


def test_runner_command_selects_the_usb_console_of_a_profile_that_has_it(tmp_path: Path) -> None:
    fake_build(tmp_path)
    app = esp32sim.load_app(str(tmp_path))
    args = (Path("/r/runner"), Path("/r/rom.elf"), app, 300, Path("/l.sock"))
    assert "--console-port" not in esp32sim.runner_command(*args, held=True)
    assert "--console-port" not in esp32sim.runner_command(*args, console="uart0")
    command = esp32sim.runner_command(*args, held=True, console="usb-serial-jtag")
    at = command.index("--console-port")
    assert command[at : at + 2] == ["--console-port", "usb"]
    assert command[at - 4 : at] == ["--console", "both", "--peer-timeout", "0"]


def test_runner_command_puts_the_devices_of_each_i2c_bus_on_the_board(tmp_path: Path) -> None:
    fake_build(tmp_path)
    app = esp32sim.load_app(str(tmp_path))
    args = (Path("/r/runner"), Path("/r/rom.elf"), app, 300, Path("/l.sock"))
    bus = I2cBus("main", I2cRoute(sda=21, scl=22))
    assert "--i2c-device" not in esp32sim.runner_command(*args, i2c=(bus,))
    bus.device(0x20, pointer=0)
    bus.device(0x50, pointer=2)
    command = esp32sim.runner_command(*args, i2c=(bus,))
    at = command.index("--i2c-device")
    assert command[at:] == [
        "--i2c-device",
        "sda=21,scl=22,address=0x20,pointer=0",
        "--i2c-device",
        "sda=21,scl=22,address=0x50,pointer=2",
    ]


def test_runner_command_puts_a_card_in_the_slot_once_the_test_inserts_one(tmp_path: Path) -> None:
    fake_build(tmp_path)
    app = esp32sim.load_app(str(tmp_path))
    slot = SdCard(SdCardRoute(sclk=14, mosi=15, miso=2, cs=13), directory=tmp_path)
    command = esp32sim.runner_command(
        Path("/r/runner"), Path("/r/rom.elf"), app, 300, Path("/l.sock"), sd_card=slot
    )
    # the slot is there empty, so that a card can go in while the firmware runs
    assert command[-2:] == ["--sd-spi", "sclk=14,mosi=15,miso=2,cs=13"]
    (tmp_path / "card.img").write_bytes(bytes(512 << 10))
    # relative to the test file's directory
    slot.insert("card.img")
    command = esp32sim.runner_command(
        Path("/r/runner"), Path("/r/rom.elf"), app, 300, Path("/l.sock"), sd_card=slot
    )
    assert command[-4:] == [
        "--sd-spi",
        "sclk=14,mosi=15,miso=2,cs=13",
        "--sd-rw",
        str((tmp_path / "card.img").resolve()),
    ]


def test_runner_command_stalls_a_firmware_that_polls_only_where_there_is_a_slot(
    tmp_path: Path,
) -> None:
    fake_build(tmp_path)
    app = esp32sim.load_app(str(tmp_path))
    args = (Path("/r/runner"), Path("/r/rom.elf"), app, 300, Path("/l.sock"))
    slot = SdCard(SdCardRoute(sclk=14, mosi=15, miso=2, cs=13), directory=tmp_path)
    command = esp32sim.runner_command(*args, sd_card=slot)
    assert esp32sim.runner_command(*args, sd_card=slot, sd_card_stall=True) == [
        *command,
        "--sd-stall",
    ]
    # a board without a slot, the P4's and the S31's among them: nothing polls a card
    assert "--sd-stall" not in esp32sim.runner_command(*args, sd_card_stall=True)


def test_runner_command_puts_the_tests_access_point_on_the_air(tmp_path: Path) -> None:
    fake_build(tmp_path)
    app = esp32sim.load_app(str(tmp_path))
    wifi = Wifi(now=lambda: 0)
    command = esp32sim.runner_command(
        Path("/r/runner"), Path("/r/rom.elf"), app, 300, Path("/l.sock"), wifi=wifi
    )
    assert "--wifi" not in command
    wifi.access_point("myssid", password="mypassword")
    wifi.nearby("cafe", secure=False)
    command = esp32sim.runner_command(
        Path("/r/runner"), Path("/r/rom.elf"), app, 300, Path("/l.sock"), wifi=wifi
    )
    assert command[-4:] == [
        "--wifi",
        "ssid=myssid,chan=6,psk=mypassword",
        "--wifi-nearby",
        "ssid=cafe,chan=1,rssi=-60,secure=0",
    ]


def test_runner_command_forwards_the_guests_hci_once_the_test_uses_bluetooth(
    tmp_path: Path,
) -> None:
    build = fake_build(tmp_path)
    app = esp32sim.load_app(str(tmp_path))
    bluetooth = Bluetooth()
    command = esp32sim.runner_command(
        Path("/r/runner"), Path("/r/rom.elf"), app, 300, Path("/l.sock"), bluetooth=bluetooth
    )
    assert "--bt" not in command
    # until then, the firmware's call to esp_bt_controller_init ends the run
    assert command[-2:] == ["--no-bt", str(build.resolve() / "app.elf")]
    bluetooth.use()
    command = esp32sim.runner_command(
        Path("/r/runner"), Path("/r/rom.elf"), app, 300, Path("/l.sock"), bluetooth=bluetooth
    )
    assert command[-2:] == ["--bt", str(build.resolve() / "app.elf")]
    assert "--no-bt" not in command
    bluetooth.close()


def test_runner_command_gives_no_bluetooth_where_esp32sim_has_none_or_the_build_no_elf(
    tmp_path: Path,
) -> None:
    for chip in ("esp32p4", "esp32s31"):
        fake_build(tmp_path / chip, chip)
        app = esp32sim.load_app(str(tmp_path / chip), chip=chip)
        command = esp32sim.runner_command(
            Path("/r/runner"), Path("/r/rom.elf"), app, 300, Path("/l.sock"), bluetooth=Bluetooth()
        )
        assert "--no-bt" not in command, chip
    build = fake_build(tmp_path / "esp32")
    (build / "app.elf").unlink()
    app = esp32sim.load_app(str(tmp_path / "esp32"))
    command = esp32sim.runner_command(
        Path("/r/runner"), Path("/r/rom.elf"), app, 300, Path("/l.sock"), bluetooth=Bluetooth()
    )
    assert "--no-bt" not in command


def test_a_run_the_firmware_s_bluetooth_controller_ended_says_what_to_do() -> None:
    assert esp32sim.no_bluetooth(114_000_000) == (
        "the firmware started its Bluetooth controller (esp_bt_controller_init) by 0.114 s, and"
        " the test gave the board no Bluetooth: look at board.bluetooth (or take the bt fixture)"
        " before board.power_on(); board.bluetooth.use() gives the firmware the harness's"
        " controller with no device on the air"
    )


def test_runner_command_gives_the_chip_the_profile_s_psram(tmp_path: Path) -> None:
    fake_build(tmp_path)
    app = esp32sim.load_app(str(tmp_path))
    command = esp32sim.runner_command(
        Path("/r/runner"), Path("/r/rom.elf"), app, 300, Path("/l.sock"), psram_mb=4
    )
    assert command[-2:] == ["--psram-mb", "4"]
    # A profile that does not say leaves the runner's default.
    command = esp32sim.runner_command(
        Path("/r/runner"), Path("/r/rom.elf"), app, 300, Path("/l.sock")
    )
    assert "--psram-mb" not in command


def test_load_app_refuses_what_the_runner_cannot_run(tmp_path: Path) -> None:
    with pytest.raises(
        BackendError,
        match=r"holds no ESP-IDF or PlatformIO build: no flasher_args\.json and no firmware\.bin$",
    ):
        esp32sim.load_app(str(tmp_path / "none"))

    fake_build(tmp_path / "s3", target="esp32s3")
    with pytest.raises(BackendError, match="is built for esp32s3; the board's chip is esp32"):
        esp32sim.load_app(str(tmp_path / "s3"))

    fake_build(tmp_path / "encrypted", encrypted=True)
    with pytest.raises(BackendError, match="asks for flash encryption"):
        esp32sim.load_app(str(tmp_path / "encrypted"))

    build = fake_build(tmp_path / "unfinished")
    (build / "app.bin").unlink()
    with pytest.raises(BackendError, match=r"is not a finished build, missing .*/app\.bin$"):
        esp32sim.load_app(str(tmp_path / "unfinished"))


def test_load_app_takes_a_build_for_the_board_s_chip(tmp_path: Path) -> None:
    fake_build(tmp_path / "s3", target="esp32s3")
    app = esp32sim.load_app(str(tmp_path / "s3"), chip="esp32s3")
    assert app.chip == "esp32s3"
    command = esp32sim.runner_command(Path("runner"), Path("rom"), app, 1, Path("link"))
    assert command[:5] == ["runner", "--chip", "esp32s3", "--rom", "rom"]
    fake_build(tmp_path / "classic")
    with pytest.raises(BackendError, match="is built for esp32; the board's chip is esp32s3"):
        esp32sim.load_app(str(tmp_path / "classic"), chip="esp32s3")


@pytest.mark.parametrize("absolute", [False, True])
def test_load_app_selects_only_the_explicit_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, absolute: bool
) -> None:
    app_path = tmp_path / "app source"
    default = fake_build(app_path)
    selected = fake_build(app_path, build_dir="../CI builds/debug").resolve()
    (default / "app.bin").write_bytes(b"default")
    (selected / "app.bin").write_bytes(b"debug")
    # A third build in cwd must never win, even when the selected one is missing.
    cwd = tmp_path / "unrelated"
    fake_build(cwd)
    monkeypatch.chdir(cwd)
    selector = selected if absolute else Path("../CI builds/debug")
    app = esp32sim.load_app("../app source", build_dir=selector)
    assert app.directory == selected
    assert app.app_image is not None
    assert app.app_image.read_bytes() == b"debug"
    command = esp32sim.runner_command(Path("runner"), Path("rom"), app, 1, Path("link"))
    assert [command[i + 1] for i, value in enumerate(command) if value == "--flash-at"] == [
        f"0x1000={selected}/bootloader/bootloader.bin",
        f"0x8000={selected}/partition_table/partition-table.bin",
        f"0x10000={selected}/app.bin",
    ]
    (selected / "flasher_args.json").unlink()
    with pytest.raises(
        BackendError, match=re.escape(str(selected)) + " holds no ESP-IDF or PlatformIO build"
    ):
        esp32sim.load_app("../app source", build_dir=selector)
    assert (default / "app.bin").read_bytes() == b"default"


@pytest.mark.parametrize("problem", ["target", "encryption", "missing"])
def test_selected_build_keeps_validation(tmp_path: Path, problem: str) -> None:
    fake_build(tmp_path)
    selected = fake_build(
        tmp_path,
        target="esp32s3" if problem == "target" else "esp32",
        encrypted=problem == "encryption",
        build_dir="external build",
    )
    if problem == "missing":
        (selected / "bootloader/bootloader.bin").unlink()
    with pytest.raises(BackendError, match=re.escape(str(selected))):
        esp32sim.load_app(str(tmp_path), build_dir="external build")


@pytest.mark.parametrize(
    "marker",
    [
        'app_path(".", build_dir=None)',
        'app_path(".", build_dir=42)',
        'app_path(".", build_dir="")',
        'app_path(".", unexpected="build")',
        "app_path(42)",
    ],
)
def test_app_path_refuses_invalid_build_selectors(pytester: pytest.Pytester, marker: str) -> None:
    pytester.makepyfile(f"import pytest\n@pytest.mark.{marker}\ndef test_one(board): pass")
    result = pytester.runpytest_subprocess("-q")
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*the app_path marker takes one path,*"])


def test_a_late_build_keyword_is_refused(pytester: pytest.Pytester) -> None:
    pytester.makeconftest(
        SHOW_PARAMS
        + """
def pytest_collection_modifyitems(items):
    items[0].get_closest_marker("app_path").kwargs["build_dir"] = "other"
"""
    )
    pytester.makepyfile("""
        import pytest
        @pytest.mark.app_path(".", build_dir="build")
        def test_one(board): pass
    """)
    result = pytester.runpytest_subprocess("-q")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*the app_path marker reached the test after*"])


def test_board_loads_each_selected_build_from_another_directory(
    fake_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = fake_runner.path / "app source"
    for name in ("build", "../CI builds/debug", "../CI builds/release"):
        build = fake_build(app, build_dir=name)
        (build / "app.bin").write_bytes(name.encode())
    suite = fake_runner.path / "suite"
    suite.mkdir()
    (suite / "test_builds.py").write_text("""
from pathlib import Path
import pytest

pytestmark = pytest.mark.app_path("../app source", build_dir="../CI builds/debug")

def check(board, build_dir, expected):
    assert board.app.directory == Path(build_dir)
    assert Path(build_dir).is_absolute()
    assert Path(board.dut.app.binary_path) == Path(build_dir)
    assert board.app.app_image.read_bytes() == expected.encode()

def test_debug(board, build_dir):
    check(board, build_dir, "../CI builds/debug")

@pytest.mark.app_path("../app source", build_dir=Path("../CI builds/release"))
class TestRelease:
    def test_release(self, board, build_dir):
        check(board, build_dir, "../CI builds/release")

    @pytest.mark.app_path("../app source")
    def test_default(self, board, build_dir):
        check(board, build_dir, "build")
""")
    cwd = fake_runner.path / "other cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    fake_runner.runpytest_subprocess(str(suite), "-q").assert_outcomes(passed=3)


def test_the_report_names_the_build_the_test_loaded(fake_runner: pytest.Pytester) -> None:
    # A local build/ beside the one the marker selects: the report says which one ran.
    app = fake_runner.path / "app source"
    for name in ("build", "../CI builds/debug"):
        (fake_build(app, build_dir=name) / "app.bin").write_bytes(name.encode())
    debug = (app / "../CI builds/debug").resolve()
    digest = hashlib.sha256(b"../CI builds/debug").hexdigest()
    fake_runner.makepyfile(
        test_fake="""
        import pytest

        @pytest.mark.app_path("app source", build_dir="../CI builds/debug")
        def test_debug(board):
            pass
        """
    )
    result = fake_runner.runpytest_subprocess(
        "-p", "no:cacheprovider", "-rA", "--junitxml", "report.xml"
    )
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(
        [
            "*Captured esp32sim link teardown*",
            f"build: {debug} (ESP-IDF for esp32); app_sha256 {digest}",
            "board esp32-devkitc, watching *",
        ]
    )
    (prop,) = ElementTree.parse(fake_runner.path / "report.xml").iter("property")
    assert json.loads(prop.get("value", ""))["build"] == {
        "directory": str(debug),
        "kind": "esp-idf",
        "chip": "esp32",
        "app_sha256": digest,
    }


def test_rom_is_the_one_make_setup_fetches() -> None:
    script = (ROOT / "scripts" / "fetch-rom-elf").read_text()
    assert f"\nRELEASE={esp32sim.ROM_RELEASE}\n" in script
    for name, digest in runtime.ROMS.values():
        assert f"\n{name} {digest}" in script or f'"{name} {digest}' in script


def test_runner_and_rom_paths_name_what_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ESP32TL_RUNNER", str(tmp_path / "runner"))
    monkeypatch.setenv("ESP32TL_ROM", str(tmp_path / "rom.elf"))
    with pytest.raises(BackendError, match=r"no runner at .*: run make setup"):
        esp32sim.runner_path()
    with pytest.raises(BackendError, match=r"no rom at .*: run make setup"):
        esp32sim.rom_path()
    (tmp_path / "runner").touch()
    (tmp_path / "rom.elf").touch()
    with pytest.raises(BackendError, match="cannot verify runner"):
        esp32sim.runner_path()
    (tmp_path / "runner").chmod(0o755)
    monkeypatch.setattr(runtime, "identity", lambda path: None)
    monkeypatch.setattr(runtime, "verify", lambda path, digest: None)
    assert esp32sim.runner_path() == tmp_path / "runner"
    assert esp32sim.rom_path() == tmp_path / "rom.elf"


# $FAKE_EXIT KILL: killed by SIGKILL, as by the OOM killer. $FAKE_RAN, when set, is a file the
# runner appends to when it starts.
FAKE_RUNNER = f"""#!/bin/sh
if [ "$1" = "--runtime-version" ]; then
    echo "{esp32tl.__version__} {runtime.SIM_REV}"
    exit 0
fi
[ -z "$FAKE_RAN" ] || echo started >> "$FAKE_RAN"
printf '%s' "$FAKE_OUTPUT"
[ "$FAKE_EXIT" != KILL ] || kill -KILL $$
exit "$FAKE_EXIT"
"""


@pytest.fixture
def fake_runner(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> pytest.Pytester:
    """A suite of one test, which powers the board on and expects `Hello world!`, on an app with
    a fake build, run by a fake runner that prints $FAKE_OUTPUT and exits with $FAKE_EXIT
    without connecting. The generated GNSS recording is in the suite's directory."""
    runner = pytester.path / "runner"
    runner.write_text(FAKE_RUNNER)
    runner.chmod(0o755)
    (pytester.path / "rom.elf").write_bytes(
        (ROOT / ".cache/esp-rom-elfs/20260528/esp32_rev300_rom.elf").read_bytes()
    )
    monkeypatch.setenv("ESP32TL_RUNNER", str(runner))
    monkeypatch.setenv("ESP32TL_ROM", str(pytester.path / "rom.elf"))
    fake_build(pytester.path)
    shutil.copy(ROOT / "recordings" / "gnss-generated-1.jsonl", pytester.path / "gnss.jsonl")
    pytester.makepyfile(
        test_fake="""
        def test_hello(board, console):
            board.power_on()
            console.expect("Hello world!")
        """
    )
    return pytester


def test_a_wait_fails_at_once_when_the_runner_has_exited(
    fake_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_OUTPUT", "Goodbye\n")
    monkeypatch.setenv("FAKE_EXIT", "0")
    # "At once": the runner's exit ends the wait, which no timeout of the board's clock can, since
    # that clock never moves. A wait that missed the exit would hang until the plugin's
    # DEFAULT_TIMEOUT, 600 s; the run gets a fifth of that.
    result = fake_runner.runpytest_subprocess("-p", "no:cacheprovider", timeout=120)
    result.assert_outcomes(failed=1)
    # The exit ended the wait, and the runner never took a turn: the board's clock is still at 0.
    result.stdout.fnmatch_lines(
        [
            "E *RunEnded: the run ended before its first turn while the test waited for"
            " 'Hello world!' on the console: the runner exited with code 0; its last output:",
            "E *Goodbye",
        ]
    )


def test_the_board_s_power_and_reset_after_the_run_ended_raise_run_ended_and_log_nothing(
    fake_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_EXIT", "0")
    fake_runner.makepyfile(
        test_fake="""
        import pytest
        from esp32tl.interfaces import RunEnded

        def test_after_the_end(board, console):
            board.power_on()
            with pytest.raises(RunEnded):
                console.expect("Hello world!")
            for step in (board.reset, board.power_off):
                with pytest.raises(RunEnded, match=r"before board\\.(reset|power_off)\\(\\)"):
                    step()
            assert board.powered
            assert "board.power_off()" not in board.report(run=True)
            assert "board.reset()" not in board.report(run=True)
        """
    )
    result = fake_runner.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=1)


def test_a_runner_that_fails_to_start_is_reported_once(
    fake_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_OUTPUT", "esp32tl-runner: rom.elf: not an ELF file\n")
    monkeypatch.setenv("FAKE_EXIT", "2")
    result = fake_runner.runpytest_subprocess("-p", "no:cacheprovider")
    # The RunEnded names the exit code, so the teardown does not report it again.
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        [
            "E *RunEnded: * the runner exited with code 2; its last output:",
            "E *esp32tl-runner: rom.elf: not an ELF file",
        ]
    )


def test_the_board_runs_the_profile_the_test_chose_and_starts_no_runner_unpowered(
    fake_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_EXIT", "0")
    monkeypatch.setenv("FAKE_RAN", str(fake_runner.path / "ran"))
    fake_runner.makepyfile(
        test_profiles="""
        import pytest

        def test_default(board):
            assert board.profile.name == "esp32-devkitc"

        @pytest.mark.board_profile("lilygo-t-a7670g-r2")
        def test_chosen(board):
            assert board.profile.uart["modem"].baud == 115200
        """
    )
    result = fake_runner.runpytest_subprocess("-p", "no:cacheprovider", "test_profiles.py")
    # Neither set anything up for a run, so neither needs one.
    result.assert_outcomes(passed=2)
    assert not (fake_runner.path / "ran").exists()


def test_the_runner_starts_at_power_on_on_the_test_s_clock(
    fake_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_EXIT", "0")
    (fake_runner.path / "runner").write_text(
        FAKE_RUNNER.replace('echo started >> "$FAKE_RAN"', 'echo "$@" >> "$FAKE_RAN"')
    )
    monkeypatch.setenv("FAKE_RAN", str(fake_runner.path / "ran"))
    fake_runner.makepyfile(
        test_fake="""
        import pexpect

        def test_power_on(board, console):
            board.power_on()
            assert board.powered
            console.expect(pexpect.EOF)
        """
    )
    result = fake_runner.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=1)
    (line,) = (fake_runner.path / "ran").read_text().splitlines()
    assert " --max-seconds 86400 --console both --peer-timeout 0 --board socket:" in line


@pytest.mark.parametrize(("exit", "code"), [("1", "1"), ("KILL", "-9")])
def test_a_runner_that_exits_with_an_error_fails_the_test(
    fake_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, exit: str, code: str
) -> None:
    monkeypatch.setenv("FAKE_EXIT", exit)
    # Waits for the runner's end, so that it has exited before the teardown.
    fake_runner.makepyfile(
        test_fake="""
        import pexpect

        def test_end(board, console):
            board.power_on()
            console.expect(pexpect.EOF)
        """
    )
    result = fake_runner.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(
        [f"*esp32sim: the runner exited with code {code}; its output is in *"]
    )


def test_a_failure_of_another_kind_does_not_hide_the_runner_s_exit(
    fake_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_EXIT", "1")
    fake_runner.makepyfile(
        test_fake="""
        import pexpect

        def test_end(board, console):
            board.power_on()
            console.expect(pexpect.EOF)
            raise pexpect.EOF("a host tool's end")
        """
    )
    result = fake_runner.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(failed=1, errors=1)
    result.stdout.fnmatch_lines(["*esp32sim: the runner exited with code 1; its output is in *"])


def test_the_board_s_clock_and_sources_go_in_order(
    fake_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_EXIT", "0")
    fake_runner.makepyfile(
        test_fake="""
        from esp32tl.units import seconds

        def test_wait_while_off(board):
            board.wait(seconds(1))

        def test_expect_while_off(board, console):
            console.expect("x")

        def test_now_while_off(board):
            board.now

        def test_power_on_twice(board):
            board.power_on()
            board.power_on()

        def test_replay_after_power_on(board, gnss):
            board.power_on()
            gnss.replay("gnss.jsonl")

        def test_two_replays(gnss):
            gnss.replay("gnss.jsonl")
            gnss.replay("gnss.jsonl")

        def test_tap_after_power_on(board, gnss):
            board.power_on()
            gnss.tap("tap.jsonl")

        def test_two_taps(gnss):
            gnss.tap("tap.jsonl")
            gnss.tap("tap.jsonl")

        def test_tap_into_no_directory(gnss):
            gnss.tap("none/tap.jsonl")

        def test_model_after_power_on(board, gnss):
            board.power_on()
            gnss.lose_fix()

        def test_model_after_a_replay(gnss):
            gnss.replay("gnss.jsonl")
            gnss.go_silent()

        def test_replay_after_a_model(gnss):
            gnss.go_silent()
            gnss.replay("gnss.jsonl")
        """
    )
    result = fake_runner.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(failed=12)
    result.stdout.fnmatch_lines_random(
        [
            "E *esp32tl.interfaces.BoardOff: the board is off; call board.power_on() first",
            "E *esp32tl.interfaces.BoardOff: the board is on already: call board.power_off() first",
            "E *esp32tl.interfaces.SourceError: uart.gnss: the board is on already: give an"
            " interface its source before board.power_on()",
            "E *esp32tl.interfaces.SourceError: uart.gnss has its source already: one per test",
            "E *esp32tl.interfaces.SourceError: uart.gnss: the board is on already: tap a route"
            " before board.power_on()",
            "E *esp32tl.interfaces.SourceError: uart.gnss is tapped already: one tap per test",
            "E *FileNotFoundError: uart.gnss: cannot tap into none/tap.jsonl: */none is not a"
            " directory",
            "E *esp32tl.interfaces.SourceError: uart.gnss replays a recording: it has no receiver"
            " to describe; one source per test",
        ]
    )
    # The replay and the model after power-on.
    late = re.findall(
        r"^E +.*SourceError: uart.gnss: the board is on already: give", result.stdout.str(), re.M
    )
    assert len(late) == 2
    # The second replay and the replay after a model.
    second = re.findall(r"^E +.*SourceError: uart.gnss has its source", result.stdout.str(), re.M)
    assert len(second) == 2
    # The wait, the expect and board.now.
    off = re.findall(
        r"^E +esp32tl\.interfaces\.BoardOff: the board is off;", result.stdout.str(), re.M
    )
    assert len(off) == 3


# esp32sim with a model source only on its UARTs, and a backend that takes replays.
NO_REPLAY = """
[esp32sim]
uart = {{ sources = ["model"] }}
{other}
"""


@pytest.mark.parametrize(
    ("other", "outcome", "lines"),
    [
        (
            '[serial]\nuart = { sources = ["replay"], tap = true }',
            {"skipped": 2},
            # At the test, not at the line of esp32tl's that skipped it.
            [
                "SKIPPED [[]1[]] test_fake.py:1: esp32sim: uart.gnss takes no replay source on"
                " this backend, only model",
                "SKIPPED [[]1[]] test_fake.py:5: esp32sim: uart.gnss cannot be tapped on this"
                " backend",
            ],
        ),
        # A source or a tap no backend gives is wrong, not a skip everywhere.
        (
            "",
            {"failed": 2},
            [
                "E *esp32tl.interfaces.SourceError: no backend takes a 'replay' source on"
                " uart.gnss; the sources there are model",
                "E *esp32tl.interfaces.SourceError: no backend can tap uart.gnss",
            ],
        ),
    ],
)
def test_a_source_or_a_tap_the_backend_cannot_give_skips_at_the_call(
    fake_runner: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    other: str,
    outcome: dict[str, int],
    lines: list[str],
) -> None:
    monkeypatch.setenv("FAKE_EXIT", "0")
    (fake_runner.path / "capabilities.toml").write_text(NO_REPLAY.format(other=other))
    fake_runner.makeconftest(
        """
        from pathlib import Path

        from esp32tl.boards import capabilities

        DECLARATION = Path(__file__).parent / "capabilities.toml"
        capabilities.declared = lambda: capabilities.load(DECLARATION)
        """
    )
    fake_runner.makepyfile(
        test_fake="""
        def test_replay(board, gnss):
            gnss.replay("gnss.jsonl")
            board.power_on()

        def test_tap(board, gnss):
            gnss.tap("tap.jsonl")
            board.power_on()
        """
    )
    result = fake_runner.runpytest_subprocess("-p", "no:cacheprovider", "-rA")
    result.assert_outcomes(**outcome)
    result.stdout.fnmatch_lines_random(lines)


def test_a_model_the_backend_cannot_give_skips_at_the_call(
    fake_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_EXIT", "0")
    (fake_runner.path / "capabilities.toml").write_text(
        '[esp32sim]\nuart = { sources = ["replay"] }\n[serial]\nuart = { sources = ["model"] }\n'
    )
    fake_runner.makeconftest(
        """
        from pathlib import Path

        from esp32tl.boards import capabilities

        DECLARATION = Path(__file__).parent / "capabilities.toml"
        capabilities.declared = lambda: capabilities.load(DECLARATION)
        """
    )
    fake_runner.makepyfile(
        test_fake="""
        from esp32tl.units import Position

        def test_model(board, gnss):
            gnss.fix(at=Position(52.2, 21.0))
            board.power_on()
        """
    )
    result = fake_runner.runpytest_subprocess("-p", "no:cacheprovider", "-rA")
    result.assert_outcomes(skipped=1)
    result.stdout.fnmatch_lines(
        [
            "SKIPPED [[]1[]] test_fake.py:3: esp32sim: uart.gnss takes no model source on this"
            " backend, only replay"
        ]
    )


def test_a_test_that_sets_up_a_source_and_never_powers_on_fails_at_teardown(
    fake_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_EXIT", "0")
    monkeypatch.setenv("FAKE_RAN", str(fake_runner.path / "ran"))
    fake_runner.makepyfile(
        test_fake="""
        import pytest

        @pytest.fixture
        def replayed(gnss):
            gnss.replay("gnss.jsonl")

        def test_never_powered(replayed):
            pass

        def test_failed_first(replayed):
            raise AssertionError("the test's own failure")

        def test_skipped(replayed):
            pytest.skip("not on this firmware")

        @pytest.mark.xfail(reason="known")
        def test_xfailed(replayed):
            raise AssertionError("expected")

        @pytest.fixture
        def broken():
            raise RuntimeError("a fixture of the test's own")

        def test_broken_setup(replayed, broken):
            pass

        def test_modelled(gnss):
            gnss.lose_fix()
        """
    )
    result = fake_runner.runpytest_subprocess(
        "-p", "no:cacheprovider", "-rA", "--junitxml", "report.xml"
    )
    # Only the test that passed is reported: the failed, skipped, xfailed and broken ones not a
    # second time, each with its one outcome.
    result.assert_outcomes(passed=2, failed=1, skipped=1, xfailed=1, errors=3)
    result.stdout.fnmatch_lines_random(
        [
            "ERROR test_fake.py::test_never_powered[[]esp32sim[]] - Failed: esp32sim*",
            "ERROR test_fake.py::test_broken_setup[[]esp32sim[]] - RuntimeError*",
            "ERROR test_fake.py::test_modelled[[]esp32sim[]] - Failed: esp32sim*",
        ]
    )
    result.stdout.fnmatch_lines_random(
        [
            "*esp32sim: the test set up the replay of uart.gnss and never called"
            " board.power_on(): it ran no firmware",
            "*esp32sim: the test set up the model of uart.gnss and never called"
            " board.power_on(): it ran no firmware",
        ]
    )
    # No runner ran, and every link report says so.
    assert not (fake_runner.path / "ran").exists()
    stats = [
        json.loads(prop.get("value", ""))["stats"]
        for prop in ElementTree.parse(fake_runner.path / "report.xml").iter("property")
        if prop.get("name") == "esp32sim_link"
    ]
    assert stats == [None] * 6


def test_the_lines_fixture_needs_a_profile_with_lines_and_a_drive_needs_power_on(
    fake_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_EXIT", "0")
    monkeypatch.setenv("FAKE_RAN", str(fake_runner.path / "ran"))
    fake_runner.makepyfile(
        test_fake="""
        import pytest

        def test_no_lines(lines):
            pass

        @pytest.mark.board_profile("lilygo-t-a7670g-r2")
        def test_read_only(board, lines):
            assert lines.level("modem.pwrkey") is None
            assert lines.events() == []

        @pytest.mark.board_profile("lilygo-t-a7670g-r2")
        def test_driven_never_powered(board, lines):
            lines.drive("modem.ri", 1)
            lines.drive(4, 0)
        """
    )
    result = fake_runner.runpytest_subprocess("-p", "no:cacheprovider", "-rA")
    result.assert_outcomes(passed=2, errors=2)
    result.stdout.fnmatch_lines_random(
        [
            "*esp32sim: the board profile esp32-devkitc has no lines;"
            " its interfaces are console, uart.gnss, sd_card, i2c.main, wifi, bluetooth, display",
            "*esp32sim: the test set up the level of modem.ri and the level of modem.pwrkey and"
            " never called board.power_on(): it ran no firmware",
        ]
    )
    assert not (fake_runner.path / "ran").exists()


def test_a_test_that_taps_a_route_and_never_powers_on_fails_at_teardown(
    fake_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_EXIT", "0")
    fake_runner.makepyfile(test_fake="def test_tapped(gnss):\n    gnss.tap('tap.jsonl')\n")
    result = fake_runner.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(
        [
            "*esp32sim: the test set up the tap of uart.gnss and never called board.power_on():"
            " it ran no firmware",
        ]
    )
    # Nothing ran, so nothing is written.
    assert not (fake_runner.path / "tap.jsonl").exists()


def test_a_test_that_uses_board_gets_a_wall_time_timeout_unless_one_is_set(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytester.makeconftest(SHOW_PARAMS)
    pytester.makepyfile(
        test_timeouts="""
        import os

        import pytest

        def timeout(request):
            marker = request.node.get_closest_marker("timeout")
            return marker.args if marker else None

        def test_board(board, request):
            expected = os.environ["EXPECTED"]
            assert timeout(request) == ((int(expected),) if expected else None)

        @pytest.mark.timeout(3)
        def test_own(board, request):
            assert timeout(request) == (3,)

        def test_without_board(request):
            assert timeout(request) is None
        """
    )
    monkeypatch.setenv("EXPECTED", "600")
    pytester.runpytest_subprocess("-p", "no:cacheprovider").assert_outcomes(passed=3)
    # Set for the session: the user's choice, 0 included.
    monkeypatch.setenv("EXPECTED", "")
    for options in (("--timeout", "5"), ("-o", "timeout=0"), ("-p", "no:timeout")):
        result = pytester.runpytest_subprocess("-p", "no:cacheprovider", *options)
        result.assert_outcomes(passed=3)
    monkeypatch.setenv("PYTEST_TIMEOUT", "0")
    pytester.runpytest_subprocess("-p", "no:cacheprovider").assert_outcomes(passed=3)


def test_the_eof_tail_is_the_runner_s_last_whole_lines_without_colour(tmp_path: Path) -> None:
    log = tmp_path / "runner.log"
    log.write_bytes(b"".join(b"\x1b[0;32mline %d\x1b[0m\n" % i for i in range(200)))
    lines = esp32sim.last_output(log).splitlines()
    # 2 KiB of output, from the first line that begins in it
    assert lines[-1] == "line 199"
    assert all(re.fullmatch(r"line \d+", line) for line in lines)
    assert len("\n".join(lines)) < esp32sim.LAST_OUTPUT_BYTES


# ESP-IDF ends its lines with \r\n by default.
@pytest.mark.parametrize("ending", [b"", b"\n", b"\r\n"])
def test_the_eof_tail_keeps_a_long_last_line(tmp_path: Path, ending: bytes) -> None:
    log = tmp_path / "runner.log"
    log.write_bytes(b"x\n" + b"y" * 3000 + ending)
    tail = esp32sim.last_output(log)
    assert tail.strip().strip("y") == "" and len(tail) > 1000
    assert esp32sim.last_output(tmp_path / "none.log").startswith("(the log ")


def test_ended_while_waiting_stops_at_a_cycle() -> None:
    first, second = ValueError("first"), ValueError("second")
    first.__cause__, second.__cause__ = second, first
    assert not esp32sim.ended_while_waiting(first)
    second.__cause__ = RunEnded("end")
    assert esp32sim.ended_while_waiting(first)


@pytest.mark.parametrize("prefix", ["", "console without newline: "])
def test_radio_diagnostics_survive_a_stopped_log_forwarder(
    fake_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, prefix: str
) -> None:
    monkeypatch.setenv("FAKE_EXIT", "0")
    monkeypatch.setenv(
        "FAKE_OUTPUT",
        prefix
        + "[emu] wifi: ready\n[emu] wifi-sta: 'sieć' wrong passphrase?\n"
        + "x" * 5000
        + "\n",
    )
    fake_runner.makeconftest("""
        import pytest
        from esp32tl.backends.esp32sim import RunnerPopen

        @pytest.fixture(autouse=True)
        def no_forwarding(monkeypatch):
            monkeypatch.setattr(RunnerPopen, "REDIRECT_CLS", None)
    """)
    fake_runner.makepyfile(
        test_fake="""
        import pexpect

        def test_end(board, console):
            board.power_on()
            console.expect(pexpect.EOF)
    """
    )
    result = fake_runner.runpytest_subprocess("-p", "no:cacheprovider", "-rA")
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(
        [
            "*Captured esp32sim link teardown*",
            "[[]emu] wifi: ready",
            "[[]emu] wifi-sta: 'sieć' wrong passphrase?",
        ]
    )


def test_a_runner_that_cannot_start_leaves_no_log_open(tmp_path: Path) -> None:
    # Executable, but not a program: exec fails with ENOEXEC.
    runner = tmp_path / "runner"
    runner.write_text("not a program\n")
    runner.chmod(0o755)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(OSError, match="Exec format error"):
            esp32sim.RunnerPopen(
                cast(MessageQueue, None), [str(runner)], Meta(str(tmp_path), {}, {})
            )
        gc.collect()
    assert [w for w in caught if issubclass(w.category, ResourceWarning)] == []


def test_the_log_forwarder_puts_what_the_runner_adds_and_the_rest_on_sigterm(
    tmp_path: Path,
) -> None:
    """`LogForwarder` sleeps when the runner's log has nothing new, so a line written later still
    arrives, and one written just before `SIGTERM` is put before it ends."""
    from multiprocessing import get_context

    log = tmp_path / "popen.log"
    log.write_bytes(b"esp32tl-runner: first\n")
    queue = get_context("spawn").Queue()
    forwarder = log_forwarder.LogForwarder(cast(MessageQueue, queue), str(log))
    assert esp32sim.RunnerPopen.REDIRECT_CLS is log_forwarder.LogForwarder
    forwarder.start()
    try:
        assert queue.get(timeout=30) == b"esp32tl-runner: first\n"
        time.sleep(5 * log_forwarder.LOG_POLL_SECONDS)
        with log.open("ab") as out:
            out.write(b"second\n")
        assert queue.get(timeout=5) == b"second\n"
        with log.open("ab") as out:
            out.write(b"last\n")
        forwarder.terminate()
        forwarder.join(timeout=5)
        assert forwarder.exitcode == 0
        assert queue.get(timeout=5) == b"last\n"
    finally:
        if forwarder.is_alive():
            forwarder.kill()
        queue.close()


def test_the_log_forwarder_s_module_loads_no_more_of_the_package() -> None:
    """A process imports the module of its target as it starts, at every power-on, so that module,
    and the two `__init__.py` before it, import nothing else of the package."""
    code = "import json, sys, esp32tl.backends.log_forwarder; print(json.dumps(list(sys.modules)))"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    modules = set(json.loads(result.stdout))
    assert {name for name in modules if name.startswith("esp32tl")} == {
        "esp32tl",
        "esp32tl.backends",
        "esp32tl.backends.log_forwarder",
    }
    assert not modules & {"bumble", "cryptography", "importlib.metadata", "pytest_embedded"}


def test_the_log_forwarder_s_process_loads_no_more_of_the_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same of the process itself, started as `RunnerPopen` starts it, with whatever `spawn`
    loads for it: a queue of the test's notes what the process has loaded by its first line."""
    (tmp_path / "loaded_modules.py").write_text(
        "import json, os, sys\n"
        "class Queue:\n"
        "    def put(self, data):\n"
        "        with open('modules.part', 'w') as out:\n"
        "            json.dump(list(sys.modules), out)\n"
        "        os.rename('modules.part', 'modules.json')\n"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(tmp_path)
    queue = importlib.import_module("loaded_modules").Queue()
    log = tmp_path / "popen.log"
    log.write_bytes(b"a line\n")
    forwarder = log_forwarder.LogForwarder(queue, str(log))
    forwarder.start()
    try:
        assert forwarder.ready.wait(30)
        forwarder.terminate()
        forwarder.join(timeout=5)
        assert forwarder.exitcode == 0
    finally:
        if forwarder.is_alive():
            forwarder.kill()
        sys.modules.pop("loaded_modules", None)
    modules = set(json.loads((tmp_path / "modules.json").read_text()))
    assert {name for name in modules if name.startswith("esp32tl")} == {
        "esp32tl",
        "esp32tl.backends",
        "esp32tl.backends.log_forwarder",
    }
    assert not modules & {"bumble", "cryptography"}


def test_the_log_forwarder_waits_on_an_empty_read_and_reads_once_more_on_sigterm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_forward_log` in this process: it puts every non-empty read in order, never an empty one,
    sleeps only after a read that found nothing, and after `SIGTERM` reads the rest once and
    returns. The sleep is where the test writes to the log, and where it sends the signal."""
    from types import SimpleNamespace

    log = tmp_path / "popen.log"
    log.write_bytes(b"first\n")
    put: list[bytes] = []
    waits: list[float] = []

    class Queue:
        def put(self, data: bytes) -> None:
            put.append(data)

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        with log.open("ab") as out:
            out.write(b"second\n" if len(waits) == 1 else b"last\n")
        if len(waits) == 2:
            os.kill(os.getpid(), signal.SIGTERM)

    previous = signal.getsignal(signal.SIGTERM)
    monkeypatch.setattr(log_forwarder, "time", SimpleNamespace(sleep=sleep))
    try:
        log_forwarder._forward_log(cast(MessageQueue, Queue()), str(log))
    finally:
        signal.signal(signal.SIGTERM, previous)
    assert put == [b"first\n", b"second\n", b"last\n"]
    assert waits == [log_forwarder.LOG_POLL_SECONDS, log_forwarder.LOG_POLL_SECONDS]


def test_closing_the_runner_popen_waits_until_its_last_lines_are_on_the_queue(
    tmp_path: Path,
) -> None:
    """`RunnerPopen.close` waits for the forwarder to be ready, sends it `SIGTERM` and waits for it
    to end: what the runner wrote and a line added to the log after it exited, as the backend's own
    `esp32tl: the runner exited with code N` is, are on the queue when `close` returns, even when
    `close` comes while the forwarder is still starting."""
    from multiprocessing import get_context
    from queue import Empty

    queue = get_context("spawn").Queue()
    popen = esp32sim.RunnerPopen(
        cast(MessageQueue, queue),
        [sys.executable, "-c", "print('ready')"],
        Meta(str(tmp_path), {}, {}),
    )
    try:
        assert popen.wait(timeout=30) == 0
        # no wait for the forwarder: it usually takes longer to start than this process to exit
        assert popen._p is not None
        with open(popen._logfile, "ab") as log:
            log.write(b"esp32tl: the runner exited with code 0\n")
        popen.close()
        put = b""
        with contextlib.suppress(Empty):
            while True:
                put += queue.get(timeout=0.1)
        assert put == b"ready\nesp32tl: the runner exited with code 0\n"
        assert popen._p.exitcode == 0
    finally:
        if popen.stdin is not None:
            popen.stdin.close()
        if popen._p is not None and popen._p.is_alive():
            popen._p.kill()
        queue.close()


def copy_build(build: Path, to: Path) -> None:
    """What the runner and `IdfApp` read from `build`: what CI's firmware tarball carries."""
    flasher_args = json.loads((build / "flasher_args.json").read_text())
    description = json.loads((build / "project_description.json").read_text())
    names = ["flasher_args.json", "config/sdkconfig.json", description["app_elf"]]
    for name in [*names, *flasher_args["flash_files"].values()]:
        (to / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(build / name, to / name)


def replace_in_app_image(path: Path, old: bytes, new: bytes) -> None:
    """Replaces `old` with `new`, of the same length, in an app image with an appended SHA-256,
    and makes its checksum and SHA-256 again, so that the bootloader still boots it.

    The checksum is the XOR of every segment byte, so the change XORs into the stored one. esptool
    checks the result: its own `save()` lays the segments out again rather than keeping them.
    """
    data = bytearray(path.read_bytes())
    assert data.count(old) == 1, f"{old!r} is in {path} {data.count(old)} times"
    at = data.index(old)
    data[at : at + len(old)] = new
    # [... segments, padding, checksum byte][SHA-256 of all that]
    for byte in old + new:
        data[-33] ^= byte
    data[-32:] = hashlib.sha256(data[:-32]).digest()
    path.write_bytes(data)
    image = LoadFirmwareImage("esp32", str(path))
    assert image.append_digest
    assert image.checksum == image.calculate_checksum()
    assert image.stored_digest == image.calc_digest


def test_hello_world_fails_on_an_image_that_prints_something_else(
    pytester: pytest.Pytester,
) -> None:
    if not (HELLO_WORLD_BUILD / "esp32tl-built").is_file():
        pytest.fail(
            f"{HELLO_WORLD_BUILD} holds no finished build: run make firmware", pytrace=False
        )
    build = pytester.path / "firmware" / "hello_world" / "build"
    copy_build(HELLO_WORLD_BUILD, build)
    app = json.loads((build / "flasher_args.json").read_text())["app"]["file"]
    replace_in_app_image(build / app, b"Hello world!", b"Hello WORLD!")
    (pytester.path / "tests").mkdir()
    shutil.copy(ROOT / "tests" / "test_hello_world.py", pytester.path / "tests")
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "tests")
    result.assert_outcomes(failed=1)
    # The image ran, and printed what it was changed to print.
    result.stdout.fnmatch_lines(["*Hello WORLD!*"])


def test_two_builds_of_one_app_run_the_selected_firmware(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not (HELLO_WORLD_BUILD / "esp32tl-built").is_file():
        pytest.fail(
            f"{HELLO_WORLD_BUILD} holds no finished build: run make firmware", pytrace=False
        )
    app = pytester.path / "app source"
    copy_build(HELLO_WORLD_BUILD, app / "build")
    debug = pytester.path / "CI builds" / "debug"
    release = pytester.path / "CI builds" / "release"
    for build in (debug, release):
        copy_build(HELLO_WORLD_BUILD, build)
    image = json.loads((debug / "flasher_args.json").read_text())["app"]["file"]
    replace_in_app_image(debug / image, b"Hello world!", b"Hello DEBUG!")
    replace_in_app_image(release / image, b"Hello world!", b"Hello FINAL!")
    suite = pytester.path / "suite"
    suite.mkdir()
    (suite / "test_builds.py").write_text(f"""
import pytest
from pathlib import Path

@pytest.mark.app_path("../app source", build_dir="../CI builds/debug")
def test_debug(board, console):
    console.tap("debug.jsonl")
    board.power_on()
    console.expect("Hello DEBUG!")

@pytest.mark.app_path(Path({str(app)!r}), build_dir=Path({str(release)!r}))
def test_release(board, console):
    console.tap("release.jsonl")
    board.power_on()
    console.expect("Hello FINAL!")
""")
    cwd = pytester.path / "other cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    pytester.runpytest_subprocess(str(suite), "-q").assert_outcomes(passed=2)
    for build in (debug, release):
        tapped = recording.read(suite / f"{build.name}.jsonl")
        assert tapped.header.app_sha256 == hashlib.sha256((build / image).read_bytes()).hexdigest()
    assert b"Hello world!" in (app / "build" / image).read_bytes()


# A runner that speaks the link protocol, as the backend sees one, without an emulator: it
# connects once, shakes hands, takes turn 0, prints the console line, as the console message and on
# stdout, sends a warning and takes the next turn at the harness's quiet_until, and so on until the
# harness's stop or SIGTERM, on which it ends the run with its stats and exits 0, as protocol §9 has
# it. It drops the inputs the harness sends in its turns. $FAKE_LINK changes that: `tx` also has
# the firmware transmit a PMTK command on the GNSS route's TX pin after the console line; the
# others make it misbehave: `version` sends a hello of version 99, and exits 3 once it has
# the harness's answer; `late` sends an event out of sequence after the console line; `deaf`
# ignores the harness and SIGTERM after that line; `stall` takes no turn after it until SIGTERM;
# `linger` leaves a child holding the link open for 300 s after it exits, and writes the child's pid
# to `linger.pid` beside the runner; `slow` loads for half a second before it connects, and dies of
# SIGTERM until then, as the real runner does; `gone` exits 4 in turn 0 without reading it, as the
# real runner does when the harness is gone; `bt_failed` prints esp32sim's `[ble]` line for a
# controller task it could not create after the console line, and ends the run for it with exit
# code 6, as the real runner does under --bt; `mute` ends the run without its stats and exits 0, as
# the real runner does when they cannot be written. $FAKE_WATCH is the pins the harness's hello must
# watch, comma-separated: the default profile's console RX and GNSS route's.
# $FAKE_PSRAM is the --psram-mb the runner must be given: the default profile's 0.
# $FAKE_INSTRUCTIONS is the guest instructions its stats carry: 0 by default.
# $FAKE_SD is the --sd-spi and --sd-rw it must be given, one per line:
# by default the default profile's empty slot, its --sd-spi alone. $FAKE_STALL is 1 where it must
# be given --sd-stall.
LINK_RUNNER = """#!{python}
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from esp32tl.link import protocol as p
from esp32tl import __version__, runtime
if sys.argv[1:] == ["--runtime-version"]:
    print(__version__, runtime.SIM_REV)
    sys.exit(0)

if os.environ.get("FAKE_LINK") == "slow":
    time.sleep(0.5)
signal.pthread_sigmask(signal.SIG_BLOCK, {{signal.SIGTERM}})
args = sys.argv[1:]
assert args[args.index("--psram-mb") + 1] == os.environ.get("FAKE_PSRAM", "0"), args
sd = [args[args.index(flag) + 1] for flag in ("--sd-spi", "--sd-rw") if flag in args]
assert "\\n".join(sd) == os.environ.get("FAKE_SD", "sclk=14,mosi=15,miso=2,cs=13"), args
assert ("--sd-stall" in args) == (os.environ.get("FAKE_STALL") == "1"), args
board = args[args.index("--board") + 1]
conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
conn.connect(board.removeprefix("socket:"))
lines = conn.makefile("rb")
mode = os.environ.get("FAKE_LINK", "")
# The guest instructions the stats carry.
instructions = int(os.environ.get("FAKE_INSTRUCTIONS", "0"))
# The time of the last message sent, which the stats carry.
now = 0


def send(*messages):
    global now
    now = max([now, *(getattr(message, "t", 0) for message in messages)])
    conn.sendall(b"".join(p.encode(message) for message in messages))


def end(how, code, detail=None):
    if mode != "mute":
        send(p.Stats(now, how, 0, 1, (), 72, 0, 0, 0, instructions, detail=detail))
    if mode == "linger":
        os.set_inheritable(conn.fileno(), True)
        child = subprocess.Popen(["sleep", "300"], close_fds=False)
        Path(sys.argv[0]).with_name("linger.pid").write_text(str(child.pid))
    conn.close()
    print(f"esp32tl-runner: the run ended: {{how}}", file=sys.stderr)
    sys.exit(code)


def turn():
    message = None
    while not isinstance(message, p.Wait):
        message = p.decode_harness(lines.readline())
        if message == p.Stop():
            end("stop", 0)
    assert message.quiet_until is not None, message
    return message.quiet_until


send(p.RunnerHello(99 if mode == "version" else 2, "esp32", "emulated-fifo-write", "0" * 40))
hello = p.decode_harness(lines.readline())
board_profile = os.environ.get("FAKE_BOARD", "esp32-devkitc")
watch = tuple(int(pin) for pin in os.environ.get("FAKE_WATCH", "3,4,5").split(",") if pin)
assert (hello.board, hello.chip, hello.watch) == (board_profile, "esp32", watch), hello
if mode == "version":
    end("protocol_error", 3, detail="version 2 from the peer, the runner speaks 99")
send(p.Sync(0))
if mode == "gone":
    print("esp32tl-runner: the peer is gone", file=sys.stderr)
    conn.close()
    sys.exit(4)
t = turn()
print("Hello world!", flush=True)
send(p.Console(1000, b"Hello world!\\r\\n"))
send(p.Warn(1000, "unrouted_rx", "uart_rx on GPIO 5: 72 bytes dropped", pin=5, nbytes=72))
if mode == "late":
    send(p.Reset(5, 2000, 12, 0))
if mode == "bt_failed":
    print("[ble] controller task creation failed: 0x3ffea240", file=sys.stderr, flush=True)
    end("bt_controller_failed", 6, detail="controller task creation failed: 0x3ffea240")
if mode == "tx":
    send(p.UartTx(1, 1000, 1, (4,), 9600, b"$PMTK314,0*28\\r\\n"))
if mode == "stall":
    signal.sigwait({{signal.SIGTERM}})
    end("signal", 0)
send(p.Sync(t))
if mode == "deaf":
    time.sleep(60)
while True:
    send(p.Sync(turn()))
"""


@pytest.fixture
def link_runner(fake_runner: pytest.Pytester) -> pytest.Pytester:
    """`fake_runner`'s suite, run by `LINK_RUNNER`."""
    runner = fake_runner.path / "runner"
    runner.write_text(LINK_RUNNER.format(python=sys.executable))
    return fake_runner


@pytest.mark.parametrize("failure", ["open", "read"])
def test_unreadable_radio_log_still_closes_process_and_writes_taps(
    link_runner: pytest.Pytester, failure: str
) -> None:
    link_runner.makepyfile(
        test_fake=f"""
        import builtins
        from contextlib import contextmanager
        from pathlib import Path
        import pytest
        from esp32tl.backends import esp32sim
        from esp32tl.units import seconds

        @pytest.fixture
        def cleanup_check():
            boards = []
            yield boards
            for board in boards:
                assert board.process._fw.closed
                assert board.process.stdin.closed
                assert board._radio_diagnostics == []
            assert Path("tap.jsonl").is_file()

        def test_end(cleanup_check, monkeypatch, board, gnss):
            cleanup_check.append(board)
            gnss.tap("tap.jsonl")
            board.power_on()
            board.wait(seconds(1))

            def broken_lines():
                yield "[emu] wifi: partial diagnostic\\n"
                raise OSError("injected read failure")

            @contextmanager
            def open_log(path, mode="r", **kwargs):
                if str(path) == board.process._logfile and mode == "r":
                    if {failure!r} == "open":
                        raise OSError("injected open failure")
                    yield broken_lines()
                else:
                    with builtins.open(path, mode, **kwargs) as stream:
                        yield stream

            monkeypatch.setattr(esp32sim, "open", open_log, raising=False)
    """
    )
    result = link_runner.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=1)
    assert recording.read(link_runner.path / "tap.jsonl").header.interface == "uart.gnss"


def test_the_backend_serves_the_link_and_ends_the_run_with_stop(
    link_runner: pytest.Pytester,
) -> None:
    result = link_runner.runpytest_subprocess(
        "-p", "no:cacheprovider", "-rA", "--junitxml", "report.xml"
    )
    result.assert_outcomes(passed=1)
    # The user property is JSON, for code to read.
    prop = ElementTree.parse(link_runner.path / "report.xml").find(
        ".//property[@name='esp32sim_link']"
    )
    assert prop is not None
    assert prop.get("name") == "esp32sim_link"
    data = json.loads(prop.get("value", ""))
    assert data["stats"]["end"] == "stop"
    assert data["warnings"][0]["bytes"] == 72
    # The warning and the stats are in the report: the run stopped at the turn the expect
    # matched at, the second.
    result.stdout.fnmatch_lines(
        [
            "*Captured esp32sim link teardown*",
            "board esp32-devkitc, watching GPIO 3, GPIO 4, GPIO 5",
            "runner: protocol version 2, esp32sim 0000*, clock emulated-fifo-write; 2 turns taken*",
            "warnings (1):",
            "  0.000001000 s  unrouted_rx: uart_rx on GPIO 5: 72 bytes dropped",
            "stats: the run ended at 0.100000000 s (stop); 1 turn, 0 resets",
            "  unrouted_rx_bytes 72, *",
        ]
    )


def test_the_guest_instructions_are_a_user_property_and_in_the_report(
    link_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_INSTRUCTIONS", "25000000000")
    result = link_runner.runpytest_subprocess(
        "-p", "no:cacheprovider", "-rA", "--junitxml", "report.xml"
    )
    result.assert_outcomes(passed=1)
    properties = {
        prop.get("name"): prop.get("value")
        for prop in ElementTree.parse(link_runner.path / "report.xml").iter("property")
    }
    assert properties["guest_instructions"] == "25000000000"
    assert json.loads(properties["esp32sim_link"] or "")["stats"]["instructions"] == 25_000_000_000
    result.stdout.fnmatch_lines(["  guest instructions 25_000_000_000"])
    # no budget, no line about one
    result.stdout.no_fnmatch_line("*instruction budget*")


# The budget of the suite's one test, in pytest's ini file, or none.
def budget_ini(pytester: pytest.Pytester, budget: str | None) -> None:
    lines = ["[pytest]"] + ([] if budget is None else [f"esp32tl_instruction_budget = {budget}"])
    pytester.makeini("\n".join(lines))


@pytest.mark.parametrize(
    ("ini", "marker", "outcome", "line"),
    [
        # within the project's budget, or at it
        ("2_000_000", None, "passed", "within the budget of 2_000_000 (esp32tl_instruction_budget"),
        ("1234567", None, "passed", "within the budget of 1_234_567"),
        # a marker raises the project's budget, or takes it off
        ("1_000_000", "2_000_000", "passed", "within the budget of 2_000_000 (instruction_budget"),
        ("1_000_000", "None", "passed", None),
        # a marker sets a budget the project has not, or lowers the project's
        (None, "1_000_000", "errors", "over the budget of 1_000_000 (instruction_budget"),
        ("5_000_000", "1_000_000", "errors", "over the budget of 1_000_000"),
        ("1_000_000", None, "errors", "over the budget of 1_000_000 (esp32tl_instruction_budget"),
    ],
)
def test_an_instruction_budget_fails_a_test_that_runs_more_at_its_teardown(
    link_runner: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    ini: str | None,
    marker: str | None,
    outcome: str,
    line: str | None,
) -> None:
    monkeypatch.setenv("FAKE_INSTRUCTIONS", "1234567")
    budget_ini(link_runner, ini)
    mark = "" if marker is None else f"@pytest.mark.instruction_budget({marker})\n"
    link_runner.makepyfile(
        test_fake=f"""
import pytest

{mark}def test_hello(board, console):
    board.power_on()
    console.expect("Hello world!")
"""
    )
    result = link_runner.runpytest_subprocess("-p", "no:cacheprovider", "-rA")
    if outcome == "passed":
        result.assert_outcomes(passed=1)
    else:
        # the body passed; the teardown fails it, naming the count, the budget and the way out
        result.assert_outcomes(passed=1, errors=1)
        result.stdout.fnmatch_lines(
            [
                "the test ran 1_234_567 guest instructions, over its instruction budget"
                " of 1_000_000 (*): make it cheaper, or raise the budget with"
                " @pytest.mark.instruction_budget(N) on the test, or esp32tl_instruction_budget"
                " for every test; @pytest.mark.instruction_budget(None) takes it off"
            ]
        )
        # a failed test's report shows the run, also when only the budget failed it
        result.stdout.fnmatch_lines(["the run on the board's clock, * entries:"])
    if line is None:
        result.stdout.no_fnmatch_line("*instruction budget:*")
    else:
        result.stdout.fnmatch_lines([f"instruction budget: 1_234_567 guest instructions, {line}*"])


def test_a_test_that_fails_and_runs_over_its_budget_reports_its_own_failure_first(
    link_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_INSTRUCTIONS", "1234567")
    budget_ini(link_runner, "1000")
    link_runner.makepyfile(
        test_fake="""
def test_hello(board, console):
    board.power_on()
    console.expect("Hello world!")
    assert False, "the test's own failure"
"""
    )
    result = link_runner.runpytest_subprocess(
        "-p", "no:cacheprovider", "-v", "--junitxml", "report.xml"
    )
    result.assert_outcomes(failed=1, errors=1)
    # the call's failure, then the teardown's, in the order the reports came
    result.stdout.fnmatch_lines(
        [
            "test_fake.py::test_hello[[]esp32sim[]] FAILED*",
            "test_fake.py::test_hello[[]esp32sim[]] ERROR*",
        ]
    )
    # pytest prints its ERRORS section before its FAILURES: both are there, each with its own
    result.stdout.fnmatch_lines(["E       AssertionError: the test's own failure"])
    result.stdout.fnmatch_lines(
        [
            "the test ran 1_234_567 guest instructions, over its instruction budget of"
            " 1_000 (esp32tl_instruction_budget = 1_000)*",
        ]
    )
    # in JUnit XML too, the failure first, then the error, whose message names the budget
    outcomes = [
        (child.tag, child.get("message", ""))
        for case in ElementTree.parse(link_runner.path / "report.xml").iter("testcase")
        for child in case
        if child.tag in ("failure", "error")
    ]
    assert [tag for tag, _ in outcomes] == ["failure", "error"], outcomes
    assert "over its instruction budget of 1_000" in outcomes[1][1]


@pytest.mark.parametrize("fixture", ["def broken(board):", "def broken():"])
def test_another_fixture_s_teardown_error_is_reported_instead_of_the_budget(
    link_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, fixture: str
) -> None:
    """One torn down before `board`, which it uses, and one torn down after it."""
    monkeypatch.setenv("FAKE_INSTRUCTIONS", "1234567")
    budget_ini(link_runner, "1000")
    link_runner.makepyfile(
        test_fake=f"""
import pytest

@pytest.fixture
{fixture}
    yield
    raise RuntimeError("the fixture's own error")

def test_hello(broken, board, console):
    board.power_on()
    console.expect("Hello world!")
"""
    )
    result = link_runner.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(["E*RuntimeError: the fixture's own error"])
    result.stdout.no_fnmatch_line("*the test ran 1_234_567 guest instructions, over*")
    # the section still says how the test stood
    result.stdout.fnmatch_lines(
        ["instruction budget: 1_234_567 guest instructions, over the budget of 1_000 (*"]
    )


@pytest.mark.parametrize(
    ("ini", "end", "outcomes"),
    [
        ("5_000_000", "", {"passed": 1, "errors": 1}),
        # without a budget there is nothing to check
        (None, "", {"passed": 1}),
        # the test's own failure says enough
        ("5_000_000", "assert False, 'its own failure'", {"failed": 1}),
    ],
)
def test_a_run_that_loses_its_stats_does_not_pass_its_budget_unchecked(
    link_runner: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    ini: str | None,
    end: str,
    outcomes: dict[str, int],
) -> None:
    monkeypatch.setenv("FAKE_LINK", "mute")
    budget_ini(link_runner, ini)
    link_runner.makepyfile(
        test_fake=f"""
def test_hello(board, console):
    board.power_on()
    console.expect("Hello world!")
    {end}
"""
    )
    result = link_runner.runpytest_subprocess("-p", "no:cacheprovider", "-rA")
    result.assert_outcomes(**outcomes)
    message = (
        "the run ended without the runner's stats, so the test's instruction budget of 5_000_000"
        " (esp32tl_instruction_budget = 5_000_000) cannot be checked"
    )
    if "errors" in outcomes:
        result.stdout.fnmatch_lines([message])
    else:
        result.stdout.no_fnmatch_line(message)


def test_a_board_never_powered_on_has_no_count_and_no_budget_to_fail(
    link_runner: pytest.Pytester,
) -> None:
    budget_ini(link_runner, "1")
    link_runner.makepyfile(
        test_fake="""
def test_off(board):
    pass
"""
    )
    result = link_runner.runpytest_subprocess(
        "-p", "no:cacheprovider", "-rA", "--junitxml", "report.xml"
    )
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(
        [
            "instruction budget: 1 (esp32tl_instruction_budget = 1), not checked: the run has no"
            " count of guest instructions"
        ]
    )
    names = [
        prop.get("name")
        for prop in ElementTree.parse(link_runner.path / "report.xml").iter("property")
    ]
    assert "guest_instructions" not in names


@pytest.mark.parametrize(
    ("ini", "marker", "error"),
    [
        (
            "lots",
            None,
            "esp32tl_instruction_budget must be a whole number of guest instructions above 0,"
            " such as 5_000_000_000, not 'lots'",
        ),
        ("0", None, "*not '0'"),
        (
            None,
            "0",
            "test_fake.py::test_hello[[]esp32sim[]]: instruction_budget takes a whole number of"
            " guest instructions above 0, or None for no budget, not 0",
        ),
        (None, "True", "*not True"),
        (None, "1.5e9", "*not 1500000000.0"),
        (None, "instructions=5", "*instruction_budget takes one argument, *"),
    ],
)
def test_a_budget_that_is_no_whole_number_is_a_usage_error(
    link_runner: pytest.Pytester, ini: str | None, marker: str | None, error: str
) -> None:
    budget_ini(link_runner, ini)
    mark = "" if marker is None else f"@pytest.mark.instruction_budget({marker})\n"
    link_runner.makepyfile(
        test_fake=f"""
import pytest

{mark}def test_hello(board):
    pass
"""
    )
    result = link_runner.runpytest_subprocess("-p", "no:cacheprovider")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines([f"ERROR: {error}"])


@pytest.mark.parametrize("where", ["none", "test", "param", "class", "module"])
def test_the_sd_card_stall_marker_reaches_the_runner(
    link_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    monkeypatch.setenv("FAKE_STALL", "0" if where == "none" else "1")
    mark = "pytest.mark.sd_card_stall"
    link_runner.makepyfile(
        test_fake=f"""
import pytest

{f"pytestmark = {mark}" if where == "module" else ""}

{f"@{mark}" if where == "class" else ""}
class TestCard:
    @pytest.mark.parametrize("n", [pytest.param(1, marks=[{mark if where == "param" else ""}])])
    {f"@{mark}" if where == "test" else ""}
    def test_hello(self, board, console, n):
        board.power_on()
        console.expect("Hello world!")
"""
    )
    link_runner.runpytest_subprocess("-p", "no:cacheprovider").assert_outcomes(passed=1)


def test_an_sd_card_stall_marker_with_an_argument_is_a_usage_error(
    link_runner: pytest.Pytester,
) -> None:
    link_runner.makepyfile(
        test_fake="""
import pytest

@pytest.mark.sd_card_stall(False)
def test_hello(board):
    pass
"""
    )
    result = link_runner.runpytest_subprocess("-p", "no:cacheprovider")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(
        ["ERROR: test_fake.py::test_hello*: sd_card_stall takes no argument, not (False,) {}"]
    )


# Runs every test twice on the same item, as pytest-rerunfailures runs a failed one again.
RUN_TWICE = """
import pytest
from _pytest.runner import runtestprotocol

@pytest.hookimpl(tryfirst=True)
def pytest_runtest_protocol(item, nextitem):
    for _ in range(2):
        runtestprotocol(item, nextitem=nextitem)
    return True
"""


@pytest.mark.parametrize(
    ("link", "outcomes"),
    [
        # 600 instructions each: 1_200 together, over a budget neither is over
        ("", {"failed": 1, "passed": 1}),
        # the second run passed and has no count, whatever the first came to
        ("mute", {"failed": 1, "passed": 1, "errors": 1}),
    ],
)
def test_a_test_run_again_is_held_to_its_budget_on_its_own(
    link_runner: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    link: str,
    outcomes: dict[str, int],
) -> None:
    monkeypatch.setenv("FAKE_LINK", link)
    monkeypatch.setenv("FAKE_INSTRUCTIONS", "600")
    budget_ini(link_runner, "1000")
    link_runner.makeconftest(RUN_TWICE)
    link_runner.makepyfile(
        test_fake="""
attempts = []

def test_hello(board, console):
    board.power_on()
    console.expect("Hello world!")
    attempts.append(1)
    assert len(attempts) == 2, "the first attempt's failure"
"""
    )
    result = link_runner.runpytest_subprocess("-p", "no:cacheprovider", "-rA")
    result.assert_outcomes(**outcomes)
    result.stdout.no_fnmatch_line("*the test ran * guest instructions, over*")
    if link == "mute":
        result.stdout.fnmatch_lines(["the run ended without the runner's stats, so *"])


@pytest.mark.parametrize("with_card", [False, True])
def test_every_route_and_line_of_the_profile_is_on_the_link(
    link_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, with_card: bool
) -> None:
    monkeypatch.setenv("FAKE_BOARD", "lilygo-t-a7670g-r2")
    monkeypatch.setenv("FAKE_WATCH", "3,4,5,12,19,21,22,23,25,26,27,33")
    monkeypatch.setenv("FAKE_PSRAM", "4")
    image = link_runner.path / "card.img"
    image.write_bytes(bytes(512 << 10))
    if with_card:
        monkeypatch.setenv("FAKE_SD", f"sclk=14,mosi=15,miso=2,cs=13\n{image}")
    link_runner.makepyfile(
        test_lilygo=f"""
        import pytest

        @pytest.mark.board_profile("lilygo-t-a7670g-r2")
        def test_hello(board, console, sd_card, gnss, modem):
            assert sd_card.image_path is None
            if {with_card!r}:
                sd_card.insert("card.img")
            gnss.lose_fix()
            modem.register()
            board.power_on()
            console.expect("Hello world!")
        """
    )
    # The fake runner asserts its --psram-mb and SD slot and the hello's board and pins; a failed
    # assertion ends it with an error.
    result = link_runner.runpytest_subprocess("-p", "no:cacheprovider", "-rA", "test_lilygo.py")
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(
        [
            "board lilygo-t-a7670g-r2, watching GPIO 3, GPIO 4, GPIO 5, GPIO 12, GPIO 19, "
            "GPIO 21, GPIO 22, GPIO 23, GPIO 25, GPIO 26, GPIO 27, GPIO 33"
        ]
    )


def test_the_test_s_waits_move_the_board_s_clock(link_runner: pytest.Pytester) -> None:
    link_runner.makepyfile(
        test_fake="""
        import pytest

        from esp32tl.units import ms, seconds

        def test_clock(board, console):
            board.power_on()
            assert board.now == seconds(0)
            board.wait(seconds(2.5))
            assert board.now == ms(2500)
            assert board.wait_until(lambda: b"Hello" in board.console_output, within=seconds(1))
            assert board.now == seconds(2.5)
            assert board.utc.isoformat() == "2026-01-01T12:00:02.500000+00:00"
            # The board's durations carry their unit.
            with pytest.raises(TypeError, match="as seconds.2.5., not 2.5$"):
                board.wait(2.5)
            with pytest.raises(TypeError, match="^board.wait_until: within takes a Duration"):
                board.wait_until(lambda: True, within=1)
            with pytest.raises(ValueError, match="takes a Duration of 0 or more, not -1 s$"):
                board.wait(seconds(-1))
        """
    )
    result = link_runner.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=1)


# A test that taps the GNSS route: two sentences of the replay go in, at 1 s and 2 s, and the PMTK
# command comes out, at 1 µs.
TAPPED = """
from esp32tl.units import seconds

def test_tapped(board, gnss, console):
    gnss.replay("gnss.jsonl")
    gnss.tap("tap.jsonl")
    board.power_on()
    board.wait(seconds(2.5))
    console.expect("Hello world!")
    {end}
"""


@pytest.mark.parametrize("local", [False, True])
def test_a_tap_records_what_crossed_the_route_both_ways(
    link_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, local: bool
) -> None:
    monkeypatch.setenv("FAKE_LINK", "tx")
    profile = "local" if local else "esp32-devkitc"
    marker = ""
    if local:
        (link_runner.path / "local.toml").write_text(
            (ROOT / "esp32tl/boards/esp32-devkitc.toml")
            .read_text()
            .replace("esp32-devkitc", profile)
        )
        marker = 'import pytest\npytestmark = pytest.mark.board_profile(path="local.toml")\n'
        monkeypatch.setenv("FAKE_BOARD", profile)
    link_runner.makepyfile(test_fake=marker + TAPPED.format(end=""))
    result = link_runner.runpytest_subprocess("-p", "no:cacheprovider", "-rA")
    result.assert_outcomes(passed=1)
    tapped = recording.read(link_runner.path / "tap.jsonl")
    replayed = recording.read(link_runner.path / "gnss.jsonl")
    header = tapped.header
    assert (header.board, header.interface, header.source, header.clock, header.end) == (
        profile,
        "uart.gnss",
        "replay",
        "emulated-fifo-write",
        "hold",
    )
    # The fake build's app.bin is empty.
    assert header.app_sha256 == hashlib.sha256(b"").hexdigest()
    assert header.tools == {"esp32tl": esp32tl.__version__, "esp32sim": "0" * 40}
    assert [(e.t, e.dir, e.data) for e in tapped.events] == [
        (1000, "out", b"$PMTK314,0*28\r\n"),
        *((e.t, "in", e.data) for e in replayed.events[:2]),
    ]
    # A passing test's report has the routes, not the run.
    result.stdout.fnmatch_lines(
        [
            "routes:",
            "  uart.gnss: the replay of gnss.jsonl; * bytes in, 15 out; tapped into */tap.jsonl",
        ]
    )
    result.stdout.no_fnmatch_line("the run on the board's clock*")


@pytest.mark.parametrize("end", ["", "assert False, 'after capture'"])
def test_console_tap_preserves_emulated_output(link_runner: pytest.Pytester, end: str) -> None:
    link_runner.makepyfile(
        test_fake=TAPPED.replace('gnss.tap("tap.jsonl")', 'console.tap("console.jsonl")').format(
            end=end
        )
    )
    result = link_runner.runpytest_subprocess(
        "-p", "no:cacheprovider", "-rA", "--junitxml=report.xml"
    )
    result.assert_outcomes(**({"failed": 1} if end else {"passed": 1}))
    captured = recording.read(link_runner.path / "console.jsonl")
    assert captured.header.interface == "console"
    assert captured.header.clock == "emulated-fifo-write"
    assert captured.header.app_sha256 == hashlib.sha256(b"").hexdigest()
    assert b"Hello world!" in b"".join(event.data for event in captured.events)
    assert all(event.dir == "out" for event in captured.events)

    result.stdout.fnmatch_lines(["*console: * bytes out; tapped into */console.jsonl*"])
    if end:
        result.stdout.fnmatch_lines(["*console.tap('console.jsonl')*"])
    root = ElementTree.parse(link_runner.path / "report.xml")
    prop = root.find(".//property[@name='esp32sim_link']")
    assert prop is not None
    console = json.loads(prop.attrib["value"])["console"]
    assert console["tap"] == str(link_runner.path / "console.jsonl")
    assert console["bytes_out"] == sum(len(event.data) for event in captured.events)


def test_a_tap_on_a_modelled_route_records_the_receiver(
    link_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_LINK", "tx")
    link_runner.makepyfile(
        test_fake="""
        from esp32tl.units import Position, seconds

        def test_modelled(board, gnss, console):
            gnss.tap("tap.jsonl")
            gnss.fix(at=Position(52.229677, 21.012233))
            board.power_on()
            board.wait(seconds(2.5))
            console.expect("Hello world!")
        """
    )
    result = link_runner.runpytest_subprocess("-p", "no:cacheprovider", "-rA")
    result.assert_outcomes(passed=1)
    tapped = recording.read(link_runner.path / "tap.jsonl")
    # The recording format names a model model:<name>.
    assert tapped.header.source == "model:gnss"
    # The PMTK command out, then the epochs at 1 s and 2 s in, an RMC and a GGA each.
    assert [(e.t, e.dir) for e in tapped.events] == [
        (1000, "out"),
        (10**9, "in"),
        (2 * 10**9, "in"),
    ]
    assert tapped.events[1].data.startswith(b"$GPRMC,120001.00,A,5213.78062,N,")
    result.stdout.fnmatch_lines(
        [
            "routes:",
            "  uart.gnss: the model of a GNSS receiver; * bytes in, 15 out;"
            " tapped into */tap.jsonl",
        ]
    )


def test_the_report_of_a_failing_test_shows_the_run_on_the_board_s_clock(
    link_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_LINK", "tx")
    link_runner.makepyfile(
        test_fake=TAPPED.format(end='console.expect("Goodbye", timeout=0.5)'),
    )
    result = link_runner.runpytest_subprocess("-p", "no:cacheprovider", "--junitxml", "report.xml")
    result.assert_outcomes(failed=1)
    # The run, in the order of the board's time: the test's steps, the console, both ways of the
    # route, and the failed expect last.
    result.stdout.fnmatch_lines(
        [
            "*Captured esp32sim link teardown*",
            f"build: {link_runner.path / 'build'} (ESP-IDF for esp32); app_sha256 {EMPTY_SHA256}",
            "board esp32-devkitc, watching GPIO 3, GPIO 4, GPIO 5",
            "stats: the run ended at 3.000000000 s (stop); *",
            "routes:",
            "  uart.gnss: the replay of gnss.jsonl; * bytes in, 15 out; tapped into */tap.jsonl",
            "the run on the board's clock, 12 entries:",
            "  0.000000000 s  test           uart.gnss.replay('gnss.jsonl')",
            "  0.000000000 s  test           uart.gnss.tap('tap.jsonl')",
            "  0.000000000 s  test           board.power_on(), the world's time"
            " 2026-01-01T12:00:00Z",
            "  0.000000000 s  test           board.wait(2.5 s)",
            "  0.000001000 s  console        Hello world!",
            "  0.000001000 s  uart.gnss out  $PMTK314,0*28\\r\\n",
            "  1.000000000 s  uart.gnss in   $GPGGA,*\\r\\n",
            "  2.000000000 s  uart.gnss in   $GPRMC,*\\r\\n",
            "  2.500000000 s  test           waits up to 30 s for 'Hello world!' on the console",
            "  2.500000000 s  test           'Hello world!' on the console: happened",
            "  2.500000000 s  test           waits up to 0.5 s for 'Goodbye' on the console",
            # The test failed in the turn at 3 s, before the sentence of 3 s went in.
            "  3.000000000 s  test           'Goodbye' on the console: did not happen within 0.5 s",
        ]
    )
    # The routes are in the user property too.
    prop = ElementTree.parse(link_runner.path / "report.xml").find(
        ".//property[@name='esp32sim_link']"
    )
    assert prop is not None
    routes = json.loads(prop.get("value", ""))["routes"]
    assert routes["uart.gnss"] | {"bytes_in": None} == {
        "source": "replay",
        "detail": "gnss.jsonl",
        "bytes_in": None,
        "bytes_out": 15,
        "tap": str(link_runner.path / "tap.jsonl"),
    }
    assert routes["uart.gnss"]["bytes_in"] > 0


@pytest.mark.parametrize(
    ("end", "show_run"),
    [
        ("", False),
        ("", True),
        ("assert False, 'after the wait'", False),
        ("assert False, 'after the wait'", True),
    ],
)
def test_show_run_puts_the_run_in_the_report_of_a_test_that_passed(
    link_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, end: str, show_run: bool
) -> None:
    monkeypatch.setenv("FAKE_LINK", "tx")
    link_runner.makepyfile(test_fake=TAPPED.format(end=end))
    args = ("--esp32tl-show-run",) if show_run else ()
    result = link_runner.runpytest_subprocess("-p", "no:cacheprovider", "-rA", *args)
    result.assert_outcomes(**({"failed": 1} if end else {"passed": 1}))
    result.stdout.fnmatch_lines(
        [
            "*Captured esp32sim link teardown*",
            "routes:",
            "  uart.gnss: the replay of gnss.jsonl; * bytes in, 15 out; tapped into */tap.jsonl",
        ]
    )
    if end or show_run:
        # The same run a failed test's report has, whatever the outcome.
        result.stdout.fnmatch_lines(
            [
                "the run on the board's clock, * entries:",
                "  0.000000000 s  test           uart.gnss.replay('gnss.jsonl')",
                "  0.000001000 s  console        Hello world!",
                "  2.500000000 s  test           'Hello world!' on the console: happened",
            ]
        )
    else:
        result.stdout.no_fnmatch_line("the run on the board's clock*")


def test_the_report_names_the_image_the_runner_read_at_power_on(
    link_runner: pytest.Pytester,
) -> None:
    # Built again before power-on, and again during the run: the report names the image the
    # runner read as it started.
    link_runner.makepyfile(
        test_fake="""
        from pathlib import Path
        from esp32tl.units import seconds

        def test_rebuilt(board):
            image = Path(__file__).parent / "build" / "app.bin"
            image.write_bytes(b"rebuilt")
            board.power_on()
            image.write_bytes(b"later")
            board.wait(seconds(1))
        """
    )
    result = link_runner.runpytest_subprocess(
        "-p", "no:cacheprovider", "-rA", "--junitxml", "report.xml"
    )
    result.assert_outcomes(passed=1)
    digest = hashlib.sha256(b"rebuilt").hexdigest()
    result.stdout.fnmatch_lines([f"build: * (ESP-IDF for esp32); app_sha256 {digest}"])
    prop = ElementTree.parse(link_runner.path / "report.xml").find(
        ".//property[@name='esp32sim_link']"
    )
    assert prop is not None
    assert json.loads(prop.get("value", ""))["build"]["app_sha256"] == digest


def test_a_tap_that_cannot_be_written_fails_the_test_at_teardown(
    link_runner: pytest.Pytester,
) -> None:
    link_runner.makepyfile(
        test_fake="""
        from pathlib import Path

        def test_tapped(board, gnss, console):
            gnss.tap("tap.jsonl")
            (Path(__file__).parent / "tap.jsonl").mkdir()
            board.power_on()
            console.expect("Hello world!")
        """
    )
    result = link_runner.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(
        [
            "*esp32sim: the tap of uart.gnss cannot be written: *tap.jsonl*; its output is in *",
            # The teardown failed, so the report shows the run.
            "the run on the board's clock, * entries:",
        ]
    )


def test_a_mismatched_handshake_fails_the_test_with_both_sides_reasons(
    link_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_LINK", "version")
    result = link_runner.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(failed=1)
    # The runner had the harness's hello: it ended the run with its stats, which the harness read.
    result.stdout.fnmatch_lines(
        [
            "E *RunEnded: the run ended at 0 s while the test waited for 'Hello world!' on the"
            " console: the link failed: the runner speaks link protocol version 99, the harness 2;"
            " the runner exited with code 3; its last output:",
            "E *esp32tl-runner: the run ended: protocol_error",
            "*stats: the run ended at 0.000000000 s (protocol_error, version 2 from the peer*",
        ]
    )


def test_a_bluetooth_controller_esp32sim_cannot_start_fails_the_test_quoting_its_line(
    link_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_LINK", "bt_failed")
    link_runner.makepyfile(
        test_fake="""
        def test_bluetooth(board, console):
            board.power_on()
            console.expect("Goodbye", timeout=5)
        """
    )
    result = link_runner.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        [
            "E *RunEnded: the run ended at 0.000001 s while the test waited for 'Goodbye' on the"
            " console: esp32sim could not start the firmware's Bluetooth controller by 0.000001 s:"
            " controller task creation failed: 0x3ffea240; the failure is esp32sim's, which stands"
            " in for the chip's controller, so the run ended rather than let the firmware go on"
            " without one; the runner exited with code 6; its last output:",
            # esp32sim's line is in the runner's output, where it was before the runner kept it
            # ([[] is fnmatch's literal [)
            "E *[[]ble] controller task creation failed: 0x3ffea240",
        ]
    )


def test_the_end_of_a_bluetooth_controller_esp32sim_cannot_start_names_its_line_and_time() -> None:
    assert esp32sim.bluetooth_failed(12_345_000_000, "BLE cannot read trampoline memory") == (
        "esp32sim could not start the firmware's Bluetooth controller by 12.345 s: BLE cannot"
        " read trampoline memory; the failure is esp32sim's, which stands in for the chip's"
        " controller, so the run ended rather than let the firmware go on without one"
    )


def test_a_link_the_harness_finds_wrong_fails_the_test_after_its_expects(
    link_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_LINK", "late")
    result = link_runner.runpytest_subprocess("-p", "no:cacheprovider")
    # The harness stopped the run at its next turn; the expect saw the line printed before the
    # end, the runner exited 0, and the test fails anyway.
    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(
        ["*esp32sim: the link failed: the runner sent reset with seq 5 after 0; its output is in *"]
    )


def test_a_link_error_ends_the_run_at_once_for_a_waiting_test(
    link_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_LINK", "late")
    link_runner.makepyfile(
        test_fake="""
        def test_hello(board, console):
            board.power_on()
            console.expect("Hello world!")
            console.expect("Goodbye")
        """
    )
    result = link_runner.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        [
            # Where the stats say: at the sync that followed the bad event, which the harness
            # answered with stop.
            "E *RunEnded: the run ended at 0.1 s while the test waited for 'Goodbye' on the"
            " console: the link failed: the runner sent reset with seq 5 after 0; the runner"
            " exited with code 0; its last output:",
        ]
    )


def test_a_runner_that_ignores_stop_and_sigterm_is_killed_and_fails_the_test(
    link_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_LINK", "deaf")
    link_runner.makeconftest(
        """
        from esp32tl.backends import esp32sim

        esp32sim.EXIT_SECONDS = 0.5
        """
    )
    result = link_runner.runpytest_subprocess("-p", "no:cacheprovider", "-rA")
    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(
        [
            "*esp32sim: the runner did not exit within 0.5 s of SIGTERM, and was killed;*",
            "*no stats: the link ended without them (the runner was killed, or died)*",
        ]
    )


@pytest.mark.parametrize("workers", [0, 2])
def test_a_hung_run_is_ended_by_the_test_s_timeout(
    link_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, workers: int
) -> None:
    monkeypatch.setenv("FAKE_LINK", "stall")
    link_runner.makepyfile(
        test_fake="""
        import pytest

        from esp32tl.units import hours, ms


        @pytest.fixture
        def running(board):
            board.power_on()
            # Returns at the first turn, once the runner has connected; no time passes.
            board.wait(ms(0))


        def test_hung(board, running):
            board.wait(hours(1))
        """
    )
    # The timeout counts the hang alone, not the runner's start in the fixture: on a slow
    # machine the fake runner once took longer than the 2 s to connect. The fixture has no
    # timeout, so the inner run as a whole gets one.
    result = link_runner.runpytest_subprocess(
        "-p",
        "no:cacheprovider",
        "-rA",
        "-n",
        str(workers),
        "--timeout",
        "2",
        "-o",
        "timeout_func_only=true",
        timeout=60,
    )
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        [
            "*Failed: Timeout (>2.0s) from pytest-timeout.",
            # The teardown ended the runner, with SIGTERM: it was in no turn the test held.
            "stats: the run ended at 0.000001000 s (signal); *",
        ]
    )


def test_a_link_left_open_after_the_runner_exits_is_shut_down(
    link_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_LINK", "linger")
    link_runner.makeconftest(
        """
        from esp32tl.backends import esp32sim

        esp32sim.EXIT_SECONDS = 0.5
        """
    )
    child = link_runner.path / "linger.pid"
    started = time.monotonic()
    try:
        # A child of the runner holds the link for 300 s; a teardown that waited for it would
        # take them, and the run gets a fifth of that.
        result = link_runner.runpytest_subprocess("-p", "no:cacheprovider", "-rA", timeout=60)
        # The teardown did not wait for the child: it is still there, holding the link.
        try:
            os.kill(int(child.read_text()), 0)
        except ProcessLookupError:
            pytest.fail("the child holding the link was gone: the teardown waited for it")
    finally:
        # Nothing else ends it before its 300 s are up; past them, its pid may be another's.
        if time.monotonic() - started < 300:
            with contextlib.suppress(FileNotFoundError, ProcessLookupError):
                os.kill(int(child.read_text()), signal.SIGKILL)
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["stats: the run ended at 0.100000000 s (stop); *"])


def test_a_test_that_ends_while_the_runner_loads_waits_for_its_hello(
    link_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_LINK", "slow")
    link_runner.makepyfile(test_fake="def test_nothing(board):\n    board.power_on()\n")
    result = link_runner.runpytest_subprocess("-p", "no:cacheprovider", "-rA")
    # SIGTERM before the hello would have killed it, with -15.
    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["stats: the run ended at 0.000000000 s (stop); *"])


def test_a_held_run_whose_runner_is_gone_releases_the_link(
    link_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_LINK", "gone")
    link_runner.makepyfile(
        test_fake="""
        def test_held(board):
            board.power_on()
            assert board._exited.wait(10)
            # The waiter let the held turn go: the link thread read to end of file.
            board._linker.join(5)
            assert not board._linker.is_alive()
        """
    )
    # A held turn not let go would hang until the plugin's DEFAULT_TIMEOUT, 600 s; the run gets a
    # fifth of that, and the test's own waits above end it sooner.
    result = link_runner.runpytest_subprocess("-p", "no:cacheprovider", "-rA", timeout=120)
    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(["*esp32sim: the runner exited with code 4; its output is in *"])


def test_reference_recording_is_not_read_on_esp32sim(link_runner: pytest.Pytester) -> None:
    link_runner.makepyfile(
        test_fake="""
        import pytest
        @pytest.mark.app_recording("does-not-exist.jsonl")
        def test_reference(board, console):
            board.power_on()
            console.expect("Hello world!")
    """
    )
    link_runner.runpytest_subprocess("-p", "no:cacheprovider").assert_outcomes(passed=1)


def test_nvs_without_power_on_fails_teardown(fake_runner: pytest.Pytester) -> None:
    import struct

    table = fake_runner.path / "build/partition_table/partition-table.bin"
    table.write_bytes(struct.pack("<HBBII16sI", 0x50AA, 1, 2, 0x9000, 0x6000, b"nvs", 0))
    fake_runner.makepyfile(
        test_fake='def test_config(board): board.nvs({"config": {"host": "test"}})'
    )
    result = fake_runner.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(
        [
            "*the test set up the NVS partition 'nvs' and never called"
            " board.power_on(): it ran no firmware*"
        ]
    )


def test_a_partition_write_without_power_on_fails_teardown(fake_runner: pytest.Pytester) -> None:
    import struct

    table = fake_runner.path / "build/partition_table/partition-table.bin"
    table.write_bytes(struct.pack("<HBBII16sI", 0x50AA, 0, 0x11, 0x110000, 0x100000, b"ota_1", 0))
    fake_runner.makepyfile(
        test_fake='def test_slot(board): board.write_partition("ota_1", b"image")'
    )
    result = fake_runner.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(
        [
            "*the test set up the partition 'ota_1' and never called"
            " board.power_on(): it ran no firmware*"
        ]
    )


def test_an_sd_card_on_a_chip_without_spi_pins_skips_the_test(
    fake_runner: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = fake_runner.path / "boards" / "p4-sd.toml"
    profile.parent.mkdir()
    profile.write_text(
        'name = "p4-sd"\nchip = "esp32p4"\n[sd_card]\nsclk = 53\nmosi = 36\nmiso = 47\ncs = 33\n'
    )
    fake_build(fake_runner.path / "chip", target="esp32p4")
    fake_runner.makepyfile(
        test_fake="""
        import pytest

        pytestmark = [
            pytest.mark.app_path("chip"),
            pytest.mark.board_profile(path="boards/p4-sd.toml"),
        ]

        def test_card(board, sd_card):
            sd_card.insert(sd_card.image(size_mb=64).build())
        """
    )
    result = fake_runner.runpytest_subprocess("-p", "no:cacheprovider", "-rA")
    result.assert_outcomes(skipped=1)
    result.stdout.fnmatch_lines(
        [
            "SKIPPED [[]1[]] test_fake.py:8: esp32sim: sd_card on esp32p4: esp32sim's ESP32-P4"
            " tells the board no SPI pins (#229, G6)"
        ]
    )


def test_the_serial_backend_refuses_a_board_with_another_chip(
    fake_runner: pytest.Pytester,
) -> None:
    fake_build(fake_runner.path / "chip", target="esp32s3")
    fake_runner.makepyfile(
        test_fake="""
        import pytest

        pytestmark = [pytest.mark.app_path("chip"), pytest.mark.board_profile("esp32-s3-devkitc")]

        def test_serial(board):
            pass
        """
    )
    result = fake_runner.runpytest_subprocess(
        "-p", "no:cacheprovider", "--esp32tl-backend", "serial", "--port", "/dev/null"
    )
    result.stdout.fnmatch_lines(
        [
            "*serial: the board profile esp32-s3-devkitc carries an ESP32-S3 with its console on"
            " UART0; the serial backend runs the classic ESP32, and the ESP32-S3 and the ESP32-C3"
            " with their console on USB-Serial/JTAG*"
        ]
    )


def test_every_chip_has_its_esp32sim_gaps_decided() -> None:
    assert set(esp32sim.CHIP_GAPS) == set(boards.CHIPS)
    # the classic chip has every interface but the display
    assert esp32sim.CHIP_GAPS["esp32"] == {"display": esp32sim.NO_DISPLAY}
    # the S3, C3 and C6 have esp32sim's virtual station and access point (#229, G4 closed) and
    # GP-SPI RX DMA, so an SD card (#229, G2 closed), and the S3 alone the frames of an RGB panel
    assert esp32sim.CHIP_GAPS["esp32s3"] == {}
    for chip in ("esp32c3", "esp32c6"):
        assert set(esp32sim.CHIP_GAPS[chip]) == {"display"}, chip
    # esp32sim's P4 and S31 match no I2C device by its pins: a test that declares one skips
    for chip in ("esp32p4", "esp32s31"):
        assert "does not tell its I2C controller" in esp32sim.CHIP_GAPS[chip]["i2c"], chip
