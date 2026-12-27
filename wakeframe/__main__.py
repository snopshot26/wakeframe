"""Command-line entry point."""

import argparse
import asyncio
from pathlib import Path
import runpy
import sys
import threading

from .capture import Wakeframe, _warn_hook_change
from .demo import demo
from .output import same_file, write_report


def _script(path, args, report, options):
    """Capture sequential Runner.run calls in a Python file's main thread."""
    # The script may rebind asyncio.Runner. Restore the class we patched.
    runner_type = asyncio.Runner
    original = runner_type.run
    owner = threading.get_ident()
    source_root = path.absolute().parent

    def instrument(self, *a, **kw):
        if owner is None or threading.get_ident() != owner:
            return original(self, *a, **kw)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            return original(self, *a, **kw)
        capture = Wakeframe(
            loop=self.get_loop(), name=path.name, source_root=source_root, **options
        )
        try:
            with capture:
                return original(self, *a, **kw)
        finally:
            if capture._finished:
                report["runs"].extend(capture.report()["runs"])

    argv, search_path = sys.argv, sys.path
    failure = None
    try:
        sys.argv = [str(path), *args]
        sys.path = [str(path.resolve().parent), *search_path]
        runner_type.run = instrument
        runpy.run_path(str(path), run_name="__main__")
    except BaseException as error:
        failure = error
        raise
    finally:
        owner = report = None
        sys.argv, sys.path = argv, search_path
        if vars(runner_type).get("run") is instrument:
            runner_type.run = original
        else:
            _warn_hook_change("asyncio.Runner.run changed during capture.", failure)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="wakeframe", description="Profile asyncio scheduling lag"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("demo", "run"):
        sub = commands.add_parser(command)
        sub.add_argument("--html", type=Path, default=Path("wakeframe.html"))
        sub.add_argument("--json", type=Path)
        sub.add_argument("--interval-ms", type=float, default=10)
        sub.add_argument(
            "--sample-ms",
            type=float,
            metavar="N",
            help="sample the loop thread stack every N ms during delays (N >= 1)",
        )
        sub.add_argument("--capacity", type=int, default=50_000)
        sub.add_argument(
            "--probes-only",
            action="store_true",
            help="measure lag without Handle hooks (uvloop: omit --sample-ms, interval >= 1 ms)",
        )
        if command == "run":
            sub.add_argument("script", type=Path)
            sub.add_argument("args", nargs=argparse.REMAINDER)
    sub = commands.add_parser(
        "export",
        help="convert a saved recording to Chrome trace JSON for Perfetto",
        description="Export retained observations on a separate relative timeline per run.",
        allow_abbrev=False,
    )
    sub.add_argument("capture", type=Path, help="saved version 1 recording (JSON)")
    sub.add_argument("--trace", type=Path, required=True, help="trace JSON output file")
    sub = commands.add_parser(
        "check",
        help="check per-run lag budgets in saved JSON",
        description="Choose one or more limits in milliseconds. Each run must meet every limit.",
        epilog="Exit codes: 0 pass, 1 exceeded, 2 invalid input, 3 unreliable recording.",
        allow_abbrev=False,
    )
    sub.add_argument("capture", type=Path, help="saved version 1 recording (JSON)")
    sub.add_argument("--max-lag-ms", metavar="N", help="maximum permitted probe lag")
    sub.add_argument(
        "--p99-ms", metavar="N", help="nearest-rank p99 limit (100+ probes)"
    )
    sub.add_argument("--baseline", type=Path, help="matching recording for comparisons")
    for metric in ("max", "p99"):
        sub.add_argument(
            f"--{metric}-increase-ms",
            metavar="N",
            help=f"largest allowed {metric} change (current minus baseline, may be negative, requires --baseline)",
        )
    sub.add_argument(
        "--json", action="store_true", help="write machine-readable results to stdout"
    )
    tokens = sys.argv[1:] if argv is None else list(argv)
    if tokens and tokens[0] == "check":
        from .check import LABELS, check

        # argparse treats signed exponents like -1e-6 as option names.
        options = {"--" + key.replace("_", "-") for key in LABELS}
        for i in range(len(tokens) - 1, 0, -1):
            if (
                tokens[i - 1] in options
                and tokens[i].startswith("-")
                and not tokens[i].startswith("--")
            ):
                tokens[i - 1 : i + 1] = [tokens[i - 1] + "=" + tokens[i]]
        return check(parser.parse_args(tokens))
    args = parser.parse_args(tokens)
    if args.command == "export":
        from .trace import export

        return export(args.capture, args.trace)

    options = dict(
        interval_ms=args.interval_ms,
        capacity=args.capacity,
        probes_only=args.probes_only,
        sample_ms=args.sample_ms,
    )
    try:
        Wakeframe(**options)
    except ValueError as error:
        parser.error(str(error))
    # The target program can change working directory before it exits.
    args.html = args.html.absolute()
    if args.json:
        args.json = args.json.absolute()
    if args.json and same_file(args.json, args.html):
        parser.error("choose separate HTML and JSON files")
    if args.command == "run":
        if not args.script.is_file():
            parser.error("script must be an existing Python file")
        if any(p and same_file(p, args.script) for p in (args.json, args.html)):
            parser.error("output would overwrite the script")
    report = {"version": 1, "runs": []}
    try:
        if args.command == "demo":
            report = asyncio.run(demo(**options))
        else:
            _script(args.script, args.args, report, options)
    finally:
        if report["runs"]:
            failure = sys.exception()
            try:
                write_report(report, html_path=args.html, json_path=args.json)
            except OSError as error:
                if failure is None:
                    raise
                failure.add_note(f"Could not write Wakeframe report: {error}")

            for run in report["runs"]:
                probes = run["probes"]
                peak = max((probe["lag_ms"] for probe in probes), default=None)
                result = (
                    f"peak lag {peak:.2f} ms"
                    if peak is not None
                    else "no completed probes"
                )
                print(f"{run['name']}: {len(probes)} probes, {result}", file=sys.stderr)
    if not report["runs"]:
        parser.error("no asyncio.run or asyncio.Runner.run call observed")


if __name__ == "__main__":
    sys.exit(main())
