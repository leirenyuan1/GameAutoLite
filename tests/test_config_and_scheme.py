"""配置持久化、图片哈希去重、缺图保留与方案导入事务回归测试。"""
import base64
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QApplication

try:
    from _test_helpers import setup_isolated_env
except ImportError:
    from tests._test_helpers import setup_isolated_env


def _make_png_bytes(width: int = 8, height: int = 8, color: int = 0xFF2196F3) -> bytes:
    img = QImage(width, height, QImage.Format.Format_ARGB32)
    img.fill(color)
    buf_path = None
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
        buf_path = tf.name
    try:
        img.save(buf_path, "PNG")
        with open(buf_path, "rb") as f:
            return f.read()
    finally:
        if buf_path and os.path.exists(buf_path):
            os.remove(buf_path)


class ConfigAndSchemeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.stack, self.tmp, self.cfg_path, self.shots_dir = setup_isolated_env(
            self, prefix="gal_cfg_test_", mock_config_io=False
        )

    def _window(self):
        from main_window import MainWindow

        win = MainWindow()
        self.addCleanup(win.close)
        return win

    def _import(self, win, data, mode="替换", apply_stop="是"):
        from pages import scheme_io

        path = os.path.join(self.tmp, "import.galt")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        messages = []

        def respond(_win, msg):
            messages.append(f"{msg.windowTitle()} {msg.text()} {msg.informativeText()}")
            choice = {"导入方案": mode, "导入停止条件": apply_stop}.get(msg.windowTitle())
            if choice:
                button = next(b for b in msg.buttons() if b.text() == choice)
                if "已禁用替换" in msg.informativeText() and choice == "替换":
                    self.assertFalse(button.isEnabled())
                self.stack.enter_context(patch.object(msg, "clickedButton", return_value=button))

        with patch.object(scheme_io.QFileDialog, "getOpenFileName", return_value=(path, "")), \
             patch.object(scheme_io, "exec_msgbox_centered", side_effect=respond):
            scheme_io.import_scheme_dialog(win)
        return "\n".join(messages)

    def test_hashed_filename_does_not_stack_on_repeated_export_import(self):
        import config_manager

        raw_png = _make_png_bytes()
        b64 = base64.b64encode(raw_png).decode("utf-8")
        item = {"image_filename": "capture_123.png", "image_data": b64, "image_path": ""}

        for _ in range(4):
            config_manager.restore_task_image(item)
            item["image_filename"] = os.path.basename(item["image_path"])

        files = os.listdir(self.shots_dir)
        self.assertEqual(len(files), 1)
        self.assertRegex(files[0], r"^capture_123_[0-9a-f]{8}\.png$")

        stop_path = None
        for _ in range(4):
            stop_path = config_manager.restore_stop_image(
                os.path.basename(stop_path) if stop_path else "stop.png",
                b64,
                None,
            )
        self.assertEqual(len(os.listdir(self.shots_dir)), 2)
        self.assertRegex(os.path.basename(stop_path), r"^stop_[0-9a-f]{8}\.png$")

    def test_save_config_returns_false_and_cleans_tmp_on_failure(self):
        import config_manager

        self.assertTrue(config_manager.save_config({"scan_interval": 200}, []))
        self.assertEqual([fn for fn in os.listdir(self.tmp) if fn.endswith(".tmp")], [])

        with patch("builtins.open", side_effect=PermissionError("read only")):
            ok = config_manager.save_config({"scan_interval": 100}, [])
        self.assertFalse(ok)
        self.assertEqual([fn for fn in os.listdir(self.tmp) if fn.endswith(".tmp")], [])

        with patch("os.replace", side_effect=PermissionError("replace blocked")):
            ok2 = config_manager.save_config({"scan_interval": 100}, [])
        self.assertFalse(ok2)
        self.assertEqual([fn for fn in os.listdir(self.tmp) if fn.endswith(".tmp")], [])

    def test_corrupt_config_creates_bak_and_reports_warning(self):
        import config_manager

        self.assertEqual(config_manager.load_config_result(), (None, None))
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write("{broken json")

        data, warning = config_manager.load_config_result()
        self.assertIsNone(data)
        self.assertIsNotNone(warning)
        baks = [fn for fn in os.listdir(self.tmp) if ".corrupt." in fn and fn.endswith(".bak")]
        self.assertEqual(len(baks), 1)

    def test_utf8_bom_is_accepted_for_configs_and_schemes(self):
        import config_manager

        tasks = [{"name": "保留任务"}]
        scheme = os.path.join(self.tmp, "旧方案.galt")
        for path in (self.cfg_path, scheme):
            with open(path, "w", encoding="utf-8-sig") as f:
                json.dump({"tasks": tasks}, f, ensure_ascii=False)
        self.assertEqual(config_manager.load_config_status(), ({"tasks": tasks}, None, False))
        self.assertEqual(config_manager.parse_scheme_file(scheme)[0], tasks)
        self.assertFalse(any(".corrupt." in name for name in os.listdir(self.tmp)))

    def test_excessive_json_nesting_uses_existing_corrupt_file_protection(self):
        import config_manager

        with open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write("[" * 3000 + "]" * 3000)
        with patch.object(config_manager, "_backup_corrupt_config", return_value=None):
            data, warning, blocked = config_manager.load_config_status()
        self.assertIsNone(data)
        self.assertTrue(blocked)
        self.assertIn("损坏", warning)
        with self.assertRaisesRegex(ValueError, "嵌套"):
            config_manager.parse_scheme_file(self.cfg_path)

    def test_captures_never_overwrite_an_existing_timestamp(self):
        import numpy as np
        from pages import utils

        window = Mock()
        frame = np.full((8, 8, 3), 20, dtype=np.uint8)
        with patch.object(utils.time, "time", return_value=1700000000), \
             patch.object(utils.overlay_selector, "get_region_with_image", return_value=((0, 0, 8, 8), frame)):
            for prefix in ("capture", "stop_capture"):
                first = utils.capture_screen_region_image(window, "", prefix, self.shots_dir)
                with open(first, "rb") as f:
                    original = f.read()
                frame[:] += 20
                second = utils.capture_screen_region_image(window, "", prefix, self.shots_dir)
                self.assertNotEqual(first, second)
                self.assertRegex(os.path.basename(second), rf"^{prefix}_\d{{13}}\.png$")
                with open(first, "rb") as f:
                    self.assertEqual(f.read(), original)
                with open(second, "rb") as f:
                    self.assertNotEqual(f.read(), original)
        self.assertEqual(window.restore_after_selection.call_count, 4)

    def test_missing_image_path_preserved_across_load_and_save(self):
        from widgets.task_card import CollapsibleTaskCard
        from pages.stop_conditions_page import StopConditionsPage

        missing_task_img = os.path.join(self.shots_dir, "missing_target.png")
        missing_stop_img = os.path.join(self.shots_dir, "missing_stop.png")

        card = CollapsibleTaskCard()
        self.addCleanup(card.close)
        card.from_dict({
            "name": 12345,
            "image_path": missing_task_img,
            "click_on_match": False,
            "multi_region": False,
        })
        self.assertEqual(card._image_path, missing_task_img)
        self.assertFalse(card.check_image_exists())
        self.assertEqual(card.img_preview.text(), "图片文件已丢失")
        self.assertEqual(card.to_dict()["image_path"], missing_task_img)

        dummy_win = Mock()
        dummy_win.prepare_selection_mode = Mock(return_value=None)
        page = StopConditionsPage(dummy_win)
        self.addCleanup(page.close)
        page.apply_stop_conditions({
            "enabled": True,
            "image_match_stop": {"enabled": True, "image_path": missing_stop_img, "threshold": 90},
        })
        self.assertEqual(page.stop_image_path, missing_stop_img)
        self.assertFalse(page.chk_stop_cond3.isChecked())
        self.assertEqual(page.stop_img_preview.text(), "图片已丢失")

    def test_moved_config_reconnects_only_identifiable_archived_images(self):
        import config_manager

        raw = _make_png_bytes()
        old_dir = os.path.join(self.tmp, "旧版", "screenshots")
        os.makedirs(old_dir)
        current = config_manager.store_image_bytes("奖励.png", raw)
        old = os.path.join(old_dir, os.path.basename(current))
        stop_name = "stop_capture_1700000000000.png"
        local_stop = os.path.join(self.shots_dir, stop_name)
        with open(local_stop, "wb") as f:
            f.write(raw)
        other = os.path.join(self.tmp, "用户图片", os.path.basename(current))
        conflict = os.path.join(old_dir, "capture_1700000000001.png")
        with open(conflict, "wb") as f:
            f.write(raw)
        with open(os.path.join(self.shots_dir, os.path.basename(conflict)), "wb") as f:
            f.write(_make_png_bytes(color=0xFF123456))
        stale = os.path.join(old_dir, "错误_00000000.png")
        with open(os.path.join(self.shots_dir, os.path.basename(stale)), "wb") as f:
            f.write(raw)
        tasks = [{"name": str(i), "image_path": path} for i, path in enumerate((old, other, conflict, stale))]
        stop = {"enabled": True, "image_path": os.path.join(old_dir, stop_name)}
        self.assertTrue(config_manager.save_config({"stop_conditions": {"image_match_stop": stop}}, tasks))
        win = self._window()
        self.assertEqual([c._image_path for c in win._task_cards], [current, other, conflict, stale])
        self.assertEqual(win._stop_image_path, local_stop)
        self.assertTrue(win.chk_stop_cond3.isChecked())
        self.assertTrue(win._save_config())
        with open(self.cfg_path, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["tasks"][0]["image_path"], current)
        self.assertEqual(saved["settings"]["stop_conditions"]["image_match_stop"]["image_path"], local_stop)

    def test_unreadable_config_is_protected_even_when_exists_reports_false(self):
        import config_manager

        with patch("os.path.exists", return_value=False), patch("builtins.open", side_effect=PermissionError):
            data, warning, blocked = config_manager.load_config_status()
        self.assertIsNone(data)
        self.assertTrue(warning)
        self.assertTrue(blocked)

    def test_legacy_boolean_values_and_thresholds_agree_across_pages(self):
        import config_manager

        settings = {"always_on_top": "false", "auto_minimize": "0", "hotkeys_enabled": "false",
                    "show_floating_widget": "off", "hotkeys": [{"key": "f8", "enabled": "FALSE"}],
                    "stop_conditions": {"enabled": "0", "run_time_limit": {"enabled": "false"},
                                        "image_match_stop": {"threshold": "0.86"}}}
        task = {"name": "旧任务", "enabled": "false", "click_on_match": "0", "multi_region": "true",
                "threshold": "0.86"}
        self.assertTrue(config_manager.save_config(settings, [task]))
        win = self._window()
        card = win._task_cards[0].to_dict()
        self.assertFalse(card["enabled"] or card["click_on_match"])
        self.assertTrue(card["multi_region"])
        self.assertEqual(card["threshold"], 86)
        self.assertEqual(win.slider_stop_threshold.value(), 86)
        self.assertFalse(win.chk_stop_enabled.isChecked() or win.chk_stop_cond2.isChecked())
        self.assertFalse(win.chk_top.isChecked() or win.chk_auto_minimize.isChecked() or win.chk_floating.isChecked())
        self.assertFalse(win._settings_page.chk_hotkeys_enabled.isChecked())
        self.assertFalse(win._settings_page._hotkeys[0]["enabled"])
        messages = self._import(win, {"tasks": [task], "stop_conditions": settings["stop_conditions"]}, "新增")
        self.assertNotIn("导入停止条件", messages)

    def test_scheme_replace_with_empty_or_invalid_tasks_keeps_existing_cards(self):
        import main_window
        from pages import scheme_io

        with patch.object(main_window, "load_config_status", return_value=(None, None, False)), \
             patch.object(main_window, "save_config", Mock(return_value=True)):
            win = main_window.MainWindow()
            self.addCleanup(win.close)
            win._task_cards[0].name_edit.setText("原有任务")

            bad_galt = os.path.join(self.tmp, "bad.galt")
            with open(bad_galt, "w", encoding="utf-8") as f:
                json.dump({"tasks": ["not-a-dict", 123]}, f)

            with patch.object(scheme_io.QFileDialog, "getOpenFileName", return_value=(bad_galt, "")):
                with patch.object(scheme_io, "exec_msgbox_centered") as mock_exec:
                    def _click_replace(_win, msg):
                        for btn in msg.buttons():
                            if btn.text() == "替换":
                                msg.setResult(0)
                                msg._clicked = btn
                                self.stack.enter_context(patch.object(msg, "clickedButton", return_value=btn))
                                break
                    mock_exec.side_effect = _click_replace
                    scheme_io.import_scheme_dialog(win)

            self.assertEqual(len(win._task_cards), 1)
            self.assertEqual(win._task_cards[0].name_edit.text(), "原有任务")

    def test_dashboard_history_rejects_negative_nan_and_bool_values(self):
        from pages.dashboard_page import DashboardPage

        dp = DashboardPage()
        self.addCleanup(dp.close)
        dp.load_stats_history({
            "total_run_seconds": -50,
            "total_scans": True,
            "total_scan_cost_ms": float("nan"),
            "total_matches": float("inf"),
            "total_clicks": "12",
            "task_stats": {
                "T1": {"matches": -3, "clicks": False, "total_score": float("inf")},
            },
        })
        self.assertEqual(dp._history["total_run_seconds"], 0.0)
        self.assertEqual(dp._history["total_scans"], 0)
        self.assertEqual(dp._history["total_scan_cost_ms"], 0.0)
        self.assertEqual(dp._history["total_matches"], 0)
        self.assertEqual(dp._history["total_clicks"], 12)
        self.assertEqual(dp._history["task_stats"]["T1"], {"matches": 0, "clicks": 0, "total_score": 0.0})

    def test_hashed_filename_sanitizes_illegal_chars_and_export_handles_bad_cond3(self):
        import config_manager

        name = config_manager._build_hashed_filename('bad:name*?<"|.weird!ext', b"abc")
        self.assertRegex(name, r"^bad_name_[0-9a-f]{8}\.png$")
        for ch in '<>:"/\\|?*':
            self.assertNotIn(ch, name)

        exported = config_manager.export_scheme([], {"enabled": True, "image_match_stop": "not-a-dict"}, None)
        self.assertEqual(exported["stop_conditions"]["image_match_stop"], "not-a-dict")

    def test_oserror_or_failed_backup_blocks_auto_save_on_close_to_preserve_config(self):
        import config_manager
        import main_window

        precious_cfg = {
            "settings": {
                "scan_interval": 350,
                "stats_history": {"total_clicks": 9999, "total_matches": 888},
            },
            "tasks": [{"name": "宝贵挂机任务", "enabled": True, "click_on_match": True}],
        }
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(precious_cfg, f, ensure_ascii=False)

        orig_open = open

        def _locked_cfg_open(file, *args, **kwargs):
            if os.path.abspath(str(file)) == os.path.abspath(self.cfg_path):
                raise PermissionError("temporarily locked by antivirus")
            return orig_open(file, *args, **kwargs)

        # 启动期间读取遇到临时 OSError，进入保护模式
        with patch("builtins.open", side_effect=_locked_cfg_open):
            win = main_window.MainWindow()
        self.assertTrue(win._config_save_blocked)

        # 解除文件占用后用户直接关闭窗口，原 config.json 必须毫发无损，绝不被空白默认配置覆盖
        win.close()
        with open(self.cfg_path, "r", encoding="utf-8") as f:
            after_close = json.load(f)
        self.assertEqual(after_close["tasks"][0]["name"], "宝贵挂机任务")
        self.assertEqual(after_close["settings"]["stats_history"]["total_clicks"], 9999)

        # 若配置损坏且备份也失败，同样必须置保护位防止静默覆盖
        raw_broken = "{broken_but_unbacked_up"
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write(raw_broken)
        with patch.object(config_manager, "_backup_corrupt_config", return_value=None):
            win2 = main_window.MainWindow()
        self.assertTrue(win2._config_save_blocked)
        win2.close()
        with open(self.cfg_path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), raw_broken)

    def test_atomic_write_concurrent_threads_no_tmp_collision_or_leftover(self):
        import config_manager

        target = os.path.join(self.shots_dir, "concurrent_target.png")
        errors: list[Exception] = []
        barrier = threading.Barrier(6)

        def _worker(idx: int) -> None:
            payload = f"payload-{idx}-".encode("utf-8") * 64
            try:
                barrier.wait(timeout=5.0)
                for _ in range(5):
                    config_manager._write_bytes_atomic(target, payload)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)

        self.assertEqual(errors, [])
        self.assertTrue(os.path.isfile(target))
        self.assertEqual([fn for fn in os.listdir(self.shots_dir) if fn.endswith(".tmp")], [])

    def test_write_scheme_file_atomic_and_directory_image_paths_ignored(self):
        import config_manager

        os.makedirs(self.shots_dir, exist_ok=True)
        # 目录路径不得被误当作图片文件嵌入方案或还原
        exported = config_manager.export_scheme(
            [{"name": "目录路径任务", "image_path": self.shots_dir}],
            {"enabled": False},
            self.shots_dir,
        )
        self.assertNotIn("image_filename", exported["tasks"][0])
        self.assertNotIn("image_data", exported["tasks"][0])
        self.assertNotIn("stop_image_filename", exported)
        self.assertEqual(config_manager.archive_local_image(self.shots_dir), self.shots_dir)
        self.assertIsNone(config_manager.restore_stop_image("", "", self.shots_dir))

        galt_target = os.path.join(self.tmp, "concurrent.galt")
        errors: list[Exception] = []
        barrier = threading.Barrier(4)

        def _writer(idx: int) -> None:
            try:
                barrier.wait(timeout=5.0)
                for _ in range(4):
                    config_manager.write_scheme_file(galt_target, {"tasks": [{"name": f"T{idx}"}]})
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=_writer, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)

        self.assertEqual(errors, [])
        self.assertFalse(any(t.is_alive() for t in threads))
        with open(galt_target, "r", encoding="utf-8") as f:
            saved = json.load(f)
        self.assertIn(saved, [{"tasks": [{"name": f"T{i}"}]} for i in range(4)])
        with patch("os.replace", side_effect=PermissionError("blocked")), self.assertRaises(PermissionError):
            config_manager.write_scheme_file(galt_target, {"tasks": []})
        with open(galt_target, "r", encoding="utf-8") as f:
            self.assertEqual(json.load(f), saved)
        long_name = os.path.join(self.tmp, "a" * 240 + ".galt")
        tmp_path = config_manager._make_unique_tmp_path(long_name)
        self.assertEqual(os.path.dirname(tmp_path), self.tmp)
        self.assertLess(len(os.path.basename(tmp_path)), 40)
        self.assertEqual([fn for fn in os.listdir(self.tmp) if fn.endswith(".tmp")], [])

    def test_import_rejects_browser_demo_backup_prechecks_empty_and_dedups_nested_suffix(self):
        import config_manager
        import main_window
        from pages import scheme_io

        demo_json = os.path.join(self.tmp, "browser_demo.json")
        with open(demo_json, "w", encoding="utf-8") as f:
            json.dump({"format": "GameAutoLite browser demo", "version": 1, "config": {}}, f)
        with self.assertRaises(ValueError) as ctx:
            config_manager.parse_scheme_file(demo_json)
        self.assertIn("网页体验版", str(ctx.exception))

        bad_tasks_json = os.path.join(self.tmp, "bad_tasks_type.galt")
        with open(bad_tasks_json, "w", encoding="utf-8") as f:
            json.dump({"tasks": "not-a-list"}, f)
        with self.assertRaises(ValueError):
            config_manager.parse_scheme_file(bad_tasks_json)

        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump({
                "tasks": [
                    {"name": "领取奖励"},
                    {"name": "领取奖励(2)"},
                    {"name": "领取奖励(2)"},
                ],
            }, f, ensure_ascii=False)
        win = main_window.MainWindow()
        self.addCleanup(win.close)
        self.assertEqual(
            [c.name_edit.text() for c in win._task_cards],
            ["领取奖励", "领取奖励(2)", "领取奖励(3)"],
        )

        # 空任务方案应在询问“替换/新增”与“停止条件”前直接拦截提示失败
        empty_galt = os.path.join(self.tmp, "empty_tasks.galt")
        with open(empty_galt, "w", encoding="utf-8") as f:
            json.dump({"tasks": [], "stop_conditions": {"enabled": True}}, f)
        dialog_titles: list[str] = []
        with patch.object(scheme_io.QFileDialog, "getOpenFileName", return_value=(empty_galt, "")), \
             patch.object(scheme_io, "exec_msgbox_centered", side_effect=lambda _w, m: dialog_titles.append(m.windowTitle())):
            scheme_io.import_scheme_dialog(win)
        self.assertEqual(dialog_titles, ["导入失败"])

        # 追加导入含 (N) 后缀的重名任务时，应递增为 (4)、(5) 而非 (2)(2)
        append_galt = os.path.join(self.tmp, "append_dup.galt")
        with open(append_galt, "w", encoding="utf-8") as f:
            json.dump({"tasks": [{"name": "领取奖励(2)"}, {"name": "领取奖励"}]}, f, ensure_ascii=False)
        with patch.object(scheme_io.QFileDialog, "getOpenFileName", return_value=(append_galt, "")), \
             patch.object(main_window, "save_config", Mock(return_value=True)), \
             patch.object(scheme_io, "exec_msgbox_centered") as mock_exec:
            def _click_append(_win, msg):
                for btn in msg.buttons():
                    if btn.text() == "新增":
                        self.stack.enter_context(patch.object(msg, "clickedButton", return_value=btn))
                        break
            mock_exec.side_effect = _click_append
            scheme_io.import_scheme_dialog(win)

        self.assertEqual(
            [c.name_edit.text() for c in win._task_cards],
            ["领取奖励", "领取奖励(2)", "领取奖励(3)", "领取奖励(4)", "领取奖励(5)"],
        )

    def test_invalid_or_mixed_scheme_cannot_replace_and_protected_config_blocks_import(self):
        win = self._window()
        old = win._task_cards[0]
        mixed = {"tasks": [{"name": "新任务"}, {}, 7]}
        with patch.object(win, "_save_config") as save:
            for invalid in ({}, {"other": 1}, {"name": "  "}, {"enabled": {}}, {"threshold": []},
                            {"region": "错误"}, {"regions": [[]]}, {"delay_min": "错误"},
                            {"cooldown": -1}, {"cooldown": -0.5}, {"min_delay": 10.5},
                            {"click_count": 0}, {"click_count": 2.5}, {"threshold": "NaN"}):
                self.assertIn("导入失败", self._import(win, {"tasks": [invalid]}))
            for sc in (42, [], {"run_time_limit": "损坏"}, {"image_match_stop": []}):
                self.assertIn("导入失败", self._import(win, {"tasks": [{"name": "新任务"}], "stop_conditions": sc}))
            self.assertIn("已禁用替换", self._import(win, mixed))
            with patch.object(win, "_config_save_blocked", True):
                self.assertIn("保护", self._import(win, [{"name": "新任务"}]))
            save.assert_not_called()
            self.assertEqual(win._task_cards, [old])
        self._import(win, mixed, "新增")
        self.assertEqual(len(win._task_cards), 2)
        self.assertIs(win._task_cards[0], old)
        self.assertEqual(win._task_cards[1].name_edit.text(), "新任务")
        self.assertTrue(old.btn_down.isEnabled())
        self.assertFalse(win._task_cards[1].btn_down.isEnabled())

    def test_only_legacy_click_mode_is_still_a_valid_task(self):
        win = self._window()
        self.assertNotIn("导入失败", self._import(win, [{"click_mode": "double"}]))
        self.assertEqual(win._task_cards[0].to_dict()["click_count"], 2)
        self.assertNotIn("导入失败", self._import(win, [{"min_delay": "42"}, {"threshold": 0.86}]))
        self.assertEqual(win._task_cards[0].to_dict()["delay_min"], 42)
        self.assertEqual(win._task_cards[1].to_dict()["threshold"], 86)

    def test_shared_image_is_encoded_and_validated_once_per_operation(self):
        import config_manager
        from pages import scheme_io

        win = self._window()
        path = config_manager.store_image_bytes("重复.png", _make_png_bytes())
        win._task_cards[0]._image_path = path
        win._add_task({"name": "任务2", "image_path": path})
        win._stop_image_path = path
        dest = os.path.join(self.tmp, "重复.galt")
        with patch.object(scheme_io.QFileDialog, "getSaveFileName", return_value=(dest, "")), \
             patch.object(scheme_io, "exec_msgbox_centered"), \
             patch.object(base64, "b64encode", wraps=base64.b64encode) as encode, \
             patch.object(scheme_io.cv2, "imdecode", wraps=scheme_io.cv2.imdecode) as decode:
            win._on_export()
            self.assertEqual(encode.call_count, 1)
            self.assertEqual(decode.call_count, 1)
            with open(dest, encoding="utf-8") as f:
                exported = json.load(f)
            for task in exported["tasks"]:
                self.assertEqual(task["image_data"], exported["stop_image_data"])
            old_cards = win._task_cards.copy()
            self.assertNotIn("导入失败", self._import(win, exported))
            self.assertEqual(decode.call_count, 2)
            self.assertEqual([win._card_layout.indexOf(c) for c in old_cards], [-1, -1])
            self.assertEqual([win._card_layout.indexOf(c) for c in win._task_cards], [0, 1])
            self.assertEqual([c._image_path for c in win._task_cards], [path, path])
            self.assertEqual(win._stop_image_path, path)

    def test_import_save_failure_restores_tasks_stop_settings_and_move_buttons(self):
        import main_window

        win = self._window()
        win._add_task({"name": "第二项"})
        win.chk_stop_enabled.setChecked(True)
        win.chk_stop_cond1.setChecked(True)
        win.combo_stop_task.setCurrentIndex(1)
        self.assertTrue(win._save_config())
        with open(self.cfg_path, "rb") as f:
            saved = f.read()
        before = [c.to_dict() for c in win._task_cards]
        stop = win._collect_stop_conditions()
        win.chk_stop_cond3.setChecked(True)  # 用户还没选择图片，配置快照里会被标成禁用。
        cards = win._task_cards.copy()
        expanded = [c._expanded for c in cards]
        with patch.object(main_window, "save_config", return_value=False):
            for mode in ("替换", "新增"):
                messages = self._import(win, {"tasks": [{"name": "导入项"}],
                                              "stop_conditions": {"enabled": True}}, mode)
                self.assertIn("已恢复", messages)
                self.assertEqual(win._task_cards, cards)
                self.assertEqual([win._card_layout.indexOf(card) for card in cards], [0, 1])
                self.assertEqual([c.to_dict() for c in win._task_cards], before)
                self.assertEqual([c._expanded for c in win._task_cards], expanded)
                self.assertTrue(win.chk_stop_cond3.isChecked())
                self.assertEqual(win._collect_stop_conditions(), stop)
                self.assertEqual(win._global_settings["stop_conditions"], stop)
                self.assertFalse(win._task_cards[0].btn_up.isEnabled())
                self.assertTrue(win._task_cards[0].btn_down.isEnabled())
                self.assertTrue(win._task_cards[1].btn_up.isEnabled())
                self.assertFalse(win._task_cards[1].btn_down.isEnabled())
                with open(self.cfg_path, "rb") as f:
                    self.assertEqual(f.read(), saved)

            win.chk_stop_cond1.setChecked(False)
            win.combo_stop_task.setCurrentIndex(-1)
            self._import(win, [{"name": "导入项"}])
            self.assertEqual(win.combo_stop_task.currentIndex(), -1)

    def test_hash_path_collisions_preserve_directory_and_unrelated_file(self):
        import config_manager

        raw = _make_png_bytes()
        src = os.path.join(self.tmp, "目标.png")
        with open(src, "wb") as f:
            f.write(raw)
        occupied = os.path.join(self.shots_dir, config_manager._build_hashed_filename(src, raw))
        os.makedirs(occupied)
        second = config_manager.archive_local_image(src)
        self.assertTrue(os.path.isdir(occupied))
        self.assertTrue(os.path.isfile(second))
        self.assertEqual(os.path.dirname(second), self.shots_dir)
        with open(second, "wb") as f:
            f.write(b"old")
        encoded = base64.b64encode(raw).decode("ascii")
        item = config_manager.restore_task_image({"image_filename": src, "image_data": encoded})
        third = config_manager.restore_stop_image(src, encoded, None)
        self.assertEqual(item["image_path"], third)
        self.assertNotEqual(third, second)
        with open(second, "rb") as f:
            self.assertEqual(f.read(), b"old")
        with open(third, "rb") as f:
            self.assertEqual(f.read(), raw)

    def test_corrupt_embeds_abort_before_writing_or_falling_back_to_old_images(self):
        win = self._window()
        old = win._task_cards[0]
        raw = _make_png_bytes()
        encoded = base64.encodebytes(raw).decode("ascii")
        os.makedirs(self.shots_dir, exist_ok=True)
        old_image = os.path.join(self.shots_dir, "old.png")
        with open(old_image, "wb") as f:
            f.write(raw)
        task = {"name": "新任务", "image_filename": "old.png", "image_data": encoded}
        with patch.object(win, "_save_config") as save:
            for bad in ("!!!", "  ", "YWJj", 1):
                data = {"tasks": [{**task, "image_data": bad}]}
                self.assertIn("损坏", self._import(win, data))
            data = {"tasks": [task], "stop_image_filename": "old.png", "stop_image_data": "!!!"}
            self.assertIn("损坏", self._import(win, data))
            with patch("config_manager._write_bytes_atomic", side_effect=OSError("disk full")):
                self.assertIn("导入失败", self._import(win, {"tasks": [task]}))
            save.assert_not_called()
            self.assertEqual(win._task_cards, [old])
            self.assertEqual(os.listdir(self.shots_dir), ["old.png"])
        self._import(win, [{"name": "旧任务", "image_filename": "old.png"}])
        self.assertEqual(win._task_cards[0]._image_path, old_image)

    def test_missing_image_requires_confirmation_before_overwriting_scheme(self):
        from pages import scheme_io

        win = self._window()
        win._task_cards[0]._image_path = os.path.join(self.tmp, "已移走.png")
        dest = os.path.join(self.tmp, "备份.galt")
        with open(dest, "w", encoding="utf-8") as f:
            f.write("原方案")

        def accept(_win, msg):
            if msg.windowTitle() == "方案图片不完整":
                self.assertEqual(msg.defaultButton().text(), "取消")
                button = next(b for b in msg.buttons() if b.text() == "仍然覆盖")
                self.stack.enter_context(patch.object(msg, "clickedButton", return_value=button))

        with patch.object(scheme_io.QFileDialog, "getSaveFileName", return_value=(dest, "")), \
             patch.object(scheme_io, "exec_msgbox_centered") as message:
            win._on_export()
            self.assertEqual(message.call_args.args[1].windowTitle(), "方案图片不完整")
            with open(dest, encoding="utf-8") as f:
                self.assertEqual(f.read(), "原方案")
            message.side_effect = accept
            win._on_export()
            self.assertEqual(message.call_args.args[1].windowTitle(), "导出成功")
            with open(dest, encoding="utf-8") as f:
                self.assertNotIn("image_data", json.load(f)["tasks"][0])

    def test_export_corrupt_task_or_stop_image_preserves_existing_scheme(self):
        from pages import scheme_io

        win = self._window()
        bad = os.path.join(self.tmp, "损坏.png")
        dest = os.path.join(self.tmp, "旧方案.galt")
        with open(bad, "wb") as f:
            f.write(b"not a PNG")
        with open(dest, "w", encoding="utf-8") as f:
            f.write("原方案")
        with patch.object(scheme_io.QFileDialog, "getSaveFileName", return_value=(dest, "")), \
             patch.object(scheme_io, "exec_msgbox_centered") as message:
            for is_stop in (False, True):
                win._task_cards[0]._image_path = None if is_stop else bad
                win._stop_image_path = bad if is_stop else None
                win._on_export()
                msg = message.call_args.args[1]
                self.assertEqual(msg.windowTitle(), "导出失败")
                self.assertIn("停止条件" if is_stop else "任务1", msg.text())
                with open(dest, encoding="utf-8") as f:
                    self.assertEqual(f.read(), "原方案")

    def test_import_maps_only_incoming_names_and_never_reuses_previous_stop_image(self):
        win = self._window()
        raw = base64.encodebytes(_make_png_bytes()).decode("ascii")
        sc = {"enabled": True, "task_exec_count": {"enabled": True, "task_name": "领取(3)", "count": 7},
              "image_match_stop": {"enabled": True}}
        self._import(win, {"tasks": [{"name": n} for n in ("领取(2)", "领取(2)", "领取(3)")],
                           "stop_conditions": sc, "stop_image_data": raw})
        self.assertEqual(win._task_cards[2].name_edit.text(), "领取(3)")
        self.assertEqual(win.combo_stop_task.currentText(), "领取(3)")
        self.assertTrue(win.chk_stop_cond1.isChecked())
        self.assertTrue(os.path.isfile(win._stop_image_path))
        self._import(win, {"tasks": [{"name": "领取(3)"}], "stop_conditions": sc}, "新增")
        self.assertEqual(win.combo_stop_task.currentText(), win._task_cards[-1].name_edit.text())
        self.assertNotEqual(win.combo_stop_task.currentText(), "领取(3)")
        self.assertIsNone(win._stop_image_path)
        self.assertFalse(win.chk_stop_cond3.isChecked())
        messages = self._import(win, {"tasks": [{"name": "其他"}], "stop_conditions": sc}, "新增")
        self.assertIn("找不到停止条件一", messages)
        self.assertFalse(win.chk_stop_cond1.isChecked())
        self.assertEqual(win._collect_stop_conditions()["task_exec_count"]["task_name"], "")
        win.chk_stop_cond1.setChecked(True)
        win._refresh_stop_task_combo()
        self.assertEqual(win.combo_stop_task.currentIndex(), -1)
        self.assertFalse(win._collect_stop_conditions()["task_exec_count"]["enabled"])
        restored = self._window()
        self.assertEqual(restored.combo_stop_task.currentIndex(), -1)
        self.assertFalse(restored.chk_stop_cond1.isChecked())


if __name__ == "__main__":
    unittest.main()
