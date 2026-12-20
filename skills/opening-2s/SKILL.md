---
name: opening-2s
description: 创作者给出本地成片，需要判断抖音原生两秒跳出率、比较开头、封存发布前预测、撤销/改版换卡或用次日后台数据对账时使用。可选创作者首猜，默认零模型离线运行。只处理抖音两秒跳出，不外推到播放量、赞量、完播或其他平台。
---

# Shine-audience-lab · 抖音两秒跳出预估 · 开源评测与校准框架（v0.8.9）

默认只执行本地脚本，**无需任何大模型 API Key**。需要 Python 3.11+、FFmpeg 与 ffprobe。

> **命令格式防呆提醒（Agent 必读）**
> 1. **全局参数必须在子命令之前**：`--series 代号` 和可选的 `--db 路径` 必须写在 `predict / lock-preview / settle / revoke / status` **之前**（默认数据库位于 `~/.ai-screening-room/local.sqlite`）。
> 2. **跨平台**：Windows 通常用 `python`（或 `py -3`），macOS / Linux 通常用 `python3`。
> 3. **脚本路径**：以下命令默认从仓库根目录运行；若单独安装本 Skill，请用本文件同级 `scripts/opening.py` 的绝对路径替换。
> 4. **不要替用户猜数，也不要在首次揭晓前给示例数字**；用户只要看片或问原理时不自动建卡。

个人系列预览会写入本地未加密账本并固定首猜。不要索取或打印密钥。用户只想试用时，可直接引导其打开本地 `room.html`。导出核对表和交给第三方是两个独立决定。

## 一、发前：预览、封存、撤销与改版换卡

1. **先预览**（每个账号/系列用独立短代号；`sample` 专用于演示不可封存）。若用户已给自己的猜测，在末尾加 `--human-guess 百分数`；未给则省略（留空也会在首次揭晓时冻结）。

```bash
python -B -X utf8 skills/opening-2s/scripts/opening.py --series 代号 predict "本地母片.mp4" --preview
```

- 回复时先给 `jump_2s_pct` 与采用的模型，并**坦诚说明**：默认只用前两秒 4 个声画特征，开发集仅一个账号的 7 条关系动画，新账号和题材的误差未知。封存后用未来同窗结果检验。双击网页得到的粗估和手填历史仅供练习，不能登记为发前记录。
- `signal_outside_2sd=true` 表示特征偏离开发小样本中心，提醒谨慎参考；列出 `prior_n`、首猜、最近五条已回填均值（`recent5_settled_mean_pct`）和历史中位数（空值写暂无）。
- 仅当用户确认全发布历史完整且显式传 `--complete-release-history` 并得到有效 `baseline5_mean_pct` 时，才可称为「严格连续前五条」。

2. **按预览票据封存**（用上一步返回的 `preview_token`，保证与预览数字一致、绝不二次调用模型）：

```bash
python -B -X utf8 skills/opening-2s/scripts/opening.py --series 代号 lock-preview 预览票据
```

- **改版换卡**（仅针对未结算旧卡；`--supersede` **严禁与 `--preview` 同用**，只能挂在 `lock-preview` 或无 `--preview` 的正式 `predict` 上）：
  ```bash
  python -B -X utf8 skills/opening-2s/scripts/opening.py --series 代号 lock-preview 新预览票据 --supersede 旧卡号
  ```
- **撤销未结算旧卡**（`--reason` 可选 `unpublished` / `replaced_cut` / `discarded`）：
  ```bash
  python -B -X utf8 skills/opening-2s/scripts/opening.py --series 代号 revoke 旧卡号 --reason unpublished
  ```
- **本机私有假设笔记**（仅存独立私密表，推荐经 `stdin` 写入，绝不进入导出或分享卡）：
  ```bash
  echo "如果前两秒静音朋友仍能说出主角动作，就保留这版" | python -B -X utf8 skills/opening-2s/scripts/opening.py --series 代号 note-set 卡号 --text-stdin
  python -B -X utf8 skills/opening-2s/scripts/opening.py --series 代号 note-get 卡号
  ```

## 二、实发后：满 24–25 小时对账与复盘

确认同帖、同一母片、无投放自然流。取数时刻必须是发布后 **满 24 小时到未满 25 小时**（可以更晚入账）。两个时间必须带时区（ISO 8601 示例：`2026-12-17T19:30:00+08:00`）。`--jump` 填抖音后台原生两秒跳出率纯数字（不带 `%`）。

- **重要**：遇到缺字段、投流、换版、错窗或已知历史结果时，CLI **没有**“历史回放/另作观察”子命令——请直接用文字陪用户记录观察，**严禁改时间或强行调用 `settle`**。

```bash
python -B -X utf8 skills/opening-2s/scripts/opening.py --series 代号 settle 卡号 "实发母片.mp4" --post 数字作品号 --published 2026-12-17T19:30:00+08:00 --captured 2026-12-18T19:45:00+08:00 --jump 29.61 --confirm-native-organic
python -B -X utf8 skills/opening-2s/scripts/opening.py --series 代号 status
python -B -X utf8 skills/opening-2s/scripts/opening.py --series 代号 share-card 卡号
```

- 汇报实测值、工具偏高或偏低多少百分点、首猜胜负、`paired_recent5` 对照及当前 Loop 进度（离 5 条均值基线与 5 条校准检验还缺几条）。若误差较大，引导用户在私有笔记中记录真实原因、下一条只改 1 个变量。

## 三、可选多模态模型要求与隐私边界

- **支持的 4 类提供方（默认关闭，需显式 `--semantic --allow-external-api --semantic-provider 提供方`）**：
  1. **豆包 · 火山引擎方舟（零三方依赖）**：`--semantic-provider doubao --semantic-model doubao-seed-2-2-turbo-261215`（或接入点 `ep-...`），读环境变量 `ARK_API_KEY`（或 `DOUBAO_API_KEY`），发送前两秒 6 张定帧 + 客观声画探针（看画面与字幕，`heard_fact` 强制留空不编台词）。
  2. **DeepSeek 多模态（零三方依赖）**：`--semantic-provider deepseek --semantic-model deepseek-flash`，读环境变量 `DEEPSEEK_API_KEY`，发送前两秒 6 张定帧 + 客观声画探针（纯文本型号无法读图）。
  3. **自定义 OpenAI 兼容多模态（零三方依赖）**：`--semantic-provider openai_compat --semantic-model <型号>`。默认 OpenAI 官方地址读 `OPENAI_API_KEY`，自定义须由操作者在本机配置 `SCREENING_COMPAT_URL` 与专用 `SCREENING_COMPAT_KEY`，不要自行决定目的地。
  4. **Google Gemini 原生音视频**：`--semantic-provider gemini --semantic-model gemini-4-hydrogen`（默认；另支持 `gemini-4-neon` 或 `gemini-decision-1`），需 `pip install -U "google-genai>=3.7.0"` 与 `GEMINI_API_KEY`，发送完整前两秒视频+原声+6 帧+探针。加 `--decision-scorer` 可并行调用 `gemini-decision-1` **13 题**打分（`v1beta`，0 输出 token，共 2 次请求，与主榜一致；禁止与 `legacy_hybrid_70_30` 混用；任一路失败直接报错、不静默换票、不自动重试）。**注：`v0.8.6` 已在全部入口暂停联网双标尺外发与混分**（传 `--use-dual-anchors` 或 `--anchors-file` 将直接报错退出且 0 次调用；旧片 3 帧仅作本地人眼对照）。另支持影子双向赛马：`opening.py compare-ab <A.mp4> <B.mp4> --allow-external-api --margin 0.10`（2 次并行请求，不改写账本；交换顺序复核，反向或未舍入平均优势不足阈值即弃权）。
- **默认协议、推理档位与单源参赛值（v0.8.9）**：
  - `--protocol` 默认 **`single_pass`**（1 次请求，非首秒盲看；配合 `--seat-scale-mode direct_prob` 与 `--scalar-mode atomic_shrunk`，5 席原声主票权重 `0%`）。`two_window`（物理分窗盲看，3–4 次请求）保留为研究参数。
  - `--reasoning-effort`（豆包/DeepSeek/兼容，可选 `auto/minimal/low/medium/high`，豆包默认 `low`）与 `--thinking-level`（Gemini，可选 `auto/low/medium/high/xhigh`，拒绝 `minimal`）。
  - 历史误差记忆**默认关闭**（仅显式加 `--allow-history-memory` 才启用，仅取**最近单一已结算服务端版本+配置桶**，不混拼跨版本；因发前无法预知本次服务端实际返回版本；且与 `config_hash` / `calibration_scope_hash` / `request_manifest` / 预览缓存严格隔离，`--no-memory` 绝不复用含记忆预览）。
  - `--audience-preset` 支持 `target_pool`（默认）、`emotion_drama`、`knowledge_ip`、`breakout_wide`、`cold_broad`。
  - **本地零 API 重算切换情景**：`reweight-preview <预览票据> --audience-preset <情景>` 可在不额外调模型的前提下重算情景与同配置偏差修正。
  - **分离数值与自由文本保存**：`lock-preview <票据> --strip-semantic-text` 按逐叶严格白名单保留 AI 计分数值、枚举与版本，清除本地明文账本及**整条重算预览链**中的模型自由文本（含 `role`，显示名由可信预设枚举重建；不含历史备份或磁盘底层残留）；`--drop-semantic` 则改回以本机声画估计作为唯一参赛主预测（`official_forecast`）。
  - **零密钥离线复算**：`python -B -X utf8 skills/opening-2s/scripts/verify_offline.py`。
- **四选一挑风险离线诊断（`rank4.py` / `opening.py rank-4`，仅决定先复查哪条，不写入账本）**：
  ```bash
  python -B -X utf8 skills/opening-2s/scripts/opening.py rank-4 candidates.json --margin 0.5
  ```
- **发后曲线定位与两剪防作弊（独立子工具 `curve.py`，不写入发前账本；原生二跳与曲线推算两列分离）**：
  ```bash
  python -B -X utf8 skills/opening-2s/scripts/curve.py curve "抖音导出留存表.xlsx"
  python -B -X utf8 skills/opening-2s/scripts/curve.py compare "A版.mp4" "B版.mp4"
  ```
- **调用授权**：仅在用户明确要求并确认发送范围、服务商与可能费用后才能加 `--semantic --allow-external-api`。已发出的数据和预览仍保留，若只想封存主估，可在 `lock-preview` 时加 `--drop-semantic` 仅锁本机值。
- 严禁上传原片、后台截图、数据库、密钥或私有笔记到公开仓库或 Issue。
- **可选个人赛道校准台（`personal/`）**：仅当用户明确提供 5–120 条同号连续历史时使用 `python -B -m personal.batch` 或 `room.py --personal --open`（先选 `--track talk|huaguxi|lifestyle|other`，导入时可按需传 `--skip-missing-video` / `--skip-zero-placeholder`，先跑 `--dry-run`；独立 `personal-data/` 目录，不写入通用 `local.sqlite`；详见 `personal/README.md`）。
