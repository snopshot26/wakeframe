"""Replay the published HTTP archives or expand one to inspect a particular request."""

import argparse
import csv
import hashlib
import json
from pathlib import Path, PurePosixPath
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[2]))

import lab  # noqa: E402


def read(path):
    return json.loads(path.read_bytes())


def extract(archive, directory):
    if (
        hashlib.sha256(archive.read_bytes()).hexdigest()
        != read(archive.parent / "checksums.json")[archive.name]
    ):
        raise ValueError(f"{archive.name} changed")
    directory.mkdir()
    # Extract only the data files, without archive paths outside the new folder,
    # links, user ids or permissions.
    with tarfile.open(archive, "r:xz") as source:
        total = 0
        for member in source:
            path = PurePosixPath(member.name)
            total += member.size
            if (
                not member.isfile()
                or path.is_absolute()
                or ".." in path.parts
                or "\\" in member.name
                or ":" in member.name
                or path.name
                not in ("plan.json", "receipt.json", "trace.json", "index.json")
                or total > 64 * 1024 * 1024
            ):
                raise ValueError("unexpected entry")
            target = directory.joinpath(*path.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as out:
                out.write(source.extractfile(member).read())


def record(block, directory, run, number, position, arm):
    server = read(directory / run["run"] / "receipt.json")["server"]
    metrics = run["summary"]["measured"]
    trace = run["trace"] or {}
    return dict(
        block=block,
        pair=number,
        order=position,
        arm=arm,
        mode=run["mode"],
        capture_id=run["capture_id"],
        client_complete=run["summary"]["complete"],
        completed=metrics["completed"],
        jobs=run["jobs"],
        scheduled_p95_ns=metrics["scheduled_p95_ns"],
        dispatched_p95_ns=metrics["dispatch_p95_ns"],
        per_second=metrics["completed_per_second"],
        max_generator_delay_ns=metrics["generator_max_ns"],
        late_releases=metrics["late_releases"],
        cpu_ns=server["cpu_ns"],
        rss_bytes=server["peak_rss_bytes"],
        analysis_ns=server.get("analysis_ns"),
        analysis_cpu_ns=server.get("analysis_cpu_ns"),
        serialization_ns=server.get("serialization_ns"),
        serialization_cpu_ns=server.get("serialization_cpu_ns"),
        bytes=server.get("recording_bytes"),
        **{
            key: trace.get(key)
            for key in (
                "probes",
                "max_lag_ms",
                "dropped_probes",
                "dropped_callbacks",
                "dropped_samples",
                "sampling_failed",
                "unfinished_ms",
                "complete",
            )
        },
    )


def replay(folder):
    ids = set()
    responses = set()
    jobs = set()

    def check(run):
        ids.add(run["capture_id"])
        responses.add(run["summary"]["measured"]["results_sha256"])
        jobs.add(run["jobs_sha256"])
        if not run["summary"]["complete"] or run["jobs"] != 896:
            raise ValueError("unexpected work")

    for mode in ("probes-only", "full", "sampling"):
        path = folder / ("capture-" + mode) / mode
        report = lab.replay(path)
        if not report["archive_complete"] or len(report["runs"]) != 16:
            raise ValueError("incomplete observation series")
        for i, run in enumerate(report["runs"]):
            check(run)
            a = run["mode"] == "off"
            if a != (i % 4 in (0, 3)) or (not a and run["mode"] != mode):
                raise ValueError("mode order mismatch")
            yield record(mode, path, run, i // 2 + 1, i % 2 + 1, "A" if a else "B")
    for number in range(1, 9):
        for order, arm in enumerate("AB" if number % 2 else "BA", 1):
            path = folder / "registration" / f"{number:02}-{order}-{arm}"
            report = lab.replay(path)
            (run,) = report["runs"]
            check(run)
            if report["archive_complete"] == (number == 4 and arm == "A"):
                raise ValueError("unexpected trace completeness")
            yield record("registration", path, run, number, order, arm)
    if len(ids) != 64 or len(jobs) != 1 or len(responses) != 1:
        raise ValueError("duplicate capture or mismatched work")
    for row in csv.DictReader((HERE / "diagnosis.csv").read_text().splitlines()):
        for mode in ("full", "debug", "debug10"):
            path = folder / "diagnosis" / mode / row["name"]
            report = lab.replay(path)
            (run,) = report["runs"]
            if (
                not report["archive_complete"]
                or run["mode"] != mode
                or report["scenario"] != row["truth"]
                or run["capture_id"] in ids
            ):
                raise ValueError("diagnostic case mismatch")
            ids.add(run["capture_id"])
    if len(ids) != 79:
        raise ValueError("incomplete series")


def verify(root):
    for name in read(HERE / "checksums.json"):
        extract(HERE / name, root / name.removesuffix(".tar.xz"))
    rows = list(replay(root))
    writer = csv.DictWriter(sys.stdout, rows[0].keys(), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep", type=Path, help="also unpack into a new directory")
    args = parser.parse_args()
    if args.keep:
        args.keep.mkdir()
        verify(args.keep)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            verify(Path(tmp))
