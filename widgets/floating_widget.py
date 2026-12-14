"""
悬浮状态卡片 (widgets/floating_widget.py)
"""
from __future__ import annotations
from typing import TYPE_CHECKING

import ctypes
from ctypes import wintypes
import logging
import sys

from PyQt6.QtCore import Qt, QRect, QPropertyAnimation
from PyQt6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame,
    QPushButton, QSizePolicy, QMenu,
)

from styles.colors import (
    CLR_CARD_BG, CLR_CARD_BORDER, CLR_TEXT_SUB,
    CLR_BTN_SUCCESS, CLR_BTN_DANGER,
)
from styles.icons import set_label_icon, button_icon, ICON_STATUS, ICON_BTN
from styles.qss import get_tooltip_qss

if TYPE_CHECKING:
    from main_window import MainWindow


logger = logging.getLogger(__name__)


class FloatingWidget(QWidget):
    """悬浮状态卡片，支持最小化时显示和始终显示两种模式。"""

    def __init__(self, main_window: 'MainWindow'):
        super().__init__()
        self._main_win = main_window
        self._drag_pos = None
        self._last_pos = None
        self._fading_out = False
        self._fade_anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade_anim.setDuration(200)
        self._fade_anim.finished.connect(self._on_fade_hide_finished)
        self._interactive: bool | None = True  # 回滚失败时为 None，下一次同步重新设置
        self._sidebar_toggle_enabled = True
        self._engine_running = False  # 引擎运行状态（由 sync_from_sidebar 同步）
        self._setup_ui()

    def _setup_ui(self):
        """构建 UI：3行状态 + 分隔线 + 启停按钮"""
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.WindowStaysOnTopHint |
            Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setFixedWidth(200)
        self.setStyleSheet(get_tooltip_qss())

        container = QWidget(self)
        container.setObjectName("floatingContainer")
        container.setStyleSheet(f"""
            #floatingContainer {{
                background: {CLR_CARD_BG};
                border: 1px solid {CLR_CARD_BORDER};
                border-radius: 12px;
            }}
        """)

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.addWidget(container)

        layout = QVBoxLayout(container)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(6)

        self.status_icon1, self.status_line1 = self._make_row(layout, "zap", CLR_TEXT_SUB, "就绪")
        self.status_icon2, self.status_line2 = self._make_row(layout, "mouse", CLR_TEXT_SUB, "—")
        self.status_icon3, self.status_line3 = self._make_row(layout, "timer", CLR_TEXT_SUB, "—")

        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {CLR_CARD_BORDER};")
        layout.addWidget(line)

        self.btn_toggle = QPushButton("开始")
        self.btn_toggle.setIcon(button_icon("play", "#FFFFFF", ICON_BTN, self.devicePixelRatioF()))
        self.btn_toggle.setFixedHeight(36)
        self.btn_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle.setStyleSheet(f"""
            QPushButton {{
                background: {CLR_BTN_SUCCESS}; color: #fff; border: none;
                border-radius: 8px; font-size: 13px; font-weight: bold;
            }}
            QPushButton:hover {{ background: #66BB6A; }}
        """)
        self.btn_toggle.clicked.connect(self._on_toggle_clicked)
        layout.addWidget(self.btn_toggle)

    def _make_row(self, parent_layout, icon_key, icon_color, line_text):
        """创建一行状态显示"""
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)

        icon_lbl = QLabel()
        icon_lbl.setFixedWidth(18)
        icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        set_label_icon(icon_lbl, icon_key, icon_color, ICON_STATUS)

        text_lbl = QLabel(line_text)
        text_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        text_lbl.setStyleSheet(f"QLabel {{ font-size: 13px; color: {CLR_TEXT_SUB}; }}")

        row.addWidget(icon_lbl)
        row.addWidget(text_lbl)
        parent_layout.addLayout(row)
        return icon_lbl, text_lbl

    def sync_from_sidebar(self, sb):
        """从 SideBar 同步所有状态（图标位图 + 文本 + 运行标志 + ToolTip）"""
        self.status_icon1.setPixmap(sb.status_icon1.pixmap())
        self.status_line1.setText(sb.status_line1.text())
        self.status_line1.setStyleSheet(sb.status_line1.styleSheet())
        self.status_line1.setToolTip(sb.status_line1.toolTip())
        self.status_icon1.setToolTip(sb.status_icon1.toolTip())

        self.status_icon2.setPixmap(sb.status_icon2.pixmap())
        self.status_line2.setText(sb.status_line2.text())
        self.status_line2.setStyleSheet(sb.status_line2.styleSheet())
        self.status_line2.setToolTip(sb.status_line2.toolTip())
        self.status_icon2.setToolTip(sb.status_icon2.toolTip())

        self.status_icon3.setPixmap(sb.status_icon3.pixmap())
        self.status_line3.setText(sb.status_line3.text())
        self.status_line3.setStyleSheet(sb.status_line3.styleSheet())
        self.status_line3.setToolTip(sb.status_line3.toolTip())
        self.status_icon3.setToolTip(sb.status_icon3.toolTip())

        # 悬浮窗整体挂载 ToolTip，鼠标悬停在悬浮窗任意位置均可看到完整停止原因
        self.setToolTip(sb.status_line2.toolTip())

        self._engine_running = sb.is_running()
        self.btn_toggle.setText(sb.btn_toggle.text())
        self.btn_toggle.setIcon(sb.btn_toggle.icon())
        self._sidebar_toggle_enabled = sb.btn_toggle.isEnabled()
        self.btn_toggle.setEnabled(bool(self._interactive and self._sidebar_toggle_enabled))
        self._sync_button_style()

    def _sync_button_style(self):
        """根据运行标志更新按钮样式（禁止从按钮文本推断）"""
        if self._engine_running:
            self.btn_toggle.setStyleSheet(f"""
                QPushButton {{
                    background: {CLR_BTN_DANGER}; color: #fff; border: none;
                    border-radius: 8px; font-size: 13px; font-weight: bold;
                }}
                QPushButton:hover {{ background: #F44336; }}
            """)
        else:
            self.btn_toggle.setStyleSheet(f"""
                QPushButton {{
                    background: {CLR_BTN_SUCCESS}; color: #fff; border: none;
                    border-radius: 8px; font-size: 13px; font-weight: bold;
                }}
                QPushButton:hover {{ background: #66BB6A; }}
            """)

    def set_interactive(self, enabled: bool) -> bool:
        """原生设置成功后再同步按钮和缓存，失败时允许下一次同步重试。"""
        if sys.platform == "win32" and QApplication.platformName() != "offscreen":
            try:
                self._set_win32_interactive(enabled)
            except Exception:
                logger.exception("设置悬浮窗交互失败 (enabled=%s)", enabled)
                return False
        if enabled:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        else:
            self._drag_pos = None
        self._interactive = enabled
        self.btn_toggle.setEnabled(enabled and self._sidebar_toggle_enabled)
        return True

    def _set_win32_interactive(self, enabled: bool) -> None:
        hwnd = wintypes.HWND(int(self.winId()))
        GWL_EXSTYLE = -20
        WS_EX_TRANSPARENT = 0x00000020
        WS_EX_LAYERED = 0x00080000
        SWP_FRAMECHANGED = 0x0020
        SWP_NOACTIVATE = 0x0010
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_NOZORDER = 0x0004

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        get_wl = user32.GetWindowLongW
        get_wl.argtypes = [wintypes.HWND, ctypes.c_int]
        get_wl.restype = ctypes.c_long
        set_wl = user32.SetWindowLongW
        set_wl.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        set_wl.restype = ctypes.c_long
        set_pos = user32.SetWindowPos
        set_pos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        set_pos.restype = wintypes.BOOL

        # Get/SetWindowLongW 的返回值 0 也可能是合法样式，需结合错误码判断。
        def write_style(style):
            ctypes.set_last_error(0)
            if not set_wl(hwnd, GWL_EXSTYLE, style) and (err := ctypes.get_last_error()):
                raise ctypes.WinError(err)

        def refresh():
            flags = SWP_FRAMECHANGED | SWP_NOACTIVATE | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER
            if not set_pos(hwnd, None, 0, 0, 0, 0, flags):
                raise ctypes.WinError(ctypes.get_last_error())

        ctypes.set_last_error(0)
        old_style = get_wl(hwnd, GWL_EXSTYLE)
        if not old_style and (err := ctypes.get_last_error()):
            raise ctypes.WinError(err)
        if enabled:
            new_style = old_style & ~WS_EX_TRANSPARENT
        else:
            new_style = old_style | WS_EX_TRANSPARENT | WS_EX_LAYERED
        write_style(new_style)
        try:
            refresh()
        except Exception:
            try:
                write_style(old_style)
                refresh()
            except Exception:
                self._interactive = None
                self.btn_toggle.setEnabled(False)
                logger.exception("回滚悬浮窗样式失败，交互状态待重新同步")
            raise

    def _stop_running_anim(self):
        """停止正在运行的淡入/淡出动画，避免冲突"""
        self._fading_out = False
        try:
            if self._fade_anim and self._fade_anim.state() == QPropertyAnimation.State.Running:
                self._fade_anim.stop()
        except RuntimeError:
            pass

    def fade_show(self, screen_geo, target_opacity=1.0):
        """淡入显示，定位到记忆位置或默认右下角"""
        self._stop_running_anim()

        self.adjustSize()

        if self._last_pos is not None:
            widget_rect = QRect(self._last_pos, self.size())
            in_any_screen = screen_geo.contains(widget_rect) or any(
                s.availableGeometry().contains(widget_rect)
                for s in QApplication.screens()
            )
            if in_any_screen:
                self.move(self._last_pos)
            else:
                self._move_to_default(screen_geo)
        else:
            self._move_to_default(screen_geo)

        self.setWindowOpacity(0.0)
        self.show()
        self._fade_anim.setStartValue(0.0)
        self._fade_anim.setEndValue(target_opacity)
        self._fade_anim.start()

    def _on_fade_hide_finished(self):
        if self._fading_out:
            self._fading_out = False
            self.hide()

    def fade_hide(self):
        """淡出隐藏"""
        if not self.isVisible():
            return
        self._stop_running_anim()
        self._fading_out = True

        self._fade_anim.setStartValue(self.windowOpacity())
        self._fade_anim.setEndValue(0.0)
        self._fade_anim.start()

    def _move_to_default(self, screen_geo):
        """移动到屏幕右下角，确保不超出边界"""
        x = screen_geo.right() - self.width() - 20
        y = screen_geo.bottom() - self.height() - 20
        x = max(screen_geo.left(), x)
        y = max(screen_geo.top(), y)
        self.move(x, y)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.pos()
            event.accept()

    def mouseMoveEvent(self, event):
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()

    def mouseReleaseEvent(self, event):
        if self._drag_pos is not None and event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = None
            self._last_pos = self.pos()
            event.accept()

    def _restore_main_window(self) -> None:
        """恢复主窗口显示（保留最小化前的最大化状态并置前激活）."""
        if self._main_win.windowState() & Qt.WindowState.WindowMaximized:
            self._main_win.showMaximized()
        else:
            self._main_win.showNormal()
        self._main_win.raise_()
        self._main_win.activateWindow()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._restore_main_window()

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        action_restore = menu.addAction("恢复窗口")
        action_stop = menu.addAction("停止引擎")
        action_stop.setEnabled(
            bool(self._main_win._engine and self._main_win._engine.isRunning())
        )
        try:
            action = menu.exec(event.globalPos())
        finally:
            menu.deleteLater()
        if action == action_restore:
            self._restore_main_window()
        elif action == action_stop:
            self._main_win._stop_engine()

    def _on_toggle_clicked(self):
        """控制引擎启停（状态同步由 _on_engine_finished 统一处理）"""
        self._main_win._on_toggle_clicked()

