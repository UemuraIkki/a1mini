#!/usr/bin/env bash
set -euo pipefail

CD_ENV="${A1BENCH_CD_ENV:-$HOME/.config/a1bench/cd.env}"
if [[ -f "$CD_ENV" ]]; then
  # shellcheck disable=SC1090
  source "$CD_ENV"
fi

GITHUB_REPO="${GITHUB_REPO:?GITHUB_REPO must be configured (owner/repo)}"
RELEASE_TAG="${RELEASE_TAG:-deploy-main}"
APP_DIR="${APP_DIR:-$HOME/a1bench}"
SERVICE_NAME="${SERVICE_NAME:-a1bench.service}"
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8420/api/health}"
UV_BIN="${UV_BIN:-$HOME/.local/bin/uv}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

exec 9>/tmp/a1bench-cd.lock
if ! flock -n 9; then
  exit 0
fi

META_URL="https://github.com/${GITHUB_REPO}/releases/download/${RELEASE_TAG}/deploy-meta.json"
BUNDLE_URL="https://github.com/${GITHUB_REPO}/releases/download/${RELEASE_TAG}/a1bench-bundle.tar.gz"

TMP_DIR=$(mktemp -d)
trap 'rm -rf "$TMP_DIR"' EXIT

if ! curl -fsSL --max-time 15 "$META_URL" -o "$TMP_DIR/deploy-meta.json"; then
  exit 0
fi

read -r REMOTE_COMMIT EXPECTED_SHA256 < <(
  python3 - "$TMP_DIR/deploy-meta.json" <<'PY'
import json
import re
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    meta = json.load(fh)
commit = str(meta.get("commit", "")).strip().lower()
sha256 = str(meta.get("sha256", "")).strip().lower()
if not re.fullmatch(r"[0-9a-f]{40}", commit) or not re.fullmatch(r"[0-9a-f]{64}", sha256):
    raise SystemExit("Invalid deploy-meta.json")
print(commit, sha256)
PY
)

DEPLOYED_FILE="$APP_DIR/.deployed_commit"
FAILED_FILE="$APP_DIR/.failed_commit"

if [[ -f "$DEPLOYED_FILE" ]] && [[ "$(tr -d '[:space:]' < "$DEPLOYED_FILE")" == "$REMOTE_COMMIT" ]]; then
  exit 0
fi

if [[ -f "$FAILED_FILE" ]] && [[ "$(tr -d '[:space:]' < "$FAILED_FILE")" == "$REMOTE_COMMIT" ]]; then
  exit 0
fi

echo "Deploying commit $REMOTE_COMMIT from $GITHUB_REPO ($RELEASE_TAG)"
curl -fsSL --max-time 120 "$BUNDLE_URL" -o "$TMP_DIR/a1bench-bundle.tar.gz"

ACTUAL_SHA256=$(sha256sum "$TMP_DIR/a1bench-bundle.tar.gz" | awk '{print $1}')
if [[ "$ACTUAL_SHA256" != "$EXPECTED_SHA256" ]]; then
  echo "SHA-256 mismatch: expected $EXPECTED_SHA256 got $ACTUAL_SHA256" >&2
  exit 1
fi

mkdir -p "$TMP_DIR/stage" "$APP_DIR"
tar -xzf "$TMP_DIR/a1bench-bundle.tar.gz" -C "$TMP_DIR/stage"

if [[ ! -f "$TMP_DIR/stage/pyproject.toml" ]] || [[ ! -d "$TMP_DIR/stage/src/a1mini" ]] || [[ ! -f "$TMP_DIR/stage/web/dist/index.html" ]]; then
  echo "Invalid bundle contents" >&2
  exit 1
fi

RSYNC_EXCLUDES=(
  --exclude '.env'
  --exclude 'data'
  --exclude 'output'
  --exclude '.venv'
  --exclude '.backup-prev'
  --exclude '.deployed_commit'
  --exclude '.failed_commit'
)

mkdir -p "$APP_DIR/.backup-prev"
rsync -a --delete "${RSYNC_EXCLUDES[@]}" "$APP_DIR/" "$APP_DIR/.backup-prev/"

rsync -a --delete "${RSYNC_EXCLUDES[@]}" "$TMP_DIR/stage/" "$APP_DIR/"

cd "$APP_DIR"
if ! UV_HTTP_TIMEOUT=120 UV_HTTP_RETRIES=5 "$UV_BIN" sync --no-dev --frozen; then
  UV_HTTP_TIMEOUT=120 UV_HTTP_RETRIES=5 "$UV_BIN" sync --no-dev
fi

systemctl --user restart "$SERVICE_NAME"

check_health() {
  for _ in $(seq 1 20); do
    if curl -fsS --max-time 2 "$HEALTH_URL" >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  return 1
}

if check_health; then
  printf '%s\n' "$REMOTE_COMMIT" > "$DEPLOYED_FILE"
  rm -f "$FAILED_FILE"
  echo "Deployed commit $REMOTE_COMMIT successfully"
  exit 0
fi

echo "Health check failed for $REMOTE_COMMIT; rolling back" >&2
rsync -a --delete "${RSYNC_EXCLUDES[@]}" "$APP_DIR/.backup-prev/" "$APP_DIR/"
UV_HTTP_TIMEOUT=120 UV_HTTP_RETRIES=5 "$UV_BIN" sync --no-dev || true
systemctl --user restart "$SERVICE_NAME" || true
printf '%s\n' "$REMOTE_COMMIT" > "$FAILED_FILE"
exit 1
