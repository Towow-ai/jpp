#!/usr/bin/env python3
"""真实通爻引擎发布 → Rust J++ 撮合常驻 → 世界常驻；固定判断，离线可重放。"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

from network import CATEGORY, GRANTED, Network, ORDER, pack, visible_change

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
DEFAULT_JPP = ROOT / "rust/target/debug/jpp"
PROGRAMS = [HERE / "matching.jpp", HERE / "world.jpp"]


def write_line(stream, value):
    stream.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n")
    stream.flush()


class Residents:
    def __init__(self, jpp: Path, out: Path):
        self.stderr = (out / "resident-stderr.txt").open("w", encoding="utf-8")
        self.process = subprocess.Popen(
            [str(jpp), "resident", *map(str, PROGRAMS), "--events", "-",
             "--ledger-out", str(out / "resident-ledger.jsonl")],
            cwd=HERE, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.stderr,
            text=True, bufsize=1,
        )

    def send(self, event):
        write_line(self.process.stdin, event)
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError(f"常驻进程停止（退出码 {self.process.poll()}）；见 resident-stderr.txt")
        return json.loads(line)

    def close(self):
        self.process.stdin.close()
        code = self.process.wait(timeout=30)
        self.stderr.close()
        if code:
            raise RuntimeError(f"常驻进程退出码 {code}；见 resident-stderr.txt")


def fresh_residents(jpp, network):
    with tempfile.TemporaryDirectory(prefix="shared-world-recompute-") as temp:
        events = Path(temp) / "events.jsonl"
        events.write_text(json.dumps({"put": {"network": network}, "calls": 0}, ensure_ascii=False) + "\n")
        p = subprocess.run([str(jpp), "resident", *map(str, PROGRAMS), "--events", str(events)],
                           cwd=HERE, capture_output=True, text=True, timeout=30, check=False)
        if p.returncode:
            raise RuntimeError(f"独立重算常驻程序失败：{p.stderr}")
        return json.loads(p.stdout.splitlines()[-1])


def world_semantics(value):
    """当前有效状态可由全量输入重算；撤回历史与瞬时动作另从事件轨迹检查。"""
    def location(p):
        return tuple(p[k] for k in ("place_id", "label", "x", "z"))
    members = sorted((m["id"], m["name"], m["role"], location(m["location"]))
                     for m in value["members"] if m["present"])
    proposals = sorted((p["id"], tuple(p["members"]), p["status"], p["title"], p["summary"],
                        p["shape"], tuple(sorted(p["roles"].items())), location(p["location"]))
                       for p in value["proposals"] if p["status"] not in {"blocked", "withdrawn"})
    objects = sorted((o["id"], o["kind"], o["proposal_id"], tuple(o["members"]), o["status"], o["shape"],
                      o["summary"], tuple(sorted(o["roles"].items())), location(o["location"]))
                     for o in value["objects"] if o["status"] not in {"blocked", "withdrawn"})
    return {"members": members, "proposals": proposals, "objects": objects}


def verify_trace(frame, records):
    """核每个动作、方案和世界物体均能回指引擎的实际发布。"""
    by_id = {r["event_id"]: r for r in records}
    current = frame["trace"]["engine_event_ids"]
    if any(i not in by_id for i in current):
        return False
    changes = [c for i in current if (c := visible_change(by_id[i]))]
    if len(changes) != len(frame["actions"]):
        return False
    for change, action in zip(changes, frame["actions"]):
        cell, status = change["cell"], change["status"]
        if cell == "world":
            kind = "member_leave" if status == "removed" else "member_update" if change["previous"] else "member_join"
        elif cell == "request":
            kind = "information_requested" if status == "sent" else "information_answered"
        elif cell == "reply":
            kind = "information_withdrawn" if status == "removed" else "information_supplied"
        elif cell == "config":
            kind = ("proposal_withdrawn" if change["reason"] == "leave" else "proposal_blocked") if status == "removed" else "proposal_formed"
        else:
            kind = "plan_removed" if status == "removed" else "plan_drafted" if change["draft"] else "plan_ready"
        if (action["id"] != "action:" + change["event_id"] or action["type"] != kind
                or action["actors"] != change["members"] or action["proposal_id"] != change["proposal_id"]
                or action["location"] != change["location"] or action["source_event_id"] != change["event_id"]):
            return False
    objects = {o["proposal_id"]: o for o in frame["objects"]}
    if len(objects) != len(frame["proposals"]):
        return False
    for proposal in frame["proposals"]:
        obj = objects.get(proposal["id"])
        if not obj or any(obj[k] != proposal[k] for k in ("members", "status", "shape", "roles", "summary", "location", "source_event_id")):
            return False
        if obj["id"] != "object:" + proposal["id"] or obj["kind"] != "collaboration":
            return False
        source = by_id.get(proposal["source_event_id"])
        if not source:
            return False
        event = source["event"]
        if proposal["version"] != int(proposal["source_event_id"].split("-")[-1]):
            return False
        if proposal["cell_version"] != event.get("version"):
            return False
        if proposal["status"] == "needs_info":
            if event.get("type") != "disclose_request" or "request:" + event.get("id", "") != proposal["id"]:
                return False
        else:
            expected_cells = ({"config", "plan"} if proposal["status"] == "matching" else
                              {"config"} if proposal["status"] in {"blocked", "withdrawn"} else {"plan"})
            if event.get("type") != "publish" or event.get("cell") not in expected_cells or event.get("key") != [proposal["id"]]:
                return False
            if event.get("cell") == "plan" and proposal["status"] == "matching" and event.get("status") != "removed":
                return False
            if proposal["status"] in {"draft", "ready"}:
                value = event.get("value") or {}
                if ((proposal["status"] == "draft") != bool(value.get("draft"))
                        or proposal["title"] != value.get("title")
                        or proposal["summary"] != value.get("summary")):
                    return False
            if proposal["status"] in {"blocked", "withdrawn"}:
                if event.get("status") != "removed" or (event.get("prev") or {}).get("members") != proposal["members"]:
                    return False
                if (source["operation"] == "leave") != (proposal["status"] == "withdrawn"):
                    return False
    return True


def effective_inputs(records):
    """独立折叠已写盘的宿主输入，只保留检查点仍有效的材料与披露。"""
    worlds, grants = {}, {}
    for event in records:
        operation, person = event["operation"], event["person"]
        if operation == "join":
            worlds[person] = event["value"]
        elif operation == "update":
            if person not in worlds:
                raise RuntimeError(f"更新了不在场的成员：{person}")
            worlds[person] = event["value"]["pack"]
        elif operation == "grant":
            grants[(person, event["recipient"])] = event["value"]["fragments"]
        elif operation == "leave":
            worlds.pop(person, None)
            grants = {pair: fragments for pair, fragments in grants.items() if person not in pair}
        else:
            raise RuntimeError(f"未知输入：{operation}")
    return worlds, grants


async def fresh_network(records):
    worlds, grants = effective_inputs(records)
    network = Network()
    await network.start()
    try:
        for person in ORDER:
            if person in worlds:
                await network.put_value(person, worlds[person], event_id="full-" + person)
        for (owner, recipient), fragments in sorted(grants.items()):
            if owner in worlds and recipient in worlds:
                await network.grant(owner, recipient, fragments=fragments, event_id="full-grant-" + owner + recipient)
        snapshot = network.snapshot("full", 0, "全量重算", 0)
        return network.matching_state(), snapshot, network.engine.stats()
    finally:
        await network.stop()


async def run(out: Path, jpp: Path, step_delay: float):
    started = time.perf_counter()
    out.mkdir(parents=True, exist_ok=True)
    # 每次运行使用新目录，避免覆盖或把上一趟的帧混入当前证据。
    owned = ("frames.json", "live-frames.jsonl", "resident-ledger.jsonl", "engine-events.jsonl",
             "inputs.jsonl", "resident-events.jsonl", "resident-inputs.jsonl", "resident-stderr.txt",
             "verification.json", "metadata.json")
    occupied = [out / n for n in owned if (out / n).exists()]
    if occupied:
        raise RuntimeError("输出目录已有运行结果，请使用新目录：" + ", ".join(map(str, occupied)))
    native = Residents(jpp, out)
    net = Network(out / "engine-events.jsonl")
    inputs = (out / "inputs.jsonl").open("w", encoding="utf-8", buffering=1)
    resident_events = (out / "resident-events.jsonl").open("w", encoding="utf-8", buffering=1)
    native_inputs = (out / "resident-inputs.jsonl").open("w", encoding="utf-8", buffering=1)
    live = (out / "live-frames.jsonl").open("w", encoding="utf-8", buffering=1)
    frames, checks = [], []
    source_n = 0
    first_record = 0
    unrelated_first = None
    old_snapshot = None
    stale_rejected = False
    withdrawn_resurrected = False
    native_calls = 0
    net_closed = native_closed = False
    await net.start()

    async def source(operation, person=None, recipient=None, value=None):
        nonlocal source_n
        source_n += 1
        event_id = f"host-{source_n:04d}"
        if operation == "update":
            value = {"available": bool(value["available"]), "pack": pack(person, available=bool(value["available"]))}
        elif operation == "grant":
            value = {"category": CATEGORY, "fragments": GRANTED}
        event = {"event_id": event_id, "operation": operation, "person": person,
                 "recipient": recipient, "value": value}
        write_line(inputs, event)
        if operation in {"join", "update"}:
            material = value if operation == "join" else value["pack"]
            await net.put_value(person, material, event_id=event_id)
        elif operation == "grant":
            await net.grant(person, recipient, event_id=event_id)
        elif operation == "leave":
            await net.leave(person, event_id=event_id)
        else:
            raise ValueError(operation)
        return event_id

    async def checkpoint(event_id, label, stale_old=None):
        nonlocal first_record, unrelated_first, stale_rejected, withdrawn_resurrected, native_calls
        number = len(frames) + 1
        snapshot = net.snapshot(event_id, number, label, first_record)
        first_record = len(net.records)
        if stale_old is None:
            event = {"put": {"network": snapshot}, "calls": 0}
        else:
            old = dict(stale_old)
            old.update(event_id=event_id + "-old", time=number, label="旧尝试")
            event = {"put": {"network": old}, "calls": 0,
                     "during_progress": {"put": {"network": snapshot}}}
        write_line(native_inputs, event)
        row = native.send(event)
        native_calls += row["calls"]
        write_line(resident_events, row)
        world = row["programs"]["world"]
        matching = row["programs"]["matching"]
        frame = dict(world["value"])
        frame["version"] = world["version"]
        frame["trace"] = {**frame["trace"], "resident_epoch": row["epoch"],
                          "matching_version": matching["version"], "world_version": world["version"]}
        if frame["event_id"] != event_id or frame["phase"] != "settled":
            raise RuntimeError(f"世界常驻未收敛到当前输入：{event_id}: {frame}")
        frames.append(frame)
        write_line(live, frame)

        active_de = next((p for p in frame["proposals"] if p["id"] == "cfg:d+e" and p["status"] in {"ready", "draft"}), None)
        stable_de = active_de
        if stable_de is None:
            raise RuntimeError(f"无关合作不存在：{label}")
        if unrelated_first is None:
            unrelated_first = stable_de
        if stable_de != unrelated_first:
            raise RuntimeError(f"无关合作发生变化：{label}: {stable_de} != {unrelated_first}")

        recorded_inputs = [json.loads(line) for line in (out / "inputs.jsonl").read_text().splitlines() if line]
        independent_state, independent_snapshot, independent_stats = await fresh_network(recorded_inputs)
        independent = fresh_residents(jpp, independent_snapshot)
        match_equal = net.matching_state() == independent_state
        world_equal = world_semantics(frame) == world_semantics(independent["programs"]["world"]["value"])
        trace_valid = verify_trace(frame, net.records)
        progress_consumed = any(a.get("program") == "world" and a.get("accepted")
                                and (a.get("publication") or [None, None, {}])[2].get("phase") == "progress"
                                and (a.get("publication") or [None, None, {}])[2].get("event_id") == event_id
                                for a in row["attempts"])
        checks.append({"event_id": event_id, "label": label, "match_equal": match_equal, "world_equal": world_equal,
                       "trace_valid": trace_valid, "progress_consumed": progress_consumed,
                       "incremental_calls": net.engine.stats()["calls"], "full_calls": independent_stats["calls"],
                       "incremental": net.matching_state(), "full": independent_state})
        if not match_equal or not world_equal or not trace_valid or not progress_consumed:
            raise RuntimeError(f"独立全量重算不同：{label}: {checks[-1]}")
        if stale_old is not None:
            old_n = next((a["n"] for a in row["attempts"] if a.get("program") == "matching"
                          and a.get("phase") == "progress" and a.get("accepted")
                          and (a.get("publication") or [None, None, {}])[2].get("event_id") == event_id + "-old"), None)
            rejected = [i for i, a in enumerate(row["attempts"]) if a.get("program") == "matching"
                        and a.get("n") == old_n and a.get("phase") == "finished" and not a.get("accepted")]
            stale_rejected = old_n is not None and bool(rejected) and not any(
                a.get("accepted") and (a.get("publication") or [None, None, {}])[2].get("event_id") == event_id + "-old"
                for a in row["attempts"][rejected[0] + 1:])
            removed = {p["id"] for p in frame["proposals"] if p["status"] == "withdrawn"}
            live_ids = {p["id"] for p in frame["proposals"] if p["status"] in {"ready", "draft", "matching"}}
            withdrawn_resurrected = bool(removed & live_ids)
            if not removed or not stale_rejected or withdrawn_resurrected:
                raise RuntimeError(f"迟到旧尝试未正确撤销：{row['attempts']}")
        if step_delay:
            await asyncio.sleep(step_delay)
        return snapshot

    try:
        for p in ("d", "e", "a", "b"):
            eid = await source("join", p, value=pack(p))
        await checkpoint(eid, "等待补料")
        eid = await source("join", "c", value=pack("c"))
        await checkpoint(eid, "第三人加入")
        for owner, recipient in (("a", "b"), ("b", "a"), ("a", "c"), ("c", "a"), ("b", "c"), ("c", "b")):
            eid = await source("grant", owner, recipient)
        await checkpoint(eid, "补料完成")
        eid = await source("update", "c", value={"available": False})
        old_snapshot = await checkpoint(eid, "条件变化")
        eid = await source("leave", "a")
        await checkpoint(eid, "成员退出", stale_old=old_snapshot)
        await net.stop()
        net_closed = True
        native.close()
        native_closed = True
        result = {"schema_version": "shared-world/1", "frames": frames,
                  "provenance": {"engine": "app/net.jpx / J++x", "resident": "Rust J++",
                                 "judgment": "离线固定规则读数", "generation": "离线固定生成器",
                                 "participants": "合成角色；real=true 仅用于由宿主提供披露回复",
                                 "network_flags": {"no_cascade": True},
                                 "coordinates": "合成场景坐标；不是地理坐标"}}
        (out / "frames.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        (out / "verification.json").write_text(json.dumps({"checkpoints": checks,
            "unrelated_unchanged": unrelated_first is not None, "stale_attempt_rejected": stale_rejected,
            "withdrawn_resurrected": withdrawn_resurrected}, ensure_ascii=False, indent=2) + "\n")
        sha = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
        stats = net.engine.stats()
        metadata = {"jpp_binary": str(jpp), "jpp_sha256": sha(jpp),
                    "source_sha256": {"app/net.jpx": sha(HERE.parent / "app/net.jpx"),
                                      "matching.jpp": sha(PROGRAMS[0]), "world.jpp": sha(PROGRAMS[1])},
                    "engine_stats": stats, "engine_event_count": len(net.records),
                    "native_calls": native_calls, "full_recompute_calls": [c["full_calls"] for c in checks],
                    "wall_seconds_including_recompute": round(time.perf_counter() - started, 3),
                    "step_delay_seconds": step_delay,
                    "actual_spend_usd": 0.0,
                    "cost_note": "engine_stats.cost_usd 是运行时按默认画像和估算 token 记的模拟成本；固定端口不调用付费服务。",
                    "model": "离线固定规则；所有人物与生成方案均为合成"}
        (out / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps({"out": str(out), "frames": len(frames), "engine_events": len(net.records),
                          "checks": len(checks), "stale_attempt_rejected": stale_rejected,
                          "calls": stats["calls"], "questions": stats["questions"]}, ensure_ascii=False))
    finally:
        if not net_closed:
            await net.stop()
        if not native_closed:
            native.close()
        for stream in (inputs, resident_events, native_inputs, live):
            stream.close()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--jpp", type=Path, default=Path(os.environ.get("JPP_BIN", str(DEFAULT_JPP))))
    p.add_argument("--step-delay", type=float, default=0)
    args = p.parse_args()
    if args.step_delay < 0:
        p.error("--step-delay 必须不小于 0")
    asyncio.run(run(args.out.resolve(), args.jpp.resolve(), args.step_delay))


if __name__ == "__main__":
    main()
