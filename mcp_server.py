#!/usr/bin/env python3
"""Shine Audience Lab v2.2.0 — Pure-Stdlib Local-First MCP Server (JSON-RPC 2.0 over stdio).

Zero third-party Python dependencies (Python 3.11+ standard library + optional local FFmpeg).

Design & Security Guarantees:
1. Local-first, zero silent billing:
   - `eval_opening_2s`, `xray_full_video`, and `compare_ab` default to 0-cost local inspection / dry-run.
   - Any outbound external model call requires BOTH `allow_external_api=true` AND `confirm_outbound=true`
     (and `dry_run=false` for `xray_full_video`). Missing either flag hard-blocks with 0 outbound calls.
2. Path whitelist & traversal sandbox (`--allowed-root` / `SHINE_MCP_ALLOWED_ROOTS`):
   - Rejects `..` path segments, URI schemes, system paths (`/etc`, `C:\\Windows`, etc.),
     secret files (`.ssh`, `.env`, `*.pem`, `*.key`, `id_rsa`, etc.), symlink escapes, and any path
     outside configured allowed roots with explicit error code `PATH_NOT_ALLOWED`.
3. Strict ledger zero-contamination & honest cold-start degradation:
   - `query_account_ledger` and `export_channel_context` (plus resource `shine://channel-audience-context.md`)
     open SQLite strictly read-only (`?mode=ro`) and read JSON ledgers without acquiring write locks.
   - Never reads `private_notes` or `first_guesses`, never mutates official 24-25h ledgers, and never
     fabricates `0%` baselines when `< 5` valid references exist.
4. Secret redaction:
   - API keys are read strictly from environment variables and scrubbed from every outgoing payload.
"""
from __future__ import annotations

import argparse
import datetime as dt
from decimal import Decimal
import hashlib
import json
import math
import os
import pathlib
import re
import sqlite3
import statistics
import sys
from typing import Any
from urllib.parse import parse_qs, urlsplit

ROOT = pathlib.Path(__file__).resolve().parent
SCRIPTS_DIR = ROOT / "skills" / "opening-2s" / "scripts"
for _p in (str(ROOT), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

SERVER_NAME = "shine-audience-lab"
SERVER_VERSION = "2.2.0"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = "2025-03-26"
CONTEXT_RESOURCE_URI = "shine://channel-audience-context.md"
MIN_BASELINE_REFS = 5

VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".mkv", ".webm"})
DB_EXTENSIONS = frozenset({".sqlite", ".sqlite3", ".db"})
MD_EXTENSIONS = frozenset({".md", ".markdown"})
MAX_CONTENT_LENGTH_BYTES = 2_000_000
_UNSET = object()

_URI_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]{1,15}:")
_WIN_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:[\\/]")
_SENSITIVE_DIR_NAMES = frozenset({
    ".ssh", ".gnupg", ".aws", ".kube", ".docker", ".azure",
    ".gcloud", ".config", "etc", "system32", "syswow64",
})
_SENSITIVE_EXACT_NAMES = frozenset({
    ".env", "id_rsa", "id_ed25519", "id_dsa", "id_ecdsa",
    "authorized_keys", "known_hosts", "passwd", "shadow", "sudoers",
    "hosts", "sam", "ntds.dit", "credentials", "credentials.json",
    "secrets.json", "secrets.yaml", "secrets.yml", "token.json",
    ".netrc", ".npmrc", ".pypirc", ".git-credentials",
})
_SENSITIVE_EXTENSIONS = frozenset({
    ".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx", ".secret",
})
_SENSITIVE_ENV_KEY_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL", "AUTH")
_SENSITIVE_JSON_KEYS = frozenset({
    "api_key", "apikey", "access_token", "refresh_token", "auth_token",
    "authorization", "x-goog-api-key", "secret", "client_secret",
    "password", "private_key", "gemini_api_key", "ark_api_key",
    "doubao_api_key", "openai_api_key", "deepseek_api_key", "token",
})
_SECRET_VALUE_PATTERNS = (
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"(?i)Bearer\s+[A-Za-z0-9._-]{16,}"),
    re.compile(r"(?i)x-goog-api-key['\":\s=]+[A-Za-z0-9._-]{8,}"),
)

_ATOMIC_LABELS_ZH = {
    "g1_first_glance_clarity": "首眼清晰度（0.5s 看清主体）",
    "g2_visual_hook_distinct": "首帧视觉抓手与区分度",
    "g3_personal_stake": "观众切身相关感",
    "g4_second_beat_shift": "第 1–2 秒节奏推进/变化",
    "g5_subtitle_or_cue_readable": "手机端字幕/焦点一眼可读",
    "r1_static_or_slow_trap": "静态拖沓/起步偏慢风险",
    "r2_heavy_negative_or_preachy": "说教/压抑/推销防备风险",
    "r3_cognitive_overload": "画面密集/信息过载风险",
    "r4_audio_dead_air_or_flat": "开场静音断档或声音发平风险",
    "r5_cold_audience_barrier": "冷刷陌生路人理解门槛偏高",
}


class SandboxError(ValueError):
    """Structured security or validation error returned cleanly over MCP."""

    def __init__(
        self,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
        *,
        outbound_api_calls: int | str = 0,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
        self.outbound_api_calls = outbound_api_calls

    def to_payload(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": False,
            "error_code": self.code,
            "error": self.message,
            "outbound_api_calls": self.outbound_api_calls,
            "ledger_mutated": False,
        }
        if self.details:
            out["details"] = self.details
        return out


# ---------------------------------------------------------------------------
# Secret Redaction (Defense-in-Depth)
# ---------------------------------------------------------------------------

def _collect_env_secrets() -> list[str]:
    vals: list[str] = []
    for k, v in os.environ.items():
        ku = k.upper()
        if any(marker in ku for marker in _SENSITIVE_ENV_KEY_MARKERS):
            sv = str(v or "").strip()
            if len(sv) >= 8:
                vals.append(sv)
    vals.sort(key=len, reverse=True)
    return vals


def scrub_text(text: str, env_secrets: list[str] | None = None) -> str:
    s = str(text)
    for sec in (env_secrets if env_secrets is not None else _collect_env_secrets()):
        if sec and sec in s:
            s = s.replace(sec, "[REDACTED_SECRET]")
    for pat in _SECRET_VALUE_PATTERNS:
        s = pat.sub("[REDACTED_SECRET]", s)
    return s


def scrub_secrets(obj: Any, _env_secrets: list[str] | None = None) -> Any:
    secrets_list = _env_secrets if _env_secrets is not None else _collect_env_secrets()
    if isinstance(obj, str):
        return scrub_text(obj, secrets_list)
    if isinstance(obj, list):
        return [scrub_secrets(item, secrets_list) for item in obj]
    if isinstance(obj, tuple):
        return [scrub_secrets(item, secrets_list) for item in obj]
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            ks = str(k)
            if ks.lower() in _SENSITIVE_JSON_KEYS:
                cleaned[ks] = "[REDACTED_SECRET]"
            else:
                cleaned[ks] = scrub_secrets(v, secrets_list)
        return cleaned
    return obj


def _find_sensitive_arg_key(obj: Any) -> str | None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            ks = str(k)
            ku = ks.upper()
            if ks.lower() in _SENSITIVE_JSON_KEYS or any(marker in ku for marker in _SENSITIVE_ENV_KEY_MARKERS):
                return ks
            nested = _find_sensitive_arg_key(v)
            if nested is not None:
                return nested
    elif isinstance(obj, list):
        for item in obj:
            nested = _find_sensitive_arg_key(item)
            if nested is not None:
                return nested
    return None


# ---------------------------------------------------------------------------
# Path Whitelist & Sensitive Path Sandbox
# ---------------------------------------------------------------------------

def _norm_for_compare(p: pathlib.Path) -> pathlib.Path:
    real = os.path.realpath(str(p))
    return pathlib.Path(os.path.normcase(real))


def _is_norm_within_root(real_norm: pathlib.Path, root: pathlib.Path) -> bool:
    try:
        real_norm.relative_to(_norm_for_compare(root))
        return True
    except ValueError:
        return False


def _is_relative_safe(candidate: pathlib.Path, root: pathlib.Path) -> bool:
    try:
        _norm_for_compare(candidate).relative_to(_norm_for_compare(root))
        return True
    except ValueError:
        return False


def _verify_subpath_within_roots(
    path: pathlib.Path,
    *,
    allowed_roots: list[pathlib.Path],
) -> pathlib.Path:
    """Re-verify a joined or auto-discovered final subpath using realpath + allowed_roots + sensitive checks."""
    if not allowed_roots:
        raise SandboxError("PATH_NOT_ALLOWED", "未配置白名单目录，已硬拒绝。")
    real_p = pathlib.Path(os.path.realpath(str(path)))
    for candidate in (path, real_p):
        reason = _looks_sensitive_raw(str(candidate))
        if reason:
            raise SandboxError("PATH_NOT_ALLOWED", f"子路径命中敏感拦截规则：{reason}。")
    real_norm = pathlib.Path(os.path.normcase(str(real_p)))
    if not any(_is_norm_within_root(real_norm, root) for root in allowed_roots):
        raise SandboxError(
            "PATH_NOT_ALLOWED",
            "二级子路径或符号链接目标越出白名单目录（--allowed-root / SHINE_MCP_ALLOWED_ROOTS），已硬拒绝。",
        )
    return real_p


def _looks_sensitive_raw(raw_path: str) -> str | None:
    raw_stripped = raw_path.strip()
    norm_slash = raw_stripped.replace("\\", "/")
    low = norm_slash.lower()

    # Hard-reject Windows/NT device path prefixes (\\?\, \\.\, //?/, //./) and UNC network shares (\\host\share)
    if norm_slash.startswith("//"):
        return "禁止使用设备路径前缀或 UNC 网络共享路径（\\\\?\\ / \\\\.\\ / \\\\host\\share）"
    # Hard-reject protocol schemes including single-slash file:/foo and concat:/foo
    if _URI_SCHEME_RE.match(raw_stripped):
        return "禁止使用网络协议或非本地文件路径"
    # Strip valid Windows drive prefix (^[A-Za-z]:[\\/]) and hard-reject any residual colon (blocks NTFS ADS)
    after_drive = raw_stripped[3:] if _WIN_DRIVE_PREFIX_RE.match(raw_stripped) else raw_stripped
    if ":" in after_drive:
        return "禁止路径中出现非法冒号或 NTFS 备用数据流（ADS）"

    # Check POSIX & Windows system prefixes regardless of host OS
    if (
        low == "/etc" or low.startswith("/etc/")
        or low.startswith("/private/etc/")
        or low == "/proc" or low.startswith("/proc/")
        or low == "/sys" or low.startswith("/sys/")
        or low == "/dev" or low.startswith("/dev/")
        or low == "/root" or low.startswith("/root/")
    ):
        return "禁止访问系统敏感目录"
    if re.match(r"^[a-z]:/(?:windows|programdata|etc)(?:/|$)", low):
        return "禁止访问系统敏感目录"

    parts = [p for p in re.split(r"[\\/]+", norm_slash) if p]
    for idx, part in enumerate(parts):
        pl = part.lower()
        if pl == "..":
            return "禁止路径穿越（..）"
        if pl in _SENSITIVE_DIR_NAMES and not (idx == 0 and pl.endswith(":")):
            return f"禁止访问敏感目录或路径片段（{part}）"
        if pl in _SENSITIVE_EXACT_NAMES or pl.startswith(".env."):
            return f"禁止访问敏感文件或密钥文件（{part}）"
        if idx == len(parts) - 1:
            suf = pathlib.PurePosixPath(pl).suffix
            if suf in _SENSITIVE_EXTENSIONS or "api_key" in pl or "apikey" in pl:
                return f"禁止访问密钥或凭据文件（{part}）"
    return None


def parse_allowed_roots(
    cli_roots: list[str] | None = None,
    env_value: str | None = None,
) -> list[pathlib.Path]:
    raw_items: list[str] = []
    if cli_roots:
        raw_items.extend(x.strip() for x in cli_roots if str(x or "").strip())
    env_raw = os.environ.get("SHINE_MCP_ALLOWED_ROOTS", "") if env_value is None else env_value
    if env_raw.strip():
        raw_items.extend(x.strip() for x in env_raw.split(os.pathsep) if x.strip())
    if not raw_items:
        raw_items = [str(ROOT)]

    resolved: list[pathlib.Path] = []
    seen: set[str] = set()
    for item in raw_items:
        p = pathlib.Path(item).expanduser().resolve(strict=False)
        key = os.path.normcase(os.path.realpath(str(p)))
        if key not in seen:
            seen.add(key)
            resolved.append(p)
    return resolved


def validate_path(
    raw_path: Any,
    *,
    allowed_roots: list[pathlib.Path],
    kind: str = "any",
    must_exist: bool = True,
    reject_symlink: bool = False,
) -> pathlib.Path:
    """Strictly validate a user/client supplied path against traversal, sensitive patterns, and whitelist."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise SandboxError("PATH_NOT_ALLOWED", "文件路径不能为空。")
    s = raw_path.strip()
    if "\x00" in s or "\n" in s or "\r" in s:
        raise SandboxError("PATH_NOT_ALLOWED", "路径包含非法控制字符。")
    # Hard-reject device prefixes (\\?\, \\.\, //?/, //./), UNC shares (\\host\share), URI schemes (file:/, concat:/),
    # and any residual colon after stripping a valid Windows drive prefix (blocks NTFS ADS like .env:fake.md)
    s_slash = s.replace("\\", "/")
    if s_slash.startswith("//"):
        raise SandboxError("PATH_NOT_ALLOWED", "禁止使用设备路径前缀或 UNC 网络共享路径（\\\\?\\ / \\\\.\\ / \\\\host\\share）。")
    if _URI_SCHEME_RE.match(s):
        raise SandboxError("PATH_NOT_ALLOWED", "禁止使用网络协议或非本地文件路径。")
    after_drive = s[3:] if _WIN_DRIVE_PREFIX_RE.match(s) else s
    if ":" in after_drive:
        raise SandboxError("PATH_NOT_ALLOWED", "禁止路径中出现非法冒号或 NTFS 备用数据流（ADS）。")

    # 1. Raw sensitive & traversal check BEFORE expansion/resolve
    reason = _looks_sensitive_raw(s)
    if reason:
        raise SandboxError("PATH_NOT_ALLOWED", f"路径被安全沙盒拦截：{reason}。")

    # 2. Expand ~ and check raw symlink (ONLY AFTER pure-string UNC/device/URI/ADS/sensitive checks!)
    expanded = pathlib.Path(s).expanduser()
    reason_exp = _looks_sensitive_raw(str(expanded))
    if reason_exp:
        raise SandboxError("PATH_NOT_ALLOWED", f"路径被安全沙盒拦截：{reason_exp}。")
    if reject_symlink and expanded.is_symlink():
        raise SandboxError("PATH_NOT_ALLOWED", "目标路径不允许为符号链接，已硬拒绝。")

    try:
        resolved = expanded.resolve(strict=False)
    except OSError as exc:
        raise SandboxError("PATH_NOT_ALLOWED", f"无法解析路径：{exc}") from None

    reason_res = _looks_sensitive_raw(str(resolved))
    if reason_res:
        raise SandboxError("PATH_NOT_ALLOWED", f"解析后路径命中敏感拦截规则：{reason_res}。")

    # 3. Strict whitelist check (both resolved path and realpath after symlink deref)
    if not allowed_roots or not any(_is_relative_safe(resolved, root) for root in allowed_roots):
        raise SandboxError(
            "PATH_NOT_ALLOWED",
            "目标路径位于白名单目录（--allowed-root / SHINE_MCP_ALLOWED_ROOTS）之外，已硬拒绝。",
        )

    # Also check realpath unconditionally (covers symlinks in parent directories for not-yet-created files)
    real_resolved = pathlib.Path(os.path.realpath(str(resolved)))
    if not any(_is_relative_safe(real_resolved, root) for root in allowed_roots):
        raise SandboxError("PATH_NOT_ALLOWED", "符号链接或父目录目标越出白名单目录，已硬拒绝。")
    reason_real = _looks_sensitive_raw(str(real_resolved))
    if reason_real:
        raise SandboxError("PATH_NOT_ALLOWED", f"符号链接目标命中敏感拦截规则：{reason_real}。")

    # 4. Kind-specific extension & existence validation
    suf = resolved.suffix.lower()
    if kind == "video":
        if suf not in VIDEO_EXTENSIONS:
            raise SandboxError(
                "PATH_NOT_ALLOWED",
                f"仅允许本地视频文件（{', '.join(sorted(VIDEO_EXTENSIONS))}），当前后缀不被允许。",
            )
        if must_exist and not resolved.is_file():
            raise SandboxError("FILE_NOT_FOUND", f"未找到指定视频文件：{resolved.name}")
    elif kind == "sqlite":
        if suf not in DB_EXTENSIONS:
            raise SandboxError(
                "PATH_NOT_ALLOWED",
                f"仅允许 SQLite 账本文件（{', '.join(sorted(DB_EXTENSIONS))}）。",
            )
        if resolved.exists() and not resolved.is_file():
            raise SandboxError("PATH_NOT_ALLOWED", "db_path 必须指向普通 SQLite 文件。")
    elif kind == "data_dir":
        if resolved.exists() and resolved.is_file() and suf != ".json":
            raise SandboxError("PATH_NOT_ALLOWED", "data_dir 必须指向目录或 loop_experience_ledger.json 文件。")
    elif kind == "dir":
        if resolved.exists() and not resolved.is_dir():
            raise SandboxError("PATH_NOT_ALLOWED", "输出目标必须为目录路径。")
    elif kind == "markdown_output":
        if suf not in MD_EXTENSIONS:
            raise SandboxError("PATH_NOT_ALLOWED", "只允许导出为 Markdown 文件（.md / .markdown）。")
        if resolved.exists() and resolved.is_dir():
            raise SandboxError("PATH_NOT_ALLOWED", "output_path 不能是目录。")

    return resolved


# ---------------------------------------------------------------------------
# Billing Guard Helper
# ---------------------------------------------------------------------------

def _require_opt_bool(val: Any, name: str, default: bool) -> bool:
    if val is _UNSET:
        return default
    if type(val) is not bool:
        raise SandboxError("INVALID_PARAM", f"参数 {name} 必须为严格布尔值（true/false），不接受 null、字符串或数字。")
    return val


def _validate_tool_arguments(
    tool_name: str,
    tool_args: dict[str, Any],
    input_schema: dict[str, Any],
) -> None:
    """Strictly validate every declared tool argument against inputSchema BEFORE any branch or early return."""
    props = input_schema.get("properties") or {}
    for k, v in tool_args.items():
        spec = props.get(k)
        if not isinstance(spec, dict):
            continue
        expected_type = spec.get("type")
        if v is None:
            raise SandboxError(
                "INVALID_PARAM",
                f"工具 {tool_name} 的参数 {k} 不接受 null；如需使用默认值请省略该字段。",
                details={"tool": tool_name, "param": k, "expected_type": expected_type},
            )
        if expected_type == "boolean":
            if type(v) is not bool:
                raise SandboxError(
                    "INVALID_PARAM",
                    f"参数 {k} 必须为严格布尔值（true/false）。",
                    details={"tool": tool_name, "param": k, "expected_type": "boolean"},
                )
        elif expected_type == "string":
            if not isinstance(v, str):
                raise SandboxError(
                    "INVALID_PARAM",
                    f"参数 {k} 必须为字符串。",
                    details={"tool": tool_name, "param": k, "expected_type": "string"},
                )
        elif expected_type == "number":
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
                raise SandboxError(
                    "INVALID_PARAM",
                    f"参数 {k} 必须为有限数字。",
                    details={"tool": tool_name, "param": k, "expected_type": "number"},
                )
        elif expected_type == "array":
            if not isinstance(v, list):
                raise SandboxError(
                    "INVALID_PARAM",
                    f"参数 {k} 必须为数组。",
                    details={"tool": tool_name, "param": k, "expected_type": "array"},
                )
        if "enum" in spec and v not in spec["enum"]:
            raise SandboxError(
                "INVALID_PARAM",
                f"参数 {k} 取值非法：{v!r}（仅支持 {', '.join(map(str, spec['enum']))}）。",
                details={"tool": tool_name, "param": k, "allowed": spec["enum"]},
            )


def _enforce_outbound_gate(
    *,
    tool_name: str,
    allow_external_api: Any = _UNSET,
    confirm_outbound: Any = _UNSET,
    dry_run: Any = _UNSET,
    provider: str = "gemini",
    payload_desc: str = "严格截断的本地视频片段",
    est_cost_note: str = "按服务商计费（详见模型价格表，无自动重试）",
) -> bool:
    """Return True if outbound call is explicitly authorized; False for 0-cost local mode;
    raise SandboxError('OUTBOUND_CONFIRMATION_REQUIRED') on any partial/unconfirmed attempt."""
    allow = _require_opt_bool(allow_external_api, "allow_external_api", False)
    confirm = _require_opt_bool(confirm_outbound, "confirm_outbound", False)
    has_dry_run = dry_run is not _UNSET
    if has_dry_run:
        dry_run_val = _require_opt_bool(dry_run, "dry_run", True)
        # When dry_run is True (including default True), strictly remain in 0-cost preflight mode
        # even if allow_external_api=True and confirm_outbound=True.
        if dry_run_val is True:
            return False
        want_live = True
    else:
        want_live = allow

    if not want_live:
        return False

    if not (allow and confirm):
        host_map = {
            "gemini": "generativelanguage.googleapis.com",
            "doubao": "ark.cn-beijing.volces.com",
            "deepseek": "api.deepseek.com",
            "openai_compat": "configured OpenAI-compatible host",
        }
        host = host_map.get(str(provider or "gemini"), str(provider))
        raise SandboxError(
            "OUTBOUND_CONFIRMATION_REQUIRED",
            f"防静默计费拦截：{tool_name} 不会静默发起外部 API 请求（已阻止，0 次外发、0 费用）。"
            f"如需调用外部模型（接收方：{host}；发送内容：{payload_desc}；费用提示：{est_cost_note}），"
            "必须同时显式传入 allow_external_api=true 与 confirm_outbound=true"
            + (" 以及 dry_run=false。" if has_dry_run else "。"),
            details={
                "tool": tool_name,
                "provider": provider,
                "destination_host": host,
                "payload_summary": payload_desc,
                "cost_notice": est_cost_note,
                "required_flags": (
                    ["allow_external_api=true", "confirm_outbound=true", "dry_run=false"]
                    if has_dry_run
                    else ["allow_external_api=true", "confirm_outbound=true"]
                ),
            },
        )
    return True


def _resolve_provider_env_key(provider: str) -> tuple[str, str]:
    env_map: dict[str, tuple[str, ...]] = {
        "gemini": ("GEMINI_API_KEY",),
        "doubao": ("ARK_API_KEY", "DOUBAO_API_KEY"),
        "deepseek": ("DEEPSEEK_API_KEY",),
        "openai_compat": ("OPENAI_API_KEY",),
    }
    candidates = env_map.get(provider, ("GEMINI_API_KEY",))
    for name in candidates:
        val = os.environ.get(name, "").strip()
        if val:
            return name, val
    raise SandboxError(
        "MISSING_API_KEY",
        f"未检测到外部模型环境变量（请在本机配置 {' 或 '.join(candidates)} 后再试；本次 0 次外部请求、0 费用）。",
        details={"provider": provider, "expected_env_vars": list(candidates)},
    )


# ---------------------------------------------------------------------------
# Read-Only Ledger Readers (SQLite ?mode=ro + Personal JSON Read-Only)
# ---------------------------------------------------------------------------

def _sha256_str(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _parse_iso_ts(raw: Any) -> float:
    if not isinstance(raw, str) or not raw.strip():
        return 0.0
    try:
        return dt.datetime.fromisoformat(raw.strip()).timestamp()
    except ValueError:
        return 0.0


def _read_sqlite_ledger_readonly(
    db_path: pathlib.Path,
    *,
    series: str | None = None,
    allowed_roots: list[pathlib.Path] | None = None,
) -> dict[str, Any]:
    """Strictly read-only SQLite inspector using `?mode=ro`. Never creates or writes files.
    Never queries `private_notes` or `first_guesses` tables."""
    if allowed_roots is not None:
        db_path = _verify_subpath_within_roots(db_path, allowed_roots=allowed_roots)
    if not db_path.is_file():
        return {
            "present": False,
            "settled_records": [],
            "pending_count": 0,
            "revoked_count": 0,
            "series_seen": [],
            "retention_observations": [],
            "risk_observations": [],
            "integrity_ok": True,
        }

    uri = f"{db_path.as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        conn.execute("PRAGMA query_only = ON")
        tbl = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='log'"
        ).fetchone()
        if tbl is None:
            return {
                "present": True,
                "settled_records": [],
                "pending_count": 0,
                "revoked_count": 0,
                "series_seen": [],
                "retention_observations": [],
                "risk_observations": [],
                "integrity_ok": True,
            }

        cards: dict[str, dict[str, Any]] = {}
        outcomes: dict[str, dict[str, Any]] = {}
        revocations: dict[str, dict[str, Any]] = {}
        for key, kind, saved in conn.execute("SELECT key, kind, payload FROM log ORDER BY rowid"):
            if _sha256_str(saved) != key:
                raise SandboxError("LEDGER_INTEGRITY_ERROR", "SQLite 账本逐条摘要校验失败，已停止读取。")
            obj = json.loads(saved)
            if obj.get("kind") != kind:
                raise SandboxError("LEDGER_INTEGRITY_ERROR", "SQLite 账本记录类型不符，已停止读取。")
            if kind == "prediction":
                cards[key] = obj
            elif kind == "result" and obj.get("card") in cards:
                outcomes[str(obj["card"])] = obj
            elif kind == "revocation" and obj.get("card") in cards:
                revocations[str(obj["card"])] = obj
    finally:
        conn.close()

    series_seen = sorted({str(c.get("series") or "") for c in cards.values() if c.get("series")})
    settled_rows: list[dict[str, Any]] = []
    pending_count = 0
    revoked_count = 0

    # Collect semantic atomic signal correlation if available
    atomic_scores_by_key: dict[str, list[tuple[float, float]]] = {}

    for key, card in cards.items():
        c_series = str(card.get("series") or "")
        if series and c_series != series:
            continue
        if key in revocations:
            revoked_count += 1
            continue
        outcome = outcomes.get(key)
        if not outcome:
            pending_count += 1
            continue
        actual_raw = outcome.get("actual")
        if type(actual_raw) not in (int, float) or not math.isfinite(float(actual_raw)):
            continue
        actual_2s = round(float(actual_raw), 2)
        ofc = card.get("official_forecast") if isinstance(card.get("official_forecast"), dict) else None
        pred_raw = (ofc.get("official_pct") if ofc else None)
        if pred_raw is None:
            pred_raw = card.get("primary")
        pred_2s = round(float(pred_raw), 2) if type(pred_raw) in (int, float) and math.isfinite(float(pred_raw)) else None
        abs_err = round(abs(pred_2s - actual_2s), 2) if pred_2s is not None else None
        pub_iso = str(outcome.get("published") or "")
        full_opening = str(card.get("opening") or "").strip().lower()
        settled_rows.append({
            "source_store": "sqlite_local",
            "record_id_short": key[:12],
            "content_id_v1": full_opening if len(full_opening) >= 12 else None,
            "identity_scheme": "opening_content_id_v1" if len(full_opening) >= 12 else "missing",
            "opening_sha12": full_opening[:12],
            "series": c_series or None,
            "actual_2s_jump_pct": actual_2s,
            "actual_5s_complete_pct": None,
            "official_forecast_pct": pred_2s,
            "abs_err_pp": abs_err,
            "published_at": pub_iso or None,
            "_sort_ts": _parse_iso_ts(pub_iso) or _parse_iso_ts(card.get("at")),
        })

        sem = card.get("semantic") if isinstance(card.get("semantic"), dict) else None
        if sem and isinstance(sem.get("atomic_signals"), dict):
            items = sem["atomic_signals"].get("items")
            if isinstance(items, dict):
                for ak, av in items.items():
                    if isinstance(av, (int, float)) and not isinstance(av, bool) and ak in _ATOMIC_LABELS_ZH:
                        atomic_scores_by_key.setdefault(ak, []).append((float(av), actual_2s))

    settled_rows.sort(key=lambda r: (r["_sort_ts"], r["record_id_short"]))

    retention_obs: list[str] = []
    risk_obs: list[str] = []
    if len(settled_rows) >= MIN_BASELINE_REFS:
        # Compare high-retention (lower 2s jump) vs high-drop (higher 2s jump) atomic signals if present
        for ak, pairs in sorted(atomic_scores_by_key.items()):
            if len(pairs) < MIN_BASELINE_REFS:
                continue
            hi = [y for v, y in pairs if v >= 1.5]
            lo = [y for v, y in pairs if v <= 0.5]
            if len(hi) >= 2 and len(lo) >= 2:
                diff = round(statistics.fmean(hi) - statistics.fmean(lo), 1)
                lbl = _ATOMIC_LABELS_ZH[ak]
                if diff <= -2.0:
                    retention_obs.append(f"{lbl} 明显出现时，历史 2 秒跳出率平均更低 {abs(diff):.1f} 个百分点（n={len(pairs)}）。")
                elif diff >= 2.0:
                    risk_obs.append(f"{lbl} 出现时，历史 2 秒跳出率平均偏高 +{diff:.1f} 个百分点（n={len(pairs)}）。")

        # Compare forecast drift direction over last 3 settled items
        paired_errs = [
            (r["official_forecast_pct"] - r["actual_2s_jump_pct"])
            for r in settled_rows[-3:]
            if r["official_forecast_pct"] is not None
        ]
        if len(paired_errs) == 3:
            if min(paired_errs) > 0:
                risk_obs.append("最近 3 条已核对作品预测值连续高于真实 2 秒跳出率（系统偏保守，说明近期开头承接有进步）。")
            elif max(paired_errs) < 0:
                risk_obs.append("最近 3 条已核对作品预测值连续低于真实 2 秒跳出率（近期真实掉人比预期重，请复核前 2 秒清晰度与节奏）。")

    return {
        "present": True,
        "settled_records": settled_rows,
        "pending_count": pending_count,
        "revoked_count": revoked_count,
        "series_seen": series_seen,
        "retention_observations": retention_obs,
        "risk_observations": risk_obs,
        "integrity_ok": True,
    }


def _read_personal_ledger_readonly(
    data_dir: pathlib.Path,
    *,
    account_scope: str | None = "default",
    track: str | None = None,
    allowed_roots: list[pathlib.Path] | None = None,
) -> dict[str, Any]:
    """Strictly read-only reader for `loop_experience_ledger.json`. Never acquires lock files or writes."""
    ledger_file = data_dir if data_dir.is_file() else (data_dir / "loop_experience_ledger.json")
    if allowed_roots is not None:
        ledger_file = _verify_subpath_within_roots(ledger_file, allowed_roots=allowed_roots)
    if not ledger_file.is_file():
        return {
            "present": False,
            "official_settled_records": [],
            "imported_ref_records": [],
            "pending_count": 0,
            "retention_observations": [],
            "risk_observations": [],
            "advisory_lessons": [],
            "integrity_ok": True,
        }

    from personal import loop_memory, mm_engine

    raw = json.loads(ledger_file.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or "payload" not in raw or "sha256" not in raw:
        raise SandboxError("LEDGER_INTEGRITY_ERROR", "个人回流账本格式损坏。")
    payload = raw["payload"]
    if loop_memory._canonical_sha(payload) != raw["sha256"]:
        raise SandboxError("LEDGER_INTEGRITY_ERROR", "个人回流账本 SHA-256 校验失败。")

    scope_filter = None if (account_scope in (None, "", "*")) else str(account_scope).strip()
    track_filter = None if (track in (None, "", "*")) else str(track).strip()

    official_rows: list[dict[str, Any]] = []
    imported_rows: list[dict[str, Any]] = []
    pending_count = 0
    diag_samples: dict[tuple[Any, ...], dict[str, dict[str, Any]]] = {}

    unpublished_map = payload.get("unpublished") if isinstance(payload.get("unpublished"), dict) else {}

    for rec in payload.get("records") or []:
        if scope_filter and rec.get("account_scope") != scope_filter:
            continue
        if track_filter and rec.get("track") != track_filter:
            continue
        if rec.get("is_experimental"):
            continue
        prov = str(rec.get("provenance") or "")
        if prov not in ("server_sealed", "agent_native_sealed"):
            continue

        is_official_24h = (
            rec.get("status") == "settled"
            and rec.get("maturity") == "settled_24h"
            and loop_memory._explicit_mature(rec)
        )
        if not is_official_24h:
            if rec.get("status") == "pending" and not unpublished_map.get(rec.get("ticket_id")):
                pending_count += 1
            continue

        act2 = loop_memory._valid_pct_num(rec.get("actual_pct"))
        if act2 is None:
            continue
        act5 = loop_memory._valid_pct_num(rec.get("actual_5s_pct"))
        pred2 = loop_memory._valid_pct_num(rec.get("predicted_pct"))
        abs_err = round(abs(pred2 - act2), 2) if pred2 is not None else None
        op = str(rec.get("opening_sha16") or "").strip().lower()
        cid_v1 = str(rec.get("opening_content_id_v1") or "").strip().lower() or None
        pub_ep = float(rec.get("published_at_epoch") or rec.get("created_at_epoch") or 0.0)
        pub_iso = dt.datetime.fromtimestamp(pub_ep, tz=dt.timezone.utc).isoformat(timespec="seconds") if pub_ep > 0 else None

        official_rows.append({
            "source_store": "personal_official_24h",
            "record_id_short": str(rec.get("ticket_id") or "")[:12],
            "content_id_v1": cid_v1,
            "identity_scheme": "opening_content_id_v1" if cid_v1 else "legacy_encoded_mp4_sha16",
            "opening_sha12": (cid_v1 or op)[:12],
            "opening_sha16": op,
            "account_scope": rec.get("account_scope"),
            "track": rec.get("track"),
            "actual_2s_jump_pct": round(act2, 2),
            "actual_5s_complete_pct": round(act5, 2) if act5 is not None else None,
            "official_forecast_pct": round(pred2, 2) if pred2 is not None else None,
            "abs_err_pp": abs_err,
            "published_at": pub_iso,
            "_sort_ts": pub_ep,
        })

        # Cohort bucketing for homogeneous mm_engine diagnosis (never pool across models/tracks/audio!)
        ck = (
            rec.get("account_scope"),
            rec.get("track"),
            rec.get("tier"),
            rec.get("model_id"),
            rec.get("modality"),
            bool(rec.get("source_has_audio")),
            rec.get("bank_sha") or "",
        )
        snap = rec.get("prediction_snapshot") if isinstance(rec.get("prediction_snapshot"), dict) else {}
        sample = dict(rec)
        sample["source_kind"] = "prepublish_settled_24h"
        sample["card_summary"] = snap.get("audience_card") or rec.get("audience_card") or {
            "seen_0_1s": rec.get("seen_0_1s"),
            "seen_1_2s": rec.get("seen_1_2s"),
            "one_line_edit_tip": rec.get("edit_advice"),
        }
        if op:
            diag_samples.setdefault(ck, {})[op] = sample

    seen_official_ops = {(r.get("opening_sha16"), r.get("track")) for r in official_rows if r.get("opening_sha16")}

    for ref in payload.get("imported_references") or []:
        if ref.get("withdrawn_at") or ref.get("provenance") != "imported_history_reference":
            continue
        if scope_filter and ref.get("account_scope") != scope_filter:
            continue
        if track_filter and ref.get("track") != track_filter:
            continue
        act2 = loop_memory._valid_pct_num(ref.get("actual_pct"))
        if act2 is None:
            continue
        act5 = loop_memory._valid_pct_num(ref.get("actual_5s_pct"))
        op = str(ref.get("opening_sha16") or "").strip().lower()
        cid_v1 = str(ref.get("opening_content_id_v1") or "").strip().lower() or None
        pub_ep = float(ref.get("published_at_epoch") or _parse_iso_ts(ref.get("imported_at")) or 0.0)
        pub_iso = dt.datetime.fromtimestamp(pub_ep, tz=dt.timezone.utc).isoformat(timespec="seconds") if pub_ep > 0 else ref.get("imported_at")

        if (op, ref.get("track")) not in seen_official_ops:
            imported_rows.append({
                "source_store": "personal_imported_reference",
                "record_id_short": str(ref.get("id") or ref.get("ref_id") or op)[:12],
                "content_id_v1": cid_v1,
                "identity_scheme": "opening_content_id_v1" if cid_v1 else "legacy_encoded_mp4_sha16",
                "opening_sha12": (cid_v1 or op)[:12],
                "opening_sha16": op,
                "account_scope": ref.get("account_scope"),
                "track": ref.get("track"),
                "actual_2s_jump_pct": round(act2, 2),
                "actual_5s_complete_pct": round(act5, 2) if act5 is not None else None,
                "official_forecast_pct": None,
                "abs_err_pp": None,
                "published_at": pub_iso,
                "_sort_ts": pub_ep,
            })

        ck = (
            ref.get("account_scope"),
            ref.get("track"),
            ref.get("tier"),
            ref.get("model_id"),
            ref.get("modality"),
            bool(ref.get("source_has_audio")),
            ref.get("bank_sha") or "",
        )
        if op and op not in diag_samples.get(ck, {}):
            diag_samples.setdefault(ck, {})[op] = dict(ref)

    official_rows.sort(key=lambda r: (r["_sort_ts"], r["record_id_short"]))
    imported_rows.sort(key=lambda r: (r["_sort_ts"], r["record_id_short"]))

    retention_obs: list[str] = []
    risk_obs: list[str] = []
    selected = max(
        diag_samples.values(),
        key=lambda grp: (sum(bool(x.get("vec")) for x in grp.values()), len(grp)),
        default={},
    )
    if selected:
        diag = mm_engine.build_account_opening_diagnosis_stdlib(list(selected.values()))
        for item in (diag.get("good_patterns") or [])[:3]:
            if isinstance(item, dict):
                hl = str(item.get("headline") or item.get("label") or "").strip()
                gm = item.get("good_mean_10")
                bm = item.get("bad_mean_10")
                if hl:
                    suffix = f"（留人组均值 {gm}/10 vs 偏高跳出组 {bm}/10）" if (gm is not None and bm is not None) else ""
                    retention_obs.append(f"{hl}{suffix}")
        for item in (diag.get("bad_patterns") or [])[:3]:
            if isinstance(item, dict):
                hl = str(item.get("headline") or item.get("label") or "").strip()
                gm = item.get("good_mean_10")
                bm = item.get("bad_mean_10")
                if hl:
                    suffix = f"（高跳出组均值 {bm}/10 vs 留人组 {gm}/10）" if (gm is not None and bm is not None) else ""
                    risk_obs.append(f"{hl}{suffix}")

    # Verified genes & advisory lessons (explicitly tagged; never promoted to fake certainty)
    advisory_lessons: list[dict[str, str]] = []
    for g in payload.get("genes") or []:
        if scope_filter and g.get("account_scope") != scope_filter:
            continue
        if track_filter and g.get("track") != track_filter:
            continue
        txt = str(g.get("lesson") or "").strip()
        if txt:
            advisory_lessons.append({"status": "verified_gene", "lesson": txt[:200]})
    for h in payload.get("hypotheses") or []:
        if scope_filter and h.get("account_scope") != scope_filter:
            continue
        if track_filter and h.get("track") != track_filter:
            continue
        txt = str(h.get("lesson") or "").strip()
        if txt:
            advisory_lessons.append({"status": str(h.get("status") or "hypothesis_advisory"), "lesson": txt[:200]})

    return {
        "present": True,
        "official_settled_records": official_rows,
        "imported_ref_records": imported_rows,
        "pending_count": pending_count,
        "retention_observations": retention_obs,
        "risk_observations": risk_obs,
        "advisory_lessons": advisory_lessons[:6],
        "integrity_ok": True,
    }


def _fmt_pct(val: float | None, fallback: str = "暂无（样本不足）") -> str:
    if val is None or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
        return fallback
    return f"{float(val):.1f}%"


def render_channel_audience_context_md(summary: dict[str, Any]) -> str:
    """Render clean, zero-leakage `channel-audience-context.md` for Claude Code / Cursor / Codex."""
    status = str(summary.get("status") or "empty_ledger")
    ref_n = int(summary.get("reference_count") or 0)
    ready = bool(summary.get("baseline_ready"))
    now_iso = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

    lines: list[str] = [
        "# Channel Audience Context (`channel-audience-context.md`)",
        "",
        "> 由 **Shine Audience Lab MCP Server (v2.2.0)** 只读生成，供 Claude Code / Cursor / Codex / Antigravity 在构思脚本与审片时参考。",
        "> **零泄漏保证**：本文件不含任何 API Key、创作者私有笔记（`private_notes`）、原始视频绝对路径或抖音作品 ID。",
        "",
        "## 1. 账本状态与诚实边界",
        "",
        f"- **生成时间（UTC）**：`{now_iso}`",
        f"- **账本状态**：`{status}`（{'已达到基线门槛' if ready else '同类参考不足，暂不估数'}）",
        f"- **有效历史参考数**：`{ref_n}` 条（最低基线门槛：`{MIN_BASELINE_REFS}` 条）",
        f"  - SQLite 24–25h 已结算：`{summary.get('sqlite_settled_count', 0)}` 条（待核对：`{summary.get('sqlite_pending_count', 0)}` 条）",
        f"  - 个人回流 24–25h 已结算：`{summary.get('personal_official_24h_count', 0)}` 条（待核对：`{summary.get('personal_pending_count', 0)}` 条）",
        f"  - 个人历史导入参考：`{summary.get('personal_imported_ref_count', 0)}` 条",
        f"  - 跨源去重重叠：`{summary.get('deduplicated_overlap_count', 0)}` 条 · 跨源标识状态：`{summary.get('cross_store_identity_status', 'unknown')}`"
        + (f"（另分列未关联旧版个人记录 `{summary.get('unlinked_legacy_personal_count', 0)}` 条，未与 SQLite 合并计数）" if summary.get("unlinked_legacy_personal_count") else ""),
        f"- **诚实说明**：{summary.get('honest_notice', '')}",
        "",
        "## 2. 历史观众基线（2 秒跳出率 / 5 秒完播率）",
        "",
    ]

    if not ready:
        lines.extend([
            f"- **2 秒跳出率基线**：**同类参考不足（当前 {ref_n}/{MIN_BASELINE_REFS} 条），暂不估数**（严禁以 `0%` 或猜测数值替代）。",
            "- **5 秒完播率基线**：**样本不足，暂不估数**。",
            "",
        ])
    else:
        b2 = summary.get("baseline_2s") or {}
        b5 = summary.get("baseline_5s") or {}
        mae_txt = f"{b2['forecast_mae_pp']:.2f} pp (n={b2['forecast_paired_n']})" if b2.get("forecast_mae_pp") is not None else "暂无发前配对记录"
        lines.extend([
            "| 指标 | 当前数值 | 说明 |",
            "|---|---|---|",
            f"| 最近 5 条 2 秒跳出率均值 | **{_fmt_pct(b2.get('recent5_mean_2s_jump_pct'))}** | 越低越留人（等权平均） |",
            f"| 全量 2 秒跳出率中位数 / 均值 | {_fmt_pct(b2.get('median_2s_jump_pct'))} / {_fmt_pct(b2.get('overall_mean_2s_jump_pct'))} | 样本区间 {_fmt_pct(b2.get('min_2s_jump_pct'))} – {_fmt_pct(b2.get('max_2s_jump_pct'))} |",
            f"| 历史发前预测 MAE | {mae_txt} | 仅计入发前封存且 24–25h 正式结账票 |",
        ])
        if b5.get("ready"):
            lines.append(
                f"| 5 秒完播率均值（n={b5.get('n_valid_5s', 0)}） | **{_fmt_pct(b5.get('mean_5s_complete_pct'))}** | "
                f"2s→5s 续看留存比：{_fmt_pct(b5.get('mean_2s_to_5s_survival_pct'), '暂不可算')} |"
            )
        else:
            lines.append(
                f"| 5 秒完播率基线 | **样本不足（{b5.get('n_valid_5s', 0)}/{MIN_BASELINE_REFS} 条），暂不估数** | 补录至少 5 条真实 5s 完播率后自动开启 |"
            )
        lines.append("")

    recent = summary.get("recent_5_records") or []
    if recent:
        lines.extend([
            "### 最近记录（已脱敏，不含本机路径与作品号）",
            "",
            "| 开头指纹 | 来源 | 实测 2s 跳出 | 实测 5s 完播 | 发前估值 | 绝对误差 | 发布时间 |",
            "|---|---|---:|---:|---:|---:|---|",
        ])
        for r in recent:
            op = r.get("opening_sha12") or "—"
            src = r.get("source_store") or "—"
            a2 = _fmt_pct(r.get("actual_2s_jump_pct"), "—")
            a5 = _fmt_pct(r.get("actual_5s_complete_pct"), "—")
            p2 = _fmt_pct(r.get("official_forecast_pct"), "—")
            er = f"{r['abs_err_pp']:.2f} pp" if r.get("abs_err_pp") is not None else "—"
            pub = str(r.get("published_at") or "—")[:19]
            lines.append(f"| `{op}` | `{src}` | {a2} | {a5} | {p2} | {er} | `{pub}` |")
        lines.append("")

    ret_obs = summary.get("top_retention_signals") or []
    risk_obs = summary.get("top_risk_signals") or []
    lessons = summary.get("advisory_lessons") or []

    lines.extend(["## 3. 本号留人信号与风险观察", ""])
    lines.append("### Top 留人观察（Keep Signals）")
    if ret_obs:
        for item in ret_obs:
            lines.append(f"- {item}")
    else:
        lines.append("- 尚无足够同配置诊断样本，待积累 ≥ 5 条同配置有效记录后自动提炼。")
    lines.append("")

    lines.append("### Top 劝退风险（Drop-off Risks）")
    if risk_obs:
        for item in risk_obs:
            lines.append(f"- {item}")
    else:
        lines.append("- 尚无足够同配置诊断样本，待积累 ≥ 5 条同配置有效记录后自动提炼。")
    lines.append("")

    if lessons:
        lines.append("### 历史复盘笔记（标明验证状态）")
        for ls in lessons:
            lines.append(f"- `[{ls.get('status', 'hypothesis_advisory')}]` {ls.get('lesson', '')}")
        lines.append("")

    lines.extend([
        "## 4. Coding Agent 协作铁律与局限说明",
        "",
        "1. **画面未演即未发生**：审片或改镜时只依据真实前 2s / 前 5s 画面与原声事实，禁止凭脚本脑补未拍出来的画面。",
        "2. **禁止编造百分比**：当样本不足 5 条时，绝不输出猜测的精确留存率或将缺失值写成 `0%`。",
        "3. **默认 0 费用、零账本污染**：通过 MCP 预览、对比与 X 光预检默认纯本机运行，不静默调用付费 API，也不改写 24–25h 官方账本。",
        "4. **单一主控变更**：每次改版优先只改一个最高杠杆点（前 1 秒焦点、去静态停顿、或 2–5s 同指标兑现），再用 `compare_ab` 复核。",
        "",
    ])
    return "\n".join(lines)


def _build_pk_2s_prompt(aud1: bool, aud2: bool) -> str:
    if aud1 and aud2:
        mnote = "两条候选均为严格截断的前 2.000 秒含原声原生视频切片，请同时看画面并听原声，严禁编造 2 秒后内容。"
    elif not aud1 and not aud2:
        mnote = "两条候选均为严格截断的前 2.000 秒静音视频切片，严禁编造任何声音或 2 秒后内容。"
    else:
        mnote = (
            f"两条候选均严格截断前 2.000 秒（第1条{'含原声' if aud1 else '静音'}，"
            f"第2条{'含原声' if aud2 else '静音'}），严禁编造静音片段声音或 2 秒后内容。"
        )
    return (
        f"你是抖音公域前 2 秒（0–2s）选片盲测裁判，请站在「正常上下滑的陌生路人」视角判断。{mnote}\n"
        "请严格依据前 2.000 秒的真实画面与原声，比较哪一条更不容易在前 2 秒被划走：\n"
        "1. 首眼清晰度与手机端可读性（0–1s 能否看清主体/大字，是否暗沉杂乱或静态拖沓）；\n"
        "2. 第 1–2 秒节奏推进与停看钩子（是否给出明确悬念/反差/切身相关感，而非空口说教或硬广腔）。\n"
        "请先分别写清两条前 2 秒的真实体感与劝退点，再综合给出胜负概率 p_first_better（0.0 到 1.0，>0.5 表示第一条前 2 秒更留人，<0.5 表示第二条更留人，严禁偏袒第一条）。\n"
        '请严格按以下字段输出纯 JSON：{"first_summary": "45字内第一条前2秒画面与体感", '
        '"second_summary": "45字内第二条前2秒画面与体感", '
        '"diff_reason": "55字内核心前2秒胜负差异", "p_first_better": 0.55, '
        '"first_edit_tip": "35字内第一条前2秒只改一处", "second_edit_tip": "35字内第二条前2秒只改一处"}'
    )


# ---------------------------------------------------------------------------
# Core MCP Tool Implementations
# ---------------------------------------------------------------------------

class ShineMCPServer:
    """Pure-stdlib MCP JSON-RPC 2.0 server with strict path, billing, and read-only guardrails."""

    def __init__(
        self,
        *,
        allowed_roots: list[pathlib.Path],
        default_db_path: pathlib.Path | None = None,
        default_data_dir: pathlib.Path | None = None,
    ):
        self.allowed_roots = list(allowed_roots)
        self.default_db_path = default_db_path
        self.default_data_dir = default_data_dir
        self.initialized = False

    def _default_sqlite_candidate(self) -> pathlib.Path | None:
        if self.default_db_path is not None:
            return _verify_subpath_within_roots(self.default_db_path, allowed_roots=self.allowed_roots)
        # Look for local.sqlite inside allowed roots (re-verify via realpath + allowed_roots!)
        for root in self.allowed_roots:
            cand = root / "local.sqlite"
            if cand.exists() or cand.is_symlink():
                real_cand = _verify_subpath_within_roots(cand, allowed_roots=self.allowed_roots)
                if real_cand.is_file():
                    return real_cand
        return None

    def _default_data_dir_candidate(self) -> pathlib.Path | None:
        if self.default_data_dir is not None:
            real_dir = _verify_subpath_within_roots(self.default_data_dir, allowed_roots=self.allowed_roots)
            if not real_dir.is_file():
                _verify_subpath_within_roots(real_dir / "loop_experience_ledger.json", allowed_roots=self.allowed_roots)
            return real_dir
        for root in self.allowed_roots:
            for rel in ("personal-data", "."):
                cand_dir = root / rel
                if not (cand_dir.exists() or cand_dir.is_symlink()):
                    continue
                ledger_cand = cand_dir / "loop_experience_ledger.json"
                if cand_dir.is_symlink() or ledger_cand.exists() or ledger_cand.is_symlink():
                    real_dir = _verify_subpath_within_roots(cand_dir, allowed_roots=self.allowed_roots)
                    real_ledger = _verify_subpath_within_roots(ledger_cand, allowed_roots=self.allowed_roots)
                    if real_ledger.is_file():
                        return real_dir
        return None

    # ---- Tool 1: eval_opening_2s ----
    def tool_eval_opening_2s(self, args: dict[str, Any]) -> dict[str, Any]:
        video_path = validate_path(
            args.get("video_path"),
            allowed_roots=self.allowed_roots,
            kind="video",
            must_exist=True,
        )
        provider = str(args.get("provider") or "gemini").strip().lower()
        if provider not in ("gemini", "doubao", "deepseek", "openai_compat"):
            raise SandboxError("INVALID_PARAM", f"不支持的 provider：{provider}。")
        track = str(args.get("track") or "talk").strip() or "talk"

        want_outbound = _enforce_outbound_gate(
            tool_name="eval_opening_2s",
            allow_external_api=args.get("allow_external_api", _UNSET),
            confirm_outbound=args.get("confirm_outbound", _UNSET),
            provider=provider,
            payload_desc="严格截断的 [0, 2.000s) 去元数据前 2 秒切片",
            est_cost_note="约 1 次多模态请求（无自动重试），按所选模型服务商计费",
        )

        import agent_bridge
        from personal import jev_xray

        probe = jev_xray.probe_video_info(video_path)
        has_audio = bool(probe.get("has_audio"))
        duration_s = float(probe.get("duration_s") or 0.0)

        # Optional neutral slicing into a whitelisted directory
        slice_manifest: dict[str, Any] | None = None
        if args.get("slice_out_dir"):
            out_dir = validate_path(
                args.get("slice_out_dir"),
                allowed_roots=self.allowed_roots,
                kind="dir",
                must_exist=False,
                reject_symlink=True,
            )
            # Re-verify every joined output & temporary ffmpeg child path via realpath + allowed_roots before writing!
            for child_name in ("clip_2s.mp4", "clip_2s.tmp.mp4", "clip_5s.mp4", "clip_5s.tmp.mp4", "manifest.json"):
                child_path = out_dir / child_name
                _verify_subpath_within_roots(child_path, allowed_roots=self.allowed_roots)
                if child_path.is_symlink():
                    raise SandboxError("PATH_NOT_ALLOWED", f"输出子路径 {child_name} 不允许为符号链接，已硬拒绝。")
            mf = agent_bridge.slice_video_for_agent(video_path, out_dir)
            slice_manifest = {
                "opening_sha16": mf["opening_sha16"],
                "duration_2s": mf["duration_2s"],
                "duration_5s": mf["duration_5s"],
                "source_has_audio": mf["source_has_audio"],
                "clip_2s_name": pathlib.Path(mf["clip_2s_path"]).name,
                "clip_5s_name": pathlib.Path(mf["clip_5s_path"]).name,
                "manifest_name": "manifest.json",
            }

        # Local physical 0-2s feature inspection (pure local FFmpeg, 0 API calls)
        physical_block: dict[str, Any]
        opening_sha16: str | None = None
        try:
            import estimate as est_mod
            import media as media_mod
            import opening as opening_mod

            ev = media_mod.inspect_opening(video_path)
            raw_pct, outside_2sd = est_mod.estimate(ev["x"], opening_mod.WEIGHTS)
            opening_sha16 = str(ev["opening"])[:16]
            physical_block = {
                "ok": True,
                "opening_sha16": opening_sha16,
                "source_sha16": str(ev["source"])[:16],
                "features": {
                    "frame_change": ev["x"][0],
                    "spatial_texture": ev["x"][1],
                    "first_frame_contrast": ev["x"][2],
                    "audio_log_rms": ev["x"][3],
                },
                "timeline_0_2s": ev.get("timeline", []),
                "local_physical_reference_2s_pct": raw_pct,
                "signal_outside_2sd": bool(outside_2sd),
                "local_edit_tip": opening_mod._edit_rule_tip(ev["x"]),
                "honest_note": (
                    "local_physical_reference_2s_pct 为单账号开源实验物理基线参考，不代表跨账号真实跳出率；"
                    "请结合 4 段静音时间线、本地 0 记忆盲看或同账号 ≥5 条历史回流做判断。"
                ),
            }
        except Exception as exc:
            physical_block = {
                "ok": False,
                "reason": str(exc),
                "honest_note": "未满足严格 0–2s 单流连续时间轴要求，已降级返回基础探针信息。",
            }

        if not want_outbound:
            return {
                "ok": True,
                "tool": "eval_opening_2s",
                "mode": "local_zero_cost_preview",
                "shadow_only": True,
                "ledger_mutated": False,
                "outbound_api_calls": 0,
                "estimated_cost_usd": 0.0,
                "video_name": video_path.name,
                "track": track,
                "duration_s": duration_s,
                "source_has_audio": has_audio,
                "opening_sha16": opening_sha16 or (slice_manifest["opening_sha16"] if slice_manifest else None),
                "physical_preflight": physical_block,
                "slice_output": slice_manifest,
                "agent_native_prompt_2s": agent_bridge.build_agent_prompt_2s(has_audio),
                "outbound_opt_in_hint": (
                    "当前为纯本机 0 费用预检，未向任何外部接口发送数据，也未写入 24–25h 正式账本。"
                    "若确需调用外部多模态模型，请显式传入 allow_external_api=true 与 confirm_outbound=true。"
                ),
            }

        # Explicitly authorized outbound call (still strictly shadow_only, zero ledger write!)
        _resolve_provider_env_key(provider)
        import semantic as sem_mod

        try:
            sem_res = sem_mod.run_semantic_challenger(
                video_path,
                allow_external_api=True,
                provider=provider,
            )
        except SandboxError as exc:
            raise SandboxError(
                exc.code,
                exc.message,
                exc.details,
                outbound_api_calls="unknown_possible_billed",
            ) from None
        except Exception as exc:
            raise SandboxError(
                "TOOL_EXECUTION_ERROR",
                str(exc),
                outbound_api_calls="unknown_possible_billed",
            ) from None
        return {
            "ok": True,
            "tool": "eval_opening_2s",
            "mode": "external_shadow_preview",
            "shadow_only": True,
            "ledger_mutated": False,
            "outbound_api_calls": int(sem_res.get("api_calls_count") or 1),
            "provider": provider,
            "video_name": video_path.name,
            "track": track,
            "duration_s": duration_s,
            "source_has_audio": has_audio,
            "opening_sha16": opening_sha16,
            "physical_preflight": physical_block,
            "semantic_shadow": sem_res,
            "honest_note": "外部模型结果仅作影子预览，未写入 24–25h 正式账本。",
        }

    # ---- Tool 2: xray_full_video ----
    def tool_xray_full_video(self, args: dict[str, Any]) -> dict[str, Any]:
        from personal import jev_xray

        # Validate ALL option types BEFORE any early return (including use_demo_sample branch)
        use_demo_sample = _require_opt_bool(args.get("use_demo_sample", _UNSET), "use_demo_sample", False)
        use_motion_strip = _require_opt_bool(args.get("use_motion_strip", _UNSET), "use_motion_strip", True)
        dry_run = _require_opt_bool(args.get("dry_run", _UNSET), "dry_run", True)
        allow_ext_arg = args.get("allow_external_api", _UNSET)
        confirm_out_arg = args.get("confirm_outbound", _UNSET)
        _require_opt_bool(allow_ext_arg, "allow_external_api", False)
        _require_opt_bool(confirm_out_arg, "confirm_outbound", False)

        profile_raw = args.get("profile", _UNSET)
        if profile_raw is _UNSET:
            profile = "universal_short"
        elif isinstance(profile_raw, str):
            profile = profile_raw.strip() or "universal_short"
        else:
            raise SandboxError("INVALID_PARAM", "profile 必须为字符串。")
        if profile not in jev_xray.PROFILE_DEFAULT_CPS:
            raise SandboxError(
                "INVALID_PARAM",
                f"不支持的 profile：{profile}（可选：{', '.join(jev_xray.PROFILE_DEFAULT_CPS)}）。",
            )

        scope_raw = args.get("scan_scope", _UNSET)
        if scope_raw is _UNSET:
            scan_scope = "full"
        elif isinstance(scope_raw, str):
            scan_scope = scope_raw.strip() or "full"
        else:
            raise SandboxError("INVALID_PARAM", "scan_scope 必须为字符串。")
        if scan_scope not in ("5s", "full"):
            raise SandboxError("INVALID_PARAM", "scan_scope 仅支持 '5s' 或 'full'。")

        raw_cps = args.get("checkpoints", _UNSET)
        raw_custom_cps: list[tuple[float, Decimal, float, Decimal]] | None = None
        custom_cps: list[float] | None = None
        if raw_cps is not _UNSET:
            if not isinstance(raw_cps, list) or not raw_cps:
                raise SandboxError("INVALID_PARAM", "checkpoints 必须为非空秒数数组。")
            raw_custom_cps = []
            custom_cps = []
            min_cp_dec = Decimal("0.8")
            max_5s_dec = Decimal("5.0")
            for item in raw_cps:
                if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(float(item)):
                    raise SandboxError("INVALID_PARAM", "checkpoints 内所有元素必须为有限数字。")
                raw_val = float(item)
                raw_dec = Decimal(str(raw_val))
                if raw_dec < min_cp_dec:
                    raise SandboxError(
                        "INVALID_PARAM",
                        f"无效切点秒数：{item}（原始值需 >= 0.8s，拒绝舍入放行；本次 0 切片、0 外发）。",
                        details={"invalid_checkpoint_s": raw_val, "min_allowed_s": 0.8},
                    )
                if scan_scope == "5s" and raw_dec > max_5s_dec:
                    raise SandboxError(
                        "INVALID_PARAM",
                        f"scan_scope='5s' 时禁止指定超过 5.0 秒的检查点（收到原始值 {raw_val}s，拒绝舍入放行）；"
                        "如需长片扫描请显式设置 scan_scope='full'（本次 0 切片、0 外发）。",
                        details={"scan_scope": scan_scope, "invalid_checkpoint_s": raw_val, "max_allowed_s": 5.0},
                    )
                ft = round(raw_val, 2)
                ft_dec = Decimal(str(ft))
                if ft_dec < min_cp_dec:
                    raise SandboxError(
                        "INVALID_PARAM",
                        f"无效切点秒数：{item}（有效值 {ft}s < 0.8s；本次 0 切片、0 外发）。",
                        details={"invalid_checkpoint_s": ft, "min_allowed_s": 0.8},
                    )
                if scan_scope == "5s" and ft_dec > max_5s_dec:
                    raise SandboxError(
                        "INVALID_PARAM",
                        f"scan_scope='5s' 有效切点不得超过 5.0 秒（收到 {ft}s；本次 0 切片、0 外发）。",
                        details={"scan_scope": scan_scope, "invalid_checkpoint_s": ft, "max_allowed_s": 5.0},
                    )
                raw_custom_cps.append((raw_val, raw_dec, ft, ft_dec))
                custom_cps.append(ft)
            if len(set(custom_cps)) > 12:
                raise SandboxError("INVALID_PARAM", "单次因果扫描最多支持 12 个切点，避免过度调用。")

        if use_demo_sample:
            demo = jev_xray.build_demo_xray_sample()
            if raw_custom_cps is not None:
                demo_dur_s = float(demo["duration_s"])
                demo_max_dec = Decimal(str(demo_dur_s)) - Decimal("0.15")
                for raw_val, raw_dec, ft, ft_dec in raw_custom_cps:
                    if raw_dec > demo_max_dec or ft_dec > demo_max_dec:
                        raise SandboxError(
                            "INVALID_PARAM",
                            f"检查点 {raw_val}s（有效值 {ft}s）超出示例视频可扫描有效时长上限 {demo_max_dec}s"
                            f"（示例时长 {demo_dur_s:.2f}s），拒绝舍入或静默截断回退（本次 0 切片、0 外发）。",
                            details={
                                "invalid_checkpoint_s": raw_val,
                                "effective_checkpoint_s": ft,
                                "max_valid_s": float(demo_max_dec),
                                "duration_s": demo_dur_s,
                            },
                        )
            return {
                "ok": True,
                "tool": "xray_full_video",
                "mode": "free_demo_sample",
                "dry_run": False,
                "is_demo_sample": True,
                "shadow_only": True,
                "ledger_mutated": False,
                "outbound_api_calls": 0,
                "estimated_cost_usd": 0.0,
                "xray": demo,
            }

        video_path = validate_path(
            args.get("video_path"),
            allowed_roots=self.allowed_roots,
            kind="video",
            must_exist=True,
        )

        info = jev_xray.probe_video_info(video_path)
        dur_s = float(info["duration_s"])
        max_valid_dec = Decimal(str(dur_s)) - Decimal("0.15")
        max_valid_s = float(max_valid_dec)
        if raw_custom_cps is not None:
            for raw_val, raw_dec, ft, ft_dec in raw_custom_cps:
                if raw_dec > max_valid_dec:
                    raise SandboxError(
                        "INVALID_PARAM",
                        f"检查点原始值 {raw_val}s 超出视频可扫描有效时长上限 {max_valid_dec}s（视频总时长 {dur_s:.3f}s），"
                        "拒绝舍入或静默截断回退（本次 0 切片、0 外发）。",
                        details={"invalid_checkpoint_s": raw_val, "max_valid_s": max_valid_s, "duration_s": dur_s},
                    )
                if ft_dec > max_valid_dec:
                    raise SandboxError(
                        "INVALID_PARAM",
                        f"检查点有效值 {ft}s 超出视频可扫描有效时长上限 {max_valid_dec}s（视频总时长 {dur_s:.3f}s），"
                        "拒绝静默截断回退（本次 0 切片、0 外发）。",
                        details={"invalid_checkpoint_s": ft, "max_valid_s": max_valid_s, "duration_s": dur_s},
                    )
        try:
            cps = (
                jev_xray.resolve_checkpoints(dur_s, profile=profile, checkpoints=custom_cps)
                if custom_cps is not None
                else jev_xray.resolve_scope_checkpoints(dur_s, profile=profile, scan_scope=scan_scope)
            )
        except ValueError as exc:
            raise SandboxError("INVALID_PARAM", str(exc)) from None
        for t in cps:
            t_dec = Decimal(str(float(t)))
            if t_dec < Decimal("0.8"):
                raise SandboxError("INVALID_PARAM", f"有效切点不得低于 0.8 秒：{cps}")
            if scan_scope == "5s" and t_dec > Decimal("5.0"):
                raise SandboxError("INVALID_PARAM", f"scan_scope='5s' 有效切点不得超过 5.0 秒：{cps}")
            if t_dec > max_valid_dec:
                raise SandboxError("INVALID_PARAM", f"有效切点 {t}s 超出视频可扫上限 {max_valid_dec}s：{cps}")
        if custom_cps is not None and sorted(set(custom_cps)) != sorted(set(float(t) for t in cps)):
            raise SandboxError(
                "INVALID_PARAM",
                f"自定义切点 {custom_cps} 存在越界项并被截断为 {cps}，拒绝静默回退（本次 0 切片、0 外发）。",
            )

        want_outbound = _enforce_outbound_gate(
            tool_name="xray_full_video",
            allow_external_api=allow_ext_arg,
            confirm_outbound=confirm_out_arg,
            dry_run=dry_run,
            provider="gemini",
            payload_desc="严格因果截断的 [0..t] 视频前缀与 5 帧动作条",
            est_cost_note="约 $0.00025 / 检查点（gemini-decision-1，0 output tokens，无自动重试）",
        )

        if not want_outbound:
            res = jev_xray.analyze_video_xray(
                video_path,
                profile=profile,
                checkpoints=cps,
                use_motion_strip=use_motion_strip,
                dry_run=True,
                label=video_path.stem,
            )
            return {
                "ok": True,
                "tool": "xray_full_video",
                "mode": "dry_run_preflight",
                "dry_run": True,
                "shadow_only": True,
                "ledger_mutated": False,
                "outbound_api_calls": 0,
                "video_name": video_path.name,
                "scan_scope": scan_scope,
                "effective_checkpoints": cps,
                "xray": res,
            }

        _, api_key = _resolve_provider_env_key("gemini")
        try:
            res = jev_xray.analyze_video_xray(
                video_path,
                api_key=api_key,
                profile=profile,
                checkpoints=cps,
                use_motion_strip=use_motion_strip,
                dry_run=False,
                label=video_path.stem,
            )
        except SandboxError as exc:
            raise SandboxError(
                exc.code,
                exc.message,
                exc.details,
                outbound_api_calls="unknown_possible_billed",
            ) from None
        except Exception as exc:
            raise SandboxError(
                "TOOL_EXECUTION_ERROR",
                str(exc),
                outbound_api_calls="unknown_possible_billed",
            ) from None
        return {
            "ok": True,
            "tool": "xray_full_video",
            "mode": "live_causal_xray",
            "dry_run": False,
            "shadow_only": True,
            "ledger_mutated": False,
            "outbound_api_calls": int(res.get("outbound_calls") or 0),
            "video_name": video_path.name,
            "scan_scope": scan_scope,
            "effective_checkpoints": cps,
            "xray": res,
        }

    # ---- Tool 3: compare_ab ----
    def tool_compare_ab(self, args: dict[str, Any]) -> dict[str, Any]:
        video_a = validate_path(
            args.get("video_a"),
            allowed_roots=self.allowed_roots,
            kind="video",
            must_exist=True,
        )
        video_b = validate_path(
            args.get("video_b"),
            allowed_roots=self.allowed_roots,
            kind="video",
            must_exist=True,
        )
        window = str(args.get("window") or "0-5s").strip()
        if window not in ("0-2s", "0-5s"):
            raise SandboxError("INVALID_PARAM", "window 仅支持 '0-2s' 或 '0-5s'。")
        margin_raw = args.get("margin", 0.10)
        if isinstance(margin_raw, bool) or not isinstance(margin_raw, (int, float)) or not (0.0 <= float(margin_raw) <= 0.5):
            raise SandboxError("INVALID_PARAM", "margin 必须在 [0.0, 0.5] 之间。")
        margin = float(margin_raw)

        want_outbound = _enforce_outbound_gate(
            tool_name="compare_ab",
            allow_external_api=args.get("allow_external_api", _UNSET),
            confirm_outbound=args.get("confirm_outbound", _UNSET),
            provider="gemini",
            payload_desc="A/B 两段严格截断的前 2 秒切片（A→B 与 B→A 正反换序各 1 次）",
            est_cost_note="最多 2 次 gemini-decision-1 决策请求（无自动重试）",
        )

        if want_outbound and window != "0-2s":
            raise SandboxError(
                "UNSUPPORTED_LIVE_WINDOW",
                "外部实调 compare_ab 当前仅支持 window='0-2s'（严格前 2.000 秒 A→B / B→A 换序对比），"
                "不支持对 window='0-5s' 发起外部实调（拒绝假标 '0-5s'，本次 0 次外部请求、0 费用）。"
                "如需 0–5 秒换序盲测，请走纯本机 0 费用 0–5s 换序 PK 提示词；如需外部实调前 2 秒对比，请显式传入 window='0-2s'。",
                details={
                    "requested_window": window,
                    "supported_live_windows": ["0-2s"],
                    "supported_local_windows": ["0-2s", "0-5s"],
                },
            )

        import agent_bridge
        import curve as curve_mod
        from personal import jev_xray

        probe_a = jev_xray.probe_video_info(video_a)
        probe_b = jev_xray.probe_video_info(video_b)
        aud_a = bool(probe_a.get("has_audio"))
        aud_b = bool(probe_b.get("has_audio"))

        try:
            cmp_2s = curve_mod.compare_cuts(video_a, video_b)
        except Exception as exc:
            cmp_2s = {
                "status": "probe_unavailable",
                "headline": "0–2s 物理探针未完成，请核查两段视频时间轴与封装格式。",
                "detail": str(exc),
                "winner_declared": None,
            }

        if window == "0-2s":
            swapped_prompts = {
                "window": "0-2s",
                "protocol": "swapped_order_ab_ba_2s",
                "fwd_a_then_b": _build_pk_2s_prompt(aud_a, aud_b),
                "rev_b_then_a": _build_pk_2s_prompt(aud_b, aud_a),
                "instruction": (
                    "为防位置偏置，请分别使用独立 0 记忆上下文基于严格前 2.000 秒切片执行 A→B 与 B→A 两轮匿名对比，"
                    "两轮指向相反或分差不足阈值时必须弃权（abstain），切勿凭单次物理分直接判胜。"
                ),
            }
        else:
            swapped_prompts = {
                "window": "0-5s",
                "protocol": "swapped_order_ab_ba_5s",
                "fwd_a_then_b": agent_bridge.build_agent_prompt_pk_5s(aud_a, aud_b),
                "rev_b_then_a": agent_bridge.build_agent_prompt_pk_5s(aud_b, aud_a),
                "instruction": (
                    "为防位置偏置，请分别使用独立 0 记忆上下文基于严格前 5.000 秒切片执行 A→B 与 B→A 两轮匿名对比，"
                    "两轮指向相反或分差不足阈值时必须弃权（abstain），切勿凭单次物理分直接判胜。"
                ),
            }

        if not want_outbound:
            return {
                "ok": True,
                "tool": "compare_ab",
                "mode": "local_zero_cost_ab_preflight",
                "shadow_only": True,
                "ledger_mutated": False,
                "outbound_api_calls": 0,
                "estimated_cost_usd": 0.0,
                "window": window,
                "video_a": {"name": video_a.name, **probe_a, "covers_5s": float(probe_a["duration_s"]) >= 4.95},
                "video_b": {"name": video_b.name, **probe_b, "covers_5s": float(probe_b["duration_s"]) >= 4.95},
                "opening_2s_comparison": cmp_2s,
                "swapped_pk_prompts": swapped_prompts,
                "winner_declared": None,
                "honest_note": (
                    "当前为纯本机 0 费用 A/B 客观探针与换序 PK 预检，未发起外部请求、未写入正式账本，"
                    "物理对比分不直接宣判赢家。"
                ),
            }

        _resolve_provider_env_key("gemini")
        import semantic as sem_mod

        try:
            ab_res = sem_mod.compare_openings_ab_ba(
                video_a,
                video_b,
                allow_external_api=True,
                margin=margin,
            )
        except SandboxError as exc:
            raise SandboxError(
                exc.code,
                exc.message,
                exc.details,
                outbound_api_calls="unknown_possible_billed",
            ) from None
        except Exception as exc:
            raise SandboxError(
                "TOOL_EXECUTION_ERROR",
                str(exc),
                outbound_api_calls="unknown_possible_billed",
            ) from None
        return {
            "ok": True,
            "tool": "compare_ab",
            "mode": "external_swapped_ab_ba_shadow",
            "shadow_only": True,
            "ledger_mutated": False,
            "outbound_api_calls": int(ab_res.get("api_calls_count") or 0),
            "window": "0-2s",
            "video_a": {"name": video_a.name, **probe_a},
            "video_b": {"name": video_b.name, **probe_b},
            "opening_2s_comparison": cmp_2s,
            "ab_ba_result": ab_res,
            "winner_declared": ab_res.get("winner"),
        }

    # ---- Tool 4: query_account_ledger (ALWAYS 0 cost, STRICTLY read-only) ----
    def _build_ledger_summary(self, args: dict[str, Any]) -> dict[str, Any]:
        raw_db = args.get("db_path")
        raw_dir = args.get("data_dir")
        series = str(args.get("series")).strip() if args.get("series") not in (None, "") else None
        account_scope = str(args.get("account_scope") or "default").strip()
        track = str(args.get("track")).strip() if args.get("track") not in (None, "") else None

        db_path: pathlib.Path | None = None
        if raw_db not in (None, ""):
            db_path = validate_path(raw_db, allowed_roots=self.allowed_roots, kind="sqlite", must_exist=False)
        elif raw_dir in (None, ""):
            db_path = self._default_sqlite_candidate()

        data_dir: pathlib.Path | None = None
        if raw_dir not in (None, ""):
            data_dir = validate_path(raw_dir, allowed_roots=self.allowed_roots, kind="data_dir", must_exist=False)
        elif raw_db in (None, ""):
            data_dir = self._default_data_dir_candidate()

        sq = (
            _read_sqlite_ledger_readonly(db_path, series=series, allowed_roots=self.allowed_roots)
            if db_path is not None
            else {
                "present": False, "settled_records": [], "pending_count": 0,
                "revoked_count": 0, "series_seen": [], "retention_observations": [],
                "risk_observations": [], "integrity_ok": True,
            }
        )
        pl = (
            _read_personal_ledger_readonly(
                data_dir,
                account_scope=account_scope,
                track=track,
                allowed_roots=self.allowed_roots,
            )
            if data_dir is not None
            else {
                "present": False, "official_settled_records": [], "imported_ref_records": [],
                "pending_count": 0, "retention_observations": [], "risk_observations": [],
                "advisory_lessons": [], "integrity_ok": True,
            }
        )

        # Combine chronological references with versioned cross-source content identity (`opening_content_id_v1`).
        # Priority: official 24-25h settled SQLite > personal official 24-25h > imported reference.
        # Guard: if SQLite records exist alongside legacy personal records that lack `opening_content_id_v1`
        # (only encoded MP4 `opening_sha16` and no exact key match to SQLite), NEVER pool the two incompatible
        # identity schemes across the MIN_BASELINE_REFS=5 threshold; keep unlinked legacy records separated!
        source_priority = {
            "sqlite_local": 3,
            "personal_official_24h": 2,
            "personal_imported_reference": 1,
        }

        def _dedup_rank(rec: dict[str, Any]) -> tuple[int, int, int, float, str]:
            return (
                source_priority.get(str(rec.get("source_store") or ""), 0),
                1 if rec.get("actual_5s_complete_pct") is not None else 0,
                1 if rec.get("official_forecast_pct") is not None else 0,
                float(rec.get("_sort_ts") or 0.0),
                str(rec.get("record_id_short") or ""),
            )

        sq_rows = list(sq["settled_records"])
        pl_all_rows = [*pl["official_settled_records"], *pl["imported_ref_records"]]
        sqlite_keys12 = {
            str(r.get("opening_sha12") or "").strip().lower()
            for r in sq_rows
            if str(r.get("opening_sha12") or "").strip()
        }

        mergeable_personal: list[dict[str, Any]] = []
        unlinked_legacy_personal: list[dict[str, Any]] = []
        if not sq_rows:
            mergeable_personal = pl_all_rows
            cross_store_identity_status = "single_store_personal" if pl_all_rows else "empty"
        elif not pl_all_rows:
            cross_store_identity_status = "single_store_sqlite"
        else:
            for r in pl_all_rows:
                cid12 = str(r.get("content_id_v1") or "").strip().lower()[:12]
                op12 = str(r.get("opening_sha12") or "").strip().lower()
                if cid12 or (op12 and op12 in sqlite_keys12):
                    mergeable_personal.append(r)
                else:
                    unlinked_legacy_personal.append(r)
            cross_store_identity_status = (
                "unlinked_legacy_stores_separated"
                if unlinked_legacy_personal
                else "unified_content_id_v1"
            )

        raw_combined: list[dict[str, Any]] = [*sq_rows, *mergeable_personal]
        by_key12: dict[str, dict[str, Any]] = {}
        no_op_records: list[dict[str, Any]] = []
        dedup_overlap_count = 0
        for rec in raw_combined:
            cid12 = str(rec.get("content_id_v1") or "").strip().lower()[:12]
            op12 = cid12 or str(rec.get("opening_sha12") or "").strip().lower()
            if not op12:
                no_op_records.append(rec)
                continue
            prev = by_key12.get(op12)
            if prev is None:
                by_key12[op12] = rec
            else:
                dedup_overlap_count += 1
                if _dedup_rank(rec) > _dedup_rank(prev):
                    by_key12[op12] = rec

        combined: list[dict[str, Any]] = [*by_key12.values(), *no_op_records]
        combined.sort(key=lambda r: (r.get("_sort_ts", 0.0), r.get("record_id_short", "")))

        n_refs = len(combined)
        baseline_ready = n_refs >= MIN_BASELINE_REFS
        unlinked_note = (
            f" 另检测到 {len(unlinked_legacy_personal)} 条旧版个人记录缺少统一解码内容指纹（opening_content_id_v1），"
            "为防跨库重复计数虚跨 5 条门槛，已按分库口径单独列出、未与 SQLite 合并。"
            if unlinked_legacy_personal
            else ""
        )

        if n_refs == 0:
            status = "empty_ledger"
            honest_notice = (
                f"同类参考不足（当前 0/{MIN_BASELINE_REFS} 条有效历史记录），暂不估数。"
                "请先积累至少 5 条满 24–25 小时真实回流数据或导入同账号历史样本后再看账号基线。"
                + unlinked_note
            )
        elif not baseline_ready:
            status = "insufficient_references"
            honest_notice = (
                f"同类参考不足（当前仅 {n_refs}/{MIN_BASELINE_REFS} 条有效历史记录），暂不估数。"
                "以下仅客观列出已登记记录，不渲染缺失基线也不以 0% 替代。"
                + unlinked_note
            )
        else:
            status = "ready"
            honest_notice = (
                f"已基于本机只读账本汇总 {n_refs} 条有效历史记录（等权平均，非播放量加权），"
                "仅供开拍前与发前对照，绝不自动改写官方 24–25h 账本。"
                + unlinked_note
            )

        vals_2s = [float(r["actual_2s_jump_pct"]) for r in combined]
        paired_errs = [float(r["abs_err_pp"]) for r in combined if r.get("abs_err_pp") is not None]

        if baseline_ready:
            recent5_vals = vals_2s[-5:]
            baseline_2s = {
                "ready": True,
                "n_valid_2s": n_refs,
                "recent5_mean_2s_jump_pct": round(statistics.fmean(recent5_vals), 2),
                "overall_mean_2s_jump_pct": round(statistics.fmean(vals_2s), 2),
                "median_2s_jump_pct": round(statistics.median(vals_2s), 2),
                "min_2s_jump_pct": round(min(vals_2s), 2),
                "max_2s_jump_pct": round(max(vals_2s), 2),
                "forecast_paired_n": len(paired_errs),
                "forecast_mae_pp": round(statistics.fmean(paired_errs), 2) if paired_errs else None,
            }
        else:
            baseline_2s = {
                "ready": False,
                "n_valid_2s": n_refs,
                "recent5_mean_2s_jump_pct": None,
                "overall_mean_2s_jump_pct": None,
                "median_2s_jump_pct": None,
                "min_2s_jump_pct": None,
                "max_2s_jump_pct": None,
                "forecast_paired_n": len(paired_errs),
                "forecast_mae_pp": None,
            }

        # Honest 5s completion summary (only when valid compatible 5s rows exist; >=5 for baseline)
        valid_5s_rows = []
        for r in combined:
            a5 = r.get("actual_5s_complete_pct")
            a2 = r.get("actual_2s_jump_pct")
            if a5 is not None and a2 is not None and float(a5) <= (100.0 - float(a2) + 0.05):
                max_5s = 100.0 - float(a2)
                surv = round(min(100.0, max(0.0, float(a5) / max_5s * 100.0)), 1) if max_5s >= 0.5 else None
                valid_5s_rows.append((float(a5), surv))

        if len(valid_5s_rows) >= MIN_BASELINE_REFS:
            survs = [s for _, s in valid_5s_rows if s is not None]
            baseline_5s = {
                "ready": True,
                "n_valid_5s": len(valid_5s_rows),
                "recent5_mean_5s_complete_pct": round(statistics.fmean(v for v, _ in valid_5s_rows[-5:]), 2),
                "mean_5s_complete_pct": round(statistics.fmean(v for v, _ in valid_5s_rows), 2),
                "mean_2s_to_5s_survival_pct": round(statistics.fmean(survs), 1) if survs else None,
            }
        else:
            baseline_5s = {
                "ready": False,
                "n_valid_5s": len(valid_5s_rows),
                "recent5_mean_5s_complete_pct": None,
                "mean_5s_complete_pct": None,
                "mean_2s_to_5s_survival_pct": None,
            }

        # Strip internal sort keys & keep only anonymized recent 5 entries
        recent_5_clean = []
        for r in reversed(combined[-5:]):
            recent_5_clean.append({
                "source_store": r.get("source_store"),
                "record_id_short": r.get("record_id_short"),
                "opening_sha12": r.get("opening_sha12"),
                "series": r.get("series"),
                "track": r.get("track"),
                "actual_2s_jump_pct": r.get("actual_2s_jump_pct"),
                "actual_5s_complete_pct": r.get("actual_5s_complete_pct"),
                "official_forecast_pct": r.get("official_forecast_pct"),
                "abs_err_pp": r.get("abs_err_pp"),
                "published_at": r.get("published_at"),
            })

        top_retention = list(dict.fromkeys([*pl["retention_observations"], *sq["retention_observations"]]))[:5]
        top_risks = list(dict.fromkeys([*pl["risk_observations"], *sq["risk_observations"]]))[:5]

        return {
            "ok": True,
            "status": status,
            "baseline_ready": baseline_ready,
            "read_only": True,
            "ledger_mutated": False,
            "outbound_api_calls": 0,
            "estimated_cost_usd": 0.0,
            "reference_count": n_refs,
            "deduplicated_overlap_count": dedup_overlap_count,
            "cross_store_identity_status": cross_store_identity_status,
            "unlinked_legacy_personal_count": len(unlinked_legacy_personal),
            "store_breakdown": {
                "official_sqlite_count": len(sq_rows),
                "personal_linked_count": len(mergeable_personal),
                "personal_unlinked_legacy_count": len(unlinked_legacy_personal),
            },
            "min_required_references": MIN_BASELINE_REFS,
            "sqlite_present": sq["present"],
            "sqlite_settled_count": len(sq["settled_records"]),
            "sqlite_pending_count": sq["pending_count"],
            "sqlite_revoked_count": sq["revoked_count"],
            "sqlite_series_seen": sq["series_seen"],
            "personal_present": pl["present"],
            "personal_official_24h_count": len(pl["official_settled_records"]),
            "personal_imported_ref_count": len(pl["imported_ref_records"]),
            "personal_pending_count": pl["pending_count"],
            "recent5_mean_2s_jump_pct": baseline_2s["recent5_mean_2s_jump_pct"],
            "baseline_2s": baseline_2s,
            "baseline_5s": baseline_5s,
            "recent_5_records": recent_5_clean,
            "top_retention_signals": top_retention,
            "top_risk_signals": top_risks,
            "advisory_lessons": pl["advisory_lessons"],
            "honest_notice": honest_notice,
        }

    def tool_query_account_ledger(self, args: dict[str, Any]) -> dict[str, Any]:
        export_md = _require_opt_bool(args.get("export_context_md", _UNSET), "export_context_md", False)
        summary = self._build_ledger_summary(args)
        summary["tool"] = "query_account_ledger"
        if export_md:
            summary["context_markdown"] = scrub_text(render_channel_audience_context_md(summary))
        return summary

    # ---- Tool 5: export_channel_context ----
    def tool_export_channel_context(self, args: dict[str, Any]) -> dict[str, Any]:
        allow_overwrite = _require_opt_bool(args.get("allow_overwrite", _UNSET), "allow_overwrite", False)
        summary = self._build_ledger_summary(args)
        md_text = scrub_text(render_channel_audience_context_md(summary))

        written_file: str | None = None
        if args.get("output_path") not in (None, ""):
            out_path = validate_path(
                args.get("output_path"),
                allowed_roots=self.allowed_roots,
                kind="markdown_output",
                must_exist=False,
                reject_symlink=True,
            )
            _verify_subpath_within_roots(out_path, allowed_roots=self.allowed_roots)
            if out_path.is_symlink():
                raise SandboxError("PATH_NOT_ALLOWED", "output_path 不允许为符号链接，已硬拒绝。")
            if out_path.exists() and not allow_overwrite:
                raise SandboxError(
                    "OVERWRITE_NOT_ALLOWED",
                    f"目标文件 {out_path.name} 已存在，为防意外覆盖已拒绝写入；如需覆盖请显式传入 allow_overwrite=true。",
                )
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(md_text, encoding="utf-8")
            written_file = out_path.name

        return {
            "ok": True,
            "tool": "export_channel_context",
            "resource_uri": CONTEXT_RESOURCE_URI,
            "status": summary["status"],
            "baseline_ready": summary["baseline_ready"],
            "reference_count": summary["reference_count"],
            "read_only": written_file is None,
            "ledger_mutated": False,
            "outbound_api_calls": 0,
            "estimated_cost_usd": 0.0,
            "written_file_name": written_file,
            "honest_notice": summary["honest_notice"],
            "context_markdown": md_text,
        }

    # ---- Tool Registry & Schemas ----
    def list_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "eval_opening_2s",
                "description": (
                    "Evaluate the first 2.000 seconds ([0, 2.000s)) of a whitelisted local video. "
                    "Defaults to 0-cost local physical & timeline preflight with zero external API calls "
                    "and zero mutations to the official 24-25h ledger. Any outbound model call requires "
                    "BOTH allow_external_api=true AND confirm_outbound=true."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "video_path": {"type": "string", "description": "Local video file path inside --allowed-root (.mp4/.mov/.mkv/.webm)."},
                        "allow_external_api": {"type": "boolean", "default": False, "description": "Must be true (together with confirm_outbound=true) to call external models."},
                        "confirm_outbound": {"type": "boolean", "default": False, "description": "Explicit user cost/privacy confirmation required when allow_external_api=true."},
                        "provider": {"type": "string", "enum": ["gemini", "doubao", "deepseek", "openai_compat"], "default": "gemini"},
                        "track": {"type": "string", "default": "talk", "description": "Content track hint (talk/animation/huaguxi/lifestyle/other)."},
                        "slice_out_dir": {"type": "string", "description": "Optional whitelisted output directory for strict metadata-free clip_2s.mp4 & clip_5s.mp4."},
                    },
                    "required": ["video_path"],
                    "additionalProperties": False,
                },
                "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
            },
            {
                "name": "xray_full_video",
                "description": (
                    "Run a causal second-by-second retention X-Ray preflight (dry_run=true by default, 0 cost, "
                    "returns duration, audio flag, recommended checkpoints, and projected cost) or replay the "
                    "zero-cost interactive demo sample (use_demo_sample=true). Live cloud scanning requires "
                    "dry_run=false AND allow_external_api=true AND confirm_outbound=true."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "video_path": {"type": "string", "description": "Local video path inside --allowed-root (omit only when use_demo_sample=true)."},
                        "profile": {"type": "string", "enum": ["universal_short", "narrative_drama", "long_form"], "default": "universal_short"},
                        "scan_scope": {"type": "string", "enum": ["5s", "full"], "default": "full"},
                        "checkpoints": {"type": "array", "items": {"type": "number"}, "description": "Optional explicit checkpoint seconds (max 12)."},
                        "use_motion_strip": {"type": "boolean", "default": True},
                        "dry_run": {"type": "boolean", "default": True, "description": "Default true: 0 external calls, returns checkpoint plan & cost estimate."},
                        "use_demo_sample": {"type": "boolean", "default": False, "description": "Return zero-cost built-in demo X-Ray curve & Dual-Brain gate."},
                        "allow_external_api": {"type": "boolean", "default": False},
                        "confirm_outbound": {"type": "boolean", "default": False},
                    },
                    "additionalProperties": False,
                },
                "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
            },
            {
                "name": "compare_ab",
                "description": (
                    "Compare two whitelisted local videos A and B on 0-2s / 0-5s objective physical signals "
                    "(including anti-volume-gaming check) and emit order-swapped (A->B and B->A) blind PK prompts "
                    "aligned with the requested window. Default 0-cost dry-run; live cloud AB/BA shadow comparison "
                    "supports window='0-2s' only and requires allow_external_api=true AND confirm_outbound=true."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "video_a": {"type": "string", "description": "Whitelisted local path to candidate video A."},
                        "video_b": {"type": "string", "description": "Whitelisted local path to candidate video B."},
                        "window": {"type": "string", "enum": ["0-2s", "0-5s"], "default": "0-5s"},
                        "margin": {"type": "number", "default": 0.10, "minimum": 0.0, "maximum": 0.5},
                        "allow_external_api": {"type": "boolean", "default": False},
                        "confirm_outbound": {"type": "boolean", "default": False},
                    },
                    "required": ["video_a", "video_b"],
                    "additionalProperties": False,
                },
                "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
            },
            {
                "name": "query_account_ledger",
                "description": (
                    "Strictly read-only, always 0-cost query of local Shine Audience Lab SQLite (`local.sqlite`) "
                    "and/or personal JSON ledgers (`loop_experience_ledger.json`). Returns settled statistics, "
                    "recent-5 baseline, top retention/drop-off observations, honest degradation when <5 references exist, "
                    "and optional read-only `channel-audience-context.md` Markdown when export_context_md=true."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "db_path": {"type": "string", "description": "Optional whitelisted path to SQLite ledger (local.sqlite)."},
                        "data_dir": {"type": "string", "description": "Optional whitelisted path to personal-data dir or loop_experience_ledger.json."},
                        "series": {"type": "string", "description": "Optional series filter for SQLite ledger."},
                        "account_scope": {"type": "string", "default": "default", "description": "Account scope for personal JSON ledger ('*' for all)."},
                        "track": {"type": "string", "description": "Optional track filter for personal JSON ledger."},
                        "export_context_md": {"type": "boolean", "default": False, "description": "Include read-only channel-audience-context.md text in response."},
                    },
                    "additionalProperties": False,
                },
                "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
            },
            {
                "name": "export_channel_context",
                "description": (
                    "Generate a clean, zero-leakage `channel-audience-context.md` digest for Claude Code, Cursor, "
                    "Codex, or Antigravity from local Shine ledgers. Read-only by default (returns Markdown in response "
                    "with 0 disk writes); optional whitelisted `output_path` requires explicit `allow_overwrite=true` to replace existing files."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "db_path": {"type": "string", "description": "Optional whitelisted path to SQLite ledger."},
                        "data_dir": {"type": "string", "description": "Optional whitelisted path to personal-data dir."},
                        "series": {"type": "string"},
                        "account_scope": {"type": "string", "default": "default"},
                        "track": {"type": "string"},
                        "output_path": {"type": "string", "description": "Optional whitelisted .md path to write; omit for 0-write read-only output."},
                        "allow_overwrite": {"type": "boolean", "default": False, "description": "Must be true to overwrite an existing file at output_path."},
                    },
                    "additionalProperties": False,
                },
                "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
            },
        ]

    def list_resources(self) -> list[dict[str, Any]]:
        return [
            {
                "uri": CONTEXT_RESOURCE_URI,
                "name": "channel-audience-context.md",
                "title": "Shine Channel Audience Context (Read-Only)",
                "description": (
                    "Read-only account 2s/5s audience baseline, top retention/drop-off signals, and honest sample-size "
                    "boundaries derived from local Shine ledgers. Zero API keys, zero private notes, zero absolute paths."
                ),
                "mimeType": "text/markdown",
            }
        ]

    def read_resource(self, uri: str) -> dict[str, Any]:
        if not isinstance(uri, str) or not uri.strip():
            raise SandboxError("RESOURCE_NOT_FOUND", "缺少资源 URI。")
        parsed = urlsplit(uri.strip())
        base_uri = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        if base_uri != CONTEXT_RESOURCE_URI:
            raise SandboxError("RESOURCE_NOT_FOUND", f"未找到资源：{uri}")
        qs = parse_qs(parsed.query)
        q_args: dict[str, Any] = {}
        for k in ("series", "account_scope", "track"):
            if k in qs and qs[k]:
                q_args[k] = qs[k][0]
        summary = self._build_ledger_summary(q_args)
        md_text = scrub_text(render_channel_audience_context_md(summary))
        return {
            "contents": [
                {
                    "uri": uri.strip(),
                    "mimeType": "text/markdown",
                    "text": md_text,
                }
            ]
        }

    # ---- JSON-RPC 2.0 Dispatcher ----
    def handle_message(self, msg: Any) -> dict[str, Any] | None:
        if not isinstance(msg, dict):
            return _rpc_error(None, -32600, "Invalid Request: expected JSON object.")
        if msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            return _rpc_error(msg.get("id"), -32600, "Invalid Request: missing jsonrpc='2.0' or method.")

        req_id = msg.get("id")
        is_notification = "id" not in msg
        method = msg["method"]
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        # Notifications never receive a JSON-RPC response
        if is_notification:
            if method == "notifications/initialized":
                self.initialized = True
            return None

        try:
            if method == "initialize":
                req_ver = str(params.get("protocolVersion") or "").strip()
                proto = req_ver if req_ver in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
                result = {
                    "protocolVersion": proto,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                    },
                    "serverInfo": {
                        "name": SERVER_NAME,
                        "version": SERVER_VERSION,
                    },
                    "instructions": (
                        "Shine Audience Lab local-first MCP server. All tools default to 0-cost local inspection "
                        "and read-only ledger access. Any outbound external model call requires explicit "
                        "allow_external_api=true AND confirm_outbound=true."
                    ),
                }
                return _rpc_result(req_id, result)

            if method == "ping":
                return _rpc_result(req_id, {})

            if method == "tools/list":
                return _rpc_result(req_id, {"tools": self.list_tools()})

            if method == "tools/call":
                tool_name = params.get("name")
                if not isinstance(tool_name, str) or not tool_name.strip():
                    return _rpc_error(req_id, -32602, "Invalid params: missing tool name.")
                if "arguments" not in params:
                    tool_args: Any = {}
                else:
                    tool_args = params["arguments"]
                if not isinstance(tool_args, dict):
                    return _rpc_error(req_id, -32602, "Invalid params: arguments must be an object.")

                dispatch = {
                    "eval_opening_2s": self.tool_eval_opening_2s,
                    "xray_full_video": self.tool_xray_full_video,
                    "compare_ab": self.tool_compare_ab,
                    "query_account_ledger": self.tool_query_account_ledger,
                    "export_channel_context": self.tool_export_channel_context,
                }
                handler = dispatch.get(tool_name)
                if handler is None:
                    return _rpc_error(req_id, -32602, f"Unknown tool: {tool_name}")

                tool_defs_by_name = {t["name"]: t["inputSchema"] for t in self.list_tools()}
                try:
                    # 1) Reject any secret-like parameter names by substring markers (must use env vars only)
                    bad_secret_key = _find_sensitive_arg_key(tool_args)
                    if bad_secret_key is not None:
                        raise SandboxError(
                            "SECRET_IN_ARGUMENTS_FORBIDDEN",
                            "禁止在 MCP 工具参数中传递 API Key、Token 或密钥，请仅通过本机环境变量配置。",
                            details={"rejected_param": bad_secret_key},
                        )
                    # 2) Strictly reject unknown extra parameters not declared in inputSchema
                    tool_schema = tool_defs_by_name.get(tool_name, {"properties": {}})
                    allowed_keys = set((tool_schema.get("properties") or {}).keys())
                    unknown_keys = sorted(str(k) for k in tool_args if k not in allowed_keys)
                    if unknown_keys:
                        raise SandboxError(
                            "INVALID_PARAM",
                            f"工具 {tool_name} 不接受未知参数：{', '.join(unknown_keys)}。",
                            details={"unknown_params": unknown_keys},
                        )
                    # 3) Strictly validate all parameter types & reject explicit null BEFORE any branch/early return
                    _validate_tool_arguments(tool_name, tool_args, tool_schema)
                    payload = handler(tool_args)
                    safe_payload = scrub_secrets(payload)
                    return _rpc_result(
                        req_id,
                        {
                            "content": [
                                {
                                    "type": "text",
                                    "text": json.dumps(safe_payload, ensure_ascii=False, indent=2),
                                }
                            ],
                            "structuredContent": safe_payload,
                            "isError": False,
                        },
                    )
                except SandboxError as s_err:
                    err_payload = scrub_secrets(s_err.to_payload())
                    return _rpc_result(
                        req_id,
                        {
                            "content": [
                                {
                                    "type": "text",
                                    "text": json.dumps(err_payload, ensure_ascii=False, indent=2),
                                }
                            ],
                            "structuredContent": err_payload,
                            "isError": True,
                        },
                    )
                except Exception as exc:
                    err_payload = scrub_secrets({
                        "ok": False,
                        "error_code": "TOOL_EXECUTION_ERROR",
                        "error": str(exc),
                        "outbound_api_calls": 0,
                        "ledger_mutated": False,
                    })
                    return _rpc_result(
                        req_id,
                        {
                            "content": [
                                {
                                    "type": "text",
                                    "text": json.dumps(err_payload, ensure_ascii=False, indent=2),
                                }
                            ],
                            "structuredContent": err_payload,
                            "isError": True,
                        },
                    )

            if method == "resources/list":
                return _rpc_result(req_id, {"resources": self.list_resources()})

            if method == "resources/read":
                uri = params.get("uri")
                if not isinstance(uri, str) or not uri.strip():
                    return _rpc_error(req_id, -32602, "Invalid params: missing resource uri.")
                try:
                    res = self.read_resource(uri)
                    return _rpc_result(req_id, scrub_secrets(res))
                except SandboxError as s_err:
                    if s_err.code == "RESOURCE_NOT_FOUND":
                        return _rpc_error(req_id, -32002, scrub_text(s_err.message))
                    return _rpc_error(req_id, -32000, scrub_text(s_err.message))

            return _rpc_error(req_id, -32601, f"Method not found: {method}")
        except Exception as exc:
            return _rpc_error(req_id, -32603, scrub_text(f"Internal error: {exc}"))


def _rpc_result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": scrub_secrets(result)}


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": scrub_text(message)}}


# ---------------------------------------------------------------------------
# Stdio Transport Loop (NDJSON default + Content-Length compatibility)
# ---------------------------------------------------------------------------

def _write_stdio_message(out_stream: Any, payload: dict[str, Any], *, framed: bool) -> None:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if framed:
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        out_stream.write(header + body)
    else:
        out_stream.write(body + b"\n")
    out_stream.flush()


def serve_stdio(server: ShineMCPServer) -> int:
    in_buf = sys.stdin.buffer
    out_buf = sys.stdout.buffer

    while True:
        line = in_buf.readline(MAX_CONTENT_LENGTH_BYTES + 256)
        if not line:
            break
        if len(line) > MAX_CONTENT_LENGTH_BYTES and not line.endswith(b"\n"):
            _write_stdio_message(
                out_buf,
                _rpc_error(None, -32600, f"Invalid Request: line exceeds {MAX_CONTENT_LENGTH_BYTES} bytes."),
                framed=False,
            )
            break
        stripped = line.strip()
        if not stripped:
            continue

        framed = False
        raw_bytes = stripped
        if stripped.lower().startswith(b"content-length:"):
            framed = True
            headers: dict[str, str] = {}
            cur_line = line
            header_count = 0
            header_bad = False
            while True:
                if cur_line in (b"\r\n", b"\n", b""):
                    break
                header_count += 1
                if header_count > 32 or len(cur_line) > 4096 or not cur_line.endswith(b"\n"):
                    _write_stdio_message(
                        out_buf,
                        _rpc_error(None, -32600, "Invalid Request: header line too long or too many headers."),
                        framed=True,
                    )
                    header_bad = True
                    break
                dec = cur_line.decode("ascii", errors="ignore").strip()
                if ":" in dec:
                    k, v = dec.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
                cur_line = in_buf.readline(8192)
            if header_bad:
                break
            try:
                length = int(headers.get("content-length", "0"))
            except ValueError:
                _write_stdio_message(out_buf, _rpc_error(None, -32700, "Invalid Content-Length header."), framed=True)
                continue
            if length <= 0 or length > MAX_CONTENT_LENGTH_BYTES:
                _write_stdio_message(
                    out_buf,
                    _rpc_error(
                        None,
                        -32600,
                        f"Invalid Request: Content-Length must be between 1 and {MAX_CONTENT_LENGTH_BYTES} bytes.",
                    ),
                    framed=True,
                )
                continue
            raw_bytes = in_buf.read(length)
            if not raw_bytes or len(raw_bytes) < length:
                break
        elif len(stripped) > MAX_CONTENT_LENGTH_BYTES:
            _write_stdio_message(
                out_buf,
                _rpc_error(
                    None,
                    -32600,
                    f"Invalid Request: message exceeds {MAX_CONTENT_LENGTH_BYTES} bytes limit.",
                ),
                framed=False,
            )
            continue

        try:
            msg = json.loads(raw_bytes.decode("utf-8"))
        except Exception:
            _write_stdio_message(out_buf, _rpc_error(None, -32700, "Parse error: invalid JSON."), framed=framed)
            continue

        resp = server.handle_message(msg)
        if resp is not None:
            _write_stdio_message(out_buf, resp, framed=framed)

    return 0


# ---------------------------------------------------------------------------
# CLI Helpers (--print-config & --self-test)
# ---------------------------------------------------------------------------

def build_client_config(
    *,
    allowed_roots: list[pathlib.Path],
    db_path: pathlib.Path | None = None,
    data_dir: pathlib.Path | None = None,
) -> dict[str, Any]:
    script_path = str((ROOT / "mcp_server.py").resolve())
    args = ["-B", "-X", "utf8", script_path]
    for r in allowed_roots:
        args.extend(["--allowed-root", str(r)])
    if db_path is not None:
        args.extend(["--db", str(db_path)])
    if data_dir is not None:
        args.extend(["--data-dir", str(data_dir)])

    return {
        "mcpServers": {
            SERVER_NAME: {
                "command": "python",
                "args": args,
                "env": {
                    "SHINE_MCP_ALLOWED_ROOTS": os.pathsep.join(str(r) for r in allowed_roots),
                },
            }
        }
    }


def run_self_test(server: ShineMCPServer) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    r_init = server.handle_message({
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": DEFAULT_PROTOCOL_VERSION, "clientInfo": {"name": "self-test", "version": "1.0"}},
    })
    checks.append({"check": "initialize", "passed": bool(r_init and "result" in r_init and r_init["result"]["serverInfo"]["name"] == SERVER_NAME)})

    r_notif = server.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"})
    checks.append({"check": "notifications/initialized_no_reply", "passed": r_notif is None})

    r_ping = server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})
    checks.append({"check": "ping", "passed": bool(r_ping and r_ping.get("result") == {})})

    r_tools = server.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    tool_names = [t["name"] for t in (r_tools or {}).get("result", {}).get("tools", [])]
    expected_tools = ["eval_opening_2s", "xray_full_video", "compare_ab", "query_account_ledger", "export_channel_context"]
    checks.append({"check": "tools/list", "passed": tool_names == expected_tools, "tools": tool_names})

    r_res = server.handle_message({"jsonrpc": "2.0", "id": 4, "method": "resources/list"})
    res_uris = [r["uri"] for r in (r_res or {}).get("result", {}).get("resources", [])]
    checks.append({"check": "resources/list", "passed": CONTEXT_RESOURCE_URI in res_uris})

    r_read = server.handle_message({
        "jsonrpc": "2.0", "id": 5, "method": "resources/read",
        "params": {"uri": CONTEXT_RESOURCE_URI},
    })
    md_ok = bool(r_read and "result" in r_read and "Channel Audience Context" in r_read["result"]["contents"][0]["text"])
    checks.append({"check": "resources/read", "passed": md_ok})

    # Security check 1: path traversal blocked
    r_trav = server.handle_message({
        "jsonrpc": "2.0", "id": 6, "method": "tools/call",
        "params": {"name": "eval_opening_2s", "arguments": {"video_path": "../../etc/passwd"}},
    })
    trav_code = ((r_trav or {}).get("result", {}).get("structuredContent") or {}).get("error_code")
    checks.append({"check": "path_traversal_blocked", "passed": trav_code == "PATH_NOT_ALLOWED"})

    # Security check 2: ADS colon escape blocked
    r_ads = server.handle_message({
        "jsonrpc": "2.0", "id": 7, "method": "tools/call",
        "params": {"name": "export_channel_context", "arguments": {"output_path": str(server.allowed_roots[0] / ".env:fake.md")}},
    })
    ads_code = ((r_ads or {}).get("result", {}).get("structuredContent") or {}).get("error_code")
    checks.append({"check": "ntfs_ads_colon_blocked", "passed": ads_code == "PATH_NOT_ALLOWED"})

    # Security check 3: dry_run=True never bills even if allow_external_api & confirm_outbound are True
    dry_gate_ok = (
        _enforce_outbound_gate(
            tool_name="xray_full_video",
            allow_external_api=True,
            confirm_outbound=True,
            dry_run=True,
        )
        is False
    )
    checks.append({"check": "dry_run_true_never_bills", "passed": dry_gate_ok})

    # Security check 4: zero-cost demo replay
    r_demo = server.handle_message({
        "jsonrpc": "2.0", "id": 8, "method": "tools/call",
        "params": {"name": "xray_full_video", "arguments": {"use_demo_sample": True}},
    })
    demo_ok = bool(
        r_demo
        and not r_demo["result"]["isError"]
        and r_demo["result"]["structuredContent"]["outbound_api_calls"] == 0
    )
    checks.append({"check": "xray_demo_zero_cost", "passed": demo_ok})

    # Security check 5: explicit arguments=null rejected with JSON-RPC -32602
    r_null_args = server.handle_message({
        "jsonrpc": "2.0", "id": 9, "method": "tools/call",
        "params": {"name": "query_account_ledger", "arguments": None},
    })
    null_args_ok = bool(r_null_args and "error" in r_null_args and r_null_args["error"]["code"] == -32602)
    checks.append({"check": "explicit_arguments_null_rejected", "passed": null_args_ok})

    # Security check 6: raw float checkpoint bounds rejected before rounding
    r_cp_hi = server.handle_message({
        "jsonrpc": "2.0", "id": 10, "method": "tools/call",
        "params": {"name": "xray_full_video", "arguments": {"use_demo_sample": True, "scan_scope": "5s", "checkpoints": [5.001]}},
    })
    r_cp_lo = server.handle_message({
        "jsonrpc": "2.0", "id": 11, "method": "tools/call",
        "params": {"name": "xray_full_video", "arguments": {"use_demo_sample": True, "scan_scope": "5s", "checkpoints": [0.7999]}},
    })
    raw_cp_ok = (
        ((r_cp_hi or {}).get("result", {}).get("structuredContent") or {}).get("error_code") == "INVALID_PARAM"
        and ((r_cp_lo or {}).get("result", {}).get("structuredContent") or {}).get("error_code") == "INVALID_PARAM"
    )
    checks.append({"check": "strict_raw_checkpoint_bounds", "passed": raw_cp_ok})

    all_passed = all(c["passed"] for c in checks)
    return {
        "ok": all_passed,
        "server": SERVER_NAME,
        "version": SERVER_VERSION,
        "allowed_roots": [str(r) for r in server.allowed_roots],
        "checks": checks,
    }


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Shine Audience Lab v2.2.0 — Pure-Stdlib Local-First MCP Server (JSON-RPC 2.0 over stdio)"
    )
    p.add_argument(
        "--allowed-root",
        action="append",
        dest="allowed_roots",
        default=[],
        help="Whitelisted root directory for local videos/ledgers (repeatable; or set SHINE_MCP_ALLOWED_ROOTS).",
    )
    p.add_argument("--db", default="", help="Optional default SQLite ledger path (must lie within allowed roots).")
    p.add_argument("--data-dir", default="", help="Optional default personal-data dir (must lie within allowed roots).")
    p.add_argument(
        "--print-config",
        action="store_true",
        help="Print ready-to-paste mcpServers JSON configuration for Claude Code / Cursor / Codex / Antigravity.",
    )
    p.add_argument(
        "--self-test",
        action="store_true",
        help="Run zero-network in-process protocol and sandbox self-tests and print JSON result.",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    roots = parse_allowed_roots(args.allowed_roots or None)

    db_path: pathlib.Path | None = None
    if str(args.db or "").strip():
        db_path = validate_path(args.db, allowed_roots=roots, kind="sqlite", must_exist=False)

    data_dir: pathlib.Path | None = None
    if str(args.data_dir or "").strip():
        data_dir = validate_path(args.data_dir, allowed_roots=roots, kind="data_dir", must_exist=False)

    if args.print_config:
        cfg = build_client_config(allowed_roots=roots, db_path=db_path, data_dir=data_dir)
        sys.stdout.write(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
        return 0

    server = ShineMCPServer(
        allowed_roots=roots,
        default_db_path=db_path,
        default_data_dir=data_dir,
    )

    if args.self_test:
        report = run_self_test(server)
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        return 0 if report["ok"] else 1

    return serve_stdio(server)


if __name__ == "__main__":
    raise SystemExit(main())
