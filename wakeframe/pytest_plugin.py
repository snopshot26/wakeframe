"""Explicit pytest integration. Load using -p wakeframe.pytest_plugin."""

from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import mkdtemp

import pytest

from . import Wakeframe, write_report


def pytest_addoption(parser):
    parser.getgroup("wakeframe").addoption(
        "--wakeframe-dir",
        metavar="DIR",
        help="Keep one Wakeframe artifact directory per participating test",
    )


@pytest.fixture
def wakeframe_capture(request, tmp_path_factory):
    """Capture explicit windows inside a running loop. Write after the test."""
    parent = request.config.getoption("--wakeframe-dir")
    root = (
        (request.config.invocation_params.dir / parent).absolute()
        if parent is not None
        else tmp_path_factory.getbasetemp()
    )
    # Avoid putting arbitrary parameter values in filenames or recording names.
    key = sha256(request.node.nodeid.encode("utf-8", "surrogatepass")).hexdigest()[:16]
    windows = []

    @contextmanager
    def capture(*, interval_ms=10, capacity=50_000, probes_only=True, sample_ms=None):
        window = Wakeframe(
            name=f"pytest-{key}-{len(windows) + 1}",
            interval_ms=interval_ms,
            capacity=capacity,
            probes_only=probes_only,
            sample_ms=sample_ms,
            source_root=request.config.rootpath,
        )
        with window:
            windows.append(window)
            yield window

    yield capture

    if windows:
        root.mkdir(parents=True, exist_ok=True)
        dest = Path(mkdtemp(prefix=f"pytest-{key}-", dir=root))
        runs = [window.report()["runs"][0] for window in windows]
        write_report(
            {"version": 1, "runs": runs},
            html_path=dest / "report.html",
            json_path=dest / "capture.json",
        )
        request.node.add_report_section("teardown", "Wakeframe", str(dest))
        request.node.user_properties.append(("wakeframe", str(dest)))
