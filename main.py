"""Bambu LAN connection: Bambu Lab printers on the local network through Bambu's own network plug-in, the
same one OrcaSlicer 2.5 loads (series 02.08.04), run in this plugin's bridge process (bridge/bambu-bridge.exe on Windows,
bridge/bambu-bridge on macOS).

Read-only: LAN discovery (listening only), connect with IP + access code, the printer's status. The bridge can send the
printer nothing but the two fixed read requests OrcaSlicer sends after a LAN connect (pushall, get_version). No cloud, no
telemetry. The plug-in is taken from OrcaSlicer's install, or downloaded from Bambu Lab into this plugin's data folder
after the user agrees, or taken from Bambu Studio's install when its version is a supported series.
"""

import json
import os
import threading
import time

from slicer import Cancelled, ErrorCode, Failure
from slicer.printer import CONNECTED, PrinterAgent, TIMED_OUT, WRONG_CREDENTIAL, failed, printer_agent

from . import bambu_core as core

CONNECT_TIMEOUT = 20.0
OWN_FOLDER = "network-plugin"
DOWNLOAD_ZIP = "network-plugin.download.zip"
OVERRIDES = "dev-overrides.json"


def _overrides(host):
    """Developer / test settings in the data folder: {"bridge_command": [...], "appdata": "...", "connect_timeout": s}
    (normally absent)."""
    try:
        with open(os.path.join(host.data_dir, OVERRIDES), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def later(key, *args):
    """A text the app puts into the UI language each time it shows it, so it follows a language switch: "@key", or
    ["@key", arg, ...] when it has args (an arg may be such a text too). For start's answer, set_setup, set_printers and
    set_status; texts shown once, right away (confirm, a failed connect, a failed download), use host.text."""
    return [key] + [a if isinstance(a, list) else str(a) for a in args] if args else key


def lines_text(texts):
    """Several texts on their own lines, each still following a language switch."""
    return ["\n".join("{%d}" % i for i in range(len(texts)))] + list(texts)


def bridge_command(host):
    """The bridge to run: bridge/bambu-bridge.exe (Windows) or bridge/bambu-bridge (macOS) of this package (or the override).
    None when it is missing or cannot be made executable (a zip extraction may drop the execute bit: it is set again here)."""
    command = _overrides(host).get("bridge_command")
    if isinstance(command, list) and command and all(isinstance(c, str) for c in command):
        return command
    exe = os.path.join(host.plugin_dir, "bridge", core.bridge_file_name())
    return [exe] if os.path.isfile(exe) and core.ensure_executable(exe) else None


@printer_agent("bambu-lan")
class BambuLan(PrinterAgent):
    def __init__(self):
        self._lock = threading.RLock()
        self._bridge = None
        self._host = None
        self._printers = {}
        self._status = core.StatusAccumulator()
        self._connected = None
        self._connecting = None
        self._connect_result = None
        self._connect_done = threading.Event()
        self._last_list = None

    # ------------------------------------------------------------ start / stop

    def start(self, host):
        self._host = host
        command = bridge_command(host)
        if command is None:
            return {"state": "failed", "title": later("@no_bridge"), "retry": True}
        appdata = _overrides(host).get("appdata", core.default_appdata())
        own = os.path.join(host.data_dir, OWN_FOLDER)
        probes = core.probe_all(core.candidates(appdata, own), lambda lib: core.probe_version(command, lib))
        usable = next((p for p in probes if p["usable"]), None)
        if usable is None:
            lines = [later("@no_plugin_detail", core.LATEST_SERIES)]
            lines += [later("@unusable", self._source_text(p["source"]), p["version"] or "—") for p in probes if not p["usable"]]
            return {"state": "setup", "title": later("@no_plugin"), "detail": lines_text(lines), "retry": True,
                    "actions": [{"id": "download", "label": later("@download_button"), "busy": later("@downloading")}]}
        bridge = core.Bridge(command, os.path.dirname(command[-1]) if len(command) == 1 else host.data_dir, self._on_event, self._on_exit)
        try:
            bridge.start()
        except OSError as ex:
            return {"state": "failed", "title": later("@cannot_start"), "detail": str(ex), "retry": True}
        config_dir = os.path.join(host.data_dir, "agent")
        os.makedirs(config_dir, exist_ok=True)
        cert_dir = os.path.join(host.plugin_dir, "bridge", "cert")
        init = bridge.send("init", {"plugin": usable["path"], "configDir": config_dir, "certDir": cert_dir})
        if not init.get("ok"):
            bridge.close()
            return {"state": "failed", "title": later("@cannot_start"), "detail": core.error_text(init), "retry": True}
        discover = bridge.send("discover", {"on": True})
        if not discover.get("ok"):
            bridge.close()
            return {"state": "failed", "title": later("@cannot_start"), "detail": core.error_text(discover), "retry": True}
        with self._lock:
            self._bridge = bridge
            self._printers = {}
            self._last_list = None
        host.log("network plug-in %s (%s) loaded from %s" % (usable["version"], usable["source"], usable["path"]))
        return {"state": "ready", "title": later("@searching"), "detail": later("@click_hint"),
                "info": later("@plugin_info", usable["version"], self._source_text(usable["source"]))}

    @staticmethod
    def _source_text(source):
        return {core.ORCA: "@from_orca", core.STUDIO: "@from_studio"}.get(source, "@downloaded")

    def stop(self, host):
        """As Orca on exit: disconnect, stop discovery, shut the plug-in down (the bridge does the last two on shutdown)."""
        with self._lock:
            bridge, self._bridge = self._bridge, None
            self._connected = None
            self._printers = {}
        if bridge is not None:
            bridge.close()

    # ------------------------------------------------------------ connection

    def connect(self, host, printer, credential):
        with self._lock:
            bridge = self._bridge
            if bridge is None:
                return failed(host.text("@cannot_start"))
            if self._connecting is not None:
                return failed(host.text("@busy"))
            self._connecting = printer.id
            self._connected = printer.id
            self._status = core.StatusAccumulator()
            self._connect_result = None
            self._connect_done.clear()
        try:
            reply = bridge.send("connect", {"dev": printer.id, "ip": printer.address, "code": credential.strip()})
            if not reply.get("ok"):
                with self._lock:
                    self._connected = None
                return failed(core.error_text(reply))
            deadline = time.monotonic() + float(_overrides(host).get("connect_timeout", CONNECT_TIMEOUT))
            while not self._connect_done.wait(0.1):
                if host.cancelled or time.monotonic() > deadline:
                    bridge.send("disconnect", None, timeout=10)
                    with self._lock:
                        self._connected = None
                    return failed("cancelled") if host.cancelled else TIMED_OUT
            code, msg = self._connect_result
            if code == 0:
                return CONNECTED
            with self._lock:
                self._connected = None
            if code == 1 and msg == "5":   # upstream: msg "5" = incorrect password (GUI_App.cpp:2448-2451)
                return WRONG_CREDENTIAL
            return failed("code " + str(msg))
        finally:
            with self._lock:
                self._connecting = None

    def disconnect(self, host, printer_id):
        with self._lock:
            bridge = self._bridge
            self._connected = None
        if bridge is not None:
            bridge.send("disconnect", None, timeout=10)

    def refresh(self, host, printer_id):
        """A full status push again (the bridge refuses more than one every 5 s)."""
        bridge = self._bridge
        if bridge is None:
            return False
        return bool(bridge.send("refresh").get("ok"))

    # ------------------------------------------------------------ setup action: download

    def action(self, host, name):
        if name != "download":
            raise Failure(ErrorCode.Unsupported, "no action " + name)
        if not host.confirm(host.text("@download_consent", core.LATEST_SERIES), "@download_yes"):
            raise Cancelled("declined")
        command = bridge_command(host)
        if command is None:
            raise Failure(ErrorCode.NativeUnavailable, host.text("@no_bridge"))
        self.stop(host)   # the running plug-in holds its files
        own = os.path.join(host.data_dir, OWN_FOLDER)
        zip_path = os.path.join(host.data_dir, DOWNLOAD_ZIP)
        try:
            reply = host.http.request("GET", core.query_uri(), headers={"X-BBL-OS-Type": core.download_os_type()})
            if not reply.ok:
                raise Failure(ErrorCode.IoError, host.text("@download_failed", "HTTP %d" % reply.status))
            url, version = core.parse_resource(reply.text)
            if url is None:
                raise Failure(ErrorCode.ProtocolMismatch, host.text("@download_failed", host.text("@download_no_file")))
            if not core.is_allowed_download(url):
                raise Failure(ErrorCode.ProtocolMismatch, host.text("@download_failed", host.text("@download_bad_host")))
            if version is not None and core.series(version) != core.LATEST_SERIES:
                raise Failure(ErrorCode.Unsupported, host.text("@download_failed", host.text("@download_wrong_series", version, core.LATEST_SERIES)))
            host.download(url, DOWNLOAD_ZIP, {"X-BBL-OS-Type": core.download_os_type()})
            try:
                library = core.install_download(zip_path, url, own, lambda lib: core.probe_version(command, lib))
            except core.PluginError as ex:
                code = {"protocol": ErrorCode.ProtocolMismatch, "unsupported": ErrorCode.Unsupported}.get(ex.kind, ErrorCode.IoError)
                raise Failure(code, host.text("@download_failed", ex.detail))
            host.progress(1.0)
            host.log("network plug-in installed: " + library)
            return {"restart": True}
        finally:
            try:
                if os.path.exists(zip_path):
                    os.remove(zip_path)
            except OSError:
                pass

    # ------------------------------------------------------------ bridge events (reader thread)

    def _on_event(self, name, body):
        host = self._host
        if host is None:
            return
        try:
            if name == "ssdp" and isinstance(body.get("json"), str):
                found = core.parse_ssdp(body["json"])
                if found is None:
                    return
                with self._lock:
                    self._printers[found["serial"]] = found
                    rows = [self._row(host, p) for p in self._printers.values()]
                    changed = rows != self._last_list
                    self._last_list = rows
                if changed:
                    host.set_printers(rows)
            elif name == "local_connect":
                status, dev, msg = body.get("status", -1), str(body.get("dev", "")), str(body.get("msg", ""))
                with self._lock:
                    if self._connecting is not None and self._connecting == dev and not self._connect_done.is_set():
                        self._connect_result = (status, msg)
                        self._connect_done.set()
                        return
                    lost = status == 2 and self._connected == dev
                if lost:
                    host.set_connection(dev, "lost")
            elif name == "message" and isinstance(body.get("json"), str):
                dev = str(body.get("dev", ""))
                with self._lock:
                    applied = self._connected == dev and self._status.apply(body["json"])
                    current = self._status.current
                if applied:
                    host.set_status(dev, core.generic_status(current, later))
        except Cancelled:
            pass

    @staticmethod
    def _row(host, p):
        mode = "@lan_only" if p["lan_only"] else "@cloud_mode"
        return {"id": p["serial"], "name": p["name"], "model": p["model"], "address": p["ip"], "detail": later("@row", p["ip"], p["serial"], mode)}

    def _on_exit(self):
        host = self._host
        with self._lock:
            was_running = self._bridge is not None
            connected = self._connected
            self._bridge = None
            if self._connecting is not None and not self._connect_done.is_set():
                self._connect_result = (1, "bridge_exited")
                self._connect_done.set()
        if host is None or not was_running:
            return
        try:
            host.set_setup("failed", later("@cannot_start"), later("@process_ended"), retry=True)
            if connected:
                host.set_connection(connected, "lost")
        except Cancelled:
            pass
