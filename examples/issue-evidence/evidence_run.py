#!/usr/bin/env python3
"""Run the preregistered issue-evidence comparison through the J++ CLI.

Inputs, ledgers and logs may contain issue text: --out must be private.
The model never receives gold labels. Each finished batch is immutable.
"""
import argparse
import collections
import csv
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
DATASET_SHA = "d0298ba6ea7b18029f8b470ee71d73da3aff0c6ef0e501cf8fcbf1abebb7ed8c"
ARMS = ("A", "C", "B", "D")
LABELS = {"bug report": "bug", "feature request": "feature",
          "documentation problem": "docs", "support question": "question",
          "unlabelled": "unlabelled"}
MODEL = "jev-1.13.0"
BATCH = 50
PER_BATCH_CAP = 0.04
PER_ARM_CAP = 0.70
TOTAL_PLANNED_CAP = 2.85
BAD_CAUSES = {"budget", "absent", "depth", "latency", "deadline", "fail"}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def sources(path):
    """Pin imported J++ source recursively, including the library."""
    found = {}
    def visit(p):
        p = p.resolve()
        if str(p) in found:
            return
        found[str(p)] = sha(p)
        for rel in re.findall(r'^\s*import\s+"([^"]+)"', p.read_text(encoding="utf-8"), re.M):
            visit(p.parent / rel)
    visit(path)
    return found


def verify_report(report, ids):
    if report.get("status") != "returned" or not isinstance(report.get("cost", {}).get("usd"), (int, float)):
        raise ValueError("CLI did not return a countable report")
    rows = report.get("value", {}).get("rows")
    if not isinstance(rows, list) or [r.get("id") for r in rows] != ids:
        raise ValueError("CLI result IDs do not match the registered batch")
    if any(r.get("category") is not None and r["category"] not in LABELS for r in rows):
        raise ValueError("unexpected classification output")
    cost = report["cost"]
    if cost.get("calls", 0) and not cost.get("tokens", 0):
        raise ValueError("paid calls have no input-token usage; cost cannot be estimated")


def ledger_entries(path):
    with path.open(encoding="utf-8") as f:
        for line in f:
            x = json.loads(line)
            if "entry" in x:
                yield x["entry"]


def prepare(args):
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(out, 0o700)
    if sha(args.dataset) != DATASET_SHA:
        raise ValueError("dataset digest does not match preregistration")
    data = read(args.dataset)
    if len(data) != 800 or collections.Counter(r["gold"] for r in data) != {
        "bug": 200, "feature": 200, "docs": 200, "question": 200
    }:
        raise ValueError("dataset size or classes differ from preregistration")
    if len({(r["repo"], r["number"]) for r in data}) != 800:
        raise ValueError("duplicate issue ID")
    if any(not r["title"] or not r["body"] for r in data):
        raise ValueError("missing title or body")
    binary = args.jpp.resolve()
    compare, strategy = HERE / "evidence_compare.jpp", HERE / "evidence_strategy.jpp"
    manifest_path, mapping_path = out / "manifest.json", out / "private-map.json"
    configuration = {
        "prereg_commit": "803a25dc0", "dataset_sha256": DATASET_SHA,
        "binary_sha256": sha(binary), "profile_sha256": sha(args.profile),
        "sources_sha256": {**sources(compare), **sources(strategy)},
        "driver_sha256": sha(Path(__file__).resolve()), "model": MODEL,
        "arms": list(ARMS), "batch_size": BATCH, "batches_per_arm": 16,
        "per_batch_budget_usd": PER_BATCH_CAP, "per_arm_budget_usd": PER_ARM_CAP,
        "planned_total_budget_usd": TOTAL_PLANNED_CAP,
        "companion_mode": "CLI default (same)", "cells": "CLI default",
    }
    if manifest_path.exists():
        if read(manifest_path) != configuration:
            raise ValueError("pinned configuration changed; refusing resume")
        mapping = read(mapping_path)
        if sha(out / "pinned-jpp") != configuration["binary_sha256"]:
            raise ValueError("pinned binary changed")
    else:
        if mapping_path.exists() or (out / "pinned-jpp").exists():
            raise ValueError("incomplete setup requires manual inspection")
        salt = secrets.token_bytes(32)
        mapping = [{"id": hmac.new(salt, f'{r["repo"]}#{r["number"]}'.encode(),
                                    hashlib.sha256).hexdigest()[:24],
                    "repo": r["repo"], "number": r["number"], "gold": r["gold"]}
                   for r in data]
        if len({r["id"] for r in mapping}) != 800:
            raise ValueError("anonymous ID collision")
        write(mapping_path, mapping)
        shutil.copy2(binary, out / "pinned-jpp")
        os.chmod(out / "pinned-jpp", 0o700)
        write(manifest_path, configuration)
    for arm in ARMS:
        for batch in range(16):
            start = batch * BATCH
            part, mapped = data[start:start+BATCH], mapping[start:start+BATCH]
            inputs = {"arm": arm,
                      "rows": [{"id": m["id"], "title": d["title"]} for d, m in zip(part, mapped)],
                      "bodies": {} if arm == "A" else {m["id"]: d["body"] for d, m in zip(part, mapped)}}
            path = out / arm / f"batch-{batch:02d}" / "input.json"
            if path.exists() and read(path) != inputs:
                raise ValueError("saved batch input changed")
            if not path.exists():
                write(path, inputs)
    return configuration, mapping


def spent(out):
    totals = collections.Counter()
    for arm in ARMS:
        for path in (out / arm).glob("batch-*/report.json"):
            value = read(path).get("cost", {}).get("usd")
            if not isinstance(value, (float, int)) or not math.isfinite(value) or value < 0:
                raise ValueError("missing or invalid usage estimate")
            totals[arm] += value
    return totals


def execute(args, mapping):
    out = args.out.resolve()
    completed_now = 0
    for arm in ARMS:
        for batch in range(16):
            folder = out / arm / f"batch-{batch:02d}"
            report, ledger, log = folder / "report.json", folder / "ledger.jsonl", folder / "run.log"
            ids = [m["id"] for m in mapping[batch*BATCH:(batch+1)*BATCH]]
            if report.exists() and ledger.exists() and (folder / "complete.json").exists():
                verify_report(read(report), ids)
                continue
            if report.exists() or ledger.exists() or log.exists() or (folder / "started.json").exists():
                raise RuntimeError(f"{arm}/{batch:02d} is incomplete; preserved for budget and retry review")
            totals = spent(out)
            if totals[arm] + PER_BATCH_CAP > PER_ARM_CAP or sum(totals.values()) + PER_BATCH_CAP > TOTAL_PLANNED_CAP:
                raise RuntimeError("estimated budget reservation reached; stopped before request")
            program = HERE / ("evidence_strategy.jpp" if arm == "D" else "evidence_compare.jpp")
            cmd = [str(out / "pinned-jpp"), "run", str(program), "--input", str(folder / "input.json"),
                   "--backend", "live", "--model", MODEL, "--profile", str(args.profile.resolve()),
                   "--confirm", "--output", str(report), "--ledger-out", str(ledger)]
            if arm in ("B", "D"):
                cache = folder / "cache"
                cache.mkdir(exist_ok=True, mode=0o700)
                for source_arm in ("A", "C"):
                    source = out / source_arm / f"batch-{batch:02d}" / "ledger.jsonl"
                    if not source.exists():
                        raise ValueError("earlier arm ledger is missing")
                    shutil.copy2(source, cache / f"{source_arm}.jsonl")
                cmd += ["--cache", str(cache)]
            write(folder / "started.json", {"arm": arm, "batch": batch, "count": len(ids),
                                             "known_spent_before": dict(totals)})
            print(f"START {arm} {batch+1}/16; estimated total ${sum(totals.values()):.5f}", flush=True)
            with log.open("w", encoding="utf-8") as f:
                os.chmod(log, 0o600)
                try:
                    proc = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, timeout=args.timeout)
                except subprocess.TimeoutExpired:
                    raise RuntimeError(f"{arm}/{batch:02d} timed out; charges may be unreported") from None
            if proc.returncode != 0 or not report.exists() or not ledger.exists():
                raise RuntimeError(f"{arm}/{batch:02d} CLI failed ({proc.returncode}); charges may be unreported")
            result = read(report)
            verify_report(result, ids)
            if not list(ledger_entries(ledger)):
                raise ValueError("empty ledger")
            write(folder / "complete.json", {"report_sha256": sha(report), "ledger_sha256": sha(ledger),
                                              "estimated_usd": result["cost"]["usd"]})
            totals = spent(out)
            print(f"DONE {arm} {batch+1}/16; calls={result['cost'].get('calls')} "
                  f"tokens={result['cost'].get('tokens')} batch=${result['cost']['usd']:.5f} "
                  f"arm=${totals[arm]:.5f} total=${sum(totals.values()):.5f}", flush=True)
            if totals[arm] > PER_ARM_CAP or sum(totals.values()) >= TOTAL_PLANNED_CAP:
                raise RuntimeError("estimated cost reached registered stop; no further requests")
            if any(p.get("cause") == "budget" for p in result["value"].get("pending", [])):
                raise RuntimeError("batch exhausted its budget; stopped before further requests")
            completed_now += 1
            if args.max_batches and completed_now >= args.max_batches:
                return


def outcome(report, position, row, gold):
    category = row.get("category")
    if category is not None:
        predicted = LABELS[category]
        return ("correct" if predicted == gold else "incorrect"), predicted, None
    pending = [x for x in report["value"].get("pending", []) if x.get("pos") == position]
    dropped = [x for x in report["value"].get("dropped", []) if x.get("pos") == position]
    if pending:
        cause = pending[0].get("cause")
        return ("technical" if cause in BAD_CAUSES or not cause else "unresolved"), None, cause
    if dropped:
        return "unresolved", None, dropped[0].get("exit")
    return "technical", None, "missing-result"


def paired(rows, arm):
    valid = [r for r in rows if r["A_status"] != "technical" and r[f"{arm}_status"] != "technical"]
    a_only = sum(r["A_status"] == "correct" and r[f"{arm}_status"] != "correct" for r in valid)
    b_only = sum(r["A_status"] != "correct" and r[f"{arm}_status"] == "correct" for r in valid)
    both = sum(r["A_status"] == "correct" and r[f"{arm}_status"] == "correct" for r in valid)
    neither = len(valid) - both - a_only - b_only
    n = a_only + b_only
    p = 1.0 if n == 0 else min(1.0, 2 * sum(math.comb(n, k) for k in range(min(a_only, b_only)+1)) / 2**n)
    return {"valid_pairs": len(valid), "both_correct": both, "A_only": a_only,
            f"{arm}_only": b_only, "neither_correct": neither, "mcnemar_exact_two_sided_p": p,
            "paired_difference_per_800": (b_only-a_only)/800,
            "all_rows_difference_per_800": (sum(r[f"{arm}_status"] == "correct" for r in rows)
                                            - sum(r["A_status"] == "correct" for r in rows))/800,
            "interpretation": ("descriptive_only" if arm != "B" else
                               "insufficient_pairs" if len(valid) < 760 else
                               "support" if b_only > a_only and p < .05 else
                               "opposite" if a_only > b_only and p < .05 else "inconclusive")}


def analyze(args, mapping):
    out = args.out.resolve()
    ids = [m["id"] for m in mapping]
    rows = [{"id": m["id"], "gold": m["gold"]} for m in mapping]
    summary = {"dataset_sha256": DATASET_SHA, "n": 800, "arms": {}, "comparisons": {}}
    for arm in ARMS:
        stats = collections.Counter()
        diag = collections.Counter()
        evidence = collections.Counter()
        cache = collections.Counter()
        cost = collections.Counter()
        per_class = {g: collections.Counter() for g in ("bug", "feature", "docs", "question")}
        for batch in range(16):
            folder = out / arm / f"batch-{batch:02d}"
            report_path, ledger_path = folder / "report.json", folder / "ledger.jsonl"
            if not (folder / "complete.json").exists():
                for i in range(batch*BATCH, (batch+1)*BATCH):
                    rows[i].update({f"{arm}_status": "technical", f"{arm}_prediction": None})
                    stats["technical"] += 1
                    per_class[rows[i]["gold"]]["technical"] += 1
                continue
            report = read(report_path)
            verify_report(report, ids[batch*BATCH:(batch+1)*BATCH])
            for k in ("calls", "tokens", "usd", "replayed"):
                cost[k] += report["cost"].get(k, 0)
            for k in ("cross_run", "same_run", "saved_calls"):
                cache[k] += report.get("cache", {}).get(k, 0)
            for k, v in report.get("window_over", {}).items():
                evidence[f"window_{k}"] += v
            default_by_key = {u["key"]: u for u in report.get("unsure_default", [])}
            judges, enrich = {}, collections.defaultdict(list)
            for entry in ledger_entries(ledger_path):
                if "Judge" in entry:
                    j = entry["Judge"]
                    judges[j["key"]] = j
                if "Enrich" in entry:
                    e = entry["Enrich"]
                    for k in e.get("of", []):
                        enrich[k].append(e)
            for pos, result in enumerate(report["value"]["rows"]):
                record = rows[batch*BATCH+pos]
                status, predicted, cause = outcome(report, pos, result, record["gold"])
                stats[status] += 1
                per_class[record["gold"]][status] += 1
                if predicted == "unlabelled":
                    stats["unlabelled"] += 1
                record.update({f"{arm}_status": status, f"{arm}_prediction": predicted,
                               f"{arm}_cause": cause, f"{arm}_initial_key": result.get("initial_key"),
                               f"{arm}_resolved_keys": result.get("resolved_keys", []),
                               f"{arm}_diagnosis": result.get("diagnosis"),
                               f"{arm}_diagnostic_key": result.get("diagnostic_key")})
                diag[result.get("diagnosis", "not_applicable")] += 1
                initial = result.get("initial_key")
                route = default_by_key.get(initial)
                record[f"{arm}_route"] = route
                if route:
                    evidence["default_entries"] += 1
                    evidence["route_" + str(route.get("route"))] += 1
                    evidence["end_" + str(route.get("end"))] += 1
                keylist = [initial] + result.get("resolved_keys", [])
                operations = [event for k in keylist if k for event in enrich.get(k, [])]
                record[f"{arm}_enrich"] = operations
                already_fetched = False
                for ev in operations:
                    need, got = ev.get("need"), bool(ev.get("got"))
                    evidence[f"requested_{need}"] += 1
                    evidence[f"fetched_{need}"] += int(got)
                    if need == "参照" and not got:
                        evidence["external_reference_unavailable"] += 1
                    if already_fetched and need in ("材料", "语境"):
                        evidence["duplicate_body_requests"] += 1
                        if got:
                            raise ValueError("same body appended twice")
                    already_fetched |= got and need in ("材料", "语境")
                for k in keylist:
                    if k and k in judges:
                        record.setdefault(f"{arm}_readings", []).append({
                            "key": k, "answer": judges[k].get("answer"),
                            "reused_from": judges[k].get("reused_from")})
        summary["arms"][arm] = {"counts": dict(stats), "by_gold": {k: dict(v) for k, v in per_class.items()},
                                 "diagnosis": dict(diag), "evidence": dict(evidence),
                                 "cache": dict(cache), "estimated_usage": dict(cost)}
    for arm in ("B", "C", "D"):
        summary["comparisons"][arm+"_vs_A"] = paired(rows, arm)
    write(out / "scored-private.json", rows)
    write(out / "summary.json", summary)
    columns = ["id", "gold"] + [f"{arm}_{suffix}" for arm in ARMS for suffix in ("status", "prediction", "cause", "diagnosis")]
    with (out / "anonymous-scores.csv").open("w", encoding="utf-8", newline="") as f:
        os.chmod(out / "anonymous-scores.csv", 0o600)
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jpp", type=Path, required=True, help="live-enabled J++ executable")
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="private output directory")
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--analyze-only", action="store_true")
    parser.add_argument("--max-batches", type=int, default=0, help="pause after N new batches (0: no limit)")
    parser.add_argument("--timeout", type=int, default=1200, help="per batch seconds")
    args = parser.parse_args()
    try:
        _, mapping = prepare(args)
        if not args.prepare_only and not args.analyze_only:
            execute(args, mapping)
        if not args.prepare_only:
            analyze(args, mapping)
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"STOP: {exc}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
