"""Build five anonymized demo participants from the real HealthKit CSV schema."""

from __future__ import annotations

import csv
import hashlib
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path


DEMO_ROOT = Path(__file__).resolve().parent
SOURCE_ROOT = DEMO_ROOT.parent / "inputs" / "real" / "participant_001"
DESTINATION_ROOT = DEMO_ROOT / "inputs" / "real"

PARTICIPANTS = [
    ("demo_participant_001", 11, 0.96, timedelta(hours=-6)),
    ("demo_participant_002", 13, 1.03, timedelta(hours=2)),
    ("demo_participant_003", 17, 0.91, timedelta(hours=8)),
    ("demo_participant_004", 19, 1.08, timedelta(days=-1, hours=4)),
    ("demo_participant_005", 23, 1.00, timedelta(days=1, hours=-3)),
]

PERCENT_METRICS = {"Oxygen", "Walking Asymmetry", "Walking Steadiness"}


def parse_utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def format_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def shifted_time_fields(row: dict[str, str], shift: timedelta) -> None:
    start = parse_utc(row["start_date"]) + shift
    end = parse_utc(row["end_date"]) + shift
    row["start_date"], row["end_date"] = format_utc(start), format_utc(end)
    row["start_unix"], row["end_unix"] = str(int(start.timestamp())), str(int(end.timestamp()))


def anonymize(row: dict[str, str], participant_number: int) -> None:
    row["source"] = "Demo HealthKit"
    row["bundle_id"] = "com.example.healthkit.demo"
    if "device" in row:
        row["device"] = f"Synthetic Watch {participant_number}"
    row["metadata"] = json.dumps({"synthetic": True, "derived_from": "participant_001"})


def quantity_rows(participant: str, participant_number: int, stride: int, scale: float, shift: timedelta):
    with (SOURCE_ROOT / "quantity.csv").open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        counters: defaultdict[str, int] = defaultdict(int)
        for original in reader:
            metric = original["type"]
            position = counters[metric]
            counters[metric] += 1
            if position % stride:
                continue
            row = dict(original)
            value = float(row["value"])
            if metric in PERCENT_METRICS:
                value = min(1.0, max(0.0, value * scale))
            elif metric == "Body Temperature":
                value += (participant_number - 3) * 0.12
            else:
                value *= scale
            row["value"] = f"{value:.6g}"
            shifted_time_fields(row, shift)
            anonymize(row, participant_number)
            yield row


def sleep_rows(participant: str, participant_number: int, shift: timedelta):
    with (SOURCE_ROOT / "sleep.csv").open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for position, original in enumerate(reader):
            # Vary density while retaining every stage and enough intervals for useful plots.
            if participant_number > 1 and position % (participant_number + 3) == participant_number:
                continue
            row = dict(original)
            row["id"] = hashlib.sha256(f"{participant}:{row['id']}".encode()).hexdigest()[:24]
            shifted_time_fields(row, shift)
            anonymize(row, participant_number)
            yield row


def write_csv(path: Path, rows) -> int:
    materialized = list(rows)
    if not materialized:
        raise ValueError(f"No rows generated for {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=materialized[0].keys())
        writer.writeheader()
        writer.writerows(materialized)
    return len(materialized)


def main() -> None:
    if not (SOURCE_ROOT / "quantity.csv").is_file() or not (SOURCE_ROOT / "sleep.csv").is_file():
        raise FileNotFoundError(f"Expected real source CSVs under {SOURCE_ROOT}")
    expected_names = {spec[0] for spec in PARTICIPANTS}
    for existing in DESTINATION_ROOT.glob("demo_participant_*"):
        if existing.is_dir() and existing.name not in expected_names:
            raise RuntimeError(f"Unexpected demo participant directory; remove manually: {existing}")
    for number, (participant, stride, scale, shift) in enumerate(PARTICIPANTS, 1):
        destination = DESTINATION_ROOT / participant
        quantity_count = write_csv(
            destination / "quantity.csv",
            quantity_rows(participant, number, stride, scale, shift),
        )
        sleep_count = write_csv(
            destination / "sleep.csv",
            sleep_rows(participant, number, shift),
        )
        print(f"{participant}: {quantity_count:,} quantity rows, {sleep_count:,} sleep rows")


if __name__ == "__main__":
    main()
