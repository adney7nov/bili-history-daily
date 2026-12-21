"""筛选策略 v1（可替换层）。

换风格只需要改这个文件，或者新建 policy/xxx.py 并把 config.json 里的 "policy" 指向它。
抓取层 lib/fetch_bili.py 完全不关心这里的任何规则。

三个约定接口：
  is_allowed(cand, cfg) -> (bool, reject_reason)   # 硬性门槛
  score(cand, cfg)      -> float                   # 排序分
  make_reason(cand, cfg, topic_name) -> str        # 页面上那句推荐理由
"""

from __future__ import annotations

import math
import re
import time

DAY = 86400


def age_days(cand: dict) -> float:
    return max(0.0, (time.time() - cand.get("pubdate", 0)) / DAY)


def is_allowed(cand: dict, cfg: dict) -> tuple[bool, str]:
    th = cfg["thresholds"]
    dur = cand["duration_sec"]
    play = cand["play"]

    if dur <= 0:
        return False, "时长未知"
    if dur < th["min_duration_sec"]:
        return False, f"时长 {dur // 60} 分钟 < {th['min_duration_sec'] // 60} 分钟"
    if dur > th["max_duration_sec"]:
        return False, "超长（>3 小时），多为合集/直播回放"
    if play < th["min_play"]:
        return False, f"播放 {play} < {th['min_play']}"

    age = age_days(cand)
    if age < th["min_age_days"]:
        return False, "发布时间过近，数据未稳定"
    if age > th["max_age_days"]:
        return False, f"发布已 {int(age)} 天，超出时效窗口"

    blob = f"{cand['title']} {cand['tags']} {cand['author']}"
    for word in cfg["exclude_keywords"]:
        if word.lower() in blob.lower():
            return False, f"命中排除词「{word}」（搬运/切片/二创/合集/架空/游戏/旅游类）"

    # AI 生成/还原类：标题、标签、UP 主名任一命中即拒（比只排「AI配音」更严）
    for pattern in (cfg.get("ai_markers") or {}).get("patterns", []):
        if re.search(pattern, blob, re.IGNORECASE):
            return False, f"命中 AI 生成/还原特征「{pattern}」"

    # 结构规则：标题里出现「第 12 集 / P3 /（上）」这类多集标记，多为合集拼盘
    if re.search(r"(第\s*\d+\s*[集期话]|P\d{1,2}\b|\(\s*[上中下]\s*\)|（\s*[上中下]\s*）)", cand["title"]):
        return False, "标题含分集/分P标记，疑似合集"

    if len(cand["title"]) < th["min_title_len"]:
        return False, "标题信息量过低"

    # 题材相关性：搜索结果经常跑偏（旅游 vlog、游戏推演），必须命中该题材词库
    terms = cfg["relevance"].get(cand["topic_id"]) or []
    haystack = f"{cand['title']} {cand['tags']} {cand['description']}"
    hits = [t for t in terms if t and t in haystack]
    if not hits:
        return False, f"与「{cand['topic_id']}」题材不相关（未命中题材词库）"
    cand["relevance_hits"] = hits[:5]

    # 娱乐化：吐槽/整活向的"历史"内容不算严肃科普
    ent = cfg.get("entertainment") or {}
    ent_hits = [m for m in ent.get("markers", []) if m in blob]
    if len(ent_hits) >= int(ent.get("min_hits", 2)):
        return False, f"娱乐化标签过多（{'/'.join(ent_hits)}），非科普向"

    return True, ""


def score(cand: dict, cfg: dict) -> float:
    """越像"值得看完的长视频"分越高：播放量 + 互动率 + 时长贴合 + 时效。"""
    play = max(cand["play"], 1)
    like_rate = cand["like"] / play
    fav_rate = cand["favorites"] / play
    minutes = cand["duration_sec"] / 60
    # 20~90 分钟是历史/战争/地理类内容的最佳区间，两端递减
    length_fit = 1.0 - min(abs(minutes - 45) / 90, 0.6)
    recency = max(0.0, 1.0 - age_days(cand) / cfg["thresholds"]["max_age_days"]) * 0.25
    return (
        math.log10(play) * 1.0
        + min(like_rate, 0.15) * 40
        + min(fav_rate, 0.08) * 60
        + length_fit * 1.2
        + recency
    )


def _fmt_play(n: int) -> str:
    if n >= 100000000:
        return f"{n / 100000000:.1f} 亿"
    if n >= 10000:
        return f"{n / 10000:.1f} 万"
    return str(n)


def make_reason(cand: dict, cfg: dict, topic_name: str) -> str:
    minutes = cand["duration_sec"] // 60
    like_rate = cand["like"] / max(cand["play"], 1)
    parts = [f"{minutes} 分钟{topic_name}长视频，播放 {_fmt_play(cand['play'])}"]
    if like_rate >= 0.05:
        parts.append(f"点赞率 {like_rate * 100:.1f}% 偏口碑向，不是靠标题冲量")
    elif like_rate >= 0.03:
        parts.append(f"点赞率 {like_rate * 100:.1f}%，互动正常")
    else:
        parts.append("互动一般，但播放量与时长达到长视频门槛")
    days = int(age_days(cand))
    if days <= 30:
        parts.append("近一个月新片")
    elif days <= 120:
        parts.append("近几个月发布")
    else:
        parts.append(f"发布约 {days // 30} 个月，仍持续被翻看")
    return "，".join(parts) + "。"
