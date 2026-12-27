"""Offline report serialization."""

import json
from tempfile import NamedTemporaryFile
from importlib.resources import files
from pathlib import Path


def same_file(a, b):
    left, right = Path(a), Path(b)
    return left.resolve() == right.resolve() or (
        left.exists() and right.exists() and left.samefile(right)
    )


def _write(path, text):
    # Replace the directory entry. Never truncate a previous inode in place.
    target = Path(path)
    with NamedTemporaryFile(
        dir=target.parent, mode="w", encoding="utf-8", delete=False
    ) as temp:
        tmp = Path(temp.name)
        try:
            temp.write(text)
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
        _write(json_path, encoded + "\n")
    if html_path:
        safe = (
            encoded.replace("&", r"\u0026")
            .replace("<", r"\u003c")
            .replace(">", r"\u003e")
        )
        template = (
            files("wakeframe").joinpath("report.html").read_text(encoding="utf-8")
        )
        _write(html_path, template.replace("__REPORT_JSON__", safe))
