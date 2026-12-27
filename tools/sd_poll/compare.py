"""What a runner that stalls the guest while its SD card cannot answer does to the rest of the
firmware (#431): runs every scenario of tools/sd_poll/scenarios.py twice with each of two runners.

    .venv/bin/python tools/sd_poll/compare.py BEFORE AFTER [--out DIR] [--jobs N]

BEFORE and AFTER are runner binaries, or scripts that run one. Prints, per scenario, what the
firmware said with each (microseconds of its esp_timer, tools/sd_poll/main/main.c), and the guest's
instructions; `✗` and exit 1 when the two runs with one runner differ. Standard library only."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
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
END = re.compile(r"esp32tl-runner: end: .* (\d+) instructions, ")


def run(runner: Path, scenario: str, out: Path) -> dict[str, Any]:
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    test = SCENARIOS[scenario]
    env = dict(
        os.environ,
        ESP32TL_RUNNER=str(runner),
        ESP32TL_SDPOLL_OUT=str(out / "said.json"),
        ESP32TL_SDPOLL_SCENARIO=scenario,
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
        int(match[1])
        for log in (out / "logs").rglob("popen-*.log")
        for match in END.finditer(log.read_text(errors="replace"))
    ]
    [said["instructions"]] = ends
    return said


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--out", type=Path, default=ROOT / "build" / "sd-poll")
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    runners = {"before": args.before.resolve(), "after": args.after.resolve()}
    status = 0
    with ThreadPoolExecutor(args.jobs) as pool:
        runs = {
            (name, which, n): pool.submit(
                run, runner, name, args.out.resolve() / f"{name.replace(' ', '-')}-{which}-{n}"
            )
            for name in SCENARIOS
            for which, runner in runners.items()
            for n in (0, 1)
        }
    for name in SCENARIOS:
        for which in runners:
            said, again = (runs[name, which, n].result() for n in (0, 1))
            if said != again:
                print(f"✗ {name}: the two runs with the runner {which} differ")
                status = 1
            shown = "; ".join(
                f"{what} " + " ".join(f"{k}={v}" for k, v in fields.items())
                for what, fields in said.items()
                if isinstance(fields, dict)
            )
            print(f"{name:9} {which:7} {said['instructions']:>11}  {shown}")
    return status


if __name__ == "__main__":
    sys.exit(main())
