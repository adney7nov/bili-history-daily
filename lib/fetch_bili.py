"""抓取层：只负责从 B 站搜索接口拿原始候选，不做任何题材/质量筛选。

筛选逻辑全部在 policy/ 目录（可替换），本文件不应出现"评分""推荐理由"等业务判断。

风控约定：
- 串行请求，每次请求之间随机间隔（config.fetch.min_interval_sec 起）
- 不使用任何账号 Cookie，只用匿名 UA
- 遇到 -412 / 风控码：退避重试，重试仍失败则记录 failed 诊断并返回空，由上层决定"抓空报告"
- 绝不伪造数据：拿不到就是拿不到
"""

from __future__ import annotations

import json
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

SEARCH_ENDPOINT = "https://api.bilibili.com/x/web-interface/wbi/search/type"
REFERER = "https://www.bilibili.com/"

# B 站风控常见返回码
RISK_CODES = {-412, -352, -509, -799}


class FetchError(RuntimeError):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


@dataclass
class FetchReport:
    """记录本次抓取的可用性，供页面和运行日志如实展示。"""

    requests: int = 0
    ok_requests: int = 0
    failed: list[dict[str, Any]] = field(default_factory=list)
    raw_items: int = 0

    def add_failure(self, query: str, reason: str, code: int | None = None):
        self.failed.append({"query": query, "reason": reason, "code": code})

    @property
    def status(self) -> str:
        if self.ok_requests == 0:
            return "down"      # 完全抓空
        if self.failed:
            return "partial"   # 部分查询被限流
        return "ok"

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "requests": self.requests,
            "ok_requests": self.ok_requests,
            "raw_items": self.raw_items,
            "failed": self.failed,
        }


def _parse_duration(text: str) -> int:
    """'9:55' / '1:02:03' -> 秒。"""
    if not text:
        return 0
    parts = [p for p in str(text).split(":") if p.strip().isdigit()]
    seconds = 0
    for p in parts:
        seconds = seconds * 60 + int(p)
    return seconds


_TAG_RE = re.compile(r"<[^>]+>")
_ENTITIES = {"&amp;": "&", "&quot;": '"', "&#39;": "'", "&lt;": "<", "&gt;": ">"}


def _clean(text: str) -> str:
    text = _TAG_RE.sub("", str(text or ""))
    for k, v in _ENTITIES.items():
        text = text.replace(k, v)
    return re.sub(r"\s+", " ", text).strip()


def _request(url: str, ua: str, timeout: int) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": ua,
            "Referer": REFERER,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", errors="replace")
    return json.loads(body)


def normalize(item: dict[str, Any], topic_id: str, keyword: str) -> dict[str, Any] | None:
    """把搜索结果规整成候选结构；字段缺失的直接丢弃（宁缺勿造）。"""
    bvid = (item.get("bvid") or "").strip()
    if not bvid:
        return None
    duration = _parse_duration(item.get("duration", ""))
    return {
        "bvid": bvid,
        "title": _clean(item.get("title", "")),
        "author": _clean(item.get("author", "")),
        "mid": item.get("mid"),
        "duration_sec": duration,
        "duration_text": item.get("duration", ""),
        "play": int(item.get("play") or 0),
        "like": int(item.get("like") or 0),
        "favorites": int(item.get("favorites") or 0),
        "danmaku": int(item.get("danmaku") or 0),
        "pubdate": int(item.get("pubdate") or 0),
        "tags": _clean(item.get("tag", "")),
        "description": _clean(item.get("description") or item.get("desc", ""))[:300],
        "url": f"https://www.bilibili.com/video/{bvid}",
        "cover": ("https:" + item["pic"]) if str(item.get("pic", "")).startswith("//") else item.get("pic", ""),
        "topic_id": topic_id,
        "matched_keyword": keyword,
    }


def search(
    keyword: str,
    page: int,
    order: str,
    fetch_cfg: dict[str, Any],
    report: FetchReport,
    topic_id: str = "",
) -> list[dict[str, Any]]:
    """单次搜索。失败时抛 FetchError，调用方决定是否继续。"""
    params = {
        "search_type": "video",
        "keyword": keyword,
        "page": str(page),
        "page_size": "30",
        "order": order,
    }
    url = f"{SEARCH_ENDPOINT}?{urllib.parse.urlencode(params)}"
    timeout = int(fetch_cfg.get("timeout_sec", 15))
    max_retries = int(fetch_cfg.get("max_retries", 2))
    base_interval = float(fetch_cfg.get("min_interval_sec", 2.5))
    uas = fetch_cfg.get("user_agents") or ["Mozilla/5.0"]

    last_err: FetchError | None = None
    for attempt in range(max_retries + 1):
        report.requests += 1
        try:
            data = _request(url, random.choice(uas), timeout)
        except urllib.error.HTTPError as exc:
            last_err = FetchError(f"HTTP {exc.code}", code=exc.code)
        except Exception as exc:  # 网络不可达 / 解析失败
            last_err = FetchError(f"{type(exc).__name__}: {exc}")
        else:
            code = data.get("code", -1)
            if code == 0:
                items = (data.get("data") or {}).get("result") or []
                report.ok_requests += 1
                return items
            last_err = FetchError(f"接口返回 code={code} {data.get('message', '')}", code=code)

        # 风控 / 网络异常：退避后重试，仍失败则交给上层报告
        if attempt < max_retries:
            backoff = base_interval * (2 ** attempt) + random.uniform(0.5, 1.5)
            time.sleep(backoff)

    raise last_err  # type: ignore[misc]


def collect(config: dict[str, Any]) -> tuple[list[dict[str, Any]], FetchReport]:
    """按 config.topics 逐个关键词抓取，返回去重后的候选池 + 抓取报告。"""
    fetch_cfg = config["fetch"]
    report = FetchReport()
    pool: dict[str, dict[str, Any]] = {}
    page_start = int(fetch_cfg.get("page_start", 1))
    pages = int(fetch_cfg.get("pages_per_keyword", 1))

    for topic in config["topics"]:
        for keyword in topic["keywords"]:
            for page in range(page_start, page_start + pages):
                for order in fetch_cfg.get("orders", ["totalrank"]):
                    try:
                        raw = search(keyword, page, order, fetch_cfg, report, topic["id"])
                    except FetchError as exc:
                        report.add_failure(f"{keyword} p{page}/{order}", str(exc), exc.code)
                        if exc.code in RISK_CODES and report.ok_requests == 0:
                            # 已明显被限流且一次没成功：直接停手，避免加重风控
                            return list(pool.values()), report
                        time.sleep(random.uniform(1.0, 2.0))
                        continue

                    for item in raw:
                        cand = normalize(item, topic["id"], keyword)
                        if not cand:
                            continue
                        prev = pool.get(cand["bvid"])
                        if prev:
                            # 同一视频命中多个关键词：保留更完整的一条，记录多命中
                            if keyword not in prev["also_matched"]:
                                prev["also_matched"].append(keyword)
                            continue
                        cand["also_matched"] = []
                        pool[cand["bvid"]] = cand
                    report.raw_items = len(pool)
                    time.sleep(float(fetch_cfg.get("min_interval_sec", 2.5)) + random.uniform(0.2, 1.2))

    return list(pool.values()), report
