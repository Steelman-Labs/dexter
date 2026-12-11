#!/bin/sh
set -eu

UV_VERSION=0.13.13
PYTHON_VERSION=3.13
DEXTER_SOURCE="git+https://github.com/Steelman-Labs/dexter@2cd727a2f897d87336b4df2327a0be066f3a9159#subdirectory=mcp"

fail() {
    echo "dexter: $1" >&2
    exit 1
}

[ $# -eq 2 ] || fail "usage: run-dexter-mcp-linux.sh <plugin data folder> <plugin folder>"
[ -n "$1" ] || fail "the plugin data folder is empty"
[ -n "$2" ] || fail "the plugin folder is empty"
data_dir=$1
plugin_dir=$2
[ -d "$plugin_dir" ] || fail "the plugin folder does not exist: $plugin_dir"
mkdir -p "$data_dir"

case "$(uname -s)-$(uname -m)" in
    Linux-x86_64)
        target=x86_64-unknown-linux-gnu
        sha256=f5721ccf97321af0b405ca7d615a830a332848e3dfb293bcd93e95c829ab37a9
        ;;
    *)
        fail "Dexter-1 Wayland runs on Linux x86_64, and this machine is $(uname -s) $(uname -m)"
        ;;
esac

if [ -n "${DEXTER_CAPTURE_COMMAND:-}" ]; then
    capture_command=$DEXTER_CAPTURE_COMMAND
elif [ "${XDG_SESSION_TYPE:-}" = wayland ] || [ -n "${WAYLAND_DISPLAY:-}" ]; then
    capture_command='spectacle -b -n -o {path}'
else
    capture_command='import -window root {path}'
fi

case "$capture_command" in
    *"{path}"*) ;;
    *) fail "DEXTER_CAPTURE_COMMAND must include {path}, where the command writes its PNG" ;;
esac

set -f
set -- $capture_command
set +f
[ $# -gt 0 ] || fail "DEXTER_CAPTURE_COMMAND is empty"
capture_bin=$1
command -v "$capture_bin" >/dev/null 2>&1 || fail "capture command $capture_bin was not found in PATH"

input_mode=${DEXTER_LINUX_INPUT:-auto}
case "$input_mode" in
    auto)
        use_uinput=0
        if [ "${XDG_SESSION_TYPE:-}" = wayland ] || [ -n "${WAYLAND_DISPLAY:-}" ]; then
            use_uinput=1
        fi
        ;;
    uinput) use_uinput=1 ;;
    ydotool)
        use_uinput=0
        command -v ydotool >/dev/null 2>&1 || fail "DEXTER_LINUX_INPUT=ydotool but ydotool is not installed or missing from PATH"
        ;;
    pynput) use_uinput=0 ;;
    *) fail "DEXTER_LINUX_INPUT must be auto, uinput, ydotool or pynput" ;;
esac

if [ "$use_uinput" -eq 1 ] && { [ ! -e /dev/uinput ] || [ ! -w /dev/uinput ]; }; then
    fail "/dev/uinput is missing or not writable; enable the uinput module and grant this login access through the input group or a udev rule, then log in again"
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
    echo "$sha256  $archive" | sha256sum -c - >&2 \
        || fail "the uv download does not match its pinned sha256"
    tar -xzf "$archive" -C "$work_dir" >&2 || fail "could not unpack the uv download"
    mv -f "$work_dir/uv-$target/uv" "$uv" || fail "could not move uv into $uv_dir"
    rm -rf "$work_dir"
    trap - EXIT
fi

export UV_PYTHON_PREFERENCE=only-managed
exec "$uv" tool run --python "$PYTHON_VERSION" --from "$DEXTER_SOURCE" dexter-mcp-linux
