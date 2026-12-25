#!/bin/bash
# Installs or updates Chronicle for the current user.
#
#   curl -fsSLO https://github.com/ehzawad/claude-prompt-history/releases/latest/download/install.sh
#   bash install.sh [--version vX.Y.Z] [--service | --no-service]
#
# --service turns the background service on, --no-service turns it off. Without
# them it stays as it is, which is off after the first installation.
#
# Environment:
#   CHRONICLE_HOME      where Chronicle keeps its data and program (default: ~/.chronicle)
#   CHRONICLE_VERSION   same as --version
#   CHRONICLE_BASE_URL  a mirror of the releases page
#
# This script downloads, checks and unpacks a release. The unpacked program then
# switches to itself and undoes that if anything goes wrong (chronicle/install.py).
set -euo pipefail

# The copy published with a release names that release here.
RELEASE=""

RELEASES="${CHRONICLE_BASE_URL:-https://github.com/ehzawad/claude-prompt-history/releases}"
DOWNLOAD=""
NEW=""

fail() {
    printf 'ERROR: %s\n' "$1" >&2
    exit 1
}

platform() {
    case "$(uname -s)/$(uname -m)" in
        Darwin/arm64) echo darwin-arm64 ;;
        Linux/x86_64) echo linux-x86_64 ;;
        Darwin/x86_64)
            [ "$(sysctl -n sysctl.proc_translated 2>/dev/null)" = 1 ] && echo darwin-arm64 && return
            fail "There is no build for Macs with an Intel processor." ;;
        *) fail "There is no build for $(uname -s) on $(uname -m), only for macOS on Apple silicon and Linux on x86_64." ;;
    esac
}

chronicle_home() {
    local target
    case "${CHRONICLE_HOME:-}" in
        "") ;;
        /*) echo "${CHRONICLE_HOME%/}"; return ;;
        \~) echo "$HOME"; return ;;
        \~/*) echo "$HOME/${CHRONICLE_HOME#??}"; return ;;
        *) echo "$PWD/$CHRONICLE_HOME"; return ;;
    esac
    # An update keeps the place the installed command belongs to.
    target="$(readlink "$HOME/.local/bin/chronicle" || true)"
    case "$target" in
        /*/runtime/current/chronicle) target="${target%/runtime/current/chronicle}" ;;
        /*/runtime/chronicle) target="${target%/runtime/chronicle}" ;;
        *) target="" ;;
    esac
    if [ -n "$target" ] && [ -d "$target" ]; then echo "$target"; else echo "$HOME/.chronicle"; fi
}

latest_version() {
    local url
    url="$(curl -fsSL -o /dev/null -w '%{url_effective}' "$RELEASES/latest")" \
        || fail "Cannot reach $RELEASES. Nothing was changed."
    case "$url" in
        */tag/v*) echo "${url##*/tag/}" ;;
        *) fail "Cannot tell the latest version from $url. Name one with --version." ;;
    esac
}

checksum() {
    if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | awk '{print $1}'
}

clean_up() {
    [ -z "$DOWNLOAD" ] || rm -rf "$DOWNLOAD"
    if [ -n "$NEW" ] && [ "$(readlink "$(dirname "$NEW")/current" || true)" != "$(basename "$NEW")" ]; then
        rm -rf "$NEW"
        if rmdir "$CHRONICLE_HOME/runtime" 2>/dev/null; then
            rm -f "$CHRONICLE_HOME/chronicle-commands.lock"
            rmdir "$CHRONICLE_HOME" 2>/dev/null || true
        fi
    fi
}

main() {
    local version="${CHRONICLE_VERSION:-${RELEASE:-latest}}" options=() target name url expected actual said
    while [ $# -gt 0 ]; do
        case "$1" in
            --version) [ $# -ge 2 ] || fail "--version needs a version, such as v1.0.0"; version="$2"; shift ;;
            --service|--no-service) options=("$1") ;;
            -h|--help) echo "usage: bash install.sh [--version vX.Y.Z] [--service | --no-service]"; return ;;
            *) fail "Unknown option: $1" ;;
        esac
        shift
    done

    umask 077
    # Chronicle 0.12 runs this with its own libraries in the way of the system's programs.
    case "${LD_LIBRARY_PATH:-}" in
        */runtime/_internal*) export LD_LIBRARY_PATH="${LD_LIBRARY_PATH_ORIG:-}"; [ -n "$LD_LIBRARY_PATH" ] || unset LD_LIBRARY_PATH ;;
    esac
    [ -n "${HOME:-}" ] || fail "HOME is not set."
    if [ "$(id -u)" = 0 ] && [ -n "${SUDO_USER:-}" ]; then
        fail "Run this as yourself, without sudo. Chronicle is installed for one user."
    fi
    target="$(platform)"
    for name in curl tar awk; do
        command -v "$name" >/dev/null || fail "$name is needed and was not found."
    done
    CHRONICLE_HOME="$(chronicle_home)"
    export CHRONICLE_HOME

    [ "$version" != latest ] || version="$(latest_version)"
    version="v${version#v}"
    case "$version" in
        v0.*) fail "This installer is for Chronicle 1.0 and newer, not for $version. Nothing was changed." ;;
        v[0-9]*.[0-9]*.[0-9]*) ;;
        *) fail "$version is not a version; an example is v1.0.0" ;;
    esac

    trap clean_up EXIT
    trap 'exit 130' INT TERM HUP
    DOWNLOAD="$(mktemp -d)"
    name="chronicle-$target.tar.gz"
    url="$RELEASES/download/$version/$name"
    echo "Downloading Chronicle ${version#v} for $target"
    # curl 8.14, which macOS 27 has, forgets a failure when it may retry.
    if ! curl -fsSL --retry 2 -o "$DOWNLOAD/$name.sha256" "$url.sha256" || [ ! -f "$DOWNLOAD/$name.sha256" ]; then
        fail "Cannot download $url.sha256. Nothing was changed."
    fi
    if ! curl -fL --retry 2 --progress-bar -o "$DOWNLOAD/$name" "$url" || [ ! -f "$DOWNLOAD/$name" ]; then
        fail "Cannot download $url. Nothing was changed."
    fi
    expected="$(awk 'NR == 1 {print $1}' "$DOWNLOAD/$name.sha256")"
    actual="$(checksum "$DOWNLOAD/$name")"
    if [ -z "$expected" ] || [ "$expected" != "$actual" ]; then
        fail "The download is damaged: its SHA-256 is $actual, not ${expected:-given}. Nothing was changed."
    fi

    { mkdir -p "$CHRONICLE_HOME/runtime" && NEW="$(mktemp -d "$CHRONICLE_HOME/runtime/${version#v}-XXXXXX")"; } \
        || fail "Cannot make a folder in $CHRONICLE_HOME/runtime. Nothing was changed. On a full disk, make room, then try again."
    tar -xzf "$DOWNLOAD/$name" -C "$NEW" --strip-components 1 || fail "Cannot unpack the download. Nothing was changed."
    if [ "$target" = darwin-arm64 ]; then
        xattr -dr com.apple.quarantine "$NEW" 2>/dev/null || true
    fi
    said="$("$NEW/chronicle" --version </dev/null 2>&1)" || fail "The program does not run on this computer. Nothing was changed.
$said"
    [ "$said" = "chronicle ${version#v}" ] || fail "The download holds \"$said\", not ${version#v}. Nothing was changed."

    "$NEW/chronicle" finish-install ${options[@]+"${options[@]}"} </dev/null
}

main "$@"
