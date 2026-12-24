#!/bin/bash
# Builds the files a release publishes for this kind of computer into a directory:
# the packed program, its checksum, and the installer that belongs to them.
#
#   PYTHON=venv/bin/python packaging/build.sh OUTDIR    (needs pyinstaller)
set -euo pipefail

python="${PYTHON:-python}"
mkdir -p "$1"
out="$(cd "$1" && pwd)"
cd "$(dirname "$0")/.."
repo="$PWD"
version="$("$python" -c 'import chronicle; print(chronicle.__version__)')"
case "$(uname -s)/$(uname -m)" in
    Darwin/arm64) name=chronicle-darwin-arm64 ;;
    Linux/x86_64) name=chronicle-linux-x86_64 ;;
    *) echo "no release is built on $(uname -sm)" >&2; exit 1 ;;
esac

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
echo "from chronicle import loading; loading.begin()" >"$work/first.py"  # before anything of PyInstaller's own
# Folders and terminals are UTF-8 also where LANG says otherwise, such as LANG=en_US on some Linux systems.
"$python" -m PyInstaller --name chronicle --onedir --noupx --noconfirm --log-level WARN \
    --paths "$repo" --collect-submodules chronicle --add-data "$repo/chronicle/assets:chronicle/assets" \
    --runtime-hook "$work/first.py" --python-option "X utf8=1" \
    --distpath "$work" --workpath "$work/build" --specpath "$work" chronicle/_entrypoint.py
mv "$work/chronicle" "$work/$name"

diff -r "$repo/chronicle/assets" "$work/$name/_internal/chronicle/assets"
[ "$("$work/$name/chronicle" --version)" = "chronicle $version" ]
[ "$(uname -s)" != Darwin ] || codesign --verify --strict "$work/$name/chronicle"

COPYFILE_DISABLE=1 tar -czf "$out/$name.tar.gz" -C "$work" "$name"
cd "$out"
if command -v sha256sum >/dev/null; then sha256sum "$name.tar.gz"; else shasum -a 256 "$name.tar.gz"; fi >"$name.tar.gz.sha256"
sed "s/^RELEASE=\"\"\$/RELEASE=\"v$version\"/" "$repo/install.sh" >install.sh
grep -q "^RELEASE=\"v$version\"\$" install.sh
