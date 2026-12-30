#!/usr/bin/env bash
# Install makemkvcon on the app/encoder machine (ripper / ripperdev).
# Idempotent: skips the build if the target version is already installed.
#
# Run as the 'ripper' user; uses sudo only for dnf and make install.
# See DEPLOYMENT.md § 4.1 for context.
#
# Usage:
#   ./scripts/install_makemkv.sh [/path/to/test.iso]
#
# Optional argument: an ISO path to verify against after install.
#
# Version to install. Versions on rimmer and app/encoder machines need not
# match — each machine tracks whatever version works best for its role.
# Check rimmer with: makemkvcon -r info disc:9999 2>&1 | grep 'MakeMKV v'
MAKEMKV_VERSION="2.1.0"

# Host/user to copy settings.conf from (the ripper machine).
RIMMER_HOST="rimmer"
RIMMER_USER="ripper"

set -euo pipefail

_done() { echo "  [done] $*"; }
_skip() { echo "  [skip] $*"; }
_info() { echo "  [info] $*"; }
_warn() { echo "  [warn] $*"; }
_step() { echo ""; echo "=== $* ==="; }

# ---------------------------------------------------------------------------
# Preflight
# ---------------------------------------------------------------------------
_step "Preflight"

[[ "$(id -un)" == "ripper" ]] \
    || { echo "Must run as user 'ripper' (got: $(id -un))" >&2; exit 1; }
_done "running as ripper"

MAKEMKV_HOME="${HOME}/.MakeMKV"
SETTINGS_CONF="${MAKEMKV_HOME}/settings.conf"

# ---------------------------------------------------------------------------
# Step 1: build and install makemkvcon (skip if correct version is present)
# ---------------------------------------------------------------------------
_step "makemkvcon ${MAKEMKV_VERSION}"

SKIP_BUILD=false
if command -v makemkvcon &>/dev/null; then
    # Version appears in the first MSG line: "MakeMKV vX.Y.Z linux… started"
    INSTALLED=$(timeout 15 makemkvcon -r info disc:9999 2>&1 \
        | grep -oP 'MakeMKV v\K[\d.]+' | head -1 || true)
    if [[ "${INSTALLED}" == "${MAKEMKV_VERSION}" ]]; then
        _skip "makemkvcon ${MAKEMKV_VERSION} already installed"
        SKIP_BUILD=true
    else
        _info "found makemkvcon ${INSTALLED:-unknown}; want ${MAKEMKV_VERSION} — rebuilding"
    fi
fi

if [[ "${SKIP_BUILD}" == false ]]; then
    # --- build dependencies: install only what is missing ---
    _info "checking build dependencies"
    DEPS=(gcc gcc-c++ make pkgconf-pkg-config
          expat-devel ffmpeg-free-devel openssl-devel zlib-ng-compat-devel)
    TO_INSTALL=()
    for pkg in "${DEPS[@]}"; do
        if rpm -q --quiet "${pkg}" 2>/dev/null; then
            _skip "  ${pkg} already installed"
        else
            _info "  ${pkg} will be installed"
            TO_INSTALL+=("${pkg}")
        fi
    done
    if [[ "${#TO_INSTALL[@]}" -gt 0 ]]; then
        sudo dnf install -y --setopt=install_weak_deps=False "${TO_INSTALL[@]}"
        _done "installed: ${TO_INSTALL[*]}"
    else
        _skip "all build dependencies already present"
    fi

    # --- download ---
    BUILD_DIR=$(mktemp -d /tmp/makemkv_build_XXXXXX)
    _info "build directory: ${BUILD_DIR}"

    # Keep dir on failure so it can be inspected; clean up only on success.
    # Trap is set/cleared around the success path at the end of this block.

    OSS_TARBALL="${BUILD_DIR}/makemkv-oss-${MAKEMKV_VERSION}.tar.gz"
    BIN_TARBALL="${BUILD_DIR}/makemkv-bin-${MAKEMKV_VERSION}.tar.gz"

    _info "downloading sources"
    curl -fL --progress-bar \
        "https://www.makemkv.com/download/makemkv-oss-${MAKEMKV_VERSION}.tar.gz" \
        -o "${OSS_TARBALL}"
    curl -fL --progress-bar \
        "https://www.makemkv.com/download/makemkv-bin-${MAKEMKV_VERSION}.tar.gz" \
        -o "${BIN_TARBALL}"

    # --- verify archives ---
    _info "verifying archives"
    for TARBALL in "${OSS_TARBALL}" "${BIN_TARBALL}"; do
        FILE_TYPE=$(file -b "${TARBALL}")
        if ! tar -tzf "${TARBALL}" >/dev/null 2>&1; then
            _warn "file reports: ${FILE_TYPE}"
            echo "" >&2
            echo "ERROR: ${TARBALL} is not a valid gzip archive." >&2
            echo "  Build directory left for inspection: ${BUILD_DIR}" >&2
            echo "  Try: file ${TARBALL}" >&2
            echo "       curl -fLI https://www.makemkv.com/download/$(basename "${TARBALL}")" >&2
            exit 1
        fi
        _done "  $(basename "${TARBALL}"): ${FILE_TYPE}"
    done

    # --- extract, using directory name from the archive itself ---
    _info "building OSS portion"
    tar -xzf "${OSS_TARBALL}" -C "${BUILD_DIR}"
    OSS_DIR=$(tar -tzf "${OSS_TARBALL}" | head -1 | cut -d/ -f1)
    pushd "${BUILD_DIR}/${OSS_DIR}" >/dev/null
    ./configure --disable-gui
    make -j"$(nproc)"
    sudo make install
    popd >/dev/null

    _info "building binary blob"
    tar -xzf "${BIN_TARBALL}" -C "${BUILD_DIR}"
    BIN_DIR=$(tar -tzf "${BIN_TARBALL}" | head -1 | cut -d/ -f1)
    pushd "${BUILD_DIR}/${BIN_DIR}" >/dev/null
    make -j"$(nproc)"
    sudo make install
    popd >/dev/null

    # Success: clean up build dir.
    rm -rf "${BUILD_DIR}"
    _done "makemkvcon ${MAKEMKV_VERSION} installed"
fi

# ---------------------------------------------------------------------------
# Step 2: settings.conf (disable auto-update; copy from rimmer if reachable)
# ---------------------------------------------------------------------------
_step "settings.conf for ${HOME}"

mkdir -p "${MAKEMKV_HOME}"

if [[ -f "${SETTINGS_CONF}" ]]; then
    _skip "${SETTINGS_CONF} already exists — leaving it alone"
else
    COPIED=false
    if ssh -o ConnectTimeout=5 -o BatchMode=yes \
            "${RIMMER_USER}@${RIMMER_HOST}" true 2>/dev/null; then
        if scp -q -o ConnectTimeout=5 \
                "${RIMMER_USER}@${RIMMER_HOST}:${MAKEMKV_HOME}/settings.conf" \
                "${SETTINGS_CONF}" 2>/dev/null; then
            COPIED=true
            _done "settings.conf copied from ${RIMMER_HOST}"
        else
            _info "rimmer reachable but settings.conf absent or unreadable there"
        fi
    else
        _info "${RIMMER_HOST} not reachable via SSH"
    fi

    if [[ "${COPIED}" == false ]]; then
        # Write the one setting the encoder machine needs.
        echo 'app_UpdateEnable = "0"' > "${SETTINGS_CONF}"
        _done "minimal settings.conf written (auto-update disabled)"
        echo ""
        echo "  To copy the full settings from rimmer when accessible:"
        echo "    scp ${RIMMER_USER}@${RIMMER_HOST}:${MAKEMKV_HOME}/settings.conf ${SETTINGS_CONF}"
        echo ""
        echo "  settings.conf is outside the repo and is never committed."
    fi
fi

# ---------------------------------------------------------------------------
# Step 3: verify
# ---------------------------------------------------------------------------
_step "Verification"

VERSION_LINE=$(timeout 15 makemkvcon -r info disc:9999 2>&1 \
    | grep -E 'MakeMKV v|MSG:1005' | head -1 || true)
if [[ -n "${VERSION_LINE}" ]]; then
    _done "${VERSION_LINE}"
else
    _info "(no version line seen — makemkvcon may need a drive to report its version)"
fi

TEST_ISO="${1:-}"
if [[ -n "${TEST_ISO}" ]]; then
    _step "Test ISO: ${TEST_ISO}"
    makemkvcon -r info "iso:${TEST_ISO}" 2>&1 | grep -E 'TINFO:|MSG:|DRV:' | head -20 || true
fi

echo ""
echo "makemkvcon ${MAKEMKV_VERSION} ready on $(hostname)."
