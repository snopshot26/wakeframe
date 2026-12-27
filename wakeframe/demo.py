"""Two bursts of 100 short blocking jobs with different queue depths."""
import asyncio
import time

from .capture import Wakeframe


async def tiny_job():
    # A stand-in for synchronous work in an async handler.
    time.sleep(0.003)


async def storm():
    tasks = [asyncio.create_task(tiny_job()) for _ in range(100)]
    await asyncio.gather(*tasks)


async def worker(jobs):
    for _ in jobs:
        await tiny_job()
        await asyncio.sleep(0)


async def four_workers():
    jobs = iter(range(100))
    tasks = [asyncio.create_task(worker(jobs)) for _ in range(4)]
    await asyncio.gather(*tasks)


async def demo(**options):
    from pathlib import Path

    options.setdefault("source_root", Path(__file__).parent)
    runs = []
    for name, workload in [("Storm", storm), ("Four workers", four_workers)]:
        with Wakeframe(name=name, **options) as capture:
            await asyncio.sleep(0.16)
            for _ in range(2):
                await workload()
                await asyncio.sleep(0.22)
        runs.extend(capture.report()["runs"])
    return {"version": 1, "runs": runs}
