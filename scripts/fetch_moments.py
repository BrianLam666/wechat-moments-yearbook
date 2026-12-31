#!/usr/bin/env python3
"""只读取本人朋友圈动态、互动通知、主动点赞、照片与头像，输出 moments.json + coverage.json。

所有写操作只发生在 --out 指定目录；绝不修改微信数据目录，不向微信发包。
好友显示名优先使用本机联系人备注（remark），无备注再退回微信昵称。
"""

from __future__ import annotations

import argparse
import calendar
import concurrent.futures
import collections
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path


def run_wxkit(wxkit: str, args: list[str], *, check: bool = True) -> tuple[str, str]:
    proc = subprocess.run([wxkit, *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and proc.returncode != 0:
        raise RuntimeError(f"wxkit 命令失败 ({proc.returncode}): {' '.join(args)}\n{proc.stderr.strip()}")
    return proc.stdout, proc.stderr


def parse_wxkit_object(stdout: str):
    """wxkit 有时在 JSON 前输出一行提示，从第一个 { 或 [ 开始解析。"""
    text = stdout.strip()
    for i, ch in enumerate(text):
        if ch in "{[":
            try:
                return json.loads(text[i:])
            except json.JSONDecodeError:
                continue
    raise ValueError("无法解析 wxkit 的 JSON 输出")


def detect_data_dir(wxkit: str) -> str | None:
    candidates = []
    for env in ("WECHAT_DATA_DIR",):
        if os.environ.get(env):
            candidates.append(os.environ[env])
    home = Path.home()
    for drive in ("D:", "C:", "E:"):
        candidates.append(f"{drive}/xwechat_files")
    candidates.extend([
        str(home / "Documents" / "xwechat_files"),
        str(home / "Documents" / "WeChat Files"),
    ])
    seen = set()
    for path in candidates:
        if path in seen or not Path(path).is_dir():
            continue
        seen.add(path)
        try:
            out, _ = run_wxkit(wxkit, ["--wechat-data-dir", path, "accounts", "--json"], check=False)
            data = parse_wxkit_object(out)
            if isinstance(data, list) and data:
                return path
        except Exception:
            continue
    return None


def download_url(url: str, dest: Path, timeout: int = 15) -> bool:
    if not url or not url.startswith("http"):
        return False
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
        if len(raw) < 16:
            return False
        dest.write_bytes(raw)
        return True
    except (urllib.error.URLError, OSError, ValueError):
        return False


def load_contacts(wxkit: str, base: list[str]) -> dict[str, dict]:
    """一次读取本机联系人表，建立 username -> 备注/昵称/头像URL 映射。"""
    out, _ = run_wxkit(wxkit, [*base, "contacts", "list", "--limit", "100000", "--json"], check=False)
    try:
        rows = parse_wxkit_object(out)
    except Exception:
        return {}
    if not isinstance(rows, list):
        return {}
    return {r["username"]: r for r in rows if isinstance(r, dict) and r.get("username")}


def contact_name(contacts: dict[str, dict], username: str | None, fallback: str | None = None) -> str:
    """备注名（我对好友的称呼）> 微信昵称 > 通知表昵称 > username。"""
    info = contacts.get(username or "") or {}
    return (info.get("remark") or info.get("nick_name") or info.get("display_name")
            or fallback or username or "未知好友")


def avatar_url_for(contacts: dict[str, dict], username: str) -> str | None:
    info = contacts.get(username) or {}
    return info.get("small_head_url") or info.get("big_head_url")


def fetch_avatar(wxkit: str, base_args: list[str], username: str, avatar_dir: Path,
                 cache: dict, contacts: dict[str, dict]) -> str | None:
    if not username or username in cache:
        return cache.get(username)
    urls = [u for u in (avatar_url_for(contacts, username),) if u]
    if not urls:
        try:
            out, _ = run_wxkit(wxkit, [*base_args, "contacts", "detail", username, "--json"], check=False)
            info = parse_wxkit_object(out)
            urls = [u for u in ((info.get("small_head_url"), info.get("big_head_url")) if isinstance(info, dict) else ()) if u]
        except Exception:
            urls = []
    if not urls:
        cache[username] = None
        return None
    safe = "".join(c if c.isalnum() or c in "_-" else "_" for c in username)
    dest = avatar_dir / f"{safe}.jpg"
    for url in urls:
        if dest.is_file() or download_url(url, dest):
            cache[username] = str(dest)
            return cache[username]
    cache[username] = None
    return None


def extract_active_likes(wxkit: str, base: list[str], owner: str, year: int,
                         contacts: dict[str, dict]) -> tuple[list[dict], int]:
    """从本地缓存动态的 LocalExtraInfo 中解析「我给别人的点赞」。

    微信 4.x 会把本人点赞记录以 <user_comment type=1> 写入缓存动态的
    <like_user_list>，并同步设置 <like_flag>1</like_flag>；这里只读取该缓存，
    不还原未刷到过的动态上的点赞。
    """
    records: list[dict] = []
    scanned = 0
    for month in range(1, 13):
        since = f"{year}-{month:02d}-01"
        until = f"{year}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}"
        out, _ = run_wxkit(wxkit, [
            *base, "sns", "list",
            "--since", since, "--until", until,
            "--raw", "--limit", "100000",
        ], check=False)
        try:
            payload = parse_wxkit_object(out)
        except Exception:
            continue
        for item in payload.get("items", []) or []:
            scanned += 1
            raw = item.get("raw") or ""
            block = re.search(r"<like_user_list>(.*?)</like_user_list>", raw, re.S)
            if not block:
                continue
            for entry in re.findall(r"<user_comment>(.*?)</user_comment>", block.group(1), re.S):
                m_user = re.search(r"<username>(.*?)</username>", entry)
                m_type = re.search(r"<type>(\d+)</type>", entry)
                m_time = re.search(r"<create_time>(\d+)</create_time>", entry)
                if not m_user or m_user.group(1) != owner or (m_type and m_type.group(1) != "1"):
                    continue
                target = item.get("username")
                if not target or target == owner:
                    continue  # 排除给自己点赞
                like_time = int(m_time.group(1)) if m_time else None
                if like_time is None:
                    continue
                like_dt = dt.datetime.fromtimestamp(like_time)
                if like_dt.year != year:
                    continue
                records.append({
                    "feed_id": str(item["feed_id"]),
                    "target_username": target,
                    "target_name": contact_name(contacts, target, item.get("display_name")),
                    "create_time": like_time,
                    "post_time": item.get("create_time"),
                    "post_text": (item.get("text") or "").strip(),
                    "post_media_count": len(item.get("media") or []),
                })
    records.sort(key=lambda r: r["create_time"])
    return records, scanned


def resolve_owner_username(wxkit: str, base: list[str], user: str) -> str | None:
    """精确匹配失败时的自动纠正：扫描全量缓存作者，找出唯一满足「传入值以其开头」的作者。

    场景：wxkit status/accounts 返回的 wxid 是**账号目录名**（常带 _xxxx 后缀），
    而朋友圈作者字段是真实 username（如 wxid_xxx vs 目录名 wxid_xxx_4c66）。
    找到唯一候选则返回它；0 个或多个候选返回 None。
    """
    try:
        out, _ = run_wxkit(wxkit, [*base, "sns", "list", "--limit", "100000"], check=False)
        payload = parse_wxkit_object(out)
        items = payload.get("items", [])
        authors = {x.get("username") for x in items if x.get("username")}
        candidates = {u for u in authors if isinstance(u, str) and user.startswith(u)}
        if len(candidates) == 1:
            return candidates.pop()
        return None
    except Exception:
        return None


def main() -> int:
    ap = argparse.ArgumentParser(description="只读取本人朋友圈数据（依赖 wxkit）")
    ap.add_argument("--year", type=int, required=True, help="统计年份，如 2025")
    ap.add_argument("--user", required=True, help="本人精确 username（wxid_... 或微信号）")
    ap.add_argument("--wxkit", default="wxkit", help="wxkit 可执行文件路径，默认 PATH 中的 wxkit")
    ap.add_argument("--wechat-data-dir", help="xwechat_files 目录；省略时自动探测")
    ap.add_argument("--wxid", help="账号目录名；多账号时必填")
    ap.add_argument("--tz", default="+08:00", help="固定时区偏移，默认 +08:00")
    ap.add_argument("--out", required=True, help="输出目录（须在微信数据目录外）")
    ap.add_argument("--no-media", action="store_true", help="跳过照片下载，仅统计文本与互动")
    ap.add_argument("--no-avatars", action="store_true", help="跳过互动者头像下载")
    ap.add_argument("--no-active-likes", action="store_true", help="跳过「我给别人的点赞」全量扫描")
    args = ap.parse_args()

    wxkit = args.wxkit
    if not shutil.which(wxkit) and not Path(wxkit).is_file():
        raise SystemExit(f"找不到 wxkit: {wxkit}（请安装或传 --wxkit 路径）")

    data_dir = args.wechat_data_dir or detect_data_dir(wxkit)
    if not data_dir:
        raise SystemExit("找不到微信数据目录，请传 --wechat-data-dir")

    out_dir = Path(args.out).resolve()
    media_dir = out_dir / "media"
    avatar_dir = out_dir / "avatars"
    out_dir.mkdir(parents=True, exist_ok=True)
    if not args.no_media:
        media_dir.mkdir(parents=True, exist_ok=True)
    if not args.no_avatars:
        avatar_dir.mkdir(parents=True, exist_ok=True)

    base = ["--wechat-data-dir", data_dir, "--json"]
    if args.wxid:
        base += ["--wxid", args.wxid]

    since = f"{args.year}-01-01"
    until = f"{args.year}-12-31"
    print(f"[1/5] 读取本人动态 {args.user} ({since} ~ {until}) ...", flush=True)
    stdout, stderr = run_wxkit(wxkit, [
        *base, "sns", "list",
        "--user", args.user,
        "--since", since, "--until", until,
        "--tz", args.tz,
        "--with-comments", "--limit", "10000",
    ])
    payload = parse_wxkit_object(stdout)
    items = payload.get("items", [])
    if not items:
        # 常见坑：--user 传成了账号目录名（wxkit status/accounts 的 wxid，常带 _xxxx 后缀），
        # 而朋友圈作者字段是真实 username。尝试自动纠正。
        rescued = resolve_owner_username(wxkit, base, args.user)
        if rescued:
            print(f"      [自动纠正] {args.user} 是账号目录名而非朋友圈作者 username，改用 {rescued}", flush=True)
            args.user = rescued
            stdout, stderr = run_wxkit(wxkit, [
                *base, "sns", "list",
                "--user", args.user,
                "--since", since, "--until", until,
                "--tz", args.tz,
                "--with-comments", "--limit", "10000",
            ])
            payload = parse_wxkit_object(stdout)
            items = payload.get("items", [])
    if not items:
        raise SystemExit(
            f"未查到 {args.user} 在 {args.year} 年的动态。排查顺序：\n"
            f"  1) --user 必须是朋友圈作者字段的真实 username——wxkit status/accounts 显示的 wxid 是账号目录名，"
            f"常带 _xxxx 后缀，两者可能不同（脚本已尝试自动纠正但未找到唯一匹配）；\n"
            f"  2) 用 `sns list --limit 5 --json` 看返回里的作者 username，让用户认领自己的；\n"
            f"  3) 若该年确实没发过动态，换年份或如实告知用户，不要硬凑报告。"
        )

    usernames = {x.get("username") for x in items}
    if len(usernames) != 1:
        raise SystemExit(f"筛选结果包含多个作者 {usernames}，请改用更精确的 --user")
    owner_username = next(iter(usernames))
    owner_name = items[0].get("display_name") or owner_username

    print("[2/5] 读取联系人备注与头像资料 ...", flush=True)
    contacts = load_contacts(wxkit, base)
    owner_contact_name = contact_name(contacts, owner_username, owner_name)
    print(f"      联系人 {len(contacts)} 条，有备注 {sum(1 for c in contacts.values() if c.get('remark'))} 条", flush=True)

    print(f"[3/5] 共 {len(items)} 条动态；下载照片 ...", flush=True)
    media_total = media_ok = media_failed = 0
    media_errors: list[str] = []
    for item in items:
        medias = item.get("media") or []
        item["media_files"] = []
        if not medias or args.no_media:
            for m in medias:
                media_total += 1
                item["media_files"].append({"md5": m.get("md5"), "path": None, "ok": False, "error": "skipped"})
                if args.no_media:
                    media_failed += 1
            continue
        m_stdout, m_stderr = run_wxkit(wxkit, [
            *base, "sns", "media",
            "--feed-id", str(item["feed_id"]),
            "--out", str(media_dir),
        ], check=False)
        try:
            results = parse_wxkit_object(m_stdout)
            if isinstance(results, dict):
                results = [results]
        except Exception:
            results = []
        by_index = {r.get("index"): r for r in results if isinstance(r, dict)}
        for idx, m in enumerate(medias):
            media_total += 1
            r = by_index.get(idx, {})
            err = r.get("error") or ("no_result" if not r else None)
            path = r.get("path")
            if err or not path or not Path(path).is_file():
                media_failed += 1
                reason = str(err or "missing")
                media_errors.append(f"{item['feed_id']}#{idx}: {reason[:80]}")
                item["media_files"].append({"md5": m.get("md5"), "path": None, "ok": False, "error": reason})
            else:
                media_ok += 1
                item["media_files"].append({"md5": m.get("md5"), "path": path, "ok": True, "error": None})

    active_likes: list[dict] = []
    active_likes_scanned = 0
    if not args.no_active_likes:
        print("[4/5] 扫描本机缓存动态，提取「我给别人的点赞」...", flush=True)
        active_likes, active_likes_scanned = extract_active_likes(wxkit, base, owner_username, args.year, contacts)
        print(f"      扫描 {active_likes_scanned} 条缓存动态，提取 {len(active_likes)} 次主动点赞", flush=True)

    print("[5/5] 下载互动者头像（覆盖获赞 / 评论 / 主动点赞三张榜单）...", flush=True)
    avatar_cache: dict[str, str | None] = {}
    avatar_cache[owner_username] = None
    needed: set[str] = set()
    for item in items:
        for c in item.get("comments") or []:
            who = c.get("from_username")
            if who and who != owner_username:
                needed.add(who)
    needed.update(r["target_username"] for r in active_likes if r["target_username"] != owner_username)
    if not args.no_avatars and needed:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda who: fetch_avatar(wxkit, base, who, avatar_dir, avatar_cache, contacts), sorted(needed)))
    for item in items:
        for c in item.get("comments") or []:
            who = c.get("from_username")
            c["avatar_path"] = avatar_cache.get(who)
            c["from_display_name"] = contact_name(contacts, who, c.get("from_nickname"))
    for r in active_likes:
        r["avatar_path"] = avatar_cache.get(r["target_username"])

    used = {owner_username}
    for item in items:
        used.update(c.get("from_username") for c in (item.get("comments") or []) if c.get("from_username"))
    used.update(r["target_username"] for r in active_likes)
    used.discard(None)
    contact_subset = {u: {
        k: contacts[u].get(k) for k in ("remark", "nick_name", "display_name", "alias", "small_head_url", "big_head_url")
    } for u in sorted(used) if u in contacts}

    coverage = {
        "year": args.year,
        "tz": args.tz,
        "owner_username": owner_username,
        "owner_display_name": owner_contact_name,
        "source": "wxkit local cache (read-only)",
        "cache_status": payload.get("cache_status", {}),
        "feed_count": len(items),
        "media_total": media_total,
        "media_ok": media_ok,
        "media_failed": media_failed,
        "media_errors": media_errors[:20],
        "avatars_resolved": sum(1 for v in avatar_cache.values() if v),
        "active_likes_scanned_feeds": active_likes_scanned,
        "active_likes_count": len(active_likes),
        "remark_resolved": sum(1 for u, c in contact_subset.items() if c.get("remark")),
        "notes": [
            "仅覆盖桌面微信已浏览的本地缓存，可能缺少未同步的动态与互动。",
            "互动来自本机通知表 SnsMessage*，仅覆盖本地通知缓存，不代表完整评论列表。",
            "「我给别人的点赞」来自缓存动态 LocalExtraInfo 的 like_flag / like_user_list，仅覆盖本机刷到过的动态；月度分布受缓存覆盖范围影响。",
            "本机未缓存「我发出的评论正文」，故不生成主动评论统计。",
            "好友显示名优先采用本机联系人备注（remark），无备注时退回微信昵称。",
        ],
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    result = {
        "schema_version": 2,
        "year": args.year,
        "tz": args.tz,
        "owner": {"username": owner_username, "display_name": owner_contact_name},
        "contacts": contact_subset,
        "moments": items,
        "active_likes": active_likes,
        "coverage": coverage,
    }

    print(f"[完成] 写入 {out_dir} ...", flush=True)
    (out_dir / "moments.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "coverage.json").write_text(json.dumps(coverage, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"完成：{len(items)} 条动态，媒体 {media_ok}/{media_total} 成功，头像 {coverage['avatars_resolved']} 个，主动点赞 {len(active_likes)} 次。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
