"""
Comprehensive offline unit & integration tests for the Redragon K668 Open-Source Driver.

Uses MockHidTransport and MockInputSender so real hardware flash is never modified.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import k668ctl
from k668.daemon import K668Controller, start_http_server
from k668.effects import LiveEffectEngine, parse_hex_color
from k668.hid_transport import (
    K668Device,
    MockHidTransport,
    parse_hid_feature_report_ids,
)
from k668.input_hooks import MockInputSender
from k668.macros import MacroDef, MacroEngine, MacroStep
from k668.protocol import (
    ADDR_CUSTOM_LED_12,
    ADDR_CUSTOM_LED_34,
    ADDR_GENERAL,
    ADDR_KEYMAP,
    ADDR_PALETTE,
    DEFAULT_PALETTE,
    DIRECT_HEADER,
    DIRECT_REPORT_LEN,
    FN_LAYER_BASE,
    K668_KEYS,
    KEY_BY_ID,
    KEY_BY_LED,
    KEY_BY_MATRIX,
    LED_MODES,
    LED_MODES_BY_HW,
    MATRIX_COLS,
    MATRIX_ENTRIES,
    MATRIX_ROWS,
    NORMAL_LAYER_BASE,
    FrameCoalescer,
    KFunc,
    build_direct_frame,
    decode_custom_led_preset,
    decode_direct_frame,
    decode_general_block,
    decode_keymap_block,
    decode_palette_block,
    encode_custom_led_block,
    encode_general_block,
    encode_keymap_block,
    encode_palette_block,
    fn_slot_summary,
    free_indirection_slots,
    read_key_binding,
    release_indirection_slot,
    write_key_binding,
)


class ProtocolGeometryTests(unittest.TestCase):
    def test_108_keys_unique_and_dual_indexed(self) -> None:
        self.assertEqual(len(K668_KEYS), 108)
        self.assertEqual(len({k.id for k in K668_KEYS}), 108)
        self.assertEqual(len({k.matrix_idx for k in K668_KEYS}), 108)
        self.assertEqual(len({k.led_idx for k in K668_KEYS}), 108)

        # Spot check Esc, Backtick, F1, M1..M4 against verified dual indexing
        esc = KEY_BY_ID["esc"]
        self.assertEqual((esc.col, esc.row, esc.matrix_idx, esc.led_idx), (0, 0, 0, 0))
        grave = KEY_BY_ID["grave"]
        self.assertEqual((grave.col, grave.row, grave.matrix_idx, grave.led_idx), (0, 1, 1, 21))
        f1 = KEY_BY_ID["f1"]
        self.assertEqual((f1.col, f1.row, f1.matrix_idx, f1.led_idx), (2, 0, 12, 2))
        for m_id, expected_mtx in (("m1", 102), ("m2", 108), ("m3", 114), ("m4", 120)):
            mk = KEY_BY_ID[m_id]
            self.assertEqual(mk.matrix_idx, expected_mtx)
            self.assertEqual(KEY_BY_MATRIX[expected_mtx].id, m_id)
            self.assertEqual(KEY_BY_LED[mk.led_idx].id, m_id)

    def test_22_led_modes_unique(self) -> None:
        self.assertEqual(len(LED_MODES), 22)
        self.assertEqual({m.hw for m in LED_MODES}, set(range(22)))

    def test_kfunc_roundtrips(self) -> None:
        samples = [
            ("Disabled", 0x00000000),
            ("Fn", 0x00000020),
            ("F13", 0x68000000),
            ("F16", 0x6B000000),
            ("Ctrl+L", 0x0F010000),
            ("Win+D", 0x07080000),
            ("LCtrl", 0xE0000006),
            ("Mute", 0xE2000004),
            ("Calculator", 0x92010004),
            ("Mouse Left", 0xF0000007),
            ("Mouse Forward", 0xF4000007),
            ("Fn: Bright +", 0x0001000C),
            ("Fn: Speed -", 0x0002000D),
            ("Fn: Backlight Sync", 0x1600000E),
        ]
        for spec, expected_code in samples:
            parsed = KFunc.parse(spec)
            self.assertEqual(parsed, expected_code, f"{spec} -> 0x{parsed:08X}")
            decoded = KFunc.decode(parsed)
            self.assertEqual(decoded.label, spec)
            reparsed = KFunc.parse(decoded.code)
            self.assertEqual(reparsed, expected_code)


class ProtocolCodecTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mock = MockHidTransport()
        self.mock.open()

    def test_general_block_preserve_mirror_and_update_mode(self) -> None:
        raw = bytes(self.mock.blocks[ADDR_GENERAL])
        mirror_before = raw[129:254]
        updated = encode_general_block(
            raw, 13, speed=3, brightness=2, color=4, rainbow=False
        )
        cfg = decode_general_block(updated)
        self.assertEqual(cfg.active_hw, 13)
        self.assertEqual(cfg.custom_flag, 0)
        self.assertEqual(cfg.mode_settings[13], {"color": 4, "rainbow": 0, "speed": 3, "brightness": 2})
        self.assertEqual(updated[129:254], mirror_before)

        # Switching to custom mode 21 sets custom_flag = 1
        custom = encode_general_block(updated, 21)
        cfg2 = decode_general_block(custom)
        self.assertEqual(cfg2.custom_flag, 1)
        self.assertEqual(cfg2.active_hw, 21)

    def test_palette_preserves_m00_and_edits_target_mode(self) -> None:
        raw = bytes(self.mock.blocks[ADDR_PALETTE])
        m00_before = raw[0:21]
        new_pal = [0x112233, 0x445566, 0x778899, 0xAABBCC, 0xDDEEFF, 0x010203, 0xFEDBCA]
        encoded = encode_palette_block(raw, {1: new_pal})
        self.assertEqual(encoded[0:21], m00_before)
        decoded = decode_palette_block(encoded)
        self.assertEqual(decoded[1], new_pal)
        self.assertEqual(decoded[2], list(DEFAULT_PALETTE))

    def test_custom_led_planar_row_major_and_tail_preservation(self) -> None:
        raw_c0 = bytes(self.mock.blocks[ADDR_CUSTOM_LED_34])
        tail_before = raw_c0[756:1024]
        self.assertTrue(any(b != 0 for b in tail_before), "Mock 0xC0 should have non-zero firmware tail")

        # Paint 'grave' (matrix_idx=1, led_idx=21) RGB=(0xAA, 0xBB, 0xCC) into CM3 (slot 0 of 0xC0)
        updated = encode_custom_led_block(raw_c0, 0, {1: 0xAABBCC, 102: 0x102030})
        self.assertEqual(updated[756:1024], tail_before)
        # Verify planar BGR at led_idx=21 (B=0xCC, G=0xBB, R=0xAA)
        self.assertEqual(updated[21], 0xCC)
        self.assertEqual(updated[126 + 21], 0xBB)
        self.assertEqual(updated[252 + 21], 0xAA)

        decoded = decode_custom_led_preset(updated, 0)
        self.assertEqual(decoded[1], 0xAABBCC)
        self.assertEqual(decoded[102], 0x102030)

    def test_keymap_indirection_normal_vs_fn_layer(self) -> None:
        matrix = decode_keymap_block(bytes(self.mock.blocks[ADDR_KEYMAP]))
        # Esc has indirection slot 15 in mock
        norm_esc, slot = read_key_binding(matrix, 0, "normal")
        self.assertEqual(slot, 15)
        self.assertEqual(norm_esc, 0x29000000)

        # Updating Esc on normal layer updates matrix[132 + 15] and leaves matrix[0] indirection + fn[180+15] intact
        write_key_binding(matrix, 0, KFunc.parse("Caps"), layer="normal")
        self.assertEqual(matrix[0] & 0xFF, 2)
        self.assertEqual(matrix[NORMAL_LAYER_BASE + 15], 0x39000000)

        # Updating F1 on Fn layer updates matrix[180 + 0]
        write_key_binding(matrix, 12, KFunc.parse("Play/Pause"), layer="fn")
        fn_f1, f1_slot = read_key_binding(matrix, 12, "fn")
        self.assertEqual(f1_slot, 0)
        self.assertEqual(fn_f1, 0xCD000004)

    def test_fn_layer_auto_allocation_release_and_guards(self) -> None:
        matrix = decode_keymap_block(bytes(self.mock.blocks[ADDR_KEYMAP]))
        free_before = len(free_indirection_slots(matrix))
        self.assertGreaterEqual(free_before, 15)

        # 'q' (matrix 8) starts direct (no indirection slot); adding an Fn action allocates one automatically
        q_mtx = KEY_BY_ID["q"].matrix_idx
        self.assertEqual(matrix[q_mtx], 0x14000000)
        write_key_binding(matrix, q_mtx, KFunc.parse("Mute"), layer="fn")
        fn_q, q_slot = read_key_binding(matrix, q_mtx, "fn")
        norm_q, q_slot2 = read_key_binding(matrix, q_mtx, "normal")
        self.assertIsNotNone(q_slot)
        self.assertEqual(q_slot, q_slot2)
        self.assertEqual(fn_q, 0xE2000004)
        self.assertEqual(norm_q, 0x14000000)
        self.assertEqual(len(free_indirection_slots(matrix)), free_before - 1)

        # Releasing the slot restores direct Normal binding and returns the slot cleanly
        self.assertTrue(release_indirection_slot(matrix, q_mtx))
        self.assertEqual(matrix[q_mtx], 0x14000000)
        self.assertEqual(len(free_indirection_slots(matrix)), free_before)

        # Assigning Fn action onto the Fn key itself must be blocked
        fn_mtx = KEY_BY_ID["fn"].matrix_idx
        with self.assertRaises(ValueError):
            write_key_binding(matrix, fn_mtx, KFunc.parse("Mute"), layer="fn")

    def test_direct_frame_and_coalescer(self) -> None:
        frame = build_direct_frame({0: 0xFF1020, 120: 0x304050}, master_brightness=1.0)
        self.assertEqual(len(frame), DIRECT_REPORT_LEN)
        self.assertEqual(frame[:4], DIRECT_HEADER)
        decoded = decode_direct_frame(frame)
        self.assertEqual(decoded[0], 0xFF1020)
        self.assertEqual(decoded[120], 0x304050)

        # FrameCoalescer deduping + latest-frame coalescing under simulated slow USB write
        coal = FrameCoalescer()
        sent = []
        started = threading.Event()
        release = threading.Event()

        def slow_sender(pkt: bytes) -> None:
            sent.append(pkt)
            started.set()
            release.wait(timeout=1.0)

        f1 = build_direct_frame({0: 0x111111})
        f2 = build_direct_frame({0: 0x222222})
        f3 = build_direct_frame({0: 0x333333})

        t = threading.Thread(target=lambda: coal.enqueue_and_drain(f1, slow_sender))
        t.start()
        started.wait(1.0)
        # While f1 is in flight, submit f2 and then f3; f2 must coalesce into f3
        coal.enqueue_and_drain(f2, slow_sender)
        coal.enqueue_and_drain(f3, slow_sender)
        release.set()
        t.join(1.0)

        self.assertEqual(sent, [f1, f3])
        self.assertGreaterEqual(coal.frames_coalesced, 1)

        # Submitting duplicate frame f3 must dedupe without sending
        self.assertFalse(coal.enqueue_and_drain(f3, lambda _p: sent.append(_p)))
        self.assertEqual(coal.frames_deduped, 1)

    def test_linux_hid_descriptor_parser(self) -> None:
        # Minimal HID report descriptor declaring UsagePage 0xFF00 with Feature IDs 5 (5B) and 6 (1031B)
        desc = bytes([
            0x06, 0x00, 0xFF,       # Usage Page (0xFF00)
            0x09, 0x01,             # Usage (1)
            0x85, 0x05,             # Report ID (5)
            0x75, 0x08,             # Report Size (8)
            0x95, 0x05,             # Report Count (5)
            0xB1, 0x02,             # Feature
            0x85, 0x06,             # Report ID (6)
            0x75, 0x08,             # Report Size (8)
            0x96, 0x07, 0x04,       # Report Count (1031)
            0xB1, 0x02,             # Feature
        ])
        up, feats = parse_hid_feature_report_ids(desc)
        self.assertEqual(up, 0xFF00)
        self.assertEqual(feats[5], 6)
        self.assertEqual(feats[6], 1032)


class DeviceBackupAndEffectsTests(unittest.TestCase):
    def test_auto_backup_write_verify_and_restore(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mock = MockHidTransport()
            dev = K668Device(mock, backup_dir=Path(td), fast_timing=True)
            with dev:
                orig_general = bytes(mock.blocks[ADDR_GENERAL])
                orig_keymap = bytes(mock.blocks[ADDR_KEYMAP])

                dev.set_lighting_mode("sine_wave", speed=4, brightness=3, rainbow=False, color=2)
                dev.bind_m_keys_f13_f16()

                backups = dev.list_backups()
                self.assertEqual(len(backups), 1)

                st = dev.read_full_state()
                self.assertEqual(st["lighting"]["active_hw"], 13)
                m1 = next(k for k in st["keys"] if k["id"] == "m1")
                self.assertEqual(m1["normal"]["label"], "F13")

                dev.restore_backup(backups[0]["path"])
                self.assertEqual(bytes(mock.blocks[ADDR_GENERAL]), orig_general)
                self.assertEqual(bytes(mock.blocks[ADDR_KEYMAP]), orig_keymap)

    def test_live_effects_reactive_and_shortcut_highlight(self) -> None:
        mock = MockHidTransport()
        dev = K668Device(mock, fast_timing=True)
        dev.open()
        eng = LiveEffectEngine(dev, active_app_provider=lambda: "Code.exe - main.py")
        eng.update_config({
            "effect": "solid",
            "color1": "#FFFFFF",
            "reactive_mode": "ripple",
            "reactive_color": "#00FF00",
            "reactive_rainbow": False,
            "shortcut_highlighting": True,
            "shortcut_dim_bg": 0.2,
        })

        # Without Ctrl held, app_code rule highlights F5 green (#22C55E), space white (#FFFFFF)
        f_base = eng.render_frame(now=100.0, app_name="Code.exe", active_mods=set())
        self.assertEqual(f_base[KEY_BY_ID["f5"].matrix_idx], 0x22C55E)
        self.assertEqual(f_base[KEY_BY_ID["space"].matrix_idx], 0xFFFFFF)

        # With Ctrl held, mod_ctrl highlights C cyan (#00E5FF) and dims space to ~20%
        f_ctrl = eng.render_frame(now=100.0, app_name="Code.exe", active_mods={"ctrl"})
        self.assertEqual(f_ctrl[KEY_BY_ID["c"].matrix_idx], 0x00E5FF)
        self.assertEqual(f_ctrl[KEY_BY_ID["space"].matrix_idx], parse_hex_color("#333333"))

        # Reactive pulse brightens key cleanly
        eng.update_config({"color1": "#000000", "shortcut_highlighting": False, "reactive_mode": "highlight"})
        eng.trigger_key("w")
        f_react = eng.render_frame()
        self.assertGreater(f_react[KEY_BY_ID["w"].matrix_idx], 0)
        dev.close()


class MacroEngineTests(unittest.TestCase):
    def test_macro_modes_record_and_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sender = MockInputSender()
            engine = MacroEngine(
                sender=sender,
                store_path=Path(td) / "macros.json",
                app_provider=lambda: "WindowsTerminal.exe",
            )
            m = engine.upsert_macro({
                "id": "test_once",
                "name": "Copy Pasta",
                "enabled": True,
                "trigger_key": "f13",
                "trigger_modifiers": ["ctrl"],
                "app_filter": "terminal",
                "play_mode": "once",
                "suppress_trigger": True,
                "steps": [
                    {"type": "text", "text": "ls"},
                    {"type": "key_tap", "key": "enter"},
                ],
            })
            self.assertEqual(m.id, "test_once")

            # Missing required Ctrl -> does not suppress or run
            self.assertFalse(engine.handle_input_event("key", "f13", True, set()))
            engine.handle_input_event("key", "f13", False, set())

            # With Ctrl -> suppresses trigger and executes text + enter
            self.assertTrue(engine.handle_input_event("key", "f13", True, {"ctrl"}))
            time.sleep(0.15)
            engine.handle_input_event("key", "f13", False, {"ctrl"})
            self.assertIn(("text", "ls"), sender.events)
            self.assertIn(("key_down", "enter"), sender.events)
            self.assertIn(("key_up", "enter"), sender.events)

            # While-held loop + safe release cleanup when stopped
            sender.events.clear()
            engine.upsert_macro({
                "id": "hold_test",
                "name": "Hold Down Up",
                "enabled": True,
                "trigger_key": "f14",
                "play_mode": "while_held",
                "suppress_trigger": True,
                "steps": [
                    {"type": "key_down", "key": "a"},
                    {"type": "delay", "ms": 30},
                ],
            })
            engine.handle_input_event("key", "f14", True, set())
            time.sleep(0.05)
            engine.handle_input_event("key", "f14", False, set())
            time.sleep(0.08)
            self.assertIn(("key_down", "a"), sender.events)
            self.assertIn(("key_up", "a"), sender.events)

            # Live recording + Esc auto-stop
            engine.start_recording(include_mouse=True, stop_key="esc")
            engine.handle_input_event("key", "w", True, set())
            time.sleep(0.015)
            engine.handle_input_event("key", "w", False, set())
            self.assertTrue(engine.handle_input_event("key", "esc", True, set()))
            self.assertFalse(engine.is_recording())
            steps = engine.stop_recording()
            self.assertGreaterEqual(len(steps), 2)


class DaemonHttpAndCliTests(unittest.TestCase):
    def test_http_api_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_dir = Path(td)
            mock_sender = MockInputSender()
            ctrl = K668Controller(mock=True, sender=mock_sender, enable_hooks=False, config_dir=cfg_dir)
            ctrl.start()
            srv, port = start_http_server(ctrl, host="127.0.0.1", port=0)
            base = f"http://127.0.0.1:{port}"

            def req(path: str, body=None):
                data = None if body is None else json.dumps(body).encode("utf-8")
                headers = {"Content-Type": "application/json"} if body is not None else {}
                r = urllib.request.Request(base + path, data=data, headers=headers)
                with urllib.request.urlopen(r, timeout=3.0) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))

            try:
                code, st = req("/api/state")
                self.assertEqual(code, 200)
                self.assertTrue(st["connected"])
                self.assertEqual(len(st["layout"]), 108)
                self.assertEqual(st["hardware"]["fn_slots"]["total"], 48)
                free0 = st["hardware"]["fn_slots"]["free"]

                # Bind Fn + Q cleanly to an unused F13..F24 key + auto-create linked Macro
                code, fn_res = req("/api/hw/fn_macro", {"key_id": "q", "create_macro": True, "name": "Fn Q Clip"})
                self.assertEqual(code, 200)
                self.assertEqual(fn_res["binding"]["key_id"], "q")
                self.assertTrue(fn_res["binding"]["trigger_key"].startswith("f"))
                self.assertEqual(fn_res["hardware"]["fn_slots"]["free"], free0 - 1)

                # Clear & free Fn + Q slot cleanly
                code, clr_res = req("/api/hw/fn_clear", {"key_id": "q"})
                self.assertEqual(code, 200)
                self.assertEqual(clr_res["hardware"]["fn_slots"]["free"], free0)

                code, hw_res = req("/api/hw/mode", {"hw": 10, "speed": 4, "brightness": 3, "color": 1, "rainbow": False})
                self.assertEqual(hw_res["hardware"]["lighting"]["active_hw"], 10)

                code, mk_res = req("/api/hw/keymap/m_keys", {"action": "f13_f16"})
                m4 = next(k for k in mk_res["hardware"]["keys"] if k["id"] == "m4")
                self.assertEqual(m4["normal"]["label"], "F16")

                code, cm_res = req("/api/hw/custom", {"preset": 2, "colors": {"w": "#FF0000", "s": "#00FF00"}, "activate": True})
                self.assertEqual(cm_res["hardware"]["lighting"]["active_hw"], 21)

                code, prof_res = req("/api/profiles/save", {"name": "FPS"})
                self.assertTrue(any(p["name"] == "FPS" for p in prof_res["profiles"]))

                # Static HTML UI & JS load cleanly
                with urllib.request.urlopen(f"{base}/index.html", timeout=2.0) as html_resp:
                    html = html_resp.read().decode("utf-8")
                    self.assertIn("Redragon K668 Studio", html)
                    self.assertIn("Holding Fn + Key", html)
                with urllib.request.urlopen(f"{base}/app.js", timeout=2.0) as js_resp:
                    js = js_resp.read().decode("utf-8")
                    self.assertIn("/api/hw/fn_macro", js)
            finally:
                srv.shutdown()
                srv.server_close()
                ctrl.stop()

    def test_cli_mock_smoke(self) -> None:
        self.assertEqual(k668ctl.main(["--mock", "info"]), 0)
        self.assertEqual(k668ctl.main(["--mock", "status"]), 0)
        self.assertEqual(k668ctl.main(["--mock", "rgb", "sine_wave", "--speed", "3", "--rainbow"]), 0)
        self.assertEqual(k668ctl.main(["--mock", "mkeys", "f13"]), 0)
        self.assertEqual(k668ctl.main(["--mock", "layer2", "menu"]), 0)
        self.assertEqual(k668ctl.main(["--mock", "live", "ocean", "--duration", "0.2", "--no-hooks"]), 0)

    def test_layer2_unlimited_and_macos_helpers(self) -> None:
        from k668.hid_transport import MacOSHidTransport
        from k668.input_hooks import GlobalInputMonitor, mac_vk_to_key_id

        self.assertEqual(mac_vk_to_key_id(0x00), "a")
        self.assertEqual(mac_vk_to_key_id(0x69), "f13")
        mac_t = MacOSHidTransport()
        self.assertFalse(mac_t.is_open)

        with tempfile.TemporaryDirectory() as td:
            sender = MockInputSender()
            ctrl = K668Controller(mock=True, sender=sender, enable_hooks=False, config_dir=Path(td))
            ctrl.start()
            # Bind Menu -> F24 in hardware flash (uses 0 of 48 Fn slots!)
            fn_free_before = ctrl.get_full_state(refresh=True)["hardware"]["fn_slots"]["free"]
            hw = ctrl.bind_layer2_key("menu")
            self.assertEqual(hw["fn_slots"]["free"], fn_free_before)
            menu_key = next(k for k in hw["keys"] if k["id"] == "menu")
            self.assertEqual(menu_key["normal"]["label"], "F24")

            ctrl.macro_engine.upsert_macro({
                "id": "l2_q_test",
                "name": "Layer2 Q -> Ctrl+A",
                "enabled": True,
                "trigger_key": "q",
                "trigger_modifiers": ["layer2"],
                "play_mode": "once",
                "suppress_trigger": True,
                "steps": [{"type": "key_tap", "key": "Ctrl+a"}],
            })
            # Plain Q without F24 held must pass through unsuppressed
            self.assertFalse(ctrl._on_global_input("key", "q", True, set()))
            self.assertFalse(ctrl._on_global_input("key", "q", False, set()))

            # Holding F24 activates 'layer2' modifier cleanly and suppresses F24 + Q
            self.assertTrue(ctrl.monitor._dispatch("key", "f24", True))
            self.assertIn("layer2", ctrl.monitor.active_modifiers())
            self.assertTrue(ctrl.monitor._dispatch("key", "q", True))
            time.sleep(0.15)
            self.assertTrue(ctrl.monitor._dispatch("key", "q", False))
            self.assertTrue(ctrl.monitor._dispatch("key", "f24", False))
            self.assertNotIn("layer2", ctrl.monitor.active_modifiers())
            self.assertIn(("key_down", "a"), sender.events)
            ctrl.stop()

    def test_pyqt6_studio_and_key_capture(self) -> None:
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QApplication
        from k668.qt_gui import K668MainWindow, decode_qt_key_capture

        self.assertEqual(
            decode_qt_key_capture(Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier, "a"),
            "Ctrl+A",
        )
        self.assertEqual(
            decode_qt_key_capture(Qt.Key.Key_BracketLeft, Qt.KeyboardModifier.ControlModifier, "["),
            "Ctrl+[",
        )
        self.assertEqual(
            decode_qt_key_capture(
                Qt.Key.Key_A,
                Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier,
                "a",
            ),
            "Ctrl+Alt+A",
        )
        self.assertEqual(
            decode_qt_key_capture(Qt.Key.Key_F13, Qt.KeyboardModifier.NoModifier, ""),
            "F13",
        )
        self.assertIsNone(decode_qt_key_capture(Qt.Key.Key_Control, Qt.KeyboardModifier.ControlModifier, ""))

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as td:
            ctrl = K668Controller(mock=True, sender=MockInputSender(), enable_hooks=False, config_dir=Path(td))
            ctrl.start()
            win = K668MainWindow(ctrl, with_tray=False)
            try:
                win._on_state_loaded(ctrl.get_full_state(refresh=True))
                win.tabs.setCurrentIndex(1)
                win.rb_layer_fn.setChecked(True)
                win._refresh_remap_views()
                win._on_canvas_click("q")
                win.rb_layer_l2.setChecked(True)
                win._refresh_remap_views()
                win._on_canvas_click("q")
                win.ed_remap_custom.setText("Ctrl+A")
                win._save_remap_async()
                self.assertIn("l2_q", ctrl.macro_engine.macros)
                win._new_macro_template("combo")
                app.processEvents()
            finally:
                win.force_quit()
                ctrl.stop()

    def test_standard_ttk_gui_smoke(self) -> None:
        from k668.gui import K668DesktopApp, decode_tk_key_capture

        # Regression: Windows Tkinter sets state bit 0x0008 when NumLock is ON;
        # pressing Ctrl+A must return "Ctrl+A", NEVER "Ctrl+Alt+A".
        self.assertEqual(
            decode_tk_key_capture(
                "a", keycode=0x41, state=0x000C, platform_name="win32",
                win32_mods={"ctrl": True, "shift": False, "alt": False, "win": False},
            ),
            "Ctrl+A",
        )
        self.assertEqual(
            decode_tk_key_capture(
                "bracketleft", keycode=0xDB, state=0x000C, platform_name="win32",
                win32_mods={"ctrl": True, "shift": False, "alt": False, "win": False},
            ),
            "Ctrl+[",
        )
        self.assertEqual(
            decode_tk_key_capture(
                "a", keycode=0x41, state=0x2000C, platform_name="win32",
                win32_mods={"ctrl": True, "shift": False, "alt": True, "win": False},
            ),
            "Ctrl+Alt+A",
        )
        # Bare modifiers must be ignored until main key arrives
        self.assertIsNone(decode_tk_key_capture("Control_L", keycode=0x11, state=0x0008, platform_name="win32"))

        if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
            return

        with tempfile.TemporaryDirectory() as td:
            ctrl = K668Controller(
                mock=True,
                sender=MockInputSender(),
                enable_hooks=False,
                config_dir=Path(td),
            )
            ctrl.start()
            try:
                app = K668DesktopApp(ctrl)
            except Exception:
                ctrl.stop()
                if sys.platform.startswith("linux"):
                    return
                raise
            try:
                app.root.withdraw()
                app._on_state_loaded(ctrl.get_full_state(refresh=True))
                app.kbd.redraw()
                self.assertEqual(len(app.kbd._rect_ids), 108)
                app.var_remap_layer.set("fn")
                app._refresh_remap_views()
                app._on_canvas_click("q")
                app._new_macro_template("combo")
                app.root.update_idletasks()
            finally:
                app.quit_app()
                ctrl.stop()

    def test_autostart_cross_platform_and_unified_binary(self) -> None:
        from PyQt6.QtWidgets import QApplication
        from k668.autostart import get_autostart_status, resolve_launch_command, set_autostart
        from k668.cli import unified_main
        from k668.qt_gui import K668MainWindow, build_app_icon

        # Frozen binary path resolution always adds --minimized when requested
        frozen_cmd = resolve_launch_command(
            minimized=True,
            frozen=True,
            executable="C:/Program Files/RedragonK668Driver/RedragonK668Driver.exe",
            platform_name="win32",
        )
        self.assertEqual(Path(frozen_cmd[0]).name, "RedragonK668Driver.exe")
        self.assertIn("--minimized", frozen_cmd)

        # Fake isolated Windows Registry stub (never modifies host HKCU)
        class _FakeKey:
            def __init__(self, store: dict) -> None:
                self._store = store

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class _FakeWinreg:
            HKEY_CURRENT_USER = object()
            KEY_READ = 1
            KEY_SET_VALUE = 2
            REG_SZ = 1

            def __init__(self) -> None:
                self.values: dict = {"RedragonK668Studio": '"old.exe"'}

            def OpenKey(self, _root, _subkey, _res=0, _sam=0):
                return _FakeKey(self.values)

            def CreateKeyEx(self, _root, _subkey, _res=0, _sam=0):
                return _FakeKey(self.values)

            def QueryValueEx(self, key, name):
                if name not in key._store:
                    raise FileNotFoundError(name)
                return key._store[name], self.REG_SZ

            def SetValueEx(self, key, name, _res, _rtype, val):
                key._store[name] = val

            def DeleteValue(self, key, name):
                if name not in key._store:
                    raise FileNotFoundError(name)
                del key._store[name]

        fake_reg = _FakeWinreg()
        win_on = set_autostart(
            True,
            minimized=True,
            command=[r"C:\Apps\RedragonK668Driver.exe", "--minimized"],
            platform_name="win32",
            _winreg=fake_reg,
        )
        self.assertTrue(win_on["enabled"])
        self.assertTrue(win_on["minimized"])
        self.assertNotIn("RedragonK668Studio", fake_reg.values)
        win_off = set_autostart(False, platform_name="win32", _winreg=fake_reg)
        self.assertFalse(win_off["enabled"])
        self.assertFalse(get_autostart_status(platform_name="win32", _winreg=fake_reg)["enabled"])

        # Linux XDG .desktop & macOS LaunchAgent .plist in isolated temp directories
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lin_on = set_autostart(
                True,
                minimized=True,
                command=["/opt/RedragonK668Driver", "--minimized"],
                config_home=root / "xdg",
                platform_name="linux",
            )
            self.assertTrue(lin_on["enabled"])
            self.assertTrue(lin_on["minimized"])
            self.assertTrue(Path(lin_on["location"]).exists())
            self.assertIn("--minimized", Path(lin_on["location"]).read_text(encoding="utf-8"))
            self.assertFalse(set_autostart(False, config_home=root / "xdg", platform_name="linux")["enabled"])

            mac_on = set_autostart(
                True,
                minimized=True,
                command=["/Applications/RedragonK668Driver.app/Contents/MacOS/RedragonK668Driver", "--minimized"],
                launch_agents_dir=root / "agents",
                platform_name="darwin",
            )
            self.assertTrue(mac_on["enabled"])
            self.assertTrue(mac_on["minimized"])
            self.assertTrue(Path(mac_on["location"]).exists())
            self.assertFalse(set_autostart(False, launch_agents_dir=root / "agents", platform_name="darwin")["enabled"])

        # Unified single-binary dispatcher handles CLI in both flag orders & help cleanly
        self.assertEqual(unified_main(["--mock", "status"]), 0)
        self.assertEqual(unified_main(["status", "--mock"]), 0)
        self.assertEqual(unified_main(["--help"]), 0)

        # Minimized launch state & UI autostart checkbox wiring
        app = QApplication.instance() or QApplication([])
        self.assertFalse(build_app_icon().isNull())
        with tempfile.TemporaryDirectory() as td:
            ctrl = K668Controller(mock=True, sender=MockInputSender(), enable_hooks=False, config_dir=Path(td))
            ctrl.start()
            win = K668MainWindow(ctrl, with_tray=False, minimized=True)
            try:
                self.assertTrue(win.started_minimized)
                self.assertTrue(hasattr(win, "chk_autostart"))
                st = ctrl.get_full_state(refresh=True)
                self.assertIn("autostart", st)
                win._on_state_loaded(st)
                app.processEvents()
            finally:
                win.force_quit()
                ctrl.stop()


if __name__ == "__main__":
    unittest.main()
