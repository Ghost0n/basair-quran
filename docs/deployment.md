# Deployment (Contabo VPS)

Q-Basair runs in production on **one Contabo VPS** with Docker Compose, at
**https://basairquran.com**. GitHub builds and scans the images and deploys them
over SSH; the server only pulls images and runs them. This guide goes from a
fresh server to a running, backed-up site, then covers daily operations.

Contents:
[Overview](#overview) ·
[What you need](#what-you-need) ·
[1. Prepare the server](#1-prepare-the-server) ·
[2. DNS](#2-dns) ·
[3. GitHub settings](#3-github-settings) ·
[4. Production settings](#4-production-settings) ·
[5. First deploy](#5-first-deploy) ·
[6. HTTPS](#6-https) ·
[Keycloak](#keycloak) ·
[Releasing](#releasing) ·
[Deploy tags (data jobs)](#deploy-tags-data-jobs) ·
[Preparing the recitations](#preparing-the-recitations-one-recording-per-surah) ·
[Rollback](#rollback) ·
[Backups](#backups) ·
[Code quality and security scans](#code-quality-and-security-scans) ·
[Cloudflare](#cloudflare) ·
[Operations](#operations) ·
[Troubleshooting](#troubleshooting)

## Overview

```text
 pull request ──► CI (.github/workflows/ci.yml)
                  tests · web + app builds · offline-engine parity · nginx/compose checks
                  api, web + keycloak Docker images (built and scanned, not pushed)
                  Trivy (dependencies, secrets, Dockerfiles) · Sonar (when configured)

 merge to main ──► Release (.github/workflows/release.yml)
                  build api, web + keycloak images ─► Trivy image scan ─► push to GHCR
                  ─► rsync deploy files ─► ssh: deploy/server/deploy.sh --tag <commit>

 Contabo VPS  /srv/q-basair  (user `deploy`)
   nginx :80/:443 ──► web (Next.js) ──► api (FastAPI) ◄── worker (moderation batches)
     │                                    │
     ├─ auth.<domain> ──► keycloak ◄───────┘ (internal: http://keycloak:8080)
     │                       └──► keycloak-db (PostgreSQL)
     └─ static: data/recitations          └─ data/: quran.db, translations.db, auth.db,
                                              app_data.db, cache.db, offline/,
                                              recitations/
```

| Piece | Where |
|---|---|
| Stack | `docker-compose.yml` — `nginx` (the only public entrypoint), `web`, `api`, `worker`, `certbot` (on demand), and with the `keycloak` profile `keycloak` + `keycloak-db` ([Keycloak](#keycloak)) |
| Images | `ghcr.io/qbasair/basair-quran-api:<commit>`, `…-web:<commit>` and `…-keycloak:<commit>` (also `:latest`) |
| nginx | `deploy/nginx/` — HTTP and HTTPS site templates, rate limits, the API cache, security headers (`Cross-Origin-Resource-Policy: same-origin`, except the prepared recitations and the brand images `icon-192/icon-512/apple-touch-icon/og-image.png`, which other sites and mail clients embed, such as the logo in email signatures) |
| Server scripts | `deploy/server/setup.sh` (once), `deploy.sh` (each release, rollback), `tls.sh` (certificate), `backup.sh` (nightly) |
| Settings | `/srv/q-basair/.env.production` on the server (template: `.env.production.example`) |
| Generated data | `/srv/q-basair/data/` — never in git, rebuilt by the deploy's data jobs |

The server keeps **no git checkout**. Each release copies the files the stack
and its data jobs read (the compose file, `deploy/`, `scripts/`, the Quran
source data in `data/`, the interface dictionaries) and pulls the images built
for that commit. Nothing is built on the server.

## What you need

- **A Contabo Cloud VPS** with Ubuntu 24.04. Cloud VPS 20 (6 vCPU, 12 GB RAM,
  200 GB NVMe) is comfortable; Cloud VPS 10 (4 vCPU, 8 GB, 150 GB NVMe) works
  without all recitations prepared. Disk: ~5 GB for the stack and its data,
  plus the prepared recitations (~8 GB for the configured reciters, ~70 GB for
  all of them).
- **The domain** `basairquran.com`, with access to its DNS.
- **GitHub**: admin on the repository (environments, secrets, variables).
- Optional: **Cloudflare** in front ([Cloudflare](#cloudflare)), and
  **SonarQube Cloud** or a **SonarQube** server ([scans](#code-quality-and-security-scans)).

## 1. Prepare the server

Order the VPS with **Ubuntu 24.04** and your SSH key. Then, on your computer:

1. Create the key the release workflow logs in with (no passphrase; it is only
   for deploys):

   ```bash
   ssh-keygen -t ed25519 -N "" -C "github-deploy@basairquran" -f ./basair-deploy
   ```

2. Run the preparation script on the server as root, with that key's public
   half and your own key (from a bash shell; on Windows, Git Bash):

   ```bash
   scp deploy/server/setup.sh root@<server-ip>:
   ssh root@<server-ip> "bash setup.sh --ssh-key '$(cat basair-deploy.pub)' --admin-key '$(cat ~/.ssh/id_ed25519.pub)'"
   ```

   The whole remote command is one quoted string: ssh joins its arguments
   with spaces and the server's shell splits them again, so an unquoted key
   would arrive cut at its first space.

   It updates the system (with automatic security updates and fail2ban),
   installs Docker and the Compose plugin, creates the **`deploy`** user (in the
   `docker` group, key login only), creates `/srv/q-basair`, turns off password
   and root SSH logins, opens only 22/80/443 (ufw), adds a 4 GB swap file, caps
   logs, and installs the cron jobs (certificate renewal 03:17, backup 02:42).
   It is safe to run again. **From now on log in as `deploy`**: root login is off.

3. Record the server's host key for GitHub (it pins it; a changed key stops the
   deploy instead of trusting a stranger):

   ```bash
   ssh-keyscan -t ed25519,rsa <server-ip> > known_hosts.txt
   ```

## 2. DNS

Point the domain at the server:

| Record | Name | Value |
|---|---|---|
| A | `basairquran.com` | the VPS IPv4 |
| AAAA | `basairquran.com` | the VPS IPv6 (Contabo gives one) |
| CNAME (optional) | `www` | `basairquran.com` (then set `QBASAIR_TLS_WWW=1`) |
| A | `auth.basairquran.com` | the VPS IPv4 — Keycloak's sign-in pages (`QBASAIR_AUTH_DOMAIN`) |
| AAAA | `auth.basairquran.com` | the VPS IPv6 |

With Cloudflare, create the same records there ([Cloudflare](#cloudflare)).
Check: `dig +short basairquran.com` and `dig +short auth.basairquran.com`
return the server's address.

## 3. GitHub settings

**Settings → Environments → New environment `production`** (add yourself as a
required reviewer if every release should wait for a click). Its secrets:

| Secret | Value |
|---|---|
| `DEPLOY_HOST` | the server's IP (or a DNS name that is not proxied by a CDN) |
| `DEPLOY_USER` | `deploy` |
| `DEPLOY_PORT` | `22` (or your SSH port) |
| `DEPLOY_SSH_KEY` | the private key `basair-deploy`: the whole file, `-----BEGIN…` and `-----END…` lines included. It must have no passphrase (the workflow can't type one): `ssh-keygen -p -f basair-deploy` removes one |
| `DEPLOY_KNOWN_HOSTS` | the content of `known_hosts.txt` |

**Settings → Secrets and variables → Actions → Variables** (repository):

| Variable | Value | Used by |
|---|---|---|
| `QBASAIR_PUBLIC_DOMAIN` | `basairquran.com` | release (site URL baked into the web, outside check) |
| `QBASAIR_IMAGE_PREFIX` | leave unset: `ghcr.io/<repository owner>/basair-quran`, lowercased, follows the repository | release |
| `NEXT_PUBLIC_AUTH_ENABLED` | `1` (default) | web image build |
| `QBASAIR_REMOTE_ORIGIN` | `https://basairquran.com` | the iPhone/Android builds (`mobile.yml`): the server the app talks to |
| `QBASAIR_SITE_URL` | `https://basairquran.com` | the app builds |
| `SONAR_*` | see [scans](#code-quality-and-security-scans) | CI |

The images go to GitHub Container Registry as private packages of this
repository; the deploy logs the server in with the run's own short-lived
token, so no registry password is stored on the server.

## 4. Production settings

As `deploy` on the server:

```bash
cd /srv/q-basair
# The template arrives with the first deploy; to prepare it before, copy it from your checkout:
#   scp .env.production.example deploy@<server-ip>:/srv/q-basair/
cp .env.production.example .env.production
chmod 600 .env.production
nano .env.production
```

Fill in at least the values marked `CHANGE`:

- `QBASAIR_SESSION_SECRET` — `openssl rand -hex 48` (the stack refuses to start without it);
  readers' AI keys kept on their account are encrypted with a key derived from it, unless
  `QBASAIR_AI_KEYS_SECRET` is set (optional; changing either later means readers enter their
  keys again);
- `CERTBOT_EMAIL` — for Let's Encrypt's expiry notices;
- the SMTP settings, for password-reset emails (optional);
- `OLLAMA_API_KEY` — the server's own model for Basair's default AI and community moderation (optional);
- the Keycloak section ([Keycloak](#keycloak)): `QBASAIR_OIDC_CLIENT_SECRET`
  (`openssl rand -hex 32`), `KC_DB_PASSWORD` and `KC_BOOTSTRAP_ADMIN_PASSWORD`
  (`openssl rand -hex 24` each), and `KC_SMTP_PASSWORD` — the mailbox password,
  without which new accounts can't confirm their email.

Start from the template, not from a local settings file: a local copy brings
`localhost` addresses and `QBASAIR_ENABLE_TLS=0`. If you edit the file on
Windows, save it as UTF-8 without BOM and with LF line ends. Then check it:

```bash
./deploy/server/check-env.sh
```

It names the problems (setting names and line numbers, never values): a byte
order mark, CRLF line ends, a line that isn't `NAME=value`, a local or
non-HTTPS public address, a missing Keycloak setting, an issuer that doesn't
match `QBASAIR_AUTH_DOMAIN`. Every deploy runs it first and stops, with
nothing changed, on an error.

The file is the only place for production secrets. It is never committed and
is included in the nightly backup. Each deploy also writes four values into
it (`QBASAIR_IMAGE_TAG`, `QBASAIR_COMMIT_SHA`, `QBASAIR_RUN_UID`,
`QBASAIR_RUN_GID`), so a plain `docker compose --env-file .env.production up -d`
by hand runs the live release as the deploy does.

## 5. First deploy

On GitHub: **Actions → Release → Run workflow** on `main`, with the data jobs
the first start needs:

- `jobs`: `rebuild-db` (the Quran database with the Madani page layout). Add
  `prepare-recitations` to start
  preparing the recitations as well ([below](#preparing-the-recitations-one-recording-per-surah)).

The run builds and scans the three images, pushes them, copies the deploy files to
`/srv/q-basair` and runs `deploy/server/deploy.sh`. It starts the stack, builds
the databases, waits for `/api/ready` to report the commit, then starts in the
background what takes long: `translations.db` and the app's offline packs
(QuranEnc / Tanzil, tens of minutes) and the shared recitation-duration cache.

Until the certificate exists nginx serves plain HTTP, so the run's last step
("Check from outside") may only warn. Next step: HTTPS.

## 6. HTTPS

As `deploy`, once DNS points at the server and the stack is up:

```bash
cd /srv/q-basair
./deploy/server/tls.sh issue
```

It checks the settings first (`check-env.sh`, and `QBASAIR_ENABLE_TLS=1`,
without which nginx never serves HTTPS). certbot answers Let's Encrypt's
HTTP-01 challenge through nginx on port 80, writes the certificates to
`/srv/q-basair/letsencrypt/` — one for the site, and one for
`QBASAIR_AUTH_DOMAIN` when it is set — then nginx is recreated on its HTTPS
configuration (HTTP then redirects; HSTS is on) and the script checks that
both names answer over HTTPS. The daily cron runs
`tls.sh renew`, which renews within 30 days of expiry and reloads nginx. Check:
`curl -I https://basairquran.com`, `curl -I https://auth.basairquran.com/realms/qbasair`
and `tail /var/log/qbasair-tls.log`.

The first administrator: with Keycloak, see [Keycloak](#keycloak) → "The first
administrator". With local accounts (`QBASAIR_AUTH_PROVIDER=local`):

```bash
docker compose --env-file .env.production exec api python scripts/manage_users.py create --email you@example.org
```

## Keycloak

Sign-in runs on Keycloak (`docs/keycloak.md`) when `.env.production` has
`COMPOSE_PROFILES=keycloak` and `QBASAIR_AUTH_PROVIDER=keycloak` (the
template's default). The profile adds two services:

| Service | What |
|---|---|
| `keycloak` | `…-keycloak:<commit>` (`Dockerfile.keycloak`): Keycloak 26.8.2 with the `qbasair` theme and the email-code extension, built for PostgreSQL. Public at `https://<QBASAIR_AUTH_DOMAIN>` through nginx; the API reaches it on the internal network (`QBASAIR_OIDC_INTERNAL_URL=http://keycloak:8080`) |
| `keycloak-db` | PostgreSQL 17, volume `keycloak-db`, on a network only Keycloak joins |

**The realm.** Each deploy renders `keycloak/import/qbasair-realm.json` (mode
600) from `.env.production` with the release's own `scripts/keycloak_realm.py`
(the one-off `keycloak-realm` service, no network). Keycloak imports it **on
its first start only** — a realm that exists is left alone. Two things a
later settings change must reach are re-applied by every deploy
(`keycloak_realm.py --sync`): the web client's addresses, from
`QBASAIR_PUBLIC_URL` (redirect URI, root and home URLs, web origin, logout
redirect), and each sign-in provider's own `prompt`. Other changes (SMTP, a
new provider, the client secret) are made in the admin console, or by
deleting the realm there and restarting Keycloak, which imports the current
file again (this deletes every account in it).

**The admin console** is never public: nginx answers 404 for `/admin` and
`/realms/master` on the auth domain. Keycloak listens on the server's
loopback, `127.0.0.1:8180`; open it through an SSH tunnel:

```bash
ssh -L 8180:127.0.0.1:8180 deploy@<server-ip>
# then, on your computer: http://localhost:8180/admin/
```

Sign in with `KC_BOOTSTRAP_ADMIN_USERNAME` / `KC_BOOTSTRAP_ADMIN_PASSWORD`.
The first deploy also points the `master` realm's front-end address at the
tunnel address (`KC_HOSTNAME_ADMIN`, default `http://localhost:8180`), which
the console needs to load; it is done once (`.deploy/keycloak-console`).
To change the bootstrap password (master realm → Users → admin →
Credentials), write the new one into `KC_BOOTSTRAP_ADMIN_PASSWORD` as well:
Keycloak only reads that value when the master realm is created, but each
deploy signs in with it, inside the container, to re-apply the realm's
addresses. With a stale value the deploy only warns that it could not.

**The first administrator.** Create your account on the site (sign up, then
the 6-digit code from the email). In the console: realm `qbasair` → Users →
your account → Role mapping → Assign role → `admin`. Sign out of the site and
in again: roles are copied from Keycloak at every sign-in. Moderators are then
appointed from the site's panel (it adds the 2FA step itself).

**Sign-in providers** (Google, Facebook): register the redirect address
`https://auth.basairquran.com/realms/qbasair/broker/<google|facebook>/endpoint`
with the provider, then add the provider in the console (realm `qbasair` →
Identity providers), or set `KC_GOOGLE_*` / `KC_FACEBOOK_*` before
Keycloak's first start. Sign in with Apple is not in the image yet. In the
console:

- the "Redirect URI" the form shows is the tunnel's (`http://localhost:8180/…`):
  register the public one above with the provider;
- a browser's password manager may fill "Client ID" and "Client Secret" with
  the console's login: clear both before pasting the provider's values;
- set the settings the realm file gives a provider: Trust Email on, First
  login flow override `qb first broker login`, Sync mode `Import`, and for
  Google, Prompt `select_account` (the next deploy sets that one too). With an
  empty prompt, Keycloak passes the site's `prompt=create` («New account») on,
  and Google refuses it.

Add `KC_GOOGLE_*` / `KC_FACEBOOK_*` to `.env.production` too, so a re-imported
realm keeps the provider.

**Resources**: Keycloak 1 GB / 1 CPU, its database 256 MB / 0.5 CPU
(`QBASAIR_KEYCLOAK_*` in `.env.production`).

**Local accounts instead**: `QBASAIR_AUTH_PROVIDER=local` and an empty
`COMPOSE_PROFILES`; the auth domain is then unused.

## Releasing

Merging to `main` releases: CI must be green on the pull request, then the
Release workflow builds, scans, pushes and deploys that commit. A release:

1. builds `api`, `web` and `keycloak` on GitHub's runners (the web with the production
   `NEXT_PUBLIC_*` values, which are baked in at build time);
2. scans each image with **Trivy** — a CRITICAL or HIGH vulnerability with a
   fix available stops the release before anything is pushed;
3. pushes `…-api:<commit>`, `…-web:<commit>`, `…-keycloak:<commit>` and `:latest` to GHCR;
4. copies the deploy files to the server (never deleting anything there);
5. runs `deploy.sh --tag <commit> --jobs <tags>`: pulls (an interrupted
   download is tried again, up to 5 times), restarts on the new
   images, reloads nginx (so it looks up the new containers' addresses),
   runs the blocking data jobs, waits up to 5 minutes for
   `/api/ready` to report `{"db": true, "commit": "<commit>"}` and for the
   home page to load through nginx — **if they don't, the previous release is
   started again and the run fails**;
6. starts the long data jobs in the background, removes the images of older
   releases (keeping the previous one for rollback), and checks the site from
   outside: `/api/ready` and the home page (a 5xx page fails the run).

Without deploy tags a release takes a few minutes and only swaps the images.

## Deploy tags (data jobs)

Put a tag in the **merge commit message** on `main` (or in the `jobs` input
of a manual run) when generated data must be rebuilt:

| Tag | When | What runs |
|---|---|---|
| `[rebuild-db]` | `scripts/build_db.py`, `build_mushaf_layout.py`, `build_morphology.py` or Quran source data changed | `quran.db` + the Madani layout tables, API restarted, API cache emptied; then the offline packs (background) |
| `[rebuild-translations]` | `scripts/build_translations.py` or `translation_sources.json` changed | `translations.db` downloaded afresh (Tanzil too), then the offline packs (background) |
| `[prefill-recitation]` | the reciter catalogue changed | the shared verse-duration cache, `data/cache.db` (background, resumable) |
| `[prepare-recitations]` | `scripts/build_recitations.py` or `recitation_sources.json` changed, or to prepare more reciters | one recording per surah (background, resumable — below) |

Missing data is built without a tag: `translations.db`, the offline packs and
`cache.db` are started in the background whenever they don't exist.

Every release also checks the translations, as QuranEnc asks ("take the latest
version before each release"): one request for QuranEnc's catalogue, then a
download of the full file of each translation whose version changed, and only
those. When one changed, the offline packs are rebuilt after it.

```text
release: [develop-12] - Publie develop [rebuild-db] [prepare-recitations]
```

## Preparing the recitations (one recording per surah)

Reciting sounds seamless — no pause between verses — when a surah plays from
**one recording** with its verse timings (`docs/recitation-audio.md`). The
server prepares those recordings once, into `data/recitations/` (never
committed), and nginx serves them as static files with year-long caching.
Until a surah is prepared, the player takes the same recording straight from
Quran.com or mp3quran.net for the reciters they carry
(`apps/web/features/recitation/direct-source.ts`), so preparing is about
serving the audio from our own server (and CDN), at a steady 64 kbps, for
every reciter — including those only everyayah.com has.

**What it needs**

- A release on the server (the `/api/recitations` routes, the nginx location
  and the `data/recitations` mount are part of the stack).
- Disk: about 0.5–0.6 GB per reciter for all 114 surahs — ~8 GB for the
  configured reciters, ~70 GB for every mp3quran timed read. Check `df -h /srv` first.
- Outbound HTTPS to `api.qurancdn.com`, `download.quranicaudio.com`,
  `www.mp3quran.net`, `cdn.mp3quran.net` (and its `serverN.` hosts) and
  `everyayah.com`.
- `ffmpeg`: in the API image already.

**Which reciters** — `QBASAIR_PREPARE_RECITERS` in `.env.production`:

| Value | Prepares |
|---|---|
| `configured` (default) | the reciters listed in `scripts/recitation_sources.json` |
| `all` | those, plus every other timed mp3quran read (118 reciters, every riwāyah) |
| `alafasy,husary` | only these ids |

**Running it**

1. Release with `[prepare-recitations]` in the merge commit message, or run the
   Release workflow by hand with `jobs` = `prepare-recitations`. The deploy
   starts `scripts/build_recitations.py` in a detached container and finishes
   without waiting for it.
2. Follow it on the server:

   ```bash
   cd /srv/q-basair
   docker ps --filter "label=com.docker.compose.service=api"      # the preparation is a second api container
   docker logs -f <container-id>                                   # surah by surah, a summary every 25
   ls data/recitations/                                            # one folder per reciter, catalog.json
   du -sh data/recitations
   ```

3. Check it from outside once a reciter has surahs:

   ```bash
   curl -s https://basairquran.com/api/reciters | jq '.[] | {id, prepared: (.surahs | length)}'
   curl -sI https://basairquran.com/api/recitations/audio/alafasy/001.mp3 | head -5
   ```

It is **resumable**: surahs already prepared are kept and skipped, so a stopped
run (a reboot, a full disk) continues with the next release that carries the
tag — or by hand, without a release:

```bash
cd /srv/q-basair
docker compose --env-file .env.production run -d --rm api \
  python scripts/build_recitations.py --reciters configured        # or all, or a list of ids
docker compose --env-file .env.production run --rm api \
  python scripts/build_recitations.py --reciters alafasy --surahs 1,112-114   # a quick check
```

New surahs are picked up without restarting anything: the script rewrites
`catalog.json` every 25 surahs and at the end, the API re-reads it when it
changes, and the app asks `/api/reciters` again. To start over for one
reciter, delete its folder in `data/recitations/` and run it again.

## Rollback

The previous release's images stay on the server. Any of:

- **On the server** (fastest, no GitHub needed):

  ```bash
  cd /srv/q-basair
  ./deploy/server/deploy.sh --rollback        # the release before the current one
  ./deploy/server/deploy.sh --tag <commit>    # any release whose images are on the server or in GHCR
  ./deploy/server/deploy.sh --tag <commit> --prefix ghcr.io/ghost0n/basair-quran
                                              # a release published before a move to another owner
  cat .deploy/history                         # what was deployed, when
  ```

- **From GitHub**: Actions → Release → Run workflow, `image_tag` = the commit to
  go back to (its images are in GHCR; nothing is rebuilt).
- **Fix forward**: revert the bad merge on `main`; the revert releases as usual.

A rollback doesn't undo data jobs: if a release rebuilt `quran.db` with a new
schema, roll back with `jobs` = `rebuild-db` so the old code gets its database.
User data (`auth.db`, `app_data.db`) is never rebuilt — for it, see backups.

## Moving the repository to another owner

The repository moved from the personal account `Ghost0n` to the organization
`qbasair` on 2026-12-30 (to give a collaborator the Admin role, which a
personal account doesn't have: it has a single owner). The notes below hold
for that move and any later one. Settings → Danger Zone → Transfer moves
it; issues, pull requests, releases, secrets, deploy keys and the repository's
settings go with it, and old links and git remotes redirect (check the
`production` environment and the rulesets afterwards). The repository is
public, so a free organization keeps branch protection, rulesets and the
`production` environment's rules.

What does not move:

- **The container images.** A package belongs to an account: the releases so far
  stay at `ghcr.io/ghost0n/basair-quran-*` (public, still pullable), and the
  repository's token can only publish under the new owner's name. The release
  workflow therefore publishes to `ghcr.io/<owner>/basair-quran` from the
  repository's own address, and passes it to `deploy.sh --prefix`; the server
  keeps each release's address in `.deploy/prefix.<sha>`, so a rollback across
  the move still pulls the earlier images. A manual run with `image_tag` lets
  the server choose (the release's kept address, else `.env.production`'s);
  for an older release add `--prefix ghcr.io/ghost0n/basair-quran` on the server.
  The repository variable `QBASAIR_IMAGE_PREFIX`, if set, overrides all this:
  delete it.
- **GitHub Apps installed on the personal account** (Claude, SonarCloud…):
  install them on the organization too, for this repository.
- **SonarCloud**: the project belongs to the personal SonarCloud organization
  (`SONAR_PROJECT_KEY`, default `ghost0n_q-basair`); re-bind or re-import it
  under the new organization and set the variable, if Sonar is in use.
- **The CLA check** skips the owner's own pull requests by name as well
  (`Ghost0n`): in an organization GitHub reports the owner as a MEMBER.

After the move, update the links that name the old address (they redirect, but
should say the new one): `apps/web/lib/site.ts` (`SOURCE_URL`), `README.md`,
`.github/ISSUE_TEMPLATE/config.yml`, `.env.production.example`, the defaults in
`docker-compose.yml` and `deploy.sh` (`DEFAULT_PREFIX`), and this guide (done
for `qbasair`). `CLA.md` names the maintainer by the repository's address: a
change there is the maintainer's decision. On the server nothing needs editing:
the first release after the move writes the new address into `.env.production`.

## Removing the former research corpus (once)

The research agent no longer reads any corpus or index (it answers from the
Quran alone). A server set up before that change may still hold the old
corpus and its index; delete them once, after the release that removed them
is live:

```bash
cd /srv/q-basair
rm -rf data/research_sources data/research_agent.db data/research_agent.db-shm data/research_agent.db-wal
```

Older backup archives may also contain `research_agent.db`; they expire after
`QBASAIR_BACKUP_RETENTION_DAYS`, or can be deleted by hand.

## Backups

`deploy/server/backup.sh` runs nightly at 02:42 (cron from `setup.sh`):
consistent SQLite copies of `auth.db` and `app_data.db` (accounts and
everything readers saved), `.env.production`, and with the `keycloak` profile
a `pg_dump` of Keycloak's database (`keycloak.dump`: its accounts, passwords
and links), in
`/srv/q-basair/backups/<timestamp>.tar.gz`, kept 14 days
(`QBASAIR_BACKUP_RETENTION_DAYS`). Everything else in `data/` is regenerated
by the deploy.

**Off the server** (recommended — the server's disk is a single point of
failure): install `rclone` for the `deploy` user, configure a remote (e.g.
Cloudflare R2 or Backblaze B2: `rclone config`), and set
`QBASAIR_BACKUP_RCLONE_REMOTE=<remote>:<bucket>` in `.env.production`; each
archive is then copied there too. Contabo's own snapshot feature is a useful
extra for the whole disk.

**Restore**:

```bash
cd /srv/q-basair
docker compose --env-file .env.production stop api worker
tar -xzf backups/<timestamp>.tar.gz -C /tmp
cp /tmp/<timestamp>/auth.db /tmp/<timestamp>/app_data.db data/
docker compose --env-file .env.production start api worker
```

Keycloak's database, from the same archive:

```bash
docker compose --env-file .env.production stop keycloak
docker compose --env-file .env.production exec -T keycloak-db \
  pg_restore -U keycloak -d keycloak --clean --if-exists < /tmp/<timestamp>/keycloak.dump
docker compose --env-file .env.production start keycloak
```

Check `tail /var/log/qbasair-backup.log` now and then; try a restore on a copy
once in a while.

## Code quality and security scans

**Trivy** (no account needed) runs in two places:

- CI's **Security scan** job scans the repository on every pull request: known
  vulnerabilities in `pnpm-lock.yaml` and `requirements*.txt`, secrets
  committed by mistake, and misconfigurations in the Dockerfiles. It fails on a
  CRITICAL or HIGH finding that has a fix; the full report (every severity) is
  kept as the run's `trivy-report` artifact.
- The **Release** workflow scans each built image (OS packages and libraries)
  with the same rule before pushing it.

Each image upgrades its OS packages when it is built (`apt-get upgrade`;
Keycloak's UBI 9 micro through a `dnf upgrade` stage). The workflows pass the
build day as `OS_PATCH_DATE`, so that layer is rebuilt at least once a day
instead of coming from the layer cache with older packages (a fix published
after the day's first build reaches the images the next day).

A finding that can't be fixed yet and is accepted goes in `.trivyignore`, one
ID per line, with the reason and when to look again. Fix rather than ignore:
most findings go away by upgrading the dependency or the base image.

**Sonar** (code quality, bugs, code smells, security hotspots, backend
coverage) runs in CI's **Code quality (Sonar)** job once `SONAR_TOKEN` is set;
until then it is skipped (green). Either service works:

- **SonarQube Cloud** (sonarcloud.io, nothing to host; the free plan covers
  private projects up to 50,000 lines): import the repository, turn off
  "Automatic Analysis" (CI analyses), then set the secret `SONAR_TOKEN` and the
  variables `SONAR_ORGANIZATION` and `SONAR_PROJECT_KEY` (as shown by Sonar).
- **Self-hosted SonarQube** (Community Build; it needs 2–4 GB of RAM for its
  search engine — run it on another machine than production, or on a larger
  VPS): create the project and a token, then set the secret `SONAR_TOKEN` and
  the variables `SONAR_HOST_URL` (e.g. `https://sonar.example.org`) and
  `SONAR_PROJECT_KEY`.

What is analysed: `sonar-project.properties`. Set the variable
`SONAR_QUALITY_GATE_WAIT=true` to make CI fail when the quality gate fails.

## Cloudflare

Optional and recommended (`docs/production-platform-plan.md`): DNS, CDN, DDoS
protection and TLS at the edge, and caching of the cacheable API responses
(`docs/caching.md`).

1. Add `basairquran.com` to Cloudflare and use its name servers at the registrar.
2. Create the A/AAAA records of [DNS](#2-dns), **proxied** (orange cloud).
3. SSL/TLS mode **Full (strict)** — the origin keeps its Let's Encrypt
   certificate. HTTP-01 renewal works through Cloudflare.
4. In `.env.production`: `QBASAIR_CDN_TRUSTED_RANGES` = Cloudflare's IPv4 and
   IPv6 ranges (cloudflare.com/ips), comma-separated, and
   `QBASAIR_CDN_REAL_IP_HEADER=CF-Connecting-IP`, so rate limits and logs see
   the visitor, not Cloudflare. Then restart nginx:
   `docker compose --env-file .env.production up -d nginx`.
5. A cache rule for `/api/*` that respects the origin's `Cache-Control`
   (`docs/caching.md` → "Putting a CDN in front").
6. `DEPLOY_HOST` must stay the server's IP (SSH doesn't go through Cloudflare's proxy).

Ports 80/443 can then be limited to Cloudflare's ranges. Docker publishes
them through its own firewall chain, before ufw: restrict them in the
`DOCKER-USER` chain (or Contabo's firewall in the customer panel), not ufw.

## Operations

```bash
cd /srv/q-basair
alias dc='docker compose --env-file .env.production'

dc ps                                  # services and health
dc logs -f --tail=200 api              # also: web, worker, nginx, keycloak
dc exec api python scripts/manage_users.py list
dc restart web                         # one service
cat .deploy/current .deploy/history    # what is deployed
df -h /srv && du -sh data/*            # disk
```

- **System updates** install automatically (unattended-upgrades); reboot when
  `/var/run/reboot-required` exists — the stack restarts on its own
  (`restart: unless-stopped`).
- **Settings changes**: edit `.env.production`, then
  `./deploy/server/check-env.sh && dc up -d` (each deploy keeps the release
  tag, the commit and the deploy user's uid in the file, so this recreates the
  same release with the new settings). A plain `dc restart` keeps the old
  settings. Keycloak's realm only takes the web client's addresses and the
  providers' prompt at the next deploy ([Keycloak](#keycloak)).
- **Resources**: the `QBASAIR_*_MEM_LIMIT` / `*_CPUS` values in
  `.env.production` cap each service; `docker stats` shows the real use.
- **Monitoring**: point an uptime check (e.g. UptimeRobot, Better Stack) at
  `https://basairquran.com/api/ready`, which answers 503 when the database is
  not readable, **and** at `https://basairquran.com/`: the pages come from
  another container (web), so the API can be up while every page is a 502.

## Troubleshooting

| Symptom | Look at |
|---|---|
| Every page answers `502 Bad Gateway` while `/api/ready` works, and nginx logs `connect() failed (111: Connection refused) while connecting to upstream` | nginx still sends pages to web's old container address (it resolves names when it loads its config). `dc restart nginx` fixes it at once. Since Q-Basair-project-thread-2fdptq every deploy reloads nginx and checks the home page, after this broke the 26 December release. |
| Release fails at "Deploy" with "did not become ready" | the run's log (the last `/api/ready` answer), then on the server `dc logs api`. The previous release was put back. |
| `/api/offline/manifest.json` answers 404, and the app finds no translations or packs to download | the background pack build failed. Before Q-Basair-131 it died on `No module named 'src'` (the release doesn't copy `src/`; the job now also reads the image's `/app`). The next deploy rebuilds it while the manifest is missing. To see a failure, run it in the foreground: `dc run --rm -v "$PWD:/repo" -w /repo -e PYTHONPATH=/repo:/app api python scripts/build_offline_packs.py --output data/offline` |
| …and the last answer is nginx's `301 Moved Permanently` | the check asked over plain HTTP while TLS is on: `deploy.sh` from before Q-Basair-129 picked HTTPS only if it could read `letsencrypt/live/` (root-only). Fixed: it asks over HTTPS first. |
| Release fails at the image scan | the Trivy table in the run: upgrade the package (or base image); accept only with a reason in `.trivyignore` |
| `Permission denied (publickey)` in the run | `DEPLOY_SSH_KEY` is the whole private key, **without a passphrase** (`ssh-keygen -p -f basair-deploy`, then paste it again); its public half is in `~deploy/.ssh/authorized_keys` (`ssh-keygen -l -f` on both sides shows the same fingerprint); `DEPLOY_USER` is `deploy` |
| "What to deploy" fails with `Bad job list:` (nothing after it) on a commit with no deploy tag | the release workflow from before Q-Basair-128 (its check sent an empty list to `grep`); fixed, so rerun the Release workflow from `main` |
| The deploy stops on `ERROR:` lines from `check-env.sh`, or Compose says `unexpected character … in variable name` | the named lines of `.env.production`: a byte order mark (save as UTF-8 without BOM), CRLF (`sed -i 's/\r$//' .env.production`), a stray line, or local addresses from a test copy |
| The API is unhealthy after a `dc up -d` by hand | a deploy older than this check didn't write the deploy user's uid into `.env.production`, so Compose ran the API as uid 1000: `QBASAIR_RUN_UID="$(id -u)" QBASAIR_RUN_GID="$(id -g)" QBASAIR_COMMIT_SHA="$(cat .deploy/current)" dc up -d` (the next deploy writes them) |
| `Host key verification failed` | the server was reinstalled: refresh `DEPLOY_KNOWN_HOSTS` (`ssh-keyscan`) |
| `failed to copy: … connection reset by peer` then `could not pull the images of <commit> after 5 tries` | the server's link to GHCR kept dropping; nothing was restarted, the running release is untouched. Rerun the deploy job (the images are already in GHCR) |
| `denied` when pulling from ghcr.io | the packages `basair-quran-api` / `basair-quran-web` / `basair-quran-keycloak` must stay linked to this repository (Packages → package settings → "Manage Actions access") |
| `denied` when pushing to ghcr.io after the repository moved | the repository variable `QBASAIR_IMAGE_PREFIX` still names the old owner: delete it (see "Moving the repository to another owner") |
| The site shows a 502 | `dc ps` — a service still starting (the API builds `quran.db` on first start) or unhealthy (`dc logs`) |
| A certificate warning | `ls letsencrypt/live/basairquran.com/`; `./deploy/server/tls.sh issue`; with Cloudflare, SSL mode Full (strict) |
| `tls.sh issue` fails | DNS not pointing here yet (`dig +short basairquran.com`, and the auth domain), or port 80 blocked |
| Port 443 refuses (`ERR_CONNECTION_REFUSED`, `SSL_ERROR_SYSCALL`) though the certificates exist | `QBASAIR_ENABLE_TLS=1` in `.env.production`, then `./deploy/server/tls.sh issue` again (it keeps the certificates and recreates nginx); `dc logs nginx` must say "starting HTTPS config" |
| Sign-in shows a 502 | Keycloak still starting (a minute or two) or unhealthy: `dc ps keycloak`, `dc logs keycloak` |
| "WARNING: Keycloak is not healthy" in the deploy | `dc logs keycloak keycloak-db` — often a changed `KC_DB_PASSWORD`: PostgreSQL keeps the one it was created with |
| Keycloak's sign-in page says "Invalid parameter: redirect_uri" | the realm still has the addresses of its first start: fix `QBASAIR_PUBLIC_URL` and deploy again (re-applied), or set them in the console (realm `qbasair` → Clients → `qbasair-web`) |
| Google says "Error 400: invalid_request — Invalid prompt: create" | the Google provider has no prompt of its own: console → Identity providers → google → Prompt `select_account` (each deploy sets it) |
| The console's Email tab says "configure an e-mail address for the current user ()" | the empty brackets mean the console didn't find the signed-in admin in this realm: test the SMTP settings from the `master` realm's Email tab, or with a real sign-up (the 6-digit code) |
| The deploy warns it could not sign in to Keycloak | `KC_BOOTSTRAP_ADMIN_PASSWORD` no longer matches the console's admin password: write the current one in `.env.production` |
| The admin console spins on "Loading" | open it at `http://localhost:8180` through the tunnel; if the deploy warned it could not set the console's address, `rm .deploy/keycloak-console` and redeploy once Keycloak is healthy |
| The disk fills up | `du -sh data/* backups docker` — recitations (`data/recitations`), old backups, `docker system df` |
