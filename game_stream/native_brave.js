// Native Brave transport. Only Target routing and Network commands are used.
// Fragment payloads travel on the private parent pipe, never to log files.
const crypto = require('node:crypto');
(async () => {
  const port=process.argv[2], origin=process.argv[3];
  let ws;
  for(let attempt=0;attempt<100;attempt++) {
    try {
      const response=await fetch('http://127.0.0.1:'+port+'/json/list',{signal:AbortSignal.timeout(500)});
      const tab=(await response.json()).find(t=>t.type==='page'&&t.url.startsWith(origin+'/'));
      if(tab) {ws=new WebSocket(tab.webSocketDebuggerUrl);break;}
    } catch {}
    await new Promise(resolve=>setTimeout(resolve,200));
  }
  if(ws===undefined) throw Error();
  let serial=0, active=0, blocked=false;
  const pending=new Map(), requests=new Map(), seen=new Map(), sessions=new Set(), sequences=new Map();
  const counts={responses:0, body_checks:0, body_failures:0, clear_segments:0, dropped:0};
  function emit(value) {
    if(blocked) {counts.dropped++;return false;}
    if(process.stdout.write(JSON.stringify(value)+'\n')===false) {
      blocked=true;process.stdout.once('drain',()=>{blocked=false;});
    }
    return true;
  }
  function send(method,params,session,callback) {
    if(ws.readyState!==WebSocket.OPEN) return;
    const id=++serial;
    if(callback) pending.set(id,callback);
    ws.send(JSON.stringify({id,method,params,...(session?{sessionId:session}:{})}));
  }
  function enable(session) {
    send('Network.enable',{maxTotalBufferSize:8*1024*1024,maxResourceBufferSize:4*1024*1024,maxPostDataSize:0},session,
      m=>{if(m.error===undefined&&session===undefined)emit({event:'connected'});});
    send('Target.setAutoAttach',{autoAttach:true,waitForDebuggerOnStart:false,flatten:true,
      filter:[{type:'iframe',exclude:false},{exclude:true}]},session);
  }
  function clearTs(bytes) {
    if(bytes.length>4*1024*1024) return;
    for(let offset=0;offset<Math.min(65536,bytes.length-939);offset++) {
      if(bytes[offset]!==71||bytes[offset+188]!==71||bytes[offset+376]!==71||bytes[offset+564]!==71||bytes[offset+752]!==71)continue;
      let end=offset;
      while(end+188<=bytes.length&&bytes[end]===71&&(bytes[end+3]&192)===0)end+=188;
      if(end-offset>=940)return bytes.subarray(offset,end);
    }
  }
  function unwrap(value,depth=0) {
    if(depth>2)return;
    if(typeof value==='string') {
      if(value.length>6*1024*1024)return;
      const compact=value.trim();
      if(compact.length>=32&&/^[A-Za-z0-9+/=_-]+$/.test(compact))return clearTs(Buffer.from(compact,'base64'));
    }
    if(value&&typeof value==='object')for(const item of Object.values(value).slice(0,8)) {
      const found=unwrap(item,depth+1);if(found)return found;
    }
  }
  function extract(result) {
    const bytes=Buffer.from(result.body||'',result.base64Encoded?'base64':'utf8');
    const found=clearTs(bytes);if(found)return found;
    if(bytes.length>4*1024*1024)return;
    try {const found=unwrap(JSON.parse(bytes.toString('utf8')));if(found)return found;}catch{}
    return unwrap(bytes.toString('utf8'));
  }
  ws.onopen=()=>enable(undefined);
  ws.onmessage=event=>{
    const m=JSON.parse(event.data), p=m.params||{}, session=m.sessionId;
    if(m.id!==undefined) {const callback=pending.get(m.id);pending.delete(m.id);if(callback)callback(m);return;}
    if(m.method==='Target.attachedToTarget'&&p.targetInfo?.type==='iframe'&&sessions.size<4) {
      sessions.add(p.sessionId);enable(p.sessionId);
    }
    if(m.method==='Target.detachedFromTarget') {
      sessions.delete(p.sessionId);
      for(const [key,item]of requests)if(item.session===p.sessionId)requests.delete(key);
    }
    const key=(session||'')+'/'+p.requestId;
    if(m.method==='Network.responseReceived') {
      counts.responses++;
      const r=p.response;
      if(['XHR','Fetch','Media'].includes(p.type)&&r.status>=200&&r.status<300) {
        const url=new URL(r.url);
        // Exclude the known session service; it cannot provide the game media.
        if(url.hostname==='auth.streamea.st')return;
        const group=crypto.createHash('sha256').update((session||'')+'|'+p.frameId).digest('hex');
        requests.set(key,{id:p.requestId,session,group,identity:crypto.createHash('sha256').update(r.url).digest('hex')});
        while(requests.size>512)requests.delete(requests.keys().next().value);
      }
    }
    if(m.method==='Network.loadingFailed')requests.delete(key);
    if(m.method==='Network.loadingFinished') {
      const item=requests.get(key);requests.delete(key);
      if(item&&active<2&&blocked===false&&p.encodedDataLength<=4*1024*1024&&seen.has(item.identity)===false) {
        active++;counts.body_checks++;
        send('Network.getResponseBody',{requestId:item.id},item.session,message=>{
          active--;
          if(message.error) {counts.body_failures++;return;}
          const bytes=extract(message.result||{});
          if(bytes===undefined)return;
          seen.set(item.identity,true);while(seen.size>256)seen.delete(seen.keys().next().value);
          const sequence=sequences.get(item.group)||0;
          if(emit({event:'segment',group:item.group,sequence,bytes:bytes.toString('base64')})) {
            sequences.set(item.group,sequence+1);counts.clear_segments++;
          }
          while(sequences.size>16)sequences.delete(sequences.keys().next().value);
        });
      }
    }
  };
  const timer=setInterval(()=>emit({event:'stats',...counts}),5000);
  ws.onerror=()=>{};
  ws.onclose=()=>{clearInterval(timer);emit({event:'disconnected'});};
})().catch(()=>{process.stderr.write('Native browser connection failed.\n');process.exitCode=1;});
