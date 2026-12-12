#!/usr/bin/env python
"""
Local (no-Docker) development stack for the DISCOM platform.

Starts, on fixed ports, WITHOUT touching any pre-existing system services:
  * PostgreSQL 16 (binaries bundled in the `pgserver` wheel)  -> 127.0.0.1:55432
      databases: discom_main, discom_sim     (user: postgres, trust auth, dev only)
  * MQTT broker (pure-python `amqtt`)                          -> 127.0.0.1:1883 (anonymous, dev only)

All runtime state lives OUTSIDE the project tree (the project may live in a synced
Google Drive folder):   %LOCALAPPDATA%\\discom-dev   (override with DISCOM_DEV_HOME)

Usage (run with the devstack venv python):
  <DEV_HOME>\\venv-devstack\\Scripts\\python.exe scripts\\devstack.py up|down|status|psql <db> [-c SQL]

The production target is docker-compose (PostGIS/TimescaleDB image + Mosquitto + Redis + Nginx);
this script only exists so the code can be run and tested on a machine without Docker.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

DEV_HOME = Path(os.environ.get("DISCOM_DEV_HOME") or Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "discom-dev")
PG_PORT = int(os.environ.get("DISCOM_PG_PORT", "55432"))
MQTT_PORT = int(os.environ.get("DISCOM_MQTT_PORT", "1883"))
DATABASES = ["discom_main", "discom_sim"]
PGDATA = DEV_HOME / "pgdata"
PG_LOG = DEV_HOME / "postgres.log"
MQTT_CFG = DEV_HOME / "amqtt.yaml"
MQTT_PID = DEV_HOME / "amqtt.pid"
MQTT_LOG = DEV_HOME / "amqtt.log"


def _pg_bin() -> Path:
    import pgserver  # noqa: WPS433

    return Path(pgserver.__file__).parent / "pginstall" / "bin"


def _exe(name: str) -> str:
    return str(_pg_bin() / (name + (".exe" if os.name == "nt" else "")))


def _run(args: list[str], check: bool = True, **kw):
    return subprocess.run(args, check=check, capture_output=True, text=True, **kw)


def pg_running() -> bool:
    if not (PGDATA / "postmaster.pid").exists():
        return False
    r = _run([_exe("pg_ctl"), "-D", str(PGDATA), "status"], check=False)
    return r.returncode == 0


def pg_up() -> None:
    DEV_HOME.mkdir(parents=True, exist_ok=True)
    if not (PGDATA / "PG_VERSION").exists():
        print("[pg] initdb ...")
        _run([_exe("initdb"), "-D", str(PGDATA), "-U", "postgres", "-E", "UTF8", "--auth=trust", "--locale=C"])
    if not pg_running():
        print(f"[pg] starting on 127.0.0.1:{PG_PORT}")
        opts = f"-p {PG_PORT} -c listen_addresses=127.0.0.1 -c max_connections=200 -c shared_buffers=256MB -c fsync=off -c synchronous_commit=off"
        # NOTE: on Windows the postmaster inherits pg_ctl's stdio handles; capturing them through
        # pipes would block forever. Redirect to a file and DETACH instead.
        out = open(DEV_HOME / "pg_ctl.out", "wb")
        r = subprocess.run([_exe("pg_ctl"), "-D", str(PGDATA), "-l", str(PG_LOG), "-o", opts, "-w", "-t", "60", "start"],
                           stdin=subprocess.DEVNULL, stdout=out, stderr=out, check=False)
        if r.returncode != 0:
            raise SystemExit("postgres failed to start; see " + str(PG_LOG))
    for db in DATABASES:
        out = _run([_exe("psql"), "-h", "127.0.0.1", "-p", str(PG_PORT), "-U", "postgres", "-tAc",
                    f"SELECT 1 FROM pg_database WHERE datname='{db}'", "postgres"]).stdout.strip()
        if out != "1":
            print(f"[pg] createdb {db}")
            _run([_exe("createdb"), "-h", "127.0.0.1", "-p", str(PG_PORT), "-U", "postgres", db])
    print(f"[pg] ready  postgresql://postgres@127.0.0.1:{PG_PORT}/<{'|'.join(DATABASES)}>")


def pg_down() -> None:
    if pg_running():
        _run([_exe("pg_ctl"), "-D", str(PGDATA), "-m", "fast", "-w", "stop"], check=False)
        print("[pg] stopped")


def _mqtt_alive() -> bool:
    import socket

    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", MQTT_PORT)) == 0


def mqtt_up() -> None:
    if _mqtt_alive():
        print(f"[mqtt] already listening on {MQTT_PORT}")
        return
    DEV_HOME.mkdir(parents=True, exist_ok=True)
    MQTT_CFG.write_text(
        f"""listeners:
  default:
    type: tcp
    bind: 127.0.0.1:{MQTT_PORT}
    max_connections: 0
plugins:
  amqtt.plugins.authentication.AnonymousAuthPlugin:
    allow_anonymous: true
  amqtt.plugins.sys.broker.BrokerSysPlugin:
    sys_interval: 30
""",
        encoding="utf-8",
    )
    log = open(MQTT_LOG, "ab")
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    exe = Path(sys.executable).parent / ("amqtt.exe" if os.name == "nt" else "amqtt")
    p = subprocess.Popen([str(exe), "-c", str(MQTT_CFG)], stdout=log, stderr=log, creationflags=flags, close_fds=True)
    MQTT_PID.write_text(str(p.pid))
    for _ in range(40):
        if _mqtt_alive():
            print(f"[mqtt] ready on 127.0.0.1:{MQTT_PORT} (pid {p.pid})")
            return
        time.sleep(0.25)
    raise SystemExit("mqtt broker failed to start; see " + str(MQTT_LOG))


def mqtt_down() -> None:
    if MQTT_PID.exists():
        pid = MQTT_PID.read_text().strip()
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", pid, "/T", "/F"], capture_output=True)
        else:
            subprocess.run(["kill", pid], capture_output=True)
        MQTT_PID.unlink(missing_ok=True)
        print("[mqtt] stopped")


def status() -> None:
    print(f"DEV_HOME  {DEV_HOME}")
    print(f"postgres  {'UP' if pg_running() else 'down'}  127.0.0.1:{PG_PORT}")
    print(f"mqtt      {'UP' if _mqtt_alive() else 'down'}  127.0.0.1:{MQTT_PORT}")


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "up":
        pg_up()
        mqtt_up()
        status()
    elif cmd == "down":
        mqtt_down()
        pg_down()
    elif cmd == "status":
        status()
    elif cmd == "psql":
        db = sys.argv[2] if len(sys.argv) > 2 else "postgres"
        os.execv(_exe("psql"), [_exe("psql"), "-h", "127.0.0.1", "-p", str(PG_PORT), "-U", "postgres", db, *sys.argv[3:]])
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
