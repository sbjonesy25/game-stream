"""Optional native Brave resolver; no Playwright browser connection or page hooks."""
import base64
import json
import os
from pathlib import Path
import selectors
import subprocess
from threading import Event
from time import monotonic, sleep

from .brave_diagnostic import (data_root, filter_evidence, find_brave, free_debug_port,
                               lock_profile, start_browser, stop_process, browser_command)
from .bridge import BrowserRelay


def ts_timing(data):
    """Return video/audio PTS span for a complete clear TS fragment, in seconds."""
    clocks = {}
    for offset in range(0, len(data)-187, 188):
        packet = data[offset:offset+188]
        if packet[0] != 0x47 or packet[3] & 0xc0:
            return None
        if not packet[1] & 0x40 or not packet[3] & 0x10:
            continue
        position = 4 + (1+packet[4] if packet[3] & 0x20 else 0)
        payload = packet[position:]
        if len(payload) < 14 or payload[:3] != b'\x00\x00\x01' or not payload[7] & 0x80:
            continue
        stream_id = payload[3]
        if not (0xc0 <= stream_id <= 0xef or stream_id == 0xbd):
            continue
        p = payload[9:14]
        if any(p[i] & 1 == 0 for i in (0, 2, 4)):
            continue
        pts = ((p[0] >> 1 & 7) << 30 | p[1] << 22 | (p[2] >> 1) << 15 | p[3] << 7 | p[4] >> 1)
        pid = (packet[1] & 31) << 8 | packet[2]
        first, _ = clocks.setdefault(pid, (pts, pts))
        clocks[pid] = first, pts
    spans = [(first / 90000, ((last-first) % (1 << 33))/90000) for first, last in clocks.values()]
    spans = [(start, span) for start, span in spans if .05 <= span <= 60]
    if not spans:
        return None
    start, span = max(spans, key=lambda row: row[1])
    return start, min(60, span + 1/30)


def resolve_native(url, cancel=None, on_ready=None, on_status=None, on_diagnostics=None,
                   slot=1, timeout=150, warmup_seconds=30):
    from urllib.parse import urlsplit
    from .resolver import Source
    import playwright
    if on_ready is None:
        raise ValueError('Native Brave requires live app playback; use the resolver through a quadrant.')
    if type(slot) is not int or not 1 <= slot <= 4:
        raise ValueError('Choose a Brave quadrant from 1 to 4.')
    cancel = cancel or Event()
    executable, _ = find_brave(os.environ.get('GAME_STREAM_BRAVE'))
    root = data_root(executable).with_name(f'game-stream-brave-pane-{slot}')
    lock, profile = lock_profile(root)
    browser = transport = relay = None
    selector = selectors.DefaultSelector()
    announced = False
    candidate = None
    sequence = 0
    last_pts = None
    last_segment = monotonic()
    cc = 0
    buffer = bytearray()
    status = on_status or (lambda message: None)
    try:
        if not filter_evidence(profile)['dat_cache']:
            status('Preparing the separate Brave profile and Shields filters…')
            browser = start_browser(browser_command(executable, profile, 'brave://components'))
            deadline = monotonic()+warmup_seconds
            while monotonic() < deadline and not cancel.is_set() and browser.poll() is None:
                sleep(.1)
            if cancel.is_set():
                return
            if browser.poll() is not None:
                raise RuntimeError('Brave closed during preparation. Check its installation and retry.')
            stop_process(browser)
            browser = None
        port = free_debug_port()
        browser = start_browser(browser_command(executable, profile, url, port, capture=True))
        node = Path(playwright.__file__).parent / 'driver/node'
        origin = urlsplit(url).scheme+'://'+urlsplit(url).netloc
        transport = subprocess.Popen([str(node), '--max-old-space-size=128',
            str(Path(__file__).with_suffix('.js')), str(port), origin],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
        os.set_blocking(transport.stdout.fileno(), False)
        selector.register(transport.stdout, selectors.EVENT_READ)
        status('Open the Brave player and press Play. Keep Shields enabled; waiting for clear video…')
        started = monotonic()
        retries = 0
        retry_window = started
        observer_paused = False
        waiting = False
        while not cancel.is_set():
            if browser.poll() is not None:
                raise RuntimeError('The source Brave window closed. Load to reconnect.')
            if transport.poll() is not None:
                if monotonic()-retry_window > 60:
                    retries, retry_window = 0, monotonic()
                    observer_paused = False
                if retries >= 3:
                    if not observer_paused:
                        observer_paused = True
                        status('Brave is still open. Network observation paused; Stop or reload to retry.')
                        if on_diagnostics:
                            on_diagnostics(dict(native_brave=True, waiting_for_user=True))
                    cancel.wait(1)
                    continue
                retries += 1
                selector.unregister(transport.stdout)
                transport.stdout.close()
                buffer.clear()
                status('Brave is still open. Reconnecting its network observer…')
                transport = subprocess.Popen([str(node), '--max-old-space-size=128',
                    str(Path(__file__).with_suffix('.js')), str(port), origin], stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
                os.set_blocking(transport.stdout.fileno(), False)
                selector.register(transport.stdout, selectors.EVENT_READ)
                continue
            for key, _ in selector.select(.2):
                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    continue
                buffer.extend(chunk)
                if len(buffer) > 8*1024*1024:
                    raise RuntimeError('The native browser transport exceeded its message limit.')
                while b'\n' in buffer:
                    line, _, remaining = buffer.partition(b'\n')
                    buffer = bytearray(remaining)
                    message = json.loads(line)
                    kind = message.get('event')
                    if kind == 'stats' and on_diagnostics:
                        on_diagnostics(dict(native_brave=True, **{k:message[k] for k in
                            ('responses','body_checks','body_failures','clear_segments','dropped')
                            if type(message.get(k)) is int}, waiting_for_user=not announced))
                    if kind != 'segment':
                        continue
                    encoded = message.get('bytes', '')
                    if not isinstance(encoded, str) or len(encoded)>6*1024*1024:
                        continue
                    data = base64.b64decode(encoded, validate=True)
                    timing = ts_timing(data)
                    if timing is None:
                        continue
                    group = message.get('group')
                    if candidate is None:
                        candidate = group
                        relay = BrowserRelay()
                    if group != candidate:
                        if monotonic()-last_segment < 10:
                            continue
                        relay.close()
                        relay = BrowserRelay()
                        candidate, sequence, last_pts, cc, announced = group, 0, None, 0, False
                    pts, duration = timing
                    if last_pts is not None and pts <= last_pts:
                        # Reload/session renewal or reordered/duplicate data.
                        if last_pts-pts < 30:
                            continue
                        cc += 1
                    if last_pts is not None and pts-last_pts > 2*duration+2:
                        cc += 1
                    last_pts = pts
                    last_segment = monotonic()
                    accepted = relay.push(candidate, dict(sequence=sequence, cc=cc, duration=duration, bytes=encoded))
                    sequence += 1
                    if accepted and relay.ready and not announced:
                        announced = True
                        if on_ready:
                            on_ready(Source(relay.url, relay=relay))
                        status('Brave video connected — keep the source browser open')
            if not announced and not waiting and monotonic()-started > timeout:
                waiting = True
                status('Brave is open, but no supported clear TS video was found. Choose another server, or Stop and reload.')
                if on_diagnostics:
                    on_diagnostics(dict(native_brave=True, waiting_for_user=True))
    finally:
        selector.close()
        stop_process(transport)
        if transport and transport.stdout:
            transport.stdout.close()
        stop_process(browser)
        if relay:
            relay.close()
        lock.close()
