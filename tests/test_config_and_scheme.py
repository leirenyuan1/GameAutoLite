"""配置持久化、图片哈希去重、缺图保留与方案导入事务回归测试。"""
import base64
import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from importlib import import_module
from unittest.mock import Mock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QApplication, QMessageBox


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
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp = self.stack.enter_context(
            tempfile.TemporaryDirectory(prefix="gal_cfg_test_")
        )
        import config_manager

        self.cfg_path = os.path.join(self.tmp, "config.json")
        self.shots_dir = os.path.join(self.tmp, "screenshots")
        self.stack.enter_context(patch.object(config_manager, "CONFIG_FILE", self.cfg_path))
        self.stack.enter_context(patch.object(config_manager, "SCREENSHOTS_DIR", self.shots_dir))

        from hotkey_manager import HotkeyManager
        for name, val in {
            "register_all": [],
            "unregister_all": None,
            "add_hotkey": True,
            "remove_hotkey": None,
        }.items():
            self.stack.enter_context(patch.object(HotkeyManager, name, return_value=val))

        for mod_name in ("pages.stop_conditions_page", "widgets.task_card", "main_window"):
            mod = import_module(mod_name)
            if hasattr(mod, "CONFIG_FILE"):
                self.stack.enter_context(patch.object(mod, "CONFIG_FILE", self.cfg_path))
            if hasattr(mod, "SCREENSHOTS_DIR"):
                self.stack.enter_context(patch.object(mod, "SCREENSHOTS_DIR", self.shots_dir))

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
        self.assertFalse(os.path.exists(self.cfg_path + ".tmp"))

        with patch("builtins.open", side_effect=PermissionError("read only")):
            ok = config_manager.save_config({"scan_interval": 100}, [])
        self.assertFalse(ok)
        self.assertFalse(os.path.exists(self.cfg_path + ".tmp"))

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

    def test_scheme_replace_with_empty_or_invalid_tasks_keeps_existing_cards(self):
        import main_window
        from pages import scheme_io

        with patch.object(main_window, "load_config", Mock(return_value=None)), \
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
                                patch.object(msg, "clickedButton", return_value=btn).start()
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


if __name__ == "__main__":
    unittest.main()
