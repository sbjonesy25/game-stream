# Brave Snap diagnostic startup: 0.2.14

## Observed failure

The supplied 0.2.13 baseline ZIP recorded DiagnosticError about one second after
report creation, before filter warmup completed or the game process launched.
It had status error and no filters_before field. Its later playback answers
cannot establish a successful baseline. The user then identified the launcher:

```text
brave /snap/bin/brave -> /usr/lib/snapd/snapd
```

Version probing used /snap/bin/brave successfully. The helper then resolved that
symlink and tried to launch snapd directly with Brave flags. Snap dispatches by
the app launcher name, so this lost the Brave selection. The cloud regression
fixture reproduces that difference by accepting the brave symlink invocation
and rejecting direct dispatcher invocation.

## Change

Keep the lexical absolute launcher path for both version probing and browser
startup. Resolving its target is used only to classify Snap launchers. Snap
Brave receives a separate marked profile under
~/snap/brave/common/game-stream-brave-diagnostic, rather than ~/.local/share.
Snap's [home interface policy](https://github.com/canonical/snapd/blob/master/interfaces/builtin/home.go)
excludes top-level hidden home directories and other snaps' data; the selected
location is within Brave's own common data. Native Brave retains its existing
XDG data location. No Snap interfaces, confinement settings or browser filtering
settings are changed. Nonstandard Snap home-data relocation needs a host check.

The report identifies launcher type, last phase, game launch attempt and browser
exit code before cleanup. Error events include phase/exit code without browser
logs or raw exceptions. Baseline browser exits with a nonzero code now report an
error. Failed runs skip playback questions. ZIP location/privacy limits stay the
same. VLC preview uses a separately marked native data directory. The uninstaller
recognizes both exact marked data roots, keeps active profiles/reports, and
preserves ordinary Brave data. Main-app playback/filtering is unchanged.

## Validation and limits

The release suite has 163 tests on Python 3.12 and 3.14. Diagnostic checks now
exercise a Snap-like dispatcher symlink through version probing and both native
browser launch phases, including correct profile placement. Native launcher
behavior remains covered. Warmup and source exit failures verify phase, exit
code, failed status, secret exclusion and suppressed playback questions.
Uninstall checks exercise active/preserved and inactive/removed diagnostic data
for both native and Snap roots, while retaining personal Brave files.

These are dispatcher/protocol fixtures, not an installed Snap/Brave runtime.
Existing local Chromium and FFmpeg integration cases still cover navigation and
media plumbing. The user's real Snap Brave startup, Shields/filter downloads,
current live pages and native VLC preview still require host testing. The cloud
network policy excludes the live provider; no cloud settings were changed.
