#!/usr/bin/env bash
# Print how much disk space Localist.app takes and where it goes: the total,
# the Tauri shell, each sidecar, and how much of it is the same file stored
# more than once (the waste scripts/relink_sidecar_symlinks.sh removes).
# Used to measure each step of the app-size work before and after.
#
# Usage: scripts/report_app_size.sh [path/to/Localist.app]
#   defaults to /Applications/Localist.app

set -euo pipefail

APP="${1:-/Applications/Localist.app}"
[ -d "$APP/Contents" ] || { echo "error: $APP is not an app bundle" >&2; exit 1; }

mb() { du -sk "$1" | awk '{printf "%6.1f MB", $1 / 1024}'; }

echo "$(mb "$APP")  $(basename "$APP") (total)"
echo "$(mb "$APP/Contents/MacOS")  Contents/MacOS (Tauri shell)"
for d in "$APP"/Contents/Resources/*/; do
  echo "$(mb "$d")  Resources/$(basename "$d")"
done

# Regular files over 100 KB with identical content: every copy after the
# first is wasted space. Symlinks are not counted (find -type f).
find "$APP/Contents/Resources" -type f -size +100k -exec md5 -r {} + \
  | while read -r hash path; do
      printf '%s\t%s\n' "$hash" "$(stat -f %z "$path")"
    done \
  | sort \
  | awk -F'\t' '
      $1 == prev { dup += $2; copies++ }
      { prev = $1 }
      END { printf "%6.1f MB  in %d duplicate file copies\n", dup / 1048576, copies }'
