"""主窗口、浮窗坐标记忆、代次过滤、部分点击与选区防护边界测试。"""
import os
import tempfile
import time
import unittest
from contextlib import ExitStack
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PyQt6.QtCore import QCoreApplication, QEvent, QPoint
from PyQt6.QtWidgets import QApplication


class UIEdgeCasesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        tmp = self.stack.enter_context(tempfile.TemporaryDirectory(prefix="gal_ui_edge_"))
        import config_manager

        replacements = {
            "CONFIG_FILE": os.path.join(tmp, "config.json"),
            "SCREENSHOTS_DIR": os.path.join(tmp, "screenshots"),
            "load_config": Mock(return_value=None),
            "save_config": Mock(return_value=True),
        }
        for name, val in replacements.items():
            self.stack.enter_context(patch.object(config_manager, name, val))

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
            for name, val in replacements.items():
                if hasattr(mod, name):
                    self.stack.enter_context(patch.object(mod, name, val))

        from main_window import MainWindow
        self.win = MainWindow()

    def tearDown(self):
        self.win.close()
        self.win.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def test_opacity_preview_does_not_overwrite_saved_floating_position(self):
        self.win._global_settings["floating_widget_pos"] = [120, 140]
        self.win.chk_floating.setChecked(True)
        self.win._on_opacity_changed(80)
        self.assertIsNotNone(self.win._floating_widget)
        self.assertEqual(self.win._floating_widget._last_pos, QPoint(120, 140))

    def test_empty_task_list_clears_stop_cond1_checkbox(self):
        self.win._stop_conditions_page.refresh_task_combo(["任务1"])
        self.win.chk_stop_enabled.setChecked(True)
        self.win.chk_stop_cond1.setChecked(True)
        self.win._stop_conditions_page.refresh_task_combo([])
        self.assertFalse(self.win.chk_stop_cond1.isChecked())

    def test_status_update_and_generation_filter_for_task_names_with_keywords(self):
        self.win._on_status_update("匹配到「关闭运行中「测试」弹窗」, 延迟 250ms 后点击")
        self.assertEqual(self.win.sidebar.status_line2.text(), "识别: 关闭运行中「测试」弹窗")
        self.assertEqual(self.win.sidebar.status_line3.text(), "延迟 250ms")

        self.win._run_generation = 5
        self.win._on_engine_state_changed({"run_id": 4, "phase": "cooldown", "cooldown_ms": 999})
        self.assertEqual(self.win.sidebar.status_line3.text(), "延迟 250ms")

        self.win._on_engine_state_changed({"run_id": 5, "phase": "cooldown", "cooldown_ms": 320})
        self.assertEqual(self.win.sidebar.status_line3.text(), "冷却 320ms")

    def test_remote_stop_idempotent_and_selection_blocks_toggle(self):
        with patch.object(self.win, "_start_engine") as mock_start:
            self.win._handle_remote_action("stop")
            mock_start.assert_not_called()

            self.win._last_condition_stop_mono = time.monotonic()
            self.win._toggle_engine()
            mock_start.assert_not_called()

            self.win._last_condition_stop_mono = 0.0
            self.win._is_selecting = True
            self.win._toggle_engine()
            self.win._handle_remote_action("start")
            mock_start.assert_not_called()

    def test_dying_engine_recovers_when_thread_already_finished_after_wait_timeout(self):
        fake_engine = SimpleNamespace(
            isRunning=Mock(return_value=False),
            wait=Mock(return_value=False),
            stop=Mock(),
            finished=Mock(),
            final_stats_delta={"scan_delta": 2, "scan_cost_delta_ms": 10.0, "last_cost_ms": 5.0},
            final_partial_clicks={"name": "任务1", "clicks": [(10, 20, 0.1, 0.2)]},
        )
        self.win._engine = fake_engine
        self.win._stop_engine()
        self.assertFalse(self.win._engine_dying)
        self.assertIsNone(self.win._engine)
        self.assertEqual(self.win._dashboard_page._history["total_scans"], 2)
        self.assertEqual(self.win._dashboard_page._history["total_clicks"], 1)
        self.assertEqual(self.win._dashboard_page._history["total_matches"], 0)

    def test_partial_clicks_recorded_without_incrementing_matches_or_score(self):
        dp = self.win._dashboard_page
        dp.on_engine_started()
        dp.on_partial_clicks_recorded({
            "name": "连击任务",
            "clicks": [(100, 100, 0.1, 0.1), (102, 101, 0.11, 0.11)],
            "score": 97.5,
        })
        self.assertEqual(dp._session["clicks"], 2)
        self.assertEqual(dp._session["matches"], 0)
        self.assertEqual(dp._session["task_stats"]["连击任务"]["clicks"], 2)
        self.assertEqual(dp._session["task_stats"]["连击任务"]["matches"], 0)
        self.assertEqual(dp._session["task_stats"]["连击任务"]["total_score"], 0.0)


if __name__ == "__main__":
    unittest.main()
