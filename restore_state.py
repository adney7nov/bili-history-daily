#!/usr/bin/env python3
"""从线上页面恢复去重状态（无登录态方案的关键一环）。

思路：页面自己就是数据库。
- 每日生成页面时，把完整「已推送清单」以 base64 JSON 内嵌在页面里（见 render_site.embed_state）
- 本脚本匿名 GET 页面，优先解码内嵌清单；老页面没有内嵌数据时退化为抓取历史链接里的 BV 号
- 与本地 data/state.json 合并（页面为准，本地只作补充），写回本地供当天筛选使用

因此不需要 gh 登录、PAT、cookie 或任何实例本地凭据。

失败即抛错（退出码 1）：网络不可达、HTTP 非 200、页面解析不到任何已推视频。
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
STATE_PATH = ROOT / "data" / "state.json"
DEFAULT_URL = "https://37qhdpu2qm7e91n3mjh.traesite.cn"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"

EMBED_RE = re.compile(r'<script[^>]*id="pushed-state"[^>]*>(.*?)</script>', re.S)
BV_RE = re.compile(r"bilibili\.com/video/(BV[0-9A-Za-z]{10})")
DATE_RE = re.compile(r"<title>[^<]*?(\d{4}-\d{2}-\d{2})</title>")


def fetch_page(url: str, timeout: int = 25) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status}")
        return resp.read().decode("utf-8", errors="replace")


def parse_page(html_text: str) -> tuple[dict, int, str]:
    """返回 (pushed, run_index, 来源)。来源：embedded / links。"""
    m = EMBED_RE.search(html_text)
    if m:
        try:
            payload = base64.b64decode(m.group(1).strip()).decode("utf-8")
            data = json.loads(payload)
            pushed = data.get("pushed") or {}
            if isinstance(pushed, dict) and pushed:
                return pushed, int(data.get("run_index") or 0), "embedded"
        except Exception as exc:  # 内嵌块损坏时退化到链接解析，但要留下痕迹
            print(f"  警告：内嵌状态解码失败（{type(exc).__name__}），改用历史链接解析", file=sys.stderr)

    date_m = DATE_RE.search(html_text)
    day = date_m.group(1) if date_m else "未知"
    bvids = list(dict.fromkeys(BV_RE.findall(html_text)))
    if not bvids:
        raise RuntimeError("页面里没有解析到任何已推送视频（可能是空白页或页面结构被改）")
    return {b: {"date": day, "title": "", "author": "", "topic": ""} for b in bvids}, 0, "links"


def load_local() -> dict:
    if not STATE_PATH.exists():
        return {}
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    try:
        html_text = fetch_page(args.url)
    except Exception as exc:
        print(f"读取页面失败：{args.url} -> {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    try:
        page_pushed, page_run_index, source = parse_page(html_text)
    except Exception as exc:
        print(f"解析页面失败：{exc}", file=sys.stderr)
        return 1

    local = load_local()
    local_pushed = local.get("pushed") or {}
    merged = dict(local_pushed)
    merged.update(page_pushed)  # 页面是权威来源
    run_index = max(int(page_run_index), int(local.get("run_index", 0) or 0))

    state = {
        "pushed": merged,
        "run_index": run_index,
        "updated_at": local.get("updated_at"),
        "restored_from": {"url": args.url, "source": source, "at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")},
    }

    print(f"  页面来源：{source}｜页面内已推 {len(page_pushed)} 条｜本地缓存 {len(local_pushed)} 条｜合并后 {len(merged)} 条｜run_index={run_index}")

    if args.dry_run:
        print("  dry-run：不写入 data/state.json")
        return 0

    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"  已写入 {STATE_PATH.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
