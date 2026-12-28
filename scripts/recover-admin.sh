#!/bin/sh
# Muse2API Emergency Local Admin Recovery (macOS / Linux / BSD / WSL / Termux)
# Runs 100% locally on this machine. Zero network calls. Zero external dependencies.
#
# Usage:
#   sh recover-admin.sh             Show emergency login key (MUSE2API_KEY) and auth status
#   sh recover-admin.sh --reset     Remove local admin_auth.json password file
#   sh recover-admin.sh --dir PATH  Check a specific Muse2API directory
#   sh recover-admin.sh --no-copy   Do not copy MUSE2API_KEY to clipboard

set -eu

DO_RESET=0
DO_COPY=1
CUSTOM_DIR=""
SEEN_DIRS="|"
FOUND_COUNT=0
FIRST_KEY=""
RESET_COUNT=0
ENV_PW_WARN=0

show_help() {
  cat <<'EOF'
Muse2API Local Admin Recovery (100% local, zero network access)

Options:
  --reset       Delete local data/admin_auth.json to reset admin password
  --dir PATH    Inspect a specific Muse2API directory
  --no-copy     Print key without copying to clipboard
  -h, --help    Show this help message
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --reset)
      DO_RESET=1
      shift
      ;;
    --no-copy)
      DO_COPY=0
      shift
      ;;
    --dir)
      if [ $# -lt 2 ]; then
        printf 'Error: --dir requires a path\n' >&2
        exit 2
      fi
      CUSTOM_DIR="$2"
      shift 2
      ;;
    -h|--help)
      show_help
      exit 0
      ;;
    *)
      printf 'Unknown option: %s\n' "$1" >&2
      show_help >&2
      exit 2
      ;;
  esac
done

strip_ws() {
  _s="$1"
  while :; do
    case "$_s" in
      " "*|"	"*) _s="${_s#?}" ;;
      *) break ;;
    esac
  done
  while :; do
    case "$_s" in
      *" "|*"	") _s="${_s%?}" ;;
      *) break ;;
    esac
  done
  printf '%s' "$_s"
}

read_env_val() {
  _file="$1"
  _want="$2"
  [ -f "$_file" ] || return 1
  _found=""
  while IFS= read -r _raw || [ -n "$_raw" ]; do
    _line=$(printf '%s' "$_raw" | tr -d '\r')
    _line=$(strip_ws "$_line")
    case "$_line" in
      ""|"#"*) continue ;;
      "export "*) _line=$(strip_ws "${_line#export }") ;;
    esac
    case "$_line" in
      *=*)
        _k=$(strip_ws "${_line%%=*}")
        if [ "$_k" = "$_want" ]; then
          _v=$(strip_ws "${_line#*=}")
          case "$_v" in
            \"*\")
              _v="${_v#\"}"
              _v="${_v%\"}"
              ;;
            \'*\')
              _v="${_v#\'}"
              _v="${_v%\'}"
              ;;
          esac
          _found="$_v"
        fi
        ;;
    esac
  done < "$_file"
  [ -n "$_found" ] || return 1
  printf '%s' "$_found"
}

auth_file_status() {
  _af="$1"
  [ -f "$_af" ] || { printf 'not_set'; return; }
  _compact=$(tr -d ' \t\r\n' < "$_af" 2>/dev/null || true)
  case "$_compact" in
    *'"no_auth":true'*) printf 'no_auth' ;;
    *'"password_hash":""'*) printf 'not_set' ;;
    *'"password_hash":"'*) printf 'password_set' ;;
    *) printf 'not_set' ;;
  esac
}

describe_status() {
  case "$1" in
    password_set) printf 'Admin password configured' ;;
    no_auth) printf 'Passwordless local mode (no_auth)' ;;
    *) printf 'Not configured' ;;
  esac
}

record_key() {
  _rk="$1"
  if [ -n "$_rk" ] && [ "$_rk" != "m2a_your_secret_admin_key_here" ] && [ -z "$FIRST_KEY" ]; then
    FIRST_KEY="$_rk"
  fi
}

check_dir() {
  _label="$1"
  _dir="$2"
  [ -n "$_dir" ] || return 0
  [ -d "$_dir" ] || return 0

  _real=$(cd "$_dir" 2>/dev/null && pwd -P || printf '%s' "$_dir")
  case "$SEEN_DIRS" in
    *"|$_real|"*) return 0 ;;
  esac
  SEEN_DIRS="${SEEN_DIRS}${_real}|"

  _env_file=""
  if [ -f "$_real/.env" ]; then
    _env_file="$_real/.env"
  elif [ -f "$_real/env" ]; then
    _env_file="$_real/env"
  fi

  _auth_file=""
  if [ -f "$_real/data/admin_auth.json" ]; then
    _auth_file="$_real/data/admin_auth.json"
  elif [ -f "$_real/admin_auth.json" ]; then
    _auth_file="$_real/admin_auth.json"
  fi

  _key=""
  _admin_pw=""
  _no_auth_env=""
  if [ -n "$_env_file" ]; then
    _key=$(read_env_val "$_env_file" "MUSE2API_KEY" 2>/dev/null || true)
    _admin_pw=$(read_env_val "$_env_file" "MUSE2API_ADMIN_PASSWORD" 2>/dev/null || true)
    _no_auth_env=$(read_env_val "$_env_file" "MUSE2API_ADMIN_NO_AUTH" 2>/dev/null || true)
  fi

  if [ -z "$_key" ] && [ -z "$_admin_pw" ] && [ -z "$_auth_file" ]; then
    return 0
  fi

  FOUND_COUNT=$((FOUND_COUNT + 1))
  _status=$(auth_file_status "$_auth_file")

  printf '\n[%d] %s\n' "$FOUND_COUNT" "$_label"
  printf '    Directory:      %s\n' "$_real"
  if [ -n "$_auth_file" ]; then
    printf '    Auth status:    %s (%s)\n' "$(describe_status "$_status")" "$_auth_file"
  else
    printf '    Auth status:    %s\n' "$(describe_status "$_status")"
  fi
  if [ -n "$_key" ]; then
    printf '    MUSE2API_KEY:   %s\n' "$_key"
    if [ "$_key" = "m2a_your_secret_admin_key_here" ]; then
      printf '    Note:           This looks like the placeholder value from .env.example\n'
    fi
    record_key "$_key"
  else
    printf '    MUSE2API_KEY:   (not set in .env)\n'
  fi
  if [ -n "$_admin_pw" ]; then
    printf '    Admin env pass: %s\n' "$_admin_pw"
    ENV_PW_WARN=1
  fi
  if [ "$_no_auth_env" = "1" ] || [ "$_no_auth_env" = "true" ]; then
    printf '    Env mode:       MUSE2API_ADMIN_NO_AUTH=%s\n' "$_no_auth_env"
  fi

  if [ "$DO_RESET" = "1" ] && [ -n "$_auth_file" ]; then
    rm -f "$_auth_file"
    RESET_COUNT=$((RESET_COUNT + 1))
    printf '    Reset action:   Removed %s\n' "$_auth_file"
  fi
}

check_docker() {
  command -v docker >/dev/null 2>&1 || return 0
  _containers=$(docker ps -a --format '{{.Names}}	{{.Image}}	{{.State}}' 2>/dev/null || true)
  [ -n "$_containers" ] || return 0

  printf '%s\n' "$_containers" | while IFS='	' read -r _cname _cimage _cstate; do
    [ -n "$_cname" ] || continue
    _low=$(printf '%s %s' "$_cname" "$_cimage" | tr '[:upper:]' '[:lower:]')
    case "$_low" in
      *muse-api-bot*) continue ;;
      *muse2api*) ;;
      *) continue ;;
    esac

    _cenv=$(docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$_cname" 2>/dev/null || true)
    _ckey=$(printf '%s\n' "$_cenv" | awk -F= '$1=="MUSE2API_KEY"{sub(/^[^=]*=/,""); print; exit}')
    _cpw=$(printf '%s\n' "$_cenv" | awk -F= '$1=="MUSE2API_ADMIN_PASSWORD"{sub(/^[^=]*=/,""); print; exit}')
    _cnoauth=$(printf '%s\n' "$_cenv" | awk -F= '$1=="MUSE2API_ADMIN_NO_AUTH"{sub(/^[^=]*=/,""); print; exit}')

    _mount_src=$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/app/data"}}{{.Source}}{{end}}{{end}}' "$_cname" 2>/dev/null || true)

    printf '\n[Docker] Container: %s (state: %s)\n' "$_cname" "$_cstate"
    if [ -n "$_mount_src" ]; then
      printf '    Data mount:     %s\n' "$_mount_src"
    fi
    if [ -n "$_ckey" ]; then
      printf '    MUSE2API_KEY:   %s\n' "$_ckey"
    else
      printf '    MUSE2API_KEY:   (empty)\n'
    fi
    if [ -n "$_cpw" ]; then
      printf '    Admin env pass: %s\n' "$_cpw"
    fi
    if [ "$_cnoauth" = "1" ] || [ "$_cnoauth" = "true" ]; then
      printf '    Env mode:       MUSE2API_ADMIN_NO_AUTH=%s\n' "$_cnoauth"
    fi

    if [ "$DO_RESET" = "1" ]; then
      if [ -n "$_mount_src" ] && [ -f "$_mount_src/admin_auth.json" ]; then
        rm -f "$_mount_src/admin_auth.json"
        printf '    Reset action:   Removed %s/admin_auth.json\n' "$_mount_src"
      elif [ "$_cstate" = "running" ]; then
        if docker exec "$_cname" rm -f /app/data/admin_auth.json 2>/dev/null; then
          printf '    Reset action:   Removed /app/data/admin_auth.json inside container %s\n' "$_cname"
        fi
      fi
      printf '    Next step:      Run "docker restart %s" if the container is running\n' "$_cname"
    fi
  done
}

copy_to_clipboard() {
  _val="$1"
  [ "$DO_COPY" = "1" ] || return 1
  [ -n "$_val" ] || return 1
  [ -z "${SSH_CONNECTION:-}" ] || return 1
  [ -z "${SSH_TTY:-}" ] || return 1

  if command -v pbcopy >/dev/null 2>&1; then
    printf '%s' "$_val" | pbcopy >/dev/null 2>&1 && return 0
  elif [ -n "${WAYLAND_DISPLAY:-}" ] && command -v wl-copy >/dev/null 2>&1; then
    printf '%s' "$_val" | wl-copy >/dev/null 2>&1 && return 0
  elif [ -n "${DISPLAY:-}" ] && command -v xclip >/dev/null 2>&1; then
    printf '%s' "$_val" | xclip -selection clipboard >/dev/null 2>&1 && return 0
  elif [ -n "${DISPLAY:-}" ] && command -v xsel >/dev/null 2>&1; then
    printf '%s' "$_val" | xsel --clipboard --input >/dev/null 2>&1 && return 0
  elif command -v clip.exe >/dev/null 2>&1; then
    printf '%s' "$_val" | clip.exe >/dev/null 2>&1 && return 0
  elif command -v termux-clipboard-set >/dev/null 2>&1; then
    printf '%s' "$_val" | termux-clipboard-set >/dev/null 2>&1 && return 0
  fi
  return 1
}

printf '=== Muse2API Local Admin Recovery ===\n'
printf 'Scope: local machine only (no data is sent anywhere).\n'

if [ -n "$CUSTOM_DIR" ]; then
  check_dir "Custom directory" "$CUSTOM_DIR"
else
  [ -n "${MUSE2API_HOME:-}" ] && check_dir "MUSE2API_HOME" "$MUSE2API_HOME"
  if [ -n "${MUSE2API_DATA_DIR:-}" ]; then
    check_dir "MUSE2API_DATA_DIR" "$MUSE2API_DATA_DIR"
    check_dir "MUSE2API_DATA_DIR parent" "$(dirname "$MUSE2API_DATA_DIR")"
  fi
  check_dir "Current directory" "."
  check_dir "Local backend folder" "./muse-api-backend"

  if [ -n "${HOME:-}" ]; then
    check_dir "Desktop App (macOS)" "$HOME/Library/Application Support/com.muse2api.desktop"
    check_dir "Desktop App (Linux)" "${XDG_DATA_HOME:-$HOME/.local/share}/com.muse2api.desktop"
    check_dir "Global config (~/.config/muse2api)" "$HOME/.config/muse2api"
    check_dir "Home install (~/muse2api)" "$HOME/muse2api"
  fi
  check_dir "System install (/opt/muse2api)" "/opt/muse2api"

  # WSL: also detect Windows Desktop App data folder if accessible
  if command -v cmd.exe >/dev/null 2>&1 && command -v wslpath >/dev/null 2>&1; then
    _win_appdata=$(cmd.exe /c "echo %APPDATA%" 2>/dev/null | tr -d '\r\n' || true)
    if [ -n "$_win_appdata" ] && [ "$_win_appdata" != "%APPDATA%" ]; then
      _wsl_appdata=$(wslpath "$_win_appdata" 2>/dev/null || true)
      [ -n "$_wsl_appdata" ] && check_dir "Desktop App (Windows via WSL)" "$_wsl_appdata/com.muse2api.desktop"
    fi
  fi

  _docker_out=$(check_docker || true)
  if [ -n "$_docker_out" ]; then
    printf '%s\n' "$_docker_out"
    FOUND_COUNT=$((FOUND_COUNT + 1))
    if [ -z "$FIRST_KEY" ]; then
      _dkey=$(printf '%s\n' "$_docker_out" | awk '/MUSE2API_KEY:/ {print $2; exit}')
      [ -n "$_dkey" ] && [ "$_dkey" != "(empty)" ] && record_key "$_dkey"
    fi
  fi
fi

if [ "$FOUND_COUNT" -eq 0 ]; then
  printf '\nNo local Muse2API installation was found in standard paths.\n'
  printf 'Tip: pass your install folder explicitly with: --dir /path/to/muse2api\n'
  exit 1
fi

printf '\n=== How to unlock /admin ===\n'
if [ -n "$FIRST_KEY" ]; then
  if copy_to_clipboard "$FIRST_KEY"; then
    printf 'Copied MUSE2API_KEY to your clipboard.\n'
  fi
  printf '1. Open /admin and paste MUSE2API_KEY directly into the Password field (no restart needed).\n'
  printf '2. Go to Settings > Admin Password, paste MUSE2API_KEY into Current password, and set a new password (or enable passwordless local mode).\n'
else
  printf '1. No MUSE2API_KEY was found. Run with --reset to remove data/admin_auth.json, then restart Muse2API.\n'
fi

if [ "$DO_RESET" = "1" ]; then
  if [ "$RESET_COUNT" -gt 0 ]; then
    printf '3. Password file removed. Restart Muse2API to return to the initial setup screen.\n'
  fi
  if [ "$ENV_PW_WARN" = "1" ]; then
    printf 'Note: MUSE2API_ADMIN_PASSWORD is still set in .env; clear it if you want a blank setup.\n'
  fi
fi
