#!/bin/bash
# Runs Claude Session Mover in this Terminal window.
printf '\033]0;Claude Session Mover\007'
printf '\033[8;40;140t'   # make the window 140×40
HERE="$(cd "$(dirname "$0")" && pwd)"
if ! /usr/bin/python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1; then
  echo "Claude Session Mover needs Python 3, which comes with Apple's Command Line Tools."
  echo "A window to install them should appear. Install, then open Session Mover again."
  /usr/bin/xcode-select --install >/dev/null 2>&1
  exit 1
fi
# The first time, offer to add the `session-mover` terminal command.
STATE="${SESSION_MOVER_DIR:-$HOME/Library/Application Support/Claude Session Mover}"
if [ ! -e "$STATE/command-asked" ] && ! command -v session-mover >/dev/null 2>&1; then
  mkdir -p "$STATE"; touch "$STATE/command-asked"
  printf "Add the command \033[1msession-mover\033[0m so you can open this from any terminal? [Y/n] "
  read -r a
  case "$a" in [Nn]*) ;; *) bash "$HERE/install-command.sh"; sleep 2 ;; esac
fi

/usr/bin/python3 "$HERE/session_mover.py" "$@"
