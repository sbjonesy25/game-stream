"""A small local recovery document; no remote content, cookies or error dumps."""
from html import escape
from urllib.parse import urlsplit


WAITING = 'Open the source player and press Play. Waiting for video…'


def navigation_issue(error):
    message = str(error)
    if 'interrupted by another navigation' in message or 'net::ERR_ABORTED' in message:
        return 'interrupted'
    if 'net::ERR_CERT' in message or 'net::ERR_SSL' in message:
        return 'certificate'
    return 'network'


def recovery_text(kind, rendered=True):
    if kind == 'session':
        detail = 'The source session could not complete because of a redirect loop or an unexpected return page.'
    elif kind == 'redirect-home':
        detail = 'The website redirected this game to its home page before supplying a player. That redirect was blocked.'
    elif kind == 'redirect':
        detail = 'The website redirected away before supplying a player. That redirect was blocked.'
    elif kind == 'certificate':
        detail = 'The source page failed certificate validation. Check its address, your clock and network before retrying.'
    else:
        detail = 'The source page could not finish loading. Check your connection and try again.'
    action = ('use Retry source, or load another game/server in Game Stream.' if rendered else
              'press Load in Game Stream to retry, or load another game/server.')
    return detail + ' Browser remains open — ' + action


def show_recovery(page, url, kind, destination=None):
    message = escape(recovery_text(kind))
    target = escape(url, quote=True)
    blocked = ''
    if destination:
        try:
            parsed = urlsplit(destination)
            host = parsed.hostname or ''
            port = f':{parsed.port}' if parsed.port else ''
            display = f'{parsed.scheme}://{host}{port}{parsed.path}'[:512]
            blocked = '<p class="hint">Blocked destination (query hidden): <code id="blocked-destination">' + escape(display) + '</code></p>'
        except ValueError:
            pass
    html = '''<!doctype html><html><head><meta charset="utf-8">
      <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
      <title>Game Stream — source recovery</title><style>
      body{background:#171b24;color:#edf2f8;font:16px system-ui,sans-serif;margin:0;padding:40px}
      main{max-width:680px;margin:8vh auto}h1{font-size:24px}p{line-height:1.6}
      a{display:inline-block;background:#38bdf8;color:#10212b;padding:10px 18px;border-radius:6px;text-decoration:none}
      .hint{color:#bac5d5;font-size:14px}code{overflow-wrap:anywhere}
      </style></head><body><main id="game-stream-recovery"><h1>Game Stream</h1><p>''' + message + '''</p>
      <a id="source-retry" href="''' + target + '''">Retry source</a>''' + blocked + '''
      <p class="hint">If this source needs ordinary sign-in, turn Browser protection off in Game Stream Preferences
      and load the link again. A missing or expired game may need a different link.</p>
      <p class="hint">Stop, replacing the link, or closing Game Stream closes this browser.</p>
      </main></body></html>'''
    return render_local(page, html)


def render_local(page, html):
    from playwright.sync_api import Error as BrowserError
    # Failed loads can still be swapping renderers when goto raises. Use the
    # control channel, not the dying JavaScript context, and tolerate that short
    # transition. These attempts render local HTML; they never retry a URL.
    for attempt in range(5):
        session = None
        try:
            session = page.context.new_cdp_session(page)
            session.send('Page.stopLoading')
            frame = session.send('Page.getFrameTree')['frameTree']['frame']['id']
            session.send('Page.setDocumentContent', {'frameId': frame, 'html': html})
            return True
        except BrowserError:
            browser = page.context.browser
            if page.is_closed() or (browser and not browser.is_connected()):
                raise
        finally:
            if session:
                try:
                    session.detach()
                except BrowserError:
                    pass
        if attempt < 4:
            page.wait_for_timeout(100)
    # Keep Chromium's own error page visible if its renderer cannot be reached.
    return False
