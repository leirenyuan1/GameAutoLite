"""
pages 共享辅助函数 (pages/utils.py)
"""

import logging
import math
import os
import re
import time

import cv2
import mss
from PyQt6.QtGui import QColor, QIntValidator
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QFrame, QGraphicsDropShadowEffect,
    QLabel, QSlider, QVBoxLayout,
)

import image_engine
import overlay_selector
from config_manager import _write_bytes_atomic
from styles.colors import CLR_CARD_BG, CLR_CARD_BORDER, CLR_TEXT_MAIN

logger = logging.getLogger(__name__)


def get_primary_screen_physical_size() -> tuple[int, int]:
    """主屏的物理宽高，供识别预检与看板坐标换算共用。"""
    if QApplication.platformName() == "windows":
        # Qt 已启用 DPI 感知。直接取物理尺寸，避免逻辑宽高乘分数缩放时的二次取整。
        import win32api
        width, height = win32api.GetSystemMetrics(0), win32api.GetSystemMetrics(1)
        if width > 0 and height > 0:
            return width, height
    screen = QApplication.primaryScreen()
    if not screen:
        return 1920, 1080
    geom = screen.geometry()
    dpr = screen.devicePixelRatio()
    return max(1, round(geom.width() * dpr)), max(1, round(geom.height() * dpr))


def read_region(value: object) -> tuple[int, int, int, int] | None:
    """任务卡片与方案校验共用坐标规则，保证两个端点都可用 32 位有符号整数表示。"""
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    if any(isinstance(v, bool) for v in value):
        return None
    try:
        x, y, w, h = map(int, value)
    except (ValueError, TypeError, OverflowError):
        return None
    if w <= 0 or h <= 0 or not all(-2147483648 <= v <= 2147483647 for v in (x, y, x + w - 1, y + h - 1)):
        return None
    return x, y, w, h


def safe_int(value, default: int = 0) -> int:
    """安全解析整数，显式排除 bool 与 None，异常时返回默认值。"""
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(value)
    except (ValueError, TypeError, OverflowError):
        return default


def parse_config_bool(value: object) -> bool | None:
    """兼容旧设置中的 0/1 和字符串开关，保留无法识别的状态供方案校验。"""
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in ("false", "0", "off", "no", ""):
            return False
        if normalized in ("true", "1", "on", "yes"):
            return True
    if isinstance(value, (bool, int, float)) and value in (0, 1):
        return bool(value)
    return None


def config_bool(value: object, default: bool = False) -> bool:
    parsed = parse_config_bool(value)
    return default if parsed is None else parsed


def match_threshold(value: object) -> int:
    """任务和停止图的匹配阈值均接受百分数及旧版小数。"""
    if not isinstance(value, bool):
        try:
            number = float(value)
            if math.isfinite(number):
                percent = round(number * 100) if 0 < number <= 1 else round(number)
                return max(50, min(99, percent))
        except (ValueError, TypeError, OverflowError):
            pass
    return 90


def deduplicate_task_name(
    raw_name: object,
    existing_names: set[str],
    *,
    force_increment: bool = False,
) -> str:
    """按现有任务名集合生成不冲突名称；已有 (N) 后缀时平滑递增而非嵌套叠加。"""
    clean = raw_name.strip() if isinstance(raw_name, str) else ""
    if not clean:
        if force_increment:
            n = 2
            while f"任务({n})" in existing_names:
                n += 1
            return f"任务({n})"
        idx = len(existing_names) + 1
        while f"任务{idx}" in existing_names:
            idx += 1
        return f"任务{idx}"

    if not force_increment and clean not in existing_names:
        return clean

    base = re.sub(r"\(\d+\)$", "", clean).strip() or "任务"
    n = 2
    while f"{base}({n})" in existing_names:
        n += 1
    return f"{base}({n})"


def assign_task_names(items: list[dict], existing_names: set[str]) -> dict[str, str]:
    """批量命名时预留后续原名，避免停止条件改绑到先生成的同名任务。"""
    originals = [
        item["name"].strip() if isinstance(item.get("name"), str) else ""
        for item in items
    ]
    occupied = existing_names.union(filter(None, originals))
    assigned: dict[str, str] = {}
    for i, (item, original) in enumerate(zip(items, originals), len(existing_names) + 1):
        if not original:
            while f"任务{i}" in occupied:
                i += 1
            name = f"任务{i}"
        elif original in existing_names or original in assigned:
            name = deduplicate_task_name(original, occupied, force_increment=True)
        else:
            name = original
        item["name"] = name
        occupied.add(name)
        if original:
            assigned.setdefault(original, name)
    return assigned


class NoWheelComboBox(QComboBox):
    """滚轮事件交给父级滚动区域处理，避免滚动页面时误改选项。"""

    def wheelEvent(self, event) -> None:
        event.ignore()


class NoWheelSlider(QSlider):
    """滚轮事件交给父级滚动区域处理，避免滚动页面时误改滑块数值。"""

    def wheelEvent(self, event) -> None:
        event.ignore()


class DefaultIntValidator(QIntValidator):
    """带默认兜底回填的整数校验器 (FEAT-06)."""

    def __init__(self, bottom: int, top: int, default: int, parent=None):
        super().__init__(bottom, top, parent)
        self._default = default

    def fixup(self, input_str: str) -> str:
        s = input_str.strip()
        if not s or s in ("-", "+"):
            return str(self._default)
        try:
            val = int(s)
            if val < self.bottom() or val > self.top():
                return str(self._default)
            return str(val)
        except ValueError:
            return str(self._default)


# 模块级计数器，保证所有卡片 objectName 全局唯一
_card_counters: dict[str, int] = {}


def make_card(
    title_text: str,
    *,
    prefix: str = "settings_card",
    frame_cls: type[QFrame] = QFrame,
    min_header_zero: bool = False,
) -> tuple[QFrame, QVBoxLayout]:
    """创建带统一阴影与边框的分组卡片（供设置页、停止条件页、远程监控页与数据看板共用）。"""
    _card_counters[prefix] = _card_counters.get(prefix, 0) + 1
    card_id = f"{prefix}_{_card_counters[prefix]}"

    card = frame_cls()
    card.setObjectName(card_id)
    card.setStyleSheet(f"""
        #{card_id} {{
            background: {CLR_CARD_BG};
            border: 1px solid {CLR_CARD_BORDER};
            border-radius: 10px;
        }}
    """)
    shadow = QGraphicsDropShadowEffect()
    shadow.setBlurRadius(12)
    shadow.setOffset(0, 2)
    shadow.setColor(QColor(33, 150, 243, 30))
    card.setGraphicsEffect(shadow)

    card_layout = QVBoxLayout(card)
    card_layout.setContentsMargins(12, 8, 12, 10)
    card_layout.setSpacing(6)

    header = QLabel(title_text)
    if min_header_zero:
        header.setMinimumWidth(0)
        header.setStyleSheet(
            f"QLabel {{ font-size: 13px; font-weight: bold; color: {CLR_TEXT_MAIN}; }}"
        )
    else:
        header.setStyleSheet(
            f"font-size: 13px; font-weight: bold; color: {CLR_TEXT_MAIN};"
        )
    card_layout.addWidget(header)

    return card, card_layout


def make_settings_card(title_text: str) -> tuple[QFrame, QVBoxLayout]:
    """创建带阴影的设置分组卡片。供 StopConditionsPage、SettingsPage 和 RemoteMonitorPage 共用。"""
    return make_card(title_text, prefix="settings_card")


def capture_screen_region_image(
    main_win,
    prompt: str,
    filename_prefix: str,
    save_dir: str,
) -> str | None:
    """
    通过全屏框选器截取屏幕区域并原子保存为 PNG 模板图。
    返回保存路径，取消或失败时返回 None。
    """
    state = (
        main_win.prepare_selection_mode()
        if main_win and hasattr(main_win, "prepare_selection_mode")
        else None
    )
    if state is None:
        return None
    img = None
    try:
        result, cropped = overlay_selector.get_region_with_image(prompt=prompt)
        if result is not None:
            if cropped is not None:
                img = cropped
            else:
                QApplication.processEvents()
                time.sleep(0.05)
                x, y, w, h = result
                try:
                    with mss.mss() as sct:
                        monitor = {"top": y, "left": x, "width": w, "height": h}
                        img = image_engine.screenshot_to_bgr(sct.grab(monitor))
                except Exception as e:
                    logger.error(f"截图捕获失败: {e}")
    finally:
        if main_win and state and hasattr(main_win, "restore_after_selection"):
            main_win.restore_after_selection(state)

    if img is None:
        return None

    try:
        success, encoded = cv2.imencode(".png", img)
        if not success:
            logger.error("截图编码失败")
            return None
        data = encoded.tobytes()
        timestamp = int(time.time() * 1000)
        while True:
            save_path = os.path.join(save_dir, f"{filename_prefix}_{timestamp}.png")
            try:
                _write_bytes_atomic(save_path, data, replace=False)
                return save_path
            except FileExistsError:
                if not os.path.lexists(save_path):
                    raise
                # 保留可被迁移逻辑识别的时间戳文件名，不覆盖已有模板。
                timestamp += 1
    except Exception as e:
        logger.error(f"保存截图失败: {e}")
        return None
