# Native Brave diagnostic: 0.2.13

## Reason for a staged test

The user reports stable playback in ordinary Brave and a fresh private Brave
window with Shields enabled. Disabling Shields exposes a player-covering ad;
clicking its close button navigates elsewhere. Game Stream's Chromium protection
has also blocked a session handoff. Those observations justify testing native
Brave's full filtering environment before adding more app navigation rules.
No claim is made that all redirects are ads or that all provider pages work.

Brave's public [adblock-rust](https://github.com/brave/adblock-rust) library
provides network/cosmetic filtering, resource replacements and scriptlet support.
It is MPL-2.0 licensed; embedding it would also require the browser integration,
filter subscriptions, resources, updates and compatibility work. It is not a
single Shields switch that can be copied into a Playwright route handler.
Brave's [ad block service](https://github.com/brave/brave-core/blob/master/components/brave_shields/core/browser/ad_block_service.cc)
uses component/filter/resource providers, with a startup DAT cache managed by
[AdBlockDATCacheManager](https://github.com/brave/brave-core/blob/master/components/brave_shields/core/browser/ad_block_dat_cache_manager.cc).
The inspected Playwright 1.64.1 defaults include --disable-component-update,
--disable-extensions and --disable-background-networking. Pointing the existing
launch call at Brave would therefore not reproduce ordinary native Brave.

No Brave source or filter lists are copied into this release. It launches the
user's installed browser directly and keeps native component updates enabled.

## Stages and handling

Baseline has no debugging port or Playwright dependency. It warms an owned Brave
profile for 30 seconds, closes that process, and opens the supplied game URL in
a new native process using the same profile. No app redirect/ad rules, routes,
capture hooks, custom user agent or automation flags are installed. Shields UI
and playback are confirmed by the user, not inferred from a cache or flag.

Observe adds a private loopback debugging connection to native-launched Brave.
The source observer is fully attached before navigation. It records document
redirect status/initiators, frame navigation, cookie metadata and bounded video
state. It does not block/close/rewrite requests or popups. Newly opened popup
observers can miss their initial requests. Logging is best effort if a target
closes before attachment; failures are recorded by category.

Capture additionally installs the existing clear TS/MP4 hooks and bounded local
relays. The source browser is muted. If media reaches a relay, a separate VLC
preview can decode it using its own config/data/cache directory. Preview can be
disabled. This stage tests handoff separately; it does not integrate Brave into
the main app. Existing clear-media limitations still apply, including no DRM.

The separate marked profile is locked while a run is active. Personal Brave,
Game Stream's Chromium profiles and unrelated processes are never attached to
or killed. Only child process groups started by this helper are stopped. Normal
uninstall removes inactive marked diagnostic profile/preview/download data;
reports require explicit purge. Unknown/symlinked roots and active profiles stay.

Each report contains only a summary and bounded event log. ZIP membership is an
explicit two-file manifest. No profile, cookie values, headers, query values,
page bodies, browser logs or media are archived. Document paths/query names and
nested return routing structure remain, with common opaque/token path segments
redacted. Reports and ZIPs are private (0600), run directories are 0700.
Filter-cache sizes are evidence of resources only, not proof Shields was active.

## Validation and limits

The release suite has 159 tests on Python 3.12 and 3.14, including ten diagnostic
cases. New tests check launch arguments, URL/nested-return redaction, canary
secret exclusion, report bounds/archive membership/permissions, native-process
baseline orchestration without Playwright, owned-profile locks/symlink rejection,
active-profile uninstall preservation and unrelated-process survival.

Two integration cases explicitly launch system Chromium headlessly as a local
protocol fixture, not as a substitute for testing Brave. Real loopback HTTP
redirects set cookies, a script redirect reaches home without app cancellation,
and the capture case relays generated Clappr TS video/audio for real FFmpeg
decoding. Package checks include the installed standalone diagnostic wrapper
and exact helper source, along with existing wheel/icon/uninstaller verification.

Brave is not installed in this cloud; native desktop/Shields behavior, filter
downloads, external VLC preview and live StreamEast playback have not been
verified here. The cloud network policy excludes the live provider. No cloud
network/publication settings were changed. The next required evidence is the
user's baseline ZIP and playback/Shields observations. Only after baseline works
should observe and then capture be tested, followed by main-app integration.
