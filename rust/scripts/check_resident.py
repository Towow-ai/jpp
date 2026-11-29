#!/usr/bin/env python3
"""End-to-end acceptance for resident programs through the standalone CLI."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Iterable, Optional


RUST_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = RUST_ROOT / "examples" / "resident"
FIXTURES = EXAMPLES / "fixtures.json"
PROGRAMS = [EXAMPLES / name for name in ("alpha.jpp", "beta.jpp", "gamma.jpp")]


def fail(message: str) -> None:
    raise SystemExit(f"FAIL: {message}")


def require(condition: bool, message: str) -> None:
    if not condition:
        fail(message)


def run(command: Iterable[str], *, cwd: Path = RUST_ROOT, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    argv = [str(part) for part in command]
    try:
        result = subprocess.run(
            argv,
            cwd=cwd,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        fail(f"timed out after {timeout}s: {' '.join(argv)}\n{exc.stderr or ''}")
    if result.returncode:
        fail(
            f"command exited {result.returncode}: {' '.join(argv)}\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return result


def parse_rows(stdout: str, context: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line_no, line in enumerate(stdout.splitlines(), 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            fail(f"{context}: stdout line {line_no} is not JSON: {exc}\n{line}")
        require(isinstance(value, dict), f"{context}: stdout line {line_no} is not an object")
        rows.append(value)
    return rows


def write_events(path: Path, events: list[dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events))


def resident_command(jpp: Path, programs: list[Path], event_path: Path, ledger_path: Optional[Path] = None) -> list[str]:
    command = [
        str(jpp),
        "resident",
        *map(str, programs),
        "--events",
        str(event_path),
        "--fixtures",
        str(FIXTURES),
    ]
    if ledger_path is not None:
        command.extend(["--ledger-out", str(ledger_path)])
    return command


def fresh_snapshot(
    jpp: Path,
    programs: list[Path],
    snapshot: dict[str, Any],
    directory: Path,
    label: str,
    ledger_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Run a new resident engine from empty state for one complete input snapshot."""
    event_path = directory / f"{label}.jsonl"
    write_events(event_path, [{"put": snapshot, "calls": 32}])
    result = run(resident_command(jpp, programs, event_path, ledger_path), cwd=directory)
    rows = parse_rows(result.stdout, f"independent recompute {label}")
    require(len(rows) == 1, f"independent recompute {label}: expected one output row, got {len(rows)}")
    row = rows[0]
    require(not row["suspended"], f"independent recompute {label} left suspended programs: {row['suspended']}")
    require(all(p["state"] != "running" for p in row["programs"].values()), f"independent recompute {label} left a running publication")
    return row["programs"]


def main_events(jpp: Path, scratch: Path) -> tuple[list[dict[str, Any]], int]:
    event_path = EXAMPLES / "events.jsonl"
    events = [json.loads(line) for line in event_path.read_text().splitlines() if line.strip()]
    require(len(events) == 6, f"events.jsonl should contain six host events, got {len(events)}")
    result = run(resident_command(jpp, PROGRAMS, event_path))
    rows = parse_rows(result.stdout, "alpha/beta/gamma event run")
    require(len(rows) == len(events), f"expected {len(events)} event outputs, got {len(rows)}")

    for index, (event, row) in enumerate(zip(events, rows), 1):
        require(row.get("epoch") == index, f"event {index}: epoch mismatch")
        require(row["calls"] <= event["calls"], f"event {index}: consumed {row['calls']} calls above its grant {event['calls']}")

    first = rows[0]
    require(first["calls"] == 2 and first["suspended"] == ["alpha"], "event 1 must spend the shared two-call grant and suspend alpha")
    first_calls = {
        name: sum(a["calls"] for a in first["attempts"] if a["program"] == name and a["phase"] == "finished")
        for name in ("alpha", "beta")
    }
    require(first_calls == {"alpha": 1, "beta": 1}, f"event 1 did not share calls across alpha and beta: {first_calls}")
    alpha_progress = next((a for a in first["attempts"] if a["program"] == "alpha" and a["phase"] == "progress"), None)
    beta_progress = next((a for a in first["attempts"] if a["program"] == "beta" and a["phase"] == "progress"), None)
    require(alpha_progress is not None and alpha_progress["publication"][2]["status"] == "mid", "alpha did not expose its intermediate value")
    require(
        beta_progress is not None
        and beta_progress["publication"][2]["status"] == "observed"
        and beta_progress["publication"][2]["alpha_status"] == "mid",
        "beta did not consume alpha's intermediate value",
    )
    require("exit_kind(cut(judge(" in PROGRAMS[0].read_text() and "exit_kind(cut(judge(" in PROGRAMS[1].read_text(), "alpha and beta must bridge readings to transferable scalar values")

    resumed = rows[1]
    alpha_resume = next((a for a in resumed["attempts"] if a["program"] == "alpha" and a["phase"] == "finished"), None)
    require(alpha_resume is not None and alpha_resume["calls"] == 1 and "resume" in alpha_resume["reason"], "event 2 did not explicitly resume alpha with one call")
    require(not resumed["suspended"], "event 2 should settle the resumed computation")

    same_value = rows[2]
    require(not same_value["attempts"] and same_value["calls"] == 0, "putting the same facts value caused recomputation")
    require(same_value["programs"] == resumed["programs"], "same-value event changed a publication")

    unrelated = rows[3]
    require({a["program"] for a in unrelated["attempts"]} == {"gamma"}, "noise-only event did not stay on the gamma branch")
    require(unrelated["programs"]["alpha"]["value"] == same_value["programs"]["alpha"]["value"], "unrelated noise changed alpha")
    require(unrelated["programs"]["beta"]["value"] == same_value["programs"]["beta"]["value"], "unrelated noise changed beta")
    require(unrelated["programs"]["gamma"]["value"]["noise"] == "branch two", "gamma did not publish the changed noise")

    changed = rows[4]
    new_facts = events[4]["put"]["facts"]
    require(changed["calls"] == 3 and not changed["suspended"], "changed facts did not finish inside the three-call grant")
    require(changed["programs"]["alpha"]["value"]["facts"] == new_facts, "alpha did not publish the added facts")
    require(changed["programs"]["beta"]["value"]["facts"] == new_facts, "beta did not observe the added facts")
    require(changed["programs"]["alpha"]["value"]["deadline"] == "ignore", "alpha's second fixed reading was not reflected")
    require(changed["programs"]["beta"]["value"]["alpha_status"] == "done", "beta did not refresh after alpha completed")

    removed = rows[5]
    require(removed["calls"] == 0 and not removed["suspended"], "removal should not consume judgment calls")
    require(removed["programs"]["alpha"]["value"] == {"status": "withdrawn"}, "alpha did not withdraw after facts were removed")
    require(removed["programs"]["beta"]["value"] == {"status": "withdrawn"}, "beta did not retract its result after alpha withdrew")

    snapshot: dict[str, Any] = {}
    comparisons = 0
    dependencies = {"alpha": (), "beta": ("alpha",), "gamma": ()}
    for index, (event, row) in enumerate(zip(events, rows), 1):
        snapshot.update(event.get("put", {}))
        for key in event.get("remove", []):
            snapshot.pop(key, None)
        unstable = set(row["suspended"])
        unstable.update(name for name, value in row["programs"].items() if value["state"] == "running")
        changed_set = True
        while changed_set:
            changed_set = False
            for name, upstream in dependencies.items():
                if name not in unstable and any(dep in unstable for dep in upstream):
                    unstable.add(name)
                    changed_set = True
        stable_names = sorted(set(row["programs"]) - unstable)
        expected = fresh_snapshot(jpp, PROGRAMS, snapshot, scratch, f"resident-event-{index}")
        for name in stable_names:
            require(row["programs"][name]["value"] == expected[name]["value"], f"event {index}: stable {name} value differs from independent full recompute")
            comparisons += 1
    return rows, comparisons


def stale_case(jpp: Path, scratch: Path) -> None:
    events = [
        {
            "put": {"facts": "old facts while an attempt is running"},
            "calls": 3,
            "during_progress": {"put": {"facts": "new facts arrive during progress"}},
        }
    ]
    event_path = scratch / "stale-events.jsonl"
    write_events(event_path, events)
    result = run(resident_command(jpp, [EXAMPLES / "stale.jpp"], event_path))
    rows = parse_rows(result.stdout, "stale attempt")
    require(len(rows) == 1, "stale attempt should emit one event result")
    row = rows[0]
    old_progress = any(
        a["program"] == "stale"
        and a["phase"] == "progress"
        and a["publication"][2].get("facts") == "old facts while an attempt is running"
        for a in row["attempts"]
    )
    rejected = any(a["program"] == "stale" and a["phase"] == "finished" and a["n"] == 1 and not a["accepted"] for a in row["attempts"])
    accepted_old_final = any(
        a["program"] == "stale"
        and a["phase"] == "finished"
        and a["accepted"]
        and a["publication"][2].get("facts") == "old facts while an attempt is running"
        for a in row["attempts"]
    )
    final_value = row["programs"]["stale"]["value"]
    require(old_progress and rejected and not accepted_old_final, "the stale old attempt was not rejected after progress was superseded")
    require(final_value["facts"] == "new facts arrive during progress" and final_value["status"] == "done", "the new facts did not become the final publication")

    expected = fresh_snapshot(jpp, [EXAMPLES / "stale.jpp"], {"facts": "new facts arrive during progress"}, scratch, "stale-independent")
    require(final_value == expected["stale"]["value"], "stale scenario final value differs from independent full recompute")


def streaming_case(jpp: Path, scratch: Path) -> None:
    run_dir = scratch / "streaming"
    run_dir.mkdir()
    ledger = run_dir / "stream.ledger.jsonl"
    command = [
        str(jpp),
        "resident",
        str(EXAMPLES / "streaming.jpp"),
        "--events",
        "-",
        "--fixtures",
        str(FIXTURES),
        "--ledger-out",
        str(ledger),
    ]
    try:
        process = subprocess.Popen(
            command,
            cwd=run_dir,
            text=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=1,
        )
    except OSError as exc:
        fail(f"could not start stdin resident process: {exc}")

    try:
        assert process.stdin is not None
        process.stdin.write(json.dumps({"put": {"facts": "old streaming facts"}, "calls": 4}) + "\n")
        process.stdin.flush()
        signal_path = run_dir / "signal.json"
        deadline = time.monotonic() + 10
        while not signal_path.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.005)
        require(signal_path.exists(), "streaming program did not reach its write_json progress point")
        require(json.loads(signal_path.read_text()) == {"ready": True}, "streaming action did not write its expected signal")
        process.stdin.write(json.dumps({"put": {"facts": "new streaming facts"}, "calls": 4}) + "\n")
        process.stdin.flush()
        process.stdin.close()
        process.stdin = None
        stdout, stderr = process.communicate(timeout=30)
    except BaseException:
        if process.poll() is None:
            process.kill()
        try:
            process.communicate(timeout=5)
        except Exception:
            pass
        raise
    require(process.returncode == 0, f"stdin resident exited {process.returncode}\nstdout:\n{stdout}\nstderr:\n{stderr}")
    rows = parse_rows(stdout, "stdin streaming resident")
    require(len(rows) == 2, f"stdin streaming should emit two event rows, got {len(rows)}\n{stderr}")
    require(rows[0]["interrupted"] is True, "stdin update did not interrupt the old in-flight attempt")
    stale_finished = any(a["phase"] == "finished" and a["n"] == 1 and not a["accepted"] for a in rows[0]["attempts"])
    require(stale_finished, "stdin update did not reject the superseded attempt")
    final_value = rows[1]["programs"]["stream"]["value"]
    require(final_value["facts"] == "new streaming facts" and final_value["status"] == "done", "stdin update did not produce the new stable value")
    require(ledger.exists() and ledger.stat().st_size > 0, "streaming action run did not record its resident ledger")
    expected = fresh_snapshot(
        jpp,
        [EXAMPLES / "streaming.jpp"],
        {"facts": "new streaming facts"},
        scratch,
        "streaming-independent",
        ledger_path=scratch / "streaming-independent.ledger.jsonl",
    )
    require(final_value == expected["stream"]["value"], "stdin final value differs from independent full recompute")


def main() -> int:
    parser = argparse.ArgumentParser(description="Accept the resident language through the standalone jpp CLI.")
    parser.add_argument("--jpp", default=str(RUST_ROOT / "target" / "debug" / "jpp"), help="jpp CLI binary (defaults to this checkout's target/debug/jpp)")
    args = parser.parse_args()
    jpp = Path(args.jpp).expanduser().resolve()
    require(jpp.is_file() and jpp.stat().st_mode & 0o111, f"--jpp is not an executable file: {jpp}")
    require(FIXTURES.is_file(), f"resident fixtures are missing: {FIXTURES}")

    names = ("alpha.jpp", "beta.jpp", "gamma.jpp", "stale.jpp", "streaming.jpp")
    for name in names:
        result = run([jpp, "check", EXAMPLES / name])
        require(result.returncode == 0, f"static check failed: {name}")
    print(f"PASS: CLI static check for {len(names)} resident examples")

    with tempfile.TemporaryDirectory(prefix="jpp-resident-check-") as temporary:
        scratch = Path(temporary)
        rows, stable_comparisons = main_events(jpp, scratch)
        print(
            "PASS: alpha/beta/gamma event stream; shared two-call grant, explicit resume, "
            "same-value reuse, unrelated branch, add/remove, and stable value comparisons "
            f"({stable_comparisons} program snapshots across {len(rows)} events)"
        )
        stale_case(jpp, scratch)
        print("PASS: stale in-flight attempt rejected; final value matches a fresh full recompute")
        streaming_case(jpp, scratch)
        print("PASS: real stdin event interrupts a running attempt; final value matches a fresh full recompute")
    print(f"Resident CLI acceptance passed: {jpp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
