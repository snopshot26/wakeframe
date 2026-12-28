"""Child process for the loopback HTTP experiment. Control traffic uses pipes."""

import argparse
import asyncio
from contextlib import asynccontextmanager
from functools import partial
import json
from pathlib import Path
import re
import sys
from time import monotonic_ns

import fixture
from observation import MODES, Observation
from workload import SCENARIOS, Work, dependency, digest, settings


class Service:
    def __init__(self, scenario="idle", port=None, queue_policy="all"):
        self.work = Work(scenario, port, queue_policy)
        self.events = []
        self.active = 0
        self.idle = asyncio.Event()
        self.idle.set()

    @asynccontextmanager
    async def observe(self, name):
        # Never include arbitrary path components from unrelated loopback clients.
        request_id = name if re.fullmatch("[wr][0-9]{4}", name or "") else None
        event = {"id": request_id, "enter_ns": monotonic_ns()}
        self.events.append(event)
        self.active += 1
        self.idle.clear()
        try:
            await self.work.wait(event)
            yield
        finally:
            event["exit_ns"] = monotonic_ns()
            self.active -= 1
            if not self.active:
                self.idle.set()

    @asynccontextmanager
    async def listen(self, example):
        if example is None:
            handler = partial(fixture.control, observe=self.observe)
            async with await asyncio.start_server(handler, fixture.HOST, 0) as server:
                yield server.sockets[0].getsockname()[1]
            return

        app = fixture.application(example)
        from aiohttp import web

        @web.middleware
        async def measure(request, handler):
            async with self.observe(request.match_info.get("name")):
                return await handler(request)

        app.middlewares.append(measure)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            await web.TCPSite(runner, fixture.HOST, 0).start()
            yield runner.addresses[0][1]
        finally:
            await runner.cleanup()


async def serve(capture_id, example, scenario, mode, queue_policy="all"):
    observation = Observation(mode, example)

    def send(**data):
        print(json.dumps(dict(capture_id=capture_id, **data)), flush=True)

    async def boundary(phase):
        command = await asyncio.to_thread(sys.stdin.readline)
        if command.strip() != phase:
            raise RuntimeError(f"expected {phase}")
        await service.idle.wait()
        await service.work.drained.wait()

    async with dependency(settings(scenario)) as upstream:
        service = Service(scenario, upstream, queue_policy)
        async with service.listen(example) as port:
            send(port=port)
            await boundary("start")
            warmup_jobs = len(service.work.done)
            with observation.measure():
                send(phase="start", server_ns=monotonic_ns())
                await boundary("stop")
                # Let a due timer and its queued continuation finish in all modes.
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                send(phase="stop", server_ns=monotonic_ns())
            jobs = service.work.done
            send(
                handlers=service.events,
                work=service.work.config,
                queue_policy=service.work.queue_policy,
                submitted_high_water=service.work.high_water,
                warmup_jobs=warmup_jobs,
                completed_jobs=jobs,
                jobs_sha256=digest(jobs),
                **observation.data,
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture_id")
    parser.add_argument("--example", type=Path)
    parser.add_argument("--scenario", choices=SCENARIOS, default="idle")
    parser.add_argument("--mode", choices=MODES, default="off")
    parser.add_argument("--queue-policy", choices=("all", "bounded"), default="all")
    args = parser.parse_args()
    asyncio.run(
        serve(
            args.capture_id, args.example, args.scenario, args.mode, args.queue_policy
        ),
        debug=False,
    )
