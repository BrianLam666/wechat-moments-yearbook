#!/usr/bin/env python3
"""朋友圈年鉴环境自举（幂等）。

职责：定位/安装 wxkit → 探测微信数据目录 → 检查朋友圈库密钥状态 → 必要时同步密钥。
已装好、密钥就绪时直接跳过，不重复安装、不重复同步。

用法：
  python setup_env.py                 # 检查 + 自动修复（密钥未就绪时尝试 keys sync）
  python setup_env.py --check-only    # 只检查，不做任何修复动作
  python setup_env.py --wechat-data-dir D:/xwechat_files --wxid wxid_xxxx  # 显式指定

输出：单行 JSON，字段：
  wxkit       wxkit 可执行文件路径（bundled=skill 自带 / path=系统 PATH）
  version     wxkit 版本号
  data_dir    微信数据目录（xwechat_files）
  wxid        账号目录名（多账号时列出全部）
  key_state   ready / 缺失原因
  fixed       本次是否执行了修复动作
  ok          朋友圈库是否可用（可直接跑 fetch_moments.py）
  next_step   ok=False 时给 Agent 的人话指引
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent


def detect_data_dir(wxkit: str) -> str | None:
    """与 fetch_moments.py 相同的探测规则：环境变量 → 常见盘符/文档目录，用 accounts 命令验证。"""
    candidates = []
    if os.environ.get("WECHAT_DATA_DIR"):
        candidates.append(os.environ["WECHAT_DATA_DIR"])
    home = Path.home()
    for drive in ("D:", "C:", "E:"):
        candidates.append(f"{drive}/xwechat_files")
    candidates.extend([
        str(home / "Documents" / "xwechat_files"),
        str(home / "Documents" / "WeChat Files"),
    ])
    seen: set[str] = set()
    for path in candidates:
        if path in seen or not Path(path).is_dir():
            continue
        seen.add(path)
        try:
            out = subprocess.run(
                [wxkit, "--wechat-data-dir", path, "accounts", "--json"],
                capture_output=True, text=True, timeout=60,
            ).stdout
            data = json.loads(out[out.find("{"):out.rfind("}") + 1]) if "{" in out else None
            if data:
                return path
        except Exception:
            continue
    return None


def find_wxkit() -> tuple[str | None, str]:
    """PATH 优先（用户可能装了更新版），其次 skill 自带二进制。返回 (路径, 来源)。"""
    for name in ("wxkit", "wxkit.exe"):
        found = shutil.which(name)
        if found:
            return found, "path"
    suffix = ".exe" if sys.platform == "win32" else ""
    bundled = SKILL_DIR / "bin" / f"wxkit{suffix}"
    if bundled.is_file():
        return str(bundled), "bundled"
    return None, "missing"


def main() -> int:
    ap = argparse.ArgumentParser(description="朋友圈年鉴环境自举（幂等）")
    ap.add_argument("--check-only", action="store_true", help="只检查不修复")
    ap.add_argument("--wechat-data-dir", help="xwechat_files 目录；省略时自动探测")
    ap.add_argument("--wxid", help="账号目录名；多账号时必填")
    args = ap.parse_args()

    result: dict = {"wxkit": None, "wxkit_source": None, "version": None,
                    "data_dir": None, "wxid": None, "key_state": None,
                    "fixed": False, "ok": False, "next_step": ""}

    wxkit, source = find_wxkit()
    result["wxkit"], result["wxkit_source"] = wxkit, source
    if not wxkit:
        result["key_state"] = "wxkit_missing"
        if sys.platform == "win32":
            result["next_step"] = ("未找到 wxkit 且 skill 未自带二进制。"
                                   "请从 https://github.com/liusheng22/wxkit/releases 下载 Windows 版，"
                                   "或运行官方安装脚本（cmd）："
                                   "curl -fsSL https://raw.githubusercontent.com/liusheng22/wxkit/main/scripts/install-wxkit.cmd -o \"%TEMP%\\install-wxkit.cmd\" && \"%TEMP%\\install-wxkit.cmd\"")
        else:
            result["next_step"] = ("未找到 wxkit 且 skill 未自带二进制。macOS/Linux 请运行官方安装脚本："
                                   "curl -fsSL https://raw.githubusercontent.com/liusheng22/wxkit/main/scripts/install-wxkit.sh | bash")
        print(json.dumps(result, ensure_ascii=False))
        return 1

    try:
        ver = subprocess.run([wxkit, "--version"], capture_output=True, text=True, timeout=30).stdout.strip()
        result["version"] = ver or "unknown"
    except Exception:
        result["version"] = "unknown"

    data_dir = args.wechat_data_dir or detect_data_dir(wxkit)
    result["data_dir"] = data_dir
    if not data_dir:
        result["key_state"] = "data_dir_missing"
        result["next_step"] = ("未找到微信数据目录（xwechat_files）。确认本机装有微信 4.x 桌面版且至少登录过一次；"
                               "装在自定义位置时传 --wechat-data-dir 显式指定。")
        print(json.dumps(result, ensure_ascii=False))
        return 1

    def status() -> dict:
        cmd = [wxkit, "--wechat-data-dir", data_dir]
        if args.wxid:
            cmd += ["--wxid", args.wxid]
        cmd += ["status", "--scope", "sns", "--json"]
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=120).stdout
        start, end = out.find("{"), out.rfind("}") + 1
        return json.loads(out[start:end]) if start >= 0 else {}

    try:
        st = status()
    except Exception as exc:
        result["key_state"] = f"status_failed: {exc}"
        result["next_step"] = "status 命令执行失败，请检查 wxkit 版本与数据目录权限。"
        print(json.dumps(result, ensure_ascii=False))
        return 1

    result["key_state"] = st.get("key_state")
    result["wxid"] = st.get("wxid") or args.wxid
    if st.get("key_state") == "ready":
        result["ok"] = True
        result["next_step"] = "环境就绪，可直接运行 fetch_moments.py。"
        print(json.dumps(result, ensure_ascii=False))
        return 0

    if not args.check_only:
        # 密钥未就绪：增量同步（需要微信桌面版正在运行且已登录）
        cmd = [wxkit, "--wechat-data-dir", data_dir, "keys", "sync", "--scope", "sns"]
        if args.wxid:
            cmd += ["--wxid", args.wxid]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        result["fixed"] = True
        try:
            st = status()
            result["key_state"] = st.get("key_state")
        except Exception as exc:
            result["key_state"] = f"status_failed: {exc}"

    if st.get("key_state") == "ready":
        result["ok"] = True
        result["next_step"] = "密钥同步成功，环境就绪。"
    else:
        result["next_step"] = ("朋友圈库密钥不可用。keys sync 需要微信桌面版正在运行且已登录——"
                               "请让用户打开微信并登录后重试本脚本；多账号时传 --wxid 指定账号目录名。")
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
