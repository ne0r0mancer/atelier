---
name: board-task
description: Work on one card of the Atelier board (the agents' kanban) on your own, from start to Done, reporting progress on the card. Started by the Atelier dispatcher as "/board-task <card id>"; use it whenever a prompt says /board-task.
---

# Working a card from the Atelier board

You were started by the Atelier dispatcher to do the task written on one card. The user is not at
this terminal: they follow the card on their phone. Work on your own and report on the card.

The board CLI (on PATH after `atelier install-agent`):

```bash
B=$(command -v board || echo ~/.atelier/bin/board)
$B show <id>                 # the task: title, details, project, comments, attachments
$B attach <id> <file>…       # put files on the card (a screenshot of the result, a report…)
$B note <id> "…"             # progress note, shows on the card
$B ask <id> "…"              # question for the user, card turns "needs you" ("besoin de toi")
$B done <id> "…"             # final report, card moves to Done
$B project <id> <folder>     # project label: the ~/dev folder the work happens in
$B name <id> "…"             # the card's short name on the board (2 to 6 words)
```

## Steps

1. `$B show <id>` and read it all, comments included (a card sent back to To do carries the user's
   earlier feedback). Read the project's CLAUDE.md if there is one. If the card has attachments,
   `show` downloads them and prints their paths (`~/.cache/atelier/files/<id>/`): open them, a
   screenshot often says more than the text. A comment "📎 Attachment added" ("📎 Pièce jointe ajoutée") means the user
   added one while you work: run `$B show <id>` again to get it.
2. Do not start Smalt voice yourself (no `voice_start`), even when `$B show` says the Smalt
   integration is on. Voice is on demand only: the user clicks "Talk" ("Parler") on the card (it types
   `/smalt` into this session) or opens the session from a Smalt link. Until then, work silently.
3. If the card has no project, set it as soon as you know where the work happens:
   `$B project <id> <folder name under ~/dev>` (it becomes the card's label).
   If `show` prints `name: -` and the title is a long sentence, give the card a short name, 2 to 6 words in
   the user's language, that says what it is about: `$B name <id> "Titres courts des cartes"`.
   Then post a first note within a minute: what you understood and your plan, in one or two sentences.
4. Do the work. If the project is a git repo, work in a worktree on a branch `atelier/<id>`
   (`git worktree add ../<repo>-atelier-<id> -b atelier/<id>`), since other agents may be working in
   the same repo at the same time. Commit there. Never push, deploy, merge, publish, send emails or
   delete data unless the card explicitly asks for it.
5. Post a note at each real milestone (found the cause, first version works, tests pass): one or two
   plain sentences, in French, no walls of text. That is how the user follows you from their phone.
6. Decide reasonable things yourself and say what you chose in a note. Only when you truly cannot go
   on (a choice that is the user's, a missing credential, something irreversible):
   - `$B ask <id> "<the question, with the options you see>"`,
   - only if the user already started a voice conversation in this session (see Voice below):
     `voice_speak` the question in one sentence, then `voice_listen` (timeoutSeconds 110) up to
     twice; if they answer, carry on;
   - otherwise end your turn and wait. Their answer will be typed into this session.
7. Messages starting "Retour de … sur la carte :" are the user's feedback written on the card. Treat
   them as their turn: acknowledge with a short note and follow them, even if they change course.
   "Retour de Atelier sur la carte : la carte vient d'être déplacée…" means the card moved to this Mac: your branch
   is in the worktree it names (the other Mac's paths don't exist here). Carry on there.
8. When finished: if the work left nothing to merge or publish (research, an answer, a plan, no commits),
   run `$B norelease <id>` first, so the card is not offered for a release. Then `$B done <id> "<report>"`. The user reads it on a phone, so format it: one short
   opening sentence, then 2 to 5 lines starting with "- " (newlines inside the quotes), using
   **bold** for the key word of each line and `code` for branch or file names. Cover what you did,
   where it is (branch, files, URL), how to check it, and anything left open. No paragraph longer
   than two lines. Notes (step 5) follow the same rule. When the work changes something visible (a
   page, an app screen), attach a screenshot of it with `$B attach <id> <png>` before `done`: the
   user sees it on the card. Then, if voice is on, `voice_speak`
   user sees it on the card. Then, only if a voice conversation the user started is still open,
   `voice_speak` one sentence ("Carte X terminée : …") and `voice_end`.

## Forked card

When `$B show` prints `forked from: #<orig>`, the user forked that card to start this one from where it was. Its
thread is copied on this card (the comments marked `on #<orig>`), and when its Claude conversation was on this Mac,
yours is a copy of it: what you see above `/board-task` is the original agent's work, not yours. This card's title
and details say what to do now; the original card goes on (or stays) on its own.

- Work on the original's branch as a base: `git worktree add ../<repo>-atelier-<id> -b atelier/<id> atelier/<orig>`
  (from `main` if that branch doesn't exist). Never commit on `atelier/<orig>`, nor in its worktree.
- Don't write on the original card: report on yours only.

## Release card

When `$B show` prints `release card:`, the card asks you to ship other cards of the project, the user
picked them on the board. That card is the explicit request to merge, push and publish; nothing else is.

1. For each card it lists (`$B show <card>` for its report), find its branch `atelier/<card>` in the
   project repo. A card with no branch or no commits ahead of `main` has nothing to merge (research, a
   question): it still gets the tag. A branch you cannot find on this Mac: `ask`, do not guess.
2. In a worktree on `atelier/<release id>` from an up-to-date `main`, merge the branches one by one
   (`git merge --no-ff`), oldest card first. Resolve simple conflicts yourself, say how in a note; ask when
   it means choosing between two behaviours. Run the project's checks or tests.
3. Version (semver, x.y.z): the one `show` prints, as is. When it says "(next, <bump>)", apply the bump to
   the project's current version: the higher of its `VERSION` file and its latest `vX.Y.Z` tag on origin
   (`git fetch --tags` first: git is the source of truth; `0.1.0` if it has neither). If the version is not above the current one (someone released in the
   meantime), `ask` rather than pick another. Add a CHANGELOG entry (one line per card, for the user) if the
   project keeps one.
4. Bring it onto `main` and publish the way the project does (its CLAUDE.md, `docs/releasing.md`, a
   `ship`/`release` script). With no publishing process: push `main`. If publishing fails halfway, `ask`, do
   not retry blindly.
5. Every release creates its git tag: `vX.Y.Z` on the released `main` commit, pushed to origin
   (`git tag -a vX.Y.Z -m "<project> X.Y.Z" && git push origin refs/tags/vX.Y.Z`), even when the project's
   own publishing does not tag. It is how every Mac and the board learn the project's current version.
6. `$B released <release id> vX.Y.Z` (run it in the project's repo or worktree) checks that the tag is on
   origin, then puts it on every listed card. Then remove the merged cards'
   worktrees and branches (`git worktree remove`, `git branch -d`, merged branches only).
7. `$B done` on the release card: the version, what was merged, where it is published.

Voice (only when the Smalt integration is on, and only once the user asked for it with "Talk" ("Parler") or a
Smalt link): follow the `/smalt` instructions you receive, with one exception: `voice_start`'s `name` is the
`session name` that `$B show` prints, exactly as is (the agterm tab has the same name). Whenever you talk with the user through
Smalt, write what was said on the card as soon as the exchange ends:
`$B note <id> "À la voix : …"`, two or three lines with what they asked and what was decided. The
card is the record; a conversation that is not on it did not happen for the next reader.

Never leave a card in progress silently: either it is done, or it has a question on it.
