#!/bin/bash
# Checks the files of a release and publishes them on GitHub.
#
#   packaging/release.sh check DIR            are these the files of this version, whole and nothing else?
#   packaging/release.sh publish DIR vX.Y.Z   (needs gh, GH_TOKEN and GH_REPO)
set -euo pipefail

NAMES=(chronicle-darwin-arm64 chronicle-linux-x86_64)

fail() {
    printf 'ERROR: %s\n' "$1" >&2
    exit 1
}

verify() {
    if command -v sha256sum >/dev/null; then sha256sum --check --strict "$1"; else shasum -a 256 --check --strict "$1"; fi
}

check() {
    local name expected version
    version="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$(dirname "$0")/../chronicle/__init__.py")"
    cd "$1"
    expected="$(printf '%s\n' "${NAMES[@]/%/.tar.gz}" "${NAMES[@]/%/.tar.gz.sha256}" install.sh | LC_ALL=C sort)"
    [ "$(LC_ALL=C ls -A)" = "$expected" ] || fail "These are not the files of a release, which are $(echo "$expected" | tr '\n' ' ')"
    for name in "${NAMES[@]}"; do
        [ "$(awk '{print $2}' "$name.tar.gz.sha256")" = "$name.tar.gz" ] || fail "$name.tar.gz.sha256 is about another file."
        verify "$name.tar.gz.sha256" || fail "$name.tar.gz is damaged."
        [ "$(tar -tzf "$name.tar.gz" | cut -d/ -f1 | sort -u)" = "$name" ] || fail "$name.tar.gz holds something else."
    done
    grep -qx "RELEASE=\"v$version\"" install.sh || fail "install.sh does not belong to version $version."
    echo "These are the files of $version."
}

publish() {
    local files="$1" tag="$2" known stored options newest
    (check "$files")
    # From the list, where no answer is a failure and not taken for no release.
    known="$(gh release list --limit 100 --json tagName,isDraft --jq ".[] | select(.tagName == \"$tag\") | .isDraft")" \
        || fail "GitHub does not tell which releases there are. Nothing was published."
    case "$known" in
        *false*) fail "$tag is already published." ;;
        *true*) gh release delete "$tag" --yes ;;
    esac
    gh release create "$tag" "$files"/* --draft --verify-tag --generate-notes --title "Chronicle ${tag#v}"
    stored="$(mktemp -d)"
    gh release download "$tag" --dir "$stored"
    diff -r "$files" "$stored" || fail "GitHub stored something else than what was tested. $tag stays a draft."
    if [[ "$tag" =~ ^v[0-9.]+$ ]]; then
        # Two releases can overtake each other, so the newest is found out here and not taken to be this one.
        newest="$(gh release list --exclude-drafts --exclude-pre-releases --limit 100 --json tagName --jq '.[].tagName')"
        newest="$(printf '%s\n' "$tag" "$newest" | sort -V | tail -n 1)"
        if [ "$newest" = "$tag" ]; then options=(--latest); else options=(--latest=false); fi
    else
        options=(--prerelease)
    fi
    gh release edit "$tag" --draft=false "${options[@]}"
}

case "${1:-} $#" in
    "check 2") check "$2" ;;
    "publish 3") publish "$2" "$3" ;;
    *) fail "usage: packaging/release.sh check DIR | publish DIR vX.Y.Z" ;;
esac
