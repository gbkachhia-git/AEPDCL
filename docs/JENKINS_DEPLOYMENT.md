# Deploying to a Linux server with Git + Jenkins

**Flow:** `git push` → Jenkins validates → builds the 4 images → starts a throw-away CI stack and smoke-tests it → (registry mode) pushes the images → *production only:* a person approves → Jenkins uploads the release over SSH → `deploy.sh` on the server backs up the databases, switches release, starts the stack, waits for every health check, runs the smoke test, and **rolls back automatically if anything fails**.

```
 developer ──push──▶ Git remote ──webhook──▶ Jenkins (agent: Linux, Docker)
                                                │ build images ▸ CI stack ▸ smoke test ▸ push (registry mode)
                                                │ git archive + ssh
                                                ▼
                     Linux server  /opt/discom/{releases/<tag>, current→, shared/.env, backups}
                     host nginx :443 (TLS) ─▶ 127.0.0.1:3000 main UI   ─▶ main-backend ─┐
                                           └▶ 127.0.0.1:3001 sim UI    ─▶ simulator ────┼─ postgres / mosquitto (loopback only)
```

> **Status — read first.** Everything here was written on a Windows machine with no Docker, Jenkins or Linux server, so **the pipeline and the compose stack have never been executed end to end.** What *was* run: `deploy/ci/smoke.py` passed 7/7 against the real local stack (and fails correctly when given a wrong key); every shell script passes `bash -n`; `lib.sh` (the `.env` parser and state file) and `generate-env.sh` were exercised in a scratch directory; the compose file passes a structural check (all `${VAR}`s have defaults and appear in `.env.example`; every built service has an `image:` name); the Jenkinsfile is structurally balanced; a dry-run `git add` of the project gives 872 files / 2.5 MiB with no secrets and LF line endings for everything executed on Linux. **Do the first run against a staging server (§9).**

## 1. What was added to the repository

| File | Purpose |
|---|---|
| `Jenkinsfile` | the pipeline (declarative; stages in §5) |
| `docker-compose.yml` | one file for local, CI and server: configurable ports/bind addresses, `image: ${IMAGE_PREFIX}/<svc>:${IMAGE_TAG}` next to `build:` |
| `deploy/ci/ci.env`, `deploy/ci/smoke.py` | disposable CI stack settings (other ports, 1-day history); stdlib-only smoke test used by CI **and** by `deploy.sh` |
| `deploy/linux/prepare-server.sh` | one-time directory layout + prerequisite check |
| `deploy/linux/generate-env.sh` | writes `/opt/discom/shared/.env` with strong random secrets (never committed) |
| `deploy/linux/deploy.sh`, `rollback.sh`, `backup.sh`, `lib.sh` | the server-side release logic |
| `deploy/linux/nginx/discom.conf.example` | host nginx: TLS, WebSocket upgrade, streaming |
| `.gitattributes`, `.gitignore` | LF for everything executed on Linux (CRLF from Windows would break the scripts); secrets/keys/dumps ignored |

Security fix included: the main UI image no longer bakes the demo password into the public JavaScript bundle (`VITE_DEMO_PASSWORD` is empty unless you set it; demo hints default to off).

## 2. Create the Git repository

The project is currently a plain folder (no `.git`). From `D:\Google Drive\RFP\APEPDCL\setup`:

```powershell
git init -b main
git config core.autocrlf false          # .gitattributes already forces LF where it matters
git add -A
git status --short | more               # sanity: no node_modules, no .env, no *.dump
git commit -m "Initial import: DISCOM platform + simulator"
git remote add origin <your-git-url>
git push -u origin main
git checkout -b develop; git push -u origin develop
```
* Branch model used by the pipeline: **`develop` → staging**, **`main` → production (with manual approval)**, any other branch → build + test only.
* **Do not keep the working copy inside Google Drive** if you can avoid it: `.git` holds thousands of small files that Drive will sync, and a sync client can lock files mid-commit. Clone to e.g. `C:\src\discom` and treat the Drive copy as an archive. (`node_modules`, venvs and databases are already kept outside the tree.)
* Never commit `.env` files or keys (the pipeline's *Secret scan* stage fails the build if it finds one).

## 3. Prepare the Linux server (once per environment)

Any recent Debian/Ubuntu/RHEL-family server with **≥ 4 vCPU, ≥ 8 GB RAM, ≥ 40 GB disk** (estimates, not measured under Docker; the 14-day history alone is ~1.1 M simulator rows + ~0.5 M main rows).

1. **Docker Engine + Compose v2 (≥ 2.20, needed for `up --wait`)** — install from <https://docs.docker.com/engine/install/> and `sudo systemctl enable --now docker` (containers use `restart: unless-stopped`, so they come back after a reboot).
2. **Deploy user + layout:**
   ```bash
   sudo adduser --disabled-password --gecos '' deploy
   sudo usermod -aG docker deploy
   sudo bash deploy/linux/prepare-server.sh --owner deploy
   ```
   The repository is not on a brand-new server yet, so the first time copy the scripts over from your workstation and run them from there
   (they only need `lib.sh` next to them): `scp -r deploy/linux <you>@<server>:~/discom-linux`, then `sudo bash ~/discom-linux/prepare-server.sh --owner deploy`
   and (as `deploy`) `bash ~/discom-linux/generate-env.sh …` below. Every later release carries its own copy under `/opt/discom/releases/<tag>/deploy/linux/`.
3. **Runtime config & secrets (as `deploy`):**
   ```bash
   bash deploy/linux/generate-env.sh --domain discom.example.com --sim-domain sim.discom.example.com \
        --image-prefix registry.example.com/discom          # omit --image-prefix for build mode
   ```
   Creates `/opt/discom/shared/.env` (mode 600) with random Postgres/MQTT/JWT/API-key secrets and a random password for the 8 seeded users (**read `SEED_DEFAULT_PASSWORD` from that file for the first login, then change it in the app**) and a separate random `SIM_SEED_PASSWORD` for the simulator portal users (until this change they were hard-coded to a public default). Postgres, MQTT and Redis are bound to `127.0.0.1` only (`INFRA_BIND`), the apps too (`APP_BIND`) — only nginx is public.
4. **TLS reverse proxy:** install nginx, copy `deploy/linux/nginx/discom.conf.example` to `/etc/nginx/sites-available/discom.conf`, replace the host names, get certificates (`certbot certonly --webroot …`), `nginx -t && systemctl reload nginx`. Restrict the simulator host (allow-list or basic auth) — it is a demo/test tool.
5. **Firewall:** allow only 22 (from your admin range), 80 and 443. `ufw allow 80,443/tcp` (Docker publishes the loopback ports only, so they are not reachable even if you forget).
6. **Registry mode only:** on the server run `docker login registry.example.com` once as `deploy` with a **read-only/pull** token (stored in `~deploy/.docker/config.json`).
7. **SSH from Jenkins:** append the Jenkins deploy **public** key to `~deploy/.ssh/authorized_keys`; on the Jenkins agent add the server to `known_hosts` (`ssh-keyscan -H discom.example.com >> ~jenkins/.ssh/known_hosts`) — the pipeline uses `StrictHostKeyChecking=accept-new`, tighten to `yes` once known.

## 4. Configure Jenkins

**Agent:** a Linux node with label **`docker`** that has the Docker CLI + Compose v2 on a *real host* (not Docker-in-Docker: the compose file bind-mounts `deploy/` from the workspace, which breaks if the daemon is on another host), plus `git`, `bash`, `python3` (and `python3-venv` for the optional E2E). The `jenkins` user must be in the `docker` group.

**Plugins:** Pipeline, Git, Credentials Binding, SSH Agent, Timestamper (the *Mailer* plugin only if you want e-mail notices).

**Credentials** (Manage Jenkins → Credentials):

| ID (default) | Type | Content |
|---|---|---|
| `discom-deploy-staging` | SSH Username with private key | key authorised for `deploy@<staging-host>` |
| `discom-deploy-production` | SSH Username with private key | key authorised for `deploy@<production-host>` (use a different key) |
| `discom-registry` | Username with password | registry push credentials (registry mode only) |

Runtime secrets are **not** in Jenkins — they live only in `/opt/discom/shared/.env` on each server.

**Environment variables** (Manage Jenkins → System → Global properties, or per folder/job); all optional:

| Variable | Example / default | Meaning |
|---|---|---|
| `REGISTRY_PREFIX` | `registry.example.com/discom` | set ⇒ **pull mode** (images are pushed there, the server pulls). Empty ⇒ **build mode** (server builds from the uploaded source; no registry needed, but the image is built a second time on the server) |
| `DEPLOY_HOST_STAGING`, `DEPLOY_HOST_PRODUCTION` | `stg.example.com` | server host names |
| `DEPLOY_USER` / `DEPLOY_DIR` | `deploy` / `/opt/discom` | |
| `SSH_CREDENTIALS_STAGING/PRODUCTION`, `REGISTRY_CREDENTIALS_ID` | see table above | override credential ids |
| `PROD_APPROVERS` | `release-managers,alice` | who may click *Deploy to production* (empty = anyone with job access) |
| `VITE_TILE_URL` | OSM default | map tile server baked into the UI image (use an internal tile server for air-gapped sites) |
| `NOTIFY_EMAIL` | `ops@example.com` | success/failure mail |

**Job:** *New Item → Multibranch Pipeline* → Branch source: your Git URL (+ credentials) → Build configuration: *by Jenkinsfile*, path `Jenkinsfile`. Add a webhook from the Git host to `https://<jenkins>/multibranch-webhook-trigger/invoke?token=…` (or `…/github-webhook/`), or enable periodic scan as a fallback. (The pipeline uses `checkout scm`, so use *Pipeline script from SCM*, not an inline script.)

## 5. What the pipeline does

| # | Stage | Detail |
|---|---|---|
| 1 | **Prepare** | image tag `<sha8>-<build#>`; deploy target from branch (or the `DEPLOY_ENV` parameter); validates every value that reaches a shell command |
| 2 | **Validate** (parallel) | `docker compose config` for the CI and example env files · `bash -n` on all scripts, `py_compile` on the smoke test, **CRLF detector** · **secret scan** (private keys, committed `.env`) |
| 3 | **Build images** | `docker compose build --pull` with **production build args** (the UI image bakes map-tile URL / demo hints at build time, so it is never built with CI settings) |
| 4 | **CI stack smoke test** | a real first start on loopback ports 13000/13001/18000/18001: empty DB → `alembic upgrade head` → seed → simulator network → master sync → live telemetry; then `smoke.py` (health, logins, **asset counts equal the simulator's**, fresh feeder telemetry, UI proxies, **outbound publish acked *and* found in the receiver**). Logs archived; stack torn down |
| 5 | *Full E2E* (optional, `RUN_FULL_E2E`) | the 7 demo workflows against a stack with 14-day history (~35 min). The A1–A20 acceptance file and the empty-DB sweep need direct DB/source access and run only on the local stack |
| 6 | **Push images** | pull mode only; logs in to the registry with `discom-registry`, pushes the 4 tags |
| 7 | **Approve production** | `input` gate (up to 2 h), restricted to `PROD_APPROVERS` |
| 8 | **Deploy** | `git archive HEAD` → `ssh` upload to `/opt/discom/releases/<tag>` → `deploy.sh --tag <tag> --mode pull|build` |

`deploy.sh`: lock → pre-deploy backup (both DBs, custom format, 14-day retention) → atomic `current` symlink switch → `compose pull` / `build` → `up -d --wait` (every service healthy) → `smoke.py` on the server → on success prune old releases (keeps 5) and images older than 30 days. **Any failed step re-activates the previous release and exits non-zero.**

## 6. First deployment (staging)

1. Do §2–§4. Push `develop`. Watch the build: stages 1–4 prove the images build and the stack works on the Jenkins host.
2. Stage *Deploy* uploads the release and runs `deploy.sh`. **First start on a new server takes a while**: image pull/build, then the simulator generates its network and history, then the main app's master sync (~1 min) and **14-day backfill (~15 min on the development machine; runs in the background)**. The health gate and smoke test do **not** wait for the backfill; dashboards/forecasts fill in as it completes.
3. Open `https://<domain>`; sign in as `sysadmin` with the `SEED_DEFAULT_PASSWORD` from `/opt/discom/shared/.env`; change the password; check *Integration* shows the connectors connected.
4. Re-run the job: the second deploy exercises backup → switch → healthy → smoke, and the rollback path if you break something on purpose (e.g. push a commit whose backend fails to start).

## 7. Operating it

```bash
cd /opt/discom/current
docker compose -p discom --env-file /opt/discom/shared/.env -f docker-compose.yml ps          # status (IMAGE_TAG: export it from `cat ../shared/deploy_state`)
docker compose -p discom --env-file /opt/discom/shared/.env -f docker-compose.yml logs -f --tail=200 main-backend
```
* **Rollback:** `bash /opt/discom/current/deploy/linux/rollback.sh` (previous release) or `--tag <tag>`. It restarts the previous *images* against the **already-migrated** database — migrations are forward-only. If a migration itself must be undone, restore the pre-deploy dump:
  ```bash
  ls /opt/discom/backups/                                  # discom_main_<stamp>.dump, discom_sim_<stamp>.dump
  docker compose -p discom --env-file /opt/discom/shared/.env -f /opt/discom/current/docker-compose.yml stop main-backend
  docker compose -p discom --env-file /opt/discom/shared/.env -f /opt/discom/current/docker-compose.yml exec -T postgres \
      pg_restore -U postgres -d discom_main --clean --if-exists < /opt/discom/backups/discom_main_<stamp>.dump
  # start the services again on the release that matches the dump (it restarts main-backend and re-runs the health + smoke checks):
  bash /opt/discom/current/deploy/linux/rollback.sh --tag <release-tag-that-matches-the-dump>
  ```
  Restores are a manual, attended operation: **do a restore drill on staging before you need it.**
* **Backups:** `backup.sh` runs before every deploy; add a nightly cron as well: `0 2 * * * DISCOM_HOME=/opt/discom bash /opt/discom/current/deploy/linux/backup.sh >>/opt/discom/backups/backup.log 2>&1`. Copy `/opt/discom/backups` off the server (the dumps contain all data). Generated reports live in the `reports` volume and are *not* in the dumps.
* **Rotating a secret:** edit `/opt/discom/shared/.env`, then re-run the last deploy's `deploy.sh` (`--skip-backup` if you just backed up). Rotating `POSTGRES_PASSWORD` also requires `ALTER ROLE` inside the database — it is only read at first initialisation.
* **Disk:** old releases and images are pruned by `deploy.sh`; the databases and `pgdata` volume grow with telemetry — watch free space.
* **Re-seeding / wiping everything** (destructive!): `docker compose -p discom … down -v` removes volumes (all data). Never done by the pipeline.

## 8. Security checklist

- [ ] `.env` only on the server (mode 600), random secrets from `generate-env.sh`; nothing sensitive in Jenkins job config or the repo.
- [ ] Change the seeded users' password after first login; create real users and disable the demo accounts you do not need (Admin → Users).
- [ ] TLS everywhere via the host nginx; HSTS on; no plain HTTP except the redirect.
- [ ] Only 80/443 open; Postgres/MQTT/Redis stay on loopback; the simulator host is restricted (allow-list/basic auth) — or do not deploy the simulator publicly.
- [ ] `VITE_DEMO_HINTS=false` and `VITE_DEMO_PASSWORD` empty (defaults) — these end up in a public bundle.
- [ ] Separate SSH keys for staging and production; production deploys require approval by named people; `known_hosts` pinned (`StrictHostKeyChecking=yes`).
- [ ] Registry: private, pull-only token on the server, push credentials only in Jenkins.
- [ ] Back up `/opt/discom/backups` off-box and test a restore.
- [ ] The `timescale/timescaledb-ha` and other base images are pulled from public registries: pin digests or mirror them if your policy requires.

## 9. Expect to adjust on the first run (not yet executed anywhere)

| Likely issue | Where to look |
|---|---|
| Jenkins agent label / user not in `docker` group / Compose < 2.20 (`--wait-timeout` unknown) | stage *Validate → Compose file* output |
| Docker-in-Docker agent: bind mounts of `deploy/` fail | run on a host agent (§4) |
| `timescale/timescaledb-ha` data path / init-script behaviour differs from what the compose file assumes (`/home/postgres/pgdata`, `/docker-entrypoint-initdb.d`) | `docker compose logs postgres` in the CI stack artifacts |
| Mosquitto password file / healthcheck | CI artifact `ci-stack-logs.txt` |
| `pull` mode: server cannot pull (`docker login` missing) | `deploy.sh` message "could not pull images" |
| Smoke test fails on first start because the simulator is still generating history | raise `SMOKE_TIMEOUT` (env, seconds) in `deploy.sh`'s environment; the stage already allows 15 min |
| `alembic upgrade head` on the full Docker path | verified only on an empty database locally; the CI stack stage is the first real test of the container CMD |
| Declarative Jenkinsfile syntax/semantics | only structurally checked; Jenkins' *Replay* / *Declarative Linter* will report precisely |

If a deploy fails after switching release, `deploy.sh` has already rolled back — read its output first, then `docker compose … logs`.
