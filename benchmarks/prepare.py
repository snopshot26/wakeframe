"""Extract only pickup zone IDs, retaining the Parquet row order."""

import argparse
import hashlib
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

SHA256 = "c4d59da7bbc8abaeeeb1727947ee93d9891a71acb42854bd80db1571b2030510"

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("parquet", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with args.parquet.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != SHA256:
            raise ValueError(
                "Unexpected input. Check the source month or a TLC revision."
            )
    table = pq.read_table(args.parquet, columns=["PULocationID"])
    zones = table.column(0).combine_chunks().cast(pa.uint16())
    if zones.null_count or len(zones) != 2964624:
        raise ValueError("Unexpected row count or missing zones")
    raw = zones.to_numpy().astype("<u2").tobytes()
    with args.output.open("xb") as target:
        target.write(raw)
    print(len(zones), hashlib.sha256(raw).hexdigest())
