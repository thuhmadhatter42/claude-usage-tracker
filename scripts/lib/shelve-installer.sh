#!/bin/bash
set -eE -o pipefail
SCRIPT_LABEL="shelve"
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/common.sh"

DMG="${1:?usage: shelve-installer.sh <dmg> <AppName> <folder>}"
APP_NAME="${2:?usage: shelve-installer.sh <dmg> <AppName> <folder>}"
SHELF="${3:?usage: shelve-installer.sh <dmg> <AppName> <folder>}"
TRASH="${JUSAGE_TRASH:-/usr/bin/trash}"
NAME="$(basename "$DMG")"

[ -f "$DMG" ] || die "no installer at $DMG"
[[ "$NAME" =~ ^"$APP_NAME"-[0-9]+\.[0-9]+\.[0-9]+\.dmg$ ]] || die "$NAME is not named $APP_NAME-<N.N.N>.dmg: only a finished installer is shelved"
[ -d "$SHELF" ] || die "no installers folder at $SHELF"
xcrun stapler validate "$DMG" >/dev/null 2>&1 || die "$DMG is not stapled: only a notarized installer is shelved"

if [ -e "$SHELF/$NAME" ]; then
  cmp -s "$DMG" "$SHELF/$NAME" || die "$SHELF/$NAME already exists and differs: a version is never overwritten (bump VERSION)"
else
  cp "$DMG" "$SHELF/.$NAME.partial"
  cmp -s "$DMG" "$SHELF/.$NAME.partial" || die "the copy in $SHELF differs from $DMG"
  mv "$SHELF/.$NAME.partial" "$SHELF/$NAME"
fi

for old in "$SHELF/$APP_NAME"-[0-9]*.dmg; do
  [ "$old" != "$SHELF/$NAME" ] || continue
  "$TRASH" "$old" || die "could not move $old to the Trash"
  log "to the Trash: $old"
done
log "SHELVED: $SHELF/$NAME"
