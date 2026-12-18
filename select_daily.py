#!/usr/bin/env python3
"""每日主流程：抓取候选 -> 应用可替换策略 -> 去重 -> 选 5 条 -> 落盘 -> 渲染页面。

用法：
    python3 select_daily.py            # 正式运行（会写入去重状态）
    python3 select_daily.py --dry-run  # 只抓取和筛选，不写状态、不改页面
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from lib import fetch_bili  # noqa: E402
import render_site  # noqa: E402

TZ = ZoneInfo("Asia/Shanghai")
DATA_DIR = ROOT / "data"
STATE_PATH = DATA_DIR / "state.json"
LATEST_PATH = DATA_DIR / "latest.json"
HISTORY_PATH = DATA_DIR / "history.jsonl"
# 去重状态的异地副本：workspace 若被重置，仍可恢复"推过什么"
BACKUP_PATH = Path.home() / ".bili-history-daily" / "state.json"


def load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def load_state() -> dict:
    for path in (STATE_PATH, BACKUP_PATH):
        if path.exists():
            try:
                state = load_json(path)
                if isinstance(state.get("pushed"), dict):
                    return state
            except json.JSONDecodeError:
                continue
    return {"pushed": {}, "updated_at": None}


def save_state(state: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    BACKUP_PATH.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(STATE_PATH, BACKUP_PATH)


def load_policy(rel_path: str):
    path = (ROOT / rel_path).resolve()
    spec = importlib.util.spec_from_file_location("active_policy", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


def today() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d")


def build_active_config(config: dict, run_index: int) -> dict:
    """按天轮换关键词与页码：每天换一批搜索词，避免天天搜同样的词、也降低风控压力。"""
    cfg = json.loads(json.dumps(config))
    fetch_cfg = cfg["fetch"]
    per_run = max(1, int(fetch_cfg.get("keywords_per_run", 3)))
    max_pages = max(1, int(fetch_cfg.get("max_pages", 1)))
    page = 1 + run_index % max_pages
    fetch_cfg["page_start"] = page
    fetch_cfg["pages_per_keyword"] = 1
    for topic in cfg["topics"]:
        kws = topic["keywords"]
        start = run_index % len(kws)
        topic["keywords"] = [kws[(start + i) % len(kws)] for i in range(min(per_run, len(kws)))]
    cfg["_rotation"] = {"run_index": run_index, "page": page}
    return cfg


def pick_balanced(ranked: list[dict], topics: list[dict], count: int, max_per_topic: int) -> list[dict]:
    """先每题材取最高分一条保证覆盖，再按分数补足；单一题材不超过 max_per_topic 条。"""
    names = {t["id"]: t["name"] for t in topics}
    per_topic: dict[str, int] = {}
    chosen: list[dict] = []

    def take(cand: dict) -> bool:
        tid = cand["topic_id"]
        if per_topic.get(tid, 0) >= max_per_topic:
            return False
        per_topic[tid] = per_topic.get(tid, 0) + 1
        cand["topic_name"] = names.get(tid, tid)
        chosen.append(cand)
        return True

    # 第一轮：每个题材优先拿一条
    for topic in topics:
        if len(chosen) >= count:
            break
        for cand in ranked:
            if cand["topic_id"] == topic["id"] and cand not in chosen:
                take(cand)
                break

    # 第二轮：按分数补齐
    for cand in ranked:
        if len(chosen) >= count:
            break
        if cand not in chosen:
            take(cand)

    return chosen[:count]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    config = load_json(ROOT / "config.json")
    policy = load_policy(config.get("policy", "policy/current_policy.py"))
    state = load_state()
    pushed = state["pushed"]
    run_index = int(state.get("run_index", 0))
    active_config = build_active_config(config, run_index)

    print(f"[1/5] 抓取候选（{len(config['topics'])} 个题材，第 {run_index + 1} 轮，页码 {active_config['_rotation']['page']}）…")
    for topic in active_config["topics"]:
        print(f"      {topic['name']}: {' / '.join(topic['keywords'])}")
    pool, report = fetch_bili.collect(active_config)
    print(f"      原始候选 {len(pool)} 条，请求 {report.requests} 次（成功 {report.ok_requests}）")
    for fail in report.failed:
        print(f"      ! 失败 {fail['query']}: {fail['reason']}")

    passed, rejected = [], []
    for cand in pool:
        ok, why = policy.is_allowed(cand, active_config)
        if ok:
            passed.append(cand)
        else:
            rejected.append((cand, why))
    print(f"[2/5] 规则筛选：通过 {len(passed)} / 拒绝 {len(rejected)}")

    fresh = [c for c in passed if c["bvid"] not in pushed]
    already = len(passed) - len(fresh)
    print(f"[3/5] 去重：已推过 {already} 条，剩余 {len(fresh)} 条")

    for cand in fresh:
        cand["score"] = round(policy.score(cand, active_config), 3)
    ranked = sorted(fresh, key=lambda c: c["score"], reverse=True)
    chosen = pick_balanced(
        ranked,
        config["topics"],
        int(config["pick"]["count"]),
        int(config["pick"]["max_per_topic"]),
    )
    for cand in chosen:
        cand["reason"] = policy.make_reason(cand, active_config, cand["topic_name"])
        cand["also_matched"] = sorted(cand.get("also_matched") or [])
    print(f"[4/5] 选中 {len(chosen)} 条：" + "、".join(c["title"][:18] for c in chosen))

    now = datetime.now(TZ)
    status = report.status
    if len(chosen) < int(config["pick"]["count"]):
        status = "short" if status == "ok" else status

    previous = load_json(LATEST_PATH) if LATEST_PATH.exists() else None
    if not chosen and previous and previous.get("items"):
        # 今天没抓到新的：保留上一版内容，但如实标注，绝不拿旧数据冒充今天的结果
        latest = dict(previous)
        latest["status"] = status
        latest["note"] = "今日没有符合条件的新视频，以下仍为上一次成功更新的内容。"
        latest["fetch"] = report.to_dict()
        latest["stats"] = {
            "candidates": len(pool),
            "passed": len(passed),
            "already_pushed": already,
        }
        latest["checked_at"] = now.strftime("%Y-%m-%d %H:%M")
    else:
        latest = {
            "date": today(),
            "generated_at": now.strftime("%Y-%m-%d %H:%M"),
            "checked_at": now.strftime("%Y-%m-%d %H:%M"),
            "status": status,
            "items": chosen,
            "fetch": report.to_dict(),
            "stats": {
                "candidates": len(pool),
                "passed": len(passed),
                "already_pushed": already,
            },
        }
        if not chosen:
            latest["note"] = "今日抓取没有产出符合条件的新视频，页面暂无新内容。"

    latest["rotation"] = active_config["_rotation"]

    if args.dry_run:
        print("[5/5] dry-run：不写状态、不改页面")
        print(json.dumps([{k: c[k] for k in ("title", "author", "duration_text", "play", "bvid", "topic_name")} for c in chosen],
                         ensure_ascii=False, indent=1))
        return 0

    if chosen:
        for cand in chosen:
            pushed[cand["bvid"]] = {
                "date": today(),
                "title": cand["title"],
                "author": cand["author"],
                "topic": cand["topic_name"],
            }
        with HISTORY_PATH.open("a", encoding="utf-8") as f:
            for cand in chosen:
                f.write(json.dumps({"date": today(), "bvid": cand["bvid"], "title": cand["title"]}, ensure_ascii=False) + "\n")

    state["run_index"] = run_index + 1
    state["updated_at"] = now.isoformat()
    save_state(state)

    LATEST_PATH.write_text(json.dumps(latest, ensure_ascii=False, indent=1), encoding="utf-8")
    page = render_site.render(latest, state, config)
    print(f"[5/5] 页面已生成：{page}")
    print(f"      去重状态：{STATE_PATH}（共 {len(pushed)} 条）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
