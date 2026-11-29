"""阶段二修复项的无头回归冒烟测试。"""
import os
import tempfile
import unittest
from contextlib import ExitStack
from importlib import import_module
from unittest.mock import Mock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PyQt6.QtCore import QCoreApplication, QEvent, QEventLoop, QPoint, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QApplication, QLabel, QToolTip


class RefactorRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        temp_dir = self.stack.enter_context(tempfile.TemporaryDirectory(prefix="gal_refactor_test_"))

        import config_manager
        replacements = {
            "CONFIG_FILE": os.path.join(temp_dir, "config.json"),
            "SCREENSHOTS_DIR": os.path.join(temp_dir, "screenshots"),
            "load_config": Mock(return_value=None),
            "save_config": Mock(),
        }
        for name, value in replacements.items():
            self.stack.enter_context(patch.object(config_manager, name, value))

        from hotkey_manager import HotkeyManager
        for name, value in {
            "register_all": [],
            "unregister_all": None,
            "add_hotkey": True,
            "remove_hotkey": None,
        }.items():
            self.stack.enter_context(patch.object(HotkeyManager, name, return_value=value))

        for module_name in ("pages.stop_conditions_page", "widgets.task_card", "main_window"):
            module = import_module(module_name)
            for name, value in replacements.items():
                if hasattr(module, name):
                    self.stack.enter_context(patch.object(module, name, value))

        from main_window import MainWindow
        self.window = MainWindow()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def test_stop_enabled_toggled_signal_handles_both_states(self):
        self.window.chk_stop_enabled.setChecked(True)
        self.assertTrue(self.window.chk_stop_enabled.isChecked())
        self.window.chk_stop_enabled.setChecked(False)
        self.assertFalse(self.window.chk_stop_enabled.isChecked())

    def test_empty_hotkey_list_stays_empty_after_restore(self):
        self.window._settings_page.apply_ui_settings({"hotkeys": []})
        self.assertEqual(self.window._settings_page._hotkeys, [])

    def test_task_card_normalizes_invalid_enabled_and_threshold_values(self):
        card = self.window._task_cards[0]
        card.from_dict({"enabled": None, "threshold": True})
        self.assertTrue(card.chk_enabled.isChecked())
        self.assertEqual(card.slider.value(), 90)

        card.from_dict({"enabled": False, "threshold": float("inf")})
        self.assertFalse(card.chk_enabled.isChecked())
        self.assertEqual(card.slider.value(), 90)

        card.from_dict({"threshold": 0.25})
        self.assertEqual(card.slider.value(), 50)
        card.from_dict({"threshold": 120})
        self.assertEqual(card.slider.value(), 99)

    def test_scheme_image_restore_ignores_non_string_fields(self):
        import config_manager

        task = {"image_filename": [], "image_data": {}, "image_path": ["bad"]}
        self.assertIs(config_manager.restore_task_image(task), task)
        self.assertEqual(task["image_filename"], "")
        self.assertEqual(task["image_data"], "")
        self.assertEqual(task["image_path"], "")
        self.assertIsNone(config_manager.restore_stop_image([], {}, []))

    def test_stats_dialog_tie_breaking_matches_dashboard_rankings(self):
        from pages.dashboard_page import DashboardPage
        from widgets.dashboard_charts import FullTaskStatsDialog

        dashboard = DashboardPage()
        self.addCleanup(dashboard.close)
        stats = {
            "A": {"matches": 4, "clicks": 10, "total_score": 320.0},
            "B": {"matches": 4, "clicks": 10, "total_score": 320.0},
            "C": {"matches": 4, "clicks": 10, "total_score": 360.0},
            "D": {"matches": 6, "clicks": 10, "total_score": 450.0},
            "E": {"matches": 5, "clicks": 12, "total_score": 400.0},
        }
        with patch.object(dashboard, "get_full_stats_snapshot", return_value=("history", stats, 23, 52)):
            dialog = FullTaskStatsDialog(dashboard)
            self.addCleanup(dialog.close)
            read_names = lambda: [dialog.table.item(row, 1).text() for row in range(dialog.table.rowCount())]

            self.assertEqual(read_names(), ["D", "E", "C", "A", "B"])
            dialog.combo_sort.setCurrentIndex(dialog.combo_sort.findData("clicks"))
            self.assertEqual(read_names(), ["E", "D", "A", "B", "C"])

    def test_stats_dialog_sort_combo_ignores_wheel_event(self):
        from pages.dashboard_page import DashboardPage
        from widgets.dashboard_charts import FullTaskStatsDialog

        dashboard = DashboardPage()
        self.addCleanup(dashboard.close)
        with patch.object(dashboard, "get_full_stats_snapshot", return_value=("history", {}, 0, 0)):
            dialog = FullTaskStatsDialog(dashboard)
            self.addCleanup(dialog.close)
            current_index = dialog.combo_sort.currentIndex()

            class FakeWheelEvent:
                ignored = False

                def ignore(self):
                    self.ignored = True

            event = FakeWheelEvent()
            dialog.combo_sort.wheelEvent(event)
            self.assertTrue(event.ignored)
            self.assertEqual(dialog.combo_sort.currentIndex(), current_index)

    def test_all_tooltips_render_opaque_light_background_and_hide_cleanly(self):
        self.window.resize(1000, 800)
        self.window.show()
        self.app.processEvents()

        dp = self.window._dashboard_page
        dp._session.update(
            matches=10,
            clicks=12,
            task_stats={"任务A": {"matches": 10, "clicks": 12, "total_score": 950.0}},
        )
        dp._history.update(
            total_matches=10,
            total_clicks=12,
            task_stats={"任务A": {"matches": 10, "clicks": 12, "total_score": 950.0}},
        )
        dp._update_ui_display()

        dp._open_scatter_dialog()
        dp._open_stats_dialog("matches")
        self.window._sync_and_show_floating()
        self.window.sidebar.nav_stop.setToolTip("停止条件警告: 测试警告")
        self.window.sidebar.status_line2.setToolTip("任务：「任务A」已执行 5 次，自动停止")
        self.window._floating_widget.sync_from_sidebar(self.window.sidebar)
        self.app.processEvents()

        def _assert_tip(widget, text: str, label: str):
            QToolTip.showText(widget.mapToGlobal(QPoint(2, 2)), text, widget)
            self.app.processEvents()
            tips = [
                w for w in self.app.topLevelWidgets()
                if w.metaObject().className() == "QTipLabel" and w.isVisible()
            ]
            self.assertTrue(tips, f"{label}: QTipLabel 未显示")
            img = tips[0].grab().toImage()
            bg = img.pixelColor(3, img.height() // 2)
            border = img.pixelColor(0, img.height() // 2)
            self.assertEqual(bg, QColor("#FFFFFF"), f"{label}: 背景异常 {bg.name()}")
            self.assertEqual(bg.alpha(), 255, f"{label}: alpha 异常")
            self.assertEqual(border, QColor("#D6E9FA"), f"{label}: 边框异常 {border.name()}")

            pixels = {
                img.pixelColor(x, y).name()
                for x in range(img.width())
                for y in range(img.height())
            }
            self.assertIn("#1a2b3c", pixels, f"{label}: 缺少深色正文像素，实际像素={sorted(pixels)}")
            self.assertNotIn("#7a9ab8", pixels, f"{label}: 文字被浅灰状态样式污染")
            QToolTip.hideText()
            self.app.processEvents()

        session_row = dp.rank_container.itemAt(0).widget()
        session_lbl = session_row.findChildren(QLabel)[0]
        _assert_tip(session_row, session_row.toolTip(), "本次运行排行行")
        _assert_tip(session_lbl, session_lbl.toolTip(), "本次运行排行子标签")
        _assert_tip(dp.btn_zoom, dp.btn_zoom.toolTip(), "点击分布放大按钮")
        _assert_tip(dp._hdr_hist_clicks, dp._hdr_hist_clicks.toolTip(), "历史点击贡献标题")

        stats_dlg = dp._stats_dialog
        self.assertGreater(stats_dlg.table.rowCount(), 0)
        cell_item = stats_dlg.table.item(0, 1)
        _assert_tip(stats_dlg.table.viewport(), cell_item.toolTip(), "明细弹窗表格单元格")
        _assert_tip(self.window._task_cards[0].btn_copy, self.window._task_cards[0].btn_copy.toolTip(), "任务卡复制按钮")

        dp._on_mode_switched("history")
        self.app.processEvents()
        hist_row = dp.rank_container.itemAt(0).widget()
        hist_click_row = dp.hist_clicks_container.itemAt(0).widget()
        _assert_tip(hist_row, hist_row.toolTip(), "历史累计触发排行行")
        _assert_tip(hist_click_row, hist_click_row.toolTip(), "历史累计点击贡献行")

        _assert_tip(dp._scatter_dialog, "[任务A] 落点: (100, 200)", "散点高清大图")
        _assert_tip(self.window.sidebar.status_line2, self.window.sidebar.status_line2.toolTip(), "主窗左下状态行")
        _assert_tip(self.window._floating_widget.status_line2, self.window._floating_widget.status_line2.toolTip(), "悬浮窗状态行")
        _assert_tip(self.window.sidebar.nav_stop, self.window.sidebar.nav_stop.toolTip(), "停止条件导航警告")
        _assert_tip(self.window._settings_page.chk_top, "全局设置提示", "全局设置页控件")
        _assert_tip(self.window._stop_conditions_page.btn_stop_img_upload, "停止条件提示", "停止条件页控件")
        _assert_tip(self.window._remote_monitor_page.chk_toggle, "远程监控提示", "远程监控页控件")

        def _wait_tooltip_hidden():
            loop = QEventLoop()
            QTimer.singleShot(400, loop.quit)
            loop.exec()
            self.assertFalse(QToolTip.isVisible())

        # 验证切换侧边栏页面时自动收起残留气泡
        QToolTip.showText(dp.btn_zoom.mapToGlobal(QPoint(2, 2)), "切页收起测试", dp.btn_zoom)
        self.app.processEvents()
        self.assertTrue(QToolTip.isVisible())
        self.window._on_sidebar_navigate(0)
        _wait_tooltip_hidden()

        # 验证关闭 FullTaskStatsDialog 时自动收起残留气泡
        QToolTip.showText(stats_dlg.table.viewport().mapToGlobal(QPoint(2, 2)), "关窗收起测试", stats_dlg.table.viewport())
        self.app.processEvents()
        self.assertTrue(QToolTip.isVisible())
        stats_dlg.close()
        _wait_tooltip_hidden()

        dp._scatter_dialog.close()
        if self.window._floating_widget:
            self.window._floating_widget.close()


if __name__ == "__main__":
    unittest.main()
