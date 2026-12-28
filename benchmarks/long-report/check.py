"""Time a local single-run JSON import in headless Chromium and verify its timeline."""

import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread

from playwright.sync_api import sync_playwright

from wakeframe import write_report


def require(ok, message):
    if not ok:
        raise ValueError(message)


def monitor(pids, stop, samples):
    while not stop.is_set():
        rss = 0
        for pid in pids:
            try:
                rss += int(Path(f"/proc/{pid}/statm").read_text().split()[1])
            except FileNotFoundError:
                continue
        samples.append(rss * os.sysconf("SC_PAGE_SIZE"))
        stop.wait(0.01)


def check(browser, path, report):
    page = browser.new_page(viewport=dict(width=1440, height=1000))
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.context.set_offline(True)
    page.goto(report.as_uri())
    cdp = page.context.new_cdp_session(page)
    processes = browser.new_browser_cdp_session().send("SystemInfo.getProcessInfo")
    renderers = [p["id"] for p in processes["processInfo"] if p["type"] == "renderer"]
    require(renderers, "no renderer process found")
    page.evaluate("""() => {
      window.nextPaint = () => new Promise(resolve =>
        requestAnimationFrame(() => requestAnimationFrame(() => resolve(performance.now()))));
      const file = document.querySelector('#file');
      file.addEventListener('change', () => {
        const t = performance.now();
        const status = document.querySelector('#status');
        const observer = new MutationObserver(async () => {
          if (status.textContent.startsWith('Reading')) return;
          observer.disconnect();
          window.elapsed = await nextPaint() - t;
        });
        observer.observe(status, {childList:true});
      }, true);
    }""")
    stats = dict(chromium=browser.version, bytes=path.stat().st_size)
    stats["heap_before"] = cdp.send("Runtime.getHeapUsage")["usedSize"]
    stop = Event()
    samples = []
    watcher = Thread(target=monitor, args=(renderers, stop, samples))
    watcher.start()
    try:
        page.set_input_files("#file", path, timeout=120000)
        page.wait_for_function("window.elapsed !== undefined", timeout=120000)
        stats["import_ms"] = page.evaluate("window.elapsed")
        status = page.locator("#status").inner_text()
        require(status.startswith("Imported"), status)
        stats["heap_after"] = cdp.send("Runtime.getHeapUsage")["usedSize"]
    finally:
        stop.set()
        watcher.join()
    stats.update(
        renderer_count=len(renderers),
        rss_before=samples[0],
        rss_max=max(samples),
        samples=len(samples),
    )
    page.evaluate(Path(__file__).with_name("oracle.js").read_text())
    info = page.evaluate("""() => ({
      runs:runs.length, probes:current.length, peak_ms:visible.peak,
      duration_ms:duration, dropped:run.dropped_probes, warning:$('warn').textContent
    })""")
    require(info["runs"] == 1 and info["probes"] > 1, "expected one nonempty run")
    stats.update(info)
    view = page.evaluate("checkView()")
    stats["overview"] = view
    if page.evaluate("run.name === 'Synthetic ' + current.length"):
        require(
            view["best"] == info["probes"] // 2 and info["peak_ms"] == 112,
            "wrong first tied maximum",
        )
        require(
            page.evaluate("visible.bars.at(-1) === current.length - 1"),
            "missing final spike",
        )
    best = view["best"]
    require(page.evaluate("index") == best, "wrong initial peak")
    page.evaluate("checkEdges()")
    # Move one probe away so the timed hit must change the selected record.
    step = "prev" if best else "next"
    page.locator("#" + step).click()
    require(page.evaluate("index") == (best - 1 if best else 1), "wrong neighbor")
    for field, target in [("pick_ms", "plot"), ("zoom_ms", "zoom")]:
        page.evaluate(
            """id => {
            document.getElementById(id).addEventListener('click', () => {
              const t = performance.now();
              window.done = nextPaint().then(end => end - t);
            }, {once:true, capture:true});
        }""",
            target,
        )
        if target == "plot":
            page.locator("#plot").click(position=dict(x=44 + view["peakColumn"], y=80))
        else:
            page.locator("#zoom").click()
        stats[field] = page.evaluate("window.done")
        require(page.evaluate("index") == best, "peak not selected")
    require(
        page.evaluate("Math.abs(end - start - duration / 2) < 1e-6"),
        "zoom span mismatch",
    )
    stats["zoom"] = page.evaluate("checkView()")
    page.locator("#fit").click()
    # A later probe may be hidden behind a larger one in the final pixel.
    page.evaluate("pick(current.length-2)")
    page.locator("#next").click()
    require(page.evaluate("index === current.length-1 && $('next').disabled"), "tail")
    page.locator("#prev").press("Enter")
    require(page.evaluate("index === current.length-2"), "previous from tail")
    page.locator("#next").press("Space")
    require(page.evaluate("index === current.length-1"), "next to tail")
    page.locator("#zoom").click()
    stats["tail"] = page.evaluate("checkView()")
    require(page.evaluate("Math.abs(end - duration) < 1e-6"), "zoom lost right edge")
    require(not errors, errors)
    with path.open("rb") as stream:
        stats["sha256"] = file_digest(stream, "sha256").hexdigest()
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as directory, sync_playwright() as pw:
        report = Path(directory) / "viewer.html"
        write_report({"version": 1, "runs": []}, html_path=report)
        with pw.chromium.launch() as browser:
            print(
                json.dumps(check(browser, args.recording.resolve(), report), indent=2)
            )
