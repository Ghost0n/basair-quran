#!/usr/bin/env bash
#
# Deploys one release of Q-Basair on the server (docs/deployment.md). The
# release workflow runs it over SSH after copying the deploy files here; run
# it by hand to redeploy or roll back:
#
#   cd /srv/q-basair
#   ./deploy/server/deploy.sh --tag <commit-sha>            # that release's images
#   ./deploy/server/deploy.sh --rollback                     # the release before the current one
#   ./deploy/server/deploy.sh --tag <sha> --jobs rebuild-db  # plus a data job
#   ./deploy/server/deploy.sh --tag <sha> --prefix ghcr.io/<owner>/basair-quran
#                                    # images published under another address
#
# Image address (QBASAIR_IMAGE_PREFIX): the workflow passes --prefix with the
# address it pushed to, ghcr.io/<repository owner>/basair-quran, which changes
# if the repository moves to another owner. Each release's address is kept in
# .deploy/prefix.<sha>, so a rollback across such a move pulls the earlier
# release from where it was published. Without --prefix: the release's kept
# address, else .env.production's (the last release's), else the default.
#
# Steps: pull the images tagged <sha> from GHCR, restart the stack on them
# (and reload nginx, so it finds the new containers), run the data jobs asked
# for, then wait for /api/ready to report that commit and the home page to load.
# If the new release doesn't become ready, the previous one is put back.
#
# Data jobs (--jobs, comma-separated; the workflow passes the deploy tags
# found in the merge commit's message — AGENTS.md → "Deploy tags"):
#   rebuild-db            quran.db + the Madani layout tables, then restart the API
#   rebuild-translations  translations.db downloaded afresh (Tanzil too), then the
#                         app's offline packs (background)
#   prefill-recitation    the shared verse-duration cache (background)
#   prepare-recitations   one recording per surah (background, resumable;
#                         QBASAIR_PREPARE_RECITERS in .env.production)
# Missing generated data is built without asking: translations.db, the
# offline packs and the duration cache. Every release also checks QuranEnc's
# translation versions (one catalogue request; only a changed translation is
# downloaded, as its full file), and rebuilds the packs when one changed.
#
# With COMPOSE_PROFILES=keycloak in .env.production (docs/keycloak.md →
# "Production"), the release's Keycloak image runs too: the realm «qbasair» is
# rendered from .env.production into keycloak/import/ before it starts, and
# imported on Keycloak's first start (an existing realm is left as it is).

set -euo pipefail

cd "$(dirname "$0")/../.."
APP_DIR="$(pwd)"
ENV_FILE="${APP_DIR}/.env.production"
STATE_DIR="${APP_DIR}/.deploy"
TAG=""
JOBS=""
PREFIX=""
DEFAULT_PREFIX="ghcr.io/ghost0n/basair-quran"
ROLLBACK=0
READY_TIMEOUT=300

usage() { sed -n '2,/^[^#]/p' "$0" | grep '^#' | sed 's/^# \{0,1\}//'; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --tag) TAG="${2:-}"; shift 2 ;;
    --jobs) JOBS="${2:-}"; shift 2 ;;
    --prefix) PREFIX="${2:-}"; shift 2 ;;
    --rollback) ROLLBACK=1; shift ;;
    --ready-timeout) READY_TIMEOUT="${2:-300}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 1 ;;
  esac
done

log() { printf '[deploy %s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
fail() { log "ERROR: $*"; exit 1; }

[[ -f "${ENV_FILE}" ]] || fail "${ENV_FILE} is missing (copy .env.production.example, fill it in)."
mkdir -p "${STATE_DIR}" data data/recitations letsencrypt certbot-webroot backups

CURRENT="$(cat "${STATE_DIR}/current" 2>/dev/null || true)"
PREVIOUS="$(cat "${STATE_DIR}/previous" 2>/dev/null || true)"
if [[ "${ROLLBACK}" == "1" ]]; then
  [[ -n "${PREVIOUS}" ]] || fail "no previous release recorded in ${STATE_DIR}/previous."
  TAG="${PREVIOUS}"
  log "rolling back from ${CURRENT:-?} to ${TAG}"
fi
[[ -n "${TAG}" ]] || fail "--tag <commit-sha> (or --rollback) is required."
[[ "${PREFIX}" =~ ^[a-z0-9./_-]*$ ]] || fail "--prefix: not an image address: ${PREFIX}"

compose() {
  QBASAIR_IMAGE_PREFIX="$(release_prefix "$1")" QBASAIR_IMAGE_TAG="$1" QBASAIR_COMMIT_SHA="$1" QBASAIR_RUN_UID="$(id -u)" QBASAIR_RUN_GID="$(id -g)" \
    docker compose --env-file "${ENV_FILE}" "${@:2}"
}

has_job() { [[ ",${JOBS}," == *",$1,"* ]]; }

env_value() { grep -E "^$1=" "${ENV_FILE}" | tail -1 | cut -d= -f2- || true; }

# A value without its quotes or spaces.
env_bare() { env_value "$1" | tr -d "\"' "; }

# Where a release's images were published (see "Image address" above).
env_prefix() { local value; value="$(env_bare QBASAIR_IMAGE_PREFIX)"; echo "${value:-${DEFAULT_PREFIX}}"; }
release_prefix() { cat "${STATE_DIR}/prefix.$1" 2>/dev/null || env_prefix; }

keycloak_enabled() { [[ ",$(env_bare COMPOSE_PROFILES)," == *",keycloak,"* ]]; }

# The settings, checked before anything changes: the file's form (BOM, CRLF),
# local addresses left from a test copy, Keycloak's settings.
bash "${APP_DIR}/deploy/server/check-env.sh" "${ENV_FILE}" \
  || fail "fix .env.production (the lines above), then deploy again — nothing was changed."

# Each release's image address, recorded before anything changes: the running
# and previous releases (deployed before addresses were kept: .env.production's),
# then this one.
record_prefixes() {
  local known
  for known in "${CURRENT}" "${PREVIOUS}"; do
    if [[ -n "${known}" && ! -f "${STATE_DIR}/prefix.${known}" ]]; then
      env_prefix > "${STATE_DIR}/prefix.${known}"
    fi
  done
  if [[ -n "${PREFIX}" ]]; then
    echo "${PREFIX}" > "${STATE_DIR}/prefix.${TAG}"
  elif [[ ! -f "${STATE_DIR}/prefix.${TAG}" ]]; then
    env_prefix > "${STATE_DIR}/prefix.${TAG}"
  fi
}
record_prefixes

# Written into .env.production once the release is live, so a plain
# `docker compose --env-file .env.production …` by hand runs it as deploy.sh
# does: its images, the deploy user's uid (files in data/ stay that user's) and
# the commit /api/ready reports.
set_env_value() {
  if grep -qE "^$1=" "${ENV_FILE}"; then
    sed -i "s|^$1=.*|$1=$2|" "${ENV_FILE}"
  else
    echo "$1=$2" >> "${ENV_FILE}"
  fi
}

wait_ready() {
  local tag="$1" deadline=$((SECONDS + READY_TIMEOUT)) body="" domain page
  domain="$(env_bare QBASAIR_PUBLIC_DOMAIN)"
  while (( SECONDS < deadline )); do
    # Through nginx, as a visitor would: HTTPS first (with a certificate, plain
    # HTTP only redirects), plain HTTP when nginx serves no HTTPS yet. Not decided
    # from letsencrypt/live/: certbot keeps it root-only, so this user can't see it.
    body=""
    if [[ -n "${domain}" ]]; then
      body="$(curl -sSk --max-time 5 --resolve "${domain}:443:127.0.0.1" "https://${domain}/api/ready" 2>/dev/null || true)"
    fi
    if [[ "${body}" != *'"db"'* ]]; then
      body="$(curl -sS --max-time 5 -H "Host: ${domain:-localhost}" http://127.0.0.1/api/ready 2>/dev/null || true)"
    fi
    if [[ "${body}" == *'"db":true'* && "${body}" == *"\"commit\":\"${tag}\""* ]]; then
      # The pages too, not only the API: on 26 December web came back on a new
      # address that nginx didn't know, and every page was a 502 while
      # /api/ready still answered.
      page="$(home_page_status "${domain}")"
      if [[ "${page}" =~ ^[23] ]]; then
        return 0
      fi
      body="${body} (home page: HTTP ${page})"
    fi
    sleep 5
  done
  log "last /api/ready answer: ${body:-none}"
  return 1
}

# The home page's HTTP status through nginx, as a visitor would get it.
home_page_status() {
  local domain="$1" code=""
  if [[ -n "${domain}" ]]; then
    code="$(curl -sk -o /dev/null -w '%{http_code}' --max-time 10 --resolve "${domain}:443:127.0.0.1" "https://${domain}/" 2>/dev/null || true)"
  fi
  if [[ ! "${code}" =~ ^[23] ]]; then
    code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 -H "Host: ${domain:-localhost}" http://127.0.0.1/ 2>/dev/null || true)"
  fi
  echo "${code:-000}"
}

# nginx resolves the web and api containers' names once, when it loads its
# configuration. A release recreates those containers, and Docker may give
# them new addresses: reload nginx (no dropped connections) so it looks the
# names up again. Without this, nginx kept sending pages to web's old address
# on 26 December (connection refused, a 502 on every page).
reload_nginx() {
  local tag="$1"
  if [[ -n "$(compose "${tag}" ps -q nginx 2>/dev/null)" ]]; then
    compose "${tag}" exec -T nginx nginx -s reload >/dev/null 2>&1 \
      && log "nginx reloaded (new container addresses)" \
      || log "WARNING: nginx could not be reloaded; if pages answer 502: docker compose --env-file .env.production restart nginx"
  fi
}

# The server's downloads from GHCR can be cut off mid-layer ("connection reset
# by peer": the release of ebb4cd2 failed three times on it). Docker keeps the
# layers already downloaded, so each try resumes where the last one stopped;
# nothing has been restarted yet, so giving up changes nothing.
PULL_ATTEMPTS=5
pull_images() {
  local tag="$1" attempt=1
  until compose "${tag}" pull; do
    if (( attempt >= PULL_ATTEMPTS )); then
      fail "could not pull the images of ${tag} after ${PULL_ATTEMPTS} tries; the running release was left as it is."
    fi
    log "pulling ${tag} was interrupted (try ${attempt}/${PULL_ATTEMPTS}); trying again in $((attempt * 15))s"
    sleep $((attempt * 15))
    attempt=$((attempt + 1))
  done
}

start_release() {
  local tag="$1"
  log "pulling the images of ${tag}"
  # Every service of the active profiles (Keycloak and its database with the
  # keycloak profile); certbot's `tls` profile stays out.
  pull_images "${tag}"
  if keycloak_enabled; then
    log "rendering the Keycloak realm from .env.production"
    install -d -m 700 keycloak keycloak/import
    compose "${tag}" run --rm --no-deps keycloak-realm >/dev/null
    chmod 600 keycloak/import/qbasair-realm.json
  fi
  log "starting ${tag}"
  compose "${tag}" up -d --no-build --remove-orphans
  reload_nginx "${tag}"
}

# Keycloak doesn't gate the release (the site serves without it), but a
# sign-in that can't work is worth a loud line in the run.
wait_keycloak() {
  local deadline=$((SECONDS + 240)) state=""
  while (( SECONDS < deadline )); do
    state="$(docker inspect -f '{{.State.Health.Status}}' "$(compose "${TAG}" ps -q keycloak)" 2>/dev/null || true)"
    [[ "${state}" == "healthy" ]] && { log "Keycloak is healthy"; return 0; }
    sleep 5
  done
  log "WARNING: Keycloak is not healthy (${state:-not running}): sign-in won't work — docker compose --env-file .env.production logs keycloak"
  return 1
}

# Once: the admin console lives behind the SSH tunnel (KC_HOSTNAME_ADMIN), and
# nginx hides the master realm, so the master realm's own address is set to the
# tunnel's — otherwise the console waits forever for the public address. Runs
# inside the container with its bootstrap admin (the password stays there).
keycloak_console_address() {
  [[ -f "${STATE_DIR}/keycloak-console" ]] && return 0
  if compose "${TAG}" exec -T keycloak bash -c '
      cfg=/tmp/kcadm.config; kc=/opt/keycloak/bin/kcadm.sh
      trap "rm -f $cfg" EXIT
      $kc config credentials --config "$cfg" --server http://127.0.0.1:8080 --realm master \
        --user "$KC_BOOTSTRAP_ADMIN_USERNAME" --password "$KC_BOOTSTRAP_ADMIN_PASSWORD" >/dev/null 2>&1
      $kc update realms/master --config "$cfg" -s "attributes.frontendUrl=$KC_HOSTNAME_ADMIN"'; then
    touch "${STATE_DIR}/keycloak-console"
    log "Keycloak's admin console set to the SSH tunnel's address"
  else
    log "WARNING: could not set the admin console's address (docs/deployment.md → Keycloak)."
  fi
}

# Keycloak imports the realm on its first start only, so a later change to
# .env.production never reaches it by itself. What such a change must reach is
# re-applied here (scripts/keycloak_realm.py --sync): the web client's
# addresses, from QBASAIR_PUBLIC_URL (else sign-in fails with "Invalid
# parameter: redirect_uri"), and each provider's own prompt (else Google
# refuses the web's prompt=create). Signs in inside the container with the
# bootstrap admin (the password stays there); never fails the deploy.
KCADM_CONFIG=/tmp/kcadm-deploy.config
kcadm() { compose "${TAG}" exec -T keycloak /opt/keycloak/bin/kcadm.sh "$@" --config "${KCADM_CONFIG}"; }
realm_sync() { compose "${TAG}" run --rm --no-deps -T keycloak-realm python scripts/keycloak_realm.py --sync "$1"; }

# Keycloak's JSON at $1 through `realm_sync $2`, written back when it changed.
sync_realm_object() {
  local path="$1" kind="$2" live update
  live="$(kcadm get "${path}" -r qbasair)" || return 1
  update="$(printf '%s' "${live}" | realm_sync "${kind}")" || return 1
  [[ -n "${update}" ]] || return 0
  printf '%s' "${update}" | kcadm update "${path}" -r qbasair -f - >/dev/null || return 1
  log "Keycloak: ${path} updated from .env.production"
}

keycloak_sync_realm() {
  local id alias ok=1
  # shellcheck disable=SC2016  # expanded inside the container
  if ! compose "${TAG}" exec -T keycloak bash -c \
      '/opt/keycloak/bin/kcadm.sh config credentials --config "$0" --server http://127.0.0.1:8080 --realm master \
         --user "$KC_BOOTSTRAP_ADMIN_USERNAME" --password "$KC_BOOTSTRAP_ADMIN_PASSWORD"' "${KCADM_CONFIG}" >/dev/null 2>&1; then
    log "WARNING: could not sign in to Keycloak as KC_BOOTSTRAP_ADMIN_USERNAME to check the realm (changed its password? write the new one in .env.production — docs/deployment.md → Keycloak)."
    return 0
  fi
  id="$(kcadm get clients -r qbasair -q clientId=qbasair-web --fields id --format csv --noquotes | tr -d '\r\n')" || id=""
  if [[ -z "${id}" ]] || ! sync_realm_object "clients/${id}" web-client; then ok=0; fi
  for alias in $(kcadm get identity-provider/instances -r qbasair --fields alias --format csv --noquotes | tr -d '\r') ; do
    sync_realm_object "identity-provider/instances/${alias}" provider || ok=0
  done
  compose "${TAG}" exec -T keycloak rm -f "${KCADM_CONFIG}" >/dev/null 2>&1 || true
  [[ "${ok}" == "1" ]] || log "WARNING: the realm's addresses or providers could not be checked: set them in the console (docs/deployment.md → Keycloak)."
}

prune_images() {
  local keep="$1" keep_previous="$2" prefix file
  while read -r prefix; do
    docker image ls --format '{{.Repository}}:{{.Tag}}' \
      | grep -E "^${prefix}-(api|web|keycloak):" \
      | grep -vE ":(${keep}|${keep_previous:-none}|latest)$" \
      | xargs -r docker image rm >/dev/null 2>&1 || true
  done < <(cat "${STATE_DIR}"/prefix.* 2>/dev/null | sort -u)
  for file in "${STATE_DIR}"/prefix.*; do
    [[ -e "${file}" ]] || continue
    case "${file##*/prefix.}" in "${keep}"|"${keep_previous}") ;; *) rm -f "${file}" ;; esac
  done
}

# 1. The new release.
start_release "${TAG}"

# 2. Data jobs that the new code needs before it serves (quran.db).
if has_job rebuild-db; then
  log "rebuilding quran.db and the Madani layout tables"
  compose "${TAG}" run --rm api python scripts/build_db.py
  # build_db.py recreates quran.db without the layout tables: rebuild them.
  compose "${TAG}" run --rm api python scripts/build_mushaf_layout.py
  compose "${TAG}" up -d --no-deps --no-build api worker
  reload_nginx "${TAG}"
  # The API cache (docs/caching.md) may hold an hour of answers from the old database.
  compose "${TAG}" exec -T nginx sh -c 'rm -rf /var/cache/nginx/qbasair/*' || true
fi

# 3. Readiness: the new commit answers, with its database. Otherwise roll back.
log "waiting for /api/ready to report ${TAG}"
if ! wait_ready "${TAG}"; then
  if [[ -n "${CURRENT}" && "${CURRENT}" != "${TAG}" ]]; then
    log "${TAG} did not become ready: putting ${CURRENT} back"
    start_release "${CURRENT}"
    wait_ready "${CURRENT}" || log "WARNING: ${CURRENT} is not ready either — check 'docker compose logs api'."
  fi
  fail "${TAG} did not become ready within ${READY_TIMEOUT}s."
fi
if [[ "${CURRENT}" != "${TAG}" ]]; then
  [[ -n "${CURRENT}" ]] && echo "${CURRENT}" > "${STATE_DIR}/previous"
  echo "${TAG}" > "${STATE_DIR}/current"
fi
set_env_value QBASAIR_IMAGE_PREFIX "$(release_prefix "${TAG}")"
set_env_value QBASAIR_IMAGE_TAG "${TAG}"
set_env_value QBASAIR_COMMIT_SHA "${TAG}"
set_env_value QBASAIR_RUN_UID "$(id -u)"
set_env_value QBASAIR_RUN_GID "$(id -g)"
echo "$(date -u +%FT%TZ) ${TAG} ${JOBS:-}" >> "${STATE_DIR}/history"
log "${TAG} is live"
if keycloak_enabled && wait_keycloak; then
  keycloak_console_address
  keycloak_sync_realm
fi

# 4. Long data jobs, in the background (detached containers; resumable).
# Run on the deploy files themselves: the offline packs read the interface
# dictionaries under apps/web/lib/i18n, which the API image doesn't carry.
# The release doesn't copy src/, so the app's code (the reciters, the parity
# check) comes from the image's /app, built from the same commit.
run_detached_on_files() {
  compose "${TAG}" run -d --rm -v "${APP_DIR}:/repo" -w /repo -e PYTHONPATH=/repo:/app api sh -c "$1" >/dev/null
}
packs="python scripts/build_offline_packs.py --output data/offline"
# QuranEnc asks for the latest version before each release: every deploy
# compares the installed versions with its catalogue and downloads only what
# changed (scripts/build_translations.py). The packs follow when the database
# changed, or when they are due anyway.
translations="python scripts/build_translations.py --changed-marker data/.translations-changed"
if has_job rebuild-translations || [[ ! -f data/translations.db ]]; then
  translations="${translations} --refresh"
fi
packs_due=0
if has_job rebuild-db || [[ ! -f data/offline/manifest.json ]]; then
  packs_due=1
fi
log "background: translation versions (QuranEnc / Tanzil), then the offline packs if needed"
run_detached_on_files "rm -f data/.translations-changed; ${translations}; if [ -f data/.translations-changed ] || [ ${packs_due} = 1 ]; then rm -f data/.translations-changed; ${packs}; fi"
if has_job prefill-recitation || [[ ! -f data/cache.db ]]; then
  log "background: the shared recitation-duration cache"
  compose "${TAG}" run -d --rm api python scripts/prefill_recitation_cache.py >/dev/null
fi
if has_job prepare-recitations; then
  reciters="$(env_value QBASAIR_PREPARE_RECITERS)"
  log "background: preparing the recitations (${reciters:-configured}) — docs/deployment.md → Preparing the recitations"
  compose "${TAG}" run -d --rm api python scripts/build_recitations.py --reciters "${reciters:-configured}" >/dev/null
fi

# 5. Old images: keep this release and the one before (a quick rollback);
# remove the other releases' images and anything dangling, under every
# address a kept release came from; then forget the others' addresses.
keep_previous="$(cat "${STATE_DIR}/previous" 2>/dev/null || true)"
prune_images "${TAG}" "${keep_previous}"
docker image prune -f >/dev/null 2>&1 || true
log "done"
