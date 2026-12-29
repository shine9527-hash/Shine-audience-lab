# Roadmap · 产品演进路线图

> Shine · AI Audience Lab follows strict scope pooling: **Patches (`x.y.z`)** fix bugs, friction, and deployment mismatches; **Minors (`x.Y.0`)** ship 1–2 verifiable capabilities at a time; **Major / Architecture items** live in this backlog until scoped and validated.
>
> **中文速览**：本仓库采用严格的需求分池机制——**Patch（补丁）** 修卡点与链接错位；**Minor（小版本）** 每次只打穿 1–2 个可验收能力；**中长期大架构** 统一沉淀在本路线图排期：
> - **已落地基线（`v2.2.0`）**：**免 API Key 百席放映厅真值回放沙盘**（无剧透盲看态 + `0.1s` 精同步 + 实发抖音后台留存对账、采集窗口与原发前误判公开透明）、**纯标准库本地优先 `MCP Server` + `SKILL.md` + 只读 `channel-audience-context.md`**（一行接入 Claude Code / Cursor / Codex / Antigravity，路径白名单 + `$0` 默认安全闸 + 跨源统一内容标识 `opening_content_id_v1` 去重）、**逐秒 X 光曲线直连原片回看**（`v2.1.0`）、**开头 PK 轻量发前个人初选与分歧选片工作台**、**免费档冷启动诚实展示**、网页端一键交互式「逐秒 X 光扫描」与快慢双脑 AND 门、`--detach / --stop` 独立常驻启停、`agent_bridge.py` Agent-Native 本地多模态桥接、`https://shinefun.xyz` 中英双语官网与 10 秒零安装脚本沙盒、0 额外费用 AI 局部改镜指令卡、创作者优先 Top-3 留人雷达与小样本 80% 保形区间。
> - **近期打磨（`v2.3.x`）**：浏览器端零上传 `0–5s` 抽帧裁剪（`FFmpeg.wasm`）、结构化 `ShotEditIR` 改镜接口、本机放映厅 `room.html` 完整中英双语切换与「静音+遮底字」一键预览开关。
> - **中长期协议与研究演进（`v2.4+ / v3.0`）**：**多模态「观看理由 × 情绪互动」双轨诊断**（须经全新未见实盘双盲前瞻验证通过后方晋升）、对标创作者高低表现盲测差分吸收模块、浏览器插件 / 平台回流自动采集 `24–25h` 曲线（人工确认落库）、全球多平台留存指标适配（Douyin / TikTok / YouTube Shorts / Reels）与面向团队/MCN/广告创意工作室的发前多镜头质检工作流。

---

## Shipped Foundation (`v2.2.0`)

- **Zero-Key 100-Seat Truth Replay Sandbox (`docs/pages_index.html` on `shinefun.xyz`)** — Spoiler-free blind-first 100-seat theater scrubbing `0–5s` at `0.1s` precision with 4 grounded zero-memory viewer logs, revealing real published retention curves with explicit collection windows, interpolation markers, and our own pre-publish miss audit.
- **Zero-Dependency Local-First MCP Server (`mcp_server.py` + `skills/shine-mcp/SKILL.md`)** — Pure Python 3.11+ stdlib JSON-RPC 2.0 over stdio exposing `eval_opening_2s`, `xray_full_video`, `compare_ab`, `query_account_ledger`, `export_channel_context`, and read-only `shine://channel-audience-context.md` with strict path allowlisting, NTFS junction/symlink isolation, raw-float checkpoint bounds, and `$0`-default outbound confirmation gates.
- **Click-to-Seek Full-Length X-Ray Review & Pre-AI Human Prior PK Studio (`v2.1.0`)** — Click any X-Ray checkpoint to seek `-0.5s` into local full footage (`0` extra API calls), lock voluntary pre-AI human priors in isolated SQLite, and inspect audio/window-grounded disagreements.
- **Interactive Web Second-by-Second Retention X-Ray & Fast+Slow Dual-Brain AND Gate (`v2.0.0`)** — 1-click web studio X-Ray scanning (`universal_short` / `narrative_drama` / `long_form`; `5s` fast or `full` clip) with upfront cost preview, zero-key interactive demo, pure-DOM interactive SVG retention curve pinning red drop-off valleys, and deterministic Fast+Slow Dual-Brain AND Gate fusion—all zero pip install.

- **Agent-Native Local Multimodal Bridge (`agent_bridge.py` + `skills/agent-native-loop/SKILL.md`)** — Lets multimodal Coding Agents (Antigravity Gemini, Claude Code, Codex) drive strict `<2.000s / <5.000s` physical slicing, native video+audio 0–2s & 2–5s diagnosis, swapped-order 0–5s PK, deterministic AI Shot-Revision Briefs, and 24–25h CLI settlement with **zero extra REST API keys** under isolated `agent_native_sealed` provenance.
- **0–2s Barrel Shortboard Engine & Anti-Bias 0–5s PK (`v1.8.0`)** — Format-agnostic cold-start risk weighting (no penalty on faceless UI/graphic/animation videos), explicit 0–2s red/yellow shortboard alert banner in `room.html`, and calibrated 0–5s swapped-order PK prompt with score-first JSON ordering.

- **Bilingual (`中 / EN`) Website & 10-Second Zero-Install Browser Script Sandbox** — Live on **[https://shinefun.xyz](https://shinefun.xyz/)** (`?lang=en` / `?lang=zh` direct links, English ~2.8 words/s & Chinese ~5.5 chars/s pacing splits, TikTok/Shorts English presets, HTTPS enforced on GitHub Pages, auto-updated on every `main` push; 0 install, 0 API key, 0 uploads).
- **Strict 4-Surface Creation Timeline** — Unified navigation order across local studio (`room.html`), interactive showcase, 4-step architecture loop, and bilingual READMEs: `脚本试映 → 开头 PK → 单条试映 → 我的观众`.
- **0–5s Pre-Publish Screening & Zero-Cost AI Shot-Revision Brief** — Swapped-order `0–2s` & `0–5s` PK + deterministic 4-part prompt (`MUST KEEP / ONLY CHANGE / DO NOT BREAK / VERIFY`) for LibTV, Kling, Jimeng, Veo, and Sora.
- **Creator-First Factor Radar & Strictly Causal Local Backtest** — Plain-language Top-3 Retention Boosters / Drop-off Risks upfront, Recent-5 Drift Alert, collapsible `🔬 Lab Proof` chronological walk-forward table, and strictly causal 80% conformal uncertainty band (`history_trained_interval_80`) for small-cohort runs.

---

## Near-Term (`v2.3.x` · Friction Removal & Developer Ergonomics)

1. **In-Browser `0–5s` Video Slicer & Frame-Strip Sampler (`FFmpeg.wasm` / WebCodecs)**
   - Let creators drop a local short-video file directly into the static web page to inspect `0–2s` / `2–5s` cuts and frame strips **100% client-side with zero uploads** before installing Python/FFmpeg locally.
2. **Structured `ShotEditIR` Schema (Machine-Readable Revision Output)**
   - Emit a typed JSON `ShotEditIR` object alongside the human-readable `MUST KEEP / ONLY CHANGE / DO NOT BREAK / VERIFY` prompt so downstream video pipelines can consume targeted shot edits programmatically.
3. **Full Bilingual Local Studio UI Toggle (`中文 / English`)**
   - Add an in-app language switch to `room.html` so international TikTok / Reels / Shorts creators can run the full local studio without relying on Chinese UI labels.

---

## Next-Gen Architecture (`v2.4+ / v3.0` · Multimodal Dual-Track & Ecosystem Scale)

1. **Multimodal Watch-Reason × Emotional-Engagement Dual-Track Diagnostic (Prospective Validation Required)**
   - Extend local retention diagnostics to separate "why viewers keep watching" from "why viewers like, save, or share," promoted into default workflows only after unseen prospective validation beats simple baselines.
2. **Zero-Friction `24–25h` Metric Backfill (Browser Extension & Platform Connectors)**
   - Eliminate manual screenshot transcription by capturing `24–25h` 2s swipe-away, 3s hold, and 5s completion curves from creator dashboards (Douyin, TikTok, YouTube Shorts, Instagram Reels) with explicit human confirmation before writing to local SQLite.
3. **Platform & Team Pre-Flight Creative QA Workflows (Vision · Built on Shipped MCP Protocol)**
   - Expand the shipped local `mcp_server.py` protocol into reusable `ShotEditIR` pipelines and multi-cut team/studio pre-flight workflows for upstream video creation tools.
4. **Global Multi-Platform Metric Adapters & Out-of-Sample Calibration Benchmarks**
   - Normalize platform-native retention metrics (Douyin `2s swipe-away`, YouTube Shorts `Viewed vs. Swiped Away`, TikTok `2s/3s hold rate`) and require multi-account, unseen chronological validation before promoting any specialized track scorer into the default path.

---

## How Proposals Enter the Roadmap

- **Bug / link / UX friction reports** → Open a GitHub Issue or email `ts2011nirvana@gmail.com` (routed to immediate Patch fixes with 0-memory user-perspective verification).
- **Co-creation & vertical benchmark partners** → See [Join the Co-Creation](README.md#join) / [开源共创计划](README.zh-CN.md#join).
