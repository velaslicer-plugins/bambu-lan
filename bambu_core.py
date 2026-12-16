"""Bambu LAN plugin: the parts that do not talk to the app (no slicer import), tested on their own (tests/test_bambu_core.py).

Ported from OrcaSlicer 2.5.0: the plug-in series table and locator (bambu_networking.hpp, BBLNetworkPlugin.cpp), the
download exactly as Orca (GUI_App.cpp get_plugin_url / download_plugin / install_plugin), the SSDP message
(DevManager.cpp on_machine_alive) and the status merge of P1 deltas (MachineObject::parse_json). The bridge process is
bridge/bambu_bridge.cpp (JSON lines on stdin / stdout).

Platforms: Windows (win-x64) and macOS (macos-arm64). The per-platform names follow OrcaSlicer 2.5.0: the library is
bambu_networking_<series>.dll / libbambu_networking_<series>.dylib (BBLNetworkPlugin.cpp:113-118, 135-139), the data folder
is %APPDATA% / ~/Library/Application Support, the download asks with X-BBL-OS-Type windows / macos (GUI_App.cpp:1456-1464).
"""

import hashlib
import json
import os
import stat
import subprocess
import sys
import threading
import time
import zipfile

WINDOWS, MACOS = "windows", "macos"
PLATFORM = MACOS if sys.platform == "darwin" else WINDOWS

LIBRARY_NAME = "bambu_networking"
LATEST_SERIES = "02.08.04"          # the series OrcaSlicer 2.5.0 installs (is_latest row)
V0203_SERIES = "02.03.00"
# BAMBU_NETWORK_AGENT_VERSION_LEGACY (upstream AppConfig.hpp:62-66, per platform); exact match only.
LEGACY_VERSIONS = {WINDOWS: "01.10.01.09", MACOS: "01.10.01.01"}
LEGACY_VERSION = LEGACY_VERSIONS[PLATFORM]

CURRENT, V0203, LEGACY, UNSUPPORTED = "Current", "V0203", "Legacy", "Unsupported"

API_BASE = "https://api.bambulab.com/v1/iot-service/api/slicer/resource"
ALLOWED_HOST_SUFFIXES = (".bblmw.com", ".bambulab.com", ".bambulab.cn")
SOURCE_FILE = "source.json"

ORCA, OWN, STUDIO = "OrcaSlicer", "OwnDownload", "BambuStudio"

# Model codes of the dev_type field (upstream resources/profiles/BBL/machine/*.json "model_id").
MODELS = {
    "BL-P001": "X1 Carbon", "BL-P002": "X1", "C13": "X1E", "C11": "P1P", "C12": "P1S", "N1": "A1 mini", "N2S": "A1",
    "N6": "X2D", "N7": "P2S", "N9": "A2L", "O1C2": "H2C", "O1D": "H2D", "O1E": "H2D Pro", "O1S": "H2S",
}


def model_name(code):
    for key, name in MODELS.items():
        if key.lower() == (code or "").lower():
            return name
    return code or ""


# ---------------------------------------------------------------- series table


def series(version):
    """AA.BB.CC of a version (legacy keeps its full string), as upstream network_plugin_series."""
    return version if version == LEGACY_VERSION or len(version) < 8 else version[:8]


def abi_for(version):
    if not version or not str(version).strip():
        return UNSUPPORTED
    if version == LEGACY_VERSION:
        return LEGACY
    return {LATEST_SERIES: CURRENT, V0203_SERIES: V0203}.get(series(version), UNSUPPORTED)


def _lib_prefix(plat):
    return ("lib" if plat == MACOS else "") + LIBRARY_NAME


def _lib_ext(plat):
    return ".dylib" if plat == MACOS else ".dll"


def versioned_file_name(series_name, plat=PLATFORM):
    """The name upstream gives the installed library: bambu_networking_<series>.dll / libbambu_networking_<series>.dylib."""
    return _lib_prefix(plat) + "_" + series_name + _lib_ext(plat)


def bare_file_name(plat=PLATFORM):
    """The library's name in Bambu's zip and in Bambu Studio's folder: bambu_networking.dll / libbambu_networking.dylib."""
    return _lib_prefix(plat) + _lib_ext(plat)


def default_appdata(plat=PLATFORM):
    """The folder holding OrcaSlicer's and Bambu Studio's data folders (their data_dir() parent)."""
    if plat == MACOS:
        return os.path.join(os.path.expanduser("~"), "Library", "Application Support")
    return os.environ.get("APPDATA", "")


def download_os_type(plat=PLATFORM):
    """X-BBL-OS-Type of the download requests (upstream GUI_App.cpp:1456-1464; win-x64 only, so never windows_arm)."""
    return MACOS if plat == MACOS else WINDOWS


def bridge_file_name(plat=PLATFORM):
    return "bambu-bridge" if plat == MACOS else "bambu-bridge.exe"


def ensure_executable(path):
    """Zip extraction can lose the execute bit (POSIX only): set u+x / g+x / o+x again when it is missing. True when the file
    can be executed afterwards."""
    if os.name == "nt":
        return os.path.isfile(path)
    try:
        if not os.access(path, os.X_OK):
            mode = os.stat(path).st_mode
            os.chmod(path, mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    except OSError:
        return False
    return os.access(path, os.X_OK)


# ---------------------------------------------------------------- locator


def read_orca_configured_version(conf_path):
    """network_plugin_version from OrcaSlicer.conf (JSON followed by a "# MD5 checksum" line), or None."""
    try:
        with open(conf_path, encoding="utf-8") as f:
            text = f.read()
        end = text.rfind("}")
        if end < 0:
            return None
        return _find_string(json.loads(text[:end + 1]), "network_plugin_version")
    except (OSError, ValueError):
        return None


def _find_string(node, key):
    if isinstance(node, dict):
        for name, value in node.items():
            if name == key and isinstance(value, str):
                return value
            found = _find_string(value, key)
            if found is not None:
                return found
    return None


def candidates(appdata, own_folder, plat=PLATFORM):
    """Plug-in copies in this order: OrcaSlicer's own install (the configured series first), our download,
    Bambu Studio's (usable only when its get_version is a supported series). Other apps' folders are only read."""
    found = []
    orca = os.path.join(appdata or "", "OrcaSlicer", "plugins")
    if appdata and os.path.isdir(orca):
        configured = read_orca_configured_version(os.path.join(appdata, "OrcaSlicer", "OrcaSlicer.conf"))
        files = []
        prefix, ext = _lib_prefix(plat) + "_", _lib_ext(plat)
        for name in os.listdir(orca):
            if not (name.lower().startswith(prefix.lower()) and name.lower().endswith(ext)):
                continue
            version = name[len(prefix):-len(ext)]
            if abi_for(version) != UNSUPPORTED:
                files.append((os.path.join(orca, name), version))
        files.sort(key=lambda f: f[1], reverse=True)
        files.sort(key=lambda f: series(f[1]) == LATEST_SERIES, reverse=True)
        files.sort(key=lambda f: configured is not None and series(f[1]) == series(configured), reverse=True)
        found.extend((ORCA, path) for path, _ in files)
    own = os.path.join(own_folder, versioned_file_name(LATEST_SERIES, plat))
    if os.path.isfile(own):
        found.append((OWN, own))
    studio = os.path.join(appdata or "", "BambuStudio", "plugins", bare_file_name(plat))
    if appdata and os.path.isfile(studio):
        found.append((STUDIO, studio))
    return found


def probe_all(found, probe_version):
    """Probes in order until the first usable copy: [{"source", "path", "version", "abi", "error", "usable"}]."""
    probes = []
    for source, path in found:
        version, error = probe_version(path)
        abi = abi_for(version) if error is None else UNSUPPORTED
        probes.append({"source": source, "path": path, "version": version, "abi": abi, "error": error,
                       "usable": error is None and abi != UNSUPPORTED})
        if probes[-1]["usable"]:
            break
    return probes


# ---------------------------------------------------------------- download


def query_uri(series_name=LATEST_SERIES):
    """The query upstream builds: the series of the version plus ".00" (get_plugin_url)."""
    return API_BASE + "?slicer/plugins/cloud=" + series_name + ".00"


def is_allowed_download(url):
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    host = ("." + (parts.hostname or "")).lower()
    return parts.scheme == "https" and any(host.endswith(s) for s in ALLOWED_HOST_SUFFIXES)


def parse_resource(body):
    """(url, version) of the API reply (upstream takes the last plug-in resource), or (None, None)."""
    try:
        root = json.loads(body)
    except ValueError:
        return None, None
    if not isinstance(root, dict) or root.get("message") != "success" or not isinstance(root.get("resources"), list):
        return None, None
    url = version = None
    for r in root["resources"]:
        if not isinstance(r, dict):
            continue
        if isinstance(r.get("type"), str) and r["type"] != "slicer/plugins/cloud":
            continue
        if isinstance(r.get("url"), str) and r["url"]:
            url, version = r["url"], r.get("version") if isinstance(r.get("version"), str) else None
    return url, version


class PluginError(Exception):
    """A download or install step failed: kind is io, protocol or unsupported."""

    def __init__(self, kind, detail):
        super().__init__(detail)
        self.kind = kind
        self.detail = detail


def _skipped_framework_entry(name):
    """macOS zip: entries inside a top-level <Name>.framework/ folder (Agora frameworks of the camera library BambuSource).
    The LAN bridge never loads them (libbambu_networking.dylib links only system libraries), so they are not extracted."""
    head, sep, _ = name.partition("/")
    return bool(sep) and head.endswith(".framework") and "\\" not in name and ".." not in name and not name.startswith("/")


def extract_flat_libraries(zip_path, target, plat=PLATFORM):
    """Extracts only flat library entries: *.dll (Windows zip: bambu_networking.dll, BambuSource.dll and their libraries) or
    *.dylib (macOS zip: libbambu_networking.dylib, libBambuSource.dylib, liblive555.dylib; its *.framework folders are
    skipped). Anything else, or a symbolic link, is refused."""
    ext = _lib_ext(plat)
    bare = bare_file_name(plat)
    has_library = False
    with zipfile.ZipFile(zip_path) as z:
        for entry in z.infolist():
            name = entry.filename
            if plat == MACOS and _skipped_framework_entry(name):
                continue
            if name.endswith("/"):
                continue
            if "/" in name or "\\" in name or ".." in name or not name.lower().endswith(ext):
                raise PluginError("protocol", "Unexpected entry in the plug-in package: " + name)
            if stat.S_ISLNK(entry.external_attr >> 16):
                raise PluginError("protocol", "Unexpected link in the plug-in package: " + name)
            path = os.path.join(target, name)
            if os.path.exists(path):
                raise PluginError("protocol", "The plug-in package holds " + name + " twice.")
            with z.open(entry) as src, open(path, "xb") as dst:
                while True:
                    chunk = src.read(81920)
                    if not chunk:
                        break
                    dst.write(chunk)
            if name.lower() == bare.lower():
                has_library = True
    if not has_library:
        raise PluginError("protocol", "The plug-in package has no " + bare + ".")


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def install_download(zip_path, url, own_folder, probe_version, plat=PLATFORM):
    """Install step of a downloaded zip: extract the flat libraries into a staging folder, name the library
    bambu_networking_02.08.04.dll / libbambu_networking_02.08.04.dylib, probe it (get_version only) and only then replace the
    earlier copy. Returns the library."""
    import shutil
    staging = own_folder + ".staging"
    try:
        digest = sha256_of(zip_path)
        if os.path.isdir(staging):
            shutil.rmtree(staging)
        os.makedirs(staging)
        extract_flat_libraries(zip_path, staging, plat)
        library = os.path.join(staging, versioned_file_name(LATEST_SERIES, plat))
        os.replace(os.path.join(staging, bare_file_name(plat)), library)
        version, error = probe_version(library)
        if error is not None:
            raise PluginError("io", "The downloaded plug-in does not load: " + error)
        if abi_for(version) != CURRENT:
            raise PluginError("unsupported", "The downloaded plug-in reports version " + str(version) + ".")
        source = {"version": version, "series": LATEST_SERIES, "url": url, "zipSha256": digest, "query": query_uri(),
                  "downloadedUtc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        with open(os.path.join(staging, SOURCE_FILE), "w", encoding="utf-8") as f:
            json.dump(source, f, indent=2)
        if os.path.isdir(own_folder):
            shutil.rmtree(own_folder)
        os.replace(staging, own_folder)
        return os.path.join(own_folder, versioned_file_name(LATEST_SERIES, plat))
    except zipfile.BadZipFile as ex:
        raise PluginError("io", "Not a valid zip file: %s" % ex)
    except OSError as ex:
        raise PluginError("io", str(ex))
    finally:
        if os.path.isdir(staging):
            shutil.rmtree(staging, ignore_errors=True)


# ---------------------------------------------------------------- discovery and status


def parse_ssdp(text):
    """A printer of one SSDP message of the plug-in: dict with serial, name, ip, model_code, model, firmware, connect_type,
    bind_state, signal; None without dev_id / dev_ip."""
    try:
        o = json.loads(text)
    except ValueError:
        return None
    if not isinstance(o, dict):
        return None

    def s(key):
        v = o.get(key)
        return v if isinstance(v, str) else ""
    serial, ip = s("dev_id"), s("dev_ip")
    if not serial or not ip:
        return None
    return {"serial": serial, "name": s("dev_name") or serial, "ip": ip, "model_code": s("dev_type"), "model": model_name(s("dev_type")),
            "firmware": s("dev_version") or None, "connect_type": s("connect_type"), "bind_state": s("bind_state"),
            "signal": s("dev_signal") or None, "lan_only": s("connect_type").lower() == "lan"}


def _str(n):
    if n is None or isinstance(n, (dict, list)):
        return None
    if isinstance(n, str):
        return n
    if isinstance(n, bool):
        return "true" if n else "false"
    return json.dumps(n)


def _num(n):
    if isinstance(n, bool):
        return None
    if isinstance(n, (int, float)):
        return float(n)
    if isinstance(n, str):
        try:
            return float(n)
        except ValueError:
            return None
    return None


def _int(n):
    d = _num(n)
    return int(d) if d is not None and -2 ** 31 <= d <= 2 ** 31 - 1 else None


def _is_id_list(a):
    return len(a) > 0 and all(isinstance(e, dict) and e.get("id") is not None for e in a)


def merge(target, delta):
    """Merges a report into the accumulated object: objects per key, arrays of objects with an "id" per id."""
    for key, value in delta.items():
        old = target.get(key)
        if isinstance(value, dict) and isinstance(old, dict):
            merge(old, value)
        elif isinstance(value, list) and isinstance(old, list) and _is_id_list(value) and _is_id_list(old):
            for item in value:
                match = next((o for o in old if json.dumps(o["id"]) == json.dumps(item["id"])), None)
                if match is None:
                    old.append(json.loads(json.dumps(item)))
                else:
                    merge(match, item)
        else:
            target[key] = json.loads(json.dumps(value))


class StatusAccumulator:
    """P1-series printers send only changed fields after the first full push: each "print" report is merged."""

    def __init__(self):
        self.print = {}
        self.firmware = None
        self.current = None

    def apply(self, text):
        """True when the report changed the status."""
        try:
            root = json.loads(text)
        except ValueError:
            return False
        if not isinstance(root, dict):
            return False
        changed = False
        if isinstance(root.get("print"), dict):
            merge(self.print, root["print"])
            changed = True
        info = root.get("info")
        if isinstance(info, dict) and isinstance(info.get("module"), list):
            for m in info["module"]:
                if isinstance(m, dict) and _str(m.get("name")) == "ota" and _str(m.get("sw_ver")):
                    self.firmware = _str(m.get("sw_ver"))
                    changed = True
        if changed:
            self.current = self.build()
        return changed

    @staticmethod
    def _tray(unit, t):
        color = _str(t.get("tray_color"))
        remain = _int(t.get("remain"))
        return {"unit": unit, "slot": _int(t.get("id")) or 0, "type": _str(t.get("tray_type")) or None,
                "name": _str(t.get("tray_sub_brands")) or None, "color": ("#" + color[:6]) if color and len(color) >= 6 else None,
                "remain": remain if remain is not None and remain >= 0 else None}

    def build(self):
        p = self.print
        units = []
        ams = p.get("ams") if isinstance(p.get("ams"), dict) else {}
        for unit in ams.get("ams") or []:
            if not isinstance(unit, dict):
                continue
            uid = _int(unit.get("id"))
            uid = len(units) if uid is None else uid
            trays = [self._tray(uid, t) for t in unit.get("tray") or [] if isinstance(t, dict)]
            trays.sort(key=lambda t: t["slot"])
            units.append({"id": uid, "humidity": _str(unit.get("humidity")), "temp": _num(unit.get("temp")), "trays": trays})
        units.sort(key=lambda u: u["id"])
        active = _int(ams.get("tray_now")) if ams else None
        external = None
        if isinstance(p.get("vt_tray"), dict):
            external = self._tray(-1, p["vt_tray"])
            external["slot"] = 0
        job = _str(p.get("subtask_name")) or _str(p.get("gcode_file"))
        return {
            "nozzle": _num(p.get("nozzle_temper")), "nozzle_target": _num(p.get("nozzle_target_temper")),
            "bed": _num(p.get("bed_temper")), "bed_target": _num(p.get("bed_target_temper")), "chamber": _num(p.get("chamber_temper")),
            "state": _str(p.get("gcode_state")), "percent": _int(p.get("mc_percent")), "remaining_minutes": _int(p.get("mc_remaining_time")),
            "layer": _int(p.get("layer_num")), "layers": _int(p.get("total_layer_num")), "job": job or None,
            "print_error": _int(p.get("print_error")), "ams": units, "external": external,
            "active_tray": None if active == 255 else active, "firmware": self.firmware,
        }


JOB_STATES = {"IDLE": "idle", "PREPARE": "preparing", "RUNNING": "printing", "PAUSE": "paused", "FINISH": "finished", "FAILED": "failed"}


def generic_status(s, text):
    """The app's status object (slicer.printer host.set_status) of a built status; text(key, *args) gives the plugin's texts."""
    slots = []
    for unit in s["ams"]:
        for tray in unit["trays"]:
            slots.append(_slot(text("@ams_slot", unit["id"] + 1, tray["slot"] + 1), tray, s["active_tray"] == unit["id"] * 4 + tray["slot"]))
    if s["external"] is not None:
        slots.append(_slot(text("@external_spool"), s["external"], s["active_tray"] == 254))
    state = s["state"]
    return {
        "temperatures": [{"key": "nozzle", "current": s["nozzle"], "target": s["nozzle_target"]},
                         {"key": "bed", "current": s["bed"], "target": s["bed_target"]},
                         {"key": "chamber", "current": s["chamber"]}],
        "job": {"state": JOB_STATES.get(state, state) if state else None, "name": s["job"], "percent": s["percent"],
                "layer": s["layer"], "layers": s["layers"], "remaining_minutes": s["remaining_minutes"]},
        "slots_title": text("@ams_title"),
        "slots": slots,
        "firmware": s["firmware"],
    }


def _slot(label, tray, active):
    return {"label": label, "material": tray["type"], "name": tray["name"], "color": tray["color"], "remain": tray["remain"],
            "empty": not tray["type"], "active": bool(active)}


# ---------------------------------------------------------------- the bridge process


def parse_probe(output):
    """(version, error) of `bambu-bridge[.exe] --probe <library>` (its last line)."""
    lines = [l.strip() for l in (output or "").split("\n") if l.strip()]
    if not lines:
        return None, "The bridge printed no probe result."
    try:
        probe = json.loads(lines[-1])
    except ValueError:
        return None, "Unreadable probe result."
    if not isinstance(probe, dict):
        return None, "Unreadable probe result."
    if probe.get("ok") is not True:
        why = (", Windows error %s" % probe["win32"]) if "win32" in probe else ""
        if isinstance(probe.get("dlerror"), str) and probe["dlerror"]:
            why = ", " + probe["dlerror"]
        return None, "The plug-in did not load (%s%s)." % (probe.get("error"), why)
    version = probe.get("version")
    return (version, None) if isinstance(version, str) and version else (None, "The plug-in reported no version.")


_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def probe_version(command, library, timeout=30):
    """Loads the library in a throw-away bridge process that calls only bambu_network_get_version."""
    try:
        done = subprocess.run(list(command) + ["--probe", library], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=timeout, creationflags=_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return None, "The plug-in probe timed out."
    except OSError as ex:
        return None, "The bridge did not start (%s)." % ex
    return parse_probe(done.stdout.decode("utf-8", "replace"))


class Bridge:
    """The bridge process: one JSON object per line on stdin / stdout. Commands: init, discover, connect, disconnect,
    refresh, shutdown; there is no command that publishes anything but the two fixed read requests. The access code travels
    only on stdin. on_event(name, body) and on_exit() are called on the reader thread."""

    ALLOWED = ("init", "discover", "connect", "disconnect", "refresh", "shutdown")

    def __init__(self, command, cwd, on_event, on_exit):
        self._command = list(command)
        self._cwd = cwd
        self._on_event = on_event
        self._on_exit = on_exit
        self._process = None
        self._pending = {}
        self._lock = threading.Lock()
        self._write = threading.Lock()
        self._next = 0
        self._reader = None
        self.exited = False

    def start(self):
        self._process = subprocess.Popen(self._command, cwd=self._cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW)
        self._reader = threading.Thread(target=self._read, name="bambu-bridge-reader", daemon=True)
        self._reader.start()

    @property
    def running(self):
        return self._process is not None and self._process.poll() is None

    def send(self, command, args=None, timeout=30.0):
        """Sends one command and waits for its reply (dict with ok true / false)."""
        if command not in self.ALLOWED:
            raise ValueError("not a bridge command: " + command)
        with self._lock:
            if self.exited or self._process is None:
                return {"ok": False, "error": "bridge_exited"}
            self._next += 1
            rid = self._next
            waiter = [threading.Event(), None]
            self._pending[rid] = waiter
        request = {"id": rid, "cmd": command}
        request.update(args or {})
        try:
            with self._write:
                self._process.stdin.write((json.dumps(request, ensure_ascii=False) + "\n").encode("utf-8"))
                self._process.stdin.flush()
            if not waiter[0].wait(timeout):
                return {"ok": False, "error": "timeout"}
            return waiter[1]
        except (OSError, ValueError):
            return {"ok": False, "error": "bridge_exited"}
        finally:
            with self._lock:
                self._pending.pop(rid, None)

    def _read(self):
        try:
            for raw in self._process.stdout:
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    body = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(body, dict):
                    continue
                if isinstance(body.get("event"), str):
                    try:
                        self._on_event(body["event"], body)
                    except Exception:
                        pass
                    continue
                rid = body.get("id")
                with self._lock:
                    waiter = self._pending.get(rid) if isinstance(rid, int) else None
                if waiter is not None:
                    waiter[1] = body
                    waiter[0].set()
        except (OSError, ValueError):
            pass
        finally:
            with self._lock:
                self.exited = True
                for waiter in self._pending.values():
                    waiter[1] = {"ok": False, "error": "bridge_exited"}
                    waiter[0].set()
            try:
                self._on_exit()
            except Exception:
                pass

    def close(self, wait=10.0):
        """shutdown, then close stdin and wait; kills the process when it does not end."""
        process = self._process
        if process is None:
            return
        if process.poll() is None:
            self._on_exit_quiet()
            self.send("shutdown", None, timeout=wait)
            try:
                process.stdin.close()
            except OSError:
                pass
            try:
                process.wait(wait)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(5)
        if self._reader is not None and self._reader is not threading.current_thread():
            self._reader.join(5)
        for stream in (process.stdout, process.stdin):
            try:
                stream.close()
            except (OSError, ValueError):
                pass

    def _on_exit_quiet(self):
        """A close on purpose is not reported as the process ending by itself."""
        self._on_exit = lambda: None


def error_text(reply):
    detail = reply.get("detail")
    return str(reply.get("error") or "error") + ((" (" + str(detail) + ")") if detail else "")
