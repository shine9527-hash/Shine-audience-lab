[English](README.md) · [简体中文](README.zh-CN.md)

# Shine · AI Audience Lab

**Pick the opening that holds viewers — before you publish.** Screen a script before filming, compare first-2s and first-5s hooks, then check the call against your own 24–25h retention.

[![Release](https://img.shields.io/github/v/release/shine9527-hash/Shine-audience-lab?style=flat-square)](https://github.com/shine9527-hash/Shine-audience-lab/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg?style=flat-square)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](AI_SETUP.md)
[![Zero pip deps](https://img.shields.io/badge/deps-zero%20pip%20install-2ea44f?style=flat-square)](#why-developers--ai-builders-like-it)
[![Website](https://img.shields.io/badge/website-shinefun.xyz-0A66C2?style=flat-square)](https://shinefun.xyz)
[![GitHub stars](https://img.shields.io/github/stars/shine9527-hash/Shine-audience-lab?style=flat-square)](https://github.com/shine9527-hash/Shine-audience-lab/stargazers)

**Latest:** `v1.4.1` — Script Screening adds optional Target Audience and dual-lens PK (Target Audience vs. General Feed Passerby). [Changelog](CHANGELOG.md) · [Latest release](https://github.com/shine9527-hash/Shine-audience-lab/releases/latest)

[Quick start](#quick-start) · [Features](#features) · [Why this repo](#why-developers--ai-builders-like-it) · [Privacy & cost](#privacy--cost) · [Download ZIP](https://github.com/shine9527-hash/Shine-audience-lab/releases/latest) · [Setup](AI_SETUP.md) · [Capability matrix](CAPABILITY_MATRIX.md) · [Website](https://shinefun.xyz)

![Shine Opening PK home screen comparing Hook A and Hook B](examples/v1-creator-home.png)

Built for short-video creators on TikTok, Instagram Reels, YouTube Shorts, and Douyin. Drop Hook A and Hook B, play the first 2 seconds or first 5 seconds for free, then optionally ask a model to judge twice with the order swapped. If the two readings disagree, or the gap is tiny, Shine leaves the pick to you.

**No clips yet?** After launch, open **单条试映 (Single-Clip Preview) → 免费看 5 种模拟反应**. The built-in sample 《山那边》 plays locally with no API key. The two openings in the screenshot are sample frames.

The local web UI is currently in Simplified Chinese. CLI workflows, offline verification, and agent setup work in English.

---

## Why Developers & AI Builders Like It

| Strength | What is actually in the repo |
| :--- | :--- |
| **Pure Python stdlib + FFmpeg** | Creator launch uses Python 3.10+, FFmpeg, and FFprobe. No `pip install` is required for the default local app. Optional Gemini SDK: `google-genai>=3.7.0`. |
| **Local SQLite, privacy-first** | Previews, reference data, and PK checks stay in `shine-local.sqlite` on your machine (`127.0.0.1:8800`). Full videos are not uploaded to any author server. |
| **Dual-window swap-order A/B** | Free playback toggles **First 2s** (`0–2s` stop-scroll) and **First 5s** (`2–5s` continuation). Optional PK asks twice, `A→B` and `B→A`, and abstains when the two readings conflict or the margin is tiny. |
| **Dual-perspective script screening** | Optional Target Audience (up to 200 characters, 3 one-click presets). Script PK scores **Target Audience** (pain-point pull) and **General Feed Passerby** (ad / course-pitch alarm) separately, then flags a split with reach vs. niche guidance. |
| **24–25h real retention loop** | Save a pre-publish ticket, then log the platform 2s swipe-away rate (optional 5s completion %) in the closed `[24.0, 25.0]` hour window. Later logs are stored as late archives and stay out of official scores. |
| **Ready for AI coding / office agents** | [`skills/script-precheck/SKILL.md`](skills/script-precheck/SKILL.md) and [`skills/opening-2s/SKILL.md`](skills/opening-2s/SKILL.md), plus a one-prompt setup for Claude Code, Cursor, Codex, Doubao, WorkBuddy, and similar local agents. |

---

## Quick Start

Prerequisites: **Python 3.10+**, **FFmpeg**, and **FFprobe**. Default local mode is Python stdlib + FFmpeg — zero `pip install`.

### Option 1: Fastest — one prompt for a local AI agent

Paste this into any local coding or desktop agent with file and terminal access:

```text
Please download/install and launch Shine-audience-lab (https://github.com/shine9527-hash/Shine-audience-lab) locally on my machine (if the repo is already unpacked in my current folder, start it right here).
1. Read AI_SETUP.md first and verify Python 3.10+, ffmpeg, and ffprobe. If anything is missing, tell me how to install it. Do not upload my videos or read/ask for my API keys.
2. Start room.py strictly on loopback 127.0.0.1 port 8800 (`python3 -B -X utf8 room.py --port 8800 --db shine-local.sqlite`), confirm the page loads, and give me the local URL. Do not call paid models automatically.
3. Once running, briefly explain in plain English how to use the 4 tabs:
   - Script Screening (脚本试映): run 0–2s + 2–5s segmented checks, the 5-Question Anti-Self-Indulgence Hook Check, or order-swapped A/B script PK from a cold stranger's perspective before filming; optionally name the Target Audience for dual-lens PK (Target Audience vs. General Feed Passerby), with an optional quiet compliance & merchant-constraint guardrail;
   - Opening PK (开头 PK): compare two candidate hooks side by side for free across First 2s or First 5s, and optionally run 2s official audio-video PK (Gemini) or 0–5s dual-window PK (both Doubao/Ark and Gemini);
   - My Audience (我的观众): import 5 past videos (both strong and weak hooks) with their 2s swipe-away rates and optional 5s completion % to unlock Account Opening Review and 2s→5s survival tracking, copy the zero-key analysis prompt, and log real 24–25h outcomes after posting;
   - Single-Clip Preview (单条试映): inspect a draft's first 2 seconds with 4+1 dual-motive viewer feedback and optionally add a 2–5s continuity check before publishing.
```

### Option 2: Manual launch

- **Windows:** Extract the release ZIP and double-click **`启动新版.cmd`**. Keep the launch window open. The browser opens [http://127.0.0.1:8800/](http://127.0.0.1:8800/). Opening the HTML file directly only loads the classic offline page.
- **macOS / Linux:** From the repo root run `python3 -B -X utf8 room.py --port 8800 --db shine-local.sqlite`, then open `http://127.0.0.1:8800/`.
- **Free built-in sample:** Open **单条试映 → 免费看 5 种模拟反应**. No clips and no API key required.

Keep the service on loopback. Do not expose it to the public internet. Full key and launch notes: [AI_SETUP.md](AI_SETUP.md).

---

## Features

| Goal | How to run it | What you get |
| :--- | :--- | :--- |
| **Screen scripts before filming (`v1.4.1`)** | Open Script Screening (`脚本试映`). Paste one draft or A/B drafts. Optionally add Target Audience, first-shot idea, and merchant requirements. | Free local 4-check scan (`0–2s + 2–5s` pacing + red/yellow/blue compliance). Confirmed AI review: 1 solo call, or up to 2 order-swapped PK calls. Returns a 4-dimension 0–10 simulated stop-scroll score, **5-Question Anti-Self-Indulgence Hook Check**, dual-lens pick guidance, and a shootable rewrite. Hooks ≤120 characters default to full-text reading; longer scripts default to the first 3 seconds. Advisory only — no viral probability, and nothing is written to the 24h video ledger. |
| **Pick the better hook (`v1.4.0`)** | Open **Opening PK (`开头 PK`)** and drop Hook A and Hook B. | Free side-by-side **First 2s / First 5s** playback. Optional **2s official PK** (Gemini, max 2 requests) or **0–5s dual-window PK** (Doubao and Gemini, max 2 requests) that checks the `0–2s` ad-alarm and `2–5s` same-metric payoff. Conflicting or tiny-margin pairs are left for you to decide. The 5s report stays off the official 2s ledger. |
| **Diagnose one draft (`v1.4.0`)** | Open **Single-Clip Preview (`单条试映`)** — Local (free), Doubao (6-frame 2s / 10-frame 5s vision), or Gemini (native audio + video). | Official `<2.0s` preview, 4+1 dual-motive viewer card, optional **2–5s continuity check** (4D 0–10 score and one concrete edit), and up to 2 similar openings from your own history. |
| **Review your own openings (`v1.2.0` + `v1.4.0`)** | Open **My Audience (`我的观众`)**. Import 5 same-account, same-genre past videos with mixed strong and weak hooks, real 2s swipe-away rates, and optional 5s completion %. | Side-by-side “holds viewers vs. loses viewers” frames, channel `mean_5s_pct` and `2s→5s` survival after 5 logged 5s rates, a counterexample-aware filming checklist, a zero-key copy prompt, or one confirmed AI synthesis. Cold start never fabricates a 5s forecast percentage. |
| **Calibrate after posting** | Save a Single-Clip ticket before publish, then log the backend 2s swipe-away rate (optional 5s completion %) at **24–25h**. | Imported history and prospective 24–25h settlements stay on separate ledgers. Same-batch comparison against your historical average. Local mode with fewer than 5 matched clips shows a fixed 35% reference. |

Want to know whether this clip beats your usual level? Import **5** recent same-account, same-genre posts first and look at your usual 2-second swipe-away rate. After posting, come back in hours **24 to 25**. Logs after 25 hours are kept as late archives only.

Workflow detail: [skills/script-precheck/SKILL.md](skills/script-precheck/SKILL.md) · [CAPABILITY_MATRIX.md](CAPABILITY_MATRIX.md) · [docs/method.md](docs/method.md)

---

## Privacy & Cost

- Local reference playback and side-by-side review are free and work offline.
- Historical import: at most 12 clips per batch; AI import uses at most 1 request per clip.
- Single-clip AI preview: at most 1 request. Adding the 5 simulated reactions needs a separate confirmation.
- Opening PK and 5s dual-window PK: at most 2 requests each, after you preview the exact payload and confirm.
- Script Screening AI review: 1 solo call, or up to 2 order-swapped PK calls. Provider fees may apply.
- Model keys are configured independently. Gemini can use a temporary key in Settings or `GEMINI_API_KEY`. Doubao needs `ARK_API_KEY` (or a temporary in-page key). Never paste keys into chat, screenshots, Issues, or code.
- Doubao 2s preview sends a 6-frame strip; 5s checks send a 10-frame strip. Vision-only tiers do not invent audio.
- Optional AI checks send only the trimmed `<2s` clip / 6-frame strip, or the optional `<5s` clip / 10-frame strip, to the provider you chose, after explicit per-request confirmation.
- Database (`shine-local.sqlite`), reference archive, and videos stay on your machine. Filenames and first-frame thumbnails cache in the current browser. The archive does not store full original videos. Do not import private material on a shared device, and do not share a used working folder.
- Script Screening is a pre-shoot advisor. It does not predict viral probability or an exact 2s drop-off rate, and it does not write into the finished-video 24h ledger.

---

## How the loop works

1. **Before filming** — Script Screening from a stranger-viewer perspective, with optional Target Audience and dual-lens PK.
2. **Before publishing** — Opening PK on the first 2s / 5s, or Single-Clip Preview with optional 2–5s continuity diagnosis.
3. **After publishing** — At 24–25h, log the real 2s swipe-away rate (optional 5s completion %) so the next judgment can use your own account history.

Imported past videos are reference only (`imported_history_reference`) and never masquerade as official 24h prediction errors. Every single-clip API response exposes explicit `prediction_mode` (`cold_start_content_only` / `base_only` / `content_adjusted`) and `prediction_mode_note`: when you have imported past clips (even 50–80+) but `0` official 24–25h settled pre-publish tickets, official `predicted_pct` intentionally stays on the `Fixed-Share` level baseline (`prediction_mode="base_only"`, `content_adjustment_enabled=false`, `content_adjustment_status="disabled_no_matured_errors"`), so different clips return the same baseline by design.

Meanwhile, a zero-extra-cost joint-ridge shadow challenger (`shadow_challenger.predicted_pct`, `causal_joint_ridge_stdlib`) immediately computes per-clip content estimates over all eligible imported references without replacing the official forecast — and auto-expands in the UI whenever `prediction_mode="base_only"`. Once real pre-publish tickets settle in the `[24.0, 25.0]` hour window, official content adjustment activates (`content_adjusted`) and reconciles official, baseline, mean, and shadow estimates over the exact same settled batch.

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

The multi-call local-shop engine stays off the default path until fresh cross-account validation. Local-shop creators who want early testing can write to [ts2011nirvana@qq.com](mailto:ts2011nirvana@qq.com) with category, post count, and whether 2s swipe-away data exists. Do not send raw clips, keys, or unredacted backend screenshots.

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

---

<a id="join"></a>

## Join the co-creation

We are recruiting 10 creators to co-build a track-specific Audience Lab. Write to **[ts2011nirvana@qq.com](mailto:ts2011nirvana@qq.com)** with your content type, roughly how many continuous posts you have, and whether the backend shows 2-second swipe-away rate. Do **not** send raw clips, API keys, or unredacted backend screenshots first.

---

<details>
<summary>Classic offline page and earlier archive</summary>

Use `启动新版.cmd` or `room.py --port 8800` for the current creator home. Old-library replay and the new import-reference flow are stored separately. Historical scores are not the current online accuracy.

- Classic static page: open `room.html` in Chrome or Edge (built-in sample script; local rough estimate cap 96 MiB). Demo reactions are scripted. Browser estimates on your own clip are approximate.
- Earlier personal screening notes: [personal/README.md](personal/README.md).
- Setup, limits, and methods: [AI_SETUP.md](AI_SETUP.md) · [CAPABILITY_MATRIX.md](CAPABILITY_MATRIX.md) · [docs/method.md](docs/method.md).
- Legacy English file kept for old links: [README.en.md](README.en.md).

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
