"""What a runner that stalls the guest while its SD card cannot answer does to the rest of the
firmware (#431): runs every scenario of tools/sd_poll/scenarios.py with each of two runners.

    .venv/bin/python tools/sd_poll/compare.py BEFORE AFTER [--build BUILD] [--runs N] [--out DIR]
        [--jobs N] [SCENARIO ...]

BEFORE and AFTER are runner binaries, or scripts that run one. BUILD is the firmware's: `esp32`
unless given, `esp32_80` for the classic ESP32 with its CPU at 80 MHz, `esp32s3`, `esp32c3` or
`esp32c6`. The `arduino` scenarios, which run when they are named, take a build of Arduino-ESP32's
SD library instead (tools/sd_poll/arduino/platformio.ini): `esp32_240`, `esp32_160`, `esp32_80` or
`esp32c3`. Prints, per scenario and runner, the guest's instructions, the run loop's slices, the
runner's user CPU time, the median of its N runs (two unless given), and what the firmware said
(microseconds of its esp_timer, tools/sd_poll/main/main.c); `✗` and exit 1 when the runs with one
runner differ in anything but the CPU time. That time is worth reading with `--jobs 1` only.
Standard library only."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent.parent
# A loop's number is its units of other work a turn (tools/sd_poll/main/main.c, `work`).
SCENARIOS = {
    "tasks": "test_alone",
    "uart": "test_uart",
    "hci": "test_hci",
    "busy": "test_alone",
    **{f"loop {units}": "test_alone" for units in (0, 1, 3, 10, 30, 100, 300)},
}
ARDUINO = {f"arduino {op}": "test_arduino" for op in ("plain", "read", "write")}
# The builds of the firmware, and those of the sketch (tools/sd_poll/arduino/platformio.ini).
BUILDS = ("esp32", "esp32_80", "esp32s3", "esp32c3", "esp32c6")
ARDUINO_BUILDS = ("esp32_240", "esp32_160", "esp32_80", "esp32c3")
# The RISC-V chips have no other core to keep busy.
ONE_CORE = ("esp32c3", "esp32c6")
END = re.compile(r"esp32tl-runner: end: .* (\d+) instructions, (\d+) slices, ([\d.]+) s user CPU")


def run(runner: Path, build: str, scenario: str, out: Path) -> tuple[dict[str, Any], float]:
    """What the run did, the same every time, and its user CPU time."""
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    test = (SCENARIOS | ARDUINO)[scenario]
    env = dict(
        os.environ,
        ESP32TL_RUNNER=str(runner),
        ESP32TL_SDPOLL_OUT=str(out / "said.json"),
        ESP32TL_SDPOLL_SCENARIO=scenario,
        ESP32TL_SDPOLL_BUILD=build,
    )
    path = ROOT / "tools" / "sd_poll" / f"scenarios.py::{test}"
    cmd = [sys.executable, "-m", "pytest", str(path), "-q", "-p", "no:cacheprovider"]
    cmd += [f"--root-logdir={out / 'logs'}", f"--basetemp={out / 'tmp'}"]
    done = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True)
    if done.returncode != 0:
        said_last = done.stdout[-3000:]
        sys.exit(f"✗ {scenario} with {runner}: pytest exited {done.returncode}\n{said_last}")
    said: dict[str, Any] = json.loads((out / "said.json").read_text())
    ends = [
        match.groups()
        for log in (out / "logs").rglob("popen-*.log")
        for match in END.finditer(log.read_text(errors="replace"))
    ]
    [(instructions, slices, cpu)] = ends
    said |= {"instructions": int(instructions), "slices": int(slices)}
    return said, float(cpu)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("scenarios", nargs="*", metavar="SCENARIO")
    parser.add_argument("--build", default="esp32")
    parser.add_argument("--runs", type=int, default=2)
    parser.add_argument("--out", type=Path, default=ROOT / "build" / "sd-poll")
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_intermixed_args()
    unknown = sorted(set(args.scenarios) - {*SCENARIOS, *ARDUINO})
    if unknown:
        parser.error(f"unknown scenario {unknown[0]}: not one of {', '.join(SCENARIOS | ARDUINO)}")
    one_core = args.build in ONE_CORE
    scenarios = args.scenarios or [s for s in SCENARIOS if not (one_core and s == "busy")]
    for name in scenarios:
        builds = ARDUINO_BUILDS if name in ARDUINO else BUILDS
        if args.build not in builds:
            parser.error(f"no build {args.build} for {name}: one of {', '.join(builds)}")
        if one_core and name == "busy":
            parser.error(f"busy needs a second core, which {args.build} has not")
    runners = {"before": args.before.resolve(), "after": args.after.resolve()}
    status = 0
    with ThreadPoolExecutor(args.jobs) as pool:
        runs = {
            (name, which, n): pool.submit(
                run,
                runner,
                args.build,
                name,
                args.out.resolve() / args.build / f"{name.replace(' ', '-')}-{which}-{n}",
            )
            for name in scenarios
            for n in range(args.runs)
            for which, runner in runners.items()
        }
    for name in scenarios:
        for which in runners:
            done = [runs[name, which, n].result() for n in range(args.runs)]
            said = done[0][0]
            if any(again != said for again, _ in done):
                print(f"✗ {name}: the runs with the runner {which} differ")
                status = 1
            shown = "; ".join(
                f"{what} " + " ".join(f"{k}={v}" for k, v in fields.items())
                for what, fields in said.items()
                if isinstance(fields, dict)
            )
            cpu = statistics.median(cpu for _, cpu in done)
            counts = f"{said['instructions']:>11} {said['slices']:>6} slices {cpu:5.2f} s"
            print(f"{name:9} {which:7} {counts}  {shown}")
    return status


if __name__ == "__main__":
    sys.exit(main())
