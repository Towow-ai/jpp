"""公开入口：撮合引擎、两个 J++ 常驻程序和世界帧共用同一份事件。"""
import json
import os
import subprocess
import sys
from pathlib import Path


HERE = Path(__file__).resolve().parent
JPP = Path(os.environ.get("JPP_BIN", str(HERE.parents[2] / "rust/target/debug/jpp")))


def test_shared_world_live_trace_and_full_recompute(tmp_path):
    result = subprocess.run(
        [sys.executable, str(HERE / "run.py"), "--out", str(tmp_path), "--jpp", str(JPP)],
        cwd=HERE.parent, capture_output=True, text=True, timeout=360,
    )
    assert result.returncode == 0, result.stderr
    data = json.loads((tmp_path / "frames.json").read_text())
    streamed = [json.loads(s) for s in (tmp_path / "live-frames.jsonl").read_text().splitlines()]
    assert data["schema_version"] == "shared-world/1"
    assert streamed == data["frames"]
    frames = {f["label"]: f for f in streamed}
    assert {"等待补料", "第三人加入", "补料完成", "条件变化", "成员退出"} <= frames.keys()
    assert any(p["status"] == "needs_info" for p in frames["等待补料"]["proposals"])
    assert any(m["id"] == "c" and m["present"] for m in frames["第三人加入"]["members"])
    assert any(p["status"] == "ready" and {"a", "b", "c"} <= set(p["members"])
               for p in frames["补料完成"]["proposals"])
    assert any(p["status"] in {"changed", "blocked"} for p in frames["条件变化"]["proposals"])
    assert any(p["status"] == "withdrawn" for p in frames["成员退出"]["proposals"])
    assert any(a["type"] == "information_supplied" for a in frames["补料完成"]["actions"])
    engine_events = {r["event_id"]: r["event"] for r in
                     map(json.loads, (tmp_path / "engine-events.jsonl").read_text().splitlines())}
    resident_rows = [json.loads(s) for s in (tmp_path / "resident-events.jsonl").read_text().splitlines()]
    assert len(resident_rows) == len(streamed)
    baseline_unrelated = next(p for p in streamed[0]["proposals"] if p["id"] == "cfg:d+e")
    seen = {}
    for f, row in zip(streamed, resident_rows):
        assert f["event_id"] and f["version"] >= 1 and f["trace"]["source_event_id"]
        assert all({"place_id", "label", "x", "z"} <= m["location"].keys() for m in f["members"])
        assert all(a["source_event_id"] in engine_events for a in f["actions"])
        assert all(p["source_event_id"] in engine_events for p in f["proposals"])
        for proposal in f["proposals"]:
            if proposal["status"] in {"draft", "ready"}:
                source = engine_events[proposal["source_event_id"]]
                assert source["cell"] == "plan" and source["key"] == [proposal["id"]]
                assert proposal["status"] == ("draft" if source["value"]["draft"] else "ready")
                assert proposal["summary"] == source["value"]["summary"]
        for action in f["actions"]:
            source = engine_events[action["source_event_id"]]
            action_cell = {
                "member_join": "world", "member_update": "world", "member_leave": "world",
                "information_requested": None, "information_answered": None,
                "information_supplied": "reply", "information_withdrawn": "reply",
                "proposal_formed": "config", "proposal_blocked": "config", "proposal_withdrawn": "config",
                "plan_drafted": "plan", "plan_ready": "plan", "plan_removed": "plan",
            }
            assert action["type"] in action_cell
            if action_cell[action["type"]] is None:
                assert source["type"] == "disclose_request"
            else:
                assert source["type"] == "publish" and source["cell"] == action_cell[action["type"]]
            if action["type"] in {"member_leave", "information_withdrawn", "proposal_blocked", "proposal_withdrawn", "plan_removed"}:
                assert source["status"] == "removed"
            if source.get("type") == "publish" and source.get("cell") == "plan" and source.get("status") != "removed":
                assert action["type"] == ("plan_drafted" if source["value"].get("draft") else "plan_ready")
        assert {o["proposal_id"] for o in f["objects"]} == {p["id"] for p in f["proposals"]}
        assert next(p for p in f["proposals"] if p["id"] == "cfg:d+e") == baseline_unrelated
        progress = [a for a in row["attempts"] if a["program"] == "matching" and a["phase"] == "progress"
                    and a["accepted"] and a["publication"][2]["event_id"] == f["event_id"]]
        consumed = [a for a in row["attempts"] if a["program"] == "world" and a["accepted"]
                    and a["publication"][2]["phase"] == "progress"
                    and a["publication"][2]["event_id"] == f["event_id"] and ["Peek", "matching"] in a["reads"]]
        assert progress and consumed
        for p in f["proposals"]:
            if p["id"] in seen and p != seen[p["id"]]:
                assert p["version"] > seen[p["id"]]["version"]
            seen[p["id"]] = p
    check = json.loads((tmp_path / "verification.json").read_text())
    assert check["checkpoints"] and all(x["match_equal"] and x["world_equal"] for x in check["checkpoints"])
    assert check["unrelated_unchanged"]
    assert all(x["trace_valid"] and x["progress_consumed"] for x in check["checkpoints"])
    assert check["stale_attempt_rejected"] and not check["withdrawn_resurrected"]
    stats = json.loads((tmp_path / "metadata.json").read_text())
    assert stats["engine_event_count"] == len(engine_events)
    assert stats["engine_stats"]["calls"] > 0 and stats["engine_stats"]["questions"] > 0
    assert stats["native_calls"] == 0 and len(stats["jpp_sha256"]) == 64
