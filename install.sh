#!/bin/bash
# Installs Claude Session Mover on this Mac, no Apple developer account needed.
#
#   bash install.sh
#
# Copies the app into Applications, clears the "downloaded from the internet"
# mark on this app only (so macOS doesn't block it), and adds the
# `session-mover` terminal command.

set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="$HERE/Claude Session Mover.app"
DEST_DIR="${SESSION_MOVER_TEST_APPS:-/Applications}"
[ -d "$SRC" ] || { echo "Claude Session Mover.app isn't next to this script. Keep them in the same folder."; exit 1; }
[ -w "$DEST_DIR" ] || DEST_DIR="$HOME/Applications"
mkdir -p "$DEST_DIR"
DEST="$DEST_DIR/Claude Session Mover.app"

if [ "$SRC" != "$DEST" ]; then
  rm -rf "$DEST"
  ditto "$SRC" "$DEST"
fi
xattr -dr com.apple.quarantine "$DEST" 2>/dev/null || true
chmod +x "$DEST/Contents/MacOS/Claude Session Mover" "$DEST/Contents/Resources/"*.sh "$DEST/Contents/Resources/run.command"

bash "$DEST/Contents/Resources/install-command.sh"
STATE="${SESSION_MOVER_DIR:-$HOME/Library/Application Support/Claude Session Mover}"
mkdir -p "$STATE" && touch "$STATE/command-asked"

echo
echo "✓ Installed in $DEST_DIR."
echo "  Open it from Spotlight (⌘Space, type \"session\"), or type: session-mover"
