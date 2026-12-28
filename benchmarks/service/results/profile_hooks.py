"""Measure thread CPU inside the capture hooks of a disposable source copy."""

import argparse
import ast
import csv
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

FUNCTIONS = {"observe", "_origin", "_site", "_store", "_lookup", "_snapshot", "report"}
ROOT = Path(__file__).resolve().parents[3]


def instrument(source):
    # Insert within the functions. A new wrapper would change _site's caller.
    lines = source.splitlines(keepends=True)
    target = {
        n.name: n
        for n in ast.walk(ast.parse(source))
        if isinstance(n, ast.FunctionDef) and n.name in FUNCTIONS
    }
    if set(target) != FUNCTIONS:
        raise ValueError("unexpected capture implementation")
    for name, node in sorted(target.items(), key=lambda item: -item[1].lineno):
        start, end = node.lineno, node.end_lineno
        pad = " " * (node.col_offset + 4)
        lines[start:end] = [
            pad + "_hook_entered = _hook_clock()\n",
            pad + "try:\n",
            *("    " + line for line in lines[start:end]),
            pad + "finally:\n",
            pad + f'    _hook_costs["{name}"].append(_hook_clock() - _hook_entered)\n',
        ]
    return (
        "".join(lines)
        + """
from time import thread_time_ns as _hook_clock
from collections import defaultdict as _hook_defaultdict
_hook_costs = _hook_defaultdict(list)
"""
    )


def run(root, example, mode, output):
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            str(root / "benchmarks/service/lab.py"),
            "collect",
            str(output / mode),
            "--example",
            str(example),
            "--scenario",
            "burst",
            "--mode",
            mode,
        ],
        env=dict(os.environ, PYTHONPATH=str(root)),
        stdout=subprocess.PIPE,
        check=False,
    )
    if result.returncode not in (0, 1):
        result.check_returncode()
    summary = json.loads(result.stdout)
    archive = output / mode
    server = json.loads((archive / "0001-a/receipt.json").read_bytes())["server"]
    costs = json.loads((root / "hook-cpu.json").read_bytes())
    (root / "hook-cpu.json").unlink()
    if (
        set(costs) != (FUNCTIONS if mode == "sampling" else FUNCTIONS - {"_snapshot"})
        or not summary["runs"][0]["summary"]["complete"]
    ):
        raise ValueError("missing evidence")
    for name, (count, nsec) in sorted(costs.items()):
        yield mode, name, count, nsec, summary["archive_complete"]
    yield mode, "encode", 1, server["serialization_cpu_ns"], summary["archive_complete"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("example", type=Path)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    output = args.directory.resolve()
    output.mkdir()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shutil.copytree(
            ROOT / "wakeframe",
            root / "wakeframe",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        shutil.copytree(
            ROOT / "benchmarks/service",
            root / "benchmarks/service",
            ignore=shutil.ignore_patterns("results", "__pycache__"),
        )
        cap = root / "wakeframe/capture.py"
        cap.write_text(instrument(cap.read_text(encoding="utf-8")), encoding="utf-8")
        obs = root / "benchmarks/service/observation.py"
        original = obs.read_text(encoding="utf-8")
        key = '        data["wakeframe_loaded"]'
        if original.count(key) != 1:
            raise ValueError("unexpected observation implementation")
        save = """        from wakeframe.capture import _hook_costs
        values = {k: [len(v), sum(v)] for k, v in _hook_costs.items()}
        (Path(__file__).parents[2]/'hook-cpu.json').write_bytes(encode(values))
"""
        obs.write_text(original.replace(key, save + key), encoding="utf-8")
        writer = csv.writer(sys.stdout, lineterminator="\n")
        writer.writerow(
            ["mode", "function", "calls", "inclusive_cpu_ns", "trace_complete"]
        )
        for mode in ("full", "sampling"):
            writer.writerows(run(root, args.example.resolve(), mode, output))


if __name__ == "__main__":
    main()
