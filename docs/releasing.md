# Releasing Atelier

Code and releases live in one public repository,
[`ne0r0mancer/atelier`](https://github.com/ne0r0mancer/atelier): what people install comes from
its GitHub releases, one per version, built and published by GitHub Actions when its tag is pushed.

## Release x.y.z

1. On `main`: set `VERSION` to `x.y.z`, add `## x.y.z — YYYY-MM-DD` to `CHANGELOG.md` (one line per change, for
   the user: it becomes the release notes), commit.
2. `atelier release` (or `scripts/ship.sh x.y.z`): checks `VERSION`, the CHANGELOG entry and that `vx.y.z` isn't
   released yet, pushes `main` and the tag `vx.y.z`. GitHub Actions (`.github/workflows/release.yaml`) then runs the
   checks and `scripts/publish.sh x.y.z`: it builds the archive and publishes the release `vx.y.z` (marked latest,
   notes from the CHANGELOG). Needs only push access to the repository.

What a release carries:

| Asset | Used by |
|---|---|
| `atelier-x.y.z.tar.gz`, `atelier.tar.gz` | the code installed in `~/.atelier` (`git archive`, minus what `.gitattributes` leaves out) |
| `install.sh` | the one-line install: `curl -fsSL https://github.com/ne0r0mancer/atelier/releases/latest/download/install.sh \| bash` |
| `SHA256SUMS` | checked by `install.sh` and `atelier update` before anything is replaced |

## How installs find the latest version

- **`atelier update`** (and `atelier version`): follows the redirect of `…/atelier/releases/latest` to the
  tag (no GitHub API, no rate limit), downloads `atelier-x.y.z.tar.gz` and `SHA256SUMS`, checks the sum, keeps the
  current code in `~/.atelier/.previous` (`atelier rollback`), replaces the code (never `data/`, your cards), refreshes
  the skill and restarts. A git checkout (`~/.atelier/.git`, developers) still does `git pull`.
- **`install.sh`** run again: the same download, so it updates too.
- **The dispatcher** runs `atelier update --auto` every hour: a newer release of the same major installs itself
  (`ATELIER_AUTO_UPDATE=0` in `~/.config/atelier/env` turns it off).
- **No DMG for now**: releases carry no app, so they take seconds. The Mac app (`desktop/`, Sparkle) stays in the
  code; to ship it later, add `desktop/build.sh` (sign, notarize, appcast) back to `release.yaml` and the DMG and
  `appcast.xml` to `scripts/publish.sh`.

## Dry run

`DRY_RUN=1 scripts/publish.sh x.y.z`: builds `dist/` and prints the notes, publishes nothing.

## Set-up (once)

1. `gh auth login` on the Mac you release from.
2. Nothing else: GitHub Actions runs `ci.yaml` on every push and `release.yaml` on every `vx.y.z` tag.
