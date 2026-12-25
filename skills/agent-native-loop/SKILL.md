---
name: agent-native-loop
description: Use when a creator runs a multimodal Coding Agent (Antigravity Gemini, Claude Code, Codex) and wants to drive Shine Audience Lab locally with native video+audio perception and ZERO extra REST API key — covering strict <2s/<5s slicing, 0-2s shortboard diagnosis, 2-5s continuity, order-swapped 0-5s PK, AI Shot-Revision Brief, and 24h loop ledger calibration.
---

# Shine Agent-Native Multimodal Loop (`agent_bridge.py`)

Drive the entire **Shine Audience Lab** engine directly from your native multimodal Agent (e.g., Antigravity Gemini with built-in video+audio vision) — **zero extra `GEMINI_API_KEY` or `ARK_API_KEY` required**, while preserving every anti-cheat guard:

- Physical `<2.000s` & `<5.000s` FFmpeg truncation with aligned audio and stripped metadata (zero tail leakage);
- 0-memory subagent isolation (strictly blind to script, creator notes, or past metrics);
- Separate `provenance="agent_native_sealed"` & `tier="tier3_agent_native"` ledger isolation (never contaminates REST API `server_sealed` tickets);
- Identical barrel-effect 0–2s shortboard detector, 2–5s continuity gate, order-swapped 0–5s PK combiner, and 4-part AI Shot-Revision Brief.

## 4-Step Workflow

### Step 1 · Physically Slice Neutral `<2s` & `<5s` Clips
```bash
python -B -X utf8 agent_bridge.py slice /path/to/video.mp4 --out-dir ./tmp_slice
```
Outputs `clip_2s.mp4`, `clip_5s.mp4`, and `manifest.json` (containing `opening_sha16`, `source_has_audio`, and exact `prompt_2s` / `prompt_5s`).

### Step 2 · Run 0-Memory Native Multimodal Judge on `clip_2s.mp4` & `clip_5s.mp4`
- Spawn a **fresh 0-memory subagent** with ONLY `clip_2s.mp4` and `manifest.prompt_2s` → save its strict JSON to `eval_2s.json`.
- Spawn a **separate 0-memory subagent** with ONLY `clip_5s.mp4` and `manifest.prompt_5s` → save its strict JSON to `eval_5s.json`.
- Never reveal file names, views, or creator intent to the judge subagent.

### Step 3 · Feed Into Shine Engine (`score-2s`, `score-5s`, or `pk-5s-combine`)
```bash
# Single-clip 0-2s shortboard + loop prediction (add --seal before publishing, or --import-actual 33.67 for past clips)
python -B -X utf8 agent_bridge.py score-2s --manifest ./tmp_slice/manifest.json --eval-json ./eval_2s.json --out ./res_2s.json

# 2-5s continuity + unified 0-2s & 2-5s AI Shot-Revision Brief (inherits track from res_2s.json)
python -B -X utf8 agent_bridge.py score-5s --manifest ./tmp_slice/manifest.json --eval-json ./eval_5s.json --score-2s-out ./res_2s.json

# Generate exact swapped-order 0-5s PK prompts (A->B and B->A) for two 0-memory subagents
python -B -X utf8 agent_bridge.py pk-5s-prompt --a-manifest ./a/manifest.json --b-manifest ./b/manifest.json

# Combine the two independent swapped-order 0-5s native Agent PK evaluations
python -B -X utf8 agent_bridge.py pk-5s-combine --a-id A --b-id B --a-manifest ./a/manifest.json --b-manifest ./b/manifest.json --fwd-json ./pk_ab.json --rev-json ./pk_ba.json
```

### Step 4 · Reconcile After Publishing (Strict 24–25h Window, Explicit Observation Clock Required)
```bash
python -B -X utf8 agent_bridge.py status
python -B -X utf8 agent_bridge.py settle --ticket-id <AGENT_TICKET_ID> --actual-pct 34.2 --actual-5s-pct 48.5 --published-at-epoch <PUB_TS> --observed-at-epoch <OBS_TS>
```
> Note: `agent_bridge.py settle` ONLY settles `provenance=agent_native_sealed` tickets (it refuses to touch web `server_sealed` tickets) and requires an explicit `--observed-at-epoch` (backend screenshot/export clock) to settle inside the `[24.0, 25.0]` hour official window.
