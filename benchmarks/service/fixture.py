"""Loopback check for the upstream aiohttp example and a minimal control.

The optional source is supplied by the caller. No download, installation or
profiling takes place here. This file runs before the rest of the experiment.
"""

import argparse
import asyncio
from contextlib import nullcontext
import hashlib
from importlib.metadata import version
from pathlib import Path
import time
from unittest.mock import patch
from urllib.parse import unquote

REVISION = "f17c631bddcfd4ec712342db28f1d3381a3fec71"
SOURCE = f"https://raw.githubusercontent.com/aio-libs/aiohttp/{REVISION}/examples/web_srv.py"
DIGEST = "28c6ca3b07cc2aa0fc7e722b1ba69cee5f2b4fde12ec2daadf2a648c0dd4abe6"
HOST = "127.0.0.1"


def application(path):
    """Get the real application without letting the example choose a port."""
    source = path.read_bytes()
    if hashlib.sha256(source).hexdigest() != DIGEST:
        raise ValueError(f"unexpected example SHA-256, expected {DIGEST}")
    if version("aiohttp") != "3.14.5":
        raise ValueError("the service experiment requires aiohttp 3.14.5")
    from aiohttp import web

    # web_srv.py starts the server unconditionally. Intercept only startup.
    # Compile the exact bytes checked above. Do not read a second time.
    with patch.object(web, "run_app") as start:
        exec(compile(source, "web_srv.py", "exec"), {"__name__": "web_srv"})
        start.assert_called_once()
        return start.call_args.args[0]


async def control(reader, writer, *, observe=None):
    """Answer a single local greeting, optionally marking the handler interval."""
    try:
        async with asyncio.timeout(2):
            headers = await reader.readuntil(b"\r\n\r\n")
            method, path, _ = headers.decode("ascii").split("\r\n", 1)[0].split()
            if method != "GET" or not path.startswith("/hello/"):
                return
            name = unquote(path[7:])
            async with observe(name) if observe else nullcontext():
                body = ("Hello, " + name).encode()
                writer.write(
                    b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: "
                    + str(len(body)).encode() + b"\r\n\r\n" + body
                )
                await writer.drain()
    finally:
        writer.close()
        await writer.wait_closed()


async def request(port):
    start = time.monotonic_ns()
    reader, writer = await asyncio.open_connection(HOST, port)
    try:
        writer.write(
            b"GET /hello/r0001 HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
        )
        await writer.drain()
        headers, body = (await reader.read()).split(b"\r\n\r\n", 1)
        if not headers.startswith(b"HTTP/1.1 200 ") or body != b"Hello, r0001":
            raise ValueError("wrong status or greeting")
        return (time.monotonic_ns() - start) / 1e6
    finally:
        writer.close()
        await writer.wait_closed()


async def check(example):
    async with asyncio.timeout(5):
        if example is None:
            async with await asyncio.start_server(control, HOST, 0) as server:
                return await request(server.sockets[0].getsockname()[1])
        app = application(example)
        from aiohttp import web

        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            await web.TCPSite(runner, HOST, 0).start()
            return await request(runner.addresses[0][1])
        finally:
            await runner.cleanup()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--example", type=Path, help="pinned copy of web_srv.py")
    parser.add_argument("--debug", action="store_true", help="enable asyncio debug")
    args = parser.parse_args()
    elapsed = asyncio.run(check(args.example), debug=args.debug)
    backend = "aiohttp" if args.example else "stdlib"
    print(f"{backend} debug={args.debug} HTTP 200 Hello, r0001 ({elapsed:.3f} ms)")
