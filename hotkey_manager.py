"""
热键管理器 (hotkey_manager.py)

支持多个全局热键的注册与注销。
"""

import logging
from collections.abc import Callable, Iterable

import keyboard
from PyQt6.QtCore import Q_ARG, QMetaObject, QObject, Qt, pyqtSlot

logger = logging.getLogger(__name__)

HOTKEY_MODIFIERS = frozenset({"ctrl", "shift", "alt", "win"})
_CAPTURE_KEYS = HOTKEY_MODIFIERS.union(
    "abcdefghijklmnopqrstuvwxyz0123456789", (f"f{i}" for i in range(1, 13)),
    {"space", "tab", "backspace", "delete"},
)


def format_hotkey(keys: Iterable[str]) -> str:
    """沿用录制器的顺序，修饰键在前，组内按字母排序。"""
    return "+".join(sorted(keys, key=lambda k: (k not in HOTKEY_MODIFIERS, k)))


def normalize_hotkey(raw_key: str) -> str:
    """仅重排录制器支持的单步组合，保留加号、连续按键等特殊语法。"""
    key = raw_key.strip().lower()
    if "+" not in key:
        return key
    parts = [p.strip() for p in key.split("+")]
    if not _CAPTURE_KEYS.issuperset(parts) or len(set(parts)) != len(parts):
        return key
    return format_hotkey(parts)


class HotkeyManager(QObject):
    """管理多个全局热键的注册与注销。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._target: QObject | None = None
        self._slot_name: str = ""
        self._registered_keys: dict[str, Callable[[], None]] = {}
        self._generation = 0

    def register_all(self, target: QObject, slot_name: str, hotkeys: list[dict]) -> list[str]:
        """
        批量注册热键。
        :param target:    invokeMethod 目标对象
        :param slot_name: 槽函数名
        :param hotkeys:   [{"key": "f8", "enabled": True}, ...]
        :return: 本次成功注册的规范化键名列表
        """
        self._target = target
        self._slot_name = slot_name
        generation = self._generation
        registered = []
        for item in hotkeys:
            if not isinstance(item, dict) or not item.get("enabled", True):
                continue
            raw_key = item.get("key", "")
            if not isinstance(raw_key, str):
                continue
            key = normalize_hotkey(raw_key)
            if not key or key in self._registered_keys:
                continue  # 空键名或已注册，跳过
            try:
                self._registered_keys[key] = keyboard.add_hotkey(
                    key, lambda: self._on_hotkey_pressed(generation)
                )
                registered.append(key)
            except Exception as e:
                logger.warning(f"热键注册失败 [{key}]: {e}")
        return registered

    def unregister_all(self) -> None:
        """注销所有已注册的热键。"""
        # 先作废旧回调，即使注销失败或随后重新注册同一按键也不会触发。
        self._generation += 1
        self._target = None
        for key, handle in self._registered_keys.items():
            try:
                keyboard.remove_hotkey(handle)
            except Exception as exc:
                logger.warning("热键注销失败 [%s]: %s", key, exc)
        self._registered_keys.clear()

    def _on_hotkey_pressed(self, generation: int) -> None:
        """钩子线程只投递事件，不访问控件。"""
        if generation == self._generation:
            QMetaObject.invokeMethod(
                self, "_dispatch_hotkey", Qt.ConnectionType.QueuedConnection, Q_ARG(int, generation)
            )

    @pyqtSlot(int)
    def _dispatch_hotkey(self, generation: int) -> None:
        """在主线程再次检查，丢弃注销前已排队的事件。"""
        if generation == self._generation and self._target is not None:
            getattr(self._target, self._slot_name)()
