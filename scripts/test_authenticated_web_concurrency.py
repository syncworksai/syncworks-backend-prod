"""Run real authenticated HTTP reads against an isolated CI PostgreSQL database.

Never point this script at a production service or use real credentials.
"""
import concurrent.futures
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if (os.environ.get("SYNCWORKS_ISOLATED_WEB_TEST") != "1"
        or os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("DB_ENGINE") != "postgres"
        or os.environ.get("POSTGRES_HOST") != "127.0.0.1"
        or os.environ.get("POSTGRES_DB") != "syncworks_ci_web"):
    raise SystemExit("Refusing to run outside isolated CI PostgreSQL")
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "syncworksv7.settings")
import django
django.setup()
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connections
from django.utils import timezone
from rest_framework.authtoken.models import Token
from personal_calendar.models import PersonalCalendarEvent

db = settings.DATABASES["default"]
if db["HOST"] != "127.0.0.1" or db["NAME"] != "syncworks_ci_web":
    raise SystemExit("Unexpected database target")

def fixture():
    key = uuid4().hex
    user = get_user_model().objects.create_user(
        username="ci-web-" + key, email=key + "@example.test", email_verified=True
    )
    event = PersonalCalendarEvent.objects.create(owner=user, title="Synthetic " + key,
                                                  start_at=timezone.now())
    return user.pk, event.pk, Token.objects.create(user=user).key

def main():
    accounts = [fixture(), fixture()]
    connections.close_all()
    env = dict(os.environ)
    env.pop("GUNICORN_CMD_ARGS", None)
    env.pop("SYNCWORKS_SYNC_WORKER", None)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryFile(mode="w+b") as log:
        server = subprocess.Popen(
            [sys.executable, "-m", "gunicorn", "syncworksv7.wsgi:application",
             "--workers", "1", "--bind", f"127.0.0.1:{port}"],
            cwd=ROOT, env=env, stdout=log, stderr=log
        )
        def get(path, token=None):
            headers = {"Accept": "application/json"}
            if token:
                headers["Authorization"] = "Token " + token
            req = urllib.request.Request(origin + path, headers=headers)
            start = time.monotonic()
            try:
                with urllib.request.urlopen(req, timeout=20) as response:
                    return response.status, json.load(response), time.monotonic() - start
            except urllib.error.HTTPError as exc:
                return exc.code, None, time.monotonic() - start

        auth = "/api/v1/auth/me/"
        calendar = "/api/v1/personal-calendar/events/"
        try:
            deadline = time.monotonic() + 60
            last_status = None
            while True:
                try:
                    last_status = get(auth)[0]
                    if last_status in (401, 403):
                        break
                except OSError:
                    pass
                if server.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError(f"Isolated application failed readiness: HTTP={last_status}, exit={server.poll()}")
                time.sleep(0.2)

            def verify_me(account):
                status, data, elapsed = get(auth, account[2])
                assert status == 200 and data["id"] == account[0], "Authentication isolation failed"
                return elapsed

            def verify_calendar(account):
                status, data, elapsed = get(calendar, account[2])
                assert status == 200, "Calendar request failed"
                rows = data["results"] if isinstance(data, dict) else data
                assert {row["id"] for row in rows} == {account[1]}, "Calendar isolation failed"
                return elapsed

            durations = []
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                for left, right in [(accounts[0], accounts[1]), (accounts[1], accounts[0]),
                                    (accounts[0], accounts[0]), (accounts[1], accounts[1])]:
                    for first, second in [(verify_me, verify_me), (verify_me, verify_calendar)]:
                        a = pool.submit(first, left)
                        b = pool.submit(second, right)
                        durations.extend([a.result(timeout=25), b.result(timeout=25)])
            for account, other in [accounts, accounts[::-1]]:
                assert get(calendar + str(other[1]) + "/", account[2])[0] == 404
            print(f"PASS: {len(durations)} concurrent authenticated reads; cross-account detail denied.")
            print(f"CI diagnostic only: median={sorted(durations)[len(durations)//2]:.3f}s max={max(durations):.3f}s")
        except Exception:
            log.seek(0)
            print(log.read().decode("utf-8", errors="replace")[-16000:])
            raise
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)

if __name__ == "__main__":
    main()
