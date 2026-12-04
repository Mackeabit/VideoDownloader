# Extraction routes and site coverage

The application contains no site-specific code, host list or per-site adapter. Every URL goes through the same four routes, in this order, and a later route runs only when the earlier ones could not read the page (extraction-phase failures). Once media transfer has started, the job never switches routes.

1. **Native (`native`)** — yt-dlp picks the extractor that matches the URL (YouTube, Vimeo and the other sites yt-dlp supports).
2. **Generic (`generic`)** — yt-dlp's generic extractor: direct media files, HLS/DASH manifests, HTML5 `<video>`, known embeds.
3. **Page discovery (`discovered`)** — `src/video_downloader/discovery.py` reads the page itself and up to six iframes (two levels deep). It collects addresses of HLS/DASH manifests and media files from `<video>`/`<source>` tags, `og:video` metadata and inline scripts, including JSON-escaped addresses such as `https:\/\/…/master.m3u8`. Each address is handed back to yt-dlp with the page or player that referenced it as `Referer`, exactly as if the user had pasted it. Manifests are tried before files, and at most four addresses per page are tried. Embedded player pages found in iframes are offered last, so a native extractor can handle them.
4. **Browser analysis (`rendered`)** — runs only when the three routes above found nothing usable. `native/render_probe` (a small C++ helper, `render_probe.exe`) opens the page in a hidden Microsoft Edge WebView2 and lets its JavaScript run, like a normal visit. It records the HLS/DASH manifests and video files the page and all of its frames request (including frames and players created by JavaScript and addresses fetched from an API), with the Referer, Origin and User-Agent of that request and the cookies the page set for it. If the player waits for a click, the helper starts muted playback and clicks the largest player once or twice. Each recorded address goes to yt-dlp with those headers and host-only cookies; addresses already tried by page discovery are skipped, and at most four are tried.

The hidden browser is private and passive: InPrivate mode with a new, empty profile in a temporary folder that is deleted afterwards (`%LOCALAPPDATA%\VideoDownloaderApp\render`), no Windows-account single sign-on, no password or form autofill, muted, off-screen, popups/new windows, downloads and permission prompts refused, and navigation away after a click cancelled. It never reads the user's Edge/Chrome profile or cookies. The helper runs in its own Windows job object, so its browser processes end with it, also on cancel or time limit (25 s page time). The Microsoft Edge WebView2 Runtime is part of Windows 11 and current Windows 10; when it is missing, this route is skipped with a message and the earlier failure is reported.

Page discovery is bounded: pages larger than 3 MiB are truncated, redirects are followed at most five times, proxies from the environment are ignored, and addresses on private networks (loopback, LAN, link-local) are dropped unless the pasted page itself is on one. It sends no cookies and runs no JavaScript.

Known limits:

- Browser analysis finds what the page requests within its time limit. Players that need several interactions, a consent dialog, a captcha or a login before they request media are not covered, and addresses bound to the browser's TLS session or IP may still be refused to yt-dlp.
- Login, cookies, DRM, live streams and playlists are not supported.
- When a quality cap is set and yt-dlp reports that every known format is above it, the job stops with a settings error instead of falling through to page discovery, which would see the same media without its height.
- A discovered address is a guess. On a page with several videos (for example related-video previews) the first manifest or file in the page is used.
- Silent videos are accepted when the source does not advertise an audio track. When the source advertises audio, the finished file must contain it.

## Verification

Automated tests cover the discovery parser (iframes, escaped addresses, ordering, private-network filtering, depth and cycle limits) and the full route against a loopback server with real yt-dlp and FFmpeg: an iframe player whose JSON configuration points to a Referer-protected HLS manifest is found, downloaded, merged and decoded, and the support probe reports the same route. A second loopback fixture creates its player iframe in JavaScript, sets a cookie and fetches its manifest from a path that requires both that cookie and the player as Referer; the real WebView2 helper finds it and yt-dlp downloads every segment through the `rendered` route. Unit tests cover the helper's result parsing, candidate order, private-network filtering, cancel, time limit and removal of temporary profiles; the package acceptance (`--verify-package`) repeats the browser route inside the frozen build.

Earlier releases recorded live checks against two public samples: YouTube `jNQXAC9IVRw` (native, 320×240) and the W3C Sintel trailer `https://media.w3.org/2010/05/sintel/trailer.mp4` (generic, 854×480). These are single observations, not a guarantee of current site support.
