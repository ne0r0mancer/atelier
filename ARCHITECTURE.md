# Atelier architecture

This document explains how Atelier is built and why. To install or use it, see the [README](README.md).
To ship a release, see [docs/releasing.md](docs/releasing.md).

## The problem

Claude Code can work for a long time on its own. In practice something still keeps you at the Mac:
you start each session by hand, check whether it is stuck on a question or a permission prompt, and
type the answer into the right terminal tab. With several agents on several Macs, you spend your time
looking after terminals.

Atelier puts a kanban board in front of those sessions. A card is a task. You move it to **To do**
(from your phone if you like), and a Claude Code session starts on one of your Macs. The agent reports
on the card. You answer on the card, and the agent moves it to **Done**. You never open the terminal
unless you want to.

## Design principles

These choices explain most of the code:

1. **The board is the record. The terminal is the truth.** The board only holds what the agent and the
   dispatcher write to it. It never looks inside a session. The dispatcher reads the actual screen of
   each session and copies what matters to the card.
2. **No AI outside the agents.** The dispatcher is a plain loop that runs every 5 seconds. It uses no
   tokens while idle. All the judgment happens in the Claude session that works the card, and the
   `board-task` skill guides it.
3. **Standard library only, no build step.** `server.py`, `dispatcher.py` and `bin/board` use the
   Python standard library only. `public/index.html` is a single file of HTML, CSS and JS. Installing
   means copying a folder. Updating means swapping that folder.
4. **Claude Code stays unmodified.** Atelier drives the real `claude` CLI in a real terminal (agterm or
   tmux), the same way you would. It types into the session and reads its screen. No SDK or wrapper
   sits in between, so you can always open the tab and take over.
5. **Anything irreversible needs a human.** Folder trust and permission dialogs are never answered
   for you. The skill forbids pushing, deploying, publishing or deleting unless the card asks for it.
   Each agent works in its own git worktree.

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
  disp -- "claim, heartbeat,<br/>PATCH session state" --> board
  cli -- "show / note / ask / done / attach" --> board
```

| Piece | File | Role |
|---|---|---|
| Board | `server.py`, `public/` | JSON API and the web page. The single source of state. |
| Dispatcher | `dispatcher.py` | One per agent Mac. Claims cards, opens sessions, and connects screens to cards in both directions. |
| Session launcher | `bin/run-card` | Starts `claude` for one card with a fixed session id, either new or resumed. |
| Agent CLI | `bin/board` | What the agent (or you) uses to read and write a card. |
| Skill | `skills/board-task/SKILL.md` | The rules the agent follows: plan note, worktree, milestones, ask or done. |
| Admin CLI | `bin/atelier` | Install, launchd jobs, Tailscale sharing, update, rollback, release. |
| Mac app (dormant) | `desktop/` | pywebview app bundling the board and dispatcher, with Sparkle updates. Not shipped yet. |

All the pieces talk to the board over HTTP. Nothing else connects them. A dispatcher can run on a
different Mac from the board, and one board can serve any number of dispatchers.

## The board (`server.py`)

**Storage.** One SQLite file, `data/board.db`, with two tables:

- `cards(id, col, updated, body)`: `body` holds the whole card as JSON.
- `meta(key, value)`: holds `settings`, `dispatchers` (the heartbeats) and `projects`.

Cards are documents, not rows. The schema changes by adding a JSON field, with no migrations.
Each request takes one global lock and runs `load()`, then a mutation, then `save()`. `save()` writes
only the cards and meta keys whose JSON changed, in one transaction. A single lock is enough for one
owner and a few machines, and it makes `/api/claim` atomic for free. An older `board.json` is imported
on first start.

**A card** carries its own history:

```jsonc
{
  "id": "95ad0a15", "title": "…", "details": "…", "project": "atelier", "labels": [],
  "name": "Titres courts", // optional short name shown on the board; the first online dispatcher asks Claude
                           // (haiku) for one when the title is long; "" = none, and no automatic name
  "host": "",              // a machine id, or "" for whichever Mac is free
  "claude": "",            // optional command: claude, claude-2, …
  "column": "doing",       // backlog | todo | doing | done
  "needs_you": false,      // set by a question or a pending prompt, cleared by your reply
  "pinned": 1765230000,    // optional: when you pinned it (the pin on the card or in its sheet); unset = not pinned
  "fork": { "from": "95ad0a15", "title": "…", "at": …, "claude_id": "<uuid>", "cwd": "…", "machine": "…" },
                           // optional: the card it was forked from (Forker), and where that card's conversation is
  "forks": ["3616e46f"],   // optional: the cards forked from this one
  "comments": [{ "who": "agent", "kind": "note|question|done|reply", "text": "…", "delivered": true,
                 "files": ["Capture….png"] }],   // files: attachments the message shows (optional)
  "files": [ … ],          // attachments, in data/files/<id>/
  "history": [{ "col": "todo", "at": … }],
  "session": {             // owned by the dispatcher
    "status": "starting|running|closed|failed", "machine": "…", "launcher": "agterm|tmux|…",
    "agterm": "<tab id>", "tmux": "atelier-<id>", "cwd": "…", "claude_id": "<uuid>",
    "tail": "last screen lines", "now": { "text": "last action", "busy": "Thinking… (12s)" },
    "prompt": { "kind": "trust|choice", "text": "…", "options": [["1", "Yes"], …] },
    "answer": { "key": "1", "sig": "…", "at": … }, "remote": "https://claude.ai/code/session_…",
    "talk": …, "talk_done": …   // the Parler (voice) button
  }
}
```

**API.** The full route list is in the docstring at the top of `server.py`. The routes that drive
the workflow:

- `POST /api/claim {host}`: moves the oldest To do card that is open to this host (or to any host)
  into `doing` and returns it. This is the only way a card starts. It returns 204 when the board is
  paused.
- `POST /api/heartbeat`: each dispatcher reports its machine, label, projects under `~/dev`, running
  cards, available launchers and version. The board replies with its settings and version. The web
  page builds the Machines settings from this data. Projects are not the `~/dev` folders: a project
  exists once you create it (`settings.projects`, Projets › + Projet) or a card names it.
  Projets has two displays: **Tuiles** (a summary per project) and **Cartes** (`renderLanes()` in the page: one
  row per project with the four columns and the real cards, each still tagged with its project; dragging a card to
  another row moves it to that project). The page remembers the last one (`atelier.pjmode`).
  The pencil on a project (its tile, or the bar of an open project) renames or deletes it:
  `POST /api/projects/rename` changes every card and `settings.projects`; deleting leaves its cards
  without a project. The `~/dev` folder is never touched.
- `PATCH /api/cards/<id>`: used by the dispatcher (`session`, `delivered`) and by the page.
- `POST /api/cards/<id>/comments`: used by the agent (`note`, `question`, `done`) and by you.

**The page** (`public/index.html`) polls `GET /api/state` every 3 seconds while visible. It has no
websocket and no client state worth losing. A refresh always shows the truth.

**Épinglées.** A pinned card shows in a strip above the board in every view (Board, Projets, Cartes), whatever the
filters, the open project, the search or the column tab on a phone, archived or not, with its state; it also comes
first in its column. Pinning does not touch `updated`, so a pinned card does not look modified.

**Forker** (the fork button in a card's sheet) starts a new card from where another one is: `POST /api/cards/<id>/fork`
copies its project, labels, Claude command, attachments and thread (the copied comments carry `forked` and show dimmed,
above a « Fil copié » line), and sets `fork` on the new card and `forks` on the original. The new card goes to the Mac
that holds the original's conversation. Its first session continues a copy of that conversation
(`claude --resume <original> --fork-session --session-id <new>`, `fork_source()` in the dispatcher, the 6th argument
of `bin/run-card`); when the conversation isn't on that Mac, it starts fresh from the copied thread, with a note. The
agent branches off `atelier/<original>` (« Forked card » in the skill). The original card is not touched otherwise.

**Historique** (the clock button in the header) is a timeline of the board, newest first and grouped by day:
cards added, moved between columns, questions, your messages, archived. The page builds it from what each card
already records (`created`, `history`, `comments`, `archived`), so the server has nothing to add. **Ajouts** keeps
only the additions; the search field narrows it to a card or a project. Deleted cards are not in it.

It tells three states of an open session apart. **Au travail** (blue, moving bars) means Claude's spinner is
on screen (`session.now.busy`) or the session is starting. **Besoin de toi** (accent) means `needs_you`. **Session
ouverte · inactive** (hollow dot) means the session is open but idle at the prompt. The blue marker shows on the
card, on the En cours column and tab, on the project filter chips, and on the Projets tiles and summary.

## The dispatcher (`dispatcher.py`)

One process per agent Mac, kept alive by launchd. Each tick (`TICK = 5` s) does the following:

1. **Read state.** `GET /api/state`. It keeps the cards for this machine: those with `host` set to
   it, plus open-host cards whose session this machine started.
2. **List live sessions** in each terminal family in use: the agterm tabs in the "Atelier" workspace,
   and the `atelier-*` tmux sessions. If a terminal can't be reached, that family's cards are skipped
   for the tick. They are never marked closed because of a transient error.
3. **Tend** each card in progress (`tend()`):
   - Reads the screen and strips Claude Code's interface elements (`readable()`). Stores the tail and
     the current action with its spinner (`doing_now()`) on the card. That is the live view on the
     phone.
   - Detects a blocking dialog (`find_prompt()`): folder trust, or any numbered choice above "Esc to
     cancel". The dialog goes on the card as buttons and sets `needs_you`.
   - Applies an answer pressed on the card only if the same dialog is still on screen (same question,
     same options, same signature). Otherwise it drops the answer. A stale click can never answer a
     different question.
   - Types new comments from you into the session as `Retour de <who> sur la carte : …` and marks
     them `delivered`. A comment on a Done card moves it back to `doing`. The same conversation picks
     it up.
   - Captures the Remote Control link that Claude prints, so the card can open the session in the
     Claude app.
4. **Notice closed sessions.** If a tab disappeared and you wrote a comment, the session is
   **resumed**: same `claude_id`, same folder, and your text is passed through a file, never on a
   command line. Otherwise a session closed before `done` puts a question on the card.
   **Finished sessions close** (`close_on_done`, Réglages › Agents, on by default): once a card is in Done,
   at least 30 s ago, with no spinner, no dialog and a screen unchanged for 20 s, and no « Parler » since,
   the dispatcher marks the session closed and closes its tab. A comment on the card resumes it as above.
5. **Heartbeat**, then **claim** cards while under `max_parallel` (10 by default) and not paused.
   A launch that fails sends the card back to Backlog with the error as a question.

It also runs `atelier update --auto` once an hour (same major version only), and runs it immediately
when you click "Mettre à jour" on the board (`settings.update_at`).

### Sessions and launchers

A card's session runs in one of two terminal families, chosen per machine in the settings:

- **agterm**: a tab in an "Atelier" workspace, driven with `agtermctl session new/text/type/select`.
  The dispatcher gives focus back to the tab you were in.
- **tmux** (`terminal`, `iterm`, `tmux`): a detached tmux session `atelier-<id>`, read with
  `capture-pane` and typed into with `send-keys`. For `terminal` and `iterm`, a window attached to it
  is opened with AppleScript. The session runs whether or not a window is open.

`term_text`, `term_type` and `term_focus` hide the difference, so the rest of the dispatcher works the
same with either.

`bin/run-card` is the command that runs inside the session. It `cd`s into the project folder and
creates `~/.cache/atelier/files/<id>` for attachments. Then it starts
`claude --permission-mode auto -n "<name>" --remote-control … --session-id <uuid> "/board-task <id>"`,
or `--resume <uuid> "<feedback>"` to resume. The dispatcher chooses the session uuid at launch and
stores it on the card. That uuid is what lets a finished or closed card be resumed days later. The
Claude command can be an alias or a second install (`claude-2`): run-card finds it on `PATH`, in
`~/.zshrc`, or in the login shell.

**Naming.** One readable name (`#95ad explain design in the`) is used for the agterm tab, the Claude
session and Smalt's voice pill. `session_name()` is duplicated in `dispatcher.py` and `bin/board`, so
the two must stay in sync.

## The agent side (`skills/board-task`, `bin/board`)

The dispatcher only types `/board-task <id>`. Everything else comes from the skill. The agent:

- reads the card with `board show` (which also downloads its attachments),
- sets the project and posts a plan note within a minute,
- works in `git worktree add ../<repo>-atelier-<id> -b atelier/<id>`, so parallel agents in the same
  repo don't collide,
- posts short notes in French at milestones (they are read on a phone),
- uses `board ask` when it is truly blocked, then ends its turn. Your answer arrives as typed text.
- finishes with `board done` and a short formatted report, plus a screenshot when something visible
  changed.

`bin/board` reads `ATELIER_URL`. The dispatcher sets it in the session's environment, so an agent
always reports to the board that gave it the card, even on a Mac configured for another board.

## Card lifecycle

```mermaid
stateDiagram-v2
  [*] --> backlog: you create it
  backlog --> todo: you drag it
  todo --> doing: dispatcher claims it (POST /api/claim)
  doing --> doing: notes, questions, prompts ↔ your comments and answers
  doing --> done: agent runs board done
  done --> doing: you comment (same conversation, resumed if the tab is gone)
  doing --> backlog: launch failed
  doing --> todo: you send it back to relaunch after a closed session
```

## Several Macs

Each dispatcher has a machine id (`ATELIER_MACHINE`, from the host name by default). A card either
names a machine (`host`) or leaves it empty, and then the first free dispatcher claims it. Each
heartbeat lists its projects, so the page only offers projects that exist on the chosen Mac. A board
with a single machine hides everything about machines.

## Security model

The board can start a Claude session in auto permission mode on your Mac, which makes it a remote
control for your computer. Its defenses:

- **Network.** It listens on `127.0.0.1` only. Remote access goes through `tailscale serve`, with
  `ATELIER_AUTH=tailscale` and an explicit `ALLOWED_LOGINS` allowlist read from the
  `Tailscale-User-Login` header. An unknown mode or login is refused. The server won't start with
  `ATELIER_AUTH=none` on a non-loopback address.
- **Browser.** The board only answers to loopback host names and the host of `ATELIER_URL`, which
  blocks DNS rebinding. An `Origin`, when present, must match. Every write needs an `X-Atelier: 1`
  header, which a cross-site page can't send without a CORS preflight the board never grants.
- **Command lines.** Only validated characters reach agterm's or tmux's command line: hex card ids,
  plain folder names under `~/dev`, a whitelisted Claude command, and title words joined with `_`.
  Free text (your feedback) goes through a file.
- **Dialogs.** They are answered only by your click, and only if the same dialog is still on screen.

## Distribution and updates

- Code and releases live in one public repository, `ne0r0mancer/atelier`. A release carries
  a `git archive` tarball (minus `scripts/`, `desktop/` and
  the other paths in `.gitattributes`), `install.sh` and `SHA256SUMS`.
- An install is a folder, `~/.atelier`, plus two launchd jobs that run Apple's `/usr/bin/python3`.
  Files fetched with `curl` carry no quarantine flag, so neither signing nor notarization is needed.
  [docs/plans/auto-update.md](docs/plans/auto-update.md) explains why this was chosen over the Mac app.
- `atelier update` follows the `releases/latest` redirect (no GitHub API, no rate limit), checks the
  checksum, keeps the current code in `.previous` for `atelier rollback`, never touches `data/`, and
  restarts.
- Versions follow semver ([CHANGELOG.md](CHANGELOG.md)). The board and each dispatcher report their
  version, and the page flags a Mac running a different one. Automatic updates never cross a major
  version.
- CI (GitHub Actions) compiles, lints and runs the tests on each push. Releases are built
  there too: `atelier release` pushes the version tag, the release workflow publishes it.

## Known limits and trade-offs

- **Screen scraping.** Prompt detection and the live view parse Claude Code's terminal interface (box
  characters, "Esc to cancel", the spinner). A change to Claude Code's interface can break
  `find_prompt()`, `doing_now()` or `readable()`. When that happens the card shows less, but the
  session keeps working.
- **Polling.** The page polls every 3 s and each dispatcher every 5 s. That is simple and robust, and
  the delay is fine for tasks that take minutes.
- **One lock, whole-state load.** Each request reloads the board. That is fine for hundreds of cards,
  not for a team of hundreds.
- **macOS only.** It relies on launchd, agterm or AppleScript for terminals, and `scutil`.
