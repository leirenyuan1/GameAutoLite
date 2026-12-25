from __future__ import annotations

import collections
import copy
import logging
import math
import os
import subprocess
import time

from PyQt6.QtCore import QSize, Qt, QTimer, pyqtSlot
from PyQt6.QtGui import QColor, QFont, QFontMetrics
from PyQt6.QtWidgets import (
    QApplication, QButtonGroup, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QListWidget, QListWidgetItem, QMessageBox, QProgressBar,
    QPushButton, QScrollArea, QSizePolicy, QToolTip, QVBoxLayout, QWidget,
)

from pages.utils import get_primary_screen_physical_size
from styles.colors import (
    CLR_BTN_PRIMARY, CLR_CARD_BORDER,
    CLR_CONTENT_BG, CLR_SIDEBAR_ACT, CLR_TEXT_MAIN, CLR_TEXT_SUB,
)
from styles.icons import button_icon, set_label_icon
from styles.qss import get_tooltip_qss
from widgets.dashboard_charts import (
    ScatterPoint, normalize_click_physical,
    has_task_activity, make_dashboard_card, TrendChartWidget,
    ClickScatterWidget, ClickScatterDialog, FullTaskStatsDialog,
)

logger = logging.getLogger(__name__)

RANK_DISPLAY_LIMIT = 5
RANK_COLLAPSE_THRESHOLD = 6


class DashboardPage(QScrollArea):
    """数据看板主页面 (工业生产级加固实现)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._main_window = parent
        self._running = False
        self._current_view_mode = "session"  # "session" 或 "history"
        self._stats_load_failed = False     # 保护标志：若加载损坏配置，防导出覆盖零值

        # 1. 持久化历史模型
        self._history = self._create_empty_history()
        # 2. 本次运行模型
        self._session = self._create_empty_stats()

        # 3. 数据容器 (显式完整声明，双队列数据源解耦)
        self._session_logs = collections.deque(maxlen=50)
        self._history_logs = collections.deque(maxlen=50)
        self._scatter_points = collections.deque(maxlen=100)
        self._trend_buckets = {}
        self._stats_dialog: FullTaskStatsDialog | None = None
        self.btn_rank_all: QPushButton | None = None
        self.btn_hist_clicks_all: QPushButton | None = None
        self._scatter_dialog: ClickScatterDialog | None = None
        self.btn_zoom: QPushButton | None = None
        self._last_rank_sig: tuple | None = None
        self._last_hist_clicks_sig: tuple | None = None

        # 4. 计时器、真实时钟基准与排行防抖定时器 (BUG-03 修复：基于自然时钟杜绝跳秒)
        self._session_start_time: float = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._on_timer_tick)
        self._rank_debounce_timer = QTimer(self)
        self._rank_debounce_timer.setSingleShot(True)
        self._rank_debounce_timer.setInterval(200)
        self._rank_debounce_timer.timeout.connect(self._update_rank_display)

        # 50ms 历史榜单防抖重算定时器 (FIX-05)
        self._hist_resize_timer = QTimer(self)
        self._hist_resize_timer.setSingleShot(True)
        self._hist_resize_timer.setInterval(50)
        self._hist_resize_timer.timeout.connect(self._update_history_clicks_display)
        # 切换历史模式后的首帧重算定时器（独立于 50ms 防抖定时器，避免覆写其间隔）
        self._hist_mode_sync_timer = QTimer(self)
        self._hist_mode_sync_timer.setSingleShot(True)
        self._hist_mode_sync_timer.setInterval(0)
        self._hist_mode_sync_timer.timeout.connect(self._update_history_clicks_display)
        # 复制日志按钮文案恢复定时器（父级托管，关窗自动取消）
        self._copy_logs_btn: QPushButton | None = None
        self._copy_logs_timer = QTimer(self)
        self._copy_logs_timer.setSingleShot(True)
        self._copy_logs_timer.timeout.connect(self._restore_copy_logs_btn)

        # 5. 构建 UI 界面
        self._setup_ui()

    @property
    def stats_load_failed(self) -> bool:
        """历史结构异常时，主窗口应提示用户并保留原始统计。"""
        return self._stats_load_failed

    @staticmethod
    def _create_empty_history() -> dict:
        return {
            "total_run_seconds": 0.0, "total_scans": 0, "total_scan_cost_ms": 0.0,
            "total_matches": 0, "total_clicks": 0, "task_stats": {},
        }

    def _create_empty_stats(self) -> dict:
        return {
            "run_seconds": 0.0, "scans": 0, "scan_cost_ms": 0.0,
            "last_cost_ms": 0.0, "matches": 0, "clicks": 0, "task_stats": {},
        }

    def _setup_ui(self) -> None:
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setObjectName("dashboard_scroll")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setStyleSheet(f"#dashboard_scroll {{ border: none; background: transparent; }}\n{get_tooltip_qss()}")

        container = QWidget()
        container.setObjectName("dashboard_container")
        container.setStyleSheet(f"#dashboard_container {{ background: {CLR_CONTENT_BG}; }}")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(12, 10, 12, 14)
        layout.setSpacing(10)

        # TopBar
        top_bar = QHBoxLayout()
        title = QLabel("数据看板")
        title.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {CLR_TEXT_MAIN};")
        top_bar.addWidget(title)
        top_bar.addStretch(1)

        self.btn_mode_session = QPushButton("本次运行")
        self.btn_mode_history = QPushButton("历史累计")
        for b in (self.btn_mode_session, self.btn_mode_history):
            b.setCheckable(True)
            b.setFixedHeight(28)
            b.setStyleSheet(
                f"QPushButton {{ background: #FFFFFF; border: 1px solid {CLR_CARD_BORDER}; "
                f"border-radius: 6px; padding: 0 12px; font-size: 12px; color: {CLR_TEXT_SUB}; }} "
                f"QPushButton:checked {{ background: {CLR_BTN_PRIMARY}; color: #FFF; font-weight: bold; }}"
            )
        self.btn_mode_session.setChecked(True)
        self.btn_mode_session.clicked.connect(lambda: self._on_mode_switched("session"))
        self.btn_mode_history.clicked.connect(lambda: self._on_mode_switched("history"))
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.mode_group.addButton(self.btn_mode_session)
        self.mode_group.addButton(self.btn_mode_history)
        top_bar.addWidget(self.btn_mode_session)
        top_bar.addWidget(self.btn_mode_history)

        self.btn_clear = QPushButton("清空统计")
        self.btn_clear.setIcon(button_icon("refresh-cw", CLR_TEXT_SUB, 14, self.devicePixelRatioF()))
        self.btn_clear.setFixedHeight(28)
        self.btn_clear.setStyleSheet(
            f"QPushButton {{ background: #FFFFFF; border: 1px solid {CLR_CARD_BORDER}; "
            f"border-radius: 6px; padding: 0 10px; font-size: 12px; color: {CLR_TEXT_SUB}; }} "
            f"QPushButton:hover {{ border-color: #B0CDE8; color: {CLR_BTN_PRIMARY}; }}"
        )
        self.btn_clear.clicked.connect(self._on_clear_clicked)
        top_bar.addWidget(self.btn_clear)
        layout.addLayout(top_bar)

        # KPI 4 卡片 (2x2 网格紧凑间距与字体，确保 550px 窄窗口下彻底杜绝水平溢出与裁切)
        kpi_grid = QGridLayout()
        kpi_grid.setSpacing(6)
        def _make_kpi(t: str):
            c, cl = make_dashboard_card(t)
            cl.setContentsMargins(6, 6, 6, 6)
            cl.setSpacing(2)
            if cl.count() > 0 and cl.itemAt(0).widget():
                cl.itemAt(0).widget().setStyleSheet(f"font-size: 11px; font-weight: bold; color: {CLR_TEXT_MAIN};")
            v = QLabel("0")
            v.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {CLR_TEXT_MAIN};")
            s = QLabel("—")
            s.setStyleSheet(f"font-size: 10px; color: {CLR_TEXT_SUB};")
            cl.addWidget(v)
            cl.addWidget(s)
            return c, v, s

        c_dur, self.kpi_dur_v, self.kpi_dur_s = _make_kpi("运行时长")
        c_mat, self.kpi_mat_v, self.kpi_mat_s = _make_kpi("匹配触发")
        c_clk, self.kpi_clk_v, self.kpi_clk_s = _make_kpi("累计点击")
        c_cst, self.kpi_cst_v, self.kpi_cst_s = _make_kpi("扫描性能")
        kpi_grid.addWidget(c_dur, 0, 0)
        kpi_grid.addWidget(c_mat, 0, 1)
        kpi_grid.addWidget(c_clk, 1, 0)
        kpi_grid.addWidget(c_cst, 1, 1)
        layout.addLayout(kpi_grid)

        # 任务排行
        # 「任务触发排行与占比」标题栏右侧按钮
        rank_card, rank_layout = make_dashboard_card("任务触发排行与占比")
        self.btn_rank_all = QPushButton("查看全部")
        self.btn_rank_all.setFixedHeight(24)
        self.btn_rank_all.setVisible(False)
        self.btn_rank_all.setStyleSheet(
            f"QPushButton {{ background: #FFFFFF; border: 1px solid {CLR_CARD_BORDER}; border-radius: 4px; "
            f"padding: 0 8px; font-size: 11px; color: {CLR_TEXT_MAIN}; }} "
            f"QPushButton:hover {{ border-color: #B0CDE8; color: {CLR_BTN_PRIMARY}; }}"
        )
        self.btn_rank_all.clicked.connect(lambda: self._open_stats_dialog("matches"))
        if rank_layout.count() > 0:
            hdr_rank = rank_layout.itemAt(0).widget()
            hdr_rank.setFixedHeight(24)
            rank_layout.removeWidget(hdr_rank)
            h_row_rank = QHBoxLayout()
            h_row_rank.addWidget(hdr_rank)
            h_row_rank.addStretch(1)
            h_row_rank.addWidget(self.btn_rank_all)
            rank_layout.insertLayout(0, h_row_rank)
        self.rank_container = QVBoxLayout()
        rank_layout.addLayout(self.rank_container)
        layout.addWidget(rank_card)

        # 双栏图表 (折线图 + 散点图与放大按钮接入)
        charts_row = QHBoxLayout()
        c_trend, l_trend = make_dashboard_card("触发频率趋势 (最近15分钟)")
        if l_trend.count() > 0 and l_trend.itemAt(0).widget():
            l_trend.itemAt(0).widget().setFixedHeight(24)  # 严格对齐右侧放大按钮卡片高度，消除6px高低肩
        self.trend_chart = TrendChartWidget()
        l_trend.addWidget(self.trend_chart)

        c_scat, l_scat = make_dashboard_card("点击分布")
        self.btn_zoom = QPushButton()
        self.btn_zoom.setIcon(button_icon("maximize-2", CLR_TEXT_SUB, 14, self.devicePixelRatioF()))
        self.btn_zoom.setFixedSize(24, 24)
        self.btn_zoom.setToolTip("放大查看")
        self.btn_zoom.setStyleSheet(
            f"QPushButton {{ background: #FFFFFF; border: 1px solid {CLR_CARD_BORDER}; border-radius: 4px; }} "
            f"QPushButton:hover {{ border-color: #B0CDE8; color: {CLR_BTN_PRIMARY}; }}"
        )
        self.btn_zoom.clicked.connect(self._open_scatter_dialog)

        if l_scat.count() > 0:
            hdr_scat = l_scat.itemAt(0).widget()
            l_scat.removeWidget(hdr_scat)
            h_row_scat = QHBoxLayout()
            h_row_scat.addWidget(hdr_scat)
            h_row_scat.addStretch(1)
            h_row_scat.addWidget(self.btn_zoom)
            l_scat.insertLayout(0, h_row_scat)

        self.scatter_chart = ClickScatterWidget()
        l_scat.addWidget(self.scatter_chart)

        self.card_trend = c_trend
        self.card_scat = c_scat

        # 历史累计模式双卡片 (点击贡献榜 + 数据存储与备份迁移指引)
        self.card_hist_clicks, l_hist_clicks = make_dashboard_card("各任务累计点击贡献")
        self.card_hist_clicks.setMinimumWidth(0)
        self.btn_hist_clicks_all = QPushButton("查看全部")
        self.btn_hist_clicks_all.setFixedHeight(24)
        self.btn_hist_clicks_all.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.btn_hist_clicks_all.setVisible(False)
        self.btn_hist_clicks_all.setStyleSheet(
            f"QPushButton {{ background: #FFFFFF; border: 1px solid {CLR_CARD_BORDER}; border-radius: 4px; "
            f"padding: 0 6px; font-size: 11px; color: {CLR_TEXT_MAIN}; }} "
            f"QPushButton:hover {{ border-color: #B0CDE8; color: {CLR_BTN_PRIMARY}; }}"
        )
        self.btn_hist_clicks_all.clicked.connect(lambda: self._open_stats_dialog("clicks"))
        self._hdr_hist_clicks: QLabel | None = None
        if l_hist_clicks.count() > 0:
            hdr_hc = l_hist_clicks.itemAt(0).widget()
            hdr_hc.setFixedHeight(24)
            hdr_hc.setMinimumWidth(0)
            hdr_hc.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            hdr_hc.setToolTip("各任务累计点击贡献")
            self._hdr_hist_clicks = hdr_hc
            l_hist_clicks.removeWidget(hdr_hc)
            h_row_hc = QHBoxLayout()
            h_row_hc.addWidget(hdr_hc, 1)
            h_row_hc.addWidget(self.btn_hist_clicks_all)
            l_hist_clicks.insertLayout(0, h_row_hc)
        self.hist_clicks_container = QVBoxLayout()
        self.hist_clicks_container.setContentsMargins(0, 4, 0, 4)
        self.hist_clicks_container.setSpacing(8)
        l_hist_clicks.addLayout(self.hist_clicks_container)
        l_hist_clicks.addStretch(1)

        self.card_hist_guide, l_hist_guide = make_dashboard_card("数据存储与备份迁移指引")
        self.card_hist_guide.setMinimumWidth(0)
        if l_hist_guide.count() > 0 and l_hist_guide.itemAt(0).widget():
            hdr = l_hist_guide.itemAt(0).widget()
            hdr.setFixedHeight(24)
            hdr.setMinimumWidth(0)

        guide_box = QFrame()
        guide_box.setObjectName("guide_box_panel")
        guide_box.setStyleSheet(
            "#guide_box_panel {"
            "  background: #F4F9FD;"
            "  border: 1px solid #D2E3F7;"
            "  border-radius: 6px;"
            "}"
        )
        guide_box_layout = QVBoxLayout(guide_box)
        guide_box_layout.setContentsMargins(8, 8, 8, 8)
        guide_box_layout.setSpacing(8)

        def _make_guide_row(icon_name: str, icon_clr: str, title_str: str, desc_str: str) -> QWidget:
            row_w = QWidget()
            row_l = QHBoxLayout(row_w)
            row_l.setContentsMargins(0, 0, 0, 0)
            row_l.setSpacing(6)
            ic_lbl = QLabel()
            ic_lbl.setFixedSize(16, 16)
            set_label_icon(ic_lbl, icon_name, icon_clr, 14)
            row_l.addWidget(ic_lbl, 0, Qt.AlignmentFlag.AlignTop)

            col = QVBoxLayout()
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(1)
            t_lbl = QLabel(title_str)
            t_lbl.setStyleSheet(f"font-size: 11px; font-weight: bold; color: {CLR_TEXT_MAIN};")
            d_lbl = QLabel(desc_str)
            d_lbl.setWordWrap(True)
            d_lbl.setStyleSheet(f"font-size: 10px; color: {CLR_TEXT_SUB};")
            col.addWidget(t_lbl)
            col.addWidget(d_lbl)
            row_l.addLayout(col, 1)
            return row_w

        guide_box_layout.addWidget(_make_guide_row(
            "save", CLR_BTN_PRIMARY, "本地自动保存",
            "战绩与配置存至根目录 config.json，模板图存至 screenshots/ 目录。"
        ))
        guide_box_layout.addWidget(_make_guide_row(
            "folder", CLR_SIDEBAR_ACT, "版本升级迁移",
            "换机或升级时，将旧版 config.json 与 screenshots/ 复制覆盖到新版即可继承全部数据。"
        ))
        guide_box_layout.addWidget(_make_guide_row(
            "info", CLR_TEXT_SUB, "清空重置说明",
            "点击右上角「清空统计」将归零所有历史累计战绩。"
        ))
        l_hist_guide.addWidget(guide_box)
        l_hist_guide.addStretch(1)

        self.btn_open_config_dir = QPushButton("打开配置所在目录")
        self.btn_open_config_dir.setIcon(button_icon("folder", CLR_TEXT_MAIN, 14, self.devicePixelRatioF()))
        self.btn_open_config_dir.setFixedHeight(28)
        self.btn_open_config_dir.setStyleSheet(
            f"QPushButton {{ background: #FFFFFF; border: 1px solid {CLR_CARD_BORDER}; border-radius: 6px; "
            f"padding: 0 10px; font-size: 11px; color: {CLR_TEXT_MAIN}; font-weight: bold; }} "
            f"QPushButton:hover {{ border-color: #B0CDE8; color: {CLR_BTN_PRIMARY}; }}"
        )
        self.btn_open_config_dir.clicked.connect(self._on_open_config_dir)
        l_hist_guide.addWidget(self.btn_open_config_dir)

        # 初始默认处于 session 模式，隐藏历史卡片
        self.card_hist_clicks.setVisible(False)
        self.card_hist_guide.setVisible(False)

        # 确保全部卡片加入行布局 (历史双卡采用 1:1 均分自适应)
        charts_row.addWidget(self.card_trend, 6)
        charts_row.addWidget(self.card_scat, 4)
        charts_row.addWidget(self.card_hist_clicks, 1)
        charts_row.addWidget(self.card_hist_guide, 1)
        layout.addLayout(charts_row)

        # 流水卡片 (关闭水平滚动条，统一行高与精确固定高度 136px，消除半截横切)
        c_log, l_log = make_dashboard_card("最近执行流水 (最近50条)")
        btn_copy = QPushButton("复制记录")
        btn_copy.setIcon(button_icon("copy", CLR_TEXT_SUB, 14, self.devicePixelRatioF()))
        btn_copy.setFixedHeight(24)
        btn_copy.setStyleSheet(
            f"QPushButton {{ background: #FFFFFF; border: 1px solid {CLR_CARD_BORDER}; border-radius: 4px; padding: 0 8px; font-size: 11px; color: {CLR_TEXT_MAIN}; }} "
            f"QPushButton:hover {{ border-color: #B0CDE8; color: {CLR_BTN_PRIMARY}; }}"
        )
        btn_copy.clicked.connect(lambda: self._on_copy_logs_clicked(btn_copy))
        if l_log.count() > 0:
            hdr_log = l_log.itemAt(0).widget()
            l_log.removeWidget(hdr_log)
            h_row_log = QHBoxLayout()
            h_row_log.addWidget(hdr_log)
            h_row_log.addStretch(1)
            h_row_log.addWidget(btn_copy)
            l_log.insertLayout(0, h_row_log)

        self.list_logs = QListWidget()
        self.list_logs.setFixedHeight(136)
        self.list_logs.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_logs.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list_logs.setUniformItemSizes(True)
        self.list_logs.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerItem)
        self.list_logs.setObjectName("dashboard_logs_list")
        self.list_logs.setStyleSheet(
            f"#dashboard_logs_list {{ background: transparent; border: 1px solid #EDF5FD; border-radius: 6px; "
            f"font-size: 12px; color: {CLR_TEXT_MAIN}; }}"
        )
        l_log.addWidget(self.list_logs)
        layout.addWidget(c_log)

        self.setWidget(container)
        self._update_ui_display()
        self._refresh_logs_display()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if getattr(self, "_current_view_mode", "session") == "history":
            if hasattr(self, "_hist_resize_timer"):
                self._hist_resize_timer.start(50)

    def hideEvent(self, event) -> None:
        QToolTip.hideText()
        super().hideEvent(event)

    # ------------------------------------------------------------
    # 单例弹窗工厂与销毁回调
    # ------------------------------------------------------------
    def get_scatter_snapshot(self) -> tuple[bool, list[ScatterPoint]]:
        """返回 (是否处于历史模式, 当前散点列表浅拷贝)，供高清大图弹窗只读消费."""
        return (self._current_view_mode == "history", list(self._scatter_points))

    def get_full_stats_snapshot(self) -> tuple[str, dict, int, int]:
        """返回 (当前模式, task_stats 深拷贝, 总匹配分母, 总点击分母)，供明细弹窗只读消费."""
        is_sess = (self._current_view_mode == "session")
        target_stats = self._session.get("task_stats", {}) if is_sess else self._history.get("task_stats", {})
        valid_vals = [v for v in target_stats.values() if isinstance(v, dict)]
        total_matches = self._session.get("matches", 0) if is_sess else self._history.get("total_matches", 0)
        sum_m = sum(v.get("matches", 0) for v in valid_vals if v.get("matches", 0) > 0)
        tot_m = max(total_matches, sum_m)
        total_clicks = self._session.get("clicks", 0) if is_sess else self._history.get("total_clicks", 0)
        sum_c = sum(v.get("clicks", 0) for v in valid_vals if v.get("clicks", 0) > 0)
        denom_clicks = max(total_clicks, sum_c)
        return (self._current_view_mode, copy.deepcopy(target_stats), tot_m, denom_clicks)

    def _open_stats_dialog(self, focus: str = "matches") -> None:
        try:
            if self._stats_dialog is None:
                self._stats_dialog = FullTaskStatsDialog(self, focus=focus)
                self._stats_dialog.destroyed.connect(self._on_stats_dialog_destroyed)
            else:
                self._stats_dialog.refresh_data(focus=focus)
            self._stats_dialog.show()
            self._stats_dialog.raise_()
            self._stats_dialog.activateWindow()
        except Exception as e:
            logger.error(f"打开任务明细弹窗异常: {e}")

    def _on_stats_dialog_destroyed(self) -> None:
        self._stats_dialog = None

    def _open_scatter_dialog(self) -> None:
        try:
            if self._scatter_dialog is None:
                self._scatter_dialog = ClickScatterDialog(self)
                self._scatter_dialog.destroyed.connect(self._on_scatter_dialog_destroyed)
            self._scatter_dialog.show()
            self._scatter_dialog.raise_()
            self._scatter_dialog.activateWindow()
        except Exception as e:
            logger.error(f"打开放大弹窗异常: {e}")

    def _on_scatter_dialog_destroyed(self) -> None:
        self._scatter_dialog = None

    def _on_timer_tick(self) -> None:
        try:
            if self._running:
                # 基于单调时钟计算秒数，丝滑均匀且不受系统校时跳变影响
                if self._session_start_time > 0:
                    self._session["run_seconds"] = max(
                        self._session["run_seconds"],
                        time.monotonic() - self._session_start_time,
                    )
                # 历史视图不展示本轮数据，远程监控仍需每秒同步时长。
                if self._current_view_mode == "session":
                    self._update_kpi_display()
                    self.trend_chart.update_data(self._trend_buckets)
                if self._main_window and hasattr(self._main_window, "_update_remote_status_cache"):
                    self._main_window._update_remote_status_cache()
        except Exception as e:
            logger.error(f"计时器更新异常: {e}")

    def get_current_duration_str(self) -> str:
        try:
            total_sec = int(self._session["run_seconds"])
            return f"{total_sec // 3600:02d}:{(total_sec % 3600) // 60:02d}:{total_sec % 60:02d}"
        except Exception:
            return "00:00:00"

    def get_current_match_count(self) -> int:
        try:
            return int(self._session["matches"])
        except Exception:
            return 0

    def load_stats_history(self, raw: dict | None) -> None:
        """加载历史持久化数据，含健壮校验与异常标记."""
        malformed = False

        def _safe_nonneg_float(val) -> float:
            nonlocal malformed
            if isinstance(val, (dict, list, tuple)):
                malformed = True
                return 0.0
            if isinstance(val, bool) or val is None:
                return 0.0
            try:
                num = float(val)
                return max(0.0, num) if math.isfinite(num) else 0.0
            except (ValueError, TypeError, OverflowError):
                return 0.0

        def _safe_nonneg_int(val) -> int:
            if type(val) is int:
                return max(0, val)
            return int(_safe_nonneg_float(val))

        try:
            if raw is None:
                raw = {}
            elif not isinstance(raw, dict):
                malformed = True
                raw = {}
            # 旧版本允许缺字段。已存在的容器结构异常时，仅展示能恢复的部分，禁止写回。
            ts = raw.get("task_stats", {})
            if not isinstance(ts, dict):
                malformed = True
                ts = {}
            parsed_task_stats = {}
            for name, stat in ts.items():
                if not isinstance(stat, dict):
                    malformed = True
                    continue
                parsed_task_stats[str(name)] = {
                    "matches": _safe_nonneg_int(stat.get("matches", 0)),
                    "clicks": _safe_nonneg_int(stat.get("clicks", 0)),
                    "total_score": _safe_nonneg_float(stat.get("total_score", 0.0)),
                }
            parsed_history = {
                "total_run_seconds": _safe_nonneg_float(
                    raw.get("total_run_seconds", raw.get("total_run_time_sec", 0.0))
                ),
                "total_scans": _safe_nonneg_int(raw.get("total_scans", 0)),
                "total_scan_cost_ms": _safe_nonneg_float(raw.get("total_scan_cost_ms", 0.0)),
                "total_matches": _safe_nonneg_int(raw.get("total_matches", 0)),
                "total_clicks": _safe_nonneg_int(raw.get("total_clicks", 0)),
                "task_stats": parsed_task_stats,
            }

            # 缺失或偏小的总数从明细补足，旧版未保留全部明细时仍以较大总数为准。
            for key in ("matches", "clicks"):
                total = sum(stat[key] for stat in parsed_task_stats.values())
                parsed_history[f"total_{key}"] = max(parsed_history[f"total_{key}"], total)

            logs_raw = raw.get("recent_logs", ())
            if not isinstance(logs_raw, (list, tuple)):
                malformed = True
                logs_raw = ()
            parsed_logs = collections.deque(maxlen=50)
            for text in logs_raw:
                if not isinstance(text, str):
                    malformed = True
                elif len(parsed_logs) < parsed_logs.maxlen:
                    parsed_logs.append(text)

            self._history = parsed_history
            self._history_logs = parsed_logs
            self._stats_load_failed = malformed
            if malformed:
                logger.warning("历史统计内部结构异常，仅展示可读取的部分，已暂停写回历史统计。")
            self._update_ui_display()
            self._refresh_logs_display()
        except Exception as e:
            self._stats_load_failed = True
            logger.warning(f"历史数据解析异常，标记保护: {e}")
            self._refresh_logs_display()

    def on_engine_started(self) -> None:
        """引擎启动完整生命周期 (显式清空本次日志队列，杜绝跨轮重复)."""
        try:
            self._running = True
            self._session_start_time = time.monotonic()  # 锚定单调时钟起点
            self._current_view_mode = "session"
            self.btn_mode_session.setChecked(True)
            self.btn_mode_history.setChecked(False)
            if hasattr(self, "_rank_debounce_timer"):
                self._rank_debounce_timer.stop()
            self._session = self._create_empty_stats()
            self._session_logs.clear()       # 显式重置本次日志
            self._scatter_points.clear()
            self._trend_buckets.clear()
            self.trend_chart.set_window_frozen(False)
            self._refresh_logs_display()     # 刷新显示为占位条目
            self._timer.start()              # 时长计时器启动
            self.btn_clear.setEnabled(False) # 运行中禁用清空
            self._update_ui_display()
            if self._scatter_dialog and self._scatter_dialog.isVisible():
                self._scatter_dialog.update()
        except Exception as e:
            logger.error(f"看板启动异常: {e}")

    @staticmethod
    def _add_task_stats(task_stats: dict, name: str, delta: dict) -> None:
        stat = task_stats.setdefault(name, {"matches": 0, "clicks": 0, "total_score": 0.0})
        for key in ("matches", "clicks", "total_score"):
            stat[key] = stat.get(key, 0) + delta.get(key, 0)

    def _merge_session_into(self, history: dict) -> None:
        """停机结算和运行中导出共用合并规则，后者只修改历史副本。"""
        for key in ("run_seconds", "scans", "scan_cost_ms", "matches", "clicks"):
            history[f"total_{key}"] += self._session[key]
        for name, stat in self._session["task_stats"].items():
            self._add_task_stats(history["task_stats"], name, stat)

    def _merged_logs(self) -> list[str]:
        return (list(self._session_logs) + list(self._history_logs))[:50]

    def on_engine_stopped(self, *, save: bool = True) -> None:
        """每轮只结算一次，关窗时可交由主窗口统一保存。"""
        if not self._running:
            return
        self._running = False
        self.trend_chart.set_window_frozen(True)
        if self._session_start_time > 0:
            self._session["run_seconds"] = max(
                self._session["run_seconds"],
                time.monotonic() - self._session_start_time,
            )
            self._session_start_time = 0.0

        # 1. 数值合并
        try:
            self._merge_session_into(self._history)
        except Exception as e:
            logger.error(f"历史数据合并异常: {e}")

        # 2. 日志合并 (独立保护，本次 session 排在最前，截取最新 50 条)
        try:
            self._history_logs = collections.deque(self._merged_logs(), maxlen=50)
        except Exception as e:
            logger.error(f"历史流水合并异常: {e}")

        # 3. 定时器与 UI 刷新
        try:
            if hasattr(self, "_rank_debounce_timer"):
                self._rank_debounce_timer.stop()
            self._timer.stop()
            self.btn_clear.setEnabled(self._can_clear_stats())
            self._update_ui_display()
            self._refresh_logs_display()
            if self._scatter_dialog and self._scatter_dialog.isVisible():
                self._scatter_dialog.update()
            if save and self._main_window and hasattr(self._main_window, "_save_config"):
                self._main_window._save_config()
        except Exception as e:
            logger.error(f"看板停机刷新异常: {e}")

    @pyqtSlot(dict)
    def on_stats_updated(self, data: dict) -> None:
        try:
            if not data:
                return
            scans = data.get("scan_delta", 0)
            cost = data.get("scan_cost_delta_ms", 0.0)
            self._session["scans"] += scans
            self._session["scan_cost_ms"] += cost
            self._session["last_cost_ms"] = data.get("last_cost_ms", 0.0)
            if self._running and "elapsed_sec" in data:
                self._session["run_seconds"] = max(self._session["run_seconds"], float(data["elapsed_sec"]))
            if not self._running:
                # 停机后到达的在途遥测包已错过结算，同步补记历史。
                self._history["total_scans"] += scans
                self._history["total_scan_cost_ms"] += cost
                if self._main_window and hasattr(self._main_window, "_save_config"):
                    self._main_window._save_config()
            if not self._running or self._current_view_mode == "session":
                self._update_kpi_display()
        except Exception as e:
            logger.error(f"更新统计异常: {e}")

    @pyqtSlot(dict)
    def on_task_triggered(self, data: dict) -> None:
        self._record_task_result(data, partial=False)

    @pyqtSlot(dict)
    def on_partial_clicks_recorded(self, data: dict) -> None:
        """运行中或停机后均可补记已完成的点击，不计为完整触发。"""
        self._record_task_result(data, partial=True)

    def _record_task_result(self, data: dict, *, partial: bool) -> None:
        if not isinstance(data, dict) or not data:
            return
        clicks = data.get("clicks") or []
        if partial and not clicks:
            return
        try:
            tname = data.get("name", "未命名")
            delta = {
                "matches": 0 if partial else 1,
                "clicks": len(clicks),
                "total_score": 0.0 if partial else data.get("score", 0.0),
            }
            self._session["matches"] += delta["matches"]
            self._session["clicks"] += delta["clicks"]
            self._add_task_stats(self._session["task_stats"], tname, delta)
            if not self._running:
                # 停机后到达的包已错过本轮合并，需同时补记历史。
                self._history["total_matches"] += delta["matches"]
                self._history["total_clicks"] += delta["clicks"]
                self._add_task_stats(self._history["task_stats"], tname, delta)

            if not partial:
                epoch_min = self.trend_chart.window_end_minute
                self._trend_buckets[epoch_min] = self._trend_buckets.get(epoch_min, 0) + 1
                cutoff_min = epoch_min - 20
                for old_min in [m for m in self._trend_buckets if m < cutoff_min]:
                    del self._trend_buckets[old_min]

            sw_px, sh_px = get_primary_screen_physical_size()
            tstr = time.strftime("%H:%M:%S")
            for pt in clicks:
                if len(pt) >= 2:
                    tx, ty = int(pt[0]), int(pt[1])
                    nx, ny = normalize_click_physical(tx, ty, sw_px, sh_px)
                    self._scatter_points.append(ScatterPoint(nx, ny, tx, ty, tname, tstr))

            if partial:
                coord_str = f"{clicks[-1][0]},{clicks[-1][1]}"
                text = f"{tstr} 中断补记「{tname}」· 已完成 {len(clicks)} 次点击 · 末点 ({coord_str})"
            else:
                coord_str = f"{clicks[0][0]},{clicks[0][1]}" if clicks else "—"
                text = f"{tstr} 触发「{tname}」· 精度 {data.get('score')}% · 落点 ({coord_str}) · 延迟 {data.get('delay_ms')}ms"
            self._session_logs.appendleft(text)
            if not self._running:
                self._history_logs.appendleft(text)
                self._update_ui_display()
                self._refresh_logs_display()
                if self._main_window and hasattr(self._main_window, "_save_config"):
                    self._main_window._save_config()
            elif self._current_view_mode == "session":
                # 运行中历史保持不变，切回本轮时由模式切换统一刷新。
                if self.list_logs.count() == 1 and self.list_logs.item(0).data(Qt.ItemDataRole.UserRole) == "placeholder":
                    self.list_logs.clear()
                item = QListWidgetItem(text)
                item.setSizeHint(QSize(0, 22))
                self.list_logs.insertItem(0, item)
                while self.list_logs.count() > 50:
                    self.list_logs.takeItem(self.list_logs.count() - 1)
                self._update_kpi_display()
                if not partial:
                    self.trend_chart.update_data(self._trend_buckets)
                self.scatter_chart.update_data(self._scatter_points)
                if not self._rank_debounce_timer.isActive():
                    self._rank_debounce_timer.start()
            if (self._current_view_mode == "session" and self._scatter_dialog
                    and self._scatter_dialog.isVisible()):
                self._scatter_dialog.update()
        except Exception:
            logger.exception("记录任务执行结果异常")

    def export_stats_history(self) -> dict:
        """返回完整快照。结构损坏或导出失败时返回空字典，请主窗口保留原数据。"""
        if self._stats_load_failed:
            return {}
        try:
            history = copy.deepcopy(self._history)
            if self._running:
                self._merge_session_into(history)
                history["recent_logs"] = self._merged_logs()
            else:
                history["recent_logs"] = list(self._history_logs)
            return history
        except Exception:
            logger.exception("历史统计导出失败，跳过本次历史写回。")
            return {}

    def _refresh_logs_display(self) -> None:
        """清空并重填 list_logs，占位条目带 UserRole='placeholder' 标记."""
        try:
            self.list_logs.clear()
            target_logs = self._session_logs if self._current_view_mode == "session" else self._history_logs
            if not target_logs:
                tip = "暂无本次运行流水" if self._current_view_mode == "session" else "暂无历史执行流水"
                item = QListWidgetItem(tip)
                item.setSizeHint(QSize(0, 22))
                item.setData(Qt.ItemDataRole.UserRole, "placeholder")
                item.setForeground(QColor(CLR_TEXT_SUB))
                self.list_logs.addItem(item)
            else:
                for text in target_logs:
                    item = QListWidgetItem(text)
                    item.setSizeHint(QSize(0, 22))
                    self.list_logs.addItem(item)
        except Exception as e:
            logger.error(f"刷新流水列表异常: {e}")

    def _update_kpi_display(self) -> None:
        try:
            is_sess = (self._current_view_mode == "session")
            cur = self._session if is_sess else {
                "run_seconds": self._history.get("total_run_seconds", self._history.get("total_run_time_sec", 0.0)),
                "matches": self._history.get("total_matches", 0),
                "clicks": self._history.get("total_clicks", 0),
                "scans": self._history.get("total_scans", 0),
                "scan_cost_ms": self._history.get("total_scan_cost_ms", 0.0),
                "last_cost_ms": 0.0,
            }
            elapsed = cur["run_seconds"]
            sec = int(elapsed)
            self.kpi_dur_v.setText(f"{sec // 3600:02d}:{(sec % 3600) // 60:02d}:{sec % 60:02d}")
            self.kpi_dur_s.setText("状态: 运行中" if self._running else "状态: 已就绪")

            m = cur["matches"]
            self.kpi_mat_v.setText(f"{m} 次")
            freq = m * 60.0 / elapsed if elapsed > 0 else 0.0
            self.kpi_mat_s.setText(f"频率: {freq:.1f} 次/分")

            c = cur["clicks"]
            self.kpi_clk_v.setText(f"{c} 次")
            ratio = (c / float(m)) if m > 0 else 0.0
            self.kpi_clk_s.setText(f"连击: {ratio:.2f} 击/次")

            scans = cur["scans"]
            tot_cost = cur["scan_cost_ms"]
            avg_cost = (tot_cost / float(scans)) if scans > 0 else 0.0
            rate = (1000.0 / avg_cost) if avg_cost > 0 else 0.0
            self.kpi_cst_v.setText(f"{avg_cost:.1f} ms")
            self.kpi_cst_s.setText(f"理论扫描速率: {rate:.1f} 轮/秒")
        except Exception as e:
            logger.error(f"刷新KPI异常: {e}")

    def _update_ui_display(self) -> None:
        try:
            self._update_kpi_display()
            self._update_rank_display()
            is_sess = (self._current_view_mode == "session")
            if self.btn_zoom:
                self.btn_zoom.setVisible(is_sess)
            if hasattr(self, "card_trend") and hasattr(self, "card_scat"):
                self.card_trend.setVisible(is_sess)
                self.card_scat.setVisible(is_sess)
            if hasattr(self, "card_hist_clicks") and hasattr(self, "card_hist_guide"):
                self.card_hist_clicks.setVisible(not is_sess)
                self.card_hist_guide.setVisible(not is_sess)
            if is_sess:
                self.trend_chart.update_data(self._trend_buckets, is_history=False)
                self.scatter_chart.update_data(self._scatter_points, is_history=False)
            else:
                self._update_history_clicks_display()
        except Exception as e:
            logger.error(f"刷新看板视图异常: {e}")

    def _on_open_config_dir(self) -> None:
        try:
            from config_manager import CONFIG_FILE
            if not os.path.exists(CONFIG_FILE) and self._main_window and hasattr(self._main_window, "_save_config"):
                self._main_window._save_config()
            norm_path = os.path.normpath(os.path.abspath(CONFIG_FILE))
            if os.path.exists(norm_path):
                subprocess.Popen(["explorer", f"/select,{norm_path}"])
            else:
                os.startfile(os.path.dirname(norm_path))
        except Exception as e:
            logger.error(f"打开配置文件目录失败: {e}")

    @staticmethod
    def _rank_items(task_stats: dict, key: str, button: QPushButton) -> list[tuple[str, dict]]:
        """按钮按明细总数显示，榜单只对当前指标大于零的任务排名。"""
        items = []
        count = 0
        for name, stat in task_stats.items():
            if has_task_activity(stat):
                count += 1
                if stat.get(key, 0) > 0:
                    items.append((name, stat))
        # 即便未超过折叠阈值，也要让仅有中断点击的任务能从本轮进入明细。
        show_all = count > RANK_COLLAPSE_THRESHOLD or count > len(items)
        button.setVisible(show_all)
        if show_all:
            button.setText(f"查看全部 ({count})")
        return items

    def _update_history_clicks_display(self) -> None:
        try:
            if not hasattr(self, "hist_clicks_container") or self.hist_clicks_container is None:
                return

            task_stats = self._history.get("task_stats", {})
            total_clicks = self._history.get("total_clicks", 0)
            valid_items = self._rank_items(task_stats, "clicks", self.btn_hist_clicks_all)
            sum_clicks = sum(s.get("clicks", 0) for _, s in valid_items)
            denom_clicks = max(total_clicks, sum_clicks)

            if not valid_items or denom_clicks <= 0:
                if getattr(self, "_hdr_hist_clicks", None):
                    self._hdr_hist_clicks.setText("各任务累计点击贡献")
                empty_sig = ("empty",)
                if self._last_hist_clicks_sig == empty_sig and self.hist_clicks_container.count() > 0:
                    return
                self._last_hist_clicks_sig = empty_sig
                while self.hist_clicks_container.count() > 0:
                    it = self.hist_clicks_container.takeAt(0)
                    w = it.widget()
                    if w is not None:
                        w.hide()
                        w.deleteLater()
                empty = QLabel("暂无历史点击数据，运行任务后在此展示累计战绩")
                empty.setWordWrap(True)
                empty.setMinimumWidth(0)
                empty.setStyleSheet(f"color: {CLR_TEXT_SUB}; font-size: 12px; padding: 12px;")
                empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self.hist_clicks_container.addWidget(empty)
                return

            card_w = self.card_hist_clicks.width() if hasattr(self, "card_hist_clicks") else 0
            if card_w < 140 and self.viewport() and self.viewport().width() > 300:
                card_w = (self.viewport().width() - 30) // 2
            row_content_width = card_w - 28 if card_w > 0 else 0
            calc_row_w = 165 if row_content_width < 140 else row_content_width

            sorted_items = sorted(
                valid_items,
                key=lambda x: (x[1].get("clicks", 0), x[1].get("matches", 0)),
                reverse=True,
            )

            total_count = len(sorted_items)
            if getattr(self, "_hdr_hist_clicks", None):
                if not self.btn_hist_clicks_all.isHidden():
                    btn_w = self.btn_hist_clicks_all.sizeHint().width()
                    avail_hdr_w = max(24, calc_row_w - btn_w - 6)
                    hdr_font = QFont("Microsoft YaHei")
                    hdr_font.setPixelSize(13)
                    hdr_font.setWeight(QFont.Weight.Bold)
                    self._hdr_hist_clicks.setText(
                        QFontMetrics(hdr_font).elidedText("各任务累计点击贡献", Qt.TextElideMode.ElideRight, avail_hdr_w)
                    )
                else:
                    self._hdr_hist_clicks.setText("各任务累计点击贡献")

            display_rows: list[tuple[str, int, str, bool]] = []
            if total_count > RANK_COLLAPSE_THRESHOLD:
                top_items = sorted_items[:RANK_DISPLAY_LIMIT]
                rest_items = sorted_items[RANK_DISPLAY_LIMIT:]
                for name, s in top_items:
                    clicks = s.get("clicks", 0)
                    matches = s.get("matches", 0)
                    pct = clicks / float(denom_clicks) * 100.0
                    ratio = (clicks / float(matches)) if matches > 0 else 0.0
                    tip = f"{name}: 累计点击 {clicks:,} 次, 占比 {pct:.1f}%, 连击率 {ratio:.1f}"
                    display_rows.append((name, clicks, tip, False))

                rest_clicks = sum(s.get("clicks", 0) for _, s in rest_items)
                rest_matches = sum(s.get("matches", 0) for _, s in rest_items)
                rest_pct = rest_clicks / float(denom_clicks) * 100.0
                rest_ratio = (rest_clicks / float(rest_matches)) if rest_matches > 0 else 0.0
                tip_lines = [
                    f"其余 {len(rest_items)} 项任务合计: {rest_clicks:,} 次 ({rest_pct:.1f}%), 连击率 {rest_ratio:.1f}"
                ]
                for r_name, r_s in rest_items[:20]:
                    r_clk = r_s.get("clicks", 0)
                    r_p = r_clk / float(denom_clicks) * 100.0
                    r_m = r_s.get("matches", 0)
                    r_rt = (r_clk / float(r_m)) if r_m > 0 else 0.0
                    tip_lines.append(f"· {r_name}: {r_clk:,}次 ({r_p:.1f}%) · 连击率{r_rt:.1f}")
                if len(rest_items) > 20:
                    tip_lines.append(f"... 另有 {len(rest_items) - 20} 项低频任务（点击右上角「查看全部」搜索查看）")
                display_rows.append((
                    f"其他 (共{len(rest_items)}项)", rest_clicks, "\n".join(tip_lines), True
                ))
            else:
                for name, s in sorted_items:
                    clicks = s.get("clicks", 0)
                    matches = s.get("matches", 0)
                    pct = clicks / float(denom_clicks) * 100.0
                    ratio = (clicks / float(matches)) if matches > 0 else 0.0
                    tip = f"{name}: 累计点击 {clicks:,} 次, 占比 {pct:.1f}%, 连击率 {ratio:.1f}"
                    display_rows.append((name, clicks, tip, False))

            sig = (calc_row_w, denom_clicks, total_count, tuple(display_rows))
            if self._last_hist_clicks_sig == sig and self.hist_clicks_container.count() > 0:
                return
            self._last_hist_clicks_sig = sig

            while self.hist_clicks_container.count() > 0:
                it = self.hist_clicks_container.takeAt(0)
                w = it.widget()
                if w is not None:
                    w.hide()
                    w.deleteLater()

            for name, clicks, tip_text, is_other in display_rows:
                pct = (clicks / float(denom_clicks) * 100.0) if denom_clicks > 0 else 0.0
                if clicks < 10000:
                    val_text = f"{clicks} ({pct:.0f}%)"
                elif clicks < 100000:
                    val_text = f"{clicks / 1000.0:.1f}k ({pct:.0f}%)"
                else:
                    val_text = f"{clicks / 1000.0:.0f}k ({pct:.0f}%)"

                item_widget = QWidget()
                item_layout = QVBoxLayout(item_widget)
                item_layout.setContentsMargins(0, 2, 0, 2)
                item_layout.setSpacing(3)

                h_row = QHBoxLayout()
                h_row.setContentsMargins(0, 0, 0, 0)
                h_row.setSpacing(4)

                font_val = QFont("Microsoft YaHei")
                font_val.setPixelSize(10)
                lbl_val = QLabel(val_text)
                lbl_val.setFont(font_val)
                lbl_val.setStyleSheet(f"QLabel {{ font-size: 10px; color: {CLR_TEXT_SUB}; }}")
                lbl_val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

                val_w = QFontMetrics(font_val).horizontalAdvance(val_text)
                avail_w = max(24, calc_row_w - val_w - 12)

                font_name = QFont("Microsoft YaHei")
                font_name.setPixelSize(11)
                font_name.setWeight(QFont.Weight.Normal if is_other else QFont.Weight.Bold)
                elided_name = QFontMetrics(font_name).elidedText(name, Qt.TextElideMode.ElideRight, avail_w)
                lbl_name = QLabel()
                lbl_name.setTextFormat(Qt.TextFormat.PlainText)
                lbl_name.setText(elided_name)
                lbl_name.setFont(font_name)
                lbl_name.setMaximumWidth(avail_w)
                name_clr = CLR_TEXT_SUB if is_other else CLR_TEXT_MAIN
                name_wt = "normal" if is_other else "bold"
                lbl_name.setStyleSheet(f"QLabel {{ font-size: 11px; font-weight: {name_wt}; color: {name_clr}; }}")

                h_row.addWidget(lbl_name)
                h_row.addStretch(1)
                h_row.addWidget(lbl_val)

                bar = QProgressBar()
                bar.setFixedHeight(6)
                bar.setTextVisible(False)
                bar.setRange(0, 1000)
                bar.setValue(int(pct * 10))
                chunk_clr = "#90CAF9" if is_other else CLR_SIDEBAR_ACT
                bar.setStyleSheet(f"""
                    QProgressBar {{
                        background: #EAF4FD;
                        border: none;
                        border-radius: 3px;
                    }}
                    QProgressBar::chunk {{
                        background: {chunk_clr};
                        border-radius: 3px;
                    }}
                """)

                item_layout.addLayout(h_row)
                item_layout.addWidget(bar)

                for w in (item_widget, lbl_name, lbl_val, bar):
                    w.setToolTip(tip_text)

                self.hist_clicks_container.addWidget(item_widget)

        except Exception as e:
            logger.error(f"刷新历史点击榜异常: {e}")

    def _update_rank_display(self) -> None:
        try:
            is_sess = (self._current_view_mode == "session")
            target_stats = self._session["task_stats"] if is_sess else self._history["task_stats"]

            valid_items = self._rank_items(target_stats, "matches", self.btn_rank_all)
            total_matches = self._session.get("matches", 0) if is_sess else self._history.get("total_matches", 0)
            sum_m = sum(s.get("matches", 0) for _, s in valid_items)
            tot_m = max(total_matches, sum_m)

            if not valid_items or tot_m <= 0:
                empty_sig = ("empty", is_sess)
                if not (self._last_rank_sig == empty_sig and self.rank_container.count() > 0):
                    self._last_rank_sig = empty_sig
                    while self.rank_container.count() > 0:
                        it = self.rank_container.takeAt(0)
                        w = it.widget()
                        if w is not None:
                            w.hide()
                            w.deleteLater()
                    empty = QLabel("暂无任务触发记录")
                    empty.setStyleSheet(f"color: {CLR_TEXT_SUB}; font-size: 12px; padding: 12px;")
                    empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    self.rank_container.addWidget(empty)
                if self._stats_dialog and self._stats_dialog.isVisible():
                    self._stats_dialog.refresh_data()
                return

            sorted_items = sorted(
                valid_items,
                key=lambda x: (x[1].get("matches", 0), x[1].get("total_score", 0.0)),
                reverse=True,
            )

            total_count = len(sorted_items)

            display_rows: list[tuple[str, int, float, str, bool]] = []
            if total_count > RANK_COLLAPSE_THRESHOLD:
                top_items = sorted_items[:RANK_DISPLAY_LIMIT]
                rest_items = sorted_items[RANK_DISPLAY_LIMIT:]
                for name, s in top_items:
                    cnt = s.get("matches", 0)
                    avg_sc = (s.get("total_score", 0.0) / float(cnt)) if cnt > 0 else 0.0
                    pct = cnt / float(tot_m) * 100.0
                    tip = f"{name}: 触发 {cnt:,} 次 ({pct:.1f}%) · 平均精度 {avg_sc:.1f}%"
                    display_rows.append((name, cnt, avg_sc, tip, False))

                rest_cnt = sum(s.get("matches", 0) for _, s in rest_items)
                rest_sc_sum = sum(s.get("total_score", 0.0) for _, s in rest_items)
                rest_avg_sc = (rest_sc_sum / float(rest_cnt)) if rest_cnt > 0 else 0.0
                rest_pct = rest_cnt / float(tot_m) * 100.0
                tip_lines = [
                    f"其余 {len(rest_items)} 项低频任务合计: {rest_cnt:,}次 ({rest_pct:.1f}%) · 均分{rest_avg_sc:.0f}%"
                ]
                for r_name, r_s in rest_items[:20]:
                    r_c = r_s.get("matches", 0)
                    r_p = r_c / float(tot_m) * 100.0
                    r_sc = (r_s.get("total_score", 0.0) / float(r_c)) if r_c > 0 else 0.0
                    tip_lines.append(f"· {r_name}: {r_c:,}次 ({r_p:.1f}%) · 均分{r_sc:.0f}%")
                if len(rest_items) > 20:
                    tip_lines.append(f"... 另有 {len(rest_items) - 20} 项任务（点击右上角「查看全部」搜索查看）")
                display_rows.append((
                    f"其他 (共{len(rest_items)}项)", rest_cnt, rest_avg_sc, "\n".join(tip_lines), True
                ))
            else:
                for name, s in sorted_items:
                    cnt = s.get("matches", 0)
                    avg_sc = (s.get("total_score", 0.0) / float(cnt)) if cnt > 0 else 0.0
                    pct = cnt / float(tot_m) * 100.0
                    tip = f"{name}: 触发 {cnt:,} 次 ({pct:.1f}%) · 平均精度 {avg_sc:.1f}%"
                    display_rows.append((name, cnt, avg_sc, tip, False))

            sig = (is_sess, tot_m, total_count, tuple(display_rows))
            if self._last_rank_sig == sig and self.rank_container.count() > 0:
                if self._stats_dialog and self._stats_dialog.isVisible():
                    self._stats_dialog.refresh_data()
                return
            self._last_rank_sig = sig

            while self.rank_container.count() > 0:
                it = self.rank_container.takeAt(0)
                w = it.widget()
                if w is not None:
                    w.hide()
                    w.deleteLater()

            for name, cnt, avg_sc, tip_text, is_other in display_rows:
                pct = (cnt / float(tot_m) * 100.0) if tot_m > 0 else 0.0
                row_widget = QWidget()
                row = QHBoxLayout(row_widget)
                row.setContentsMargins(0, 2, 0, 2)
                row.setSpacing(8)

                font_n = QFont("Microsoft YaHei")
                font_n.setPixelSize(11)
                font_n.setWeight(QFont.Weight.Normal if is_other else QFont.Weight.Bold)
                lbl_n = QLabel()
                lbl_n.setTextFormat(Qt.TextFormat.PlainText)
                lbl_n.setFont(font_n)
                lbl_n.setText(QFontMetrics(font_n).elidedText(name, Qt.TextElideMode.ElideRight, 92))
                lbl_n.setFixedWidth(95)
                name_clr = CLR_TEXT_SUB if is_other else CLR_TEXT_MAIN
                name_wt = "normal" if is_other else "bold"
                lbl_n.setStyleSheet(f"QLabel {{ font-size: 11px; font-weight: {name_wt}; color: {name_clr}; }}")

                bar = QProgressBar()
                bar.setFixedHeight(8)
                bar.setTextVisible(False)
                bar.setRange(0, 1000)
                bar.setValue(int(pct * 10))
                bar.setMinimumWidth(40)
                chunk_clr = "#90CAF9" if is_other else CLR_SIDEBAR_ACT
                bar.setStyleSheet(f"""
                    QProgressBar {{
                        background: #EAF4FD;
                        border: none;
                        border-radius: 4px;
                    }}
                    QProgressBar::chunk {{
                        background: {chunk_clr};
                        border-radius: 4px;
                    }}
                """)

                stat_text = f"{cnt}次 ({pct:.0f}%) · 均分{avg_sc:.0f}%"
                font_s = QFont("Microsoft YaHei")
                font_s.setPixelSize(10)
                lbl_s = QLabel(stat_text)
                lbl_s.setFont(font_s)
                lbl_s.setMinimumWidth(QFontMetrics(font_s).horizontalAdvance(stat_text) + 2)
                lbl_s.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                lbl_s.setStyleSheet(f"QLabel {{ font-size: 10px; color: {CLR_TEXT_SUB}; }}")

                for w in (row_widget, lbl_n, bar, lbl_s):
                    w.setToolTip(tip_text)

                row.addWidget(lbl_n)
                row.addWidget(bar, 1)
                row.addWidget(lbl_s)
                self.rank_container.addWidget(row_widget)

            if self._stats_dialog and self._stats_dialog.isVisible():
                self._stats_dialog.refresh_data()
        except Exception as e:
            logger.error(f"刷新排行异常: {e}")

    def _on_mode_switched(self, mode: str) -> None:
        try:
            QToolTip.hideText()
            self._current_view_mode = mode
            self.btn_mode_session.setChecked(mode == "session")
            self.btn_mode_history.setChecked(mode == "history")
            self._rank_debounce_timer.stop()
            self._update_ui_display()
            self._refresh_logs_display()
            if mode == "history" and hasattr(self, "_hist_mode_sync_timer"):
                self._hist_mode_sync_timer.start(0)
            if self._scatter_dialog and self._scatter_dialog.isVisible():
                QToolTip.hideText()
                self._scatter_dialog.update()
        except Exception as e:
            logger.error(f"模式切换异常: {e}")

    def _can_clear_stats(self) -> bool:
        return not self._running and not getattr(self._main_window, "_engine_dying", False)

    def _on_clear_clicked(self) -> None:
        if not self._can_clear_stats():
            return
        from pages.scheme_io import styled_msgbox, exec_msgbox_centered

        owner = self._main_window or self
        generation = getattr(owner, "_run_generation", None)
        box = styled_msgbox(owner)
        box.setWindowTitle("确认清空")
        warning = "受保护的原始统计也会被删除。" if self._stats_load_failed else ""
        box.setText(f"确定要清空全部统计数据吗？{warning}此操作不可撤销。")
        btn_yes = box.addButton("确定清空", QMessageBox.ButtonRole.YesRole)
        btn_no = box.addButton("取消", QMessageBox.ButtonRole.NoRole)
        box.setDefaultButton(btn_no)
        box.setEscapeButton(btn_no)
        exec_msgbox_centered(owner, box)
        if box.clickedButton() != btn_yes:
            return
        if not self._can_clear_stats() or generation != getattr(owner, "_run_generation", None):
            logger.warning("确认期间引擎状态已变化，已取消清空统计。")
            return
        if not self._reset_all_stats():
            msg = styled_msgbox(owner)
            msg.setWindowTitle("清空统计失败")
            msg.setText("无法保存配置，已恢复清空前的统计数据。请检查配置文件状态和目录写入权限。")
            msg.addButton("确定", QMessageBox.ButtonRole.AcceptRole)
            exec_msgbox_centered(owner, msg)

    def _reset_all_stats(self) -> bool:
        """只暂换导出所需的历史模型，保存成功后再清空本轮数据和界面。"""
        if not self._can_clear_stats():
            return False
        # 历史模型会整体换成新对象，无需复制全量任务。保存时的改名校验可能修改本轮数据。
        previous = (
            self._history,
            self._history_logs,
            self._stats_load_failed,
            copy.deepcopy(self._session),
            collections.deque(self._session_logs, maxlen=50),
            collections.deque(self._scatter_points, maxlen=self._scatter_points.maxlen),
            dict(self._trend_buckets),
            self._last_rank_sig,
            self._last_hist_clicks_sig,
        )
        # 主窗口先同步设置再落盘，失败时也要还原被替换的原始统计（含损坏数据）。
        settings = getattr(self._main_window, "_global_settings", None)
        missing = object()
        original = settings.get("stats_history", missing) if isinstance(settings, dict) else missing
        self._history = self._create_empty_history()
        self._history_logs = collections.deque(maxlen=50)
        self._stats_load_failed = False
        save = getattr(self._main_window, "_save_config", None)
        try:
            saved = save is None or save(notify_on_error=False) is not False
        except Exception:
            logger.exception("清空统计时配置保存异常")
            saved = False
        if not saved:
            (
                self._history,
                self._history_logs,
                self._stats_load_failed,
                self._session,
                self._session_logs,
                self._scatter_points,
                self._trend_buckets,
                self._last_rank_sig,
                self._last_hist_clicks_sig,
            ) = previous
            if isinstance(settings, dict):
                if original is missing:
                    settings.pop("stats_history", None)
                else:
                    settings["stats_history"] = original
            self._update_ui_display()
            self._refresh_logs_display()
            if self._scatter_dialog and self._scatter_dialog.isVisible():
                self._scatter_dialog.update()
            return False

        self._session = self._create_empty_stats()
        self._session_logs.clear()
        self._scatter_points.clear()
        self._trend_buckets.clear()
        self.trend_chart.set_window_frozen(False)
        self._last_rank_sig = None
        self._last_hist_clicks_sig = None
        self._update_ui_display()
        self._refresh_logs_display()
        if self._scatter_dialog and self._scatter_dialog.isVisible():
            QToolTip.hideText()
            self._scatter_dialog.update()
        if self._main_window and hasattr(self._main_window, "_update_remote_status_cache"):
            self._main_window._update_remote_status_cache()
        return True

    def _restore_copy_logs_btn(self) -> None:
        btn = getattr(self, "_copy_logs_btn", None)
        if btn is not None:
            try:
                btn.setText("复制记录")
            except RuntimeError:
                pass

    def _on_copy_logs_clicked(self, btn: QPushButton) -> None:
        try:
            texts = [
                self.list_logs.item(i).text()
                for i in range(self.list_logs.count())
                if self.list_logs.item(i).data(Qt.ItemDataRole.UserRole) != "placeholder"
            ]
            self._copy_logs_btn = btn
            if not texts:
                btn.setText("暂无记录")
                self._copy_logs_timer.start(1500)
                return
            QApplication.clipboard().setText("\n".join(texts))
            btn.setText("已复制！")
            self._copy_logs_timer.start(1500)
        except Exception as e:
            logger.error(f"复制日志异常: {e}")

    def on_task_renamed(self, old_name: str, new_name: str) -> None:
        self.on_tasks_renamed({old_name: new_name})

    def on_tasks_renamed(self, renames: dict[str, str]) -> None:
        """按原名一次迁移，允许交换名称或将多个旧名合并到同一目标。"""
        renames = {old: new for old, new in renames.items() if old and new and old != new}
        if not renames:
            return
        for stats in (self._session["task_stats"], self._history["task_stats"]):
            moved = {old: stats.pop(old) for old in renames if old in stats}
            for old, stat in moved.items():
                if isinstance(stat, dict):
                    self._add_task_stats(stats, renames[old], stat)

        self._scatter_points = collections.deque(
            (ScatterPoint(pt.nx, pt.ny, pt.tx, pt.ty, renames.get(pt.task_name, pt.task_name), pt.timestamp_str)
             for pt in self._scatter_points),
            maxlen=self._scatter_points.maxlen,
        )
        self._rank_debounce_timer.stop()
        self._update_ui_display()
        if self._scatter_dialog and self._scatter_dialog.isVisible():
            self._scatter_dialog.update()
