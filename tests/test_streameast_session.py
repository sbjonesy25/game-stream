"""Provider session fixtures: ordinary cookies/redirects, never live tokens/media."""
import base64
import gzip
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import subprocess
from threading import Event, Thread
from time import monotonic, sleep
from urllib.parse import parse_qs, quote, urlsplit

import pytest
from playwright.sync_api import Browser

from game_stream import browser_guard, streameast
from game_stream.resolver import resolve
from game_stream.streameast import StreamEastSession
from test_cmaf import media
from test_streams import serve

GAME = 'https://v2.streameast.ga/nfl/kansas-city-chiefs-vs-los-angeles-rams/3'
EVENT = '/nfl/kansas-city-chiefs-vs-los-angeles-rams'
AUTH = 'https://auth.streamea.st'


def test_observed_session_endpoints_and_nested_return_validation():
    session=StreamEastSession(GAME,EVENT)
    callback='https://v2.streameast.ga/connect.php?sso_token=opaque&redirect='+quote(EVENT+'/3',safe='')
    for url in (AUTH+'/SSoHandoff.php', AUTH+'/sso-frame.php?domain=v2.streameast.ga&redirect='+quote(EVENT),
                AUTH+'/login/?return_to='+quote(callback,safe=''),callback):
        assert session.reason(url) is None
    for url in (AUTH+'/SSoHandoff.php?return_to=https://ads.example.test/',
                AUTH+'/login/?return_to='+quote('https://v2.streameast.ga/connect.php?redirect=https://ads.example.test/',safe=''),
                AUTH+'/SSoHandoff.php?domain=ads.example.test',
                AUTH+'/SSoHandoff.php?redirect=/nba/some-other-game/'):
        assert session.reason(url) == 'session-return'
    for url in ('http://auth.streamea.st/SSoHandoff.php', AUTH+'.evil.test/SSoHandoff.php',
                AUTH+'/advertisements/', 'https://v2.streameast.ga/connect.php.evil?sso_token=x'):
        assert session.reason(url) == 'not-session'
    assert not any('opaque' in str(value) for value in session.script_options().values())


def test_session_home_is_temporary_bounded_and_only_resumes_original_game():
    session=StreamEastSession(GAME+'?view=private',EVENT)
    home='https://v2.streameast.ga/'
    assert session.reason(home) == 'not-session'
    assert session.observe(AUTH+'/SSoHandoff.php')
    assert session.reason(home) is None
    for _ in range(session.MAX_RESUMES):
        assert session.resume_target(home) == GAME+'?view=private'
    assert session.reason(home) == 'session-loop'
    session.reset_attempt()
    for _ in range(session.MAX_HOPS):
        assert session.observe(AUTH+'/SSoHandoff.php')
    assert session.reason(AUTH+'/SSoHandoff.php') == 'session-loop'


def local_provider(monkeypatch, origin):
    original=browser_guard.game_path
    monkeypatch.setattr(browser_guard,'game_path',lambda url: EVENT if
        urlsplit(url).netloc == urlsplit(origin).netloc and urlsplit(url).path.startswith(EVENT) else original(url))
    monkeypatch.setattr(streameast,'AUTH_ORIGIN',origin.replace('127.0.0.1','localhost'))


@pytest.mark.parametrize('flow',['http','script','anonymous','renew'])
def test_session_to_embedded_player_decodes_real_video_and_audio(media,monkeypatch,flow):
    bundle=gzip.decompress((Path(__file__).parent/'fixtures/clappr-0.3.13.js.gz').read_bytes())
    folder=media/'ts'
    state={};hits=[];probes=[];contexts=[];reports=[];observed=[];errors=[];consumers=[];stop=Event()
    first_decoded=Event();renewed=False
    original=Browser.new_context
    def new_context(self,*args,**kwargs):
        context=original(self,*args,**kwargs);contexts.append(context);return context
    monkeypatch.setattr(Browser,'new_context',new_context)
    class Site(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass
        def reply(self,status,body=b'',mime='text/html',**headers):
            self.send_response(status);self.send_header('Content-Type',mime)
            for key,value in headers.items():self.send_header(key.replace('_','-'),value)
            self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
        def do_GET(self):
            parsed=urlsplit(self.path);path=parsed.path;host=self.headers['Host'].split(':')[0]
            hits.append((host,path))
            if path == EVENT+'/3':
                assert 'auth_only=' not in self.headers.get('Cookie','')
                if 'source_ready=1' not in self.headers.get('Cookie',''):
                    if flow == 'script':
                        self.reply(200,('<script>setTimeout(()=>location.replace('+json.dumps(state['handoff'])+'),20)</script>').encode())
                    else:self.reply(302,Location=state['handoff'])
                else:
                    self.reply(200,b'''<iframe src="/player" width="640" height="360"></iframe>
                      <script>setInterval(()=>{location.replace('/');window.open('https://ads.example.test/');},200)</script>''')
            elif path == '/SSoHandoff.php':
                assert host == 'localhost'
                assert parse_qs(parsed.query)['return_to'] == [state['callback']]
                if flow == 'anonymous':
                    self.reply(302,Location=state['origin']+'/?handoff=CANARY',Set_Cookie='auth_only=1; Path=/; HttpOnly')
                elif flow in ('http','renew'):
                    self.reply(302,Location=state['callback'],Set_Cookie='auth_only=1; Path=/; HttpOnly')
                else:
                    payload=bytearray(940)
                    for i in range(5):payload[i*188]=0x47
                    packet=json.dumps(dict(player=99,cc=0,duration=1,bytes=base64.b64encode(payload).decode()))
                    html='''<video width="640" height="360"></video><script>
                      Promise.all([0,1,2].map(sn=>__game_stream_fragment({...PACKET,sequence:sn})))
                      .then(async accepted=>{await fetch('/auth-probe?accepted='+Number(accepted.some(x=>x===true)));
                         location.replace(CALLBACK);});</script>'''.replace('PACKET',packet).replace('CALLBACK',json.dumps(state['callback']))
                    self.reply(200,html.encode(),Set_Cookie='auth_only=1; Path=/; HttpOnly')
            elif path == '/auth-probe':
                probes.append(parse_qs(parsed.query)['accepted'][0]);self.reply(200,b'ok','text/plain')
            elif path == '/connect.php':
                assert parse_qs(parsed.query)['sso_token'] == ['CANARY_AUTH']
                self.reply(302,Location='/',Set_Cookie='source_ready=1; Path=/; HttpOnly')
            elif path == '/':
                if flow == 'anonymous':
                    # The landing page's JavaScript is part of session setup.
                    # It must run before the recorded anonymous SSO check resumes.
                    html='''<script>document.cookie='source_ready=1;Path=/';</script>
                      <iframe src="AUTH/sso-frame.php?domain=127.0.0.1&amp;redirect=%2F"></iframe>'''.replace('AUTH',state['auth'])
                    self.reply(200,html.encode())
                else:
                    self.reply(200,b"<script>fetch('/home-executed')</script>",Set_Cookie='landing_ready=1; Path=/; HttpOnly')
            elif path == '/sso-frame.php':
                self.reply(200,('<script>parent.postMessage({ok:false},'+json.dumps(state['origin'])+')</script>').encode())
            elif path == '/home-executed':
                errors.append('Do not execute home ads after a completed callback');self.reply(200)
            elif path == '/player':
                self.reply(200,b'''<div id="player"></div><script src="/clappr.js"></script><script>
                  var player=new Clappr.Player({source:'/media.m3u8',parentId:'#player',autoPlay:true,
                     mute:true,width:320,height:180});</script>''')
            elif path == '/clappr.js':self.reply(200,bundle,'application/javascript')
            elif (folder/path.lstrip('/')).is_file():
                file=folder/path.lstrip('/');self.reply(200,file.read_bytes(),
                    'application/vnd.apple.mpegurl' if path.endswith('.m3u8') else 'video/mp2t')
            else:self.reply(404)
    def ready(source):
        observed.append(source)
        assert contexts[0].pages[0].url == state['source']
        assert len(contexts[0].pages) == 1
        def decode():
            try:
                deadline=monotonic()+8
                while source.relay.next_sequence < 7 and monotonic()<deadline:sleep(.03)
                result=subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-i',source.url,
                    '-t','1','-map','0:v:0','-map','0:a:0','-f','null','-'],capture_output=True,timeout=15)
                assert result.returncode == 0,result.stderr.decode()
            except Exception as error:errors.append(str(error))
            finally:
                if flow == 'renew' and len(observed)==1 and not errors:
                    first_decoded.set()
                else:stop.set()
        thread=Thread(target=decode);thread.start();consumers.append(thread)
    def diagnostics(row):
        nonlocal renewed
        reports.append(row)
        if flow == 'renew' and first_decoded.is_set() and not renewed:
            renewed=True
            contexts[0].pages[0].evaluate('url=>location.replace(url)',state['handoff'])
    with serve(Site) as origin:
        state.update(origin=origin,auth=origin.replace('127.0.0.1','localhost'),source=origin+EVENT+'/3?view=CANARY_VIEW')
        state['callback']=origin+'/connect.php?sso_token=CANARY_AUTH&redirect=%2F'
        state['handoff']=state['auth']+'/SSoHandoff.php?return_to='+quote(state['callback'],safe='')
        local_provider(monkeypatch,origin)
        resolve(state['source'],on_ready=ready,on_diagnostics=diagnostics,cancel=stop,timeout=20)
    for thread in consumers:thread.join(timeout=20)
    assert not errors,errors
    assert len(observed)==(2 if flow=='renew' else 1)
    assert all(source.relay.closed.is_set() for source in observed)
    assert sum(path=='/' for host,path in hits)==(2 if flow=='renew' else 1)
    assert any(row['allowed_session_hops']>=2 for row in reports)
    assert 'CANARY' not in json.dumps(reports)
    if flow=='script':assert probes == ['0']


def test_session_redirect_loop_stops_without_relaxing_game_scope(monkeypatch):
    state={};hits=[];reports=[]
    class Site(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            hits.append(urlsplit(self.path).path)
            self.send_response(302);self.send_header('Location',state['auth']+'/SSoHandoff.php')
            self.send_header('Content-Length','0');self.end_headers()
    with serve(Site) as origin:
        state['auth']=origin.replace('127.0.0.1','localhost');local_provider(monkeypatch,origin)
        with pytest.raises(RuntimeError,match='source session could not complete'):
            resolve(origin+EVENT+'/3',on_ready=lambda source:pytest.fail('No player supplied'),on_diagnostics=reports.append,timeout=5)
    assert hits.count('/SSoHandoff.php')<=StreamEastSession.MAX_HOPS
    assert reports[-1]['navigation_block_reason']=='session-loop'
