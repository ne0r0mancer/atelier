# Changelog

Each entry becomes the notes of its
[GitHub release](https://github.com/ne0r0mancer/atelier/releases): one line per change, for the user.
To release: docs/releasing.md (`VERSION`, an entry `## x.y.z — YYYY-MM-DD` here, then `atelier release`, which pushes the tag; GitHub builds and publishes it).

## 0.7.2 — 2026-12-22

- **Done column, latest first**: cards are sorted by when they finished, a « Today » filter shows everything finished
  since midnight (released or not), a sort menu changes the order (kept on each device), and each card shows its
  finish time.
- **After agterm restarts**: the empty tabs of finished cards close by themselves (when closing finished sessions is
  on), and a card still in progress asks you, with a « Resume » button that reopens its Claude conversation.
- **Talk button**: when Smalt is installed but its integration is off, the card says « Talk · Smalt is off » and opens
  Settings, instead of showing nothing. A Mac no longer reports Tailscale's error text as its addresses.

## 0.7.1 — 2026-12-15

- **Talk from another Mac**: on a card running on another Mac, « Talk » now opens Smalt on this Mac and switches it
  to that Mac (`smalt://session` link), when both Macs have Smalt 0.1.41+ and are paired in Smalt › Settings ›
  Assistant. With an older Smalt or dispatcher the button stays off, as in 0.6.0.
- **Demo GIF**: a 22-second GIF at the top of the README and on the site shows a card going from idea to Done.

## 0.7.0 — 2026-12-15

- **The board in English**: the whole interface (the page, the server's messages, the dispatcher's notes on cards,
  the Mac app) is now in English. French is one tap away in Settings › Appearance › Language, kept by the board for
  every device. What agents write on cards does not change.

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
