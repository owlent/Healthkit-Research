"""One-time Apple Health export converter for healthkit_trends.ipynb.

Accepts either export.xml or Apple's export.zip, keeps the latest seven days
present in the export, and writes the CSV files expected by the notebook.
Uses only the Python standard library.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path


QUANTITY_TYPES = {
    "HKQuantityTypeIdentifierHeartRate": ("Heart Rate", "count/min"),
    "HKQuantityTypeIdentifierRestingHeartRate": ("Resting Heart Rate", "count/min"),
    "HKQuantityTypeIdentifierStepCount": ("Steps", "count"),
    "HKQuantityTypeIdentifierHeartRateVariabilitySDNN": ("HRV", "ms"),
    "HKQuantityTypeIdentifierOxygenSaturation": ("Oxygen", "%"),
    "HKQuantityTypeIdentifierActiveEnergyBurned": ("Calories", "kcal"),
    "HKQuantityTypeIdentifierWalkingSpeed": ("Walking Speed", "m/s"),
    "HKQuantityTypeIdentifierWalkingAsymmetryPercentage": ("Walking Asymmetry", "%"),
    "HKQuantityTypeIdentifierAppleWalkingSteadiness": ("Walking Steadiness", "%"),
    "HKQuantityTypeIdentifierBodyTemperature": ("Body Temperature", "degF"),
    "HKQuantityTypeIdentifierAppleExerciseTime": ("Exercise Minutes", "min"),
    "HKQuantityTypeIdentifierAppleStandTime": ("Stand Time", "min"),
}

SLEEP_TYPE = "HKCategoryTypeIdentifierSleepAnalysis"
SLEEP_STAGES = {
    "HKCategoryValueSleepAnalysisInBed": ("InBed", 0),
    "HKCategoryValueSleepAnalysisAsleep": ("Asleep", 1),
    "HKCategoryValueSleepAnalysisAwake": ("Awake", 2),
    "HKCategoryValueSleepAnalysisAsleepCore": ("Core", 3),
    "HKCategoryValueSleepAnalysisAsleepDeep": ("Deep", 4),
    "HKCategoryValueSleepAnalysisAsleepREM": ("REM", 5),
}

QUANTITY_HEADER = [
    "type", "value", "unit", "start_date", "end_date", "start_unix",
    "end_unix", "duration_ms", "source", "bundle_id", "device", "metadata",
]
SLEEP_HEADER = [
    "id", "stage", "stage_raw", "start_date", "end_date", "start_unix",
    "end_unix", "duration_sec", "source", "bundle_id", "metadata",
]


def parse_apple_date(value: str) -> datetime:
    """Parse dates such as '2026-10-18 04:05:00 -0700'."""
    parsed = datetime.fromisoformat(value.replace(" ", "T", 1))
    if parsed.tzinfo is None:
        raise ValueError(f"Timestamp has no timezone: {value!r}")
    return parsed


def utc_iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def export_member(archive: zipfile.ZipFile) -> str:
    matches = [name for name in archive.namelist() if name.lower().endswith("export.xml")]
    if not matches:
        raise ValueError("The ZIP does not contain export.xml")
    return min(matches, key=lambda name: (name.count("/"), len(name)))


@contextmanager
def open_export(source: Path):
    if source.suffix.lower() == ".zip":
        with zipfile.ZipFile(source) as archive:
            with archive.open(export_member(archive)) as stream:
                yield stream
    else:
        with source.open("rb") as stream:
            yield stream


def iter_records(source: Path):
    """Yield Record attributes and metadata while keeping memory use bounded."""
    with open_export(source) as stream:
        context = ET.iterparse(stream, events=("start", "end"))
        _, root = next(context)
        for event, element in context:
            if event != "end" or local_name(element.tag) != "Record":
                continue
            metadata = {
                child.attrib.get("key", ""): child.attrib.get("value", "")
                for child in element
                if local_name(child.tag) == "MetadataEntry"
            }
            yield dict(element.attrib), metadata
            root.clear()


def supported(record_type: str) -> bool:
    return record_type in QUANTITY_TYPES or record_type == SLEEP_TYPE


def find_latest_date(source: Path) -> tuple[datetime, int]:
    latest = None
    ignored_future = 0
    future_limit = datetime.now(timezone.utc) + timedelta(days=1)
    for attributes, _ in iter_records(source):
        if not supported(attributes.get("type", "")):
            continue
        try:
            start = parse_apple_date(attributes["startDate"])
        except (KeyError, ValueError):
            continue
        if start.astimezone(timezone.utc) > future_limit:
            ignored_future += 1
            continue
        if latest is None or start > latest:
            latest = start
    if latest is None:
        raise ValueError("No supported HealthKit records were found in the export")
    return latest, ignored_future


def normalized_quantity(attributes: dict[str, str]) -> tuple[str, float, str] | None:
    metric, expected_unit = QUANTITY_TYPES[attributes["type"]]
    try:
        value = float(attributes["value"])
    except (KeyError, ValueError):
        return None
    if not math.isfinite(value):
        return None

    actual_unit = attributes.get("unit", expected_unit)
    if metric == "Calories" and actual_unit == "Cal":
        # HealthKit's exported "Cal" is the nutritional kilocalorie.
        pass
    elif metric == "Walking Speed" and actual_unit == "mi/hr":
        value *= 0.44704
    elif metric == "Walking Speed" and actual_unit == "km/hr":
        value /= 3.6
    elif metric == "Body Temperature" and actual_unit in {"degC", "°C"}:
        value = value * 9 / 5 + 32
    elif actual_unit != expected_unit and not (
        metric == "Body Temperature" and actual_unit in {"degF", "°F"}
    ):
        return None
    return metric, value, expected_unit


def metadata_json(attributes: dict[str, str], metadata: dict[str, str]) -> str:
    details = dict(metadata)
    if attributes.get("creationDate"):
        details["creationDate"] = attributes["creationDate"]
    if attributes.get("sourceVersion"):
        details["sourceVersion"] = attributes["sourceVersion"]
    if attributes.get("device"):
        # Preserve the original Apple string for provenance.  Its leading
        # pointer address is process-specific, so it must not be used as a
        # device identifier in analysis.
        details["originalDevice"] = attributes["device"]
    details["ImportedFrom"] = "Apple Health export.xml"
    return json.dumps(details, ensure_ascii=False, separators=(",", ":"))


def normalized_device(value: str) -> str:
    """Return stable device fields without HKDevice's transient pointer."""
    if not value:
        return "Unknown"
    fields = {}
    for key in ("name", "manufacturer", "model", "hardware"):
        match = re.search(
            rf"(?:^|, ){re.escape(key)}:(.*?)(?=, (?:name|manufacturer|model|hardware|software|creation date):|>)",
            value,
        )
        if match:
            fields[key] = match.group(1).strip()
    parts = [fields[key] for key in ("name", "manufacturer", "model", "hardware") if fields.get(key)]
    return " | ".join(parts) if parts else value


def quantity_row(attributes: dict[str, str], metadata: dict[str, str]):
    normalized = normalized_quantity(attributes)
    if normalized is None:
        return None
    metric, value, unit = normalized
    start = parse_apple_date(attributes["startDate"])
    end = parse_apple_date(attributes["endDate"])
    duration = max(0, int(round((end - start).total_seconds() * 1000)))
    return [
        metric, format(value, ".15g"), unit, utc_iso(start), utc_iso(end),
        int(start.timestamp()), int(end.timestamp()), duration,
        attributes.get("sourceName", "Unknown"), "", normalized_device(attributes.get("device", "")),
        metadata_json(attributes, metadata),
    ]


def sleep_row(attributes: dict[str, str], metadata: dict[str, str]):
    stage_info = SLEEP_STAGES.get(attributes.get("value", ""))
    if stage_info is None:
        return None
    stage, code = stage_info
    start = parse_apple_date(attributes["startDate"])
    end = parse_apple_date(attributes["endDate"])
    identity = "|".join(
        attributes.get(key, "")
        for key in ("type", "value", "startDate", "endDate", "sourceName", "device")
    )
    record_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    return [
        record_id, stage, code, utc_iso(start), utc_iso(end), int(start.timestamp()),
        int(end.timestamp()), max(0, int(round((end - start).total_seconds()))),
        attributes.get("sourceName", "Unknown"), "", metadata_json(attributes, metadata),
    ]


def convert(source: Path, output_dir: Path, days: int, overwrite: bool) -> None:
    if not source.is_file():
        raise FileNotFoundError(source)
    if days < 1:
        raise ValueError("--days must be at least 1")

    latest, ignored_future = find_latest_date(source)
    cutoff = latest - timedelta(days=days)
    output_dir.mkdir(parents=True, exist_ok=True)
    quantity_path = output_dir / "quantity.csv"
    sleep_path = output_dir / "sleep.csv"
    existing = [path for path in (quantity_path, sleep_path) if path.exists()]
    if existing and not overwrite:
        names = ", ".join(str(path) for path in existing)
        raise FileExistsError(f"Output already exists: {names}. Pass --overwrite to replace it.")

    quantity_temp = output_dir / "quantity.csv.tmp"
    sleep_temp = output_dir / "sleep.csv.tmp"
    counts: Counter[str] = Counter()
    skipped = 0

    try:
        with quantity_temp.open("w", newline="", encoding="utf-8-sig") as quantity_file, \
             sleep_temp.open("w", newline="", encoding="utf-8-sig") as sleep_file:
            quantity_writer = csv.writer(quantity_file)
            sleep_writer = csv.writer(sleep_file)
            quantity_writer.writerow(QUANTITY_HEADER)
            sleep_writer.writerow(SLEEP_HEADER)

            for attributes, metadata in iter_records(source):
                record_type = attributes.get("type", "")
                if not supported(record_type):
                    continue
                try:
                    start = parse_apple_date(attributes["startDate"])
                except (KeyError, ValueError):
                    skipped += 1
                    continue
                if start < cutoff or start > latest:
                    continue

                try:
                    if record_type in QUANTITY_TYPES:
                        row = quantity_row(attributes, metadata)
                        if row is None:
                            skipped += 1
                            continue
                        quantity_writer.writerow(row)
                        counts[row[0]] += 1
                    else:
                        row = sleep_row(attributes, metadata)
                        if row is None:
                            skipped += 1
                            continue
                        sleep_writer.writerow(row)
                        counts["Sleep"] += 1
                except (KeyError, ValueError):
                    skipped += 1

        quantity_count = sum(count for name, count in counts.items() if name != "Sleep")
        if quantity_count:
            quantity_temp.replace(quantity_path)
        else:
            quantity_temp.unlink(missing_ok=True)
            if overwrite:
                quantity_path.unlink(missing_ok=True)

        if counts["Sleep"]:
            sleep_temp.replace(sleep_path)
        else:
            sleep_temp.unlink(missing_ok=True)
            if overwrite:
                sleep_path.unlink(missing_ok=True)
    except Exception:
        quantity_temp.unlink(missing_ok=True)
        sleep_temp.unlink(missing_ok=True)
        raise

    print(f"Window: {cutoff.isoformat()} through {latest.isoformat()}")
    print(f"Ignored future-dated supported records: {ignored_future:,}")
    for name in [metric for metric, _ in QUANTITY_TYPES.values()] + ["Sleep"]:
        print(f"{name}: {counts[name]:,}")
    print(f"Skipped invalid or unsupported-unit records: {skipped:,}")
    print(f"Wrote files to: {output_dir.resolve()}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Path to export.xml or Apple's export ZIP")
    parser.add_argument(
        "--output-dir", type=Path,
        default=Path("inputs") / "real" / "participant_001",
        help="Destination folder (default: inputs/real/participant_001)",
    )
    parser.add_argument("--days", type=int, default=7, help="Number of latest days to retain")
    parser.add_argument("--overwrite", action="store_true", help="Replace existing quantity.csv/sleep.csv")
    args = parser.parse_args()
    try:
        convert(args.source, args.output_dir, args.days, args.overwrite)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
