"""
快捷键捕获对话框 (hotkey_capture_dialog.py)

用户在此对话框中按下键盘组合，捕获为快捷键字符串。
"""

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from styles.colors import (
    CLR_BTN_PRIMARY,
    CLR_CARD_BG,
    CLR_CARD_BORDER,
    CLR_CONTENT_BG,
    CLR_STATUS_ERR,
    CLR_TEXT_MAIN,
    CLR_TEXT_SUB,
)
from styles.qss import get_tooltip_qss

# keyboard 库使用的键名映射（Qt 键码 → keyboard 键名）
# 必须包含 A-Z 字母键，否则 Windows 中文输入法(IME)激活时无法捕获字母键
_KEY_MAP = {
    Qt.Key.Key_Control: "ctrl",
    Qt.Key.Key_Shift: "shift",
    Qt.Key.Key_Alt: "alt",
    Qt.Key.Key_Meta: "win",
    Qt.Key.Key_F1: "f1",
    Qt.Key.Key_F2: "f2",
    Qt.Key.Key_F3: "f3",
    Qt.Key.Key_F4: "f4",
    Qt.Key.Key_F5: "f5",
    Qt.Key.Key_F6: "f6",
    Qt.Key.Key_F7: "f7",
    Qt.Key.Key_F8: "f8",
    Qt.Key.Key_F9: "f9",
    Qt.Key.Key_F10: "f10",
    Qt.Key.Key_F11: "f11",
    Qt.Key.Key_F12: "f12",
    Qt.Key.Key_Space: "space",
    Qt.Key.Key_Tab: "tab",
    Qt.Key.Key_Backtab: "tab",
    Qt.Key.Key_Backspace: "backspace",
    Qt.Key.Key_Delete: "delete",
    Qt.Key.Key_Escape: "escape",
    # 字母键 A-Z（IME 兼容）
    Qt.Key.Key_A: "a",
    Qt.Key.Key_B: "b",
    Qt.Key.Key_C: "c",
    Qt.Key.Key_D: "d",
    Qt.Key.Key_E: "e",
    Qt.Key.Key_F: "f",
    Qt.Key.Key_G: "g",
    Qt.Key.Key_H: "h",
    Qt.Key.Key_I: "i",
    Qt.Key.Key_J: "j",
    Qt.Key.Key_K: "k",
    Qt.Key.Key_L: "l",
    Qt.Key.Key_M: "m",
    Qt.Key.Key_N: "n",
    Qt.Key.Key_O: "o",
    Qt.Key.Key_P: "p",
    Qt.Key.Key_Q: "q",
    Qt.Key.Key_R: "r",
    Qt.Key.Key_S: "s",
    Qt.Key.Key_T: "t",
    Qt.Key.Key_U: "u",
    Qt.Key.Key_V: "v",
    Qt.Key.Key_W: "w",
    Qt.Key.Key_X: "x",
    Qt.Key.Key_Y: "y",
    Qt.Key.Key_Z: "z",
    # 数字键 0-9
    Qt.Key.Key_0: "0",
    Qt.Key.Key_1: "1",
    Qt.Key.Key_2: "2",
    Qt.Key.Key_3: "3",
    Qt.Key.Key_4: "4",
    Qt.Key.Key_5: "5",
    Qt.Key.Key_6: "6",
    Qt.Key.Key_7: "7",
    Qt.Key.Key_8: "8",
    Qt.Key.Key_9: "9",
}
_MODIFIERS = {"ctrl", "shift", "alt", "win"}


class HotkeyCaptureDialog(QDialog):
    """快捷键捕获对话框。"""

    def __init__(self, existing_keys: list[str] | None = None, parent=None):
        """
        :param existing_keys: 已存在的快捷键列表（用于重复检测）
        :param parent: 父窗口
        """
        super().__init__(parent)
        self.setObjectName("hotkey_capture_dialog")
        self.setWindowTitle("捕获快捷键")
        self.setFixedSize(330, 176)
        self.setStyleSheet(f"""
            #hotkey_capture_dialog {{
                background: {CLR_CARD_BG};
            }}
            {get_tooltip_qss()}
        """)
        self._existing_keys = [k.lower() for k in (existing_keys or []) if isinstance(k, str)]
        self._captured_keys: set[str] = set()
        self._hotkey_string: str = ""
        self._releasing_combo: bool = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)

        self._label_title = QLabel("请按下快捷键...")
        self._label_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._label_title.setStyleSheet(
            f"color: {CLR_TEXT_MAIN}; font-size: 13px; font-weight: bold;"
        )
        layout.addWidget(self._label_title)

        self._label_display = QLabel("等待输入中...")
        self._label_display.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._label_display.setStyleSheet(f"""
            QLabel {{
                background: {CLR_CONTENT_BG};
                border: 2px dashed {CLR_CARD_BORDER};
                border-radius: 8px;
                padding: 14px;
                font-size: 14px;
                font-weight: bold;
                color: {CLR_BTN_PRIMARY};
            }}
        """)
        layout.addWidget(self._label_display)

        self._label_error = QLabel("")
        self._label_error.setStyleSheet(f"color: {CLR_STATUS_ERR}; font-size: 12px;")
        self._label_error.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._label_error)

        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(8)
        self._btn_confirm = QPushButton("确定")
        self._btn_confirm.setAutoDefault(False)
        self._btn_confirm.setDefault(False)
        self._btn_confirm.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_confirm.setEnabled(False)
        self._btn_confirm.setStyleSheet(f"""
            QPushButton {{
                background: {CLR_BTN_PRIMARY}; color: #FFFFFF;
                border: none; border-radius: 6px; padding: 6px 16px;
                font-size: 12px; font-weight: bold;
            }}
            QPushButton:hover {{ background: #1E88E5; }}
            QPushButton:disabled {{
                background: #D6E9FA; color: {CLR_TEXT_SUB};
            }}
        """)
        self._btn_confirm.clicked.connect(self._on_confirm)
        btn_layout.addWidget(self._btn_confirm)
        btn_cancel = QPushButton("取消")
        btn_cancel.setAutoDefault(False)
        btn_cancel.setDefault(False)
        btn_cancel.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_cancel.setStyleSheet(f"""
            QPushButton {{
                background: {CLR_CARD_BG}; color: {CLR_TEXT_MAIN};
                border: 1px solid {CLR_CARD_BORDER}; border-radius: 6px;
                padding: 6px 16px; font-size: 12px;
            }}
            QPushButton:hover {{
                border-color: {CLR_BTN_PRIMARY}; color: {CLR_BTN_PRIMARY};
            }}
        """)
        btn_cancel.clicked.connect(self.reject)
        btn_layout.addWidget(btn_cancel)
        layout.addLayout(btn_layout)

        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def focusNextPrevChild(self, _next: bool) -> bool:
        """禁止 Tab / Shift+Tab 切换焦点，确保组合键完整进入 keyPressEvent."""
        return False

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.isAutoRepeat():
            return
        key = self._translate_key(event)
        if not key:
            return
        if key == "escape":
            self.reject()
            return
        self._releasing_combo = False
        self._captured_keys.add(key)
        if not self._is_modifier(key):
            self._lock_hotkey()  # 按下非修饰主键时立即锁定最新组合
        self._label_error.setText("")
        self._refresh_capture_state()

    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        if event.isAutoRepeat():
            return
        key = self._translate_key(event)
        if not key:
            return
        if not self._is_modifier(key):
            self._lock_hotkey()
            self._releasing_combo = True  # 标记刚松开主键、正在抬起修饰键的过程中
        self._captured_keys.discard(key)
        if not self._captured_keys:
            self._releasing_combo = False
        self._refresh_capture_state()

    def _translate_key(self, event: QKeyEvent) -> str | None:
        """将 Qt 键码转换为 keyboard 库格式的键名。"""
        key = event.key()
        if key in _KEY_MAP:
            return _KEY_MAP[key]
        # 不使用 event.text() 回退：Windows 中文输入法激活时
        # event.text() 可能返回中文候选字，导致意外捕获
        # 所有需要支持的键都已在 _KEY_MAP 中映射
        # 如需支持符号键（-、=、[、]等），可在 _KEY_MAP 里补充对应的 Qt.Key.Key_* 映射
        return None

    def _is_modifier(self, key: str) -> bool:
        """检查是否为修饰键。"""
        return key.lower() in _MODIFIERS

    def _refresh_capture_state(self) -> None:
        """闭环状态机：兼顾组合键抬手防闪灰 (PRE-05) 与单按修饰键松开恢复原值 (BUG-17)."""
        has_non_mod = any(not self._is_modifier(k) for k in self._captured_keys)
        if self._captured_keys:
            if not has_non_mod and self._releasing_combo and self._hotkey_string:
                self._label_display.setText(self._hotkey_string.upper())
                self._btn_confirm.setEnabled(True)
            else:
                parts = sorted(self._captured_keys, key=lambda k: (k not in _MODIFIERS, k))
                self._label_display.setText("+".join(parts).upper())
                self._btn_confirm.setEnabled(has_non_mod)
        elif self._hotkey_string:
            self._label_display.setText(self._hotkey_string.upper())
            self._btn_confirm.setEnabled(True)
        else:
            self._label_display.setText("等待输入中...")
            self._btn_confirm.setEnabled(False)

    def _lock_hotkey(self) -> None:
        """锁定当前键组合为最终快捷键。"""
        if self._captured_keys:
            # 使用与 _refresh_capture_state 一致的排序：修饰键优先，其余按字母序
            parts = sorted(self._captured_keys, key=lambda k: (k not in _MODIFIERS, k))
            # 显式转小写：虽然 _KEY_MAP 值全是小写，但防御性编程避免扩展时引入大小写 bug
            self._hotkey_string = "+".join(p.lower() for p in parts)

    def _on_confirm(self) -> None:
        """点击确定时校验。"""
        if self._captured_keys and any(not self._is_modifier(k) for k in self._captured_keys):
            self._lock_hotkey()
        if not self._hotkey_string or self._is_only_modifiers(self._hotkey_string):
            self._show_error("请输入有效的按键组合")
            return
        if self._hotkey_string.lower() in self._existing_keys:
            self._show_error("该快捷键已存在")
            return
        self.accept()

    def _show_error(self, msg: str) -> None:
        """显示错误提示。"""
        self._label_error.setText(msg)

    def get_hotkey_string(self) -> str:
        """返回捕获的快捷键字符串。"""
        return self._hotkey_string

    def _is_only_modifiers(self, key_str: str) -> bool:
        """检查是否仅包含修饰键。"""
        parts = {p.strip().lower() for p in key_str.split("+")}
        return parts.issubset(_MODIFIERS)
