"""Verify repository-root Gunicorn auto-config and concurrent request isolation.

Synthetic WSGI only: no production endpoints, credentials, or database.
Does not certify Django application thread safety or database capacity.
"""
import concurrent.futures
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
APP = """import threading
from urllib.parse import parse_qs
barrier = threading.Barrier(2, timeout=5)
def app(environ, start_response):
    value = parse_qs(environ.get('QUERY_STRING', '')).get('id', [''])[0]
    if environ['PATH_INFO'] == '/overlap':
        try:
            barrier.wait()
        except threading.BrokenBarrierError:
            start_response('503 Service Unavailable', [('Content-Type', 'text/plain')])
            return [b'no overlap']
    start_response('200 OK', [('Content-Type', 'text/plain')])
    return [value.encode('ascii')]
"""

class WebConcurrencyTest(unittest.TestCase):
    def test_auto_config_overlap_and_rollback(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "probe.py").write_text(APP, encoding="utf-8")
            env = dict(os.environ)
            env.pop("SYNCWORKS_SYNC_WORKER", None)
            env.pop("GUNICORN_CMD_ARGS", None)
            env["PYTHONPATH"] = directory
            cmd = [sys.executable, "-m", "gunicorn", "probe:app", "--workers", "1"]
            def config(rollback):
                opts = dict(env)
                if rollback:
                    opts["SYNCWORKS_SYNC_WORKER"] = "true"
                output = subprocess.check_output(
                    cmd + ["--print-config"], cwd=ROOT, env=opts, text=True, timeout=20
                )
                return dict(tuple(part.strip() for part in line.split("=", 1))
                            for line in output.splitlines() if "=" in line)
            self.assertEqual(config(False)["worker_class"], "gthread")
            self.assertEqual(config(False)["threads"], "2")
            self.assertEqual(config(True)["worker_class"], "sync")
            self.assertEqual(config(True)["threads"], "1")
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            origin = f"http://127.0.0.1:{port}"
            with tempfile.TemporaryFile(mode="w+b") as log:
                process = subprocess.Popen(
                    cmd + ["--bind", f"127.0.0.1:{port}"],
                    cwd=ROOT, env=env, stdout=log, stderr=log,
                )
                def get(path):
                    with urllib.request.urlopen(origin + path, timeout=8) as response:
                        return response.read()
                try:
                    deadline = time.monotonic() + 15
                    while True:
                        try:
                            get("/ready")
                            break
                        except OSError:
                            if process.poll() is not None or time.monotonic() >= deadline:
                                self.fail("Synthetic Gunicorn server did not start")
                            time.sleep(0.1)
                    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                        first = pool.submit(get, "/overlap?id=first")
                        second = pool.submit(get, "/overlap?id=second")
                        self.assertEqual(first.result(timeout=10), b"first")
                        self.assertEqual(second.result(timeout=10), b"second")
                finally:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)

if __name__ == "__main__":
    unittest.main(verbosity=2)
