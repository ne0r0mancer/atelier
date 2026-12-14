# Changelog

Each entry becomes the notes of its
[GitHub release](https://github.com/ne0r0mancer/atelier/releases): one line per change, for the user.
To release: docs/releasing.md (`VERSION`, an entry `## x.y.z — YYYY-MM-DD` here, then `atelier release`, which pushes the tag; GitHub builds and publishes it).

## 0.6.1 — 2026-12-14

- **Shorter ARCHITECTURE.md**: the design document keeps the problem, the principles, the pieces, a card's life,
  security and limits, and drops the interface details that had piled up (298 lines down to 166).

## 0.6.0 — 2026-12-14

- **Parler, from the right Mac**: voice goes through the microphone of the Mac the agent runs on. Opened from
  another Mac, the card's « Parler » button is now off and says which Mac the agent is on (talk to it there, or
  move the card here). From a phone nothing changes.

## 0.5.9 — 2026-12-14

- **First public release**: Atelier is open source, under the MIT licence, at
  [github.com/ne0r0mancer/atelier](https://github.com/ne0r0mancer/atelier). Code and releases live there;
  installs that still look at the old `atelier-releases` address are redirected and keep updating by themselves.
