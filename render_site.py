"""渲染层：把 latest.json + 去重状态渲染成单文件静态页面 site/index.html。

页面不做任何网络请求，纯静态，手机浏览器直接打开即可。
"""

from __future__ import annotations

import base64
import html
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
SITE_DIR = ROOT / "site"
OUT_PATH = SITE_DIR / "index.html"

STATUS_TEXT = {
    "ok": ("抓取正常", "ok"),
    "partial": ("部分查询被限流", "warn"),
    "short": ("符合条件的新片不足", "warn"),
    "down": ("抓取失败（未伪造内容）", "bad"),
    "no_new": ("今日无新增", "warn"),
    "fail": ("今日更新失败", "bad"),
}


def fmt_play(n: int) -> str:
    if n >= 100000000:
        return f"{n / 100000000:.1f} 亿"
    if n >= 10000:
        v = n / 10000
        return f"{v:.0f} 万" if v >= 100 else f"{v:.1f} 万"
    return str(n)


def esc(text: Any) -> str:
    return html.escape(str(text), quote=True)


def render_card(index: int, item: dict) -> str:
    return f"""
      <article class="card">
        <div class="card-head">
          <span class="num">{index:02d}</span>
          <a class="title" href="{esc(item['url'])}" target="_blank" rel="noopener noreferrer">{esc(item['title'])}</a>
        </div>
        <div class="meta">
          <span class="tag">{esc(item.get('topic_name', ''))}</span>
          <span>UP 主 · {esc(item['author'])}</span>
          <span>时长 · {esc(item['duration_text'])}</span>
          <span>播放 · {fmt_play(int(item['play']))}</span>
        </div>
        <p class="reason">{esc(item.get('reason', ''))}</p>
        <a class="open" href="{esc(item['url'])}" target="_blank" rel="noopener noreferrer">去 B 站看 →</a>
      </article>"""


def render_history(state: dict) -> str:
    pushed = state.get("pushed") or {}
    if not pushed:
        return ""
    # 完整的已推送历史（不截断）：这是去重可追溯的唯一依据，脚本每天从页面读回它
    rows = sorted(pushed.items(), key=lambda kv: (kv[1].get("date", ""), kv[1].get("title", "")), reverse=True)
    by_date: dict[str, list[tuple[str, dict]]] = {}
    for bvid, info in rows:
        by_date.setdefault(info.get("date", "未知"), []).append((bvid, info))

    blocks = []
    for date, items in by_date.items():
        lis = "".join(
            f'<li><a href="https://www.bilibili.com/video/{esc(bvid)}" target="_blank" rel="noopener">{esc(info.get("title", bvid))}</a>'
            f'<span class="h-meta">{esc(info.get("author", ""))}</span></li>'
            for bvid, info in items
        )
        blocks.append(f'<div class="h-day"><div class="h-date">{esc(date)}</div><ul>{lis}</ul></div>')
    return f"""
  <details class="history">
    <summary>已推送过的视频（{len(pushed)} 条，不再重复推送）</summary>
    {''.join(blocks)}
  </details>"""


def embed_state(state: dict) -> str:
    """把完整去重状态嵌入页面（base64 包一层，避免标题里的特殊字符破坏 HTML）。

    每日流水线会匿名抓取本页并解码这段数据，作为"哪些已经推过"的唯一来源，
    因此不依赖任何本地缓存或 GitHub 登录态。
    """
    payload = json.dumps(
        {
            "schema": 1,
            "run_index": int(state.get("run_index", 0)),
            "updated_at": state.get("updated_at"),
            "pushed": state.get("pushed") or {},
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    b64 = base64.b64encode(payload.encode("utf-8")).decode("ascii")
    return f'<script type="application/json" id="pushed-state" data-encoding="base64">{b64}</script>'


PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#faf6ef">
<meta name="format-detection" content="telephone=no">
<title>今日历史长视频 · {date}</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><text y=%22.9em%22 font-size=%2290%22>📜</text></svg>">
<style>
  :root {{
    --paper: #faf6ef;
    --ink: #1f1c18;
    --sub: #6f665b;
    --line: #e3d9c9;
    --accent: #a8332a;
    --card: #fffdf8;
  }}
  * {{ box-sizing: border-box; -webkit-tap-highlight-color: transparent; }}
  html {{ -webkit-text-size-adjust: 100%; }}
  body {{
    margin: 0;
    background: var(--paper);
    color: var(--ink);
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB",
                 "Microsoft YaHei", "Noto Sans CJK SC", sans-serif;
    line-height: 1.65;
    padding: 0 0 env(safe-area-inset-bottom);
  }}
  .wrap {{ max-width: 640px; margin: 0 auto; padding: 22px 18px 40px; }}
  header {{ border-bottom: 2px solid var(--ink); padding-bottom: 14px; margin-bottom: 20px; }}
  h1 {{
    font-family: "Songti SC", "Noto Serif CJK SC", Georgia, serif;
    font-size: 25px; line-height: 1.35; margin: 0 0 8px; letter-spacing: .5px;
  }}
  .sub {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; color: var(--sub); font-size: 13px; }}
  .chip {{
    display: inline-block; padding: 2px 9px; border-radius: 999px; font-size: 12px;
    border: 1px solid var(--line); background: #fff;
  }}
  .chip.ok {{ color: #2f6b3a; border-color: #bcd8c2; background: #f2f8f3; }}
  .chip.warn {{ color: #8a5b12; border-color: #e6d3ab; background: #fdf7e9; }}
  .chip.bad {{ color: #8f1f1f; border-color: #e3bcbc; background: #fdf1f1; }}
  .card {{
    background: var(--card); border: 1px solid var(--line); border-radius: 14px;
    padding: 16px 16px 14px; margin-bottom: 14px;
    box-shadow: 0 1px 0 rgba(31, 28, 24, .03), 0 6px 18px -14px rgba(31, 28, 24, .35);
  }}
  .card-head {{ display: flex; gap: 10px; align-items: baseline; }}
  .num {{
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 13px; color: var(--accent); font-weight: 700; flex: none;
    border-bottom: 2px solid var(--accent); padding-bottom: 1px;
  }}
  .title {{
    color: var(--ink); text-decoration: none; font-weight: 600; font-size: 17px;
    font-family: "Songti SC", "Noto Serif CJK SC", Georgia, serif; line-height: 1.45;
  }}
  .title:active {{ color: var(--accent); }}
  .meta {{
    display: flex; flex-wrap: wrap; gap: 6px 12px; margin: 9px 0 8px;
    font-size: 12.5px; color: var(--sub);
  }}
  .tag {{
    color: var(--accent); border: 1px solid #e6c9c4; background: #fdf4f2;
    border-radius: 4px; padding: 0 6px; font-size: 12px;
  }}
  .reason {{ margin: 0 0 12px; font-size: 14px; color: #3b352d; }}
  .open {{
    display: inline-flex; align-items: center; min-height: 40px; padding: 0 16px;
    border-radius: 10px; background: var(--ink); color: #fff; text-decoration: none;
    font-size: 14px; font-weight: 500;
  }}
  .open:active {{ background: var(--accent); }}
  .note {{
    background: #fdf1f1; border: 1px solid #e3bcbc; color: #8f1f1f;
    border-radius: 10px; padding: 10px 12px; font-size: 13px; margin-bottom: 16px;
  }}
  .note.info {{
    background: #f6f3ea; border-color: #e0d6c1; color: #5c5346;
  }}
  .history {{ margin-top: 26px; border-top: 1px solid var(--line); padding-top: 12px; }}
  .history summary {{ cursor: pointer; font-size: 14px; color: var(--sub); padding: 6px 0; }}
  .h-day {{ margin: 10px 0 14px; }}
  .h-date {{ font-size: 12px; color: var(--accent); font-family: ui-monospace, monospace; }}
  .history ul {{ margin: 4px 0 0; padding-left: 18px; }}
  .history li {{ font-size: 13.5px; margin: 5px 0; color: #3b352d; }}
  .history a {{ color: #3b352d; text-decoration: none; border-bottom: 1px dotted #c9bda9; }}
  .h-meta {{ color: #948a7c; font-size: 12px; margin-left: 6px; }}
  footer {{ margin-top: 26px; border-top: 1px solid var(--line); padding-top: 14px; font-size: 12px; color: var(--sub); }}
  footer p {{ margin: 4px 0; }}
  footer code {{ font-size: 11.5px; background: #f1ebe0; padding: 1px 5px; border-radius: 4px; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>今日历史长视频 5 条</h1>
    <div class="sub">
      <span>{date_display}</span>
      <span class="chip {status_class}">{status_text}</span>
      <span class="chip">候选 {candidates} · 过筛 {passed}</span>
    </div>
  </header>
  {note_html}
  {cards}
  {history}
  <footer>
    <p>每天 20:00（北京时间）自动更新同一网址，收藏即可长期回访。</p>
    <p>筛选口径：时长 ≥ {min_duration} 分钟、播放 ≥ {min_play} 万、排除搬运 / 切片二创 / AI 配音 / 合集拼盘；已推送过的视频不再重复。</p>
    <p>数据来自 B 站公开搜索接口，匿名访问，不使用任何账号。所有条目均为实际抓取结果，抓取失败时如实标注，不做补造。</p>
    <p>本页内嵌完整「已推送清单」，每天的去重就是从这个页面读回来的，无需登录任何服务。</p>
  </footer>
</div>
{state_json}
</body>
</html>
"""


def render(latest: dict, state: dict, config: dict) -> Path:
    SITE_DIR.mkdir(parents=True, exist_ok=True)
    items = latest.get("items") or []
    report = latest.get("fetch") or {}
    stats = latest.get("stats") or {}
    status = latest.get("status", "ok")
    status_text, status_class = STATUS_TEXT.get(status, ("已更新", "ok"))

    note = latest.get("note")
    note_cls = "note info" if latest.get("note_kind") == "info" else "note"
    note_html = f'<div class="{note_cls}">{esc(note)}</div>' if note else ""
    if latest.get("status") == "down":
        detail = "；".join(f"{f['query']}：{f['reason']}" for f in report.get("failed", [])[:3])
        if detail:
            note_html = f'<div class="note">抓取失败，没有生成新内容。失败明细：{esc(detail)}</div>'

    cards = "".join(render_card(i + 1, item) for i, item in enumerate(items))
    if not cards:
        cards = '<div class="card"><p class="reason">今天没有新的候选视频通过筛选。页面会在明天 20:00 再试一次。</p></div>'

    html_text = PAGE.format(
        date=esc(latest.get("date", "")),
        date_display=esc(f"{latest.get('date', '')} · 更新于 {latest.get('generated_at', '')}"),
        status_text=esc(status_text),
        status_class=status_class,
        candidates=stats.get("candidates", report.get("raw_items", 0)),
        passed=stats.get("passed", 0),
        note_html=note_html,
        cards=cards,
        history=render_history(state),
        state_json=embed_state(state),
        min_duration=config["thresholds"]["min_duration_sec"] // 60,
        min_play=config["thresholds"]["min_play"] // 10000,
    )
    OUT_PATH.write_text(html_text, encoding="utf-8")
    return OUT_PATH


def render_failure(step: str, reason: str, config: dict) -> Path:
    """开跑前自检/流水线失败时调用：保留上一次成功的内容，并在页面顶部标红说明失败原因。

    这样"失败"不会静默：用户打开页面能立刻看到今天没更新成功以及卡在哪一步。
    """
    from datetime import datetime
    from zoneinfo import ZoneInfo

    latest_path = ROOT / "data" / "latest.json"
    previous: dict = {}
    if latest_path.exists():
        try:
            previous = json.loads(latest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            previous = {}
    state = {"pushed": {}}
    state_path = ROOT / "data" / "state.json"
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            state = {"pushed": {}}

    stamp = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M")
    latest = dict(previous)
    latest["status"] = "fail"
    latest["checked_at"] = stamp
    latest["note"] = (
        f"{stamp} 今日更新失败，卡在「{step}」：{reason}。"
        "以下仍是最近一次成功更新的内容，去重记录未被改动。"
    )
    return render(latest, state, config)


DEFAULT_CONFIG = {
    "thresholds": {"min_duration_sec": 600, "min_play": 50000},
}


def load_config_safely() -> dict:
    """配置损坏时也要能画出"失败提示页"，所以这里永不抛异常。"""
    try:
        return json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    except Exception:
        return DEFAULT_CONFIG


if __name__ == "__main__":
    import sys

    cfg = load_config_safely()
    if len(sys.argv) >= 3 and sys.argv[1] == "--fail":
        print(render_failure(sys.argv[2], sys.argv[3], cfg))
    else:
        latest = json.loads((ROOT / "data" / "latest.json").read_text(encoding="utf-8"))
        state = json.loads((ROOT / "data" / "state.json").read_text(encoding="utf-8")) if (ROOT / "data" / "state.json").exists() else {"pushed": {}}
        print(render(latest, state, cfg))
