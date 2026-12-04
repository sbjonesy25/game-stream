"""Offline adversarial pages: exact reported routes, never live provider media."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread

import pytest
from playwright.sync_api import Browser

from game_stream.browser_guard import BrowserGuard, game_path
from game_stream.resolver import resolve
from test_browser_protection import browser


GAMES = (
    'https://v2.streameast.ga/nfl/kansas-city-chiefs-vs-los-angeles-rams/',
    'https://v2.streameast.ga/nfl/kansas-city-chiefs-vs-los-angeles-rams/3',
    'https://v2.streameast.ga/nba/cleveland-cavaliers-vs-chicago-bulls-3/',
)


@pytest.fixture
def http_pages():
    responses = {}; hits = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            hits.append(self.path)
            status, headers, body = responses.get(self.path, (404, {}, b''))
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers(); self.wfile.write(body)
    server = ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread = Thread(target=server.serve_forever,daemon=True); thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}', responses, hits
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=2)


def test_event_scope_keeps_numeric_slug_suffix_and_allows_only_same_game():
    for url in GAMES:
        guard = BrowserGuard(source_url=url)
        base = game_path(url)
        assert guard.navigation_reason('https://v2.streameast.ga' + base) is None
        assert guard.navigation_reason('https://v2.streameast.ga' + base + '/3?quality=hd') is None
        assert guard.navigation_reason('https://v2.streameast.ga/') == 'home'
        assert guard.navigation_reason('https://v2.streameast.ga/nfl/another-game/') == 'other-page'
        assert guard.navigation_reason('https://v2.streameast.ga' + base + '-other') == 'other-page'
        assert guard.navigation_reason('https://ads.fixture.test/') == 'external'
    assert game_path(GAMES[2]).endswith('bulls-3')
    assert game_path('https://v2.streameast.ga/nfl-streams/') is None
    assert game_path('https://v2.streameast.ga/') is None
    assert game_path('https://unrelated.test/nfl/game/') is None
    upgrade = BrowserGuard(source_url=GAMES[0].replace('https:','http:'))
    assert upgrade.navigation_reason(GAMES[0]) is None
    upgrade.lock(GAMES[0])
    assert upgrade.navigation_reason(GAMES[0].replace('https:','http:')) == 'external'


@pytest.mark.parametrize('url', GAMES)
def test_home_redirects_history_forms_and_popunder_api_leave_player_open(browser, url):
    context = browser.new_context(service_workers='block')
    html = '''<html><body><h1 id="source">Game player</h1><video width="640" height="360"></video>
      <button id="play" onclick="window.didPlay=true">Play</button>
      <a id="home" href="/">Home</a><form action="/"><button id="submit">Leave</button></form>
      <script>window.adRan=false;window.aclib={runPop(){window.adRan=true}};
      aclib.runPop({});setTimeout(()=>location.replace('/'),10);</script></body></html>'''
    hits = []
    def serve(route):
        hits.append(route.request.url)
        route.fulfill(status=200, content_type='text/html', body=html)
    context.route('**/*', serve)
    guard = BrowserGuard(source_url=url); guard.install(context)
    page = context.new_page(); guard.watch(page)
    page.goto(url)
    page.wait_for_timeout(150)
    page.click('#home'); page.click('#submit')
    page.evaluate("history.pushState({},'', '/');history.replaceState({},'', '/buy-premium/');window.close();window.print()")
    page.evaluate("document.head.insertAdjacentHTML('beforeend','<meta http-equiv=refresh content=\"0;url=/\">')")
    page.wait_for_timeout(250)
    assert page.url == url and page.locator('#source').is_visible()
    page.click('#play')
    assert page.evaluate('didPlay && !adRan')
    assert not any(value == 'https://v2.streameast.ga/' for value in hits)
    assert page.evaluate('__game_stream_guard.navigations') >= 5
    assert len(context.pages) == 1
    context.close()


def test_game_server_links_and_nested_player_navigation_remain_allowed(browser):
    context = browser.new_context()
    html = '''<h1 id="source">Game</h1><a id="server" href="SERVER">Server 3</a>
      <iframe name="player" src="https://embed.fixture.test/start"></iframe>
      <a id="frame-server" href="https://cdn.fixture.test/player" target="player">Player source</a>'''
    base = 'https://v2.streameast.ga' + game_path(GAMES[0])
    def serve(route):
        url = route.request.url
        body = html.replace('SERVER', base + '/3') if 'streameast.ga' in url else '<h2>Embedded player</h2>'
        route.fulfill(status=200, content_type='text/html', body=body)
    context.route('**/*', serve)
    guard = BrowserGuard(source_url=GAMES[0]); guard.install(context)
    page = context.new_page(); guard.watch(page)
    page.goto(GAMES[0])
    page.click('#frame-server')
    page.wait_for_timeout(100)
    assert any(frame.url == 'https://cdn.fixture.test/player' for frame in page.frames)
    frame = next(frame for frame in page.frames if frame is not page.main_frame)
    frame.evaluate("location.href='https://other-cdn.fixture.test/player'")
    page.wait_for_timeout(100)
    assert any(frame.url == 'https://other-cdn.fixture.test/player' for frame in page.frames)
    page.click('#server')
    assert page.url == base + '/3'
    assert page.locator('#source').is_visible()
    context.close()


@pytest.mark.parametrize('code', [301, 302, 303, 307, 308])
def test_initial_http_redirect_home_is_reported_without_following_it(monkeypatch, code):
    original = Browser.new_context
    hits = []
    def new_context(self, *args, **kwargs):
        context = original(self, *args, **kwargs)
        def serve(route):
            hits.append(route.request.url)
            route.fulfill(status=code, headers={'Location': '/'})
        context.route('**/*', serve)
        return context
    monkeypatch.setattr(Browser, 'new_context', new_context)
    reports = []
    with pytest.raises(RuntimeError, match='home page before providing a player'):
        resolve(GAMES[0], on_ready=lambda source: pytest.fail('No media was supplied'),
                on_diagnostics=reports.append, timeout=2)
    assert hits == [GAMES[0]]
    assert reports[-1]['phase'] == 'blocked'
    assert reports[-1]['blocked_server_redirects'] == 1


def test_http_redirect_after_server_selection_preserves_existing_document(browser):
    context = browser.new_context()
    base = 'https://v2.streameast.ga' + game_path(GAMES[0])
    hits = []
    def serve(route):
        hits.append(route.request.url)
        if route.request.url == base + '/3':
            route.fulfill(status=302, headers={'Location': '/'})
        else:
            route.fulfill(status=200, content_type='text/html', body=
                '<h1 id="source">Player</h1><a id="next" href="' + base + '/3">Server</a>')
    context.route('**/*', serve)
    guard = BrowserGuard(source_url=GAMES[0]); guard.install(context)
    page = context.new_page(); guard.watch(page)
    page.goto(GAMES[0]); page.click('#next', no_wait_after=True)
    page.wait_for_timeout(200)
    assert page.locator('#source').is_visible() and page.url == GAMES[0]
    assert 'https://v2.streameast.ga/' not in hits
    assert guard.counts['blocked_server_redirects'] == 1
    context.close()


def test_http_refresh_header_is_removed_without_losing_player_body(browser):
    context = browser.new_context()
    context.route('**/*', lambda route: route.fulfill(status=200, headers={
        'Content-Type':'text/html', 'Refresh':'0; url=/'}, body='<h1 id="source">Player</h1>'))
    guard = BrowserGuard(source_url=GAMES[0]); guard.install(context)
    page = context.new_page(); guard.watch(page)
    page.goto(GAMES[0]); page.wait_for_timeout(200)
    assert page.url == GAMES[0] and page.locator('#source').is_visible()
    assert guard.counts['blocked_server_redirects'] == 1
    context.close()


def test_initial_same_game_server_redirect_remains_allowed(browser, http_pages):
    base, responses, hits = http_pages
    path = game_path(GAMES[0])
    source = base + path + '/'
    target = base + path + '/3'
    responses[path + '/'] = (302, {'Location':target}, b'')
    responses[path + '/3'] = (200, {'Content-Type':'text/html'}, b'<h1 id="source">Player</h1>')
    context = browser.new_context()
    guard = BrowserGuard(source_url=source)
    # Recognition of the real provider URLs is checked above. Exercise the
    # resulting game policy against real HTTP here: mock routes do not re-run
    # for every allowed redirect hop, and must never escape to the real provider.
    guard.game_path = path
    guard.install(context)
    page = context.new_page(); guard.watch(page)
    page.goto(source)
    assert page.url == target and page.locator('#source').is_visible()
    assert guard.counts['blocked_server_redirects'] == 0
    assert path + '/3' in hits
    context.close()


def test_disabling_protection_permits_game_home_redirect_for_manual_sign_in(browser):
    context = browser.new_context()
    context.route('**/*',lambda route:route.fulfill(status=200,content_type='text/html',
        body="<h1 id='source'>Site</h1><script>if(location.pathname!='/')location.replace('/')</script>"))
    guard = BrowserGuard(enabled=False,source_url=GAMES[0]); guard.install(context)
    page = context.new_page(); guard.watch(page)
    page.goto(GAMES[0],wait_until='commit'); page.wait_for_url('https://v2.streameast.ga/')
    assert page.locator('#source').is_visible() and guard.counts['blocked_navigations'] == 0
    context.close()


def test_native_http_chain_cannot_escape_origin_after_initial_document(browser, http_pages):
    # Real loopback HTTP responses check CDP and Playwright interception together.
    base, responses, hits = http_pages
    responses['/bounce'] = (302, {'Location':base.replace('127.0.0.1','localhost') + '/home'}, b'')
    responses['/watch'] = (200, {'Content-Type':'text/html'},
                          b'<h1 id="source">Player</h1><a id="next" href="/bounce">Source</a>')
    context = browser.new_context()
    try:
        guard = BrowserGuard(); guard.install(context)
        page = context.new_page(); guard.watch(page)
        page.goto(base + '/watch')
        page.click('#next', no_wait_after=True); page.wait_for_timeout(200)
        assert page.locator('#source').is_visible()
        assert '/home' not in hits and '/bounce' in hits
        assert guard.counts['blocked_server_redirects'] == 1
    finally:
        context.close()


@pytest.mark.parametrize('url', GAMES)
def test_autoplay_handoff_continues_under_repeated_home_redirects(monkeypatch, url):
    original = Browser.new_context
    html = '''<video width="640" height="360"></video><script>
      const v=document.querySelector('video');
      Object.defineProperties(v,{paused:{get:()=>false},readyState:{get:()=>4}});
      window.Hls=class{constructor(){this.media=v;this.config={}}trigger(){}};
      const hls=new Hls();let sn=0;
      setInterval(()=>{location.replace('/');window.open('https://ads.fixture.test/');
        let bytes=new Uint8Array(940);for(let i=0;i<5;i++)bytes[i*188]=0x47;
        hls.trigger('hlsFragLoaded',{frag:{type:'main',sn:sn++,cc:0,duration:1},payload:bytes});},30);
      </script>'''
    def new_context(self,*args,**kwargs):
        context = original(self,*args,**kwargs)
        context.route('**/*',lambda route:route.fulfill(status=200,content_type='text/html',body=html))
        return context
    monkeypatch.setattr(Browser,'new_context',new_context)
    stop = Event(); sources=[]; reports=[]
    def observe(report):
        reports.append(report)
        if report['phase'] == 'browser' and report['ts_segments'] >= 8:
            stop.set()
    resolve(url,on_ready=sources.append,on_diagnostics=observe,cancel=stop,timeout=3)
    assert len(sources) == 1 and sources[0].relay.next_sequence >= 8
    assert reports[-1]['phase'] == 'browser'
    assert reports[-1]['blocked_navigations'] > 0 and reports[-1]['blocked_popups'] > 0
