<div align="center">

[简体中文](README.md) · [English](README.en.md)

# Shine · Audience Lab

### The Audience Verification & Simulation Layer for the AI Video Era

**Generative video models drastically lowered supply cost. The first few seconds of human attention are now the real bottleneck.**<br>
**Stress-test every opening against physically cut, spoiler-free audience simulation, patch only the drop-off second, and calibrate locally with real 24-hour retention.**

<p>
  <a href="https://github.com/shine9527-hash/Shine-audience-lab/releases/latest"><img src="https://img.shields.io/badge/release-v2.2.0-6366f1?style=flat-square" alt="v2.2.0" /></a>
  <a href="#quick-start"><img src="https://img.shields.io/badge/Python%203.11%2B-Zero%20pip%20install-2ea44f?style=flat-square" alt="Zero pip install" /></a>
  <a href="https://github.com/shine9527-hash/Shine-audience-lab/actions/workflows/tests.yml"><img src="https://github.com/shine9527-hash/Shine-audience-lab/actions/workflows/tests.yml/badge.svg" alt="CI: local checks" /></a>
  <a href="https://shinefun.xyz/?lang=en#theater-sandbox"><img src="https://img.shields.io/badge/100--Seat%20Truth%20Replay-shinefun.xyz%20(EN%2FZH)-0A66C2?style=flat-square" alt="100-Seat Truth Replay" /></a>
  <a href="skills/shine-mcp/SKILL.md"><img src="https://img.shields.io/badge/MCP%20Server-Claude%20%7C%20Cursor%20%7C%20Codex-f0c475?style=flat-square" alt="Local MCP Server" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-eab308?style=flat-square" alt="License: MIT" /></a>
  <a href="https://www.tensorblock.co/mcp/servers/github-shine9527-hash-shine-audience-lab-2fc19ade"><img src="https://mcp-index.tensorblock.co/v1/servers/github-shine9527-hash-shine-audience-lab-2fc19ade/badge.svg" alt="Indexed on TensorBlock MCP Index" /></a>
  <a href="https://glama.ai/mcp/servers/shine9527-hash/Shine-audience-lab"><img src="https://glama.ai/mcp/servers/shine9527-hash/Shine-audience-lab/badges/score.svg" alt="Shine Audience Lab MCP server on Glama" /></a>
</p>

<p>
  <a href="https://shinefun.xyz/?lang=en#theater-sandbox"><strong>▶ Try the Zero-Key 100-Seat Replay (shinefun.xyz)</strong></a> ·
  <a href="#local-mcp"><strong>🔌 1-Line MCP for Claude / Codex / Cursor</strong></a> ·
  <a href="#quick-start"><strong>⚡ 60s Local Launch</strong></a>
</p>

<a href="https://shinefun.xyz/?lang=en#theater-sandbox">
  <img src="./examples/v22-theater-blind-en.png" alt="Shine Audience Lab v2.2.0 Spoiler-Free Blind Mode: all 96 schematic seats and real retention totals stay masked before reveal" width="900" />
</a>
<p><em>Live screenshot · <a href="https://shinefun.xyz/?lang=en#theater-sandbox">shinefun.xyz Spoiler-Free Blind Mode</a>: 0 install · 0 API key · all 96 schematic seats and real retention totals remain masked before reveal (only 4 independent zero-memory viewer logs are active). Scrub 0–5s at 0.1s precision to form your own call first, then reveal the published retention curves.</em></p>

</div>

---

## Why Now: The Missing Half of AI Video

Over the past two years, most AI video R&D focused on **supply** (Sora, Kling, Jimeng, Veo), driving down production cost while making early-second attention competition far tougher.

| Paradigm | What It Actually Observes | Why It Breaks / Why Shine Works |
| :--- | :--- | :--- |
| **Text-only "viral scorers"** | Reads transcript only — **0 video frames, 0 seconds of audio** | Completely blind to a dead visual frame at `0.2s`, weak pacing, or audio mismatch; routinely over-scores well-written scripts that collapse on screen. |
| **Naked VLM watching the full clip** | Watches straight through to the ending before scoring | **Peeks at the payoff and rationalizes weak openings.** Across 44 historical opening pairs selected post-hoc by ground-truth gap from 13 same-team clips, default naked `gemini-4-hydrogen` scored `21/44` (near random chance). |
| **Shine Audience Lab (Verification Layer + Data Flywheel)** | **Physically cut `<2.0s / <5.0s` spoiler-free screening + local click-to-seek X-Ray + 24–25h real-data loop** | Cuts footage physically before evaluation, outputs surgical `MUST KEEP / ONLY CHANGE` revision prompts, and calibrates locally in SQLite against real 24–25h outcomes. Same 44-pair historical benchmark: `21/44 → 31/44`; calibrated scorer `35/44 → 39/44` (public summary tables & offline fixtures verifiable via `verify_offline.py`; not a cross-account generalization guarantee). |

---

## The 3-Layer Stack: From 10-Second Trial to Agent & Platform Infrastructure

Shine is architected as a local-first, three-layer stack (Layers 1–3 core capabilities ship today in this MIT repo; deep upstream platform embedding is a future partner integration track):

| Layer | Surface | Role & Privacy Boundary |
| :--- | :--- | :--- |
| **Layer 1 · Zero-Friction Public Entry (Live)** | **[shinefun.xyz](https://shinefun.xyz/?lang=en#theater-sandbox)** (100-Seat Truth Replay + 10s Bilingual Script Sandbox) | 0 install, 0 API key, 0 uploads — lets anyone experience spoiler-free 0–5s screening and test an opening script in 10 seconds. |
| **Layer 2 · Local-First Creator Studio (Shipped)** | `room.py` + `room.html` + local `shine-local.sqlite` (`0` pip installs) | Complete 4-step loop (`Script Screening → Opening PK → Click-to-Seek X-Ray & Revision Brief → 24–25h Causal Backtest & Top-3 Factor Radar`). **Local-first by default** (full footage and ledgers stay in local SQLite); optional cloud AI checks only send trimmed 2–5s slices or frame strips to your chosen provider after explicit per-request confirmation. |
| **Layer 3 · Agent Protocol (Shipped) & Platform Embed (Vision)** | **`mcp_server.py`** (JSON-RPC 2.0 stdio) + [`skills/shine-mcp/SKILL.md`](skills/shine-mcp/SKILL.md) + `agent_bridge.py` | 1-line registration for **Claude Code, Codex, Cursor, and Antigravity**, exposing 5 guarded tools plus read-only `channel-audience-context.md` so AI video agents self-audit before burning render credits (see [Platform Integration Vision](#from-solo-studio-to-platform-integration)). |

<a id="local-mcp"></a>

### 🔌 1-Line MCP Registration for Claude Code / Codex / Cursor

```bash
# Claude Code direct registration (use python on Windows):
claude mcp add shine-audience-lab -- python3 -B -X utf8 /abs/path/to/Shine-audience-lab/mcp_server.py --allowed-root /abs/path/to/your/videos

# Codex direct registration:
codex mcp add shine-audience-lab -- python3 -B -X utf8 /abs/path/to/Shine-audience-lab/mcp_server.py --allowed-root /abs/path/to/your/videos

# Cursor / Antigravity ready-to-paste JSON snippet:
python3 -B -X utf8 mcp_server.py --print-config --allowed-root /abs/path/to/your/videos
```

Paste this `mcpServers` config for Cursor / Claude Desktop / MCP clients (also helps ModelScope MCP auto-parse). Windows users should replace `python3` with `python`.

```json
{
  "mcpServers": {
    "shine-audience-lab": {
      "command": "python3",
      "args": [
        "/ABSOLUTE/PATH/TO/Shine-audience-lab/mcp_server.py",
        "--allowed-root",
        "/ABSOLUTE/PATH/TO/YOUR/VIDEOS"
      ]
    }
  }
}
```

Or install the Agent Skill via skills.sh:

```bash
npx skills add shine9527-hash/Shine-audience-lab
```

- **Five guarded tools + read-only resource:** `eval_opening_2s`, `xray_full_video` (with exact pre-rounding raw-float bounds), `compare_ab`, `query_account_ledger` (cross-source deduplicated via `opening_content_id_v1`), and `export_channel_context` (`shine://channel-audience-context.md`).
- **Hard local safety boundaries:** `--allowed-root` path allowlist (including OS symlink / NTFS junction escape rejection), `$0`-default outbound gate (`allow_external_api=true` + `confirm_outbound=true` required for live calls), and zero contamination of official `24–25h` ledgers. See [skills/shine-mcp/SKILL.md](skills/shine-mcp/SKILL.md).

---

### Empirical Proof Summary & Radical Transparency (Verifiable Offline)

> **Zero black-box hype:** We publish our own real **pre-publish miss** (`EP04`) alongside real retention curves and post-hoc calibration directly inside the [100-Seat Truth Replay Sandbox](https://shinefun.xyz/?lang=en#theater-sandbox).

| Dimension | Published / Reproducible Result (No Viral Guarantee) | Scope & Verification |
| :--- | :--- | :--- |
| **44 Historical Same-Team 2s Pairs** | Default `gemini-4-hydrogen`: Bare `21/44` → Framework `31/44`; Calibrated `gemini-decision-1`: Bare `35/44` → Framework `39/44` | Selected post-hoc by ground-truth gap from 13 same-team clips (historical benchmark, not cross-account generalization; summary tables & offline fixtures verified via `verify_offline.py`) |
| **2 Real Published Channel Pairs** | Tech Talk `EP01 (mature 268k · 2s ret 66.48%)` vs `EP04 (T+5h11m 1,306 · 2s ret 43.55%)`; Micro-Drama `1.26M+ (2s ret 75.72%)` vs `20k (2s ret 60.10%)` | [100-Seat Truth Replay](https://shinefun.xyz/?lang=en#theater-sandbox) (spoiler-free blind mode first; discloses windows, interpolation & pre-publish miss) |
| **Local-First Safety & Automated Tests** | Pure Python 3.11+ stdlib (`0` pip packages); MCP allowlist, `$0`-default gate, and 35 protocol/security/sandbox regression tests | Verified offline via `verify_offline.py` (checks public tables & fixtures, does not rerun private clips) + `unittest discover -s tests` |

<details>
<summary>Preview: Revealed 100-Seat Truth Reconciliation Screenshot (spoilers — try Blind Mode above first)</summary>

<p align="center">
  <a href="https://shinefun.xyz/?lang=en#theater-sandbox">
    <img src="./examples/v22-theater-sandbox-en.png" alt="Shine Audience Lab v2.2.0 Revealed Truth Reconciliation: Douyin retention curves, collection windows, and pre-publish miss" width="880" />
  </a>
</p>

</details>

[Visual showcase](#4-module-live-visual-showcase) · [4-step loop](#how-the-4-step-loop-works) · [Quick start](#quick-start) · [Capabilities](#capability-overview) · [Platform integration](#from-solo-studio-to-platform-integration) · [Privacy & cost](#privacy--cost) · [Roadmap](ROADMAP.md) · [Changelog](CHANGELOG.md)

---

## 4-Module Live Visual Showcase

<p align="center">
  <a href="https://shinefun.xyz/?lang=en#theater-sandbox">
    <img src="./examples/v20-demo-loop.gif" alt="Shine Audience Lab v2.2.0 Walkthrough: 10s Hook Sandbox, Second-by-Second Retention X-Ray, and 1-Click AI Shot-Revision Brief" width="880" />
  </a>
</p>
<p align="center"><em>17-second walkthrough: 10s browser sandbox for opening scripts → local second-by-second X-Ray pinning the 8.0s drop cliff → Opening PK → 1-click AI shot-revision brief.</em></p>

> **UI language & layout note:** Run `http://127.0.0.1:8800/?lang=en` for the English Second-by-Second X-Ray Studio view (other local tabs are currently in Simplified Chinese, with concise English annotations below). **No clips yet?** Try the zero-install **[10-second live script sandbox at shinefun.xyz](https://shinefun.xyz/?lang=en#live-sandbox)** right away. That sandbox checks `0–5s` opening scripts only. After local launch, click **Try Free X-Ray Demo** (`免费看逐秒 X 光示例 →`) on the home screen to inspect a full-clip second-by-second curve with zero API keys.

<a id="revision-card-1-3s"></a>

### Shot-revision card example: change only the 1.3s beat

This is the **1.3s shot-revision card** from [`examples/v15-single-revision.png`](./examples/v15-single-revision.png). It comes from Single-Clip Preview on the sample **雨幕红衣情绪微剧场** (`00:00 – 00:02.0`). The on-screen “only change this” line is: cut the 1.3s static medium shot to a close-up of her looking up toward off-camera, so the second half-second does not freeze.

<p align="center">
  <a href="./examples/v15-single-revision.png">
    <img src="./examples/v15-single-revision.png" alt="1.3s shot-revision card example for the rain-and-red-coat sample: change only the 1.3s close-up reaction" width="880" />
  </a>
</p>

The same card keeps the rain-night composition and restrained rain audio, changes the 1.3s close-up plus a 2.5s payoff beat, forbids redrawing the approved look, and asks you to re-test original vs revision in Opening PK (`0–5s`). The screenshot also shows historical-model reference figures for that sample (`16.8%` predicted 2s swipe-away, `31.1%` mean over 28 clips, `80%` band `7.3% – 26.2%`). Those figures belong to this example screen and stay independent of the official 24h ticket; they are not current web-app accuracy.

<a id="xray-drop-8-0s"></a>

### Retention X-Ray drop-off example: 8.0s

Keep these two examples separate. The **1.3s card** revises the rain-and-red-coat opening. The **8.0s X-Ray** is a different free interactive demo: the `0–5s` hook can pass, then a mid-clip static score screen drops stay-intent at `8.0s`.

<p align="center">
  <a href="./examples/v20-jev-xray-studio-en.png">
    <img src="./examples/v20-jev-xray-studio-en.png" alt="8.0s retention X-Ray drop-off example: mid-clip static screen causes an 8.0s drop cliff" width="880" />
  </a>
</p>

[`examples/v20-jev-xray-studio-en.png`](./examples/v20-jev-xray-studio-en.png) is the local Single-Clip free demo. The 10-second browser sandbox does not run this full-video scan. The screenshot title is “Sample · Mid-Clip Static Screen Causes 8.0s Drop-Off Cliff”: `2.0s` hook intent `70.4 / 100`, clip average `64.4 / 100`, weakest second `8.0s (39.3)`. Stay-intent (`0–100`) is a relative signal, not a guaranteed platform %. Full-video second-by-second X-Ray runs locally at `http://127.0.0.1:8800/?lang=en`.

| 1. Script Screening (Dual-Lens + 5Q Guard) | 2. Opening PK (`0–2s` & `0–5s` Swapped A/B) |
| :---: | :---: |
| [![Script Screening Dual-Lens and 5-Question Guard](./examples/v15-script-dual-lens.png)](./examples/v15-script-dual-lens.png) | [![Opening PK 0-2s and 0-5s Swapped A/B](./examples/v15-opening-pk.png)](./examples/v15-opening-pk.png) |
| Scores drafts before filming from two lenses — **Target Audience** (pain-point pull) vs. **General Passerby** (ad-alarm) — plus a **5-Question Anti-Self-Indulgence Hook Check**. | Free side-by-side **First 2s / First 5s** playback + optional swapped-order PK (`A→B` & `B→A`). **New in v2.1:** voluntary pre-AI human prior lock (`A / B / Drop Both / Unsure / Skip`, isolated from AI payloads and 24–25h ledgers) + actionable disagreement view, strict audio/window grounding, and honest single-arm settlement. |

| 3. Single-Clip: Click-to-Seek X-Ray + Dual-Brain + Revision Brief (`v2.1`) | 4. My Audience: Creator-First Radar + Drift Alert + Lab Proof |
| :---: | :---: |
| [![Single-Clip Interactive Second-by-Second Jev X-Ray Curve and Dual-Brain Gate (EN)](./examples/v20-jev-xray-studio-en.png)](./examples/v20-jev-xray-studio-en.png) | [![My Audience Causal Walk-Forward Backtest and Retention Factor Radar](./examples/v15-causal-backtest.png)](./examples/v15-causal-backtest.png) |
| **New in v2.1:** Click, tap, or press Enter on any **Second-by-Second Retention X-Ray** checkpoint to seek directly into your full-length local clip (`-0.5s` pre-roll, **0 extra API calls**, isolated from `2s/5s` replay caps) and inspect the exact frame yourself—plus honest free-tier cold-start display (`<5` refs never pretend `35%` is a content estimate), Fast+Slow **Dual-Brain AND Gate**, and 0-extra-API **AI Shot-Revision Briefs** ([view brief screen](./examples/v15-single-revision.png)) for **LibTV, Kling, Jimeng, Veo, and Sora**. | Top-3 Retention Boosters & Drop-off Risks with plain-language impact notes upfront, Recent-5 Drift Alert, and the 4-method chronological walk-forward ablation table (`MAE / ±5pp / Pairwise`) tucked inside a collapsible **`🔬 Lab Proof`** drawer (with strict audio-dim guard on vision-only cohorts). |

---

## How the 4-Step Loop Works

<p align="center">
  <img src="./examples/v20-four-step-loop-en.png" alt="4-Step Audience Understanding Loop: 1. Script Dual-Lens & 5Q Guard -> 2. 0-5s Opening PK & Diagnosis -> 3. Second-by-Second X-Ray & Shot Brief (re-test revised clip at Step 2) -> 4. 24-25h Real-World Loop (calibrated baseline + Top-3 factors back to Step 1)" width="880" />
</p>

1. **Screen scripts before shooting** — Catch ad-alarm and weak hooks from both Target Audience and General Passerby perspectives before spending production credits.
2. **Test `0–5s` cuts before publishing** — Compare candidate hooks with order-swapped Opening PK or run Single-Clip Preview (`0–2s` + optional `2–5s` continuity) with 4+1 dual-motive viewer feedback.
3. **Pinpoint the exact drop-off second & revise surgically** — Click once in Single-Clip Preview to plot an interactive **Second-by-Second Retention X-Ray** fused with the **Dual-Brain Gate**, then export a zero-extra-API **AI Shot-Revision Brief** (`MUST KEEP / ONLY CHANGE / DO NOT BREAK / VERIFY`) for LibTV, Kling, Jimeng, Veo, or Sora and re-test at Step 2.
4. **Calibrate against real `24–25h` outcomes** — Log actual 2s swipe-away rate (and optional 5s completion %) in the strict `[24.0, 25.0]` hour window, then run the local zero-cost Causal Backtest & Top-3 Factor Radar to feed account-specific evidence into the next script.

---

## Quick Start

### Option 0: Zero-Key 100-Seat Truth Replay & 10-Second Script Sandbox (Browser Only)

Open the **[Zero-Key 100-Seat Truth Replay at shinefun.xyz](https://shinefun.xyz/?lang=en#theater-sandbox)** in spoiler-free blind mode (all 96 schematic seats and real retention totals stay masked until reveal; only 4 grounded blind-watch logs are active while scrubbing `0–5s`), then reveal real Douyin retention curves with explicit collection windows and our real pre-publish miss audit, or jump straight to the **[10-second script sandbox](https://shinefun.xyz/?lang=en#live-sandbox)** (`ZH / EN`) — **0 install, 0 API key, 0 uploads**. Full-video second-by-second X-Ray runs locally.

### Option 1: 3-Line Local Studio Launch (macOS / Linux / Windows)

Requires **Python 3.11+**, **FFmpeg**, and **FFprobe**. Pure Python stdlib — **zero `pip install`** required for the default local app (optional Gemini SDK: `google-genai>=3.7.0`).

```bash
git clone https://github.com/shine9527-hash/Shine-audience-lab.git
cd Shine-audience-lab
python3 -B -X utf8 room.py --port 8800 --db shine-local.sqlite
```

Then open **[http://127.0.0.1:8800/](http://127.0.0.1:8800/)** (loopback only — do not expose to the public internet).
- **Windows ZIP shortcut:** Extract the [latest release ZIP](https://github.com/shine9527-hash/Shine-audience-lab/releases/latest) and double-click **`start-windows.cmd`** (or `启动新版.cmd`; keep the terminal window open). Opening `room.html` directly only loads the legacy offline demo.
- **Full setup & key notes:** [AI_SETUP.md](AI_SETUP.md)
- **Local MCP Server (`v2.2.0` · 1-Line Integration for Claude Code / Cursor / Codex):** Run `python3 -B -X utf8 mcp_server.py --print-config --allowed-root /path/to/videos` (see [skills/shine-mcp/SKILL.md](skills/shine-mcp/SKILL.md)) to expose path-allowlisted, `$0`-default `eval_opening_2s`, `xray_full_video`, `compare_ab`, `query_account_ledger`, `export_channel_context`, and read-only `channel-audience-context.md` with zero `pip install` (optional `google-genai` SDK only for certain live Gemini calls).
- **Zero-API-Key Agent-Native Mode & Fast+Slow Dual-Brain X-Ray (`v1.8.0–v1.9.0`):** Running a multimodal Coding Agent (Antigravity Gemini, Claude Code, Codex)? Use `agent_bridge.py` + [skills/agent-native-loop/SKILL.md](skills/agent-native-loop/SKILL.md) to combine **Slow Brain** (0-extra-API-key native video+audio diagnosis, swapped PK, shot-revision briefs, and `agent_native_sealed` 24h loop) with optional **Fast Brain** (`xray-jev`: pure-stdlib `gemini-decision-1` causal retention X-Ray + `dual-brain` AND gate to catch both visual-drag collapses and early-pitch traps).

<details>
<summary>Option 2: One-prompt setup for a local AI coding or desktop agent</summary>

> ⚠️ Requires a local agent with file & terminal access (e.g., **Claude Code, Cursor, Codex, Doubao Desktop, WorkBuddy**). Browser-only chatbots cannot run local commands.

```text
Please install and launch Shine-audience-lab (https://github.com/shine9527-hash/Shine-audience-lab) locally on my machine (if already unpacked in this folder, start it right here).
1. Read AI_SETUP.md first and verify Python 3.11+, ffmpeg, and ffprobe. If anything is missing, tell me how to install it. Do not upload my videos or read/ask for my API keys.
2. Start room.py in detached background mode strictly on loopback 127.0.0.1 port 8800 (`python3 -B -X utf8 room.py --port 8800 --db shine-local.sqlite --detach`, or `python` on Windows) so the local server stays alive after our chat turn finishes. Verify the page loads, send me the local URL, and tell me I can restart anytime via `启动新版.cmd` or stop via `停止服务.cmd` / `--stop`. Do not call paid models automatically.
3. Once running, briefly explain how to walk through the 4 tabs in plain English:
   - Script Screening (脚本试映): 0–2s + 2–5s segmented checks, 5-Question Hook Check, and dual-lens Target Audience vs. General Passerby A/B PK;
   - Opening PK (开头 PK): free First-2s / First-5s playback + optional swapped-order 2s PK (Gemini) or 0–5s dual-window PK (Doubao or Gemini);
   - Single-Clip Preview (单条试映): try the free interactive Second-by-Second X-Ray demo first, run 1-click web Jev X-Ray + Dual-Brain gate, <2.0s diagnosis, optional 2–5s continuity check, opt-in history-trained content scoring, and 1-click AI Shot-Revision Brief;
   - My Audience (我的观众): import 5+ past clips with 2s swipe-away rates (optional 5s completion %), run the zero-cost Causal Backtest + Drift Alert + Top-3 Factor Radar, and log 24–25h post-publish outcomes.
```

</details>

---

## Capability Overview

| Module | Local Free Path (0 API Calls) | Optional Direct-API Path (Per-Request Confirmation) | Honesty Guardrail |
| :--- | :--- | :--- | :--- |
| **1. Script Screening** (`脚本试映`) | **[10-second bilingual browser sandbox (`shinefun.xyz`)](https://shinefun.xyz/?lang=en#live-sandbox)** (0 install, 0 API key, 0 uploads; EN + 中文) + local 4-check scan (`0–2s` + `2–5s` pacing + red/yellow/blue compliance + 1-click dual-lens prompt). | 1 solo call or up to 2 swapped-order PK calls: 4-dim 0–10 score, 5-Question Hook Check, Target vs. Passerby split guidance, and shootable rewrite. | Pre-shoot advisor only; no viral probability; never writes to the 24h video ledger. |
| **2. Opening PK** (`开头 PK`) | Side-by-side **First 2s / First 5s** playback with stop-scroll & continuation zones. | Max 2 swapped calls (`A→B`, `B→A`): 2s official audio-video PK (Gemini) or 0–5s dual-window PK (Doubao 10-frame or Gemini native video). | Conflicting or tiny-margin pairs abstain; 5s report stays off the 2s ledger. |
| **3. Single-Clip · Jev X-Ray & Revision Brief** (`单条试映`) | Local level reference + **free interactive Jev X-Ray demo** + deterministic **AI Shot-Revision Brief** (`MUST KEEP / ONLY CHANGE / DO NOT BREAK / VERIFY`) for LibTV / Kling / Jimeng / Veo / Sora. | 1-click web **Second-by-Second Jev X-Ray** (`~$0.0008` for 0–5s / `~$0.0019` full clip, fused with **Dual-Brain AND Gate**) + max 1 `<2.0s` call (Doubao 6-frame or Gemini native audio+video) + optional `2–5s` continuity check; opt-in `history_trained` mode adds a **causal 80% reference band**. | Jev X-Ray plots relative causal stay-intent signals (not guaranteed platform %); neither X-Ray nor opt-in `history_trained` runs ever contaminate official `24–25h` ledgers. |
| **4. My Audience & Factor Radar** (`我的观众`) | Import 5+ past clips, "holds vs. loses" frame audit, `2s→5s` survival tracking, **Top-3 Factor Radar** with plain-language impact notes, **Recent-5 Drift Alert**, collapsible **`🔬 Lab Proof`** causal walk-forward table, and zero-key copy prompt. | Max 1 per-clip import call (batch cap 12) or 1 confirmed AI synthesis over redacted text excerpts. | Factor weights are labeled as correlational hypotheses, not causal proof; vision-only cohorts strip audio dimensions; logs after 25h go to late archive only. |

Full boundary table: [CAPABILITY_MATRIX.md](CAPABILITY_MATRIX.md) · Method notes: [docs/method.md](docs/method.md)

---

## From Solo Studio to Platform Integration

The core loop in this repo is pure Python stdlib and decoupled from the local web UI, making it straightforward to embed upstream inside AI video creation platforms (**LibTV, Kling, Jimeng**, and similar studios):

- **Eliminate local friction:** Native platform integration removes Python/FFmpeg setup and manual 24h metric entry for everyday creators.
- **Stop blind credit burn:** Running `0–5s` swapped-order PK and deterministic `MUST KEEP / ONLY CHANGE / DO NOT BREAK / VERIFY` shot-revision prompts right inside the generation timeline lets users patch drop-off flaws without re-rolling working scenes.
- **Close the retention flywheel:** Connecting platform-side publish analytics directly into chronological causal backtesting turns isolated generations into a self-calibrating account loop.
- **Build a durable retention moat:** Helping creators reach usable hooks in fewer credits turns generation tools from one-off lottery toys into daily production infrastructure.

---

## Privacy & Cost

- **100% local & free by default:** Reference playback, side-by-side review, Causal Walk-Forward Backtest, Retention Factor Radar, and AI Shot-Revision Brief synthesis run locally in SQLite (`shine-local.sqlite`) with **0 extra API calls**.
- **Explicit per-request consent:** Optional AI checks preview the exact trimmed `<2s` / `<5s` clip or 6-frame / 10-frame strip before sending to the provider you choose (**Doubao/Ark** or **Gemini**). Full videos are never uploaded to any author server.
- **Bring your own keys safely:** Configure `GEMINI_API_KEY` or `ARK_API_KEY` (or temporary in-page keys). Never paste keys into chats, issues, or screenshots. Do not import private clips on shared devices.
- **Strict modality honesty:** Doubao vision tiers read frame strips and never invent audio; the Factor Radar enforces an audio-dimension guard on vision-only or silent cohorts.

---

<details>
<summary>API & Developer Reference (prediction_profile, /personal/loop/backtest, Agent Skills)</summary>

- **Zero-dependency core:** Pure Python 3.11+ stdlib + FFmpeg/FFprobe (`room.py` on `127.0.0.1:8800`, SQLite storage).
- **Explicit dual prediction profiles (`POST /personal/flagship/preview`):**
  - Every response exposes `prediction_profile` (`official_strict` | `history_trained`), `counts_toward_official_prepublish`, `prediction_mode` (`cold_start_content_only` | `base_only` | `content_adjusted` | `history_trained_content`), and `prediction_mode_note`.
  - **`official_strict` (default):** Preserves strict anti-cheat `[24.0, 25.0]` hour pre-publish ticket semantics. When imported history exists with `0` settled 24h tickets, official `predicted_pct` honestly stays on `Fixed-Share` (`prediction_mode="base_only"`, `content_adjustment_status="disabled_no_matured_errors"`) while zero-cost `shadow_challenger.predicted_pct` auto-expands in the UI.
  - **`history_trained` (opt-in isolated mode):** Built for creators with `5–100+` imported clips who want immediate per-clip content-differentiated predictions without touching official 24h tickets (`counts_toward_official_prepublish=false`). Activate via the UI checkbox, the 0-cost 1-click switch on any `base_only` result, or URL-encoded `X-Fields` header:
    `X-Fields: ext=mp4&tier=tier2_multimodal&track=talk&prediction_profile=history_trained`
    Includes automatic Recent-5 Fixed-Share drift guard (`account_mean_drift_guarded`), **strictly causal 80% conformal uncertainty interval (`history_trained_interval_80`)** computed walk-forward alongside the point estimate to prevent overconfident small-cohort readings, 0-extra-API-cost reuse of cached 18D vectors, and a `tier1_local` guard ensuring non-multimodal tiers never fabricate content adjustments.
- **Local Causal Backtest, Creator-First Factor Radar & `🔬 Lab Proof` (`POST /personal/loop/backtest`, `run_causal_backtest_stdlib`):**
  - Elevates standardized 18D Ridge Top-3 Boosters/Risks with plain-language impact notes and Recent-5 Drift Alert to the primary view, while tucking the chronological walk-forward 4-method ablation table (`account_mean`, `fixed_share`, `joint_ridge`, `joint_ridge_on_mean` across `MAE / ±5pp / Pairwise`) into a collapsible **`🔬 Lab Proof`** drawer at 0 cloud API calls (with audio-dimension stripping on vision-only cohorts).
- **Deterministic Shot-Revision Brief (`build_shot_revision_brief_stdlib`):**
  - Converts existing `0–2s`, `2–5s`, and Script Screening payloads into a copyable 4-part prompt (`MUST KEEP / ONLY CHANGE / DO NOT BREAK / VERIFY`) at 0 extra API calls.
- **Agent skills & offline checks:**
  - Skills: [`skills/shine-mcp/SKILL.md`](skills/shine-mcp/SKILL.md) · [`skills/script-precheck/SKILL.md`](skills/script-precheck/SKILL.md) · [`skills/opening-2s/SKILL.md`](skills/opening-2s/SKILL.md)
  - Verification:
    ```bash
    python -B -S -X utf8 skills/opening-2s/scripts/verify_offline.py
    python -B -X utf8 -m unittest discover -s tests -v
    ```

</details>

---

<a id="join"></a>

## Join the Co-Creation

We are recruiting 10 creators to co-build a track-specific Audience Lab. Write to **[ts2011nirvana@gmail.com](mailto:ts2011nirvana@gmail.com)** with your content type, roughly how many continuous posts you have, and whether your backend shows 2-second swipe-away rate. Do **not** send raw clips, API keys, or unredacted backend screenshots first.

---

<details>
<summary>Historical notes (read the caveats)</summary>

These figures come from the existing README research notes. They are historical replays, not a guarantee for your account.

**Opening PK history.** On 27 opening pairs from 7 historical groups, a forced pick was correct on **21** pairs. The 14 pairs where swapped-order judgments agreed were correct on **12**. The 13 disagreeing pairs were left out of that subset. The study mixed 11 native-video pairs and 16 frame-plus-separate-audio pairs. Replaying the same old tickets through the v1.0 abstain rule recommended 12 pairs, of which 10 were correct, and left 15 to the creator. That replay did not re-call the model. Historical results may not fit your account.

**Why account history matters.** On 15 old pairs from one local-shop account, a generic scheme picked 7 correctly; two account-history schemes each picked 12 correctly. Another account with a genre shift dropped from 4/4 to 1/4. Those configurations differ and required a pick on every pair. If you change genre, start a new group. v1.0 Opening PK does not automatically resend old clips.

**v1.1 shipped (zero extra API cost).** Cold-start joint-ridge shadow (`causal_joint_ridge_stdlib`) reuses the same multimodal return. On one local-shop account’s 97 filtered clips, chronological replay (available after 25h, simulated settlement; already used for research selection): using all visible past clips, end-30 account-reference error was `9.00` pp and the research comparison was `7.39` pp (visible mean `9.25`); 49 clips moved `7.80` → `6.40` pp (visible mean `7.63`). Default display is a folded research comparison. New-account results still need validation.

**Local-shop research (not shipped by default).** Same 97-clip filtered sample (from 150 contemporaneous posts, excluding 27 low-view, 3 missing-video, and 23 separate-batch clips; end-30 spans 53 source posts; chronological replay, not an unseen continuous blind test). Bare native-audio end-30 error `9.39` pp; visible mean `9.25` pp.
- Full research control **R117**: end-30 2s **`4.93`** pp / 5s **`3.49`** pp (49-clip 2s **`4.47`** / 5s **`3.16`**).
- Exploratory **R118**: end-30 2s **`4.67`** pp / 5s **`3.38`** pp (49-clip 2s **`4.48`** / 5s **`3.20`**). Both scored **`13/15`** on 2s contemporaneous ranking (`12/15` on 5s).
- **R154**: simulated buyer-vs-browser split on **`42/69`** subject-present openings (simulated perspective, not human motive labels). Feedback structure shipped in `v1.1`; numeric offset is not in the default score.

The multi-call local-shop engine stays off the default path until fresh cross-account validation. Local-shop creators who want early testing can write to [ts2011nirvana@gmail.com](mailto:ts2011nirvana@gmail.com) with category, post count, and whether 2s swipe-away data exists. Do not send raw clips, keys, or unredacted backend screenshots.

<details>
<summary>Single-clip historical research table and limits</summary>

On 7 groups totaling 55 historical clips, compute each group’s 2s swipe-away mean absolute error, then average the seven groups equally. Unit: percentage points; lower is better.

| Historical replay scheme | Mean error |
|---|---:|
| Direct model estimate | 13.77 |
| Same-account historical mean | 7.12 |
| Research grouped local method | 6.33 |
| Audio multimodal research scheme | 5.82 |
| Multimodal fusion research scheme | 5.63 |

The last row has 25/55 clips within 3 percentage points. Some groups lack exact publish times and were replayed in historical order; the sample was reused across research rounds. These rows are research records and do not rank the three buttons in the current web UI. Current local mode uses matched historical level only, and shows a fixed starting point below 5 clips. Doubao mode reads 6 frames and does not receive original audio. Multi-video same-session judging is still research.

From the repo root, `python -B -S -X utf8 skills/opening-2s/scripts/verify_offline.py` checks the packaged historical tables and offline samples. It does not rerun private clips or the multimodal experiments above.

</details>

</details>

<details>
<summary>Classic offline page and earlier archive</summary>

Use `启动新版.cmd` or `room.py --port 8800` for the current creator home. Old-library replay and the new import-reference flow are stored separately. Historical scores are not the current online accuracy.

- Classic static page: open `room.html` in Chrome or Edge (built-in sample script; local rough estimate cap 96 MiB). Demo reactions are scripted. Browser estimates on your own clip are approximate.
- Earlier personal screening notes: [personal/README.md](personal/README.md).
- Setup, limits, and methods: [AI_SETUP.md](AI_SETUP.md) · [CAPABILITY_MATRIX.md](CAPABILITY_MATRIX.md) · [docs/method.md](docs/method.md).
- Default Chinese homepage: [README.md](README.md). Older Chinese links still open [README.zh-CN.md](README.zh-CN.md).

![Two frames from the included clip and five scripted reactions](examples/screen.png)

Earlier full-local notes from the English archive: Windows `start-windows.cmd` (or `start-with-api.cmd`); personal desk `/personal` via `start-personal.cmd` / `start-personal-ai.cmd`. macOS / Linux: `python3 room.py --open`. Optional Gemini SDK: `pip install -U "google-genai>=3.7.0"`. Local records are unencrypted. Use separate folders for different creators.

</details>

<details>
<summary>Developer replay · archived generated tables</summary>

These tables are early development-set records. They do not certify current web-app accuracy. Offline verification checks each block against in-repo metrics.

Same-day, zero-auto-retry direct-API evaluation (`2026-12-18`): the `v0.8.3` 5-lane baseline batch ran `284/288` ok, `0` timeouts. `v0.8.5` added `36/36` main-18 calls for the centered `gemini-decision-1` 13q scorer. Raw media is private; some historical records use `T+18h/T+20h` snapshots. Tables below are generated from `examples/public_metrics.json`.

Deterministic baselines (all 18): constant `35.0%` MAE `5.034` (core 13: `4.645`; Spearman ρ is `null` due to zero rank variance), `local-v1` raw `5.402` (shrunk `5.153`). Core last-8 recent-5 mean: `4.805`.

<!-- BEGIN_GEN:MAIN_EN -->
| Model | Effort / Temp | Modality (audio?) | Bare MAE / ρ | Shrunk Bare | 2dp Log 1st / Retest | **1dp Ticket 1st / Retest** | 95% CI vs Strongest Base (pp) | Core 13 / Cross 5 | Last-8 vs `4.805` (1dp / W-L-T) | OK / 1st Med Lat | Submitted Gate |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `doubao-seed-2-2-turbo-261215` | `high` (bench; UI default `low`) / `0.1` | 6f+probe (no) | `5.735` / `+0.177` | `4.787` | `4.337` / `4.428` | **`4.3372`** / `4.4294` | `shrunk bare`: `[-0.635, +1.588]` | `3.801` / `5.732` | `3.671` (`5-3-0`) | `54/54` / `88.01s` | 10/10 (pass) |
| `gemini-4-hydrogen` | default `high` / `none` | video+audio+6f (**yes**) | `7.048` / `-0.139` | `5.623` | `4.556` / `4.501` | **`4.5550`** / `4.4939` | `const 35`: `[-0.909, +1.844]` | `4.217` / `5.438` | `3.836` (`4-4-0`) | `54/54` / `26.58s` | 10/10 (pass) |
| `gemini-4-neon` | default `high` / `none` | video+audio+6f (**yes**) | `8.011` / `-0.177` | `5.933` | `4.746` / `4.713` | **`4.7606`** / `4.7161` | `const 35`: `[-0.999, +1.584]` | `4.241` / `6.060` | `3.761` (`4-4-0`) | `54/54` / `61.59s` | 9/10 (fail) |
| `deepseek-flash` | default / `0.1` | 6f+probe (no) | `10.422` / `+0.126` | `5.471` | `4.997` / `4.568` | **`4.9972`** / `4.5661` | `const 35`: `[-1.262, +1.345]` | `4.594` / `6.044` | `4.186` (`3-5-0`) | `52/54` / `25.83s` | 6/10 (fail) |
| `gemini-decision-1` | `v1beta` (0 out tok, 13q) / `none` | video+audio+6f (**yes**) | `11.639` / `+0.418` | `5.748` | `4.029` / `4.030` | **`4.0283`** / `4.0339` | `const 35`: `[-0.137, +2.071]` | `3.527` / `5.336` | `3.601` (`6-2-0`) | `36/36 (fw); 18/18 (bare*)` / `2.01s` | 10/10 (pass) |
<!-- END_GEN:MAIN_EN -->

All 5 shipped lanes had lower 2dp first-run MAE than their bare, shrunk-bare, `local-v1`, and constant-35 baselines, yet all 95% paired bootstrap CIs (20,000 draws, seed `34018`) vs each lane's strongest no-history baseline cross zero (`n = 18`). For `gemini-decision-1` (`v0.8.5` 13q), the 95% CI vs shrunk bare is `[+0.436, +3.077]` and vs core last-8 recent-5 (`4.805`) is `[+0.411, +1.996]`. Doubao in the table uses benchmark tier `high` (UI defaults to `low`). DeepSeek had 2 parse rejections.

<!-- BEGIN_GEN:RESEARCH_EN -->
| Research Run (Not Shipped Rank) | Questions Digest (Research vs Shipped) | Bare / Shrunk Bare | 2dp Log 1st / Retest | 1dp Ticket 1st / Retest | 95% CI vs Shrunk Bare (2dp) | 95% CI vs Const 35 | Core 13 (raw / shrunk) | OK / Med Lat | Submitted Gate |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `gemini-decision-1` (`v1beta`, 0 out tok) | Research `13q` (`f01a4250a747f0fa`); prior v0.8.3–0.8.4 shipped `10q` (`f53db31785749c4c`, superseded by `13q` in v0.8.5) | `11.639` / `5.748` | `4.244` / `4.216` | `4.2394` / `4.2128` | `[+0.347, +2.717]` | `[-0.260, +1.772]` | `3.692` / `3.865` | `70/72` / `8.53s` | 10/10 (13q research only) |
<!-- END_GEN:RESEARCH_EN -->

<!-- BEGIN_GEN:PAIRWISE_EN -->
| Lane | Group | Comparable / 44 | Missing | Framework W / L / T | Same-Day Bare W / L / T |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `doubao-2.2-turbo (high)` | Shipped (bench tier) | `44` / `44` | `0` | `31` / `10` / `3` | `20` / `21` / `3` |
| `gemini-4-hydrogen` | Shipped (default) | `44` / `44` | `0` | `31` / `12` / `1` | `21` / `20` / `3` |
| `gemini-4-neon` | Shipped (compat) | `44` / `44` | `0` | `32` / `10` / `2` | `24` / `17` / `3` |
| `deepseek-flash` | Shipped (compat) | `37` / `44` | `7` | `22` / `12` / `3` | `20` / `15` / `2` |
| `gemini-decision-1 (v0.8.5 13q)` | Shipped (calibrated scorer) | `44` / `44` | `0` | `39` / `5` / `0` | `35` / `9` / `0` |
| `gemini-decision-1 (13q 研究)` | Research (not shipped) | `44` / `44` | `0` | `38` / `6` / `0` | `35` / `9` / `0` |
<!-- END_GEN:PAIRWISE_EN -->

Ties and missing pairs stay in the denominator. Pairs share 13 clips and were selected post-hoc by ground-truth gap.

<!-- BEGIN_GEN:LOOP_CHRONO_EN -->
| Lane | Group | Trials (core 13, t ≥ 4) | Gates Opened | Cal OFF MAE (1dp) | Cal ON MAE (1dp) |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `doubao-2.2-turbo (high)` | Shipped (bench tier) | `10` | `0` | `3.623` | `3.623` |
| `gemini-4-hydrogen` | Shipped (default) | `10` | `0` | `4.195` | `4.195` |
| `gemini-4-neon` | Shipped (compat) | `10` | `0` | `4.015` | `4.015` |
| `deepseek-flash` | Shipped (compat) | `10` | `0` | `4.575` | `4.575` |
| `gemini-decision-1 (v0.8.5 13q)` | Shipped (calibrated scorer) | `10` | `0` | `3.327` | `3.327` |
| `gemini-decision-1 (13q 研究)` | Research (not shipped) | `10` | `0` | `3.717` | `3.717` |
| **Total** | 6 lanes | **`60`** | **`0`** | — | — |
<!-- END_GEN:LOOP_CHRONO_EN -->

In 100-permutation synthetic label-shift stress tests (`t ≥ 5`, 2dp archived summary; script not bundled), zero-shift gating averaged `0.067–0.206` pp worse across all 5 lanes, while artificial `+15 / -12` pp label shifts cut MAE by `6.60–9.85` pp.

```bash
python -B -X utf8 skills/opening-2s/scripts/verify_offline.py
python -B -X utf8 -m unittest discover -s tests -v
```

Offline verification checks the managed tables, synthetic fixtures, and listed statistical invariants. Passing does not mean every historical result was independently verified. Full offline tests run with stdlib + FFmpeg only.

</details>

---

## License

[MIT](LICENSE)
