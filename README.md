# Atelier

A kanban board where every card you move to **To do** is picked up by a Claude Code agent on one of
your Macs. The agent works on its own, writes its progress on the card, asks you questions there, and
moves the card to **Done** with a short report. You follow it all from your phone.

![A card goes from an idea to Done: written, dragged to To do, the agent works and asks a question, the answer is typed on the card, the report lands in Done](docs/demo.gif)

```sh
curl -fsSL https://github.com/ne0r0mancer/atelier/releases/latest/download/install.sh | bash
```

macOS and Claude Code. About ten seconds, then the board opens. Free and open source (MIT).
[Website](https://ne0r0mancer.github.io/atelier/) · [Requirements](#requirements) · [How it works](#how-it-works)

**Who it's for:** you already use Claude Code, you keep several tasks going at once, and you're tired of
juggling terminal tabs or waiting at your desk for an agent to finish.

![The board](docs/board.png)

- **Backlog → To do → In progress → Done.** Drop an idea in the Backlog from your phone; drag it to To do
  and an agent starts within seconds, in the right project folder, in its own git worktree.
- **Follow it live.** Each card shows what the agent is doing right now, a live view of its terminal,
  its notes, and a step timeline.
- **Answer from the card.** Questions and Claude's permission prompts (folder trust, tool approvals)
  show up on the card with buttons. Anything you write on a card is typed straight into the agent's
  session; a comment on a finished card resumes the same conversation, even after its tab was closed.
- **Several Macs.** Run agents on as many Macs as you like; each card can name one, or go to whichever
  is free. With a single Mac, nothing about machines shows.
- **Move a card to another Mac.** On a card in progress, the machine menu offers “Move to…”: the
  session stops on the first Mac, its branch `atelier/<id>` (uncommitted work in a WIP commit) and its Claude
  conversation go through the board, and the other Mac resumes the same conversation in a worktree of its own.
  Nothing is pushed to a git remote.
- **Attachments.** Drop files or folders on a card, paste a screenshot, or pick photos from the phone;
  the agent gets them in its session, and can attach its own screenshots of the result.
- **Labels, projects, filters, archives**, light and dark themes, installable as an app from Safari.

![A card](docs/card.png)

The interface is in English, or in French: Settings → Language (the choice is kept by the board, for
every device).

## How it works

Three small pieces, no build step, Python standard library only:

| Piece | What it does | Runs |
|---|---|---|
| **Board** (`server.py`, `public/`) | The web page and a small JSON API. Cards are kept in one JSON file. | on one Mac (launchd) or in Docker |
| **Dispatcher** (`dispatcher.py`) | Every 5 s: claims the oldest To do card, opens a terminal session running `claude "/board-task <id>"` (an agterm tab, a Terminal or iTerm window, or tmux in the background), mirrors the screen to the card, types your comments in. No AI, no tokens while idle. | on each Mac that runs agents (launchd) |
| **Skill** (`skills/board-task`) | Tells the agent how to work a card: read it, note progress, ask, report, use a worktree, never push or deploy unless asked. | in `~/.claude/skills` |

Agents run with `claude --permission-mode auto`. Read what that allows before you install.

How the pieces fit together, and why they are built this way: [ARCHITECTURE.md](ARCHITECTURE.md).

## Requirements

- macOS, Python 3 (`xcode-select --install`), git
- [Claude Code](https://claude.com/claude-code), signed in
- A terminal for the agents, one of:
  - [agterm](https://github.com/umputun/agterm) with its command line tool (Help → Install Command Line Tool):
    each agent gets its own tab, in an "Atelier" workspace
  - or [tmux](https://github.com/tmux/tmux) (`brew install tmux`): each agent runs in a tmux session
    named `atelier-<card>`, shown in a Terminal.app or iTerm window, or left in the background
    (`tmux attach -t atelier-<card>` to look in)

  Pick it per machine in Settings → Machines (or `ATELIER_LAUNCHER=agterm|terminal|iterm|tmux` in
  `~/.config/atelier/env`). By default: agterm if it is installed, otherwise Terminal.
  Terminal and iTerm windows are opened with AppleScript: macOS asks once to let the dispatcher
  control them.
- Optional: [Tailscale](https://tailscale.com), to open the board from your phone
- Optional: [Smalt](https://getsmalt.com), to talk to an agent by voice (see Integrations)

## Install

One Mac, board and agents together, in one line (the latest release, from
[the releases](https://github.com/ne0r0mancer/atelier/releases)):

```bash
curl -fsSL https://github.com/ne0r0mancer/atelier/releases/latest/download/install.sh | bash
```

Or step by step:

```bash
mkdir -p ~/.atelier && curl -fsSL https://github.com/ne0r0mancer/atelier/releases/latest/download/atelier.tar.gz \
  | tar -xz --strip-components 1 -C ~/.atelier
~/.atelier/bin/atelier init --projects ~/dev
~/.atelier/bin/atelier install-board
~/.atelier/bin/atelier install-agent
open http://127.0.0.1:8904
```

`--projects` is the folder that holds your project folders: a card's project is a folder in it, and
the agent starts there.

### Another Mac running agents

On the other Mac, point it at the board and give it a name:

```bash
mkdir -p ~/.atelier && curl -fsSL https://github.com/ne0r0mancer/atelier/releases/latest/download/atelier.tar.gz \
  | tar -xz --strip-components 1 -C ~/.atelier
~/.atelier/bin/atelier init --url https://<board-host>.<tailnet>.ts.net/board --label "MacBook" --projects ~/dev
~/.atelier/bin/atelier install-agent
```

### Phone access (Tailscale)

The board listens on 127.0.0.1 only. To reach it from your phone or connect other Macs, publish it on
your tailnet and let only your own Tailscale login in, since a card starts a Claude session on your Mac.
One command does it all (and `atelier unshare` undoes it); `atelier open` then opens the new address:

```bash
atelier share
```

By hand, that is:

```bash
tailscale serve --bg --set-path=/board http://127.0.0.1:8904
```

Then in `~/.config/atelier/env` on the board's Mac:

```
ATELIER_AUTH=tailscale
ALLOWED_LOGINS=you@example.com
ATELIER_URL=https://<board-host>.<tailnet>.ts.net/board
```

and `atelier restart`. With `ATELIER_AUTH=tailscale` and an empty `ALLOWED_LOGINS`, nobody gets in.
The board only answers to 127.0.0.1 and to the host name in `ATELIER_URL`, so set it to your tailnet
address.
Dispatchers then use the tailnet URL too. On the phone, Safari → Share → Add to Home Screen; on a Mac,
Safari → File → Add to Dock.

### Docker instead of launchd

`docker compose up -d` runs the board behind nginx on 127.0.0.1:8904, with `ATELIER_AUTH=tailscale`
by default (put `ALLOWED_LOGINS=…` and `ATELIER_URL=…` in a `.env` next to `docker-compose.yml`).
Cards go to `./data/board.db`; backups, when turned on, to `./backups/` (set `ATELIER_BACKUPS` in `.env`
to use another folder of the host).

## Everyday commands

```bash
atelier status      # what runs here, and the settings
atelier update      # install the latest release (git pull in a git checkout), refresh the skill, restart
atelier version     # this Mac's version and the latest release
atelier rollback    # back to the version before the last update
atelier stop        # stop the board and the dispatcher on this Mac (or use Pause on the board)
atelier start
atelier logs
atelier uninstall   # removes the launchd jobs, CLI links and skill; keeps your cards and settings
```

Agents use the `board` command (`board show|note|ask|done|project <id> …`); so can you.

## Settings

`~/.config/atelier/env`, one `KEY=value` per line, written by `atelier init`, never committed:

| Key | Default | |
|---|---|---|
| `ATELIER_URL` | `http://127.0.0.1:8904` | where the board is |
| `ATELIER_MACHINE` | from the host name | this Mac's id on the board |
| `ATELIER_MACHINE_LABEL` | the Mac's name | how the board shows it |
| `ATELIER_PROJECTS` | `~/dev` | the folder holding your projects |
| `ATELIER_AUTH` | `none` | `none` (127.0.0.1 only) or `tailscale` |
| `ALLOWED_LOGINS` | | Tailscale logins allowed in, comma-separated |
| `ATELIER_PORT` | `8904` | board port |
| `ATELIER_DATA` | `data/board.db` | the board's SQLite database |
| `ATELIER_BACKUP_DIR` | `~/Backups/Atelier` | default backup folder (the settings can name another) |

On the board, the gear opens the settings: agents in parallel per Mac (10 by default), pause,
backups and integrations.

## Storage and backups

The board keeps everything in one SQLite file (`data/board.db`). An older `data/board.json` is
imported on first start and kept as `board.json.migrated`. Automatic backups are off by default: in
the settings, turn them on, choose every day or every week, a folder on the board's machine and how
many copies to keep (7 by default). Each copy is a complete `atelier-YYYY-MM-DD-HHMMSS.db`; to
restore one, stop the board and put it in place of `data/board.db`.

## Integrations

**Smalt** (off by default). [Smalt](https://getsmalt.com) is a Mac dictation app that also talks
with Claude Code agents. Turned on in the board's settings (offered only when a Mac on the board has
Smalt), cards get a **Talk** button: the agent connects to Smalt and you talk with it, and its
voice conversations are summarised on the card. It always talks to the session that works the card
(typed into it), from any device; a closed session is reopened straight into voice.
Voice goes through the Mac the agent runs on. Opened on another Mac where Smalt 0.1.41+ is installed
(and on the agent's Mac too), the button reads **Talk · via <Mac>**: it opens a `smalt://session` link,
and this Mac's Smalt talks to that Mac's (pair them once in Smalt › Settings › Assistant › Talk to
another Mac). With an older Smalt on either Mac, the button stays off there and says where the agent runs.

## Security

- The board is a remote control for Claude sessions on your Macs. Keep it on 127.0.0.1, or behind
  Tailscale with `ATELIER_AUTH=tailscale` and your own login only.
- Agents run in Claude Code's auto permission mode, in a worktree per card, told never to push,
  deploy, publish or delete unless the card asks.
- Writes need an `X-Atelier` header and a matching Origin, and the board only answers to its own host
  names, so another web page open in your browser can't create cards (CSRF, DNS rebinding).
- Folder trust and permission prompts are never answered for you: they wait on the card for your
  click, and an answer only goes through if the same prompt is still on the screen.

## License

MIT
