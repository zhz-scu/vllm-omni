"""Summarize the paired runs, retaining failures and missing timings."""
import argparse
import json
from pathlib import Path
from statistics import median, quantiles

MODES = ("pcm16", "g711_alaw", "g711_ulaw")


def summary(values):
    values = [value for value in values if value is not None]
    if not values:
        return {"n": 0, "p50_ms": None, "p95_ms": None}
    return {"n": len(values), "p50_ms": round(median(values), 2),
            "p95_ms": round(quantiles(values, n=100, method="inclusive")[94], 2) if len(values) > 1 else None}


def main(folder):
    document = {}
    for run in ("paired-native", "paired-cancel"):
        records = [json.loads(line) for line in (folder / run / "trials.jsonl").read_text().splitlines()]
        groups = {}
        for mode in MODES:
            rows = [row for row in records if row["mode"] == mode]
            eligible = [row for row in rows if row.get("interrupt_already_done") is False]
            groups[mode] = {
                "trials": len(rows),
                "faults": sum(bool(row.get("faults")) for row in rows),
                "reply": summary(row.get("reply_ms") for row in rows),
                "eligible_interrupts": len(eligible),
                "interrupt": summary(row.get("interrupt_ms") for row in eligible),
                "natural_end_after_interrupt": summary(row.get("natural_end_after_interrupt_ms") for row in eligible),
                "cancel_ack": summary(row.get("cancel_ack_ms") for row in eligible),
                "recovery": summary(row.get("recovery_ms") for row in eligible),
                "stale_bytes": sum(row.get("old_wire_bytes_after_stop", 0) for row in eligible),
            }
        if run == "paired-native":
            pcm = {row["fixture"]: row["reply_ms"] for row in records
                   if row["mode"] == "pcm16" and row.get("reply_ms") is not None}
            for mode in MODES[1:]:
                groups[mode]["paired_reply_delta_vs_pcm"] = summary(
                    row["reply_ms"] - pcm[row["fixture"]] for row in records if row["mode"] == mode
                    and row.get("reply_ms") is not None and row["fixture"] in pcm)
        document[run] = groups
    conversion = [json.loads(line) for line in (folder / "server-conversion.jsonl").read_text().splitlines()]
    for row in conversion:
        for direction in ("up", "down"):
            row[direction].pop("samples_ns", None)
    document["a2_conversion"] = conversion
    print(json.dumps(document, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    main(parser.parse_args().folder)
