"""Source-session policy: keep one page, block known ad hosts and page hijacks."""
from pathlib import Path
import re
from urllib.parse import urlsplit


# Local rules only: no downloaded extension, filter subscription or browsing log.
AD_HOSTS = frozenset(('doubleclick.net', 'googlesyndication.com', 'googleadservices.com',
    'googletagservices.com', 'amazon-adsystem.com', 'popads.net', 'popcash.net',
    'propellerads.com', 'onclicka.com', 'onclickalgo.com', 'onclickperformance.com',
    'exoclick.com', 'adsterra.com', 'juicyads.com', 'trafficjunky.net',
    'reliedhounder.com', 'rapidadexchange.com', 'histats.com', 'dtscout.com',
    'liadm.com', 'lijit.com', 'adnxs.com', 'adsrvr.org', 'criteo.com'))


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


def origin(url):
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname:
            return None
        return parsed.scheme, parsed.hostname.lower(), parsed.port or (443 if parsed.scheme == 'https' else 80)
    except ValueError:
        return None


class BrowserGuard:
    def __init__(self, enabled=True, blocked_hosts=()):
        self.enabled = enabled
        self.hosts = AD_HOSTS | set(normalize_hosts(list(blocked_hosts)))
        self.page = None
        self.locked_origin = None
        self.counts = dict(blocked_requests=0, blocked_popups=0, blocked_navigations=0, dismissed_dialogs=0)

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
        if self.enabled:
            context.add_init_script(Path(__file__).with_name('browser_guard.js').read_text())
            context.route('**/*', self.route)
        context.on('page', self.extra_page)

    def watch(self, page):
        self.page = page
        page.on('dialog', self.dialog)
        page.on('download', lambda download: download.cancel())
        page.on('response', self.main_response)
        page.on('domcontentloaded', lambda: self.lock(page.url))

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
        dialog.dismiss()

    def lock(self, url):
        if self.locked_origin is None:
            self.locked_origin = origin(url)

    def main_response(self, response):
        try:
            if (self.enabled and 200 <= response.status < 300 and self.page and
                    response.request.is_navigation_request() and response.request.frame == self.page.main_frame and
                    'html' in response.headers.get('content-type', '').lower()):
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
            hijack = (self.locked_origin is not None and self.page is not None and request.is_navigation_request()
                      and request.frame == self.page.main_frame and origin(request.url) != self.locked_origin)
        except Exception:
            hijack = False
        if hijack:
            self.counts['blocked_navigations'] += 1
            route.abort('blockedbyclient')
        else:
            route.fallback()
