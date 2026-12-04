# Visible source-browser recovery: 0.2.11

The user reported that Chromium disappeared immediately after Load, with
"The website redirected the source to a different page before providing a
player." Version 0.2.10 raised a fatal startup error for that case; the resolver's
finally block then closed Chromium. The browser regression test reproduced it
before the fix. An interrupted initial navigation could take the same fatal path.

## Behavior

Interactive app resolution (Show browser enabled) keeps the same browser session
alive after an initial blocked redirect, connection/certificate failure, or the
video detection deadline. A small local recovery document offers Retry source
for startup failures. The blocked destination is displayed as hostname/path,
without credentials, query values or fragments. No remote content is requested
while rendering recovery. Chromium's control channel tolerates the transient
renderer swap after a failed load; an unreachable renderer leaves Chromium's own
error page open instead of closing the browser.

Retry is a user action and reuses the context/cookies. Intercepted redirect
responses retain Set-Cookie headers under Chromium's normal cookie rules.
Redirect protection and TLS verification stay active. An allowed navigation that
interrupts goto is left to finish, rather than replaced by a recovery document.
A delayed manual Play/server selection can still deliver video after the original
detection deadline. Headless/noninteractive callers retain timeout/error behavior.

Load is enabled while the worker waits for user action. Replacement cancels that
worker and closes its browser before the new one starts. Stale diagnostic callbacks
cannot enable the wrong request's controls. Stop, replacement, pane reduction and
application shutdown still dispose of the browser and relays. Rendering retries
are bounded local control operations; no automatic network reload or additional
browser is created. Idle waiting slows its existing polling to 500 ms.

## Checks

- A blocked initial HTTP redirect leaves the browser alive; a native browser mouse
  click on Retry reaches a player and hands at least three fragments to the relay.
  An HttpOnly/Secure cookie from the intercepted redirect is sent on Retry.
- A failed startup request recovers; a subsequent HTTP redirect is still blocked,
  and another manual Retry can hand off video. The forbidden home URL is not fetched.
- An injected certificate error does not expose its raw URL/token or enable
  ignore_https_errors. Retry still reaches the fixture's supported transport.
- A manual Play after an expired detection deadline still hands off media.
- An interrupted allowed navigation continues to a real second page and hands off
  video, without rendering recovery over it.
- Stop while waiting closes Chromium, without an automatic source retry. Query
  and fragment canaries do not appear in the displayed blocked destination.
- Qt worker tests check Load availability, serialized replacement and stale
  diagnostic signals. Debug heartbeat checks whitelist reason/waiting flags and
  discard raw errors, cookies and redirect URLs.

The browser tests run real Chromium with resolve(visible=True)'s interactive
policy, forcing headless launch for the cloud's display-free test environment.
They establish lifecycle/navigation/binding behavior, not a native Ubuntu window
or VLC embedding smoke test. Transport fixtures generate synthetic fragments;
existing Chromium/Clappr/FFmpeg tests separately validate actual media decoding.
The certificate regression injects a Playwright error; it does not contact a live
server with an invalid certificate or disable verification.

The cloud's enforced HTTP allowlist still excludes v2.streameast.ga. Current live
provider behavior remains unverified. This release corrects the confirmed browser
closure and makes the next blocked destination visible for further diagnosis; it
cannot supply media that a website has not provided.
