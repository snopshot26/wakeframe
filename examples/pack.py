"""Use the same CSV compression work with two different scheduling strategies."""
import asyncio
import gzip
from pathlib import Path
import sys

async def archive(source, thread):
    payload = await asyncio.to_thread(source.read_bytes)
    if thread:
        packed = await asyncio.to_thread(gzip.compress, payload, 1, mtime=0)
    else:
        packed = gzip.compress(payload, 1, mtime=0)
    assert await asyncio.to_thread(gzip.decompress, packed) == payload
    print(source.name, len(payload),len(packed))

async def main():
    await asyncio.sleep(0.1)
    await archive(Path(sys.argv[1]),sys.argv[2]=='thread')
    await asyncio.sleep(0.1)

asyncio.run(main())
