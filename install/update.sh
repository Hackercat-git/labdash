#!/usr/bin/env bash
# Upgrade Labdash to the latest version of the configured branch, check that it came up, and go back to the previous
# version automatically when it did not.
#
#   labdash-update                 update, check /healthz, roll back when the check fails
#   labdash-update --no-rollback   update, only warn when the check fails
#   labdash-rollback               go back to the version that was running before the last update
#
# The whole script lives in one function and ends with ``exit``: the update replaces this very file on disk, and bash
# must not read the new contents half way through.
set -euo pipefail

main() {
  [ "${LABDASH_TEST:-}" = 1 ] || [ "$(id -u)" -eq 0 ] || { echo "This script must be run as root." >&2; exit 1; }
  local APP_DIR="${APP_DIR:-/opt/labdash}" CONF_DIR="${CONF_DIR:-/etc/labdash}"
  local mode=update rollback=1
  case "$(basename "$0")" in labdash-rollback*) mode=rollback ;; esac
  for arg in "$@"; do
    case "$arg" in
      --rollback) mode=rollback ;;
      --no-rollback) rollback=0 ;;
      *) echo "Unknown option: $arg" >&2; exit 2 ;;
    esac
  done

  info() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }

  listen_url() {
    local host=127.0.0.1 port=8080 py="$APP_DIR/venv/bin/python" out
    if [ -x "$py" ] && [ -f "$CONF_DIR/config.yaml" ]; then
      out="$("$py" -c 'import sys,yaml;l=(yaml.safe_load(open(sys.argv[1])) or {}).get("listen") or {};h=l.get("host") or "127.0.0.1";print("127.0.0.1" if h in ("0.0.0.0","::") else h,l.get("port",8080))' "$CONF_DIR/config.yaml" 2>/dev/null)" || out="127.0.0.1 8080"
      read -r host port <<<"$out"
    fi
    echo "http://$host:$port/healthz"
  }

  healthy() {
    if [ -n "${LABDASH_HEALTH_CMD:-}" ]; then bash -c "$LABDASH_HEALTH_CMD"; return; fi
    local url; url="$(listen_url)"
    for _ in $(seq 1 30); do
      curl -fsS -m 3 "$url" >/dev/null 2>&1 && return 0
      sleep 1
    done
    return 1
  }

  reinstall_current() {
    if [ -n "${LABDASH_REINSTALL_CMD:-}" ]; then bash -c "$LABDASH_REINSTALL_CMD"; return; fi
    "$APP_DIR/venv/bin/pip" install --quiet --upgrade "$APP_DIR"
    systemctl restart labdash
  }

  go_back() {
    git -C "$APP_DIR" rev-parse --verify --quiet previous-release >/dev/null || { echo "There is no previous release to go back to." >&2; return 1; }
    info "Going back to $(git -C "$APP_DIR" rev-parse --short previous-release)"
    git -C "$APP_DIR" reset --quiet --hard previous-release
    reinstall_current
  }

  if [ "$mode" = rollback ]; then
    go_back || exit 1
    if healthy; then
      info "Labdash is running the previous version."
      exit 0
    fi
    echo "Labdash does not answer after the rollback." >&2
    exit 1
  fi

  local prev=""
  prev="$(git -C "$APP_DIR" rev-parse HEAD 2>/dev/null || true)"

  if [ -n "${LABDASH_INSTALL_CMD:-}" ]; then bash -c "$LABDASH_INSTALL_CMD"; else bash "$APP_DIR/install/install.sh"; fi

  # remember what ran before, but only when the update really changed something: running the update twice must not
  # make "previous release" point at the current version
  if [ -n "$prev" ] && [ "$(git -C "$APP_DIR" rev-parse HEAD 2>/dev/null)" != "$prev" ]; then
    git -C "$APP_DIR" tag -f previous-release "$prev" >/dev/null
  fi

  if healthy; then
    info "Labdash answers on /healthz."
    exit 0
  fi
  echo "Labdash did not answer on /healthz after the update." >&2
  journalctl -u labdash -n 15 --no-pager 2>/dev/null || true
  if [ "$rollback" = 0 ] || [ -z "$prev" ]; then exit 1; fi
  go_back || exit 1
  if healthy; then
    echo "Rolled back: Labdash is running the previous version again. The update did not take." >&2
  else
    echo "The rollback did not bring Labdash back either. Check: journalctl -u labdash -n 50" >&2
  fi
  exit 1
}

main "$@"
# shellcheck disable=SC2317  # main always exits; this line only guards against bash reading on past the function
exit $?
