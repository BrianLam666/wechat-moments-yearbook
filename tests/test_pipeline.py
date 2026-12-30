import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import analyze  # noqa: E402
import render  # noqa: E402


class PipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.demo = json.loads((ROOT / "examples" / "demo_data.json").read_text(encoding="utf-8"))
        cls.digest = analyze.analyze(cls.demo)

    def test_interaction_dedupe_and_exclusions(self):
        ov = self.digest["overview"]
        # 朋友甲重复点赞只计 1；作者本人点赞排除；del_status=1 的朋友乙点赞排除
        self.assertEqual(ov["total_likes"], 2)
        self.assertEqual(ov["total_comments"], 2)
        self.assertEqual(ov["total_posts"], 3)
        self.assertEqual(ov["total_chars"], sum(len(m["text"]) for m in self.demo["moments"]))

    def test_missing_fields_are_null_not_zero(self):
        monthly = self.digest["monthly"]
        self.assertEqual(len(monthly), 12)
        self.assertIsNone(monthly[2]["posts"])  # 3 月无动态
        self.assertIsNone(monthly[2]["top_post"])
        self.assertIsNotNone(monthly[0]["top_post"])  # 1 月有赞
        self.assertIsNotNone(monthly[6]["top_post"])  # 7 月有赞
        self.assertEqual(self.digest["overview"]["locations"], {"示例海滨公园": 1})

    def test_rankings_use_remark_names(self):
        likes = self.digest["likes_top"]
        self.assertEqual(len(likes), 2)
        self.assertEqual({r["nickname"] for r in likes}, {"备注-甲", "备注-乙"})
        self.assertEqual(all(r["count"] == 1 for r in likes), True)
        comments = self.digest["comments_top"]
        self.assertEqual({r["nickname"] for r in comments}, {"备注-甲", "备注-乙"})
        self.assertEqual({c["nickname"] for c in self.digest["comment_samples"]}, {"备注-甲", "备注-乙"})

    def test_active_likes(self):
        g = self.digest["given_likes"]
        self.assertEqual(g["total"], 4)  # 去重后排除给自己点赞与跨年点赞
        self.assertEqual(g["distinct_people"], 3)
        self.assertEqual(g["distinct_feeds"], 4)
        self.assertEqual(len(g["by_month"]), 12)
        self.assertEqual(len(g["by_hour"]), 24)
        top = self.digest["given_likes_top"]
        self.assertEqual(top[0]["nickname"], "备注-甲")
        self.assertEqual(top[0]["count"], 2)
        self.assertIn("朋友丙", {r["nickname"] for r in top})  # 无备注退回微信昵称
        self.assertEqual(self.digest["overview"]["given_likes"], 4)

    def test_link_only_display_and_audience_copy(self):
        self.assertEqual(analyze.display_text({"text": "", "link_title": "示例文章标题", "link_url": "https://example.com"}), "示例文章标题")
        self.assertEqual(analyze.display_text({"text": "", "link_title": "", "link_url": "https://example.com"}), "https://example.com")
        tmpl = (ROOT / "assets" / "yearbook.html.tmpl").read_text(encoding="utf-8")
        for phrase in ("未录入", "本机缓存", "不填 0", "不伪造内容", "数据口径与覆盖", "分享前请自行打码", "备注名优先显示"):
            self.assertNotIn(phrase, tmpl)

    def test_words_extraction(self):
        words = analyze.extract_words(["骑行去海边，海边骑行很开心"])
        self.assertTrue(any(w["word"] == "骑行" for w in words))

    def test_influence_words(self):
        rows = [("骑行去海边，海边真好", 10.0, "f1"), ("海边骑行真开心", 5.0, "f2")]
        words = analyze.extract_influence_words(rows)
        if not words:  # jieba 缺失时返回空，由调用方降级 n-gram
            self.skipTest("jieba not installed")
        sea = next(w for w in words if w["word"] == "海边")
        self.assertAlmostEqual(sea["influence"], (10.0 + 5.0) * (2 ** 0.6), places=1)
        self.assertEqual(sea["count"], 3)  # 第一句出现 2 次 + 第二句 1 次

    def test_topics_tree_and_top_posts(self):
        posts = self.digest["posts"]
        self.assertTrue(all("topic" in p for p in posts))
        self.assertTrue(self.digest["topics"])
        tree = self.digest["tree"]
        self.assertEqual({r["username"] for r in tree}, {"wxid_friend_a", "wxid_friend_b"})
        a = next(r for r in tree if r["username"] == "wxid_friend_a")
        self.assertEqual(a["likes"], 1)   # 同一动态重复点赞去重
        self.assertEqual(a["comments"], 1)
        self.assertEqual(a["score"], 2.5)  # 赞×1 + 评论×1.5
        self.assertEqual(len(self.digest["top_posts"]), 3)
        self.assertEqual(self.digest["overview"]["interacted_people"], 2)

    def test_words_extraction(self):
        words = analyze.extract_words(["骑行去海边，海边骑行很开心"])
        self.assertTrue(any(w["word"] == "骑行" for w in words))

    def test_render_gate_and_offline(self):
        digest_path = ROOT / "examples" / "demo_data.json"
        with tempfile.TemporaryDirectory() as tmp:
            d = analyze.analyze(self.demo)
            digest_file = Path(tmp) / "digest.json"
            digest_file.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
            out = Path(tmp) / "preview.html"
            # 未指定门禁参数必须报错
            proc = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "render.py"), "--digest", str(digest_file), "--out", str(out)],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertNotEqual(proc.returncode, 0)
            # 预览模式正常输出且无外部资源引用
            proc = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "render.py"), "--digest", str(digest_file), "--out", str(out), "--preview"],
                capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            html = out.read_text(encoding="utf-8")
            self.assertNotIn(render.TOKEN, html)
            self.assertIn("预览稿", html)
            self.assertNotRegex(html, r'<script[^>]+src="https?://')
            self.assertNotRegex(html, r'<link[^>]+href="https?://')
            m = re.search(r'<script id="yearbook-data" type="application/json">(.*?)</script>', html, re.S)
            self.assertIsNotNone(m)
            self.assertEqual(json.loads(m.group(1))["year"], 2025)


if __name__ == "__main__":
    unittest.main()
