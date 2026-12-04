# Ubuntu installer

Download `game-stream_0.2.11_amd64.deb` and `SHA256SUMS` from this directory.

```bash
sha256sum -c SHA256SUMS
sudo apt install ./game-stream_0.2.11_amd64.deb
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

v0.2.11 fixes the immediate browser close after a blocked startup redirect.
With Show browser enabled, Chromium stays open with a local recovery page and
Retry source button. The blocked hostname/path is shown with query values hidden.
Retry keeps the browser context and cookies; it does not bypass redirect protection
or TLS checks. Early allowed navigation, startup network/certificate errors and
late Play clicks no longer end visible-browser resolution immediately. Load stays
available to replace a waiting source, with serialized teardown of its old browser.
No automatic source retry is added. Stop and app shutdown still close the browser.
Headless/noninteractive resolution retains its timeout/error behavior.
Local browser tests cover recovery, cookie retention, handoff and cleanup; the
development environment still blocks live provider access.
See the root README for supported formats and remaining limits.
Source, icon, update feed and installer are verified by the release workflow.

## Standalone uninstall tools

- `uninstall-game-stream.sh`: download and run with `bash uninstall-game-stream.sh`.
- `game-stream-uninstaller_0.2.11.tar.gz`: the same standalone script with instructions.

Both support `--dry-run` and `--purge-user-data`; run as the normal desktop user
with the app closed. For a source checkout, `scripts/uninstall-current-setup.sh`
also removes only that checkout's editable console command, allowing the `.deb`
to be tested without old PATH/launcher conflicts. Source/dependencies stay intact.

All current artifacts are listed in `SHA256SUMS`. Every app change must rebuild
these artifacts using `scripts/release.sh`; `scripts/check-release.py` verifies
they match the current source. This directory keeps only the current release;
older release artifacts remain available in Git history.
