"""第二阶段看板限高、全量明细和弹窗生命周期隔离回归。"""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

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

    def test_damaged_history_protects_original_until_valid_reload(self):
        valid = {'matches': 3, 'clicks': 4, 'total_score': 254.0}
        for raw in ([], {'task_stats': None}, {'task_stats': []},
                    {'task_stats': {'A': valid, 'B': None}},
                    {'task_stats': {'A': {'clicks': {}}}}, {'total_scans': []},
                    {'recent_logs': {}}, {'recent_logs': ['正常', 1]}):
            with self.subTest(raw=raw), self.assertLogs('pages.dashboard_page', level='WARNING'):
                self.d.load_stats_history(raw)
                self.assertTrue(self.d.stats_load_failed)
                self.assertEqual(self.d.export_stats_history(), {})
                if isinstance(raw, dict) and isinstance(raw.get('task_stats'), dict) and 'B' in raw['task_stats']:
                    self.assertEqual(self.d._history['task_stats'], {'A': valid})
        self.d.load_stats_history({'total_run_time_sec': 6, 'total_scans': -2,
                                   'task_stats': {'A': {'matches': -3, 'clicks': False,
                                                        'total_score': float('inf')}}})
        self.assertFalse(self.d.stats_load_failed)
        exported = self.d.export_stats_history()
        self.assertEqual((exported['total_run_seconds'], exported['total_scans']), (6, 0))
        self.assertEqual(exported['task_stats']['A'], dict(matches=0, clicks=0, total_score=0.0))

    def test_empty_or_unreadable_reload_does_not_display_previous_history(self):
        self.d._on_mode_switched('history')
        for raw in (None, []):
            self.d.load_stats_history({'total_matches': 3, 'recent_logs': ['上一份记录']})
            self.d.load_stats_history(raw)
            self.assertEqual(self.d.kpi_mat_v.text(), '0 次')
            self.assertEqual(self.d.list_logs.item(0).text(), '暂无历史执行流水')
            self.assertEqual(self.d.stats_load_failed, raw is not None)

    def test_history_totals_repaired_for_kpis_and_export_without_reducing_larger_totals(self):
        tasks = {'A': {'matches': 3, 'clicks': 4}, 'B': {'matches': 0, 'clicks': 2}}
        self.d._on_mode_switched('history')
        for totals, expected in (({}, (3, 6)), ({'total_matches': 1, 'total_clicks': 10}, (3, 10)),
                                 ({'total_matches': 12, 'total_clicks': 2}, (12, 6))):
            with self.subTest(totals=totals):
                self.d.load_stats_history(dict(task_stats=tasks, **totals))
                self.assertEqual(self.d.kpi_mat_v.text(), f'{expected[0]} 次')
                self.assertEqual(self.d.kpi_clk_v.text(), f'{expected[1]} 次')
                self.assertEqual(self.d.get_full_stats_snapshot()[2:], expected)
                exported = self.d.export_stats_history()
                self.assertEqual((exported['total_matches'], exported['total_clicks']), expected)

    def test_running_partial_batches_update_scatter_without_extra_matches_or_scores(self):
        owner = SimpleNamespace(_save_config=Mock())
        self.d._main_window = owner
        self.d.on_engine_started()
        self.d.on_task_triggered(dict(name='A', clicks=[(1, 2)], score=88.0, delay_ms=10))
        with patch.object(self.d.scatter_chart, 'update_data', wraps=self.d.scatter_chart.update_data) as update:
            for pts in ([(3, 4), (5, 6)], [(7, 8)], []):
                self.d.on_partial_clicks_recorded(dict(name='A', clicks=pts, score=99.0))
            self.assertEqual(update.call_count, 2)
        self.assertEqual(self.d.kpi_clk_v.text(), '4 次')
        self.assertEqual(self.d.list_logs.count(), 3)
        self.assertEqual([(pt.tx, pt.ty) for pt in self.d.get_scatter_snapshot()[1]],
                         [(1, 2), (3, 4), (5, 6), (7, 8)])
        self.assertEqual(sum(self.d._trend_buckets.values()), 1)
        expected = dict(matches=1, clicks=4, total_score=88.0)
        self.assertEqual(self.d._session['task_stats']['A'], expected)
        self.d.on_stats_updated(dict(scan_delta=3, scan_cost_delta_ms=15, elapsed_sec=2.5))
        snapshot = self.d.export_stats_history()
        self.assertEqual(snapshot, self.d.export_stats_history())
        self.assertEqual(self.d._history['task_stats'], {})
        self.d.on_engine_stopped(save=False)
        self.d.on_engine_stopped()
        owner._save_config.assert_not_called()
        self.assertEqual(self.d.export_stats_history(), snapshot)
        self.assertEqual(snapshot['task_stats']['A'], expected)
        self.d.on_partial_clicks_recorded(dict(name='A', clicks=[(9, 10)], score=91.0))
        self.assertEqual(self.d._history['task_stats']['A'], dict(expected, clicks=5))
        owner._save_config.assert_called_once_with()
        self.d.on_engine_started()
        self.d.on_engine_stopped()
        self.assertEqual(owner._save_config.call_count, 2)
        self.assertEqual(self.d._history['total_clicks'], 5)

    def test_partial_only_included_in_detail_count_without_inventing_matches(self):
        self.d.on_engine_started()
        self.d.on_partial_clicks_recorded(dict(name='中断', clicks=[(10, 20)], score=99))
        self.d._update_rank_display()
        self.assertEqual(self.d._session['matches'], 0)
        self.assertFalse(self.d._trend_buckets)
        self.assertEqual(self.d.btn_rank_all.text(), '查看全部 (1)')
        for i in range(6):
            self.d.on_task_triggered(dict(name=str(i), clicks=[(i, i)], score=90))
        self.d.on_engine_stopped()
        self.assertEqual(self.d.rank_container.count(), 6)
        self.assertFalse(self.d.btn_rank_all.isHidden())
        self.assertEqual(self.d.btn_rank_all.text(), '查看全部 (7)')
        self.d._open_stats_dialog()
        self.assertEqual(self.d._stats_dialog.table.rowCount(), 7)
        self.assertEqual(self.d._stats_dialog.table.item(6, 1).text(), '中断')
        self.assertEqual(self.d._stats_dialog.table.item(6, 2).text(), '0')
        self.d._on_mode_switched('history')
        self.assertEqual(self.d.btn_hist_clicks_all.text(), '查看全部 (7)')

    def test_history_mode_skips_running_rank_refresh_and_restores_session(self):
        self.d.on_engine_started()
        self.d.on_task_triggered(dict(name='A', clicks=[(1, 2)]))
        self.assertTrue(self.d._rank_debounce_timer.isActive())
        self.d._on_mode_switched('history')
        self.assertFalse(self.d._rank_debounce_timer.isActive())
        with patch.object(self.d, '_update_kpi_display') as kpi, \
             patch.object(self.d.trend_chart, 'update_data') as trend:
            self.d.on_stats_updated(dict(scan_delta=2, elapsed_sec=10))
            self.d._on_timer_tick()
            kpi.assert_not_called()
            trend.assert_not_called()
            self.assertEqual(self.d._session['scans'], 2)
        with patch.object(self.d, '_update_rank_display') as refresh:
            self.d.on_task_triggered(dict(name='B', clicks=[(2, 3)]))
            self.d.on_partial_clicks_recorded(dict(name='C', clicks=[(3, 4)]))
            self.assertFalse(self.d._rank_debounce_timer.isActive())
            refresh.assert_not_called()
        self.assertEqual(self.d.kpi_clk_v.text(), '0 次')
        self.d._on_mode_switched('session')
        self.assertEqual(self.d.kpi_clk_v.text(), '3 次')
        self.assertEqual(self.d.list_logs.count(), 3)
        self.assertEqual(len(self.d.get_scatter_snapshot()[1]), 3)
        self.d._on_mode_switched('history')
        self.d.on_engine_stopped()
        self.assertEqual(self.d.kpi_clk_v.text(), '3 次')
        self.assertEqual(self.d.rank_container.count(), 2)

    def test_fractional_frequency_and_theoretical_scan_rate(self):
        self.d._session.update(run_seconds=0.75, matches=1, scans=2, scan_cost_ms=20.0)
        self.d._update_kpi_display()
        self.assertEqual(self.d.kpi_dur_v.text(), '00:00:00')
        self.assertEqual(self.d.kpi_mat_s.text(), '频率: 80.0 次/分')
        self.assertEqual(self.d.kpi_cst_s.text(), '理论扫描速率: 100.0 轮/秒')

    def test_batch_rename_swaps_and_merges_only_original_names(self):
        self.d.load_stats_history({'task_stats': {'A': dict(matches=2, clicks=4, total_score=170),
                                                  'B': dict(matches=1, clicks=3, total_score=76)}})
        self.d.on_engine_started()
        self.d.on_task_triggered(dict(name='A', clicks=[(1, 2)], score=97))
        self.d.on_partial_clicks_recorded(dict(name='B', clicks=[(3, 4), (5, 6)]))
        self.d.on_engine_stopped(save=False)
        before = self.d.export_stats_history()
        session = self.d.get_full_stats_snapshot()[1]
        with patch.object(self.d, '_update_ui_display', wraps=self.d._update_ui_display) as refresh:
            self.d.on_tasks_renamed({'A': 'B', 'B': 'A', 'missing': 'A', 'C': 'C'})
            refresh.assert_called_once_with()
        for stats, source in ((self.d._history, before['task_stats']), (self.d._session, session)):
            self.assertEqual(stats['task_stats'], {'B': source['A'], 'A': source['B']})
        self.assertEqual([p.task_name for p in self.d.get_scatter_snapshot()[1]], ['B', 'A', 'A'])
        self.d.on_tasks_renamed({'B': 'A', 'A': 'C'})
        self.assertEqual(self.d._history['task_stats'], {'A': before['task_stats']['A'],
                                                       'C': before['task_stats']['B']})
        self.assertEqual([p.task_name for p in self.d.get_scatter_snapshot()[1]], ['A', 'C', 'C'])
        self.d.on_task_renamed('C', 'A')
        self.assertEqual(self.d._history['task_stats'], {'A': dict(matches=4, clicks=10, total_score=343)})
        self.assertEqual(self.d._session['task_stats'], {'A': dict(matches=1, clicks=3, total_score=97)})
        self.assertEqual(self.d.export_stats_history()['recent_logs'], before['recent_logs'])

    def test_clear_cancelled_if_engine_busy_before_or_during_confirmation(self):
        owner = SimpleNamespace(_engine_dying=True, _run_generation=1, _save_config=Mock())
        self.d._main_window = owner
        self.fill(2)
        before = self.d.export_stats_history()
        with patch('pages.scheme_io.styled_msgbox') as styled, patch('pages.scheme_io.exec_msgbox_centered') as show:
            self.d._on_clear_clicked()
            styled.assert_not_called()
            box = styled.return_value
            box.clickedButton.return_value = box.addButton.return_value
            for obj, attr, value in ((owner, '_engine_dying', True), (self.d, '_running', True),
                                     (owner, '_run_generation', 2)):
                owner._engine_dying = False
                self.d._running = False
                show.side_effect = lambda *_: setattr(obj, attr, value)
                with self.assertLogs('pages.dashboard_page', level='WARNING'):
                    self.d._on_clear_clicked()
            self.assertEqual(show.call_count, 3)
        owner._save_config.assert_not_called()
        self.assertEqual(self.d.export_stats_history(), before)

    def test_unsaved_clear_restores_protected_history_and_session_then_allows_retry(self):
        raw = {'task_stats': [], 'total_matches': 2, 'recent_logs': ['原始流水']}
        with self.assertLogs('pages.dashboard_page', level='WARNING'):
            self.d.load_stats_history(raw)
        self.d.on_engine_started()
        self.d.on_task_triggered(dict(name='A', clicks=[(3, 4)], score=90))
        self.d.on_engine_stopped(save=False)
        original_history = self.d._history
        owner = SimpleNamespace(_global_settings={'stats_history': raw}, _update_remote_status_cache=Mock())
        self.d._main_window = owner

        def save(*, notify_on_error):
            owner._global_settings['stats_history'] = self.d.export_stats_history()
            return False

        owner._save_config = Mock(side_effect=save)
        with patch('pages.scheme_io.styled_msgbox') as styled, patch('pages.scheme_io.exec_msgbox_centered') as show:
            box = styled.return_value
            box.clickedButton.return_value = box.addButton.return_value
            self.d._on_clear_clicked()
            self.assertEqual(show.call_count, 2)
            box.setWindowTitle.assert_called_with('清空统计失败')
        owner._save_config.assert_called_once_with(notify_on_error=False)
        owner._update_remote_status_cache.assert_not_called()
        self.assertTrue(self.d.stats_load_failed)
        self.assertIs(owner._global_settings['stats_history'], raw)
        self.assertIs(self.d._history, original_history)
        self.assertEqual(self.d._history['total_matches'], 3)
        self.assertEqual(self.d._history_logs[-1], '原始流水')
        self.assertEqual(self.d._session['matches'], 1)
        self.assertEqual(self.d.kpi_clk_v.text(), '1 次')
        self.assertEqual(len(self.d.get_scatter_snapshot()[1]), 1)
        self.assertEqual(sum(self.d._trend_buckets.values()), 1)
        owner._save_config = Mock(return_value=None)
        self.assertTrue(self.d._reset_all_stats())
        owner._update_remote_status_cache.assert_called_once_with()
        self.assertFalse(self.d.stats_load_failed)
        self.assertEqual(self.d.export_stats_history()['total_matches'], 0)
        self.assertFalse(self.d._session_logs or self.d._history_logs or self.d._trend_buckets)
        self.assertFalse(self.d.get_scatter_snapshot()[1])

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

    def test_dialog_reuses_cells_and_updates_text_and_tooltips(self):
        from widgets.dashboard_charts import FullTaskStatsDialog

        self.fill(3)
        dialog = FullTaskStatsDialog(self.d)
        table = dialog.table
        first_row = [table.item(0, col) for col in range(table.columnCount())]
        with patch('widgets.dashboard_charts.QTableWidgetItem') as create:
            dialog.refresh_data()
            self.d._history['task_stats']['T000']['clicks'] = 1000
            dialog.refresh_data(focus='clicks')
            create.assert_not_called()
        for col, item in enumerate(first_row):
            self.assertIs(table.item(0, col), item)
            self.assertEqual(item.toolTip(), item.text())
        self.assertEqual(first_row[1].text(), 'T000')
        self.assertEqual(first_row[5].text(), '1,000')
        dialog.edit_search.setText('T001')
        self.assertEqual(table.rowCount(), 1)
        self.assertEqual(first_row[1].toolTip(), 'T001')
        dialog.edit_search.clear()
        self.assertEqual(table.rowCount(), 3)
        self.assertEqual(table.item(2, 1).toolTip(), 'T001')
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

    def test_task_names_look_like_markup_but_render_as_plain_text(self):
        self.d.load_stats_history({'task_stats': {'<b>A</b>': {'matches': 1, 'clicks': 2}}})
        self.d._on_mode_switched('history')
        for layout in (self.d.rank_container, self.d.hist_clicks_container):
            labels = layout.itemAt(0).widget().findChildren(QLabel)
            name = next(label for label in labels if label.text() == '<b>A</b>')
            self.assertEqual(name.textFormat(), Qt.TextFormat.PlainText)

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

    def test_trend_window_freezes_on_stop_and_unfreezes_on_clear_or_restart(self):
        now = [1000 * 60.0]
        with patch('widgets.dashboard_charts.time.time', side_effect=lambda: now[0]):
            self.d.on_engine_started()
            self.d.on_task_triggered({'name': 'A', 'score': 90.0, 'clicks': [(10, 10, 0.5, 0.5)], 'delay_ms': 10})
            self.assertEqual(self.d.trend_chart.window_end_minute, 1000)
            self.assertEqual(self.d._trend_buckets.get(1000), 1)

            now[0] = 1005 * 60.0
            self.d.on_engine_stopped(save=False)
            self.assertEqual(self.d.trend_chart.window_end_minute, 1005)

            # 停机 30 分钟后仍定格在停机时刻，在途触发也落到定格窗口内。
            now[0] = 1035 * 60.0
            self.assertEqual(self.d.trend_chart.window_end_minute, 1005)
            self.d.on_task_triggered({'name': 'A', 'score': 92.0, 'clicks': [(20, 20, 0.5, 0.5)], 'delay_ms': 10})
            self.assertEqual(self.d._trend_buckets.get(1005), 1)

            # 清空统计后解冻时间窗口，恢复跟随当前时间。
            self.assertTrue(self.d._reset_all_stats())
            self.assertEqual(self.d.trend_chart.window_end_minute, 1035)
            self.assertEqual(self.d._trend_buckets, {})

            # 再次运行→停机→重启也会正确解冻并跟进最新时间。
            self.d.on_engine_started()
            self.d.on_engine_stopped(save=False)
            self.assertEqual(self.d.trend_chart.window_end_minute, 1035)
            now[0] = 1050 * 60.0
            self.assertEqual(self.d.trend_chart.window_end_minute, 1035)
            self.d.on_engine_started()
            self.assertEqual(self.d.trend_chart.window_end_minute, 1050)
            self.d.on_engine_stopped(save=False)


if __name__ == '__main__':
    unittest.main()
