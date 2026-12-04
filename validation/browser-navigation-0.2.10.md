# Source browser navigation: 0.2.10

Research and local checks performed December 3, 2026 (America/Los_Angeles).

## Evidence and references

- The user reported that all three supplied event links can return to
  `https://v2.streameast.ga/`. Version 0.2.9 allowed same-origin navigation,
  so that destination was outside its protection.
- The previously supplied root-page HTML includes `aclib.runPop(...)`, ad host
  references, a silent SSO iframe and a message handler that calls
  `location.replace(connect_url)`. These establish distinct advertising and
  sign-in paths; they do not prove which code ran on the current game pages.
  The private uploaded HTML is kept outside the repository.
- [uBlock Origin's public filters](https://github.com/uBlockOrigin/uAssets/blob/master/filters/filters.txt)
  include StreamEast rules targeting `aclib`/`runPop` scripts and popup behavior.
  The app suppresses the observed popup API locally. It does not install those
  filters, copy their implementation or apply broad XHR/WebRTC blocks that might
  break an embedded player.
- [Playwright Page.route documentation](https://playwright.dev/python/docs/api/class-page#page-route)
  states that a route handler is called only for the first URL of a redirect.
  A single request hook therefore does not establish complete redirect coverage.
- [Chromium Fetch.requestPaused](https://chromedevtools.github.io/devtools-protocol/tot/Fetch/#event-requestPaused)
  exposes document responses, redirects and subsequent requests. A separate CDP
  session checks top-level response Location/Refresh before Chromium follows it.
  The existing Playwright request policy and pre-document scripts remain active.

## Behavior and test coverage

Recognized event paths retain their league and complete event slug. A terminal
`-3` in the NBA event name stays part of that name; a separate numeric `/3` is a
server choice. Same-event base/server routes and fragment/query changes remain
available. The game lock applies before the first page is loaded, so an immediate
inline script cannot lock the browser onto the wrong landing page first.

The tests use all three user-supplied URL shapes with synthetic HTML and media
events, served through local browser routing. They cover:

- Immediate/repeated script redirects to home, links, forms, history API calls,
  meta-refresh, popup initialization, window opening/closing and print attempts.
- Initial HTTP 301/302/303/307/308 responses returning home, an allowed initial
  redirect to another server of the same game, and HTTP Refresh headers.
- Preserving an existing player when a selected server redirects away. Returning
  HTTP 204 cancels document replacement rather than showing a browser error page.
- A real loopback HTTP redirect chain combined with Playwright and CDP routing,
  ensuring the forbidden landing request never reaches the local server.
- Named iframe targets and cross-origin player navigation. Top-level game locks
  do not lock child players to one media host.
- Autoplay capture continuing through repeated redirect/popup attempts after
  handoff, and numeric diagnostic counters updating afterward.
- Disabling protection for ordinary manual sign-in. Extra windows/downloads
  remain closed as in earlier releases.

The existing real Chromium/Clappr and FFmpeg tests still validate actual TS/MP4
transfer and decoding. The new event-route fixtures use generated media events;
they do not establish live provider playback or native VLC behavior.

Response interception applies only to documents. It never reads media response
bodies, copies video frames, downloads filter subscriptions or reloads the page
automatically. Existing relay/buffer limits stay in force; no second browser
engine or Qt WebEngine dependency is introduced. Diagnostic counters use fixed
numeric fields; URLs, redirect targets, cookies and tokens are not recorded.

## Live verification remains blocked

All three requested live URLs were attempted. The managed cloud HTTP proxy
returned `CONNECT tunnel failed, response 403` for `v2.streameast.ga`. Environment
status confirms an enforced restricted HTTP policy without that host. This is
the development environment's denial, not an HTTP response from StreamEast.
No network policy or environment publication was changed.

Live contents, current availability, authentication requirements, changing ad
hosts and live session renewal have therefore not been verified. Allowing the
requested host in the running environment is needed before that work can proceed;
additional player/CDN hosts may then need review based on the actual page.

On the Ubuntu host, enable Preferences > Browser > Browser protection, load each
link separately, and press Play only if the video has not started. Verify that
the game stays open and the app receives video; try the game's server choices.
Enable Diagnostics before reproducing a remaining failure and ZIP its fresh
capture folder. Initial HTTP redirects without a player now have an explicit
error and private blocked-server/game counters, instead of a generic timeout.

Blocking a redirect cannot supply an expired/missing broadcast, bypass site
sign-in or guarantee every future advertising technique. A new browser shell
would still need the same engine-level controls; retaining Chromium keeps the
existing player compatibility and avoids an additional runtime.
