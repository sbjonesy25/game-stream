# Ubuntu installer

Download `game-stream_0.2.10_amd64.deb` and `SHA256SUMS` from this directory.

```bash
sha256sum -c SHA256SUMS
sudo apt install ./game-stream_0.2.10_amd64.deb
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

v0.2.10 keeps recognized StreamEast event links on the selected game, including
blocking redirects back to the same site's home page. Numbered game servers and
embedded player/CDN navigation remain available. Chromium checks HTTP redirects
and Refresh headers before replacing the player; script, form, meta-refresh and
history navigation are protected too. The observed popunder initialization API
is suppressed. Initial server redirects without a player produce a specific error
instead of a reload loop. Preferences > Browser controls protection and blocked
domains; changes apply on the next Load. Post-handoff debug counters stay current.
The source browser remains Chromium and native VLC plays the application video.
Local browser/HTTP regression tests cover the three supplied URL shapes; live
provider access is blocked by the development environment's network policy.
See the root README for supported formats and remaining limits.
Source, icon, update feed and installer are verified by the release workflow.

## Standalone uninstall tools

- `uninstall-game-stream.sh`: download and run with `bash uninstall-game-stream.sh`.
- `game-stream-uninstaller_0.2.10.tar.gz`: the same standalone script with instructions.

Both support `--dry-run` and `--purge-user-data`; run as the normal desktop user
with the app closed. For a source checkout, `scripts/uninstall-current-setup.sh`
also removes only that checkout's editable console command, allowing the `.deb`
to be tested without old PATH/launcher conflicts. Source/dependencies stay intact.

All current artifacts are listed in `SHA256SUMS`. Every app change must rebuild
these artifacts using `scripts/release.sh`; `scripts/check-release.py` verifies
they match the current source. This directory keeps only the current release;
older release artifacts remain available in Git history.
