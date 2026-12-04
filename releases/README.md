# Ubuntu installer

Download `game-stream_0.2.15_amd64.deb` and `SHA256SUMS` from this directory.

```bash
sha256sum -c SHA256SUMS
sudo apt install ./game-stream_0.2.15_amd64.deb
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

v0.2.15 adds an opt-in experimental Native Brave resolver in Preferences > Browser.
It uses native Shields and a restricted Target/Network connection to relay clear
TS, including prefixed/JSON/base64-wrapped TS, into the app without Playwright
page attachment. Per-quadrant profiles, bounded buffers and owned cleanup are
included. Direct HLS and the existing default Chromium resolver remain available.
Current live payload handoff is unverified; see validation/native-brave-0.2.15.md
and the root README for supported formats, setup and resource limitations.

v0.2.14 fixed Snap Brave diagnostic startup: preserve the `/snap/bin/brave`
launcher and use a separate profile under Brave's writable Snap common data.
Reports now include the startup phase/exit code, and failed runs skip playback
questions. The main app's playback/filtering is unchanged. See
`validation/brave-snap-0.2.14.md` for the reported failure and validation limits.

`game-stream-brave-diagnostic` is also available from source as
`scripts/diagnose-brave.sh`. Start with baseline: installed native Brave, a separate
profile, normal filter updates, no app blocking/capture hooks or debugging port.
After reviewing the host baseline, observe and capture stages isolate navigation
logging from media handoff. Capture can open a separate VLC preview. Each run
produces a bounded, redacted ZIP excluding the profile, cookies and media.
The main app's playback and filtering behavior is unchanged. Brave must already
be installed. Cloud checks use local Chromium/FFmpeg fixtures; Brave/Shields and
live provider playback still need a host test. See the root README for commands
and `validation/brave-diagnostic-0.2.13.md` for evidence and limits.
The uninstaller removes inactive marked diagnostic profile data and preserves
diagnostic reports unless `--purge-user-data` is specified.
Source, icon, update feed and installer are verified by the release workflow.

## Standalone uninstall tools

- `uninstall-game-stream.sh`: download and run with `bash uninstall-game-stream.sh`.
- `game-stream-uninstaller_0.2.15.tar.gz`: the same standalone script with instructions.

Both support `--dry-run` and `--purge-user-data`; run as the normal desktop user
with the app closed. For a source checkout, `scripts/uninstall-current-setup.sh`
also removes only that checkout's editable console command, allowing the `.deb`
to be tested without old PATH/launcher conflicts. Source/dependencies stay intact.

All current artifacts are listed in `SHA256SUMS`. Every app change must rebuild
these artifacts using `scripts/release.sh`; `scripts/check-release.py` verifies
they match the current source. This directory keeps only the current release;
older release artifacts remain available in Git history.
