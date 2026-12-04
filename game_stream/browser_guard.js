// A source page stays a source page. Native Chromium popup blocking is enabled
// too; the context closes any extra page that still gets created.
(() => {
    if (globalThis.__game_stream_guard) return;
    const stats = globalThis.__game_stream_guard = {windows: 0, navigations: 0};
    const policy = globalThis.__game_stream_navigation_policy || {};
    const topLevel = window === window.top;
    const returns = new Set(['return_to','return','return_url','redirect','redirect_url','redirect_uri',
                             'next','continue','url','target','destination']);
    const sourceOrigin = policy.source_origin;
    const sourceMatch = target => target.origin === sourceOrigin ||
        (sourceOrigin?.startsWith('http://') && target.origin === sourceOrigin.replace(/^http:/,'https:'));
    const sourceGame = target => {
        if (!policy.game_path || !sourceMatch(target)) return false;
        const path=decodeURIComponent(target.pathname).replace(/\/+$/,'');
        return path === policy.game_path || new RegExp('^'+policy.game_path+'/[1-9][0-9]{0,2}$').test(path);
    };
    const sourceHome = target => sourceMatch(target) && target.pathname === '/';
    function sessionKind(target) {
        if (policy.auth_origin && target.origin === policy.auth_origin && policy.auth_paths.includes(target.pathname)) return 'auth';
        if (sourceMatch(target) && target.pathname === policy.callback_path) return 'callback';
        return null;
    }
    function validReturns(target,depth=0) {
        if (depth > 4 || target.username || target.password) return false;
        for (const [key,value] of target.searchParams) {
            if (key.toLowerCase() === 'domain' && ![new URL(sourceOrigin).hostname,'streameast.ga'].includes(value.toLowerCase().replace(/\.$/,''))) return false;
            if (!returns.has(key.toLowerCase()) || !/^(\/|https?:\/\/)/.test(value)) continue;
            const next=new URL(value,sourceOrigin+'/');
            if (!(sourceGame(next) || sourceHome(next) || sessionKind(next)) || !validReturns(next,depth+1)) return false;
        }
        return true;
    }
    function allowedTop(url) {
        const target = new URL(url,location.href);
        if (target.username || target.password) return false;
        if (policy.game_path && policy.auth_origin) {
            const kind=sessionKind(target);
            if (kind) {
                if (!validReturns(target)) return false;
                return kind !== 'callback' || !!target.searchParams.get('sso_token') ||
                    [...target.searchParams].some(([key,value])=>returns.has(key.toLowerCase()) && value);
            }
            // The native guard returns to the original game before fetching a
            // home page used as an SSO landing URL. No token/query is copied here.
            if (sourceHome(target) && (sessionKind(new URL(location.href)) || sourceHome(new URL(location.href)))) return true;
        }
        const requested = policy.source_origin || location.origin;
        const expected = requested.startsWith('http://') && location.origin === requested.replace(/^http:/,'https:')
            ? location.origin : requested;
        const upgraded = expected.startsWith('http://') && target.origin === expected.replace(/^http:/,'https:');
        if (target.origin !== expected && !upgraded) return false;
        if (policy.game_path) {
            const path = decodeURIComponent(target.pathname).replace(/\/+$/,'');
            const tail = path.slice(policy.game_path.length);
            if (!path.startsWith(policy.game_path) || (tail && !/^\/[1-9][0-9]{0,2}$/.test(tail))) return false;
        }
        for (const key of ['url','u','target','redirect','redirect_url','destination']) {
            const value = target.searchParams.get(key);
            if (!value || !/^(https?:|\/)/i.test(value)) continue;
            const next = new URL(value,target);
            if (next.origin !== expected) return false;
            if (policy.game_path && next.pathname.replace(/\/+$/,'') !== policy.game_path &&
                !new RegExp('^' + policy.game_path + '/[1-9][0-9]{0,2}/?$').test(next.pathname)) return false;
        }
        return true;
    }
    if (topLevel && policy.auth_origin && sourceHome(new URL(location.href))) {
        window.addEventListener('message', event => {
            // The supplied header waits for this exact origin. An anonymous SSO
            // check can finish on home; normal ok:true/connect_url messages are
            // handled by the site's own code instead of racing its callback.
            if (event.origin === policy.auth_origin && event.data?.ok === false)
                Promise.resolve(globalThis.__game_stream_session_checked?.()).catch(()=>{});
        });
    }
    const noWindow = () => {stats.windows++; return null;};
    try {
        Object.defineProperty(window, 'open', {configurable: true, get: () => noWindow, set: () => {}});
    } catch (_) {window.open = noWindow;}
    window.focus = () => {};
    window.blur = () => {};
    window.close = () => {};
    window.print = () => {};
    if (policy.provider) {
        // The supplied HTML initializes aclib.runPop. Neutralize that popup API
        // before it installs click handlers; leave player APIs and cookies alone.
        const quiet = () => {};
        let library = {};
        const protect = value => {
            if (!value || !['object','function'].includes(typeof value)) return;
            for (const key of ['runPop','runPopunder']) {
                try {Object.defineProperty(value,key,{configurable:false,get:()=>quiet,set:()=>{}});} catch (_) {}
            }
        };
        protect(library);
        try {Object.defineProperty(window,'aclib',{configurable:false,get:()=>library,
            set(value){if (value && ['object','function'].includes(typeof value)) {protect(value);library=value;}}});} catch (_) {}
    }
    if (globalThis.Notification) {
        try {Notification.requestPermission = () => Promise.resolve('denied');} catch (_) {}
    }
    // Cancel before even a same-site home redirect replaces the selected game.
    // Child frames can still navigate between player/CDN origins.
    if (topLevel && globalThis.navigation && /^https?:$/.test(location.protocol)) {
        navigation.addEventListener('navigate', event => {
            if (!event.cancelable) return;
            try {
                if (!allowedTop(event.destination.url)) {event.preventDefault(); stats.navigations++;}
            } catch (_) {}
        });
    }
    if (topLevel && policy.game_path) {
        for (const method of ['pushState','replaceState']) {
            const original = history[method];
            history[method] = function(state,title,url) {
                if (url != null && !allowedTop(url)) {stats.navigations++; return;}
                return original.apply(this,arguments);
            };
        }
    }
    document.addEventListener('click', event => {
        const link = event.target?.closest?.('a');
        const target = link?.getAttribute('target')?.toLowerCase();
        const namedFrame = target && [...document.querySelectorAll('iframe[name],frame[name]')].some(frame=>frame.name.toLowerCase() === target);
        if (link && (link.hasAttribute('download') || (target && !['_self', '_top', '_parent'].includes(target) && !namedFrame))) {
            // Keep player click handlers running, but suppress new-tab navigation.
            event.preventDefault(); stats.windows++;
        } else if (link && ((topLevel && !namedFrame) || target === '_top')) {
            try {if (!allowedTop(link.href)) {event.preventDefault(); stats.navigations++;}} catch (_) {}
        }
    }, true);
    document.addEventListener('submit', event => {
        const target = event.target?.getAttribute?.('target')?.toLowerCase();
        const namedFrame = target && [...document.querySelectorAll('iframe[name],frame[name]')].some(frame=>frame.name.toLowerCase() === target);
        if (target && !['_self', '_top', '_parent'].includes(target) && !namedFrame) {event.preventDefault(); stats.windows++;}
        else if ((topLevel && !namedFrame) || target === '_top') {
            try {if (!allowedTop(event.target.action)) {event.preventDefault(); stats.navigations++;}} catch (_) {}
        }
    }, true);
    const style = document.createElement('style');
    style.textContent = '.ad-overlay,.ads-overlay,.popunder-overlay,[data-ad-slot],ins.adsbygoogle,' +
        'iframe[id^="google_ads_iframe"]{display:none!important;pointer-events:none!important}';
    const attach = () => {if (!style.isConnected && document.documentElement) document.documentElement.appendChild(style);};
    attach();
    if (!style.isConnected) document.addEventListener('DOMContentLoaded', attach, {once:true});
    // Some popunder scripts use randomly named, transparent links over the
    // player. Ignore ordinary links, watermarks, consent controls and embeds.
    let tidyTimer = null;
    function tidy() {
        tidyTimer = null;
        if (topLevel) for (const meta of document.querySelectorAll('meta[http-equiv]')) {
            if (meta.httpEquiv.toLowerCase() !== 'refresh') continue;
            const target = meta.content.match(/;\s*url\s*=\s*['"]?([^'"]+)/i)?.[1]?.trim();
            try {if (target && !allowedTop(target)) {meta.remove(); stats.navigations++;}} catch (_) {}
        }
        const surfaces = [...document.querySelectorAll('video,iframe')].map(node => node.getBoundingClientRect())
            .filter(rect => rect.width > 1 && rect.height > 1).sort((a,b) => b.width*b.height - a.width*a.height);
        const surface = surfaces[0];
        if (!surface) return;
        for (const link of [...document.querySelectorAll('a[href]')].slice(0,128)) {
            if (link.querySelector('video,iframe')) continue;
            let external = false;
            try {external = new URL(link.href,location.href).origin !== location.origin;} catch (_) {}
            if (!external) continue;
            const rect = link.getBoundingClientRect(), css = getComputedStyle(link);
            if (!['fixed','absolute'].includes(css.position)) continue;
            const covered = Math.max(0,Math.min(rect.right,surface.right)-Math.max(rect.left,surface.left)) *
                            Math.max(0,Math.min(rect.bottom,surface.bottom)-Math.max(rect.top,surface.top));
            const transparent = Number(css.opacity) <= .15 ||
                (!link.textContent.trim() && !link.querySelector('img,canvas,svg') && css.backgroundColor === 'rgba(0, 0, 0, 0)');
            if (transparent && covered >= surface.width*surface.height*.8) link.style.setProperty('pointer-events','none','important');
        }
    }
    function schedule() {if (tidyTimer === null) tidyTimer = setTimeout(tidy,100);}
    new MutationObserver(records => {
        if (records.some(record => [...record.addedNodes].some(node => node.nodeType === 1 &&
            (node.matches('a,video,iframe,meta') || node.querySelector('a,video,iframe,meta'))))) schedule();
    }).observe(document,{childList:true,subtree:true});
    for (const event of ['DOMContentLoaded','loadedmetadata','playing']) document.addEventListener(event,schedule,true);
    schedule();
})();
