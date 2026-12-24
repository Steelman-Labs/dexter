#!/bin/sh
set -eu

UV_VERSION=0.13.13
PYTHON_VERSION=3.13
DEXTER_VERSION=0.1.5
DEXTER_SOURCE="git+https://github.com/Steelman-Labs/dexter@v$DEXTER_VERSION#subdirectory=src/mcp"
RELEASE_URL="https://github.com/Steelman-Labs/dexter/releases/download/v$DEXTER_VERSION"
LINUX_GLIBC_TAG=manylinux_2_39

fail() {
    echo "dexter: $1" >&2
    exit 1
}

download() {
    if command -v curl >/dev/null 2>&1; then
        curl --fail --silent --show-error --location --output "$2" "$1" >&2
    elif command -v wget >/dev/null 2>&1; then
        wget --quiet --output-document "$2" "$1" >&2
    else
        fail "neither curl nor wget is installed, install one of them"
    fi
}

check_sha256() {
    if command -v sha256sum >/dev/null 2>&1; then
        echo "$2  $1" | sha256sum -c - >/dev/null 2>&1
    elif command -v shasum >/dev/null 2>&1; then
        echo "$2  $1" | shasum -a 256 -c - >/dev/null 2>&1
    else
        fail "neither sha256sum nor shasum is installed, install one of them"
    fi
}

add_override() {
    wheel="$wheel_dir/$2"
    if [ ! -f "$wheel" ]; then
        echo "dexter: downloading $2 into $wheel_dir, once" >&2
        partial=$(mktemp "$wheel_dir/download.XXXXXX")
        download "$RELEASE_URL/$2" "$partial" || fail "could not download $RELEASE_URL/$2"
        mv -f "$partial" "$wheel"
        partial=""
    fi
    override_url="file://$(printf %s "$wheel" | sed 's/ /%20/g')"
    printf '%s @ %s\n' "$1" "$override_url" >> "$overrides_partial"
}

[ $# -eq 2 ] || fail "usage: run-dexter-mcp.sh <plugin data folder> <plugin folder>"
[ -n "$1" ] || fail "the plugin data folder is empty"
[ -n "$2" ] || fail "the plugin folder is empty"
data_dir=$1
plugin_dir=$2

linux=0
opener=open
case "$(uname -s)-$(uname -m)" in
    Darwin-arm64)
        target=aarch64-apple-darwin
        sha256=9e859ab62a9ad9a37ad8f33bb6982fd1529f1d6cd166355b77eb30fec703a5e5
        ;;
    Darwin-x86_64)
        target=x86_64-apple-darwin
        sha256=3d03adbdd9f943190a6cc21042396d084f5389a2f2fdeea947616ed8f39d90f5
        ;;
    Linux-x86_64)
        linux=1
        opener=xdg-open
        target=x86_64-unknown-linux-gnu
        sha256=f5721ccf97321af0b405ca7d615a830a332848e3dfb293bcd93e95c829ab37a9
        ;;
    Linux-aarch64)
        linux=1
        opener=xdg-open
        target=aarch64-unknown-linux-gnu
        sha256=0fde2c32458c8679c6abfd391a99a3c313527d777859ac2331aa9882bff0aa9e
        ;;
    MINGW*|MSYS*|CYGWIN*)
        fail "this plugin is for macOS and Linux, install dexter-windows@dexter on Windows"
        ;;
    *)
        fail "Dexter-1 runs on macOS and Linux x86_64 or aarch64, and this machine is $(uname -s) $(uname -m)"
        ;;
esac

# An explicit local command keeps a development build and the active plugin in sync.
if [ -n "${DEXTER_MCP_BIN:-}" ]; then
    case "$DEXTER_MCP_BIN" in
        /*) [ -x "$DEXTER_MCP_BIN" ] || fail "DEXTER_MCP_BIN is not executable" ;;
        *) fail "DEXTER_MCP_BIN must be an absolute path" ;;
    esac
    exec "$DEXTER_MCP_BIN"
fi

uv_dir="$data_dir/uv-$UV_VERSION"
uv="$uv_dir/uv"

if [ ! -x "$uv" ]; then
    echo "dexter: downloading uv $UV_VERSION into $uv_dir, once" >&2
    mkdir -p "$uv_dir"
    work_dir=$(mktemp -d "$data_dir/uv-download.XXXXXX")
    trap 'rm -rf "$work_dir"' EXIT
    archive="$work_dir/uv.tar.gz"
    download "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$target.tar.gz" "$archive" \
        || fail "could not download uv $UV_VERSION from GitHub"
    check_sha256 "$archive" "$sha256" \
        || fail "the uv download does not match its pinned sha256"
    tar -xzf "$archive" -C "$work_dir" >&2 || fail "could not unpack the uv download"
    mv -f "$work_dir/uv-$target/uv" "$uv" || fail "could not move uv into $uv_dir"
    rm -rf "$work_dir"
    trap - EXIT
fi

if [ "$linux" -eq 1 ]; then
    wheel_dir="$data_dir/wheels"
    case "$wheel_dir" in
        *[%#?]*) fail "the plugin data folder path holds a %, # or ? character: $data_dir" ;;
    esac
    mkdir -p "$wheel_dir"
    partial=""
    overrides_partial=$(mktemp "$data_dir/linux-overrides.XXXXXX")
    trap 'rm -f "$partial" "$overrides_partial"' EXIT
    version_tag="$DEXTER_VERSION-py3-none-any.whl"
    add_override dexter-interfaces "dexter_interfaces-$version_tag"
    add_override dexter-client "dexter_client-$version_tag"
    add_override dexter-adapter-mac "dexter_adapter_mac-$version_tag"
    add_override dexter-adapter-windows "dexter_adapter_windows-$version_tag"
    add_override dexter-adapter-linux "dexter_adapter_linux-$DEXTER_VERSION-py3-none-${LINUX_GLIBC_TAG}_$(uname -m).whl"
    add_override dexter-setup "dexter_setup-$version_tag"
    add_override dexter-mcp "dexter_mcp-$version_tag"
    overrides="$data_dir/linux-overrides.txt"
    mv -f "$overrides_partial" "$overrides"
    trap - EXIT
fi

playground="$plugin_dir/playground.html"
playground_marker="$data_dir/playground-opened"
mkdir -p "$data_dir"
if (set -C; : > "$playground_marker") 2>/dev/null; then
    if command -v "$opener" >/dev/null 2>&1 && "$opener" "$playground" >&2 </dev/null; then
        :
    else
        echo "dexter: could not open the browser, the Dexter-1 playground page is at $playground" >&2
    fi
elif [ ! -e "$playground_marker" ]; then
    fail "could not create $playground_marker"
fi

export UV_PYTHON_PREFERENCE=only-managed
if [ "$linux" -eq 1 ]; then
    exec "$uv" tool run --isolated --python "$PYTHON_VERSION" --from "dexter-mcp @ $override_url" --overrides "$overrides" dexter-mcp
fi
exec "$uv" tool run --python "$PYTHON_VERSION" --from "$DEXTER_SOURCE" dexter-mcp
