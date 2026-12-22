# Atelier architecture

How Atelier is built and why. To install or use it, see the [README](README.md). To ship a release,
see [docs/releasing.md](docs/releasing.md).

## The idea

Claude Code can work for a long time on its own, but someone still has to start each session, notice
when it is stuck on a question or a permission prompt, and type the answer into the right tab.

Atelier puts a kanban board in front of those sessions. A card is a task. Move it to **To do** (from
your phone if you like) and a Claude Code session starts on one of your Macs. The agent reports on the
card, you answer on the card, and the agent moves it to **Done**. You open the terminal only if you
want to.

## Principles

1. **The board is the record, the terminal is the truth.** The board only holds what the agent and
   the dispatcher write to it. The dispatcher reads each session's screen and copies what matters.
2. **No AI outside the agents.** The dispatcher is a plain 5-second loop that costs no tokens. All
   judgment happens in the Claude session, guided by the `board-task` skill.
3. **Standard library only, no build step.** Python standard library and one HTML file. Installing is
   copying a folder; updating is swapping it.
4. **Claude Code stays unmodified.** Atelier drives the real `claude` CLI in a real terminal (agterm
   or tmux) by typing into it and reading its screen. You can always open the tab and take over.
5. **Anything irreversible needs a human.** Trust and permission dialogs are never answered for you.
   Agents work in their own git worktree and don't push, deploy or delete unless the card asks.

## The pieces

```mermaid
flowchart LR
  phone["Phone / browser<br/>public/index.html"] -- "HTTPS (tailscale serve)<br/>poll every 3 s" --> board
  subgraph boardmac["Board Mac (or Docker)"]
    board["Board<br/>server.py + SQLite"]
  end
  subgraph agentmac["Each Mac that runs agents"]
    disp["Dispatcher<br/>dispatcher.py (launchd)"]
    term["agterm tab / tmux session<br/>bin/run-card → claude /board-task ID"]
    cli["board CLI<br/>bin/board"]
    disp -- "open session, read screen,<br/>type comments and answers" --> term
    term -- "the agent runs" --> cli
  end
  disp -- "claim, heartbeat,<br/>session state" --> board
  cli -- "show / note / ask / done / attach" --> board
```

| Piece | File | Role |
|---|---|---|
| Board | `server.py`, `public/` | JSON API and web page. The single source of state. |
| Dispatcher | `dispatcher.py` | One per agent Mac. Claims cards, opens sessions, links screens and cards. |
| Session launcher | `bin/run-card` | Starts or resumes `claude` for one card. |
| Agent CLI | `bin/board` | How the agent (or you) reads and writes a card. |
| Skill | `skills/board-task/SKILL.md` | The rules the agent follows. |
| Admin CLI | `bin/atelier` | Install, launchd jobs, Tailscale, update, rollback, release. |
| Mac app (dormant) | `desktop/` | pywebview bundle with Sparkle updates. Not shipped. |

Everything talks to the board over HTTP and nothing else. One board serves any number of
dispatchers, on any Mac.

## The board (`server.py`, `public/index.html`)

**Storage.** One SQLite file, `data/board.db`: a `cards` table where each card is a JSON document,
and a `meta` table (settings, dispatcher heartbeats, projects). New fields need no migration. Each
request takes one global lock, loads, mutates and saves what changed. That is plenty for one owner
and a few Macs, and it makes claiming a card atomic.

**A card** holds its whole story: title, details, project, column, an optional target machine
(`host`), `needs_you`, the comment thread, attachments, column history, and a `session` object owned
by the dispatcher (status, machine, terminal tab, Claude session id, screen tail, pending dialog).

**API.** The full list is in the docstring of `server.py`. The ones that drive the workflow:

- `POST /api/claim` moves the oldest eligible To do card to `doing` for this Mac. The only way a card starts.
- `POST /api/heartbeat` reports a dispatcher's machine, projects, cards, launchers and version.
- `PATCH /api/cards/<id>` updates a card (dispatcher and page).
- `POST /api/cards/<id>/comments` adds a note, question, report or reply.

**The page** polls `GET /api/state` every 3 s while visible. No websocket, no client state worth
losing: a refresh always shows the truth. Everything else on it (projects, pins, history, the
"working / needs you / idle" markers) is computed from what the cards already record.

**Forking** a card copies its thread into a new card; the dispatcher continues a copy of the
original Claude conversation (`claude --resume … --fork-session`) on the Mac that holds it.

## The dispatcher (`dispatcher.py`)

One process per agent Mac, kept alive by launchd. Every 5 seconds it:

1. **Reads the board** and keeps this Mac's cards.
2. **Lists live sessions** (agterm tabs in the "Atelier" workspace, `atelier-*` tmux sessions). If a
   terminal can't be reached, its cards are skipped this tick, never marked closed.
3. **Tends each running card**: copies the cleaned screen and current action to the card (the live
   view), turns a blocking dialog into buttons on the card, applies your click only if the same
   dialog is still on screen, and types your comments into the session as
   `Retour de <who> sur la carte : …`. A comment on a Done card reopens it.
4. **Handles closed sessions**: if you commented, it resumes the same Claude conversation; otherwise
   it asks on the card, with a **Resume** button. Finished sessions are closed automatically once idle.
   When agterm restarts, it restores its tabs without the Claude that ran in them: the empty shells of
   Done and archived cards are closed, and a card in progress offers to resume its conversation.
5. **Heartbeats and claims** new cards while under `max_parallel` (10) and not paused.

It also checks for updates hourly (never across a major version).

**Terminals.** agterm (driven with `agtermctl`) or a detached tmux session (optionally shown in
Terminal or iTerm). Three helpers, `term_text`, `term_type` and `term_focus`, hide the difference.

**`bin/run-card`** runs inside the session: it `cd`s into the project and starts
`claude --permission-mode auto --remote-control --session-id <uuid> "/board-task <id>"`. The
dispatcher picks the uuid and stores it on the card, which is what lets a card be resumed days later
(`--resume <uuid>`). The tab, the Claude session and Smalt's voice pill share one name,
built by `session_name()`, which is duplicated in `dispatcher.py`, `bin/board` and the page (`sessionName()`,
for the `smalt://session` link of « Talk » from another Mac): keep them in sync (`tests/test_smalt_link.py`).

## The agent (`skills/board-task`, `bin/board`)

The dispatcher only types `/board-task <id>`; the skill does the rest. The agent reads the card,
posts a plan note, works in a worktree on `atelier/<id>`, posts short French notes at milestones,
asks with `board ask` when truly blocked, and ends with `board done` and a short report.
`bin/board` reports to `ATELIER_URL`, set by the dispatcher, so an agent always answers the board
that gave it the card.

## Card lifecycle

```mermaid
stateDiagram-v2
  [*] --> backlog: you create it
  backlog --> todo: you drag it
  todo --> doing: dispatcher claims it
  doing --> doing: notes, questions ↔ your comments and answers
  doing --> done: agent runs board done
  done --> doing: you comment (same conversation)
  doing --> backlog: launch failed
```

## Several Macs

Each dispatcher has a machine id (`ATELIER_MACHINE`, the host name by default). A card names a
machine or leaves it empty for the first free one. With a single machine the page hides all of this.

## Security

The board can start Claude in auto mode on your Mac, so it is a remote control for your computer:

- **Network.** Listens on `127.0.0.1` only. Remote access goes through `tailscale serve` with an
  explicit allowlist of Tailscale logins. It refuses to run unauthenticated on a non-loopback address.
- **Browser.** Only known host names are answered (no DNS rebinding), `Origin` must match, and every
  write needs an `X-Atelier: 1` header that a cross-site page can't send.
- **Command lines.** Only validated ids, folder names and commands reach a terminal command line.
  Free text goes through a file.
- **Dialogs.** Answered only by your click, and only if the same dialog is still on screen.

## Distribution

- One public repo, `ne0r0mancer/atelier`. A release is a `git archive` tarball, `install.sh` and
  `SHA256SUMS`, built by GitHub Actions when `atelier release` pushes a tag.
- An install is the `~/.atelier` folder plus two launchd jobs on Apple's `/usr/bin/python3`. No
  signing or notarization needed ([why](docs/plans/auto-update.md)).
- `atelier update` checks the checksum, keeps the old code for `atelier rollback`, never touches
  `data/`, and restarts. Versions follow semver ([CHANGELOG.md](CHANGELOG.md)); the page flags a Mac
  on a different version.

## Known limits

- **Screen scraping.** A change to Claude Code's interface can break prompt detection or the live
  view. The card then shows less, but the session keeps working.
- **Polling.** 3 s for the page, 5 s for dispatchers: simple, and fast enough for tasks that take minutes.
- **One lock, whole-state load.** Fine for hundreds of cards, not for a team of hundreds.
- **macOS only.** launchd, agterm or AppleScript, `scutil`.
