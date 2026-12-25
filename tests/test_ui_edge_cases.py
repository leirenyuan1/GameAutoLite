"""主窗口、浮窗坐标记忆、代次过滤、部分点击与选区防护边界测试。"""
import os
import threading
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

    def test_auto_minimize_restores_maximized_state_without_overriding_manual_restore(self):
        win = self.win
        win.showMaximized()
        win._auto_minimized = True
        win.showMinimized()
        win._restore_window_if_auto_minimized()
        self.assertTrue(win.isMaximized())
        self.assertFalse(win.isMinimized())
        win._auto_minimized = True
        win._restore_window_if_auto_minimized()
        self.assertTrue(win.isMaximized())
        self.assertFalse(win._auto_minimized)

    def test_empty_task_list_clears_stop_cond1_checkbox(self):
        self.win._stop_conditions_page.refresh_task_combo(["任务1"])
        self.win.chk_stop_enabled.setChecked(True)
        self.win.chk_stop_cond1.setChecked(True)
        self.win._stop_conditions_page.refresh_task_combo([])
        self.assertFalse(self.win.chk_stop_cond1.isChecked())

    def test_move_updates_stop_list_without_changing_target(self):
        win = self.win
        second = win._add_task({"name": "第二项"})
        win.chk_stop_enabled.setChecked(True)
        win.chk_stop_cond1.setChecked(True)
        win.combo_stop_task.setCurrentIndex(1)
        win._move_task_up(second)
        names = [win.combo_stop_task.itemText(i) for i in range(win.combo_stop_task.count())]
        self.assertEqual(names, ["第二项", "任务1"])
        self.assertEqual(win.combo_stop_task.currentIndex(), 0)
        self.assertTrue(win.chk_stop_cond1.isChecked())
        with patch.object(win, "_moveAnimating", True), patch("pages.scheme_io.import_scheme_dialog") as load:
            win._on_import()
            load.assert_not_called()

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

    def test_manual_stop_harvests_complete_trigger_once_after_disconnect(self):
        from engine import EngineThread

        win = self.win
        dp = win._dashboard_page
        dp.on_engine_started()
        task = {"name": "连击任务", "image_path": "test.png", "threshold": 85, "click_count": 2,
                "click_on_match": True, "delay_min": 0, "delay_max": 0}
        eng = EngineThread([task], preloaded_templates={"test.png": object()})
        eng.task_triggered.connect(win._on_engine_task_routed)
        win._engine = eng
        last_click = threading.Event()

        def finish_clicks(*_args, stop_event, **_kwargs):
            # 最后一次点击已完成，等主线程断开信号并置停后才返回整组结果。
            last_click.set()
            if not stop_event.wait(5):
                return []
            return [(5, 5, 0.1, 0.1), (6, 5, 0.2, 0.1)]

        with patch("image_engine.take_screenshot", return_value=object()), \
             patch("image_engine.find_template_with_score", return_value=(5, 5, 10, 10, 0.96)), \
             patch("mouse_controller.click_in_region_multi", side_effect=finish_clicks):
            eng.start()
            try:
                self.assertTrue(last_click.wait(3))
            finally:
                win._stop_engine()

        self.app.processEvents()
        self.assertFalse(eng.isRunning())
        self.assertEqual(eng.failure_reason, "")
        self.assertIsNone(eng.final_task_trigger)
        self.assertFalse(win._finalize_stopped_engine(eng))
        expected = {"matches": 1, "clicks": 2, "total_score": 96.0}
        self.assertEqual(dp._session["task_stats"]["连击任务"], expected)
        self.assertEqual(dp._history["task_stats"]["连击任务"], expected)
        self.assertEqual(len(dp._scatter_points), 2)
        self.assertEqual(win._remote_status_cache["total_matches"], 1)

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

    def test_close_saves_queued_results_before_returning_to_event_loop(self):
        win = self.win
        task = {"name": "任务1", "image_path": "task.png"}
        with patch.object(win, "_collect_task_configs", return_value=[task]), \
             patch("image_engine.load_template", return_value=SimpleNamespace(shape=(8, 8, 3))), \
             patch("main_window.EngineThread.start"):
            win._start_engine()
        engine = win._engine
        run_id = win._run_generation

        def report():
            engine.stats_updated.emit({"run_id": run_id, "scan_delta": 3})
            engine.task_triggered.emit({"run_id": run_id, "name": "任务1", "score": 97,
                                        "clicks": [(4, 6), (5, 6)]})

        worker = threading.Thread(target=report)
        worker.start()
        worker.join()
        self.assertEqual(win._dashboard_page._session["matches"], 0)
        engine.final_stats_delta = {"scan_delta": 1}
        with patch("main_window.save_config", return_value=True) as save:
            self.assertTrue(win.close())
            history = save.call_args.args[0]["stats_history"]
            self.assertEqual(history["total_scans"], 4)
            self.assertEqual(history["total_matches"], 1)
            self.assertEqual(history["total_clicks"], 2)
            self.app.processEvents()
            save.assert_called_once()
            self.assertEqual(win._dashboard_page._history["total_matches"], 1)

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

    def test_empty_stop_conditions_require_confirmation_after_missing_image(self):
        win = self.win
        win._stop_conditions_page.apply_stop_conditions({
            "enabled": True,
            "image_match_stop": {"enabled": True, "image_path": os.path.join(self.shots_dir, "丢失.png")},
        })
        self.assertFalse(win.chk_stop_cond3.isChecked())
        task = {"name": "任务1", "image_path": "task.png"}
        with patch.object(win, "_collect_task_configs", return_value=[task]), \
             patch("image_engine.load_template", return_value=SimpleNamespace(shape=(8, 8, 3))), \
             patch.object(QApplication, "platformName", return_value="windows"), \
             patch.object(win, "isVisible", return_value=True), \
             patch.object(win, "_exec_msgbox_centered") as confirm, \
             patch("main_window.EngineThread.start") as start:
            win._start_engine()
            confirm.assert_called_once()
            self.assertIn("无停止条件", confirm.call_args.args[0].text())
            self.assertIn("未选择", win.sidebar.nav_stop.toolTip())
            start.assert_not_called()
            win.chk_stop_enabled.setChecked(False)
            win._start_engine()
            start.assert_called_once()
            self.assertEqual(win.sidebar.nav_stop.toolTip(), "")

    def test_start_rejects_template_larger_than_roi(self):
        task = {"name": "任务1", "image_path": "task.png", "search_region": [0, 0, 7, 10]}
        with patch.object(self.win, "_collect_task_configs", return_value=[task]), \
             patch("image_engine.load_template", return_value=SimpleNamespace(shape=(8, 8, 3))), \
             patch("main_window.EngineThread.start") as start:
            self.win._start_engine()
            start.assert_not_called()
        self.assertIn("范围过小", self.win._remote_status_cache["line1"])
        self.assertIn("任务1", self.win.sidebar.status_line2.toolTip())

    def test_preflight_checks_visible_part_of_search_region_and_whole_screen(self):
        win = self.win
        task = {"name": "任务1", "image_path": "task.png"}
        template = SimpleNamespace(shape=(8, 8, 3))
        with patch.object(win, "_collect_task_configs", return_value=[task]), \
             patch("image_engine.load_template", return_value=template), \
             patch("main_window.get_primary_screen_physical_size", return_value=(100, 80)), \
             patch("main_window.EngineThread.start") as start:
            for roi in ([-10, 0, 12, 12], [93, 0, 12, 12], [0, 73, 12, 12], [0, 90, 12, 12]):
                task["search_region"] = roi
                win._start_engine()
                start.assert_not_called()
                self.assertIn("范围过小", win.sidebar.status_line1.text())
            task["search_region"] = None
            template.shape = (81, 8, 3)
            win._start_engine()
            start.assert_not_called()
            template.shape = (8, 8, 3)
            task["search_region"] = [-4, 72, 12, 12]
            win._start_engine()
            start.assert_called_once()

    def test_card_preflight_rejects_clipped_roi_before_hiding_window(self):
        card = self.win._task_cards[0]
        card._image_path = "task.png"
        card._apply_roi([95, 10, 20, 20])
        with patch("widgets.task_card.os.path.isfile", return_value=True), \
             patch("image_engine.load_template", return_value=SimpleNamespace(shape=(8, 8, 3))), \
             patch("widgets.task_card.get_primary_screen_physical_size", return_value=(100, 80)), \
             patch.object(self.win, "prepare_selection_mode") as prepare:
            card._on_test_match()
            prepare.assert_not_called()
            self.assertEqual(card.btn_test.text(), "范围过小")

    def test_oversized_stop_image_disabled_for_run_without_editing_saved_condition(self):
        win = self.win
        win.chk_stop_enabled.setChecked(True)
        win.chk_stop_cond3.setChecked(True)
        win._stop_image_path = os.path.join(self.tmp, 'stop.png')
        task = {"name": "任务1", "image_path": "task.png"}
        with patch.object(win, "_collect_task_configs", return_value=[task]), \
             patch("main_window.get_primary_screen_physical_size", return_value=(100, 80)), \
             patch("main_window.os.path.isfile", return_value=True), \
             patch("image_engine.load_template", side_effect=[SimpleNamespace(shape=(8, 8, 3)),
                                                             SimpleNamespace(shape=(8, 101, 3))]), \
             patch("main_window.EngineThread.start"):
            win._start_engine()
            self.assertFalse(win._engine._stop_conditions["image_match_stop"]["enabled"])
            self.assertIn("大于主屏", win.sidebar.nav_stop.toolTip())
            self.assertTrue(win._collect_stop_conditions()["image_match_stop"]["enabled"])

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

    def test_hotkey_capture_modifier_released_before_main_key_preserves_combo(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtGui import QKeyEvent
        from widgets.hotkey_capture_dialog import HotkeyCaptureDialog

        dlg = HotkeyCaptureDialog()
        self.addCleanup(dlg.close)

        # 按下 Ctrl + F8，先松开 Ctrl 再松开 F8，不得退化为单键 f8
        dlg.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Control, Qt.KeyboardModifier.ControlModifier))
        dlg.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_F8, Qt.KeyboardModifier.ControlModifier))
        self.assertEqual(dlg.get_hotkey_string(), "ctrl+f8")

        dlg.keyReleaseEvent(QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_Control, Qt.KeyboardModifier.NoModifier))
        self.assertEqual(dlg.get_hotkey_string(), "ctrl+f8")
        self.assertEqual(dlg._label_display.text(), "CTRL+F8")

        dlg.keyReleaseEvent(QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_F8, Qt.KeyboardModifier.NoModifier))
        self.assertEqual(dlg.get_hotkey_string(), "ctrl+f8")
        self.assertEqual(dlg._label_display.text(), "CTRL+F8")
        self.assertTrue(dlg._btn_confirm.isEnabled())

        # 单按修饰键后松开，应恢复原有已锁定的组合键
        dlg.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Shift, Qt.KeyboardModifier.ShiftModifier))
        self.assertFalse(dlg._btn_confirm.isEnabled())
        dlg.keyReleaseEvent(QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_Shift, Qt.KeyboardModifier.NoModifier))
        self.assertEqual(dlg.get_hotkey_string(), "ctrl+f8")
        self.assertEqual(dlg._label_display.text(), "CTRL+F8")
        self.assertTrue(dlg._btn_confirm.isEnabled())

    def test_floating_fade_hide_cancelled_by_show_and_interactive_safe(self):
        self.win.chk_always_floating.setChecked(True)
        fw = self.win._floating_widget
        self.assertIsNotNone(fw)
        self.assertTrue(fw.isVisible())

        # 触发淡出，随后在动画尚未结束前再次要求显示，旧淡出回调不得将悬浮窗隐藏
        fw.fade_hide()
        self.assertTrue(fw._fading_out)
        self.win._sync_and_show_floating()
        self.assertFalse(fw._fading_out)
        fw._on_fade_hide_finished()
        self.assertTrue(fw.isVisible())

        # 离屏 64 位句柄环境下切换穿透交互模式不应抛出 ctypes OverflowError
        fw.set_interactive(False)
        self.assertFalse(fw._interactive)
        fw.set_interactive(True)
        self.assertTrue(fw._interactive)

    def test_duplicate_name_abort_preserves_stop_cond1_and_remove_task_syncs_immediately(self):
        card1 = self.win._task_cards[0]
        card1.name_edit.setText("任务1")
        card1._last_valid_name = "任务1"
        card2 = self.win._add_task({"name": "任务2"})
        self.win._refresh_stop_task_combo()

        self.win.chk_stop_enabled.setChecked(True)
        self.win.chk_stop_cond1.setChecked(True)
        self.win.combo_stop_task.setCurrentText("任务1")

        # 用户误将任务1改名为与任务2冲突并点击开始：应拦截重名，但不得提前清空条件一勾选
        card1.name_edit.setText("任务2")
        self.win._start_engine()
        self.assertEqual(self.win.sidebar.status_line1.text(), "名称有误")
        self.assertTrue(self.win.chk_stop_cond1.isChecked())
        self.assertEqual(self.win.combo_stop_task.currentText(), "任务1")

        # 修正重名后删除任务1：无需等待 270ms 动画结束，条件一应立即同步取消勾选
        card1.name_edit.setText("任务1")
        card1._validate_name()
        self.assertTrue(self.win.chk_stop_cond1.isChecked())
        self.win._remove_task(card1)
        self.assertNotIn("任务1", [self.win.combo_stop_task.itemText(i) for i in range(self.win.combo_stop_task.count())])
        self.assertFalse(self.win.chk_stop_cond1.isChecked())
        self.assertIn(card2, self.win._task_cards)

    def test_start_engine_reuses_validated_templates_for_entire_run(self):
        from PyQt6.QtGui import QImage
        import image_engine
        import main_window

        os.makedirs(self.shots_dir, exist_ok=True)
        shared_img = os.path.join(self.shots_dir, "shared.png")
        img = QImage(8, 8, QImage.Format.Format_ARGB32)
        img.fill(0xFF2196F3)
        self.assertTrue(img.save(shared_img, "PNG"))

        card1 = self.win._task_cards[0]
        card1._image_path = shared_img
        card1._click_on_match = True
        card2 = self.win._add_task({"name": "任务2", "image_path": shared_img, "click_on_match": True})
        self.assertTrue(card2.is_configured())
        self.win.chk_stop_enabled.setChecked(True)
        self.win.chk_stop_cond3.setChecked(True)
        self.win._stop_conditions_page.stop_image_path = shared_img

        with patch.object(image_engine, "load_template", wraps=image_engine.load_template) as spy_load, \
             patch.object(main_window.EngineThread, "start"):
            self.win._start_engine()
            # 即使文件在预检后发生变化，这一轮仍应使用已验证的同一份图像。
            engine = self.win._engine
            self.assertIsNotNone(engine._get_template(shared_img))
            with patch.object(image_engine, "take_screenshot", return_value=engine._get_template(shared_img)), \
                 patch.object(image_engine, "find_template", return_value=(0, 0, 8, 8)) as match, \
                 patch.object(engine, "_click_task") as click:
                engine.run()
            match.assert_called_once()
            self.assertIs(match.call_args.args[0], match.call_args.args[1])
            click.assert_not_called()
            self.assertTrue(self.win._stop_by_condition)
            self.assertEqual(engine._template_cache, {})
        self.assertEqual(spy_load.call_count, 1)

    def test_dying_engine_syncs_remote_cache(self):
        dying_eng = SimpleNamespace(final_stats_delta={}, final_partial_clicks=None)
        self.win._engine = dying_eng
        self.win._engine_dying = True
        self.win._start_engine()
        self.assertEqual(self.win._remote_status_cache["line1"], "引擎正在退出")
        self.win._on_dying_engine_finished(dying_eng)
        self.assertEqual(self.win.sidebar.status_line1.text(), "就绪")
        self.assertEqual(self.win._remote_status_cache["line1"], "就绪")

    def test_task_card_from_dict_resets_invalid_regions_syncs_checked_modes_and_rejects_bool_coords(self):
        import numpy as np
        import image_engine
        import mouse_controller
        from widgets.task_card import CollapsibleTaskCard

        card = CollapsibleTaskCard()
        self.addCleanup(card.close)

        # 原本已处于跟随识别图模式，再次导入同时含 region 与 click_on_match=True 的数据，标签必须保持“跟随识别图”
        card.chk_click_on_match.setChecked(True)
        card.from_dict({"name": "T", "region": [10, 20, 30, 40], "click_on_match": True})
        self.assertEqual(card.label_region.text(), "跟随识别图")
        self.assertFalse(card.btn_region.isEnabled())

        # 多选模式已有区域后，再次载入非列表 regions 必须清空旧区域并显示“未设定”
        card.from_dict({"name": "T", "multi_region": True, "regions": [[10, 20, 30, 40]]})
        self.assertEqual(len(card._regions), 1)
        self.assertEqual(card.label_region.text(), "1 个区域")

        card.from_dict({"name": "T", "multi_region": True, "regions": "invalid-regions"})
        self.assertEqual(card._regions, [])
        self.assertEqual(card.label_region.text(), "未设定")

        # 布尔坐标不得被 int(True)==1 误判为合法区域
        card.from_dict({
            "name": "T",
            "region": [True, True, True, True],
            "search_region": [False, False, True, True],
            "multi_region": True,
            "regions": [[True, True, True, True]],
        })
        self.assertIsNone(card._region)
        self.assertIsNone(card._search_region)
        self.assertEqual(card._regions, [])
        self.assertEqual(mouse_controller.click_in_regions([[True, True, True, True]]), [])
        bg = np.zeros((20, 20, 3), dtype=np.uint8)
        tpl = np.zeros((4, 4, 3), dtype=np.uint8)
        self.assertIsNone(image_engine.find_best_match(bg, tpl, search_region=(False, False, True, True)))

    def test_stop_reason_float_idle_minutes_and_disabled_icon_button_no_hover(self):
        from pages.stop_conditions_page import StopConditionsPage
        from styles.icons import IconButton

        lines = StopConditionsPage.parse_stop_reason_lines("1.5 分钟无匹配，自动停止")
        self.assertEqual(lines[0], "画面无任何匹配")
        self.assertEqual(lines[3], "已空转 1.5 分钟")

        btn = IconButton("folder", "#1A2B3C", "#2196F3")
        self.addCleanup(btn.close)
        btn.setEnabled(False)
        with patch.object(btn, "underMouse", return_value=True), \
             patch("styles.icons.button_icon", wraps=None) as mock_icon:
            from PyQt6.QtGui import QIcon
            mock_icon.return_value = QIcon()
            btn._apply_icon()
            self.assertEqual(mock_icon.call_args.args[1], "#1A2B3C")

    def test_settings_page_locks_non_live_controls_while_engine_running(self):
        sp = self.win._settings_page
        self.win._set_engine_controls_locked(True)
        self.assertFalse(sp.edit_scan_interval.isEnabled())
        self.assertFalse(sp.combo_move_speed.isEnabled())
        self.assertFalse(sp.combo_click_speed.isEnabled())
        # 实时生效的窗口/快捷键/悬浮窗设置保持可操作
        self.assertTrue(sp.chk_top.isEnabled())
        self.assertTrue(sp.chk_hotkeys_enabled.isEnabled())
        self.assertTrue(sp.chk_auto_minimize.isEnabled())
        self.assertTrue(sp.chk_floating.isEnabled())

        self.win._set_engine_controls_locked(False)
        self.assertTrue(sp.edit_scan_interval.isEnabled())
        self.assertTrue(sp.combo_move_speed.isEnabled())
        self.assertTrue(sp.combo_click_speed.isEnabled())

    def test_duplicate_among_three_cards_does_not_drop_stop_or_merge_stats(self):
        win = self.win
        a = win._task_cards[0]
        b = win._add_task({"name": "任务2"})
        win._add_task({"name": "任务3"})
        win.chk_stop_enabled.setChecked(True)
        win.chk_stop_cond1.setChecked(True)
        win.combo_stop_task.setCurrentText("任务1")
        stats = win._dashboard_page._history["task_stats"]
        for i in (1, 2):
            stats[f"任务{i}"] = {"matches": i, "clicks": i, "total_score": 90 * i}
        a.name_edit.setText("任务2")
        win._start_engine()
        self.assertTrue(win.chk_stop_cond1.isChecked())
        self.assertEqual(win.combo_stop_task.currentText(), "任务1")
        self.assertEqual(win.sidebar.status_line1.text(), "名称有误")
        with patch("main_window.save_config", return_value=True) as save:
            win._save_config()
            self.assertEqual([t["name"] for t in save.call_args.args[1]], ["任务1", "任务2", "任务3"])
        b.name_edit.setText("任务1")
        b._validate_name()
        self.assertEqual(win.combo_stop_task.currentText(), "任务2")
        self.assertEqual(stats["任务2"]["matches"], 1)
        self.assertEqual(stats["任务1"]["matches"], 2)
        self.assertFalse(a._name_has_error or b._name_has_error)

    def test_removing_target_cancels_count_even_when_other_card_takes_its_name(self):
        win = self.win
        first = win._task_cards[0]
        target = win._add_task({"name": "任务2"})
        win.chk_stop_enabled.setChecked(True)
        win.chk_stop_cond1.setChecked(True)
        win.combo_stop_task.setCurrentText("任务2")
        first.name_edit.setText("任务2")
        self.assertFalse(win._validate_task_names())
        win._remove_task(target)
        self.assertEqual(first._last_valid_name, "任务2")
        self.assertFalse(win.chk_stop_cond1.isChecked())

    def test_config_reserves_later_names_and_protects_malformed_fields(self):
        from main_window import MainWindow
        tasks = [{"name": n} for n in ("领取(2)", "领取(2)", "领取(3)", "", "任务4")]
        sc = {"enabled": True, "task_exec_count": {"enabled": True, "task_name": "领取(3)", "count": 2}}
        data = {"tasks": tasks, "settings": {"stop_conditions": sc}}
        with patch("main_window.load_config_status", return_value=(data, None, False)):
            win = MainWindow()
            self.addCleanup(win.close)
            self.assertEqual([c.name_edit.text() for c in win._task_cards],
                             ["领取(2)", "领取(4)", "领取(3)", "任务5", "任务4"])
            self.assertEqual(win.combo_stop_task.currentIndex(), 2)
            self.assertTrue(win.chk_stop_cond1.isChecked())
            self.assertFalse(win._task_cards[0].btn_up.isEnabled())
            self.assertFalse(win._task_cards[-1].btn_down.isEnabled())
            self.assertEqual(tasks[1]["name"], "领取(2)")
        for data in ({"tasks": {}}, {"tasks": [None, {"name": "有效"}]}, {"settings": []},
                     {"settings": {"stop_conditions": {"task_exec_count": 5}}}):
            with patch("main_window.load_config_status", return_value=(data, None, False)), \
                 patch("main_window.save_config") as save:
                win = MainWindow()
                self.assertTrue(win._config_save_blocked)
                self.assertTrue(win._startup_config_warning)
                win.close()
                save.assert_not_called()

    def test_invalid_roi_is_blocked_across_save_until_reset(self):
        card = self.win._task_cards[0]
        raw = [False, 2, 10, 5]
        card.from_dict({"name": "范围", "search_region": raw, "click_on_match": True,
                        "region": [0, 1, float("inf"), 4], "regions": [[0, 1, 2, float("inf")]],
                        "click_mode": []})
        self.assertIsNone(card._region)
        self.assertEqual(card._regions, [])
        self.assertEqual(card.to_dict()["search_region"], raw)
        card.from_dict(card.to_dict())
        card._on_test_match()
        self.assertEqual(card.btn_test.text(), "范围无效")
        with patch("main_window.EngineThread.start") as start:
            self.win._start_engine()
            start.assert_not_called()
        self.assertEqual(self.win._remote_status_cache["line1"], "识别范围无效")
        card._on_reset_roi()
        self.assertFalse(card.has_invalid_roi())
        self.assertIsNone(card.to_dict()["search_region"])
        card._apply_roi([1, 2, 30, 50])
        self.assertEqual(card.to_dict()["search_region"], [1, 2, 30, 50])

    def test_engine_failure_harvests_remaining_scans_and_counts_only_real_clicks(self):
        win = self.win
        win._dashboard_page.on_engine_started()
        win._engine = SimpleNamespace(final_stats_delta={"scan_delta": 3, "scan_cost_delta_ms": 8.0},
                                      failure_reason="模拟异常", final_partial_clicks=None)
        win._on_engine_task_routed({"name": "中断", "partial": True, "clicks": [(5, 5, 0.1, 0.2)]})
        win._on_engine_task_routed({"name": "正常", "score": 95.0, "clicks": [(6, 5, 0.15, 0.2)]})
        self.assertEqual(win._remote_status_cache["total_matches"], 1)
        win._on_engine_finished(win._run_generation)
        self.assertEqual(win._remote_status_cache["line1"], "运行异常")
        self.assertEqual(win._remote_status_cache["stop_reason"], "模拟异常")
        self.assertIsNone(win._engine)
        history = win._dashboard_page._history
        self.assertEqual(history["total_scans"], 3)
        self.assertEqual(history["total_clicks"], 2)
        self.assertEqual(history["total_matches"], 1)

    def test_late_stop_blocks_restart_clear_and_stale_callbacks(self):
        win = self.win
        eng = SimpleNamespace(stop=Mock(), wait=Mock(return_value=False), isRunning=Mock(return_value=True),
                              finished=Mock(), final_stats_delta={}, final_partial_clicks=None)
        win._engine = eng
        win._stop_engine()
        self.assertTrue(win._engine_dying and win._remote_status_cache["is_stopping"])
        self.assertFalse(win.sidebar.btn_toggle.isEnabled())
        self.assertFalse(win._dashboard_page.btn_clear.isEnabled())
        with patch.object(win, "_start_engine") as start:
            win._handle_remote_action("start")
            win._toggle_engine()
            start.assert_not_called()
        eng.final_stats_delta = {"scan_delta": 2}
        win._on_dying_engine_finished(eng)
        self.assertFalse(win._remote_status_cache["is_stopping"])
        self.assertTrue(win.sidebar.btn_toggle.isEnabled())
        self.assertTrue(win._dashboard_page.btn_clear.isEnabled())
        eng.final_stats_delta = {"scan_delta": 5}
        win._on_dying_engine_finished(eng)
        self.assertEqual(win._dashboard_page._history["total_scans"], 2)

    def test_close_waits_for_thread_and_saves_once(self):
        win = self.win
        eng = SimpleNamespace(stop=Mock(), wait=Mock(return_value=False), isRunning=Mock(return_value=True),
                              finished=Mock(), final_stats_delta={}, final_partial_clicks=None)
        win._dashboard_page.on_engine_started()
        win._engine = eng
        with patch("main_window.save_config", return_value=True) as save:
            self.assertFalse(win.close())
            save.assert_not_called()
            eng.final_stats_delta = {"scan_delta": 4}
            win._on_dying_engine_finished(eng)
            self.app.processEvents()
            save.assert_called_once()
            self.assertEqual(save.call_args.args[0]["stats_history"]["total_scans"], 4)

    def test_scheme_and_start_dialog_prevent_nested_start(self):
        win = self.win
        with patch.object(win, "_start_engine_checked") as checked:
            win._run_scheme_dialog(lambda w: w._handle_remote_action("start"))
            checked.assert_not_called()
            checked.side_effect = win._start_engine
            win._start_engine()
            checked.assert_called_once()
        self.assertFalse(win._editing_scheme or win._starting)

    def test_hotkey_registration_feedback_and_extreme_floating_position(self):
        win = self.win
        with patch.object(win._hotkey_mgr, "register_all", return_value=[]) as register:
            win._restore_hotkeys()
            chk = win._settings_page.chk_hotkeys_enabled
            self.assertIn("F8", chk.toolTip())
            register.return_value = ["f8"]
            win._restore_hotkeys()
            self.assertEqual(chk.toolTip(), "")
        win._global_settings["floating_widget_pos"] = [10**400, 20]
        self.assertIsNone(win._ensure_floating_widget()._last_pos)


if __name__ == "__main__":
    unittest.main()
