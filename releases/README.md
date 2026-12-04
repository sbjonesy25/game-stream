# Ubuntu installer

Download `game-stream_0.2.12_amd64.deb` and `SHA256SUMS` from this directory.

```bash
sha256sum -c SHA256SUMS
sudo apt install ./game-stream_0.2.12_amd64.deb
```

Open **Applications → Game Stream**. First launch downloads its private Python
and Chromium dependencies, so internet access and about 2 GB free space are
required. Right-click its running dock icon to pin it. This package targets
Ubuntu 22.04/24.04/26.04 **amd64 (x86-64)**, not Android or ARM.

Run `game-stream-uninstall` as your normal desktop user to remove the package,
your launcher/icons and the app-owned runtime. Preferences and saved sessions
stay by default; add `--purge-user-data` to remove this user's data too.

The package is built from the source in this repository using
`./scripts/build-deb.sh`. It contains the app, wheel, launcher and icons. System
libraries come from apt; Python/browser setup runs as the desktop user. See the
root README for source installation, preferences and validation limits.

v0.2.12 fixes the session handoff blocked in the supplied screenshot.
StreamEast's observed SSoHandoff.php, sso-frame.php, login and connect.php routes
can establish ordinary session cookies before the selected game loads. A session
landing on home can finish its cookie/SSO work and return to the original game,
with bounded session hops/returns. Other games, unrelated sites, popups and known
ads remain blocked. Session-page media is excluded from stream discovery/capture.
A replacement player after session renewal gets a fresh relay; the old one closes.
The existing visible-browser recovery/Retry behavior remains available for failures.
Real Chromium and FFmpeg tests cover cookies, HTTP/script handoffs, anonymous SSO
messages, embedded playback with audio, session renewal and redirect-loop limits.
Live provider access is still blocked by the development cloud's network policy.
See the root README for supported formats and remaining limits.
Source, icon, update feed and installer are verified by the release workflow.

## Standalone uninstall tools

- `uninstall-game-stream.sh`: download and run with `bash uninstall-game-stream.sh`.
- `game-stream-uninstaller_0.2.12.tar.gz`: the same standalone script with instructions.

Both support `--dry-run` and `--purge-user-data`; run as the normal desktop user
with the app closed. For a source checkout, `scripts/uninstall-current-setup.sh`
also removes only that checkout's editable console command, allowing the `.deb`
to be tested without old PATH/launcher conflicts. Source/dependencies stay intact.

All current artifacts are listed in `SHA256SUMS`. Every app change must rebuild
these artifacts using `scripts/release.sh`; `scripts/check-release.py` verifies
they match the current source. This directory keeps only the current release;
older release artifacts remain available in Git history.
