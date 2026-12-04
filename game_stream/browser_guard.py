"""Source-session policy: keep one page, block known ad hosts and page hijacks."""
from pathlib import Path
import json
import re
from urllib.parse import unquote, urljoin, urlsplit
from .streameast import StreamEastSession, origin


# Local rules only: no downloaded extension, filter subscription or browsing log.
AD_HOSTS = frozenset(('doubleclick.net', 'googlesyndication.com', 'googleadservices.com',
    'googletagservices.com', 'amazon-adsystem.com', 'popads.net', 'popcash.net',
    'propellerads.com', 'onclicka.com', 'onclickalgo.com', 'onclickperformance.com',
    'exoclick.com', 'adsterra.com', 'juicyads.com', 'trafficjunky.net',
    'reliedhounder.com', 'rapidadexchange.com', 'histats.com', 'dtscout.com',
    'liadm.com', 'lijit.com', 'adnxs.com', 'adsrvr.org', 'criteo.com',
    'alcpzycmbdmpt.space', 'kbhfgtanefcxr.website', 'savantwaxwing.cyou'))

SPORT_PATHS = frozenset(('nfl', 'nba', 'mlb', 'nhl', 'ncaaf', 'ncaab', 'cfb',
                         'soccer', 'boxing', 'mma', 'ufc', 'wwe', 'f1', 'other-events',
                         'tennis', 'golf', 'cricket', 'rugby', 'wnba'))


def game_path(url):
    """Only recognize the provider's event routes, not its home/login/catalog."""
    parsed = urlsplit(url)
    host = (parsed.hostname or '').lower()
    if host != 'streameast.ga' and not host.endswith('.streameast.ga'):
        return None
    parts = unquote(parsed.path).strip('/').split('/')
    if (len(parts) not in (2, 3) or parts[0] not in SPORT_PATHS or
            not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9-]*', parts[1]) or
            (len(parts) == 3 and not re.fullmatch(r'[1-9][0-9]{0,2}', parts[2]))):
        return None
    return '/' + '/'.join(parts[:2])


def normalize_hosts(value):
    if not isinstance(value, list) or len(value) > 64:
        raise ValueError('Use at most 64 additional blocked domains')
    result = []
    for raw in value:
        if not isinstance(raw, str):
            raise ValueError('Blocked domains must be hostnames')
        host = raw.strip().lower().removeprefix('*.').rstrip('.')
        try:
            host = host.encode('idna').decode('ascii')
        except UnicodeError as exc:
            raise ValueError('Invalid blocked domain') from exc
        if (not host or len(host) > 253 or '.' not in host or
                not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in host.split('.'))):
            raise ValueError('Enter domains such as ads.example.com, without URLs or paths')
        if host not in result:
            result.append(host)
    return result


class BrowserGuard:
    def __init__(self, enabled=True, blocked_hosts=(), source_url=''):
        self.enabled = enabled
        self.hosts = AD_HOSTS | set(normalize_hosts(list(blocked_hosts)))
        self.page = None
        self.context = None
        self.session = None
        self.main_frame_id = None
        self.locked_origin = None
        self.source_origin = origin(source_url)
        self.game_path = game_path(source_url) if source_url else None
        self.site_session = StreamEastSession(source_url, self.game_path) if self.game_path else None
        self.recovery_document = False
        self.media_ready = False
        self.capture_epoch = 0
        self.had_document = False
        self.initial_redirect_blocked = False
        self.redirect_reason = None
        self.last_blocked_url = None  # Memory only; never copied to diagnostics.
        self.counts = dict(blocked_requests=0, blocked_popups=0, blocked_navigations=0,
                           blocked_game_navigations=0, blocked_server_redirects=0, dismissed_dialogs=0,
                           allowed_session_hops=0, session_resumes=0)

    def navigation_reason(self, url):
        target = origin(url)
        if target is None:
            return 'invalid'
        parsed = urlsplit(url)
        if parsed.username or parsed.password:
            return 'invalid'
        if self.site_session:
            reason = self.site_session.reason(url)
            if reason != 'not-session':
                return reason
        if self.game_path:
            # An HTTP source may upgrade to HTTPS, but never silently downgrade.
            if self.locked_origin and self.locked_origin[0] == 'https' and target[0] == 'http':
                return 'external'
            upgrade = (self.source_origin and self.source_origin[0] == 'http' and target ==
                       ('https', self.source_origin[1], 443) and self.source_origin[2] == 80)
            if target != self.source_origin and not upgrade:
                return 'external'
            path = unquote(urlsplit(url).path).rstrip('/')
            if path == self.game_path or re.fullmatch(re.escape(self.game_path) + r'/[1-9][0-9]{0,2}', path):
                return None
            return 'home' if not path else 'other-page'
        if self.locked_origin is not None and target != self.locked_origin:
            return 'external'
        return None

    def blocked_navigation(self, url, server=False):
        reason = self.navigation_reason(url)
        if reason:
            self.counts['blocked_navigations'] += 1
            if self.game_path:
                self.counts['blocked_game_navigations'] += 1
            if server:
                self.counts['blocked_server_redirects'] += 1
                self.initial_redirect_blocked |= not self.had_document
            if reason in ('session-loop', 'session-return') and not self.media_ready:
                self.initial_redirect_blocked = True
            self.redirect_reason = reason
            self.last_blocked_url = url
        return reason

    def blocked(self, url, resource_type=''):
        try:
            parsed = urlsplit(url)
            host = (parsed.hostname or '').lower().rstrip('.')
        except ValueError:
            return False
        if any(host == domain or host.endswith('.' + domain) for domain in self.hosts):
            return True
        # The optional chat frame can load hundreds of scripts; it is not video.
        return (resource_type == 'document' and (host == 'twitch.tv' or host.endswith('.twitch.tv')) and
                parsed.path.startswith('/embed/') and parsed.path.rstrip('/').endswith('/chat'))

    def install(self, context):
        self.context = context
        if self.enabled:
            scope = dict(game_path=self.game_path, source_origin=None)
            if self.game_path:
                scheme, host, port = self.source_origin
                scope['source_origin'] = f'{scheme}://{host}' + (f':{port}' if port != (443 if scheme == 'https' else 80) else '')
            scope['provider'] = bool(self.game_path)
            if self.site_session:
                scope.update(self.site_session.script_options())
                context.expose_binding('__game_stream_session_checked', self.session_checked)
            context.add_init_script('globalThis.__game_stream_navigation_policy = Object.freeze(' +
                json.dumps(scope) + ');\n' + Path(__file__).with_name('browser_guard.js').read_text())
            context.route('**/*', self.route)
        context.on('page', self.extra_page)

    def watch(self, page):
        self.page = page
        page.on('dialog', self.dialog)
        page.on('download', lambda download: download.cancel())
        page.on('response', self.main_response)
        page.on('domcontentloaded', lambda: self.lock(page.url))
        if self.enabled:
            # Playwright routes do not re-run for every HTTP redirect hop. Pause
            # document responses separately, before Chromium follows Location.
            # Media requests/response bodies are never intercepted here.
            self.session = self.context.new_cdp_session(page)
            self.main_frame_id = self.session.send('Page.getFrameTree')['frameTree']['frame']['id']
            self.session.on('Fetch.requestPaused', self.document_response)
            self.session.send('Fetch.enable', {'patterns': [
                {'urlPattern': '*', 'resourceType': 'Document', 'requestStage': 'Response'}]})

    def document_response(self, event):
        command = 'Fetch.continueRequest'
        args = dict(requestId=event['requestId'])
        if event.get('frameId') == self.main_frame_id:
            current_url = event['request']['url']
            status = event.get('responseStatusCode', 0)
            if self.site_session and 200 <= status < 400:
                if self.site_session.observe(current_url):
                    self.counts['allowed_session_hops'] += 1
                    if self.media_ready:
                        self.capture_epoch += 1
                    self.media_ready = False
                elif self.site_session.is_game(current_url) and 200 <= status < 300:
                    self.site_session.active = False
                if (200 <= status < 300 and self.site_session.is_home(current_url) and
                        self.site_session.active and self.site_session.callback_seen):
                    target = self.resume_target(current_url)
                    if target != current_url:
                        # Let the landing request process cookies/tokens first.
                        # A completed connect.php callback can then return to the
                        # selected game without executing the home-page ads.
                        command = 'Fetch.fulfillRequest'
                        args.update(responseCode=303, responseHeaders=[
                            {'name': 'Location', 'value': target}, {'name': 'Cache-Control', 'value': 'no-store'}] + [
                            item for item in event.get('responseHeaders', []) if item['name'].lower() == 'set-cookie'], body='')
            headers = {item['name'].lower(): item['value'] for item in event.get('responseHeaders', [])}
            location = headers.get('location')
            if event.get('responseStatusCode') in (301, 302, 303, 307, 308) and location:
                try:
                    target = urljoin(event['request']['url'], location)
                except ValueError:
                    target = 'about:blank'
                reason = self.blocked_navigation(target, server=True)
                if not reason and self.blocked(target, 'document'):
                    reason = 'blocked-domain'
                    self.counts['blocked_requests'] += 1
                    self.counts['blocked_server_redirects'] += 1
                    self.initial_redirect_blocked |= not self.had_document
                    self.redirect_reason = reason
                    self.last_blocked_url = target
                if reason:
                    # A 204 cancels document replacement, preserving an existing
                    # player. Failing navigation can display Chromium's error page.
                    command = 'Fetch.fulfillRequest'
                    args.update(responseCode=204, responseHeaders=[
                        {'name': 'Cache-Control', 'value': 'no-store'}] + [
                        item for item in event.get('responseHeaders', []) if item['name'].lower() == 'set-cookie'], body='')
            refresh = headers.get('refresh', '')
            target = re.search(r';\s*url\s*=\s*[\'\"]?([^\'\"]+)', refresh, re.I)
            if command == 'Fetch.continueRequest' and target:
                try:
                    target_url = urljoin(event['request']['url'], target[1].strip())
                except ValueError:
                    target_url = 'about:blank'
                if self.blocked_navigation(target_url):
                    self.counts['blocked_server_redirects'] += 1
                    command = 'Fetch.continueResponse'
                    args.update(responseCode=event['responseStatusCode'], responseHeaders=[
                        item for item in event['responseHeaders'] if item['name'].lower() != 'refresh'])
        try:
            self.session.send(command, args)
        except Exception:
            if not self.page.is_closed():
                raise

    def extra_page(self, page):
        # new_page emits before watch(); adopt that first page, never a popup.
        if self.page is None:
            self.page = page
            return
        if page is not self.page:
            self.counts['blocked_popups'] += 1
            try:
                page.close()
            except Exception:
                pass

    def dialog(self, dialog):
        self.counts['dismissed_dialogs'] += 1
        if dialog.type == 'beforeunload':
            dialog.accept()  # Do not let a page trap Stop, reload or server changes.
        else:
            dialog.dismiss()

    def lock(self, url):
        if self.locked_origin is None:
            self.locked_origin = origin(url)

    def main_response(self, response):
        try:
            if (self.enabled and 200 <= response.status < 300 and self.page and
                    response.request.is_navigation_request() and response.request.frame == self.page.main_frame and
                    'html' in response.headers.get('content-type', '').lower()):
                if not self.site_session or self.site_session.is_game(response.url):
                    self.had_document = True
                    self.initial_redirect_blocked = False
                self.lock(response.url)
        except Exception:
            pass

    def route(self, route):
        request = route.request
        if self.blocked(request.url, request.resource_type):
            self.counts['blocked_requests'] += 1
            route.abort('blockedbyclient')
            return
        try:
            main = self.page is not None and request.is_navigation_request() and request.frame == self.page.main_frame
            if main and self.site_session:
                if self.recovery_document and self.site_session.is_game(request.url):
                    self.site_session.reset_attempt()
                    self.recovery_document = False
            hijack = main and self.blocked_navigation(request.url)
        except Exception:
            hijack = False
        if hijack:
            route.fulfill(status=204, headers={'Cache-Control': 'no-store'}, body='')
        else:
            route.fallback()

    def resume_target(self, url):
        if not self.site_session:
            return url
        target = self.site_session.resume_target(url)
        if target != url:
            self.counts['session_resumes'] += 1
        return target

    def can_capture(self, frame):
        if frame is None or frame.is_detached():
            return False
        if not self.enabled or not self.site_session:
            return True
        return bool(frame and self.page and self.site_session.is_game(self.page.url) and
                    not self.site_session.active and origin(frame.url) != self.site_session.auth_origin)

    def media_connected(self):
        self.media_ready = True
        if self.site_session:
            self.site_session.reset_attempt()

    def session_checked(self, binding):
        if (self.site_session and self.site_session.active and not self.site_session.resuming and self.page and
                binding.get('frame') == self.page.main_frame and self.site_session.is_home(self.page.url)):
            self.site_session.pending_resume = True
            return True
        return False

    def consume_session_resume(self):
        if self.site_session and self.site_session.pending_resume:
            self.site_session.pending_resume = False
            if self.page and self.site_session.is_home(self.page.url):
                target = self.resume_target(self.page.url)
                if target != self.page.url:
                    return target
        return None
