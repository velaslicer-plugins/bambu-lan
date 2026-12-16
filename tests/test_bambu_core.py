"""Unit tests of bambu_core: series table, locator, download install, status merge, SSDP and the bridge process. Run with the app's Python: python -I -m unittest discover -s plugins-src/bambu-lan/tests.
Nothing here loads the real plug-in or reaches a printer or the network."""

import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import bambu_core as core  # noqa: E402

SSDP = '{"bind_state":"occupied","connect_type":"cloud","connection_name":"","dev_id":"01P00TEST0000001","dev_ip":"192.168.9.16","dev_name":"P1S","dev_signal":"-43","dev_type":"C12","dev_version":"01.10.00.00","sec_link":"secure"}'
API_REPLY = '{"message":"success","code":null,"error":null,"software":{"version":"02.09.01.70"},"resources":[{"type":"slicer/plugins/cloud","version":"02.08.04.60","description":"","url":"https://public-cdn.bblmw.com/upgrade/studio/plugins/02.08.04.60/fd41e5cc78/win_02.08.04.60.zip","force_update":false}]}'


def write(path, text="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def make_zip(path, names):
    with zipfile.ZipFile(path, "w") as z:
        for n in names:
            z.writestr(n, "dll " + n)


class Temp(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="bambu-core-")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)


class SeriesTable(unittest.TestCase):
    def test_series_table_matches_orca_250(self):
        for version, abi in [("02.08.04.60", core.CURRENT), ("02.08.04", core.CURRENT), ("02.03.00.62", core.V0203), (core.LEGACY_VERSION, core.LEGACY),
                             ("01.10.01.01" if core.PLATFORM == core.WINDOWS else "01.10.01.09", core.UNSUPPORTED), ("01.10.01.02", core.UNSUPPORTED),
                             ("02.09.01.54", core.UNSUPPORTED), ("02.08.01.53", core.UNSUPPORTED), ("", core.UNSUPPORTED)]:
            self.assertEqual(abi, core.abi_for(version), version)

    def test_query_is_the_one_orca_builds(self):
        self.assertEqual("https://api.bambulab.com/v1/iot-service/api/slicer/resource?slicer/plugins/cloud=02.08.04.00", core.query_uri())


class Locator(Temp):
    def test_order_is_orca_then_own_then_bambu_studio(self):
        appdata = os.path.join(self.root, "appdata")
        orca = os.path.join(appdata, "OrcaSlicer", "plugins")
        for n in ("bambu_networking_02.08.04.dll", "bambu_networking_02.09.01.dll", "bambu_networking_02.03.00.dll"):
            write(os.path.join(orca, n))
        write(os.path.join(appdata, "OrcaSlicer", "OrcaSlicer.conf"), '{\n "app": { "network_plugin_version": "02.03.00" }\n}\n# MD5 checksum 0\n')
        write(os.path.join(appdata, "BambuStudio", "plugins", "bambu_networking.dll"))
        own = os.path.join(self.root, "data", "network-plugin")
        write(os.path.join(own, "bambu_networking_02.08.04.dll"))
        c = core.candidates(appdata, own, core.WINDOWS)
        self.assertEqual([core.ORCA, core.ORCA, core.OWN, core.STUDIO], [s for s, _ in c])
        self.assertTrue(c[0][1].endswith("bambu_networking_02.03.00.dll"))   # the configured series first
        self.assertTrue(c[1][1].endswith("bambu_networking_02.08.04.dll"))
        self.assertEqual("02.03.00", core.read_orca_configured_version(os.path.join(appdata, "OrcaSlicer", "OrcaSlicer.conf")))

    def test_probing_stops_at_the_first_usable_copy_and_reports_unusable_ones(self):
        appdata = os.path.join(self.root, "appdata")
        write(os.path.join(appdata, "BambuStudio", "plugins", "bambu_networking.dll"))
        probes = core.probe_all(core.candidates(appdata, os.path.join(self.root, "own"), core.WINDOWS), lambda lib: ("02.09.01.54", None))
        self.assertEqual(1, len(probes))
        self.assertFalse(probes[0]["usable"])
        self.assertEqual("02.09.01.54", probes[0]["version"])
        own = os.path.join(self.root, "own")
        write(os.path.join(own, "bambu_networking_02.08.04.dll"))
        seen = []
        probes = core.probe_all(core.candidates(appdata, own, core.WINDOWS), lambda lib: (seen.append(lib), ("02.08.04.60", None))[1])
        self.assertEqual(1, len(seen))   # the own copy is usable: Bambu Studio's is never probed
        self.assertEqual(core.OWN, probes[0]["source"])

    def test_macos_names_and_folders_are_orcas(self):
        appdata = os.path.join(self.root, "Application Support")
        orca = os.path.join(appdata, "OrcaSlicer", "plugins")
        write(os.path.join(orca, "libbambu_networking_02.08.04.dylib"))
        write(os.path.join(orca, "bambu_networking_02.08.04.dll"))   # not a macOS name: ignored
        write(os.path.join(appdata, "BambuStudio", "plugins", "libbambu_networking.dylib"))
        own = os.path.join(self.root, "data", "network-plugin")
        write(os.path.join(own, "libbambu_networking_02.08.04.dylib"))
        c = core.candidates(appdata, own, core.MACOS)
        self.assertEqual([core.ORCA, core.OWN, core.STUDIO], [s for s, _ in c])
        self.assertTrue(c[0][1].endswith("libbambu_networking_02.08.04.dylib"))
        self.assertEqual("libbambu_networking_02.08.04.dylib", core.versioned_file_name("02.08.04", core.MACOS))
        self.assertEqual("bambu_networking_02.08.04.dll", core.versioned_file_name("02.08.04", core.WINDOWS))
        self.assertEqual("macos", core.download_os_type(core.MACOS))
        self.assertEqual("windows", core.download_os_type(core.WINDOWS))
        self.assertEqual("bambu-bridge", core.bridge_file_name(core.MACOS))
        self.assertEqual("bambu-bridge.exe", core.bridge_file_name(core.WINDOWS))
        self.assertTrue(core.default_appdata(core.MACOS).endswith(os.path.join("Library", "Application Support")))
        self.assertEqual({core.WINDOWS: "01.10.01.09", core.MACOS: "01.10.01.01"}, core.LEGACY_VERSIONS)


class Download(Temp):
    def test_resource_url_is_read_and_only_bambu_https_hosts_are_allowed(self):
        url, version = core.parse_resource(API_REPLY)
        self.assertEqual("02.08.04.60", version)
        self.assertTrue(core.is_allowed_download(url))
        self.assertFalse(core.is_allowed_download("http://public-cdn.bblmw.com/x.zip"))
        self.assertFalse(core.is_allowed_download("https://evilbblmw.com/x.zip"))
        self.assertTrue(core.is_allowed_download("https://api.bambulab.cn/x.zip"))
        self.assertEqual((None, None), core.parse_resource('{"message":"failed"}'))

    def test_install_names_the_versioned_library_like_orca(self):
        own = os.path.join(self.root, "data", "network-plugin")
        z = os.path.join(self.root, "dl.zip")
        make_zip(z, ["bambu_networking.dll", "BambuSource.dll", "live555.dll"])
        library = core.install_download(z, "https://public-cdn.bblmw.com/x.zip", own, lambda lib: ("02.08.04.60", None), core.WINDOWS)
        self.assertEqual(os.path.join(own, "bambu_networking_02.08.04.dll"), library)
        self.assertTrue(os.path.isfile(os.path.join(own, "BambuSource.dll")))
        self.assertFalse(os.path.exists(os.path.join(own, "bambu_networking.dll")))
        with open(os.path.join(own, core.SOURCE_FILE), encoding="utf-8") as f:
            source = json.load(f)
        self.assertEqual("02.08.04.60", source["version"])
        self.assertEqual(core.sha256_of(z), source["zipSha256"])
        self.assertFalse(os.path.exists(own + ".staging"))

    def test_macos_zip_keeps_the_flat_dylibs_and_skips_the_frameworks(self):
        own = os.path.join(self.root, "data", "network-plugin")
        z = os.path.join(self.root, "mac.zip")
        with zipfile.ZipFile(z, "w") as zf:
            for n in ("libbambu_networking.dylib", "libBambuSource.dylib", "liblive555.dylib", "AgoraCore.framework/",
                      "AgoraCore.framework/Versions/A/AgoraCore"):
                zf.writestr(n, "" if n.endswith("/") else "dylib " + n)
            link = zipfile.ZipInfo("AgoraCore.framework/Versions/Current")
            link.external_attr = (0o120777 << 16)
            zf.writestr(link, "A")
        library = core.install_download(z, "u", own, lambda lib: ("02.08.04.60", None), core.MACOS)
        self.assertEqual(os.path.join(own, "libbambu_networking_02.08.04.dylib"), library)
        self.assertEqual(sorted(["libbambu_networking_02.08.04.dylib", "libBambuSource.dylib", "liblive555.dylib", core.SOURCE_FILE]), sorted(os.listdir(own)))
        for bad_names in (["libbambu_networking.dylib", "evil/../x.dylib"], ["libbambu_networking.dylib", "Other/x.dylib"], ["bambu_networking.dll"]):
            bad = os.path.join(self.root, "bad.zip")
            make_zip(bad, bad_names)
            with self.assertRaises(core.PluginError) as ex:
                core.install_download(bad, "u", own, lambda lib: ("02.08.04.60", None), core.MACOS)
            self.assertEqual("protocol", ex.exception.kind)
        top_link = os.path.join(self.root, "link.zip")
        with zipfile.ZipFile(top_link, "w") as zf:
            info = zipfile.ZipInfo("libbambu_networking.dylib")
            info.external_attr = (0o120777 << 16)
            zf.writestr(info, "/usr/lib/libSystem.B.dylib")
        with self.assertRaises(core.PluginError):
            core.install_download(top_link, "u", own, lambda lib: ("02.08.04.60", None), core.MACOS)
        self.assertTrue(os.path.isfile(library))   # the earlier good copy stays

    def test_nothing_is_kept_when_the_library_is_not_the_series_or_the_zip_is_odd(self):
        own = os.path.join(self.root, "data", "network-plugin")
        z = os.path.join(self.root, "dl.zip")
        make_zip(z, ["bambu_networking.dll"])
        with self.assertRaises(core.PluginError) as wrong:
            core.install_download(z, "u", own, lambda lib: ("02.09.01.54", None), core.WINDOWS)
        self.assertEqual("unsupported", wrong.exception.kind)
        self.assertFalse(os.path.exists(own))
        bad = os.path.join(self.root, "bad.zip")
        make_zip(bad, ["../evil.dll", "bambu_networking.dll"])
        with self.assertRaises(core.PluginError) as traversal:
            core.install_download(bad, "u", own, lambda lib: ("02.08.04.60", None), core.WINDOWS)
        self.assertEqual("protocol", traversal.exception.kind)
        self.assertFalse(os.path.exists(own))
        self.assertFalse(os.path.exists(os.path.join(self.root, "data", "evil.dll")))
        self.assertFalse(os.path.exists(own + ".staging"))
        # An earlier good copy stays when the new one does not load.
        good = core.install_download(z, "u", own, lambda lib: ("02.08.04.60", None), core.WINDOWS)
        with self.assertRaises(core.PluginError):
            core.install_download(z, "u", own, lambda lib: (None, "load_failed"), core.WINDOWS)
        self.assertTrue(os.path.isfile(good))


class Status(unittest.TestCase):
    def test_reports_merge_like_p1_deltas(self):
        acc = core.StatusAccumulator()
        self.assertTrue(acc.apply(json.dumps({"print": {
            "command": "push_status", "nozzle_temper": 24.5, "nozzle_target_temper": 0, "bed_temper": 23.0, "bed_target_temper": 0, "chamber_temper": 0,
            "gcode_state": "IDLE", "mc_percent": 0, "mc_remaining_time": 0, "layer_num": 0, "total_layer_num": 0, "subtask_name": "",
            "ams": {"ams": [{"id": "0", "humidity": "4", "temp": "25.1", "tray": [
                {"id": "0", "tray_type": "PLA", "tray_sub_brands": "PLA Basic", "tray_color": "FF0000FF", "remain": 80},
                {"id": "1", "tray_type": "", "tray_color": "00000000", "remain": -1}]}], "tray_now": "0"},
            "vt_tray": {"id": "254", "tray_type": "PETG", "tray_color": "00FF00FF", "remain": 0}}})))
        s = acc.current
        self.assertEqual(24.5, s["nozzle"])
        self.assertEqual("IDLE", s["state"])
        unit = s["ams"][0]
        self.assertEqual((0, "4", 25.1), (unit["id"], unit["humidity"], unit["temp"]))
        t0, t1 = unit["trays"]
        self.assertEqual(("PLA", "PLA Basic", "#FF0000", 80), (t0["type"], t0["name"], t0["color"], t0["remain"]))
        self.assertIsNone(t1["type"])
        self.assertIsNone(t1["remain"])
        self.assertEqual("PETG", s["external"]["type"])
        self.assertEqual(0, s["active_tray"])

        # Delta: only some fields; AMS tray 1 changes by id, tray 0 stays.
        self.assertTrue(acc.apply(json.dumps({"print": {
            "nozzle_temper": 210, "gcode_state": "RUNNING", "mc_percent": 12, "mc_remaining_time": 95, "layer_num": 3, "total_layer_num": 120, "subtask_name": "cube",
            "ams": {"ams": [{"id": "0", "tray": [{"id": "1", "tray_type": "PETG", "tray_color": "112233FF", "remain": 50}]}], "tray_now": "255"}}})))
        s = acc.current
        self.assertEqual(210, s["nozzle"])
        self.assertEqual(23.0, s["bed"])
        self.assertEqual(("RUNNING", 12, 95, 3, 120, "cube"), (s["state"], s["percent"], s["remaining_minutes"], s["layer"], s["layers"], s["job"]))
        self.assertEqual("PLA", s["ams"][0]["trays"][0]["type"])
        self.assertEqual(("PETG", "#112233"), (s["ams"][0]["trays"][1]["type"], s["ams"][0]["trays"][1]["color"]))
        self.assertIsNone(s["active_tray"])   # 255 = nothing loaded

        self.assertTrue(acc.apply('{"info":{"command":"get_version","module":[{"name":"ota","sw_ver":"01.10.00.00"},{"name":"mc","sw_ver":"00.00.30.00"}]}}'))
        self.assertEqual("01.10.00.00", acc.current["firmware"])
        self.assertFalse(acc.apply("not json"))

        texts = {"@ams_slot": "AMS {0} slot {1}", "@external_spool": "External spool", "@ams_title": "AMS and external spool"}
        g = core.generic_status(acc.current, lambda key, *args: texts[key].format(*args))
        self.assertEqual([{"key": "nozzle", "current": 210, "target": 0}, {"key": "bed", "current": 23.0, "target": 0}, {"key": "chamber", "current": 0}],
                         g["temperatures"])
        self.assertEqual("printing", g["job"]["state"])
        self.assertEqual(["AMS 1 slot 1", "AMS 1 slot 2", "External spool"], [x["label"] for x in g["slots"]])
        self.assertEqual([False, False, False], [x["empty"] for x in g["slots"]])
        self.assertEqual([False, False, False], [x["active"] for x in g["slots"]])   # tray_now 255: nothing loaded

    def test_job_states_and_active_slot(self):
        acc = core.StatusAccumulator()
        acc.apply(json.dumps({"print": {"gcode_state": "PAUSE", "ams": {"ams": [{"id": "1", "tray": [{"id": "2", "tray_type": ""}]}], "tray_now": "6"},
                                        "vt_tray": {"id": "254", "tray_type": "PLA"}}}))
        g = core.generic_status(acc.current, lambda key, *args: key + ":" + ",".join(str(a) for a in args))
        self.assertEqual("paused", g["job"]["state"])
        self.assertEqual([("@ams_slot:2,3", True, True), ("@external_spool:", False, False)], [(x["label"], x["active"], x["empty"]) for x in g["slots"]])
        acc.apply('{"print":{"gcode_state":"SLICING"}}')
        self.assertEqual("SLICING", core.generic_status(acc.current, lambda k, *a: k)["job"]["state"])

    def test_ssdp_message_becomes_a_printer(self):
        p = core.parse_ssdp(SSDP)
        self.assertEqual(("01P00TEST0000001", "P1S", "192.168.9.16", "P1S", "01.10.00.00"), (p["serial"], p["name"], p["ip"], p["model"], p["firmware"]))
        self.assertFalse(p["lan_only"])
        self.assertIsNone(core.parse_ssdp('{"dev_name":"x"}'))
        self.assertIsNone(core.parse_ssdp("nonsense"))


class ExecuteBit(Temp):
    @unittest.skipIf(os.name == "nt", "POSIX execute bit")
    def test_a_bridge_extracted_without_the_execute_bit_gets_it_back(self):
        exe = os.path.join(self.root, "bambu-bridge")
        write(exe, "#!/bin/sh\n")
        os.chmod(exe, 0o644)
        self.assertTrue(core.ensure_executable(exe))
        self.assertEqual(0o755, os.stat(exe).st_mode & 0o777)


class BridgeProcess(Temp):
    def command(self):
        return [sys.executable, "-I", os.path.join(HERE, "fake_bridge.py"), "--log", os.path.join(self.root, "bridge.log")]

    def test_probe_result_is_read(self):
        self.assertEqual(("02.08.04.60", None), core.parse_probe('{"ok":true,"version":"02.08.04.60","abi":"02.08.04"}'))
        self.assertIsNone(core.parse_probe('{"ok":false,"error":"load_failed","win32":126}')[0])
        self.assertIn("Windows error 126", core.parse_probe('{"ok":false,"error":"load_failed","win32":126}')[1])
        self.assertIn("image not found", core.parse_probe('{"ok":false,"error":"load_failed","dlerror":"dlopen(x): image not found"}')[1])
        lib = os.path.join(self.root, "lib.dll")
        write(lib, "version:02.08.04.60")
        self.assertEqual(("02.08.04.60", None), core.probe_version(self.command(), lib))
        self.assertIsNotNone(core.probe_version(self.command(), os.path.join(self.root, "missing.dll"))[1])

    def test_session_commands_and_events(self):
        events, exits = [], []
        lib = os.path.join(self.root, "lib.dll")
        write(lib, "version:02.08.04.60")
        bridge = core.Bridge(self.command(), self.root, lambda name, body: events.append(name), lambda: exits.append(1))
        bridge.start()
        self.assertEqual("not_initialised", bridge.send("discover", {"on": True})["error"])
        self.assertTrue(bridge.send("init", {"plugin": lib, "configDir": self.root, "certDir": self.root})["ok"])
        self.assertTrue(bridge.send("discover", {"on": True})["ok"])
        with self.assertRaises(ValueError):
            bridge.send("send_message", {})
        deadline = time.monotonic() + 10
        while "ssdp" not in events and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertIn("ssdp", events)
        bridge.close()
        self.assertFalse(bridge.running)
        self.assertEqual([], exits)   # a close on purpose is not reported as the process ending
        with open(os.path.join(self.root, "bridge.log"), encoding="utf-8") as f:
            self.assertEqual(["discover", "init", "discover", "shutdown"], f.read().split())


REAL_BRIDGE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(HERE))), "artifacts", "plugin-build",
                           "bambu-lan-macos" if core.PLATFORM == core.MACOS else "bambu-lan", "bridge", core.bridge_file_name())


@unittest.skipUnless(os.path.isfile(REAL_BRIDGE), "the bridge is built by build-package.ps1 / build-package.sh")
class RealBridge(Temp):
    def test_refuses_everything_before_init_and_reports_missing_libraries(self):
        version, error = core.probe_version([REAL_BRIDGE], os.path.join(self.root, "missing.dll"))
        self.assertIsNone(version)
        self.assertIn("load_failed", error)
        bridge = core.Bridge([REAL_BRIDGE], os.path.dirname(REAL_BRIDGE), lambda name, body: None, lambda: None)
        bridge.start()
        try:
            for cmd in ("discover", "connect", "refresh", "disconnect"):
                self.assertEqual("not_initialised", bridge.send(cmd, {"dev": "x", "ip": "127.0.0.1", "code": "c"})["error"])
            init = bridge.send("init", {"plugin": os.path.join(self.root, "missing.dll"), "configDir": self.root, "certDir": self.root})
            self.assertEqual("load_failed", init["error"])
        finally:
            bridge.close()
        self.assertFalse(bridge.running)


if __name__ == "__main__":
    unittest.main()
