"""主窗口、浮窗坐标记忆、代次过滤、部分点击与选区防护边界测试。"""
import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PyQt6.QtCore import QCoreApplication, QEvent, QPoint
from PyQt6.QtWidgets import QApplication

try:
    from _test_helpers import setup_isolated_env
except ImportError:
    from tests._test_helpers import setup_isolated_env


class UIEdgeCasesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.stack, self.tmp, self.cfg_path, self.shots_dir = setup_isolated_env(
            self, prefix="gal_ui_edge_"
        )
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

    def test_stop_cond1_disables_inputs_when_target_task_removed(self):
        page = self.win._stop_conditions_page
        page.refresh_task_combo(["任务1", "任务2"])
        page.chk_stop_enabled.setChecked(True)
        page.chk_stop_cond1.setChecked(True)
        page.combo_stop_task.setCurrentText("任务1")
        self.assertTrue(page.combo_stop_task.isEnabled())
        self.assertTrue(page.edit_stop_exec_count.isEnabled())

        page.refresh_task_combo(["任务2"])
        self.assertFalse(page.chk_stop_cond1.isChecked())
        self.assertFalse(page.combo_stop_task.isEnabled())
        self.assertFalse(page.edit_stop_exec_count.isEnabled())

    def test_start_engine_warns_when_stop_cond3_checked_without_image(self):
        from PyQt6.QtGui import QImage
        import main_window

        img_path = os.path.join(self.shots_dir, "valid_task.png")
        os.makedirs(self.shots_dir, exist_ok=True)
        img = QImage(8, 8, QImage.Format.Format_ARGB32)
        img.fill(0xFF2196F3)
        self.assertTrue(img.save(img_path, "PNG"))

        card = self.win._task_cards[0]
        card._image_path = img_path
        card._click_on_match = True
        self.win.chk_stop_enabled.setChecked(True)
        self.win.chk_stop_cond3.setChecked(True)
        self.win._stop_conditions_page.stop_image_path = None

        with patch.object(main_window.EngineThread, "start"):
            self.win._start_engine()

        self.assertIn("条件三", self.win.sidebar.nav_stop.toolTip())

    def test_hotkey_capture_dialog_captures_tab_and_space(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtGui import QKeyEvent
        from widgets.hotkey_capture_dialog import HotkeyCaptureDialog

        dlg = HotkeyCaptureDialog()
        self.addCleanup(dlg.close)
        self.assertFalse(dlg.focusNextPrevChild(True))
        self.assertFalse(dlg._btn_confirm.autoDefault())
        self.assertEqual(dlg._btn_confirm.focusPolicy(), Qt.FocusPolicy.NoFocus)

        dlg.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier))
        self.assertEqual(dlg.get_hotkey_string(), "tab")
        dlg.keyReleaseEvent(QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier))

        # Shift+Tab 在 Qt 下派发 Key_Backtab，必须正常捕获为 shift+tab
        dlg.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Shift, Qt.KeyboardModifier.ShiftModifier))
        dlg.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier))
        self.assertEqual(dlg.get_hotkey_string(), "shift+tab")
        self.assertTrue(dlg._btn_confirm.isEnabled())
        dlg.keyReleaseEvent(QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier))
        dlg.keyReleaseEvent(QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_Shift, Qt.KeyboardModifier.NoModifier))

        dlg.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier))
        self.assertEqual(dlg.get_hotkey_string(), "space")

    def test_task_card_invalid_region_clears_stale_region_and_rejects_dir_image(self):
        from widgets.task_card import CollapsibleTaskCard

        card = CollapsibleTaskCard()
        self.addCleanup(card.close)
        card.from_dict({"name": "T", "region": [10, 20, 30, 40]})
        self.assertEqual(card._region, (10, 20, 30, 40))

        card.from_dict({"name": "T", "region": [10, 20, 0, 40]})
        self.assertIsNone(card._region)
        self.assertEqual(card.label_region.text(), "未设定")

        os.makedirs(self.shots_dir, exist_ok=True)
        card._image_path = self.shots_dir
        card._click_on_match = True
        self.assertFalse(card.is_configured())


if __name__ == "__main__":
    unittest.main()
