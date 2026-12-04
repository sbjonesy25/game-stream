import json
from pathlib import Path
from threading import Event

import pytest
from playwright.sync_api import sync_playwright

from game_stream.browser_guard import BrowserGuard, normalize_hosts
from game_stream.config import ConfigStore, DEFAULTS, write_json
from game_stream.debug_capture import read_heartbeat
from game_stream.resolver import resolve


@pytest.fixture
def browser():
    import shutil
    with sync_playwright() as p:
        value = p.chromium.launch(executable_path=shutil.which('chromium') or shutil.which('chromium-browser'),
                                  headless=True, ignore_default_args=['--disable-popup-blocking'])
        try:
            yield value
        finally:
            value.close()


def test_host_matching_and_domain_validation():
    guard = BrowserGuard(blocked_hosts=['*.Ads.Example.COM.'])
    assert guard.blocked('https://video.ads.example.com/banner.js')
    assert guard.blocked('https://sub.doubleclick.net/ad')
    assert not guard.blocked('https://doubleclick.net.example.org/media.m3u8')
    assert not guard.blocked('https://media.example.com/live.m3u8')
    assert guard.blocked('https://www.twitch.tv/embed/channel/chat', 'document')
    assert not guard.blocked('https://player.twitch.tv/?channel=test', 'document')
    assert normalize_hosts(['*.Ads.Example.COM.', 'ads.example.com']) == ['ads.example.com']
    for invalid in (['https://ads.example.com'], ['example.com/path'], ['com'], ['a..com'], [False], 'ads.example.com'):
        with pytest.raises(ValueError):
            normalize_hosts(invalid)


@pytest.mark.parametrize('enabled', [True, False])
def test_known_ad_requests_and_overlay_filter_can_be_disabled(browser, enabled):
    context = browser.new_context()
    hits = []
    html = '''<html><body><div class="ad-overlay" style="width:100px;height:100px">Ad</div>
              <div id="player">Player</div><script src="http://ads.fixture.test/ad.js"></script></body></html>'''
    def serve(route):
        if route.request.url.endswith('/ad.js'):
            hits.append('ad')
            route.fulfill(status=200, content_type='application/javascript', body='window.adRan=true')
        else:
            route.fulfill(status=200, content_type='text/html', body=html)
    context.route('**/*', serve)
    guard = BrowserGuard(enabled, ['ads.fixture.test'])
    guard.install(context)
    page = context.new_page()
    guard.watch(page)
    page.goto('http://source.fixture.test/watch')
    assert page.locator('#player').is_visible()
    assert page.locator('.ad-overlay').is_visible() is not enabled
    assert hits == ([] if enabled else ['ad'])
    assert guard.counts['blocked_requests'] == int(enabled)
    context.close()


def test_popups_dialogs_and_cross_site_redirects_leave_source_open(browser):
    context = browser.new_context()
    html = '''<html><body><h1 id="source">Source</h1>
       <video width="640" height="360"></video>
       <a id="random-click-catcher" href="http://other.fixture.test/ad" target="_blank"
          style="position:fixed;inset:0;z-index:9999;opacity:0"></a>
       <a id="newtab" href="http://other.fixture.test/ad" target="_blank">Ad</a>
       <button id="play" onclick="window.open('http://other.fixture.test/pop');window.clicked=true">Play</button>
       <script>window.pulses=0;setInterval(()=>pulses++,50);</script></body></html>'''
    context.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html', body=html))
    guard = BrowserGuard()
    guard.install(context)
    page = context.new_page()
    guard.watch(page)
    page.goto('http://source.fixture.test/watch')
    page.wait_for_timeout(150)
    assert page.locator('#random-click-catcher').evaluate("node=>getComputedStyle(node).pointerEvents") == 'none'
    page.click('#play')
    page.click('#newtab')
    page.evaluate("setTimeout(()=>{location.href='http://other.fixture.test/hijack'},10)")
    page.wait_for_timeout(200)
    assert page.url == 'http://source.fixture.test/watch'
    assert page.locator('#source').is_visible() and page.evaluate('clicked && pulses > 0')
    assert len(context.pages) == 1
    assert page.evaluate('__game_stream_guard.windows') >= 2
    assert page.evaluate('__game_stream_guard.navigations') >= 1
    page.evaluate("alert('test dialog')")
    assert guard.counts['dismissed_dialogs'] == 1
    context.close()


def test_initial_redirects_and_media_cdn_requests_remain_allowed(browser):
    context = browser.new_context()
    hits = []
    def serve(route):
        url = route.request.url
        if url == 'http://source.fixture.test/start':
            route.fulfill(status=302, headers={'Location': 'http://landing.fixture.test/watch'})
        elif url == 'http://cdn.fixture.test/media':
            hits.append(route.request.headers.get('range'))
            route.fulfill(status=206, headers={'Access-Control-Allow-Origin': '*', 'Content-Range': 'bytes 0-2/3'}, body='abc')
        else:
            route.fulfill(status=200, content_type='text/html', body='<h1>Player</h1>')
    context.route('**/*', serve)
    guard = BrowserGuard()
    guard.install(context)
    page = context.new_page(); guard.watch(page)
    page.goto('http://source.fixture.test/start')
    assert page.url == 'http://landing.fixture.test/watch'
    assert page.evaluate("async()=>await(await fetch('http://cdn.fixture.test/media',{headers:{Range:'bytes=0-2'}})).text()") == 'abc'
    assert hits == ['bytes=0-2']
    assert guard.counts['blocked_requests'] == 0
    context.close()


@pytest.mark.parametrize('namespace', ['Hls', 'Clappr'])
def test_inline_autoplay_burst_is_captured_before_polling(monkeypatch, namespace):
    # All fragments arrive synchronously in the initial inline script, with no Play click.
    from playwright.sync_api import Browser
    original = Browser.new_context
    html = '''<video width="640" height="360"></video><script>
      const v=document.querySelector('video');
      Object.defineProperties(v,{paused:{get:()=>false},readyState:{get:()=>4}});
      const Library=class {constructor(){this.media=v;this.config={}} trigger(){}};
      EXPOSE
      const hls=new Library();for(let sn=0;sn<5;sn++){let bytes=new Uint8Array(940);
        for(let i=0;i<5;i++)bytes[i*188]=0x47;
        hls.trigger('hlsFragLoaded',{frag:{type:'main',sn,cc:0,duration:1},payload:bytes});}
      </script>'''.replace('EXPOSE', 'window.Hls=Library;' if namespace == 'Hls' else 'window.Clappr={HLS:{HLSJS:Library}};')
    def new_context(self, *args, **kwargs):
        context = original(self, *args, **kwargs)
        context.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html', body=html))
        return context
    monkeypatch.setattr(Browser, 'new_context', new_context)
    stop = Event(); sources = []; diagnostics = []
    def ready(source):
        sources.append(source)
        stop.set()
    resolve('http://fixture.test/watch', on_ready=ready, cancel=stop, on_diagnostics=diagnostics.append, timeout=3)
    assert len(sources) == 1
    assert sources[0].relay.next_sequence >= 3
    assert diagnostics[-1]['phase'] == 'browser'


def test_browser_preferences_and_private_resolver_counters(tmp_path):
    from PySide6.QtWidgets import QApplication
    from game_stream.preferences import PreferencesDialog
    app = QApplication.instance() or QApplication([])
    store = ConfigStore(tmp_path / 'config.json')
    dialog = PreferencesDialog(store, DEFAULTS, None)
    dialog.protection.setChecked(False)
    dialog.blocked_hosts.setPlainText('*.Ads.Example.COM.\ntracking.example.org')
    assert dialog.save()
    assert store.load()['browser_protection'] is False
    assert store.load()['browser_blocked_hosts'] == ['ads.example.com', 'tracking.example.org']
    from game_stream.resources import diagnostic_metadata
    metadata = diagnostic_metadata(store.path)
    assert metadata['settings']['browser_blocked_host_count'] == 2
    assert 'browser_blocked_hosts' not in metadata['settings']
    assert 'ads.example.com' not in json.dumps(metadata)
    path = tmp_path / 'heartbeat.json'
    write_json(path, {'panes': [dict(number=1, resolver=dict(blocked_popups=2, blocked_requests=False,
        phase='waiting', protection=True, video_seen=True, url='CANARY', token='CANARY'))]})
    value = read_heartbeat(path)
    assert value['panes'][0]['resolver'] == dict(blocked_popups=2, phase='waiting', protection=True, video_seen=True)
    assert 'CANARY' not in json.dumps(value)
    write_json(path, {'panes': [dict(number=1, resolver=dict(phase='blocked', navigation_scope='game',
        blocked_game_navigations=3, blocked_server_redirects=1, location='CANARY', source='CANARY'))]})
    assert read_heartbeat(path)['panes'][0]['resolver'] == dict(phase='blocked', navigation_scope='game',
        blocked_game_navigations=3, blocked_server_redirects=1)
    write_json(path, {'panes': [dict(number=1,resolver=dict(waiting_for_user=True,startup_issue='redirect',
        navigation_block_reason='other-page',last_blocked_url='CANARY',raw_error='CANARY'))]})
    assert read_heartbeat(path)['panes'][0]['resolver'] == dict(waiting_for_user=True,startup_issue='redirect',
        navigation_block_reason='other-page')
    write_json(path, {'panes': [dict(number=1,resolver=dict(phase='session',session_active=True,
        allowed_session_hops=3,session_resumes=1,startup_issue='session',navigation_block_reason='session-loop',
        sso_token='CANARY',return_to='CANARY'))]})
    assert read_heartbeat(path)['panes'][0]['resolver'] == dict(phase='session',session_active=True,
        allowed_session_hops=3,session_resumes=1,startup_issue='session',navigation_block_reason='session-loop')
