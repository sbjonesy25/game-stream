import base64
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import re
import shutil
import subprocess
from threading import Event, Timer
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication

from game_stream import native_brave as native
from game_stream.config import ConfigStore, DEFAULTS
from game_stream.preferences import PreferencesDialog
from game_stream.resolver import resolve
from test_cmaf import media
from test_streams import serve


def test_native_brave_preference_persists_and_rejects_unknown_backend(tmp_path):
    app=QApplication.instance() or QApplication([])
    store=ConfigStore(tmp_path/'config.json')
    dialog=PreferencesDialog(store,DEFAULTS,None)
    dialog.backend.setCurrentIndex(dialog.backend.findData('native-brave'))
    assert dialog.save() and store.load()['browser_backend']=='native-brave'
    with pytest.raises(ValueError):store.validate(dict(DEFAULTS,browser_backend='unknown'))
    dialog.close()


def test_native_transport_protocol_boundary_and_pts_validation(media,tmp_path):
    script=Path(native.__file__).with_suffix('.js').read_text()
    assert set(re.findall(r"send\('([^']+)'",script))=={'Network.enable','Target.setAutoAttach','Network.getResponseBody'}
    assert 'Runtime.enable' not in script and 'Debugger.enable' not in script
    data=(media/'ts/media0.ts').read_bytes()
    timing=native.ts_timing(data)
    assert timing and .8<timing[1]<1.3
    assert native.ts_timing(b'not media') is None
    scrambled=bytearray(data);scrambled[3]|=0x80
    assert native.ts_timing(scrambled) is None
    from game_stream.debug_capture import read_heartbeat
    from game_stream.config import write_json
    heartbeat=tmp_path/'heartbeat.json'
    write_json(heartbeat,{'panes':[{'number':1,'resolver':dict(native_brave=True,
        responses=30,body_checks=9,body_failures=1,clear_segments=4,dropped=0,
        url='https://example.test/PRIVATE_CANARY',headers={'Cookie':'PRIVATE_CANARY'})}]})
    probe=read_heartbeat(heartbeat)['panes'][0]['resolver']
    assert probe['native_brave'] and probe['clear_segments']==4 and probe['body_checks']==9
    assert 'PRIVATE_CANARY' not in json.dumps(probe)


@pytest.mark.parametrize('prefix',[0,6178])
def test_native_network_transport_to_real_ffmpeg_and_stop_cleanup(tmp_path,monkeypatch,media,prefix):
    chromium=shutil.which('chromium') or shutil.which('chromium-browser')
    if not chromium:pytest.skip('System Chromium required for native protocol fixture')
    monkeypatch.setenv('XDG_DATA_HOME',str(tmp_path/'data'))
    monkeypatch.setattr(native,'find_brave',lambda explicit:(chromium,'protocol-fixture'))
    monkeypatch.setattr(native,'filter_evidence',lambda profile:{'dat_cache':[{'bytes':1}]})
    original_start=native.start_browser
    monkeypatch.setattr(native,'start_browser',lambda args:original_start(args+['--headless=new','--no-sandbox']))
    original_popen=subprocess.Popen
    children=[]
    def track(*args,**kwargs):
        process=original_popen(*args,**kwargs);children.append(process);return process
    monkeypatch.setattr(subprocess,'Popen',track)
    stop=Event();sources=[];messages=[];counters=[]
    class Site(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            path=self.path.split('?',1)[0]
            if path.startswith('/segment'):
                index=int(path.removeprefix('/segment').removesuffix('.webp'))
                segment=(media/f'ts/media{index}.ts').read_bytes()
                body=b'\0'*prefix+segment;mime='image/webp'
            else:
                body=b'''<script>setTimeout(async()=>{for(let i=0;i<10;i++){
                  await fetch('/segment'+i+'.webp?token=PRIVATE_CANARY');
                  await new Promise(r=>setTimeout(r,400));}},1500);</script>'''
                mime='text/html'
            self.send_response(200);self.send_header('Content-Type',mime)
            self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
    def ready(source):
        sources.append(source)
        result=subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-i',source.url,
            '-t','1','-map','0:v:0','-map','0:a:0','-f','null','-'],capture_output=True,timeout=15)
        assert result.returncode==0,result.stderr.decode()
        stop.set()
    with serve(Site) as origin:
        deadline=Timer(20,stop.set);deadline.start()
        try:
            native.resolve_native(origin+'/game',cancel=stop,on_ready=ready,on_status=messages.append,
                on_diagnostics=counters.append,slot=2,timeout=12,warmup_seconds=0)
        finally:deadline.cancel()
    assert len(sources)==1 and sources[0].relay.closed.is_set() and sources[0].relay.total_bytes==0
    assert children and all(child.poll() is not None for child in children)
    assert 'PRIVATE_CANARY' not in json.dumps(counters)+json.dumps(messages)


def test_native_dispatch_leaves_direct_hls_on_existing_path(monkeypatch):
    fn=Mock(return_value='native-result')
    monkeypatch.setattr(native,'resolve_native',fn)
    callback=Mock()
    assert resolve('https://example.test/watch',on_ready=callback,browser_backend='native-brave',browser_slot=3)=='native-result'
    assert fn.call_args.kwargs['slot']==3
    source=resolve('https://example.test/live.m3u8',browser_backend='native-brave')
    assert source.url.endswith('.m3u8') and fn.call_count==1


def test_uninstall_preserves_active_production_snap_profile(tmp_path,monkeypatch):
    from game_stream import uninstall
    from game_stream.brave_diagnostic import lock_profile,prepare_root
    monkeypatch.setattr(Path,'home',lambda:tmp_path)
    monkeypatch.setenv('XDG_DATA_HOME',str(tmp_path/'data'))
    monkeypatch.setenv('XDG_STATE_HOME',str(tmp_path/'state'))
    root=tmp_path/'snap/brave/common/game-stream-brave-pane-3'
    lock,profile=lock_profile(root)
    reports=tmp_path/'state/game-stream/brave-diagnostic';prepare_root(reports)
    try:
        uninstall.remove_brave_diagnostic(purge=True)
        assert profile.exists() and reports.exists()
    finally:lock.close()
    uninstall.remove_brave_diagnostic(purge=True)
    assert not root.exists() and not reports.exists()
