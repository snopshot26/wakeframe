"""Capture the pinned aiohttp greeting example with controlled local traffic."""

import argparse
import asyncio
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import time


def client(port):
    conn = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        for i in range(-20, 9000):
            if not i:
                start = time.monotonic()
            if i >= 0:
                time.sleep(max(0, start + i / 100 - time.monotonic()))
            conn.request("GET", f"/hello/r{i}")
            response = conn.getresponse()
            if response.status != 200 or response.read() != f"Hello, r{i}".encode():
                raise ValueError(f"incorrect reply for r{i}")
        print(
            json.dumps(dict(warmup=20, verified=9000, seconds=time.monotonic() - start))
        )
    finally:
        conn.close()


async def capture(example, output):
    from aiohttp import web
    from wakeframe import Wakeframe

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "service"))
    from fixture import HOST, application

    runner = web.AppRunner(application(example), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, HOST, 0).start()
        port = runner.addresses[0][1]
        with Wakeframe(
            name="Local aiohttp greetings",
            interval_ms=1,
            probes_only=True,
            capacity=100_000,
        ) as monitor:
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-B", __file__, "--client", str(port)
            )
            if await process.wait():
                raise RuntimeError("greeting client failed")
    finally:
        await runner.cleanup()

    data = monitor.report()
    run = data["runs"][0]
    print(
        json.dumps(
            {k: v for k, v in run.items() if k != "probes"}
            | {"retained": len(run["probes"])}
        )
    )
    with output.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, separators=(",", ":"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--example", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.client:
        client(args.client)
    elif args.example and args.output:
        asyncio.run(capture(args.example, args.output))
    else:
        parser.error("provide --example and --output")
