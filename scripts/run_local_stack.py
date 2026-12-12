#!/usr/bin/env python
"""
Canonical LOCAL (no-Docker) stack for demos / e2e tests.

  <DEV_HOME>\\venv-devstack\\Scripts\\python.exe scripts\\run_local_stack.py up [--reset-main] [--no-build] [--wait]
  ... status | logs <name> [n] | down [--all]

Starts (idempotent — anything already healthy is left alone):
  devstack   Postgres :55432 + MQTT :1883            (scripts/devstack.py up; NEVER stopped by this script)
  simulator  FastAPI :8001  (venv-sim-be, DB discom_sim)   — never regenerated here
  main       FastAPI :8000  (venv-e2e,    DB discom_main)  INTEG autostart + sync + backfill + ALERTS workers ON
  main-ui    production build served by `vite preview` :3000 (proxy /api /ws /health -> :8000)
  sim-ui     production build served by `vite preview` :3001 (proxy /api /ws -> :8001)

--reset-main  kills ONLY the process listening on :8000, drops+recreates DB `discom_main`, so the whole
              auto-bootstrap path runs: schema -> seed -> master sync -> 14-day backfill -> live ingestion.
Builds go to <DEV_HOME>\\dist\\{main,sim} (outside the Google-Drive tree). Logs: <DEV_HOME>\\logs.
`down` stops main + UIs (and the simulator only with --all); devstack is never stopped.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEV = Path(os.environ.get("DISCOM_DEV_HOME") or Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "discom-dev")
LOGS, RUN, DIST = DEV / "logs", DEV / "stack", DEV / "dist"
PY_DEV = DEV / "venv-devstack" / "Scripts" / "python.exe"
PY_SIM = DEV / "venv-sim-be" / "Scripts" / "python.exe"
PY_MAIN = DEV / "venv-e2e" / "Scripts" / "python.exe"
PG_PORT = 55432
SIM_KEY = os.environ.get("SIM_API_KEY", "sim-demo-key-change-me")
NODE = "node"

SERVICES = {"simulator": 8001, "main": 8000, "main-ui": 3000, "sim-ui": 3001}


def log(msg: str) -> None:
    print(f"[stack {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def http_ok(url: str, timeout: float = 3.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return 200 <= r.status < 300
    except Exception:
        return False


def listener_pid(port: int) -> int | None:
    out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True).stdout
    for line in out.splitlines():
        p = line.split()
        if len(p) >= 5 and p[3] == "LISTENING" and p[1].rsplit(":", 1)[-1] == str(port):
            return int(p[4])
    return None


def kill_pid(pid: int) -> None:
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)


def spawn(name: str, args: list[str], cwd: Path, env: dict[str, str] | None = None) -> int:
    LOGS.mkdir(parents=True, exist_ok=True)
    RUN.mkdir(parents=True, exist_ok=True)
    e = dict(os.environ)
    e.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"})
    e.update(env or {})
    out = open(LOGS / f"{name}.log", "ab")
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    p = subprocess.Popen(args, cwd=str(cwd), env=e, stdin=subprocess.DEVNULL, stdout=out, stderr=out, creationflags=flags, close_fds=True)
    (RUN / f"{name}.pid").write_text(str(p.pid))
    return p.pid


def psql(sql: str, db: str = "postgres") -> str:
    import_dir = DEV / "venv-devstack" / "Lib" / "site-packages" / "pgserver" / "pginstall" / "bin"
    r = subprocess.run([str(import_dir / "psql.exe"), "-h", "127.0.0.1", "-p", str(PG_PORT), "-U", "postgres", "-tAc", sql, db],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"psql failed: {r.stderr}")
    return r.stdout.strip()


def build_ui(name: str, src: Path, out: Path) -> None:
    log(f"building {name} UI -> {out}")
    r = subprocess.run([NODE, str(src / "node_modules" / "vite" / "bin" / "vite.js"), "build", "--outDir", str(out), "--emptyOutDir"],
                       cwd=str(src), capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-2000:], r.stderr[-2000:])
        raise SystemExit(f"{name} UI build failed")


def up(reset_main: bool, build: bool, wait: bool) -> None:
    t0 = time.time()
    tl: dict[str, float] = {}
    subprocess.run([str(PY_DEV), str(ROOT / "scripts" / "devstack.py"), "up"], check=True)
    tl["devstack"] = time.time() - t0

    # --- simulator (never regenerated here)
    if http_ok("http://127.0.0.1:8001/health"):
        log("simulator already healthy on :8001 — left running")
    else:
        log("starting simulator :8001")
        spawn("simulator", [str(PY_SIM), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8001"], ROOT / "simulator" / "backend",
              {"SIM_DATABASE_URL": f"postgresql+psycopg://postgres@127.0.0.1:{PG_PORT}/discom_sim", "MQTT_HOST": "127.0.0.1", "SIM_API_KEY": SIM_KEY,
               "SIM_AUTOSTART": "true"})
        for _ in range(240):
            if http_ok("http://127.0.0.1:8001/health"):
                break
            time.sleep(1)
        else:
            raise SystemExit("simulator did not become healthy")
    tl["simulator"] = time.time() - t0

    # --- main backend
    if reset_main:
        pid = listener_pid(8000)
        if pid:
            log(f"stopping process {pid} on :8000 (stale main backend)")
            kill_pid(pid)
            time.sleep(2)
        log("dropping + recreating DB discom_main")
        psql("DROP DATABASE IF EXISTS discom_main WITH (FORCE)")
        psql("CREATE DATABASE discom_main")
    if http_ok("http://127.0.0.1:8000/health"):
        log("main backend already healthy on :8000 — left running (use --reset-main for a clean bootstrap)")
        t_main = time.time()
    else:
        log("starting main backend :8000 (fresh bootstrap)")
        t_main = time.time()
        reports = DEV / "reports"
        reports.mkdir(parents=True, exist_ok=True)
        spawn("main", [str(PY_MAIN), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000"], ROOT / "main" / "backend",
              {"ENV": "dev", "DATABASE_URL": f"postgresql+psycopg://postgres@127.0.0.1:{PG_PORT}/discom_main",
               "JWT_SECRET": "e2e-local-jwt-secret-at-least-32-bytes-long!!", "AUTO_CREATE_SCHEMA": "true", "SEED_ON_START": "true",
               "SIM_BASE_URL": "http://127.0.0.1:8001/api/v1", "SIM_API_KEY": SIM_KEY, "MQTT_HOST": "127.0.0.1", "MQTT_PORT": "1883",
               "INTEG_AUTOSTART": "true", "INTEG_AUTOSYNC": "true", "INTEG_BACKFILL": "true", "ALERTS_WORKERS": "true",
               "REPORTS_DIR": str(reports), "LOG_JSON": "false"})
        for _ in range(180):
            if http_ok("http://127.0.0.1:8000/health"):
                break
            time.sleep(1)
        else:
            raise SystemExit("main backend did not become healthy; see logs/main.log")
    tl["main_health_s_after_start"] = time.time() - t_main

    # --- UIs
    if build:
        DIST.mkdir(parents=True, exist_ok=True)
        build_ui("main", ROOT / "main" / "frontend", DIST / "main")
        build_ui("simulator", ROOT / "simulator" / "frontend", DIST / "sim")
    for name, port, src, out in (("main-ui", 3000, ROOT / "main" / "frontend", DIST / "main"), ("sim-ui", 3001, ROOT / "simulator" / "frontend", DIST / "sim")):
        if http_ok(f"http://127.0.0.1:{port}/"):
            log(f"{name} already serving on :{port}")
            continue
        if not (out / "index.html").exists():
            raise SystemExit(f"{out} has no build — run without --no-build")
        spawn(name, [NODE, str(src / "node_modules" / "vite" / "bin" / "vite.js"), "preview", "--host", "127.0.0.1", "--port", str(port),
                     "--strictPort", "--outDir", str(out)], src)
    for _ in range(40):
        if http_ok("http://127.0.0.1:3000/") and http_ok("http://127.0.0.1:3001/"):
            break
        time.sleep(0.5)
    tl["uis"] = time.time() - t0

    if wait:
        wait_data(t_main, tl)
    log("timeline: " + json.dumps({k: round(v, 1) for k, v in tl.items()}))
    status()


def api(path: str, token: str | None = None, base: str = "http://127.0.0.1:8000") -> dict:
    req = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {token}"} if token else {})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode())


def login(user: str = "sysadmin", pw: str = "Demo@12345") -> str:
    req = urllib.request.Request("http://127.0.0.1:8000/api/v1/auth/login", data=json.dumps({"username": user, "password": pw}).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode())["access_token"]


def wait_data(t_main: float, tl: dict, timeout_s: int = 1800) -> None:
    """Wait for: master sync (assets) -> backfill -> live telemetry, recording elapsed seconds from main start."""
    log("waiting for data bootstrap (master sync, backfill, live telemetry) ...")
    tok = login()
    seen: set[str] = set()
    end = time.time() + timeout_s
    while time.time() < end:
        try:
            ov = api("/api/v1/integration/overview", tok)
            assets = api("/api/v1/assets?page_size=1", tok).get("total", 0)
            bf = api("/api/v1/integration/backfill", tok)
            if assets > 0 and "assets>0" not in seen:
                seen.add("assets>0"); tl["first_assets_s"] = time.time() - t_main
            # default network = 632 network assets + 2 000 smart meters = 2 632 registry rows (+ 2 000 consumers in their own table)
            if assets >= 2600 and "assets_full" not in seen:
                seen.add("assets_full"); tl["assets_full_s"] = time.time() - t_main; log(f"assets synced: {assets}")
            total, done = int(bf.get("chunks_total") or 0), int(bf.get("chunks_done") or 0)
            if total > 0 and done >= total and not bf.get("running") and "backfill_done" not in seen:
                seen.add("backfill_done"); tl["backfill_done_s"] = time.time() - t_main; log(f"backfill done: {bf.get('rows')} rows in {done} chunks")
            live = api("/api/v1/telemetry/latest?asset_type=feeder", tok)
            n = len(live.get("items", live if isinstance(live, list) else []))
            if n >= 50 and "live" not in seen:
                seen.add("live"); tl["live_telemetry_s"] = time.time() - t_main
            if {"assets_full", "backfill_done", "live"} <= seen:
                return
        except Exception as e:  # noqa: BLE001
            log(f"(waiting: {type(e).__name__}: {str(e)[:80]})")
        time.sleep(5)
    log("TIMEOUT waiting for data bootstrap; see logs/main.log")


def status() -> None:
    for name, port in SERVICES.items():
        url = {"simulator": "/health", "main": "/health"}.get(name, "/")
        ok = http_ok(f"http://127.0.0.1:{port}{url}")
        print(f"  {name:10s} :{port}  {'UP ' if ok else 'down'}  pid={listener_pid(port)}")
    print(f"  {'postgres':10s} :{PG_PORT}  pid={listener_pid(PG_PORT)}   {'mqtt':5s} :1883  pid={listener_pid(1883)}")


def down(all_: bool) -> None:
    for name in ("main-ui", "sim-ui", "main") + (("simulator",) if all_ else ()):
        pid = listener_pid(SERVICES[name])
        if pid:
            kill_pid(pid)
            log(f"stopped {name} (pid {pid})")
    log("devstack (Postgres/MQTT) left running by design")


def main() -> None:
    a = sys.argv[1:]
    cmd = a[0] if a else "status"
    if cmd == "up":
        up("--reset-main" in a, "--no-build" not in a, "--wait" in a)
    elif cmd == "down":
        down("--all" in a)
    elif cmd == "status":
        status()
    elif cmd == "logs":
        p = LOGS / f"{a[1] if len(a) > 1 else 'main'}.log"
        n = int(a[2]) if len(a) > 2 else 60
        print("".join(p.read_text(errors="replace").splitlines(True)[-n:]))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
