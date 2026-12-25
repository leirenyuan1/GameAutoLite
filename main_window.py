"""
主窗口 (main_window.py)
"""

from collections import Counter
from contextlib import nullcontext
import logging
import math
import os
import re
import sys
import time
import threading

from PyQt6.QtCore import (
    Qt, pyqtSlot, QCoreApplication, QEvent, QObject,
    QPropertyAnimation, QEasingCurve, QRect, QPoint, QTimer,
)
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QHBoxLayout,
    QMessageBox, QStackedWidget,
    QGraphicsOpacityEffect, QSizeGrip, QToolTip,
)

from styles.colors import (
    CLR_BTN_DANGER, CLR_BTN_SUCCESS, CLR_CONTENT_BG,
    CLR_STATUS_ERR, CLR_STATUS_WARN, CLR_TEXT_SUB,
)
from styles.qss import get_global_qss
from styles.icons import set_label_icon, ICON_STATUS
from engine import EngineThread
import image_engine
from config_manager import save_config, load_config_status, valid_stop_conditions
from hotkey_manager import HotkeyManager
from widgets.sidebar import SideBar, STATUS_ICON_SPECS
from widgets.floating_widget import FloatingWidget
from widgets.task_card import CollapsibleTaskCard
from pages.task_list_page import TaskListPage
from pages.stop_conditions_page import StopConditionsPage
from pages.settings_page import SettingsPage
from pages.utils import assign_task_names, deduplicate_task_name, get_primary_screen_physical_size
from pages import scheme_io

logger = logging.getLogger(__name__)


class _EngineResultReceiver(QObject):
    """单独接收统计，停机前可只处理这两类排队信号，避免重入启停或关窗。"""

    @pyqtSlot(dict)
    def on_stats(self, data: dict) -> None:
        self.parent()._on_engine_stats_routed(data)

    @pyqtSlot(dict)
    def on_task(self, data: dict) -> None:
        self.parent()._on_engine_task_routed(data)


class MainWindow(QMainWindow):

    def __init__(self):
        super().__init__()
        self._is_main_window = True  # 供 CollapsibleTaskCard._find_main_window 标记识别
        self.setWindowTitle("GameAutoLite")
        self.setMinimumSize(550, 500)

        self._task_cards: list[CollapsibleTaskCard] = []
        self._engine: EngineThread | None = None
        self._engine_results = _EngineResultReceiver(self)
        self._hotkey_mgr = HotkeyManager(parent=self)
        self._auto_minimized = False
        self._starting = False
        self._editing_scheme = False
        self._close_pending = False
        self._stop_by_condition = False  # 条件停止标志
        self._manual_stop = False  # 手动停止标志
        self._engine_dying = False  # 旧引擎线程退出中标志（wait 超时兜底防御）
        self._run_generation: int = 0  # 运行代次标识（过滤旧线程滞后信号 Q04）
        self._last_condition_stop_mono: float = 0.0  # 条件停机时间（防瞬间按热键误重启）
        self._moveAnimating = False
        self._suppress_floating = False  # 抑制悬浮窗（截图/选取区域时）
        self._is_selecting = False  # 选区互斥状态锁（防并发框选与热键竞态）
        self._floating_widget: FloatingWidget | None = None  # 悬浮窗实例（延迟初始化）
        self._global_settings: dict = {"scan_interval": 200, "auto_minimize": False, "move_speed": 1.0, "click_speed": 1.0, "show_floating_widget": False, "always_show_floating": False}

        # 远程监控相关属性
        self._remote_server = None
        self._remote_thread = None
        self._remote_status_lock = threading.Lock()
        self._stop_reason: str = ""
        self._remote_status_cache = {
            "icon1": {"key": "zap", "color": CLR_TEXT_SUB}, "line1": "就绪",
            "icon2": {"key": "mouse", "color": CLR_TEXT_SUB}, "line2": "—",
            "icon3": {"key": "timer", "color": CLR_TEXT_SUB}, "line3": "—",
            "is_running": False,
            "is_stopping": False,
            "stop_reason": "",
            "run_duration": "00:00:00",
            "total_matches": 0,
        }

        # 状态图标数据源（远程缓存协议使用; 初始与 sidebar 三行一致）
        self._status_icons: dict[str, dict] = {}
        for i, key in enumerate(STATUS_ICON_SPECS, 1):
            self._status_icons[f"icon{i}"] = {"key": key, "color": CLR_TEXT_SUB}

        # 预览定时器（复用同一个实例，避免内存泄漏）
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.timeout.connect(self._preview_hide)
        self._startup_config_warning: str | None = None
        self._startup_warning_shown = False
        self._config_save_blocked = False

        self._setup_ui()
        self._load_config()

    # ---- UI 构建 ----

    def _setup_ui(self) -> None:
        # ---- 全局 QSS ----
        self.setStyleSheet(get_global_qss())

        # ---- 根布局: 左右双栏 ----
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QHBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # 左侧边栏
        self.sidebar = SideBar()
        self.sidebar.navigate.connect(self._on_sidebar_navigate)
        self.sidebar.btn_toggle.clicked.connect(self._on_toggle_clicked)
        root_layout.addWidget(self.sidebar)

        # 右侧内容区: QStackedWidget
        self._stack = QStackedWidget()
        self._stack.setObjectName("main_stack")
        self._stack.setStyleSheet(f"#main_stack {{ background: {CLR_CONTENT_BG}; }}")
        root_layout.addWidget(self._stack, 1)

        # 窗口右下角缩放手柄（直接子控件，手动定位）
        self._resize_grip = QSizeGrip(self)
        self._resize_grip.setFixedSize(16, 16)

        # ========== 页面 0: 任务列表 ==========
        self._task_list_page = TaskListPage(self)

        # ========== 页面 1: 停止条件 ==========
        self._stop_conditions_page = StopConditionsPage(self)

        # ========== 页面 2: 全局设置 ==========
        self._settings_page = SettingsPage(self)

        # ========== 页面 3: 远程监控 ==========
        from pages.remote_monitor_page import RemoteMonitorPage
        self._remote_monitor_page = RemoteMonitorPage(self)

        # ========== 页面 4: 数据看板 ==========
        from pages.dashboard_page import DashboardPage
        self._dashboard_page = DashboardPage(self)

        self._stack.addWidget(self._task_list_page)          # index 0
        self._stack.addWidget(self._stop_conditions_page)    # index 1
        self._stack.addWidget(self._settings_page)           # index 2
        self._stack.addWidget(self._remote_monitor_page)     # index 3
        self._stack.addWidget(self._dashboard_page)          # index 4

        # ======== 快捷引用（过渡期） ========
        # 任务列表页
        self._scroll = self._task_list_page._scroll
        self._card_container = self._task_list_page._card_container
        self._card_layout = self._task_list_page._card_layout
        self.btn_add = self._task_list_page.btn_add
        self.btn_import = self._task_list_page.btn_import
        self.btn_export = self._task_list_page.btn_export

        # 停止条件页
        self.chk_stop_enabled = self._stop_conditions_page.chk_stop_enabled
        self.chk_stop_cond1 = self._stop_conditions_page.chk_stop_cond1
        self.combo_stop_task = self._stop_conditions_page.combo_stop_task
        self.edit_stop_exec_count = self._stop_conditions_page.edit_stop_exec_count
        self.chk_stop_cond2 = self._stop_conditions_page.chk_stop_cond2
        self.edit_stop_run_minutes = self._stop_conditions_page.edit_stop_run_minutes
        self.chk_stop_cond3 = self._stop_conditions_page.chk_stop_cond3
        self.btn_stop_img_upload = self._stop_conditions_page.btn_stop_img_upload
        self.btn_stop_img_capture = self._stop_conditions_page.btn_stop_img_capture
        self.stop_img_preview = self._stop_conditions_page.stop_img_preview
        self.slider_stop_threshold = self._stop_conditions_page.slider_stop_threshold
        self.label_stop_threshold = self._stop_conditions_page.label_stop_threshold
        self.chk_stop_cond4 = self._stop_conditions_page.chk_stop_cond4
        self.edit_stop_idle_minutes = self._stop_conditions_page.edit_stop_idle_minutes

        # 全局设置页
        self._settings_page.hotkeys_changed.connect(self._on_hotkeys_changed)
        self.chk_top = self._settings_page.chk_top
        self.chk_auto_minimize = self._settings_page.chk_auto_minimize
        self.edit_scan_interval = self._settings_page.edit_scan_interval
        self.combo_move_speed = self._settings_page.combo_move_speed
        self.combo_click_speed = self._settings_page.combo_click_speed
        self.chk_floating = self._settings_page.chk_floating
        self.chk_always_floating = self._settings_page.chk_always_floating
        self.slider_opacity = self._settings_page.slider_opacity
        self.label_opacity = self._settings_page.label_opacity
        self.chk_floating_disabled = self._settings_page.chk_floating_disabled

        # 快捷引用建立后，统一设置停止条件控件的初始禁用状态
        self._set_stop_controls_enabled(False)

    def _set_stop_controls_enabled(self, master_on: bool) -> None:
        self._stop_conditions_page.set_stop_controls_enabled(master_on)

    @staticmethod
    def _set_dwm_transitions_disabled(widget: QWidget, disabled: bool) -> None:
        """通过 Windows DWM API 启用/禁用窗口过渡动画，彻底消除 hide/minimize 时的渐隐残影."""
        if sys.platform != "win32" or QApplication.platformName() == "offscreen":
            return
        try:
            import ctypes
            from ctypes import wintypes
            hwnd = int(widget.winId())
            DWMWA_TRANSITIONS_FORCEDISABLED = 3
            val = ctypes.c_int(1 if disabled else 0)
            dwm_set_attr = ctypes.windll.dwmapi.DwmSetWindowAttribute
            dwm_set_attr.argtypes = [
                wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
            ]
            dwm_set_attr.restype = ctypes.c_long
            dwm_set_attr(
                wintypes.HWND(hwnd),
                DWMWA_TRANSITIONS_FORCEDISABLED,
                ctypes.byref(val),
                ctypes.sizeof(val),
            )
        except Exception:
            pass

    @staticmethod
    def _flush_dwm() -> None:
        """等待 Windows DWM 完成当前桌面合成帧刷新（约 7~16ms），确保窗口像素已从屏幕彻底抹除."""
        if sys.platform != "win32" or QApplication.platformName() == "offscreen":
            return
        try:
            import ctypes
            ctypes.windll.dwmapi.DwmFlush()
        except Exception:
            pass

    def prepare_selection_mode(self) -> dict | None:
        """选区开始前瞬时隐藏主窗口、悬浮窗与散点大图（禁用 DWM 渐隐动画 + Alpha 归零 + DwmFlush 帧同步）."""
        if getattr(self, "_is_selecting", False):
            logger.warning("已在选区模式中，忽略重复选区请求")
            return None
        self._is_selecting = True
        self._suppress_floating = True
        state: dict | None = None
        try:
            self._hotkey_mgr.unregister_all()
            self._preview_timer.stop()
            for c in self._task_cards:
                if hasattr(c, "close_highlight_overlay"):
                    c.close_highlight_overlay()
            scatter_dlg = getattr(getattr(self, "_dashboard_page", None), "_scatter_dialog", None)
            stats_dlg = getattr(getattr(self, "_dashboard_page", None), "_stats_dialog", None)
            scatter_was_vis = bool(scatter_dlg and scatter_dlg.isVisible())
            stats_was_vis = bool(stats_dlg and stats_dlg.isVisible())
            state = {
                "geom": self.geometry(),
                "was_maximized": self.isMaximized(),
                "floating_was_visible": bool(self._floating_widget and self._floating_widget.isVisible()),
                "scatter_was_visible": scatter_was_vis,
                "stats_was_visible": stats_was_vis,
            }

            any_hidden = False

            # 1. 瞬时隐藏散点大图与完整任务统计弹窗（若已打开）
            for dlg, was_vis in ((scatter_dlg, scatter_was_vis), (stats_dlg, stats_was_vis)):
                if was_vis and dlg:
                    self._set_dwm_transitions_disabled(dlg, True)
                    dlg.setWindowOpacity(0.0)
                    dlg.hide()
                    any_hidden = True

            # 2. 瞬时隐藏悬浮窗（先停止淡入/淡出动画与隐藏气泡提示，再禁用过渡动画 + 透明度归零 + hide）
            if self._floating_widget and hasattr(self._floating_widget, "_stop_running_anim"):
                self._floating_widget._stop_running_anim()
            QToolTip.hideText()
            if state["floating_was_visible"] and self._floating_widget:
                self._set_dwm_transitions_disabled(self._floating_widget, True)
                self._floating_widget.setWindowOpacity(0.0)
                self._floating_widget.hide()
                any_hidden = True

            # 3. 瞬时隐藏主窗口（禁用过渡动画 + 透明度归零 + hide）
            if self.isVisible():
                self._set_dwm_transitions_disabled(self, True)
                self.setWindowOpacity(0.0)
                self.hide()
                any_hidden = True

            # 4. 只要任意窗口被隐藏，均执行事件刷新与 DWM 帧同步
            if any_hidden:
                QApplication.processEvents()
                # 等待 DWM 提交完当前无窗口合成帧（替代盲等 sleep，极速且 100% 无残影）
                self._flush_dwm()
                time.sleep(0.02)
            return state
        except Exception as e:
            logger.error(f"进入选区模式异常，正在回滚状态: {e}")
            try:
                self.restore_after_selection(state)
            except Exception as rollback_err:
                logger.error(f"回滚选区状态失败: {rollback_err}")
                self._suppress_floating = False
                self._is_selecting = False
                try:
                    self._restore_hotkeys()
                except Exception:
                    pass
            return None

    def restore_after_selection(self, state: dict | None) -> None:
        """选区完成后精准恢复主窗口（含最大化支持）、DWM 动画属性、散点大图与悬浮窗."""
        self._suppress_floating = False
        self._is_selecting = False
        self._restore_hotkeys()
        if not state:
            return
        self.setWindowOpacity(1.0)
        if state.get("was_maximized"):
            self.showMaximized()
        else:
            self.showNormal()  # 必须先 showNormal() 再 setGeometry()，确保 Windows DWM 布局生效
            if state.get("geom"):
                self.setGeometry(state["geom"])
        self._set_dwm_transitions_disabled(self, False)
        self.raise_()
        self.activateWindow()

        # 无条件恢复悬浮窗 DWM 过渡动画属性，并在常驻模式下恢复显示
        if self._floating_widget:
            self._set_dwm_transitions_disabled(self._floating_widget, False)
            if state.get("floating_was_visible") and self.chk_always_floating.isChecked():
                self._floating_widget.setWindowOpacity(self.slider_opacity.value() / 100.0)
                self._sync_and_show_floating()

        # 恢复散点大图与完整任务统计弹窗
        dashboard = getattr(self, "_dashboard_page", None)
        for attr, key in (("_scatter_dialog", "scatter_was_visible"), ("_stats_dialog", "stats_was_visible")):
            dlg = getattr(dashboard, attr, None)
            if dlg:
                self._set_dwm_transitions_disabled(dlg, False)
                dlg.setWindowOpacity(1.0)
                if state.get(key):
                    dlg.show()
                    dlg.raise_()

    def _refresh_stop_task_combo(self, target: str | None = None) -> None:
        # 未通过校验的编辑不能改变停止条件指向的任务。
        names = [c._last_valid_name or c.name_edit.text().strip() for c in self._task_cards]
        self._stop_conditions_page.refresh_task_combo(names, target)

    def _validate_task_names(self) -> bool:
        """一次校验整组任务，重名时只标红，全部通过后再迁移统计和停止条件。"""
        names = [c.name_edit.text().strip() for c in self._task_cards]
        counts = Counter(names)
        next_index = len(names) + 1
        valid = True
        for i, card in enumerate(self._task_cards):
            if not names[i]:
                while f"任务{next_index}" in counts:
                    next_index += 1
                names[i] = f"任务{next_index}"
                counts[names[i]] = 1
                card.name_edit.setText(names[i])
            duplicate = counts[names[i]] > 1
            if duplicate != card._name_has_error:
                card._name_has_error = duplicate
                if duplicate:
                    card._set_name_error_style()
                else:
                    card._set_name_normal_style()
            if duplicate:
                valid = False
        if not valid:
            return False

        renames = {}
        for card, name in zip(self._task_cards, names):
            if card._last_valid_name and card._last_valid_name != name:
                renames[card._last_valid_name] = name
            card._last_valid_name = name
        if renames:
            target = self.combo_stop_task.currentText()
            self._dashboard_page.on_tasks_renamed(renames)
            self._refresh_stop_task_combo(renames.get(target, target))
        return True

    def _collect_stop_conditions(self) -> dict:
        return self._stop_conditions_page.collect_stop_conditions()

    def _restore_window_if_auto_minimized(self) -> None:
        """如果启用了自动最小化，引擎停止后恢复窗口."""
        if self._auto_minimized:
            self._auto_minimized = False
            if self.isMinimized():
                self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)

    def _disconnect_engine_signals(self, engine: EngineThread | None) -> None:
        """安全断开引擎线程全部信号（含新旧兼容信号）."""
        if not engine:
            return
        for sig_name in (
            "status_update",
            "finished",
            "stop_condition_met",
            "state_changed",
            "stop_condition_triggered",
            "stats_updated",
            "task_triggered",
        ):
            sig = getattr(engine, sig_name, None)
            if sig:
                try:
                    sig.disconnect()
                except Exception:
                    pass

    def _finalize_stopped_engine(self, engine: EngineThread | None) -> bool:
        """一次性收割已停止线程的扫描余量和最后一组点击，返回是否有补记。"""
        if engine is None or not hasattr(self, "_dashboard_page"):
            return False
        # 线程已退出，先取走并清空余量，避免看板回调重入时重复记账。
        delta = getattr(engine, "final_stats_delta", None)
        trigger = getattr(engine, "final_task_trigger", None)
        partial = getattr(engine, "final_partial_clicks", None)
        if delta:
            engine.final_stats_delta = {}
        if trigger:
            engine.final_task_trigger = None
        if partial:
            engine.final_partial_clicks = None

        if delta:
            self._dashboard_page.on_stats_updated(delta)
        if trigger:
            self._dashboard_page.on_task_triggered(trigger)
        elif partial:
            self._dashboard_page.on_partial_clicks_recorded(partial)
        return bool(delta or trigger or partial)

    @pyqtSlot(dict)
    def _on_stop_condition_triggered(self, payload: dict) -> None:
        """结构化停止条件触发槽函数，带运行代次隔离."""
        if not isinstance(payload, dict):
            return
        run_id = payload.get("run_id", 0)
        if run_id and run_id != self._run_generation:
            return
        self._stop_condition_common(str(payload.get("reason", "")), struct_payload=payload)

    def _stop_condition_common(self, reason: str, struct_payload: dict | None = None) -> None:
        """停止条件触发 (BUG-06: 消除桌面中央阻塞弹窗，状态持久化至侧边栏与手机端)."""
        if self._manual_stop:
            return
        self._stop_by_condition = True
        self._last_condition_stop_mono = time.monotonic()

        self._request_engine_stop()
        self._apply_condition_stop_ui(reason, struct_payload=struct_payload)

    def _set_sidebar_icon(self, idx: int, key: str, color: str | None = None) -> None:
        """
        唯一的状态图标写入口: 更新 sidebar 状态图标位图 + _status_icons 数据源.
        color 为 None 时沿用当前颜色（对应原代码中"未设色"的调用点, 保持原行为）.
        """
        lbl = {1: self.sidebar.status_icon1,
               2: self.sidebar.status_icon2,
               3: self.sidebar.status_icon3}[idx]
        if color is None:
            color = self._status_icons[f"icon{idx}"]["color"]
        set_label_icon(lbl, key, color, ICON_STATUS)
        self._status_icons[f"icon{idx}"] = {"key": key, "color": color}

    @staticmethod
    def _parse_stop_reason_lines(reason: str) -> tuple[str, str, str, str, str, str]:
        return StopConditionsPage.parse_stop_reason_lines(reason)

    def _format_stop_condition_lines(
        self,
        reason: str,
        struct_payload: dict | None = None,
    ) -> tuple[str, str, str, str, str, str]:
        """优先从结构化停止事件生成三行呈现，兜底回退正则解析 (Q38)."""
        if isinstance(struct_payload, dict) and struct_payload.get("kind"):
            kind = struct_payload.get("kind")
            if kind == "task_exec_count":
                task_name = str(struct_payload.get("task_name", ""))
                count = struct_payload.get("count", 0)
                display_name = task_name if len(task_name) <= 5 else task_name[:4] + "…"
                return (
                    f"任务：「{display_name}」",
                    "info",
                    CLR_STATUS_WARN,
                    f"累计已执行 {count} 次",
                    "check",
                    CLR_BTN_SUCCESS,
                )
            if kind == "run_time_limit":
                minutes = struct_payload.get("minutes", 0)
                return (
                    "挂机时长达标",
                    "info",
                    CLR_STATUS_WARN,
                    f"已达到 {minutes} 分钟",
                    "timer",
                    CLR_STATUS_WARN,
                )
            if kind == "image_match_stop":
                return (
                    "目标图片命中",
                    "info",
                    CLR_STATUS_WARN,
                    "检测到停止图",
                    "check",
                    CLR_BTN_SUCCESS,
                )
            if kind == "no_match_timeout":
                minutes = struct_payload.get("minutes", 0)
                return (
                    "画面无任何匹配",
                    "info",
                    CLR_STATUS_WARN,
                    f"已空转 {minutes} 分钟",
                    "hourglass",
                    CLR_STATUS_WARN,
                )
        return self._parse_stop_reason_lines(reason)

    def _apply_condition_stop_ui(
        self,
        reason: str = "",
        struct_payload: dict | None = None,
    ) -> None:
        """更新状态栏为条件停止 + 同步悬浮窗 + 恢复窗口 (BUG-06, 方案A结构化呈现)."""
        self.sidebar.set_engine_running(False)  # 必须置为 False，确保手机端 is_running 匹配
        self.sidebar.status_line1.setText("已自动停止")
        self._set_sidebar_icon(1, "octagon", CLR_STATUS_WARN)

        line2_text, icon2_key, icon2_color, line3_text, icon3_key, icon3_color = (
            self._format_stop_condition_lines(reason, struct_payload=struct_payload)
        )

        self.sidebar.status_line2.setText(line2_text)
        self._set_sidebar_icon(2, icon2_key, icon2_color)

        self.sidebar.status_line3.setText(line3_text)
        self._set_sidebar_icon(3, icon3_key, icon3_color)

        # 扩大主窗口左下角 ToolTip 响应热区：覆盖所有 3 行文字与图标
        for w in (
            self.sidebar.status_line1, self.sidebar.status_icon1,
            self.sidebar.status_line2, self.sidebar.status_icon2,
            self.sidebar.status_line3, self.sidebar.status_icon3,
        ):
            w.setToolTip(reason)

        self._restore_window_if_auto_minimized()
        self._stop_reason = reason
        self._dashboard_page.on_engine_stopped()
        self._sync_stop_controls()

    def _update_remote_status_cache(self) -> None:
        """更新远程监控状态缓存（线程安全） (BUG-06)"""
        with self._remote_status_lock:
            sb = self.sidebar
            dur_str = "00:00:00"
            matches_cnt = 0
            if hasattr(self, "_dashboard_page"):
                dur_str = self._dashboard_page.get_current_duration_str()
                matches_cnt = self._dashboard_page.get_current_match_count()
            self._remote_status_cache = {
                "icon1": self._status_icons["icon1"],
                "line1": sb.status_line1.text(),
                "icon2": self._status_icons["icon2"],
                "line2": sb.status_line2.text(),
                "icon3": self._status_icons["icon3"],
                "line3": sb.status_line3.text(),
                "is_running": sb.is_running(),
                "is_stopping": self._engine_dying,
                "stop_reason": self._stop_reason,
                "run_duration": dur_str,
                "total_matches": matches_cnt,
            }

    @pyqtSlot(dict)
    def _on_engine_stats_updated(self, data: dict) -> None:
        try:
            self._update_remote_status_cache()
        except Exception as e:
            logger.error(f"遥测触发更新缓存异常: {e}")

    def changeEvent(self, event):
        """监听窗口状态变化，控制悬浮窗显示/隐藏"""
        if event.type() == event.Type.WindowStateChange:
            if self.isMinimized():
                # 停止预览定时器
                self._preview_timer.stop()
                # 最小化时显示悬浮窗（仅当勾选了"最小化时显示悬浮窗"）
                if (self.chk_floating.isChecked()
                        and not self._suppress_floating):
                    self._sync_and_show_floating()
            else:
                # 从最小化恢复、最大化、或正常状态变化时
                if self.chk_always_floating.isChecked():
                    # 如果勾选了"始终显示悬浮窗"，保持/恢复显示
                    if not self._suppress_floating:
                        self._sync_and_show_floating()
                else:
                    # 未勾选"始终显示悬浮窗"，隐藏悬浮窗
                    if self._floating_widget and not self._suppress_floating:
                        self._floating_widget.fade_hide()
        super().changeEvent(event)

    def _on_floating_toggled(self, checked: bool) -> None:
        """悬浮窗开关切换时，联动子项可用性和互斥逻辑"""
        # 获取触发信号的控件（仅在信号触发时有效，直接调用时为 None）
        sender = self.sender()

        # 获取两个开关的状态
        minimize_on = self.chk_floating.isChecked()
        always_on = self.chk_always_floating.isChecked()
        any_on = minimize_on or always_on

        # 互斥逻辑：勾选一个时禁用另一个，取消勾选时启用另一个
        if sender == self.chk_floating:
            if checked:
                self.chk_always_floating.setEnabled(False)
            else:
                self.chk_always_floating.setEnabled(True)
        elif sender == self.chk_always_floating:
            if checked:
                self.chk_floating.setEnabled(False)
            else:
                self.chk_floating.setEnabled(True)

        # 联动子项可用性
        self.slider_opacity.setEnabled(any_on)
        self.label_opacity.setEnabled(any_on)
        self.chk_floating_disabled.setEnabled(any_on)

        # 始终显示悬浮窗的逻辑
        if always_on:
            self._preview_timer.stop()
            self._sync_and_show_floating()
        elif minimize_on:
            pass  # 最小化时才显示，这里不需要操作
        else:
            # 两个都关闭时，停止定时器并隐藏悬浮窗
            self._preview_timer.stop()
            if self._floating_widget and self._floating_widget.isVisible():
                self._floating_widget.fade_hide()

    def _on_opacity_changed(self, value: int) -> None:
        """透明度滑块值改变，自动预览悬浮窗"""
        self.label_opacity.setText(f"{value}%")
        # 两个开关都没勾选时才跳过
        if not self.chk_floating.isChecked() and not self.chk_always_floating.isChecked():
            return
        # 自动显示预览悬浮窗
        self._auto_preview_floating()

    def _ensure_floating_widget(self) -> FloatingWidget:
        """延迟初始化悬浮窗并安全恢复已保存的合法坐标 (FIX-P3-01)."""
        if not self._floating_widget:
            self._floating_widget = FloatingWidget(self)
            pos_data = self._global_settings.get("floating_widget_pos")
            if (
                isinstance(pos_data, (list, tuple))
                and len(pos_data) == 2
                and all(
                    isinstance(v, (int, float)) and not isinstance(v, bool)
                    and -2147483648 <= v <= 2147483647 and math.isfinite(v)
                    for v in pos_data
                )
            ):
                self._floating_widget._last_pos = QPoint(int(pos_data[0]), int(pos_data[1]))
        return self._floating_widget

    def _auto_preview_floating(self) -> None:
        """滑块拖动时自动显示预览，停止拖动后 2 秒自动隐藏"""
        # 复用 __init__ 中创建的定时器，避免内存泄漏
        self._preview_timer.stop()

        fw = self._ensure_floating_widget()
        fw._stop_running_anim()

        # 应用当前透明度和交互状态
        opacity = self.slider_opacity.value() / 100.0
        fw.setWindowOpacity(opacity)
        interactive = not self.chk_floating_disabled.isChecked()
        if fw._interactive != interactive:
            fw.set_interactive(interactive)

        # 同步状态
        fw.sync_from_sidebar(self.sidebar)

        # 显示在记忆位置或屏幕中央（仅首次，不覆盖 _last_pos）
        if not fw.isVisible():
            fw.adjustSize()  # 先计算尺寸再定位
            screen = QApplication.screenAt(self.geometry().center())
            if not screen:
                screen = QApplication.primaryScreen()
            geo = screen.availableGeometry()
            last_pos = fw._last_pos
            if last_pos is not None:
                fw_rect = QRect(last_pos, fw.size())
                in_any_screen = geo.contains(fw_rect) or any(
                    s.availableGeometry().contains(fw_rect)
                    for s in QApplication.screens()
                )
            else:
                in_any_screen = False
            if in_any_screen:
                fw.move(last_pos)
            else:
                fw.move(
                    geo.center().x() - fw.width() // 2,
                    geo.center().y() - fw.height() // 2,
                )
            fw.show()

        # 2 秒后自动隐藏（始终显示模式下不需要定时器）
        if not self.chk_always_floating.isChecked():
            self._preview_timer.start(2000)

    def _preview_hide(self) -> None:
        """预览结束后隐藏（仅在非最小化状态下，且未勾选始终显示）"""
        if self._floating_widget and not self.isMinimized():
            # 如果勾选了"始终显示悬浮窗"，不隐藏
            if self.chk_always_floating.isChecked():
                return
            self._floating_widget.fade_hide()

    def _on_floating_disabled_toggled(self, checked: bool) -> None:
        """禁用交互切换时，更新悬浮窗状态（悬浮窗未创建时会在下次显示时应用）"""
        if self._floating_widget:
            self._floating_widget.set_interactive(not checked)

    def _sync_and_show_floating(self):
        """同步当前状态到悬浮窗并显示"""
        fw = self._ensure_floating_widget()
        if getattr(fw, "_fading_out", False):
            fw._stop_running_anim()

        # 应用透明度设置（从 UI 控件读取当前值，而不是 _global_settings）
        opacity = self.slider_opacity.value() / 100.0
        fw.setWindowOpacity(opacity)

        # 应用交互状态（从 UI 控件读取当前值，状态没变时跳过避免重复调用 Windows API）
        disabled = self.chk_floating_disabled.isChecked()
        if fw._interactive != (not disabled):
            fw.set_interactive(not disabled)

        # 同步状态
        fw.sync_from_sidebar(self.sidebar)

        # 已可见时只刷新状态，不重新淡入（避免闪烁）
        if fw.isVisible():
            return

        # 获取主窗口所在的屏幕（多显示器支持）
        screen = QApplication.screenAt(self.geometry().center())
        if not screen:
            screen = QApplication.primaryScreen()
        geo = screen.availableGeometry()

        # 淡入显示（传入目标透明度，避免动画重置为1.0）
        fw.fade_show(geo, target_opacity=opacity)

    # ---- 侧边栏导航 ----

    def _on_sidebar_navigate(self, index: int) -> None:
        QToolTip.hideText()
        self._stack.setCurrentIndex(index)

    # ---- 快捷键管理 ----

    def _restore_hotkeys(self) -> None:
        """热键注册失败时保留用户设置，在设置页标明不可用的按键。"""
        self._hotkey_mgr.unregister_all()
        if self._close_pending or self._is_selecting or self._settings_page._recording_hotkey:
            return
        checkbox = self._settings_page.chk_hotkeys_enabled
        enabled = [h for h in self._settings_page._hotkeys if h["enabled"]] if checkbox.isChecked() else []
        registered = set(self._hotkey_mgr.register_all(self, "_toggle_engine", enabled)) if enabled else set()
        failed = [item["key"].upper() for item in enabled if item["key"] not in registered]
        checkbox.setText("启用快捷键启停" + (f"（{len(failed)} 个未生效）" if failed else ""))
        checkbox.setToolTip("无法注册快捷键：" + "、".join(failed) if failed else "")

    @pyqtSlot(list)
    def _on_hotkeys_changed(self, hotkeys: list[dict]) -> None:
        """设置页快捷键变更时调用。"""
        self._global_settings["hotkeys"] = hotkeys
        self._restore_hotkeys()

    def _on_top_toggled(self, checked: bool) -> None:
        """切换窗口置顶状态（保留可见性与最大化状态）."""
        was_vis = self.isVisible()
        was_max = self.isMaximized()
        geom = self.geometry()
        flags = self.windowFlags()
        if checked:
            self.setWindowFlags(flags | Qt.WindowType.WindowStaysOnTopHint)
        else:
            self.setWindowFlags(flags & ~Qt.WindowType.WindowStaysOnTopHint)
        if was_vis:
            if was_max:
                self.showMaximized()
            else:
                self.showNormal()  # 遵循项目既有顺序：先 showNormal 再 setGeometry
                self.setGeometry(geom)

    # ---- 引擎启停 ----

    def _on_toggle_clicked(self) -> None:
        self._last_condition_stop_mono = 0.0
        self._toggle_engine()

    @pyqtSlot(str)
    def _handle_remote_action(self, action: str) -> None:
        """处理来自远程监控的显式启停或切换指令（防条件停机瞬间反向误启动 Q04）."""
        if self._suppress_floating or self._is_selecting or self._engine_dying:
            return
        act = (action or "toggle").strip().lower()
        running = bool(self._engine and self._engine.isRunning())
        if act == "stop":
            if running:
                self._stop_engine()
            return
        if act == "start":
            if not running:
                self._last_condition_stop_mono = 0.0
                self._start_engine()
            return
        self._toggle_engine()

    @pyqtSlot()
    def _toggle_engine(self) -> None:
        """双向切换: 运行中则停止, 未运行则启动. 选区遮罩或窗口关闭期间忽略触发."""
        if self._suppress_floating or getattr(self, "_is_selecting", False):
            return
        if getattr(self._settings_page, "_recording_hotkey", False) or self._engine_dying:
            return
        if self._engine and self._engine.isRunning():
            self._stop_engine()
        else:
            if (self._last_condition_stop_mono > 0
                    and (time.monotonic() - self._last_condition_stop_mono) < 0.8):
                logger.info("条件刚自动停止，忽略 800ms 内的热键切换以防误重启")
                return
            self._start_engine()

    def _start_engine(self) -> None:
        # 启动确认框会进入嵌套事件循环，不能让按键或手机指令并发创建第二个引擎。
        if (self._starting or self._editing_scheme or self._close_pending
                or self._settings_page._recording_hotkey or self.sidebar.is_running()):
            return
        self._starting = True
        try:
            self._start_engine_checked()
        finally:
            self._starting = False

    def _start_engine_checked(self) -> None:
        if self._engine_dying:
            # 旧引擎线程尚未退出（wait 超时兜底场景），拒绝启动新引擎
            self.sidebar.status_line1.setText("引擎正在退出")
            if self._floating_widget and self._floating_widget.isVisible():
                self._floating_widget.sync_from_sidebar(self.sidebar)
            self._update_remote_status_cache()
            logger.warning("旧引擎线程尚未退出，拒绝启动新引擎")
            return

        # 启动前立即清空上一轮遗留的停止原因与提示（PRE-03）
        self._stop_reason = ""
        for w in (
            self.sidebar.status_line1, self.sidebar.status_icon1,
            self.sidebar.status_line2, self.sidebar.status_icon2,
            self.sidebar.status_line3, self.sidebar.status_icon3,
        ):
            w.setToolTip("")

        if not self._validate_task_names():
            self.sidebar.status_line1.setText("名称有误")
            self._set_sidebar_icon(1, "alert-triangle", CLR_STATUS_ERR)
            self.sidebar.status_line2.setText("请检查重复/空名称")
            self._set_sidebar_icon(2, "pencil", CLR_STATUS_ERR)
            self.sidebar.status_line3.setText("")
            self._set_sidebar_icon(3, "timer", CLR_TEXT_SUB)
            if self._floating_widget and self._floating_widget.isVisible():
                self._floating_widget.sync_from_sidebar(self.sidebar)
            self._update_remote_status_cache()
            return

        self._refresh_stop_task_combo()

        invalid = [c.name_edit.text() for c in self._task_cards if c.chk_enabled.isChecked() and c.has_invalid_roi()]
        if invalid:
            self.sidebar.status_line1.setText("识别范围无效")
            self._set_sidebar_icon(1, "alert-triangle", CLR_STATUS_ERR)
            self.sidebar.status_line2.setText(invalid[0])
            self._set_sidebar_icon(2, "target", CLR_STATUS_ERR)
            self.sidebar.status_line3.setText("请重选或重置")
            self._set_sidebar_icon(3, "pencil", CLR_TEXT_SUB)
            self.sidebar.status_line2.setToolTip("识别范围无效：" + "、".join(invalid))
            if self._floating_widget and self._floating_widget.isVisible():
                self._floating_widget.sync_from_sidebar(self.sidebar)
            self._update_remote_status_cache()
            return

        configs = self._collect_task_configs()
        if not configs:
            if any(c.is_configured(require_enabled=False) for c in self._task_cards):
                self.sidebar.status_line1.setText("无启用任务")
                self._set_sidebar_icon(1, "alert-triangle", CLR_STATUS_ERR)
                self.sidebar.status_line2.setText("请至少勾选")
                self._set_sidebar_icon(2, "mouse", CLR_TEXT_SUB)
                self.sidebar.status_line3.setText("一个任务")
                self._set_sidebar_icon(3, "timer", CLR_TEXT_SUB)
            else:
                self.sidebar.status_line1.setText("无可用任务")
                self._set_sidebar_icon(1, "alert-triangle", CLR_STATUS_ERR)
                self.sidebar.status_line2.setText("需设置图片")
                self._set_sidebar_icon(2, "mouse", CLR_TEXT_SUB)
                self.sidebar.status_line3.setText("和点击区域")
                self._set_sidebar_icon(3, "timer", CLR_TEXT_SUB)
            # 同步到悬浮窗
            if self._floating_widget and self._floating_widget.isVisible():
                self._floating_widget.sync_from_sidebar(self.sidebar)
            self._update_remote_status_cache()
            return

        # 预检与引擎共享同一批图像，避免重复解码，确保运行时使用的是已校验的模板。
        templates = {}

        def _preload_template(path: str):
            key = os.path.abspath(path)
            if key not in templates:
                templates[key] = image_engine.load_template(path)
            # 兼容旧配置中的相对路径，引擎扫描时可按原路径直接取图。
            templates[path] = templates[key]
            return templates[key]

        screen_size = get_primary_screen_physical_size()
        broken_tasks, small_regions = [], []
        for cfg in configs:
            template = _preload_template(cfg["image_path"])
            roi = cfg.get("search_region")
            if template is None:
                broken_tasks.append(cfg["name"])
            elif image_engine.template_search_bounds(screen_size, template, roi) is None:
                small_regions.append(cfg["name"])
        if broken_tasks or small_regions:
            if broken_tasks:
                title, detail, hint = "图片无效", f"无法解码: {broken_tasks[0]}", "请重新上传或截图"
                tip = f"以下任务的模板图片无法解码：{'、'.join(broken_tasks)}"
            else:
                title, detail, hint = "识别范围过小", small_regions[0], "请重选范围或图片"
                tip = f"以下任务在主屏内的有效识别范围小于模板图片：{'、'.join(small_regions)}"
            self.sidebar.status_line1.setText(title)
            self._set_sidebar_icon(1, "alert-triangle", CLR_STATUS_ERR)
            self.sidebar.status_line2.setText(detail)
            self._set_sidebar_icon(2, "image", CLR_STATUS_ERR)
            self.sidebar.status_line3.setText(hint)
            self._set_sidebar_icon(3, "timer", CLR_TEXT_SUB)
            for w in (self.sidebar.status_line2, self.sidebar.status_icon2):
                w.setToolTip(tip)
            if self._floating_widget and self._floating_widget.isVisible():
                self._floating_widget.sync_from_sidebar(self.sidebar)
            self._update_remote_status_cache()
            return

        # ---- 停止条件处理 ----
        self._stop_by_condition = False
        self._manual_stop = False
        self._last_condition_stop_mono = 0.0
        effective_sc = self._collect_stop_conditions()

        # 警告 tooltip 无条件预清理（P2-6 / R5）
        self.sidebar.nav_stop.setToolTip("")
        if effective_sc.get("enabled"):
            warnings: list[str] = []
            cond1 = effective_sc.get("task_exec_count", {})
            if isinstance(cond1, dict):
                if cond1.get("enabled"):
                    task_name = cond1.get("task_name", "")
                    config_names = [c["name"] for c in configs]
                    if task_name not in config_names:
                        warnings.append(f"条件一引用的任务「{task_name}」不存在、未启用或未配置完整，该条件将不会生效")
                        cond1["enabled"] = False
                elif self.chk_stop_cond1.isChecked():
                    warnings.append("条件一未指定有效目标任务或执行次数无效，该条件将不会生效")
            cond3 = effective_sc.get("image_match_stop", {})
            if isinstance(cond3, dict) and (cond3.get("enabled") or self.chk_stop_cond3.isChecked()):
                img_path = cond3.get("image_path", "")
                if not img_path or not os.path.isfile(img_path):
                    warnings.append("条件三的图片文件未设置、不存在或已被移动，该条件将不会生效")
                    cond3["enabled"] = False
                elif (stop_template := _preload_template(img_path)) is None:
                    warnings.append("条件三的图片文件无法解码，该条件将不会生效")
                    cond3["enabled"] = False
                elif image_engine.template_search_bounds(screen_size, stop_template) is None:
                    warnings.append("条件三的图片大于主屏，该条件将不会生效")
                    cond3["enabled"] = False
            any_active_cond = any(
                isinstance(effective_sc.get(k), dict) and effective_sc[k].get("enabled", False)
                for k in ("task_exec_count", "run_time_limit", "image_match_stop", "no_match_timeout")
            )
            if not any_active_cond and not warnings:
                warnings.append("未选择有效的停止条件，请检查目标任务和停止图片")
            if warnings:
                self.sidebar.nav_stop.setToolTip(f"停止条件警告: {'; '.join(warnings)}")
                logger.warning(f"停止条件警告: {'; '.join(warnings)}")
                if not any_active_cond and QApplication.platformName() != "offscreen" and self.isVisible():
                    msg = self._styled_msgbox()
                    msg.setWindowTitle("停止条件均未生效")
                    msg.setText(
                        "已启用停止条件，但当前所选子条件均无法生效：\n"
                        + "\n".join(f"• {w}" for w in warnings)
                        + "\n\n是否仍以「无停止条件」继续运行？"
                    )
                    btn_go = msg.addButton("继续运行", QMessageBox.ButtonRole.AcceptRole)
                    msg.addButton("取消", QMessageBox.ButtonRole.RejectRole)
                    self._exec_msgbox_centered(msg)
                    if msg.clickedButton() != btn_go:
                        return

        if self._close_pending:
            return
        self._save_config(notify_on_error=True)  # 启动前同步全部设置并存盘
        if self._close_pending:
            return
        # 启动前安全清理所有卡片上的测试高亮浮窗
        for c in self._task_cards:
            if hasattr(c, "close_highlight_overlay"):
                c.close_highlight_overlay()
        self._set_engine_controls_locked(True)  # 启动前统一锁定卡片与条件页 (BUG-09)

        self._run_generation += 1
        run_id = self._run_generation
        self._engine = EngineThread(
            configs,
            scan_interval=self._global_settings.get("scan_interval", 200),
            move_speed=self._global_settings.get("move_speed", 1.0),
            click_speed=self._global_settings.get("click_speed", 1.0),
            stop_conditions=effective_sc,
            run_id=run_id,
            preloaded_templates=templates,
        )
        self._engine.state_changed.connect(self._on_engine_state_changed)
        self._engine.finished.connect(lambda rid=run_id: self._on_engine_finished(rid))
        self._engine.stop_condition_triggered.connect(self._on_stop_condition_triggered)
        if hasattr(self, "_dashboard_page"):
            self._engine.stats_updated.connect(self._engine_results.on_stats)
            self._engine.task_triggered.connect(self._engine_results.on_task)
            self._dashboard_page.on_engine_started()

        # 主线程同步重置侧边栏 3 行状态文本与图标（消除首帧跳变 FIX-02）
        self.sidebar.status_line1.setText("运行中")
        self._set_sidebar_icon(1, "zap", CLR_BTN_SUCCESS)
        self.sidebar.status_line2.setText("监测中...")
        self._set_sidebar_icon(2, "search", CLR_TEXT_SUB)
        self.sidebar.status_line3.setText("—")
        self._set_sidebar_icon(3, "timer", CLR_TEXT_SUB)
        self.sidebar.set_engine_running(True)
        if self._floating_widget and self._floating_widget.isVisible():
            self._floating_widget.sync_from_sidebar(self.sidebar)
        self._update_remote_status_cache()

        self._engine.start()

        if self.chk_auto_minimize.isChecked():
            self._auto_minimized = True
            self.showMinimized()

    @pyqtSlot(dict)
    def _on_engine_stats_routed(self, data: dict) -> None:
        if not isinstance(data, dict):
            return
        run_id = data.get("run_id", 0)
        if run_id and run_id != self._run_generation:
            return
        if hasattr(self, "_dashboard_page"):
            self._dashboard_page.on_stats_updated(data)
        self._on_engine_stats_updated(data)

    @pyqtSlot(dict)
    def _on_engine_task_routed(self, data: dict) -> None:
        if not isinstance(data, dict):
            return
        run_id = data.get("run_id", 0)
        if run_id and run_id != self._run_generation:
            return
        if data.get("partial"):
            self._dashboard_page.on_partial_clicks_recorded(data)
        else:
            self._dashboard_page.on_task_triggered(data)
        self._update_remote_status_cache()

    def _request_engine_stop(self) -> None:
        """手动、条件和关窗停机共用同一收尾路径。只有退出后才能读取线程的余量。"""
        engine = self._engine
        if not engine or self._engine_dying:
            return
        # 不在锁内等待线程退出，最后一组点击仍需取得同一把锁才能交给主线程。
        with getattr(engine, "task_result_lock", nullcontext()):
            self._disconnect_engine_signals(engine)
            engine.stop()
        # 断连前已经入队的批次不在 final_* 余量中，必须赶在本轮结算和关窗保存前入账。
        QCoreApplication.sendPostedEvents(self._engine_results, QEvent.Type.MetaCall)
        if engine.wait(3000):
            self._finalize_stopped_engine(engine)
            self._engine = None
            return
        logger.warning("引擎仍在退出，延后重启和关窗")
        self._engine_dying = True
        engine.finished.connect(lambda eng=engine: self._on_dying_engine_finished(eng))
        if not engine.isRunning():
            self._on_dying_engine_finished(engine)

    def _stop_engine(self) -> None:
        self._manual_stop = True
        self._request_engine_stop()
        self._on_engine_finished()

    def _apply_state_to_sidebar(
        self,
        phase: str,
        task_name: str = "",
        delay_ms: int = 0,
        cooldown_ms: int = 0,
    ) -> None:
        """统一根据阶段更新侧边栏三行状态、悬浮窗与远程缓存."""
        sb = self.sidebar
        if phase == "scanning":
            sb.status_line1.setText("运行中")
            self._set_sidebar_icon(1, "zap", CLR_BTN_SUCCESS)
            sb.status_line2.setText("监测中...")
            self._set_sidebar_icon(2, "search", CLR_TEXT_SUB)
            sb.status_line3.setText("—")
            self._set_sidebar_icon(3, "timer", CLR_TEXT_SUB)
        elif phase == "matched":
            sb.status_line1.setText("运行中")
            self._set_sidebar_icon(1, "zap", CLR_BTN_SUCCESS)
            sb.status_line2.setText(f"识别: {task_name or '目标'}")
            self._set_sidebar_icon(2, "target", CLR_BTN_SUCCESS)
            sb.status_line3.setText(f"延迟 {delay_ms}ms")
            self._set_sidebar_icon(3, "timer", CLR_TEXT_SUB)
        elif phase == "cooldown":
            sb.status_line1.setText("运行中")
            self._set_sidebar_icon(1, "zap", CLR_BTN_SUCCESS)
            sb.status_line2.setText("点击完成")
            self._set_sidebar_icon(2, "mouse", CLR_BTN_SUCCESS)
            sb.status_line3.setText(f"冷却 {cooldown_ms}ms")
            self._set_sidebar_icon(3, "timer", CLR_STATUS_WARN)
        elif phase == "screenshot_error":
            sb.status_line1.setText("异常")
            self._set_sidebar_icon(1, "alert-triangle", CLR_BTN_DANGER)
            sb.status_line2.setText("截图失败")
            self._set_sidebar_icon(2, "camera", CLR_BTN_DANGER)
            sb.status_line3.setText("1s 后重试")
            self._set_sidebar_icon(3, "timer", CLR_TEXT_SUB)
        elif phase == "stopped":
            if self._stop_by_condition:
                self._update_remote_status_cache()
                return
            sb.status_line1.setText("就绪")
            self._set_sidebar_icon(1, "zap", CLR_TEXT_SUB)
            sb.status_line2.setText("—")
            self._set_sidebar_icon(2, "mouse", CLR_TEXT_SUB)
            sb.status_line3.setText("—")
            self._set_sidebar_icon(3, "timer", CLR_TEXT_SUB)

        if self._floating_widget and self._floating_widget.isVisible():
            self._floating_widget.sync_from_sidebar(sb)
        self._update_remote_status_cache()

    @pyqtSlot(dict)
    def _on_engine_state_changed(self, payload: dict) -> None:
        """结构化引擎状态槽函数（按 run_id 过滤过期事件 Q04/Q38）."""
        if not isinstance(payload, dict):
            return
        run_id = payload.get("run_id", 0)
        if run_id and run_id != self._run_generation:
            return
        if self._manual_stop or self._stop_by_condition:
            return
        self._apply_state_to_sidebar(
            str(payload.get("phase", "")),
            task_name=str(payload.get("task_name", "")),
            delay_ms=int(payload.get("delay_ms", 0) or 0),
            cooldown_ms=int(payload.get("cooldown_ms", 0) or 0),
        )

    def _on_status_update(self, text: str) -> None:
        """兼容旧文本状态的解析入口，前缀/尾部精确锚定防任务名误判."""
        if text.startswith("运行中"):
            self._apply_state_to_sidebar("scanning")
        elif text.startswith("匹配到「"):
            m = re.match(r'^匹配到「(.*)」, 延迟 (\d+)ms 后点击$', text)
            name = m.group(1) if m else "目标"
            delay = int(m.group(2)) if m else 0
            self._apply_state_to_sidebar("matched", task_name=name, delay_ms=delay)
        elif text.startswith("点击完成"):
            m = re.match(r'^点击完成, 冷却 (\d+)ms$', text)
            cd = int(m.group(1)) if m else 0
            self._apply_state_to_sidebar("cooldown", cooldown_ms=cd)
        elif text.startswith("截图失败"):
            self._apply_state_to_sidebar("screenshot_error")
        elif text == "已停止" or text.startswith("无可用任务"):
            self._apply_state_to_sidebar("stopped")

    def _on_engine_finished(self, run_id: int | None = None) -> None:
        if run_id is not None and (run_id != self._run_generation or self._manual_stop):
            return
        if self._stop_by_condition:
            return

        failure = ""
        if self._engine and not self._engine_dying:
            failure = getattr(self._engine, "failure_reason", "")
            self._finalize_stopped_engine(self._engine)
            self._engine = None
        self._stop_reason = failure
        sb = self.sidebar
        sb.set_engine_running(False)
        sb.status_line1.setText("运行异常" if failure else "就绪")
        self._set_sidebar_icon(1, "alert-triangle" if failure else "zap", CLR_STATUS_ERR if failure else CLR_TEXT_SUB)
        sb.status_line2.setText("请检查任务配置" if failure else "—")
        self._set_sidebar_icon(2, "mouse", CLR_TEXT_SUB)
        sb.status_line3.setText("—")
        self._set_sidebar_icon(3, "timer", CLR_TEXT_SUB)
        for w in (
            sb.status_line1, sb.status_icon1,
            sb.status_line2, sb.status_icon2,
            sb.status_line3, sb.status_icon3,
        ):
            w.setToolTip(failure)
        self._restore_window_if_auto_minimized()
        self._dashboard_page.on_engine_stopped(save=not self._close_pending)
        self._sync_stop_controls()

    def _sync_stop_controls(self) -> None:
        if self._engine_dying:
            self.sidebar.status_line1.setText("引擎正在退出")
        self.sidebar.btn_toggle.setEnabled(not self._engine_dying)
        self._dashboard_page.btn_clear.setEnabled(not self._engine_dying)
        self._set_engine_controls_locked(self._engine_dying)
        if self._floating_widget and self._floating_widget.isVisible():
            self._floating_widget.sync_from_sidebar(self.sidebar)
        self._update_remote_status_cache()

    def _on_dying_engine_finished(self, engine: EngineThread | None = None) -> None:
        """延迟到达的回调只处理本次等待的线程，不能改变下一轮的状态。"""
        if not self._engine_dying or (engine is not None and self._engine is not engine):
            return
        self._finalize_stopped_engine(self._engine)
        self._engine = None
        self._engine_dying = False
        if self.sidebar.status_line1.text() == "引擎正在退出":
            self.sidebar.status_line1.setText("已自动停止" if self._stop_by_condition else "就绪")
        self._sync_stop_controls()
        if self._close_pending:
            QTimer.singleShot(0, self.close)

    def _collect_task_configs(self) -> list[dict]:
        configs = []
        for card in self._task_cards:
            if card.is_configured():
                configs.append(card.to_dict())
        return configs

    # ---- 任务卡片管理 ----

    def _next_task_name(self) -> str:
        """生成 '任务N' 格式的唯一名称."""
        existing = {c.name_edit.text().strip() for c in self._task_cards}
        existing.update(c._last_valid_name for c in self._task_cards)
        n = len(self._task_cards) + 1
        while f"任务{n}" in existing:
            n += 1
        return f"任务{n}"

    def _add_task(
        self,
        data: dict | None = None,
        refresh_combo: bool = True,
        insert_index: int | None = None,
    ) -> CollapsibleTaskCard:
        card = CollapsibleTaskCard()
        if data:
            card.from_dict(data)
            card.set_collapsed(True)  # 有内容的卡片默认折叠
        else:
            card.set_collapsed(False)  # 新建空卡片默认展开
            name = self._next_task_name()
            card.name_edit.setText(name)  # 自动命名
            card._last_valid_name = name
        card.removed.connect(self._remove_task)
        card.moved_up.connect(self._move_task_up)
        card.moved_down.connect(self._move_task_down)
        card.copy_requested.connect(self._duplicate_task)

        if insert_index is not None and 0 <= insert_index <= len(self._task_cards):
            self._task_cards.insert(insert_index, card)
            self._card_layout.insertWidget(insert_index, card)
        else:
            self._task_cards.append(card)
            # 插入到 btn_add 之前(或 stretch 之前, 如果 btn_add 还未添加)
            insert_pos = self._card_layout.indexOf(self.btn_add)
            if insert_pos < 0:
                insert_pos = self._card_layout.count() - 1
            self._card_layout.insertWidget(insert_pos, card)

        if refresh_combo:
            self._refresh_move_buttons()
            self._refresh_stop_task_combo()
        return card

    def _duplicate_task(self, card: CollapsibleTaskCard) -> None:
        """一键复制任务卡片 (FEAT-03)."""
        if (self.sidebar.is_running() or self._moveAnimating
                or any(getattr(c, "_is_deleting", False) for c in self._card_container.findChildren(CollapsibleTaskCard))
                or card not in self._task_cards):
            return
        if not self._validate_task_names():
            return
        data = card.to_dict()
        existing = {c.name_edit.text().strip() for c in self._task_cards}
        data["name"] = deduplicate_task_name(
            data.get("name", "任务"),
            existing,
            force_increment=True,
        )

        try:
            idx = self._task_cards.index(card)
            insert_idx = idx + 1
        except ValueError:
            insert_idx = len(self._task_cards)

        new_card = self._add_task(data, refresh_combo=True, insert_index=insert_idx)
        new_card.set_collapsed(not card._expanded)
        if hasattr(self, "_scroll") and self._scroll:
            QTimer.singleShot(
                50,
                lambda: self._scroll.ensureWidgetVisible(new_card) if new_card in self._task_cards else None,
            )

    def _remove_task(self, card: CollapsibleTaskCard) -> None:
        """带动画删除卡片."""
        if card not in self._task_cards:
            return
        if hasattr(card, "close_highlight_overlay"):
            card.close_highlight_overlay()
        elif hasattr(card, "_active_overlay") and card._active_overlay:
            try:
                card._active_overlay.close()
            except Exception:
                pass
            card._active_overlay = None
        card.btn_up.setEnabled(False)
        card.btn_down.setEnabled(False)
        card.btn_delete.setEnabled(False)
        if hasattr(card, "btn_copy"):
            card.btn_copy.setEnabled(False)
        if hasattr(card, "chk_enabled"):
            card.chk_enabled.setEnabled(False)
        self._task_cards.remove(card)
        card._is_deleting = True
        self._refresh_move_buttons()
        # 先按原本的有效名称移除目标，再允许其他重名卡片使用刚释放的名字。
        self._refresh_stop_task_combo()
        self._validate_task_names()

        # 阶段1: 透明度动画 1.0 → 0.0
        # 动态创建 opacity effect 替换 shadow（QGraphicsEffect 互斥）
        opacity_effect = QGraphicsOpacityEffect(card)
        opacity_effect.setOpacity(1.0)
        card.setGraphicsEffect(opacity_effect)

        opacity_anim = QPropertyAnimation(opacity_effect, b"opacity", card)
        opacity_anim.setDuration(150)
        opacity_anim.setStartValue(1.0)
        opacity_anim.setEndValue(0.0)
        opacity_anim.setEasingCurve(QEasingCurve.Type.InCubic)

        def on_opacity_done():
            # 阶段2: 高度收缩
            cur_h = card.height()
            height_anim = QPropertyAnimation(card, b"maximumHeight", card)
            height_anim.setDuration(120)
            height_anim.setStartValue(cur_h)
            height_anim.setEndValue(0)
            height_anim.setEasingCurve(QEasingCurve.Type.InCubic)

            def on_height_done():
                self._card_layout.removeWidget(card)
                card.deleteLater()

            height_anim.finished.connect(on_height_done)
            height_anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
            card._height_anim = height_anim

        opacity_anim.finished.connect(on_opacity_done)
        opacity_anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
        card._opacity_anim = opacity_anim

    def _discard_task_cards(self, cards: list[CollapsibleTaskCard]) -> None:
        """只释放方案导入提交或回滚后不再使用的卡片，保留另一组控件的编辑状态。"""
        for card in cards:
            card.close_highlight_overlay()
            card.hide()
            self._card_layout.removeWidget(card)
            card.deleteLater()

    def _move_task_up(self, card: CollapsibleTaskCard) -> None:
        if card not in self._task_cards or getattr(card, "_is_deleting", False):
            return
        idx = self._task_cards.index(card)
        if idx <= 0:
            return
        self._do_move_card(card, idx, idx - 1)

    def _move_task_down(self, card: CollapsibleTaskCard) -> None:
        if card not in self._task_cards or getattr(card, "_is_deleting", False):
            return
        idx = self._task_cards.index(card)
        if idx >= len(self._task_cards) - 1:
            return
        self._do_move_card(card, idx, idx + 1)

    def _do_move_card(self, card: CollapsibleTaskCard, from_idx: int, to_idx: int) -> None:
        """通用卡片移动：先重排布局，再动画滑动."""
        if self._moveAnimating or any(getattr(c, "_is_deleting", False) for c in self._card_container.findChildren(CollapsibleTaskCard)):
            return
        self._moveAnimating = True
        self.btn_import.setEnabled(False)
        # 1. 禁用所有移动按钮 + 删除按钮 + 复制按钮 + 启用复选框
        for c in self._task_cards:
            c.btn_up.setEnabled(False)
            c.btn_down.setEnabled(False)
            c.btn_delete.setEnabled(False)
            if hasattr(c, "btn_copy"):
                c.btn_copy.setEnabled(False)
            if hasattr(c, "chk_enabled"):
                c.chk_enabled.setEnabled(False)
        # 2. 记录旧位置
        old_pos = card.pos()
        # 3. 交换列表
        self._task_cards[from_idx], self._task_cards[to_idx] = (
            self._task_cards[to_idx], self._task_cards[from_idx]
        )
        # 4. 重排布局
        self._reorder_all_cards()
        self._refresh_move_buttons()
        self._refresh_stop_task_combo()
        # 5. 强制布局计算，拿到新位置
        self._card_container.updateGeometry()
        self._card_layout.activate()

        def _finish_move():
            self._moveAnimating = False
            self._refresh_move_buttons()
            running = self.sidebar.is_running() or self._engine_dying
            self.btn_import.setEnabled(not running)
            for c in self._task_cards:
                c.btn_delete.setEnabled(not running)
                if hasattr(c, "btn_copy"):
                    c.btn_copy.setEnabled(not running)
                if hasattr(c, "chk_enabled"):
                    c.chk_enabled.setEnabled(not running)
            if card in self._task_cards:
                self._scroll.ensureWidgetVisible(card)

        if card not in self._task_cards:
            _finish_move()
            return

        new_pos = card.pos()
        # 6. 如果位置有变化，播放滑动动画
        if old_pos != new_pos:
            try:
                if hasattr(card, '_move_anim') and card._move_anim.state() == QPropertyAnimation.State.Running:
                    card._move_anim.stop()
            except RuntimeError:
                pass
            anim = QPropertyAnimation(card, b"pos", card)
            anim.setDuration(200)
            anim.setStartValue(old_pos)
            anim.setEndValue(new_pos)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.finished.connect(_finish_move)
            anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
            card._move_anim = anim
        else:
            _finish_move()

    def _reorder_all_cards(self) -> None:
        """按 self._task_cards 顺序重建布局."""
        for card in self._task_cards:
            self._card_layout.removeWidget(card)
        insert_pos = self._card_layout.indexOf(self.btn_add)
        if insert_pos < 0:
            insert_pos = self._card_layout.count() - 1
        for i, card in enumerate(self._task_cards):
            self._card_layout.insertWidget(insert_pos + i, card)

    def _refresh_move_buttons(self) -> None:
        """刷新上下移按钮状态（带运行期保护 R4）"""
        if self.sidebar.is_running() or self._engine_dying or self._moveAnimating:
            for card in self._task_cards:
                card.btn_up.setEnabled(False)
                card.btn_down.setEnabled(False)
            return
        n = len(self._task_cards)
        for i, card in enumerate(self._task_cards):
            card.update_move_buttons(is_first=(i == 0), is_last=(i == n - 1))

    def _set_engine_controls_locked(self, locked: bool) -> None:
        """统一锁定/解锁引擎运行期控件 (BUG-09)."""
        self.btn_add.setEnabled(not locked)
        self.btn_import.setEnabled(not locked and not self._moveAnimating)
        self.btn_export.setEnabled(not locked)
        self._stop_conditions_page.set_controls_enabled(not locked)
        if hasattr(self, "_settings_page"):
            self._settings_page.set_running_locked(locked)
        for card in self._task_cards:
            card.set_running_locked(locked)
        if not locked:
            self._refresh_move_buttons()  # 解锁时按首尾位置精确恢复上下移按钮

    def _sync_settings_to_global(self) -> None:
        """同步设置页、停止条件页与看板历史至全局配置。"""
        if hasattr(self, "_settings_page"):
            self._settings_page.collect_ui_settings(self._global_settings)
        if hasattr(self, "_stop_conditions_page"):
            self._global_settings["stop_conditions"] = self._stop_conditions_page.collect_stop_conditions()
        if hasattr(self, "_dashboard_page"):
            exported = self._dashboard_page.export_stats_history()
            if exported:
                self._global_settings["stats_history"] = exported

    @property
    def _stop_image_path(self) -> str | None:
        page = getattr(self, "_stop_conditions_page", None)
        return page.stop_image_path if page is not None else None

    @_stop_image_path.setter
    def _stop_image_path(self, val: str | None) -> None:
        page = getattr(self, "_stop_conditions_page", None)
        if page is not None:
            page.stop_image_path = val

    # ---- 方案导入导出 ----

    def _styled_msgbox(self) -> QMessageBox:
        return scheme_io.styled_msgbox(self)

    def _exec_msgbox_centered(self, msg: QMessageBox) -> None:
        scheme_io.exec_msgbox_centered(self, msg)

    def _on_export(self) -> None:
        self._run_scheme_dialog(scheme_io.export_scheme_dialog)

    def _on_import(self) -> None:
        # 替换任务会销毁正在移动的卡片，导致动画结束信号丢失、移动按钮一直被锁定。
        if not self._moveAnimating:
            self._run_scheme_dialog(scheme_io.import_scheme_dialog)

    def _run_scheme_dialog(self, dialog) -> None:
        if self._editing_scheme or self.sidebar.is_running() or self._engine_dying:
            return
        self._editing_scheme = True
        try:
            if not self._validate_task_names():
                msg = self._styled_msgbox()
                msg.setWindowTitle("任务重名")
                msg.setText("请先修改标红的重复任务名称，再导入或导出方案。")
                self._exec_msgbox_centered(msg)
                return
            dialog(self)
        finally:
            self._editing_scheme = False

    def _save_config(self, notify_on_error: bool = False) -> bool:
        if self._config_save_blocked:
            self._settings_page.collect_ui_settings(self._global_settings)
            logger.warning("原配置处于保护状态，已跳过自动保存。")
            return False
        valid = self._validate_task_names()
        self._sync_settings_to_global()
        tasks = []
        for card in self._task_cards:
            data = card.to_dict()
            if not valid and card._last_valid_name:
                data["name"] = card._last_valid_name
            tasks.append(data)
        res = save_config(self._global_settings, tasks)
        ok = (res is not False)
        if not ok:
            logger.error("配置写入磁盘失败，请检查磁盘空间或目录权限。")
            if notify_on_error and QApplication.platformName() != "offscreen":
                msg = self._styled_msgbox()
                msg.setWindowTitle("保存配置失败")
                msg.setText("无法保存配置到磁盘，请检查磁盘空间或软件目录写入权限。")
                self._exec_msgbox_centered(msg)
        return ok

    def _load_config(self) -> None:
        data, warning_msg, protect_existing = load_config_status()
        self._config_save_blocked = bool(protect_existing)
        if warning_msg:
            self._startup_config_warning = warning_msg
        if data is None or not isinstance(data, dict):
            self._global_settings["hotkeys"] = [{"key": "f8", "enabled": True}]
            self._global_settings["hotkeys_enabled"] = True
            self._settings_page.apply_ui_settings(self._global_settings)
            self._restore_hotkeys()
            self._add_task()
            return

        saved = data.get("settings")
        if isinstance(saved, dict):
            self._global_settings.update(saved)

        raw_history = self._global_settings.get("stats_history", data.get("stats_history"))
        self._dashboard_page.load_stats_history(raw_history)
        if self._dashboard_page.stats_load_failed:
            # 兼容历史版本将统计放在根节点的格式，后续保存设置时原样保留。
            self._global_settings["stats_history"] = raw_history
            self._startup_config_warning = "部分历史统计无法读取，已保留原始数据。本次新增统计暂时无法保存，请先备份并检查配置。"

        # 先恢复设置页控件，再由主窗口恢复窗口、热键与常驻悬浮窗状态。
        self._settings_page.apply_ui_settings(self._global_settings)
        self.setWindowFlag(
            Qt.WindowType.WindowStaysOnTopHint,
            self.chk_top.isChecked(),
        )
        self._restore_hotkeys()
        if self.chk_always_floating.isChecked():
            self._sync_and_show_floating()

        tasks_raw = data.get("tasks", [])
        sc = self._global_settings.get("stop_conditions")
        if (not isinstance(tasks_raw, list)
                or any(not isinstance(item, dict) for item in tasks_raw)
                or not valid_stop_conditions(sc)
                or ("settings" in data and not isinstance(saved, dict))):
            self._config_save_blocked = True
            self._startup_config_warning = (
                "配置中的任务或设置格式不正确，仅显示可读取的内容。为保护原文件，本次暂停自动保存。"
                "请先备份并检查 config.json，可用导出方案保留当前任务。"
            )
            logger.warning(self._startup_config_warning)
        items = [dict(item) for item in tasks_raw if isinstance(item, dict)] if isinstance(tasks_raw, list) else []
        names = assign_task_names(items, set())
        for item in items:
            self._add_task(item, refresh_combo=False)
        self._refresh_move_buttons()
        self._refresh_stop_task_combo()
        if isinstance(sc, dict):
            tc = sc.get("task_exec_count")
            if isinstance(tc, dict) and isinstance(tc.get("task_name"), str):
                # 缺失的目标不能因为自动命名刚好补上同名任务而重新生效。
                sc = {**sc, "task_exec_count": {**tc, "task_name": names.get(tc["task_name"].strip(), "")}}
        self._stop_conditions_page.apply_stop_conditions(sc if isinstance(sc, dict) else {})

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if (self._startup_config_warning and not self._startup_warning_shown
                and QApplication.platformName() != "offscreen"):
            self._startup_warning_shown = True
            warn_text = self._startup_config_warning
            QTimer.singleShot(0, lambda msg_txt=warn_text: self._show_startup_config_warning(msg_txt))

    def _show_startup_config_warning(self, warn_text: str) -> None:
        msg = self._styled_msgbox()
        msg.setWindowTitle("配置读取异常")
        msg.setText(warn_text)
        self._exec_msgbox_centered(msg)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        size = self.size()
        self._resize_grip.move(size.width() - 16, size.height() - 16)

    def closeEvent(self, event) -> None:
        self._hotkey_mgr.unregister_all()
        # 提前设置，防止 changeEvent 触发 fade_hide
        self._suppress_floating = True
        # 关闭所有卡片的高亮悬浮窗，防止主窗销毁后浮窗孤立存活 (Bug-08)
        for card in self._task_cards:
            if hasattr(card, "close_highlight_overlay"):
                card.close_highlight_overlay()
        self._close_pending = True
        self._manual_stop = True
        self._request_engine_stop()
        if self._engine_dying:
            # 避免销毁仍在工作的 QThread，退出信号到达后自动继续关窗。
            self.sidebar.set_engine_running(False)
            self._sync_stop_controls()
            event.ignore()
            return
        self._dashboard_page.on_engine_stopped(save=False)

        # 停止远程监控服务器（异步，不阻塞 UI）
        if self._remote_server:
            from remote_server import stop_server_async
            stop_server_async(self._remote_server, self._remote_thread)
            self._remote_server = None
            self._remote_thread = None
        # 显式收起气泡与看板非模态弹窗，防止残留在桌面上
        QToolTip.hideText()
        dashboard = getattr(self, "_dashboard_page", None)
        if dashboard is not None:
            for attr in ("_scatter_dialog", "_stats_dialog"):
                dlg = getattr(dashboard, attr, None)
                if dlg is not None:
                    try:
                        dlg.close()
                    except Exception:
                        pass
        # 保存悬浮窗位置并清理（仅在存在用户确认过的位置记录时写入）
        if self._floating_widget:
            self._floating_widget._stop_running_anim()
            if self._floating_widget._last_pos is not None:
                pos = self._floating_widget._last_pos
                self._global_settings["floating_widget_pos"] = [pos.x(), pos.y()]
            self._floating_widget.close()
            self._floating_widget.deleteLater()
            self._floating_widget = None
        self._save_config(notify_on_error=True)
        image_engine.close_thread_sct()
        super().closeEvent(event)

