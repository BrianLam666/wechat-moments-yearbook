---
name: wechat-moments-yearbook
description: 生成「朋友圈年度报告」——只关于用户本人发的朋友圈的离线单文件 HTML 年鉴。深空海报视觉：总览/月度节律/题材分类/互动排行/影响力词云/互动树/获赞评论榜/主动点赞/爱心照片墙/年度原话/时间线/诗意年度评价/附录交叉图。自带 wxkit 环境自举（未装自动装、密钥未同步自动同步，装过则跳过），年份任意可选。用户想要朋友圈年度报告、朋友圈年报、微信年度总结时使用。
---

# 朋友圈年度报告（朋友圈年鉴）

为用户生成一份只关于**用户本人发的朋友圈**的年度报告。深色电影海报质感，离线单文件 HTML，双击即开。

## 铁律

1. **只读**：仅调用 wxkit 读取本机微信 4.x 本地缓存，不写入微信数据目录、不注入进程。图片/头像下载走微信 CDN 的只读 GET。
2. **数据不出本机**：原始数据留在工作目录，HTML 零外部 CDN。
3. **直接生成正式版，不做预览确认卡点**：全流程一口气跑完，渲染用 `--final`，直接把成品交给用户。用户想先看可以事后自己要求，但不主动停下来等确认。
4. **面向观众的 HTML 不印防御性/技术性说明**（未录入/打码/本机缓存/覆盖缺口等）。缺数据显示「—」，绝不填 0 冒充真实为零。
5. **好友显示名优先用用户的备注名**（remark > 昵称 > username）。
6. **身份必须精确**：只用本人精确 username（`wxid_...` 或微信号）筛选，禁止按昵称模糊匹配。筛选结果若包含多个作者，脚本会直接报错停止。
7. **年度评价必须基于用户真实数据**：标题、段落、落款都要从用户的动态里长出来（最高赞那条、年度关键词、发布节律），不许编造任何细节。skill 不内置任何示例人物的评价文本。

## 前置依赖

- Python 3.9+（纯标准库；可选装 `jieba` 让词云用中文分词，未装自动降级 n-gram）
- wxkit：**skill 自带 Windows 二进制**（`{SKILL_DIR}/bin/wxkit.exe`，MIT 许可，见 `bin/LICENSE.wxkit`）；系统 PATH 里已有 wxkit 时优先用 PATH 里的版本。macOS/Linux 用户运行官方安装脚本（见 setup_env 输出的 next_step）。

## 第 0 步 · 环境自举（幂等，必跑）

```bash
python "{SKILL_DIR}/scripts/setup_env.py" --check-only
```

- 返回 `ok: true` → 环境就绪，直接进第 1 步。已装 wxkit/密钥已同步时**什么都不装、什么都不动**。
- 返回 `ok: false` → 去掉 `--check-only` 重跑一次（自动尝试 `keys sync`）。仍失败时按 `next_step` 提示用户：**打开微信桌面版并登录**，然后重跑。
- 多账号机器先跑 `wxkit --wechat-data-dir <目录> accounts --json` 让用户选账号，之后所有命令带 `--wxid`。

## 第 1 步 · 确定年份与身份

- **年份由用户自由选择**（2025、2026、任何年份都行）。用户没说时默认取**上一个完整年份**，并在交付时说明用的是哪一年、想换随时重跑。
- 找到用户本人的精确 username：
  ```bash
  "<wxkit路径>" --wechat-data-dir "<数据目录>" sns list --limit 5 --json
  ```
  从返回里辨认哪个是用户本人（让用户认领自己的 wxid/微信号），**不要猜**。
- ⚠️ **账号目录名 ≠ 朋友圈 username**：`wxkit status`/`accounts` 返回的 wxid 是**账号目录名**（常带 `_xxxx` 随机后缀，如 `wxid_xxx_yyyy`），而朋友圈作者字段是真实 username（如 `wxid_xxx`）。用目录名当 `--user` 会查到 0 条。取数脚本检测到这种情况会自动纠正并在日志注明，但**优先按 sns list 的作者字段核对**，别拿 status 的 wxid 直接当身份。

## 第 2 步 · 取数

```bash
python "{SKILL_DIR}/scripts/fetch_moments.py" --year <YYYY> --user <本人username> --out "<工作目录>/data/<YYYY>"
```

- 全量扫描本机缓存提取「我给别人的点赞」约需 2~3 分钟；用户明确着急才加 `--no-active-likes`。
- 输出 `moments.json` + `coverage.json`（coverage 只留给 Agent 自己核对口径，不进 HTML）。
- 若该年动态为 0，脚本会报错停止——如实告知用户，不要硬凑报告。

## 第 3 步 · 统计

```bash
python "{SKILL_DIR}/scripts/analyze.py" --input "<工作目录>/data/<YYYY>/moments.json" --out "<工作目录>/data/<YYYY>/digest.json"
```

## 第 4 步 · 撰写年度评价

读 `digest.json`，基于**真实数据**写 `commentary.json`（schema 见 `{SKILL_DIR}/examples/commentary.example.json`）：

```json
{ "title": "…", "paragraphs": ["…", "…"], "signature": "…" }
```

- title 要点题全年主线；paragraphs 3~5 段，引用真实的最高赞动态、年度关键词、发布节律；signature 一句有味道的收束（可用用户自己的签名/高频词）。
- 空年份或数据极少的年份如实写短，不注水。

## 第 5 步 · 渲染正式版（不问预览）

```bash
python "{SKILL_DIR}/scripts/render.py" --digest "<工作目录>/data/<YYYY>/digest.json" --commentary "<工作目录>/data/<YYYY>/commentary.json" --out "<工作目录>/data/<YYYY>/朋友圈年度报告<YYYY>.html" --final
```

渲染后自检（Grep 或读文件头尾）：

- 无 `{{` / `__YEARBOOK_DATA__` 占位残留；
- `"preview":true` 不存在（出现说明参数传错，重跑）。

## 第 6 步 · 交付

- `present_files` 打开正式版 HTML。
- 摘要里给关键数字：总条数、总互动、Top1 动态、互动树人数、年度之词。
- 一句话隐私提醒：报告含真实头像、备注名与原话，属完整本地版；要分享给别人请自行打码或裁剪。
- 用户想换年份：直接从第 1 步重跑，目录按年份分开互不覆盖。
