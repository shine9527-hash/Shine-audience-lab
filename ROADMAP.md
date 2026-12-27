# Roadmap · 产品演进路线图

> Shine · AI Audience Lab follows strict scope pooling: **Patches (`x.y.z`)** fix bugs, friction, and deployment mismatches; **Minors (`x.Y.0`)** ship 1–2 verifiable capabilities at a time; **Major / Architecture items** live in this backlog until scoped and validated.
>
> **中文速览**：本仓库采用严格的需求分池机制——**Patch（补丁）** 修卡点与链接错位；**Minor（小版本）** 每次只打穿 1–2 个可验收能力；**中长期大架构** 统一沉淀在本路线图排期：
> - **已落地基线（`v2.1.0`）**：**逐秒 X 光曲线直连原片回看**（点曲线检查点提前 `0.5s` 跳播完整本地原片，0 额外付费调用，独立隔离 2s/5s 切片上限）、**开头 PK 轻量发前个人初选与分歧选片工作台**（独立隔离 `pk_prior_store.sqlite`、防倒填、结构化音轨与时间窗口接地校验、单臂诚实核对）、**免费档冷启动诚实展示**（`<5` 条参考不再突出固定 35%）、网页端一键交互式「逐秒 X 光扫描」与快慢双脑 AND 门、`--detach / --stop` 独立常驻启停（含 macOS 无反向 DNS 卡顿修复）、`agent_bridge.py` Agent-Native 本地多模态桥接、`https://shinefun.xyz` 中英双语官网与 10 秒零安装脚本沙盒、0 额外费用 AI 局部改镜指令卡、创作者优先 Top-3 留人雷达与小样本 80% 保形区间。
> - **近期打磨（`v2.1.x`）**：浏览器端零上传 `0–5s` 抽帧裁剪（`FFmpeg.wasm`）、结构化 `ShotEditIR` 改镜接口、本机放映厅 `room.html` 中英双语切换与「静音+遮底字」一键预览开关。
> - **平台与生态演进（`v2.2+`）**：对标创作者高低赞样本盲测差分吸收模块（Hit Absorption 规划中）、浏览器插件 / 平台回流自动采集 `24–25h` 曲线（人工确认落库）、原生 `MCP Verifier-in-the-Loop` 接入上游视频生成平台、全球多平台留存指标适配与跨账号盲测校准。

---

## Shipped Foundation (`v2.0.0`)

- **Interactive Web Second-by-Second Retention X-Ray & Fast+Slow Dual-Brain AND Gate (`POST /personal/mm/jev-xray`, `room.html`, `personal/jev_xray.py`, `agent_bridge.py`)** — 1-click web studio X-Ray scanning (`universal_short` / `narrative_drama` / `long_form`; `5s` fast or `full` clip) with upfront cost preview, zero-key interactive demo, pure-DOM interactive SVG retention curve pinning red drop-off valleys, and deterministic Fast+Slow Dual-Brain AND Gate fusion—all zero pip install.

- **Agent-Native Local Multimodal Bridge (`agent_bridge.py` + `skills/agent-native-loop/SKILL.md`)** — Lets multimodal Coding Agents (Antigravity Gemini, Claude Code, Codex) drive strict `<2.000s / <5.000s` physical slicing, native video+audio 0–2s & 2–5s diagnosis, swapped-order 0–5s PK, deterministic AI Shot-Revision Briefs, and 24–25h CLI settlement with **zero extra REST API keys** under isolated `agent_native_sealed` provenance.
- **0–2s Barrel Shortboard Engine & Anti-Bias 0–5s PK (`v1.8.0`)** — Format-agnostic cold-start risk weighting (no penalty on faceless UI/graphic/animation videos), explicit 0–2s red/yellow shortboard alert banner in `room.html`, and calibrated 0–5s swapped-order PK prompt with score-first JSON ordering.

- **Bilingual (`中 / EN`) Website & 10-Second Zero-Install Browser Script Sandbox** — Live on **[https://shinefun.xyz](https://shinefun.xyz/)** (`?lang=en` / `?lang=zh` direct links, English ~2.8 words/s & Chinese ~5.5 chars/s pacing splits, TikTok/Shorts English presets, HTTPS enforced on GitHub Pages, auto-updated on every `main` push; 0 install, 0 API key, 0 uploads).
- **Strict 4-Surface Creation Timeline** — Unified navigation order across local studio (`room.html`), interactive showcase, 4-step architecture loop, and bilingual READMEs: `脚本试映 → 开头 PK → 单条试映 → 我的观众`.
- **0–5s Pre-Publish Screening & Zero-Cost AI Shot-Revision Brief** — Swapped-order `0–2s` & `0–5s` PK + deterministic 4-part prompt (`MUST KEEP / ONLY CHANGE / DO NOT BREAK / VERIFY`) for LibTV, Kling, Jimeng, Veo, and Sora.
- **Creator-First Factor Radar & Strictly Causal Local Backtest** — Plain-language Top-3 Retention Boosters / Drop-off Risks upfront, Recent-5 Drift Alert, collapsible `🔬 Lab Proof` chronological walk-forward table, and strictly causal 80% conformal uncertainty band (`history_trained_interval_80`) for small-cohort runs.

---

## Near-Term (`v1.7.x` · Friction Removal & Developer Ergonomics)

1. **In-Browser `0–5s` Video Slicer & Frame-Strip Sampler (`FFmpeg.wasm` / WebCodecs)**
   - Let creators drop a local short-video file directly into the static web page to inspect `0–2s` / `2–5s` cuts and frame strips **100% client-side with zero uploads** before installing Python/FFmpeg locally.
2. **Structured `ShotEditIR` Schema (Machine-Readable Revision Output)**
   - Emit a typed JSON `ShotEditIR` object alongside the human-readable `MUST KEEP / ONLY CHANGE / DO NOT BREAK / VERIFY` prompt so downstream video pipelines can consume targeted shot edits programmatically.
3. **Full Bilingual Local Studio UI Toggle (`中文 / English`)**
   - Add an in-app language switch to `room.html` so international TikTok / Reels / Shorts creators can run the full local studio without relying on Chinese UI labels.

---

## Major Architecture (`v2.0` · Closed-Loop Platform & Agent Infrastructure)

1. **Zero-Friction `24–25h` Metric Backfill (Browser Extension & Platform Connectors)**
   - Eliminate manual screenshot transcription by capturing `24–25h` 2s swipe-away, 3s hold, and 5s completion curves from creator dashboards (Douyin, TikTok, YouTube Shorts, Instagram Reels) with explicit human confirmation before writing to local SQLite.
2. **MCP Verifier-in-the-Loop (`Model Context Protocol`)**
   - Expose Shine's script dual-lens check, `0–5s` swapped-order PK, and `ShotEditIR` shot-revision generator as native MCP tools so AI video agents and generation platforms (**LibTV, Kling, Jimeng**, etc.) can automatically screen → patch → re-verify openings inside the creation timeline.
3. **Global Multi-Platform Metric Adapters & Opt-In Vertical Prior Pools**
   - Normalize platform-native retention metrics (Douyin `2s swipe-away`, YouTube Shorts `Viewed vs. Swiped Away`, TikTok `2s/3s hold rate`) and explore opt-in, anonymized vertical priors to reduce cold-start variance on new accounts without contaminating account-specific `24–25h` ledgers.
4. **Cross-Account Out-of-Sample Calibration Benchmarks**
   - Require multi-account, unseen chronological validation before promoting any specialized track scorer (such as local-shop multi-window research models) into the default production path.

---

## How Proposals Enter the Roadmap

- **Bug / link / UX friction reports** → Open a GitHub Issue or email `ts2011nirvana@gmail.com` (routed to immediate Patch fixes with 0-memory user-perspective verification).
- **Co-creation & vertical benchmark partners** → See [Join the Co-Creation](README.md#join) / [开源共创计划](README.zh-CN.md#join).
