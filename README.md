# Claude Session Mover

Switch between your Claude accounts (say, personal and work) on a Mac without losing your Claude Code sessions.

The Claude desktop app's **Code** tab only lists the sessions started under the account you're signed into. Session Mover gives every account all your sessions, with their full history, so you have everything whichever account you use.

> Not an official Anthropic tool, and not affiliated with Anthropic. It works with how the Claude desktop app stores sessions today, and an app update could change that.

## Install

**With Homebrew:**

```
brew install MahdiMajdian/tap/session-mover
```

**Without Homebrew:** download this repository (Code → Download ZIP), unzip it, open Terminal, and run:

```
bash ~/Downloads/claude-session-mover-main/install.sh
```

That puts **Claude Session Mover.app** in Applications and adds the `session-mover` command. No Apple developer account is needed, and macOS won't block it.

## Using it

Open Terminal and type `session-mover`. (Without Homebrew you can also open it from Spotlight: ⌘Space, type "session".)

```
  Claude Session Mover
  Pick the account you want to use and press Enter. All your sessions come with you.

  ▸ Work                         84 sessions    6 missing, 8 out of date
    Personal                     88 sessions    has everything        ← signed in now

  Enter switch to this account    n rename    q quit
```

1. Pick the account you want to switch to with ↑ ↓ and press **Enter**. If the Claude app is open, it asks to close it first.
2. Open the Claude app, log out (click your name at the bottom left), and log in with that account. Your sessions are there.

Press **n** to name an account (for example "Personal" or "Work"), **u** to undo the last switch, and **q** to quit.

**Sidebar sections come along too.** The account you switch to gets the sections of the account you were using, with the same sessions in them, in the same order, and the same view settings. Sections it already has are reused, never duplicated. (If that ever can't be done, a message to recreate them is copied for you instead: start a Code session and paste it.)

Run it from the regular Terminal app, not a terminal inside Claude: switching closes the Claude app.

## First time

- Sign into each account once in the Claude app and start a session in its Code tab (typing "hi" is enough). An account only shows up after that.
- If it asks to install Apple's Command Line Tools, install them and run it again. It uses the Python that comes with them.

## Good to know

- **Nothing is ever deleted.** A session you delete in one account stays deleted there, and switching never brings it back.
- **Every switch is backed up** in `~/claude-session-backups/`, and **u** puts the sessions and the sidebar back the way they were.
- **Everything stays on your Mac.** Nothing is sent anywhere.
- **Memories need nothing:** Claude Code's memory and `CLAUDE.md` files are already shared by every account on your Mac.
- **Chats in the Chat tab** are saved online in each account, so they don't move.
- **Work accounts:** a session continued in another account is sent through that account. Check your company's rules.

## How it works

The Claude desktop app keeps one small file per Code session for each account, in `~/Library/Application Support/Claude/claude-code-sessions/<account>/<organization>/`. The conversations themselves live in `~/.claude/projects` and are already shared by every account. Session Mover copies the small files between accounts (newest copy wins, deleted sessions are respected) and rebuilds the app's list of archived sessions. Sidebar sections live in the app's own storage (a LevelDB database under `Local Storage`). While the app is closed, Session Mover adds the target account's sections there the same way the app itself writes, after backing the database up; the app picks them up when it opens.

## License

MIT
