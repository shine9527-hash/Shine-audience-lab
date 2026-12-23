# Shine · AI Audience Lab

**Test your first 2 seconds & 5-second completion before publishing.** Built for short-video creators (TikTok, Instagram Reels, YouTube Shorts, Douyin) to compare candidate hooks, diagnose 2–5s drop-offs, audit what actually holds viewers on *your* channel, and calibrate predictions against real 24–25h retention outcomes.

[简体中文](README.md) · [Download Latest Release (ZIP)](https://github.com/shine9527-hash/Shine-audience-lab/releases/latest) · [Setup & Keys](AI_SETUP.md) · [Changelog](CHANGELOG.md) · [Capability Matrix](CAPABILITY_MATRIX.md) · [Methods](docs/method.md)

> **New in `v1.4.1` · Script Screening Target Audience + Dual-Lens PK (Target Audience vs. General Passerby)**
> - Add an optional **Target Audience (`想给谁看`)** field (with 3 one-click presets, shown verbatim in the pre-send confirmation modal and bound to the consent token). Order-swapped A/B script PK now scores both **Target Audience (pain-point pull)** and **General Feed Passerby (ad/course alarm)** separately—flagging divergences with concrete guidance on which hook fits broad reach vs. high-intent niche viewers instead of misclassifying legitimate knowledge hooks as course pitches.
>
> **New in `v1.4.0` · Dual-Window `0–2s + 2–5s` 5-Second Retention Upgrade & Anti-Self-Indulgence 5-Question Hook Check**
> - **Opening PK (`0–5s` Dual-Window)**: Free side-by-side playback now toggles between **First 2s** and **First 5s** (`0–2s` stop zone vs. `2–5s` payoff zone), plus a new consent-guarded **0–5s Order-Swapped PK** (**works with BOTH Doubao/Ark and Gemini**, max 2 calls) auditing both *0–2s Anti-Keynote / Ad-Alarm* and *2–5s Same-Metric Payoff* without mutating the official 2s ledger.
> - **Single-Clip `2–5s` Continuity Diagnosis**: Keep the official `<2.0s` forecast untouched and optionally run a 1-call **2–5s Continuity Check** (Doubao 10-frame 5s strip ~4–5s or Gemini native `<5s` audio+video) with a 4-dim 0–10 shortboard-capped score (*Same-Metric Payoff / Wait vs. Doubt / No Early Pitch / Visual Continuity*) and one concrete edit.
> - **My Audience Optional `5s Completion %` Loop**: Optional `actual_5s_pct` field on both historical import and 24–25h settlement (100% backward compatible with existing 2s-only ledgers), computing your channel's `mean_5s_pct` and `2s→5s` survival rate (`5s_completion / (100 - 2s_swipe)`) once logged—never fabricating cold-start 5s percentages.
> - **Script Screening 5-Question Anti-Self-Indulgence Panel**: Structured 5-question check (*Instant Grasp / Self-Immersion / Real Pain Point / Truly Cares / Counter-Intuitive Spark*) alongside the 4D score.
>
> **In `v1.3.1` · Script Screening** — Paste one draft or two candidate openings (A vs. B) plus an optional first-shot idea. Get an instant free 4-check local scan (pacing, ad-smell, first shot, and optional 3-color compliance/merchant guardrails), copy a zero-key prompt for external assistants, or run a confirmed AI audience review / order-swapped A/B PK (~6–10s on Doubao with minimal reasoning) returning a transparent **4-dimension 0–10 simulated viewer score** (*Clarity / Relevance / Low Ad-Smell / Want Next Second*, shortboard-capped, order-averaged in PK) plus a shootable rewrite and first-frame action. Short hooks (≤120 chars) default to full-text reading to avoid mid-word slicing, while longer scripts default to 3-second isolation (user-toggleable and shown verbatim in the preview modal). Provider fees may apply; no viral probabilities or video ledger entries are generated. [Workflow](skills/script-precheck/SKILL.md)
>
> **In `v1.2.0` — Account Opening Review ("My Audience")**: Import 4–6 of your own past videos (mixing strong hooks and weak hooks) with their real 2-second swipe-away rates to automatically compare your best vs. worst opening frames side by side, inspect a counterexample-aware filming checklist, and **copy a zero-API-key prompt to Claude Code / Cursor / Codex / Doubao** — or run one explicitly confirmed AI synthesis for concrete next-video hook advice. *(Preserves the exact `v1.1.0` official forecast formula.)*

![Shine opening PK home screen comparing Hook A and Hook B](examples/v1-creator-home.png)

> **Privacy & local-first design**: Your database (`shine-local.sqlite`), reference archive, and full videos stay on your own machine (`127.0.0.1:8800`) and are never uploaded to any author server. Optional AI checks only send the strictly trimmed `<2s` clip / 6-frame strip (or optional `<5s` clip / 10-frame strip for 5-second dual-window checks) directly to your chosen model provider **after** explicit per-request confirmation.
> **Language note**: The local web UI (`room.html`) is currently in Simplified Chinese (an English UI toggle is planned); all CLI workflows, offline verification, and agent setup instructions work smoothly in English.

---

## Quick Start (Zero `pip install` — Python 3.10+, FFmpeg & FFprobe)

### Option 1: Fastest — One-Prompt Setup for Claude Code / Cursor / Codex / Doubao
Paste this into any local coding/desktop AI agent with file and terminal access:

```text
Please download/install and launch Shine-audience-lab (https://github.com/shine9527-hash/Shine-audience-lab) locally on my machine (if the repo is already unpacked in my current folder, start it right here).
1. Read AI_SETUP.md first and verify Python 3.10+, ffmpeg, and ffprobe. If anything is missing, tell me how to install it. Do not upload my videos or read/ask for my API keys.
2. Start room.py strictly on loopback 127.0.0.1 port 8800 (`python3 -B -X utf8 room.py --port 8800 --db shine-local.sqlite`), confirm the page loads, and give me the local URL. Do not call paid models automatically.
3. Once running, briefly explain in plain English how to use the 4 tabs:
   - Script Screening (脚本试映): run 0–2s + 2–5s segmented checks, the 5-Question Anti-Self-Indulgence Hook Check, or order-swapped A/B script PK from a cold stranger's perspective before filming, with an optional quiet compliance & merchant-constraint guardrail;
   - Opening PK (开头 PK): compare two candidate hooks side by side for free across First 2s or First 5s, and optionally run 2s official audio-video PK (Gemini) or 0–5s dual-window PK (both Doubao/Ark and Gemini);
   - My Audience (我的观众): import 4–6 past videos (both strong and weak hooks) with their 2s swipe-away rates and optional 5s completion % to unlock Account Opening Review and 2s→5s survival tracking, copy the zero-key analysis prompt, and log real 24–25h outcomes after posting;
   - Single-Clip Preview (单条试映): inspect a draft's first 2 seconds with 4+1 dual-motive viewer feedback and optionally add a 2–5s continuity check before publishing.
```

### Option 2: Manual Launch
- **Windows**: Extract the release ZIP and double-click **`启动新版.cmd`**, then open `http://127.0.0.1:8800/`.
- **macOS / Linux**: Run `python3 -B -X utf8 room.py --port 8800 --db shine-local.sqlite`, then open `http://127.0.0.1:8800/`.
- **No clips or API key yet?** Click **单条试映 (Single-Clip Preview) → 免费看 5 种模拟反应** to test the built-in 2-second sample locally for free.

---

## Core Workflows

| Goal | How to run it | What you get |
| :--- | :--- | :--- |
| **Test scripts before filming (`v1.4.0`)** | Open Script Screening (`脚本试映`) and paste one or two drafts | Free 4-check local scan (`0–2s + 2–5s` pacing) + copyable zero-key prompt, or confirmed AI review (1 solo call / up to 2 order-swapped PK calls) with 4-dimension 0–10 simulated audience scores, **5-Question Anti-Self-Indulgence Hook Check**, A/B comparison, and concrete opening rewrites. Visual plans remain unverified until filming |
| **Pick the better hook (`v1.4.0`)** | Open **Opening PK (`开头 PK`)**, drop Hook A & Hook B | Free side-by-side **First 2s / First 5s** playback; optional order-swapped (`A→B` and `B→A`) **2s official PK** (Gemini) or **0–5s dual-window PK** (**both Doubao & Gemini**, max 2 requests) that **abstains** whenever directions conflict or margins are tiny |
| **Audit your channel's own hooks (`v1.2.0` + `v1.4.0`)** | Open **My Audience (`我的观众`)**, import 4–6 past videos (mix of low & high 2s swipe-away, plus optional 5s completion %) | Side-by-side "holds viewers vs. loses viewers" opening frames & observations, channel `mean_5s_pct` & `2s→5s` survival stats, counterexample-aware checklist, zero-key copy prompt for external AI assistants, or 1-click confirmed AI synthesis |
| **Diagnose a single draft (`v1.4.0`)** | Open **Single-Clip Preview (`单条试映`)** — Local (free), Doubao (6-frame 2s / 10-frame 5s vision), or Gemini (native audio + video) | Official `<2.0s` forecast + 4+1 dual-motive viewer card + optional **2–5s Continuity Diagnosis** (4D 0–10 score & one concrete edit) + up to 2 most similar clips from your own history |
| **Calibrate to your account (`v1.4.0`)** | Import 5+ same-account, same-genre past clips, then log new drafts at **24–25h** post-publish (2s swipe + optional 5s completion %) | Strict separation between imported historical references and prospective 24–25h settled predictions, same-batch comparison against your historical average, and honest non-fabricated 5s channel benchmarks |

### What's New in `v1.1` & Local-Shop Vertical Research Progress (R114–R154)

- **Truthful single-clip status (level reference vs. content adjustment)**: When you have imported historical clips but `0` matured 24h official error steps yet, the server and UI explicitly label the figure as your historical level reference (`content_adjustment_enabled=false`, distinct from `active_zero_delta`) and separate the per-clip audience feedback below from the account-level baseline.
- **R154 dual-motive viewer feedback**: Reusing the same single multimodal call (zero extra requests), feedback now walks through *what I saw/heard → what I am waiting for* (splitting *practical/buying intent* vs. *casual browser* when a concrete item/place/topic is shown) → *what makes me swipe away → one concrete edit*. Silent and 6-frame vision tiers strictly forbid audio fabrication, and feedback never alters the numeric ticket.
- **Zero-extra-cost shadow challenger (`causal_joint_ridge_stdlib`) + same-batch 24h reconciliation**: Every Tier 2/3 single-clip preview now logs an independent research-only joint-ridge shadow estimate using all eligible same-account, same-config references (`0` extra API calls; never overwrites official predictions). On 24h settlement, official predictions, historical mean, frozen baseline, and the shadow challenger are reconciled over the exact same settled batch.
- **Strict 24–25h official settlement window & per-config four-way reconciliation**: Only observations strictly within `[24.0, 25.0]` hours after publication enter official scores, history learning, and research reconciliation (later observations are saved as non-scoring late archives). Initial frozen references are anchored chronologically per exact config slice, and official/mean/frozen/shadow comparisons are reconciled over the exact same ticket intersection.
- **Local-shop (`本地探店`) research progress (single-account filtered historical replay — not yet shipped by default; open for co-creation)**: On **97 filtered clips from one local-shop account** replayed chronologically under a simulated 25h availability assumption (from 150 contemporaneous posts excluding 27 low-view, 3 missing-video, and 23 separate-batch clips; end-30 spans 53 source posts; reused across selection rounds and not an unseen continuous blind test), bare native-audio averaged `9.39` pp and visible mean `9.25` pp on end-30:
  - Full research control **R117**: end-30 2s **`4.93`** pp / 5s **`3.49`** pp (49-clip 2s **`4.47`** / 5s **`3.16`**);
  - Exploratory **R118**: end-30 2s **`4.67`** pp / 5s **`3.38`** pp (49-clip 2s **`4.48`** / 5s **`3.20`**); both scored **`13/15`** on 2s contemporaneous ranking (`12/15` on 5s);
  - **R154** observed simulated buyer-vs-browser divergence on **`42/69`** subject-present openings (simulated perspective split, not human motive labels; feedback structure shipped in `v1.1`, numeric offset not shipped).
  - On import-only cold starts (`0` official errors) in the same replay, the `v1.1` zero-extra-cost shadow challenger moved end-30 MAE from `9.00` to **`7.39`** pp (`7.80 → 6.40` pp across 49 clips). The multi-call local-shop research engine is held back pending fresh cross-account validation — **local-shop creators interested in early testing and co-building can contact `ts2011nirvana@qq.com`** (share category, post count, and 2s metric availability first; never send raw clips or keys upfront). See [CHANGELOG.md](CHANGELOG.md).

---

## Classic Offline Archive & Earlier Research Notes

![Two frames from the included clip and five scripted reactions](examples/screen.png)

**Try the classic static page.** Extract the folder and open `room.html` in Chrome or Edge. The demo reactions are scripted. Browser estimates on your own clip are approximate. Custom AI reactions need a configured service, explicit consent and potentially a paid request. The interface is in Simplified Chinese.

- **Full local app (Python 3.11+ & FFmpeg/ffprobe, loopback `127.0.0.1` only)**:
  - Windows: double-click `start-windows.cmd` (or `start-with-api.cmd`); for the Track-First Personal Calibration Desk (`/personal`, separate local ledger), double-click `start-personal.cmd` (or `start-personal-ai.cmd`).
  - macOS / Linux: `python3 room.py --open` (or `--setup --open`; add `--personal` to open `/personal` directly).
  - Optional Gemini SDK: `pip install -U "google-genai>=3.7.0"`.

With 5–120 comparable posts from one account, use personal mode to check historical errors against the preceding five. Save an estimate before publishing. Record the platform's native 2-second exit rate at 24 to under 25 hours. The original estimate stays visible. After three usable returns, a separate bias adjustment is tested on at least three later outcomes. It appears only when more than half improve and mean absolute error falls by at least 0.25 percentage points. The check can switch off again.

To check a choice between two upcoming posts, compare them in the same mode. Within 15 minutes, click 保存这次选片，发布后核对 and confirm before either post goes live. If the comparison expires, compare again. Match both results by their IDs. The saved decision keeps its original threshold and can be a no-pick. It is reported separately from the fixed 1.5-point replay by save order. The two reports can overlap. A single published cut gives no evidence about an unpublished alternative.

Five posts let you try a new clip. Six enable historical replay. From seven, preview a local summary PNG with the method, aggregate errors and pair counts. Inspect the numbers before sharing. No clip names, thumbnails or per-post outcomes enter the image.

In a compatible library with seven or more posts, expand the comparison to check each method against the same posts and count correct choices on the pairs they all answered. This local check does not send clips or change the next prediction.

Local records are unencrypted. Use separate folders for different creators. Keep private files and keys out of public issues. Clearing the temporary key or stopping the service ends its use. Closing a tab alone leaves the server running.

`v0.9.0` · R80 local research baseline. For a new personal library, start with five chronological posts from one account and format. Save a prediction before publishing and record the native two-second skip rate at 24 to under 25 hours. Supported local modes compare updates with the initial library and rolling averages. Ranking uses a separate score. The personal estimator has no established advantage for a new creator. See [personal evaluation](personal/README.md). The archived benchmark below evaluates a separate general tool on a small development set. Its numbers do not apply to the browser demo or to your personal library.

## Archived general engine design

- **Zero-network default**: Pure Python stdlib + FFmpeg (optional `google-genai>=3.7.0` for Gemini and Decisions API). Every external call requires explicit per-request consent disclosing endpoint host, exact model, reasoning effort / `thinking_level`, request count, payload, zero history/titles/notes sent, and **no automatic retry on timeout or error**.
- **Strict response contract (no silent fallback)**: Default generative mode requires all 10 `atomic_signals` as exact ints `0/1/2` and valid canonical IDs for all 5 seats (missing/null objects are rejected instead of falling back to a seat-hazard formula). Model-authored `role` text is ignored/stripped and rebuilt from trusted preset enums on `--strip-semantic-text` across the record and its entire reweight preview chain.
- **Single-pass + cold-start shrinkage**: `single_pass` (1 call, explicitly labeled non-blinded) + `direct_prob` + `atomic_shrunk` ($\text{round}(\text{clip}(35 + 0.5(A_{\text{raw}} - 35), 30, 40), 1)$). Note that **6 of 18** historical actuals fall outside `30%–40%`; both the shrunk ticket and unclamped $A_{\text{raw}}$ are shown side by side, and **5 simulated seats carry 0% scalar weight**.
- **Calibrated `gemini-decision-1` 13-question scorer (Gemini only)**: Runs `v1beta` Decisions API (0 output tokens, `2.01s` first-run request median across 18 clips; `2.29s` retest; `2.16s` combined; not end-to-end 2-call latency) either standalone (1 call) or decoupled alongside 5-seat narrative (2 calls; either failure raises loudly). The shipped 13-question payload (10 base + centered `b1/b2/b3`, digests `9bb7989571529314` compact / `52b11f2240a00abc` default) is directly benchmarked on the internal dev set (`36/36` ok, 1dp `4.0283 / 4.0339`, core 13 `3.527`, `39/5/0` pairwise). **Online dual-anchor sending/mixing is paused across all entry points in `v0.8.6`** (local 3-frame human inspection only; Round 39 blind-midpoint audit showed no reliable gain and lower Spearman ρ).
- **Bidirectional AB/BA shadow race (`opening.py compare-ab`)**: Runs 2 parallel `gemini-decision-1` calls (`A→B` and `B→A`), swapping playback order to cross-check and abstaining whenever directions disagree or the unrounded average margin is below `0.10` (on 15 stratified dev pairs: direct sorting by `D3` 1dp ticket gets `13/15` and `8/8` on the same 8 agreed pairs; AB/BA gets `12/15` forced, `8/8` agreed, `7` abstained: `5` disagree + `2` below margin, covering `53.3%`). Shadow diagnostic only; never alters official tickets.
- **Isolated causal Loop & opt-in memory**: `L1 EB` ($\kappa = 3.0$, gated at $n \ge 3$, calibrated range `[5.0, 95.0]`), strictly scoped by current application `MODEL` fingerprint (missing/older-version records excluded on upgrade in both prediction and `status()`), series, provider, returned `model_version`, preprocessing, aggregation, preset, `calibration_scope_hash`, `memory_used`, and `memory_policy`. History-in-prompt memory is **OFF by default** (CLI `--allow-history-memory` selects only the single most-recent settled version+config bucket under current `MODEL`; cannot pre-verify the upcoming server `model_version`) and is strictly isolated from `config_hash`, `request_manifest`, and preview-cache reuse. Online dual-anchor math blending is paused across all lanes in `v0.8.6` (local 3-frame comparison only).
- **Evidence-first review & zero-extra-deps UX (`v0.8.7` → `v0.8.7.1`)**: Adds a split-screen "leave moment" evidence card for **your own uploaded clips** (optional creator expectation strictly kept explanation-side and never sent to blind viewers or external APIs; static/black/low-motion clips honestly report "no clear frame change detected" as an observation marker only; local motion-change peaks with zero fabricated story when no model is configured; two competing interpretations + single retractable suggestion), an upgraded silent free-swipe friend screening flow (zero mid-play popups, optional blank-allowed self-report, post-lock replay unlock), a 3-row review timeline with strict two-column separation (`native_jump_2s_pct` vs `curve_estimated_jump_2s_pct`, no sub-second interpolation, decimal `[0,1]` CSV scaling & exact time-header matching, cleared on import failure or clip/series switch), a private experience library (`evidence.py` 3-table local store + 4-state anti-hallucination guard + strict per-series ownership validation rejecting orphan/cross-series/`'local'` writes), `opening.py rank-4` & standalone **Compare / Risk Triage (`选片排雷`)** tab (full local app trims Tab 3 previews physically to `[0, 2.000s)` via `/clip`, while standalone notes possible browser decode delay; local 4-segment diff distinguishes pure volume scaling from `audio_changed` content; opt-in Gemini `AB/BA` shadow comparison short-circuits identical & pure-gain inputs with `0` API calls; generation counters prevent stale async responses from overwriting newer inputs; `POST /rank-4` uses full 64-char `opening` fingerprints and rejects prefix duplicates), read-only `GET /evidence` on legacy DBs, strict `progressive_validation_replay` rejecting self-inclusion, inverted timestamps, and mixed clock domains, a VFR timebase fix (`1/90000`, keeping the strict `< 2.000s` boundary intact), and relative-spike `cut_overload` detection (`delta >= max(30, 2.5 * median)`). Blank seat answers remain `None`. Track-Pack research (including an authorized single-creator `26`-clip talking-head historical snapshot replay: `d16 → h10` MAE `3.40` research `F1y` vs `3.47` `M4e` research baseline using the same 16 references, both `5/10 ≤ 3pp`; LOO-26 using the other 25 clips including later uploads is `2.84`, method note only, not prospective) is now exposed in `v0.8.8` as an **opt-in, separate-ledger, zero-user-data `personal/` extension** (`/personal`, see [`personal/README.md`](personal/README.md)) supporting `M4e` (stdlib-only), `noQ` (offline YAMNet neighbor, 0 cloud calls), `F1y` (4-feature with explicit per-clip consent), dual-head PK (best-pick vs worst-triage with abstain), top-3 acoustic neighbor display, a 3-step zero-dependency CSV/XLSX onboarding wizard (`personal/intake.py` + `personal.batch import`, blocking duplicates/ambiguous basenames/timestamp conflicts/unclear units with `0` API calls before confirmation, plus unified readiness checks, `--max-requests` cap, and resume-safe `imports/` caching), past-only default replay with contemporaneous recent-5 and offline `M4e` baselines, exact additive formula contributions separated from verifiable editing-hypothesis questions, and `personal.batch compare` paired gating (`|A - y| - |B - y|`). No creator media, private histories, or third-party weights are bundled, and the standalone HTML / general entry never loads personal data. `v0.8.8` also closes Round 49 findings: rejects same-series wrong-clip `post_check` and `friend_session` associations (`400`), clears prior clip state before rejecting oversized/invalid replacements, labels quick-tap intuition chips as hinted, adds a 9:16 redacted pre-publish bet card, fixes delayed-audio trimming and `TARGET_RMS` in `personal/media49.py`, keeps a single `<script>` tag in `room.html`, and shares RAM-only Gemini session keys with `/personal`. `v0.8.9` upgrades `/personal` into a **Track-First Personal Calibration Desk** while keeping the 18-clip benchmark, general formula, and talking-head `F1y / noQ / M4e` math untouched: adds a dismissible 3-step onboarding bar on `/` (hidden in standalone HTML) guiding creators to pick a content track and feed 5+ same-account historical clips + metrics (different genres—even from the same creator—can flip early-signal directions); exposes 4 explicit tracks (`talk`, `huaguxi` experimental pack with zero-dep `HX-M5` and optional 13q `HX-F1` requiring only `google-genai`, `lifestyle` exploring, `other` generic conservative) with zero bundled creator data; hardens `personal/intake.py` (`作品名称` no longer matched as `link_col`, explicit `--skip-missing-video` and `--skip-zero-placeholder` exclusions with transparent counts, depth-2 local scan); and adds two non-mutating guardrails in `personal/track.py` — `fit_diagnostic` (LOO Spearman ρ & MAE vs `loo_mean`, raising a red mismatch warning when `n ≥ 10` and `ρ < -0.10` or `MAE > base + 1.0`, plus offline `recommended_mode`) and `regime_shift_check` (textbook two-sample `|t| ≥ 2.0` on recent 5 vs earlier, raising an amber shift notice with a non-overwriting `recent_anchored_pred`). Contact `ts2011nirvana@qq.com` to join co-creation (send content type, continuous history availability, and whether native 2s swipe rate is available first — do **not** send raw videos, backend screenshots, or passwords upfront, and never post videos in public Issues).
- **Fair comparison with `Cheat on Content`**: [Cheat on Content](https://github.com/XBuilderLAB/cheat-on-content) predicts view performance from scripts and documents prediction logging, retrospective at T+3d, and rule updates. AI Screening Room evaluates the **first 2 seconds of finished video** (frames + audio cues) against native 24–25h organic Douyin 2s swipe rate and your recent-five average. Different tasks, inputs, and budgets — no cross-task accuracy ranking is claimed.

## Historical dev replay (13 emotion animation + 5 cross-track)

Same-day, zero-auto-retry direct-API evaluation (`2026-12-18`): the `v0.8.3` 5-lane baseline batch (4 generative = 216 + archived Decision = 72) ran `284/288` ok, `0` timeouts (benchmark `scripts/*.py` tree prefix `f2a8820a81e61166ae14`, 142/142 successful generative framework prompts match regenerated digests); `v0.8.5` added `36/36` main-18 `fw_first`/`fw_retest` calls for the centered `gemini-decision-1` 13q scorer on the same day (reusing `18/18` `bare_same_day`). Raw media is private; some historical records use `T+18h/T+20h` snapshots. **All tables below are generated verbatim from `examples/public_metrics.json` and verified by `verify_offline.py`.**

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

All 5 shipped lanes had lower 2dp first-run MAE than their bare, shrunk-bare, `local-v1`, and constant-35 baselines, **yet all 95% paired bootstrap CIs (20,000 draws, seed `34018`) vs each lane's strongest no-history baseline cross zero** (`n = 18`). For `gemini-decision-1` (`v0.8.5` 13q, `36/36` ok, reusing same-day `18/18` `bare_same_day`), the 95% CI vs shrunk bare is `[+0.436, +3.077]` and vs core last-8 recent-5 (`4.805`) is `[+0.411, +1.996]`. Doubao in the table uses benchmark tier `high` (UI defaults to `low`, not yet benchmarked on the same 18 clips). DeepSeek had 2 parse rejections (1 empty, 1 missing `r1`; `local-v1` fallback included).

### Historical research run (not shipped rank)

Archived `v0.8.3` run where `gemini-decision-1` sent an earlier **uncentered 13-question** payload (10 main + 3 shadow questions excluded from the formula, digest `f01a4250a747f0fa`, while the prior `v0.8.3–0.8.4` shipped code sent `10` questions `f53db31785749c4c`). In `v0.8.5`, this archive is superseded in the shipped leaderboard by the centered `13q` payload (`52b11f2240a00abc` / `9bb7989571529314`):

<!-- BEGIN_GEN:RESEARCH_EN -->
| Research Run (Not Shipped Rank) | Questions Digest (Research vs Shipped) | Bare / Shrunk Bare | 2dp Log 1st / Retest | 1dp Ticket 1st / Retest | 95% CI vs Shrunk Bare (2dp) | 95% CI vs Const 35 | Core 13 (raw / shrunk) | OK / Med Lat | Submitted Gate |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `gemini-decision-1` (`v1beta`, 0 out tok) | Research `13q` (`f01a4250a747f0fa`); prior v0.8.3–0.8.4 shipped `10q` (`f53db31785749c4c`, superseded by `13q` in v0.8.5) | `11.639` / `5.748` | `4.244` / `4.216` | `4.2394` / `4.2128` | `[+0.347, +2.717]` | `[-0.260, +1.772]` | `3.692` / `3.865` | `70/72` / `8.53s` | 10/10 (13q research only) |
<!-- END_GEN:RESEARCH_EN -->

*Note: 2 transient TLS EOFs occurred during retest arms (0 parse rejects). Retest Pearson $r = 0.9999$ measures repeatability, not accuracy. Its 95% CI vs shrunk bare is strictly positive (`[+0.347, +2.717]`), while its 95% CI vs constant 35 still crosses zero (`[-0.260, +1.772]`).*

### Pairwise ordering on identical comparable pairs (core 13, `|Δy| ≥ 5`, 44 pairs)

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

*Ties and missing pairs are preserved in the denominator. Pairs share 13 different clips (not independent) and were selected post-hoc by ground-truth gap; do not interpret as accuracy on two cuts of the same video.*

## Local calibration (Loop)

Unified 1dp official-ticket replay on core 13 by given release order, assuming required prior outcomes were available (`t ≥ 4`, 6 lanes × 10 trials):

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

In 100-permutation **synthetic label-shift stress tests** (`t ≥ 5`, 2dp archived summary; script not bundled), zero-shift gating averaged `0.067–0.206` pp worse across all 5 lanes, while artificial `+15 / -12` pp label shifts cut MAE by `6.60–9.85` pp.

## Offline verification

```bash
python -B -X utf8 skills/opening-2s/scripts/verify_offline.py
python -B -X utf8 -m unittest discover -s tests -v
```

Offline verification checks the managed tables, synthetic fixtures, and listed statistical invariants. Original experiments require recomputation in an authorized environment; passing does not mean every field or historical result was independently verified. Full offline tests run with stdlib + FFmpeg only (no `google-genai` required).
