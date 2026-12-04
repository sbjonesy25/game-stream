"""Discover ordinary HLS or keep a browser session relaying decoded media."""
from dataclasses import dataclass, field
from http.cookiejar import MozillaCookieJar
from threading import Event
from time import monotonic
from time import time
from urllib.parse import urlsplit
import os
import shutil
from pathlib import Path

BROWSER_BRIDGE_GRACE = 15
COOKIE_REFRESH_INTERVAL = 5


def live_manifest(response):
    """A page's incidental/VOD playlist is not proof of a playable live source."""
    try:
        if response.request.timing.get('responseEnd', -1) < 0:
            return None  # Do not block the resolver on an unfinished response body.
        length = response.headers.get('content-length', '')
        if length.isdecimal() and int(length) > 256 * 1024:
            return False
        body = response.body()
        if len(body) > 256 * 1024:
            return False
        text = body.decode('utf-8-sig').strip()
        return (text.startswith('#EXTM3U') and '#EXT-X-ENDLIST' not in text and
                '#EXT-X-PLAYLIST-TYPE:VOD' not in text and
                ('#EXTINF:' in text or '#EXT-X-STREAM-INF:' in text))
    except Exception:
        return False


def response_source(response, context):
    headers = response.request.all_headers()
    kept = {k: v for k, v in headers.items()
            if k.lower() in ('referer', 'origin', 'user-agent', 'authorization')}
    return Source(response.url, kept, context.cookies())


@dataclass
class Source:
    url: str
    headers: dict = field(default_factory=dict)
    cookies: list = field(default_factory=list)
    relay: object = field(default=None, repr=False)


def validate_url(url):
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('Enter an HTTP or HTTPS URL without embedded credentials.')
    return url


def load_cookies(path):
    if not path:
        return []
    jar = MozillaCookieJar(path)
    jar.load(ignore_discard=True, ignore_expires=True)
    result = []
    for cookie in jar:
        if cookie.expires and cookie.expires < time():
            continue
        item = dict(name=cookie.name, value=cookie.value, domain=cookie.domain,
                    path=cookie.path or '/', secure=cookie.secure)
        if cookie.expires:
            item['expires'] = cookie.expires
        result.append(item)
    return result


def resolve(url, cookie_file='', visible=False, cancel=None, timeout=150,
            on_ready=None, on_status=None, auto_play=False, max_height=720,
            browser_protection=True, blocked_hosts=(), on_diagnostics=None,
            browser_backend='chromium', browser_slot=1):
    """With on_ready, run a browser bridge until cancellation; otherwise discover HLS."""
    validate_url(url)
    if type(max_height) is not int or max_height not in (0, 720, 1080):
        raise ValueError('Invalid browser source quality')
    if type(browser_protection) is not bool:
        raise ValueError('Invalid browser protection setting')
    if browser_backend not in ('chromium', 'native-brave'):
        raise ValueError('Choose a supported source browser in Preferences.')
    if urlsplit(url).path.lower().endswith('.m3u8'):
        source = Source(url, cookies=load_cookies(cookie_file))
        if on_ready:
            on_ready(source)
        return source
    if browser_backend == 'native-brave':
        from .native_brave import resolve_native
        return resolve_native(url, cancel=cancel, on_ready=on_ready, on_status=on_status,
                              on_diagnostics=on_diagnostics, slot=browser_slot, timeout=timeout)
    cookies = load_cookies(cookie_file)
    from playwright.sync_api import sync_playwright, TimeoutError as BrowserTimeout, Error as BrowserError
    from .bridge import BrowserRelay
    from .cmaf import CmafRelay
    from .browser_guard import BrowserGuard
    from .browser_recovery import WAITING, navigation_issue, recovery_text, show_recovery
    interactive = visible and on_ready is not None
    guard = BrowserGuard(browser_protection, blocked_hosts, source_url=url)
    if browser_protection and guard.blocked(url, 'document'):
        raise ValueError('The source is blocked by browser protection. Check Preferences → Browser and reload.')
    cancel = cancel or Event()
    # Four independent automation drivers must not each wait for a multi-GB
    # Node heap before collecting transient base64/JSON fragment messages.
    # Preserve any explicit user Node configuration.
    os.environ.setdefault('NODE_OPTIONS', '--max-old-space-size=512')
    with sync_playwright() as p:
        executable = os.environ.get('GAME_STREAM_CHROMIUM') or os.environ.get('STREAMWALL_CHROMIUM')
        if not executable and not os.path.exists(p.chromium.executable_path):
            executable = shutil.which('chromium') or shutil.which('chromium-browser')
        browser = p.chromium.launch(executable_path=executable, headless=not visible,
            ignore_default_args=['--disable-popup-blocking'],
            args=['--mute-audio', '--autoplay-policy=no-user-gesture-required', '--disable-background-timer-throttling',
                  '--disable-renderer-backgrounding', '--disable-backgrounding-occluded-windows', '--disable-notifications'])
        bridge = None
        mse = None
        announced = False
        ordinary_source = None
        announced_relay = None
        relay_epoch = 0
        cookie_refresh = 0
        try:
            context = browser.new_context(accept_downloads=False, service_workers='block' if browser_protection else 'allow')
            guard.install(context)
            context.add_init_script(Path(__file__).with_name('browser_media.js').read_text())
            if cookies:
                context.add_cookies(cookies)
            if on_ready:
                def retire_detached():
                    nonlocal bridge, mse
                    if bridge and (relay_epoch != guard.capture_epoch or
                                   (bridge.selected and bridge.selected[0].is_detached())):
                        bridge.close()
                        bridge = None
                    if mse and (relay_epoch != guard.capture_epoch or
                                (mse.selected and mse.selected[0].is_detached())):
                        mse.close()
                        mse = None
                def fragment(binding, message):
                    nonlocal bridge, mse, relay_epoch
                    if cancel.is_set() or not isinstance(message, dict):
                        return
                    if not guard.can_capture(binding.get('frame')):
                        return False
                    retire_detached()
                    if mse and mse.selected is not None:
                        return False
                    if bridge is None:
                        bridge = BrowserRelay()
                        relay_epoch = guard.capture_epoch
                    accepted = bridge.push((binding['frame'], message.get('player')), message)
                    if accepted is True and mse:
                        mse.close()
                        mse = None
                    return accepted
                def mse_fragment(binding, message):
                    nonlocal mse, relay_epoch
                    if cancel.is_set() or not isinstance(message, dict):
                        return
                    if not guard.can_capture(binding.get('frame')):
                        return False
                    retire_detached()
                    if bridge and bridge.selected is not None:
                        return False
                    if mse is None:
                        mse = CmafRelay()
                        relay_epoch = guard.capture_epoch
                    return mse.push((binding['frame'], message.get('player')), message)
                context.expose_binding('__game_stream_fragment', fragment)
                context.expose_binding('__game_stream_mse', mse_fragment)
                script = '\n'.join(Path(__file__).with_name(name).read_text() for name in ('browser_mse.js', 'browser_bridge.js'))
                context.add_init_script(script=f'globalThis.__game_stream_max_height = {max_height};\n' + script)
            page = context.new_page()
            guard.watch(page)
            found = []

            def inspect(response):
                mime = response.headers.get('content-type', '').lower()
                if response.ok and ('.m3u8' in urlsplit(response.url).path.lower() or
                                    'mpegurl' in mime):
                    if guard.enabled and guard.site_session:
                        try:
                            if not guard.can_capture(response.request.frame):
                                return
                        except BrowserError:
                            return
                    found.append(dict(response=response, live=None))
                    del found[:-8]  # Keep candidate response objects bounded.

            page.on('response', inspect)
            deadline = monotonic() + timeout
            recovery_kind = None
            startup_issue = 'none'
            recovery_redirect_count = 0
            try:
                page.goto(url, wait_until='domcontentloaded', timeout=30000)
            except BrowserTimeout:
                pass
            except BrowserError as exc:
                if page.is_closed() or not browser.is_connected():
                    raise
                if guard.initial_redirect_blocked:
                    recovery_kind = ('session' if guard.redirect_reason in ('session-loop', 'session-return') else
                                     'redirect-home' if guard.redirect_reason == 'home' else 'redirect')
                    startup_issue = 'session' if recovery_kind == 'session' else 'redirect'
                    destination = 'its home page' if guard.redirect_reason == 'home' else 'a different page'
                    if on_diagnostics:
                        on_diagnostics(dict(guard.counts, protection=browser_protection,
                                            video_seen=False, phase='blocked', waiting_for_user=interactive,
                                            startup_issue=startup_issue, navigation_block_reason=guard.redirect_reason,
                                            navigation_scope='game' if guard.game_path else 'site'))
                    if not interactive:
                        if recovery_kind == 'session':
                            raise RuntimeError('The source session could not complete: a redirect loop or unexpected return page was blocked. '
                                'Enable Preferences → Playback → Show browser and reload to inspect the source session.') from None
                        raise RuntimeError(f'The website redirected this source to {destination} before providing a player. '
                            'Game Stream blocked that redirect. The link may be unavailable, expired or require site sign-in. '
                            'Enable Preferences → Playback → Show browser and reload to inspect it. '
                            'Try another current game/server link; disable Browser protection only if you need ordinary sign-in.') from None
                else:
                    startup_issue = navigation_issue(exc)
                    if startup_issue != 'interrupted':
                        if not interactive:
                            raise
                        recovery_kind = startup_issue
                if recovery_kind:
                    rendered = show_recovery(page, url, recovery_kind, guard.last_blocked_url)
                    guard.recovery_document = rendered
                    recovery_redirect_count = guard.counts['blocked_server_redirects']
                    if on_status:
                        on_status(recovery_text(recovery_kind, rendered=rendered))
            last_click = 0
            playing_since = None
            previous_frames = []
            was_playing = False
            seen_video = False
            next_diagnostics = 0
            diagnostic_phase = None
            status_phase = None
            js_windows = js_redirects = 0
            timeout_reported = False
            while not cancel.is_set():
                if page.is_closed():
                    raise RuntimeError('The source browser was closed. Load again and leave it running during playback.')
                resume = guard.consume_session_resume()
                if resume:
                    try:
                        page.evaluate('url => location.replace(url)', resume)
                    except BrowserError:
                        if page.is_closed() or not browser.is_connected():
                            raise
                if interactive and not announced:
                    if (guard.initial_redirect_blocked and not guard.media_ready and
                            guard.counts['blocked_server_redirects'] != recovery_redirect_count):
                        recovery_kind = ('session' if guard.redirect_reason in ('session-loop', 'session-return') else
                                         'redirect-home' if guard.redirect_reason == 'home' else 'redirect')
                        startup_issue = 'session' if recovery_kind == 'session' else 'redirect'
                        rendered = show_recovery(page, url, recovery_kind, guard.last_blocked_url)
                        guard.recovery_document = rendered
                        recovery_redirect_count = guard.counts['blocked_server_redirects']
                        if on_status:
                            on_status(recovery_text(recovery_kind, rendered=rendered))
                    elif recovery_kind and guard.had_document:
                        recovery_kind = None
                        startup_issue = 'none'
                        if on_status:
                            on_status(WAITING)
                browser_relay = bridge if bridge and bridge.ready else mse if mse and mse.ready else None
                if browser_relay and browser_relay is not announced_relay:
                    if not announced:
                        page.remove_listener('response', inspect)
                    announced = 'bridge'
                    announced_relay = browser_relay
                    ordinary_source = None
                    found.clear()
                    source = Source(browser_relay.url, relay=browser_relay)
                    on_ready(source)
                    guard.media_connected()
                    if on_status:
                        on_status('Browser video connected — keep the source browser running')
                    if visible:
                        try:
                            session = context.new_cdp_session(page)
                            window = session.send('Browser.getWindowForTarget')
                            session.send('Browser.setWindowBounds', {
                                'windowId': window['windowId'], 'bounds': {'windowState': 'minimized'}})
                            session.detach()
                        except Exception:
                            pass  # Window managers may not support minimizing via CDP.
                if not announced and found and not on_ready:
                    return response_source(found[0]['response'], context)
                if not announced and on_ready:
                    active_frames = []
                    frame_windows = frame_redirects = 0
                    for frame in page.frames:
                        try:
                            state = frame.evaluate('() => globalThis.__game_stream_media_state?.()')
                            if state and state['playing'] and guard.can_capture(frame):
                                active_frames.append(frame)
                            if state:
                                frame_windows += state['blocked_windows']
                                frame_redirects += state['blocked_redirects']
                        except Exception:
                            pass
                    js_windows = max(js_windows, frame_windows)
                    js_redirects = max(js_redirects, frame_redirects)
                    if bool(active_frames) != was_playing:
                        was_playing = bool(active_frames)
                        if on_status:
                            on_status('Video is playing — connecting to Game Stream…' if was_playing else
                                      WAITING)
                    if not active_frames:
                        playing_since = None
                    elif active_frames != previous_frames or playing_since is None:
                        playing_since = monotonic()
                    previous_frames = active_frames
                    seen_video |= bool(active_frames)
                    if (playing_since is not None and monotonic() - playing_since >= BROWSER_BRIDGE_GRACE
                            and (bridge is None or bridge.selected is None) and (mse is None or mse.selected is None)):
                        for candidate in tuple(reversed(found)):
                            response = candidate['response']
                            try:
                                if response.request.frame not in active_frames:
                                    continue
                            except Exception:
                                continue
                            if candidate['live'] is None:
                                candidate['live'] = live_manifest(response)
                            if not candidate['live']:
                                continue
                            ordinary_source = response_source(response, context)
                            announced = 'direct'
                            page.remove_listener('response', inspect)
                            found.clear()
                            on_ready(ordinary_source)
                            guard.media_connected()
                            cookie_refresh = monotonic()
                            if on_status:
                                on_status('Live HLS handoff — keeping the source browser open')
                            break
                if ordinary_source and monotonic() - cookie_refresh >= COOKIE_REFRESH_INTERVAL:
                    ordinary_source.cookies = context.cookies()
                    cookie_refresh = monotonic()
                phase = ('browser' if announced == 'bridge' else 'direct' if announced else
                         'session' if guard.site_session and guard.site_session.active else
                         'blocked' if guard.initial_redirect_blocked else 'waiting')
                if phase == 'session' and status_phase != phase and on_status:
                    on_status('Preparing the source session — complete any sign-in prompt in its browser.')
                elif phase == 'waiting' and status_phase == 'session' and not was_playing and on_status:
                    on_status(WAITING)
                status_phase = phase
                if on_diagnostics and (monotonic() >= next_diagnostics or phase != diagnostic_phase):
                    if announced:
                        # Keep post-handoff redirect counters current without
                        # scanning video geometry or polling the DOM continuously.
                        frame_windows = frame_redirects = 0
                        for frame in page.frames:
                            try:
                                counters = frame.evaluate('''() => {
                                    const g=globalThis.__game_stream_guard;
                                    const count=value=>Number.isSafeInteger(value)&&value>=0?value:0;
                                    return {windows:count(g?.windows),navigations:count(g?.navigations)};
                                }''')
                                if counters:
                                    frame_windows += counters.get('windows', 0)
                                    frame_redirects += counters.get('navigations', 0)
                            except Exception:
                                pass
                        js_windows = max(js_windows, frame_windows)
                        js_redirects = max(js_redirects, frame_redirects)
                    on_diagnostics(dict(guard.counts,
                        blocked_popups=guard.counts['blocked_popups'] + js_windows,
                        blocked_navigations=guard.counts['blocked_navigations'] + js_redirects,
                        blocked_game_navigations=guard.counts['blocked_game_navigations'] + (js_redirects if guard.game_path else 0),
                        protection=browser_protection, video_seen=seen_video or bool(announced),
                        ts_segments=bridge.next_sequence if bridge else 0,
                        mp4_segments=mse.next_sequence if mse else 0,
                        navigation_scope='game' if guard.game_path else 'site',
                        waiting_for_user=interactive and not bool(announced), startup_issue=startup_issue,
                        navigation_block_reason=guard.redirect_reason or 'none',
                        session_active=bool(guard.site_session and guard.site_session.active),
                        phase=phase))
                    next_diagnostics = monotonic() + 5
                    diagnostic_phase = phase
                if not announced and monotonic() > deadline:
                    if not interactive:
                        raise RuntimeError('No supported video detected. In browser mode, press Play and wait for video. '
                                           'Supported media: HLS and clear MPEG-TS or fragmented MP4 browser playback. '
                                           'Protected video and unsupported codecs cannot be transferred.')
                    if not timeout_reported:
                        timeout_reported = True
                        if not recovery_kind:
                            startup_issue = 'timeout'
                            if on_status:
                                if guard.site_session and guard.site_session.active:
                                    on_status('Source session is still waiting. Browser remains open — complete any sign-in prompt, '
                                              'or Stop / Load another link.')
                                else:
                                    on_status('No supported video yet. Browser remains open — press Play, '
                                              'choose another server there, or Stop / Load another link.')
                # Never click a playing video: that would pause the source.
                # Explicit auto_play callers can try Play in visible mode too.
                if (not visible or auto_play) and not announced and monotonic() - last_click > 5:
                    for frame in page.frames:
                        try:
                            frame.evaluate('() => globalThis.__game_stream_scan?.()')
                            paused = frame.evaluate('() => globalThis.__game_stream_media_state?.().paused ?? true')
                            if not paused:
                                continue
                        except Exception:
                            continue
                        clicked = False
                        for selector in ('.vjs-big-play-button', '.jw-icon-playback[aria-label="Play"]',
                                         '.play-wrapper', 'button[aria-label="Play"]'):
                            try:
                                control = frame.locator(selector).first
                                if control.is_visible():
                                    control.click(timeout=150)
                                    clicked = True
                                    break
                            except Exception:
                                pass
                        if not clicked:
                            try:
                                frame.evaluate("""() => { const v = globalThis.__game_stream_primary_video?.();
                                    if (v) {v.muted = true; if (v.paused) v.play().catch(() => {});}
                                }""")
                            except Exception:
                                pass
                    last_click = monotonic()
                page.wait_for_timeout(500 if announced or timeout_reported or recovery_kind else 150)
            if not announced:
                raise RuntimeError('Cancelled')
        finally:
            try:
                browser.close()
            finally:
                if bridge:
                    bridge.close()
                if mse:
                    mse.close()
