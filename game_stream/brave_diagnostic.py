"""Staged Brave diagnostic. Baseline uses only stdlib and native Brave startup."""
import argparse
from collections import Counter, OrderedDict
from datetime import datetime, timezone
import fcntl
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
from time import monotonic, sleep
from urllib.parse import parse_qsl, urljoin, urlsplit
import zipfile

KIND = 'game-stream-brave-diagnostic-v1'
MARKER = '.game-stream-brave-diagnostic.json'
RETURN_KEYS = frozenset(('return_to', 'return', 'return_url', 'redirect', 'redirect_url',
                         'redirect_uri', 'next', 'continue', 'url', 'target', 'destination'))
RESERVED_PORTS = {22, 8000, 8001, 8080, 8081, 8082, 8083, 8085, 9222, 31460, 50002}


class DiagnosticError(RuntimeError):
    """Only fixed, user-facing messages belong in this exception."""


def xdg(name, fallback):
    value = Path(os.environ.get(name, Path.home() / fallback))
    return value if value.is_absolute() else Path.home() / fallback


def is_snap_launcher(executable):
    launcher = Path(executable).absolute()
    return launcher.parent == Path('/snap/bin') or launcher.resolve().name in ('snap', 'snapd')


def data_root(executable=None):
    if executable and is_snap_launcher(executable):
        # Snap's home interface excludes ~/.local/share. Keep the diagnostic
        # separate from Brave's personal profile, inside its writable common data.
        return Path.home() / 'snap/brave/common/game-stream-brave-diagnostic'
    return xdg('XDG_DATA_HOME', '.local/share') / 'game-stream-brave-diagnostic'


def report_root():
    return xdg('XDG_STATE_HOME', '.local/state') / 'game-stream' / 'brave-diagnostic'


def read_marker(root):
    if root.is_symlink() or not root.is_dir():
        return False
    try:
        fd = os.open(root / MARKER, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, encoding='utf-8') as stream:
            return json.loads(stream.read(1024)) == {'kind': KIND}
    except (OSError, ValueError):
        return False


def prepare_root(root):
    if root.is_symlink() or (root.exists() and any(root.iterdir()) and not read_marker(root)):
        raise DiagnosticError('The diagnostic directory is unmarked or linked; choose a clean app-owned directory.')
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root.chmod(0o700)
    marker = root / MARKER
    if not marker.exists():
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w') as stream:
            json.dump({'kind': KIND}, stream)


def lock_profile(root):
    prepare_root(root)
    fd = os.open(root / 'diagnostic.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    lock = os.fdopen(fd, 'a')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        raise DiagnosticError('Another Brave diagnostic is running. Finish that run first.') from None
    profile = root / 'profile'
    if profile.is_symlink() or (profile / 'Default').is_symlink():
        lock.close()
        raise DiagnosticError('The diagnostic browser profile must not be linked to another profile.')
    singleton = profile / 'SingletonLock'
    if singleton.is_symlink():
        try:
            pid = int(os.readlink(singleton).rsplit('-', 1)[1])
            os.kill(pid, 0)
        except (ValueError, ProcessLookupError, FileNotFoundError):
            pass
        except PermissionError:
            lock.close()
            raise DiagnosticError('A browser is using the diagnostic profile. Close its windows first.') from None
        else:
            lock.close()
            raise DiagnosticError('A browser is using the diagnostic profile. Close its windows first.')
    profile.mkdir(mode=0o700, exist_ok=True)
    preferences = profile / 'Default' / 'Preferences'
    if preferences.is_symlink():
        lock.close()
        raise DiagnosticError('The diagnostic browser preferences must not be linked.')
    preferences.parent.mkdir(mode=0o700, exist_ok=True)
    try:
        if preferences.is_file() and preferences.stat().st_size > 8 * 1024 * 1024:
            raise DiagnosticError('The diagnostic preferences file is too large to inspect safely.')
        settings = json.loads(preferences.read_text()) if preferences.exists() else {}
        downloads = root / 'downloads'
        if downloads.is_symlink():
            raise DiagnosticError('The diagnostic download directory must not be linked.')
        downloads.mkdir(mode=0o700, exist_ok=True)
        settings.setdefault('download', {}).update(default_directory=str(downloads), prompt_for_download=True)
        fd, temporary = tempfile.mkstemp(dir=preferences.parent, prefix='.diagnostic-prefs-')
        try:
            with os.fdopen(fd, 'w') as stream:
                json.dump(settings, stream)
            os.replace(temporary, preferences)
        finally:
            Path(temporary).unlink(missing_ok=True)
    except (ValueError, TypeError, AttributeError):
        lock.close()
        raise DiagnosticError('The diagnostic preferences could not be read. Close its browser and inspect the separate profile.') from None
    return lock, profile


def safe_piece(value, limit=160):
    value = str(value)
    if re.search(r'[\x00-\x1f\x7f]', value):
        return '[redacted]'
    if re.fullmatch(r'[a-fA-F0-9]{24,}', value) or (len(value) >= 40 and re.fullmatch(r'[\w+=.%-]+', value)):
        return '[opaque]'
    return value[:limit]


def safe_url(value, base=None, depth=0):
    """Retain routing structure, never credentials, query values or fragments."""
    try:
        parsed = urlsplit(urljoin(base, value) if base else value)
        if parsed.scheme not in ('http', 'https', 'brave', 'chrome', 'about'):
            return {'scheme': 'other'}
        parts = parsed.path.split('/')
        cleaned = []
        for index, part in enumerate(parts):
            if index and parts[index - 1].lower() in ('token', 'session', 'key', 'secret', 'credential'):
                cleaned.append('[redacted]')
            elif (index == 2 and parts[1] in ('nfl', 'nba', 'mlb', 'nhl', 'soccer', 'wnba', 'ncaaf') and
                    '-vs-' in part and re.fullmatch('[a-z0-9-]{1,160}', part)):
                cleaned.append(part)
            else:
                cleaned.append(safe_piece(part))
        result = {'scheme': parsed.scheme, 'host': (parsed.hostname or '')[:253], 'path': '/'.join(cleaned)[:768]}
        fields = parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=128)
        result['query_keys'] = list(dict.fromkeys(safe_piece(key, 64) for key, value in fields))[:64]
        if depth < 3:
            returns = {}
            for key, target in fields:
                if key.lower() in RETURN_KEYS and target.startswith(('/', 'https://', 'http://')):
                    returns[safe_piece(key, 64)] = safe_url(target, parsed.geturl(), depth + 1)
            if returns:
                result['returns'] = returns
        return result
    except (ValueError, TypeError):
        return {'invalid': True}


def helper_version():
    here = Path(__file__).resolve()
    candidates = (here.parent / 'app.json', here.parent.parent / 'pyproject.toml')
    for file in candidates:
        try:
            text = file.read_text()
            value = json.loads(text).get('version') if file.suffix == '.json' else re.search(r'^version = "([\d.]+)"', text, re.M)[1]
            if re.fullmatch(r'\d+\.\d+\.\d+', value):
                return value
        except (OSError, ValueError, TypeError, IndexError):
            pass
    try:
        return importlib.metadata.version('game-stream')
    except importlib.metadata.PackageNotFoundError:
        return 'unknown'


class Report:
    MAX_EVENTS = 3000
    MAX_BYTES = 3 * 1024 * 1024

    def __init__(self, root, stage, url):
        prepare_root(root)
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-')
        self.directory = Path(tempfile.mkdtemp(prefix=stamp, dir=root))
        self.directory.chmod(0o700)
        self.start = monotonic()
        self.bytes = self.events = 0
        self.truncated = False
        self.counts = Counter()
        self.summary = dict(schema=1, kind=KIND, helper_version=helper_version(), stage=stage,
                            requested=safe_url(url), native_launch=True, capture_hooks=stage == 'capture',
                            app_redirect_rules=False, shields_automatically_verified=False,
                            privacy='No cookie values, headers, query values, page bodies, media, profile, raw errors or command lines.')
        fd = os.open(self.directory / 'events.jsonl', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        self.stream = os.fdopen(fd, 'w', encoding='utf-8')

    def add(self, kind, **fields):
        self.counts[kind] += 1
        record = dict(event=kind, seconds=round(monotonic() - self.start, 3), **fields)
        body = json.dumps(record, ensure_ascii=True, allow_nan=False) + '\n'
        size = len(body.encode())
        if self.events >= self.MAX_EVENTS or self.bytes + size > self.MAX_BYTES:
            self.truncated = True
            return
        self.stream.write(body)
        self.stream.flush()
        self.events += 1
        self.bytes += size

    def finish(self, status):
        self.stream.close()
        self.summary.update(status=status, duration_seconds=round(monotonic() - self.start, 2),
                            event_counts=dict(self.counts), events_truncated=self.truncated)
        fd = os.open(self.directory / 'report.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(self.summary, stream, indent=2, ensure_ascii=True, allow_nan=False)
        archive = self.directory.with_suffix('.zip')
        fd = os.open(archive, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as stream, zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED) as zipped:
            # Explicit manifest: the adjacent browser profile is never archived.
            for name in ('report.json', 'events.jsonl'):
                zipped.write(self.directory / name, name)
        return archive


def find_brave(explicit=None):
    executable = explicit or shutil.which('brave-browser') or shutil.which('brave-browser-stable') or shutil.which('brave')
    if not executable or not Path(executable).is_file() or not os.access(executable, os.X_OK):
        raise DiagnosticError('Brave was not found. Use --brave /absolute/path/to/your/Brave/executable.')
    try:
        result = subprocess.run([executable, '--version'], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        raise DiagnosticError('Could not read the Brave browser version.') from None
    match = re.search(r'Brave(?: Browser)?\s+(\d+(?:\.\d+){1,4})', result.stdout)
    if result.returncode or not match:
        raise DiagnosticError('The selected executable did not identify itself as Brave.')
    # Snap dispatches by the launcher name: resolving /snap/bin/brave to
    # snap/snapd turns the following browser launch into an invalid Snap command.
    return str(Path(executable).absolute()), match[1]


def browser_command(executable, profile, url, port=None, capture=False):
    command = [executable, '--user-data-dir=' + str(profile), '--no-first-run',
               '--no-default-browser-check', '--disable-background-mode']
    if port is not None:
        command += ['--remote-debugging-address=127.0.0.1', '--remote-debugging-port=' + str(port)]
    if capture:
        command += ['--mute-audio']
    return command + ['--new-window', url]


def start_browser(command, env=None):
    return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True, env=env)


def stop_process(process):
    if process is None or process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=8)
    except ProcessLookupError:
        pass
    except subprocess.TimeoutExpired:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)


def filter_evidence(profile):
    rows = []
    for parent in (profile, profile / 'Default'):
        for index in (0, 1):
            path = parent / 'adblock_cache' / f'engine{index}.dat'
            try:
                if not path.is_symlink() and path.is_file():
                    rows.append(dict(engine=index, bytes=path.stat().st_size))
            except OSError:
                pass
    return dict(dat_cache=rows, meaning='Cache presence is evidence of filter resources, not proof that Shields is active.')


def warmup(process, seconds):
    if seconds:
        print('Preparing the separate Brave profile and allowing native filter updates…', flush=True)
    deadline = monotonic() + seconds
    while monotonic() < deadline and process.poll() is None:
        sleep(min(1, max(0, deadline - monotonic())))
    if process.poll() is not None:
        raise DiagnosticError('The diagnostic Brave process exited before the test. Close any older diagnostic window and retry.')


def free_debug_port():
    while True:
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        if port not in RESERVED_PORTS:
            return port


def ensure_runtime(stage, arguments):
    required = ('playwright', 'game_stream') if stage == 'capture' else ('playwright',)
    if stage == 'baseline' or all(importlib.util.find_spec(name) is not None for name in required):
        return
    here = Path(__file__).resolve()
    source_python = here.parent.parent / '.venv/bin/python'
    package = here.parent
    runtime = xdg('XDG_DATA_HOME', '.local/share') / 'game-stream/runtime'
    candidates = []
    if here.parent.name == 'game_stream' and source_python.is_file():
        candidates.append(source_python)
    try:
        manifest = json.loads((package / 'app.json').read_text())
        state = json.loads((runtime / 'runtime.json').read_text())
        if state['sha256'] == manifest['sha256']:
            candidates.append(runtime / 'bin/python')
    except (OSError, ValueError, KeyError):
        pass
    for python in candidates:
        if python.is_file() and python.absolute() != Path(sys.executable).absolute():
            os.execv(str(python), [str(python), '-I', str(here), *arguments])
    raise DiagnosticError('Observe/capture needs the app Python runtime. Launch the updated Game Stream once, close it, then retry.')


class Observer:
    def __init__(self, context, report):
        self.context, self.report = context, report
        self.requests = OrderedDict()
        self.pages = {}
        self.sessions = []
        self.attached = set()
        self.pending = []
        context.on('page', self.watch)
        for page in context.pages:
            self.watch(page)
        self.attach_pending()

    def watch(self, page):
        if page in self.pages:
            return
        number = self.pages[page] = len(self.pages) + 1
        self.report.add('page_opened', page=number, url=safe_url(page.url))
        page.on('close', lambda: self.report.add('page_closed', page=number))
        page.on('framenavigated', lambda frame: self.report.add('frame_navigated', page=number,
            main=frame == page.main_frame, url=safe_url(frame.url)))
        page.on('download', lambda download: self.report.add('download', page=number))
        self.pending.append(page)

    def attach_pending(self):
        # Sync API calls inside a page event can yield before Network.enable
        # completes. Attach outside the callback, before navigating the source.
        while self.pending:
            page = self.pending.pop(0)
            if page.is_closed():
                continue
            try:
                self.attach(page)
            except Exception as error:
                self.report.add('observer_attach_failed', page=self.pages[page], category=type(error).__name__)

    def attach(self, page):
        number = self.pages[page]
        session = self.context.new_cdp_session(page)
        self.sessions.append(session)
        session.on('Network.requestWillBeSent', lambda event: self.request(number, event))
        session.on('Network.responseReceived', lambda event: self.response(number, event))
        session.on('Network.loadingFailed', lambda event: self.failed(number, event))
        session.on('Network.responseReceivedExtraInfo', self.cookies)
        session.send('Network.enable')
        main_frame = session.send('Page.getFrameTree')['frameTree']['frame']['id']
        session.on('Page.frameRequestedNavigation', lambda event: self.report.add('navigation_requested',
            page=number, main=event.get('frameId') == main_frame, reason=safe_piece(event.get('reason', 'other'), 64),
            url=safe_url(event.get('url', ''))))
        session.send('Page.enable')
        self.attached.add(page)

    def request(self, number, event):
        key = event['requestId']
        resource = event.get('type', 'Other')
        safe = safe_url(event['request']['url'])
        self.requests[key] = (number, resource, safe)
        self.requests.move_to_end(key)
        while len(self.requests) > 2048:
            self.requests.popitem(last=False)
        if resource != 'Document':
            return
        method = event['request'].get('method', 'unknown')
        fields = dict(page=number, url=safe, method=method if method in ('GET', 'POST', 'HEAD') else 'other',
                      initiator=event.get('initiator', {}).get('type', 'other'))
        frames = event.get('initiator', {}).get('stack', {}).get('callFrames', [])
        if frames:
            fields['script'] = safe_url(frames[0].get('url', ''))
            fields['line'] = frames[0].get('lineNumber', 0)
        previous = event.get('redirectResponse')
        if previous:
            fields['redirect_from'] = safe_url(previous.get('url', ''))
            fields['redirect_status'] = previous.get('status')
        self.report.add('document_request', **fields)

    def response(self, number, event):
        if event.get('type') != 'Document':
            return
        response = event['response']
        fields = dict(page=number, url=safe_url(response['url']), status=response.get('status'))
        for key, value in response.get('headers', {}).items():
            if key.lower() == 'location':
                fields['location'] = safe_url(value, response['url'])
        self.report.add('document_response', **fields)

    def failed(self, number, event):
        prior = self.requests.pop(event.get('requestId'), None)
        if not prior:
            return
        blocked = event.get('blockedReason')
        text = event.get('errorText', '')
        code = re.search(r'net::(ERR_[A-Z_]+)', text)
        if prior[1] == 'Document' or blocked or 'BLOCKED_BY_CLIENT' in text:
            # Non-document resource paths can contain private media identifiers.
            url = prior[2] if prior[1] == 'Document' else {'scheme': prior[2].get('scheme'), 'host': prior[2].get('host')}
            self.report.add('request_failed', page=number, resource=prior[1], url=url,
                            reason=safe_piece(blocked or 'network', 64), code=code[1] if code else 'unknown')

    def cookies(self, event):
        prior = self.requests.get(event.get('requestId'))
        if not prior or prior[1] != 'Document':
            return
        blocked = event.get('blockedCookies', [])
        reasons = Counter(safe_piece(reason, 64) for item in blocked for reason in item.get('blockedReasons', []))
        count = 0
        for key, value in event.get('headers', {}).items():
            if key.lower() == 'set-cookie':
                count += len(str(value).splitlines())
        if count or reasons:
            self.report.add('cookie_metadata', page=prior[0], set_cookie_lines=count, blocked_reasons=dict(reasons))

    def close(self):
        for session in self.sessions:
            try:
                session.detach()
            except Exception:
                pass


class Capture:
    def __init__(self, context, page, report, preview=True):
        from game_stream.bridge import BrowserRelay
        from game_stream.cmaf import CmafRelay
        from game_stream import __file__ as package_file
        self.context, self.page, self.report = context, page, report
        self.ts = self.mp4 = self.announced = self.preview = None
        self.preview_enabled = preview
        self.counts = Counter()
        report.summary.update(capture_ready=False, preview_started=False)
        self.classes = BrowserRelay, CmafRelay
        context.expose_binding('__game_stream_fragment', self.fragment)
        context.expose_binding('__game_stream_mse', self.fragment_mp4)
        root = Path(package_file).parent
        # No browser_guard, session exceptions, routes or response rewriting.
        context.add_init_script('globalThis.__game_stream_max_height=720;\n' + '\n'.join(
            (root / name).read_text() for name in ('browser_media.js', 'browser_mse.js', 'browser_bridge.js')))

    def fragment(self, binding, value):
        self.counts['ts_messages'] += 1
        if binding.get('page') != self.page or not isinstance(value, dict):
            return False
        if self.mp4 and self.mp4.selected is not None:
            return False
        if self.ts is None:
            self.ts = self.classes[0]()
        first = self.ts.selected is None
        accepted = self.ts.push((binding.get('frame'), value.get('player')), value)
        if accepted is True:
            self.counts['ts_accepted'] += 1
            if first:
                self.report.add('capture_selected', transport='ts', frame=safe_url(binding['frame'].url))
        return accepted

    def fragment_mp4(self, binding, value):
        self.counts['mp4_messages'] += 1
        if binding.get('page') != self.page or not isinstance(value, dict):
            return False
        if self.ts and self.ts.selected is not None:
            return False
        if self.mp4 is None:
            self.mp4 = self.classes[1]()
        first = self.mp4.selected is None
        accepted = self.mp4.push((binding.get('frame'), value.get('player')), value)
        if accepted is True:
            self.counts['mp4_accepted'] += 1
            if first and self.mp4.selected is not None:
                self.report.add('capture_selected', transport='mp4', frame=safe_url(binding['frame'].url))
        return accepted

    def poll(self):
        relay = self.ts if self.ts and self.ts.ready else self.mp4 if self.mp4 and self.mp4.ready else None
        if relay and relay is not self.announced:
            self.announced = relay
            self.report.add('capture_ready', transport='ts' if relay is self.ts else 'mp4')
            self.report.summary['capture_ready'] = True
            print('Media reached the diagnostic relay.', flush=True)
            vlc = shutil.which('vlc') if self.preview_enabled else None
            if vlc:
                # VLC remains outside Snap; mark its separate diagnostic data
                # even when the browser profile lives under ~/snap/brave/common.
                prepare_root(data_root())
                preview_root = data_root() / 'vlc-preview'
                if preview_root.is_symlink():
                    raise DiagnosticError('The diagnostic preview directory must not be linked.')
                preview_root.mkdir(mode=0o700, exist_ok=True)
                env = dict(os.environ, XDG_CONFIG_HOME=str(preview_root / 'config'),
                           XDG_CACHE_HOME=str(preview_root / 'cache'), XDG_DATA_HOME=str(preview_root / 'data'))
                self.preview = start_browser([vlc, '--ignore-config', '--no-media-library', '--no-one-instance',
                                              '--no-video-title-show', '--network-caching=1500', relay.url], env)
                self.report.summary['preview_started'] = True
        if relay:
            self.report.summary['accepted_segments'] = relay.next_sequence
        self.report.summary['capture_counts'] = dict(self.counts)

    def close(self):
        stop_process(self.preview)
        for relay in (self.ts, self.mp4):
            if relay:
                relay.close()


def wait_cdp(port, process):
    import http.client
    deadline = monotonic() + 20
    while monotonic() < deadline and process.poll() is None:
        connection = http.client.HTTPConnection('127.0.0.1', port, timeout=.5)
        try:
            connection.request('GET', '/json/version')
            response = connection.getresponse()
            if response.status == 200:
                response.read(65536)
                return
        except OSError:
            pass
        finally:
            connection.close()
        sleep(.1)
    raise DiagnosticError('Could not connect to the isolated diagnostic browser.')


def run_observed(process, port, url, report, stage, seconds, preview=True):
    from playwright.sync_api import sync_playwright, Error as BrowserError
    if Path(__file__).parent.name == 'game_stream' and not __package__:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    wait_cdp(port, process)
    os.environ.setdefault('NODE_OPTIONS', '--max-old-space-size=512')
    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(f'http://127.0.0.1:{port}')
        context = browser.contexts[0]
        observer = Observer(context, report)
        page = context.new_page()
        observer.attach_pending()
        if page not in observer.attached:
            raise DiagnosticError('Could not attach navigation logging before loading the game.')
        capture = Capture(context, page, report, preview) if stage == 'capture' else None
        try:
            try:
                page.goto(url, wait_until='domcontentloaded', timeout=30000)
            except BrowserError:
                report.add('navigation_wait_interrupted')
            deadline = monotonic() + seconds
            next_sample = 0
            while process.poll() is None and browser.is_connected() and not page.is_closed() and monotonic() < deadline:
                observer.attach_pending()
                if capture:
                    capture.poll()
                if monotonic() >= next_sample:
                    rows = []
                    for frame in page.frames[:32]:
                        try:
                            value = frame.evaluate('''() => [...document.querySelectorAll('video')].slice(0,4).map(v=>({
                              paused:v.paused,ended:v.ended,ready_state:v.readyState,width:v.videoWidth,height:v.videoHeight}))''')
                            approved = []
                            for video in value[:4] if isinstance(value, list) else []:
                                if not isinstance(video, dict):
                                    continue
                                clean = {key: video[key] for key in ('paused', 'ended') if type(video.get(key)) is bool}
                                clean.update({key: video[key] for key in ('ready_state', 'width', 'height')
                                              if type(video.get(key)) is int and 0 <= video[key] <= 32768})
                                approved.append(clean)
                            if approved:
                                rows.append(dict(frame=safe_url(frame.url), videos=approved))
                        except BrowserError:
                            pass
                    report.add('video_state', page_url=safe_url(page.url), frames=rows)
                    next_sample = monotonic() + 5
                try:
                    page.wait_for_timeout(200)
                except BrowserError:
                    if page.is_closed() or not browser.is_connected():
                        break
                    raise
        finally:
            if capture:
                capture.close()
            observer.close()
            # Only this helper owns this process/profile. No other browser is attached.
            if browser.is_connected():
                browser.close()


def observations():
    values = {}
    if not sys.stdin.isatty():
        return values
    for key, prompt in (('shields_ui_enabled', 'Was Shields enabled (lion icon)?'),
                        ('video_played', 'Did the game video play?'),
                        ('unwanted_navigation', 'Did the game tab leave the expected page?'),
                        ('ads_visible', 'Were there advertising popups or overlays?')):
        try:
            value = input(prompt + ' [y/n, Enter to skip] ').strip().lower()
        except (EOFError, KeyboardInterrupt):
            break
        if value in ('y', 'yes', 'n', 'no'):
            values[key] = value in ('y', 'yes')
    return values


def main(arguments=None):
    arguments = list(sys.argv[1:] if arguments is None else arguments)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('url', nargs='?', help='Current game webpage URL')
    parser.add_argument('--stage', choices=('baseline', 'observe', 'capture'), default='baseline')
    parser.add_argument('--brave', help='Absolute path to the installed Brave executable')
    parser.add_argument('--seconds', type=int, default=120, help='Maximum test duration after warmup (15–900)')
    parser.add_argument('--warmup-seconds', type=int, default=30, help='Allow native filter updates before opening the game (0–300)')
    parser.add_argument('--no-preview', action='store_true', help='Capture without opening a separate VLC preview')
    args = parser.parse_args(arguments)
    if not args.url or not 15 <= args.seconds <= 900 or not 0 <= args.warmup_seconds <= 300:
        parser.error('Provide a game URL, 15–900 test seconds and 0–300 warmup seconds.')
    try:
        parsed = urlsplit(args.url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError()
        parsed.port
    except ValueError:
        parser.error('Use an HTTP(S) game URL without embedded credentials.')
    if os.geteuid() == 0:
        parser.error('Run this as your desktop user, without sudo.')
    report = lock = process = None
    status = 'error'
    phase = 'setup'
    game_launched = False
    try:
        if args.stage != 'baseline' and Path(__file__).parent.name == 'game_stream' and not __package__:
            sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        ensure_runtime(args.stage, arguments)
        executable, version = find_brave(args.brave)
        lock, profile = lock_profile(data_root(executable))
        report = Report(report_root(), args.stage, args.url)
        report.summary['brave_version'] = version
        report.summary['launcher_type'] = 'snap' if is_snap_launcher(executable) else 'native'
        port = None if args.stage == 'baseline' else free_debug_port()
        report.summary['remote_observer'] = port is not None
        print('Using the separate Game Stream Brave diagnostic profile; normal Brave data is not used.', flush=True)
        # Warm up without automation, then close that window before the source
        # run. Components can update; no Playwright launch defaults are used.
        phase = 'warmup'
        process = start_browser(browser_command(executable, profile, 'brave://components'))
        warmup(process, args.warmup_seconds)
        stop_process(process)
        process = None
        report.summary['filters_before'] = filter_evidence(profile)
        print('Keep Shields on. Start the game video. Close the diagnostic browser when finished, or press Ctrl+C here.', flush=True)
        print(f'This stage ends after at most {args.seconds} seconds.', flush=True)
        phase = 'source'
        process = start_browser(browser_command(executable, profile,
            args.url if args.stage == 'baseline' else 'about:blank', port, args.stage == 'capture'))
        game_launched = True
        if args.stage == 'baseline':
            # No CDP connection, Playwright flags, injection or request policy.
            deadline = monotonic() + args.seconds
            while process.poll() is None and monotonic() < deadline:
                sleep(.2)
            if process.poll() not in (None, 0):
                raise DiagnosticError('The diagnostic Brave process exited with an error while opening the game.')
        else:
            run_observed(process, port, args.url, report, args.stage, args.seconds, not args.no_preview)
        status = 'completed'
    except KeyboardInterrupt:
        status = 'stopped'
    except Exception as error:
        if report:
            report.add('diagnostic_error', category=type(error).__name__, phase=phase,
                       browser_exit_code=process.poll() if process else None)
        if isinstance(error, DiagnosticError):
            print(str(error), file=sys.stderr)
        else:
            detail = 'Its report records a redacted error category.' if report else 'No report was created.'
            print('The diagnostic could not finish. ' + detail, file=sys.stderr)
    finally:
        if report:
            report.summary.update(last_phase=phase, game_launch_attempted=game_launched,
                                  browser_exit_code=process.poll() if process else None)
        stop_process(process)
        if report:
            report.summary['filters_after'] = filter_evidence(profile)
            report.summary['observations'] = observations() if game_launched and status != 'error' else {}
            archive = report.finish(status)
            print('Upload this report ZIP (the profile is excluded):\n' + str(archive), flush=True)
        if lock:
            lock.close()
    return 0 if status != 'error' else 1


if __name__ == '__main__':
    raise SystemExit(main())
