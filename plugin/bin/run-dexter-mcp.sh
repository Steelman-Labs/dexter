#!/bin/sh
set -eu

UV_VERSION=0.13.13
PYTHON_VERSION=3.13
DEXTER_SOURCE="git+https://github.com/Steelman-Labs/dexter@v0.1.0#subdirectory=mcp"
LINUX_SOURCE="${DEXTER_LINUX_SOURCE:-git+https://github.com/Steelman-Labs/dexter@main#subdirectory=client_linux}"

fail() {
    echo "dexter: $1" >&2
    exit 1
}

[ $# -eq 2 ] || fail "usage: run-dexter-mcp.sh <plugin data folder> <plugin folder>"
[ -n "$1" ] || fail "the plugin data folder is empty"
[ -n "$2" ] || fail "the plugin folder is empty"
data_dir=$1
plugin_dir=$2

case "$(uname -s)-$(uname -m)" in
    Darwin-arm64)
        platform=darwin
        target=aarch64-apple-darwin
        sha256=9e859ab62a9ad9a37ad8f33bb6982fd1529f1d6cd166355b77eb30fec703a5e5
        ;;
    Darwin-x86_64)
        platform=darwin
        target=x86_64-apple-darwin
        sha256=3d03adbdd9f943190a6cc21042396d084f5389a2f2fdeea947616ed8f39d90f5
        ;;
    Linux-x86_64)
        platform=linux
        target=x86_64-unknown-linux-gnu
        sha256=f5721ccf97321af0b405ca7d615a830a332848e3dfb293bcd93e95c829ab37a9
        ;;
    Linux-aarch64|Linux-arm64)
        platform=linux
        target=aarch64-unknown-linux-gnu
        sha256=0fde2c32458c8679c6abfd391a99a3c313527d777859ac2331aa9882bff0aa9e
        ;;
    *)
        fail "no Dexter-1 build for $(uname -s) $(uname -m)"
        ;;
esac

playground_marker="$data_dir/playground-opened"

if [ ! -e "$playground_marker" ]; then
    mkdir -p "$data_dir"
    if [ "$platform" = linux ]; then
        opener=xdg-open
    else
        opener=open
    fi
    if "$opener" "$plugin_dir/playground.html" >&2; then
        touch "$playground_marker"
    else
        echo "dexter: could not open $plugin_dir/playground.html in the browser, the next start tries again" >&2
    fi
fi

uv_dir="$data_dir/uv-$UV_VERSION"
uv="$uv_dir/uv"

if [ ! -x "$uv" ]; then
    echo "dexter: downloading uv $UV_VERSION into $uv_dir, once" >&2
    mkdir -p "$uv_dir"
    work_dir=$(mktemp -d "$data_dir/uv-download.XXXXXX")
    trap 'rm -rf "$work_dir"' EXIT
    archive="$work_dir/uv.tar.gz"
    curl --fail --silent --show-error --location --output "$archive" \
        "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$target.tar.gz" >&2 \
        || fail "could not download uv $UV_VERSION from GitHub"
    echo "$sha256  $archive" | shasum -a 256 -c - >&2 \
        || fail "the uv download does not match its pinned sha256"
    tar -xzf "$archive" -C "$work_dir" >&2 || fail "could not unpack the uv download"
    mv -f "$work_dir/uv-$target/uv" "$uv" || fail "could not move uv into $uv_dir"
    rm -rf "$work_dir"
    trap - EXIT
fi

export UV_PYTHON_PREFERENCE=only-managed

if [ "$platform" = darwin ]; then
    exec "$uv" tool run --python "$PYTHON_VERSION" --from "$DEXTER_SOURCE" dexter-mcp
fi

# On Linux the client needs the distribution's PyGObject (Gio for the D-Bus portals and
# the KWin bridge, GstApp for the PipeWire pipeline); a uv-managed interpreter cannot see
# those system packages, so the venv is built on top of the system python instead.
venv="$data_dir/linux-venv"
if [ ! -x "$venv/bin/dshcu-mcp" ]; then
    echo "dexter: installing the Linux client into $venv, once" >&2
    system_python=$(command -v python3) || fail "python3 is required for the Linux client"
    "$uv" venv --system-site-packages --python "$system_python" "$venv" >&2 \
        || fail "could not create the Linux client venv"
    "$uv" pip install --python "$venv/bin/python" "$LINUX_SOURCE" >&2 \
        || fail "could not install the Linux client"
fi

# One-time machine setup: portal identity, the .desktop file the portal attributes captures
# to, capture backend, output scale.  It is advisory: a failure here still lets the agent
# start and report the problem itself.
"$venv/bin/dshcu" setup >&2 || echo "dexter: setup reported problems, the tools explain them at runtime" >&2

exec "$venv/bin/dshcu-mcp"
