"""StreamEast's observed session routes, separate from advertising navigation."""
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit
import re

AUTH_ORIGIN = 'https://auth.streamea.st'
AUTH_PATHS = ('/SSoHandoff.php', '/sso-frame.php', '/login', '/login/')
RETURN_KEYS = frozenset(('return_to', 'return', 'return_url', 'redirect', 'redirect_url',
                         'redirect_uri', 'next', 'continue', 'url', 'target', 'destination'))


def origin(url):
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname:
            return None
        return parsed.scheme, parsed.hostname.lower(), parsed.port or (443 if parsed.scheme == 'https' else 80)
    except ValueError:
        return None


class StreamEastSession:
    MAX_HOPS = 12
    MAX_RESUMES = 2

    def __init__(self, source_url, event_path):
        self.source_url = source_url
        self.source_origin = origin(source_url)
        self.source_root = urljoin(source_url, '/')
        self.event_path = event_path
        self.auth_origin = origin(AUTH_ORIGIN)
        self.active = False
        self.hops = 0
        self.resumes = 0
        self.callback_seen = False
        self.pending_resume = False
        self.resuming = False

    def source_matches(self, url):
        target = origin(url)
        return target == self.source_origin or (self.source_origin[0] == 'http' and
            self.source_origin[2] == 80 and target == ('https', self.source_origin[1], 443))

    def is_game(self, url):
        if not self.source_matches(url):
            return False
        path = unquote(urlsplit(url).path).rstrip('/')
        return path == self.event_path or bool(re.fullmatch(re.escape(self.event_path) + r'/[1-9][0-9]{0,2}', path))

    def is_home(self, url):
        return self.source_matches(url) and urlsplit(url).path in ('', '/')

    def endpoint(self, url):
        target = origin(url)
        if not target:
            return None
        path = urlsplit(url).path
        if target == self.auth_origin and path in AUTH_PATHS:
            return 'auth'
        if self.source_matches(url) and path == '/connect.php':
            return 'callback'
        return None

    def valid_returns(self, url, depth=0):
        if depth > 4:
            return False
        try:
            parsed = urlsplit(url)
            if parsed.username or parsed.password:
                return False
            for key, value in parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=64):
                if key.lower() == 'domain' and value.lower().rstrip('.') not in (self.source_origin[1], 'streameast.ga'):
                    return False
                if key.lower() not in RETURN_KEYS or not value.startswith(('/', 'https://', 'http://')):
                    continue  # Opaque session tokens are not decoded, modified or logged.
                target = urljoin(self.source_root, value)
                if self.is_game(target) or self.is_home(target):
                    if urlsplit(target).username or urlsplit(target).password or not self.valid_returns(target, depth + 1):
                        return False
                elif self.endpoint(target):
                    if not self.valid_returns(target, depth + 1):
                        return False
                else:
                    return False
            return True
        except ValueError:
            return False

    def reason(self, url):
        kind = self.endpoint(url)
        if kind:
            if self.hops >= self.MAX_HOPS:
                return 'session-loop'
            if not self.valid_returns(url):
                return 'session-return'
            if kind == 'callback':
                fields = dict(parse_qsl(urlsplit(url).query, keep_blank_values=True, max_num_fields=64))
                if not fields.get('sso_token') and not any(key.lower() in RETURN_KEYS and value for key, value in fields.items()):
                    return 'session-return'
            return None
        if self.active and self.is_home(url):
            return 'session-loop' if self.resumes >= self.MAX_RESUMES or self.hops >= self.MAX_HOPS else None
        return 'not-session'

    def observe(self, url):
        kind = self.endpoint(url)
        if (kind or (self.active and self.is_home(url))) and self.reason(url) is None:
            self.hops += 1
            self.active = True
            self.resuming = False
            self.callback_seen |= kind == 'callback'
            return True
        return False

    def resume_target(self, url):
        if self.active and self.is_home(url) and self.resumes < self.MAX_RESUMES:
            self.resumes += 1
            self.resuming = True
            return self.source_url
        return url

    def reset_attempt(self):
        self.hops = self.resumes = 0
        self.active = False
        self.callback_seen = self.pending_resume = False
        self.resuming = False

    def script_options(self):
        # No source query, cookies or session tokens are exposed to page scripts.
        return dict(auth_origin=AUTH_ORIGIN, auth_paths=AUTH_PATHS, callback_path='/connect.php')
