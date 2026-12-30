#!/usr/bin/env python3
"""把 moments.json 汇总成 digest.json：客观统计 + 互动榜 + 主动点赞 + 题材 + 互动树 + 词云。

口径：
- 互动来自本机 SnsMessage* 通知表，按发送者+动态去重，排除本人互动、已删除通知与跨年通知。
- 主动点赞来自缓存动态 LocalExtraInfo 的 like_flag / like_user_list，仅覆盖本机刷到过的动态。
- 好友显示名优先采用联系人备注（remark），无备注再退回微信昵称。
- 词云按「影响力」排序：单条动态影响力 = 赞×1 + 评论×1.5，词影响力 = Σ(含该词动态影响力) × 覆盖条数^0.6。
- 无数据的字段输出 null，渲染时显示「未录入」而不是 0。
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import re
import sys
from pathlib import Path

STOPWORDS = set(
    "的 了 是 在 我 你 他 她 它 们 这 那 有 和 就 不 人 都 一 一个 上 也 很 到 说 要 去 会 着 没有 看 好 自己 这 个 呢 吧 啊 呀 啦 哦 嗯 哈 哈哈 哈哈哈哈 今天 明天 昨天 一下 可以 还是 已经 真的 太 更 最 但是 因为 所以 然后 而且 或者 什么 怎么 这样 那样 时候 现在 大家 我们 你们 他们 被 把 给 让 从 向 跟 对 与 及 等 里 中 下 后 前 又 再 还 只 才 刚 正在 一下 一点 一些 这个 那个 就是 不是 没 呗 嘛 滴 哒 耶 哇 唉 哎".split()
)


TOPIC_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("学业与考试", ("保研", "考研", "复试", "拟录取", "考试", "成绩", "绩点", "期末", "期中", "开学", "课堂", "上课", "论文", "答辩", "词典", "课程", "选修", "必修", "四六级", "六级", "四级", "高考", "高数", "题库", "雅洋", "背单词", "自习", "图书馆", "奖学金", "白皮书")),
    ("旅行出游", ("旅行", "出游", "旅行vlog", "攻略", "行程", "高铁", "机票", "酒店", "民宿", "风景", "打卡", "景区", "出逃", "假期出行")),
    ("怀旧与纪念", ("回忆", "纪念", "周年", "去年", "从前", "小时候", "故乡", "老友", "重逢", "毕业", "十年", "曾经")),
    ("校园生活", ("军训", "宿舍", "室友", "舍友", "食堂", "校园", "社团", "学生会", "班会", "晚自习", "运动会", "校运会", "专科", "本科", "学院", "大学", "专业")),
    ("数码与科技", ("手机", "电脑", "平板", "耳机", "键盘", "相机", "软件", "app", "APP", "系统", "更新", "发布", "参数", "性能", "评测", "芯片", "华为", "苹果", "小米", "Billfish", "多屏")),
    ("影视娱乐", ("电影", "电视剧", "综艺", "追剧", "影评", "票房", "影院", "剧荒", "片单", "动漫", "番剧")),
    ("音乐与才艺", ("演唱会", "音乐节", "歌单", "钢琴", "吉他", "琴谱", "钢琴谱", "唱歌", "跳舞", "演出", "音乐会")),
    ("时事与观点", ("热点", "新闻", "时事", "评论", "观点", "思考", "社会", "现象", "如何看待", "议论")),
    ("创作与自媒体", ("公众号", "推文", "原创", "投稿", "剪辑", "视频", "组图", "摄影", "约拍", "后期", "滤镜", "排版", "运营", "涨粉")),
    ("兼职打工", ("兼职", "打工", "实习", "工资", "夜班", "外卖", "跑单", "工位", "上班", "值班")),
    ("互动娱乐", ("接龙", "一人一张", "一人一", "抽奖", "互动", "抽奖活动", "评论区", "旺柴", "狗头", "表情包", "泥嚎")),
    ("生活杂记", ()),
]
TOPIC_DEFAULT = "生活杂记"


def classify_topic(text_all: str) -> str:
    lowered = text_all.lower()
    for name, keywords in TOPIC_RULES:
        for kw in keywords:
            if kw.lower() in lowered:
                return name
    return TOPIC_DEFAULT


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def safe_dt(ts) -> dt.datetime | None:
    try:
        return dt.datetime.fromtimestamp(int(ts))
    except (TypeError, ValueError, OSError):
        return None


def clean_text(text: str | None) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def display_text(item: dict) -> str:
    """正文优先；纯链接分享时展示链接标题，再退回链接本身。"""
    return clean_text(item.get("text")) or clean_text(item.get("link_title")) or clean_text(item.get("link_url"))


def contact_name(contacts: dict[str, dict], username: str | None, fallback: str | None = None) -> str:
    info = contacts.get(username or "") or {}
    return (info.get("remark") or info.get("nick_name") or info.get("display_name")
            or fallback or username or "未知好友")


def dedupe_interactions(moments: list[dict], year: int, owner: str, contacts: dict[str, dict]):
    """把每条动态上的原始评论/点赞通知去重，返回按 feed_id 索引的 likes/comments。"""
    likes_by_feed: dict[str, dict[str, dict]] = collections.defaultdict(dict)
    comments_by_feed: dict[str, dict[tuple, dict]] = collections.defaultdict(dict)
    for item in moments:
        fid = str(item["feed_id"])
        for c in item.get("comments") or []:
            if c.get("del_status") == 1:
                continue
            ts = safe_dt(c.get("create_time"))
            if ts is None or ts.year != year:
                continue
            who = c.get("from_username") or c.get("from_nickname")
            if not who or who == owner:
                continue
            name = contact_name(contacts, who, c.get("from_display_name") or c.get("from_nickname"))
            kind = c.get("kind")
            if kind == "like":
                likes_by_feed[fid][who] = {
                    "username": who,
                    "nickname": name,
                    "display_name": name,
                    "avatar_path": c.get("avatar_path"),
                    "timestamp": c.get("create_time"),
                }
            elif kind == "comment":
                key = (fid, who, c.get("create_time"), c.get("to_username"), clean_text(c.get("content")))
                comments_by_feed[fid][key] = {
                    "username": who,
                    "nickname": name,
                    "display_name": name,
                    "avatar_path": c.get("avatar_path"),
                    "content": clean_text(c.get("content")),
                    "timestamp": c.get("create_time"),
                    "reply_to": contact_name(contacts, c.get("to_username"), c.get("to_nickname")),
                }
    return likes_by_feed, comments_by_feed


def top_people(records: dict[str, dict], limit: int = 5) -> list[dict]:
    """按去重后互动次数排名；并列全部保留，最多展示 limit 名（含并列）。"""
    agg: dict[str, dict] = {}
    for fid, feed_map in records.items():
        for rec in feed_map.values():
            who = rec.get("username") or rec.get("nickname")
            if not who:
                continue
            name = rec.get("display_name") or rec.get("nickname") or who
            row = agg.setdefault(who, {
                "username": who,
                "nickname": name,
                "display_name": name,
                "avatar_path": rec.get("avatar_path"),
                "count": 0,
                "feeds": set(),
            })
            row["count"] += 1
            row["feeds"].add(fid)
            if not row["avatar_path"] and rec.get("avatar_path"):
                row["avatar_path"] = rec["avatar_path"]
    ranked = sorted(agg.values(), key=lambda r: (-r["count"], r["display_name"]))
    if not ranked:
        return []
    cutoff = ranked[min(limit, len(ranked)) - 1]["count"]
    out = []
    for r in ranked:
        if r["count"] < cutoff and len(out) >= limit:
            break
        out.append({
            "username": r["username"],
            "nickname": r["display_name"],
            "display_name": r["display_name"],
            "avatar_path": r["avatar_path"],
            "count": r["count"],
            "distinct_feeds": len(r["feeds"]),
        })
        if len(out) >= max(limit, 8):
            break
    return out


def analyze_active_likes(active_likes: list[dict], year: int, owner: str,
                         contacts: dict[str, dict]) -> dict:
    """统计「我给别人的点赞」总量、月度/时段分布与 Top 对象。"""
    seen = set()
    rows = []
    for r in active_likes or []:
        ts = safe_dt(r.get("create_time"))
        if ts is None or ts.year != year:
            continue
        target = r.get("target_username")
        fid = str(r.get("feed_id") or "")
        if not target or target == owner or not fid:
            continue
        key = (fid, target)
        if key in seen:
            continue
        seen.add(key)
        name = contact_name(contacts, target, r.get("target_name"))
        rows.append({
            "feed_id": fid,
            "target_username": target,
            "nickname": name,
            "display_name": name,
            "avatar_path": r.get("avatar_path"),
            "create_time": r["create_time"],
            "month": ts.month,
            "hour": ts.hour,
            "post_text": r.get("post_text") or "",
        })
    rows.sort(key=lambda r: r["create_time"])
    by_month = [
        {"month": m, "likes": sum(1 for r in rows if r["month"] == m) or None}
        for m in range(1, 13)
    ]
    by_hour = [
        {"hour": h, "likes": sum(1 for r in rows if r["hour"] == h) or None}
        for h in range(24)
    ]
    return {
        "total": len(rows) if rows else None,
        "distinct_people": len({r["target_username"] for r in rows}) if rows else None,
        "distinct_feeds": len({r["feed_id"] for r in rows}) if rows else None,
        "by_month": by_month,
        "by_hour": by_hour,
        "latest": rows[-6:][::-1],
        "rows": rows,
    }


def extract_words(texts: list[str], top_n: int = 18) -> list[dict]:
    """轻量中文短语提取（jieba 缺失时的降级路径）：去停用词，统计 2-3 字片段并抑制重叠子串。"""
    counter = collections.Counter()
    for text in texts:
        for chunk in re.findall(r"[\u4e00-\u9fffA-Za-z0-9]{2,}", text):
            if chunk.lower() in STOPWORDS:
                continue
            if re.fullmatch(r"[A-Za-z0-9]+", chunk):
                if len(chunk) >= 2:
                    counter[chunk] += 1
                continue
            for n in (3, 2):
                for i in range(len(chunk) - n + 1):
                    w = chunk[i:i + n]
                    if w in STOPWORDS or any(ch in STOPWORDS for ch in w if len(w) == 1):
                        continue
                    counter[w] += 1
    raw = counter.most_common(top_n * 6)
    picked: list[tuple[str, int]] = []
    for word, count in raw:
        if count < 2:
            break
        if any(word in kept or kept in word for kept, _ in picked):
            continue
        picked.append((word, count))
        if len(picked) >= top_n:
            break
    return [{"word": w, "count": c} for w, c in picked]


def tokenize(text: str) -> list[str] | None:
    """中文分词：优先 jieba，缺失时返回 None 触发降级。"""
    try:
        import jieba  # type: ignore
    except ImportError:
        return None
    return [w.strip() for w in jieba.cut(text) if w.strip()]


def extract_influence_words(feed_rows: list[tuple[str, float, str]], top_n: int = 36) -> list[dict]:
    """按「影响力」提取关键词。

    feed_rows: [(文本, 该动态影响力 = 赞×1 + 评论×1.5, 动态 id), ...]
    词影响力 = Σ(含该词动态的影响力) × 覆盖条数^0.6；出现次数仅作展示。
    """
    tokenized: list[list[str] | None] = [tokenize(text) for text, _, _ in feed_rows]
    if any(t is None for t in tokenized):
        return []  # jieba 缺失，由调用方降级到 n-gram 词频

    counter: collections.Counter = collections.Counter()
    where: dict[str, set[int]] = collections.defaultdict(set)
    for idx, toks in enumerate(tokenized):
        for w in toks:
            w = w.lower()
            if len(w) < 2 or w in STOPWORDS:
                continue
            if re.fullmatch(r"[\u4e00-\u9fff]{1}", w):
                continue
            counter[w] += 1
            where[w].add(idx)

    rows = []
    for w, count in counter.items():
        influence = sum(feed_rows[i][1] for i in where[w]) * (len(where[w]) ** 0.6)
        rows.append({"word": w, "count": count, "influence": round(influence, 1)})
    rows.sort(key=lambda r: -r["influence"])
    # 抑制互相包含的近似词（保留影响力高者）
    picked: list[dict] = []
    for r in rows:
        if any(r["word"] in p["word"] or p["word"] in r["word"] for p in picked):
            continue
        picked.append(r)
        if len(picked) >= top_n:
            break
    return picked


def hue_from_md5(md5: str | None) -> int:
    """无图像解码依赖的稳定色相，用于照片墙编排（仅视觉，不代表真实主色）。"""
    raw = (md5 or "moment").encode("utf-8")
    return int(hashlib.md5(raw).hexdigest()[:4], 16) % 360


def analyze(data: dict) -> dict:
    year = int(data["year"])
    owner = data["owner"]["username"]
    contacts = data.get("contacts") or {}
    moments = sorted(data.get("moments") or [], key=lambda x: x.get("create_time") or 0)
    likes_by_feed, comments_by_feed = dedupe_interactions(moments, year, owner, contacts)

    enriched = []
    for item in moments:
        fid = str(item["feed_id"])
        moment_dt = safe_dt(item.get("create_time"))
        likes = list(likes_by_feed.get(fid, {}).values())
        comments = list(comments_by_feed.get(fid, {}).values())
        text = clean_text(item.get("text"))
        link_title = clean_text(item.get("link_title"))
        link_url = clean_text(item.get("link_url"))
        enriched.append({
            "feed_id": fid,
            "date": moment_dt.strftime("%Y-%m-%d %H:%M") if moment_dt else None,
            "month": moment_dt.month if moment_dt else None,
            "hour": moment_dt.hour if moment_dt else None,
            "day": moment_dt.date().isoformat() if moment_dt else None,
            "text": text,
            "display_text": display_text(item),
            "link_title": link_title,
            "link_url": link_url,
            "app_name": clean_text(item.get("app_name")),
            "content_style": item.get("content_style"),
            "chars": len(text),
            "location": item.get("location") or None,
            "media_count": len(item.get("media") or []),
            "media_files": item.get("media_files") or [],
            "topic": classify_topic(" ".join(x for x in (text, link_title, clean_text(item.get("app_name"))) if x)),
            "likes": likes,
            "comments": comments,
            "like_count": len(likes),
            "comment_count": len(comments),
        })

    total_posts = len(enriched)
    total_chars = sum(x["chars"] for x in enriched)
    total_likes = sum(x["like_count"] for x in enriched)
    total_comments = sum(x["comment_count"] for x in enriched)
    total_media = sum(x["media_count"] for x in enriched)
    days = sorted({x["day"] for x in enriched if x["day"]})
    active_days = len(days)

    # 最长连续更新 & 最长断更
    longest_streak = cur = 0
    longest_gap = 0
    prev = None
    for d in days:
        day = dt.date.fromisoformat(d)
        if prev is not None:
            gap = (day - prev).days
            if gap == 1:
                cur += 1
            else:
                cur = 1
                longest_gap = max(longest_gap, gap - 1)
            longest_streak = max(longest_streak, cur)
        else:
            cur = 1
            longest_streak = 1
        prev = day

    monthly = []
    for m in range(1, 13):
        group = [x for x in enriched if x["month"] == m]
        best = max(group, key=lambda x: (x["like_count"], x["comment_count"], x["chars"])) if group else None
        monthly.append({
            "month": m,
            "posts": len(group) if group else None,
            "chars": sum(x["chars"] for x in group) if group else None,
            "likes": sum(x["like_count"] for x in group) if group else None,
            "comments": sum(x["comment_count"] for x in group) if group else None,
            "top_post": ({
                "feed_id": best["feed_id"],
                "date": best["date"],
                "text": best["display_text"],
                "link_title": best["link_title"],
                "link_url": best["link_url"],
                "like_count": best["like_count"],
                "comment_count": best["comment_count"],
                "media_count": best["media_count"],
                "first_image": next((f["path"] for f in best["media_files"] if f.get("ok") and f.get("path")), None),
            } if best and best["like_count"] > 0 else None),
        })

    hourly = [{"hour": h, "posts": sum(1 for x in enriched if x["hour"] == h) if any(x["hour"] == h for x in enriched) else None} for h in range(24)]

    # 年度代表原话：优先高赞、其次长文本，逐字不改写
    quotes = sorted(enriched, key=lambda x: (x["like_count"] + x["comment_count"], x["chars"]), reverse=True)
    quotes = [{"date": x["date"], "text": x["text"], "like_count": x["like_count"], "comment_count": x["comment_count"]}
              for x in quotes if x["text"]][:5]

    photos = []
    for x in enriched:
        for f in x["media_files"]:
            if f.get("ok") and f.get("path"):
                photos.append({
                    "path": f["path"],
                    "md5": f.get("md5"),
                    "hue": hue_from_md5(f.get("md5")),
                    "date": x["date"],
                    "post_text": x["text"][:60],
                })
    photos.sort(key=lambda p: (p["hue"], p["date"] or ""))

    comments_samples = [c for x in enriched for c in x["comments"] if c.get("content")]
    comments_samples.sort(key=lambda c: c.get("timestamp") or 0)

    # 题材聚合：条数、点赞、评论、单条平均互动
    topic_agg: dict[str, dict] = {}
    for x in enriched:
        row = topic_agg.setdefault(x["topic"], {"topic": x["topic"], "posts": 0, "likes": 0, "comments": 0})
        row["posts"] += 1
        row["likes"] += x["like_count"]
        row["comments"] += x["comment_count"]
    topics = []
    for row in topic_agg.values():
        row["total_interaction"] = row["likes"] + row["comments"]
        row["avg_interaction"] = round(row["total_interaction"] / row["posts"], 1) if row["posts"] else None
        row["share"] = round(row["posts"] / total_posts, 3) if total_posts else None
        topics.append(row)
    topics.sort(key=lambda r: (-r["posts"], r["topic"]))

    # 互动量 Top 动态（按赞 + 评论排序，最多 12 条）
    top_posts = sorted(enriched, key=lambda x: -(x["like_count"] + x["comment_count"]))[:12]
    top_posts_rows = [{
        "feed_id": x["feed_id"],
        "date": x["date"],
        "text": x["display_text"],
        "link_title": x["link_title"],
        "link_url": x["link_url"],
        "topic": x["topic"],
        "media_count": x["media_count"],
        "like_count": x["like_count"],
        "comment_count": x["comment_count"],
        "interaction": x["like_count"] + x["comment_count"],
        "comment_ratio": round(x["comment_count"] / (x["like_count"] + x["comment_count"]), 2) if (x["like_count"] + x["comment_count"]) else None,
    } for x in top_posts]

    # 互动树：所有与我互动过的好友（收到赞 + 收到评论），综合分 = 赞×1 + 评论×1.5
    person: dict[str, dict] = {}
    for fid, feed_map in likes_by_feed.items():
        for rec in feed_map.values():
            row = person.setdefault(rec["username"], {
                "username": rec["username"], "nickname": rec["display_name"],
                "avatar_path": rec.get("avatar_path"), "likes": 0, "comments": 0,
            })
            row["likes"] += 1
    for fid, feed_map in comments_by_feed.items():
        for rec in feed_map.values():
            row = person.setdefault(rec["username"], {
                "username": rec["username"], "nickname": rec["display_name"],
                "avatar_path": rec.get("avatar_path"), "likes": 0, "comments": 0,
            })
            row["comments"] += 1
    tree_rows = []
    for row in person.values():
        row["score"] = round(row["likes"] + 1.5 * row["comments"], 1)
        tree_rows.append(row)
    tree_rows.sort(key=lambda r: (-r["score"], r["nickname"]))
    total_score = sum(r["score"] for r in tree_rows) or 1
    cumulative = 0.0
    for row in tree_rows:
        cumulative += row["score"]
        row["core"] = cumulative / total_score <= 0.25  # 累计贡献前 25% 互动的核心好友
    interacted_people = len(tree_rows)

    # 影响力词云（jieba 缺失时降级为 n-gram 词频）
    feed_rows = [(x["display_text"] or "", x["like_count"] + 1.5 * x["comment_count"], x["feed_id"]) for x in enriched]
    words = extract_influence_words(feed_rows)
    if not words:
        words = [{"word": w, "count": c, "influence": None} for w, c in
                 [(x["word"], x["count"]) for x in extract_words([x["text"] for x in enriched if x["text"]])]]

    given = analyze_active_likes(data.get("active_likes") or [], year, owner, contacts)
    # 为 Top 榜补齐头像（取该好友最近一次点赞记录里的头像）
    avatars = {}
    for r in given["rows"]:
        if r.get("avatar_path") and r["target_username"] not in avatars:
            avatars[r["target_username"]] = r["avatar_path"]
    given_top: dict[str, dict] = {}
    for r in given["rows"]:
        who = r["target_username"]
        row = given_top.setdefault(who, {
            "username": who,
            "nickname": r["display_name"],
            "display_name": r["display_name"],
            "avatar_path": avatars.get(who),
            "count": 0,
            "feeds": set(),
        })
        row["count"] += 1
        row["feeds"].add(r["feed_id"])
    ranked = sorted(given_top.values(), key=lambda r: (-r["count"], r["display_name"]))
    given_likes_top = []
    if ranked:
        cutoff = ranked[min(5, len(ranked)) - 1]["count"]
        for r in ranked:
            if r["count"] < cutoff and len(given_likes_top) >= 5:
                break
            given_likes_top.append({
                "username": r["username"],
                "nickname": r["display_name"],
                "display_name": r["display_name"],
                "avatar_path": r["avatar_path"],
                "count": r["count"],
                "distinct_feeds": len(r["feeds"]),
            })
            if len(given_likes_top) >= 8:
                break

    return {
        "schema_version": 2,
        "year": year,
        "owner": data["owner"],
        "coverage": data.get("coverage", {}),
        "overview": {
            "total_posts": total_posts if total_posts else None,
            "total_chars": total_chars if total_posts else None,
            "total_media": total_media if total_posts else None,
            "total_likes": total_likes if total_posts else None,
            "total_comments": total_comments if total_posts else None,
            "active_days": active_days if total_posts else None,
            "longest_streak": longest_streak if total_posts else None,
            "longest_gap_days": longest_gap if total_posts and longest_gap else None,
            "text_only_posts": sum(1 for x in enriched if x["media_count"] == 0) if total_posts else None,
            "with_media_posts": sum(1 for x in enriched if x["media_count"] > 0) if total_posts else None,
            "locations": dict(collections.Counter(x["location"] for x in enriched if x["location"])),
            "given_likes": given["total"],
            "given_likes_people": given["distinct_people"],
            "interacted_people": interacted_people if interacted_people else None,
        },
        "monthly": monthly,
        "hourly": hourly,
        "words": words,
        "quotes": quotes,
        "photos": photos,
        "likes_top": top_people(likes_by_feed),
        "comments_top": top_people(comments_by_feed),
        "given_likes": {
            "total": given["total"],
            "distinct_people": given["distinct_people"],
            "distinct_feeds": given["distinct_feeds"],
            "by_month": given["by_month"],
            "by_hour": given["by_hour"],
            "latest": given["latest"],
        },
        "given_likes_top": given_likes_top,
        "topics": topics,
        "tree": tree_rows,
        "top_posts": top_posts_rows,
        "comment_samples": comments_samples[:12],
        "posts": enriched,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="汇总朋友圈统计到 digest.json")
    ap.add_argument("--input", required=True, help="moments.json 路径")
    ap.add_argument("--out", required=True, help="digest.json 路径")
    args = ap.parse_args()
    data = load_json(Path(args.input))
    digest = analyze(data)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(digest, ensure_ascii=False, indent=2), encoding="utf-8")
    ov = digest["overview"]
    print(f"完成：{ov['total_posts']} 条动态，{ov['total_chars']} 字，{ov['total_likes']} 赞，{ov['total_comments']} 评论，{len(digest['photos'])} 张照片，主动点赞 {ov['given_likes']} 次。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
