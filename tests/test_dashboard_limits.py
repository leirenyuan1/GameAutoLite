"""第二阶段看板限高、全量明细和弹窗生命周期隔离回归。"""
import os
import unittest
from unittest.mock import patch

os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from PyQt6.QtCore import Qt, QCoreApplication, QEvent, QPoint
from PyQt6.QtGui import QColor, QFontMetrics
from PyQt6.QtWidgets import QApplication, QLabel, QProgressBar, QToolTip

try:
    from _test_helpers import setup_isolated_env
except ImportError:
    from tests._test_helpers import setup_isolated_env


class DashboardLimitsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.stack, _, _, _ = setup_isolated_env(self, prefix='gal_dashboard_test_')
        from pages.dashboard_page import DashboardPage
        self.d = DashboardPage()

    def tearDown(self):
        self.d.close()
        self.d.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def fill(self, n, mode='history'):
        stats = {f'T{i:03}': dict(matches=i+1, clicks=(i+1)*2,
                               total_score=(i+1)*(70.0+i/10)) for i in range(n)}
        total_m = sum(s['matches'] for s in stats.values())
        total_c = sum(s['clicks'] for s in stats.values())
        if mode == 'history':
            self.d.load_stats_history(dict(task_stats=stats, total_matches=total_m,
                                          total_clicks=total_c))
        else:
            self.d._session.update(task_stats=stats, matches=total_m, clicks=total_c)
        self.d._on_mode_switched(mode)
        return stats

    def test_thresholds_and_history_all_retained(self):
        for n in (0, 1, 5, 6, 7, 150):
            with self.subTest(n=n):
                stats = self.fill(n)
                self.assertEqual(self.d.rank_container.count(), max(1, min(n, 6)))
                self.assertEqual(self.d.hist_clicks_container.count(), max(1, min(n, 6)))
                self.assertEqual(self.d.btn_rank_all.isHidden(), n <= 6)
                self.assertEqual(self.d.btn_hist_clicks_all.isHidden(), n <= 6)
                self.assertEqual(self.d.export_stats_history()['task_stats'], stats)
                if n > 6:
                    self.assertEqual(self.d.btn_rank_all.text(), f'查看全部 ({n})')
                    self.assertIn(
                        f'其余 {n-5} 项',
                        self.d.rank_container.itemAt(5).widget().toolTip(),
                    )

    def test_session_also_collapses_without_mutating_model(self):
        stats = self.fill(150, 'session')
        self.assertEqual(self.d.rank_container.count(), 6)
        self.assertEqual(self.d._session['task_stats'], stats)
        session_row = self.d.rank_container.itemAt(0).widget()
        self.assertTrue(session_row.toolTip())

    def test_aggregate_counts_weighted_score_and_percentages(self):
        stats = self.fill(10)
        rest = list(stats.values())[:5]
        rest_m = sum(s['matches'] for s in rest)
        rest_c = sum(s['clicks'] for s in rest)
        avg = sum(s['total_score'] for s in rest) / rest_m
        labels = self.d.rank_container.itemAt(5).widget().findChildren(QLabel)
        self.assertEqual(labels[-1].text(), f'{rest_m}次 ({rest_m/55*100:.0f}%) · 均分{avg:.0f}%')
        self.assertIn(
            f'{rest_c:,} 次',
            self.d.hist_clicks_container.itemAt(5).widget().toolTip(),
        )
        bars = [self.d.rank_container.itemAt(i).widget().findChild(QProgressBar).value() for i in range(6)]
        self.assertLessEqual(abs(sum(bars)-1000), 6)

    def test_denominators_choose_max_of_totals_and_task_sum(self):
        self.fill(2)
        self.d._history.update(total_matches=100, total_clicks=200)
        self.d._update_ui_display()
        self.assertIn('(2%)', self.d.rank_container.itemAt(0).widget().findChildren(QLabel)[-1].text())
        self.assertEqual(self.d.get_full_stats_snapshot()[2:], (100, 200))
        self.d._history.update(total_matches=0, total_clicks=0)
        self.assertEqual(self.d.get_full_stats_snapshot()[2:], (3, 6))

    def test_public_snapshots_do_not_allow_model_mutation(self):
        self.fill(150)
        snapshot = self.d.get_full_stats_snapshot()[1]
        snapshot['T000']['matches'] = 999
        self.assertEqual(self.d._history['task_stats']['T000']['matches'], 1)
        self.assertIsNot(self.d.get_scatter_snapshot()[1], self.d._scatter_points)

    def test_dialog_four_sorts_search_true_rank_and_focus(self):
        from widgets.dashboard_charts import FullTaskStatsDialog
        self.d._history.update(task_stats={
            'Many': dict(matches=10, clicks=10, total_score=500),
            'Clicks': dict(matches=2, clicks=20, total_score=120),
            'Score': dict(matches=1, clicks=1, total_score=99),
            'Ratio': dict(matches=1, clicks=15, total_score=80),
        }, total_matches=14, total_clicks=46)
        self.d._on_mode_switched('history')
        dialog = FullTaskStatsDialog(self.d)
        for index, name in enumerate(('Many', 'Clicks', 'Score', 'Ratio')):
            dialog.combo_sort.setCurrentIndex(index)
            self.assertEqual(dialog.table.item(0, 1).text(), name)
            dialog.refresh_data()
            self.assertEqual(dialog.combo_sort.currentIndex(), index)
        dialog.refresh_data(focus='matches')
        dialog.edit_search.setText('  sCoRe  ')
        self.assertEqual(dialog.table.rowCount(), 1)
        self.assertEqual(dialog.table.item(0, 0).text(), '3')
        self.assertEqual(dialog.table.columnCount(), 8)
        self.assertIn('共 4 项 · 当前显示 1 项', dialog.lbl_summary.text())
        dialog.close()

    def test_dialog_click_only_and_zero_denominators(self):
        from widgets.dashboard_charts import FullTaskStatsDialog
        stats = {'ClickOnly': dict(matches=0, clicks=3), 'Empty': dict(matches=0, clicks=0), 'Bad': None}
        with patch.object(self.d, 'get_full_stats_snapshot', return_value=('history', stats, 0, 0)):
            dialog = FullTaskStatsDialog(self.d)
            self.assertEqual(dialog.table.rowCount(), 1)
            for col in (3, 4, 6):
                self.assertEqual(dialog.table.item(0, col).text(), '0.0%')
            self.assertEqual(dialog.table.item(0, 7).text(), '0.00')
            dialog.close()

    def test_dialog_singleton_lifecycle_and_resize_not_refresh(self):
        self.fill(150)
        self.d._open_stats_dialog('matches')
        dialog = self.d._stats_dialog
        self.assertFalse(dialog.testAttribute(Qt.WidgetAttribute.WA_QuitOnClose))
        self.assertTrue(dialog.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose))
        self.d._open_stats_dialog('clicks')
        self.assertIs(self.d._stats_dialog, dialog)
        self.assertEqual(dialog.combo_sort.currentData(), 'clicks')
        with patch.object(dialog, 'refresh_data', wraps=dialog.refresh_data) as refresh:
            self.d._update_history_clicks_display()
            refresh.assert_not_called()
            self.d._update_rank_display()
            refresh.assert_called_once()
        dialog.close()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertIsNone(self.d._stats_dialog)

    def test_rank_large_numbers_and_420px_history_layout(self):
        self.fill(7)
        self.d._history['task_stats']['T006'].update(matches=999999, clicks=999999,
                                                  total_score=89999910)
        self.d._history.update(total_matches=0, total_clicks=0)
        self.d.resize(420, 800)
        self.d.show()
        self.app.processEvents()
        self.d._update_ui_display()
        label = self.d.rank_container.itemAt(0).widget().findChildren(QLabel)[-1]
        self.assertGreaterEqual(label.minimumWidth(), QFontMetrics(label.font()).horizontalAdvance(label.text()))
        self.assertEqual(label.maximumWidth(), 16777215)
        self.assertLessEqual(self.d.widget().width(), self.d.viewport().width())
        self.assertLessEqual(abs(self.d.card_hist_clicks.width()-self.d.card_hist_guide.width()), 1)

    def test_rank_tooltip_renders_opaque_white_native_tooltip_in_both_modes(self):
        self.d.show()
        self.app.processEvents()
        for mode in ('session', 'history'):
            with self.subTest(mode=mode):
                self.fill(7, mode)
                row = self.d.rank_container.itemAt(0).widget()
                expected = row.toolTip()
                self.assertTrue(expected.startswith('T006: 触发'))
                for child in row.findChildren(QLabel) + row.findChildren(QProgressBar):
                    self.assertEqual(child.toolTip(), expected)

                QToolTip.showText(row.mapToGlobal(QPoint(2, 2)), expected, row)
                self.app.processEvents()
                tips = [
                    w for w in self.app.topLevelWidgets()
                    if w.metaObject().className() == 'QTipLabel' and w.isVisible()
                ]
                self.assertTrue(tips)
                tip = tips[0]
                img = tip.grab().toImage()
                bg = img.pixelColor(3, img.height() // 2)
                border = img.pixelColor(0, img.height() // 2)
                self.assertEqual(bg, QColor('#FFFFFF'))
                self.assertEqual(bg.alpha(), 255)
                self.assertEqual(border, QColor('#D6E9FA'))
                QToolTip.hideText()
                self.app.processEvents()

    def test_history_switch_keeps_50ms_debounce_copy_empty_and_reload_resets_task_stats(self):
        from PyQt6.QtWidgets import QPushButton

        self.assertEqual(self.d._hist_resize_timer.interval(), 50)
        self.d._on_mode_switched('history')
        self.assertEqual(self.d._hist_resize_timer.interval(), 50)

        QApplication.clipboard().setText('keep-existing-clipboard')
        dummy_btn = QPushButton('复制记录', self.d)
        self.d._on_copy_logs_clicked(dummy_btn)
        self.assertEqual(QApplication.clipboard().text(), 'keep-existing-clipboard')
        self.assertEqual(dummy_btn.text(), '暂无记录')

        self.d.load_stats_history({'total_matches': 3, 'task_stats': {'A': {'matches': 3, 'clicks': 3, 'total_score': 270.0}}})
        self.assertIn('A', self.d._history['task_stats'])
        self.d.load_stats_history({'total_matches': 0})
        self.assertEqual(self.d._history['task_stats'], {})


if __name__ == '__main__':
    unittest.main()
