"""python -m personal.batch [import|build|freeze|score|compare|pk] — run from the extracted project root."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from . import intake
from . import track as t
from . import account, feedback, live80

ALL_MODES = ("M4e", "noQ", "F1y", "HX-M5", "HX-F1", "cold")


def _safe_reason(exc: Exception) -> str:
    if isinstance(exc, ValueError):
        s = str(exc).strip()
        if re.match(r"^[\u4e00-\u9fff]", s) and len(s) <= 120 and "\\" not in s and "/" not in s:
            return s
    return type(exc).__name__


def import_cache_path(src_sha: str, mode: str) -> Path:
    suffix_map = {"F1y": ".json", "noQ": ".emb.json", "M4e": ".m4e.json", "HX-M5": ".hxm5.json", "HX-F1": ".hxf1.json"}
    t.require(mode in suffix_map, "不支持的建库模式")
    return t.DATA / "imports" / (src_sha + suffix_map[mode])


def cached_import_counts() -> dict[str, int]:
    d = t.DATA / "imports"
    if not d.is_dir():
        return {"M4e": 0, "noQ": 0, "F1y": 0, "HX-M5": 0, "HX-F1": 0}
    names = [p.name for p in d.iterdir() if p.is_file()]
    special = (".m4e.json", ".emb.json", ".hxm5.json", ".hxf1.json")
    return {
        "M4e": sum(n.endswith(".m4e.json") for n in names),
        "noQ": sum(n.endswith(".emb.json") for n in names),
        "F1y": sum(n.endswith(".json") and not n.endswith(special) for n in names),
        "HX-M5": sum(n.endswith(".hxm5.json") for n in names),
        "HX-F1": sum(n.endswith(".hxf1.json") for n in names),
    }


def _write_build_state(state: dict) -> None:
    p = t.DATA / "build_state.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf8")
    os.replace(tmp, p)


def _cached_features(cache: Path) -> dict:
    """Read optional local supplements without overwriting old imports or paid answers."""
    saved = t.load(cache)["f"]
    extra = cache.parent / "r80" / cache.name
    if not extra.exists():
        return saved
    data = t.load(extra)
    fields = data["fields"]
    t.require(data["base"] == t.m.canonical_sha256(saved) and set(fields) <= {"mem", "speech"}
              and not set(fields).intersection(saved), "本机补充特征和原缓存不匹配")
    return dict(saved, **fields)


def _supplement(cache: Path, saved: dict, current: dict, video: Path, tmp: Path) -> dict:
    """Only local work is permitted when resuming a completed import."""
    fields = {}
    if "mem" in current:
        if "mem" in saved:
            t.require(current["mem"] == saved["mem"], "首帧与原缓存不一致，请核对解码环境")
        else:
            fields["mem"] = current["mem"]
    if "e" in saved and "speech" not in saved:
        if t.ready([], "noQ", for_build=True):
            return saved
        local = t.embed_only(video, tmp, current)
        t.require(local["e"] == saved["e"], "声音向量与原缓存不一致，请核对声音模型和解码环境")
        if "speech" not in local:
            return saved
        fields["speech"] = local["speech"]
    if fields:
        extra = cache.parent / "r80" / cache.name
        t.write_once(extra, dict(recipe=t.RECIPE, base=t.m.canonical_sha256(saved), fields=fields))
    return dict(saved, **fields)


def cache_one_video(
    video: Path,
    mode: str,
    *,
    grant: bool = False,
    api_key: str | None = None,
    allow_network: bool = True,
    expected_sha256: str | None = None,
) -> dict:
    """Extract and atomically cache one video's features under personal-data/imports/ (resume-safe)."""
    t.require(mode in t.MODES, "建库模式仅支持 M4e、noQ、F1y、HX-M5 或 HX-F1")
    with tempfile.TemporaryDirectory() as tmp:
        tdp = Path(tmp)
        loc = t.m.extract_local_2s(video, tdp)
        f = t.describe_hx(video, loc) if mode in t.HX_MODES else t.describe(loc)
        if expected_sha256:
            t.require(f["src"] == str(expected_sha256).strip().lower(), "视频文件 SHA-256 与导入表记录不一致，已拦截")
        cache = import_cache_path(f["src"], mode)
        if cache.exists():
            saved = _cached_features(cache)
            t.require(all(saved[k] == f[k] for k in ("src", "op", "a", "x", "vis")), "缓存与当前原片解码不一致，请核对环境")
            if mode == "noQ":
                t.require("e" in saved, "缓存缺少声音向量")
            elif mode == "F1y":
                t.require("e" in saved and "q" in saved, "缓存缺少完整答卷或声音向量")
            elif mode == "HX-M5":
                t.require("hx" in saved, "缓存缺少戏曲 4 项视觉特征")
            elif mode == "HX-F1":
                t.require("hx" in saved and "hq" in saved and "hb" in saved, "缓存缺少戏曲 13 题观察答卷")
            _supplement(cache, saved, f, video, tdp / "local")
            return dict(src=f["src"], op=f["op"], vis=f["vis"], cached=True, called_api=False)
        if mode == "HX-M5":
            t.write_once(cache, dict(recipe=t.RECIPE, f=f))
            return dict(src=f["src"], op=f["op"], vis=f["vis"], cached=False, called_api=False)
        if mode == "HX-F1":
            t.require(allow_network is True, "已达到本次外部请求上限，已完成条目已缓存，确认续跑不会重发")
            t.require(grant is True, "未获本次授权，已停止（0 次外部请求）")
            msg = t.ready([], "HX-F1", api_key=api_key, for_build=True)
            t.require(not msg, msg)
            feat = t.complete_hx(video, tdp / "hx", f, True, api_key=api_key)
            t.write_once(cache, dict(recipe=t.RECIPE, f=feat))
            return dict(src=f["src"], op=f["op"], vis=f["vis"], cached=False, called_api=True)
        # Reuse the verified F1y vector. Fill missing Speech scores locally only.
        if mode == "noQ":
            f1_cache = import_cache_path(f["src"], "F1y")
            if f1_cache.exists():
                saved = _cached_features(f1_cache)
                if all(saved[k] == f[k] for k in ("src", "op", "a", "x", "vis")) and "e" in saved:
                    saved = _supplement(f1_cache, saved, f, video, tdp / "local")
                    feat = dict(f, e=saved["e"])
                    if "speech" in saved:
                        feat["speech"] = saved["speech"]
                    t.write_once(cache, dict(recipe=t.RECIPE, f=feat))
                    return dict(src=f["src"], op=f["op"], vis=f["vis"], cached=True, called_api=False)
        if mode == "M4e":
            t.write_once(cache, dict(recipe=t.RECIPE, f=f))
            return dict(src=f["src"], op=f["op"], vis=f["vis"], cached=False, called_api=False)
        if mode == "noQ":
            msg = t.ready([], "noQ", for_build=True)
            t.require(not msg, msg)
            feat = t.embed_only(video, tdp / "e", f)
            t.write_once(cache, dict(recipe=t.RECIPE, f=feat))
            return dict(src=f["src"], op=f["op"], vis=f["vis"], cached=False, called_api=False)
        # F1y
        t.require(allow_network is True, "已达到本次外部请求上限，已完成条目已缓存，确认续跑不会重发")
        t.require(grant is True, "未获本次授权，已停止（0 次外部请求）")
        msg = t.ready([], "F1y", api_key=api_key, for_build=True)
        t.require(not msg, msg)
        feat = t.complete(video, tdp / "c", f, True, api_key=api_key)
        t.write_once(cache, dict(recipe=t.RECIPE, f=feat))
        return dict(src=f["src"], op=f["op"], vis=f["vis"], cached=False, called_api=True)


def finalize_bank(items: list[dict], mode: str, *, window: str = "", track: str = "talk") -> dict:
    """Assemble and seal personal-data/history.json strictly from validated cached imports."""
    dst = t.DATA / "history.json"
    t.require(not dst.exists(), "已有个人库，请换用全新的解压目录")
    clean_track, mode = t.validate_track_mode(track, mode)
    t.require(isinstance(items, list) and 5 <= len(items) <= 120, "支持 5 至 120 条参照")
    rows = []
    for it in items:
        t.require(isinstance(it, dict), "建库条目格式无效")
        src = str(it.get("src") or "").strip().lower()
        t.require(bool(re.fullmatch(r"[0-9a-f]{64}", src)), "条目缺少有效 64 位原片摘要")
        y = t.value(it.get("actual_pct"), 0, 100)
        cache = import_cache_path(src, mode)
        t.require(cache.exists(), "部分条目尚未完成缓存，请先完成或续跑建库")
        feat = _cached_features(cache)
        t.require(feat.get("src") == src, "缓存摘要不匹配")
        row = dict(src=feat["src"], op=feat["op"], vis=feat["vis"], a=feat["a"], x=feat["x"], y=y)
        for field in ("mem","speech"):
            if field in feat:
                row[field]=feat[field]
        if mode in ("noQ", "F1y"):
            t.require("e" in feat, "缓存缺少声音向量")
            row["e"] = feat["e"]
        if mode == "F1y":
            t.require("q" in feat, "缓存缺少完整答卷")
            row["q"] = feat["q"]
        if mode in ("HX-M5", "HX-F1"):
            t.require("hx" in feat, "缓存缺少戏曲 4 项视觉特征")
            row["hx"] = feat["hx"]
        if mode == "HX-F1":
            t.require("hq" in feat and "hb" in feat, "缓存缺少戏曲 13 题观察答卷")
            row["hq"] = feat["hq"]
            row["hb"] = feat["hb"]
        rows.append(row)
    # Keep one coherent fallback for a partial legacy import. Do not mix old and
    # new estimators across rolling prefixes, or label an embedding-only bank r80.
    if not all("mem" in r and ("e" not in r or "speech" in r) for r in rows):
        for row in rows:
            row.pop("mem", None)
            row.pop("speech", None)
    t.validate(rows)
    clean_win = str(window or "").strip()[:120] or "user supplied historical"
    t.write_once(
        dst,
        dict(
            recipe=t.RECIPE,
            rows=rows,
            mode=mode,
            track=clean_track,
            window=clean_win,
            created=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        ),
    )
    st_file = t.DATA / "build_state.json"
    if st_file.is_file():
        st_file.unlink()
    diag = t.fit_diagnostic(rows, mode, track=clean_track)
    shift = t.regime_shift_check([r["y"] for r in rows])
    return dict(ok=True, n=len(rows), mode=mode, track=clean_track, window=clean_win, sha256=t.m.sha256_file(dst), fit_diagnostic=diag, level_shift=shift)


def records(path: Path) -> list[dict]:
    if path.suffix.lower() == ".xlsx":
        raise ValueError("检测到 XLSX 表格，请改用 python -B -m personal.batch import 表格 --videos 目录 --mode 模式 --dry-run")
    try:
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    except UnicodeDecodeError:
        raise ValueError("表格不是 UTF-8，请改用 import 子命令自动识别编码与列") from None
    if rows and set(rows[0]) != {"file", "actual_pct"}:
        raise ValueError("build 只收 file,actual_pct 两列；多列平台表请改用 import 子命令")
    t.require(bool(rows), "只收 file,actual_pct 两列")
    seen = set()
    for r in rows:
        name = r["file"]
        t.require(name and Path(name).name == name and ":" not in name and name.casefold() not in seen, "需唯一文件名")
        seen.add(name.casefold())
        r["actual_pct"] = t.value(float(r["actual_pct"]), 0, 100)
    return rows


def _run_ordered_build(
    pairs: list[tuple[Path, float]],
    mode: str,
    allow: bool,
    *,
    max_requests: int | None = None,
    window: str = "",
    track: str = "talk",
    expected_shas: list[str | None] | None = None,
) -> None:
    dst = t.DATA / "history.json"
    t.require(not dst.exists(), "已有个人库，请换用全新的解压目录")
    track, mode = t.validate_track_mode(track, mode)
    t.require(5 <= len(pairs) <= 120, "支持 5 至 120 条参照")
    if max_requests is not None:
        t.require(type(max_requests) is int and max_requests >= 0, "max_requests 须为非负整数")
    # Pre-check environment (0 API calls if missing)
    if mode in ("noQ", "F1y", "HX-F1"):
        msg = t.ready([], mode, for_build=True)
        t.require(not msg, msg)
    if mode in t.CLOUD_MODES:
        t.require(allow is True, "完整建库须加 --allow-google-per-video 明确授权（每条未缓存视频一次外部请求）")

    # P1-8: Local media/duration/SHA/duplicate-opening preflight across ALL clips BEFORE a single cloud call!
    seen_src: set[str] = set()
    seen_op: set[str] = set()
    seen_vis: set[str] = set()
    exp_list = expected_shas if (expected_shas and len(expected_shas) == len(pairs)) else [None] * len(pairs)
    for idx_pre, ((vp, _y), exp_sha) in enumerate(zip(pairs, exp_list), start=1):
        with tempfile.TemporaryDirectory() as td_pre:
            loc = t.m.extract_local_2s(vp, Path(td_pre))
            f0 = t.describe_hx(vp, loc) if mode in t.HX_MODES else t.describe(loc)
            if exp_sha:
                t.require(f0["src"] == str(exp_sha).strip().lower(), f"第 {idx_pre} 条原片 SHA-256 与表格不一致，已停止（0 次外部请求）")
            if f0["src"] in seen_src or f0["op"] in seen_op or f0["vis"] in seen_vis:
                raise ValueError("库中存在重复文件或相同开头画面，请分组后保留一条（0 次外部请求）")
            seen_src.add(f0["src"])
            seen_op.add(f0["op"])
            seen_vis.add(f0["vis"])

    done_items: list[dict] = []
    cached_n = 0
    called_n = 0
    failed_n = 0
    maybe_billed_n = 0
    total = len(pairs)
    for i, ((vp, y), exp_sha) in enumerate(zip(pairs, exp_list), start=1):
        allow_net = True if max_requests is None else (called_n < max_requests)
        try:
            res = cache_one_video(vp, mode, grant=allow, allow_network=allow_net, expected_sha256=exp_sha)
            done_items.append(dict(src=res["src"], actual_pct=y))
            if res["cached"]:
                cached_n += 1
            if res["called_api"]:
                called_n += 1
            tag = "cached" if res["cached"] else ("api_ok" if res["called_api"] else "ok")
            print(f"[{i}/{total}] {tag}", flush=True)
        except Exception as exc:
            reason = _safe_reason(exc)
            hit_cap = "请求上限" in reason
            if not hit_cap:
                failed_n += 1
                if mode in t.CLOUD_MODES:
                    maybe_billed_n += 1
            pending = total - len(done_items) - failed_n
            state = dict(
                mode=mode,
                total=total,
                completed=len(done_items),
                reused_cache=cached_n,
                api_calls_this_run=called_n,
                failed=failed_n,
                maybe_billed=maybe_billed_n,
                pending=pending,
                stopped_at=i,
                reason=reason,
                updated=datetime.datetime.now(datetime.timezone.utc).isoformat(),
            )
            _write_build_state(state)
            print(json.dumps(state, ensure_ascii=False), file=sys.stderr)
            raise ValueError(
                f"建库在第 {i} 条中断：已完成 {len(done_items)}（复用缓存 {cached_n}）、失败 {failed_n}（可能已计费 {maybe_billed_n}）、待处理 {pending}。原因：{reason}"
            ) from None

    fin = finalize_bank(done_items, mode, window=window, track=track)
    print(f"本机历史库已保存 {fin['n']} {mode}（赛道 {track}，复用缓存 {cached_n}，本轮外部请求 {called_n}）")
    if fin["fit_diagnostic"].get("message"):
        print("自检：", fin["fit_diagnostic"]["message"])
    if fin["level_shift"].get("shifted") and fin["level_shift"].get("message"):
        print("水位提示：", fin["level_shift"]["message"])


def build(table: Path, mode: str, allow: bool, *, max_requests: int | None = None, window: str = "", track: str = "talk") -> None:
    recs = records(table)
    pairs: list[tuple[Path, float]] = []
    for r in recs:
        v = table.parent / r["file"]
        t.require(v.is_file() and not v.is_symlink() and v.resolve().parent == table.resolve().parent, "视频文件不存在或越界")
        pairs.append((v, float(r["actual_pct"])))
    _run_ordered_build(pairs, mode, allow, max_requests=max_requests, window=window, track=track)


def import_archive(
    table: Path,
    videos_dir: Path,
    mode: str,
    allow: bool,
    *,
    dry_run: bool = False,
    sheet: str | None = None,
    unit_mode: str = "auto",
    confirm_order: bool = False,
    allow_same_timestamp: bool = False,
    skip_missing_video: bool = False,
    skip_zero_placeholder: bool = False,
    max_requests: int | None = None,
    window: str = "",
    track: str = "talk",
) -> dict:
    root = videos_dir.resolve(strict=True)
    vids = intake.scan_video_dir(root)
    plan = intake.plan_intake(
        table.read_bytes(),
        table.name,
        vids,
        sheet=sheet,
        unit_mode=unit_mode,
        confirm_order=confirm_order,
        allow_same_timestamp=allow_same_timestamp,
        skip_missing_video=skip_missing_video,
        skip_zero_placeholder=skip_zero_placeholder,
        root_dir=root,
    )
    summary = {
        k: plan[k]
        for k in (
            "table_name", "selected_sheet", "sheets", "detected_columns", "unit",
            "order_basis", "reordered_by_time", "time_needs_confirm",
            "total_table_rows", "total_videos_found", "ready_count", "blocking_count",
            "excluded_missing_count", "excluded_zero_count", "missing_video_count", "zero_placeholder_count",
            "ok_to_build", "blocking_reasons",
        )
    }
    summary["track"] = track
    summary["mode"] = mode
    summary["unmatched_videos_count"] = len(plan["unmatched_videos"])
    if dry_run:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return plan
    if not plan["ok_to_build"]:
        print(json.dumps(summary, ensure_ascii=False, indent=2), file=sys.stderr)
        raise ValueError("导入预检未通过（0 次外部请求），请先处理上述缺口或歧义")
    track, mode = t.validate_track_mode(track, mode)
    pairs = []
    exp_shas: list[str | None] = []
    for row in plan["rows"]:
        if row["include"] and row["video_rel"] is not None:
            vp = (root / row["video_rel"]).resolve()
            t.require(vp.is_file() and not vp.is_symlink() and vp.is_relative_to(root), "视频路径越界")
            pairs.append((vp, float(row["actual_pct"])))
            exp_shas.append(row.get("expected_sha256"))
    _run_ordered_build(pairs, mode, allow, max_requests=max_requests, window=window, track=track, expected_shas=exp_shas)
    return plan


def cold(src: Path) -> dict:
    with tempfile.TemporaryDirectory() as d:
        cmd = [
            sys.executable, "-B", "-S", "-X", "utf8",
            str(t.DIR.parent / "skills/opening-2s/scripts/opening.py"),
            "--db", str(Path(d) / "empty.sqlite"), "--series", "frozen", "predict", str(src.resolve()), "--preview",
        ]
        result = subprocess.run(cmd, check=True, capture_output=True, timeout=120)
        r = json.loads(result.stdout)
        t.require(r["prior_n"] == 0)
        return dict(mode="local-v1", pred=t.value(r["jump_2s_pct"], 0, 100), n=0, opening=r["opening"])


def _batch_snapshot(meta: dict, modes: list[str]) -> dict:
    """Pin the actual training rows and all known outcomes, including rows over the cap."""
    refs = meta["rows"]
    bank = t.m.canonical_sha256(refs)
    scope = feedback._scope(meta, bank)
    with feedback._journal(False) as db:
        records, _ = feedback._history(db, scope)
    excluded = {(k, r[k]) for r in records.values() if r["status"] == "settled"
                for k in ("src", "op", "vis")}
    signatures = {}
    row_ids = set()
    for mode in modes:
        feedback.check_mode(meta, mode)
        enhanced = meta["track"] != "other" and account.available(refs, mode)
        train = refs + live80.settled(meta, mode) if enhanced else refs
        signatures[mode] = t.m.canonical_sha256([account.RECIPE, meta["track"], train]) if enhanced else None
        row_ids.add(t.m.canonical_sha256([[r["src"], r["op"], r["y"]] for r in train]))
    t.require(len(row_ids) == 1, "不同模式实际使用的参照组不同，请分别比较。")
    return dict(bank=bank, scope=scope, signatures=signatures, rows_sha=row_ids.pop(), excluded=excluded)


def _batch_ticket(meta: dict, snapshot: dict, result: dict, mode: str, source: str) -> float:
    t.require(result.get("historical") is False, "库内旧片不能作为新片比较")
    t.require(result["mode"] == mode and result["bank_sha"] == snapshot["bank"]
              and result.get("scope_sha", snapshot["scope"]) == snapshot["scope"],
              "票据与当前库或赛道不一致")
    ticket = feedback._ticket(meta, result)
    t.require(not any((k, ticket[k]) in snapshot["excluded"] for k in ("src", "op", "vis")),
              "已结算作品不能参加新片比较")
    t.require(ticket.get("reference_sha") == result.get("reference_sha") == snapshot["signatures"][mode],
              "票据所用参照组已变化，请使用同一批次的候选")
    t.require(ticket["src"] == source, "试映时原片内容发生变化")
    return feedback.ranking_score(ticket)


def _preflight_candidate(snapshot: dict, video: Path, source: str, cloud: bool) -> None:
    known = snapshot["excluded"]
    t.require(("src", source) not in known, "已结算作品不能参加新片比较")
    if cloud and known:
        # A remuxed settled clip must be excluded before a potentially billable request.
        with tempfile.TemporaryDirectory() as tmp:
            loc = t.m.extract_local_2s(video, Path(tmp))
        t.require(loc["source_sha256"] == source, "取样期间文件变化")
        t.require(("op", loc["opening_sha256"]) not in known and ("vis", loc["video_sha16"]) not in known,
                  "已结算开头不能参加新片比较")


def _check_snapshot(snapshot: dict, modes: list[str]) -> None:
    t.require(snapshot == _batch_snapshot(t.bank_meta(), modes), "比较期间参照库或结算记录变化，本批未采用")


def freeze(folder: Path, mode: str, allow: bool) -> None:
    dst = t.DATA / ("freeze-" + mode + ".json")
    t.require(not dst.exists(), "已封存，禁止覆盖。新批次请用独立目录")
    if mode in t.CLOUD_MODES:
        t.require(allow, "完整模式需逐批授权")
    files = sorted(f for f in folder.iterdir() if f.suffix.lower() in (".mp4", ".mov", ".webm", ".mkv") and f.is_file() and not f.is_symlink())
    t.require(files, "未找到视频，测试目录只能放待测作品")
    meta = t.bank_meta() if mode != "cold" else dict(rows=[], window="", track="")
    refs = meta["rows"]
    snapshot = None
    if mode != "cold":
        t.require(len(refs) >= 5, "同号个人库不足。新作者请单独运行 cold")
        snapshot = _batch_snapshot(meta, [mode])
        if mode in ("noQ", "F1y", "HX-M5", "HX-F1"):
            msg = t.ready(refs, mode)
            t.require(not msg, msg)
    rows = []
    seen = set()
    ids = set()
    for i, f in enumerate(files):
        rec: dict = dict(file=f.name, source=t.m.sha256_file(f))
        try:
            if mode == "cold":
                out = cold(f)
            else:
                t.require(not any(rec["source"] == r["src"] for r in refs), "与历史参照原件重复")
                _preflight_candidate(snapshot, f, rec["source"], mode in t.CLOUD_MODES)
                out = t.submit(f, refs, mode, allow, meta=meta)
                _batch_ticket(meta, snapshot, out, mode, rec["source"])
                out = dict(out, opening=out["op"])
            t.require(out["opening"] not in seen and rec["source"] not in ids, "重复开头")
            t.require(rec["source"] == t.m.sha256_file(f), "取样期间文件变化")
            seen.add(out["opening"])
            ids.add(rec["source"])
            rec.update(pred=out["pred"], opening=out["opening"], status="ok")
        except Exception as exc:
            rec.update(status="excluded_or_failed", reason=_safe_reason(exc))
        rows.append(rec)
        print(i + 1, rec["status"], flush=True)
    if snapshot:
        _check_snapshot(snapshot, [mode])
    t.write_once(
        dst,
        dict(
            recipe=t.RECIPE,
            rows=rows,
            mode=mode,
            track=meta.get("track", ""),
            window=meta.get("window", ""),
            bank=t.m.canonical_sha256(refs),
            bank_rows_sha=snapshot["rows_sha"] if snapshot else "",
            reference_sha=snapshot["signatures"][mode] if snapshot else None,
            scope_sha=snapshot["scope"] if snapshot else None,
            created=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        ),
    )
    print("已封存，成功", len(seen), "失败", len(files) - len(seen), "总计", len(files), "SHA-256", t.m.sha256_file(dst))


def _maybe_quartets(pairs: list[tuple[float, float]]) -> dict | None:
    if not (4 <= len(pairs) <= 48):
        return None
    scripts = str(t.DIR.parent / "skills/opening-2s/scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import rank4 as r4_mod
    return r4_mod.evaluate_quartets(pairs)


def score(table: Path, mode: str) -> None:
    p = t.DATA / ("freeze-" + mode + ".json")
    data = t.load(p)
    actual = {r["file"]: r["actual_pct"] for r in records(table)}
    t.require(data["mode"] == mode and set(actual) == {r["file"] for r in data["rows"]}, "开奖清单与封存文件无法一一对应")
    diffs = []
    signed = []
    base = []
    pairs: list[tuple[float, float]] = []
    reasons: Counter[str] = Counter()
    for r in data["rows"]:
        if r["status"] == "ok":
            y = actual[r["file"]]
            pr = float(r["pred"])
            diffs.append(abs(pr - y))
            signed.append(pr - y)
            base.append(abs(35.0 - y))
            pairs.append((pr, y))
        else:
            reasons[str(r.get("reason") or "unknown")] += 1
    t.require(diffs, "无可评分片段")
    ref_mean_mae = None
    bank_recent5_mae = None
    if mode != "cold":
        try:
            refs = t.bank()
            if refs and t.m.canonical_sha256(refs) == data["bank"]:
                rm = t.mean(r["y"] for r in refs)
                ref_mean_mae = round(t.mean(abs(rm - y) for _, y in pairs), 6)
                if len(refs) >= 5:
                    r5 = t.mean(r["y"] for r in refs[-5:])
                    bank_recent5_mae = round(t.mean(abs(r5 - y) for _, y in pairs), 6)
        except Exception:
            pass
    result = dict(
        recipe=t.RECIPE,
        mode=mode,
        freeze_sha=t.m.sha256_file(p),
        label_sha=t.m.sha256_file(table),
        n=len(diffs),
        failed=len(actual) - len(diffs),
        total=len(actual),
        failure_reasons=dict(reasons),
        mae=round(t.mean(diffs), 6),
        bias=round(t.mean(signed), 6),
        max_err=round(max(diffs), 6),
        constant35=round(t.mean(base), 6),
        ref_mean_mae=ref_mean_mae,
        bank_recent5_mae=bank_recent5_mae,
        within3=sum(d <= 3.0 for d in diffs),
        quartet_eval=_maybe_quartets(pairs),
    )
    t.write_once(t.DATA / ("score-" + mode + ".json"), result)
    print(json.dumps(result, ensure_ascii=False))


def compare(table: Path, mode_a: str, mode_b: str, *, allow_cross_bank: bool = False) -> None:
    """Paired primary gate on shared ok clips: mean(|pred_a - y| - |pred_b - y|) + W-L-T + denominator failures."""
    t.require(mode_a != mode_b, "对比的两种模式不能相同")
    pa = t.DATA / ("freeze-" + mode_a + ".json")
    pb = t.DATA / ("freeze-" + mode_b + ".json")
    da = t.load(pa)
    db = t.load(pb)
    # P1-9: Require identical reference bank rows & window by default (allow explicit --allow-cross-bank with warning)
    key_a = da.get("bank_rows_sha") or da.get("bank") or ""
    key_b = db.get("bank_rows_sha") or db.get("bank") or ""
    same_bank = (key_a == key_b and da.get("window", "") == db.get("window", "")
                 and da.get("track", "") == db.get("track", ""))
    if not same_bank and not allow_cross_bank:
        raise ValueError("两份封存来自不同参照库或统计窗口，默认拒绝主比较（如需跨库对照请显式加 --allow-cross-bank）")
    actual = {r["file"]: r["actual_pct"] for r in records(table)}
    ra = {r["file"]: r for r in da["rows"]}
    rb = {r["file"]: r for r in db["rows"]}
    t.require(set(actual) == set(ra) == set(rb), "开奖清单与两份封存文件集合不一致")
    diffs_a = []
    diffs_b = []
    base35 = []
    pairs_a: list[tuple[float, float]] = []
    pairs_b: list[tuple[float, float]] = []
    win = loss = tie = 0
    only_a_fail = only_b_fail = both_fail = 0
    for fn, y in actual.items():
        xa, xb = ra[fn], rb[fn]
        t.require(xa["source"] == xb["source"], "两份封存中同名原片摘要不一致")
        ok_a = xa["status"] == "ok"
        ok_b = xb["status"] == "ok"
        if not ok_a and not ok_b:
            both_fail += 1
            continue
        if not ok_a:
            only_a_fail += 1
            continue
        if not ok_b:
            only_b_fail += 1
            continue
        ea = abs(float(xa["pred"]) - y)
        eb = abs(float(xb["pred"]) - y)
        diffs_a.append(ea)
        diffs_b.append(eb)
        base35.append(abs(35.0 - y))
        pairs_a.append((float(xa["pred"]), y))
        pairs_b.append((float(xb["pred"]), y))
        if ea < eb - 1e-12:
            win += 1
        elif eb < ea - 1e-12:
            loss += 1
        else:
            tie += 1
    t.require(diffs_a, "两份封存没有共同成功的可比片段")
    paired = [ea - eb for ea, eb in zip(diffs_a, diffs_b)]
    result = dict(
        recipe=t.RECIPE,
        mode_a=mode_a,
        mode_b=mode_b,
        cross_bank=not same_bank,
        causal_attribution_allowed=same_bank,
        freeze_a_sha=t.m.sha256_file(pa),
        freeze_b_sha=t.m.sha256_file(pb),
        label_sha=t.m.sha256_file(table),
        shared_n=len(diffs_a),
        total_n=len(actual),
        only_a_failed=only_a_fail,
        only_b_failed=only_b_fail,
        both_failed=both_fail,
        mae_a=round(t.mean(diffs_a), 6),
        mae_b=round(t.mean(diffs_b), 6),
        paired_diff_a_minus_b=round(t.mean(paired), 6),
        wlt_a_vs_b=dict(win=win, loss=loss, tie=tie),
        within3_a=sum(d <= 3.0 for d in diffs_a),
        within3_b=sum(d <= 3.0 for d in diffs_b),
        constant35_mae=round(t.mean(base35), 6),
        quartet_a=_maybe_quartets(pairs_a),
        quartet_b=_maybe_quartets(pairs_b),
        note="paired_diff_a_minus_b 为负表示 mode_a 平均绝对误差更小；失败条目单独保留在分母统计中。",
    )
    t.write_once(t.DATA / f"compare-{mode_a}-vs-{mode_b}.json", result)
    print(json.dumps(result, ensure_ascii=False))


def pk(folder: Path, modes: list[str], allow: bool, risk_margin: float, best_margin: float) -> None:
    t.require(modes and all(md in t.MODES for md in modes), "pk 模式仅支持 M4e,noQ,F1y,HX-M5,HX-F1")
    if any(md in t.CLOUD_MODES for md in modes):
        t.require(allow, "包含云端量表的 PK 需显式传 --allow-google-per-video")
    files = sorted(f for f in folder.iterdir() if f.suffix.lower() in (".mp4", ".mov", ".webm", ".mkv") and f.is_file() and not f.is_symlink())
    t.require(2 <= len(files) <= 8, "PK 目录需包含 2 至 8 条候选视频")
    meta = t.bank_meta()
    refs = meta["rows"]
    t.require(len(refs) >= 5, "同号个人库不足（至少 5 条）")
    snapshot = _batch_snapshot(meta, modes)
    cands = []
    predictions = {}
    for f in files:
        sc = {}
        op_hex = None
        predictions[f.name] = {}
        source = t.m.sha256_file(f)
        _preflight_candidate(snapshot, f, source, any(md in t.CLOUD_MODES for md in modes))
        for md in modes:
            res = t.submit(f, refs, md, allow and md in t.CLOUD_MODES, meta=meta)
            sc[md] = _batch_ticket(meta, snapshot, res, md, source)
            predictions[f.name][md] = res["pred"]
            t.require(op_hex is None or res["op"] == op_hex, "各模式开头指纹不一致")
            op_hex = res["op"]
        t.require(source == t.m.sha256_file(f), "取样期间文件变化")
        cands.append(dict(id=f.name, op=op_hex, scores=sc))
    _check_snapshot(snapshot, modes)
    result = t.dual_head_pk(cands, risk_margin_pp=risk_margin, best_margin_pp=best_margin,
                            track=meta["track"], bank_sha=snapshot["bank"])
    result.update(ranking_basis="raw", ticket_predictions_pct=predictions,
                  ranking_note="按原始分数排序，票面跳出率估计另列在 ticket_predictions_pct，原票保持不变。")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("action", choices=["import", "build", "freeze", "score", "compare", "pk"])
    a.add_argument("input", type=Path)
    a.add_argument("--videos", type=Path, default=None, help="import 时的视频根目录（默认同表格目录）")
    a.add_argument("--sheet", default=None, help="import 时指定 XLSX 工作表名")
    a.add_argument("--unit", choices=["auto", "percent", "decimal"], default="auto", help="import 跳出率单位（默认 auto）")
    a.add_argument("--confirm-order", action="store_true", help="无发布时间列时确认原表已按发布时间升序排列")
    a.add_argument("--allow-same-timestamp", action="store_true", help="允许不同行具有完全相同的发布时间")
    a.add_argument("--skip-missing-video", action="store_true", help="import 显式忽略缺少本地视频文件的行（如自见作品），并在回执中透明计数")
    a.add_argument("--skip-zero-placeholder", action="store_true", help="import 显式忽略待核异常零值行（2s 为 0 且有播放或 5s 为 0）")
    a.add_argument("--allow-cross-bank", action="store_true", help="compare 允许跨不同参照库对比（结果单独标记，不归因于单一公式）")
    a.add_argument("--track", choices=list(t.VALID_TRACKS), default="talk", help="内容赛道（talk/huaguxi/lifestyle/other，默认 talk）")
    a.add_argument("--dry-run", action="store_true", help="import 仅输出配对预检结果，0 次模型调用、不建库")
    a.add_argument("--max-requests", type=int, default=None, help="本轮 F1y 最大新增外部请求上限（超限自动暂停并保留缓存）")
    a.add_argument("--window", default="", help="可选：标注历史数据取数窗口（如 24-25h 自然流 / 历史晚期快照）")
    a.add_argument("--mode", choices=list(ALL_MODES), default=None, help="主模式（import/build/freeze/score/compare 必填）")
    a.add_argument("--vs", choices=list(ALL_MODES), default="M4e", help="compare 对照模式（默认 M4e）")
    a.add_argument("--modes", default="M4e,noQ", help="pk 模式列表，逗号分隔（默认 M4e,noQ）")
    a.add_argument("--risk-margin", type=float, default=1.5, help="pk 排雷头最小差距（百分点，默认 1.5）")
    a.add_argument("--best-margin", type=float, default=1.5, help="pk 挑优头最小差距（百分点，默认 1.5）")
    a.add_argument("--allow-google-per-video", action="store_true", help="本批每条允许向 Google 发送开头两秒声画及三张图，可能计费")
    b = a.parse_args()
    try:
        if b.action == "pk":
            ms = [x.strip() for x in b.modes.split(",") if x.strip()]
            pk(b.input, ms, b.allow_google_per_video, b.risk_margin, b.best_margin)
        elif b.action == "import":
            md = b.mode or t.TRACKS[b.track]["default_mode"]
            t.require(md != "cold", "import 不支持 cold")
            import_archive(
                b.input,
                b.videos or b.input.parent,
                md,
                b.allow_google_per_video,
                dry_run=b.dry_run,
                sheet=b.sheet,
                unit_mode=b.unit,
                confirm_order=b.confirm_order,
                allow_same_timestamp=b.allow_same_timestamp,
                skip_missing_video=b.skip_missing_video,
                skip_zero_placeholder=b.skip_zero_placeholder,
                max_requests=b.max_requests,
                window=b.window,
                track=b.track,
            )
        else:
            t.require(bool(b.mode), "请指定 --mode")
            if b.action == "score":
                score(b.input, b.mode)
            elif b.action == "compare":
                compare(b.input, b.mode, b.vs, allow_cross_bank=b.allow_cross_bank)
            elif b.action == "build":
                t.require(b.mode != "cold", "建库不支持 cold")
                build(b.input, b.mode, b.allow_google_per_video, max_requests=b.max_requests, window=b.window, track=b.track)
            else:
                freeze(b.input, b.mode, b.allow_google_per_video)
    except Exception as e:
        print("未完成，请核对输入与历史目录。", _safe_reason(e), file=sys.stderr)
        sys.exit(2)
