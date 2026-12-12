#!/bin/bash
# Adds the `session-mover` terminal command, pointing at this copy of the app.
# Safe to run again. Prints where it put the command.
APP="$(cd "$(dirname "$0")/../.." && pwd)"
CMD_HOME="${SESSION_MOVER_TEST_HOME:-$HOME}"

pick_dir() {
  for d in /usr/local/bin /opt/homebrew/bin; do
    [ -n "$SESSION_MOVER_TEST_HOME" ] && break
    if [ -d "$d" ] && [ -w "$d" ]; then echo "$d"; return; fi
  done
  echo "$CMD_HOME/.local/bin"
}

DIR="$(pick_dir)"
mkdir -p "$DIR"
cat > "$DIR/session-mover" <<WRAP
#!/bin/bash
# Claude Session Mover: switch Claude accounts without losing Code sessions.
APP="$APP"
if [ ! -d "\$APP" ]; then   # the app was moved: find it again
  APP="\$(mdfind 'kMDItemCFBundleIdentifier == "local.claude-session-mover"' 2>/dev/null | head -1)"
fi
if [ -z "\$APP" ] || [ ! -d "\$APP" ]; then
  echo "Can't find Claude Session Mover.app. Open it once from Finder, and it sets this command up again."
  exit 1
fi
exec bash "\$APP/Contents/Resources/run.command" "\$@"
WRAP
chmod +x "$DIR/session-mover"

# Make sure the folder is on PATH for new terminal windows.
case ":$PATH:" in
  *":$DIR:"*) ;;
  *)
    RC="$CMD_HOME/.zshrc"; [ "$(basename "${SHELL:-zsh}")" = "bash" ] && RC="$CMD_HOME/.bash_profile"
    LINE="export PATH=\"$DIR:\$PATH\"  # added by Claude Session Mover"
    grep -qsF "added by Claude Session Mover" "$RC" || printf '\n%s\n' "$LINE" >> "$RC"
    echo "Added $DIR to your PATH in $RC (new terminal windows will have it)."
    ;;
esac
echo "The command session-mover now opens Claude Session Mover."
