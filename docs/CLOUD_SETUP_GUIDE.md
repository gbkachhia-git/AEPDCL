# Cloud setup guide — from zero to a running system

**Goal:** the platform (`https://discom.<your-domain>`) and the simulator portal (`https://sim.<your-domain>`) running on **one Linux VM** in a cloud (AWS, Azure or Google Cloud — the steps are the same except §2–§3), with TLS, backups and one-command updates/rollback.

> **Read first — honesty about status.** This stack has been run natively on a Windows machine (57/57 end-to-end tests) but **the Docker images and `docker-compose.yml` have never been built or run anywhere**, and the deployment scripts have never run on Linux. Expect to fix one or two small things on the first cloud run; §11 lists the likely ones. Do the first run on a cheap test VM before you rely on it.

Total time: about **1.5–2 hours** the first time, of which ~25–40 minutes is unattended (image build and first start).

## 0. What you need before you start
| Need | Notes |
|---|---|
| A cloud account with billing enabled | AWS, Azure or Google Cloud |
| A Git host account | GitHub / GitLab / Bitbucket (a **private** repository) |
| A domain name you can edit DNS for (recommended) | needed for HTTPS; without one you can still test over plain HTTP on the VM's IP (§8, option B) |
| Your Windows PC with Git and OpenSSH | Windows 10/11 include `ssh`; install Git from <https://git-scm.com> |
| The project folder | `D:\Google Drive\RFP\APEPDCL\setup` |

**Data location:** this is utility data. Choose an **India region** unless your policy says otherwise — AWS `ap-south-1` (Mumbai) / `ap-south-2` (Hyderabad), Azure `Central India` / `South India`, Google Cloud `asia-south1` (Mumbai) / `asia-south2` (Delhi) — and check whether your organisation requires a government-empanelled cloud.

## 1. Put the code in a Git repository (on your PC)
```powershell
cd "D:\Google Drive\RFP\APEPDCL\setup"
git init -b main
git config core.autocrlf false
git add -A
git status --short | more          # check: no node_modules, no .env, no *.dump
git commit -m "Initial import: DISCOM platform + simulator"
```
Create an **empty private** repository on your Git host (no README), then:
```powershell
git remote add origin git@github.com:<your-org>/<your-repo>.git     # or the HTTPS URL
git push -u origin main
```
(A dry run on a copy of the project gave 872 files / 2.5 MiB with no secrets and Linux-safe line endings.)

## 2. Create the VM
**Recommended size (an estimate — not measured under Docker):** **4 vCPU, 16 GB RAM, 100 GB SSD**, **Ubuntu Server 24.04 LTS (or 22.04)**. 8 GB RAM is the bare minimum; use 16 GB for headroom. The disk holds Docker images (the Timescale/PostGIS database image is large), the databases (14 days of history ≈ 1.6 million rows) and backups.

| | AWS | Azure | Google Cloud |
|---|---|---|---|
| Service | EC2 → Launch instance | Virtual machines → Create | Compute Engine → Create instance |
| Image | Ubuntu Server 24.04 LTS | Ubuntu Server 24.04 LTS | Ubuntu 24.04 LTS (boot disk) |
| Size | `m6i.xlarge` (4 vCPU/16 GiB) | `Standard_D4s_v5` | `e2-standard-4` |
| Disk | 100 GiB `gp3` | 100 GiB Premium SSD | 100 GB balanced persistent disk |
| Login | create a key pair, download the `.pem` | SSH public-key auth, download the `.pem` | add your SSH public key, or use browser SSH |
| Default user | `ubuntu` | the admin name you chose | your Google username |
| Firewall | Security group inbound: **22 from "My IP" only**, **80** and **443** from anywhere | NSG inbound: **22 from your IP**, **80**, **443** | tick *Allow HTTP* and *Allow HTTPS*; restrict SSH to your IP in VPC firewall rules |

Then give the VM a **fixed public IP** so DNS keeps working after a restart: AWS **Elastic IP** (allocate → associate), Azure **Public IP → Static**, Google **External IP → Reserve static address**.

**Do not open** 5432 (Postgres), 1883/9001 (MQTT), 6379 or 3000/3001/8000/8001 — the scripts bind those to the VM's loopback only; only nginx (80/443) is public.

## 3. Point your domain at it
Create two DNS **A records** to the static IP (at your registrar, Route 53, Azure DNS or Cloud DNS):
```
discom.example.com       A   <static-ip>
sim.discom.example.com   A   <static-ip>
```
Check from your PC: `nslookup discom.example.com` (it can take minutes to hours to propagate).

## 4. Connect to the VM
```powershell
ssh -i C:\keys\discom.pem ubuntu@<static-ip>        # AWS; use your own user name on Azure/GCP
```
If Windows says the key file permissions are too open: `icacls C:\keys\discom.pem /inheritance:r /grant:r "$($env:USERNAME):R"`.

Update the system and install the basics:
```bash
sudo apt-get update && sudo apt-get -y upgrade
sudo apt-get install -y git python3 nginx certbot python3-certbot-nginx
```

## 5. Install Docker (official method, Ubuntu)
> **Check your OS first: `cat /etc/os-release`.** The block below is for **Ubuntu**. On **Debian** (for example a Google Cloud "Debian 13 trixie" image) the repository must be Docker's *Debian* one — replace `linux/ubuntu` with `linux/debian` in both URLs and use `$VERSION_CODENAME` (not `UBUNTU_CODENAME`). Using the Ubuntu URL on Debian fails with `404 … does not have a Release file`. On Debian also run `sudo apt-get install -y cloud-guest-utils` before growing a disk with `growpart`.

```bash
sudo apt-get install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}") stable" | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker
docker compose version          # must be 2.20 or newer (the deploy script uses `up --wait`)
```

## 6. Create the deploy user and fetch the code
```bash
sudo adduser --disabled-password --gecos '' deploy
sudo usermod -aG docker deploy
sudo -iu deploy                                            # from here on you are the 'deploy' user
ssh-keygen -t ed25519 -C discom-deploy -N "" -f ~/.ssh/id_ed25519
cat ~/.ssh/id_ed25519.pub                                  # copy this line
```
Add that public key to your repository as a **read-only deploy key** (GitHub: *Settings → Deploy keys → Add*; GitLab: *Settings → Repository → Deploy keys*). Then:
```bash
git clone --branch main git@github.com:<your-org>/<your-repo>.git ~/discom-src
```
(Using HTTPS instead? Clone with a read-only personal access token.)

## 7. Prepare the server and create the secrets
```bash
exit                                                        # back to the admin user (needs sudo)
sudo bash /home/deploy/discom-src/deploy/linux/prepare-server.sh --owner deploy
sudo -iu deploy
bash ~/discom-src/deploy/linux/generate-env.sh --domain discom.example.com --sim-domain sim.discom.example.com
```
`generate-env.sh` writes `/opt/discom/shared/.env` (mode 600) with **random** database, MQTT, JWT and API-key secrets and a random password for the 8 seeded users. Nothing sensitive is in Git. Look at the password once, in your terminal only:
```bash
grep '^SEED_DEFAULT_PASSWORD=' /opt/discom/shared/.env
```
> No domain yet? Use `--domain test.invalid` and follow §8 option B (HTTP on the IP). Same-origin requests do not need the CORS setting.

## 8. Deploy (first start)
Make the cloned folder the first release and run the deploy script. Run it in the background so a dropped SSH connection cannot kill it:
```bash
mv ~/discom-src /opt/discom/releases/r1
nohup bash /opt/discom/releases/r1/deploy/linux/deploy.sh --tag r1 --mode build > /opt/discom/deploy-r1.log 2>&1 &
tail -f /opt/discom/deploy-r1.log                          # Ctrl+C stops watching, not the deploy
```
What happens (estimates): image build 10–20 min → Postgres/Mosquitto start → simulator generates its network and history → both backends healthy → **smoke test** (logins, asset counts equal the simulator's, live telemetry, UI proxies, an outbound insight acknowledged **and** stored by the receiver). It ends with `DEPLOY OK`. The main app then back-fills 14 days of history in the background (~15 minutes on my development machine); dashboards and forecasts fill in as it finishes — the deploy does **not** wait for it.

If a step fails, the script rolls back (on the very first deploy there is nothing to roll back to — read the log and `docker compose logs`, §11).

Useful commands afterwards (as `deploy`):
```bash
cd /opt/discom/current
export IMAGE_TAG=$(grep '^current_tag=' /opt/discom/shared/deploy_state | cut -d= -f2)
docker compose -p discom --env-file /opt/discom/shared/.env ps
docker compose -p discom --env-file /opt/discom/shared/.env logs -f --tail=200 main-backend
```

## 9. Make it reachable: nginx and HTTPS
Back as the admin user:

**Option A — with a domain (HTTPS).** Create `/etc/nginx/sites-available/discom.conf`:
```nginx
map $http_upgrade $connection_upgrade { default upgrade; '' close; }

server {
    listen 80;
    server_name discom.example.com;
    client_max_body_size 50m;
    location / {
        proxy_pass http://127.0.0.1:3000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_read_timeout 3600s;
        proxy_buffering off;
    }
}
server {
    listen 80;
    server_name sim.discom.example.com;
    location / {
        proxy_pass http://127.0.0.1:3001;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_read_timeout 3600s;
    }
}
```
```bash
sudo ln -s /etc/nginx/sites-available/discom.conf /etc/nginx/sites-enabled/discom.conf
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d discom.example.com -d sim.discom.example.com      # issues certificates and enables the HTTPS redirect
```
(The fully hardened version with HSTS and the simulator allow-list is `deploy/linux/nginx/discom.conf.example`.) **Restrict the simulator host** (IP allow-list or basic auth) — it is a demo/test tool and can drive scenarios and switching on the simulator.

**Option B — quick test without a domain (plain HTTP).** Use the first `server` block only, with `server_name _;` and `proxy_pass http://127.0.0.1:3000;`; browse to `http://<static-ip>`. Use this for testing only (passwords travel unencrypted).

## 10. First login and checks
1. Open `https://discom.example.com`, sign in as **`sysadmin`** with `SEED_DEFAULT_PASSWORD`; **change the password** (user menu) straight away. Other seeded users: `discomadmin`, `operator`, `engineer`, `gisengineer`, `assetmgr`, `viewer`, `analyst`.
2. *Integration* → the SCADA, GIS, AMI/MDMS and OMS connectors should show connected; *Dashboard* shows 10 substations, 50 feeders, 200 DTs, 2,000 meters.
3. `https://sim.discom.example.com` → simulator portal (users `simadmin`, `simoperator`, `simviewer`; password = `SIM_SEED_PASSWORD` in `/opt/discom/shared/.env`, random per server). It can run scenarios and switching, so keep it restricted (§9).
4. Open `/gis` and `/alerts`; in the simulator start a *Transformer Overloading* scenario, watch the main app react, then stop it.

## 11. If something fails
| Symptom | Likely cause / fix |
|---|---|
| `docker compose version` older than 2.20 | install the `docker-compose-plugin` from Docker's repo (§5) |
| "permission denied … docker.sock" | `deploy` is not in the `docker` group — `sudo usermod -aG docker deploy`, log in again |
| Image build fails (network / rate limit) | Docker Hub rate limits: `docker login` with a free account; check outbound internet |
| `postgres` unhealthy, or init script errors | `docker compose … logs postgres`. The compose file assumes the `timescale/timescaledb-ha:pg16` image's paths (`/home/postgres/pgdata`, `/docker-entrypoint-initdb.d`) — **never verified**; if it differs, switch the image to `postgis/postgis:16-3.4` and the volume to `/var/lib/postgresql/data` (the apps run without Timescale) |
| `mosquitto` unhealthy | `docker compose … logs mosquitto` (password-file ownership was fixed in review, never run) |
| `main-backend` loops on start | `logs main-backend`: this is the first real run of `alembic upgrade head` inside the container |
| Smoke test times out | the simulator is still generating data — re-run with a longer wait: `SMOKE_TIMEOUT=1800 bash …/deploy.sh --tag r1 --mode build` |
| Browser shows the nginx default page | the default site is still enabled — `sudo rm /etc/nginx/sites-enabled/default` |
| Live updates / Copilot stream stop after a while | WebSocket headers or `proxy_buffering` missing in nginx (see §9) |
| Map is blank | no outbound access to OpenStreetMap tiles — set `VITE_TILE_URL` to an internal tile server and redeploy |
| E-mail alerts do nothing | cloud providers block outbound port 25; use an SMTP relay on 587 and fill `SMTP_*` in `.env` |

## 12. Operate it
* **Update:** push to Git, then on the VM as `deploy`: `git clone --branch main <repo> /opt/discom/releases/r2 && bash /opt/discom/releases/r2/deploy/linux/deploy.sh --tag r2 --mode build`. It backs up the databases, switches, health-checks, smoke-tests and **rolls back automatically** on failure. Manual rollback: `bash /opt/discom/current/deploy/linux/rollback.sh`. Automate the whole thing with Jenkins: `docs/JENKINS_DEPLOYMENT.md`.
* **Backups:** the script writes dumps to `/opt/discom/backups` before every deploy; add a nightly cron (`crontab -e` as `deploy`): `0 2 * * * DISCOM_HOME=/opt/discom bash /opt/discom/current/deploy/linux/backup.sh >> /opt/discom/backups/backup.log 2>&1`. **Copy them off the VM** to cloud object storage (`aws s3 sync /opt/discom/backups s3://<bucket>/discom/`, `az storage blob upload-batch`, or `gcloud storage rsync`) and also enable the provider's disk snapshots. Practise a restore (`docs/JENKINS_DEPLOYMENT.md` §7) before you need one.
* **Cost control:** stopping the VM stops compute charges, not the disk or static IP. Everything restarts by itself (`restart: unless-stopped`).
* **Security:** SSH only from your IP (or use the provider's session manager instead of an open port 22); keep `.env` private (mode 600); change the seeded passwords; keep the simulator host restricted; apply OS updates monthly; the checklist is in `docs/JENKINS_DEPLOYMENT.md` §8.
* **Managed alternatives (not covered):** a managed PostgreSQL (RDS / Azure Database / Cloud SQL) or container services would mean changing `DATABASE_URL` and creating the roles the init script makes (`discom_ro`); TimescaleDB is not offered by the big providers' managed Postgres, but the apps work without it.
