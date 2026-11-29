#!/usr/bin/env python3
"""Run the preregistered, paid four-arm comparison against live JEV.

The generator and internal routing are fixed, so the field-summary arm tests the
transport of the changed summary, not its effect on a real generator's quality.
The four sets of source libraries are reconstructed from the specified commits.
Raw results and ledgers are kept in --out, outside the disposable source copies.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile


BASE = "b7b71eb"
FIELDS = "8d7a64e"
PATH_IN_REPO = "rust"
ARM_NAMES = ("old", "fields", "labels", "both")


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, stdout=subprocess.PIPE).stdout


def extract(repo, revision, path, destination):
    blob = git(repo, "archive", f"{revision}:{path}")
    destination.mkdir(parents=True, exist_ok=True)
    # git archive reads only our own committed repository, not an external archive.
    with tarfile.open(fileobj=io.BytesIO(blob)) as tar:
        tar.extractall(destination)


def apply_labels(repo, arm, revision):
    files = [f"{PATH_IN_REPO}/lib/derive/{name}" for name in
             ("node.jpp", "elicit.jpp", "premise.jpp", "rules.jpp")]
    patch = git(repo, "diff", "--unified=0", FIELDS, revision, "--", *files)
    subprocess.run(["git", "apply", "--unidiff-zero", "-p2", "-"],
                   input=patch, cwd=arm, check=True)


def summarize(sample, results):
    truth = {x["id"]: x["truth"] for x in sample["items"]}
    statuses = {}
    for name, result in results.items():
        rows = result["out"]["value"]
        if len(rows) != len(sample["items"]):
            raise ValueError(f"{name}: wrong row count")
        statuses[name] = {}
        for original, row in zip(sample["items"], rows):
            value = row.get("fields", {}).get("action")
            statuses[name][original["id"]] = value if isinstance(value, bool) else None
    answer = {}
    baseline = statuses["old"]
    for name, values in statuses.items():
        answer[name] = {
            "correct": sum(v is not None and v == truth[k] for k, v in values.items()),
            "wrong": sum(v is not None and v != truth[k] for k, v in values.items()),
            "undecided": sum(v is None for v in values.values()),
            "flips_vs_old": [{"id": k, "old": baseline[k], "new": v}
                             for k, v in values.items() if baseline[k] != v],
            "input_tokens": sum(x["tokens"] for x in results[name]["observations"]),
            "estimated_usd": sum(x["cost"] for x in results[name]["observations"]),
            "live_calls": results[name]["calls"],
            "same_library_replay_equal": results[name]["same_library_replay_equal"],
        }
    return answer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label-commit", help="default: the commit that added the live comparison")
    parser.add_argument("--out", required=True, type=Path, help="new directory for raw results and summary")
    args = parser.parse_args()
    repo = Path(git(Path.cwd(), "rev-parse", "--show-toplevel").decode().strip())
    if not args.label_commit:
        args.label_commit = git(repo, "log", "-1", "--format=%H", "--diff-filter=A", "--",
                                f"{PATH_IN_REPO}/crates/jpp/tests/derive_factorial_live.rs").decode().strip()
    subprocess.run(["git", "merge-base", "--is-ancestor", FIELDS, args.label_commit], cwd=repo, check=True)
    out = args.out.expanduser().resolve()
    out.mkdir(parents=True, exist_ok=False)
    sample_bytes = git(repo, "show", f"{BASE}:{PATH_IN_REPO}/crates/jpp/tests/data/derive-20261129-truth.json")
    sample = json.loads(sample_bytes)
    with tempfile.TemporaryDirectory(prefix="jpp-derive-factorial-") as td:
        temp = Path(td)
        workspace = temp / "workspace"
        extract(repo, BASE, PATH_IN_REPO, workspace)
        harness = git(repo, "show", f"{args.label_commit}:{PATH_IN_REPO}/crates/jpp/tests/derive_factorial_live.rs")
        (workspace / "crates/jpp/tests/derive_factorial_live.rs").write_bytes(harness)
        (workspace / "crates/jpp/tests/data/derive-20261129-truth.json").write_bytes(sample_bytes)
        arms = {}
        for name in ARM_NAMES:
            root = temp / name
            shutil.copytree(workspace / "lib", root / "lib")
            shutil.copyfile(workspace / "profiles/jev-1.13.0.json", root / "profile.json")
            arms[name] = root
        for name in ("fields", "both"):
            derive = arms[name] / "lib/derive"
            shutil.rmtree(derive)
            extract(repo, FIELDS, f"{PATH_IN_REPO}/lib/derive", derive)
        # The label patch changes the version from 23 to 24. Prepare the baseline
        # label-only copy for that single hunk without adding the field change.
        rules = arms["labels"] / "lib/derive/rules.jpp"
        before = rules.read_text()
        assert before.count('version: "derive-22"') == 1
        rules.write_text(before.replace('version: "derive-22"', 'version: "derive-23"'))
        for name in ("labels", "both"):
            apply_labels(repo, arms[name], args.label_commit)
        env = os.environ.copy()
        sdk = Path("/Library/Developer/CommandLineTools/SDKs/MacOSX26.5.sdk")
        if sdk.is_dir() and not env.get("SDKROOT"):
            env["SDKROOT"] = str(sdk)
        env.setdefault("CARGO_TARGET_DIR", str(repo / PATH_IN_REPO / "target"))
        for name in ARM_NAMES:
            env.update(JPP_DERIVE_ROOT=str(arms[name]), JPP_DERIVE_RESULTS=str(out), JPP_DERIVE_ARM=name)
            print(f"Running {name}", flush=True)
            subprocess.run(["cargo", "test", "--locked", "-p", "jpp", "--features", "live",
                            "--test", "derive_factorial_live", "real_judge_fixed_generation", "--", "--ignored", "--exact", "--nocapture"],
                           cwd=workspace, env=env, check=True)
        results = {name: json.loads((out / f"{name}.json").read_text()) for name in ARM_NAMES}
        summary = {"base_commit": BASE, "field_commit": FIELDS, "label_commit": args.label_commit,
                   "sample_sha256": hashlib.sha256(sample_bytes).hexdigest(),
                   "scope": "fixed generator; live JEV only for final binary judgments",
                   "arms": summarize(sample, results)}
        (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
