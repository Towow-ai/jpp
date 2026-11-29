"""在现有通爻 J++x 网络上运行可复现的小型协作场景。"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys

APP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP))

from baseline.diff.trajectory import Ev, Truth, view_of, world  # noqa: E402
from baseline.diff.systems import JxPort, Meter, port_ticks, ticks  # noqa: E402
from host.graph import make_do_actions as graph_actions  # noqa: E402
from host.index import FragmentIndex, make_do_actions as index_actions  # noqa: E402
from jx.engine import Engine, VirtualClock  # noqa: E402
from jx.sched import HashEncoder  # noqa: E402


PLACES = {
    "a": {"place_id": "venue", "label": "社区活动场", "x": -13, "z": -5},
    "b": {"place_id": "studio", "label": "空间设计工作室", "x": -4, "z": 2},
    "c": {"place_id": "depot", "label": "配送点", "x": 7, "z": -7},
    "d": {"place_id": "farm", "label": "菜园", "x": 10, "z": 12},
    "e": {"place_id": "kitchen", "label": "社区餐厅", "x": 19, "z": 7},
}
PEOPLE = {
    "a": ("林岚", "活动发起人", ["design"], ["venue"]),
    "b": ("周远", "空间设计师", ["delivery"], ["design"]),
    "c": ("顾言", "配送协调人", ["other"], ["delivery"]),
    "d": ("苏禾", "菜园主", ["orders"], ["vegetables"]),
    "e": ("许青", "社区餐厅", ["vegetables"], ["orders"]),
}
DETAILS = {
    "a": ("筹办社区手作展，需要展台设计", "提供社区活动场地"),
    "b": ("展台和工具需要运输到场", "设计并搭建手作展台"),
    "c": ("希望参与社区活动", "运输展台和工具"),
    "d": ("寻找餐厅的稳定采购", "提供当季蔬菜"),
    "e": ("餐厅需要稳定蔬菜供应", "提供定期采购订单"),
}
ORDER = ("d", "e", "a", "b", "c")
CATEGORY = "时间安排"
GRANTED = [{"text": "DETAIL_OK 已确认下周可共同布置", "tier": "t1", "cat": CATEGORY, "src": "reply"}]


def pack(person: str, *, available: bool = True) -> dict:
    name, role, needs, offers = PEOPLE[person]
    if person == "c" and not available:
        offers = []
    value = world(person, needs, offers, real=True)
    value.update(name=name, role=role, location=PLACES[person])
    # need:/offer: 是固定判断端口识别的结构化标记，后面的中文供展示。
    for frag in value["signals"]:
        frag["text"] += "，" + DETAILS[person][0]
    for frag in value["offers"]:
        frag["text"] += "，" + DETAILS[person][1]
    return value


class ScenarioPort(JxPort):
    """沿用差分实验的规则判断，仅让 a/b 的两道开放题在缺时间信息时拿不准。"""

    async def call(self, state, questions):
        specs = [(q.text, q.op, list(q.criteria.keys()) if q.op == "select" else
                  [str(i) for i in range(len(q.criteria or []))]) for q in questions]
        answers = self.m.call(state, specs)
        view = view_of(state)
        text = json.dumps(state, ensure_ascii=False, default=str)
        for i, q in enumerate(questions):
            labels = specs[i][2]
            if "材料里最缺哪一类信息" in q.text and labels:
                answers[i] = labels[0]
            if (view.kind == "pair" and {s.id for s in view.sides} == {"a", "b"}
                    and q.op == "test" and ("读 A 的世界" in q.text or "读 B 的世界" in q.text)
                    and "DETAIL_OK" not in text):
                answers[i] = 0.5
        await ticks(port_ticks(state))
        out = []
        for q, answer in zip(questions, answers):
            if q.op == "test":
                out.append({"type": "noul", "noul": float(answer)})
            elif q.op == "select":
                labels = list(q.criteria)
                out.append({"type": "choice", "probabilities": {
                    x: (0.9 if x == answer else 0.1 / max(1, len(labels) - 1)) for x in labels}})
            else:
                n = len(q.criteria)
                out.append({"type": "score", "probabilities": {
                    str(i): (0.9 if i == answer else 0.1 / max(1, n - 1)) for i in range(n)}})
        return out


class PlanPort:
    """离线固定生成器：只根据网络交来的构型成员生成可展示的方案文字。"""

    async def gen_json(self, _kind, args):
        config = args[0]
        names = [PEOPLE[m][0] if m in PEOPLE else m for m in config["members"]]
        descriptions = []
        for material in args[1]:
            content = material.get("content") or {}
            mid = (content.get("members") or [content.get("display")])[0]
            name = PEOPLE[mid][0] if mid in PEOPLE else str(mid)
            signals, offers = content.get("signals") or [], content.get("offers") or []
            descriptions.append(f"{name}：需要{'、'.join(signals)}；提供{'、'.join(offers)}")
        return {"title": "、".join(names) + "的协作方案",
                "summary": "；".join(descriptions),
                "to_confirm": ["时间安排"], "draft": bool(config.get("draft"))}


class Network:
    def __init__(self, raw_path: Path | None = None):
        # 关闭级联预算只是为这个五人离线场景排除挂起；网络程序和引擎照常运行。
        self.truth = Truth()
        self.meter = Meter(self.truth)
        encoder = HashEncoder()
        self.engine = Engine.load(str(APP / "app/net.jpx"),
            ports={"judge": ScenarioPort(self.meter), "gen": PlanPort(), "enc": encoder},
            flags={"no_cascade": True}, clock=VirtualClock(), seed=0)
        self.index = FragmentIndex(encoder, cap=1024, threads=1)
        for name, fn in index_actions(self.index).items():
            self.engine.register_action(name, fn, transparent=(name != "index_put"))
        for name, fn in graph_actions().items():
            self.engine.register_action(name, fn, transparent=True)
        self.records = []
        self.latest = {}
        self.requests = {}
        self.tombstones = {}
        self.known = {}
        self.present = {}
        self.grants = {}
        self.host_event_id = "bootstrap"
        self.operation = "start"
        self.stream = raw_path.open("w", encoding="utf-8", buffering=1) if raw_path else None
        self.engine.bus.subscribe(self._record)

    def _record(self, event):
        event = json.loads(json.dumps(event, ensure_ascii=False, default=str))
        event_id = f"jx-{len(self.records) + 1:06d}"
        record = {"event_id": event_id, "host_event_id": self.host_event_id,
                  "operation": self.operation, "event": event}
        self.records.append(record)
        if self.stream:
            self.stream.write(json.dumps(record, ensure_ascii=False) + "\n")
            self.stream.flush()
        if event.get("type") == "publish":
            cell, key = event.get("cell"), tuple(map(str, event.get("key") or []))
            self.latest[(cell, key)] = record
            if cell == "config" and key:
                if event.get("status") == "removed":
                    old = event.get("prev") or {}
                    members = list(old.get("members") or [])
                    self.tombstones[key[0]] = {"id": key[0], "version": event_seq(record),
                        "cell_version": event["version"],
                        "members": members, "reason": self.operation, "title": old.get("display") or key[0],
                        "summary": "该构型已从撮合引擎撤回", "shape": old.get("shape") or "unknown",
                        "roles": old.get("roles") or {},
                        "location": place_for(members), "source_event_id": event_id}
                else:
                    self.tombstones.pop(key[0], None)
        if event.get("type") == "disclose_request" and event.get("status") == "sent":
            self.requests[event["id"]] = record

    async def start(self):
        await self.engine.start()

    async def stop(self):
        await self.engine.stop()
        if self.stream:
            self.stream.close()

    async def settle(self):
        await self.engine.idle(timeout=20, advance=False)
        if self.engine.errors:
            raise RuntimeError(f"通爻网络运行错误：{self.engine.errors[:3]}")

    async def put_person(self, person: str, *, available: bool = True, event_id: str):
        await self.put_value(person, pack(person, available=available), event_id=event_id)

    async def put_value(self, person: str, value: dict, *, event_id: str):
        self.host_event_id, self.operation = event_id, "join" if person not in self.present else "update"
        self.known[person] = value
        self.present[person] = value
        ev = Ev(self.operation, person, value)
        self.truth.apply(ev)
        await self.engine.put_source("world", [person], value, cause=f"{self.operation}:{person}")
        await self.settle()

    async def grant(self, owner: str, recipient: str, *, event_id: str, fragments=None):
        self.host_event_id, self.operation = event_id, "grant"
        fragments = [dict(fragment) for fragment in (GRANTED if fragments is None else fragments)]
        self.grants[(owner, recipient)] = fragments
        self.truth.unlocked[(owner, recipient)] = fragments
        await self.engine.put_source("unlocked", [owner, recipient], fragments)
        await self.engine.put_source("reply", [owner, recipient, CATEGORY],
                                     {"granted": True, "frags": fragments, "by": owner})
        await self.settle()

    async def leave(self, person: str, *, event_id: str):
        self.host_event_id, self.operation = event_id, "leave"
        self.present.pop(person, None)
        for pair in list(self.grants):
            if person in pair:
                self.grants.pop(pair)
        ev = Ev("leave", person)
        self.truth.apply(ev)
        await self.engine.remove_source("world", [person])
        self.index.remove(person)
        for family in ("unlocked", "reply"):
            for key in list(self.engine.keys(family, contains=person)):
                await self.engine.remove_source(family, list(key))
        await self.settle()

    def matching_state(self):
        """可比较的实际网络状态；丢掉与结果无关的版本与事件序号。"""
        configs = []
        for key in self.engine.keys("config"):
            cfg = self.engine.read("config", key)
            if cfg:
                configs.append((str(key[0]), tuple(cfg.get("members") or []), cfg.get("shape")))
        plans = sorted(str(k[0]) for k in self.engine.keys("plan") if self.engine.read("plan", k))
        edges = []
        for key in self.engine.keys("edge"):
            value = self.engine.read("edge", key)
            if value and all(not str(x).startswith("cfg:") for x in key):
                edges.append((tuple(map(str, key)), bool(value.get("holds"))))
        return {"configs": sorted(configs), "plans": plans, "edges": sorted(edges)}

    def snapshot(self, event_id: str, number: int, label: str, first_record: int) -> dict:
        members = []
        for person in ORDER:
            value = self.known.get(person)
            if value:
                members.append({"id": person, "name": value["name"], "role": value["role"],
                                "location": value["location"], "present": person in self.present})
        configs = []
        for key in sorted(self.engine.keys("config")):
            cfg = self.engine.read("config", key)
            if not cfg:
                continue
            plan = self.engine.read("plan", key)
            ikey = tuple(map(str, key))
            config_record = self.latest.get(("config", ikey))
            plan_record = self.latest.get(("plan", ikey))
            record = plan_record if plan else config_record
            # 方案被撤而构型仍在时，以最新的 plan 删除事件标记状态变化。
            if (not plan and plan_record and plan_record["event"].get("status") == "removed"
                    and config_record and event_seq(plan_record) > event_seq(config_record)):
                record = plan_record
            if not record:
                raise RuntimeError(f"构型缺发布事件：{key}")
            people = list(cfg.get("members") or [])
            configs.append({"id": str(key[0]), "version": event_seq(record),
                "cell_version": record["event"].get("version"), "members": people,
                "has_plan": bool(plan), "draft": bool((plan or {}).get("draft")),
                "title": (plan or {}).get("title") or cfg.get("display") or str(key[0]),
                "summary": (plan or {}).get("summary") or "已形成合作构型，方案尚未发布",
                "shape": cfg.get("shape") or "unknown", "roles": cfg.get("roles") or {},
                "location": place_for(people), "source_event_id": record["event_id"]})
        pending = []
        for req_id, record in self.requests.items():
            req = record["event"]
            owner, asker, cat = req.get("to"), req.get("from"), req.get("category")
            if owner not in self.present or asker not in self.present or self.engine.read("reply", [owner, asker, cat]):
                continue
            pending.append({"id": "request:" + req_id, "version": event_seq(record), "cell_version": None,
                "members": sorted({owner, asker}), "title": "等待补充：" + str(cat),
                "summary": req.get("purpose") or "等待补充信息", "shape": "request", "roles": {},
                "location": place_for([owner]), "source_event_id": record["event_id"]})
        changes = [change for r in self.records[first_record:] if (change := visible_change(r))]
        return {"event_id": event_id, "time": number, "label": label, "members": members,
            "configs": configs, "requests": pending, "tombstones": list(self.tombstones.values()),
            "changes": changes, "trace": {"source_event_id": event_id,
                "engine_event_ids": [r["event_id"] for r in self.records[first_record:]]}}


def place_for(members):
    for person in sorted(str(m) for m in members):
        if person in PLACES:
            return PLACES[person]
    return {"place_id": "network", "label": "协作网络", "x": 0, "z": 0}


def event_seq(record):
    return int(record["event_id"].split("-")[-1])


def visible_change(record):
    event = record["event"]
    typ = event.get("type")
    cell = event.get("cell") if typ == "publish" else "request" if typ == "disclose_request" else None
    if cell not in {"world", "config", "plan", "request", "reply"}:
        return None
    key = event.get("key") or []
    value = event.get("value") or event.get("prev") or {}
    if cell == "world":
        people = [str(key[0])] if key else []
    elif cell == "reply":
        people = list(map(str, key[:2]))
    elif cell == "request":
        people = [str(x) for x in (event.get("from"), event.get("to")) if x is not None]
    else:
        people = list(value.get("members") or [])
        if not people and key and str(key[0]).startswith("cfg:"):
            people = str(key[0])[4:].split("+")
    return {"event_id": record["event_id"], "cell": cell, "status": event.get("status", "settled"),
        "previous": event.get("prev") is not None, "reason": record.get("operation", ""),
        "draft": bool(value.get("draft")) if cell == "plan" else False,
        "members": people, "proposal_id": str(key[0]) if cell in {"config", "plan"} and key else "",
        "location": place_for(people)}
