// Prefer the visible main video over small background/ad videos in a frame.
(() => {
    globalThis.__game_stream_primary_video = () => {
        const videos = [...document.querySelectorAll('video')].filter(video => {
            const rect = video.getBoundingClientRect(), css = getComputedStyle(video);
            return rect.width > 0 && rect.height > 0 && css.visibility !== 'hidden' && css.display !== 'none';
        });
        videos.sort((a, b) => {
            const x = a.getBoundingClientRect(), y = b.getBoundingClientRect();
            return y.width * y.height - x.width * x.height;
        });
        return videos[0] || null;
    };
    globalThis.__game_stream_media_state = () => {
        const video = globalThis.__game_stream_primary_video();
        return {has_video: !!video, paused: !video || video.paused,
                playing: !!video && !video.paused && !video.ended && video.readyState >= 2,
                blocked_windows: globalThis.__game_stream_guard?.windows || 0,
                blocked_redirects: globalThis.__game_stream_guard?.navigations || 0};
    };
})();
