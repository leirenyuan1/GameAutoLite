"""
模块二: 图像引擎 (image_engine.py)
===============================
功能: 封装屏幕截图与 OpenCV 模板匹配, 供主引擎与后台线程调用.
支持基于线程本地存储 (TLS) 的 mss 句柄复用与释放机制, 避免多线程句柄冲突与频繁创建销毁.

对外接口:
  - screenshot_to_bgr(sct_img) -> numpy.ndarray  # 将 mss 截图转换为独立 BGR 数组
  - take_screenshot() -> numpy.ndarray       # 截全屏, 返回 BGR 数组 (带重建重试与 fallback)
  - close_thread_sct() -> None               # 显式释放当前线程本地 mss 实例与 GDI 资源
  - load_template(image_path) -> numpy.ndarray | None  # 加载模板图
  - find_best_match(screenshot, template, search_region=None) -> (x,y,w,h,score) | None # 无阈值最佳匹配
  - find_template_with_score(screenshot, template, threshold, search_region=None) -> (x,y,w,h,score) | None
  - find_template(screenshot, template, threshold) -> (x,y,w,h) | None  # 模板匹配
"""

import logging
import math
import threading

import cv2
import numpy as np
import mss

logger = logging.getLogger(__name__)

_tls = threading.local()


def _get_thread_sct() -> mss.mss:
    """获取当前线程绑定的 mss 实例, 若不存在则初始化."""
    sct = getattr(_tls, "sct", None)
    if sct is None:
        sct = mss.mss()
        _tls.sct = sct
    return sct


def close_thread_sct() -> None:
    """显式释放当前线程绑定的 mss 实例与 GDI 资源 (FEAT-05)."""
    sct = getattr(_tls, "sct", None)
    if sct is not None:
        try:
            sct.close()
        except Exception:
            pass
        _tls.sct = None


def screenshot_to_bgr(sct_img) -> np.ndarray:
    """优先借用 mss 的原始 BGRA 缓冲区，仅在颜色转换时分配独立的 BGR 图像。"""
    pixels = getattr(sct_img, "raw", None)
    if pixels is None:
        # 兼容只提供 bgra 的截图对象，避免在有 raw 时也求值并复制整帧。
        pixels = sct_img.bgra
    bgra = np.frombuffer(pixels, dtype=np.uint8).reshape(sct_img.height, sct_img.width, 4)
    return cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)


def take_screenshot() -> np.ndarray:
    """
    使用 mss 截取主屏, 返回 BGR 格式的 numpy 数组.
    基于 TLS 缓存复用 mss 实例; 若捕获异常, 自动关闭句柄并重建重试一次;
    若重试仍然失败, 则安全回退至 PIL.ImageGrab.grab() 兜底 (FEAT-05).
    """
    def _grab() -> np.ndarray:
        sct = _get_thread_sct()
        # mss 第 0 项是整个虚拟桌面。与框选器和 Win32 坐标原点一致，优先取主屏。
        monitors = sct.monitors
        monitor = next(
            (m for m in monitors[1:] if m.get("left") == 0 and m.get("top") == 0),
            monitors[1],
        )
        return screenshot_to_bgr(sct.grab(monitor))

    try:
        return _grab()
    except Exception as e:
        logger.warning(f"mss 截图初次失败, 尝试重建句柄重试: {e}")
        close_thread_sct()
        try:
            return _grab()
        except Exception as e2:
            close_thread_sct()
            logger.warning(f"mss 重建重试仍失败, 降级至 PIL.ImageGrab: {e2}")
            try:
                from PIL import ImageGrab
                pil_img = ImageGrab.grab()
                img = np.array(pil_img)
                img = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
                return np.ascontiguousarray(img)
            except Exception as e3:
                logger.error(f"PIL.ImageGrab fallback 也失败了: {e3}")
                raise RuntimeError("无法截取屏幕: mss 和 PIL.ImageGrab 均失败") from e3


def load_template(image_path: str) -> np.ndarray | None:
    """
    从路径加载模板图, 转为 BGR 格式.
    使用 np.fromfile + cv2.imdecode 绕开 cv2.imread 不支持中文路径的问题.
    加载失败时返回 None, 打印错误信息, 不抛出异常.
    """
    try:
        data = np.fromfile(image_path, dtype=np.uint8)
        if data.size == 0:
            logger.error(f"无法加载模板图片(文件为空或不存在): {image_path}")
            return None
        img = cv2.imdecode(data, cv2.IMREAD_COLOR)
        if img is None:
            logger.error(f"无法解码模板图片: {image_path}")
            return None
        return img
    except Exception as e:
        logger.error(f"加载模板图片异常: {image_path}, {e}")
        return None


def _is_solid_uint8(template: np.ndarray) -> bool:
    """只接受每个像素完全相同的 uint8 图像；不同颜色通道的值可以不同。"""
    if template.dtype != np.uint8 or not template.size:
        return False
    h, w = template.shape[:2]
    if not np.array_equal(template[0, 0], template[h // 2, w // 2]):
        return False
    # 先检查首行相邻像素，再检查相邻整行。切片均为视图，无需展开或复制整张模板。
    if w > 1 and cv2.norm(template[:1, 1:], template[:1, :-1], cv2.NORM_INF) != 0:
        return False
    return h == 1 or cv2.norm(template[1:], template[:-1], cv2.NORM_INF) == 0


def template_search_bounds(
    image_size: tuple[int, int],
    template: np.ndarray,
    search_region: tuple[int, int, int, int] | list[int] | None = None,
) -> tuple[int, int, int, int] | None:
    """按图像宽高裁剪搜索范围，返回可容纳模板的切片边界 (左、上、右、下)。"""
    width, height = image_size
    left, top, right, bottom = 0, 0, width, height
    if search_region is not None:
        try:
            x, y, w, h = search_region
            if any(isinstance(v, bool) for v in (x, y, w, h)):
                return None
            # 先转为原生整数，避免字符串拼接和窄整数溢出。
            x, y, w, h = map(int, (x, y, w, h))
        except (TypeError, ValueError, OverflowError):
            return None
        left, top = max(0, x), max(0, y)
        right, bottom = min(width, x + w), min(height, y + h)
    th, tw = template.shape[:2]
    if tw <= 0 or th <= 0 or right - left < tw or bottom - top < th:
        return None
    return left, top, right, bottom


def find_best_match(
    screenshot: np.ndarray,
    template: np.ndarray,
    search_region: tuple[int, int, int, int] | None = None,
) -> tuple[int, int, int, int, float] | None:
    """
    支持限定 search_region 的全图最高分无阈值匹配接口 (FEAT-02, FEAT-04).
    若指定 search_region (x, y, w, h)，将在截图切片内匹配，但返回值始终加上 (offset_x, offset_y)，
    确保返回的 (x, y, w, h, score) 始终为全屏绝对物理像素坐标.
    若模板图尺寸大于搜索区域或全屏截图, 返回 None.
    """
    if template is None or screenshot is None:
        return None

    img_h, img_w = screenshot.shape[:2]
    bounds = template_search_bounds((img_w, img_h), template, search_region)
    if bounds is None:
        return None
    offset_x, offset_y, right, bottom = bounds
    crop = screenshot[offset_y:bottom, offset_x:right] if search_region is not None else screenshot
    th, tw = template.shape[:2]

    try:
        if _is_solid_uint8(template):
            # 纯色模板的相关系数分母为零，改用最小平方差定位。
            result = cv2.matchTemplate(crop, template, cv2.TM_SQDIFF)
            _, _, (x, y), _ = cv2.minMaxLoc(result)
            # 响应图是 float32，可能把完全相同的图算成非零，或把微小差异舍为零。
            # 只在最低点上按实际像素重算平方差之和，逐像素相同才得到满分。
            candidate = crop[y:y + th, x:x + tw]
            min_sqdiff = cv2.norm(candidate, template, cv2.NORM_L2SQR)
            score = max(0.0, 1.0 - math.sqrt(min_sqdiff / template.size) / 255.0)
            return (x + offset_x, y + offset_y, tw, th, score)

        result = cv2.matchTemplate(crop, template, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(result)
        score = max(0.0, min(1.0, float(max_val))) if np.isfinite(max_val) else 0.0
        return (max_loc[0] + offset_x, max_loc[1] + offset_y, tw, th, score)
    except Exception as e:
        logger.error(f"模板匹配过程出错: {e}")
        return None


def find_template_with_score(
    screenshot: np.ndarray,
    template: np.ndarray,
    threshold: float = 0.8,
    search_region: tuple[int, int, int, int] | None = None,
) -> tuple[int, int, int, int, float] | None:
    """支持 search_region 的模板匹配，保持全代码库单一数据源 (FEAT-02, FEAT-04)."""
    res = find_best_match(screenshot, template, search_region=search_region)
    if res and res[4] >= threshold:
        return res
    return None


def find_template(
    screenshot: np.ndarray,
    template: np.ndarray,
    threshold: float = 0.8,
) -> tuple[int, int, int, int] | None:
    """
    复用统一的模板匹配与评分规则。
    若最高匹配分数 >= threshold, 返回匹配区域 (x, y, w, h). 否则返回 None.
    """
    res = find_template_with_score(screenshot, template, threshold)
    if res:
        return res[:4]
    return None

