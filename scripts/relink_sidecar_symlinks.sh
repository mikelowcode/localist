#!/usr/bin/env bash
# Restore the symlinks Tauri's bundler loses when it copies the PyInstaller
# sidecars (backend/packaging/dist/<sidecar>/) into Localist.app as
# bundle.resources.
#
# Tauri's resource copy follows symlinks: a link to a file becomes a full
# copy of that file, and a link to a directory is dropped. In the sidecars
# that means the 6.4 MB Python binary is stored three times in each one
# (_internal/Python, Python.framework/Python, Versions/3.13/Python), every
# PIL/.dylibs image library is stored twice in localist-mcp, and
# Python.framework loses its Versions/Current and Resources links.
#
# For every symlink in the dist folder, this puts the same symlink back at
# the same place in the .app. A copied file or folder is replaced only if it
# is identical to what the link points at inside the .app; anything else
# stops the script, so it never changes what the sidecar actually runs.
#
# Run it after `npm run tauri:build` and before re-signing the .app: the
# signature must cover the final bundle.
#
# Usage: scripts/relink_sidecar_symlinks.sh <path/to/Localist.app> [dist_dir]
#   dist_dir defaults to backend/packaging/dist in this repo.

set -euo pipefail

APP="${1:?usage: relink_sidecar_symlinks.sh <path/to/Localist.app> [dist_dir]}"
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DIST="${2:-$REPO_ROOT/backend/packaging/dist}"
RES="$APP/Contents/Resources"

[ -d "$RES" ] || { echo "error: $RES not found" >&2; exit 1; }
[ -d "$DIST" ] || { echo "error: $DIST not found" >&2; exit 1; }

kb_before=$(du -sk "$RES" | cut -f1)
relinked=0

for sidecar_src in "$DIST"/*/; do
  sidecar="$(basename "$sidecar_src")"
  sidecar_dst="$RES/$sidecar"
  if [ ! -d "$sidecar_dst" ]; then
    echo "skip: $sidecar is not in the app"
    continue
  fi

  # Directory links first, deepest first: Python.framework/Resources points
  # through Versions/Current, so Current has to exist before Resources can
  # be checked. File links come after, for the same reason
  # (Python.framework/Python -> Versions/Current/Python).
  links=$(
    cd "$sidecar_src"
    find . -type l | sed 's|^\./||' | while IFS= read -r rel; do
      if [ -d "$rel" ]; then kind=0; else kind=1; fi
      depth=$(printf '%s' "$rel" | awk -F/ '{print NF}')
      printf '%s\t%s\t%s\n' "$kind" "$((100 - depth))" "$rel"
    done | sort -t $'\t' -k1,1n -k2,2n | cut -f3
  )

  while IFS= read -r rel; do
    [ -n "$rel" ] || continue
    target="$(readlink "$sidecar_src/$rel")"
    dest="$sidecar_dst/$rel"
    resolved="$(dirname "$dest")/$target"

    if [ -L "$dest" ]; then
      if [ "$(readlink "$dest")" = "$target" ]; then continue; fi
      echo "error: $sidecar/$rel is a symlink to $(readlink "$dest"), expected $target" >&2
      exit 1
    fi
    if [ ! -e "$resolved" ]; then
      echo "error: $sidecar/$rel -> $target, but the target is not in the app" >&2
      exit 1
    fi

    if [ -d "$dest" ]; then
      diff -rq "$dest" "$resolved" >/dev/null \
        || { echo "error: $sidecar/$rel differs from $target; not replacing it" >&2; exit 1; }
      rm -rf "$dest"
    elif [ -e "$dest" ]; then
      cmp -s "$dest" "$resolved" \
        || { echo "error: $sidecar/$rel differs from $target; not replacing it" >&2; exit 1; }
      rm -f "$dest"
    fi
    ln -s "$target" "$dest"
    relinked=$((relinked + 1))
  done <<< "$links"
done

kb_after=$(du -sk "$RES" | cut -f1)
echo "relinked $relinked symlink(s); Resources $((kb_before / 1024)) MB -> $((kb_after / 1024)) MB"
