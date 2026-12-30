"""Local web interface to AI Screening Room. Run with Python 3.11+."""
import argparse
import datetime as dt
import getpass
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    # Ensure Windows Python embeddable runtimes (python3xx._pth) can always import local `personal` package
    sys.path.insert(0, str(HERE))


class HTTPServer(ThreadingHTTPServer):
    """Loopback server that starts listening without a reverse-DNS lookup.

    CPython's HTTPServer.server_bind() calls socket.getfqdn() after bind() and
    before listen(). On macOS 15+ with Python 3.15 that lookup can stall ~35s,
    so `room.py --detach` reports 后台服务启动未就绪 even though the child is still
    starting. Shine binds only 127.0.0.1 and never reads server_name.
    """

    def server_bind(self):
        TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = port


SCRIPT = HERE / "skills/opening-2s/scripts/opening.py"
TOKEN = secrets.token_hex(24)
MAX = 256 * 1024 * 1024
DEMO = HERE / "examples/rain.mp4"


def check_runtime_or_guide() -> None:
    if sys.version_info < (3, 11):
        print(
            "【环境提示】需要 Python 3.11 或以上版本。\n"
            "  Windows 可在终端执行：winget install Python.Python.3.12\n"
            "  安装完成后关闭并重新打开终端再试。",
            file=sys.stderr,
        )
        raise SystemExit(1)
    missing = [b for b in ("ffmpeg", "ffprobe") if not shutil.which(b)]
    if missing:
        html_path = HERE / "room.html"
        print(
            f"【环境提示】未在 PATH 中找到：{'、'.join(missing)}。\n"
            "  Windows 安装命令：winget install Gyan.FFmpeg\n"
            "  macOS 安装命令：  brew install ffmpeg\n"
            "  安装完成后重新打开终端，再双击「启动新版.cmd」或运行 python -B -X utf8 room.py --open。\n"
            f"  如暂不安装 FFmpeg，可直接用 Chrome / Edge 打开独立本地页面：{html_path}\n"
            "  即可先在浏览器内免费回看前 2 秒并进入独立练习模式（无需服务器与 FFmpeg）。",
            file=sys.stderr,
        )
        raise SystemExit(1)


def cli(cmd, db_path=None, stdin_bytes=None, env_extra=None):
    full = [sys.executable, "-B", "-X", "utf8", str(SCRIPT)]
    if db_path:
        full.extend(["--db", str(db_path)])
    full.extend(cmd)
    run_kw = {"input": stdin_bytes, "capture_output": True, "timeout": 390}
    if env_extra:
        run_kw["env"] = {**os.environ, **env_extra}
    p = subprocess.run(full, **run_kw)
    if p.returncode:
        msg = p.stderr.decode("utf8", "replace").strip()
        raise ValueError(msg if p.returncode == 2 and len(msg) < 320 else "本机处理失败，请检查运行环境。")
    return json.loads(p.stdout)


_SERIES_RE = re.compile(r"^[\w.-]{1,48}$")
_SERVER_INIT_LOCK = threading.Lock()


def _key_store(server) -> tuple[dict[str, str], threading.Lock]:
    """Lazily initialize RAM-only per-server session key store (tests instantiate HTTPServer directly)."""
    store = getattr(server, "_session_keys", None)
    lock = getattr(server, "_key_lock", None)
    if store is None or lock is None:
        with _SERVER_INIT_LOCK:
            store = getattr(server, "_session_keys", None)
            lock = getattr(server, "_key_lock", None)
            if store is None:
                store = {}
                server._session_keys = store
            if lock is None:
                lock = threading.Lock()
                server._key_lock = lock
    return store, lock


def _resolve_db_path(db_path) -> Path:
    return Path(db_path).expanduser().resolve() if db_path else (Path.home() / ".ai-screening-room" / "local.sqlite")


def _open_evidence_db(db_path):
    import sqlite3
    p = _resolve_db_path(db_path)
    p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    con = sqlite3.connect(str(p))
    return con


def _validate_series(series: str) -> str:
    s = (series or "").strip()
    if not _SERIES_RE.fullmatch(s) or s == "sample":
        raise ValueError("系列代号仅支持 1–48 位字母/数字/下划线/点/短横线，且不可为 sample。")
    return s


def _anchors_root(db_path) -> Path:
    base = Path(db_path).expanduser().resolve().parent if db_path else (Path.home() / ".ai-screening-room")
    return base / "anchors"


def _anchor_meta_path(db_path, series: str) -> Path:
    if not _SERIES_RE.fullmatch(series or "") or series == "sample":
        raise ValueError("系列代号仅支持 1–48 位字母/数字/下划线/点/短横线，且不可为 sample。")
    sh = hashlib.sha256(series.encode("utf8")).hexdigest()
    return _anchors_root(db_path) / sh / "meta.json"


def _pub_anchor(item: dict | None, slot: str) -> dict | None:
    if not isinstance(item, dict) or not item.get("frames_b64"):
        return None
    return {
        "slot": slot,
        "actual_2s_pct": item.get("actual_2s_pct"),
        "opening_sha256": item.get("opening_sha256", ""),
        "timestamps_s": item.get("timestamps_s", [0.04, 0.8, 1.6]),
        "frames": [f"data:image/jpeg;base64,{b}" for b in item["frames_b64"][:3]],
        "saved_at": item.get("saved_at"),
    }


def _read_anchors(db_path, series: str) -> dict:
    mp = _anchor_meta_path(db_path, series)
    if not mp.is_file():
        return {"series": series, "low": None, "high": None, "cold_start_rates": [], "cold_start_median": None}
    meta = json.loads(mp.read_text(encoding="utf8"))
    raw_rates = meta.get("cold_start_rates") or []
    rates = [round(float(x), 2) for x in raw_rates if isinstance(x, (int, float)) and not isinstance(x, bool) and 0.0 <= float(x) <= 100.0][:20]
    med = None
    if rates:
        sr = sorted(rates)
        m = len(sr)
        med = round((sr[m // 2] if m % 2 else 0.5 * (sr[m // 2 - 1] + sr[m // 2])), 2)
    return {
        "series": series,
        "low": _pub_anchor(meta.get("low"), "low"),
        "high": _pub_anchor(meta.get("high"), "high"),
        "cold_start_rates": rates,
        "cold_start_median": med,
    }


def _write_anchor_meta(mp: Path, meta: dict) -> None:
    mp.parent.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    mp.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = mp.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf8")
    if os.name == "posix":
        try:
            os.chmod(mp.parent, 0o700)
            os.chmod(tmp, 0o600)
        except OSError:
            pass
    os.replace(tmp, mp)


def _screening_clip_with_opening(path, *, ui_flags=None) -> tuple[bytes, str]:
    # Clip is only served to the local browser. No semantic call or DB entry.
    from media import inspect_opening, run
    ev = inspect_opening(path)
    if ui_flags is not None:
        ui_flags["silent_start"] = all(x["rms_dbfs"] is None for x in ev["timeline"][:2])
    clip = path.parent / "preview.mp4"
    run("ffmpeg", "-nostdin", "-protocol_whitelist", "file", "-format_whitelist", "mov,matroska,webm",
               "-i", str(path), "-map", "0:V:0", "-map", "0:a:0?", "-map_metadata", "-1",
               "-map_chapters", "-1", "-sn", "-dn", "-t", "2",
               "-vf", "trim=start=0:end=2,setpts=PTS-STARTPTS,fps=30,scale=960:960:force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1",
               "-af", "atrim=start=0:end=2,aresample=16000:first_pts=0,atrim=end_sample=32000",
               "-c:v","libx264","-preset","veryfast","-pix_fmt","yuv420p","-crf","21",
               "-c:a","aac","-ac","1","-movflags","+faststart",
               "-f","mp4",str(clip))
    return clip.read_bytes(), str(ev["opening"])


# Only a UI hint. Input is the already trimmed local preview, never the source
# video or creator history. Optional dependencies must not block screening.
_sound_session = None
_sound_lock = threading.Lock()


def _classify_track_audio(scores):
    """A sound hint, never the final choice. Inputs are four overlapping windows."""
    voice, singing, music = scores[:, 0], scores[:, 24], scores[:, 132]
    if (singing > .25).any() and (voice > .45).any():
        return ""
    if (singing >= .55).sum() >= 2:
        return "singing"
    if (voice >= .85).sum() >= 2:
        return "speech"
    if ((voice >= .25).sum() >= 2 or (voice.max() >= .45 and voice.mean() >= .12)) and singing.max() < .20:
        return "voice_like"
    if music.mean() >= .30 and voice.mean() < .13:
        # Broad timbre hints only. Background music alone is not a performance.
        tradition = scores[:, [228, 259]].sum(axis=1)
        reeds = scores[:, [150, 151, 204, 205]].sum(axis=1)
        if ((tradition + reeds > .012).sum() >= 2 and
                (scores[:, 133].mean() >= .009 or tradition.mean() >= .014)):
            return "song_like"
        return "instrumental"
    return ""


def _track_sound_hint(clip: bytes) -> str:
    global _sound_session
    try:
        from personal import track
        if not track.yamnet_status()[1]:
            return ""
        import numpy as np
        import onnxruntime as ort
        raw = subprocess.run(
            ["ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "pipe",
             "-f", "mov", "-i", "pipe:0", "-map", "0:a:0", "-t", "2",
             "-ar", "16000", "-ac", "1", "-f", "f32le", "pipe:1"],
            input=clip, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=3, check=True,
        ).stdout
        wave = np.frombuffer(raw, dtype="<f4")[:32000]
        if wave.size < 24000 or not np.isfinite(wave).all():
            return ""
        with _sound_lock:
            if _sound_session is None:
                opts = ort.SessionOptions()
                opts.intra_op_num_threads = 1
                _sound_session = ort.InferenceSession(
                    str(track.DATA / "yamnet.onnx"), opts, providers=["CPUExecutionProvider"])
            session = _sound_session
        scores = session.run([session.get_outputs()[0].name], {session.get_inputs()[0].name: wave})[0]
        if scores.ndim != 2 or scores.shape[1] != 521 or not np.isfinite(scores).all():
            return ""
        return _classify_track_audio(scores)
    except Exception:
        return ""
    return ""


def _room_page():
    """Compose the local old-clips tool in the same page, without frames or eval."""
    page = (HERE / "room.html").read_text(encoding="utf8")
    if "<!--SHINE_LIBRARY-->" in page:
        desk = (HERE / "personal" / "desk.html").read_text(encoding="utf8")
        css = desk.split("<style>", 1)[1].split("</style>", 1)[0]
        markup, script = desk.split("<body>", 1)[1].split("<script>", 1)
        script = script.split("</script>", 1)[0]
        # Both templates are bundled source. No filenames, history or user text
        # is interpolated into executable markup.
        partial = ('<template id="libraryParts"><style>' + css + '</style>'
                   '<div class="libraryBody">' + markup + '</div></template>')
        page = page.replace("<!--SHINE_LIBRARY-->", partial, 1)
        page = page.replace("/*SHINE_LIBRARY_JS*/", script, 1)
    return page.replace("__TOKEN__", TOKEN)


def screening_clip(path):
    return _screening_clip_with_opening(path)[0]


sys.path.insert(0, str(SCRIPT.parent))
from version import VERSION, MAX_WEB_MIB
MAX = MAX_WEB_MIB * 1024 * 1024
class Room(BaseHTTPRequestHandler):
    timeout = 240
    def log_message(self, *args):
        pass

    def _read_body(self, size):
        chunk = self.rfile.read(size)
        self._body_rem = max(0, getattr(self, "_body_rem", 0) - len(chunk))
        return chunk

    def _drain_small_body(self, limit=512 * 1024):
        rem = getattr(self, "_body_rem", 0)
        if 0 < rem <= limit:
            old_t = None
            try:
                old_t = self.connection.gettimeout()
                self.connection.settimeout(2.0)
                while rem > 0:
                    chunk = self.rfile.read(min(rem, 65536))
                    if not chunk:
                        break
                    rem -= len(chunk)
            except OSError:
                pass
            finally:
                try:
                    self.connection.settimeout(old_t)
                except OSError:
                    pass
        self._body_rem = 0

    def send(self, data, typ="application/json", code=200, extra_headers=None):
        if code in (400, 403) and getattr(self, "command", "") == "POST":
            self._drain_small_body()
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", typ)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
            "connect-src 'self'; media-src 'self' blob:; img-src 'self' data: blob:; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        if extra_headers:
            for hk, hv in extra_headers.items():
                self.send_header(str(hk), str(hv))
        self.send_header("Content-Length", str(len(data)))
        if code >= 400:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(data)

    def send_media(self, data: bytes, typ: str = "video/mp4"):
        total = len(data)
        rng = (self.headers.get("Range") or "").strip()
        start, end, code = 0, total - 1, 200
        if rng.startswith("bytes=") and total > 0:
            spec = rng[6:].split(",", 1)[0].strip()
            if "-" in spec:
                s_part, e_part = spec.split("-", 1)
                if s_part == "" and e_part.isdigit():
                    start = max(0, total - int(e_part))
                    end = total - 1
                elif s_part.isdigit() and (e_part == "" or e_part.isdigit()):
                    start = int(s_part)
                    end = int(e_part) if e_part.isdigit() else total - 1
                else:
                    start = total
                if start >= total or start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{total}")
                    self.send_header("Accept-Ranges", "bytes")
                    self.end_headers()
                    return
                end = min(end, total - 1)
                code = 206
        chunk = data[start : end + 1] if total else b""
        self.send_response(code)
        self.send_header("Content-Type", typ)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", str(len(chunk)))
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
        self.end_headers()
        self.wfile.write(chunk)

    def _is_authed(self, *, require_origin: bool) -> bool:
        if not self.client_address or self.client_address[0] != "127.0.0.1":
            return False
        if self.headers.get("Host") != self.server.host:
            return False
        if require_origin and self.headers.get("Origin") != "http://" + self.server.host:
            return False
        tok = self.headers.get("X-Room") or ""
        return bool(tok) and secrets.compare_digest(tok, TOKEN)

    def do_GET(self):
        if self.headers.get("Host") != self.server.host:
            return self.send({}, code=403)
        route = urlsplit(self.path)
        if route.path in ("/", "/personal"):
            return self.send(_room_page().encode(), "text/html; charset=utf-8")
        if route.path == "/personal-guide":
            return self.send((HERE / "personal" / "README.md").read_bytes(), "text/plain; charset=utf-8")
        if route.path == "/favicon.ico":
            return self.send(b"", "image/x-icon", code=204)
        if route.path == "/examples/ridge.mp4":
            return self.send_media((HERE / "examples" / "ridge.mp4").read_bytes(), "video/mp4")
        if route.path in {"/demo.mp4", "/examples/rain.mp4"}:
            return self.send_media(DEMO.read_bytes(), "video/mp4")
        if route.path == "/anchors":
            if not self._is_authed(require_origin=False):
                return self.send({}, code=403)
            qs = parse_qs(route.query)
            series = (qs.get("series") or [""])[0].strip()
            try:
                return self.send(_read_anchors(getattr(self.server, "db_path", None), series))
            except ValueError as err:
                return self.send({"error": str(err)}, code=400)
        if route.path == "/evidence":
            if not self._is_authed(require_origin=False):
                return self.send({}, code=403)
            qs = parse_qs(route.query)
            try:
                series = _validate_series((qs.get("series") or [""])[0])
                dbp = _resolve_db_path(getattr(self.server, "db_path", None))
                if not dbp.is_file():
                    return self.send({"series": series, "experience": [], "friends": []})
                import sqlite3
                con = sqlite3.connect(dbp.as_uri() + "?mode=ro", uri=True)
                try:
                    existing = {
                        r[0]
                        for r in con.execute(
                            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('clip_records','moment_judgments','post_checks')"
                        ).fetchall()
                    }
                    if existing != {"clip_records", "moment_judgments", "post_checks"}:
                        return self.send({"series": series, "experience": [], "friends": []})
                    exp_rows = con.execute(
                        "SELECT id, clip_record_id, judgment_id, card, check_kind, verdict, claim_text, "
                        "falsification_text, note, actual_2s_pct, curve_2s_pct, window_label, created_at "
                        "FROM post_checks WHERE series=? ORDER BY created_at DESC, rowid DESC LIMIT 50",
                        (series,),
                    ).fetchall()
                    experience = [
                        {
                            "id": r[0], "clip_record_id": r[1], "judgment_id": r[2], "card": r[3],
                            "check_kind": r[4], "verdict": r[5], "claim_text": r[6],
                            "falsification_text": r[7], "note": r[8], "actual_2s_pct": r[9],
                            "curve_2s_pct": r[10], "window_label": r[11], "created_at": r[12],
                        }
                        for r in exp_rows
                    ]
                    fr_rows = con.execute(
                        "SELECT j.id, j.clip_record_id, c.clip_opening, j.cutoff_ms, j.action, "
                        "j.condition_json, j.recall_text, j.feeling_text, j.why_text, j.telemetry_json, j.created_at "
                        "FROM moment_judgments j LEFT JOIN clip_records c ON j.clip_record_id = c.id AND c.series = j.series "
                        "WHERE j.series=? AND j.viewer_kind='human_friend' ORDER BY j.created_at DESC, j.rowid DESC LIMIT 50",
                        (series,),
                    ).fetchall()
                    friends = [
                        {
                            "id": r[0], "clip_record_id": r[1], "clip_opening": r[2], "cutoff_ms": r[3],
                            "action": r[4], "condition": json.loads(r[5]) if r[5] else {},
                            "recall_text": r[6], "feeling_text": r[7], "why_text": r[8],
                            "telemetry": json.loads(r[9]) if r[9] else {}, "created_at": r[10],
                        }
                        for r in fr_rows
                    ]
                    return self.send({"series": series, "experience": experience, "friends": friends})
                finally:
                    con.close()
            except ValueError as err:
                return self.send({"error": str(err)}, code=400)
        self.send({}, code=404)

    def do_DELETE(self):
        if not self._is_authed(require_origin=True):
            return self.send({}, code=403)
        route = urlsplit(self.path)
        if route.path == "/evidence":
            qs = parse_qs(route.query)
            try:
                series = _validate_series((qs.get("series") or [""])[0])
                kind = (qs.get("kind") or "").strip().lower() if isinstance(qs.get("kind"), str) else (qs.get("kind") or [""])[0].strip().lower()
                item_id = (qs.get("id") or [""])[0].strip()
                dbp = _resolve_db_path(getattr(self.server, "db_path", None))
                if not dbp.is_file():
                    return self.send({"series": series, "experience": [], "friends": []})
                import evidence as ev_mod
                _, lock = _key_store(self.server)
                with lock:
                    con = _open_evidence_db(dbp)
                    try:
                        ev_mod.ensure_evidence_tables(con)
                        if kind == "friends":
                            con.execute("DELETE FROM moment_judgments WHERE series=? AND viewer_kind='human_friend'", (series,))
                        elif kind == "experience" and item_id:
                            con.execute("DELETE FROM post_checks WHERE series=? AND id=?", (series, item_id))
                        elif kind == "all":
                            con.execute("DELETE FROM post_checks WHERE series=?", (series,))
                            con.execute("DELETE FROM moment_judgments WHERE series=?", (series,))
                            con.execute("DELETE FROM clip_records WHERE series=?", (series,))
                        else:
                            raise ValueError("kind 须为 friends、experience（含 id）或 all。")
                        con.commit()
                        return self.send({
                            "series": series,
                            "experience": ev_mod.list_experience_library(con, series),
                            "friends": ev_mod.list_friend_judgments(con, series),
                        })
                    finally:
                        con.close()
            except ValueError as err:
                return self.send({"error": str(err)}, code=400)
        if route.path != "/anchors":
            return self.send({}, code=404)
        qs = parse_qs(route.query)
        series = (qs.get("series") or [""])[0].strip()
        slot = (qs.get("slot") or ["all"])[0].strip().lower()
        db_path = getattr(self.server, "db_path", None)
        try:
            mp = _anchor_meta_path(db_path, series)
            if slot not in ("low", "high", "all"):
                raise ValueError("slot 须为 low、high 或 all。")
            _, lock = _key_store(self.server)
            with lock:
                if mp.is_file():
                    meta = json.loads(mp.read_text(encoding="utf8"))
                    if slot == "all":
                        meta["low"] = None
                        meta["high"] = None
                    else:
                        meta[slot] = None
                    _write_anchor_meta(mp, meta)
                return self.send(_read_anchors(db_path, series))
        except ValueError as err:
            return self.send({"error": str(err)}, code=400)

    def do_POST(self):
        try:
            self._body_rem = max(0, int(self.headers.get("Content-Length", "0")))
        except ValueError:
            self._body_rem = 0
        if not self._is_authed(require_origin=True):
            return self.send({}, code=403)
        route = urlsplit(self.path)
        args = parse_qs(self.headers.get("X-Fields", ""))

        def q(k):
            return args.get(k, [""])[0]

        db_path = getattr(self.server, "db_path", None)
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if n < 0 or n > MAX:
                return self.send({"error": "界面限制 256 MiB。大文件请用 CLI。"}, code=413)
            if route.path.startswith("/personal/"):
                from personal.web import handle as handle_personal
                return handle_personal(self, route.path, n, q)
            if route.path == "/providers":
                from semantic import provider_info
                info = provider_info()
                store, lock = _key_store(self.server)
                with lock:
                    for p in store:
                        if p in info:
                            info[p]["ready"] = True
                return self.send(info)
            if route.path == "/health":
                if not self._is_authed(require_origin=True):
                    return self.send({}, code=403)
                store, lock = _key_store(self.server)
                with lock:
                    sp = sorted(store.keys())
                from semantic import PUBLIC_DEFAULT_CONFIG
                return self.send({"ok": True, "version": VERSION, "session_providers": sp, "defaults": PUBLIC_DEFAULT_CONFIG})
            if route.path == "/session-key":
                if not self._is_authed(require_origin=True):
                    return self.send({}, code=403)
                ct = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if ct != "application/json" or n <= 0 or n > 2048:
                    return self.send({"error": "请以 JSON 格式提交密钥配置。"}, code=400)
                body = json.loads(self._read_body(n).decode("utf8"))
                if not isinstance(body, dict):
                    raise ValueError("请求体格式无效。")
                from semantic import VALID_PROVIDERS, key_names, provider_info
                prov = str(body.get("provider") or "").strip().lower()
                if prov not in VALID_PROVIDERS:
                    raise ValueError("不支持的模型提供方。")
                store, lock = _key_store(self.server)
                if body.get("clear") is True:
                    with lock:
                        store.pop(prov, None)
                        sp = sorted(store.keys())
                    base_ready = bool(provider_info().get(prov, {}).get("ready"))
                    return self.send({"ok": True, "provider": prov, "ready": base_ready, "session_providers": sp})
                raw_key = body.get("key")
                if (
                    not isinstance(raw_key, str)
                    or not (1 <= len(raw_key) <= 512)
                    or not raw_key.isascii()
                    or not raw_key.isprintable()
                    or any(c.isspace() for c in raw_key)
                ):
                    return self.send({"error": "密钥格式无效（仅允许可见 ASCII 字符，不可含空格或换行）。"}, code=400)
                _ = key_names(prov)  # validate active key slot
                with lock:
                    store[prov] = raw_key
                    sp = sorted(store.keys())
                del raw_key
                return self.send({"ok": True, "provider": prov, "ready": True, "session_providers": sp})
            if route.path == "/cold-start":
                if not self._is_authed(require_origin=True):
                    return self.send({}, code=403)
                ct = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if ct != "application/json" or n <= 0 or n > 4096:
                    return self.send({"error": "请以 JSON 格式提交旧片参考基线。"}, code=400)
                body = json.loads(self._read_body(n).decode("utf8"))
                if not isinstance(body, dict):
                    raise ValueError("请求体格式无效。")
                series = str(body.get("series") or "").strip()
                mp = _anchor_meta_path(db_path, series)
                raw_rates = body.get("rates")
                if not isinstance(raw_rates, list) or len(raw_rates) > 20:
                    raise ValueError("旧片参考基线须为 0–20 个 0 到 100 的百分数。")
                clean_rates: list[float] = []
                for x in raw_rates:
                    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(float(x)) or not (0.0 <= float(x) <= 100.0):
                        raise ValueError("每条旧片跳出率须为 0 到 100 之间的数字。")
                    clean_rates.append(round(float(x), 2))
                _, lock = _key_store(self.server)
                with lock:
                    meta = json.loads(mp.read_text(encoding="utf8")) if mp.is_file() else {"low": None, "high": None}
                    meta["cold_start_rates"] = clean_rates
                    _write_anchor_meta(mp, meta)
                    return self.send(_read_anchors(db_path, series))
            if route.path == "/anchors":
                if not self._is_authed(require_origin=True):
                    return self.send({}, code=403)
                series = q("series").strip()
                slot = q("slot").strip().lower()
                ext = q("ext").lower().lstrip(".")
                if slot not in ("low", "high"):
                    raise ValueError("请指定标尺槽位：low（稳留）或 high（预警）。")
                if ext not in ("mp4", "mov", "mkv", "webm") or not n:
                    raise ValueError("请选择本地 MP4、MOV、MKV 或 WebM 视频（最大 256 MiB）。")
                try:
                    actual_pct = float(q("actual_2s_pct"))
                except ValueError:
                    raise ValueError("请填写 0 到 100 的 2 秒跳出率数字。") from None
                if not (math.isfinite(actual_pct) and 0.0 <= actual_pct <= 100.0):
                    raise ValueError("2 秒跳出率须在 0 到 100 之间。")
                mp = _anchor_meta_path(db_path, series)
                from semantic import extract_anchor_frames
                with tempfile.TemporaryDirectory() as t:
                    ap = Path(t) / ("anchor." + ext)
                    rem = n
                    with ap.open("xb") as f:
                        while rem:
                            chunk = self._read_body(min(rem, 1024 * 1024))
                            if not chunk:
                                raise ValueError("未收到完整标尺视频。")
                            f.write(chunk)
                            rem -= len(chunk)
                    extracted = extract_anchor_frames(ap)
                _, lock = _key_store(self.server)
                with lock:
                    meta = json.loads(mp.read_text(encoding="utf8")) if mp.is_file() else {"low": None, "high": None}
                    other_slot = "high" if slot == "low" else "low"
                    other_item = meta.get(other_slot)
                    if isinstance(other_item, dict) and other_item.get("actual_2s_pct") is not None:
                        ov = float(other_item["actual_2s_pct"])
                        if (slot == "low" and actual_pct >= ov) or (slot == "high" and actual_pct <= ov):
                            raise ValueError("稳留标杆（低跳出）的跳出率必须严格低于预警样本（高跳出）。")
                    meta[slot] = {
                        "actual_2s_pct": round(actual_pct, 2),
                        "opening_sha256": extracted["opening_sha256"],
                        "timestamps_s": extracted["timestamps_s"],
                        "frames_b64": extracted["frames_b64"],
                        "saved_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                    }
                    _write_anchor_meta(mp, meta)
                    return self.send(_read_anchors(db_path, series))
            if route.path == "/evidence":
                ct = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if ct != "application/json" or n <= 0 or n > 32768:
                    return self.send({"error": "请以 JSON 格式提交证据记录（上限 32 KiB）。"}, code=400)
                body = json.loads(self._read_body(n).decode("utf8"))
                if not isinstance(body, dict):
                    raise ValueError("请求体格式无效。")
                series = _validate_series(str(body.get("series") or q("series") or ""))
                kind = str(body.get("kind") or "").strip().lower()
                if kind not in ("friend_session", "post_check", "clip_record"):
                    raise ValueError("kind 须为 friend_session、post_check 或 clip_record。")
                import evidence as ev_mod
                _, lock = _key_store(self.server)
                with lock:
                    con = _open_evidence_db(db_path)
                    try:
                        raw_clip_op = str(body.get("clip_opening") or "").strip()[:80]
                        clip_op = raw_clip_op or "local_clip"
                        if kind == "clip_record":
                            rec = ev_mod.save_clip_record(
                                con,
                                series=series,
                                clip_opening=clip_op,
                                input_end_ms=int(body.get("input_end_ms", 2000)),
                                frames_ms=body.get("frames_ms") or [],
                                has_audio=bool(body.get("has_audio", True)),
                                events=body.get("events") or [],
                                creator_expectation_ms=body.get("creator_expectation_ms"),
                                creator_expectation_text=body.get("creator_expectation_text"),
                                verification_source="local_detector",
                                from_model=False,
                            )
                            return self.send({"ok": True, "record": rec})
                        if kind == "friend_session":
                            cr_id = str(body.get("clip_record_id") or "").strip()
                            if not cr_id:
                                if not raw_clip_op or raw_clip_op in ("local", "local_clip"):
                                    raise ValueError("缺少有效的 clip_record_id 或 clip_opening。")
                                cr = ev_mod.save_clip_record(
                                    con, series=series, clip_opening=raw_clip_op,
                                    has_audio=not bool(body.get("silent", True)),
                                    verification_source="local_detector",
                                )
                                cr_id = cr["id"]
                            elif raw_clip_op and raw_clip_op not in ("local", "local_clip"):
                                has_cr = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='clip_records'").fetchone()
                                cur_fr = con.execute("SELECT clip_opening FROM clip_records WHERE series=? AND id=?", (series, cr_id)).fetchone() if has_cr else None
                                if not cur_fr or cur_fr[0] != raw_clip_op:
                                    raise ValueError("开头与所选片段不一致，请重新选择")
                            mj = ev_mod.save_moment_judgment(
                                con,
                                clip_record_id=cr_id,
                                series=series,
                                viewer_kind="human_friend",
                                condition={
                                    "silent": bool(body.get("silent", True)),
                                    "fresh_self_report": body.get("fresh_self_report"),
                                },
                                cutoff_ms=int(body.get("cutoff_ms", 2000)),
                                action=str(body.get("action") or "unknown"),
                                physical_truncation=True,
                                recall_text=body.get("recall_text"),
                                feeling_text=body.get("feeling_text"),
                                why_text=body.get("why_text"),
                                telemetry=body.get("telemetry") if isinstance(body.get("telemetry"), dict) else {},
                            )
                            return self.send({
                                "ok": True,
                                "judgment": mj,
                                "friends": ev_mod.list_friend_judgments(con, series),
                            })
                        cr_id = str(body.get("clip_record_id") or "").strip()[:80]
                        if not cr_id:
                            if not raw_clip_op or raw_clip_op in ("local", "local_clip"):
                                raise ValueError("缺少有效的 clip_record_id 或 clip_opening。")
                            ev_mod.ensure_evidence_tables(con)
                            ex_row = con.execute(
                                "SELECT id FROM clip_records WHERE series=? AND clip_opening=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                                (series, raw_clip_op),
                            ).fetchone()
                            if ex_row:
                                cr_id = str(ex_row[0])
                            else:
                                cr = ev_mod.save_clip_record(
                                    con, series=series, clip_opening=raw_clip_op,
                                    verification_source="local_detector",
                                )
                                cr_id = cr["id"]
                        elif raw_clip_op and raw_clip_op not in ("local", "local_clip"):
                            has_cr = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='clip_records'").fetchone()
                            cur_pc = con.execute("SELECT clip_opening FROM clip_records WHERE series=? AND id=?", (series, cr_id)).fetchone() if has_cr else None
                            if not cur_pc or cur_pc[0] != raw_clip_op:
                                raise ValueError("开头与所选片段不一致，请重新选择")
                        pc = ev_mod.save_post_check(
                            con,
                            clip_record_id=cr_id,
                            judgment_id=body.get("judgment_id"),
                            series=series,
                            card=body.get("card"),
                            check_kind=str(body.get("check_kind") or "suggestion_verdict"),
                            verdict=str(body.get("verdict") or "unknown"),
                            claim_text=body.get("claim_text"),
                            falsification_text=body.get("falsification_text"),
                            note=body.get("note"),
                            actual_2s_pct=body.get("actual_2s_pct"),
                            curve_2s_pct=body.get("curve_2s_pct"),
                            window_label=body.get("window_label"),
                        )
                        return self.send({
                            "ok": True,
                            "check": pc,
                            "experience": ev_mod.list_experience_library(con, series),
                        })
                    finally:
                        con.close()
            if route.path == "/curve-analyze":
                from curve import MAX_TABLE_BYTES, analyze_curve_bytes
                ext = q("ext").lower().lstrip(".")
                if ext not in ("xlsx", "csv") or not n or n > MAX_TABLE_BYTES:
                    raise ValueError("请选择抖音导出的 .xlsx 或 .csv 留存曲线表（最大 10 MiB）。")
                raw_tbl = self._read_body(n)
                return self.send(analyze_curve_bytes(raw_tbl, ext))
            if route.path == "/rank-4":
                if n > 256 * 1024:
                    return self.send({"error": "候选排序 JSON 超过 256 KiB 上限。"}, code=413)
                raw_body = self._read_body(n)
                try:
                    data = json.loads(raw_body.decode("utf8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    raise ValueError("候选列表须为合法 UTF-8 JSON。")
                margin_pp = 0.5
                if isinstance(data, dict):
                    items = data.get("candidates") if "candidates" in data else data.get("items")
                    if "margin_pp" in data:
                        margin_pp = data["margin_pp"]
                else:
                    items = data
                if not isinstance(items, list):
                    raise ValueError("JSON 须为候选数组或含 candidates 数组的对象。")
                import rank4 as r4_mod
                return self.send(r4_mod.rank_candidates(items, margin_pp=margin_pp))
            if route.path == "/compare-cuts":
                from curve import compare_cuts
                ext_a = q("ext_a").lower().lstrip(".")
                ext_b = q("ext_b").lower().lstrip(".")
                if ext_a not in ("mp4", "mov", "mkv", "webm") or ext_b not in ("mp4", "mov", "mkv", "webm") or n < 8:
                    raise ValueError("请同时选择两版 MP4、MOV、MKV 或 WebM 视频进行对比。")
                hdr = self._read_body(4)
                if len(hdr) < 4:
                    raise ValueError("未收到完整对比文件。")
                len_a = int.from_bytes(hdr, "big")
                len_b = n - 4 - len_a
                if len_a <= 0 or len_b <= 0:
                    raise ValueError("两版对比文件长度无效。")
                with tempfile.TemporaryDirectory() as t:
                    pa = Path(t) / ("cut_a." + ext_a)
                    pb = Path(t) / ("cut_b." + ext_b)
                    for out_p, need in ((pa, len_a), (pb, len_b)):
                        rem = need
                        with out_p.open("xb") as f:
                            while rem:
                                chunk = self._read_body(min(rem, 1024 * 1024))
                                if not chunk:
                                    raise ValueError("未收到完整对比文件。")
                                f.write(chunk)
                                rem -= len(chunk)
                    if q("ai_abba") == "yes":
                        if q("allow_external_api") != "yes":
                            raise ValueError("AB/BA 赛马须显式确认允许外发两段前 2 秒切片至 Google Gemini。")
                        margin_s = q("margin") or "0.10"
                        env_extra = None
                        from semantic import key_names
                        store, lock = _key_store(self.server)
                        with lock:
                            if "gemini" in store:
                                env_extra = {key_names("gemini")[0]: store["gemini"]}
                        return self.send(cli(["compare-ab", str(pa), str(pb), "--allow-external-api", "--margin", margin_s], db_path=db_path, env_extra=env_extra))
                    return self.send(compare_cuts(pa, pb))
            if route.path == "/demo":
                cmd = ["--series", "sample", "predict", str(DEMO), "--preview"]
                if q("human_guess"):
                    cmd.extend(["--human-guess", q("human_guess")])
                return self.send(cli(cmd, db_path=db_path))

            series = q("series")
            if not series or series == "sample":
                raise ValueError("请填一个本机系列代号")
            prefix = ["--series", series]

            if route.path == "/status":
                return self.send(cli(prefix + ["status"], db_path=db_path))

            if route.path == "/lock":
                ticket = q("ticket")
                cmd = ["lock-preview", ticket]
                if q("supersede"):
                    cmd.extend(["--supersede", q("supersede")])
                if q("drop_semantic") == "yes":
                    cmd.append("--drop-semantic")
                if q("strip_semantic_text") == "yes":
                    cmd.append("--strip-semantic-text")
                return self.send(cli(prefix + cmd, db_path=db_path))

            if route.path == "/reweight":
                ticket = q("ticket")
                preset = q("audience_preset")
                if not preset:
                    raise ValueError("请指定要切换的受众情景")
                return self.send(cli(prefix + ["reweight-preview", ticket, "--audience-preset", preset], db_path=db_path))

            if route.path == "/revoke":
                card = q("card")
                reason = q("reason") or "unpublished"
                return self.send(cli(prefix + ["revoke", card, "--reason", reason], db_path=db_path))

            if route.path == "/share":
                card = q("card")
                return self.send(cli(prefix + ["share-card", card], db_path=db_path))

            if route.path == "/note-get":
                card = q("card")
                return self.send(cli(prefix + ["note-get", card], db_path=db_path))

            if route.path == "/note-set":
                # P1-5: Pass private note text strictly via stdin, NEVER via CLI argv
                if n > 8192:
                    raise ValueError("私有假设内容过长")
                raw = self._read_body(n) if n else b"{}"
                body = json.loads(raw.decode("utf8"))
                card = str(body.get("card", ""))
                text = body.get("text", "")
                if not isinstance(text, str):
                    raise ValueError("私有假设须为文本")
                return self.send(
                    cli(prefix + ["note-set", card, "--text-stdin"], db_path=db_path, stdin_bytes=text.encode("utf8"))
                )

            if route.path not in ("/predict", "/settle", "/clip") or q("ext") not in ("mp4", "mov", "mkv", "webm") or not n:
                raise ValueError("请选择本地 MP4、MOV、MKV 或 WebM")

            with tempfile.TemporaryDirectory() as t:
                path = Path(t) / ("local." + q("ext"))
                with path.open("xb") as f:
                    rem = n
                    while rem:
                        data = self._read_body(min(rem, 1024 * 1024))
                        if not data:
                            raise ValueError("未收到完整文件")
                        f.write(data)
                        rem -= len(data)
                if route.path == "/clip":
                    flags = {}
                    clip_bytes, opening_hex = _screening_clip_with_opening(path, ui_flags=flags)
                    headers = {"X-Opening": opening_hex}
                    if q("suggest") == "1":
                        hint = "silent" if flags.get("silent_start") else _track_sound_hint(clip_bytes)
                        if hint:
                            headers["X-Track-Cue"] = hint
                    return self.send(clip_bytes, "video/mp4", extra_headers=headers)
                if route.path == "/predict":
                    if q("use_dual_anchors") == "yes":
                        raise ValueError("v0.8.6 已暂停联网双标尺外发与混分（请仅在本地「复盘进化」做 3 帧人眼并排对照；本次 0 次调用、未计费）。")
                    # P0-A1: Web /predict always creates a frozen one-time preview ticket (lock happens via /lock)
                    cmd = ["predict", str(path), "--preview", "--persist-preview"]
                    env_extra = None
                    if q("human_guess"):
                        cmd.extend(["--human-guess", q("human_guess")])
                    if q("semantic") == "yes":
                        from semantic import PUBLIC_DEFAULT_CONFIG, key_names, provider_endpoint
                        provider = q("semantic_provider")
                        if not provider or q("allow_external_api") != "yes":
                            raise ValueError("请指定服务并单独同意本次外发。")
                        dest = provider_endpoint(provider, q("semantic_base_url"))
                        if dest and q("semantic_base_url") != dest:
                            raise ValueError("请重新核验外发地址。")
                        cmd.append("--semantic")
                        cmd.append("--allow-external-api")
                        cmd.extend(["--semantic-provider", provider])
                        if q("semantic_model"):
                            cmd.extend(["--semantic-model", q("semantic_model")])
                        if q("semantic_base_url"):
                            cmd.extend(["--semantic-base-url", q("semantic_base_url")])
                        if q("audience_preset"):
                            cmd.extend(["--audience-preset", q("audience_preset")])
                        proto_q = q("protocol") or str(PUBLIC_DEFAULT_CONFIG["protocol"])
                        cmd.extend(["--protocol", proto_q])
                        ssm_q = q("seat_scale_mode") or ("natural_freq" if proto_q == "two_window" else str(PUBLIC_DEFAULT_CONFIG["seat_scale_mode"]))
                        cmd.extend(["--seat-scale-mode", ssm_q])
                        cmd.extend(["--scalar-mode", str(PUBLIC_DEFAULT_CONFIG["scalar_mode"])])
                        if q("reasoning_effort"):
                            cmd.extend(["--reasoning-effort", q("reasoning_effort")])
                        if q("thinking_level"):
                            cmd.extend(["--thinking-level", q("thinking_level")])
                        use_dec_web = q("use_decision_scorer") == "yes"
                        req_model_web = (q("semantic_model") or "").strip().lower().removeprefix("models/")
                        if use_dec_web:
                            cmd.append("--decision-scorer")
                        if q("use_dual_anchors") == "yes":
                            raise ValueError("v0.8.6 已暂停联网双标尺外发与混分（请仅在本地「复盘进化」做 3 帧人眼并排对照；本次 0 次调用、未计费）。")
                        store, lock = _key_store(self.server)
                        with lock:
                            if provider in store:
                                env_extra = {key_names(provider)[0]: store[provider]}
                    if env_extra:
                        return self.send(cli(prefix + cmd, db_path=db_path, env_extra=env_extra))
                else:
                    if q("confirmed") != "yes":
                        raise ValueError("请确认同版同帖与数据来源")
                    cmd = ["settle", q("card"), str(path), "--confirm-native-organic"]
                    for k in ("post", "jump", "published", "captured"):
                        cmd.extend(["--" + k, q(k)])
                return self.send(cli(prefix + cmd, db_path=db_path))
        except (KeyError, TypeError, AttributeError, json.JSONDecodeError):
            self.send({"error": "输入格式有误，请检查后重试"}, code=400)
        except ValueError as err:
            self.send({"error": str(err)}, code=400)
        except subprocess.TimeoutExpired:
            self.send({"error": "请求超时（外部模型侧可能已计费），系统不会自动重试，请确认后手动重发；本机预估不受影响。"}, code=408)
        except (OSError, subprocess.SubprocessError):
            self.send({"error": "读取超时或本机文件不可用"}, code=400)


def _save_runtime_hints() -> None:
    """Persist verified Python executable & ffmpeg directory so 启动新版.cmd / 停止服务.cmd work even with embedded Python."""
    try:
        (HERE / ".shine-python-path.txt").write_text(str(Path(sys.executable).resolve()), encoding="utf-8")
        ff = shutil.which("ffmpeg")
        if ff:
            (HERE / ".shine-ffmpeg-dir.txt").write_text(str(Path(ff).resolve().parent), encoding="utf-8")
    except OSError:
        pass


def _probe_shine_port(port: int, timeout: float = 0.8) -> str:
    """Return 'shine' if Shine is already serving on port, 'other' if occupied by another app, or 'free'.
    Always bypasses HTTP_PROXY / system proxies so local Clash/v2rayN users never misclassify loopback."""
    import urllib.request
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/", timeout=timeout) as resp:
            if resp.status == 200:
                head = resp.read(8192).decode("utf-8", errors="ignore")
                if "Shine" in head or "个人赛道" in head or "哪条开头更留人" in head:
                    return "shine"
            return "other"
    except Exception:
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.3)
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return "other"
        return "free"


def _pid_file_path(db_path: Path | None) -> Path:
    base = db_path.resolve().parent if db_path is not None else HERE
    return base / "shine-room.pid"


def _is_shine_room_pid(pid: int) -> bool:
    """Verify the target PID is actually a running Python process executing room.py (prevents killing unrelated apps on PID reuse)."""
    if pid <= 0:
        return False
    try:
        if os.name == "nt":
            ps_cmd = (
                f"$p = Get-CimInstance Win32_Process -Filter \"ProcessId={pid}\" -ErrorAction SilentlyContinue; "
                "if ($p -and ($p.Name -match 'python') -and ($p.CommandLine -match 'room\\.py')) { exit 0 } else { exit 1 }"
            )
            r = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                capture_output=True,
                timeout=20,
            )
            return r.returncode == 0
        proc_cmd = Path(f"/proc/{pid}/cmdline")
        if proc_cmd.is_file():
            raw = proc_cmd.read_bytes().decode("utf-8", "replace")
            return "python" in raw.lower() and "room.py" in raw
        r = subprocess.run(["ps", "-p", str(pid), "-o", "args="], capture_output=True, text=True, timeout=5)
        out = (r.stdout or "").lower()
        return r.returncode == 0 and "python" in out and "room.py" in out
    except Exception:
        return False


def _stop_detached_server(db_path: Path | None) -> int:
    pf = _pid_file_path(db_path)
    if not pf.is_file():
        print("未找到运行中的后台服务记录（shine-room.pid 不存在）。")
        return 0
    try:
        meta = json.loads(pf.read_text(encoding="utf-8"))
        pid = int(meta.get("pid") or 0)
    except Exception:
        pid = 0
    if pid > 0:
        if not _is_shine_room_pid(pid):
            print(f"后台 Shine 服务未在运行（PID={pid} 已退出或已被其他程序复用，已清理过期记录，未影响其他软件）。")
        else:
            if os.name == "nt":
                res = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True)
                if res.returncode == 0:
                    print(f"已停止后台本机服务（PID={pid}）。")
                else:
                    print(f"停止后台服务失败（PID={pid}）：{(res.stderr or res.stdout).strip()}", file=sys.stderr)
                    return 1
            else:
                import signal
                try:
                    os.kill(pid, signal.SIGTERM)
                    print(f"已停止后台本机服务（PID={pid}）。")
                except ProcessLookupError:
                    print(f"后台本机服务（PID={pid}）已退出，已清理记录。")
    try:
        pf.unlink(missing_ok=True)
    except OSError:
        pass
    return 0


def _spawn_detached_server(args: argparse.Namespace) -> int:
    """Spawn a truly detached OS background process so desktop AI assistants (Doubao/WorkBuddy/Claude) do not kill room.py when their turn ends."""
    import socket
    import time

    _save_runtime_hints()
    port = int(args.port or 0)
    if port == 0:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = int(s.getsockname()[1])
    else:
        existing = _probe_shine_port(port)
        if existing == "shine":
            url = f"http://127.0.0.1:{port}" + ("/personal" if args.personal else "")
            print(f"{url} (already running; reused existing local Shine server)", flush=True)
            if args.open:
                webbrowser.open(url)
            return 0
        if existing == "other":
            print(f"端口 127.0.0.1:{port} 已被其他程序占用，请更换 --port 端口。", file=sys.stderr)
            return 1

    cmd = [sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve()), "--port", str(port)]
    if args.db is not None:
        cmd += ["--db", str(args.db.resolve())]
    if args.personal:
        cmd.append("--personal")

    pf = _pid_file_path(args.db)
    log_path = pf.with_name("shine-room.log")
    pf.parent.mkdir(parents=True, exist_ok=True)
    log_fh = open(log_path, "ab")
    base_kw: dict = {
        "cwd": str(HERE),
        "stdin": subprocess.DEVNULL,
        "stdout": log_fh,
        "stderr": log_fh,
        "close_fds": True,
    }
    proc = None
    if os.name == "nt":
        # Use process group + no-window + breakaway so desktop AI assistant Job Objects do not kill room.py on turn exit
        c_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        c_nowin = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        c_break = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
        try:
            proc = subprocess.Popen(cmd, creationflags=(c_group | c_nowin | c_break), **base_kw)
        except OSError:
            proc = subprocess.Popen(cmd, creationflags=(c_group | c_nowin), **base_kw)
    else:
        proc = subprocess.Popen(cmd, start_new_session=True, **base_kw)
    log_fh.close()

    url = f"http://127.0.0.1:{port}" + ("/personal" if args.personal else "")
    ready = False
    deadline = time.time() + 10.0
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        if _probe_shine_port(port, timeout=1.0) == "shine" and proc.poll() is None:
            ready = True
            break
        time.sleep(0.25)

    if not ready or proc.poll() is not None:
        child_alive = proc.poll() is None
        child_code = proc.returncode
        if child_alive:
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=5)
                else:
                    proc.terminate()
                    proc.wait(timeout=3)
            except Exception:
                pass
        print(f"后台服务启动未就绪，请查看日志：{log_path}", file=sys.stderr)
        try:
            log_text = log_path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            log_text = ""
        if log_text:
            print(log_text[-4000:], file=sys.stderr)
        elif child_alive:
            print("子进程仍在运行，但尚未开始监听。", file=sys.stderr)
        else:
            print(f"子进程已退出，exit={child_code}", file=sys.stderr)
        return 1

    pf.write_text(json.dumps({"pid": proc.pid, "port": port, "url": url}, ensure_ascii=False), encoding="utf-8")
    print(f"{url} (detached PID={proc.pid}; double-click 停止服务.cmd or run --stop to stop)", flush=True)
    if args.open:
        webbrowser.open(url)
    return 0


def main():
    parser = argparse.ArgumentParser(description=f"AI 观众放映厅 · 本地服务 v{VERSION}")
    parser.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    parser.add_argument("--port", type=int, default=0, help="监听端口（默认自动分配）")
    parser.add_argument("--db", type=Path, default=None, help="可选：自定义本机 SQLite 路径")
    parser.add_argument("--detach", action="store_true", help="脱离当前终端独立常驻后台运行（推荐豆包/桌面 AI 助手使用，防止对话结束后服务被回收）")
    parser.add_argument("--stop", action="store_true", help="停止通过 --detach 启动的后台本机服务")
    parser.add_argument("--setup", action="store_true", help="临时接入豆包或 DeepSeek，关闭服务后失效")
    parser.add_argument("--personal", action="store_true", help="直接进入个人赛道校准台（独立本地库）")
    parser.add_argument("--personal-key", action="store_true", help="在终端隐藏输入临时 Gemini Key（仅存本机进程内存）")
    args = parser.parse_args()
    if args.stop:
        raise SystemExit(_stop_detached_server(args.db))
    if args.detach:
        if args.setup or args.personal_key:
            parser.error("--detach 后台模式不可与交互参数 --setup / --personal-key 同时使用，请在打开的本机网页「设置」中临时填入密钥。")
        check_runtime_or_guide()
        raise SystemExit(_spawn_detached_server(args))
    personal_key = None
    if args.personal_key:
        import warnings
        if not sys.stdin.isatty():
            parser.error("请在本机交互终端使用 --personal-key。")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            value = getpass.getpass("仅本次服务进程内存使用 Gemini Key（直接回车跳过，仅用离线模式） > ").strip()
        if value:
            if not value.isascii() or not value.isprintable() or any(c.isspace() for c in value):
                parser.error("Key 格式异常（仅允许可见 ASCII，不可含空格或换行）。")
            personal_key = value
        del value
    check_runtime_or_guide()
    _save_runtime_hints()
    if args.setup:
        if not sys.stdin.isatty():
            parser.error("请在本机交互终端配置。")
        import warnings
        print("可选 AI 观众席：不配置也能离线速估。也可稍后直接在弹出的本机网页里临时填入（仅存本机服务进程内存，点「清除」或停止服务窗口后清空）。")
        choice = input("1 豆包方舟   2 DeepSeek   直接回车只用本机  > ").strip()
        if choice in ("1", "2"):
            name = "ARK_API_KEY" if choice == "1" else "DEEPSEEK_API_KEY"
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                key = getpass.getpass(f"粘贴 {name} 后回车（输入时不可见，留空跳过） > ").strip()
            if key:
                if not key.isascii() or not key.isprintable() or " " in key:
                    parser.error("未识别密钥格式，输入未保存。")
                os.environ[name] = key
                del key
    try:
        server = HTTPServer(("127.0.0.1", args.port), Room)
    except OSError as err:
        if args.port and _probe_shine_port(args.port) == "shine":
            url = f"http://127.0.0.1:{args.port}" + ("/personal" if args.personal else "")
            print(f"本机 Shine 服务已在 {url} 运行，可直接打开使用。", flush=True)
            if args.open:
                webbrowser.open(url)
            raise SystemExit(0)
        print(
            f"【端口被占用】127.0.0.1:{args.port} 已被本机其他程序占用（{err}）。\n"
            f"  请关闭占用端口的程序，或改用其他端口启动：python -B -X utf8 room.py --port {args.port + 1 if args.port else 8801} --open",
            file=sys.stderr,
        )
        raise SystemExit(1)
    with server:
        server.host = "127.0.0.1:" + str(server.server_port)
        server.db_path = args.db
        if personal_key:
            store, lock = _key_store(server)
            with lock:
                store["gemini"] = personal_key
            del personal_key
        url = "http://" + server.host + ("/personal" if args.personal else "")
        print(url, flush=True)
        if args.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("本机服务已关闭。")


if __name__ == "__main__":
    main()
