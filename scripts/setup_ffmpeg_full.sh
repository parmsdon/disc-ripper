#!/usr/bin/env bash
# Switch Fedora's ffmpeg-free to full FFmpeg on the app/encoder machine.
# Idempotent: safe to re-run; skips steps that are already done.
#
# Run as root (or with sudo) on ripper / ripperdev.
# See DEPLOYMENT.md § 4.1 for context.
#
# Why: Fedora's HandBrake (HandBrake-1.11.2+) depends on ffmpeg-free, which
# decodes H.264 via libopenh264.  libopenh264 fails on x264 High-profile
# streams used by DVD Extract encodes ("avformatMux: track 0,
# av_interleaved_write_frame failed … Invalid data" at ~70%).  Full FFmpeg
# ships the native h264 decoder (libavcodec) which handles all profiles.
#
# Usage:
#   sudo ./scripts/setup_ffmpeg_full.sh
#
set -euo pipefail

_done() { echo "  [done] $*"; }
_skip() { echo "  [skip] $*"; }
_info() { echo "  [info] $*"; }
_step() { echo ""; echo "=== $* ==="; }

# ---------------------------------------------------------------------------
# Step 1: Enable RPM Fusion free repository if not already installed
# ---------------------------------------------------------------------------
_step "1/4 RPM Fusion free repository"
FEDORA_VER=$(rpm -E %fedora)
RPMFUSION_FREE_PKG="rpmfusion-free-release-${FEDORA_VER}"

if rpm -q "${RPMFUSION_FREE_PKG}" &>/dev/null; then
    _skip "RPM Fusion free already installed (${RPMFUSION_FREE_PKG})"
else
    _info "Installing RPM Fusion free for Fedora ${FEDORA_VER}…"
    dnf install -y \
        "https://mirrors.rpmfusion.org/free/fedora/rpmfusion-free-release-${FEDORA_VER}.noarch.rpm"
    _done "RPM Fusion free installed"
fi

# ---------------------------------------------------------------------------
# Step 2: Swap ffmpeg-free → ffmpeg (full)
# ---------------------------------------------------------------------------
_step "2/4 Swap ffmpeg-free → ffmpeg"

if rpm -q ffmpeg-free &>/dev/null; then
    _info "ffmpeg-free is installed — swapping to full FFmpeg…"
    dnf swap -y ffmpeg-free ffmpeg --allowerasing
    _done "Swapped to full FFmpeg"
elif rpm -q ffmpeg &>/dev/null; then
    _skip "Full FFmpeg is already installed (ffmpeg-free not present)"
else
    _info "Neither ffmpeg-free nor ffmpeg found — installing full FFmpeg…"
    dnf install -y ffmpeg
    _done "Full FFmpeg installed"
fi

# ---------------------------------------------------------------------------
# Step 3: Verify native H.264 decoder is available
# ---------------------------------------------------------------------------
_step "3/4 Verify native h264 decoder"

if ! command -v ffmpeg &>/dev/null; then
    echo "ERROR: ffmpeg not found in PATH after install." >&2
    exit 1
fi

# The native h264 decoder line from 'ffmpeg -decoders' looks like:
#   VFS..D h264                 H.264 / AVC / MPEG-4 AVC / MPEG-4 part 10
# Match the second whitespace-separated field exactly (flag letters vary).
# libopenh264 has a different codec name and cannot decode all profiles.
if ffmpeg -hide_banner -decoders 2>/dev/null | awk '$2=="h264"{found=1} END{exit !found}'; then
    _done "Native h264 decoder present"
else
    echo "ERROR: native h264 decoder not found in 'ffmpeg -decoders'." >&2
    echo "       Check that full FFmpeg was installed correctly." >&2
    ffmpeg -hide_banner -decoders 2>/dev/null | grep -i h264 || true
    exit 1
fi

# ---------------------------------------------------------------------------
# Step 4: Verify makemkvcon still works
# ---------------------------------------------------------------------------
_step "4/4 Verify makemkvcon"

if ! command -v makemkvcon &>/dev/null; then
    _skip "makemkvcon not installed on this machine"
else
    # makemkvcon has no --version flag; use 'info disc:9999' which always
    # prints the version line before exiting with a "no disc" error.
    VER=$(timeout 30 makemkvcon -r info disc:9999 2>&1 | awk 'NR==1')
    if echo "${VER}" | grep -q "MakeMKV v"; then
        _done "makemkvcon still starts: ${VER}"
    else
        echo "ERROR: makemkvcon did not report a version after FFmpeg swap." >&2
        echo "       First line of output: ${VER}" >&2
        echo "       Run scripts/install_makemkv.sh to rebuild if needed." >&2
        exit 1
    fi
fi

echo ""
echo "=== setup_ffmpeg_full.sh complete ==="
