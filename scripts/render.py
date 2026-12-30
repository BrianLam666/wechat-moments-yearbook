#!/usr/bin/env python3
"""渲染离线单文件 HTML 年鉴。--preview 出预览稿；--final（或 --confirmed-by-user）出正式版。"""

from __future__ import annotations

import argparse
import base64
import copy
import json
import mimetypes
import sys
from pathlib import Path

MAX_IMAGE_BYTES = 8 * 1024 * 1024
TOKEN = "__YEARBOOK_DATA__"


def data_uri(path: str | None) -> str | None:
    if not path:
        return None
    p = Path(path)
    if not p.is_file() or p.stat().st_size > MAX_IMAGE_BYTES:
        return None
    mime = mimetypes.guess_type(p.name)[0] or "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(p.read_bytes()).decode("ascii")


def inline_assets(digest: dict) -> dict:
    """把照片、头像、每月最高赞配图转成 data URI，实现零外部依赖的离线单文件。"""
    d = copy.deepcopy(digest)
    d.pop("coverage", None)  # 口径与缺口留在 coverage.json，不写入面向观众的 HTML
    cache: dict[str, str | None] = {}

    def get(path):
        if path not in cache:
            cache[path] = data_uri(path)
        return cache[path]

    for p in d.get("photos", []):
        uri = get(p.get("path"))
        p["path"] = uri
        if not uri:
            p["hue"] = p.get("hue", 200)

    def fix_people(rows):
        for r in rows or []:
            r["avatar_path"] = get(r.get("avatar_path"))

    fix_people(d.get("likes_top"))
    fix_people(d.get("comments_top"))
    fix_people(d.get("given_likes_top"))
    fix_people((d.get("given_likes") or {}).get("latest"))
    fix_people(d.get("tree"))
    for post in d.get("posts", []):
        # 明细数组（逐条点赞/评论/媒体路径）不参与渲染，剥掉以减小文件体积
        post.pop("likes", None)
        post.pop("comments", None)
        post.pop("media_files", None)
    for m in d.get("monthly", []):
        t = m.get("top_post")
        if t and t.get("first_image"):
            t["first_image"] = get(t["first_image"])
    return d


def main() -> int:
    ap = argparse.ArgumentParser(description="渲染朋友圈年鉴 HTML")
    ap.add_argument("--digest", required=True, help="digest.json 路径")
    ap.add_argument("--template", help="HTML 模板路径，默认 assets/yearbook.html.tmpl")
    ap.add_argument("--out", required=True, help="输出 HTML 路径")
    ap.add_argument("--preview", action="store_true", help="生成预览稿（带未确认横幅，可选）")
    ap.add_argument("--final", "--confirmed-by-user", dest="final", action="store_true", help="生成正式版")
    ap.add_argument("--commentary", help="年度评价 JSON 路径（含 title/paragraphs/signature）")
    args = ap.parse_args()

    if args.preview == args.final:
        raise SystemExit("必须显式指定 --preview 或 --confirmed-by-user 之一")

    root = Path(__file__).resolve().parent.parent
    tmpl_path = Path(args.template) if args.template else root / "assets" / "yearbook.html.tmpl"
    tmpl = tmpl_path.read_text(encoding="utf-8")
    if tmpl.count(TOKEN) != 1:
        raise SystemExit("模板占位符数量异常")

    raw = json.loads(Path(args.digest).read_text(encoding="utf-8"))
    if args.commentary:
        raw["commentary"] = json.loads(Path(args.commentary).read_text(encoding="utf-8"))
    payload = inline_assets(raw)
    payload["preview"] = bool(args.preview)
    text = json.dumps(payload, ensure_ascii=False, allow_nan=False).replace("<", r"\u003c")
    title = f"{payload.get('year', '')} 朋友圈年鉴"
    out_text = tmpl.replace("__YEARBOOK_TITLE__", title).replace(TOKEN, text)
    if TOKEN in out_text:
        raise SystemExit("模板占位符替换失败")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(out_text, encoding="utf-8")
    size = out.stat().st_size / 1024 / 1024
    print(f"已生成 {'预览稿' if args.preview else '正式版'}：{out}（{size:.2f} MB，离线单文件）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
