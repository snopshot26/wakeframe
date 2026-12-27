"""Offline report serialization."""

import json
from contextlib import contextmanager
from tempfile import NamedTemporaryFile
from importlib.resources import files
from pathlib import Path


def same_file(a, b):
    left, right = Path(a), Path(b)
    return left.resolve() == right.resolve() or (
        left.exists() and right.exists() and left.samefile(right)
    )


@contextmanager
def atomic_text(path):
    # Replace the directory entry. Never truncate a previous inode in place.
    target = Path(path)
    if (target.exists() or target.is_symlink()) and not target.is_file():
        raise OSError(f"Expected a regular output file: {target}")
    with NamedTemporaryFile(
        dir=target.parent, mode="w", encoding="utf-8", delete=False
    ) as temp:
        tmp = Path(temp.name)
        try:
            yield temp
            temp.close()
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)


def write_report(report, *, html_path=None, json_path=None):
    """Write one or both requested formats without exposing raw HTML in scripts."""
    if html_path and json_path and same_file(html_path, json_path):
        raise ValueError("Choose separate HTML and JSON files")
    encoded = json.dumps(
        report, allow_nan=False, ensure_ascii=True, separators=(",", ":")
    )
    if json_path:
        with atomic_text(json_path) as output:
            output.write(encoded + "\n")
    if html_path:
        safe = (
            encoded.replace("&", r"\u0026")
            .replace("<", r"\u003c")
            .replace(">", r"\u003e")
        )
        template = (
            files("wakeframe").joinpath("report.html").read_text(encoding="utf-8")
        )
        with atomic_text(html_path) as output:
            output.write(template.replace("__REPORT_JSON__", safe))
