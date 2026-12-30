"""Zero-dependency Douyin retention curve locator & two-cut anti-cheat comparator (v0.5).

100% Python standard library (zipfile + xml.etree.ElementTree + csv).
Post-publish curve inspection is strictly separated from pre-launch prediction ledgers:
it never mutates SQLite history and never fabricates peer comparisons when absent.
"""
from __future__ import annotations

import csv
import io
import json
import math
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

EXCESS_DROP_THRESHOLD_PP = 1.0
LATER_WATCHPOINT_THRESHOLD_PP = 3.0
MAX_TABLE_BYTES = 10 * 1024 * 1024
MAX_XLSX_MEMBER_BYTES = 8 * 1024 * 1024
# Same 16×64×36 grayscale opening samples as media.inspect_opening.
# Mean abs gray delta below this is treated as "picture nearly unchanged".
OPENING_GRAY_NEARLY_SAME_MAD = 2.0
_OPENING_GRAY_SIZE = 64 * 36
_OPENING_GRAY_FRAMES = 16

_TIME_EXACT_HEADERS = ("时间", "时刻", "时间点", "秒", "秒数", "time", "sec", "second", "seconds", "timestamp")
_TIME_HEADERS = ("时间", "时刻", "秒", "time", "sec", "second", "seconds")
_TIME_EXCLUDE_SUBSTR = ("跳出", "完播", "率", "留存", "人数", "播放", "pct", "rate", "jump", "drop", "retain")
_RET_HEADERS = ("留存", "留存率", "当前作品", "本作品", "retention", "retention_pct")
_PEER_HEADERS = ("同类作品", "同类", "同类平均", "大盘", "peer", "peer_pct", "benchmark")


def _parse_time_s(raw: str) -> float | None:
    s = str(raw or "").strip()
    if not s:
        return None
    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\.(\d+))?", s)
    if m:
        a, b, c, frac = m.group(1), m.group(2), m.group(3), m.group(4)
        base = int(a) * 3600 + int(b) * 60 + int(c) if c is not None else int(a) * 60 + int(b)
        return float(base) + (float("0." + frac) if frac else 0.0)
    m2 = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*(?:s|sec|秒)?", s, re.IGNORECASE)
    if m2:
        val = float(m2.group(1))
        return val if math.isfinite(val) and val >= 0 else None
    return None


def _parse_pct(raw: str, *, is_excel_numeric: bool = False) -> float | None:
    s = str(raw or "").strip()
    if not s or s in ("-", "--", "—", "N/A", "null", "None"):
        return None
    has_pct = s.endswith("%")
    num_str = s[:-1].strip() if has_pct else s
    try:
        val = float(num_str)
    except ValueError:
        return None
    if not math.isfinite(val):
        return None
    if not has_pct and is_excel_numeric and 0.0 <= val <= 1.0001:
        val *= 100.0
    if 0.0 <= val <= 100.5:
        return min(100.0, max(0.0, val))
    return None


def _col_index(cell_ref: str) -> int:
    col = "".join(ch for ch in cell_ref if ch.isalpha()).upper()
    idx = 0
    for ch in col:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _read_xlsx_sheets(data: bytes) -> dict[str, list[list[tuple[str, bool]]]]:
    """Read sheets as rows of (text_value, is_numeric_cell) using stdlib only."""
    if len(data) > MAX_TABLE_BYTES:
        raise ValueError("表格文件过大（上限 10 MiB）。")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("无法读取 .xlsx 文件，请确认是抖音后台导出的有效 Excel 文件。") from None

    with zf:
        def read_member(name: str) -> bytes:
            info = zf.getinfo(name)
            if info.file_size > MAX_XLSX_MEMBER_BYTES:
                raise ValueError("Excel 内容过大，已拒绝解析。")
            return zf.read(info)

        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(read_member("xl/sharedStrings.xml"))
            for si in root.iter():
                if si.tag.endswith("}si") or si.tag == "si":
                    parts = [t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"]
                    shared.append("".join(parts))

        # Map rId -> target path
        rel_map: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in zf.namelist():
            rroot = ET.fromstring(read_member("xl/_rels/workbook.xml.rels"))
            for rel in rroot.iter():
                if rel.tag.endswith("}Relationship") or rel.tag == "Relationship":
                    rid = rel.attrib.get("Id", "")
                    tgt = rel.attrib.get("Target", "").lstrip("/")
                    if tgt and not tgt.startswith("xl/"):
                        tgt = "xl/" + tgt
                    if rid and tgt:
                        rel_map[rid] = tgt

        sheet_targets: list[tuple[str, str]] = []
        if "xl/workbook.xml" in zf.namelist():
            wroot = ET.fromstring(read_member("xl/workbook.xml"))
            for sh in wroot.iter():
                if sh.tag.endswith("}sheet") or sh.tag == "sheet":
                    sname = sh.attrib.get("name", "Sheet")
                    rid = ""
                    for k, v in sh.attrib.items():
                        if k.endswith("}id") or k == "id":
                            rid = v
                            break
                    tgt = rel_map.get(rid, "")
                    if tgt and tgt in zf.namelist():
                        sheet_targets.append((sname, tgt))
        if not sheet_targets:
            for nm in sorted(zf.namelist()):
                if nm.startswith("xl/worksheets/sheet") and nm.endswith(".xml"):
                    sheet_targets.append((nm, nm))

        out: dict[str, list[list[tuple[str, bool]]]] = {}
        for sname, tgt in sheet_targets:
            sroot = ET.fromstring(read_member(tgt))
            rows: list[list[tuple[str, bool]]] = []
            for row_el in sroot.iter():
                if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                    continue
                row_vals: dict[int, tuple[str, bool]] = {}
                next_col = 0
                for c_el in row_el:
                    if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                        continue
                    ref = c_el.attrib.get("r", "")
                    col_i = _col_index(ref) if ref else next_col
                    next_col = col_i + 1
                    ctype = c_el.attrib.get("t", "")
                    val_text = ""
                    is_num = False
                    if ctype == "s":
                        v_el = next((x for x in c_el if x.tag.endswith("}v") or x.tag == "v"), None)
                        if v_el is not None and v_el.text is not None:
                            idx = int(v_el.text.strip())
                            val_text = shared[idx] if 0 <= idx < len(shared) else ""
                    elif ctype == "inlineStr":
                        val_text = "".join(t.text or "" for t in c_el.iter() if t.tag.endswith("}t") or t.tag == "t")
                    elif ctype in ("str", "b", "e"):
                        v_el = next((x for x in c_el if x.tag.endswith("}v") or x.tag == "v"), None)
                        val_text = (v_el.text or "") if v_el is not None else ""
                    else:
                        v_el = next((x for x in c_el if x.tag.endswith("}v") or x.tag == "v"), None)
                        if v_el is not None and v_el.text is not None:
                            val_text = v_el.text.strip()
                            is_num = True
                    row_vals[col_i] = (val_text, is_num)
                if row_vals:
                    max_c = max(row_vals.keys())
                    rows.append([row_vals.get(i, ("", False)) for i in range(max_c + 1)])
            out[sname] = rows
        return out


def _read_csv_rows(data: bytes) -> list[list[tuple[str, bool]]]:
    if len(data) > MAX_TABLE_BYTES:
        raise ValueError("CSV 文件过大（上限 10 MiB）。")
    text = None
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("无法识别 CSV 编码，请导出为 UTF-8 或直接上传抖音原始 .xlsx 文件。")
    reader = csv.reader(io.StringIO(text))
    return [[(cell.strip(), False) for cell in row] for row in reader if any(c.strip() for c in row)]


def _match_header(cell: str, candidates: tuple[str, ...]) -> bool:
    c = re.sub(r"\s+", "", str(cell or "")).lower()
    if not c:
        return False
    return any(k in c for k in candidates)


def _is_time_header(cell: str, *, exact_only: bool = False) -> bool:
    c = re.sub(r"\s+", "", str(cell or "")).lower()
    if not c or any(ex in c for ex in _TIME_EXCLUDE_SUBSTR):
        return False
    if c in _TIME_EXACT_HEADERS:
        return True
    return (not exact_only) and any(k in c for k in _TIME_HEADERS)


def _should_scale_unit_ratio(raw_cells: list[str]) -> bool:
    """Detect decimal ratio columns (e.g. 1.00, 0.86, 0.75 without '%') to convert to 0–100."""
    vals: list[float] = []
    for raw in raw_cells:
        s = str(raw or "").strip()
        if not s or s in ("-", "--", "—", "N/A", "null", "None"):
            continue
        if s.endswith("%"):
            return False
        try:
            v = float(s)
        except ValueError:
            continue
        if not math.isfinite(v):
            return False
        if v < 0.0 or v > 1.0001:
            return False
        vals.append(v)
    return len(vals) >= 2 and any(0.0 < v < 1.0 for v in vals)


def _extract_curve_from_rows(
    rows: list[list[tuple[str, bool]]],
    *,
    is_xlsx: bool,
) -> tuple[list[dict], bool] | None:
    """Locate header row and parse (sec, retention_pct, peer_pct?) points."""
    header_idx = None
    t_col = r_col = p_col = None
    for idx, row in enumerate(rows[:15]):
        tc = rc = pc = None
        for ci, (txt, _) in enumerate(row):
            if _is_time_header(txt, exact_only=True):
                tc = ci
                break
        if tc is None:
            for ci, (txt, _) in enumerate(row):
                if _is_time_header(txt, exact_only=False):
                    tc = ci
                    break
        for ci, (txt, _) in enumerate(row):
            if ci == tc:
                continue
            if pc is None and _match_header(txt, _PEER_HEADERS):
                pc = ci
            elif rc is None and _match_header(txt, _RET_HEADERS):
                rc = ci
        if tc is not None and rc is not None:
            header_idx = idx
            t_col, r_col, p_col = tc, rc, pc
            break

    if header_idx is None or t_col is None or r_col is None:
        return None

    data_rows = rows[header_idx + 1 :]
    scale_r = _should_scale_unit_ratio([row[r_col][0] for row in data_rows if r_col < len(row)])
    scale_p = p_col is not None and _should_scale_unit_ratio([row[p_col][0] for row in data_rows if p_col < len(row)])

    points: list[dict] = []
    has_peer = False
    seen_t: set[float] = set()
    for row in data_rows:
        if max(t_col, r_col) >= len(row):
            continue
        t_raw, _ = row[t_col]
        r_raw, r_num = row[r_col]
        t_val = _parse_time_s(t_raw)
        r_val = _parse_pct(r_raw, is_excel_numeric=(scale_r or (is_xlsx and r_num)))
        if t_val is None or r_val is None:
            continue
        if t_val in seen_t:
            continue
        seen_t.add(t_val)
        p_val = None
        if p_col is not None and p_col < len(row):
            p_raw, p_num = row[p_col]
            p_val = _parse_pct(p_raw, is_excel_numeric=(scale_p or (is_xlsx and p_num)))
            if p_val is not None:
                has_peer = True
        points.append({"sec": round(t_val, 3), "retention_pct": round(r_val, 2), "peer_pct": round(p_val, 2) if p_val is not None else None})

    points.sort(key=lambda x: x["sec"])
    return (points, has_peer) if len(points) >= 2 else None


def _extract_summary_metrics(sheets: dict[str, list[list[tuple[str, bool]]]], *, is_xlsx: bool) -> dict:
    summary: dict[str, str | float] = {}
    for sname, rows in sheets.items():
        if len(rows) < 2:
            continue
        headers = [c[0].strip() for c in rows[0]]
        vals = rows[1]
        if any(k in h for h in headers for k in ("2s跳出", "2秒跳出", "native_jump_2s", "完播率")):
            for i, h in enumerate(headers):
                if i >= len(vals) or not h:
                    continue
                txt, is_num = vals[i]
                hl = re.sub(r"\s+", "", h).lower()
                if any(k in hl for k in ("2s跳出", "2秒跳出", "native_jump_2s", "native2s")):
                    pv = _parse_pct(txt, is_excel_numeric=(is_xlsx and is_num))
                    if pv is not None:
                        summary["jump_2s_pct"] = round(pv, 2)
                elif "5s完播" in h:
                    pv = _parse_pct(txt, is_excel_numeric=(is_xlsx and is_num))
                    if pv is not None:
                        summary["retention_5s_pct"] = round(pv, 2)
                elif h == "完播率":
                    pv = _parse_pct(txt, is_excel_numeric=(is_xlsx and is_num))
                    if pv is not None:
                        summary["completion_pct"] = round(pv, 2)
                elif "平均播放时长" in h and txt:
                    summary["avg_watch"] = txt
            break
    return summary


def analyze_curve_bytes(data: bytes, ext: str = "xlsx") -> dict:
    """Parse Douyin .xlsx / .csv retention table and build 3-state editor verdict."""
    kind = (ext or "").strip().lower().lstrip(".")
    if kind not in ("xlsx", "csv"):
        raise ValueError("仅支持抖音后台导出的 .xlsx 或 .csv 留存曲线表。")

    if kind == "xlsx":
        sheets = _read_xlsx_sheets(data)
    else:
        sheets = {"CSV": _read_csv_rows(data)}

    chosen_sheet = ""
    extracted = None
    # Prefer sheets explicitly named with 留存
    ordered = sorted(sheets.items(), key=lambda kv: (0 if "留存" in kv[0] else 1, kv[0]))
    for sname, rows in ordered:
        res = _extract_curve_from_rows(rows, is_xlsx=(kind == "xlsx"))
        if res is not None:
            chosen_sheet = sname
            extracted = res
            break

    if extracted is None:
        raise ValueError("表里未找到连续留存曲线（需包含「时间」与「留存」两列，至少 2 个时间点）。")

    points, has_peer = extracted
    summary_metrics = _extract_summary_metrics(sheets, is_xlsx=(kind == "xlsx"))

    # Two-column separation (inspired by video-data-dashboard): NEVER overwrite native 2s jump
    # with a curve-estimated value, and NEVER interpolate sub-second timestamps from 1s points.
    native_jump_2s = summary_metrics.get("jump_2s_pct")
    if type(native_jump_2s) not in (int, float):
        native_jump_2s = None
    else:
        native_jump_2s = round(float(native_jump_2s), 2)
    pt_0 = next((pt for pt in points if abs(pt["sec"] - 0.0) <= 1e-3), None)
    pt_2 = next((pt for pt in points if abs(pt["sec"] - 2.0) <= 1e-3), None)
    curve_start_ret = pt_0["retention_pct"] if pt_0 is not None else None
    curve_at_2_ret = pt_2["retention_pct"] if pt_2 is not None else None
    curve_est_jump_2s = round(max(0.0, min(100.0, 100.0 - curve_at_2_ret)), 2) if curve_at_2_ret is not None else None
    curve_est_ratio_2s = (
        round(max(0.0, min(100.0, 100.0 * (1.0 - curve_at_2_ret / curve_start_ret))), 2)
        if (curve_at_2_ret is not None and curve_start_ret is not None and curve_start_ret > 0)
        else None
    )
    if native_jump_2s is not None and curve_est_jump_2s is not None:
        jump_2s_status = "both_present"
        jump_2s_delta = round(curve_est_jump_2s - native_jump_2s, 2)
        jump_2s_note = (
            f"原生 2s 跳出率 {native_jump_2s:.2f}% 与曲线推算（100% − 2s 留存 {curve_at_2_ret:.2f}% = {curve_est_jump_2s:.2f}%）"
            f"相差 {jump_2s_delta:+.2f} 点；两列严格分存，正式对账仅认原生列。"
        )
    elif native_jump_2s is not None:
        jump_2s_status = "native_only"
        jump_2s_delta = None
        jump_2s_note = f"已读取原生 2s 跳出率 {native_jump_2s:.2f}%；曲线表缺少精确 2s 点，未作插值推算。"
    elif curve_est_jump_2s is not None:
        jump_2s_status = "curve_only_no_native"
        jump_2s_delta = None
        jump_2s_note = (
            f"表格缺少原生 2s 跳出率，以下 {curve_est_jump_2s:.2f}% 仅由留存曲线（100% − 2s 留存 {curve_at_2_ret:.2f}%）推算，"
            "仅作曲线诊断，绝不覆盖或替代原生 2s 跳出率入账。"
        )
    else:
        jump_2s_status = "neither"
        jump_2s_delta = None
        jump_2s_note = "表格同时缺少原生 2s 跳出率与精确 2s 留存点（不作插值）。"


    intervals: list[dict] = []
    for i in range(len(points) - 1):
        a, b = points[i], points[i + 1]
        if a["retention_pct"] <= 0:
            continue
        raw_drop = round(a["retention_pct"] - b["retention_pct"], 2)
        cond_drop = round(100.0 * (1.0 - b["retention_pct"] / a["retention_pct"]), 2)
        peer_cond = None
        excess = None
        if a["peer_pct"] is not None and b["peer_pct"] is not None and a["peer_pct"] > 0:
            peer_cond = round(100.0 * (1.0 - b["peer_pct"] / a["peer_pct"]), 2)
            excess = round(cond_drop - peer_cond, 2)
        intervals.append({
            "start_s": a["sec"],
            "end_s": b["sec"],
            "start_retention_pct": a["retention_pct"],
            "end_retention_pct": b["retention_pct"],
            "start_peer_pct": a["peer_pct"],
            "end_peer_pct": b["peer_pct"],
            "raw_drop_pp": raw_drop,
            "cond_drop_pct": cond_drop,
            "peer_cond_drop_pct": peer_cond,
            "excess_cond_drop_pp": excess,
        })

    if not intervals:
        raise ValueError("曲线有效区间不足，无法计算逐秒条件流失。")

    opening_intervals = [iv for iv in intervals if iv["end_s"] <= 5.01] or intervals[:5]
    steepest_raw = max(opening_intervals, key=lambda iv: iv["raw_drop_pp"])
    steepest_self_cond = max(opening_intervals, key=lambda iv: iv["cond_drop_pct"])

    peer_opening = [iv for iv in opening_intervals if iv["excess_cond_drop_pp"] is not None]
    later_peer = [iv for iv in intervals if iv["start_s"] >= 5.0 and iv["excess_cond_drop_pp"] is not None]
    later_watchpoint = None
    if later_peer:
        worst_later = max(later_peer, key=lambda iv: iv["excess_cond_drop_pp"])
        if worst_later["excess_cond_drop_pp"] >= LATER_WATCHPOINT_THRESHOLD_PP:
            later_watchpoint = worst_later

    def fmt_s(x: float) -> str:
        return str(int(x)) if float(x).is_integer() else f"{x:.1f}"

    if not peer_opening:
        verdict = "insufficient"
        verdict_label = "证据不足 · 仅看自身曲线"
        focus = steepest_self_cond
        headline = f"缺少「同类作品」基准列，无法判断是否弱于同类；自身最陡段在第 {fmt_s(focus['start_s'])} 到 {fmt_s(focus['end_s'])} 秒。"
        detail = (
            f"走到第 {fmt_s(focus['start_s'])} 秒的人里，约 {focus['cond_drop_pct']:.1f}% 没走到第 {fmt_s(focus['end_s'])} 秒"
            f"（占起点 {focus['raw_drop_pp']:.2f} 个百分点）。建议导出带「同类作品」列的抖音原表再复核。"
        )
        action_tip = f"先点下方按钮循环回看第 {fmt_s(focus['start_s'])}–{fmt_s(focus['end_s'])} 秒，确认当时发生了什么动作或信息断档。"
    else:
        worst_excess = max(peer_opening, key=lambda iv: iv["excess_cond_drop_pp"])
        if worst_excess["excess_cond_drop_pp"] < EXCESS_DROP_THRESHOLD_PP:
            verdict = "keep"
            verdict_label = "先保留开头 · 别硬找病因"
            focus = later_watchpoint if later_watchpoint else steepest_raw
            headline = "前 5 秒每一秒的条件流失都没有明显高于同类（差距均小于 1 个百分点），先保留当前开头。"
            if worst_excess["excess_cond_drop_pp"] <= 0:
                detail = (
                    f"前 5 秒全段跑赢同类基准（最大差值仅 {worst_excess['excess_cond_drop_pp']:+.2f} 个百分点）。"
                    f"按起点算掉最多的是第 {fmt_s(steepest_raw['start_s'])}–{fmt_s(steepest_raw['end_s'])} 秒（{steepest_raw['raw_drop_pp']:.2f} 点），"
                    "但按到达人群算并不弱于同类，不要为了改片而破坏已经跑通的开头。"
                )
            else:
                detail = (
                    f"前 5 秒相对同类最大超额流失仅 +{worst_excess['excess_cond_drop_pp']:.2f} 个百分点（低于 1 点排查门槛），"
                    "属于微小波动，不足以支持重剪开头。"
                )
            if later_watchpoint:
                action_tip = (
                    f"开头先不动；中后段第 {fmt_s(later_watchpoint['start_s'])} 到 {fmt_s(later_watchpoint['end_s'])} 秒"
                    f"条件流失 {later_watchpoint['cond_drop_pct']:.1f}%（同类 {later_watchpoint['peer_cond_drop_pct']:.1f}%，"
                    f"多掉 {later_watchpoint['excess_cond_drop_pp']:.2f} 点），建议点下方一键回放查尾段收口。"
                )
            else:
                action_tip = "这条的开头已站住，无需为出报告硬挑毛病；可把这套开场结构记作你的参考样板。"
        else:
            verdict = "inspect"
            focus = worst_excess
            s0, s1 = fmt_s(focus["start_s"]), fmt_s(focus["end_s"])
            verdict_label = f"优先检查第 {s0} 到 {s1} 秒"
            if (steepest_raw["start_s"], steepest_raw["end_s"]) != (focus["start_s"], focus["end_s"]) and (
                steepest_raw["excess_cond_drop_pp"] is not None and steepest_raw["excess_cond_drop_pp"] < 0
            ):
                r0, r1 = fmt_s(steepest_raw["start_s"]), fmt_s(steepest_raw["end_s"])
                headline = f"先保留第 {r0}–{r1} 秒开场，优先重看第 {s0} 到 {s1} 秒。"
                detail = (
                    f"从第 {r0} 到 {r1} 秒整条片少了 {steepest_raw['raw_drop_pp']:.2f} 点，表面掉最多，"
                    f"但走到这里的人里约 {steepest_raw['cond_drop_pct']:.1f}% 离开，同类约 {steepest_raw['peer_cond_drop_pct']:.1f}%（反而更稳）。"
                    f"真正比同类多掉人的是第 {s0} 到 {s1} 秒：到达者中 {focus['cond_drop_pct']:.1f}% 离开，同类仅 {focus['peer_cond_drop_pct']:.1f}%，多掉 {focus['excess_cond_drop_pp']:.2f} 个百分点。"
                )
            else:
                headline = f"优先重看第 {s0} 到 {s1} 秒（条件流失比同类多 {focus['excess_cond_drop_pp']:.2f} 个百分点）。"
                detail = (
                    f"走到第 {s0} 秒的观众里，约 {focus['cond_drop_pct']:.1f}% 没到第 {s1} 秒，同类作品约 {focus['peer_cond_drop_pct']:.1f}%，"
                    f"高出 {focus['excess_cond_drop_pp']:.2f} 个百分点（占起点 {focus['raw_drop_pp']:.2f} 点）。"
                )
            action_tip = f"点下方「循环回放第 {s0}–{s1} 秒」，先静音再开声核对：这一拍画面是否停滞、换场是否突兀、关键句是否出晚了？"

    return {
        "sheet": chosen_sheet,
        "point_count": len(points),
        "has_peer": has_peer,
        "summary_metrics": summary_metrics,
        "native_jump_2s_pct": native_jump_2s,
        "curve_estimated_jump_2s_pct": curve_est_jump_2s,
        "curve_estimated_jump_2s_ratio_pct": curve_est_ratio_2s,
        "curve_start_retention_pct": curve_start_ret,
        "curve_at_2s_retention_pct": curve_at_2_ret,
        "jump_2s_delta_pp": jump_2s_delta,
        "jump_2s_source_status": jump_2s_status,
        "jump_2s_note": jump_2s_note,
        "can_settle_native": bool(native_jump_2s is not None),
        "verdict": verdict,
        "verdict_label": verdict_label,
        "headline": headline,
        "detail": detail,
        "action_tip": action_tip,
        "focus_interval": focus,
        "steepest_raw_opening": steepest_raw,
        "later_watchpoint": later_watchpoint,
        "points": points,
        "intervals": intervals,
        "notice": "曲线定位仅用于发后镜头复盘，不写入发前预测账本；原生二跳与曲线推算两列严格分离，缺原生值仅作曲线诊断，绝不覆盖原生二跳。",
    }


def _is_pure_gain_change(path_a: Path, path_b: Path) -> tuple[bool, float | None]:
    """Distinguish pure volume scaling (corr near 1) from genuinely different audio content (e.g. 440Hz vs 880Hz)."""
    import array
    from media import run

    opts = ("-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,webm")
    try:
        pa = run("ffmpeg", "-nostdin", *opts, "-i", str(path_a), "-map", "0:a:0",
                 "-af", "atrim=start=0:end=2,aresample=16000:first_pts=0,atrim=end_sample=32000",
                 "-ac", "1", "-f", "s16le", "-")
        pb = run("ffmpeg", "-nostdin", *opts, "-i", str(path_b), "-map", "0:a:0",
                 "-af", "atrim=start=0:end=2,aresample=16000:first_pts=0,atrim=end_sample=32000",
                 "-ac", "1", "-f", "s16le", "-")
    except ValueError:
        return False, None
    pa = pa[:64000].ljust(64000, b"\0")
    pb = pb[:64000].ljust(64000, b"\0")
    aa = array.array("h", pa)
    ab = array.array("h", pb)
    if sys.byteorder != "little":
        aa.byteswap()
        ab.byteswap()
    n = len(aa)
    ma = sum(aa) / n
    mb = sum(ab) / n
    xa = [v - ma for v in aa]
    xb = [v - mb for v in ab]
    na = sum(v * v for v in xa)
    nb = sum(v * v for v in xb)
    if na <= 1e-6 or nb <= 1e-6:
        return False, None

    def _corr_lag(lag: int, step: int = 1) -> float:
        if lag >= 0:
            sa, sb = xa[lag::step], xb[: n - lag : step]
        else:
            sa, sb = xa[: n + lag : step], xb[-lag::step]
        if len(sa) < 64:
            return 0.0
        dot = sum(u * v for u, v in zip(sa, sb))
        return dot / math.sqrt(sum(u * u for u in sa) * sum(v * v for v in sb) + 1e-12)

    # Check exact lag 0 and small AAC re-encode priming shifts without false-matching distinct tones.
    best = abs(_corr_lag(0, 1))
    if best < 0.85:
        for lag in (-4, -2, -1, 1, 2, 4, -8, 8, -16, 16, -32, 32, -64, 64, -371, 371, -372, 372, -1024, 1024):
            c = abs(_corr_lag(lag, 4))
            if c > best:
                best = c
    if best < 0.85:
        # Also verify zero-crossing rate divergence for periodic tones shifted by codec framing.
        za = sum(1 for i in range(1, n) if (xa[i - 1] < 0) != (xa[i] < 0))
        zb = sum(1 for i in range(1, n) if (xb[i - 1] < 0) != (xb[i] < 0))
        if max(za, zb) > 20 and abs(za - zb) / max(za, zb) > 0.10:
            return False, round(best, 4)
    return best >= 0.85, round(best, 4)


def _opening_gray_pixels(path: Path) -> bytes:
    """Decode the same [0, 2.000s) grayscale samples used by inspect_opening."""
    import json
    from media import run

    opts = ("-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,webm")
    info = json.loads(run(
        "ffprobe", *opts,
        "-show_entries", "stream=index,codec_type:stream_disposition=attached_pic",
        "-of", "json", str(path),
    ))
    videos = [
        s for s in info.get("streams", [])
        if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")
    ]
    if len(videos) != 1:
        raise ValueError("目前要求时间轴从 0 开始、单画面、至多一条音轨（已自动忽略内嵌封面图；如仍报错请用剪映/FFmpeg 重新导出标准 MP4）")
    pixels = run(
        "ffmpeg", "-nostdin", *opts, "-i", str(path), "-map", f"0:{videos[0]['index']}",
        "-vf", "trim=start=0:end=2,fps=8,scale=64:36:flags=area,format=gray",
        "-frames:v", "16", "-f", "rawvideo", "-",
    )
    if len(pixels) != _OPENING_GRAY_SIZE * _OPENING_GRAY_FRAMES:
        raise ValueError("取样帧不足")
    return pixels


def _mean_abs_delta(a: bytes, b: bytes) -> float:
    n = min(len(a), len(b))
    if n <= 0:
        return 0.0
    return sum(abs(x - y) for x, y in zip(a, b)) / n


def compare_cuts(path_a: Path, path_b: Path) -> dict:
    """Compare [0, 2.000s) of two video cuts and block volume-only score gaming."""
    from estimate import estimate
    from media import inspect_opening
    import opening

    ev_a = inspect_opening(path_a)
    ev_b = inspect_opening(path_b)
    score_a = float(estimate(ev_a["x"], opening.WEIGHTS)[0])
    score_b = float(estimate(ev_b["x"], opening.WEIGHTS)[0])

    opening_identical = ev_a["opening"] == ev_b["opening"]
    tl_a = ev_a.get("timeline", [])
    tl_b = ev_b.get("timeline", [])
    pix_a = _opening_gray_pixels(path_a)
    pix_b = _opening_gray_pixels(path_b)
    pixel_mad = _mean_abs_delta(pix_a, pix_b)

    first_visual_diff_s = None
    first_audio_diff_s = None
    max_visual_delta = 0.0
    max_audio_delta = 0.0

    for i, (sa, sb) in enumerate(zip(tl_a, tl_b)):
        vd = abs(float(sa.get("frame_delta", 0.0)) - float(sb.get("frame_delta", 0.0)))
        if vd > max_visual_delta:
            max_visual_delta = vd
        start = i * 4 * _OPENING_GRAY_SIZE
        end = start + 4 * _OPENING_GRAY_SIZE
        window_mad = _mean_abs_delta(pix_a[start:end], pix_b[start:end])
        if first_visual_diff_s is None and (vd > 0.35 or window_mad > OPENING_GRAY_NEARLY_SAME_MAD):
            first_visual_diff_s = float(sa["start_s"])

        ra, rb = sa.get("rms_dbfs"), sb.get("rms_dbfs")
        if (ra is None) != (rb is None):
            ad = 60.0
        elif ra is None and rb is None:
            ad = 0.0
        else:
            ad = abs(float(ra) - float(rb))
        if ad > max_audio_delta:
            max_audio_delta = ad
        if first_audio_diff_s is None and ad > 1.0:
            first_audio_diff_s = float(sa["start_s"])

    # Also compare overall visual summary features x[0..2] vs audio x[3].
    # change/texture/contrast ignore absolute brightness, so two flat frames of
    # different colors can look identical on those summaries alone.
    vis_feat_diff = max(abs(ev_a["x"][i] - ev_b["x"][i]) for i in range(3))
    aud_feat_diff = abs(ev_a["x"][3] - ev_b["x"][3])
    visual_nearly_same = (
        vis_feat_diff < 0.08
        and max_visual_delta < 0.35
        and pixel_mad < OPENING_GRAY_NEARLY_SAME_MAD
    )
    audio_differs = (aud_feat_diff > 0.05 or max_audio_delta > 1.0)
    audio_corr: float | None = None
    volume_gaming_blocked = False
    audio_content_changed = False
    if (not opening_identical) and visual_nearly_same:
        if audio_differs:
            is_gain, audio_corr = _is_pure_gain_change(path_a, path_b)
            volume_gaming_blocked = is_gain
            audio_content_changed = not is_gain
        else:
            audio_content_changed = True

    if opening_identical:
        status = "identical"
        headline = "两版前两秒实质完全相同，两秒预测不能用来选这两版。"
        detail = "两支片在 [0, 2.000s) 内的视觉采样与音频样本指纹完全一致，差异只在 2 秒之后。"
    elif volume_gaming_blocked:
        status = "volume_only_blocked"
        headline = "检测到前两秒仅音量缩放变化，拒绝按本机分数或 AB/BA 宣布赢家！"
        detail = (
            f"两版前两秒画面几乎一致（视觉特征最大差 {vis_feat_diff:.3f}），音轨波形高度一致（相关 {audio_corr:.3f}），"
            f"但响度相差约 {max_audio_delta:.1f} dB，导致本机固定分从 {score_a:.1f}% 变为 {score_b:.1f}%。"
            "单纯调大小音量会人为改变响度特征，绝不代表真人更愿意留下来；请靠静音/原声盲看判断。"
        )
    elif audio_content_changed:
        status = "audio_changed"
        corr_txt = f"（归一化波形相关 {audio_corr:.3f}）" if audio_corr is not None else "（一侧可能无音轨或静音）"
        headline = "两版前两秒画面几乎一致，但音轨内容已改变（原因待核）。"
        detail = (
            f"视觉特征最大差 {vis_feat_diff:.3f}，但音轨并非单纯增益缩放{corr_txt}，响度差约 {max_audio_delta:.1f} dB。"
            f"A 版物理参考估 {score_a:.1f}%，B 版物理参考估 {score_b:.1f}%（差 {score_b - score_a:+.1f} 点）。"
            "物理参考分不能直接宣布赢家，请结合原声听感、朋友盲看或可选 AB/BA 对照复核。"
        )
    else:
        status = "different"
        parts = []
        if first_visual_diff_s is not None:
            parts.append(f"画面约从 {first_visual_diff_s:.1f}s 段开始出现可见差异")
        if first_audio_diff_s is not None:
            parts.append(f"声音约从 {first_audio_diff_s:.1f}s 段开始变化")
        diff_summary = "，".join(parts) if parts else "两版在前两秒存在细微声画差异"
        headline = f"两版前两秒确有实质差异（{diff_summary}）。"
        detail = (
            f"A 版物理参考估 {score_a:.1f}%，B 版物理参考估 {score_b:.1f}%（差 {score_b - score_a:+.1f} 点）。"
            "注意：物理参考分不能直接自动选版，请结合 4 段静音复看、朋友盲看或接入多模态 AI 观众席原声再决定发哪一版。"
        )

    return {
        "status": status,
        "opening_identical": opening_identical,
        "volume_gaming_blocked": volume_gaming_blocked,
        "audio_waveform_corr": audio_corr,
        "first_visual_diff_s": first_visual_diff_s,
        "first_audio_diff_s": first_audio_diff_s,
        "cut_a": {"opening": ev_a["opening"][:12], "opening_full": ev_a["opening"], "fixed_pct": round(score_a, 1), "timeline": tl_a},
        "cut_b": {"opening": ev_b["opening"][:12], "opening_full": ev_b["opening"], "fixed_pct": round(score_b, 1), "timeline": tl_b},
        "headline": headline,
        "detail": detail,
        "winner_declared": None,
    }


def main(argv: list[str] | None = None) -> int:
    import argparse
    p = argparse.ArgumentParser(description="AI 观众放映厅 · 曲线定位与两剪对比 (v0.5)")
    sub = p.add_subparsers(dest="cmd", required=True)
    c1 = sub.add_parser("curve", help="解析抖音导出的 .xlsx/.csv 留存曲线表")
    c1.add_argument("table", type=Path)
    c2 = sub.add_parser("compare", help="对比两版视频的前两秒差异（含音量敏感防作弊）")
    c2.add_argument("cut_a", type=Path)
    c2.add_argument("cut_b", type=Path)
    args = p.parse_args(argv)
    try:
        if args.cmd == "curve":
            res = analyze_curve_bytes(args.table.read_bytes(), args.table.suffix.lstrip("."))
        else:
            res = compare_cuts(args.cut_a, args.cut_b)
    except ValueError as err:
        print(str(err), file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
