import gzip
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from threading import Thread
from time import monotonic, sleep
import zipfile
from http.server import BaseHTTPRequestHandler

import pytest

from game_stream import brave_diagnostic as diagnostic, uninstall
from test_cmaf import media
from test_streams import serve

GAME='https://v2.streameast.ga/nfl/kansas-city-chiefs-vs-los-angeles-rams/5'


def test_native_commands_have_no_playwright_or_filter_disabling_flags(tmp_path):
    baseline=diagnostic.browser_command('/usr/bin/brave-browser',tmp_path/'profile',GAME)
    assert '--new-window' in baseline and baseline[-1]==GAME
    assert not any('debugging' in value or 'automation' in value or 'disable-component' in value or
                   'disable-extensions' in value or 'disable-background-networking' in value for value in baseline)
    observed=diagnostic.browser_command('/usr/bin/brave-browser',tmp_path/'profile','about:blank',43123)
    assert '--remote-debugging-port=43123' in observed
    assert '--remote-debugging-address=127.0.0.1' in observed
    assert not any('--remote-debugging-port=0'==value for value in observed)


def test_url_redaction_retains_nested_return_structure_and_game_path():
    raw=GAME+'?token=CANARY&return_to=https%3A%2F%2Fauth.streamea.st%2FSSoHandoff.php%3Fstate%3DCANARY#CANARY'
    row=diagnostic.safe_url(raw)
    assert row['path'].endswith('kansas-city-chiefs-vs-los-angeles-rams/5')
    assert row['returns']['return_to']['path']=='/SSoHandoff.php'
    assert row['returns']['return_to']['query_keys']==['state']
    assert 'CANARY' not in json.dumps(row)
    assert 'CANARY' not in json.dumps(diagnostic.safe_url('https://user:CANARY@example.test/token/CANARY?x=CANARY'))
    assert diagnostic.safe_url('data:text/html,CANARY')=={'scheme':'other'}
    assert diagnostic.safe_url('/connect.php?sso_token=CANARY',GAME)['path']=='/connect.php'


def test_reports_are_bounded_private_and_archive_only_manifest(tmp_path):
    report=diagnostic.Report(tmp_path/'reports','observe',GAME+'?token=CANARY')
    (report.directory/'Cookies').write_text('CANARY_PROFILE')
    report.MAX_EVENTS=2
    for index in range(20):report.add('count',number=index)
    archive=report.finish('completed')
    assert report.truncated and report.events==2
    assert archive.stat().st_mode&0o777==0o600
    assert (report.directory/'report.json').stat().st_mode&0o777==0o600
    with zipfile.ZipFile(archive) as zipped:
        assert set(zipped.namelist())=={'report.json','events.jsonl'}
        assert 'CANARY' not in ''.join(zipped.read(name).decode() for name in zipped.namelist())


def test_observer_drops_headers_cookie_values_raw_errors_and_resource_paths(tmp_path):
    report=diagnostic.Report(tmp_path/'reports','observe',GAME)
    observer=object.__new__(diagnostic.Observer)
    observer.report=report
    from collections import OrderedDict
    observer.requests=OrderedDict()
    observer.request(1,dict(requestId='1',type='Document',request=dict(url=GAME+'?token=CANARY',method='GET',
        headers={'Authorization':'CANARY'}),initiator=dict(type='script',stack=dict(callFrames=[
            dict(url='https://example.test/navigation.js?token=CANARY',lineNumber=10)])),
        redirectResponse=dict(url='https://auth.streamea.st/SSoHandoff.php?state=CANARY',status=302)))
    observer.response(1,dict(type='Document',response=dict(url=GAME,status=200,
        headers={'Set-Cookie':'secret=CANARY','Location':'/connect.php?sso_token=CANARY'})))
    observer.cookies(dict(requestId='1',headers={'set-cookie':'secret=CANARY'},blockedCookies=[
        dict(cookieLine='secret=CANARY',blockedReasons=['ThirdPartyPhaseout'])]))
    observer.request(1,dict(requestId='2',type='Media',request=dict(url='https://media.test/CANARY',method='GET')))
    observer.failed(1,dict(requestId='2',blockedReason='other',errorText='net::ERR_BLOCKED_BY_CLIENT CANARY'))
    report.finish('completed')
    text=(report.directory/'events.jsonl').read_text()
    assert 'CANARY' not in text
    assert 'ThirdPartyPhaseout' in text and 'ERR_BLOCKED_BY_CLIENT' in text


def test_profile_refuses_unowned_linked_busy_and_personal_data(tmp_path):
    root=tmp_path/'owned';personal=tmp_path/'personal';personal.mkdir()
    (personal/'Cookies').write_text('keep')
    root.mkdir();(root/'notes').write_text('keep')
    with pytest.raises(diagnostic.DiagnosticError):diagnostic.lock_profile(root)
    (root/'notes').unlink()
    lock,profile=diagnostic.lock_profile(root)
    try:
        with pytest.raises(diagnostic.DiagnosticError):diagnostic.lock_profile(root)
        assert profile!=personal
        prefs=json.loads((profile/'Default/Preferences').read_text())
        assert prefs['download']['prompt_for_download'] is True
    finally:lock.close()
    shutil.rmtree(profile/'Default');(profile/'Default').symlink_to(personal,target_is_directory=True)
    with pytest.raises(diagnostic.DiagnosticError):diagnostic.lock_profile(root)
    assert (personal/'Cookies').read_text()=='keep'


@pytest.mark.parametrize('launcher',['native','snap'])
def test_baseline_native_process_and_report_without_playwright(tmp_path,monkeypatch,launcher):
    fake_home=tmp_path/'home';fake_home.mkdir()
    monkeypatch.setattr(Path,'home',lambda:fake_home)
    commands=tmp_path/'commands.jsonl'
    target=tmp_path/('snapd' if launcher=='snap' else 'fake-brave')
    browser=tmp_path/'brave' if launcher=='snap' else target
    expected_root=(fake_home/'snap/brave/common/game-stream-brave-diagnostic' if launcher=='snap' else tmp_path/'data/game-stream-brave-diagnostic')
    target.write_text('#!'+sys.executable+'\n'+'''import json,sys,time
from pathlib import Path
# A Snap-like dispatcher must be invoked through its brave alias, never snapd.
if Path(sys.argv[0]).name=='snapd':sys.exit(23)
if '--version' in sys.argv:
 print('Brave Browser 143.1.85.100');sys.exit(0)
assert '--user-data-dir=' + '''+repr(str(expected_root/'profile'))+''' in sys.argv
with open('''+repr(str(commands))+''','a') as stream:stream.write(json.dumps(sys.argv[1:])+'\\n')
time.sleep(.3 if any(x.startswith('https://') for x in sys.argv) else 60)
''')
    target.chmod(0o755)
    if launcher=='snap':browser.symlink_to(target)
    monkeypatch.setenv('XDG_DATA_HOME',str(tmp_path/'data'))
    monkeypatch.setenv('XDG_STATE_HOME',str(tmp_path/'state'))
    monkeypatch.setattr(diagnostic.os,'geteuid',lambda:1000)
    monkeypatch.setattr(diagnostic,'observations',lambda:{'video_played':True,'shields_ui_enabled':True})
    assert diagnostic.main([GAME+'?token=CANARY','--brave',str(browser),'--warmup-seconds','0','--seconds','15'])==0
    summary=json.loads(next((tmp_path/'state').rglob('report.json')).read_text())
    assert summary['stage']=='baseline' and not summary['remote_observer'] and not summary['capture_hooks']
    assert summary['status']=='completed' and summary['launcher_type']==launcher
    assert summary['last_phase']=='source' and summary['game_launch_attempted']
    assert (expected_root/'profile/Default/Preferences').is_file()
    assert summary['observations']['video_played']
    assert not summary['shields_automatically_verified']
    rows=[json.loads(line) for line in commands.read_text().splitlines()]
    # The first native process is allowed to start before the warmup stops it;
    # the game process always starts without a debug port or app interception.
    assert rows and rows[-1][-1]==GAME+'?token=CANARY'
    assert not any('remote-debugging' in word for row in rows for word in row)
    assert 'CANARY' not in json.dumps(summary)


@pytest.mark.parametrize('failed_phase',['warmup','source'])
def test_browser_startup_failure_records_phase_and_exit_code_without_false_observations(tmp_path,monkeypatch,failed_phase):
    browser=tmp_path/'fake-brave'
    browser.write_text('#!'+sys.executable+'\n'+'''import sys,time
if '--version' in sys.argv:
 print('Brave Browser 143.1.85.100');sys.exit(0)
if '''+repr(failed_phase)+'''=='warmup' or any(x.startswith('https://') for x in sys.argv):sys.exit(23)
time.sleep(60)
''')
    browser.chmod(0o755)
    monkeypatch.setenv('XDG_DATA_HOME',str(tmp_path/'data'))
    monkeypatch.setenv('XDG_STATE_HOME',str(tmp_path/'state'))
    monkeypatch.setattr(diagnostic.os,'geteuid',lambda:1000)
    def must_not_ask():raise AssertionError('Failed startup must not ask whether the video played')
    monkeypatch.setattr(diagnostic,'observations',must_not_ask)
    assert diagnostic.main([GAME+'?token=CANARY','--brave',str(browser),'--warmup-seconds','1','--seconds','15'])==1
    report=next((tmp_path/'state').rglob('report.json'))
    summary=json.loads(report.read_text())
    assert summary['status']=='error' and summary['last_phase']==failed_phase
    assert summary['game_launch_attempted']==(failed_phase=='source')
    assert summary['browser_exit_code']==23 and summary['observations']=={}
    event=json.loads((report.parent/'events.jsonl').read_text())
    assert event['phase']==failed_phase and event['browser_exit_code']==23
    assert 'CANARY' not in report.read_text()


@pytest.mark.parametrize('launcher',['native','snap'])
def test_uninstaller_keeps_active_profile_and_reports_then_removes_owned_only(tmp_path,monkeypatch,launcher):
    fake_home=tmp_path/'home';fake_home.mkdir()
    monkeypatch.setattr(Path,'home',lambda:fake_home)
    monkeypatch.setenv('XDG_DATA_HOME',str(tmp_path/'data'))
    monkeypatch.setenv('XDG_STATE_HOME',str(tmp_path/'state'))
    root=diagnostic.data_root('/snap/bin/brave' if launcher=='snap' else None);reports=diagnostic.report_root()
    lock,profile=diagnostic.lock_profile(root);diagnostic.prepare_root(reports)
    personal=tmp_path/'data/BraveSoftware';personal.mkdir(parents=True);(personal/'keep').write_text('keep')
    snap_personal=fake_home/'snap/brave/common/.config/BraveSoftware'
    snap_personal.mkdir(parents=True);(snap_personal/'Cookies').write_text('keep')
    try:
        uninstall.remove_brave_diagnostic(purge=True)
        assert root.exists() and reports.exists()
    finally:lock.close()
    uninstall.remove_brave_diagnostic(dry_run=True)
    assert root.exists()
    uninstall.remove_brave_diagnostic()
    assert not root.exists() and reports.exists()
    uninstall.remove_brave_diagnostic(purge=True)
    assert not reports.exists() and (personal/'keep').exists()
    assert (snap_personal/'Cookies').read_text()=='keep'


def test_stop_terminates_only_owned_process_group():
    unrelated=diagnostic.start_browser([sys.executable,'-c','import time;time.sleep(60)'])
    own=diagnostic.start_browser([sys.executable,'-c','import time;time.sleep(60)'])
    try:
        diagnostic.stop_process(own)
        assert own.poll() is not None and unrelated.poll() is None
    finally:diagnostic.stop_process(unrelated)


@pytest.mark.parametrize('stage',['observe','capture'])
def test_real_browser_trace_and_optional_capture_without_redirect_policies(tmp_path,media,monkeypatch,stage):
    chromium=shutil.which('chromium') or shutil.which('chromium-browser')
    if not chromium:pytest.skip('System Chromium is required for the protocol fixture')
    folder=media/'ts'
    bundle=gzip.decompress((Path(__file__).parent/'fixtures/clappr-0.3.13.js.gz').read_bytes())
    report=diagnostic.Report(tmp_path/'reports',stage,GAME+'?token=CANARY')
    profile=tmp_path/'browser-profile';profile.mkdir()
    port=diagnostic.free_debug_port();errors=[];workers=[];decoded=False
    original=diagnostic.Capture.poll
    def poll(self):
        nonlocal decoded
        original(self)
        if self.announced and not decoded:
            decoded=True
            relay=self.announced
            def decode():
                try:
                    end=monotonic()+5
                    while relay.next_sequence<7 and monotonic()<end:sleep(.03)
                    result=subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-i',relay.url,
                        '-t','1','-map','0:v:0','-map','0:a:0','-f','null','-'],capture_output=True,timeout=12)
                    assert result.returncode==0,result.stderr.decode()
                except Exception as error:errors.append(str(error))
            thread=Thread(target=decode);thread.start();workers.append(thread)
    monkeypatch.setattr(diagnostic.Capture,'poll',poll)
    class Site(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            path=self.path.split('?',1)[0]
            if path=='/start':
                self.send_response(302);self.send_header('Location','/game?session=CANARY')
                self.send_header('Set-Cookie','session=CANARY;Path=/;HttpOnly');self.end_headers();return
            if path=='/game':
                html=(b'''<div id="player"></div><script src="/clappr.js"></script><script>
                  var player=new Clappr.Player({source:'/media.m3u8',parentId:'#player',autoPlay:true,
                    mute:true,width:320,height:180});</script>''' if stage=='capture' else
                      b"<script>setTimeout(()=>location.replace('/home?token=CANARY'),100)</script>")
                body,mime=html,'text/html'
            elif path=='/home':body,mime=b'<h1>Home landing</h1>','text/html'
            elif path=='/clappr.js':body,mime=bundle,'application/javascript'
            elif (folder/path.lstrip('/')).is_file():
                body=(folder/path.lstrip('/')).read_bytes()
                mime='application/vnd.apple.mpegurl' if path.endswith('.m3u8') else 'video/mp2t'
            else:body,mime=b'not found','text/plain'
            self.send_response(200);self.send_header('Content-Type',mime)
            self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
    process=diagnostic.start_browser(diagnostic.browser_command(chromium,profile,'about:blank',port)+['--headless=new','--no-sandbox'])
    try:
        with serve(Site) as origin:
            diagnostic.run_observed(process,port,origin+'/start',report,stage,6 if stage=='capture' else 1,preview=False)
        for worker in workers:worker.join(timeout=15)
    finally:diagnostic.stop_process(process)
    report.finish('completed')
    text=(report.directory/'events.jsonl').read_text()
    assert 'CANARY' not in text and not errors,errors
    assert 'document_request' in text and 'redirect_status' in text
    assert not report.summary['app_redirect_rules']
    if stage=='capture':
        assert decoded and report.summary['capture_ready'] and report.summary['accepted_segments']>=7
    else:
        assert '"path": "/home"' in text  # Observe follows redirects without blocking them.
