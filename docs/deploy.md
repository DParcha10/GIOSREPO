# Deploying Tiepoint

Tiepoint runs as one container: the FastAPI backend, which also serves the built web app.
It keeps its database, uploads and caches on disk and runs background jobs (the drone job
queue, the alert scheduler) inside the same process. So it needs a machine that stays on and
keeps its files. Serverless hosts don't fit (see "Why not Vercel for the backend" below).

## Which free host

| Option | Cost | Stays on | Keeps files | RAM | Notes |
| --- | --- | --- | --- | --- | --- |
| **Oracle Cloud Always Free (Arm VM)** | free | yes | yes (200 GB) | 12 GB on 2 OCPU | Best fit. Sign-up asks for a card to check identity. |
| Your own computer + Tailscale Funnel | free | while it's on | yes | yours | Good for demos, and already how the NodeODM node runs. |
| Render free web service (`render.yaml`) | free | sleeps after ~15 min idle | no, files are lost on every restart | 512 MB | Fine for a quick look, not for real use. |
| Vercel | free | n/a | n/a | n/a | Front end only. |

Oracle's Always Free Arm allowance was cut in mid-2026 to **2 OCPU and 12 GB RAM in total**
(it used to be 4 and 24). Oracle's community forum has many reports of older 4 OCPU / 24 GB
free VMs being disabled when the new limit was enforced, so create the VM at 2 OCPU / 12 GB or
less. Block storage stays at 200 GB. Oracle may also reclaim an Always Free VM that sits almost completely idle for
a week, so keep it doing something (the app's own background jobs usually count, and a weekly
login to check on it is cheap insurance).

An idle Tiepoint container uses about 330 MB of RAM. The image is about 1.1 GB.

## Oracle Cloud (recommended)

1. Create an Oracle Cloud account and, in the console, **Compute > Instances > Create instance**.
   - Image: Ubuntu 24.04. Shape: **VM.Standard.A1.Flex** (Ampere Arm), **2 OCPU and 12 GB, no more**
     (the whole free allowance; anything larger is not free).
   - Create it in your home region (the one picked at sign-up): free Arm VMs only run there.
   - Add your SSH public key. Keep the default 50 GB boot volume or raise it.
   - If the region says it's out of Arm capacity, try another availability domain or retry later.
2. SSH in and install Docker and git:

   ```bash
   sudo apt-get update && sudo apt-get install -y git
   curl -fsSL https://get.docker.com | sudo sh
   sudo usermod -aG docker $USER && newgrp docker
   ```

3. Get the code and set the secrets:

   ```bash
   git clone https://github.com/DParcha10/GIOSREPO.git tiepoint && cd tiepoint
   cp .env.example .env
   python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # paste into JWT_SECRET
   nano .env                                                        # JWT_SECRET, GIOS_ADMIN_PASSWORD, ...
   ```

4. Start it:

   ```bash
   docker compose up -d --build
   docker compose ps          # wait for "healthy"
   curl -s localhost:8000/health
   ```

   It listens on `127.0.0.1:8000` only. Publish it one of two ways:

   **A. Tailscale Funnel (no domain, no open ports).** Same tool as the NodeODM node.

   ```bash
   curl -fsSL https://tailscale.com/install.sh | sh
   sudo tailscale up
   sudo tailscale funnel --bg 8000
   tailscale funnel status    # shows the https://<vm-name>.<tailnet>.ts.net address
   ```

   **B. Your own domain with automatic HTTPS (Caddy).** Point the domain's A record at the VM's
   public IP, set `TIEPOINT_DOMAIN` in `.env`, then open ports 80 and 443 in two places:
   the VCN security list in the Oracle console (Ingress rules, TCP 80 and 443 from 0.0.0.0/0),
   and the VM's own firewall:

   ```bash
   sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
   sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
   sudo netfilter-persistent save
   docker compose --profile https up -d
   ```

5. Sign in at the public address as `admin` with `GIOS_ADMIN_PASSWORD`.

### Drone processing

Keep the NodeODM node on your Mac, as in `docs/drone-processing.md`, and put its Funnel address
and token in `GIOS_NODEODM_URL` and `GIOS_NODEODM_TOKEN`. ODM needs far more memory than the
web app, and 12 GB on the free VM is tight for large flights.

To run a node on the VM anyway: set `NODEODM_TOKEN` and `GIOS_NODEODM_TOKEN` to the same random
value, `GIOS_NODEODM_URL=http://nodeodm:3000`, and start with `docker compose --profile odm up -d`.

### Updating

```bash
git pull
docker compose up -d --build
docker image prune -f
```

The database and uploads live in Docker volumes, so rebuilding keeps them.

### Backups

```bash
for v in tiepoint-data tiepoint-app-data; do
  docker run --rm -v tiepoint_$v:/from -v "$PWD":/to alpine tar czf /to/$v-$(date +%F).tgz -C /from .
done
```

Copy the `.tgz` files somewhere off the VM. To restore, stop the stack and untar back into the
same volumes.

### Logs

```bash
docker compose logs -f tiepoint
```

## Your own computer

The same `docker compose up -d --build` works on a Mac with Docker Desktop. Publish with
`tailscale funnel --bg 8000`. It's online only while the computer is on and awake.

## Render (quick trial)

`render.yaml` deploys the same Dockerfile on Render's free plan: New > Blueprint, pick the repo
and branch, and enter `GIOS_ADMIN_PASSWORD`. The service sleeps when idle (the first visit after
that takes a while) and starts from an empty disk after every restart or deploy, so accounts,
uploads and processed jobs don't survive.

## Vercel: front end only

### Why not Vercel for the backend

The earlier `gios-backend` Vercel deploy failed because the Python packages came to 542 MB against
Vercel's 500 MB limit. Even after this repo's slimming, the core geospatial stack (GDAL through
rasterio and pyogrio, numpy, scipy, pandas) installs to about 640 MB, and Vercel Functions also
have no lasting disk and no long-running background workers, which the job queue and scheduler
need. That project can't work as it stands.

### Options for the web app

- **Simplest:** use the address of the backend itself. It already serves the web app at `/`.
- **Keep Vercel for the web app:** create a Vercel project from this repo with
  **Root Directory = `gios-react`**, then change the two `destination` addresses in
  `gios-react/vercel.json` from `https://tiepoint-api.onrender.com` to the backend's public
  address. The web app then calls `/api/...` on its own domain and Vercel forwards it to the backend.
  Large drone photo uploads go through that forwarding too. If they fail there, upload from
  the backend's own address instead.

The current `gios-react` Vercel project still builds from the older repository, and its build
setting points the API at `localhost`, so it can't reach a real backend until it's pointed at this
repo or rebuilt with the new `vercel.json`.

## Checks that run on every pull request

`.github/workflows/ci.yml` runs the backend tests and the web app's lint and build on every pull
request. `.github/workflows/docker.yml` runs only when the Dockerfile, compose file or
requirements change: it builds the image, starts it and checks `/health`, the web app and that the
API requires a login, and builds the Arm image the Oracle VM uses. Both fit comfortably in
GitHub's free Actions minutes (the repo is public, so standard runners are free).

## Dependencies

- `requirements.txt`: what the server needs to run.
- `requirements-ai.txt`: the assistant's optional chat and web-search providers
  (`WITH_AI=true` in `.env` builds them into the image). Without them the assistant uses its
  built-in rules and says so.
- `requirements-dev.txt`: adds pytest.
- `requirements.lock`: exact versions for Linux and macOS, Python 3.11. The Docker image and CI
  install from it. After editing `requirements.txt`, regenerate it with

  ```bash
  uv pip compile requirements.txt --universal --python-version 3.11 -o requirements.lock
  ```

  CI fails if the lock no longer satisfies `requirements.txt`.
