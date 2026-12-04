"""Visible resolver behavior, exercised with real Chromium in headless CI."""
from threading import Event, Timer

import pytest
from playwright.sync_api import Browser, BrowserType, Page, Error as BrowserError

from game_stream.resolver import resolve


GAME = 'https://v2.streameast.ga/nfl/kansas-city-chiefs-vs-los-angeles-rams/3'
PLAYER = '''<video width="640" height="360"></video><button id="play">Play</button><script>
 const v=document.querySelector('video');let running=false;
 Object.defineProperties(v,{paused:{get:()=>!running},readyState:{get:()=>running?4:0}});
 window.Hls=class{constructor(){this.media=v;this.config={}}trigger(){}};
 const hls=new Hls();let sn=0;
 document.querySelector('#play').onclick=()=>{running=true;
   setInterval(()=>{const bytes=new Uint8Array(940);for(let i=0;i<5;i++)bytes[i*188]=0x47;
     hls.trigger('hlsFragLoaded',{frag:{type:'main',sn:sn++,cc:0,duration:1},payload:bytes});},30);};
 </script>'''


@pytest.fixture
def interactive_browser(monkeypatch):
    original = BrowserType.launch
    browsers = []
    def launch(self,*args,**kwargs):
        # Keep resolve(visible=True)'s interactive policy but avoid depending on
        # a desktop display. Page lifetime, navigation and bindings are real.
        assert kwargs['headless'] is False
        kwargs['headless'] = True
        browser = original(self,*args,**kwargs)
        browsers.append(browser)
        return browser
    monkeypatch.setattr(BrowserType,'launch',launch)
    return browsers


@pytest.fixture
def stop():
    event=Event(); timer=Timer(12,event.set); timer.daemon=True; timer.start()
    try:
        yield event
    finally:
        timer.cancel()


def user_click(page, selector):
    # Native mouse input works independently of Playwright's pending-navigation
    # auto-wait after a cancelled HTTP 204. This is how a user clicks recovery UI.
    page.wait_for_function('selector=>!!document.querySelector(selector)',arg=selector,timeout=3000)
    point=page.evaluate('''selector=>{const r=document.querySelector(selector).getBoundingClientRect();
                           return {x:r.x+r.width/2,y:r.y+r.height/2}}''',selector)
    page.mouse.click(point['x'],point['y'])


def test_initial_redirect_keeps_browser_open_and_manual_retry_can_play(monkeypatch, interactive_browser, stop):
    original = Browser.new_context
    hits = []; reports = []; sources = []; retried = False
    def new_context(self,*args,**kwargs):
        context=original(self,*args,**kwargs)
        context.set_default_timeout(2000)
        def serve(route):
            hits.append(route.request.url)
            if len(hits) == 1:
                route.fulfill(status=302,headers={'Location':'/',
                    'Set-Cookie':'source_session=ready; Path=/; Secure; HttpOnly; SameSite=Lax'})
            else:
                assert 'source_session=ready' in route.request.all_headers().get('cookie','')
                route.fulfill(status=200,content_type='text/html',body=PLAYER)
        context.route('**/*',serve)
        return context
    monkeypatch.setattr(Browser,'new_context',new_context)
    def status(message):
        nonlocal retried
        if 'browser remains open' in message.lower() and not retried:
            retried=True
            browser=interactive_browser[0]
            assert browser.is_connected()
            page=browser.contexts[0].pages[0]
            assert page.locator('#game-stream-recovery').is_visible()
            user_click(page,'#source-retry')
        elif message.startswith('Open the source player') and retried:
            page=interactive_browser[0].contexts[0].pages[0]
            user_click(page,'#play')
    def ready(source):
        sources.append(source);stop.set()
    resolve(GAME,visible=True,on_ready=ready,on_status=status,on_diagnostics=reports.append,cancel=stop,timeout=3)
    assert retried and len(sources) == 1 and sources[0].relay.next_sequence >= 3
    assert hits == [GAME,GAME]
    assert not interactive_browser[0].is_connected()


@pytest.mark.parametrize('issue',['network','certificate'])
def test_startup_failure_stays_open_and_retry_preserves_certificate_checks(monkeypatch,interactive_browser,stop,issue):
    original=Browser.new_context; options=[]; sources=[]; reports=[]; retries=0; requests=[]
    def new_context(self,*args,**kwargs):
        options.append(kwargs)
        context=original(self,*args,**kwargs);context.set_default_timeout(2000)
        def serve(route):
            requests.append(route.request.url)
            if issue == 'network' and len(requests) == 1:
                route.abort('connectionfailed')
            elif issue == 'network' and len(requests) == 2:
                route.fulfill(status=302,headers={'Location':'/?token=CANARY'})
            else:
                route.fulfill(status=200,content_type='text/html',body=PLAYER)
        context.route('**/*',serve)
        return context
    monkeypatch.setattr(Browser,'new_context',new_context)
    if issue == 'certificate':
        goto=Page.goto; injected=False
        def fail_certificate_once(self,*args,**kwargs):
            nonlocal injected
            if not injected:
                injected=True
                raise BrowserError('net::ERR_CERT_AUTHORITY_INVALID at https://private.test/?token=CANARY')
            return goto(self,*args,**kwargs)
        monkeypatch.setattr(Page,'goto',fail_certificate_once)
    def status(message):
        nonlocal retries
        page=interactive_browser[0].contexts[0].pages[0]
        if 'browser remains open' in message.lower() and retries < (2 if issue == 'network' else 1):
            retries+=1
            assert interactive_browser[0].is_connected()
            assert 'CANARY' not in page.content()
            user_click(page,'#source-retry')
        elif message.startswith('Open the source player') and retries:
            user_click(page,'#play')
    def ready(source):
        sources.append(source);stop.set()
    resolve(GAME,visible=True,on_ready=ready,on_status=status,on_diagnostics=reports.append,cancel=stop,timeout=3)
    assert retries == (2 if issue == 'network' else 1) and len(sources) == 1
    assert requests and set(requests) == {GAME}
    assert not options[0].get('ignore_https_errors',False)
    assert 'CANARY' not in str(reports)
    assert not interactive_browser[0].is_connected()


def test_manual_play_after_detection_deadline_still_hands_off(monkeypatch,interactive_browser,stop):
    original=Browser.new_context; sources=[]; waited=False
    def new_context(self,*args,**kwargs):
        context=original(self,*args,**kwargs)
        context.route('**/*',lambda route:route.fulfill(status=200,content_type='text/html',body=PLAYER))
        return context
    monkeypatch.setattr(Browser,'new_context',new_context)
    def status(message):
        nonlocal waited
        if message.startswith('No supported video yet'):
            assert interactive_browser[0].is_connected()
            waited=True
            user_click(interactive_browser[0].contexts[0].pages[0],'#play')
    def ready(source):
        sources.append(source);stop.set()
    resolve(GAME,visible=True,on_ready=ready,on_status=status,cancel=stop,timeout=.01)
    assert waited and len(sources) == 1
    assert not interactive_browser[0].is_connected()


def test_allowed_early_navigation_interruption_continues_to_video(monkeypatch,interactive_browser,stop):
    original=Browser.new_context;goto=Page.goto; sources=[]; reports=[]; interrupted=False
    destination=GAME.rsplit('/',1)[0]+'/1'
    def new_context(self,*args,**kwargs):
        context=original(self,*args,**kwargs)
        def serve(route):
            html=("<script>setTimeout(()=>location.replace('"+destination+"'),40)</script>" if route.request.url == GAME else
                  PLAYER+"<script>document.querySelector('#play').click()</script>")
            route.fulfill(status=200,content_type='text/html',body=html)
        context.route('**/*',serve)
        return context
    monkeypatch.setattr(Browser,'new_context',new_context)
    def interrupted_goto(self,*args,**kwargs):
        nonlocal interrupted
        kwargs['wait_until']='commit'
        result=goto(self,*args,**kwargs)
        if not interrupted:
            interrupted=True
            raise BrowserError('Navigation interrupted by another navigation')
        return result
    monkeypatch.setattr(Page,'goto',interrupted_goto)
    from game_stream import browser_recovery
    monkeypatch.setattr(browser_recovery,'show_recovery',lambda *args:pytest.fail('Do not replace a pending valid page'))
    def ready(source):
        sources.append(source);stop.set()
    resolve(GAME,visible=True,on_ready=ready,on_diagnostics=reports.append,cancel=stop,timeout=3)
    assert interrupted and len(sources) == 1
    assert any(row.get('startup_issue') == 'interrupted' for row in reports)
    assert not interactive_browser[0].is_connected()


def test_stop_during_recovery_closes_browser_without_automatic_retries(monkeypatch,interactive_browser,stop):
    original=Browser.new_context; hits=[]; waiting=False
    def new_context(self,*args,**kwargs):
        context=original(self,*args,**kwargs)
        def serve(route):
            hits.append(route.request.url)
            route.fulfill(status=302,headers={'Location':'/connect.php?token=CANARY#SECRET'})
        context.route('**/*',serve)
        return context
    monkeypatch.setattr(Browser,'new_context',new_context)
    def status(message):
        nonlocal waiting
        if 'browser remains open' in message.lower():
            waiting=True
            page=interactive_browser[0].contexts[0].pages[0]
            assert page.locator('#blocked-destination').inner_text() == 'https://v2.streameast.ga/connect.php'
            assert 'CANARY' not in page.content() and 'SECRET' not in page.content()
            stop.set()
    with pytest.raises(RuntimeError,match='Cancelled'):
        resolve(GAME,visible=True,on_ready=lambda source:pytest.fail('No player supplied'),on_status=status,cancel=stop)
    assert waiting and hits == [GAME]
    assert not interactive_browser[0].is_connected()
