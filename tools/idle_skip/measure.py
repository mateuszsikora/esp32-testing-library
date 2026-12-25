"""Compare the host CPU two runners spend on the same guest, workload by workload (#402, #411,
#415, #423, #424).

    .venv/bin/python tools/idle_skip/measure.py BEFORE AFTER [--pairs N] [--out DIR] [WORKLOAD ...]

BEFORE and AFTER are runner binaries: one build of the same source against two esp32sim pins, or
two builds of the runner against one. Each WORKLOAD (`idle`, `modem`, `bt`, `wifi` and `crypto` on
the classic ESP32, `s3` and `bt_s3` on the S3, and `idle_c3`, `bt_c3`, `wifi_c3`, `idle_c6`,
`bt_c6` and `wifi_c6`; all of them when none is named) is a test of tools/idle_skip/workloads.py,
run N times with each runner (3 by default) in alternating pairs, BEFORE then AFTER, then AFTER
then BEFORE, so that a drift in the host's load falls on both alike.
Each run is `python -m pytest` with `ESP32TL_RUNNER` set to the runner, `ESP32TL_IDLE_SIM_REV`
to the esp32sim revision its `--runtime-version` gives (workloads.py makes the backend take it),
and a pytest-embedded log directory of its own under DIR (`build/idle-skip` unless given). The
runner's end line,
`esp32tl-runner: end: ... (W s wall, N resets, K turns, I instructions, S slices, U s user CPU,
B blocks compiled)`, without the last field from a runner built before #411
(docs/features/runner-user.md), is read from the runner's output there, `popen-*.log`.

Every run of a workload must pass, with the end time and the console of the first; and the
instructions and slices of the first run with its runner. The two runners may cut a run into other
slices (#424): with the same slices they must run the same instructions, too, and with others not
quite, since a slice that ends inside a round of the emulator's moves the classic ESP32's two cores
against each other. A difference is printed as `✗ <what>` and the script exits 1. It prints, per
workload, the emulated seconds, the guest's instructions and the slices with each runner, the
median user CPU seconds per emulated second of each, with the change from BEFORE to AFTER, and the
blocks each compiled to native code in its first run (`-` for a runner from before #411). The
median: load on the host only adds CPU time (cache misses, frequency), and the median of a few runs
ignores the one that met it. Standard library only.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import statistics
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
WORKLOADS = (
    *("idle", "modem", "bt", "wifi", "crypto", "s3", "bt_s3"),
    *("idle_c3", "bt_c3", "wifi_c3", "idle_c6", "bt_c6", "wifi_c6"),
)
END = re.compile(
    r"esp32tl-runner: end: (?P<cause>.*) at (?P<t>[\d.]+) s \((?P<wall>[\d.]+) s wall, "
    r"(?P<resets>\d+) resets, (?P<turns>\d+) turns, (?P<insns>\d+) instructions, "
    r"(?P<slices>\d+) slices, (?P<cpu>[\d.]+) s user CPU(?:, (?P<compiled>\d+) blocks compiled)?\)"
)


def run(runner: Path, workload: str, out: Path) -> dict[str, str | bytes]:
    """One run of `workload` with `runner`; its end line's fields and the guest's console."""
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    console = out / "console"
    version = subprocess.run(
        [str(runner), "--runtime-version"], capture_output=True, text=True, check=True
    ).stdout.split()
    env = dict(
        os.environ,
        ESP32TL_RUNNER=str(runner),
        ESP32TL_IDLE_CONSOLE=str(console),
        ESP32TL_IDLE_SIM_REV=version[-1],
    )
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        str(ROOT / "tools" / "idle_skip" / "workloads.py") + f"::test_{workload}",
        "-q",
        "-p",
        "no:cacheprovider",
        f"--root-logdir={out / 'logs'}",
        f"--basetemp={out / 'tmp'}",
    ]
    done = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True)
    if done.returncode != 0:
        sys.exit(f"✗ {workload} with {runner}: pytest exited {done.returncode}\n{done.stdout}")
    ends = [
        match
        # the runner's own output; dut.log has it again, beside pytest-embedded's lines
        for log in (out / "logs").rglob("popen-*.log")
        for match in END.finditer(log.read_text(errors="replace"))
    ]
    if len(ends) != 1:
        sys.exit(f"✗ {workload} with {runner}: {len(ends)} end lines under {out / 'logs'}")
    fields: dict[str, str | bytes] = dict(ends[0].groupdict())
    fields["console"] = console.read_bytes()
    return fields


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("workloads", nargs="*", metavar="WORKLOAD")
    parser.add_argument("--pairs", type=int, default=3)
    parser.add_argument("--out", type=Path, default=ROOT / "build" / "idle-skip")
    args = parser.parse_intermixed_args()
    args.out = args.out.resolve()
    unknown = sorted(set(args.workloads) - set(WORKLOADS))
    if unknown:
        parser.error(f"unknown workload {unknown[0]}: not one of {', '.join(WORKLOADS)}")
    runners = {"before": args.before.resolve(), "after": args.after.resolve()}
    status = 0
    print(
        "| Workload | Emulated s | Instructions, before | after | Slices, before | after |"
        " CPU s per emulated s, before | after | Change | Blocks compiled, before | after |"
    )
    print("|" + " --- |" + " ---: |" * 10)
    for workload in args.workloads or WORKLOADS:
        cpu: dict[str, list[float]] = {"before": [], "after": []}
        compiled: dict[str, str] = {}
        own: dict[str, dict[str, str | bytes]] = {}
        first: dict[str, str | bytes] | None = None
        for pair in range(args.pairs):
            order = ("before", "after") if pair % 2 == 0 else ("after", "before")
            for name in order:
                fields = run(runners[name], workload, args.out / workload / f"{name}-{pair}")
                if first is None:
                    first = fields
                own.setdefault(name, fields)
                for key, other, whose in (
                    *((key, first, "the first") for key in ("t", "console")),
                    *((key, own[name], "its first") for key in ("insns", "slices")),
                ):
                    if fields[key] != other[key]:
                        print(f"✗ {workload}: {name} run {pair} differs in {key} from {whose}")
                        status = 1
                cpu[name].append(float(fields["cpu"]))
                # a runner from before #411 has no count: `-`
                compiled.setdefault(name, str(fields["compiled"] or "-"))
        assert first is not None
        before, after = own["before"], own["after"]
        if before["slices"] == after["slices"] and before["insns"] != after["insns"]:
            print(f"✗ {workload}: the same slices, but not the same instructions")
            status = 1
        seconds = float(first["t"])
        b, a = (statistics.median(cpu[n]) / seconds for n in ("before", "after"))
        print(
            f"| {workload} | {seconds:.0f} | {before['insns']!s} | {after['insns']!s} |"
            f" {before['slices']!s} | {after['slices']!s} |"
            f" {b:.4f} | {a:.4f} | {(a - b) / b:+.1%} |"
            f" {compiled['before']} | {compiled['after']} |",
            flush=True,
        )
    return status


if __name__ == "__main__":
    sys.exit(main())
