"""Checks a day's dead-letter queue against the current contract and lands the rows that now pass.

Load the day again afterwards. Rows that still break the contract stay in the queue.
"""

import argparse
import logging
import sys
from datetime import date
from pathlib import Path

from acme_ingestion.contracts import CONTRACTS, apply_contract
from acme_ingestion.extract import write_day
from acme_ingestion.load import read_rows

log = logging.getLogger("acme.replay")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="acme_ingestion.replay")
    parser.add_argument("--source", required=True)
    parser.add_argument("--entity", required=True)
    parser.add_argument("--ds", required=True, type=date.fromisoformat, help="the day, YYYY-MM-DD")
    parser.add_argument("--landing", required=True, type=Path)
    args = parser.parse_args(argv)
    if (args.source, args.entity) not in CONTRACTS:
        parser.error(f"no contract for {args.source}/{args.entity}")

    day = Path(args.source, args.entity, f"ds={args.ds}")
    queued = read_rows(args.landing / "_dlq" / day)
    for row in queued:
        del row["_error"]
    good, bad = apply_contract(args.source, args.entity, queued)
    # By id, because a replay that stopped halfway leaves a row in both files.
    landed = {row["id"]: row for row in read_rows(args.landing / day) + good}
    write_day(args.landing, args.source, args.entity, args.ds, list(landed.values()), bad)
    log.info("%s/%s ds=%s replayed=%d dlq=%d", args.source, args.entity, args.ds, len(good), len(bad))
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    sys.exit(main())
