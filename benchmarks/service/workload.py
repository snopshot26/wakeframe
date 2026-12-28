"""Controlled work shared by both HTTP handlers and a separate loopback peer."""

import asyncio
from contextlib import asynccontextmanager
from hashlib import sha256
import sys
from time import monotonic_ns, sleep

from fixture import HOST

SCENARIOS = ("idle", "upstream", "long", "burst", "mixed")
JOBS = 32
JOB_NS = 1_500_000
DELAY_NS = JOB_NS * JOBS
EVERY = 5


def settings(scenario):
    if scenario not in SCENARIOS:
        raise ValueError("unknown scenario")
    count = JOBS if scenario in ("burst", "mixed") else int(scenario == "long")
    return dict(
        scenario=scenario,
        every=EVERY,
        upstream_ns=DELAY_NS if scenario in ("upstream", "mixed") else 0,
        jobs=count,
        job_ns=DELAY_NS // count if count else 0,
    )


def selected(name):
    return name is not None and int(name[1:]) % EVERY == 0


def job_ids(name, config):
    return [f"{name}-{i:02}" for i in range(config["jobs"])] if selected(name) else []


def digest(jobs):
    return sha256("".join(f"{job}\n" for job in sorted(jobs)).encode()).hexdigest()


async def reply(reader, writer):
    try:
        async with asyncio.timeout(2):
            token = await reader.readexactly(5)
            start = monotonic_ns()
            await asyncio.sleep(DELAY_NS / 1e9)
            # Return only a duration, never compare clocks across services.
            writer.write(token + (monotonic_ns() - start).to_bytes(8, "big"))
            await writer.drain()
    finally:
        writer.close()
        await writer.wait_closed()


async def peer():
    async with await asyncio.start_server(reply, HOST, 0) as server:
        print(server.sockets[0].getsockname()[1], flush=True)
        await asyncio.to_thread(sys.stdin.read)


@asynccontextmanager
async def dependency(config):
    if not config["upstream_ns"]:
        yield None
        return
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        __file__,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(5):
            port = int(await process.stdout.readline())
        yield port
    finally:
        process.stdin.close()
        await process.wait()


async def fetch(port, event):
    async with asyncio.timeout(1):
        reader, writer = await asyncio.open_connection(HOST, port)
        try:
            token = event["id"].encode("ascii")
            writer.write(token)
            await writer.drain()
            ack = await reader.readexactly(13)
            if ack[:5] != token:
                raise ValueError("wrong upstream reply")
            event["peer_wait_ns"] = int.from_bytes(ack[5:], "big")
            event["ack_ns"] = monotonic_ns()
        finally:
            writer.close()
            await writer.wait_closed()


class Work:
    def __init__(self, scenario, port):
        self.config = settings(scenario)
        self.port = port
        self.done = []
        self.pending = 0
        self.drained = asyncio.Event()
        self.drained.set()

    def run_job(self, job):
        try:
            sleep(self.config["job_ns"] / 1e9)
            self.done.append(job)
        finally:
            self.pending -= 1
            if not self.pending:
                self.drained.set()

    def release(self, event, future):
        if future.cancelled():
            return
        loop = asyncio.get_running_loop()
        for job in job_ids(event["id"], self.config):
            self.pending += 1
            self.drained.clear()
            loop.call_soon(self.run_job, job)
        # set_result queues the waiting Task behind any jobs already submitted.
        event["ready_before_ns"] = monotonic_ns()
        future.set_result(None)
        event["ready_ns"] = monotonic_ns()

    async def wait(self, event):
        if self.port and selected(event["id"]):
            await fetch(self.port, event)
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        loop.call_soon(self.release, event, future)
        await future
        event["resume_ns"] = monotonic_ns()


if __name__ == "__main__":
    asyncio.run(peer(), debug=False)
