# Native Brave network resolver: 0.2.15

User host evidence: two native Brave baselines succeeded with Shields on,
playback and no ads/redirects. A debugging port alone also worked. Attaching
Playwright to that existing native tab and manually reloading reproduced the
ads/redirects. Direct websocket Target/Network observation preserved playback,
including observing two iframe sessions and response bodies. This narrows the
failure to Playwright's setup, without proving which individual command causes it.

The current reported responses included 24 playlist-labelled XHRs and 23
WebP-labelled XHRs. The initial classifier found no plain HLS/TS. An older supplied
HAR has a JSON-labelled response with TS at offset 6178. That establishes one
wrapper pattern, not the encoding of every current response. Private HAR contents
are not committed. The new backend is explicitly experimental and opt-in.

Implementation uses native Brave/Snap launchers, separate locked per-pane owned
profiles, native filter updates, and a Node websocket to the native page target.
Playwright is imported only to locate its packaged Node executable. No Playwright
browser connection, Runtime/Debugger command or script injection is used. Target
auto-attachment does not pause frames. Network bodies are inspected within fixed
bounds; clear TS packets are aligned, checked for scrambling and timed from PTS.
Prefix stripping and limited base64/JSON unwrapping do not decrypt protected media.
Other media formats/unknown wrappers remain unsupported and keep the browser open.

Only the first valid clear TS frame supplies the bounded existing relay; duplicate
URLs are bounded/deduplicated, backward segments are skipped, and stale frame
replacement closes the old relay. Partial/out-of-order delivery can still leave
gaps. PTS-derived durations are estimates. Source mute preserves app solo-audio.
Observer reconnects are bounded per minute. Stop/cancellation owns only its child
process groups and relay. Uninstall respects profile locks and known markers.
Native quality controls and cookies remain in Brave. The existing Chromium
resolver and direct HLS behavior are retained.

The release suite has 169 tests on Python 3.12/3.14. New checks cover preference
persistence, resolver dispatch/direct HLS, PTS/scrambling validation, the restricted
protocol command set and active production Snap profile uninstall preservation.
Two integration cases launch real system Chromium as an explicit native protocol
fixture, fetch generated TS with plain or 6178-byte-prefixed bodies, relay it and
decode video plus audio with real FFmpeg. They verify cancellation cleans up the
transport, browser and relay without emitting private URL canaries in diagnostics.

The cloud has no installed Brave/native VLC and its network policy excludes the
live provider. No cloud network/publication settings were changed. Native Qt/VLC
embedding on the host, this game's exact payload handoff, multi-pane host resource
use, reconnect behavior on the live provider and a long memory soak remain host
validation tasks. The experimental backend does not promise all-site playback.
