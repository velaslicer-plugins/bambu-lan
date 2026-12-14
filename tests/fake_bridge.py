"""A stand-in for bridge/bambu-bridge.exe in tests (same JSON-lines protocol, no Bambu plug-in, no network).

    python fake_bridge.py [--log FILE] [--probe LIBRARY]

--probe: a "library" whose text starts with "version:" reports that version; anything else fails to load.
Session: init needs an existing plug-in file; discover reports one printer (SSDP); connect accepts the access code
87654321 (then reports a status), refuses any other code with msg "5", and stays silent for "silent". Every command is
appended to the log file (the access code too: this is a test double).
"""

import json
import os
import sys

SERIAL = "01P00TEST0000001"
SSDP = {"bind_state": "free", "connect_type": "lan", "dev_id": SERIAL, "dev_ip": "192.168.9.16", "dev_name": "Workshop P1S",
        "dev_signal": "-43", "dev_type": "C12", "dev_version": "01.10.00.00"}
STATUS = {"print": {"nozzle_temper": 215.4, "nozzle_target_temper": 220, "bed_temper": 60, "bed_target_temper": 60, "gcode_state": "RUNNING",
                    "mc_percent": 40, "mc_remaining_time": 30, "layer_num": 12, "total_layer_num": 80, "subtask_name": "cube",
                    "ams": {"ams": [{"id": "0", "tray": [{"id": "0", "tray_type": "PLA", "tray_color": "FF0000FF", "remain": 70}]}], "tray_now": "0"}}}
VERSION = {"info": {"command": "get_version", "module": [{"name": "ota", "sw_ver": "01.10.00.00"}]}}


def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def main(argv):
    log = None
    if "--log" in argv:
        log = argv[argv.index("--log") + 1]
    if "--probe" in argv:
        library = argv[argv.index("--probe") + 1]
        try:
            with open(library, encoding="utf-8", errors="replace") as f:
                text = f.read().strip()
        except OSError:
            text = ""
        if text.startswith("version:"):
            emit({"ok": True, "version": text[len("version:"):].strip(), "abi": "?"})
        else:
            emit({"ok": False, "error": "load_failed", "win32": 126})
        return 0

    def note(text):
        if log:
            with open(log, "a", encoding="utf-8") as f:
                f.write(text + "\n")

    initialised = False
    emit({"event": "ready", "protocol": 1})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        a = json.loads(line)
        cmd, rid = a.get("cmd"), a.get("id", 0)
        note(cmd + ("" if cmd != "connect" else " " + a.get("dev", "") + " " + a.get("ip", "") + " " + a.get("code", "")))
        if cmd == "shutdown":
            emit({"id": rid, "ok": True})
            return 0
        if cmd == "init":
            initialised = os.path.isfile(a.get("plugin", ""))
            emit({"id": rid, "ok": initialised} if initialised else {"id": rid, "ok": False, "error": "load_failed"})
            continue
        if cmd not in ("discover", "connect", "disconnect", "refresh"):
            emit({"id": rid, "ok": False, "error": "unknown_command", "detail": cmd})
            continue
        if not initialised:
            emit({"id": rid, "ok": False, "error": "not_initialised"})
            continue
        emit({"id": rid, "ok": True})
        if cmd == "discover" and a.get("on") is True:
            emit({"event": "ssdp", "json": json.dumps(SSDP)})
        elif cmd == "connect":
            code = a.get("code")
            if code == "silent":
                continue
            ok = code == "87654321"
            emit({"event": "local_connect", "status": 0 if ok else 1, "dev": a.get("dev"), "msg": "0" if ok else "5"})
            if ok:
                emit({"event": "message", "dev": a.get("dev"), "json": json.dumps(STATUS)})
                emit({"event": "message", "dev": a.get("dev"), "json": json.dumps(VERSION)})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
