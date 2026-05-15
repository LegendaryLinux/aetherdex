#!/usr/bin/env python3
"""Build an integrated CSV from the original Pokemon Data export and report."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import update_moves_report as moves


MOVE_COLUMNS = {
    "tm": "TM Moves",
    "tutor": "Tutor Moves",
    "egg": "Egg Moves",
}


def column_index(headers: list[str], name: str) -> int:
    for index, header in enumerate(headers):
        if header.strip() == name:
            return index
    raise ValueError(f"Could not find column {name!r}")


def split_cell_parts(value: str) -> list[str]:
    if not value or value.strip() in {"-", "None"}:
        return []
    return [part.strip() for part in value.split(",") if part.strip()]


def move_key_from_part(part: str) -> str:
    return moves.move_key(part.replace("(N)", ""))


def append_plain_moves(value: str, new_moves: list[str]) -> tuple[str, int]:
    parts = split_cell_parts(value)
    keys = {move_key_from_part(part) for part in parts}
    added = 0
    for move in new_moves:
        key = moves.move_key(move)
        if not key or key in keys:
            continue
        parts.append(moves.normalize_move(move))
        keys.add(key)
        added += 1
    return ", ".join(parts), added


def append_natural_tutors(value: str, new_moves: list[str]) -> tuple[str, int, int]:
    parts = split_cell_parts(value)
    keys = {move_key_from_part(part) for part in parts}
    natural_keys = {
        move_key_from_part(part)
        for part in parts
        if "(N)" in part
    }
    added = 0
    converted = 0

    for move in new_moves:
        key = moves.move_key(move)
        if not key:
            continue
        if key in natural_keys:
            continue
        display = f"{moves.normalize_move(move)} (N)"
        if key in keys:
            for index, part in enumerate(parts):
                if move_key_from_part(part) == key and "(N)" not in part:
                    parts[index] = display
                    natural_keys.add(key)
                    converted += 1
                    break
            continue
        parts.append(display)
        keys.add(key)
        natural_keys.add(key)
        added += 1

    return ", ".join(parts), added, converted


def format_tutor_cell(value: str) -> str:
    parts = split_cell_parts(value)
    if not parts:
        return ""
    regular = [part for part in parts if "(N)" not in part]
    natural = [part for part in parts if "(N)" in part]
    if regular and natural:
        return f"{', '.join(regular)}\n{', '.join(natural)}"
    if natural:
        return ", ".join(natural)
    return ", ".join(regular)


def report_moves(row_report: dict[str, object], category: str) -> list[str]:
    additions = row_report.get("additions", {})
    if not isinstance(additions, dict):
        return []
    entries = additions.get(category, [])
    if not isinstance(entries, list):
        return []
    result: list[str] = []
    for entry in entries:
        if isinstance(entry, dict):
            move = entry.get("move", "")
            if isinstance(move, str) and move:
                result.append(move)
    return result


def build_csv(source_csv: Path, report_json: Path, output_csv: Path) -> dict[str, int]:
    with source_csv.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    if not rows:
        raise ValueError(f"{source_csv} is empty")

    headers = rows[0]
    tm_col = column_index(headers, MOVE_COLUMNS["tm"])
    tutor_col = column_index(headers, MOVE_COLUMNS["tutor"])
    egg_col = column_index(headers, MOVE_COLUMNS["egg"])

    with report_json.open(encoding="utf-8") as handle:
        report = json.load(handle)
    report_rows = {
        int(row["row_number"]): row
        for row in report.get("rows", [])
        if isinstance(row, dict) and row.get("row_number")
    }

    stats = {
        "rows_touched": 0,
        "tm_added": 0,
        "tutor_added": 0,
        "egg_added": 0,
        "natural_tutor_added": 0,
        "tutor_converted_to_natural": 0,
    }

    for row_number, report_row in report_rows.items():
        row_index = row_number - 1
        if row_index <= 0 or row_index >= len(rows):
            continue
        row = rows[row_index]
        if len(row) < len(headers):
            row.extend([""] * (len(headers) - len(row)))

        before = (row[tm_col], row[tutor_col], row[egg_col])
        row[tm_col], tm_added = append_plain_moves(
            row[tm_col],
            report_moves(report_row, "tm"),
        )
        row[tutor_col], tutor_added = append_plain_moves(
            row[tutor_col],
            report_moves(report_row, "tutor"),
        )
        row[egg_col], egg_added = append_plain_moves(
            row[egg_col],
            report_moves(report_row, "egg"),
        )
        row[tutor_col], natural_added, converted = append_natural_tutors(
            row[tutor_col],
            report_moves(report_row, "natural_tutor"),
        )
        row[tutor_col] = format_tutor_cell(row[tutor_col])
        after = (row[tm_col], row[tutor_col], row[egg_col])

        stats["tm_added"] += tm_added
        stats["tutor_added"] += tutor_added
        stats["egg_added"] += egg_added
        stats["natural_tutor_added"] += natural_added
        stats["tutor_converted_to_natural"] += converted
        if before != after:
            stats["rows_touched"] += 1

    output_csv.parent.mkdir(parents=True, exist_ok=True)
    with output_csv.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerows(rows)
    return stats


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--source-csv",
        default=".cache/move_update/pokemon_data.csv",
    )
    parser.add_argument(
        "--report-json",
        default="reports/pokemon_move_update_report.json",
    )
    parser.add_argument("--output-csv", default="aetherdex_v2.csv")
    args = parser.parse_args()

    stats = build_csv(
        Path(args.source_csv),
        Path(args.report_json),
        Path(args.output_csv),
    )
    print(f"Wrote {args.output_csv}")
    for key, value in stats.items():
        print(f"{key}: {value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
