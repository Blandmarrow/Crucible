#!/usr/bin/env bash
# manage.sh - Crucible launcher (Linux / macOS)
# Usage: ./manage.sh <setup|start|update|dev> [--lan]
#   --lan (start, dev): listen on every network interface so other devices can
#   connect. Off by default - the API has no authentication. CRUCIBLE_HOST in the
#   environment or .env sets the bind address persistently; see scripts/bind_host.py.

set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_python_version_ok() {
    # Returns 0 if $1 is stable Python 3.12+ (pre-release versions are rejected)
    command -v "$1" &>/dev/null || return 1
    local fullver ver maj min
    fullver=$("$1" --version 2>&1 || true)
    # Reject alpha/beta/rc pre-release versions — no wheels exist yet for them
    echo "$fullver" | grep -qE "[0-9](a|b|rc)[0-9]" && return 1
    ver=$(echo "$fullver" | grep -oE "[0-9]+\.[0-9]+" | head -1 || true)
    [ -n "$ver" ] || return 1
    maj=$(echo "$ver" | cut -d. -f1)
    min=$(echo "$ver" | cut -d. -f2)
    [ "$maj" -gt 3 ] || { [ "$maj" -eq 3 ] && [ "$min" -ge 12 ]; }
}

# The locked Vite and @vitejs/plugin-react declare engines ^20.19.0 || >=22.12.0
# (frontend/package.json mirrors it). Major alone is not enough: Node 20.0-20.18
# and 22.0-22.11 install fine and then fail the build.
NODE_REQUIREMENT="20.19+ or 22.12+"

_node_version_ok() {
    command -v node &>/dev/null || return 1
    local ver maj min
    ver=$(node --version 2>&1 | grep -oE "^v[0-9]+\.[0-9]+" || true)
    [ -n "$ver" ] || return 1
    ver="${ver#v}"
    maj="${ver%%.*}"
    min="${ver#*.}"
    { [ "$maj" -eq 20 ] && [ "$min" -ge 19 ]; } \
        || { [ "$maj" -eq 22 ] && [ "$min" -ge 12 ]; } \
        || [ "$maj" -ge 23 ]
}

# For the paths that run npm without going through setup's installer (update,
# dev, start's rebuild): stop with the fix rather than let npm/Vite fail opaquely.
_require_node() {
    _node_version_ok && return 0
    if command -v node &>/dev/null; then
        echo "ERROR: Node.js $NODE_REQUIREMENT is required, but found $(node --version)." >&2
    else
        echo "ERROR: Node.js $NODE_REQUIREMENT is required, but node was not found." >&2
    fi
    echo "  Run ./manage.sh setup to install it, or get it from https://nodejs.org/" >&2
    exit 1
}

_install_node_nvm() {
    local nvm_dir="$HOME/.nvm"
    echo "  Installing nvm (Node Version Manager)..."
    if [ ! -s "$nvm_dir/nvm.sh" ]; then
        curl -fsSL https://raw.githubusercontent.com/nvm-sh/nvm/v0.39.7/install.sh | bash || true
    fi
    if [ ! -s "$nvm_dir/nvm.sh" ]; then
        echo "ERROR: nvm install failed. Install Node.js $NODE_REQUIREMENT from https://nodejs.org/" >&2
        exit 1
    fi
    export NVM_DIR="$nvm_dir"
    # shellcheck source=/dev/null
    source "$NVM_DIR/nvm.sh"
    nvm install --lts
    nvm use --lts
}

_install_node_linux() {
    if command -v apt-get &>/dev/null; then
        if command -v curl &>/dev/null; then
            echo "  Fetching NodeSource LTS repository..."
            curl -fsSL https://deb.nodesource.com/setup_lts.x | sudo -E bash - || true
        else
            sudo apt-get update -qq || true
        fi
        sudo apt-get install -y nodejs || true
    elif command -v dnf &>/dev/null; then
        sudo dnf install -y nodejs || true
    elif command -v pacman &>/dev/null; then
        sudo pacman -Sy --noconfirm nodejs npm || true
    fi
    # Fall back to nvm if the package manager did not give us a new enough Node
    # (distro repos often carry an older 20.x or 22.x); nvm's --lts is current.
    if ! _node_version_ok; then
        _install_node_nvm
    fi
}

_install_deps() {
    local os
    os="$(uname -s)"

    # --- Python ---
    echo "[1/7] Checking Python..."
    PYTHON=""
    if _python_version_ok python3.12; then
        PYTHON=python3.12
        echo "  Found: $($PYTHON --version)"
    elif _python_version_ok python3; then
        PYTHON=python3
        echo "  Found: $($PYTHON --version)"
    elif _python_version_ok python; then
        PYTHON=python
        echo "  Found: $($PYTHON --version)"
    else
        for cmd in python3 python; do
            if command -v "$cmd" &>/dev/null; then
                local _v; _v="$($cmd --version 2>&1)"
                if echo "$_v" | grep -qE "[0-9](a|b|rc)[0-9]"; then
                    echo "  Found $_v - pre-release Python is not supported; use a stable 3.12+ release."
                else
                    echo "  Found $_v - 3.12+ is required."
                fi
            fi
        done
        echo "  Python 3.12+ is required but not found."
        echo "  Source: https://www.python.org/ (via package manager)"
        printf "  Install now? [Y/n] "
        read -r _reply || true
        case "$_reply" in
            [Nn]*) echo "  Install Python 3.12+ from: https://www.python.org/downloads/"; exit 1 ;;
        esac
        echo "  Installing Python 3.12+..."
        if [ "$os" = "Darwin" ]; then
            if command -v brew &>/dev/null; then
                brew install python@3.12
                export PATH="$(brew --prefix)/bin:$PATH"
            else
                echo "ERROR: Homebrew not found. Install from https://brew.sh/ then re-run setup." >&2
                exit 1
            fi
        elif [ "$os" = "Linux" ]; then
            if command -v apt-get &>/dev/null; then
                sudo apt-get update -qq
                sudo apt-get install -y python3 python3-venv python3-pip
            elif command -v dnf &>/dev/null; then
                sudo dnf install -y python3 python3-pip
            elif command -v pacman &>/dev/null; then
                sudo pacman -Sy --noconfirm python python-pip
            else
                echo "ERROR: No supported package manager (apt, dnf, pacman) found." >&2
                echo "  Install Python 3.12+ from https://www.python.org/downloads/" >&2
                exit 1
            fi
        else
            echo "ERROR: Unsupported OS." >&2
            echo "  Install Python 3.12+ from https://www.python.org/downloads/" >&2
            exit 1
        fi
        if _python_version_ok python3.12; then
            PYTHON=python3.12
        elif _python_version_ok python3; then
            PYTHON=python3
        elif _python_version_ok python; then
            PYTHON=python
        else
            echo "ERROR: Python 3.12+ install failed. Please install manually." >&2
            exit 1
        fi
        echo "  Installed: $($PYTHON --version)"
    fi

    # --- Node.js ---
    echo "[2/7] Checking Node.js..."
    if _node_version_ok; then
        echo "  Found: Node $(node --version)"
    else
        if command -v node &>/dev/null; then
            echo "  Found Node $(node --version) - $NODE_REQUIREMENT is required."
        fi
        echo "  Node.js $NODE_REQUIREMENT is required but not found."
        echo "  Source: https://nodejs.org/ (via package manager)"
        printf "  Install now? [Y/n] "
        read -r _reply || true
        case "$_reply" in
            [Nn]*) echo "  Install Node.js $NODE_REQUIREMENT from: https://nodejs.org/"; exit 1 ;;
        esac
        echo "  Installing Node.js LTS..."
        if [ "$os" = "Darwin" ]; then
            if command -v brew &>/dev/null; then
                brew install node
            else
                echo "ERROR: Homebrew not found. Install from https://brew.sh/ then re-run setup." >&2
                exit 1
            fi
        elif [ "$os" = "Linux" ]; then
            _install_node_linux
        else
            echo "ERROR: Unsupported OS." >&2
            echo "  Install Node.js $NODE_REQUIREMENT from https://nodejs.org/" >&2
            exit 1
        fi
        if ! _node_version_ok; then
            echo "ERROR: Node.js $NODE_REQUIREMENT install failed. Install manually from https://nodejs.org/" >&2
            exit 1
        fi
        echo "  Installed: Node $(node --version)"
    fi
}

_activate() {
    # shellcheck source=/dev/null
    source "$ROOT/venv/bin/activate"
}

_find_base_python_for_repair() {
    local cfg="$ROOT/venv/pyvenv.cfg"
    local cfg_mm=""
    if [ -f "$cfg" ]; then
        local cfg_exe cfg_home
        cfg_exe=$(grep -E '^[[:space:]]*executable[[:space:]]*=' "$cfg" 2>/dev/null | head -1 | cut -d= -f2- | sed 's/^[[:space:]]*//;s/[[:space:]]*$//' || true)
        cfg_mm=$(grep -E '^[[:space:]]*version[[:space:]]*=' "$cfg" 2>/dev/null | head -1 | grep -oE '[0-9]+\.[0-9]+' | head -1 || true)
        if [ -n "$cfg_exe" ] && [ -x "$cfg_exe" ] && _python_version_ok "$cfg_exe"; then
            echo "$cfg_exe"
            return 0
        fi
        cfg_home=$(grep -E '^[[:space:]]*home[[:space:]]*=' "$cfg" 2>/dev/null | head -1 | cut -d= -f2- | sed 's/^[[:space:]]*//;s/[[:space:]]*$//' || true)
        if [ -n "$cfg_home" ]; then
            if [ -n "$cfg_mm" ] && [ -x "$cfg_home/python$cfg_mm" ] && _python_version_ok "$cfg_home/python$cfg_mm"; then
                echo "$cfg_home/python$cfg_mm"
                return 0
            fi
            for cand in "$cfg_home/python3.12" "$cfg_home/python3" "$cfg_home/python"; do
                if [ -x "$cand" ] && _python_version_ok "$cand"; then
                    echo "$cand"
                    return 0
                fi
            done
        fi
    fi
    if [ -n "$cfg_mm" ] && _python_version_ok "python$cfg_mm"; then
        command -v "python$cfg_mm"
        return 0
    fi
    for cmd in python3.12 python3 python; do
        if _python_version_ok "$cmd"; then
            command -v "$cmd"
            return 0
        fi
    done
    return 1
}

# Returns: 0=healthy, 2=moved/repairable, 1=missing/broken
_check_venv_status() {
    if [ -f "$ROOT/scripts/repair_venv.py" ] && [ -f "$ROOT/venv/pyvenv.cfg" ]; then
        local base_py
        if base_py="$(_find_base_python_for_repair)"; then
            local rc=0
            "$base_py" "$ROOT/scripts/repair_venv.py" --check "$ROOT/venv" --quiet || rc=$?
            return "$rc"
        fi
    fi
    if [ -f "$ROOT/venv/bin/activate" ] && [ -x "$ROOT/venv/bin/python" ] && _python_version_ok "$ROOT/venv/bin/python"; then
        return 0
    fi
    return 1
}

_repair_moved_venv() {
    local status=0
    _check_venv_status || status=$?
    [ "$status" -eq 0 ] && return 0
    [ "$status" -eq 2 ] || return 1

    local base_py
    base_py="$(_find_base_python_for_repair)" || return 1
    echo "Detected moved or stale virtual environment — repairing in place (keeping installed packages)..."
    if "$base_py" "$ROOT/scripts/repair_venv.py" --repair "$ROOT/venv"; then
        echo "  Virtual environment repaired in place."
        return 0
    fi
    echo "  In-place repair did not succeed — full setup will recreate the venv."
    return 1
}

# Safety net: never delete a venv whose Python meets 3.12+ and whose activate
# script actually resolves VIRTUAL_ENV to $ROOT/venv, even if repair_venv.py
# fails to parse a future Python's activate template.
_venv_runs_and_activates_here() {
    [ -f "$ROOT/venv/bin/activate" ] || return 1
    [ -x "$ROOT/venv/bin/python" ] || return 1
    _python_version_ok "$ROOT/venv/bin/python" || return 1
    local expected actual
    expected="$(cd "$ROOT/venv" 2>/dev/null && pwd -P)" || return 1
    actual="$(
        set +u
        VIRTUAL_ENV=""
        # shellcheck source=/dev/null
        source "$ROOT/venv/bin/activate" >/dev/null 2>&1 || exit 1
        [ -n "${VIRTUAL_ENV:-}" ] || exit 1
        cd "$VIRTUAL_ENV" 2>/dev/null && pwd -P
    )" || return 1
    [ "$actual" = "$expected" ]
}

_set_update_marker() {
    local step="$1"
    local marker="$ROOT/.update-in-progress"
    local started
    started="$(date -u +"%Y-%m-%dT%H:%M:%SZ" 2>/dev/null || echo "unknown")"
    printf '{"step":"%s","started_at":"%s"}\n' "$step" "$started" > "$marker" 2>/dev/null || true
}

_clear_update_marker() {
    rm -f "$ROOT/.update-in-progress"
}

_warn_if_incomplete_update() {
    local marker="$ROOT/.update-in-progress"
    [ -f "$marker" ] || return 0
    local step
    step=$(grep -oE '"step"[[:space:]]*:[[:space:]]*"[^"]+"' "$marker" 2>/dev/null | head -1 | sed 's/.*"step"[[:space:]]*:[[:space:]]*"//;s/"$//' || true)
    [ -n "$step" ] || step="unknown step"
    echo ""
    echo "  WARNING: A previous update did not finish (stopped at: $step)."
    echo "  Run ./manage.sh update to finish updating dependencies."
    echo ""
}

_check_server_running() {
    local py=""
    if [ -x "$ROOT/venv/bin/python" ]; then
        py="$ROOT/venv/bin/python"
    elif command -v python3 &>/dev/null; then
        py="python3"
    elif command -v python &>/dev/null; then
        py="python"
    fi

    local probe_host="127.0.0.1"
    local probe_port="8000"
    if [ -n "$py" ] && [ -f "$ROOT/scripts/bind_host.py" ]; then
        local desc browse port
        desc="$("$py" "$ROOT/scripts/bind_host.py" --describe 2>/dev/null || true)"
        browse="$(printf '%s\n' "$desc" | sed -n 2p)"
        port="$(printf '%s\n' "$desc" | sed -n 4p)"
        if [ -n "$browse" ] && [ -n "$port" ]; then
            if [ "$browse" = "localhost" ]; then
                probe_host="127.0.0.1"
            else
                probe_host="$browse"
            fi
            probe_port="$port"
        fi
    fi

    local url_host="$probe_host"
    case "$url_host" in
        *:*)
            case "$url_host" in
                \[*\]) ;;
                *) url_host="[$url_host]" ;;
            esac
            ;;
    esac
    local base_url="http://${url_host}:${probe_port}"
    local body=""
    if command -v curl &>/dev/null; then
        body=$(curl -fsS --noproxy '*' --max-time 2 "${base_url}/api/v1/health" 2>/dev/null || true)
    elif [ -n "$py" ]; then
        body=$("$py" -c "import sys, urllib.request; opener = urllib.request.build_opener(urllib.request.ProxyHandler({})); print(opener.open(sys.argv[1], timeout=2).read().decode('utf-8', 'ignore'))" "${base_url}/api/v1/health" 2>/dev/null || true)
    fi
    if printf '%s' "$body" | grep -q '"status"' && printf '%s' "$body" | grep -q '"ok"'; then
        echo "ERROR: Crucible is currently running at ${base_url}." >&2
        echo "  Stop the server before updating, then try again." >&2
        exit 1
    fi
}

_build_frontend() {
    _require_node
    echo "Building frontend..."
    cd "$ROOT/frontend"
    npm run build
    cd "$ROOT"
    echo "  Frontend built."
}

# frontend/package-lock.json is tracked, but `npm install` rewrites it on some
# machines (npm major-version differences reorder or reformat the file even when
# the resolved tree is identical). That leaves the working tree permanently
# dirty, and the next `git pull` carrying a real lockfile change aborts with
# "Your local changes would be overwritten by merge". The lock is a generated
# artifact here - update/setup reinstall from it - so discard the local rewrite.
# Scoped to this one path on purpose: any other locally-modified tracked file
# must still stop the pull rather than be silently thrown away.
# Pass "quiet" to suppress the notice.
_reset_lockfile() {
    command -v git &>/dev/null || return 0
    [ -e "$ROOT/.git" ] || return 0

    # --porcelain prints "XY path", X = index column, Y = worktree column, and
    # nothing at all when the path is clean. Only an unstaged rewrite (Y = M) is
    # npm's; a staged lockfile edit is deliberate, so leave it be - it still
    # blocks the pull, which is the right outcome for a real change.
    local st
    st="$(git -C "$ROOT" status --porcelain -- frontend/package-lock.json 2>/dev/null)"
    [ "${st:1:1}" = "M" ] || return 0

    if git -C "$ROOT" checkout -- frontend/package-lock.json 2>/dev/null && [ "${1:-}" != "quiet" ]; then
        echo "  Discarded local npm rewrite of frontend/package-lock.json."
    fi
    return 0
}

_migrate() {
    echo "Running database migrations..."
    cd "$ROOT/backend"
    python -m alembic upgrade head
    cd "$ROOT"
    echo "  Migrations applied."
}

# --- Bind address ----------------------------------------------------------
# The API has no authentication, so uvicorn (and the splash, and in dev Vite)
# listen on loopback unless the user opts in: --lan for one run, CRUCIBLE_HOST in
# the environment or .env for good. scripts/bind_host.py owns that precedence -
# this side only passes --lan through and acts on the answer (GPT-007).
CRUCIBLE_LAN_ARG=""
BIND_HOST="127.0.0.1"
# Where a browser on this machine - and the Vite /api proxy - reaches uvicorn:
# localhost for a loopback or wildcard bind, the address itself otherwise.
BROWSE_HOST="localhost"
BIND_MODE="loopback"
# The backend and Vite ports (CRUCIBLE_PORT / CRUCIBLE_VITE_PORT, resolved by
# scripts/bind_host.py with the bind host so no shell re-reads .env).
CRUCIBLE_PORT_RESOLVED="8000"
CRUCIBLE_VITE_PORT_RESOLVED="5173"

_parse_run_args() {
    # $1 = command name, the rest = its arguments. Only `start` and `dev` take any.
    local cmd="$1"
    shift
    while [ $# -gt 0 ]; do
        case "$1" in
            --lan) CRUCIBLE_LAN_ARG="--lan" ;;
            *)
                echo "Unknown option for $cmd: $1" >&2
                echo "Usage: $0 $cmd [--lan]" >&2
                exit 1
                ;;
        esac
        shift
    done
}

_resolve_bind_host() {
    # One --describe call answers everything the launcher needs, so no loopback
    # test or browse-host rule is copied here. Unquoted on purpose: empty or
    # "--lan". Needs the venv's python (or any python 3) - the script is stdlib only.
    local desc
    # shellcheck disable=SC2086
    # Its stderr is left visible: a bad CRUCIBLE_PORT is explained there.
    desc="$(python "$ROOT/scripts/bind_host.py" $CRUCIBLE_LAN_ARG --describe)" || desc=""
    BIND_HOST="$(printf '%s\n' "$desc" | sed -n 1p)"
    BROWSE_HOST="$(printf '%s\n' "$desc" | sed -n 2p)"
    BIND_MODE="$(printf '%s\n' "$desc" | sed -n 3p)"
    CRUCIBLE_PORT_RESOLVED="$(printf '%s\n' "$desc" | sed -n 4p)"
    CRUCIBLE_VITE_PORT_RESOLVED="$(printf '%s\n' "$desc" | sed -n 5p)"
    if [ -z "$BIND_HOST" ] || [ -z "$BROWSE_HOST" ] || [ -z "$BIND_MODE" ] \
        || [ -z "$CRUCIBLE_PORT_RESOLVED" ] || [ -z "$CRUCIBLE_VITE_PORT_RESOLVED" ]; then
        echo "ERROR: could not resolve the bind address (scripts/bind_host.py failed)." >&2
        exit 1
    fi
}

_print_access() {
    # $1 = the port people browse to, $2 = the command to suggest --lan for.
    if [ "$BIND_MODE" = "loopback" ]; then
        echo "LAN access is off (this machine only). For other devices: $0 $2 --lan, or set CRUCIBLE_HOST=0.0.0.0 in .env."
        return 0
    fi
    local urls url
    # shellcheck disable=SC2086
    urls="$(python "$ROOT/scripts/bind_host.py" $CRUCIBLE_LAN_ARG --urls "$1" 2>/dev/null || true)"
    if [ -n "$urls" ]; then
        for url in $urls; do
            echo "On your network: $url"
        done
    else
        echo "Listening on $BIND_HOST (could not work out this machine's LAN address)."
    fi
    echo "WARNING: LAN access is on and Crucible has no authentication - anyone who can reach it can use it. Only do this on networks you trust."
}

# --- Startup splash --------------------------------------------------------
# `start` is silent for a long stretch before uvicorn answers: migrations, an
# occasional frontend rebuild, then the torch/transformers import chain. A
# stdlib-only placeholder server holds the backend port (8000 by default) for that stretch and serves the
# animated mark, so the browser can be opened straight away on the real URL; it
# is stopped before uvicorn binds, and the page swaps itself for the app on the
# first healthy response. See scripts/splash_server.py.
# CRUCIBLE_NO_BROWSER=1 skips the whole thing.
_SPLASH_PID=""

_open_browser() {
    local url="$1" opener openers
    if [ "$(uname -s)" = "Darwin" ]; then
        openers="open"
    else
        # No bare `open` here on purpose: on Debian-family Linux /usr/bin/open is
        # util-linux's openvt, which switches virtual terminals - not a browser.
        openers="xdg-open wslview x-www-browser sensible-browser"
    fi
    for opener in $openers; do
        if command -v "$opener" &>/dev/null; then
            "$opener" "$url" >/dev/null 2>&1 &
            return 0
        fi
    done
    return 1
}

_start_splash() {
    if [ "${CRUCIBLE_NO_BROWSER:-0}" = "1" ] || [ ! -f "$ROOT/scripts/splash_server.py" ]; then
        return 0
    fi

    # Clear first: a sentinel left by a crash would read as "ready" instantly.
    local ready="$ROOT/.splash-ready"
    rm -f "$ready"

    # Silenced: the only thing it has to say is "port taken", and uvicorn says
    # that far more clearly further down. Run it by hand to see the message.
    python "$ROOT/scripts/splash_server.py" --host "$BIND_HOST" --port "$CRUCIBLE_PORT_RESOLVED" --parent-pid $$ \
        --ready-file "$ready" >/dev/null 2>&1 &
    _SPLASH_PID=$!

    # Wait for the sentinel, not for a fixed delay: the server writes it from
    # inside its accept loop, so it is proof that requests are actually being
    # answered. A bound socket is not a serving one - anything slow between the
    # two (the stdlib's reverse-DNS lookup at bind time was one) would leave the
    # browser holding an accepted connection that never gets a reply.
    local waited=0
    while [ ! -f "$ready" ] && [ "$waited" -lt 100 ]; do
        if ! kill -0 "$_SPLASH_PID" 2>/dev/null; then
            # Gone already - the port was taken. Stay quiet and leave the browser
            # closed: uvicorn reports that conflict itself further down, and
            # opening a browser onto someone else's server would only muddy it.
            wait "$_SPLASH_PID" 2>/dev/null || true
            _SPLASH_PID=""
            return 0
        fi
        sleep 0.1
        waited=$((waited + 1))
    done

    if [ ! -f "$ready" ]; then
        # Alive but not serving after 10s. Stop it rather than hand uvicorn a
        # busy port, and start with no splash at all.
        echo "  (splash did not come up - starting without it; open the URL below once ready)"
        _stop_splash
        return 0
    fi

    if ! _open_browser "http://$BROWSE_HOST:$CRUCIBLE_PORT_RESOLVED"; then
        echo "  (no browser opener found - open http://$BROWSE_HOST:$CRUCIBLE_PORT_RESOLVED yourself)"
    fi
    return 0
}

_stop_splash() {
    [ -n "$_SPLASH_PID" ] || return 0
    kill "$_SPLASH_PID" 2>/dev/null || true
    wait "$_SPLASH_PID" 2>/dev/null || true
    _SPLASH_PID=""
    rm -f "$ROOT/.splash-ready"
    return 0
}

# Echo the newest PyTorch CUDA wheel tag (e.g. cu130) that the driver's CUDA
# version supports, by querying the live wheel index at download.pytorch.org.
# Args: driver CUDA major, minor. Prints the chosen "cuNNN" tag (empty if the
# index was reached but nothing suitable ≤ driver exists) and returns 0.
# Returns 1 without printing if the index could not be fetched, so the caller
# can fall back to a built-in version table.
#
# Wheel-tag convention (matches PyTorch's own naming): the last digit is the
# CUDA minor, the preceding digits are the major — cu128 → 12.8, cu130 → 13.0.
# PyTorch 2.7+ requires CUDA 12.6+, so tags below cu126 are ignored.
_query_cuda_tag() {
    local dmaj="$1" dmin="$2" idx="https://download.pytorch.org/whl/"
    local html driver_ver best_ver=0 best_tag="" tag num tmaj tmin tver
    driver_ver=$((dmaj * 100 + dmin))

    if command -v curl &>/dev/null; then
        html=$(curl -fsSL --max-time 10 "$idx" 2>/dev/null) || html=""
    elif command -v wget &>/dev/null; then
        html=$(wget -qO- --timeout=10 "$idx" 2>/dev/null) || html=""
    fi
    [ -z "$html" ] && return 1

    # Anchor on real directory links (href="cuNNN/") so unrelated substrings
    # like cudnn-cu13 / nvidia-nccl-cu12 don't get mistaken for wheel tags.
    for tag in $(echo "$html" | grep -oE 'href="cu[0-9]+/"' | grep -oE 'cu[0-9]+' | sort -u); do
        num="${tag#cu}"
        [ "${#num}" -lt 2 ] && continue
        tmin="${num: -1}"
        tmaj="${num:0:${#num}-1}"
        tver=$((10#$tmaj * 100 + 10#$tmin))
        if [ "$tver" -le "$driver_ver" ] && [ "$tver" -ge 1206 ] && [ "$tver" -gt "$best_ver" ]; then
            best_ver=$tver
            best_tag=$tag
        fi
    done
    echo "$best_tag"
    return 0
}

_install_torch_if_needed() {
    # Fast-path: skip if a GPU-capable torch is already present.
    # Covers both CUDA (NVIDIA/ROCm) and MPS (Apple Silicon).
    if "$ROOT/venv/bin/python" -c \
        "import torch; assert torch.cuda.is_available() or (hasattr(torch.backends,'mps') and torch.backends.mps.is_available())" \
        2>/dev/null; then
        echo "  GPU-enabled PyTorch already available — skipping."
        return
    fi

    # --- NVIDIA detection ---
    # nvidia-smi ships with every NVIDIA driver; no CUDA toolkit required.
    if command -v nvidia-smi &>/dev/null; then
        local nv_out cuda_ver maj min tag=""
        nv_out=$(nvidia-smi 2>/dev/null || true)
        # Drivers 610+ print "CUDA UMD Version: X.Y" where older ones print "CUDA Version: X.Y".
        cuda_ver=$(echo "$nv_out" | grep -oE "CUDA (UMD )?Version: [0-9]+\.[0-9]+" \
                   | grep -oE "[0-9]+\.[0-9]+" | head -1)

        if [ -n "$cuda_ver" ]; then
            maj=$(echo "$cuda_ver" | cut -d. -f1)
            min=$(echo "$cuda_ver" | cut -d. -f2)
            echo "  NVIDIA GPU detected — driver supports CUDA $maj.$min."

            # Pick the newest wheel the driver supports by querying the live
            # wheel index; fall back to a built-in table if it's unreachable.
            # PyTorch 2.7+ requires CUDA 12.6+ (driver 560.94+ on Linux).
            if ! tag=$(_query_cuda_tag "$maj" "$min"); then
                echo "  Could not reach PyTorch wheel index — using built-in version table."
                if   [ "$maj" -gt 12 ] || { [ "$maj" -eq 12 ] && [ "$min" -ge 8 ]; }; then tag="cu128"
                elif [ "$maj" -eq 12 ] && [ "$min" -ge 6 ]; then tag="cu126"
                fi
            fi

            if [ -n "$tag" ]; then
                local index_url="https://download.pytorch.org/whl/$tag"
                echo "  Source: $index_url (~2.5 GB)"
                printf "  Install GPU-accelerated PyTorch (%s)? [Y/n] " "$tag"
                read -r _reply || true
                case "$_reply" in
                    [Nn]*) echo "  Skipping GPU PyTorch - CPU-only will be installed via requirements.txt."; return ;;
                esac
                echo "  Installing PyTorch ($tag) from PyTorch wheel index..."
                # A CPU-only build already in the venv satisfies "torch>=2.7", so a
                # plain install is a silent no-op that still exits 0 and the GPU
                # wheel never lands. Uninstall first so the install is real.
                # torchvision goes too: a +cpu torchvision against a CUDA torch
                # fails at runtime.
                "$ROOT/venv/bin/python" -m pip uninstall -y torch torchvision --quiet 2>/dev/null || true
                "$ROOT/venv/bin/python" -m pip install "torch>=2.7,<2.16" torchvision --index-url "$index_url" --quiet || true
                # Verify against the interpreter, not pip's exit code: pip exits 0
                # in several cases where no usable CUDA build ended up installed.
                if "$ROOT/venv/bin/python" -c "import torch; assert torch.cuda.is_available()" 2>/dev/null; then
                    echo "  CUDA-enabled PyTorch ($tag) installed."
                else
                    echo "  WARNING: PyTorch is still CPU-only — ML features will be very slow."
                    echo "  Retry: ./venv/bin/python -m pip uninstall -y torch torchvision"
                    echo "         ./venv/bin/python -m pip install 'torch>=2.7,<2.16' torchvision --index-url $index_url"
                fi
                return
            else
                echo "  CUDA $maj.$min is older than 12.6 — GPU-accelerated PyTorch is not available."
                echo "  CPU-only PyTorch will be installed via requirements.txt."
                echo "  To enable GPU support, update your NVIDIA driver (560.94+) and re-run setup."
            fi
        fi
    fi

    # --- AMD ROCm detection (Linux only) ---
    # rocm-smi is present when the ROCm userspace stack is installed.
    if [ "$(uname -s)" = "Linux" ] && command -v rocm-smi &>/dev/null; then
        # Detect ROCm version via three fallbacks in order.
        local rocm_ver=""
        if command -v rocminfo &>/dev/null; then
            rocm_ver=$(rocminfo 2>/dev/null | grep -oE "ROCm[- ][0-9]+\.[0-9]+" \
                       | grep -oE "[0-9]+\.[0-9]+" | head -1)
        fi
        if [ -z "$rocm_ver" ]; then
            rocm_ver=$(ls -d /opt/rocm-* 2>/dev/null \
                       | grep -oE "[0-9]+\.[0-9]+" | sort -V | tail -1)
        fi
        if [ -z "$rocm_ver" ] && [ -f /opt/rocm/VERSION ]; then
            rocm_ver=$(cat /opt/rocm/VERSION 2>/dev/null | grep -oE "^[0-9]+\.[0-9]+")
        fi

        local rocm_tag=""
        if [ -n "$rocm_ver" ]; then
            local rmaj rmin
            rmaj=$(echo "$rocm_ver" | cut -d. -f1)
            rmin=$(echo "$rocm_ver" | cut -d. -f2)
            echo "  AMD GPU detected — ROCm $rmaj.$rmin."

            # PyTorch 2.7+ requires ROCm 6.3+.
            if [ "$rmaj" -gt 6 ] || { [ "$rmaj" -eq 6 ] && [ "$rmin" -ge 3 ]; }; then
                rocm_tag="rocm6.3"
            else
                echo "  ERROR: ROCm $rmaj.$rmin is too old for PyTorch 2.7 (requires ROCm 6.3+)." >&2
                echo "  Please update your ROCm stack, then delete venv/ and re-run setup." >&2
                exit 1
            fi
        else
            echo "  AMD GPU detected (ROCm version unknown) — trying rocm6.3 wheel."
            rocm_tag="rocm6.3"
        fi

        local index_url="https://download.pytorch.org/whl/$rocm_tag"
        echo "  Source: $index_url (~2.5 GB)"
        printf "  Install GPU-accelerated PyTorch (%s)? [Y/n] " "$rocm_tag"
        read -r _reply || true
        case "$_reply" in
            [Nn]*) echo "  Skipping GPU PyTorch - CPU-only will be installed via requirements.txt."; return ;;
        esac
        echo "  Installing PyTorch ($rocm_tag) from PyTorch wheel index..."
        # Same already-satisfied no-op as the CUDA branch above - uninstall first.
        "$ROOT/venv/bin/python" -m pip uninstall -y torch torchvision --quiet 2>/dev/null || true
        "$ROOT/venv/bin/python" -m pip install "torch>=2.7,<2.16" torchvision --index-url "$index_url" --quiet || true
        if "$ROOT/venv/bin/python" -c "import torch; assert torch.cuda.is_available()" 2>/dev/null; then
            echo "  ROCm-enabled PyTorch ($rocm_tag) installed."
        else
            echo "  WARNING: PyTorch is still CPU-only — ML features will be very slow."
            echo "  Retry: ./venv/bin/python -m pip uninstall -y torch torchvision"
            echo "         ./venv/bin/python -m pip install 'torch>=2.7,<2.16' torchvision --index-url $index_url"
        fi
        return
    fi

    # --- macOS (all architectures) ---
    # Standard CPU PyTorch includes MPS support for Apple Silicon.
    # No special wheel is needed; requirements.txt handles the install.
    if [ "$(uname -s)" = "Darwin" ]; then
        echo "  macOS detected — standard PyTorch (includes MPS for Apple Silicon) will be installed via requirements.txt."
        return
    fi

    # --- CPU-only fallback ---
    echo "  No supported GPU detected — PyTorch will be CPU-only."
    echo "  ML features (captioning, scoring) run significantly faster with a supported GPU."
}

# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

cmd_setup() {
    echo ""
    echo "=== Crucible - First-Time Setup ==="
    echo ""

    _install_deps

    echo "[3/7] Creating Python virtual environment..."
    _do_create_venv=true
    if [ -d "$ROOT/venv" ]; then
        _venv_status=0
        _check_venv_status || _venv_status=$?
        if [ "$_venv_status" -eq 0 ]; then
            echo "  venv already exists, skipping creation."
            _do_create_venv=false
        elif [ "$_venv_status" -eq 2 ] && _repair_moved_venv; then
            echo "  Reusing repaired venv."
            _do_create_venv=false
        elif _venv_runs_and_activates_here; then
            echo "  WARNING: venv check could not verify activate script, but existing venv is runnable at $ROOT/venv -- keeping it."
            _do_create_venv=false
        else
            _venv_py="$ROOT/venv/bin/python"
            _venv_ver=$("$_venv_py" --version 2>&1 || echo "unknown")
            echo "  Existing venv uses $_venv_ver -- recreating with $($PYTHON --version)..."
            rm -rf "$ROOT/venv"
        fi
    fi
    if [ "$_do_create_venv" = true ]; then
        $PYTHON -m venv --system-site-packages "$ROOT/venv"
        echo "  venv created at $ROOT/venv (inherits system site-packages)"
    fi

    echo "[4/7] Installing Python dependencies..."
    "$ROOT/venv/bin/python" -m pip install --upgrade pip --quiet
    # Pre-install a CUDA-enabled PyTorch before the rest of requirements so that
    # packages like open_clip_torch link against the GPU build, not the CPU fallback.
    _install_torch_if_needed
    if [ ! -f "$ROOT/backend/requirements.txt" ]; then
        echo "ERROR: requirements.txt not found at $ROOT/backend/requirements.txt" >&2
        exit 1
    fi
    if [ -t 0 ]; then
        echo "  Source: https://pypi.org/"
        echo "  Packages:"
        grep -v '^[[:space:]]*#' "$ROOT/backend/requirements.txt" | grep -v '^[[:space:]]*$' | while IFS= read -r _pkg; do echo "    $_pkg"; done || true
    fi
    printf "  Install Python backend dependencies from requirements.txt? [Y/n] "
    read -r _reply || true
    case "$_reply" in
        [Nn]*) echo "  Skipping Python dependencies." ;;
        *)
            "$ROOT/venv/bin/python" -m pip install -r "$ROOT/backend/requirements.txt"
            echo "  Python dependencies installed."
            ;;
    esac

    echo "[5/7] Installing SAM2 (Segment Anything Model 2)..."
    printf "  Download and install SAM2 from GitHub (~50 MB)? [Y/n] "
    read -r _reply || true
    case "$_reply" in
        [Nn]*) echo "  Skipping SAM2. Segmentation features will not be available." ;;
        *)
            if "$ROOT/venv/bin/python" -m pip install "git+https://github.com/facebookresearch/sam2.git" pycocotools --quiet; then
                echo "  SAM2 installed."
            else
                echo "  WARNING: SAM2 install failed. Segmentation features will be unavailable."
                echo "  To retry: ./venv/bin/python -m pip install git+https://github.com/facebookresearch/sam2.git pycocotools"
            fi
            ;;
    esac

    echo "[6/7] Installing SAM3 (Segment Anything Model 3)..."
    printf "  Download and install SAM3 from GitHub (~50 MB)? [Y/n] "
    read -r _reply || true
    case "$_reply" in
        [Nn]*) echo "  Skipping SAM3. SAM 3 text-prompt segmentation will not be available." ;;
        *)
            # --no-deps: sam3 pins numpy<2 and ftfy==6.1.1, which conflict with
            # requirements.txt; its real runtime deps are installed explicitly.
            if "$ROOT/venv/bin/python" -m pip install "git+https://github.com/facebookresearch/sam3.git" --no-deps --quiet \
                && "$ROOT/venv/bin/python" -m pip install iopath ftfy pycocotools "setuptools<81" --quiet; then
                echo "  SAM3 installed."
            else
                echo "  WARNING: SAM3 install failed. SAM 3 text-prompt segmentation will be unavailable."
                echo "  To retry: ./venv/bin/python -m pip install git+https://github.com/facebookresearch/sam3.git --no-deps && ./venv/bin/python -m pip install iopath ftfy pycocotools \"setuptools<81\""
            fi
            ;;
    esac
    echo "  NOTE: SAM3 also needs the checkpoint: download sam3.safetensors from https://huggingface.co/1038lab/sam3 into models/sam3/"

    echo "[7/7] Installing frontend dependencies and building..."
    cd "$ROOT/frontend"
    npm install
    npm run build
    cd "$ROOT"
    _reset_lockfile quiet
    echo "  Frontend built."

    if [ ! -f "$ROOT/.env" ]; then
        cp "$ROOT/.env.example" "$ROOT/.env"
        echo ""
        echo "  Created .env from .env.example."
        echo "  Edit it to add your HF_TOKEN if you plan to use PaliGemma-2,"
        echo "  or set it later from Settings -> API Keys in the running app."
    fi

    _clear_update_marker
    echo ""
    echo "=== Setup complete! ==="
    echo "Run ./manage.sh start to launch the app."
    echo ""
}

cmd_start() {
    _warn_if_incomplete_update
    _repair_moved_venv || true
    if [ ! -f "$ROOT/venv/bin/activate" ] || ! _check_venv_status; then
        if _venv_runs_and_activates_here; then
            echo "WARNING: venv check could not verify activate script, but existing venv is runnable at $ROOT/venv -- continuing."
        else
            echo "Virtual environment not found or broken. Running setup first..."
            cmd_setup
        fi
    fi

    _activate
    _resolve_bind_host

    echo ""
    echo "=== Crucible ==="

    # Only EXIT is trapped: the splash is a background child in this process
    # group, so a Ctrl+C during the build already reaches it, and trapping INT
    # here would change what Ctrl+C does to the uvicorn loop below.
    trap _stop_splash EXIT
    _start_splash

    _migrate

    # Rebuild frontend only if source files are newer than the last build
    local dist_index="$ROOT/frontend/dist/index.html"
    local needs_build=false

    if [ ! -f "$dist_index" ]; then
        needs_build=true
    elif find "$ROOT/frontend" \( -path "*/node_modules" -o -path "*/dist" \) -prune \
            -o -newer "$dist_index" -print | grep -q .; then
        needs_build=true
    fi

    if [ "$needs_build" = true ]; then
        _build_frontend
    fi

    echo ""
    echo "Starting server at http://$BROWSE_HOST:$CRUCIBLE_PORT_RESOLVED"
    _print_access "$CRUCIBLE_PORT_RESOLVED" start
    echo "Press Ctrl+C to stop."
    echo ""

    cd "$ROOT"

    # Clean up any stale sentinels from a previous crash
    rm -f "$ROOT/.restart"
    rm -f "$ROOT/.shutdown"

    # Hand the port over. Must complete before uvicorn binds - and the restart loop
    # below never brings the splash back, because a restart is already covered
    # in-app by the TopBar overlay.
    _stop_splash

    while true; do
        python -m uvicorn backend.main:app --host "$BIND_HOST" --port "$CRUCIBLE_PORT_RESOLVED" || true
        if [ -f "$ROOT/.restart" ]; then
            rm -f "$ROOT/.restart"
            echo ""
            echo "Restarting server..."
            echo ""
        else
            break
        fi
    done
}

cmd_update() {
    echo ""
    echo "=== Crucible - Update ==="
    echo ""

    if [ "${CRUCIBLE_SELF_UPDATED:-}" != "1" ]; then
        _check_server_running
    fi

    echo "[1/6] Pulling latest changes..."
    if ! command -v git &>/dev/null; then
        echo "  git not found - skipping pull. Update the files manually if needed."
    else
        # Clear npm's lockfile churn first, or the pull aborts on it.
        _reset_lockfile

        # bash reads this script incrementally by byte offset rather than parsing it
        # up front, so a pull that rewrites manage.sh mid-run makes bash resume at a
        # stale offset in the new file - it can execute a fragment of a line. Hash
        # the script around the pull and exec the new version if it changed; exec
        # replaces the process, which removes the hazard rather than hiding it.
        local self_before self_after
        self_before="$(cksum < "$0")"
        # `set -e` would abort here on a failed pull, but silently - the user is
        # left staring at git's own output with no idea the update stopped.
        if ! git -C "$ROOT" pull; then
            echo "ERROR: git pull failed. Resolve any conflicts and try again." >&2
            exit 1
        fi
        _set_update_marker "files"
        echo "  Done."
        self_after="$(cksum < "$0")"
        if [ "$self_before" != "$self_after" ]; then
            if [ "${CRUCIBLE_SELF_UPDATED:-}" = "1" ]; then
                # Already handed off once this update; never loop.
                echo "  manage.sh changed again - continuing with the current version."
            else
                echo "  manage.sh was updated - restarting with the new version..."
                export CRUCIBLE_SELF_UPDATED=1
                # Re-exec through the running interpreter rather than "$0" alone:
                # the script may have been invoked as `bash manage.sh`, in which
                # case it need not carry the executable bit.
                exec "${BASH:-bash}" "$0" update
            fi
        fi
    fi

    _repair_moved_venv || true
    if [ ! -f "$ROOT/venv/bin/activate" ] || ! _check_venv_status; then
        if _venv_runs_and_activates_here; then
            echo "WARNING: venv check could not verify activate script, but existing venv is runnable at $ROOT/venv -- continuing."
        else
            echo "Virtual environment not found or broken. Running setup first..."
            cmd_setup
            _clear_update_marker
            echo ""
            echo "=== Update complete (full setup was run) ==="
            return
        fi
    fi

    _activate

    # Verify the venv Python meets the 3.12+ requirement before continuing.
    local venv_py_ver
    venv_py_ver=$("$ROOT/venv/bin/python" --version 2>&1 | grep -oE "[0-9]+\.[0-9]+" | head -1 || true)
    if [ -n "$venv_py_ver" ]; then
        local pv_maj pv_min
        pv_maj=$(echo "$venv_py_ver" | cut -d. -f1)
        pv_min=$(echo "$venv_py_ver" | cut -d. -f2)
        if ! { [ "$pv_maj" -gt 3 ] || { [ "$pv_maj" -eq 3 ] && [ "$pv_min" -ge 12 ]; }; }; then
            echo ""
            echo "ERROR: Python 3.12+ is now required, but your venv uses Python $venv_py_ver." >&2
            echo "  To upgrade:" >&2
            echo "  1. Install Python 3.12+ (https://www.python.org/downloads/)" >&2
            echo "  2. Delete the venv/ directory: rm -rf venv/" >&2
            echo "  3. Re-run: ./manage.sh setup" >&2
            echo ""
            exit 1
        fi
    fi

    _set_update_marker "python_deps"
    echo "[2/6] Updating Python dependencies..."
    "$ROOT/venv/bin/python" -m pip install --upgrade pip --quiet
    _install_torch_if_needed
    if [ ! -f "$ROOT/backend/requirements.txt" ]; then
        echo "ERROR: requirements.txt not found at $ROOT/backend/requirements.txt" >&2
        exit 1
    fi
    if [ -t 0 ]; then
        echo "  Source: https://pypi.org/"
        echo "  Packages:"
        grep -v '^[[:space:]]*#' "$ROOT/backend/requirements.txt" | grep -v '^[[:space:]]*$' | while IFS= read -r _pkg; do echo "    $_pkg"; done || true
    fi
    printf "  Update Python backend dependencies from requirements.txt? [Y/n] "
    read -r _reply || true
    case "$_reply" in
        [Nn]*) echo "  Skipping Python dependencies." ;;
        *)
            "$ROOT/venv/bin/python" -m pip install -r "$ROOT/backend/requirements.txt"
            echo "  Done."
            ;;
    esac

    _set_update_marker "sam2"
    echo "[3/6] Installing/updating SAM2..."
    printf "  Install or update SAM2 from GitHub? [Y/n] "
    read -r _reply || true
    case "$_reply" in
        [Nn]*) echo "  Skipping SAM2." ;;
        *)
            if "$ROOT/venv/bin/python" -m pip install "git+https://github.com/facebookresearch/sam2.git" pycocotools --quiet; then
                echo "  SAM2 up to date."
            else
                echo "  WARNING: SAM2 install failed."
            fi
            ;;
    esac

    _set_update_marker "sam3"
    echo "[4/6] Installing/updating SAM3..."
    printf "  Install or update SAM3 from GitHub? [Y/n] "
    read -r _reply || true
    case "$_reply" in
        [Nn]*) echo "  Skipping SAM3." ;;
        *)
            # --no-deps: sam3 pins numpy<2 and ftfy==6.1.1, which conflict with
            # requirements.txt; its real runtime deps are installed explicitly.
            if "$ROOT/venv/bin/python" -m pip install "git+https://github.com/facebookresearch/sam3.git" --no-deps --quiet \
                && "$ROOT/venv/bin/python" -m pip install iopath ftfy pycocotools "setuptools<81" --quiet; then
                echo "  SAM3 up to date."
            else
                echo "  WARNING: SAM3 install failed."
            fi
            ;;
    esac
    echo "  NOTE: SAM3 also needs the checkpoint: download sam3.safetensors from https://huggingface.co/1038lab/sam3 into models/sam3/"

    _set_update_marker "frontend_deps"
    echo "[5/6] Updating frontend dependencies..."
    _require_node
    cd "$ROOT/frontend"
    npm install
    cd "$ROOT"
    # node_modules is already installed; drop any lockfile churn npm just made so
    # the tree is clean for the next pull. This is the prevention - the reset
    # before the pull above only rescues a machine that is already dirty.
    _reset_lockfile quiet
    echo "  Done."

    _set_update_marker "frontend_build"
    echo "[6/6] Building frontend..."
    _build_frontend

    _clear_update_marker
    echo ""
    echo "=== Update complete! ==="
    echo "Database migrations will run automatically on next start."
    echo ""
}

cmd_dev() {
    _warn_if_incomplete_update
    _repair_moved_venv || true
    if [ ! -f "$ROOT/venv/bin/activate" ] || ! _check_venv_status; then
        if _venv_runs_and_activates_here; then
            echo "WARNING: venv check could not verify activate script, but existing venv is runnable at $ROOT/venv -- continuing."
        else
            echo "Virtual environment not found. Run ./manage.sh setup first." >&2
            exit 1
        fi
    fi

    _activate
    _require_node
    _resolve_bind_host
    _migrate

    echo "Starting backend on :$CRUCIBLE_PORT_RESOLVED and frontend dev server on :$CRUCIBLE_VITE_PORT_RESOLVED..."
    echo "Open http://$BROWSE_HOST:$CRUCIBLE_VITE_PORT_RESOLVED in your browser."
    _print_access "$CRUCIBLE_VITE_PORT_RESOLVED" dev
    echo ""

    rm -f "$ROOT/.restart"

    # Run uvicorn in a background subshell with restart loop support.
    # set +e prevents a non-zero uvicorn exit from aborting the inner loop.
    # The inner trap ensures uvicorn is killed when the subshell is stopped.
    (
        set +e
        _uvicorn_pid=""
        trap 'kill "$_uvicorn_pid" 2>/dev/null' EXIT INT TERM
        while true; do
            # CRUCIBLE_DEV_RELOAD: under --reload the app restarts via the reloader, not .restart
            CRUCIBLE_DEV_RELOAD=1 python -m uvicorn backend.main:app --host "$BIND_HOST" --port "$CRUCIBLE_PORT_RESOLVED" --reload --reload-dir backend &
            _uvicorn_pid=$!
            wait "$_uvicorn_pid" || true
            if [ -f "$ROOT/.restart" ]; then
                rm -f "$ROOT/.restart"
                echo ""
                echo "Restarting backend..."
                echo ""
            else
                break
            fi
        done
    ) &
    BACKEND_PID=$!
    trap 'kill "$BACKEND_PID" 2>/dev/null' EXIT INT TERM

    cd "$ROOT/frontend"
    # vite.config.ts proxies /api here. A server bound to one LAN address does
    # not answer on localhost, so the proxy must follow the bind.
    export CRUCIBLE_API_TARGET="http://$BROWSE_HOST:$CRUCIBLE_PORT_RESOLVED"
    # --strictPort: if the Vite port is taken, fail rather than drift to the next
    # one, which would be another install's.
    if [ "$BIND_MODE" = "loopback" ]; then
        npm run dev -- --port "$CRUCIBLE_VITE_PORT_RESOLVED" --strictPort
    else
        npm run dev -- --host "$BIND_HOST" --port "$CRUCIBLE_VITE_PORT_RESOLVED" --strictPort
    fi
}

# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------

_menu() {
    echo ""
    echo "=== Crucible ==="
    echo ""
    echo "  1) Setup   - First-time install (creates venv, installs deps, builds frontend)"
    echo "  2) Start   - Launch the app (http://localhost:8000 by default)"
    echo "  3) Update  - Pull latest changes and rebuild"
    echo ""
    printf "Enter choice [1-3]: "
    read -r choice
    case "$choice" in
        1) cmd_setup  ;;
        2) cmd_start  ;;
        3) cmd_update ;;
        *) echo "Invalid choice. Run: $0 <setup|start|update|dev> [--lan]" >&2; exit 1 ;;
    esac
}

case "${1:-}" in
    setup)  cmd_setup  ;;
    start)  shift; _parse_run_args start "$@"; cmd_start ;;
    update) cmd_update ;;
    dev)    shift; _parse_run_args dev "$@"; cmd_dev ;;
    "")     _menu      ;;
    *)
        echo "Usage: $0 <setup|start|update|dev> [--lan]" >&2
        echo "  --lan  (start, dev) let other devices on your network connect - no authentication" >&2
        exit 1
        ;;
esac
