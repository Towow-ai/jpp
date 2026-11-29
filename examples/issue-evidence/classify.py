#!/usr/bin/env python3
"""Classify issues with J++ and preserve the reports and ledgers for the run."""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PROGRAMS = {
    "baseline": HERE / "evidence_compare.jpp",
    "review": HERE / "review_gate.jpp",
    "rejudge": HERE / "review_rejudge.jpp",
}
PROFILE = ROOT / "rust/profiles/jev-1.13.0.json"
MODEL = "jev-1.13.0"
BATCH_SIZE = 50
LABELS = {"bug report", "feature request", "documentation problem", "support question", "unlabelled"}
TECHNICAL_CAUSES = {"budget", "absent", "depth", "latency", "deadline", "fail"}


def technical_cause(cause):
    if not isinstance(cause, str):
        return False
    match = re.fullmatch(r"unsure\(([^)]+)\)", cause)
    return (match.group(1) if match else cause) in TECHNICAL_CAUSES


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sources(programs):
    """Record the complete imported program tree for this run."""
    found = {}

    def visit(path):
        path = path.resolve()
        if str(path) in found:
            return
        content = path.read_text(encoding="utf-8")
        found[str(path)] = digest(path)
        for name in re.findall(r'^\s*import\s+"([^"]+)"', content, re.M):
            visit(path.parent / name)

    for program in programs:
        visit(program)
    return found


def input_issues(data):
    value = json.loads(data)
    rows = value.get("issues") if isinstance(value, dict) else value
    if not isinstance(rows, list) or not rows:
        raise ValueError("input must contain a nonempty issues list")
    issues = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("each issue must be an object")
        ident, title, body = row.get("id"), row.get("title"), row.get("body")
        if not isinstance(ident, str) or not ident.strip() or ident in seen:
            raise ValueError("issue ids must be nonempty and unique strings")
        if not isinstance(title, str) or not title.strip() or (body is not None and not isinstance(body, str)):
            raise ValueError("each issue needs a nonempty title and, if present, a text body")
        seen.add(ident)
        # Never pass unrelated input fields, such as existing labels, to the model.
        issues.append({"id": ident, "title": title, "body": body or ""})
    return issues


def ledger_entries(path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            entry = json.loads(line).get("entry")
            if entry:
                yield entry


def validate_report(report, ledger, ids, stage):
    value = report.get("value")
    if report.get("status") != "returned" or not isinstance(value, dict):
        raise ValueError(f"{stage}: J++ did not return a complete result")
    rows = value.get("rows")
    if not isinstance(rows, list) or [row.get("id") for row in rows] != ids:
        raise ValueError(f"{stage}: result IDs do not match the input")
    cost = report.get("cost", {})
    if any(not isinstance(cost.get(k), (int, float)) or isinstance(cost[k], bool)
           or not math.isfinite(cost[k]) or cost[k] < 0 for k in ("calls", "tokens", "usd")):
        raise ValueError(f"{stage}: invalid cost or usage")
    if cost["calls"] and not cost["tokens"]:
        raise ValueError(f"{stage}: calls have no recorded token usage")
    entries = list(ledger_entries(ledger))
    judges = [e["Judge"] for e in entries if "Judge" in e]
    if sum(j.get("tokens", 0) for j in judges) != cost["tokens"] or not math.isclose(
            sum(j.get("cost", 0) for j in judges), cost["usd"], abs_tol=1e-10):
        raise ValueError(f"{stage}: ledger usage does not match the report")
    recorded_calls = {j["call"] for j in judges if j.get("call") is not None and not j.get("reused_from")}
    unverified_attempts = max(cost["calls"] - len(recorded_calls), 0)
    if any(str(j.get("reused_from", "")).startswith("ext:") for j in judges):
        raise ValueError(f"{stage}: an external cached judgment was used")
    by_key = {j.get("key"): j for j in judges}
    declared = "hush-review-existing-category" if stage == "review" else "hush-evidence-category"
    for row in rows:
        key = row.get("key") if stage == "review" else row.get("initial_key")
        if not key or key not in by_key or by_key[key].get("calib_ref", {}).get("declared") != declared:
            raise ValueError(f"{stage}: classification or review judgment is missing from the ledger")
        if stage == "review":
            if row.get("decision") not in ("yes", "no", "undecided"):
                raise ValueError("review: unexpected decision")
            if row["decision"] == "undecided" and (not row.get("cause") or technical_cause(row["cause"])):
                raise ValueError("review: technical failure; classification was not completed")
        elif row.get("category") is not None and row["category"] not in LABELS:
            raise ValueError(f"{stage}: unexpected category")
    if any(not p.get("cause") or technical_cause(p.get("cause")) for p in value.get("pending", [])):
        raise ValueError(f"{stage}: technical failure; classification was not completed")
    cost = dict(cost, unverified_attempts=unverified_attempts)
    if unverified_attempts:
        print(f"{stage}: {unverified_attempts} attempts have no judgment receipt; "
              "the cost estimate may be incomplete", file=sys.stderr)
    return rows, entries, cost


def unresolved_cause(report, index, row):
    if row.get("category") is not None:
        return None
    value = report["value"]
    pending = [p.get("cause") for p in value.get("pending", []) if p.get("pos") == index]
    dropped = [d.get("exit") for d in value.get("dropped", []) if d.get("pos") == index]
    cause = next((x for x in pending + dropped if x), None)
    if not cause or technical_cause(cause):
        raise ValueError("missing or technical classification result")
    return cause


def fetched_ids(rows, entries):
    key_to_id = {}
    for row in rows:
        for key in [row["initial_key"], *row.get("resolved_keys", [])]:
            if key in key_to_id and key_to_id[key] != row["id"]:
                raise ValueError("baseline: judgment key belongs to more than one issue")
            key_to_id[key] = row["id"]
    fetched = set()
    for entry in entries:
        event = entry.get("Enrich")
        if event and event.get("got"):
            keys = event.get("of", [])
            if len(keys) != 1 or keys[0] not in key_to_id or key_to_id[keys[0]] in fetched:
                raise ValueError("baseline: body retrieval cannot be uniquely mapped to an issue")
            fetched.add(key_to_id[keys[0]])
    return fetched


def run_stage(folder, stage, data, jpp, profile, pinned, timeout):
    folder.mkdir(mode=0o700)
    inp, report_path, ledger = (folder / name for name in ("input.json", "report.json", "ledger.jsonl"))
    write_json(inp, data)
    for name, expected in pinned.items():
        if digest(Path(name)) != expected:
            raise ValueError(f"source or executable changed during the run: {name}")
    command = [str(jpp), "run", str(PROGRAMS[stage]), "--input", str(inp), "--backend", "live",
               "--model", MODEL, "--profile", str(profile), "--confirm", "--output", str(report_path),
               "--ledger-out", str(ledger)]
    with (folder / "run.log").open("x", encoding="utf-8") as log:
        try:
            proc = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"{stage}: timed out; check the saved records and usage before retrying") from None
    if proc.returncode or not report_path.exists() or not ledger.exists():
        raise RuntimeError(f"{stage}: J++ failed ({proc.returncode}); check saved records and usage before retrying")
    report = read_json(report_path)
    rows, entries, cost = validate_report(report, ledger, [r["id"] for r in data["rows"]], stage)
    if cost["usd"] > 0.04:
        raise RuntimeError(f"{stage}: reported cost exceeded the J++ program's per-batch budget")
    return report, rows, entries, cost


def classify_batch(issues, queue, folder, jpp, profile, pinned, timeout):
    folder.mkdir(mode=0o700)
    titles = [{"id": r["id"], "title": r["title"]} for r in issues]
    bodies = {r["id"]: r["body"] for r in issues if r["body"].strip()}
    base_report, base_rows, base_entries, base_cost = run_stage(
        folder / "baseline", "baseline", {"arm": "B", "rows": titles, "bodies": bodies},
        jpp, profile, pinned, timeout)
    fetched = fetched_ids(base_rows, base_entries)
    if not fetched.issubset(bodies):
        raise ValueError("baseline: reported retrieval of an unavailable body")
    result = []
    for i, row in enumerate(base_rows):
        cause = unresolved_cause(base_report, i, row)
        result.append({"id": row["id"], "category": row["category"], "cause": cause,
                       "baseline_category": row["category"], "body_available": row["id"] in bodies,
                       "body_used": row["id"] in fetched, "rejudged": False,
                       "review": "not_applied" if queue == "bug-priority" else "not_eligible"})
    costs = [base_cost]
    eligible = [r for r in result if r["category"] is not None and not r["body_used"]]
    if queue == "general" and eligible:
        title_by_id = {r["id"]: r["title"] for r in titles}
        review_input = {"rows": [{"id": r["id"], "title": title_by_id[r["id"]], "category": r["category"]}
                                 for r in eligible]}
        _, decisions, _, cost = run_stage(folder / "review", "review", review_input,
                                           jpp, profile, pinned, timeout)
        costs.append(cost)
        by_id = {r["id"]: r for r in result}
        for decision in decisions:
            by_id[decision["id"]]["review"] = decision["decision"]
        selected = [r for r in eligible
                    if r["body_available"] and by_id[r["id"]]["review"] == "yes"]
        if selected:
            chosen = {"rows": [{"id": r["id"], "title": title_by_id[r["id"]]} for r in selected],
                      "bodies": {r["id"]: bodies[r["id"]] for r in selected}}
            report, rows, _, cost = run_stage(folder / "rejudge", "rejudge", chosen,
                                               jpp, profile, pinned, timeout)
            costs.append(cost)
            for i, row in enumerate(rows):
                result_row = by_id[row["id"]]
                result_row["category"] = row["category"]
                result_row["cause"] = unresolved_cause(report, i, row)
                result_row["body_used"] = True
                result_row["rejudged"] = True
    return result, costs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="JSON file containing issues with id, title and optional body")
    parser.add_argument("--out", type=Path, required=True, help="new private directory for results and ledgers")
    parser.add_argument("--queue", choices=("general", "bug-priority"), default="general")
    parser.add_argument("--jpp", default="jpp", help="native J++ executable built with the live feature")
    parser.add_argument("--profile", type=Path, default=PROFILE, help="JEV capability profile")
    parser.add_argument("--timeout", type=int, default=1200, help="seconds allowed per stage")
    args = parser.parse_args()
    try:
        input_data = args.input.read_bytes()
        issues = input_issues(input_data)
        if args.timeout <= 0:
            raise ValueError("timeout must be positive")
        binary = shutil.which(args.jpp)
        if not binary:
            raise ValueError("native J++ executable not found; provide --jpp")
        jpp, profile = Path(binary).resolve(), args.profile.resolve()
        pinned = sources(PROGRAMS.values())
        pinned[str(Path(__file__).resolve())] = digest(Path(__file__).resolve())
        pinned[str(jpp)] = digest(jpp)
        pinned[str(profile)] = digest(profile)
        out = args.out.resolve()
        os.umask(0o077)
        out.mkdir(mode=0o700, parents=True, exist_ok=False)
        write_json(out / "manifest.json", {"queue": args.queue, "model": MODEL, "batch_size": BATCH_SIZE,
                                         "input_sha256": hashlib.sha256(input_data).hexdigest(),
                                         "files_sha256": pinned})
        all_rows, all_costs = [], []
        for start in range(0, len(issues), BATCH_SIZE):
            rows, costs = classify_batch(issues[start:start+BATCH_SIZE], args.queue,
                                         out / f"batch-{start // BATCH_SIZE:04d}",
                                         jpp, profile, pinned, args.timeout)
            all_rows.extend(rows)
            all_costs.extend(costs)
        total = {k: sum(cost[k] for cost in all_costs) for k in ("calls", "tokens", "usd", "unverified_attempts")}
        total["usd_is_complete"] = total["unverified_attempts"] == 0
        write_json(out / "result.json", {"queue": args.queue, "issues": all_rows, "cost": total})
        print(f"Classified {len(all_rows)} issues; results: {out / 'result.json'}")
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError, RuntimeError) as exc:
        print(f"STOP: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
