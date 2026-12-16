// bambu-bridge: a small separate process that loads Bambu Lab's closed network plug-in
// (bambu_networking.dll on Windows, libbambu_networking.dylib on macOS) and exposes a LAN-only, read-only subset of it to the app as
// JSON lines over stdin/stdout. Design: Book/20-设计/D-DEV-001 (engine repo), section 11.
//
// Why a separate process: the plug-in exports take std::string / std::map / std::function by
// value (MSVC C++ ABI, see OrcaSlicer src/slic3r/Utils/BBLNetworkPlugin.hpp), which C# cannot
// call. This file is built with MSVC /MD (release CRT) like OrcaSlicer on Windows, and with Apple
// clang + libc++ on macOS (the plug-in's dylib links /usr/lib/libc++.1.dylib), so the std types
// match. A plug-in crash only ends this process.
//
// macOS: the library is opened with dlopen(RTLD_LAZY) and its exports found with dlsym, as
// OrcaSlicer does (BBLNetworkPlugin.cpp:165, :375). Built by build-bambu-bridge.sh.
//
// Scope (owner 2026-11-22): LAN only, phase 1 read-only. No cloud login, binding, cloud
// headers, country code, upload or print. The only messages this process ever publishes to a
// printer are the two fixed read requests OrcaSlicer sends right after a LAN connect
// (DeviceManager.cpp command_request_push_all / command_get_version). There is deliberately no
// generic "send" command: the app cannot make this process publish anything else.
//
// Protocol: one JSON object per line on stdin: {"id":<n>,"cmd":"<name>", ...flat fields}.
// Replies: {"id":<n>,"ok":true|false, ...}. Unsolicited events: {"event":"<name>", ...}.
// The access code is only ever read from stdin; it is never echoed, logged or put on the
// command line.
//
// CLI: bambu-bridge[.exe] --probe <path to bambu_networking*.dll | libbambu_networking*.dylib>
//   loads the library and calls only bambu_network_get_version, prints one JSON line, exits.

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <shellapi.h>
#else
#include <dlfcn.h>
#include <csignal>
#endif

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <deque>
#include <functional>
#include <iostream>
#include <map>
#include <mutex>
#include <string>
#include <thread>

namespace {

// ---- plug-in types (copied from OrcaSlicer v2.5.0 src/slic3r/Utils/bambu_networking.hpp:120-136) ----
typedef std::function<void(std::string topic_str)> OnPrinterConnectedFn;
typedef std::function<void(int status, std::string dev_id, std::string msg)> OnLocalConnectedFn;
typedef std::function<void(int return_code, int reason_code)> OnServerConnectedFn;
typedef std::function<void(std::string dev_id, std::string msg)> OnMessageFn;
typedef std::function<void(unsigned http_code, std::string http_body)> OnHttpErrorFn;
typedef std::function<std::string()> GetCountryCodeFn;
typedef std::function<void(std::string topic)> GetSubscribeFailureFn;
typedef std::function<void(std::string dev_info_json_str)> OnMsgArrivedFn;
typedef std::function<void(std::function<void()>)> QueueOnMainFn;

// ---- function pointer types (OrcaSlicer v2.5.0 BBLNetworkPlugin.hpp:25-113) ----
typedef bool (*func_check_debug_consistent)(bool is_debug);
typedef std::string (*func_get_version)(void);
typedef void* (*func_create_agent)(std::string log_dir);
typedef int (*func_destroy_agent)(void* agent);
typedef int (*func_set_config_dir)(void* agent, std::string config_dir);
typedef int (*func_set_cert_file)(void* agent, std::string folder, std::string filename);
typedef int (*func_start)(void* agent);
typedef int (*func_set_on_ssdp_msg_fn)(void* agent, OnMsgArrivedFn fn);
typedef int (*func_set_on_printer_connected_fn)(void* agent, OnPrinterConnectedFn fn);
typedef int (*func_set_on_server_connected_fn)(void* agent, OnServerConnectedFn fn);
typedef int (*func_set_on_http_error_fn)(void* agent, OnHttpErrorFn fn);
typedef int (*func_set_get_country_code_fn)(void* agent, GetCountryCodeFn fn);
typedef int (*func_set_on_subscribe_failure_fn)(void* agent, GetSubscribeFailureFn fn);
typedef int (*func_set_on_message_fn)(void* agent, OnMessageFn fn);
typedef int (*func_set_on_local_connect_fn)(void* agent, OnLocalConnectedFn fn);
typedef int (*func_set_on_local_message_fn)(void* agent, OnMessageFn fn);
typedef int (*func_set_queue_on_main_fn)(void* agent, QueueOnMainFn fn);
typedef int (*func_connect_printer)(void* agent, std::string dev_id, std::string dev_ip, std::string username,
                                    std::string password, bool use_ssl);
typedef int (*func_disconnect_printer)(void* agent);
typedef int (*func_send_message_to_printer)(void* agent, std::string dev_id, std::string json_str, int qos, int flag);
typedef int (*func_send_message_to_printer_legacy)(void* agent, std::string dev_id, std::string json_str, int qos);
typedef bool (*func_start_discovery)(void* agent, bool start, bool sending);
typedef int (*func_track_enable)(void* agent, bool enable);

// ---- version -> ABI table (OrcaSlicer v2.5.0 bambu_networking.hpp:412-492, AppConfig.hpp:62-66) ----
enum class Abi { Unsupported, Legacy, V0203, Current };
// BAMBU_NETWORK_AGENT_VERSION_LEGACY differs per platform (OrcaSlicer v2.5.0 AppConfig.hpp:62-66).
#ifdef _WIN32
const char* const kLegacyVersion = "01.10.01.09";
#else
const char* const kLegacyVersion = "01.10.01.01";
#endif

const char* abi_name(Abi a) {
    switch (a) {
    case Abi::Legacy: return "legacy";
    case Abi::V0203: return "02.03.00";
    case Abi::Current: return "02.08.04";
    default: return "unsupported";
    }
}

// Same rule as network_plugin_abi(): exact match, or same AA.BB.CC series for non-legacy rows;
// legacy matches only exactly.
Abi abi_for_version(const std::string& v) {
    if (v == kLegacyVersion) return Abi::Legacy;
    const std::string series = v.size() >= 8 ? v.substr(0, 8) : v;
    if (series == "02.08.04") return Abi::Current;
    if (series == "02.03.00") return Abi::V0203;
    return Abi::Unsupported;
}

// ---- minimal JSON (flat objects of string / number / bool) ----
std::string json_escape(const std::string& s) {
    std::string o;
    o.reserve(s.size() + 8);
    for (unsigned char c : s) {
        switch (c) {
        case '"': o += "\\\""; break;
        case '\\': o += "\\\\"; break;
        case '\n': o += "\\n"; break;
        case '\r': o += "\\r"; break;
        case '\t': o += "\\t"; break;
        default:
            if (c < 0x20) {
                char buf[8];
                snprintf(buf, sizeof(buf), "\\u%04x", c);
                o += buf;
            } else {
                o += static_cast<char>(c);
            }
        }
    }
    return o;
}

void append_utf8(std::string& out, unsigned cp) {
    if (cp < 0x80) out += static_cast<char>(cp);
    else if (cp < 0x800) { out += static_cast<char>(0xC0 | (cp >> 6)); out += static_cast<char>(0x80 | (cp & 0x3F)); }
    else { out += static_cast<char>(0xE0 | (cp >> 12)); out += static_cast<char>(0x80 | ((cp >> 6) & 0x3F)); out += static_cast<char>(0x80 | (cp & 0x3F)); }
}

// Parses {"k":"v","n":1,"b":true}. Values are kept as text (strings unescaped). Nested
// objects/arrays are not part of the protocol and make the parse fail.
bool parse_flat_json(const std::string& s, std::map<std::string, std::string>& out) {
    size_t i = 0;
    auto ws = [&] { while (i < s.size() && (s[i] == ' ' || s[i] == '\t' || s[i] == '\r' || s[i] == '\n')) ++i; };
    auto str = [&](std::string& r) -> bool {
        if (i >= s.size() || s[i] != '"') return false;
        ++i;
        while (i < s.size() && s[i] != '"') {
            char c = s[i++];
            if (c != '\\') { r += c; continue; }
            if (i >= s.size()) return false;
            char e = s[i++];
            switch (e) {
            case 'n': r += '\n'; break;
            case 'r': r += '\r'; break;
            case 't': r += '\t'; break;
            case 'b': r += '\b'; break;
            case 'f': r += '\f'; break;
            case 'u': {
                if (i + 4 > s.size()) return false;
                unsigned cp = std::stoul(s.substr(i, 4), nullptr, 16);
                i += 4;
                if (cp >= 0xD800 && cp <= 0xDBFF && i + 6 <= s.size() && s[i] == '\\' && s[i + 1] == 'u') {
                    unsigned lo = std::stoul(s.substr(i + 2, 4), nullptr, 16);
                    i += 6;
                    cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                    r += static_cast<char>(0xF0 | (cp >> 18));
                    r += static_cast<char>(0x80 | ((cp >> 12) & 0x3F));
                    r += static_cast<char>(0x80 | ((cp >> 6) & 0x3F));
                    r += static_cast<char>(0x80 | (cp & 0x3F));
                } else {
                    append_utf8(r, cp);
                }
                break;
            }
            default: r += e;
            }
        }
        if (i >= s.size()) return false;
        ++i;
        return true;
    };
    try {
        ws();
        if (i >= s.size() || s[i] != '{') return false;
        ++i;
        ws();
        if (i < s.size() && s[i] == '}') return true;
        for (;;) {
            ws();
            std::string k, v;
            if (!str(k)) return false;
            ws();
            if (i >= s.size() || s[i] != ':') return false;
            ++i;
            ws();
            if (i < s.size() && s[i] == '"') {
                if (!str(v)) return false;
            } else {
                size_t st = i;
                while (i < s.size() && s[i] != ',' && s[i] != '}' && s[i] != ' ') ++i;
                v = s.substr(st, i - st);
                if (v.empty() || v[0] == '{' || v[0] == '[') return false;
            }
            out[k] = v;
            ws();
            if (i < s.size() && s[i] == ',') { ++i; continue; }
            if (i < s.size() && s[i] == '}') return true;
            return false;
        }
    } catch (...) {
        return false;
    }
}

#ifdef _WIN32
std::wstring widen(const std::string& u8) {
    if (u8.empty()) return std::wstring();
    int n = MultiByteToWideChar(CP_UTF8, 0, u8.data(), static_cast<int>(u8.size()), nullptr, 0);
    std::wstring w(n, L'\0');
    MultiByteToWideChar(CP_UTF8, 0, u8.data(), static_cast<int>(u8.size()), w.data(), n);
    return w;
}
#endif

// ---- output ----
std::mutex g_out_mutex;
void emit(const std::string& line) {
    std::lock_guard<std::mutex> lock(g_out_mutex);
    fwrite(line.data(), 1, line.size(), stdout);
    fputc('\n', stdout);
    fflush(stdout);
}

std::string reply_head(const std::string& id, bool ok) {
    return std::string("{\"id\":") + (id.empty() ? "0" : id) + ",\"ok\":" + (ok ? "true" : "false");
}
void reply_error(const std::string& id, const std::string& code, const std::string& detail = std::string()) {
    emit(reply_head(id, false) + ",\"error\":\"" + json_escape(code) + "\",\"detail\":\"" + json_escape(detail) + "\"}");
}

// ---- library loading ----
#ifdef _WIN32
typedef HMODULE LibHandle;
// Dependencies (live555, agora ...) are resolved from the plug-in's own folder only:
// LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR puts the DLL's folder first; nothing is copied anywhere.
// On failure err is the Win32 error code.
LibHandle load_plugin(const std::string& path, std::string& err) {
    SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_DEFAULT_DIRS);
    HMODULE h = LoadLibraryExW(widen(path).c_str(), nullptr,
                               LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS);
    err = h ? std::string() : std::to_string(GetLastError());
    return h;
}

template <typename T> T fn(LibHandle h, const char* name) { return reinterpret_cast<T>(GetProcAddress(h, name)); }

// The probe's error field: {"win32":<code>} as before.
std::string load_error_field(const std::string& err) { return ",\"win32\":" + (err.empty() ? std::string("0") : err); }
#else
typedef void* LibHandle;
// As OrcaSlicer on macOS (BBLNetworkPlugin.cpp:165): dlopen with RTLD_LAZY. The 02.08.04 macOS
// library links only system libraries and frameworks (otool -L), so no search path is set.
// On failure err is dlerror()'s text.
LibHandle load_plugin(const std::string& path, std::string& err) {
    void* h = dlopen(path.c_str(), RTLD_LAZY);
    if (h) {
        err.clear();
    } else {
        const char* e = dlerror();
        err = e ? e : "unknown dlopen error";
    }
    return h;
}

template <typename T> T fn(LibHandle h, const char* name) { return reinterpret_cast<T>(dlsym(h, name)); }

std::string load_error_field(const std::string& err) { return ",\"dlerror\":\"" + json_escape(err) + "\""; }
#endif

// Probe: get_version only. No agent is created, no other export is called.
std::string probe_json(const std::string& path) {
    std::string err;
    LibHandle h = load_plugin(path, err);
    if (!h)
        return std::string("{\"ok\":false,\"error\":\"load_failed\"") + load_error_field(err) + "}";
    auto get_version = fn<func_get_version>(h, "bambu_network_get_version");
    const bool has_consistent = fn<func_check_debug_consistent>(h, "bambu_network_check_debug_consistent") != nullptr;
    const bool has_connect = fn<func_connect_printer>(h, "bambu_network_connect_printer") != nullptr;
    const bool has_discovery = fn<func_start_discovery>(h, "bambu_network_start_discovery") != nullptr;
    if (!get_version)
        return "{\"ok\":false,\"error\":\"no_get_version\"}";
    std::string v = get_version();
    Abi abi = abi_for_version(v);
    return std::string("{\"ok\":true,\"version\":\"") + json_escape(v) + "\",\"abi\":\"" + abi_name(abi) +
           "\",\"supported\":" + (abi == Abi::Unsupported ? "false" : "true") +
           ",\"has_check_debug_consistent\":" + (has_consistent ? "true" : "false") +
           ",\"has_connect_printer\":" + (has_connect ? "true" : "false") +
           ",\"has_start_discovery\":" + (has_discovery ? "true" : "false") + "}";
}

// ---- main-thread queue (the plug-in posts work through set_queue_on_main_fn) ----
std::mutex g_q_mutex;
std::condition_variable g_q_cv;
std::deque<std::function<void()>> g_queue;
std::atomic<bool> g_stop{false};

void queue_worker() {
    for (;;) {
        std::function<void()> f;
        {
            std::unique_lock<std::mutex> lock(g_q_mutex);
            g_q_cv.wait(lock, [] { return g_stop.load() || !g_queue.empty(); });
            if (g_queue.empty()) return;
            f = std::move(g_queue.front());
            g_queue.pop_front();
        }
        try { if (f) f(); } catch (...) {}
    }
}

struct Plugin {
    LibHandle module = nullptr;
    void* agent = nullptr;
    Abi abi = Abi::Unsupported;
    std::string version;
    func_destroy_agent destroy_agent = nullptr;
    func_connect_printer connect_printer = nullptr;
    func_disconnect_printer disconnect_printer = nullptr;
    func_send_message_to_printer send_to_printer = nullptr;
    func_send_message_to_printer_legacy send_to_printer_legacy = nullptr;
    func_start_discovery start_discovery = nullptr;
    std::string connected_dev; // dev_id of the current LAN connection ("" = none)
    long long seq = 20000;     // MQTT sequence_id for the two fixed read requests
    std::chrono::steady_clock::time_point last_pushall{};
};
Plugin g;
std::mutex g_dev_mutex; // guards g.connected_dev, g.seq, g.last_pushall (plug-in threads + stdin thread)

std::string connected_dev() { std::lock_guard<std::mutex> l(g_dev_mutex); return g.connected_dev; }
void set_connected_dev(const std::string& d) { std::lock_guard<std::mutex> l(g_dev_mutex); g.connected_dev = d; }

int publish_fixed(const std::string& dev, const std::string& json, int qos) {
    if (!g.agent) return -1;
    if (g.abi == Abi::Legacy)
        return g.send_to_printer_legacy ? g.send_to_printer_legacy(g.agent, dev, json, qos) : -1;
    return g.send_to_printer ? g.send_to_printer(g.agent, dev, json, qos, 0) : -1;
}

// The two read requests OrcaSlicer sends after a LAN connect (DeviceManager.cpp:1400-1445).
int request_pushall(const std::string& dev) {
    std::string j;
    {
        std::lock_guard<std::mutex> l(g_dev_mutex);
        j = "{\"pushing\":{\"sequence_id\":\"" + std::to_string(g.seq++) +
            "\",\"command\":\"pushall\",\"version\":1,\"push_target\":1}}";
        g.last_pushall = std::chrono::steady_clock::now();
    }
    return publish_fixed(dev, j, 0);
}
int request_version(const std::string& dev) {
    std::string j;
    {
        std::lock_guard<std::mutex> l(g_dev_mutex);
        j = "{\"info\":{\"sequence_id\":\"" + std::to_string(g.seq++) + "\",\"command\":\"get_version\"}}";
    }
    return publish_fixed(dev, j, 1);
}

void cmd_init(const std::string& id, std::map<std::string, std::string>& a) {
    if (g.agent) { reply_error(id, "already_initialised"); return; }
    std::string err;
    LibHandle h = load_plugin(a["plugin"], err);
    if (!h) { reply_error(id, "load_failed", err); return; }
    auto get_version = fn<func_get_version>(h, "bambu_network_get_version");
    if (!get_version) { reply_error(id, "no_get_version"); return; }
    // OrcaSlicer checks debug/release consistency before trusting the version (BBLNetworkPlugin.cpp:262-282).
    auto consistent = fn<func_check_debug_consistent>(h, "bambu_network_check_debug_consistent");
    if (consistent && !consistent(false)) { reply_error(id, "inconsistent_library"); return; }
    g.version = get_version();
    g.abi = abi_for_version(g.version);
    if (g.abi == Abi::Unsupported) { reply_error(id, "unsupported_version", g.version); return; }

    auto create_agent = fn<func_create_agent>(h, "bambu_network_create_agent");
    auto set_config_dir = fn<func_set_config_dir>(h, "bambu_network_set_config_dir");
    auto set_cert_file = fn<func_set_cert_file>(h, "bambu_network_set_cert_file");
    auto start = fn<func_start>(h, "bambu_network_start");
    auto track_enable = fn<func_track_enable>(h, "bambu_network_track_enable");
    auto set_on_ssdp = fn<func_set_on_ssdp_msg_fn>(h, "bambu_network_set_on_ssdp_msg_fn");
    auto set_on_local_connect = fn<func_set_on_local_connect_fn>(h, "bambu_network_set_on_local_connect_fn");
    auto set_on_local_message = fn<func_set_on_local_message_fn>(h, "bambu_network_set_on_local_message_fn");
    auto set_queue_on_main = fn<func_set_queue_on_main_fn>(h, "bambu_network_set_queue_on_main_fn");
    auto set_on_printer_connected = fn<func_set_on_printer_connected_fn>(h, "bambu_network_set_on_printer_connected_fn");
    auto set_on_server_connected = fn<func_set_on_server_connected_fn>(h, "bambu_network_set_on_server_connected_fn");
    auto set_on_http_error = fn<func_set_on_http_error_fn>(h, "bambu_network_set_on_http_error_fn");
    auto set_get_country_code = fn<func_set_get_country_code_fn>(h, "bambu_network_set_get_country_code_fn");
    auto set_on_subscribe_failure = fn<func_set_on_subscribe_failure_fn>(h, "bambu_network_set_on_subscribe_failure_fn");
    auto set_on_message = fn<func_set_on_message_fn>(h, "bambu_network_set_on_message_fn");
    auto set_on_user_message = fn<func_set_on_message_fn>(h, "bambu_network_set_on_user_message_fn");
    g.destroy_agent = fn<func_destroy_agent>(h, "bambu_network_destroy_agent");
    g.connect_printer = fn<func_connect_printer>(h, "bambu_network_connect_printer");
    g.disconnect_printer = fn<func_disconnect_printer>(h, "bambu_network_disconnect_printer");
    g.start_discovery = fn<func_start_discovery>(h, "bambu_network_start_discovery");
    if (g.abi == Abi::Legacy)
        g.send_to_printer_legacy = fn<func_send_message_to_printer_legacy>(h, "bambu_network_send_message_to_printer");
    else
        g.send_to_printer = fn<func_send_message_to_printer>(h, "bambu_network_send_message_to_printer");
    if (!create_agent || !set_config_dir || !set_cert_file || !start || !set_on_ssdp || !set_on_local_connect ||
        !set_on_local_message || !set_queue_on_main || !g.connect_printer || !g.disconnect_printer || !g.start_discovery ||
        !(g.send_to_printer || g.send_to_printer_legacy)) {
        reply_error(id, "missing_export");
        return;
    }
    g.module = h;

    // Initialisation: the LAN subset of OrcaSlicer's sequence (GUI_App.cpp:4221-4240). Skipped
    // on purpose: init_log, set_country_code, set_extra_http_header, track_remove_files,
    // connect_server and every login / bind / subscribe call (D-DEV-001 11.3).
    g.agent = create_agent(a["configDir"]);
    if (!g.agent) { reply_error(id, "create_agent_failed"); return; }
    set_config_dir(g.agent, a["configDir"]);
    set_cert_file(g.agent, a["certDir"], "slicer_base64.cer");

    // LAN callbacks. The cloud ones get no-op handlers only so the plug-in never calls an
    // empty std::function (bad_function_call); setting them enables nothing.
    set_queue_on_main(g.agent, [](std::function<void()> f) {
        { std::lock_guard<std::mutex> lock(g_q_mutex); g_queue.push_back(std::move(f)); }
        g_q_cv.notify_one();
    });
    set_on_ssdp(g.agent, [](std::string json) {
        emit("{\"event\":\"ssdp\",\"json\":\"" + json_escape(json) + "\"}");
    });
    set_on_local_connect(g.agent, [](int status, std::string dev_id, std::string msg) {
        emit("{\"event\":\"local_connect\",\"status\":" + std::to_string(status) + ",\"dev\":\"" + json_escape(dev_id) +
             "\",\"msg\":\"" + json_escape(msg) + "\"}");
        if (status == 0) {
            // Same as OrcaSlicer after a LAN connect: full status push + firmware versions. Like OrcaSlicer (CallAfter,
            // GUI_App.cpp:2420) the requests are not sent from inside the plug-in's callback but from our queue thread.
            set_connected_dev(dev_id);
            {
                std::lock_guard<std::mutex> lock(g_q_mutex);
                g_queue.push_back([dev_id] {
                    if (connected_dev() != dev_id) return;
                    request_pushall(dev_id);
                    request_version(dev_id);
                });
            }
            g_q_cv.notify_one();
        } else if (dev_id == connected_dev()) {
            set_connected_dev(std::string());
        }
    });
    set_on_local_message(g.agent, [](std::string dev_id, std::string msg) {
        emit("{\"event\":\"message\",\"dev\":\"" + json_escape(dev_id) + "\",\"json\":\"" + json_escape(msg) + "\"}");
    });
    if (set_on_printer_connected) set_on_printer_connected(g.agent, [](std::string) {});
    if (set_on_server_connected) set_on_server_connected(g.agent, [](int, int) {});
    if (set_on_http_error) set_on_http_error(g.agent, [](unsigned, std::string) {});
    if (set_get_country_code) set_get_country_code(g.agent, [] { return std::string(); });
    if (set_on_subscribe_failure) set_on_subscribe_failure(g.agent, [](std::string) {});
    if (set_on_message) set_on_message(g.agent, [](std::string, std::string) {});
    if (set_on_user_message) set_on_user_message(g.agent, [](std::string, std::string) {});

    // Telemetry off before start(), as OrcaSlicer does (GUI_App.cpp:4234-4238).
    if (track_enable) track_enable(g.agent, false);
    start(g.agent);
    emit(reply_head(id, true) + ",\"version\":\"" + json_escape(g.version) + "\",\"abi\":\"" + abi_name(g.abi) + "\"}");
}

void shutdown_plugin() {
    if (g.agent) {
        if (!connected_dev().empty() && g.disconnect_printer) g.disconnect_printer(g.agent);
        // Stop discovery before destroying the agent (BBLNetworkPlugin.cpp destroy_agent).
        if (g.start_discovery) g.start_discovery(g.agent, false, false);
        if (g.destroy_agent) g.destroy_agent(g.agent);
        g.agent = nullptr;
    }
}

void handle(const std::string& line) {
    std::map<std::string, std::string> a;
    if (!parse_flat_json(line, a)) { reply_error("0", "bad_json"); return; }
    const std::string id = a.count("id") ? a["id"] : "0";
    for (char c : id) if (c < '0' || c > '9') { reply_error("0", "bad_id"); return; }
    const std::string cmd = a["cmd"];
    if (cmd == "probe") {
        emit(reply_head(id, true) + ",\"probe\":" + probe_json(a["plugin"]) + "}");
    } else if (cmd == "init") {
        cmd_init(id, a);
    } else if (cmd != "discover" && cmd != "connect" && cmd != "disconnect" && cmd != "refresh") {
        reply_error(id, "unknown_command", cmd);
    } else if (!g.agent) {
        reply_error(id, "not_initialised");
    } else if (cmd == "discover") {
        bool on = a["on"] == "true";
        bool r = g.start_discovery(g.agent, on, false);
        emit(reply_head(id, true) + ",\"result\":" + (r ? "true" : "false") + "}");
    } else if (cmd == "connect") {
        const std::string dev = a["dev"], ip = a["ip"], code = a["code"];
        if (dev.empty() || ip.empty() || code.empty()) { reply_error(id, "missing_argument"); return; }
        if (!connected_dev().empty()) g.disconnect_printer(g.agent);
        set_connected_dev(std::string());
        // LAN MQTT user is "bblp" (BBLPrinterAgent.hpp:41); TLS on, as OrcaSlicer's release build.
        int r = g.connect_printer(g.agent, dev, ip, "bblp", code, true);
        emit(reply_head(id, r == 0) + ",\"result\":" + std::to_string(r) + "}");
    } else if (cmd == "disconnect") {
        int r = g.disconnect_printer(g.agent);
        set_connected_dev(std::string());
        emit(reply_head(id, true) + ",\"result\":" + std::to_string(r) + "}");
    } else if (cmd == "refresh") {
        // Re-request the full status. Same minimum spacing idea as OrcaSlicer's REQUEST_PUSH_MIN_TIME.
        const std::string dev = connected_dev();
        if (dev.empty()) { reply_error(id, "not_connected"); return; }
        std::chrono::steady_clock::duration since;
        { std::lock_guard<std::mutex> l(g_dev_mutex); since = std::chrono::steady_clock::now() - g.last_pushall; }
        if (since < std::chrono::seconds(5)) { reply_error(id, "too_soon"); return; }
        int r = request_pushall(dev);
        emit(reply_head(id, r == 0) + ",\"result\":" + std::to_string(r) + "}");
    }
}

} // namespace

int main(int argc, char** argv) {
    if (argc == 3 && std::string(argv[1]) == "--probe") {
        std::string path = argv[2];
#ifdef _WIN32
        // argv is ANSI; re-read the wide command line for non-ASCII paths.
        int wargc = 0;
        LPWSTR* wargv = CommandLineToArgvW(GetCommandLineW(), &wargc);
        if (wargv && wargc == 3) {
            int n = WideCharToMultiByte(CP_UTF8, 0, wargv[2], -1, nullptr, 0, nullptr, nullptr);
            std::string u8(n > 0 ? n - 1 : 0, '\0');
            WideCharToMultiByte(CP_UTF8, 0, wargv[2], -1, u8.data(), n, nullptr, nullptr);
            path = u8;
        }
        if (wargv) LocalFree(wargv);
#endif
        emit(probe_json(path));
        return 0;
    }
    if (argc != 1) {
        fprintf(stderr, "usage: bambu-bridge [--probe <network plug-in library>]\n");
        return 2;
    }
#ifndef _WIN32
    // When the app goes away mid-write, end through stdin EOF instead of SIGPIPE.
    std::signal(SIGPIPE, SIG_IGN);
#endif
    std::thread worker(queue_worker);
    emit("{\"event\":\"ready\",\"protocol\":1}");
    std::string line;
    while (std::getline(std::cin, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty()) continue;
        std::map<std::string, std::string> peek;
        if (parse_flat_json(line, peek) && peek["cmd"] == "shutdown") {
            shutdown_plugin();
            std::string sid = peek.count("id") ? peek["id"] : "0";
            for (char c : sid) if (c < '0' || c > '9') { sid = "0"; break; }
            emit(reply_head(sid, true) + "}");
            break;
        }
        try { handle(line); } catch (...) { reply_error("0", "exception"); }
    }
    shutdown_plugin();
    g_stop = true;
    g_q_cv.notify_all();
    worker.join();
    return 0;
}
