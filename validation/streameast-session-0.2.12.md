# StreamEast session flow: 0.2.12

## Evidence

The user's 0.2.11 screenshot shows a blocked top-level destination at
`https://auth.streamea.st/SSoHandoff.php`. The game lock treated that required
session handoff as an unrelated page, preventing the website from loading.

The supplied root-page HTML and recorded HAR were inspected outside the repository.
The recorded game is a StreamEast event page with:

- A silent iframe at `auth.streamea.st/sso-frame.php`, with domain and game-return
  parameters. Its recorded anonymous response sends `parent.postMessage({ok:false},
  sourceOrigin)`.
- A header message handler accepting that exact auth origin. A successful message
  with a connect URL redirects to the source site's `connect.php?sso_token=...`.
- A separate player iframe, recorded at `streamec.st/stream-east/ch36.php`.
- Distinct advertising scripts, including aclib.runPop. They are separate from
  the session and embedded-player dependencies.

These sources establish the client-side protocol and the screenshot identifies
the handoff endpoint. They do not include the server-side PHP implementation or
the current handoff response. Private HAR bodies, tokens and site player code
were not copied into source or test fixtures.

## Implementation

For recognized StreamEast event links, permit only the observed auth origin and
session paths (SSoHandoff.php, sso-frame.php, login), and the source site's
connect.php callback. Validate explicit nested return destinations against that
flow, the selected game and its source home landing. Preserve opaque parameters
and normal browser cookies; do not rewrite tokens or bypass sign-in.

A home landing is allowed only during an active session flow. Its HTTP request
must reach the source server so it can consume parameters and establish cookies.
After a completed connect.php callback, a successful home response can return to
the original game while preserving Set-Cookie headers and skipping home-page ads.
Without a callback, the landing HTML can run its session JavaScript. The recorded
anonymous SSO postMessage then requests a return to the original game. The binding
accepts that notification only from the current main source-home frame during the
session flow. No source query is injected into every frame's policy configuration.

The original game, server selection and query are retained. Session hops are
limited to 12 and automatic returns to two between successful media handoffs;
duplicate return notifications are coalesced. Manual recovery Retry starts a new
attempt in the same context. A session loop or unexpected return stays blocked.
Home redirects outside session setup, unrelated games/sites and popup behavior
keep their existing protection.

Only media from the game/player can claim a source. Auth-page media and playlists
are excluded while session setup runs. After a renewed session replaces a player,
detached/previous-session relays close and the replacement is announced to the app.
The engine, existing bounded media caches and native VLC playback stay unchanged.
Session telemetry uses fixed numeric/boolean/enumerated fields; it never records
session tokens, cookies, return URLs or raw page bodies.

## Validation

Real loopback HTTP services model separate source/auth origins. Chromium follows
HTTP redirects and script navigation, retains HttpOnly cookies in the correct
origin, returns to the selected game and loads its embedded Clappr player.
Generated video/audio is relayed and decoded by FFmpeg in all four scenarios:

- HTTP handoff to connect.php and a home landing.
- Script handoff, with valid-looking auth-page media explicitly rejected.
- Anonymous home landing that must execute cookie JavaScript and receive the
  recorded ok:false SSO message before returning to the game.
- A second session round after playback, replacing the old player/relay and
  decoding video/audio again.

Other checks reject spoofed auth hosts, unrecognized paths and nested external
returns; stop session loops; preserve input parameters without logging them; and
verify existing game locks, popups, recovery, cookies and cleanup.
The fixture's source/auth origins are explicitly substituted with loopback hosts
only inside tests. This does not contact or impersonate a live provider.

The cloud's enforced HTTP allowlist still excludes both v2.streameast.ga and
auth.streamea.st. An attempted GET to the screenshot endpoint was denied by the
cloud proxy with CONNECT 403, rather than by StreamEast. Current live page/server
behavior and native VLC playback on Ubuntu therefore still need host verification.
No cloud network or publication settings were changed.
