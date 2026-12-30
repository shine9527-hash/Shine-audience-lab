import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestV203DetachedLauncher(unittest.TestCase):
    """Regression suite for v2.0.3: Doubao / desktop AI assistant detached persistence, embedded Python -I, PID-reuse safety, and real Windows cmd.exe launchers."""

    def test_01_detach_survives_parent_exit_is_idempotent_and_stop_cleans_up(self):
        port = _free_port()
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "v203_test.sqlite"
            pid_file = Path(td) / "shine-room.pid"
            try:
                proc = subprocess.run(
                    [
                        sys.executable, "-B", "-X", "utf8",
                        str(ROOT / "room.py"),
                        "--port", str(port),
                        "--db", str(db_path),
                        "--detach",
                    ],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=20,
                )
                self.assertEqual(proc.returncode, 0, msg=f"stderr={proc.stderr}\nstdout={proc.stdout}")
                self.assertIn(f"http://127.0.0.1:{port}", proc.stdout)
                self.assertTrue(pid_file.is_file(), "shine-room.pid should be written after --detach")

                # Parent process has already exited; detached child must keep serving HTTP 200
                time.sleep(0.4)
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    body = resp.read(2048).decode("utf-8", "replace")
                    self.assertIn("Shine", body)

                # Calling --detach a second time on the same port must idempotently reuse without error
                proc2 = subprocess.run(
                    [
                        sys.executable, "-B", "-X", "utf8",
                        str(ROOT / "room.py"),
                        "--port", str(port),
                        "--db", str(db_path),
                        "--detach",
                    ],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=15,
                )
                self.assertEqual(proc2.returncode, 0, msg=f"second --detach failed: {proc2.stderr}")
                self.assertIn("already running", proc2.stdout)

                # Runtime hint files should be persisted for 启动新版.cmd reuse
                self.assertTrue((ROOT / ".shine-python-path.txt").is_file())
            finally:
                stop_proc = subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(ROOT / "room.py"), "--db", str(db_path), "--stop"],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                )
                self.assertEqual(stop_proc.returncode, 0, msg=stop_proc.stderr)
                self.assertFalse(pid_file.exists(), "shine-room.pid should be removed after --stop")

            # After --stop, wait up to 6s for Windows detached child to finish releasing port and log handle
            refused = False
            deadline = time.time() + 6.0
            while time.time() < deadline:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1):
                        pass
                except Exception:
                    refused = True
                    break
                time.sleep(0.25)
            self.assertTrue(refused, f"Server on port {port} still accepted connections 6s after --stop")
            # Give Windows briefly released log file handle a moment before TemporaryDirectory cleanup
            log_file = Path(td) / "shine-room.log"
            if log_file.exists():
                for _ in range(12):
                    try:
                        log_file.unlink()
                        break
                    except PermissionError:
                        time.sleep(0.25)

    def test_02_isolated_mode_embedded_python_runs_room_and_opening_without_modulenotfound(self):
        """Simulate Windows Python Embeddable (python3xx._pth) via `-I` isolated mode (strips script dir from sys.path)."""
        r_room = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", str(ROOT / "room.py"), "--help"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
        self.assertEqual(r_room.returncode, 0, msg=r_room.stderr)
        self.assertIn("--detach", r_room.stdout)

        r_open = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", str(ROOT / "skills" / "opening-2s" / "scripts" / "opening.py"), "--help"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
        self.assertEqual(r_open.returncode, 0, msg=f"Embedded Python opening.py failed: {r_open.stderr}")

    def test_03_stop_verifies_pid_identity_and_never_kills_unrelated_process(self):
        """If shine-room.pid points to a reused non-room.py PID, --stop must NOT kill that process."""
        unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"])
        try:
            with tempfile.TemporaryDirectory() as td:
                db_path = Path(td) / "reuse.sqlite"
                pid_file = Path(td) / "shine-room.pid"
                pid_file.write_text(
                    json.dumps({"pid": unrelated.pid, "port": 9999, "url": "http://127.0.0.1:9999"}),
                    encoding="utf-8",
                )
                stop_proc = subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(ROOT / "room.py"), "--db", str(db_path), "--stop"],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=15,
                )
                self.assertEqual(stop_proc.returncode, 0, msg=stop_proc.stderr)
                self.assertIsNone(unrelated.poll(), "Unrelated process was killed on PID reuse!")
                self.assertFalse(pid_file.exists(), "Stale PID file should still be cleaned up")
                self.assertIn("未影响其他软件", stop_proc.stdout)
        finally:
            unrelated.terminate()
            unrelated.wait(timeout=5)

    def test_04_cmd_launchers_have_crlf_and_real_cmd_exe_execution_works(self):
        """Verify CRLF bytes (preventing chcp 65001 UTF-8 corruption) and run real Windows cmd.exe tests."""
        for cmd_name in ("启动新版.cmd", "停止服务.cmd"):
            p = ROOT / cmd_name
            self.assertTrue(p.is_file(), f"Missing {cmd_name}")
            raw = p.read_bytes()
            self.assertIn(b"\r\n", raw, f"{cmd_name} must use CRLF line endings")
            self.assertNotIn(b"\n", raw.replace(b"\r\n", b""), f"{cmd_name} has bare LF that breaks cmd.exe chcp 65001")

        gitattr = (ROOT / ".gitattributes").read_text(encoding="utf-8")
        self.assertIn("*.cmd text eol=crlf", gitattr)

        if os.name != "nt":
            return

        # 1. Real cmd.exe run of 停止服务.cmd in a nasty directory (Chinese + apostrophe + exclamation mark!)
        with tempfile.TemporaryDirectory(prefix="shine_中文_o'neil!_") as td:
            td_path = Path(td)
            (td_path / "scripts").mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / "scripts" / "win_launch.ps1", td_path / "scripts" / "win_launch.ps1")
            shutil.copy2(ROOT / "scripts" / "win_stop.ps1", td_path / "scripts" / "win_stop.ps1")
            stop_copy = td_path / "停止服务.cmd"
            shutil.copy2(ROOT / "停止服务.cmd", stop_copy)
            env = {**os.environ, "SHINE_NO_PAUSE": "1"}
            r_empty = subprocess.run(
                ["cmd.exe", "/c", str(stop_copy)],
                cwd=str(td_path),
                env=env,
                capture_output=True,
                timeout=15,
            )
            out_empty = (r_empty.stdout + r_empty.stderr).decode("utf-8", "replace")
            self.assertEqual(r_empty.returncode, 0, msg=out_empty)
            self.assertNotIn("is not recognized", out_empty)
            self.assertNotIn("不是内部或外部命令", out_empty)
            self.assertIn("shine-room.pid", out_empty)

            # 2. Fake unrelated PID in 停止服务.cmd must NOT kill unrelated process even under nasty path
            unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"])
            try:
                pid_file = td_path / "shine-room.pid"
                pid_file.write_text(json.dumps({"pid": unrelated.pid, "port": 9998}), encoding="utf-8")
                r_reuse = subprocess.run(
                    ["cmd.exe", "/c", str(stop_copy)],
                    cwd=str(td_path),
                    env=env,
                    capture_output=True,
                    timeout=15,
                )
                out_reuse = (r_reuse.stdout + r_reuse.stderr).decode("utf-8", "replace")
                self.assertEqual(r_reuse.returncode, 0, msg=out_reuse)
                self.assertNotIn("is not recognized", out_reuse)
                self.assertIsNone(unrelated.poll(), "停止服务.cmd killed an unrelated process on PID reuse!")
                self.assertFalse(pid_file.exists(), "停止服务.cmd should remove stale shine-room.pid")
            finally:
                unrelated.terminate()
                unrelated.wait(timeout=5)

            # 3. Real detached room.py stopped via real cmd.exe 停止服务.cmd!
            real_port = _free_port()
            real_db = td_path / "stop_e2e.sqlite"
            det_proc = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(ROOT / "room.py"), "--port", str(real_port), "--db", str(real_db), "--detach"],
                cwd=str(ROOT),
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
            )
            self.assertEqual(det_proc.returncode, 0, msg=det_proc.stderr)
            try:
                r_stop_real = subprocess.run(
                    ["cmd.exe", "/c", str(stop_copy)],
                    cwd=str(td_path),
                    env=env,
                    capture_output=True,
                    timeout=15,
                )
                out_stop_real = (r_stop_real.stdout + r_stop_real.stderr).decode("utf-8", "replace")
                self.assertEqual(r_stop_real.returncode, 0, msg=out_stop_real)
                self.assertIn("已停止后台 Shine 服务", out_stop_real)
                self.assertFalse((td_path / "shine-room.pid").exists())
                time.sleep(0.4)
                with self.assertRaises(Exception):
                    urllib.request.urlopen(f"http://127.0.0.1:{real_port}/", timeout=2)
            finally:
                subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(ROOT / "room.py"), "--db", str(real_db), "--stop"],
                    cwd=str(ROOT), capture_output=True, timeout=15,
                )

            # 4. Real cmd.exe run of 启动新版.cmd with a local python-embed directory (tests directory scan under nasty path!)
            start_copy = td_path / "启动新版.cmd"
            shutil.copy2(ROOT / "启动新版.cmd", start_copy)
            embed_dir = td_path / "python-embed-test"
            real_py_dir = Path(sys.executable).resolve().parent
            subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(embed_dir), str(real_py_dir)], check=True, capture_output=True)
            try:
                env_dry = {**os.environ, "SHINE_DRY_RUN": "1", "SHINE_NO_PAUSE": "1"}
                r_start = subprocess.run(
                    ["cmd.exe", "/c", str(start_copy)],
                    cwd=str(td_path),
                    env=env_dry,
                    capture_output=True,
                    timeout=15,
                )
                out_start = (r_start.stdout + r_start.stderr).decode("utf-8", "replace")
                self.assertEqual(r_start.returncode, 0, msg=out_start)
                self.assertNotIn("is not recognized", out_start)
                self.assertNotIn("不是内部或外部命令", out_start)
                self.assertIn("python-embed-test", out_start, msg=f"Failed to discover local python-* dir: {out_start}")
            finally:
                subprocess.run(["cmd.exe", "/c", "rmdir", str(embed_dir)], capture_output=True)

    def test_05_all_surfaces_and_versions_aligned(self):
        for fname in ("AI_SETUP.md", "README.zh-CN.md", "README.md", "docs/pages_index.html", "新版先读.txt"):
            txt = (ROOT / fname).read_text(encoding="utf-8")
            if fname != "新版先读.txt":
                self.assertIn("--detach", txt, msg=f"Missing --detach in {fname}")
            self.assertNotIn("Python 3.10+", txt, msg=f"Stale Python 3.10+ mismatch in {fname}")
        for fname in ("README.zh-CN.md", "README.md", "README.en.md", "docs/pages_index.html", "CHANGELOG.md"):
            txt = (ROOT / fname).read_text(encoding="utf-8")
            self.assertIn("v2.2.1", txt, msg=f"Version v2.2.1 missing in {fname}")
            self.assertNotIn("v2.0.1", txt if fname != "CHANGELOG.md" else "", msg=f"Stale v2.0.1 in {fname}")
            self.assertNotIn("v2.0.4", txt if fname != "CHANGELOG.md" else "", msg=f"Stale v2.0.4 in {fname}")
        # Prevent GitHub viewscreen Mermaid chunk load failures in China/mobile views
        for fname, img_rel in (
            ("README.zh-CN.md", "examples/v20-four-step-loop.png"),
            ("README.md", "examples/v20-four-step-loop-en.png"),
        ):
            txt = (ROOT / fname).read_text(encoding="utf-8")
            self.assertNotIn("```mermaid", txt, msg=f"Mermaid block found in {fname}; use static PNG instead")
            self.assertIn(img_rel, txt, msg=f"Missing static loop diagram {img_rel} in {fname}")
            img_path = ROOT / img_rel
            self.assertTrue(img_path.exists() and img_path.stat().st_size > 5000, msg=f"Missing/empty diagram: {img_path}")
        room_py = (ROOT / "room.py").read_text(encoding="utf-8")
        self.assertIn("CREATE_BREAKAWAY_FROM_JOB", room_py)
        self.assertNotIn("DETACHED_PROCESS", room_py)
        self.assertIn("_is_shine_room_pid", room_py)
        room_html = (ROOT / "room.html").read_text(encoding="utf-8")
        self.assertIn("启动新版.cmd", room_html)
        self.assertIn("按 F5 刷新", room_html)

    def test_06_detach_and_launcher_bypass_http_proxy_and_tolerate_empty_hints(self):
        """With HTTP_PROXY pointing at a dead proxy (Clash/v2rayN without NO_PROXY), --detach and 启动新版.cmd must bypass proxy for 127.0.0.1 and tolerate 0-byte hint files."""
        port = _free_port()
        proxy_env = {
            **os.environ,
            "HTTP_PROXY": "http://127.0.0.1:1",
            "http_proxy": "http://127.0.0.1:1",
            "HTTPS_PROXY": "http://127.0.0.1:1",
            "https_proxy": "http://127.0.0.1:1",
            "NO_PROXY": "",
            "no_proxy": "",
        }
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            db_path = td_path / "proxy_test.sqlite"
            try:
                proc = subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(ROOT / "room.py"), "--port", str(port), "--db", str(db_path), "--detach"],
                    cwd=str(ROOT), env=proxy_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
                )
                self.assertEqual(proc.returncode, 0, msg=f"--detach failed under HTTP_PROXY: stderr={proc.stderr}\nstdout={proc.stdout}")
                self.assertIn(f"http://127.0.0.1:{port}", proc.stdout)
                # Verify direct loopback responds 200
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(f"http://127.0.0.1:{port}/", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
            finally:
                subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(ROOT / "room.py"), "--db", str(db_path), "--stop"],
                    cwd=str(ROOT), env=proxy_env, capture_output=True, timeout=15,
                )

            if os.name == "nt":
                (td_path / "scripts").mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / "scripts" / "win_launch.ps1", td_path / "scripts" / "win_launch.ps1")
                shutil.copy2(ROOT / "启动新版.cmd", td_path / "启动新版.cmd")
                # 0-byte corrupted hint files must not crash PowerShell .Trim()
                (td_path / ".shine-python-path.txt").write_bytes(b"")
                (td_path / ".shine-ffmpeg-dir.txt").write_bytes(b"")
                env_dry = {**proxy_env, "SHINE_DRY_RUN": "1", "SHINE_NO_PAUSE": "1"}
                r = subprocess.run(
                    ["cmd.exe", "/c", str(td_path / "启动新版.cmd")],
                    cwd=str(td_path), env=env_dry, capture_output=True, timeout=15,
                )
                out = (r.stdout + r.stderr).decode("utf-8", "replace")
                self.assertEqual(r.returncode, 0, msg=f"0-byte hint files crashed 启动新版.cmd: {out}")
                self.assertIn("SHINE_DRY_RUN_PY=", out)

    def test_07_http_server_bind_does_not_wait_on_reverse_dns(self):
        """HTTPServer must listen immediately even if socket.getfqdn() stalls, as on macOS 15+ / Python 3.15."""
        sys.path.insert(0, str(ROOT))
        import room
        import socket

        calls = []
        original = socket.getfqdn

        def stalled_getfqdn(name=""):
            calls.append(name)
            time.sleep(5)
            return original(name)

        socket.getfqdn = stalled_getfqdn
        try:
            started = time.time()
            srv = room.HTTPServer(("127.0.0.1", 0), room.Room)
            elapsed = time.time() - started
            try:
                self.assertEqual(calls, [], "HTTPServer.server_bind must not call socket.getfqdn()")
                self.assertLess(elapsed, 1.5, msg=f"HTTPServer bind blocked on reverse DNS for {elapsed:.2f}s")
                self.assertEqual(srv.server_name, "127.0.0.1")
                self.assertEqual(srv.server_port, srv.server_address[1])
            finally:
                srv.server_close()
        finally:
            socket.getfqdn = original


if __name__ == "__main__":
    unittest.main()
