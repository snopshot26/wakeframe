"""Profile the same SQLite sales report on and off the asyncio thread."""
import argparse
import asyncio
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory


def prepare(path, rows):
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE sales (store_id INTEGER, cents INTEGER)")
        db.executemany(
            "INSERT INTO sales VALUES (?, ?)",
            ((i % 127, (i * 19) % 10_000) for i in range(rows)),
        )
    db.close()
    cycles, tail = divmod(rows, 10_000)
    return cycles * 49_995_000 + sum((i * 19) % 10_000 for i in range(tail))


def rollup(path):
    # The connection belongs to the thread that runs the query.
    db = sqlite3.connect(path)
    try:
        return db.execute(
            "SELECT store_id, SUM(cents) FROM sales GROUP BY store_id ORDER BY store_id"
        ).fetchall()
    finally:
        db.close()


async def serve(path, mode):
    await asyncio.sleep(0.4)
    if mode == "inline":
        totals = rollup(path)
    else:
        totals = await asyncio.to_thread(rollup, path)
    await asyncio.sleep(0.8)
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("inline", "thread"))
    parser.add_argument("--rows", type=int, default=1_000_000)
    args = parser.parse_args()
    if args.rows < 1:
        parser.error("rows must be positive")
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "sales.db"
        expected = prepare(path, args.rows)
        totals = asyncio.run(serve(path, args.mode))
        if len(totals) != min(127, args.rows) or sum(n for _, n in totals) != expected:
            raise RuntimeError("SQLite totals differ from the input")
        print(f"{len(totals)} stores, {expected} cents")


if __name__ == "__main__":
    main()
