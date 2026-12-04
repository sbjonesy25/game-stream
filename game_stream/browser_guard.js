// A source page stays a source page. Native Chromium popup blocking is enabled
// too; the context closes any extra page that still gets created.
(() => {
    if (globalThis.__game_stream_guard) return;
    const stats = globalThis.__game_stream_guard = {windows: 0, navigations: 0};
    const noWindow = () => {stats.windows++; return null;};
    try {
        Object.defineProperty(window, 'open', {configurable: true, get: () => noWindow, set: () => {}});
    } catch (_) {window.open = noWindow;}
    window.focus = () => {};
    window.blur = () => {};
    if (globalThis.Notification) {
        try {Notification.requestPermission = () => Promise.resolve('denied');} catch (_) {}
    }
    // Cancel before a cross-site ad navigation can replace the source document.
    if (globalThis.navigation && /^https?:$/.test(location.protocol)) {
        navigation.addEventListener('navigate', event => {
            if (!event.cancelable) return;
            try {
                const target = new URL(event.destination.url, location.href);
                let external = target.origin !== location.origin;
                for (const key of ['url', 'u', 'target', 'redirect', 'redirect_url', 'destination']) {
                    const value = target.searchParams.get(key);
                    if (value && /^https?:\/\//i.test(value) && new URL(value).origin !== location.origin) external = true;
                }
                if (external) {event.preventDefault(); stats.navigations++;}
            } catch (_) {}
        });
    }
    document.addEventListener('click', event => {
        const link = event.target?.closest?.('a');
        const target = link?.getAttribute('target')?.toLowerCase();
        if (link && (link.hasAttribute('download') || (target && !['_self', '_top', '_parent'].includes(target)))) {
            // Keep player click handlers running, but suppress new-tab navigation.
            event.preventDefault(); stats.windows++;
        }
    }, true);
    document.addEventListener('submit', event => {
        const target = event.target?.getAttribute?.('target')?.toLowerCase();
        if (target && !['_self', '_top', '_parent'].includes(target)) {event.preventDefault(); stats.windows++;}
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
        const surfaces = [...document.querySelectorAll('video,iframe')].map(node => node.getBoundingClientRect())
            .filter(rect => rect.width > 1 && rect.height > 1).sort((a,b) => b.width*b.height - a.width*a.height);
        const surface = surfaces[0];
        if (!surface) return;
        for (const link of [...document.querySelectorAll('a[target]')].slice(0,128)) {
            if (link.querySelector('video,iframe') || ['_self','_top','_parent'].includes(link.target.toLowerCase())) continue;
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
            (node.matches('a,video,iframe') || node.querySelector('a,video,iframe'))))) schedule();
    }).observe(document,{childList:true,subtree:true});
    for (const event of ['DOMContentLoaded','loadedmetadata','playing']) document.addEventListener(event,schedule,true);
    schedule();
})();
