#!/usr/bin/env python3
"""Compare a recent feature snapshot against a trusted training baseline."""
import argparse
import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from monitoring.drift import feature_drift_report

DEFAULT_FEATURES = (
    "recency", "frequency", "monetary", "account_age_days",
    "num_transactions", "avg_transaction_amount", "num_disputes", "credit_score",
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", required=True, help="Trusted baseline Parquet file")
    parser.add_argument("--current", required=True, help="Recent production feature snapshot Parquet file")
    parser.add_argument("--features", nargs="+", default=list(DEFAULT_FEATURES))
    args = parser.parse_args()

    reference = pd.read_parquet(args.reference)
    current = pd.read_parquet(args.current)
    report = feature_drift_report(reference, current, args.features)
    print(json.dumps(report, indent=2, sort_keys=True))
    high_drift = [name for name, result in report.items() if result["severity"] == "high"]
    if high_drift:
        print("High feature drift detected: " + ", ".join(high_drift), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
