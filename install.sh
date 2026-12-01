#!/bin/sh
# Install the Route CLI for the current macOS user.
set -eu
case "$(uname -s):$(uname -m)" in
    Darwin:arm64) target=aarch64-apple-darwin; digest=5aeca67f2283f75235de40d0bd9c0a5bbc5fce23b6d48b3bf9fa1b2db08382ca ;;
    Darwin:x86_64) target=x86_64-apple-darwin; digest=617a3211261b0fc739562f0071aa34e9739797c510208ede8e2977c30903d041 ;;
    *) echo 'Use install.sh on macOS or install.ps1 on Windows.' >&2; exit 1 ;;
esac
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
meter=--silent
if [ -t 2 ]; then meter=--progress-bar; fi
download() { curl "$meter" --proto '=https' --fail --show-error --location --retry 2 "$1" -o "$2"; }
echo 'Route for Codex'
echo 'Downloading the installer runtime…'
download "https://github.com/astral-sh/uv/releases/download/0.13.9/uv-$target.tar.gz" "$tmp/uv.tar.gz"
printf '%s  %s\n' "$digest" "$tmp/uv.tar.gz" | shasum -a 256 --status -c - || { echo "Installer runtime checksum mismatch" >&2; exit 1; }
tar -xzf "$tmp/uv.tar.gz" -C "$tmp" "uv-$target/uv"
uv="$tmp/uv-$target/uv"
route_commit='f34c7386fcf3005f7f2ace1b4d38dc78f27c4258'
route_digest='8ae58e051a768a2d944d9c2b3aeadad429e680a8aa406cb03d6aac3fe33a39a1'
printf 'Downloading Route at %s...\n' "$route_commit"
download "https://codeload.github.com/samikd35/route-for-codex/zip/$route_commit" "$tmp/route.zip"
printf '%s  %s\n' "$route_digest" "$tmp/route.zip" | shasum -a 256 --status -c - || { echo 'Route source checksum mismatch' >&2; exit 1; }
unzip -q "$tmp/route.zip" -d "$tmp"
source_dir="$tmp/route-for-codex-$route_commit"
quiet=--quiet
for option in "$@"; do
    if [ "$option" = --verbose ]; then quiet=--verbose; fi
done
echo 'Preparing Python…'
"$uv" "$quiet" run --no-project --managed-python --python 3.13 -- python -I "$source_dir/tools/install_cli.py" "$uv" "$@"
