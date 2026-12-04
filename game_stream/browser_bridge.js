// Runs in each frame before the page's player starts. The page continues to
// fetch/unwrap its own media; only complete clear MPEG-TS fragments leave it.
(() => {
    const patched = new WeakSet();
    const ids = new WeakMap();
    let serial = 0, pending = 0, connected = false, scanTicks = 0;
    const rejected = new WeakSet();
    const configured = new WeakSet();
    const instances = new WeakSet(), emitting = new WeakSet();
    const queued = [];
    let queuedBytes = 0;
    let retry = null;
    function canSend(hls) {
        if (typeof globalThis.__game_stream_primary_video !== 'function') return true;
        const video = globalThis.__game_stream_primary_video();
        return video && video === hls.media && !video.paused && !video.ended;
    }
    function flush() {
        if (retry !== null) {clearTimeout(retry); retry = null;}
        while (pending < 2 && queued.length) {
            const index = queued.findIndex(item => rejected.has(item.hls) || canSend(item.hls));
            if (index < 0) break;
            const item = queued.splice(index, 1)[0]; queuedBytes -= item.bytes.length;
            if (rejected.has(item.hls)) continue;
            let binary = '';
            for (let i = 0; i < item.bytes.length; i += 32768)
                binary += String.fromCharCode(...item.bytes.subarray(i, i + 32768));
            pending++;
            Promise.resolve(globalThis.__game_stream_fragment({
                player: item.player, sequence: item.sequence, cc: item.cc,
                duration: item.duration, bytes: btoa(binary)
            })).then(accepted => {
                if (accepted === false) rejected.add(item.hls);
                else if (accepted === true) connected = true;
            }).catch(() => {}).finally(() => {pending--; flush();});
        }
        if (queued.length) retry = setTimeout(flush, 250);
    }
    function boundPlayer(hls) {
        if (!hls?.config) return;
        // Hls.js otherwise permits an infinite retained back buffer. Apply before
        // fragLoaded is delivered to the player's buffering controllers.
        hls.config.backBufferLength = 10;
        hls.config.liveBackBufferLength = 10;
        hls.config.maxBufferLength = 12;
        hls.config.maxMaxBufferLength = 24;
        hls.config.maxBufferSize = 16 * 1024 * 1024;
        const cap = globalThis.__game_stream_max_height || 0;
        if (cap && hls.levels?.length && !configured.has(hls)) {
            const allowed = hls.levels.map((level, index) => ({height: level.height, index}))
                .filter(level => level.height > 0 && level.height <= cap);
            // Providers without a lower rendition keep their lowest available level.
            hls.autoLevelCapping = allowed.length ? allowed[allowed.length - 1].index : 0;
            configured.add(hls);
        }
    }
    function forward(hls, event, data) {
        boundPlayer(hls);
        if (!['hlsFragLoaded', 'hlsFragDecrypted'].includes(event) || !data?.frag || !data.payload) return;
        const frag = data.frag, media = hls.media;
        if (typeof globalThis.__game_stream_fragment !== 'function') return;
        if (frag.type !== 'main' || !Number.isFinite(frag.sn) ||
            !media || media.mediaKeys || rejected.has(hls)) return;
        if (frag.decryptdata?.method && frag.decryptdata.method !== 'NONE' &&
            !(event === 'hlsFragDecrypted' && frag.decryptdata.method === 'AES-128')) return;
        const primary = globalThis.__game_stream_primary_video?.();
        if (primary && primary !== media) return;
        const bytes = new Uint8Array(data.payload.buffer || data.payload,
            data.payload.byteOffset || 0, data.payload.byteLength);
        if (bytes.length < 940 || bytes.length > 16 * 1024 * 1024 || bytes.length % 188) return;
        for (let i = 0; i < 5; i++) if (bytes[i * 188] !== 0x47) return;
        if (!ids.has(hls)) ids.set(hls, ++serial);
        media.muted = true; // VLC owns audible output, even while this page stays alive.
        while (queued.length >= 4 || queuedBytes + bytes.length > 16 * 1024 * 1024) {
            const old = queued.shift();
            if (!old) break;
            queuedBytes -= old.bytes.length;
        }
        queued.push({hls, player: ids.get(hls), sequence: frag.sn, cc: frag.cc || 0,
                     duration: frag.duration, bytes: bytes.slice()});
        queuedBytes += bytes.length;
        flush();
    }
    function intercept(owner, instance = false) {
        const trigger = owner.trigger;
        owner.trigger = function(event, data, ...rest) {
            // Copy before a player transfers the buffer to its transmux worker.
            const receiver = instance ? owner : this;
            const outer = !emitting.has(receiver);
            if (outer) emitting.add(receiver);
            try {
                if (outer) try { forward(receiver, event, data); } catch (_) {}
                return trigger.call(receiver, event, data, ...rest);
            } finally { if (outer) emitting.delete(receiver); }
        };
    }
    function patch(Hls) {
        const proto = Hls?.prototype;
        if (!proto || typeof proto.trigger !== 'function' || patched.has(proto)) return;
        patched.add(proto);
        intercept(proto);
    }
    function observeGlobal(name, ready) {
        const descriptor = Object.getOwnPropertyDescriptor(globalThis, name);
        if (descriptor && (!descriptor.configurable || descriptor.get || descriptor.set)) return;
        let value = descriptor?.value;
        Object.defineProperty(globalThis, name, {configurable: true, enumerable: descriptor?.enumerable ?? true,
            get: () => value, set(next) {value = next; try {ready(next);} catch (_) {}}});
        try {ready(value);} catch (_) {}
    }
    function inspectPlayer(p) {
        const core = p?.core;
        const pb = core?.getCurrentPlayback?.() || core?.activePlayback || core?.activeContainer?.playback || p;
        for (const key of ['_hls', 'hls', 'hlsjs', '_hlsjs', '_player']) {
            const hls = pb?.[key];
            if (!hls || typeof hls.trigger !== 'function' || instances.has(hls)) continue;
            instances.add(hls);
            intercept(hls, true);
            boundPlayer(hls);
        }
    }
    function scan() {
        if (connected && ++scanTicks % 10) return;
        try { patch(globalThis.Hls); } catch (_) {}
        try { if (typeof Hls !== 'undefined') patch(Hls); } catch (_) {}
        try { patch(globalThis.Clappr?.HLS?.HLSJS); } catch (_) {}
        try {
            // Clappr pages can use a global lexical `let player`, not window.player.
            const p = typeof player !== 'undefined' ? player : globalThis.player;
            inspectPlayer(p);
        } catch (_) {}
        for (const node of document.querySelectorAll('#VideoFrame, [data-player]')) {
            try { inspectPlayer(node._clapprPlayer); } catch (_) {}
        }
        for (const video of document.querySelectorAll('video')) video.muted = true;
    }
    globalThis.__game_stream_scan = scan;
    // Install before an inline autoplay constructor can emit its first fragments.
    observeGlobal('Hls', patch);
    observeGlobal('Clappr', value => patch(value?.HLS?.HLSJS));
    for (const event of ['play', 'playing', 'loadeddata']) document.addEventListener(event, flush, true);
    scan();
    setInterval(scan, 100);
})();
