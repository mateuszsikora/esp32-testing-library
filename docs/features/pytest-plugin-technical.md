# pytest plugin: how it works

The plugin is `esp32tl/pytest_plugin.py`, with the backend registry in
`esp32tl/backends/__init__.py`, the console in `esp32tl/interfaces/console.py`, the UART
interface in `esp32tl/interfaces/uart.py` and the one behind `gnss` in
`esp32tl/interfaces/gnss.py`, the GPIO lines behind `lines` in `esp32tl/interfaces/lines.py`, the
SD card slot behind `sd_card` in `esp32tl/interfaces/sd_card.py`, the Wi-Fi station behind
`wifi` in `esp32tl/interfaces/wifi.py`, the chip's Bluetooth behind `bt` in
`esp32tl/interfaces/bluetooth.py`, the exceptions a test sees in
`esp32tl/interfaces/__init__.py`, the taps and the run's log in `esp32tl/tap.py` and
`esp32tl/report.py` ([run-report-technical.md](run-report-technical.md)), and the board
profiles and capability declaration in `esp32tl/boards/`
([board-profiles-technical.md](board-profiles-technical.md)). What the user
sees is in [pytest-plugin-user.md](pytest-plugin-user.md); the backend it starts is in
[esp32sim-backend-technical.md](esp32sim-backend-technical.md); the units and the receiver model
are in [models-technical.md](models-technical.md).

## Data flow

1. **Loading.** `pyproject.toml` registers the module under the `pytest11` entry point,
   `esp32tl = "esp32tl.pytest_plugin"`, so pytest loads it next to pytest-embedded's own plugin.
   esp32tl has a plugin of its own rather than a pytest-embedded service because pytest-embedded
   resolves `--embedded-services` through a closed dictionary and cannot load a third-party
   service ([plan section 1](../implementation-plan.md#1-findings-that-amend-the-specification),
   finding 1).
2. **`pytest_addoption`** adds the `esp32tl` group with `--esp32tl-backend`, whose choices are
   `list(SERVICES)`, and `--esp32tl-show-run` (`SHOW_RUN_OPTION`, `store_true`), and the ini
   options `esp32tl_card_cache_mib`, `esp32tl_app_path`, `esp32tl_build_dir`,
   `esp32tl_board_profile` and `esp32tl_board_profile_path` (the last four strings, `""` by
   default). **`pytest_configure`** reads the four into
   `config.stash[DEFAULTS]`, a `ProjectDefaults(app_path, build_dir, profile)`, with
   `project_defaults(config)`: the base is `config.inipath.parent`, or
   `config.invocation_params.dir` without a configuration file, as pytest's own `paths` type has
   it; `esp32tl_app_path` and `esp32tl_board_profile_path` are joined to it and resolved, empty or
   blank values are `None`, `esp32tl_build_dir` stays as given, and a value wrapped in matching
   `"` or `'` (which an ini file keeps, unlike TOML) and both profile options set are each a
   `pytest.UsageError`. It reads `esp32tl_instruction_budget` into `config.stash[BUDGET]`
   (`instruction_budget_option`). It registers the `app_path`, `app_recording`,
   `board_profile`, `instruction_budget` and `sd_card_stall` markers, which `--strict-markers` would otherwise
   refuse. It prepends the
   exact XML attribute warning filter to `config.getini("filterwarnings")`, so consumer ini,
   command-line and marker filters retain priority
   ([rationale and limitations](../decisions/harness.md#filter-the-xml-attribute-warning-as-an-overridable-default)).
3. **`pytest_generate_tests`** returns at once unless `board` is in `metafunc.fixturenames`, which
   holds the whole fixture closure, so a test that asks only for `console` counts. Without an
   `app_path` marker, the app is `ProjectDefaults.app_path`, else
   `metafunc.definition.path.parent`, and the build `ProjectDefaults.build_dir`, else `"build"`.
   With one, it starts from `metafunc.definition.path.parent`, joins the marker's single argument
   to it (an absolute argument replaces it, as `pathlib` joins), and takes the build from the
   marker alone, so the project's `build_dir` never pairs with a marker's app; the result is
   resolved. A marker with
   other than one positional path (`str` or `Path`), an unknown keyword, or a `build_dir`
   that is not a non-empty string or a `Path` (`Path("")` is `Path(".")`, the app itself, and
   passes), is `pytest.fail(..., pytrace=False)`. It then loads the board profile the
   `board_profile` marker selects by bundled name or local `path=`, or without the marker
   `ProjectDefaults.profile`, else `DEFAULT_PROFILE` (`profile_reference`). A marker's local paths
   resolve against `metafunc.definition.path.parent`, the default's were resolved at configure;
   both are cached by absolute path in
   `config.stash[LOCAL_PROFILES]` for the session; `BoardMarkers` saves both the reference and
   the loaded object for each definition
   ([board-profiles-technical.md](board-profiles-technical.md#data-flow)); a `MarkerError` or
   `ProfileError` is raised as
   `pytest.fail.Exception(f"{nodeid}: {error}", pytrace=False) from None`, a collection error
   without the chained exception; without a marker the message ends in
   `(from esp32tl_board_profile)` or `(from esp32tl_board_profile_path)` when the option is set,
   and `load_profile`'s hint for a name that looks like a path is
   `set esp32tl_board_profile_path to {name}`, without any file's syntax, instead of `path=`
   (`from_marker=False`). The backends are `[chosen]` when `--esp32tl-backend` is set, else
   `["esp32sim"]`, each with a `pytest.param`; serial is opt-in. Then one call:

   ```python
   metafunc.parametrize(("board", "embedded_services", "app_path", "build_dir"), params, indirect=True)
   ```

   where every element of `params` is
   `pytest.param(backend, SERVICES[backend], str(app_path.resolve()),
   str((app_path / build_dir).resolve()), id=backend)`. `build_dir` comes from the closest
   marker's keyword, defaulting to `"build"`; relative builds resolve against the app.
   One `parametrize` over the four keeps them together under one id per backend. `indirect=True`
   hands each value to its fixture as `request.param`: `board` gets the backend name, and
   pytest-embedded's `embedded_services`, `app_path` and `build_dir` fixtures read the parameter
   before the command line (`_request_param_or_config_option_or_default` in
   `pytest_embedded/plugin.py`).
4. **`pytest_collection_modifyitems`**, `trylast=True` so that `-k` and `-m` have deselected
   their tests first, refuses the options esp32tl sets itself when any remaining item has `board`
   in its `fixturenames`: `--embedded-services`, `--app-path` and `--build-dir` when
   `config.getoption(option, None)` is truthy, and `--count` when it is not 1. It raises
   `pytest.UsageError`. The refusal is needed because a parameter of `None`, which is what
   `SERVICES` gives `esp32sim`, falls back to the command line in pytest-embedded: a session
   started with `--embedded-services esp` would make the `esp32sim` case open a serial port.
   Next, except under `--collect-only`, which runs no fixture, it raises what
   `manager_socket_error(manager_socket(), sys.platform)` returns, if anything. pytest-embedded's
   session fixture `_mp_manager` starts a `multiprocessing` manager whose socket is in the temporary
   directory; when the path is too long the bind fails in a child process, and the session's tests
   get a bare `EOFError`. On Linux from Python 3.14, where `multiprocessing` starts processes with
   `forkserver`, that server's socket in the same directory fails first, in the pytest process, with
   `OSError: AF_UNIX path too long`. Neither names the directory. `manager_socket` asks CPython for
   such a path, with `multiprocessing.connection.arbitrary_address("AF_UNIX")`. That makes the
   process's `pymp-` directory, which the manager inherits and the process removes at exit; a pytest
   process killed with `SIGKILL` leaves it behind, empty. `manager_socket_error` allows
   `SUN_PATH_MAX` (macOS) or `LINUX_SUN_PATH_MAX`, both in `esp32tl/backends/esp32sim.py`, less the
   NUL, in bytes. What CPython adds to the directory, and when it puts the socket in `/tmp` instead
   (`_get_base_temp_dir`, python/cpython#132124), depends on the release:

   | CPython | Added | Falls back to `/tmp` | `TMPDIR` still too long on Linux |
   |---|---|---|---|
   | 3.11, 3.12, 3.13.0 to 3.13.5 | 32, `listener-` and 8 characters | No | From 76 |
   | 3.13.6 to 3.13.9, 3.14.0 | 28, `sock-` and 8 | Yes, one too late (python/cpython#140734) | 80 |
   | 3.13.10 to 3.13.13, 3.14.1 to 3.14.4 | 28 | Yes | None |
   | 3.13.14 to 3.13.18, 3.14.5 to 3.14.9, 3.15.0, 3.15.1 | 32, `sock-` and 12 | Yes, counting 28 | 76 to 79 |
   | 3.14.10, 3.15.2 and newer | 32 | Yes | None |

   The table is read from CPython's sources. Each fallback counts characters, so a path outside ASCII
   can be too long on all of them. On macOS it allows 92 bytes instead of 104 and leaves no other
   gap. Under xdist each worker makes the check, and the run ends with the one line and exit code 4
   from pytest-xdist 3.9.0; older ones turn any worker's `UsageError` into an `INTERNALERROR`.
   `_mp_manager` is `autouse`, so a run without a `board` test meets the same error;
   esp32tl does not refuse it
   ([decision](../decisions/harness.md#a-temporary-directory-too-long-for-pytest-embeddeds-sockets-is-refused-not-replaced)).
   It then refuses the first remaining item that uses `board` and whose board markers
   (`app_path`, `app_recording`, `board_profile`) say something else than its definition's did:
   `late_board_marker` reads them from the item, the profile reference with `profile_reference`,
   and compares them, one marker at a time, with the `BoardMarkers` (including a copy of
   `app_path.kwargs`) `pytest_generate_tests` kept in `config.stash[READ]`, by the definition's
   nodeid (the item's without `[{callspec.id}]`). A `pytest.param`'s marks, and those a hook of
   another plugin or a conftest adds (this one runs `trylast`), reach the item but not
   `metafunc.definition`, so they would go unchecked: a `board_profile` there would reach `board`
   but not the check, and an `app_path` there would not reach pytest-embedded. Profile references
   distinguish bundled names from local absolute paths, including different files with the same
   TOML name. A marker a fixture adds at setup is not seen.
   For a selected serial item it also requires an exact `--port` or indirect `port` parameter,
   refusing blank or wildcard values with `PORT_REQUIRED`, conflicting `ESPPORT` with
   `PORT_CONFLICT`, and separate flashing ports with `FLASH_PORT_UNSUPPORTED`. These checks run
   after deselection. `serial_artifact` first calls `serial_chip(profile)`, which lets the
   classic ESP32 and the chips `SERIAL_CHIPS` maps to the profile's console (`esp32s3` and
   `esp32c3` to `usb-serial-jtag`) go on, skips any other chip with `console = "usb-serial-jtag"`
   (the C6, the P4, the S31) with `skip_at_the_test`, and fails any chip with its console on
   UART0 but the classic one
   ([serial backend](serial-backend-technical.md#failure-modes)); it then loads the build for the
   profile's chip (`check_artifact(..., chip=profile.chip)`), and gives a PlatformIO build
   `PlatformioApp.for_chip(profile.chip)`. It checks resolved fixtures, the environment and cached
   pytest-embedded port options again before `app` setup, so a fixture override cannot restore
   discovery or redirect flashing. A cached port mismatch uses `CACHED_PORT_CONFLICT`; missing
   serial options use the services requirement error instead of a `KeyError`.
   Last, unless `timeout_configured(config)`, it adds
   `pytest.mark.timeout(DEFAULT_TIMEOUT)`, 600,
   to every item that uses `board` and has no `timeout` marker. `timeout_configured` holds when
   pytest-timeout is not loaded (`-p no:timeout`), or when
   `pytest_timeout.get_env_settings(config).timeout` is not `None`: that function reads
   `--timeout`, then `PYTEST_TIMEOUT`, then the `timeout` ini option, as pytest-timeout itself
   does, so a configured 0 counts as set. pytest-timeout reads the marker per item in its
   `pytest_runtest_protocol` hook, after collection, and times setup, call and teardown together.
5. **`board` fixture**, at setup, after `pytest_runtest_setup` (`tryfirst=True`) has called
   `esp32tl.net.tls.number_authorities_from_zero()` for every test, `board` or not: validates
   serial's artifact (and optional `app_recording` reference), then obtains `dut` with `request.getfixturevalue`. A `pytest_fixture_setup` hook
   validates before pytest-embedded's `app` too, covering tests that request `dut` directly.
   The `Artifact`, the digest and the `Build`, is cached in the item's `SERIAL_ARTIFACT` stash,
   and `Serial` gets it as `artifact`; for a PlatformIO build the hook also puts `PlatformioApp`
   in the place of `IdfApp` in `_fixture_classes_and_options.classes["app"]`. It refuses a
   non-single `Dut`, then constructs `Esp32Sim` or `Serial`, with the profile, the test file's
   directory and `skip_at_the_test`. Serial requires an `IdfDut`; its fixture setup has already
   handled flashing. `board_profile(request.node)` retrieves `BoardMarkers.loaded_profile` using
   the definition's nodeid, without resolving a symlink or reading the marker again at setup.
   `backend_failed(error, name)` raises a short pytest failure prefixed with the chosen
   backend. [Serial lifecycle](serial-backend-technical.md#data-flow) gives the timing details.
   With `esp32tl_watch_resets = true`, read once at configure into the config's `WATCHING` stash
   key, the fixture calls `backend.watch_resets()` right after making the backend, inside the
   `try` whose `finally` closes it, so the test's body starts watching
   ([failing a wait at an unexpected reset](pytest-plugin-user.md#failing-a-wait-at-an-unexpected-reset)).
6. **A source or a tap the backend cannot give**, asked for in the body (`gnss.replay`,
   `gnss.fix`, `gnss.tap`), reaches
   `skip_at_the_test(reason)`, which raises
   `pytest.skip.Exception(reason, _use_item_location=True)`. `_use_item_location` is pytest's own
   argument for its skip marker: the report names the test's file and line, not the line of
   esp32tl's that raised the skip, which plain `pytest.skip` would name.
7. **`pytest_runtest_makereport`**, a `wrapper=True` hook, looks at the reports of the setup and
   call phases. When the call raised and `ended_while_waiting(call.excinfo.value)` holds, that is
   the error's `__cause__`/`__context__` chain holds a `RunEnded`, it sets
   `item.stash[CALL_SAW_RUN_END] = True`. It sets `DID_NOT_PASS` on an item whose setup or call
   did not pass, and `FAILED` on one whose setup or call failed. The call's report is made before
   the fixtures are torn down, so the stash is set by then.
8. **`board` fixture**, at teardown: `backend.close()`. A `BackendError` from it goes through
   `backend_failed` unless `request.node.stash.get(CALL_SAW_RUN_END, False)`: a test that waited on
   the run when it ended has already reported the exit code and the link's error, and would
   otherwise show them twice. When `close` returned, `backend.set_up()` names a source, a tap
   or a line the test drove and `backend.started` does not hold (a board switched off before
   teardown still ran its firmware), while `request.node.stash.get(DID_NOT_PASS, False)` does
   not hold either, it fails the teardown with `pytest.fail(..., pytrace=False)`:
   `esp32sim: the test set up the {kind} of {interface} and never called board.power_on(): it ran no firmware`
   (` and ` between several; `{kind}` is `replay` or `tap`, and a line reads `the level of
   {line}`). `DID_NOT_PASS` is `not report.passed`:
   failed, skipped, or xfailed, which pytest reports as skipped, so a test with an outcome of its
   own already is not reported on top of it. Next, when the test's setup and call passed
   (`DID_NOT_PASS` unset, so neither a test that failed nor one that saw the run end gets a second
   error), it raises the `UnexpectedReset` `backend._unexpected_reset_at_teardown()` returns: the
   error of a reset the firmware caused while the test watched resets that no wait raised, with
   `waiting` `None`. `Board`'s own method returns `None`, and so does serial, which does not see
   resets; esp32sim's takes the error waiting in its clock (`HeldClock.interrupted`), once, and
   makes it ([esp32sim backend](esp32sim-backend-technical.md#unexpected-resets)). Pytest reports
   it as an error at teardown. Then, whatever `close` did, it adds the report section
   `("teardown", "esp32sim link", backend.report(run=run))` with
   `request.node.add_report_section`, `run` holding when the teardown itself fails,
   `request.node.stash.get(FAILED, False)` holds or `--esp32tl-show-run` is set, and appends
   `("esp32sim_link", json.dumps(backend.properties()))` to `request.node.user_properties`. The
   property is a JSON string because JUnit XML writes a property's `str()`, which for a `dict` is
   Python's `repr`. A test that failed on `RunEnded` and gets no teardown error has `FAILED` set,
   so its report shows the run too. The backend attributes `report_section` and
   `report_property` supply these names. Both sections start with the build the test loaded,
   `build_line` ([run report](run-report-technical.md#schema)), and both properties have it as
   `build`. Serial uses `serial console` and `serial_console`:
   its report gives console byte count, tap path and any error; failures include the tap, power-on
   and wait steps and console lines. Its JSON property gives `build`, `clock`, `console_bytes`,
   `error` and `tap` ([serial schema](serial-backend-technical.md#schema)).
   Before the section, it takes `backend.guest_instructions`, the runner's `stats.instructions`
   on esp32sim and `None` on serial, before power-on or without stats, and reads the test's
   `InstructionBudget` with `instruction_budget(item)`: the closest `instruction_budget` marker's,
   else `config.stash[BUDGET]`, which `pytest_configure` read from `esp32tl_instruction_budget` with
   `instruction_budget_option`. With a budget, the section ends with `InstructionBudget.line`. After
   the section and `esp32sim_link`, a count goes into `user_properties` as
   `("guest_instructions", count)`, an integer. What the budget fails the test with goes into the
   item's stash under `BUDGET_FAILURE`: `InstructionBudget.exceeded(count)` when the count is over
   the budget, or `InstructionBudget.unchecked()` when a run on esp32sim that was powered on has no
   count and the test had passed until then. It is decided before the section is rendered, so `run`
   holds for it too. The plugin's `pytest_runtest_teardown`, a wrapper, raises it with
   `pytest.fail(..., pytrace=False)` after its `yield`, which raises first when any fixture's
   teardown failed, one that uses `board` or one set up before it included; `pytest_runtest_setup`
   clears it, with `CALL_SAW_RUN_END`, `DID_NOT_PASS` and `FAILED`, because a plugin that runs the
   test again keeps the item and its stash. The call's report, failed or passed, is out before the
   teardown's, whatever the body did
   ([decision](../decisions/harness.md#a-tests-emulation-cost-is-bounded-in-guest-instructions-not-in-time)).
9. **`console` fixture** returns the cached `board.console`. `Console.expect` and `Console.expect_exact`
   take a pattern or a list of them, compile each into a regular expression on bytes
   (`compiled`: text in UTF-8 and bytes with `re.DOTALL`, as pexpect compiles them for a bytes
   stream; `re.escape` for `expect_exact`; a compiled text pattern again with its flags but
   `re.UNICODE`, where pexpect drops every flag of it) and call
   `board.wait_on_clock(found, timeout_of(timeout), description)`. `timeout_of` takes a
   `Duration` as it is and a number as seconds, pytest-embedded's unit, through
   `esp32tl.units.number`, and refuses one below 0. `found` runs in the test's thread at every
   turn ([esp32sim-backend-technical.md](esp32sim-backend-technical.md#data-flow)). It skips a
   turn that left `board.console_output` as long as the last look saw it. Otherwise it searches
   the console from where the last match ended, with every pattern, through a `memoryview`
   released before it returns, so that the link can grow the buffer again; only for a hit does it
   copy that window to `bytes` and search it again, and it returns the window and the match that
   starts first, the first pattern's on a tie. The search is the window's length per turn, as
   pexpect's is per read, so waiting long on a busy console costs time that grows with the square
   of the wait.
   On a match the cursor moves past it, and the call returns the `re.Match`, or with
   `return_what_before_match` the window up to the match. `pexpect.EOF` among the patterns turns
   the `RunEnded` of the end of the run into a return: what is after the cursor, `rstrip()`ped as
   pytest-embedded does, or whole with `return_what_before_match`; the cursor moves to the end.
   `description` is the patterns' `repr`, ` or ` between them, then ` on the console`, which
   `NeverHappened` and `RunEnded` quote.
   `console.line(pattern)` and `console.lines(...)` read `board.console_lines`, a `ConsoleLines`
   that the backend feeds with every `console` message's time and bytes: it gathers the bytes up
   to each `\n` and appends a `ConsoleLine(Duration(t), text)`, `t` being the time of the message that
   carried the line ending, `text` decoded as UTF-8 with replacement, its `\r\n` or `\n` and
   the colour codes `\x1b[…m` taken out (`COLOUR`). A line not ended stays out. `line` returns a
   `LineCondition`, which keeps the number of lines when it was made and, when called, searches
   those after it with the compiled pattern (`line_pattern`: text, or a compiled text pattern
   as it is) and returns the first match as a `ConsoleLine` with its `match`, then starts its next look
   after that line; a look that finds none moves its start past the lines it saw. Its `repr`,
   `a console line matching {pattern!r}`, is
   what `board.wait_until` names it by, as an instance has no `__qualname__`. `lines(pattern=None,
   *, since=None)` filters the lines by `line.at >= since` and by the pattern. Neither moves
   `expect`'s cursor.
10. **`gnss` fixture** returns `board.uart("gnss")`, the `Gnss` the link carries for `uart.gnss`,
   a `Uart` with the receiver model's calls. A profile without the route makes `uart` raise
   `BackendError`, which goes through `backend_failed`. `Uart.replay(path)` is in
   [replay-technical.md](replay-technical.md#data-flow), `Uart.tap(path)` in
   [run-report-technical.md](run-report-technical.md#data-flow); before either makes anything it
   calls the backend's `asked(Request(...))`, which refuses a source or a tap after power-on or one
   no backend gives, and skips the test when this backend does not give it. Each model call
   (`fix`, `move`, `stand_still`, `degrade`, `lose_fix`, `go_silent`, `resume`, `refuse`,
   `answer_after`) goes through
   `Gnss._tell(call, step)`: `call` on the route's source when it is a `GnssReceiver` already; a
   `SourceError` when it is a replay, a real device or a model of the test's; otherwise `_ask("model")` first, the same `asked` check
   with `Request("uart.gnss", source="model")`, then `call` on a new `GnssReceiver(now, world, baud=wire.baud)`,
   which becomes the source of kind `model`, its `source_detail` `a GNSS receiver`, only once
   `call` has returned, so a refused first call leaves the route without a source. Each call that
   succeeds goes into the `RunLog` as a step of the test at the board's time, as
   `uart.gnss.move(heading=NORTH, speed=m_s(10))`; the steps of `fix` and `degrade` show `systems`
   in place of `satellites` when the test gave them, and `fix`'s shows `satellites=8` when it gave
   neither. `position`, `casic_frames` and `receiver()` read
   the receiver and make none: without one they raise `SourceError`. `now` and `world` are the backend's, the
   held clock's time and the world's time at power-on
   ([models-technical.md](models-technical.md#data-flow)).
11. **`lines` fixture** returns `board.lines`, the one `Lines` the link carries for every
   `[lines.<role>]` set of the profile, named `lines` on the link; a profile without lines makes
   `board.lines` raise `BackendError`, which goes through `backend_failed`. `Lines` is a `BoardLink`
   `Interface` without a `wire`: its `pins` are the lines' GPIOs, which the link watches.
   `drive(line, level)` and `release(line)` take a GPIO number or `<role>.<line>`, read the board's
   time from `now()`, the backend's `HeldClock.now` (0 before power-on and until the first turn),
   and, under the interface's lock, append a `LineEvent(Duration(t), name, pin, "test", level)` and
   queue `(t, pin, level)`, `None` for a release. A drive to the level the test drives already, or a
   release of a line it does not drive, does neither. The link asks `inputs(now)` in every turn,
   after the UARTs' outputs: in the run's first turn a `gpio_in` at `now` with every pulled line at
   its pull (`PULLED`, `up` 1 and `down` 0), then each queued change, stamped `max(t, now)` so that
   one asked for after its turn goes out in the next: a `gpio_in` with its level, a `gpio_in` with
   the pull for the release of a pulled line, a `release` for any other. The chip knows only its own
   pulls: a `release` puts the pad back to them (`release_input`, `esp32/src/periph.rs:426-431`), so the
   board's pull is a level the harness drives, and, as an external level, it wins over the chip's
   pulls (`Gpio::resolve`, `esp-periph/src/gpio.rs:119-129`); what the firmware reads back
   from a pad it drives itself depends on the chip: on the classic ESP32 its own output, as
   `ClassicGpio::pad_level` prefers `driven`, an open-drain one that is HIGH included; on the S3, the
   C3 and the C6 the level the harness drives, over any output (`Gpio::resolve`). `Lines` counts the
   line as the firmware's on every chip. The link calls `driven(t, changes, enabled)` on `gpio_out`:
   `Lines` keeps each pin's last reported pad level and counts a line as the firmware's while its
   bit is in `enabled` or its pad is reported at 1, since a pad a peripheral drives through the GPIO
   matrix may have no bit in `GPIO_ENABLE` and an undriven pad is reported at 0 (protocol 5.4). A
   change of that state, a level or `None`, appends `LineEvent(Duration(t), name, pin, "firmware",
   level)`, and `level(line)` returns it. With the backend's `RunLog`, every call of `drive` and
   `release` is a step of the run, and every change of the firmware's an entry
   ([run-report-technical.md](run-report-technical.md#data-flow)). `Lines` without an attached
   model declares no `latency` and no `quiet_until`: a change of the firmware's takes no turn
   of its own, and the test sees it at the next turn the clock lets the run take.
12. **`sd_card` fixture** returns `board.sd_card`, the `SdCard` of the profile's `[sd_card]`
   slot; a profile without one makes it raise `BackendError`, through `backend_failed`.
   `SdCard.insert(image)` refuses a slot that holds a card, then calls the backend's
   `asked(Request("sd_card", source="model"))`, then resolves `image` against `directory`, the
   test file's, and checks with `stat` that it is a file of a whole number of `UNIT`s (512 KiB),
   at least one and at most `MAX_SIZE` (2 TiB), and with `os.access` that it can be read and
   written, and that no route replays from it or is tapped into it
   ([run-report-technical.md](run-report-technical.md#data-flow)). It claims the absolute path in
   `files` as `("card", "sd_card")` and keeps it in `image_path`; `SdCard.remove()` calls
   `asked` the same way, so that it skips where `insert` does, then refuses an empty slot,
   releases the claim and sets `image_path` to `None`.
   Before power-on that is all: `runner_command` turns the slot into `--sd-spi`, and
   `image_path`, when there is one, into `--sd-rw`
   ([esp32sim-backend-technical.md](esp32sim-backend-technical.md#data-flow)).
   Once the run has started (`started()`), with the supply on or off, each call also queues `SdCardChange(now(), image)`, `image`
   the path as a string or `None`, and logs its step at `now()` rather than at 0. `SdCard` is a
   `BoardLink` `Interface` named `sd_card` with no wire and `card_slot` true: `inputs(now)` hands
   the queued changes to the link, stamped no earlier than `now`, and keeps them in order as
   sent; `card_changed(t, image, error)`, for each `sd_card_ack`, takes the oldest sent change and
   appends it to `refused` and raises `LinkError` when the runner refused it (`error`), and
   otherwise appends `CardChange(t, Path(image) or None)`, what the runner says the slot holds, to
   `changes`, raising `LinkError` after that when it names another image than the test asked for
   ([protocol 5.19](../protocol.md#519-sd_card-and-sd_card_ack-ext-106)). The test thread queues
   and the link thread takes under one lock.
   `insert` also keeps the card's size in blocks, which `fail`, `delay` and `observe` check
   `blocks` against
   ([the SD card's fault rules](#the-sd-cards-fault-rules)).

`Board.flash()` is abstract, as `Board.nvs(namespaces, partition="nvs", *, merge=False)` and
`Board.write_partition(name, data, *, offset=0)` are: `Esp32Sim.flash` reads the runner's flash and
`Esp32Sim.nvs` and `Esp32Sim.write_partition` write it, before the first power-on or with the supply
off ([flash contents](flash-contents-technical.md)); `Serial.flash`, `Serial.nvs` and
`Serial.write_partition` skip. `BoardOff`, in `esp32tl/interfaces/__init__.py`, also covers `nvs`
and `write_partition` on a board that is on. The interface imports `FlashSnapshot` and `Namespaces` by name from `esp32tl.flash`,
because inside the class `flash` is the method.

`Console.tap` delegates to the backend's `tap_console`. Both backends reuse `Uart.tap`'s file
checks for a console-only route and include it in teardown and the no-power-on guard. Serial's
console properties drain the reader queue before returning; waits also drain before checking
conditions, so `Console` uses the same matching and line logic on both clocks.

### Modem fixture and GPIO model responses

`pytest_plugin.modem` returns the backend's `interfaces.modem.Modem` for `uart.modem`. On serial,
model, replay and tap requests skip through the UART capability check. On esp32sim its first
model call selects `sources.model.modem.Modem`; the existing source and
tap checks still apply. See [modem-technical.md](modem-technical.md) for the AT parser and report.

`Lines.attach` reserves a model output and installs a callback for each firmware input it watches.
`driven` collects callbacks under the line lock and invokes them after releasing it; the modem can then
queue RI with `model_drive` without a lock cycle. `quiet_until` names the earliest pending model
change, and `inputs` sends only those due, recording `LineEvent`s with `by="model"`. A new model
change replaces a pending response on the same pin, allowing the test to cancel an RI transition
before it reaches the wire. `events` returns chronological snapshots.
A line reserved for a model rejects direct test drive/release. While the modem is attached,
`Lines.latency()` is 1,000,000 ns, bounding GPIO replies as well as UART replies. With no model,
the existing no-latency behavior and board pulls are unchanged.

## History views

`esp32tl/interfaces/history.py` implements the `Sequence[T]` returned by history properties.
Reading a property or its length takes constant time. Indexing reads one record, optionally
projected at that index. Slicing copies the selected records, and iteration takes a snapshot.
The SD card, Wi-Fi and modem supply their writer's lock for these reads.

## Interfaces

| Name | Kind | What |
|---|---|---|
| `--esp32tl-backend NAME` | option | Choices `list(SERVICES)`; default unset, esp32sim only |
| `--esp32tl-show-run` | option | `store_true`; the run on the board's clock in the report section of every test that uses `board`, also one that passed |
| `app_recording(path)` | marker | One positional path, relative to the test file or absolute; on serial checks the recording app hash before port setup; ignored on esp32sim |
| `app_path(path, build_dir="build")` | marker | One positional path, relative to the test file's directory; default that directory. The optional build path, an ESP-IDF or a PlatformIO build directory ([builds](builds-technical.md)), is relative to the app or absolute |
| `board_profile(name)` or `board_profile(path=...)` | marker | One bundled name or a local string/`Path` relative to the test file's directory; mixing them is a collection error ([board-profiles-technical.md](board-profiles-technical.md#interfaces)) |
| `board(request, app_path, build_dir, msg_queue, _meta)` | fixture, function scope | Yields an `Esp32Sim` or `Serial`; closes it at teardown, then adds its backend-specific report section and JSON property. Its methods (`power_on`, `wait`, `wait_until`, `now`, `utc`, `report`, `properties`) are in [esp32sim-backend-technical.md](esp32sim-backend-technical.md#interfaces) and [serial-backend-technical.md](serial-backend-technical.md#interfaces) |
| `console(board)` | fixture, function scope | Returns the cached `board.console` |
| `gnss(board)` | fixture, function scope | Returns `board.uart("gnss")`, a `Gnss` |
| `lines(board)` | fixture, function scope | Returns `board.lines` |
| `modem(board)` | fixture, `esp32tl/pytest_plugin.py` | The profile's `uart.modem`, a `Modem`; see [modem-user.md](modem-user.md) |
| `Modem(name, wire, *, clock, directory, now, lines, world=..., pins, asked=..., log=None, files=None, bridging=..., test_error=...)` | class, `esp32tl/interfaces/modem.py`, a `Uart` | Model calls, state properties and command history: [modem-technical.md](modem-technical.md#interfaces); `refuse_ppp(stage)` and `accept_ppp()` go to the model through `_tell` as the other calls do ([a refused negotiation](modem-technical.md#a-refused-negotiation)). `clock` the argument is the recordings' clock, read as `Uart.recording_clock`; `clock` the method is the modem's own, with `clock_not_set` and `clock_set_by_network`. `bridging` goes to the `Internet` that `network()` makes, which calls it before a bridge ([network](network-technical.md#the-bridge)); it does nothing by default. `test_error` goes to it too, and from it to its `HttpServer`: it takes the exception of an HTTP handler ([network](network-technical.md#a-handler-of-the-tests)); by default `esp32tl.net.handlers.reraise`, and the esp32sim backend gives `HeldClock.fail` |
| `Lines(board, lines, now, log=None)` | class, `esp32tl/interfaces/lines.py`, a `BoardLink` `Interface` named `lines` | The `[lines.<role>]` sets `lines` of the profile named `board`, the board's time from `now()`, in nanoseconds, and the `RunLog` it writes to, if any. `drive(line, level)`, `release(line)`, `level(line)` (`int \| None`), `events()` (`list[LineEvent]`), `next_change(line, level="any", *, by="firmware")` (`Condition[LineEvent \| None]`); model attachment via `attach(owner, *, output, watch, latency)`, `watch` mapping each line's name to its callback, and `model_drive(owner, line, t, level)`; for the link, `pins`, `inputs(now)`, `driven(t, changes, enabled)`, `quiet_until()` and `latency()` |
| `LineEvent(t, name, pin, by, level)` | frozen dataclass, `esp32tl/interfaces/lines.py` | `t` a `Duration`, an instant of the board's time, `name` as `modem.ri`, `by` `"firmware"`, `"test"` or `"model"`, `level` 0, 1 or `None` |
| `PULLED` | `dict`, `esp32tl/interfaces/lines.py` | `{"up": 1, "down": 0}`: the level a board's pull gives an undriven line |
| `sd_card(board)` | fixture, function scope | Returns `board.sd_card` |
| `card_cache(request)` | fixture, session scope | A `CardCache` on `config.cache.mkdir("esp32tl-card-cache")`, or on a `TemporaryDirectory` of the session under `-p no:cacheprovider`, with `card_cache_limit(config)`, and the running test's board from `config.stash[RUNNING_BOARD]`, which `board` sets and removes |
| `CardCache(directory, limit, board)` | class, `esp32tl/interfaces/card_cache.py` | `get(name)` a `CardImage` or `None`; `put(name, image)`; `limit` in bytes; `board` a callable, the running `Board` or `None` |
| `clone(source, target)`, `allocated(path)` | functions, `esp32tl/interfaces/card_cache.py` | The new file `target`, which reads as `source` and shares no write with it, mode `0o600`; `st_blocks * 512` |
| `CARD_CACHE_MIB` | `int`, `esp32tl/interfaces/card_cache.py` | 4096, the default of `esp32tl_card_cache_mib` |
| `Board.i2c(bus)` | abstract method, `esp32tl/interfaces/board.py` | The profile's `[i2c.<bus>]`, an `I2cBus`; esp32sim and serial raise `BackendError` for a bus the profile does not have |
| `I2cBus(bus, route, *, asked=..., log=None, now=..., started=..., ended=...)` | class, `esp32tl/interfaces/i2c.py`, a `BoardLink` `Interface` named `i2c.<bus>` with no wire and `i2c_bus` `(route.sda, route.scl)` | `device(address, *, pointer=1, contents=b"")` an `I2cDevice`, `devices`; for the backend, `runner_args()` (the `--i2c-device` arguments, with a contents file in its temporary directory for a device whose declared bytes are not all zero), `power_off(t)`, `power_on(t)`, `close()`, `report()` and `properties()`; for the link, `inputs(now)` and `i2c_transfer(message)` |
| `I2cDevice` | class, `esp32tl/interfaces/i2c.py` | `bus`, `address`, `pointer`, `name` (`i2c.main 0x20`), `size`; `writes` and `reads` (`History` views of `I2cWrite` and `I2cRead`), `next_write(register=None)` (`Condition[I2cWrite \| None]`, a `FirstFrom`), `contents(register, length=1)`, `set(register, data)` |
| `I2cWrite(at, register, data)`, `I2cRead(at, register, data)` | frozen dataclasses, `esp32tl/interfaces/i2c.py` | `at` a `Duration`, `register` an `int` or `None`, `data` `bytes`; `I2cRead.length` is `len(data)` |
| `Board.display` | property, `esp32tl/interfaces/board.py`, through the abstract `_get_display()` | The panel on the chip's RGB interface, a `Display`; esp32sim skips on a chip other than the S3, serial everywhere |
| `Display(frames, read)` | class, `esp32tl/interfaces/display.py` | `frames` (a `Sequence[DisplayFrame]` the backend gives, a `History` on esp32sim), `next_frame()` (`Condition[DisplayFrame \| None]`, a `FirstFrom`), `image()`, which calls `read` |
| `DisplayFrame(at, width, height, digest)`, `DisplayImage(width, height, rgb565, digest)` | frozen dataclasses, `esp32tl/interfaces/display.py` | `at` a `Duration`, `digest` 16 lowercase hexadecimal digits; `DisplayImage` refuses `rgb565` of other than `width * height * 2` bytes (`ValueError`), keeps it out of its `repr`, and has `pixel(x, y)` and `save_png(path)` |
| `rgb888(value)`, `png(width, height, rgb565)` | functions, `esp32tl/interfaces/display.py` | An RGB565 value as 8-bit `(r, g, b)`, each channel's top bits repeated into its low ones; the bytes of a PNG, 8-bit RGB, filter type 0 on every row, one `IDAT` from `zlib.compress`, through a cached table of the 65,536 values |
| `Board.app_sha256` | abstract property, `esp32tl/interfaces/board.py` | The app image's SHA-256, from `app_image_sha256`, or `None` when the build has none: `CardCache`'s key |
| `SdCard.owned_image()` | method, `esp32tl/interfaces/sd_card.py` | A `CardImage` with nothing at its path yet, in the slot's temporary directory |
| `fat32_clusters(size_mb, cluster_kb)` | function, `esp32tl/interfaces/sd_card.py` | The clusters of a FAT32 file system on a whole card, with FATs just long enough, as mformat makes them |
| `BUILD_MAX_MB`, `CLUSTER_KB`, `FAT32_FROM_MB`, `FAT32_CLUSTERS` | `esp32tl/interfaces/sd_card.py` | 1048576; 1 to 64 in powers of two; 512; 65525 to 268435445, from Microsoft's FAT specification |
| `SdCard(route, *, directory, asked=..., log=None, files=None, now=..., started=..., ended=...)` | class, `esp32tl/interfaces/sd_card.py`, a `BoardLink` `Interface` named `sd_card` with no wire and `card_slot` true | The `sd_card` slot on `route` (an `SdCardRoute`): attributes `name` (`"sd_card"`), `route`, `directory`, `asked`, `log` (the `RunLog` its steps go to), `files` (shared with the routes), `image_path` (`None` while the slot is empty, else the image's absolute `Path`, as the test last put it), `changes` (`Sequence[CardChange]`, acknowledged), `held` (the image the run has: after the last acknowledged change, else the one at power-on, which the first change with the board on keeps), `not_reached` (`list[CardChange]`, sent or queued and not acknowledged, at the instants the test made them), `refused` (`Sequence[CardChange]`, the change the runner refused, with the image the test asked for); `insert(image)` and `remove()` return the image's path. `now` is the board's clock and `started` whether the run has started, `0` and `False` by default. `ended` says whether the run is over, `False` by default: `fail(op, *, count=None, blocks=None)`, `delay(op, by, *, count=None, blocks=None, on_power_loss="new")` and `observe(op, *, count=None, blocks=None)` return a `CardFault`, with `clear_faults()`, `faults` and `faulted`; `report()` and `properties()` for the run's report |
| `CardChange(t, image)` | frozen dataclass, `esp32tl/interfaces/sd_card.py` | What the slot held from `t`, in nanoseconds, after a change made with the board on: the image's `Path`, or `None` |
| `CardFault`, `FaultedOperation` | classes, `esp32tl/interfaces/sd_card.py` | A rule (`id`, `at`, `op`, `action`, `delay`, `count`, `blocks`, `on_power_loss`, `call`, `cleared_at`, `hits`, `active`, `clear()`) and an operation it met (`at`, `fault`, `op`, `blocks`, `action`, `delay`, `written`, `power_loss`), a frozen dataclass whose `power_loss` the slot alone sets, later |
| `UNIT`, `MAX_SIZE` | `int`, `esp32tl/interfaces/sd_card.py` | 524288: an SD card image is a whole number of them; 2^41, the most it may be |
| `BLOCK`, `MAX_DELAY` | `int`, `Duration`, `esp32tl/interfaces/sd_card.py` | 512, the block the rules count in; 10 s, the longest delay (`SD_DELAY_MAX` of `esp32tl.link.protocol`) |
| `wifi(board)` | fixture, function scope | Returns `board.wifi` |
| `bt(board)` | fixture, function scope | Returns `board.bluetooth`; a `BackendError`, as for a build with no ELF, fails the test as `esp32sim: {error}` without a traceback, as `gnss` does |
| `Bluetooth(*, asked=..., log=None, address=ADDRESS, latency=LATENCY_NS, directory=None, files=None, chip="esp32")` | class, `esp32tl/interfaces/bluetooth.py`, a `BoardLink` `Interface` named `bluetooth`, with no wire and `bluetooth` true | The firmware's controller, a `GuestController` of `chip`, on `air`, an `Air` on the board's clock made by `use()`, which calls `asked(Request("bluetooth", source="model"))` once and sets the air's `log` to the run log; `add_elf(path)`, the ELF of another image the firmware may boot, kept in `elfs`; `used`, `controller`; `supply(on)`, `chip_reset(t)`; the counts, `unknown_commands()`, `devices()`, `report()`, `properties()`, `close()`. For the link: `receive`, `arrive`, `poll`, `quiet_until`, `latency`, as [bluetooth-peer-technical.md](bluetooth-peer-technical.md#data-flow) (item 12) has them. Its `latency`, `LATENCY_NS`, 100 µs, bounds the runner's slices only with Wi-Fi on ([protocol 6.1](../protocol.md#61-how-the-runner-meets-the-block-point)) |
| `Wifi(*, now, world=..., asked=..., log=None, bridging=..., test_error=...)` | class, `esp32tl/interfaces/wifi.py`, a `BoardLink` `Interface` named `wifi`, whose `arrive` reaches its network, with no wire and `ethernet` true | The chip's Wi-Fi air. `station(ssid, *, password=None, mac=None)` returns an `Internet(link="station")` joining the device's SoftAP, or after `access_point` a `Presence`; `station_off()`, `station_on()` switch that one. `access_point(ssid, *, password=None, channel=6, bssid=None)` returns the `Internet(now, world, link="ethernet")` behind it and starts it at 0; `nearby(ssid, *, channel=1, rssi=-60, secure=True, bssid=None)`; `access_point_off()`, `access_point_on()`; `network`, `on_air`, `configuration` (`AccessPoint \| StationConfig \| None`), `around` (`tuple[Nearby, ...]`), `events` (`Sequence[AirEvent]`); `runner_args()`, the runner's `--wifi` and `--wifi-nearby`, `--wifi-sta`, or all three; `report()` and `properties()`. For the link: `receive(t, direction, frame)` is the network's while it is active, `arrive(now)` and `poll(now)` the network's off the air too, so its broker's keepalive runs, `inputs(now)` the switches as `WifiAp` and `WifiSta`, `quiet_until()` the network's, `latency()` `LATENCY_NS` (1 ms) once a virtual radio role is configured. `asked(Request("wifi", source="model"))` is called by `access_point` and `nearby`, and by `station` with `role="station"`, which the esp32sim backend looks up in its `CHIP_GAPS` ([esp32sim-backend-technical.md](esp32sim-backend-technical.md#data-flow)). `bridging` and `test_error` go to the network, as the `Modem`'s do |
| `AccessPoint(ssid, password, channel, bssid)`, `Nearby(ssid, channel, rssi, secure, bssid)`, `AirEvent(t, on)` | frozen dataclasses, `esp32tl/interfaces/wifi.py` | What the test gave; `spec()` is the runner flag's value. `AirEvent.t` in nanoseconds of the board's time |
| `Console(board)` | class, `esp32tl/interfaces/console.py` | `expect(pattern, timeout=30, *, return_what_before_match=False)`, `expect_exact(...)` with the same arguments, `timeout` a `Duration` or a number of seconds; `line(pattern)`, `lines(pattern=None, *, since=None)`, `tap(path)`, `write(data: bytes \| str)` and `sendline(line: bytes \| str)`; input requires the backend's `write_console(data: bytes)` method. `board` is a `Clocked`: `console_output`, `console_lines` and `wait_on_clock(condition, within, description)`, `within` a `Duration` |
| `ConsoleLine(at, text, match=None)` | frozen dataclass, `esp32tl/interfaces/console.py` | A console line: `at` a `Duration`, `text` a `str`, `match` an `re.Match[str]`, left out of comparisons; `line[group]` is `match[group]`, a `TypeError` without a match |
| `ConsoleLines()` | class, `esp32tl/interfaces/console.py` | `feed(t, data)`, `lines`: the console cut into `ConsoleLine`s |
| `ConsoleInput(name, wire, *, pinless=False, ...)` | class, `esp32tl/interfaces/console.py` | The esp32sim backend's console input on the link, a `Uart`: on `wire`'s RX pin as `uart_rx`, or with `pinless=True` and `wire` `None`, `Interface.pinless_console` true, as `console_rx`: the USB-Serial/JTAG controller's, or UART0's on a chip whose `boards.Chip.uart_pins` is false (the ESP32-P4 and the ESP32-S31). `Uart` takes `wire` `None` for it |
| `Condition(find, description, service=None, waiting=None)`, `condition(find, description, *, service=None, waiting=None)` | frozen generic dataclass and its constructor, `esp32tl/interfaces/condition.py`, exported as `esp32tl.Condition` and `esp32tl.condition` | A described condition: called, it calls `find`; `repr` is `description`, which `board.wait_until` names it by because an instance has no `__qualname__`; `__bool__` raises `TypeError("call the condition {description!r} with (), or pass it to board.wait_until")`, or `call the {service} condition` with a `service`. `waiting`, when given, is called by a wait that times out, and its clause, unless `None`, goes into `NeverHappened` and the wait's log line (`waiting(condition)`, below). `__post_init__` refuses with `TypeError` a `find` that is not callable (`condition: find is {find!r}, not a function of no arguments`), a `description` that is not non-empty `str` (`condition: description is {description!r}, not text naming the event`), an empty or non-`str` `service` (`condition: service is {service!r}, not text naming it`) and a `waiting` that is not callable (`condition: waiting is {waiting!r}, not a function of no arguments`). The MQTT, HTTP, DHCP, TCP and TLS conditions, `OutputLine.is_on` / `is_off` / `next_change` and `Lines.next_change` are instances; the TCP conditions and `HttpExchange.response` give `TcpConnection.unanswered` as `waiting` |
| `waiting(condition)` | function, `esp32tl/interfaces/condition.py`, not exported | What `condition.waiting()` returns for a `Condition` that has one, else `None`, for any other callable too. Both backends' `wait_until` call it once, in the test's thread, once their deadline has passed, `HeldClock` outside its lock, and keep what it returned in `NeverHappened.why`, from which the log line takes it |
| `LineCondition(lines, pattern)` | class, `esp32tl/interfaces/console.py` | What `console.line` returns: called, the first matching `ConsoleLine` since it was made, or since the last it found, or `None` |
| `DEFAULT_TIMEOUT` | `int`, `esp32tl/interfaces/console.py` | 30: an expect's `timeout`, in seconds of the board's time |
| `Gnss(name, wire, *, clock, directory, now, world, asked=..., log=None, files=None)` | class, `esp32tl/interfaces/gnss.py`, a `Uart` | `fix(at, *, hdop=0.9, satellites=None, systems=None)`, `move(*, heading, speed)`, `stand_still()`, `degrade(*, hdop=None, satellites=None, systems=None)`, `lose_fix()`, `go_silent()`, `resume()`, `position`, each the `GnssReceiver`'s; `receiver()` the receiver, made by the first call that succeeds |
| `Uart(name, wire, *, clock, directory, asked=..., log=None, files=None)` | class, `esp32tl/interfaces/uart.py`, a `BoardLink` `Interface`, whose `arrive` reaches a source with that method, the network behind the modem | `uart.<role>` and its source: attributes `recording_clock` (the backend's `clock`, or what it returns when that is a callable), `directory`, `asked`, `log`, `files` (the files the run replays from and taps into, shared by the backend's UARTs), `source`, `source_kind` and `source_detail` (`None` until given, then the source, `"replay"`, `"model"` or `"real"`, and the path as the test gave it, the port, or `a GNSS receiver`), and `tapped` (`None`, then the `Tap`); `replay(path)` returns the `Replay`, `real(port)` the [`Real`](real-source-technical.md), `model(source)` the `source`, `tap(path)` the `Tap`. `model(source)` refuses with `TypeError` an object without one of the four methods, or with one that cannot be called, naming them, before it asks anything; then asks `Request(name, source="model")`, and gives the source of kind `model` whose `source_detail` is its class's name, logged as `{name}.model({class})`. `source` stays what the test gave; the route calls `_driving`, a property, the same object, or, made again whenever `source` is another object, for a `Model` (`esp32tl/sources/model/__init__.py`) its `in_nanoseconds(source, name, LinkError, rates=True)`, which converts each time at the edge, passes `(Duration, bytes, baud)` triples on, and refuses what is not a pair or a triple of its kind with a `LinkError` the link's `calling` lets through as it is. The checks of order stay the link's, one set for both kinds: `Uart.instant(t)`, the `Interface` hook the link writes the times of its errors with, gives `str(Duration(t))` while the source is a `Model`, and nanoseconds otherwise, so the link's `sent bytes stamped …` and `is quiet until …` errors speak in the model's unit. `recorded_source()` is `model:{source_detail}` for a source of kind `model`; `Gnss` and `Modem` override it with `model:gnss` and `model:modem` for their own models only, by type. `transmitted(t, baud, data)`, the link's hook before `receive`, goes to a `RateBound` source, as a `Real`, which refuses a baud its port cannot carry, or a model with `transmitted(at, baud)`; the tap and the `RunLog` still get `data` when it raises. `configured(t, baud, transmits, receives)` goes to a `Configured` source, and `frame_errors(t, count, baud)` to a `TakesFrameErrors` one, whose presence is `takes_frame_errors`, the `Interface` property the link asks before it fails the run on a `frm_err`. `chip_reset(t, boot)`, which `Esp32Sim._reset` calls at each `reset` of the runner's ([when](esp32sim-backend-technical.md#models-that-hear-of-a-reset)), goes to a source whose `chip_reset` can be called, `callable(getattr(source, "chip_reset", None))`: a method `__getattr__` gives counts, an attribute that cannot be called does not. `HearsResets` is the protocol of such a source, and not `runtime_checkable`; `boot` is annotated `"esp32tl.Boot"`, the public name, because `esp32tl/interfaces/board.py`, which defines it, imports this module. `RateBound`, `Configured`, `TakesFrameErrors`, `Supplied` and `Arriving` are `runtime_checkable` protocols, so `isinstance` asks only whether the method is there: a `Model`'s adapter has a method only when the model has it (`in_nanoseconds`). An output may be a `(t, bytes, baud)` triple, which the tap and the `RunLog` record without its rate. Without a source it hears everything and says nothing; with one, `quiet_until` and `latency` are the source's, and `receive` and `poll` return the source's outputs, read into a list. Every byte heard and every output goes to the tap and the `RunLog`, when there are. `asked(request)`, a `Request` of `esp32tl.boards.capabilities`, is called before a source or a tap is made, and refuses it by raising |
| `Model`, `Timed`, `TimedAtRate`, `InNanoseconds`, `in_nanoseconds(model, name, fail, *, rates=False)` | class, alias, alias, class, function, `esp32tl/sources/model/__init__.py` | A model of the test's in `Duration`s, an `ABC` whose `receive(at, data)`, `poll(now)`, `quiet_until()` and `latency()` are abstract; `Timed` is `tuple[Duration, bytes]`, `TimedAtRate` `tuple[Duration, bytes, int]`, an output at its own line rate. `in_nanoseconds` wraps one as a `Source` in nanoseconds, of a class with each optional method the model has (`supply`, `chip_reset`, `transmitted`, `configured`, `frame_errors`), so that `Supplied`, `RateBound`, `Configured`, `TakesFrameErrors` and `Uart.chip_reset` find them; with `rates`, a `Uart`'s, it passes triples on; what is not of its kind it refuses with `fail(message)`, named `name`, and what the model raises it lets through. Detailed in [models-technical.md](models-technical.md#interfaces) |
| `Source` | protocol, `esp32tl/interfaces/uart.py` | `receive(t, data)`, `poll(now)`, `quiet_until()`, `latency()`: what drives a `Uart`; `receive` and `poll` return `Output \| OutputAtRate` (`esp32tl/link/boardlink.py`), `(t, bytes)` pairs or `(t, bytes, baud)` triples. `Uart.model` checks a source against `SOURCE_METHODS`, with `callable(getattr(source, name, None))` for each, not their signatures: a method `__getattr__` gives counts, an attribute that cannot be called does not. It is not `runtime_checkable`: since Python 3.12 that `isinstance` asks only whether the attributes exist |
| `SourceError` | exception, `esp32tl/interfaces/__init__.py` | A source or a tap after power-on, a second one on a route or in the slot, one no backend gives, an image the card cannot hold, or a second access point |
| `BoardOff` | exception, `esp32tl/interfaces/__init__.py` | A wait, an expect, `now` or `utc` before `power_on()`, a second `power_on()`, or an I2C device's `set` with the board's supply off |
| `RunEnded` | exception, `esp32tl/interfaces/__init__.py` | The run ended while the test waited |
| `NeverHappened(message, why=None)` | `AssertionError`, `esp32tl/interfaces/__init__.py` | A condition or a pattern that did not come within its time; `why` is what the condition's `waiting` said, also in `message`, or `None` |
| `SERVICES` | `dict[str, str \| None]`, `esp32tl/backends/__init__.py` | Backend name to the `embedded_services` it runs under, in parametrisation order; `None` is no service, pytest-embedded's base `Dut`. Now `{"esp32sim": None}` |
| `DEFAULT_TIMEOUT` | `int`, `esp32tl/pytest_plugin.py` | 600: the wall-time timeout, in seconds, of a test that uses `board` |
| `timeout_configured(config)` | function | Whether the session sets pytest-timeout's timeout, or pytest-timeout is not loaded |
| `CALL_SAW_RUN_END` | `pytest.StashKey[bool]` | Set on an item whose call failed on `RunEnded` |
| `DID_NOT_PASS` | `pytest.StashKey[bool]` | Set on an item whose setup or call failed, skipped or xfailed |
| `FAILED` | `pytest.StashKey[bool]` | Set on an item whose setup or call failed: its report shows the run |
| `skip_at_the_test(reason)` | function | Raises pytest's skip, reported at the test |
| `backend_failed(error)` | function | Raises the one-line `pytest.fail` for a `BackendError` |

`board` constructs `Esp32Sim` for every parameter and asserts that the parameter is its name: a
second entry in `SERVICES` without a change to `board` fails that assertion.

## Configuration

| Setting | Default | Read by |
|---|---|---|
| `--esp32tl-backend` | unset: `esp32sim` | `pytest_generate_tests` |
| `--esp32tl-show-run` | unset: the run only for a test that failed | `board`'s teardown |
| `app_path` marker | `esp32tl_app_path` with `esp32tl_build_dir`, else the test file's directory | `pytest_generate_tests` |
| `board_profile` marker | `esp32tl_board_profile` or `esp32tl_board_profile_path`, else `esp32-devkitc` (`DEFAULT_PROFILE`) | `pytest_generate_tests`, `board` |
| `esp32tl_app_path`, `esp32tl_build_dir`, `esp32tl_board_profile`, `esp32tl_board_profile_path` ini options | `""`: unset | `pytest_configure` (`project_defaults`), then `pytest_generate_tests` |
| `esp32tl_card_cache_mib` ini option | 4096 (`CARD_CACHE_MIB`), the tool's choice | `pytest_configure`, which checks it, and `card_cache` |
| `esp32tl_instruction_budget` ini option (`INSTRUCTION_BUDGET`) | `""`: no budget | `pytest_configure` (`instruction_budget_option`), which checks it and keeps it in the config's stash under `BUDGET`; then `board`'s teardown |
| `instruction_budget` marker (`BUDGET_MARKER`) | `esp32tl_instruction_budget` | `pytest_collection_modifyitems`, which checks it on every selected test that uses `board`; then `board`'s teardown (`instruction_budget`) |
| `sd_card_stall` marker (`STALL_MARKER`) | none: no stall | `pytest_collection_modifyitems`, which checks on every selected test that uses `board` that it has no argument; then `board`, which hands `Esp32Sim` `sd_card_stall=` (`sd_card_stall`) |
| `esp32tl_watch_resets` ini option (`WATCH_RESETS`) | `false` | `pytest_configure` (`watch_resets`), which checks it and keeps it in the config's stash under `WATCHING`; then `board`, which calls `backend.watch_resets()` after making the backend, before the test's body |
| pytest-timeout's `--timeout`, `PYTEST_TIMEOUT`, `timeout` ini option, `timeout` marker | unset: `DEFAULT_TIMEOUT`, 600 s, for a test that uses `board` | `pytest_collection_modifyitems`, then pytest-timeout |
| pytest-embedded's `embedded_services`, `app_path`, `build_dir` | set per test by the parametrisation | pytest-embedded's fixtures |
| pytest-embedded's `--embedded-services`, `--app-path`, `--build-dir`, `--count` | must be unset (`--count` 1) when a selected test uses `board` | `pytest_collection_modifyitems` |

The marker's `build_dir` keyword defaults to `build`. The plugin resolves it against the app
and parametrises pytest-embedded's `build_dir` fixture with the absolute directory. `board`
passes that same value to `Esp32Sim`, whose `load_app` reads it with `esp32tl.build.load`;
serial's preflight and pytest-embedded's `IdfApp` use it too.
The backend's own environment variables are in
[esp32sim-backend-technical.md](esp32sim-backend-technical.md#configuration).

## Failure modes

| Message | When | Outcome |
|---|---|---|
| `{metafunc.definition.nodeid}: the app_path marker takes one path, and optionally build_dir as a non-empty path, as in @pytest.mark.app_path("../firmware/hello_world", build_dir="build")` | The marker has the wrong number/type of positional paths, an unknown keyword, or a build_dir that is not a non-empty string or Path | Collection error, exit code 2 |
| `{metafunc.definition.nodeid}: {error}` | A `board_profile` marker used otherwise than registered, an unknown bundled name, or a missing/invalid local file; the messages are in [board-profiles-user.md](board-profiles-user.md#when-no-backend-can-give-it) | Collection error, exit code 2 |
| `{metafunc.definition.nodeid}: {error} (from esp32tl_board_profile)`, or `(from esp32tl_board_profile_path)` | The same for the project's default profile, in a test without a `board_profile` marker | Collection error, exit code 2 |
| `ERROR: esp32tl_board_profile and esp32tl_board_profile_path are both set: set the bundled name or the file` | Both profile options are set | Usage error at configure, exit code 4 |
| `ERROR: {option} is {value}, in quotes: write it without them ({option} = {unquoted})`, followed by `; an ini file keeps the quotes` when the value comes from an ini file: a configuration file that is not TOML, and not `-o` (`config.getoption("override_ini")`) | An `esp32tl_*` path or profile option whose value is wrapped in matching quotes | Usage error at configure, exit code 4 |
| `esp32sim: {reason}`, as `esp32sim: uart.gnss takes no replay source on this backend, only model` or `esp32sim: uart.gnss cannot be tapped on this backend` | The test asks a route for a source or a tap the backend's declaration does not give | The test is skipped at the call, reported at the test |
| `--esp32tl-backend: invalid choice: 'NAME'` (argparse's wording around it varies with the Python version) | A name not in `SERVICES` | Usage error, exit code 4 |
| ``ERROR: --{option} is set: esp32tl chooses it for every test that uses `board` (the backend through --esp32tl-backend, the app through the app_path marker or esp32tl_app_path, the build through that marker's build_dir keyword, esp32tl_build_dir or the app's build/ directory)`` | `--embedded-services`, `--app-path` or `--build-dir` set, and a selected test uses `board` | Usage error, exit code 4, no traceback |
| `ERROR: --count is set: esp32tl runs one board in a test` | `--count` other than 1, and a selected test uses `board` | Usage error, exit code 4 |
| `ERROR: the temporary directory {path} is {n} bytes long, and pytest-embedded's sockets need at most {max} on this Python: set TMPDIR to a shorter directory` | `manager_socket()` is longer than 103 bytes on macOS or 107 on Linux, a selected test uses `board`, and the run is not `--collect-only`; `{max}` is what this Python's socket name leaves | Usage error, exit code 4 |
| `ERROR: {item.nodeid}: the {marker} marker reached the test after esp32tl read it, from a pytest.param or a hook: put it on the test, its class or its module` | A selected test that uses `board` carries a board marker from a `pytest.param` or a hook | Usage error, exit code 4 |
| `ERROR: esp32tl_instruction_budget must be a whole number of guest instructions above 0, such as 5_000_000_000, not {raw!r}` | The ini option is not empty and `int()` does not read a number above 0 from it | Usage error at configure, exit code 4 |
| `ERROR: {item.nodeid}: instruction_budget takes a whole number of guest instructions above 0, or None for no budget, not {value!r}`, or `... instruction_budget takes one argument, the whole number of guest instructions or None, not {args!r} {kwargs!r}` | A selected test that uses `board` has an `instruction_budget` marker with a `bool`, a `float`, a number below 1, a keyword, or not one argument | Usage error, exit code 4 |
| `ERROR: {item.nodeid}: sd_card_stall takes no argument, not {args!r} {kwargs!r}` | A selected test that uses `board` has an `sd_card_stall` marker with an argument | Usage error, exit code 4 |
| `the test ran {n:_} guest instructions, over its instruction budget of {budget:_} ({source}): make it cheaper, or raise the budget with @pytest.mark.instruction_budget(N) on the test, or esp32tl_instruction_budget for every test; @pytest.mark.instruction_budget(None) takes it off` | The run's `guest_instructions` is above the test's budget, and no fixture's teardown failed | Error at teardown, after the call's report |
| `the run ended without the runner's stats, so the test's instruction budget of {budget:_} ({source}) cannot be checked` | A test with a budget passed on esp32sim, the runner exited 0 and the link ended without `stats`, and no fixture's teardown failed | Error at teardown, after the call's report |
| `count is above 1: esp32tl runs one board in a test` | The test parametrises `count` above 1 itself, so `dut` is a tuple | Error at setup |
| `esp32sim: {error}` | `Esp32Sim(...)` raised a `BackendError` | Error at setup; messages in [esp32sim-backend-technical.md](esp32sim-backend-technical.md#failure-modes) |
| `esp32sim: the board profile {name} has no uart.gnss; its interfaces are {interfaces}` | The `gnss` fixture on a profile without the route | Error at setup; `board.gnss` raises the `BackendError` in the test body, which fails without the prefix |
| `esp32sim: the board profile {name} has no lines; its interfaces are {interfaces}` | The `lines` fixture on a profile without `[lines.<role>]` sets | Error at setup; `board.lines` raises the `BackendError` in the test body, which fails without the prefix |
| `esp32sim: the test set up the {kind} of {interface} and never called board.power_on(): it ran no firmware`, `the level of {line}` for a line, `a card in sd_card` for a card | A test whose setup and call passed, which gave a source, asked for a tap, drove a line or inserted a card and never powered on | Error at teardown |
| `GPIO {pin} is no line of the board profile {board}; its lines are {name} (GPIO {pin}), ...`, `{line!r} is no line ...`, `{line!r}: the board profile {board} has no lines` | `ValueError` from `drive`, `release` or `level` | Fails the test |
| `lines.drive: level {level!r} is not 0 or 1` | `ValueError` for an integer other than 0 or 1, `TypeError` for what is not an integer | Fails the test |
| `{interface} sent {type} on GPIO {pin}, which another interface is wired to` | An interface's `inputs` returned a `gpio_in`, `release` or `adc` on a pin of another interface's; `Lines` sends only on its own | The link's error: the run ends with `stop`, a waiting test gets `RunEnded`, the teardown `the link failed: ...` |
| `the pins of {interface} hold {pin!r}, not a GPIO number`, `GPIO {pin} is on {interface} and {other}` | `ValueError` from `BoardLink(...)`, for an interface whose `pins` hold something other than a GPIO number, or two interfaces on one pin; a profile cannot give either | Error at setup, with its traceback |
| `esp32sim: the board profile {name} has no sd_card; its interfaces are {interfaces}` | The `sd_card` fixture on a profile without a slot | Error at setup; `board.sd_card` raises the `BackendError` in the test body, which fails without the prefix |
| `the board is off; call board.power_on() first` | `BoardOff` from a wait, an expect, `now` or `utc` before power-on; on esp32sim also from `boots` and `power_off()` (on serial these two skip the test) | Fails the test |
| `the board is on already: call board.power_off() first` | `BoardOff` from `power_on()` on esp32sim with the supply on | Fails the test |
| `i2c.{bus} {address}.set({register}, {data!r}): the board is off, and the device with it: call board.power_on() first` | `BoardOff` from `I2cDevice.set` between `board.power_off()` and the next `power_on()` ([I2C devices](pytest-plugin-user.md#i2c-devices)) | Fails the test |
| `the board is off already: call board.power_on() to switch it on`, `the board is off: board.reset() resets a board that is on` | `BoardOff` from `power_off()` with the supply off, `reset()` with it off ([resets and power cycles](pytest-plugin-user.md#resets-and-power-cycles)) | Fails the test |
| `{interface}: the board is on already: give an interface its source before board.power_on()` (`the board has been on` after `power_off()`), `no backend takes a '{source}' source on {interface}; the sources there are {sources}` | `SourceError` from `Uart.replay`, `Uart.model`, or from the first model call of `Gnss` | Fails the test ([replay-user.md](replay-user.md#when-the-test-gets-it-wrong)) |
| `uart.gnss has its source already: one per test` | `SourceError` from `Uart.replay` on a route with a source, a replay or a model | Fails the test |
| `{interface}.model: {source!r} is not a Source: it has no {methods}` | `TypeError` from `Uart.model` for an object that lacks one of the four methods, or has one that is not callable; nothing is asked of the backend | Fails the test |
| `uart.gnss has a model of the test's: it has no receiver to describe; one source per test` | `SourceError` from a model call, `position` or `receiver()` of `Gnss` after `uart.model(source)` on the route | Fails the test |
| `uart.modem replays a recording: it has no modem to describe; one source per test`, `... has a real device: ...`, `... has a model of the test's: ...` | `SourceError` from a model call, `network()` or a state property (`powered`, `commands`, ...) of `Modem`, through `modem_model()`, on a route with another source, before or after power-on: `network()` refuses before it asks the backend. `Uart._refuse_source(part)` makes this message and the one of `Gnss` above, with `part` `modem` or `receiver` | Fails the test |
| `uart.gnss replays a recording: it has no receiver to describe; one source per test` | `SourceError` from a model call, `position` or `receiver()` of `Gnss` after `gnss.replay` | Fails the test |
| `uart.gnss has no receiver: give it one with gnss.fix(at=...)` | `SourceError` from `Gnss.position` or `receiver()` before any model call | Fails the test |
| `{interface}: the board is on already: tap a route before board.power_on()`, `uart.gnss is tapped already: one tap per test`, `no backend can tap {interface}`, `{interface}: cannot tap into {path}: it is the {kind} of {route}`; `{interface}: cannot tap into {path}: {directory} is not a directory` | `SourceError`, and `FileNotFoundError` for the last, from `Uart.tap`; `{interface}: cannot replay {path}: it is the tap of {route}` or `... it is the card of sd_card` from `Uart.replay` | Fails the test ([run-report-user.md](run-report-user.md#when-the-test-gets-it-wrong)) |
| `sd_card.fail: the slot is empty: insert a card first` (`SourceError`); `sd_card.fail: op {op!r} is not 'read' or 'write'`, `sd_card.delay: op {op!r} is not 'read', 'write' or 'erase'`, `sd_card.delay: a delay of {by}; one is 1 ns to 10 s`, `sd_card.delay: on_power_loss {on_power_loss!r} is not 'new', 'old' or 'unreadable'`, `sd_card.delay: on_power_loss {on_power_loss!r} is for a write, not {op!r}`, `sd_card.observe: op {op!r} is not 'read', 'write' or 'erase'`, `{method}: a count of {count}; it is 1 to 2**63 - 1, or None`, `{method}: blocks {blocks!r}, and the card has blocks 0 to {last}`, `{method}: blocks {blocks!r} is not a non-empty range of step 1` (`ValueError`); `sd_card.delay: by is {by!r}, not a Duration`, `{method}: count is {count!r}, not a whole number`, `{method}: blocks is {blocks!r}, not a block number or a range` (`TypeError`); `{method}: the run has ended: no rule reaches the card any more` (`RunEnded`) | `SdCard.fail`, `SdCard.delay` and `SdCard.observe` refuse the rule before it is given | Fails the test |
| `sd_card has a card already: remove it first`, `sd_card: no image at {path}: {strerror}`, `sd_card: {path} is not a file`, `sd_card: {path} has {size} bytes; an SD card image is a whole number of 512 KiB units`, `sd_card: {path} has {size} bytes; an SD card image is at most 2 TiB`, `sd_card: {path} cannot be read and written: the card writes into it`, `sd_card: cannot hold {path}: it is the {kind} of {interface}` | `SourceError` from `SdCard.insert` | Fails the test |
| `sd_card is empty: there is no card to remove` | `SourceError` from `SdCard.remove` | Fails the test |
| `size_mb must be a whole number from 1 to 1048576 (MiB)`, `cluster_kb must be one of 1, 2, 4, 8, 16, 32, 64 (KiB)`, `a FAT32 card of {size_mb} MiB with {cluster_kb} KiB clusters has {clusters} clusters; FAT32 takes 65525 to 268435445: choose another size_mb or cluster_kb` | `ValueError` from `SdCard.image`, before any file exists | Fails the test |
| `card_cache: {name!r} needs {needed} bytes on disk; the limit is {limit}: raise esp32tl_card_cache_mib` | `SourceError` from `CardCache.put`, a card alone above the limit | Fails the test; nothing evicted, unless the copy came out larger than its source |
| `card_cache: {name!r}: {source} is in the slot of a board that is on: call board.power_off() first`, `card_cache: {name!r}: no image at {source}`, `card_cache: {name!r}: {error}` for an `OSError` | `SourceError` from `CardCache.put` or `get` | Fails the test; a failed `put` leaves no card under that name |
| `card_cache: no board is running: use it in a test that uses board`, `card_cache: the build names no app image to keep a card for` | `SourceError` from `CardCache.get` or `put` | Fails the test |
| `card_cache: a card's name is a non-empty string, not {name!r}` | `ValueError` from `CardCache.get` or `put` | Fails the test |
| `esp32tl_card_cache_mib must be a whole number of MiB, not {value!r}` | `pytest.UsageError` from `pytest_configure` | Exit code 4, before any test |
| `esp32tl_watch_resets must be true or false, not {value!r}` | `pytest.UsageError` from `pytest_configure`, for a value other than `true` or `false` in any case, stripped | Exit code 4, before any test |
| `boot {n} at {at} is {reason}, {idf_reason}: a reset the firmware caused, which board.watch_resets() does not allow; it interrupted {waiting}.`, then ` The console before it:` and the lines, or ` Boot {n - 1} printed no line on the console before it.` | `UnexpectedReset` from a wait or an expect while the test watches resets ([failing a wait at an unexpected reset](pytest-plugin-user.md#failing-a-wait-at-an-unexpected-reset)) | Fails the test |
| The same with `no wait of the test's raised it before the test ended.` in place of `it interrupted {waiting}.` | `board`'s teardown: `backend._unexpected_reset_at_teardown()` returned the error no wait raised, after `close()` and the check for a test that never powered on, and the test's setup and call passed (`DID_NOT_PASS` unset) | Error at teardown; the report shows the run, as for a failed call |
| `sd_card: the runner refused the card at {t} ns: {error}`, `sd_card: the runner says the slot holds {image} at {t} ns, where the test asked for {wanted}`, `sd_card: the runner acknowledged a change nobody asked for` | `LinkError` from `SdCard.card_changed`, the link's `error` | Ends the run; a waiting test gets `RunEnded`, and the test fails at teardown |
| `sd_card: the runner says rule {id} met a {op} as {action}; the test gave it as {call}`, `sd_card: the runner says rule {id} met a {op} as {action}; the test gave no rule {id}` | `LinkError` from `SdCard.sd_op`, the link's `error` | Ends the run; a waiting test gets `RunEnded`, and the test fails at teardown |
| `sd_card: the runner says block {block}, whose write rule {id} delayed, is {left} after a loss of power; the test gave it as {call}`, `...; the test gave no rule {id}`, `...; that is not the last write the rule met` | `LinkError` from `SdCard.sd_lost`, the link's `error` | Ends the run; a waiting test gets `RunEnded`, and the test fails at teardown |
| `{description} did not happen within {within}: waited from {start} to {end} of the board's time`, with `{why}; ` before `waited` when the condition's `waiting` says why | `NeverHappened` from `wait_until` or an expect | Fails the test |
| `the run ended {when} while the test waited {what}: {reason}` | `RunEnded` from a wait or an expect; `{when}` is `at {time}` from the runner's `stats`, `after the turn at {time}` without them, the last held turn being only a bound, or `before its first turn`; `{what}` is `until {time}` or `for {description}`, `{reason}` the backend's ([esp32sim-backend-technical.md](esp32sim-backend-technical.md#failure-modes)) | Fails the test |
| `expect: no pattern to wait for`, `expect: {pattern!r} is not a pattern`, `expect_exact takes text or bytes, not a compiled pattern`, `expect: timeout is {timeout!r}, not a Duration or a number of seconds`, `expect: timeout is {timeout}, less than 0` | `ValueError`, `TypeError` from an expect | Fails the test |
| `console.line: {pattern!r} is not a regular expression on text`, `console.lines: since is {since!r}, not a Duration, as seconds(5)`, `{text!r} was found by no pattern, and has no groups` | `TypeError` from `line`, `lines`, or a `ConsoleLine`'s group | Fails the test |
| `Failed: Timeout (>{timeout}s) from pytest-timeout.` | The test ran out of its wall-time timeout | Fails the test; the teardown ends the runner |
| `esp32sim: {problems}; its output is in {self.dut.logfile}` | `Esp32Sim.close` raised, and the call did not fail on `RunEnded`. `{problems}` is the exit code, the kill or the link's error ([esp32sim-backend-technical.md](esp32sim-backend-technical.md#failure-modes)) | Error at teardown, also after a passing call |

The refusals are raised in `pytest_collection_modifyitems`, not `pytest_generate_tests`: raised
there, a `UsageError` (or `pytest.exit`) is a collection error, with a traceback through pluggy and
exit code 2; here it is one line and exit code 4.

The `app_recording` collection error includes the test id:
`{nodeid}: the app_recording marker takes one path, as in @pytest.mark.app_recording("hello-console.jsonl")`.
Serial checks the explicit port against `ESPPORT`, refuses a separate `flash_port`, and checks
resolved fixtures and cached pytest-embedded options before opening the device.
Serial's port selection and setup failures are listed in
[serial failure modes](serial-backend-technical.md#failure-modes). `Console.tap` raises
`SourceError: this board cannot tap its console` for an external `Clocked` object without
`tap_console`; both shipped backends implement it.

## Tests

`tests/test_pytest_plugin.py`, which runs pytest in a subprocess through `pytester` because
pytest-embedded starts a multiprocessing manager for every session:

- `test_board_is_parametrised_with_the_backend_its_services_and_the_app`: the id
  `test_marked[esp32sim]`, the parameters `("esp32sim", None, <resolved app path>)` with and
  without the marker, and no `callspec` on a test without `board`. It replaces `board` with a
  fixture that returns its parameters (`SHOW_PARAMS`).
- `test_backend_option_takes_a_backend_name_only`: the id with `--esp32tl-backend esp32sim`, and
  the usage error for `qemu`.
- `test_pytest_embedded_options_are_refused_for_tests_with_a_board`: exit code 4, the message, no
  traceback. `test_more_than_one_dut_is_refused`: exit code 4 and the message.
- The temporary directory's length:
  `test_a_manager_socket_is_refused_only_past_the_limit` (the function, at the limit and one past
  it, per platform and per socket name CPython has used),
  `test_a_long_temporary_directory_is_refused_for_tests_with_a_board` (and listed with
  `--collect-only`),
  `test_the_longest_temporary_directory_that_fits_runs_a_test_with_a_board`,
  `test_a_long_temporary_directory_is_not_refused_without_a_board` (with `_mp_manager` replaced,
  since the real one fails there), and
  `test_a_socket_is_refused_exactly_when_a_real_manager_cannot_listen`, which compares the check with
  a real `BaseManager` on the Python that runs the suite, so that a change of CPython's is noticed.
- `test_options_are_allowed_when_no_selected_test_uses_board`: `-k` deselection before the
  refusal.
- `test_a_parametrised_count_above_one_is_refused`, `test_app_path_marker_needs_one_path`.
- Project defaults, with a `board` that returns the app, the build and the profile's name
  (`SHOW_SELECTION`) in a `pyproject.toml` project:
  `test_project_defaults_resolve_against_the_configuration_file_from_any_directory` (pytest
  started from an unrelated directory; a module, class and test marker each override, and an
  `app_path` marker without `build_dir` gets its own `build`),
  `test_project_defaults_take_a_bundled_profile_and_absolute_paths`,
  `test_a_build_directory_alone_applies_to_the_test_file_s_directory`,
  `test_an_override_on_the_command_line_resolves_against_the_configuration_file`,
  `test_both_profile_defaults_are_a_usage_error`,
  `test_a_wrong_profile_default_names_its_option`,
  `test_a_quoted_value_in_an_ini_file_is_a_usage_error`,
  `test_a_quoted_value_in_toml_is_a_usage_error_without_the_ini_note`,
  `test_a_quoted_value_from_the_command_line_gets_no_ini_note` and
  `test_an_ini_file_takes_the_values_without_quotes`.
- `test_a_test_that_uses_board_gets_a_wall_time_timeout_unless_one_is_set`: the 600 s marker,
  and none with `--timeout 5`, `-o timeout=0`, `PYTEST_TIMEOUT=0`, `-p no:timeout`, or a marker
  of the test's own.
- Against a fake runner that prints and exits without connecting (`FAKE_RUNNER`):
  `test_a_wait_fails_at_once_when_the_runner_has_exited`,
  `test_a_runner_that_fails_to_start_is_reported_once` (the stash keeps the teardown quiet after
  `RunEnded`), `test_the_runner_starts_at_power_on_on_the_test_s_clock` (its command line),
  `test_a_runner_that_exits_with_an_error_fails_the_test`,
  `test_a_failure_of_another_kind_does_not_hide_the_runner_s_exit`,
  `test_the_board_s_clock_and_sources_go_in_order` (each `BoardOff` and `SourceError`, of
  sources and taps, a tap into no directory, and a model after power-on, after a replay and
  before one),
  `test_a_source_or_a_tap_the_backend_cannot_give_skips_at_the_call` (the skip at the test's line,
  and the error for a source or a tap no backend gives, with a declaration a conftest swaps in),
  `test_a_model_the_backend_cannot_give_skips_at_the_call`,
  `test_a_test_that_sets_up_a_source_and_never_powers_on_fails_at_teardown` (a replay and a
  model; only the tests that passed are reported, and no runner starts),
  `test_the_lines_fixture_needs_a_profile_with_lines_and_a_drive_needs_power_on` (the error at
  setup on `esp32-devkitc`, a test that only reads the lines, and the teardown error for two
  driven lines) and `test_a_test_that_taps_a_route_and_never_powers_on_fails_at_teardown` (no
  file written).
- Against a fake runner that speaks the link protocol (`LINK_RUNNER`):
  `test_the_backend_serves_the_link_and_ends_the_run_with_stop` (the `esp32sim link` section
  with `-rA`, and the `esp32sim_link` property read back from `--junitxml` as JSON),
  `test_every_route_and_line_of_the_profile_is_on_the_link`, `test_the_test_s_waits_move_the_board_s_clock`,
  `test_a_tap_records_what_crossed_the_route_both_ways` and
  `test_the_report_of_a_failing_test_shows_the_run_on_the_board_s_clock`,
  `test_show_run_puts_the_run_in_the_report_of_a_test_that_passed` (with and without
  `--esp32tl-show-run`, for a test that passed and one that failed),
  `test_a_tap_that_cannot_be_written_fails_the_test_at_teardown`
  ([run-report-technical.md](run-report-technical.md#tests)),
  `test_the_guest_instructions_are_a_user_property_and_in_the_report` (`$FAKE_INSTRUCTIONS` in the
  runner's stats, the `guest_instructions` property, `stats.instructions` in `esp32sim_link` and
  the section's line), `test_an_instruction_budget_fails_a_test_that_runs_more_at_its_teardown`
  (within the ini budget and at it, a marker that raises it, takes it off, sets one or lowers it,
  and over the ini budget: passed, or passed with an error at teardown, its message and the run in
  the report),
  `test_a_test_that_fails_and_runs_over_its_budget_reports_its_own_failure_first` (`FAILED` then
  `ERROR` in `-v`, both messages, and `<failure>` before `<error>` in JUnit XML),
  `test_another_fixture_s_teardown_error_is_reported_instead_of_the_budget` (a fixture torn down
  before `board` and one after it),
  `test_a_run_that_loses_its_stats_does_not_pass_its_budget_unchecked` (`mute`: with a budget,
  without one, and for a test that failed itself),
  `test_a_board_never_powered_on_has_no_count_and_no_budget_to_fail`,
  `test_a_budget_that_is_no_whole_number_is_a_usage_error` (the ini option and the marker) and
  `test_a_test_run_again_is_held_to_its_budget_on_its_own` (the same item run twice, the first time
  failing: two counts within the budget, and a second run without `stats`),
  `test_the_sd_card_stall_marker_reaches_the_runner` (`$FAKE_STALL`: `--sd-stall` for the marker on a
  test, a `pytest.param`, a class and a module, and none without it),
  `test_an_sd_card_stall_marker_with_an_argument_is_a_usage_error`;
  `tests/test_serial_backend.py`'s `test_an_instruction_budget_does_not_apply_on_serial`,
  `tests/test_serial_backend.py`'s `test_the_sd_card_stall_marker_does_nothing_on_serial`,
  and the link and teardown failures listed in
  [esp32sim-backend-technical.md](esp32sim-backend-technical.md#tests), among them
  `test_a_hung_run_is_ended_by_the_test_s_timeout`.

`tests/test_clock.py` tests `HeldClock` and `Console` without an emulator, a runner thread
feeding `BoardLink`: that the run stands still until the test waits, that `wait` lands on its
instant, the 100 ms steps of `wait_until`, `NeverHappened` and `RunEnded` with their messages, a
condition that raises, a last look after the run's end, and `expect`'s search from the last match,
lists, `expect_exact`, `return_what_before_match`, `pexpect.EOF` and the board-time `timeout`, as a
number and as a `Duration`; the console's lines, their times, colour codes and partial lines, and
`line` as a condition from when it was made
(`test_console_lines_are_stamped_with_the_time_their_ending_came_at`,
`test_a_line_condition_finds_the_first_matching_line_from_when_it_was_made`).

The `board_profile` marker is tested in `tests/test_pytest_plugin.py` too:
`test_a_marker_no_backend_can_satisfy_is_a_collection_error`,
`test_markers_on_a_class_or_a_module_count`, `test_a_board_marker_in_a_pytest_param_is_refused`,
`test_a_board_marker_a_hook_adds_is_refused` and
`test_the_board_runs_the_profile_the_test_chose_and_starts_no_runner_unpowered`
([board-profiles-technical.md](board-profiles-technical.md#tests)).

`tests/test_lines.py` tests `Lines` without an emulator: the names, the refused lines and levels,
the pulls in the first turn, the stamps of what the test drives, what is no change, the firmware's
level from `gpio_out`, and `Lines` on a `BoardLink`. `tests/test_gpio_echo.py` runs `gpio_echo` on
the real runner on the LilyGO profile: RI at its pull-down from power-on, PWRKEY following RI
within a millisecond of the board's time both ways, the events with their times, and a level
driven before power-on.

`tests/test_gnss_fixture.py` runs `gnss.replay` and `gnss.tap` into `nmea_reader` on the real
runner, and,
through `pytester`, a source after power-on, an expect before it, a source never powered on and a
profile without the route ([replay-technical.md](replay-technical.md#tests)).
`tests/test_replay.py` and `tests/test_tap.py` test `Uart` without an emulator.
`tests/test_uart_model.py` tests `Uart.model` without an emulator, on `Uart`, `Gnss` and `Modem`,
with a proxy, an attribute that cannot be called and a model on no supply. It also checks that a
model hears what the firmware sends at another rate than the profile's and answers at the
profile's, and that the run fails on the frame errors that follow. It then runs `modem_at`
against a model of the test's, `AtResponder`, a `Model`, on `uart.aux` of
`tests/boards/aux-uart.toml`, through a power cycle; `RealTimeClock`, which answers `AT+CCLK?`
with `board.utc_at` under `board.power_on(utc=...)`; `PwrkeySampler`, whose `poll` reads
`board.lines.level("aux.pwrkey")` at every turn, at most 10 ms apart, through the firmware's
PWRKEY pulse; and, through `pytester`, a tap whose recording names the model `model:Ok`, one in
nanoseconds; `tests/test_serial_backend.py` checks that `serial` skips it at the call.
`tests/test_uart_rates.py` checks the outputs at their own rates, the optional `transmitted`,
`configured` and `frame_errors` of a `Model` and of a source in nanoseconds, and runs
`uart_rate_switch` on `uart.aux` of `tests/boards/aux-uart-9600.toml` against the models of
`tests/rate_switching.py` ([models-technical.md](models-technical.md#tests)).
`tests/test_chip_resets.py` checks `chip_reset` of a `Model` and of a source in nanoseconds, also
behind a proxy, and runs `reset_reasons` and `timer_wake` on `tests/boards/aux-uart.toml` with a
part that prints a banner at each reset, `gpio_echo` with one that reads a line, and `modem_at`
with one that answers late ([models-technical.md](models-technical.md#tests)).
`tests/test_duration_model.py` runs one scripted exchange through a `BoardLink`, with an
unprompted message and a command cut in two, against a model in nanoseconds
and the same model as a `Model`, and checks that the link sends the runner the same messages and
that the models heard the same bytes at the same instants; then each thing a `Model` can get wrong,
with its message in `Duration`s, also a raise in `quiet_until` and `latency`; two faults in one
turn on two routes, reported alike for both kinds; a `Model` behind a proxy, called in nanoseconds,
and one whose `__class__` is the model's; a `Model` with a misspelt method; and a `Model` with
`supply`.
`tests/test_sdspi.py` runs `sd_card.insert` on ESP-IDF's `sdspi` example on the real runner, and,
through `pytester`, a removal from an empty slot, a card never powered on, two cards, a missing,
a short and a read-only image, and a profile without a slot; `tests/test_sd_remount.py` takes the
card out of `sd_remount` and puts another and the same one back while it runs, and puts one into
a slot empty at power-on; `tests/test_sd_card_slot.py` tests `SdCard` on a `BoardLink` without an
emulator;
`test_runner_command_puts_a_card_in_the_slot_once_the_test_inserts_one` in
`tests/test_pytest_plugin.py` checks the runner's flags. Not covered: an image path that is a
directory, and one above 2 TiB.
`tests/test_card_image.py` builds cards up to 1 TiB and reads what their boot sector says of them.
`tests/test_card_cache.py` tests `CardCache` without an emulator, every clone both by the file
system and by the sparse copy, and through `pytester` the fixture's scope and option;
`test_a_second_test_takes_a_kept_card_and_writes_to_its_own_clone` in `tests/test_power.py` runs
`persistence` on a clone, and `test_the_example_mounts_a_32_gib_card_with_32_kib_clusters` in
`tests/test_sdspi.py` mounts a 32 GiB card. Not covered: two sessions contending for the lock.

`tests/test_nmea_reader_model.py` runs the receiver model into `nmea_reader` on the real runner,
with `console.line` and `console.lines` ([models-technical.md](models-technical.md#tests)).

`tests/test_package.py` checks the `pytest11` entry point (`test_plugin_is_registered_through_pytest11`)
and that pytest loaded the module under the name `esp32tl` (`test_pytest_loaded_the_plugin`).
`tests/test_hello_world.py`, `tests/test_nmea_reader.py` and `tests/test_gpio_echo.py` are the
end-to-end cases on the real runner and images.

Build-selection tests in `tests/test_pytest_plugin.py` cover app-relative and absolute paths,
spaces, invocation from another directory, default/module/class/test precedence, late keyword
mutation, invalid selectors and the no-fallback guarantee.
`test_two_builds_of_one_app_run_the_selected_firmware` runs two distinct copies of `hello_world`
through the real emulator and verifies both their console text and tap hashes; it needs the built
`hello_world` image, runner and ROM ELF.
`tests/test_serial_backend.py::test_serial_preflight_and_flashing_use_the_selected_build` checks the
real pytest-embedded fixture chain with a fake serial port, including hash, target, encryption and
missing-file failures before port setup.
`tests/test_cli.py::test_cli_passes_only_the_selected_build_to_the_runner` checks both CLI commands
with a fake runner that reads the exact files passed to it.

Not covered: deselection by `-m` (only `-k` is tested), running several backends in one
session, and `power_on(utc=...)` with a timezone other than UTC.

## See also

- [pytest plugin](pytest-plugin-user.md)
- [esp32sim backend: how it works](esp32sim-backend-technical.md)
- [Link protocol, `gpio_out`, `gpio_in` and `release`](../protocol.md#54-gpio_out-m3)
- [Plan section 3, architecture](../implementation-plan.md#3-architecture)
- [Invariants](../invariants.md)


## Described conditions

`esp32tl/interfaces/condition.py` holds `Condition`, a frozen generic dataclass of `find`,
`description` and `service`, and `condition(find, description, *, service=None)`, which only
builds one; `esp32tl/__init__.py` re-exports both. The backends need nothing of their own for it:
`Esp32Sim.wait_until` and `Serial.wait_until` name a condition by `__qualname__` and fall back
to `repr` when there is none, and an instance has none, since `__qualname__` is an attribute of
the class, not of its instances. So the description is what `_waited` logs (`waits up to … for
{description}`, `{description}: happened`, `{description}: did not happen within …`) and what
`NeverHappened` starts with, on both backends. `__bool__` raises whether or not `find` has found
anything, because it never calls `find`.

The module sits in `esp32tl/interfaces/`, not at `esp32tl/condition.py`: the function and a
submodule of the same name would shadow each other, and `import esp32tl.condition as c` would give
the function. The MQTT, HTTP and DHCP services (`esp32tl/net/`), TLS's handshake conditions and the
GPIO output conditions build their conditions with it; `LineCondition` stays a class of its own,
since it keeps a cursor that moves after a match. A `Condition` compares by its fields, `find`
among them, so two conditions made by two calls of `is_on` or of a TLS property are not equal.

The same module holds `FirstFrom(history, start, wanted)`, the `find` of every "next …" condition
over an append-only history: `board.next_boot`, MQTT's `next_message`, `next_delivery` and
`next_subscribe`, HTTP's `next_request`, `SppPeer.next_write` and `next_written_line`, and
`Lines.next_change` and `OutputLine.next_change`. It is
not exported from `esp32tl`. `history` is a function of no arguments, called at each poll, so that
it may bring the history up to date first (`SppPeer._written`). `start`
is the boundary, the length of the history when the condition was made; `wanted` is the filter of
one record. It keeps `_scanned`, the index the next poll starts at, and `_found`, the index of the
match once there is one. A poll reads `history()[i]` for `i` from `_scanned` to the end, by index
and without a slice, and stops at the first record `wanted` accepts; with none it moves `_scanned`
to the end. Records are only appended, so one it refused stays refused, and a poll reads the records
appended since the last one: a wait of N polls over N records reads N, not N × (N + 1) / 2. Each poll captures the end before scanning, leaving concurrent appends for its next poll. Once it
has a match it asks `wanted` nothing more and returns `history()[_found]` at every poll, read again
rather than kept, so a `Boot` whose `uptime_zero` came after the match is returned with it.
`board.next_boot(uptime_zero=True)` wraps the same `FirstFrom` in a `find` that returns its match
only while the match's `uptime_zero` is not `None`: the zero is not part of `wanted`, which would
refuse the boot for good at the first poll that saw it without one and go on to a later boot. Its
description is the plain one with `, with its uptime zero` after it. The
boundary never moves and nothing is consumed, unlike `LineCondition`, whose cursor moves past each
match, so that the condition asked again finds the next line. Why, and what was not done:
[the decision](../decisions/harness.md#history-conditions-scan-from-where-their-last-poll-ended).

`tests/test_condition.py` checks the call, the `repr`, the refusal of `bool()` before and after a
match, `service`, the frozen fields and the argument checks, and of `FirstFrom` that a poll after
each of 10 000 records reads each record once, never one before `start`, and after the match only
the match, read again from a history built anew
(`test_first_from_reads_each_record_once_and_keeps_its_match`,
`test_first_from_reads_the_match_from_the_history_at_each_poll`), and that `next_boot` reads only
the boots since the last poll (`test_next_boot_reads_only_the_boots_since_the_last_poll`), all
through `CountingList` of `tests/conftest.py`; that `next_boot(uptime_zero=True)` returns the first
boot after it once its zero is known, not a later one that has a zero, and finds nothing for one
whose zero never comes
(`test_next_boot_with_uptime_zero_waits_for_the_zero_of_the_first_boot_after_it`,
`test_next_boot_with_uptime_zero_finds_nothing_for_a_boot_whose_zero_never_comes`), and passes over
a boot of another cause for the next one of its own
(`test_next_boot_with_uptime_zero_and_a_cause_passes_over_a_boot_of_another_cause`), and that
`board.uptime_zero` reads a held boot's zero now and refuses what is not one of the board's boots
(`test_board_uptime_zero_reads_the_boot_s_zero_now`). `tests/test_power.py::
test_the_boot_next_boot_returns_dates_the_firmware_s_stamps` runs the sequence on
`firmware/persistence`: 10 ms after `board.reset()`, by `board.wait`, the plain condition's boot
has no zero, the condition with `uptime_zero` finds nothing and a 10 ms wait on it times out; the
wait that follows returns the boot with its zero, which `board.uptime_zero` gives for the record
read before it too.
`tests/test_board_api.py::test_a_described_condition_names_its_timeout_and_refuses_bool` checks
the `NeverHappened` message and the run report through `board.wait_until` on esp32sim, and
`tests/test_serial_backend.py::test_console_reset_clock_tap_and_autoflash` the message and the
refusal on the serial backend.

## Named GPIO output conditions

`Lines.output(line, active=1)` in `esp32tl/interfaces/lines.py` resolves and validates the line
immediately and returns an immutable `OutputLine`. The handle creates
[`Condition`](#described-conditions) values through `is_on` and `is_off`, and `next_change`,
below, with the service `output`. Each call of `is_on` or `is_off` reads `Lines.level(pin)` under
its existing lock and compares it to the configured active or inactive level. `None` matches
neither. The handle's `events()` filters a snapshot of `Lines.events()` by pin, preserving the
origin and timestamp; it queues no messages and reserves no pins.

Conditions have a stable `repr`, such as `modem.pwrkey is on (GPIO 4, level 1)`. The existing
`Esp32Sim.wait_until` uses that representation in the run log and timeout errors; no new clock
or polling path is involved. Their boolean conversion raises
`TypeError("call the output condition with (), or pass it to board.wait_until")` to catch
assertions that forgot to call the condition. The existing `Lines.level` API retains its 0/1/None semantics.

`tests/test_lines.py` checks both polarities, unknown/released outputs, live updates, name and
polarity validation, event filtering and the absence of input writes. The real-firmware test
`tests/test_gpio_echo.py::test_named_output_waits_report_the_line_and_state` checks successful
waits and the `NeverHappened` diagnostic through the board's clock.

`OutputLine.assert_on` / `assert_off` read the current firmware level without advancing time.
`assert_stayed_on(since=...)` / `assert_stayed_off(since=...)` take a sorted event snapshot,
filter to firmware events, reconstruct the state from the last event at or before the starting
instant, and check every transition after it through the current instant. Ties at the starting
instant use the last event in arrival order; all later transitions are checked, even when they
share a timestamp. No prior firmware event means unknown, which fails. The caller uses the
held board clock, as with other line reads. History is retained for the run; assertions do not
consume it. Input events cannot satisfy or violate a firmware-output assertion.

`tests/test_lines.py` covers current-state diagnostics, both polarities and states, a one-nanosecond
pulse, unknown/released outputs, starting/end boundaries, input filtering and invalid windows.

`Lines.next_change(line, level="any", *, by="firmware")` resolves the line and checks `level`
(0, 1, a `bool`, `None` or `"any"`) at the call, then hands it to `Lines._next_change(pin,
level, by, to, service)`, which `OutputLine.next_change(*, on=None, by="firmware")` calls too,
with `on` turned into the active level or the other one through the handle's `active`, and
`on=None` into `"any"`. `_next_change` checks `by` against `ORIGINS` (`ValueError` for other
text, `TypeError` for what is not text), reads `len(self._events)` under the lock as the
boundary, and returns a [`Condition`](#described-conditions) whose `find` is
`FirstFrom(lambda: self._events, start, wanted)`, `wanted` accepting an event of the pin, of the
origin unless `by` is `None`, and of the level unless it is `"any"`. The history is
`_events` itself, in the order the events were appended, not `events()`: that sorts a copy by
time at each call, and `FirstFrom` needs a history whose records up to its old end do not
change. `_events` only grows, the link's thread appending under the lock and `FirstFrom`
reading by index without it. The boundary is append order, as HTTP's `next_request`'s: an event
appended after the call is after it. The service is `output` from the handle and `lines` from
`Lines`; the description is
`the next change of {name} (GPIO {pin})[ to on (level 1) | to level 1 | to undriven] by the firmware`,
or `by the test`, `by a model`, `by the firmware, the test or a model`.

`tests/test_lines.py` checks that a condition made while the level holds waits for the next
change to it, that it keeps its match and a second one made after it finds the next, that a
change by the test or a model does not match `by="firmware"` and matches its own `by`, the
levels and undriven, the descriptions and the refusals of a level, an origin, a line and `bool()`,
and that a poll after each of 10 000 events reads each once
(`test_a_next_change_poll_reads_only_the_events_since_the_last_one`).
`tests/test_modem_recovery.py::test_two_successive_next_presses_of_pwrkey_are_the_recovery_s_two_presses`
waits for two successive `next_change(on=True)` of PWRKEY on `firmware/modem_recovery` and gets
the recovery's two presses, the first while `is_on` still holds.


## Shared board and FAT image API

`esp32tl.interfaces.board.Board` is the abstract base of `Esp32Sim` and `Serial`, re-exported from
`esp32tl` and, for existing imports, `esp32tl.pytest_plugin`. It declares the common clock, waiting,
NVS, reporting and lifecycle API: `power_on`, `power_off`, `reset`, `powered`, `started` and `boots`
are abstract, as are the waits, `wait`, `wait_until`, `wait_for_wake` and `wait_on_clock`, and
`boot` is `boots[-1]`. `Boot(number, at, cause, uptime_zero=None, idf_reason=None)` and its
`reason`, from `reset_reason(cause)` over `RESET_REASONS`, the classic chip's ROM names, are in the
same module, with `POWERON_RESET = 1` and `DEEPSLEEP_RESET = 5`, and so is
`UptimeZero(earliest, latest)`, two `Duration`s. `uptime_zero` is a `field(compare=False)`, so that
a boot read before its zero came and one read after are equal, and `next_boot()` keeps returning
the same boot. `Board.uptime_zero(boot)`, not abstract, is `boots[boot.number - 1].uptime_zero`
after two checks: `TypeError` for a `boot` that is not a `Boot`, and `ValueError` for one whose
number is not among `boots` or whose record there is not equal to it (another `at` or `cause`).
Equality is all it checks: a `Boot` of another board or run that equals this board's boot of its
number is taken as this board's, and every board's first boot is
`Boot(1, Duration(0), POWERON_RESET)`. It reads `boots` once, as `next_boot` does, and goes through
the backend's `boots`: the serial backend skips it. `idf_reason` is one too: it follows from `cause`
and the hint, which the backend knows and `Boot` does not keep, and a test that builds a `Boot` to
compare, as `Boot(1, Duration(0), POWERON_RESET)`, need not name it. The backend fills it in with
`idf_reset_reason(chip, cause, hint)`, in the same module: `_IDF_RESET_REASONS`, one table per
ESP-IDF target name from each chip's `get_reset_reason()`, maps a cause to a name, a cause the table
leaves out to `ESP_RST_UNKNOWN`, and causes 3 and 12 to `_SOFTWARE_RESET`, for which the hint
decides as `esp_reset_reason_get_hint` does: a value with bit 31 set and its two 15-bit halves equal
is the hint, and of the hints `_HINTED` names, 4, 5, 6 and 9, each is its own name; any other value
gives `ESP_RST_SW`. A chip with no table gives `None`. `tests/test_reset_reasons.py` checks the
decoding and each chip's causes that differ, without firmware, and the classic chip's five boots of
`firmware/reset_reasons` with it. `next_boot(cause=None, *, uptime_zero=False)` is concrete, on
`boots` alone: it checks `cause` (an `int`, not a `bool`, or `None`) and `uptime_zero` (a `bool`),
takes `len(self.boots)` as its boundary, and returns a `Condition` whose `find`, a
[`FirstFrom`](#described-conditions) over `boots`, gives the first boot from that index with that
cause, or any, and `None` before. Each poll scans new boots by index and re-reads a matched boot to obtain its current uptime zero. Its description is `the next boot`, or
`the next boot ({reset_reason(cause)})`. With `uptime_zero=True` the `find` is a wrapper of that
`FirstFrom` that returns the match only while its `uptime_zero` is not `None`, and the description
ends `, with its uptime zero` ([described conditions](#described-conditions)). A backend whose
`boots` raises or skips, before `power_on` on esp32sim and always on serial, does so at the
`next_boot()` call. `sleeps` is abstract too, and `Sleep(boot, earliest, latest, wakes)`, a frozen
record with two `Duration`s and a `frozenset[str]`, is in the same module. `next_sleep()` is
concrete, on `sleeps` alone: a `Condition` whose `find` is a `FirstFrom` over `sleeps` from
`len(self.sleeps)` at the call, taking every record, described as `the next deep sleep`;
`tests/test_condition.py::test_next_sleep_is_the_first_sleep_after_it_and_reads_only_the_new_ones`
checks its boundary and what a poll reads. A backend whose `sleeps` raises or skips does so at the
`next_sleep()` call. Interface properties reuse each backend's existing UART/line/slot objects;
`console` is a `cached_property` wrapping that backend's console buffers.
Fixture functions return the properties, preserving object identity and the console cursor.
The `broker` fixture delegates to `modem.network().broker`, which selects a model source.
`Board` has no broker property; tests selecting the service through the board explicitly call
`board.modem.network().broker`.

`SdCard.image(size_mb=32)` returns `CardImageBuilder`; both this call and `build()` check that
the slot is open and call `asked(Request("sd_card", source="model"))`. A saved builder therefore
cannot bypass the backend-capability check. On esp32sim `asked` is the backend's `_declared`,
without the before-power-on check, so a test can build a card to put in while the firmware runs. Declaring files allocates no
image. Each build creates a unique subdirectory of a lazily allocated `TemporaryDirectory`,
truncates `card.img`, formats it with `mformat -N`, the slot's next serial number
(`SERIAL_BASE`, `0xE32D0000`, plus the count of cards the slot has built, `SdCard._next_serial`),
creates each parent by copying an empty host directory to it with `mcopy -s -m`, and copies bytes
through a temporary host file with `mcopy -m`, in a staging directory removed after the build.
The host directory and files are dated `BUILT_AT`, 1980-01-01 00:00 UTC, and every mtools command
runs with `TZ=UTC`, so the FAT entries say 1980-01-01 00:00 whatever the host's zone (#287):
without `-N` mformat draws the serial from the host's clock, `mmd` and `mcopy` without `-m` stamp
an entry with the host's time, and two runs of a test gave its firmware cards that differed in
those bytes. Failed builds remove their partial directory. Duplicate and file/parent conflicts are
checked case-insensitively.

`CardImage` exposes `path`, `__fspath__`, `read_bytes`, `read_text`, `list_files`, `blocks` and
`layout`. Reads use `mtype`; listings use `mdir -b` and exclude directory entries. Before either
operation, `_resolve` walks directory entries case-insensitively to check the requested path's
existence and type. Missing entries raise `FileNotFoundError`, non-directory parents or listing
targets raise `NotADirectoryError`, and reading a directory raises `IsADirectoryError`. This
uses actual entries rather than parsing locale-dependent tool errors. `_path` rejects `*`, `?`,
`[` and `]` for both builder and reader calls, preventing mtools from expanding a requested single
path into several files. No FAT state or file contents are cached. All commands run without a
shell and with `MTOOLS_SKIP_CHECK=1` and `TZ=UTC`; command failure becomes `SourceError` including
stderr. Text encoding/decoding defaults to UTF-8 with no newline translation. `SdCard.close()`
invalidates handles and removes only builder-owned directories; backends call it after stopping
the run, including on teardown errors. The path of the card in the slot at the end stays in
`image_path` for reporting, even after the owned image has been removed.

`blocks` and `layout` run no tool: `_Volume` opens the image, reads its boot sector at block 0 and
the FAT and the directories it needs from the file, then closes it, so that each call sees the
image as it is (#337). The image is taken as a superfloppy, as the builder makes it, so a sector
of the file system is the card's block of the same number. `_parse` refuses, with `SourceError`
`sd_card: PATH holds no FAT file system at block 0: WHY`, a boot sector without `55 AA`, sectors
other than 512 bytes, and a BIOS parameter block whose values no FAT has. Such a sector whose MBR
table at offset 446 names a partition is `it starts with a partition table`: ESP-IDF's format
(`f_fdisk`, then `f_mkfs`) writes the MBR into a zeroed sector, so its BIOS parameter block reads
as sectors of 0 bytes. `_parse` takes the FAT type from the count of clusters, as Microsoft's FAT
specification does (below 4085 FAT12, below 65525 FAT16, else FAT32), and refuses a fixed root on
FAT32 or none on the others.

`blocks` walks the path from the root through `_Volume.entries`, which reads the directory's
region (the fixed root, or its cluster chain) and yields each live entry with its long name, when
its pieces are whole and their checksum is the short entry's, and its 8.3 name, lowercased as the
case bits at offset 12 say and decoded in code page 437, FatFs's in ESP-IDF; `.`, `..` and the
volume label are skipped. A part of the path matches the first entry, in the directory's order,
whose long or short name is the same case-insensitively. That is wider than `_resolve`, which
matches only the names `mdir -b` lists, the long ones: `blocks("ALONGN~1.TXT")` finds a file that
`read_bytes` does not, as FatFs on the firmware does. `chain` follows the first FAT from the
entry's first cluster to an end-of-chain value (`0xFF8`, `0xFFF8` or `0x0FFFFFF8` and above);
FAT32's active copy flag (`ext_flags`) is not read, since mformat and FatFs keep the copies
mirrored. A free, reserved or out-of-range entry, or more links than the volume has clusters, is
`sd_card: the cluster chain of NAME on the card is broken`. `runs` turns the chain into ranges of
blocks, merging neighbouring clusters. A missing image is `sd_card: no image at PATH`, so that it
is not taken for a missing file.

From 512 MiB the builder forces FAT32 (`-F`), with 255 heads and 63 sectors per track, the geometry
FAT32 volumes usually carry; below it, it leaves the FAT to mformat, with 64 heads and 32 sectors.
FatFs reads neither. `cluster_kb` is `-c`, in sectors, and mformat keeps to it at every size; it
chooses a FAT by the count of clusters below 512 MiB, and its default cluster gives a valid count at
every size up to 1 TiB (mtools 4.0.50, checked by a sweep of sizes). The check at `image()` uses
`fat32_clusters`, because formatting first would write the FATs of a refused card. FatFs takes a
volume's type from the count, whatever its boot sector says: `sdspi` on 512 MiB with 64 KiB
clusters, formatted by hand, logs `vfs_fat_sdmmc: failed to mount card (13)`, `FR_NO_FILESYSTEM`.
mformat itself refuses too many (`Too many clusters for 32 bit FAT`, at 264193 MiB with 1 KiB
clusters, where `fat32_clusters` gives 268436456; 264192 MiB is accepted by both). `fat32_clusters`
agreed with the boot sector to the cluster on each of 27 sizes and clusters compared, 512 MiB to 1
TiB. The builder stops at 1 TiB, a limit #132 chose after an assertion in `mformat` on nearly 2 TiB
with `-c 128`. mtools 4.0.50 here formats every size tried up to 2097151 MiB with `-c 128`, and so
does 4.0.43 on Ubuntu 24.04, both refusing 2 TiB itself (`Bad number 4294967296 for -T`), so that
assertion has not been reproduced; the limit stays as #132 chose it. `insert` stays at 2 TiB, the
card's limit (CSD `C_SIZE`, SD specification section 5.3.3), and the runner reads and writes block
by block, so a card's size does not limit it.

### The card cache

`CardCache` keeps one file per card, `<sha256(app image hash, NUL, name)>.img`, in its directory,
with a `lock` beside them. What `get` and `put` do in the directory runs under `flock` on that file,
so that a card does not go while another worker clones it, and any `*.tmp` found under the lock is a
dead run's and goes.

`put` measures the source's `allocated`, refuses it above the limit, removes the name's old card,
evicts down to the room it needs, clones to `<key>.tmp`, sets the modification time, syncs the file,
measures what came out and evicts again, and renames it into place. So a reader sees the old card,
none, or the whole new one. It measures the clone only once it is synced: ext4 allocates a written
file's blocks then, and may take more than `st_blocks` showed before, presumably a block for the
file's extents. Measured before the sync, the cache ended 4096 bytes over an 8 MiB limit on the CI
runner's disk, in one run of three. A failed `put` removes the temporary file, and the old card
stays gone, which is a miss. Last use is the modification time, set with `os.utime` from
`time.time_ns()` by `put` and `get`, because a volume may not keep access times; ties go by file
name. `st_blocks` of a clone counts blocks it shares with the card it came from, so the limit is
conservative when both are on disk, and APFS fills in the holes of a small file, so a source of a
few MiB can measure more than its clone. The check before the copy counts the source as it is
allocated: blocks of zeros that firmware wrote count, though the sparse copy would leave them out.

`clone` tries `clonefile(2)` on macOS and the `FICLONE` ioctl on Linux, and on any error copies,
which reports a failure that is not about cloning: `SEEK_DATA` and `SEEK_HOLE` skip the holes
unread, and a chunk of 64 KiB of data that is all zeros stays a hole. It sets mode `0o600`, because
a clone takes its source's mode and the card must be able to write.

A clone shares blocks only within one file system: the cache is under the rootdir's `.pytest_cache`,
and a card from `get`, or one the builder made for `put`, is in `$TMPDIR`. When the two are on
different file systems, `clonefile` and `FICLONE` fail with `EXDEV` and every `get` and `put` is the
sparse copy. That is common on Linux, where `/tmp` is often tmpfs: there a copy also takes memory,
as much as the card has written. Point `TMPDIR` at the project's file system to clone instead.

Measured with a card of 32 GiB and 32 KiB clusters, where format and allocation include the FATs,
with the card and its clone in one directory of the file system named:

| Where | mtools | Format, allocated | `clonefile` / `FICLONE` | Sparse copy |
|---|---|---|---|---|
| macOS 27.0.1, APFS | 4.0.50 | 0.02 s, 8 MiB | 0.3 ms, 8 MiB | 4.6 ms, 4 MiB |
| Ubuntu 24.04 in Docker Desktop, kernel 5.15, xfs with reflink | 4.0.43 | 0.02 s, 8 MiB | 5 ms, 8 MiB | 5 ms, under 1 MiB |
| The same, btrfs | 4.0.43 | 0.02 s, 8 MiB | 5 ms, 8 MiB | not measured |
| The same, overlayfs | 4.0.43 | 0.02 s, 8 MiB | `ENOTSUP` | 5 ms, under 1 MiB |
| The same, tmpfs | 4.0.43 | 0.02 s, 8 MiB | `ENOTSUP` | 5 ms, under 1 MiB |
| hp600g1, Ubuntu 24.04, kernel 6.8, ext4 on NVMe | 4.0.43 | 0.03 s, 8 MiB | `ENOTSUP` | 16.5 ms, under 1 MiB |

On APFS 1 TiB takes 0.15 s and 256 MiB with 32 KiB clusters, and 0.08 s and 128 MiB with 64 KiB;
`clonefile` stays at 0.3 ms and the sparse copy takes 114 and 58 ms, because it has FATs to read.
The sparse copy in hp600g1's row is the median of nine, three in each of `.pytest_cache`, `/tmp`
and `$RUNNER_TEMP`: they took from 7 to 23 ms. On hp600g1 1 TiB takes 0.3 s and 256 MiB with
32 KiB clusters, and 0.15 s and 128 MiB with 64 KiB. Its sparse copy took 180 to 185 ms and 91 to
97 ms, except the first in each directory, which took 189 to 228 ms and 107 to 157 ms.
`tests/test_card_image.py` and the tests of `tests/test_card_cache.py` that need no firmware pass in
the Docker Desktop container on xfs, overlayfs and tmpfs.

ext4 has no clones, so on hp600g1 every `get` and `put` is the sparse copy, and both parameters of
`tests/test_card_cache.py`, the file system's clone and the sparse copy, run the copy. There the
runner's checkout, with its `.pytest_cache`, and `/tmp` are on one ext4 file system, and the runner
sets no `TMPDIR`. If `TMPDIR` pointed at another file system, `FICLONE` would fail with `EXDEV`
instead of `ENOTSUP`, and `get` and `put` would make the same sparse copy.

### The SD card's fault rules

The rules go on the link as the card's changes do: `SdCard` is the one interface whose `card_slot`
is true. `fail`, `delay` and `observe` check their arguments, then,
under a lock, number the rule from 1 (`CardFault.id`), keep it in `faults` and queue an `SdFault`
stamped with `now()`, with the action `error`, `delay` or `observe` (`CardFault.action`, given by
the method; `delay` is `None` but for `delay`), and with `delay`'s `on_power_loss` as `power_loss`,
`None` for `"new"`; once `ended()` is true they raise `RunEnded`, since nothing would send the rule.
`clear()` and `clear_faults()` stamp `cleared_at` on the rules still active and queue an `SdClear`
with their ids, or with none for all, and nothing when none was active. A rule whose `hits` have
reached its `count` is not active and keeps no `cleared_at`; one that looks active may be spent in
the runner by the time the clear comes due, which the runner takes as no error. Every call is a step
of the `RunLog`, in the words of the call. Rules and card changes share one queue, so they go out in
the order the test made them. `inputs(now)` sends it in the link's next turn, at the later of each
stamp and the turn's `now`, so a rule given before power-on goes in turn 0 at `t = 0`; only the
changes wait for an `sd_card_ack`, and only they are in `not_reached`. `blocks` is checked against
the card as the test last put it; a rule stays through a change of card. `BoardLink._check_input`
refuses `sd_fault` and `sd_clear` from any other interface
(`{name} sent sd_fault, and is not the SD card slot`) and, through the codec, one the runner would
refuse ([protocol 5.20](../protocol.md#520-sd_fault-sd_clear-sd_op-and-sd_lost-ext-107-445)).

`sd_op` reaches `SdCard.sd_op` from the link's thread, which checks it against the rule it names
and makes a `FaultedOperation` with that rule, its time as a `Duration`, its blocks as a `range`,
and the rule's `op`, `action` and `delay`. It adds it to the rule's `hits` and to `faulted`, in the
order the `sd_op`s come: an operation several rules met comes once for each, in the order the test
gave them. `FaultedOperation.__str__` says `failed`, `delayed {delay}` or `observed` by the action.
An `sd_op` for a rule the test never gave, or whose `op`, `action` or `delay` is not the rule's,
fails the link, so that the report never says what a rule did not do.
`CardFault.active` is false once the rule is cleared
or its `hits` reach its `count`, which is when the runner removes it too. An `sd_op` on a link with
no SD card fails the link (`the runner sent sd_op, and no interface is the SD card slot`).

`sd_lost` reaches `SdCard.sd_lost` the same way, after the `sd_op` of its write, and sets `power_loss`
on that operation, the last one of the rule's `hits`: a busy card hears nothing, so the rule has met
no other write since. A rule that observes the same write has an operation of its own, so the slot
sets it on every entry of `faulted` with the same `op`, `at` and `blocks`. Each object is the one in
`hits` and in `faulted`, and the one the test may hold already, so all of them say so at once; the
field is set past the dataclass's freeze and left out of its hash. An `sd_lost` for a rule the test
never gave, one whose `left` is not the rule's `on_power_loss`, or whose `block` is not that of the
last hit, fails the link. The cut is an input like any other, so the message comes with the turn
after the test's next wait. On serial the slot is on no link, and `insert`, which a rule needs,
skips through the capability declaration first.

`tests/test_sd_faults.py` covers the rules without the emulator: what goes out in which turn and
at what time, the clears, the refusals and their messages, an `sd_op` into `hits`, `faulted`, the
report and the properties, a spent rule that is not cleared, a run that has ended, rules that
observe beside one that fails, an `sd_op` that is not what its rule does, an `sd_lost` into the hit
the test holds, the hits of the rules that observe the write and the report, one that is not what
its rule says, and an `sd_fault` from another interface or one the runner would refuse.
`tests/test_sd_remount.py` cuts the power in a delayed write on a firmware, with each
`on_power_loss`, after the delay, and with the `sd_card_stall` marker, and boots again.
`tests/test_sdspi.py` runs them on ESP-IDF's
example: reads held on the board's clock, a slow and a failed read that fail the mount, rules that
outlast a power cycle and a chip reset, `RunEnded` on a real run, and, through `pytester`, the
example run with and without rules that observe, which give the same console at the same times and
the same image, the writes they saw covering every block that changed.
`examples/sd_data_logger/tests/test_logger.py` runs them against the logger on the real runner.

### The I2C devices

`I2cBus` is one of the `BoardLink`'s interfaces from construction, one per `[i2c.<bus>]` of the
profile, the only one whose `i2c_bus` is its pins; `BoardLink` refuses two on one bus's pins
(`the I2C bus on SDA GPIO 21, SCL GPIO 22 is i2c.a and i2c.b`). `device` asks `asked` for a `model`
source first, so that the serial backend's capability declaration skips the test and the esp32sim
backend's `CHIP_GAPS` skips it on the P4 and the S31, then refuses a device once `started()` is true,
since the runner takes the devices on its command line (`runner_args`, which `runner_command`
appends). Each `I2cDevice` keeps its declared bytes and the run's bytes as `bytearray`s of its size,
under the bus's lock, which `writes` and `reads` take too.

`set` before power-on changes both; after it, it queues an `I2cSet` stamped `now()`, in `_pending`
and in `_unacknowledged`, and the call is a step of the `RunLog`. `inputs(now)` sends the pending
sets in the next turn at the later of each stamp and the turn's `now`, and keeps them in `_sent`.
The run's bytes are the runner's, in its order: `i2c_write` and `i2c_read` reach `i2c_transfer`, and
`i2c_set_ack` `i2c_set_acked`, on the link's thread, through `BoardLink._receive`, which picks the
interface by the message's `sda` and `scl`, and fails the link when no interface is that bus.
`i2c_transfer` fails the link on an address with no device, and on a `register` that is `None` for a
device with a pointer or a number for one without; it appends an `I2cWrite` or `I2cRead`, and a
write goes into the run's bytes, wrapping at the end. `i2c_set_acked` takes the oldest set of
`_sent` for the acknowledged address, since the runner answers each device's sets in order but may
answer another device's while one waits for a transfer, fails the link when there is none, removes
it from `_unacknowledged` and, with `applied`, puts it into the run's bytes. `contents` reads the
run's bytes with `_unacknowledged` on top, in order, so a `set` shows at once and takes its place
among the firmware's writes when the runner says where it went in.

`power_off(t)` restores the run's bytes, drops `_pending` and `_unacknowledged`, since the link
sends the `power` ahead of the sets and the runner drops what waits then, and makes `set` raise
`BoardOff` until `power_on(t)`. From then on the runner's writes and applied sets do not go into
the run's bytes: the runner had them before it restored the devices, at the slice boundary that
switched the supply off. `chip_reset(t, cause)`, which the backend calls with every `reset` of the
link, ends that at the first power-on reset (cause 1) at or after the last `power_on(t)`: the runner
sends it before anything of the boot it starts, so the stream's order, not a time, says which
reports the devices lost, also when `power_off` and `power_on` come at one instant.
`BoardLink._check_input` refuses an `i2c_set` from an interface that is not that bus.

`tests/test_i2c_devices.py` covers this without the emulator; `tests/test_i2c_firmware.py` runs
`firmware/i2c_devices` on the classic ESP32, the S3, the C3 and the C6, and the skip on the P4 and the
S31.

### The display

`Display` is no interface of the link: the panel has no pins and sends nothing into the chip.
`BoardLink` keeps every `lcd_frame` the runner sends in `frames`, from power-on, whether or not the
test has asked for `board.display`, and the esp32sim backend's `Display` reads it through a
`History` that makes a `DisplayFrame` of each. `board.display` calls `_get_display()`, which on
esp32sim asks `_declared` for a `display` with the `model` source: the capability declaration and
`CHIP_GAPS`, where every chip but the S3 has `NO_DISPLAY`, decide the skip. It may come before or
after power-on. Serial's `_get_display()` skips at once.

`image()` calls the backend's `_display_image()`: `refuse_board`, `BoardOff` before the first
power-on, `RunEnded` once the run is over, `BoardOff` with the supply off, and `LookupError` when
`link.frames` has no frame after the latest reset, the link's last `reset` or one the test asked for
with `board.reset()` or `board.power_on()` that the link has not brought yet, read while the link is
held, so the test never gets the picture of a boot before the last reset; then `HeldClock.read_display(path)` with
`lcd.bin` beside the link's socket, which has the link send `LcdRead` in the turn it is held at,
after the board's inputs of that turn, and hands the hold the runner's `LcdReadAck`. `BoardLink._answered` fails the link when the acknowledgement's
frame is not the last of `frames`, `the runner's lcd_read_ack is of 160x120, digest …, and the last
lcd_frame it sent of …`. `None` from the clock, the run over meanwhile, raises `RunEnded`; an `error`,
`BackendError`; an acknowledgement without a frame, which the link's check leaves impossible here,
`BackendError` too. The backend reads the file,
removes it, writes `board.display.image()` into the `RunLog`, and makes the `DisplayImage`; one
whose bytes are not two a pixel, as esp32sim's frame of an 8-bit bus would be, is a `BackendError`.

`tests/test_display.py` covers the pixel arithmetic, the PNG, `next_frame` and the messages without
the emulator, `tests/test_boardlink.py` and `tests/test_clock.py` the request in a held turn, and
`tests/test_rgb_panel.py` runs `firmware/rgb_panel`, `rgb_panel_psram` and `rgb_panel_bounce` on
the S3, the period of their VSYNCs included, and the skip on the C3.

### The Wi-Fi station

`Wifi` is on every backend's `Board` as `board.wifi`. On esp32sim it is one of the `BoardLink`'s
interfaces from construction, the only one whose `ethernet` is true, so the link hands it every
`eth_tx` frame and sends what it returns as `eth_rx` ([protocol](../protocol.md)). `access_point`
validates its arguments first, then calls `asked`, which refuses after power-on and skips on a
backend whose declaration has no `model` source for `wifi`, then makes the network and records the
access point under a lock, so that a call that fails leaves nothing behind. Before power-on the
backend reads `runner_args()` into the runner's command line; without an access point it adds no
flag, and the station finds nothing. `access_point_off` and `access_point_on` read the board's
clock, stop or start the network at that instant (`Internet.stop` drops TCP connections and queued
replies; `Internet.start` brings the Ethernet link up again, its DHCP leases kept), log the switch
in the network's events and the `RunLog`, and queue a `WifiAp` that `inputs` sends in the link's
next turn, at that instant or the turn's, the later of the two. While the network is not active
the station's frames reach nothing. On serial `board.wifi` is a `Wifi` that is on no link: its
`asked` skips `access_point` and `nearby` through the capability declaration.

### The chip's Bluetooth

`Bluetooth` is on every backend's `Board` as `board.bluetooth`, through the abstract
`_get_bluetooth()`. On esp32sim it is one of the `BoardLink`'s interfaces from construction, the
only one whose `bluetooth` is true, so the link hands it every `hci_tx` packet and sends what it
returns as `hci_rx` ([protocol](../protocol.md)). `Esp32Sim._get_bluetooth()`, the first time,
checks `app.elf` (`Build.elf`), then calls `use()`, whose `asked` is `_asked`: it refuses after power-on and
skips on a backend whose declaration has no `model` source for `bluetooth`. Before power-on the
backend passes `--bt` for a `Bluetooth` that is `used`. On serial `_get_bluetooth()` calls `_asked`
with the same request, which skips, since `serial` declares no `bluetooth`; were it declared, it
would raise `BackendError: serial: the chip's Bluetooth has no interface on this backend`. The air,
its devices and the controller are in [bluetooth-peer-technical.md](bluetooth-peer-technical.md).

`Bluetooth.tap(path)` calls `asked` with `Request("bluetooth", tap=True)`, which esp32sim declares,
then `use()`, so that a tap asked for after power-on is refused as a tap, `bluetooth: the board is
on already: tap a route before board.power_on()`, as a UART's is; it refuses a second tap, a path whose directory is missing, and a path or
sidecar (`recording.sidecar(path)`, the path with `.json` added) that the backend's `files`
mapping already holds, the mapping the UARTs and the SD card share; it claims both as `("tap",
"bluetooth")`. The interface records each packet in `receive` as `out` at the `hci_tx`'s time, and
each one `poll` hands the link as `in` at its due time, the `hci_rx`'s; a packet the controller
made and a chip reset or a power loss threw away is not recorded, as it never reached the host.
`Esp32Sim._write_taps` writes it with `recording.write_btsnoop` once the runner has gone, as it
writes the UARTs' recordings ([run-report-technical.md](run-report-technical.md#the-hci-tap)).

`Bluetooth.add_elf(path)` calls `asked` with `Request("bluetooth", source="model")` every time,
not only at the first look as `use()` does, so that one after power-on is refused as a source is.
It resolves `path` against `directory`, takes a directory's application ELF through
`build.load(str(dir), dir, chip=self.chip).elf`, whose `BuildError` it raises again with
`bluetooth.add_elf: ` before the message, checks the file's first four bytes, `\x7fELF`, then
refuses an ELF that `files` holds as a tap or an SD card's image (`WRITERS`), `SourceError:
bluetooth.add_elf: PATH is the tap of bluetooth`, calls `use()`, appends the resolved path to
`elfs` under the lock, unless it is there already, claims it in `files` as `("elf",
"bluetooth")`, so that a later tap or card image of it is refused as one of any claimed file is,
and returns it. The backend adds a
`--bt` for each of `elfs` after the application's ([esp32sim backend](esp32sim-backend-technical.md)).

`tests/test_bluetooth_guest.py` covers the interface through a real `BoardLink`, without the
emulator, its tap included; `tests/test_pytest_plugin.py` the `--bt` of the runner's command line;
`tests/test_bt_spp_initiator.py` the tap's files after a run of the firmware;
`tests/test_bt_spp_ota.py` `add_elf`, its refusals and the runs it makes work; and
`tests/test_serial_backend.py` the skip on serial.

`tests/test_wifi.py` covers the flags, the parameter checks, the capability request, the switches
and their timing without the emulator; `tests/test_http_request.py` runs the station against
ESP-IDF's `http_request` example: a fetch, a rejoin after the access point leaves and comes back,
no access point, a wrong password, the report and properties, and a call after power-on.

`tests/test_board_api.py` covers fixture identity, lazy interface access, broker sharing,
build-after-power-on refusal and backend cleanup. `tests/test_card_image.py` exercises real
FAT12/16/32 images, nested paths, binary/text fidelity, conflicts, failed builds and ownership.
It also checks standard path exceptions and bracket-pattern rejection with `A.TXT`, `B.TXT`
and an externally created literal `[AB].TXT` on the same image.
The logger integration tests verify that repeated reads see fresh guest writes.

Console input rejects values other than bytes or text with `TypeError: console.write takes bytes
or str` or `TypeError: console.sendline takes bytes or str`. An external board without
`write_console` raises `SourceError: this board cannot write its console`. Both built-in backends
require power-on first; an empty write sends no bytes. Text is UTF-8 and `sendline` adds LF.

### Virtual station configuration

`interfaces.wifi.StationConfig` stores SSID, password and MAC and renders `--wifi-sta`.
`Wifi(chip=...)` looks the chip up in `EMULATED_MACS` once, at construction, and raises
`KeyError` for a chip the table does not name. `station()` compares its lowercased `mac` with that
entry's `station` and `softap`, after the format and unicast checks and before the capability
request, so on a chip whose gap skips `wifi` (the P4, the S31) the `ValueError` comes before the
skip. The
esp32sim backend gives `chip=profile.chip`; the serial backend gives none, and a `Wifi` without a
chip, or on a chip whose entry is `None`, refuses no MAC for being the device's.
`Wifi.configuration` returns either configuration type, so backend network discovery, reset
notifications and report collection include both roles. `station()` asks for the same
`Request("wifi", source="model")` capability as `access_point()` before installing its network;
the existing before-power-on and serial checks therefore apply; the capability table still refuses Wi-Fi replay. Radio toggles are rejected
in station mode. `properties()` records `station: {ssid, mac, secure}` and `network`, without the
password; it does not record fictitious AP channels, nearby networks or switches.

After `access_point()`, `station()` returns a `net.presence.Presence` kept in `Wifi._presence`
([internals](network-technical.md#a-virtual-station-beside-an-access-point)), and `Wifi._network` stays the
access point's, so `receive`, `arrive`, `poll`, `quiet_until` and `latency` are unchanged.
`station_off()` and `station_on()` go through `_switch_station`, which queues a `WifiSta` in the same list
as the access point's `WifiAp`, so that the two leave in the order the test made them. `runner_args()` gives
`--wifi`, a `--wifi-nearby` per `nearby()` and `--wifi-sta`; `report()` has the station's lines after the access point's;
`properties()["station"]` gains `switches` and `network`, and the top-level ones stay the access
point's. `DEFAULT_BSSID` is esp32sim's, for the check that `mac` is not it.
