// render_probe: open one page in a hidden, private WebView2 and report the video
// requests it makes (HLS/DASH manifests and media files) as JSON.
//
// The page runs like it would in Edge, so players that build their media address
// in JavaScript or fetch it from an API are covered. Nothing is downloaded here:
// the caller hands the reported addresses to yt-dlp. Popups, downloads, permission
// prompts and click-initiated navigations are refused; no cookies or profile of the
// user are used (InPrivate, caller-provided temporary data folder).
//
// Usage: render_probe.exe --url <http(s) URL> --out <result.json>
//                         --user-data <empty folder> [--timeout <seconds>]

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <shellapi.h>
#include <wrl.h>

#include <algorithm>
#include <cstdio>
#include <cwctype>
#include <set>
#include <string>
#include <vector>

#include "WebView2.h"
#include "WebView2EnvironmentOptions.h"

using Microsoft::WRL::Callback;
using Microsoft::WRL::ComPtr;
using Microsoft::WRL::Make;

namespace {

constexpr UINT_PTR kTick = 1;
constexpr size_t kMaxMedia = 200;
constexpr size_t kMaxFrames = 50;
constexpr size_t kMaxUrl = 16384;

enum class Kind { None, Manifest, File };

constexpr UINT kComplete = WM_APP + 1;
constexpr size_t kMaxCookieLookups = 12;

struct MediaRecord {
    std::wstring url, referer, origin, contentType, source, cookies;
    Kind kind = Kind::None;
};

struct Probe {
    std::wstring url, out, userData;
    ULONGLONG timeoutMs = 25000;

    HWND hwnd = nullptr;
    ComPtr<ICoreWebView2Environment> environment;
    ComPtr<ICoreWebView2Controller> controller;
    ComPtr<ICoreWebView2> webview;
    std::vector<ComPtr<ICoreWebView2Frame>> frameObjects;

    std::vector<MediaRecord> media;
    std::vector<std::wstring> frames;
    std::set<std::wstring> frameSeen;
    std::wstring title, finalUrl, userAgent, error;
    int httpStatus = 0;

    ULONGLONG start = 0, loadedAt = 0, lastMediaAt = 0, collectUntil = 0;
    bool loaded = false, autoplayed = false, finished = false, clickPending = false, collecting = false;
    int clicks = 0, pendingCookies = 0;
    int exitCode = 0;
    const char* status = "ok";
};

Probe g;

std::wstring Take(LPWSTR value) {
    std::wstring result = value ? value : L"";
    CoTaskMemFree(value);
    return result;
}

std::wstring Lower(std::wstring text) {
    std::transform(text.begin(), text.end(), text.begin(), [](wchar_t c) { return static_cast<wchar_t>(std::towlower(c)); });
    return text;
}

bool IsHttp(const std::wstring& url) {
    const std::wstring lower = Lower(url.substr(0, 8));
    return url.size() <= kMaxUrl && (lower.rfind(L"http://", 0) == 0 || lower.rfind(L"https://", 0) == 0);
}

bool EndsWith(const std::wstring& text, const std::wstring& suffix) {
    return text.size() >= suffix.size() && text.compare(text.size() - suffix.size(), suffix.size(), suffix) == 0;
}

Kind Classify(const std::wstring& url, const std::wstring& contentType) {
    std::wstring path = Lower(url.substr(0, url.find_first_of(L"?#")));
    for (const wchar_t* ext : {L".m3u8", L".mpd"})
        if (EndsWith(path, ext)) return Kind::Manifest;
    for (const wchar_t* ext : {L".mp4", L".m4v", L".webm", L".mov", L".mkv"})
        if (EndsWith(path, ext)) return Kind::File;
    const std::wstring type = Lower(contentType);
    if (type.find(L"mpegurl") != std::wstring::npos || type.find(L"dash+xml") != std::wstring::npos)
        return Kind::Manifest;
    // Transport-stream and segment types are pieces of a manifest, not a video.
    if (type.rfind(L"video/", 0) == 0 && type.find(L"mp2t") == std::wstring::npos && type.find(L"segment") == std::wstring::npos)
        return Kind::File;
    return Kind::None;
}

template <typename Headers>
std::wstring Header(Headers* headers, const wchar_t* name) {
    if (!headers) return L"";
    BOOL contains = FALSE;
    if (FAILED(headers->Contains(name, &contains)) || !contains) return L"";
    LPWSTR value = nullptr;
    if (FAILED(headers->GetHeader(name, &value))) return L"";
    return Take(value);
}

void AddMedia(const std::wstring& url, const std::wstring& referer, const std::wstring& origin,
              const std::wstring& contentType, const wchar_t* source) {
    if (!IsHttp(url)) return;
    const Kind kind = Classify(url, contentType);
    if (kind == Kind::None) return;
    for (auto& item : g.media) {
        if (item.url == url) {
            // The committed request (response event) carries headers the early request lacked.
            if (item.referer.empty()) item.referer = referer;
            if (item.origin.empty()) item.origin = origin;
            if (item.contentType.empty()) item.contentType = contentType;
            return;
        }
    }
    if (g.media.size() >= kMaxMedia) return;
    g.media.push_back({url, referer, origin, contentType, source, L"", kind});
    g.lastMediaAt = GetTickCount64();
}

void AddFrame(const std::wstring& url) {
    if (!IsHttp(url) || url == g.url || g.frames.size() >= kMaxFrames || !g.frameSeen.insert(url).second) return;
    g.frames.push_back(url);
}

std::string Utf8(const std::wstring& text) {
    if (text.empty()) return {};
    const int size = WideCharToMultiByte(CP_UTF8, 0, text.data(), static_cast<int>(text.size()), nullptr, 0, nullptr, nullptr);
    std::string result(static_cast<size_t>(size), '\0');
    WideCharToMultiByte(CP_UTF8, 0, text.data(), static_cast<int>(text.size()), result.data(), size, nullptr, nullptr);
    return result;
}

std::string Json(const std::wstring& text) {
    std::string result = "\"";
    for (unsigned char c : Utf8(text)) {
        switch (c) {
            case '"': result += "\\\""; break;
            case '\\': result += "\\\\"; break;
            case '\n': result += "\\n"; break;
            case '\r': result += "\\r"; break;
            case '\t': result += "\\t"; break;
            default:
                if (c < 0x20) {
                    char escaped[8];
                    sprintf_s(escaped, "\\u%04x", c);
                    result += escaped;
                } else {
                    result += static_cast<char>(c);
                }
        }
    }
    return result + "\"";
}

void WriteResult(const char* status) {
    std::string json = "{\"v\":1,\"status\":\"";
    json += status;
    json += "\",\"error\":" + Json(g.error);
    json += ",\"http_status\":" + std::to_string(g.httpStatus);
    json += ",\"title\":" + Json(g.title.substr(0, 300));
    json += ",\"final_url\":" + Json(g.finalUrl);
    json += ",\"user_agent\":" + Json(g.userAgent);
    json += ",\"frames\":[";
    for (size_t i = 0; i < g.frames.size(); ++i) json += (i ? "," : "") + Json(g.frames[i]);
    json += "],\"media\":[";
    for (size_t i = 0; i < g.media.size(); ++i) {
        const auto& m = g.media[i];
        json += i ? ",{" : "{";
        json += "\"url\":" + Json(m.url) + ",\"referer\":" + Json(m.referer) + ",\"origin\":" + Json(m.origin);
        json += ",\"content_type\":" + Json(m.contentType) + ",\"source\":" + Json(m.source);
        json += ",\"cookies\":" + Json(m.cookies);
        json += std::string(",\"kind\":\"") + (m.kind == Kind::Manifest ? "manifest" : "file") + "\"}";
    }
    json += "]}\n";
    const std::wstring temporary = g.out + L".tmp";
    HANDLE file = CreateFileW(temporary.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) return;
    DWORD written = 0;
    const BOOL ok = WriteFile(file, json.data(), static_cast<DWORD>(json.size()), &written, nullptr);
    CloseHandle(file);
    if (ok && written == json.size()) MoveFileExW(temporary.c_str(), g.out.c_str(), MOVEFILE_REPLACE_EXISTING);
}

void Complete(const char* status, int exitCode) {
    if (g.finished) return;
    g.finished = true;
    g.collecting = false;
    g.exitCode = exitCode;
    if (g.webview) {
        LPWSTR value = nullptr;
        if (SUCCEEDED(g.webview->get_DocumentTitle(&value))) g.title = Take(value);
        value = nullptr;
        if (SUCCEEDED(g.webview->get_Source(&value))) g.finalUrl = Take(value);
    }
    WriteResult(status);
    if (g.hwnd) KillTimer(g.hwnd, kTick);
    if (g.controller) g.controller->Close();
    g.frameObjects.clear();
    g.webview.Reset();
    g.controller.Reset();
    g.environment.Reset();
    if (g.hwnd) DestroyWindow(g.hwnd);
    else PostQuitMessage(exitCode);
}

// Cookies this private session received for a media address (e.g. a CDN
// cookie set by the page); the caller needs them to repeat the request.
void CollectCookies() {
    ComPtr<ICoreWebView2_2> webview2;
    ComPtr<ICoreWebView2CookieManager> manager;
    if (!g.webview || FAILED(g.webview.As(&webview2)) || FAILED(webview2->get_CookieManager(&manager))) return;
    const size_t count = std::min(g.media.size(), kMaxCookieLookups);
    for (size_t index = 0; index < count; ++index) {
        const HRESULT hr = manager->GetCookies(g.media[index].url.c_str(), Callback<ICoreWebView2GetCookiesCompletedHandler>(
            [index](HRESULT result, ICoreWebView2CookieList* list) -> HRESULT {
                UINT size = 0;
                if (!g.finished && SUCCEEDED(result) && list && SUCCEEDED(list->get_Count(&size))) {
                    std::wstring header;
                    for (UINT i = 0; i < size && i < 50; ++i) {
                        ComPtr<ICoreWebView2Cookie> cookie;
                        LPWSTR name = nullptr, value = nullptr;
                        if (FAILED(list->GetValueAtIndex(i, &cookie)) || FAILED(cookie->get_Name(&name))) continue;
                        cookie->get_Value(&value);
                        header += (header.empty() ? L"" : L"; ") + Take(name) + L"=" + Take(value);
                    }
                    if (header.size() <= 8192) g.media[index].cookies = header;
                }
                if (--g.pendingCookies <= 0 && g.hwnd) PostMessageW(g.hwnd, kComplete, 0, 0);
                return S_OK;
            }).Get());
        if (SUCCEEDED(hr)) ++g.pendingCookies;
    }
}

// Ends the probe; with media found, first waits (at most 2 s) for their cookies.
void Finish(const char* status, int exitCode) {
    if (g.finished || g.collecting) return;
    g.status = status;
    g.exitCode = exitCode;
    if (!g.media.empty()) {
        g.collecting = true;
        g.collectUntil = GetTickCount64() + 2000;
        CollectCookies();
        if (g.pendingCookies > 0) return;
    }
    Complete(status, exitCode);
}

void Fail(const std::wstring& error, int exitCode) {
    g.error = error;
    Complete("error", exitCode);
}

std::wstring Hex(HRESULT hr) {
    wchar_t text[16];
    swprintf_s(text, L"0x%08lx", static_cast<unsigned long>(hr));
    return text;
}

// Muted autoplay for players that wait for a play() call.
constexpr wchar_t kAutoplay[] =
    L"(()=>{for(const v of document.querySelectorAll('video')){try{v.muted=true;const p=v.play();"
    L"if(p&&p.catch)p.catch(()=>{});}catch(e){}}})();";

// The largest visible player-like element, scrolled into view; returns [x,y] of its centre.
constexpr wchar_t kTarget[] =
    L"(()=>{const els=[...document.querySelectorAll('video,iframe,[class*=\"player\" i],[id*=\"player\" i]')];"
    L"let best=null,area=0;for(const e of els){const r=e.getBoundingClientRect();const a=r.width*r.height;"
    L"if(a>area){area=a;best=e;}}if(!best||area<2500)return null;best.scrollIntoView({block:'center',inline:'center'});"
    L"const r=best.getBoundingClientRect(),w=innerWidth,h=innerHeight;const l=Math.max(r.left,0),t=Math.max(r.top,0),"
    L"rr=Math.min(r.right,w),b=Math.min(r.bottom,h);if(rr-l<10||b-t<10)return null;"
    L"return [Math.round((l+rr)/2),Math.round((t+b)/2)];})();";

void Autoplay() {
    g.webview->ExecuteScript(kAutoplay, nullptr);
    for (auto& frame : g.frameObjects) {
        ComPtr<ICoreWebView2Frame2> frame2;
        if (SUCCEEDED(frame.As(&frame2))) frame2->ExecuteScript(kAutoplay, nullptr);
    }
}

void MouseEvent(const wchar_t* type, int x, int y) {
    wchar_t params[160];
    swprintf_s(params, L"{\"type\":\"%s\",\"x\":%d,\"y\":%d,\"button\":\"left\",\"clickCount\":1}", type, x, y);
    g.webview->CallDevToolsProtocolMethod(L"Input.dispatchMouseEvent", params, nullptr);
}

// A trusted click on the player, for players that load their source on the first click.
void ClickPlayer() {
    g.clickPending = true;
    g.webview->ExecuteScript(kTarget, Callback<ICoreWebView2ExecuteScriptCompletedHandler>(
        [](HRESULT hr, LPCWSTR result) -> HRESULT {
            g.clickPending = false;
            int x = 0, y = 0;
            if (g.finished || FAILED(hr) || !result || swscanf_s(result, L"[%d,%d]", &x, &y) != 2) return S_OK;
            MouseEvent(L"mouseMoved", x, y);
            MouseEvent(L"mousePressed", x, y);
            MouseEvent(L"mouseReleased", x, y);
            return S_OK;
        }).Get());
}

bool HasManifest() {
    return std::any_of(g.media.begin(), g.media.end(), [](const MediaRecord& m) { return m.kind == Kind::Manifest; });
}

void Tick() {
    if (g.finished) return;
    const ULONGLONG now = GetTickCount64();
    if (g.collecting) {
        if (now >= g.collectUntil) Complete(g.status, g.exitCode);
        return;
    }
    if (now - g.start > g.timeoutMs) {
        Finish("timeout", 0);
        return;
    }
    if (!g.loaded || !g.webview) return;
    const ULONGLONG since = now - g.loadedAt;
    if (!g.autoplayed && since >= 1000) {
        g.autoplayed = true;
        Autoplay();
    }
    if (!HasManifest() && !g.clickPending && g.clicks < 2 && since >= 3500ULL + 3000ULL * g.clicks) {
        ++g.clicks;
        ClickPlayer();
    }
    if (!g.media.empty() && since >= 2500 && now - g.lastMediaAt >= 2500 && (HasManifest() || g.clicks >= 2)) {
        Finish("ok", 0);
        return;
    }
    if (g.media.empty() && g.clicks >= 2 && since >= 3500ULL + 3000ULL * 2 + 3000ULL) Finish("ok", 0);
}

void Configure() {
    ComPtr<ICoreWebView2Settings> settings;
    if (SUCCEEDED(g.webview->get_Settings(&settings))) {
        settings->put_AreDefaultContextMenusEnabled(FALSE);
        settings->put_AreDefaultScriptDialogsEnabled(FALSE);
        settings->put_IsStatusBarEnabled(FALSE);
        settings->put_IsZoomControlEnabled(FALSE);
        settings->put_IsWebMessageEnabled(FALSE);
        ComPtr<ICoreWebView2Settings2> settings2;
        if (SUCCEEDED(settings.As(&settings2))) {
            LPWSTR agent = nullptr;
            if (SUCCEEDED(settings2->get_UserAgent(&agent))) g.userAgent = Take(agent);
        }
        ComPtr<ICoreWebView2Settings3> settings3;
        if (SUCCEEDED(settings.As(&settings3))) settings3->put_AreBrowserAcceleratorKeysEnabled(FALSE);
        ComPtr<ICoreWebView2Settings4> settings4;
        if (SUCCEEDED(settings.As(&settings4))) {
            settings4->put_IsPasswordAutosaveEnabled(FALSE);
            settings4->put_IsGeneralAutofillEnabled(FALSE);
        }
    }
    ComPtr<ICoreWebView2_8> webview8;
    if (SUCCEEDED(g.webview.As(&webview8))) webview8->put_IsMuted(TRUE);

    EventRegistrationToken token{};
    g.webview->add_NewWindowRequested(Callback<ICoreWebView2NewWindowRequestedEventHandler>(
        [](ICoreWebView2*, ICoreWebView2NewWindowRequestedEventArgs* args) -> HRESULT {
            args->put_Handled(TRUE);  // No popups; no new window is created.
            return S_OK;
        }).Get(), &token);
    g.webview->add_PermissionRequested(Callback<ICoreWebView2PermissionRequestedEventHandler>(
        [](ICoreWebView2*, ICoreWebView2PermissionRequestedEventArgs* args) -> HRESULT {
            args->put_State(COREWEBVIEW2_PERMISSION_STATE_DENY);
            return S_OK;
        }).Get(), &token);
    ComPtr<ICoreWebView2_4> webview4;
    if (SUCCEEDED(g.webview.As(&webview4))) {
        webview4->add_DownloadStarting(Callback<ICoreWebView2DownloadStartingEventHandler>(
            [](ICoreWebView2*, ICoreWebView2DownloadStartingEventArgs* args) -> HRESULT {
                args->put_Cancel(TRUE);
                return S_OK;
            }).Get(), &token);
        webview4->add_FrameCreated(Callback<ICoreWebView2FrameCreatedEventHandler>(
            [](ICoreWebView2*, ICoreWebView2FrameCreatedEventArgs* args) -> HRESULT {
                ComPtr<ICoreWebView2Frame> frame;
                if (SUCCEEDED(args->get_Frame(&frame)) && g.frameObjects.size() < kMaxFrames) g.frameObjects.push_back(frame);
                return S_OK;
            }).Get(), &token);
    }
    g.webview->add_NavigationStarting(Callback<ICoreWebView2NavigationStartingEventHandler>(
        [](ICoreWebView2*, ICoreWebView2NavigationStartingEventArgs* args) -> HRESULT {
            LPWSTR uri = nullptr;
            args->get_Uri(&uri);
            const std::wstring target = Take(uri);
            BOOL user = FALSE;
            args->get_IsUserInitiated(&user);
            // Only web pages; and a click on an advert must not take the page away.
            if (!IsHttp(target) || (g.loaded && user)) args->put_Cancel(TRUE);
            return S_OK;
        }).Get(), &token);
    g.webview->add_FrameNavigationStarting(Callback<ICoreWebView2NavigationStartingEventHandler>(
        [](ICoreWebView2*, ICoreWebView2NavigationStartingEventArgs* args) -> HRESULT {
            LPWSTR uri = nullptr;
            args->get_Uri(&uri);
            AddFrame(Take(uri));
            return S_OK;
        }).Get(), &token);
    g.webview->add_NavigationCompleted(Callback<ICoreWebView2NavigationCompletedEventHandler>(
        [](ICoreWebView2*, ICoreWebView2NavigationCompletedEventArgs* args) -> HRESULT {
            BOOL success = FALSE;
            args->get_IsSuccess(&success);
            ComPtr<ICoreWebView2NavigationCompletedEventArgs2> args2;
            int status = 0;
            if (SUCCEEDED(args->QueryInterface(IID_PPV_ARGS(&args2)))) args2->get_HttpStatusCode(&status);
            if (!g.loaded && (!success || status >= 400) && g.media.empty()) {
                g.httpStatus = status;
                COREWEBVIEW2_WEB_ERROR_STATUS web = COREWEBVIEW2_WEB_ERROR_STATUS_UNKNOWN;
                args->get_WebErrorStatus(&web);
                Fail(status >= 400 ? L"http_error" : L"navigation_failed:" + std::to_wstring(static_cast<int>(web)), 5);
                return S_OK;
            }
            g.loaded = true;
            g.loadedAt = GetTickCount64();
            g.autoplayed = false;
            return S_OK;
        }).Get(), &token);

    ComPtr<ICoreWebView2_2> webview2;
    if (SUCCEEDED(g.webview.As(&webview2))) {
        // The committed request includes headers the network stack added (Referer, Origin).
        webview2->add_WebResourceResponseReceived(Callback<ICoreWebView2WebResourceResponseReceivedEventHandler>(
            [](ICoreWebView2*, ICoreWebView2WebResourceResponseReceivedEventArgs* args) -> HRESULT {
                ComPtr<ICoreWebView2WebResourceRequest> request;
                ComPtr<ICoreWebView2WebResourceResponseView> response;
                if (FAILED(args->get_Request(&request)) || FAILED(args->get_Response(&response))) return S_OK;
                int status = 0;
                response->get_StatusCode(&status);
                if (status < 200 || status >= 400) return S_OK;
                LPWSTR uri = nullptr;
                request->get_Uri(&uri);
                ComPtr<ICoreWebView2HttpRequestHeaders> requestHeaders;
                request->get_Headers(&requestHeaders);
                ComPtr<ICoreWebView2HttpResponseHeaders> responseHeaders;
                response->get_Headers(&responseHeaders);
                AddMedia(Take(uri), Header(requestHeaders.Get(), L"Referer"), Header(requestHeaders.Get(), L"Origin"),
                         Header(responseHeaders.Get(), L"Content-Type"), L"response");
                return S_OK;
            }).Get(), &token);
    }
    // Requests from every frame, including cross-origin iframes and workers.
    ComPtr<ICoreWebView2_22> webview22;
    if (SUCCEEDED(g.webview.As(&webview22))) {
        webview22->AddWebResourceRequestedFilterWithRequestSourceKinds(
            L"*", COREWEBVIEW2_WEB_RESOURCE_CONTEXT_ALL, COREWEBVIEW2_WEB_RESOURCE_REQUEST_SOURCE_KINDS_ALL);
    } else {
        g.webview->AddWebResourceRequestedFilter(L"*", COREWEBVIEW2_WEB_RESOURCE_CONTEXT_ALL);
    }
    g.webview->add_WebResourceRequested(Callback<ICoreWebView2WebResourceRequestedEventHandler>(
        [](ICoreWebView2*, ICoreWebView2WebResourceRequestedEventArgs* args) -> HRESULT {
            ComPtr<ICoreWebView2WebResourceRequest> request;
            if (FAILED(args->get_Request(&request))) return S_OK;
            LPWSTR uri = nullptr;
            request->get_Uri(&uri);
            ComPtr<ICoreWebView2HttpRequestHeaders> headers;
            request->get_Headers(&headers);
            AddMedia(Take(uri), Header(headers.Get(), L"Referer"), Header(headers.Get(), L"Origin"), L"", L"request");
            return S_OK;
        }).Get(), &token);
}

HRESULT OnController(HRESULT hr, ICoreWebView2Controller* controller) {
    if (g.finished) return S_OK;
    if (FAILED(hr) || !controller) {
        Fail(L"controller:" + Hex(hr), 4);
        return S_OK;
    }
    g.controller = controller;
    g.controller->get_CoreWebView2(&g.webview);
    RECT bounds{};
    GetClientRect(g.hwnd, &bounds);
    g.controller->put_Bounds(bounds);
    g.controller->put_IsVisible(TRUE);
    Configure();
    const HRESULT navigated = g.webview->Navigate(g.url.c_str());
    if (FAILED(navigated)) Fail(L"navigate:" + Hex(navigated), 4);
    return S_OK;
}

HRESULT OnEnvironment(HRESULT hr, ICoreWebView2Environment* environment) {
    if (g.finished) return S_OK;
    if (FAILED(hr) || !environment) {
        Fail(hr == HRESULT_FROM_WIN32(ERROR_FILE_NOT_FOUND) ? L"runtime_missing" : L"environment:" + Hex(hr),
             hr == HRESULT_FROM_WIN32(ERROR_FILE_NOT_FOUND) ? 2 : 4);
        return S_OK;
    }
    g.environment = environment;
    auto handler = Callback<ICoreWebView2CreateCoreWebView2ControllerCompletedHandler>(OnController);
    ComPtr<ICoreWebView2Environment10> environment10;
    ComPtr<ICoreWebView2ControllerOptions> options;
    if (SUCCEEDED(g.environment.As(&environment10)) &&
        SUCCEEDED(environment10->CreateCoreWebView2ControllerOptions(&options))) {
        options->put_IsInPrivateModeEnabled(TRUE);
        return environment10->CreateCoreWebView2ControllerWithOptions(g.hwnd, options.Get(), handler.Get());
    }
    return g.environment->CreateCoreWebView2Controller(g.hwnd, handler.Get());
}

LRESULT CALLBACK WindowProc(HWND hwnd, UINT message, WPARAM wParam, LPARAM lParam) {
    switch (message) {
        case WM_TIMER:
            if (wParam == kTick) Tick();
            return 0;
        case kComplete:
            Complete(g.status, g.exitCode);
            return 0;
        case WM_CLOSE:
            Complete("cancelled", 1);
            return 0;
        case WM_DESTROY:
            g.hwnd = nullptr;
            PostQuitMessage(g.exitCode);
            return 0;
        default:
            return DefWindowProcW(hwnd, message, wParam, lParam);
    }
}

bool ParseArguments() {
    int count = 0;
    LPWSTR* argv = CommandLineToArgvW(GetCommandLineW(), &count);
    if (!argv) return false;
    for (int i = 1; i + 1 < count; i += 2) {
        const std::wstring name = argv[i], value = argv[i + 1];
        if (name == L"--url") g.url = value;
        else if (name == L"--out") g.out = value;
        else if (name == L"--user-data") g.userData = value;
        else if (name == L"--timeout") g.timeoutMs = std::clamp<ULONGLONG>(_wtoi(value.c_str()), 5, 120) * 1000ULL;
    }
    LocalFree(argv);
    return IsHttp(g.url) && !g.out.empty() && !g.userData.empty();
}

}  // namespace

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE, PWSTR, int) {
    if (!ParseArguments()) return 3;
    g.start = GetTickCount64();
    // The browser processes WebView2 starts join this job and end with the probe,
    // also when the caller kills the probe (cancel or time limit). Never closed here.
    if (HANDLE job = CreateJobObjectW(nullptr, nullptr)) {
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits{};
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        if (!SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof(limits)) ||
            !AssignProcessToJobObject(job, GetCurrentProcess())) {
            CloseHandle(job);
        }
    }
    if (FAILED(CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED))) return 4;

    WNDCLASSEXW windowClass{sizeof(windowClass)};
    windowClass.lpfnWndProc = WindowProc;
    windowClass.hInstance = instance;
    windowClass.lpszClassName = L"VideoDownloaderRenderProbe";
    RegisterClassExW(&windowClass);
    // A normal-sized page that the user never sees: off-screen, no taskbar entry, never focused.
    g.hwnd = CreateWindowExW(WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE, windowClass.lpszClassName, L"VideoDownloader",
                             WS_POPUP, -32000, -32000, 1280, 720, nullptr, nullptr, instance, nullptr);
    if (!g.hwnd) return 4;
    ShowWindow(g.hwnd, SW_SHOWNOACTIVATE);
    SetTimer(g.hwnd, kTick, 250, nullptr);

    auto options = Make<CoreWebView2EnvironmentOptions>();
    // Run the page as if visible and allow muted autoplay; never use the Windows account.
    options->put_AdditionalBrowserArguments(
        L"--autoplay-policy=no-user-gesture-required --mute-audio "
        L"--disable-features=CalculateNativeWinOcclusion --disable-background-timer-throttling "
        L"--disable-backgrounding-occluded-windows --disable-renderer-backgrounding --no-first-run");
    options->put_AllowSingleSignOnUsingOSPrimaryAccount(FALSE);
    options->put_Language(L"ko-KR");
    const HRESULT created = CreateCoreWebView2EnvironmentWithOptions(
        nullptr, g.userData.c_str(), options.Get(),
        Callback<ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler>(OnEnvironment).Get());
    if (FAILED(created)) {
        Fail(created == HRESULT_FROM_WIN32(ERROR_FILE_NOT_FOUND) ? L"runtime_missing" : L"environment:" + Hex(created),
             created == HRESULT_FROM_WIN32(ERROR_FILE_NOT_FOUND) ? 2 : 4);
    }

    MSG message;
    while (GetMessageW(&message, nullptr, 0, 0) > 0) {
        TranslateMessage(&message);
        DispatchMessageW(&message);
    }
    CoUninitialize();
    return g.exitCode;
}
