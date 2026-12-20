"""Zero-dependency CSV/XLSX intake, video matching, unit/timestamp checks for personal/ (R52 hardened).

Pure Python standard library only. Never calls any external model or modifies source files.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import csv
import datetime as dt
import io
import math
from pathlib import Path
import re
import xml.etree.ElementTree as ET
import zipfile

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm"}
_EXCEL_EPOCH = dt.datetime(1899, 12, 30)
_AWEME_RE = re.compile(r"(?<!\d)(\d{15,22})(?!\d)")
_COL_REF_RE = re.compile(r"^([A-Za-z]+)")
_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_NUM_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
_THOUSANDS_RE = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_OTHER_SEC_RE = re.compile(r"(?:^|[^0-9])(?!2(?:[^0-9]|$))\d+\s*(?:s|sec|秒)", re.I)
_DRIVE_RE = re.compile(r"^[A-Za-z]:")

_RATE_EXACT_OR_SUB = (
    "actualpct",
    "原生2秒跳出率",
    "原生2s跳出率",
    "前2秒跳出率",
    "前2s跳出率",
    "两秒跳出率",
    "两秒跳出",
    "2s跳出率",
    "2秒跳出率",
    "2s跳出",
    "2秒跳出",
    "2s流失率",
    "2秒流失率",
    "jump2spct",
    "jump2s",
    "原生二跳",
    "二跳率",
)
_RATE_EXCLUDE = ("5s", "5秒", "完播", "留存", "曲线", "推算", "预测")


def _norm_hdr(s: str) -> str:
    return re.sub(r"[\s_\-（）()\[\]【】：:·/\\]+", "", str(s or "").strip().lower())


def _col_to_idx(letters: str) -> int:
    n = 0
    for ch in letters.upper():
        n = n * 26 + (ord(ch) - ord("A") + 1)
    return n - 1


def _xlsx_percent_style_ids(zf: zipfile.ZipFile) -> set[int]:
    """Return cellXf indices whose Excel number format is an explicit percentage."""
    if "xl/styles.xml" not in zf.namelist():
        return set()
    try:
        root = ET.fromstring(zf.read("xl/styles.xml"))
    except ET.ParseError:
        return set()
    custom_pct: set[int] = set()
    for nf in root.iter():
        if nf.tag.endswith("}numFmt") or nf.tag == "numFmt":
            try:
                fid = int(nf.attrib.get("numFmtId", "-1"))
            except ValueError:
                continue
            code = str(nf.attrib.get("formatCode", ""))
            stripped = re.sub(r'"[^"]*"', "", code)
            if "%" in stripped:
                custom_pct.add(fid)
    pct_ids = {9, 10} | custom_pct
    xf_pct: set[int] = set()
    cell_xfs = next((el for el in root.iter() if el.tag.endswith("}cellXfs") or el.tag == "cellXfs"), None)
    if cell_xfs is not None:
        for i, xf in enumerate(cell_xfs):
            if xf.tag.endswith("}xf") or xf.tag == "xf":
                try:
                    fid = int(xf.attrib.get("numFmtId", "-1"))
                except ValueError:
                    continue
                if fid in pct_ids:
                    xf_pct.add(i)
    return xf_pct


def _read_xlsx_sheets(raw: bytes) -> dict[str, list[list[tuple[str, bool]]]]:
    """Parse all worksheets of an XLSX file into {sheet_name: [[(text, is_pct_fmt), ...]]}."""
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        names = set(zf.namelist())
        ss: list[str] = []
        if "xl/sharedStrings.xml" in names:
            sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sroot:
                if si.tag.endswith("}si") or si.tag == "si":
                    ss.append("".join(el.text or "" for el in si.iter() if el.tag.endswith("}t") or el.tag == "t"))
        pct_xfs = _xlsx_percent_style_ids(zf)
        rels: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            rroot = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rroot:
                rid = rel.attrib.get("Id")
                tgt = rel.attrib.get("Target", "").lstrip("/")
                if rid and tgt:
                    if not tgt.startswith("xl/"):
                        tgt = "xl/" + tgt
                    rels[rid] = tgt
        wb = ET.fromstring(zf.read("xl/workbook.xml"))
        sheet_entries: list[tuple[str, str]] = []
        for idx, el in enumerate(wb.iter()):
            if el.tag.endswith("}sheet") or el.tag == "sheet":
                sname = el.attrib.get("name") or f"Sheet{idx + 1}"
                rid = next((v for k, v in el.attrib.items() if k.endswith("}id") or k == "id"), "")
                target = rels.get(rid) or f"xl/worksheets/sheet{len(sheet_entries) + 1}.xml"
                if target in names:
                    sheet_entries.append((sname, target))
        out: dict[str, list[list[tuple[str, bool]]]] = {}
        for sname, target in sheet_entries:
            sr = ET.fromstring(zf.read(target))
            rows: list[list[tuple[str, bool]]] = []
            for r_el in sr.iter():
                if not (r_el.tag.endswith("}row") or r_el.tag == "row"):
                    continue
                row_map: dict[int, tuple[str, bool]] = {}
                cur_c = 0
                for c_el in r_el:
                    if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                        continue
                    ref = c_el.attrib.get("r", "")
                    m_ref = _COL_REF_RE.match(ref)
                    ci = _col_to_idx(m_ref.group(1)) if m_ref else cur_c
                    cur_c = ci + 1
                    ct = c_el.attrib.get("t", "")
                    s_attr = c_el.attrib.get("s")
                    is_pct = False
                    if s_attr is not None:
                        try:
                            is_pct = int(s_attr) in pct_xfs
                        except ValueError:
                            is_pct = False
                    val = ""
                    if ct == "s":
                        v_el = next((ch for ch in c_el if ch.tag.endswith("}v") or ch.tag == "v"), None)
                        if v_el is not None and v_el.text is not None:
                            try:
                                val = ss[int(v_el.text)]
                            except (ValueError, IndexError):
                                val = ""
                        is_pct = False
                    elif ct == "inlineStr":
                        val = "".join(ch.text or "" for ch in c_el.iter() if ch.tag.endswith("}t") or ch.tag == "t")
                        is_pct = False
                    elif ct == "str":
                        v_el = next((ch for ch in c_el if ch.tag.endswith("}v") or ch.tag == "v"), None)
                        val = (v_el.text or "") if v_el is not None else ""
                        is_pct = False
                    elif ct == "b":
                        v_el = next((ch for ch in c_el if ch.tag.endswith("}v") or ch.tag == "v"), None)
                        val = "TRUE" if (v_el is not None and v_el.text == "1") else "FALSE"
                        is_pct = False
                    else:
                        v_el = next((ch for ch in c_el if ch.tag.endswith("}v") or ch.tag == "v"), None)
                        val = (v_el.text or "").strip() if v_el is not None else ""
                    if val != "":
                        row_map[ci] = (val, is_pct)
                if row_map:
                    mx = max(row_map) + 1
                    rows.append([row_map.get(i, ("", False)) for i in range(mx)])
            out[sname] = rows
        return out


def _read_csv_rows(raw: bytes) -> list[list[tuple[str, bool]]]:
    text = None
    for enc in ("utf-8-sig", "utf-8", "gb18030", "cp936"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("表格文件编码无法识别，请另存为 UTF-8 CSV 或 XLSX。")
    reader = csv.reader(io.StringIO(text, newline=""))
    out: list[list[tuple[str, bool]]] = []
    for row in reader:
        if any(cell.strip() for cell in row):
            out.append([(cell.strip(), False) for cell in row])
    return out


def _is_valid_2s_rate_header(raw_hdr: str, norm_hdr: str) -> bool:
    if not norm_hdr:
        return False
    if any(ex in norm_hdr for ex in _RATE_EXCLUDE):
        return False
    if _OTHER_SEC_RE.search(raw_hdr) or _OTHER_SEC_RE.search(norm_hdr):
        return False
    return any(norm_hdr == pat or pat in norm_hdr for pat in _RATE_EXACT_OR_SUB)


def _find_2s_rate_candidates(headers: list[str]) -> list[int]:
    norms = [_norm_hdr(h) for h in headers]
    hits: list[int] = []
    for i, (raw_h, nh) in enumerate(zip(headers, norms)):
        if _is_valid_2s_rate_header(raw_h, nh):
            hits.append(i)
    return hits


def detect_columns(headers: list[str]) -> dict[str, int | None]:
    norms = [_norm_hdr(h) for h in headers]

    def pick(patterns: tuple[str, ...], *, exclude: tuple[str, ...] = ()) -> int | None:
        for pat in patterns:
            for i, nh in enumerate(norms):
                if not nh or any(ex in nh for ex in exclude):
                    continue
                if nh == pat or pat in nh:
                    return i
        return None

    rate_cands = _find_2s_rate_candidates(headers)
    rate_idx = rate_cands[0] if len(rate_cands) == 1 else None
    if len(rate_cands) > 1:
        # Prefer exact match on priority order only if strictly unique top pattern; otherwise leave None (ambiguous)
        for pat in _RATE_EXACT_OR_SUB:
            exact = [i for i in rate_cands if norms[i] == pat]
            if len(exact) == 1:
                rate_idx = exact[0]
                break

    return {
        "rate_col": rate_idx,
        "rel_path_col": pick(("视频文件相对路径", "videorel", "relpath", "relativepath", "本地视频路径", "视频路径", "videopath")),
        "file_col": pick(("file", "filename", "文件名", "视频名", "视频文件"), exclude=("封面", "相对路径", "目录")),
        "dir_col": pick(("本地目录相对路径", "dirrel", "目录"), exclude=("封面",)),
        "sha_col": pick(("视频sha256", "sourcesha256", "filesha256", "sha256")),
        "aweme_col": pick(("awemeid", "作品id", "视频id", "itemid", "postid")),
        "link_col": pick(("标准作品链接", "作品链接", "链接", "url", "link", "作品"), exclude=("id", "标题", "文案", "数", "量", "类型", "名称", "名")),
        "idx_col": pick(("序号0126", "序号", "编号", "index", "no"), exclude=("id",)),
        "time_col": pick(
            ("发布时间北京时间", "发布时间", "publishtime", "publishedat", "published", "createtime", "发布日期", "日期", "时间", "date"),
            exclude=("时长", "平均", "采集", "captured", "entered", "更新"),
        ),
        "views_col": pick(("播放量", "播放数", "播放", "views", "playcount", "plays"), exclude=("时长", "平均", "完播")),
        "r5_col": pick(("5s完播率", "5秒完播率", "5s完播", "5秒完播", "retain5s")),
        "finish_col": pick(("完播率", "finishrate"), exclude=("5s", "5秒", "2s", "2秒")),
    }


def _pick_default_sheet(sheets: dict[str, list[list[tuple[str, bool]]]]) -> str:
    if not sheets:
        raise ValueError("XLSX 文件中未找到可读工作表。")
    if len(sheets) == 1:
        return next(iter(sheets))
    best_name = None
    best_score = -1
    for sname, rows in sheets.items():
        if len(rows) < 2:
            continue
        hdrs = [c[0] for c in rows[0]]
        cols = detect_columns(hdrs)
        sc = 0
        if cols["rate_col"] is not None:
            sc += 10
        if cols["rel_path_col"] is not None or cols["file_col"] is not None:
            sc += 6
        if cols["time_col"] is not None:
            sc += 5
        if cols["aweme_col"] is not None or cols["link_col"] is not None:
            sc += 3
        if any(k in sname for k in ("映射", "总表", "指标", "works", "data")):
            sc += 2
        if sc > best_score:
            best_score = sc
            best_name = sname
    return best_name or next(iter(sheets))


def _header_tz_offset(header: str) -> dt.timezone | None:
    nh = _norm_hdr(header)
    if any(k in nh for k in ("北京时间", "beijing", "cst", "utc+8", "+08", "东八区", "shanghai")):
        return dt.timezone(dt.timedelta(hours=8))
    if any(k in nh for k in ("utc", "gmt", "世界协调时")):
        return dt.timezone.utc
    return None


def _parse_timestamp_raw(raw: str, *, is_xlsx: bool) -> tuple[dt.datetime | None, bool]:
    """Return (parsed_dt, has_explicit_tz). Aware datetimes are normalized to UTC (aware)."""
    s = str(raw or "").strip()
    if not s:
        return None, False
    if is_xlsx and _NUM_RE.match(s):
        try:
            v = float(s)
            if 20000.0 <= v <= 80000.0:
                return _EXCEL_EPOCH + dt.timedelta(days=v), False
        except ValueError:
            pass
    norm = s.replace("年", "-").replace("月", "-").replace("日", " ").replace("/", "-")
    norm = re.sub(r"\s+", " ", norm).strip()
    try:
        iso = norm[:-1] + "+00:00" if norm.endswith(("Z", "z")) else norm
        d = dt.datetime.fromisoformat(iso)
        if d.tzinfo is not None:
            return d.astimezone(dt.timezone.utc), True
        return d, False
    except ValueError:
        pass
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%Y%m%d %H%M%S",
        "%Y%m%d",
    ):
        try:
            return dt.datetime.strptime(norm, fmt), False
        except ValueError:
            continue
    return None, False


def _parse_rate_cell(text: str, is_pct_fmt: bool) -> tuple[str, float | None]:
    raw_s = str(text or "").strip().replace("％", "%")
    if not raw_s:
        return "empty", None
    is_pct_str = raw_s.endswith("%")
    core = raw_s[:-1].strip() if is_pct_str else raw_s
    if "," in core:
        if _THOUSANDS_RE.match(core):
            core = core.replace(",", "")
        else:
            # Ambiguous decimal comma such as "0,3%" or "31,5%" — NEVER guess!
            return "ambiguous_comma", None
    if not _NUM_RE.match(core):
        return "invalid", None
    v = float(core)
    if not math.isfinite(v):
        return "invalid", None
    if is_pct_str:
        return "percent_str", v
    if is_pct_fmt:
        return "percent_xlsx", v
    return "bare_num", v


def _classify_unit(parsed_cells: list[tuple[str, float | None]], unit_mode: str, is_simple_actual_pct: bool) -> dict:
    kinds = Counter(k for k, _ in parsed_cells if k not in ("empty", "invalid", "ambiguous_comma"))
    bare_vals = [float(v) for k, v in parsed_cells if k == "bare_num" and v is not None]
    if unit_mode == "percent":
        return dict(unit="percent_confirmed", scale=1.0, needs_confirm=False, error="", label="百分数（人工确认，如 31.2 = 31.2%）")
    if unit_mode == "decimal":
        return dict(unit="decimal_confirmed", scale=100.0, needs_confirm=False, error="", label="比例小数（人工确认，如 0.312 = 31.2%）")
    if not kinds:
        return dict(unit="empty", scale=1.0, needs_confirm=True, error="跳出率列没有有效数字", label="无有效数字")
    if set(kinds) == {"percent_str"}:
        return dict(unit="percent_str", scale=1.0, needs_confirm=False, error="", label="带 % 百分数（如 31.2%）")
    if set(kinds) == {"percent_xlsx"}:
        return dict(unit="percent_xlsx", scale=100.0, needs_confirm=False, error="", label="Excel 百分比格式（自动 ×100）")
    if set(kinds) == {"bare_num"}:
        has_le1 = any(0.0 <= v <= 1.0 for v in bare_vals)
        has_gt1 = any(v > 1.0 for v in bare_vals)
        if has_le1 and has_gt1:
            return dict(unit="ambiguous_mixed", scale=1.0, needs_confirm=True, error="跳出率列同时出现 ≤1 小数与 >1 数值，疑似混用比例与百分数，请先统一或人工指定单位", label="单位冲突（混合）")
        if has_gt1:
            return dict(unit="percent_num", scale=1.0, needs_confirm=False, error="", label="百分数数值（如 31.2 = 31.2%）")
        return dict(
            unit="decimal_0_1_ambiguous",
            scale=100.0,
            needs_confirm=True,
            error="跳出率列全部在 0–1 之间且无 % 格式，请确认是否为比例小数（如 0.312 表示 31.2%）" if not is_simple_actual_pct else "actual_pct 列全部 ≤1，请确认是极低跳出率还是 0–1 小数",
            label="疑似比例小数（待确认是否 ×100）",
        )
    return dict(unit="ambiguous_mixed", scale=1.0, needs_confirm=True, error="跳出率列混合了带 % 文本与纯数字，请先统一或人工指定单位", label="单位冲突（混合格式）")


def _extract_aweme_ids(text: str) -> list[str]:
    return _AWEME_RE.findall(str(text or ""))


def _extract_aweme_id(text: str) -> str | None:
    m = _AWEME_RE.search(str(text or ""))
    return m.group(1) if m else None


def _norm_rel(p: str) -> str:
    """Normalize a relative path safely without greedily eating leading dots/slashes."""
    s = str(p or "").strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    while "//" in s:
        s = s.replace("//", "/")
    if s.endswith("/") and len(s) > 1:
        s = s.rstrip("/")
    return s


def _is_safe_rel(rel: str) -> bool:
    if not rel or rel.startswith("/") or _DRIVE_RE.match(rel):
        return False
    parts = [pt for pt in rel.split("/") if pt]
    return bool(parts) and all(pt not in (".", "..") for pt in parts)


def scan_video_dir(folder: Path) -> list[dict]:
    """Recursively list non-symlink video files under `folder` (read-only, no hashing yet)."""
    root = Path(folder).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("视频目录不存在或不是文件夹。")
    out: list[dict] = []
    for p in sorted(root.rglob("*")):
        if p.is_symlink() or not p.is_file():
            continue
        if p.suffix.lower() not in VIDEO_EXTS:
            continue
        rp = p.resolve()
        if not rp.is_relative_to(root):
            continue
        rel = rp.relative_to(root).as_posix()
        out.append(dict(rel=rel, name=rp.name, size=rp.stat().st_size))
    return out


def plan_intake(
    table_bytes: bytes,
    table_name: str,
    videos: list[dict],
    *,
    sheet: str | None = None,
    unit_mode: str = "auto",
    confirm_order: bool = False,
    allow_same_timestamp: bool = False,
    skip_missing_video: bool = False,
    skip_zero_placeholder: bool = False,
    overrides: dict[str, str | int | None] | None = None,
    root_dir: Path | None = None,
) -> dict:
    """Parse CSV/XLSX and match against a video manifest without invoking any model or writing disk."""
    ext = Path(table_name).suffix.lower()
    if ext not in (".csv", ".xlsx"):
        raise ValueError("平台表仅支持 .csv 或 .xlsx 文件。")
    if unit_mode not in ("auto", "percent", "decimal"):
        raise ValueError("unit_mode 须为 auto、percent 或 decimal。")

    is_xlsx = ext == ".xlsx"
    if is_xlsx:
        try:
            sheets = _read_xlsx_sheets(table_bytes)
        except (zipfile.BadZipFile, KeyError, ET.ParseError):
            raise ValueError("无法解析该 XLSX 文件，请确认未加密且格式完整。") from None
        sheet_names = list(sheets.keys())
        sel_sheet = sheet if (sheet and sheet in sheets) else _pick_default_sheet(sheets)
        raw_rows = sheets[sel_sheet]
    else:
        sheet_names = []
        sel_sheet = ""
        raw_rows = _read_csv_rows(table_bytes)

    if len(raw_rows) < 2:
        raise ValueError("表格至少需要表头行和 1 行数据。")

    headers = [c[0].strip() for c in raw_rows[0]]
    ncols = len(headers)

    # 52-G: Detect duplicate normalized non-empty column headers
    norm_hdrs = [_norm_hdr(h) for h in headers]
    hdr_counts = Counter(nh for nh in norm_hdrs if nh)
    dup_headers = sorted({headers[i] for i, nh in enumerate(norm_hdrs) if nh and hdr_counts[nh] > 1})

    rate_candidates = _find_2s_rate_candidates(headers)
    cols = detect_columns(headers)
    manual_rate = False
    if overrides:
        for k, v in overrides.items():
            if k in cols:
                if v is None or v == "":
                    cols[k] = None
                elif isinstance(v, int) and not isinstance(v, bool) and 0 <= v < ncols:
                    cols[k] = v
                    if k == "rate_col":
                        manual_rate = True
                elif isinstance(v, str) and v in headers:
                    cols[k] = headers.index(v)
                    if k == "rate_col":
                        manual_rate = True

    is_simple_csv = (not is_xlsx) and [h.strip() for h in headers if h.strip()] == ["file", "actual_pct"]
    if cols["rate_col"] is None:
        if len(rate_candidates) > 1 and not manual_rate:
            cand_names = "、".join(headers[i] for i in rate_candidates)
            raise ValueError(f"检测到多个候选「2 秒跳出率」列（{cand_names}），请手动指定唯一目标列。")
        raise ValueError("未能自动识别「2 秒跳出率」列（不接受 3s、5s 等其他时长列），请在列映射中手动指定。")

    # 52-A: NEVER strip common directory from canonical video_rel! Keep stripped form ONLY as matching alias.
    raw_entries: list[tuple[str, dict]] = []
    for v in videos:
        orig_rel = _norm_rel(v.get("rel") or v.get("relPath") or v.get("name") or "")
        if not _is_safe_rel(orig_rel) or Path(orig_rel).suffix.lower() not in VIDEO_EXTS:
            continue
        raw_entries.append((orig_rel, v))

    top_parts = {r.split("/", 1)[0].casefold() for r, _ in raw_entries if "/" in r}
    all_nested = bool(raw_entries) and all("/" in r for r, _ in raw_entries) and len(top_parts) == 1

    clean_vids: list[dict] = []
    by_rel_ci: dict[str, list[dict]] = defaultdict(list)
    by_alias_ci: dict[str, list[dict]] = defaultdict(list)
    by_name_ci: dict[str, list[dict]] = defaultdict(list)
    by_dir_ci: dict[str, list[dict]] = defaultdict(list)
    seen_exact: set[str] = set()
    case_collisions: list[str] = []

    for orig_rel, v in raw_entries:
        if orig_rel in seen_exact:
            continue
        seen_exact.add(orig_rel)
        alias_rel = orig_rel.split("/", 1)[1] if all_nested else orig_rel
        item = dict(
            rel=orig_rel,
            client_rel=orig_rel,
            alias_rel=alias_rel,
            name=Path(orig_rel).name,
            size=int(v.get("size") or 0),
        )
        if orig_rel.casefold() in by_rel_ci:
            case_collisions.append(orig_rel)
        clean_vids.append(item)
        by_rel_ci[orig_rel.casefold()].append(item)
        if alias_rel.casefold() != orig_rel.casefold():
            by_alias_ci[alias_rel.casefold()].append(item)
        by_name_ci[item["name"].casefold()].append(item)
        for p_str in (orig_rel, alias_rel):
            parent = _norm_rel(str(Path(p_str).parent))
            if parent and parent != "." and item not in by_dir_ci[parent.casefold()]:
                by_dir_ci[parent.casefold()].append(item)

    def _lookup_rel(key_rel: str) -> list[dict]:
        k = key_rel.casefold()
        if k in by_rel_ci:
            return by_rel_ci[k]
        return by_alias_ci.get(k, [])

    data_rows = raw_rows[1:]

    def cell(r: list[tuple[str, bool]], ci: int | None) -> tuple[str, bool]:
        if ci is None or ci < 0 or ci >= len(r):
            return ("", False)
        return r[ci]

    rate_cells = [_parse_rate_cell(*cell(r, cols["rate_col"])) for r in data_rows]
    unit_info = _classify_unit(rate_cells, unit_mode, is_simple_csv)

    # 52-F: Parse timestamps across all rows first to detect mixed aware/naive timezones
    tz_hdr = _header_tz_offset(headers[cols["time_col"]]) if cols["time_col"] is not None else None
    raw_parsed_ts: list[tuple[dt.datetime | None, bool]] = []
    if cols["time_col"] is not None:
        for r in data_rows:
            rt = cell(r, cols["time_col"])[0].strip()
            raw_parsed_ts.append(_parse_timestamp_raw(rt, is_xlsx=is_xlsx) if rt else (None, False))
    else:
        raw_parsed_ts = [(None, False)] * len(data_rows)

    tz_kinds = {has_tz for d, has_tz in raw_parsed_ts if d is not None}
    mixed_tz_unresolved = False
    norm_dts: list[dt.datetime | None] = []
    if cols["time_col"] is not None:
        if tz_kinds == {True, False}:
            if tz_hdr is not None:
                # Header explicitly declares a fixed timezone (e.g. 北京时间 -> UTC+8): convert naive rows to UTC too!
                for d, has_tz in raw_parsed_ts:
                    if d is None:
                        norm_dts.append(None)
                    elif has_tz:
                        norm_dts.append(d.astimezone(dt.timezone.utc))
                    else:
                        norm_dts.append(d.replace(tzinfo=tz_hdr).astimezone(dt.timezone.utc))
            else:
                mixed_tz_unresolved = True
                norm_dts = [None] * len(data_rows)
        elif tz_kinds == {True}:
            norm_dts = [d.astimezone(dt.timezone.utc) if d is not None else None for d, _ in raw_parsed_ts]
        else:
            norm_dts = [d for d, _ in raw_parsed_ts]
    else:
        norm_dts = [None] * len(data_rows)

    def _file_sha(v: dict) -> str:
        if root_dir is None:
            return ""
        if "_sha" not in v:
            from . import media49 as m49
            vp = (Path(root_dir) / v["rel"]).resolve()
            v["_sha"] = m49.sha256_file(vp) if (vp.is_file() and vp.is_relative_to(Path(root_dir).resolve())) else ""
        return str(v["_sha"])

    # First pass: match each row to video, cross-verify ALL independent evidence, parse rate/timestamp
    planned: list[dict] = []
    rate_samples: list[dict] = []
    for row_i, (r_idx, r) in enumerate(enumerate(data_rows, start=2)):
        issues: list[str] = []
        # 52-G: Malformed row with extra non-empty columns beyond header width
        if len(r) > ncols and any(c[0].strip() for c in r[ncols:]):
            issues.append("malformed_row_columns")

        raw_rate_txt, is_pct_fmt = cell(r, cols["rate_col"])
        rk, rv = rate_cells[row_i]
        actual_pct = None
        if rk == "empty":
            issues.append("missing_rate")
        elif rk == "ambiguous_comma":
            issues.append("ambiguous_number_format")
        elif rk == "invalid":
            issues.append("invalid_rate")
        elif rv is not None:
            if rk == "percent_str":
                actual_pct = rv
            elif rk == "percent_xlsx":
                actual_pct = rv * 100.0
            else:
                actual_pct = rv * float(unit_info["scale"])
            if not (math.isfinite(actual_pct) and 0.0 <= actual_pct <= 100.0):
                issues.append("rate_out_of_range")
                actual_pct = None
            else:
                actual_pct = round(actual_pct, 4)
                if len(rate_samples) < 2:
                    rate_samples.append(dict(row_num=r_idx, raw_rate=raw_rate_txt, actual_pct=actual_pct, unit=unit_info["label"]))

        raw_time = cell(r, cols["time_col"])[0].strip() if cols["time_col"] is not None else ""
        parsed_dt = norm_dts[row_i]
        if cols["time_col"] is not None:
            if not raw_time:
                issues.append("missing_timestamp")
            elif mixed_tz_unresolved:
                issues.append("mixed_timezone_ambiguous")
            elif parsed_dt is None:
                issues.append("invalid_timestamp")

        rel_val = _norm_rel(cell(r, cols["rel_path_col"])[0])
        file_val = cell(r, cols["file_col"])[0].strip()
        dir_val = _norm_rel(cell(r, cols["dir_col"])[0])
        aweme_col_val = cell(r, cols["aweme_col"])[0].strip()
        link_id_val = _extract_aweme_id(cell(r, cols["link_col"])[0]) or ""
        aweme_val = aweme_col_val or link_id_val
        idx_val = cell(r, cols["idx_col"])[0].strip()
        sha_raw = cell(r, cols["sha_col"])[0].strip().lower() if cols["sha_col"] is not None else ""
        sha_val = sha_raw if _HEX64_RE.fullmatch(sha_raw) else ""
        if sha_raw and not sha_val:
            issues.append("invalid_sha256")
        if aweme_col_val and link_id_val and aweme_col_val != link_id_val:
            issues.append("evidence_conflict")

        matched: dict | None = None
        match_by = ""
        amb_issue = ""

        # 1. Relative path
        if rel_val:
            hits = _lookup_rel(rel_val)
            if len(hits) == 1:
                matched, match_by = hits[0], "rel_path"
            elif len(hits) > 1:
                amb_issue = "ambiguous_path"
        # 2. file column (exact rel or unique basename)
        if matched is None and not amb_issue and file_val:
            fv_norm = _norm_rel(file_val)
            if "/" in fv_norm:
                hits = _lookup_rel(fv_norm)
                if len(hits) == 1:
                    matched, match_by = hits[0], "file_rel"
                elif len(hits) > 1:
                    amb_issue = "ambiguous_path"
            else:
                hits = by_name_ci.get(fv_norm.casefold(), [])
                if len(hits) == 1:
                    matched, match_by = hits[0], "filename"
                elif len(hits) > 1:
                    amb_issue = "ambiguous_filename"
        # 3. Directory column (single video in folder)
        if matched is None and not amb_issue and dir_val:
            hits = by_dir_ci.get(dir_val.casefold(), [])
            if len(hits) == 1:
                matched, match_by = hits[0], "dir_path"
            elif len(hits) > 1:
                amb_issue = "ambiguous_dir"
        # 4. aweme_id embedded in path or filename
        if matched is None and not amb_issue and aweme_val and re.fullmatch(r"\d{15,22}", aweme_val):
            id_re = re.compile(rf"(?<!\d){re.escape(aweme_val)}(?!\d)")
            hits = [v for v in clean_vids if id_re.search(v["rel"])]
            if len(hits) == 1:
                matched, match_by = hits[0], "aweme_id"
            elif len(hits) > 1:
                amb_issue = "ambiguous_aweme_id"
        # 5. Zero-padded subdir prefix matching numeric index
        if matched is None and not amb_issue and idx_val and re.fullmatch(r"\d{1,4}", idx_val):
            iv = int(idx_val)
            pref_re = re.compile(rf"(?:^|/)0*{iv}_")
            hits = [v for v in clean_vids if pref_re.search(v["rel"]) or pref_re.search(v["alias_rel"])]
            if len(hits) == 1:
                matched, match_by = hits[0], "subdir_index"
            elif len(hits) > 1:
                amb_issue = "ambiguous_index"
        # 6. Optional SHA-256 fallback (only when root_dir is explicitly provided)
        if matched is None and not amb_issue and root_dir is not None and sha_val:
            hits = [v for v in clean_vids if _file_sha(v) == sha_val]
            if len(hits) == 1:
                matched, match_by = hits[0], "sha256"
            elif len(hits) > 1:
                amb_issue = "ambiguous_sha256"

        if amb_issue:
            issues.append(amb_issue)
        elif matched is None:
            issues.append("missing_video")
        else:
            # 52-B: Independent cross-evidence verification against ALL present columns!
            conflict = False
            if rel_val:
                r_hits = _lookup_rel(rel_val)
                if not r_hits or matched not in r_hits:
                    conflict = True
            if file_val:
                fv_norm = _norm_rel(file_val)
                if "/" in fv_norm:
                    f_hits = _lookup_rel(fv_norm)
                    if not f_hits or matched not in f_hits:
                        conflict = True
                elif matched["name"].casefold() != fv_norm.casefold():
                    conflict = True
            if dir_val:
                d_hits = by_dir_ci.get(dir_val.casefold(), [])
                if not d_hits or matched not in d_hits:
                    conflict = True
            if aweme_val and re.fullmatch(r"\d{15,22}", aweme_val):
                embedded_ids = _extract_aweme_ids(matched["rel"])
                if embedded_ids and aweme_val not in embedded_ids:
                    conflict = True
                else:
                    id_re = re.compile(rf"(?<!\d){re.escape(aweme_val)}(?!\d)")
                    other_hits = [v for v in clean_vids if v is not matched and id_re.search(v["rel"])]
                    if other_hits and aweme_val not in embedded_ids:
                        conflict = True
            if sha_val and root_dir is not None:
                if _file_sha(matched) != sha_val:
                    conflict = True
            if conflict and "evidence_conflict" not in issues:
                issues.append("evidence_conflict")

        # Flag logical-impossible zero values as "待核异常" (never prematurely claim placeholder)
        if actual_pct is not None and actual_pct == 0.0:
            def _opt_num(ci: int | None) -> float | None:
                if ci is None:
                    return None
                raw_s = cell(r, ci)[0].strip().replace("％", "%").rstrip("%").strip()
                if "," in raw_s:
                    if _THOUSANDS_RE.match(raw_s):
                        raw_s = raw_s.replace(",", "")
                    else:
                        return None
                if not raw_s or not _NUM_RE.match(raw_s):
                    return None
                v_num = float(raw_s)
                return v_num if math.isfinite(v_num) else None

            vv = _opt_num(cols.get("views_col"))
            v5 = _opt_num(cols.get("r5_col"))
            vf = _opt_num(cols.get("finish_col"))
            if (vv is not None and vv > 0.0) or (v5 is not None and v5 == 0.0) or (vf is not None and vf == 0.0):
                issues.append("suspected_zero_placeholder")

        if "malformed_row_columns" in issues:
            actual_pct = None
        parsed_iso = None
        if parsed_dt is not None:
            parsed_iso = parsed_dt.isoformat(sep=" ", timespec="seconds")
        planned.append(dict(
            row_num=r_idx,
            video_rel=matched["rel"] if matched else None,
            client_rel=matched["client_rel"] if matched else None,
            video_name=matched["name"] if matched else (file_val or rel_val or aweme_val or f"第{r_idx}行"),
            video_size=matched["size"] if matched else 0,
            match_by=match_by or "none",
            aweme_id=aweme_val or None,
            expected_sha256=sha_val or None,
            raw_rate=raw_rate_txt,
            actual_pct=actual_pct,
            raw_time=raw_time,
            parsed_time=parsed_iso,
            _sort_dt=parsed_dt,
            issues=issues,
        ))

    # Duplicate checks across rows (normalize aware datetimes to UTC instant so Z vs +08:00 conflicts are caught!)
    def _ts_key(d: dt.datetime | None):
        if d is None:
            return None
        return d.astimezone(dt.timezone.utc) if d.tzinfo is not None else d

    vid_counts = Counter(p["video_rel"].casefold() for p in planned if p["video_rel"])
    id_counts = Counter(p["aweme_id"] for p in planned if p["aweme_id"])
    ts_counts = Counter(_ts_key(p["_sort_dt"]) for p in planned if p["_sort_dt"] is not None and p["video_rel"])
    for p in planned:
        if p["video_rel"] and vid_counts[p["video_rel"].casefold()] > 1:
            p["issues"].append("duplicate_video")
        if p["aweme_id"] and id_counts[p["aweme_id"]] > 1:
            p["issues"].append("duplicate_id")
        tk = _ts_key(p["_sort_dt"])
        if tk is not None and p["video_rel"] and ts_counts[tk] > 1 and not allow_same_timestamp:
            p["issues"].append("timestamp_conflict")

    # Sort ascending by parsed timestamp if time_col exists and unambiguous
    if cols["time_col"] is not None:
        if not mixed_tz_unresolved:
            max_dt = dt.datetime.max.replace(tzinfo=dt.timezone.utc) if tz_kinds and True in tz_kinds else dt.datetime.max
            planned.sort(key=lambda p: (0 if p["_sort_dt"] is not None else 1, p["_sort_dt"] or max_dt, p["row_num"]))
            tz_note = "（已统一换算至同一时区）" if (tz_kinds == {True, False} and tz_hdr is not None) else ""
            order_basis = f"按「{headers[cols['time_col']]}」历史顺序排列（从早到晚，不含成绩可得时点）{tz_note}"
        else:
            order_basis = f"「{headers[cols['time_col']]}」混合了带时区与无时区时间，无法确定先后"
        time_needs_confirm = False
    elif confirm_order:
        order_basis = "按原表行序（用户已显式确认从早到晚，不含成绩可得时点）"
        time_needs_confirm = False
    else:
        order_basis = "未检测到发布时间列（暂按原表行序，待人工显式确认）"
        time_needs_confirm = True

    matched_rels = {p["video_rel"].casefold() for p in planned if p["video_rel"]}
    unmatched_videos = [dict(rel=v["rel"], name=v["name"], size=v["size"]) for v in clean_vids if v["rel"].casefold() not in matched_rels]

    issue_labels = {
        "missing_rate": "缺少跳出率",
        "invalid_rate": "跳出率格式无效",
        "ambiguous_number_format": "数值含歧义逗号（如 0,3%），请先改为标准小数点",
        "malformed_row_columns": "该行列数超出表头（疑似未加引号的逗号拆列）",
        "rate_out_of_range": "跳出率超出 0–100",
        "missing_timestamp": "缺少发布时间",
        "invalid_timestamp": "发布时间无法解析",
        "mixed_timezone_ambiguous": "混合了带时区与无时区时间且表头未明示时区，无法确定先后",
        "timestamp_conflict": "与其他行发布时间完全相同",
        "missing_video": "未找到对应视频文件",
        "suspected_zero_placeholder": "待核异常（2s=0% 且有播放或 5s=0%，请核对）",
        "evidence_conflict": "多列证据冲突（文件名/路径/作品ID/SHA-256 指向不一致）",
        "invalid_sha256": "SHA-256 列格式无效",
        "ambiguous_path": "存在大小写冲突或重名相对路径",
        "ambiguous_filename": "同名不同片（多个子目录含同名文件）",
        "ambiguous_dir": "对应目录下存在多个视频",
        "ambiguous_aweme_id": "多个视频匹配同一作品 ID",
        "ambiguous_index": "多个视频匹配同一序号前缀",
        "ambiguous_sha256": "多个视频 SHA-256 相同",
        "duplicate_video": "同一视频在表中重复出现",
        "duplicate_id": "同一作品 ID 在表中重复出现",
    }

    ready_rows = []
    blocking_rows = 0
    excluded_missing = 0
    excluded_zero = 0
    excluded_row_count = 0
    excluded_rows: list[dict] = []
    missing_video_count = 0
    zero_placeholder_count = 0
    out_rows = []
    for pos, p in enumerate(planned, start=1):
        p.pop("_sort_dt", None)
        p["order"] = pos
        iss_set = set(p["issues"])
        if "missing_video" in iss_set:
            missing_video_count += 1
        if "suspected_zero_placeholder" in iss_set:
            zero_placeholder_count += 1
        p["issue_labels"] = [issue_labels.get(x, x) for x in p["issues"]]
        if not p["issues"]:
            p["status"] = "ok"
            p["include"] = True
            ready_rows.append(p)
        elif skip_missing_video and iss_set == {"missing_video"}:
            p["status"] = "excluded"
            p["include"] = False
            excluded_missing += 1
            excluded_row_count += 1
            excluded_rows.append(dict(row_num=p["row_num"], video_name=p["video_name"], issues=list(p["issues"]), issue_labels=list(p["issue_labels"])))
        elif skip_zero_placeholder and iss_set == {"suspected_zero_placeholder"}:
            p["status"] = "excluded"
            p["include"] = False
            excluded_zero += 1
            excluded_row_count += 1
            excluded_rows.append(dict(row_num=p["row_num"], video_name=p["video_name"], issues=list(p["issues"]), issue_labels=list(p["issue_labels"])))
        elif skip_missing_video and skip_zero_placeholder and iss_set == {"missing_video", "suspected_zero_placeholder"}:
            # P1-3: Count BOTH reasons transparently + unique excluded_row_count + manifest
            p["status"] = "excluded"
            p["include"] = False
            excluded_missing += 1
            excluded_zero += 1
            excluded_row_count += 1
            excluded_rows.append(dict(row_num=p["row_num"], video_name=p["video_name"], issues=list(p["issues"]), issue_labels=list(p["issue_labels"])))
        else:
            p["status"] = "blocked"
            p["include"] = False
            blocking_rows += 1
        out_rows.append(p)

    blockers: list[str] = []
    if dup_headers:
        blockers.append(f"表格存在重名冲突列（{'、'.join(dup_headers)}），请先去重表头后再导入")
    if case_collisions:
        blockers.append(f"目录存在大小写碰撞路径（{len(case_collisions)} 处），请先整理文件名")
    if mixed_tz_unresolved:
        blockers.append("发布时间列混合了带时区与无时区字符串，且表头未注明时区，无法确定先后顺序")
    if unit_info["needs_confirm"]:
        blockers.append(unit_info["error"] or "跳出率单位待人工确认")
    if time_needs_confirm:
        blockers.append("未识别到发布时间列，请先勾选确认「表格已按发布时间从早到晚排列」，或改用含发布时间列的工作表或 CSV")
    if blocking_rows:
        blockers.append(f"有 {blocking_rows} 行存在缺口、冲突、格式异常或重复，请修正或排除后再建库")
    if len(ready_rows) < 5:
        blockers.append(f"有效匹配仅 {len(ready_rows)} 条，至少需要 5 条同号同类历史")
    if len(ready_rows) > 120:
        blockers.append(f"有效匹配 {len(ready_rows)} 条，超过单库 120 条上限")

    reordered = False
    if cols["time_col"] is not None and not mixed_tz_unresolved:
        ok_nums = [p["row_num"] for p in ready_rows]
        reordered = ok_nums != sorted(ok_nums)

    return dict(
        schema="personal-intake-plan-v2",
        table_name=Path(table_name).name,
        table_ext=ext,
        sheets=sheet_names,
        selected_sheet=sel_sheet,
        headers=headers,
        duplicate_headers=dup_headers,
        detected_columns={k: (headers[v] if v is not None else None) for k, v in cols.items()},
        unit=unit_info,
        rate_samples=rate_samples,
        order_basis=order_basis,
        reordered_by_time=reordered,
        time_needs_confirm=time_needs_confirm,
        total_table_rows=len(out_rows),
        total_videos_found=len(clean_vids),
        ready_count=len(ready_rows),
        blocking_count=blocking_rows,
        excluded_row_count=excluded_row_count,
        excluded_missing_count=excluded_missing,
        excluded_zero_count=excluded_zero,
        excluded_rows=excluded_rows,
        missing_video_count=missing_video_count,
        zero_placeholder_count=zero_placeholder_count,
        unmatched_videos=unmatched_videos,
        ok_to_build=not blockers,
        blocking_reasons=blockers,
        rows=out_rows,
    )
