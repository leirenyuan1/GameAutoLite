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


if __name__ == "__main__":
    unittest.main()
