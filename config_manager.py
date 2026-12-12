"""
配置持久化与方案导入导出 (config_manager.py)
"""

import base64
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import sys
import threading
import time

logger = logging.getLogger(__name__)

if getattr(sys, "frozen", False):
    _app_dir = os.path.dirname(os.path.abspath(sys.executable))
else:
    _app_dir = os.path.dirname(os.path.abspath(__file__))

CONFIG_FILE = os.path.join(_app_dir, "config.json")
SCREENSHOTS_DIR = os.path.join(_app_dir, "screenshots")
_ATOMIC_REPLACE_LOCK = threading.Lock()


def _make_unique_tmp_path(abs_path: str) -> str:
    """在同一目录下生成带进程、线程与随机后缀的临时文件路径，避免并发写冲突."""
    return f"{abs_path}.{os.getpid()}_{threading.get_ident()}_{secrets.token_hex(4)}.tmp"


def _replace_file_atomic(tmp_path: str, dest_path: str) -> None:
    """串行化进程内 os.replace 并对 Windows 瞬时句柄占用做极短退避重试."""
    delays = (0.01, 0.02, 0.04)
    with _ATOMIC_REPLACE_LOCK:
        for attempt in range(len(delays) + 1):
            try:
                os.replace(tmp_path, dest_path)
                return
            except PermissionError:
                if attempt >= len(delays):
                    raise
                time.sleep(delays[attempt])


def _write_bytes_atomic(dest_path: str, data: bytes) -> None:
    """以唯一临时文件 + os.replace 原子写入二进制文件，防止写入中断残留坏图或并发冲突."""
    abs_path = os.path.abspath(dest_path)
    os.makedirs(os.path.dirname(abs_path) or ".", exist_ok=True)
    tmp_path = _make_unique_tmp_path(abs_path)
    try:
        with open(tmp_path, "wb") as out_f:
            out_f.write(data)
        _replace_file_atomic(tmp_path, abs_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass
        raise


def _build_hashed_filename(
    raw_filename: str,
    img_bytes: bytes,
    default_stem: str = "task_img",
) -> str:
    """生成带单一内容哈希后缀的文件名，清理非法字符、剥离末尾重复 hash8 并限制长度."""
    clean_name = os.path.basename(raw_filename) if isinstance(raw_filename, str) and raw_filename.strip() else ""
    stem, ext = os.path.splitext(clean_name) if clean_name else (default_stem, ".png")
    if not ext or not re.fullmatch(r"\.[A-Za-z0-9]{1,10}", ext):
        ext = ".png"
    hash8 = hashlib.sha256(img_bytes).hexdigest()[:8]
    safe_stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", stem)
    clean_stem = re.sub(rf"(?:_{re.escape(hash8)})+$", "", safe_stem, flags=re.IGNORECASE).strip("._ ")
    if not clean_stem:
        clean_stem = default_stem
    clean_stem = clean_stem[:80]
    return f"{clean_stem}_{hash8}{ext}"


def archive_local_image(
    src_path: str,
    default_stem: str = "upload_img",
    target_dir: str | None = None,
) -> str:
    """将用户上传的本地图片按内容哈希归档至 screenshots/，异常时回退原路径."""
    if not isinstance(src_path, str) or not src_path.strip() or not os.path.exists(src_path):
        return src_path
    dest_dir = target_dir or SCREENSHOTS_DIR
    try:
        with open(src_path, "rb") as img_f:
            img_bytes = img_f.read()
        target_filename = _build_hashed_filename(
            os.path.basename(src_path), img_bytes, default_stem=default_stem
        )
        dest_path = os.path.join(dest_dir, target_filename)
        if os.path.abspath(src_path) == os.path.abspath(dest_path):
            return dest_path
        if not os.path.exists(dest_path):
            _write_bytes_atomic(dest_path, img_bytes)
        return dest_path
    except Exception as e:
        logger.warning(f"归档本地图片失败，回退使用原路径 ({src_path}): {e}")
        return src_path


def save_config(settings: dict, tasks: list[dict]) -> bool:
    """将全局设置和任务列表写入 config.json（原子写入，防崩溃写坏文件），返回是否成功."""
    data = {"settings": settings, "tasks": tasks}
    abs_cfg = os.path.abspath(CONFIG_FILE)
    tmp_path = _make_unique_tmp_path(abs_cfg)
    try:
        os.makedirs(os.path.dirname(abs_cfg) or ".", exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        _replace_file_atomic(tmp_path, abs_cfg)  # Windows 同卷下原子替换
        return True
    except Exception as e:
        logger.error(f"保存配置失败: {e}")
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass
        return False


def _backup_corrupt_config() -> str | None:
    """将损坏的配置文件复制备份为 .corrupt.<timestamp>.bak，返回备份路径或 None."""
    try:
        ts = f"{time.strftime('%Y%m%d_%H%M%S')}_{int(time.time() * 1000) % 1000:03d}"
        bak_path = f"{CONFIG_FILE}.corrupt.{ts}.bak"
        idx = 1
        while os.path.exists(bak_path):
            bak_path = f"{CONFIG_FILE}.corrupt.{ts}_{idx}.bak"
            idx += 1
        shutil.copy2(CONFIG_FILE, bak_path)
        return bak_path
    except Exception as e:
        logger.error(f"备份损坏配置文件失败: {e}")
        return None


def load_config_status() -> tuple[dict | None, str | None, bool]:
    """
    从 config.json 读取配置，返回 (data_dict, warning_msg, protect_existing)。
    当文件存在但因 IO 占用/权限异常无法读取，或损坏后备份也失败时，protect_existing=True，
    通知调用方禁止在本次会话中自动覆盖磁盘上的原配置文件。
    """
    if not os.path.exists(CONFIG_FILE):
        return None, None, False
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("配置文件根节点不是字典对象")
        return data, None, False
    except OSError as e:
        logger.error(f"读取配置文件 IO 异常: {e}")
        return (
            None,
            f"无法读取配置文件（{e}），已临时使用默认配置并暂停自动保存以保护原文件，请检查文件权限或是否被其他程序占用。",
            True,
        )
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as e:
        logger.error(f"加载配置失败: {e}")
        bak_path = _backup_corrupt_config()
        if bak_path:
            return None, f"配置文件已损坏（{e}），原文件已自动备份至：\n{bak_path}", False
        return (
            None,
            f"配置文件已损坏（{e}），且自动备份失败，已临时使用默认配置并暂停自动保存以保护原文件。",
            True,
        )


def load_config_result() -> tuple[dict | None, str | None]:
    """
    从 config.json 读取配置，返回 (data_dict, warning_msg)。
    文件不存在返回 (None, None)；解析失败或根节点非字典时备份损坏文件并返回 (None, 告警文案)。
    """
    data, warn, _ = load_config_status()
    return data, warn


def load_config() -> dict | None:
    """
    从 config.json 读取配置，返回原始 dict。
    文件不存在或解析失败返回 None（调用方负责处理默认值）。
    """
    data, _ = load_config_result()
    return data


def export_scheme(
    task_cards_data: list[dict],
    stop_conditions: dict,
    stop_image_path: str | None,
) -> dict:
    """
    将任务卡片数据 + 停止条件 + 停止图片序列化为可写入 .galt 文件的 dict。
    调用方负责弹文件对话框和写磁盘。
    """
    data = []
    for task_data in task_cards_data:
        task_data = dict(task_data)  # 浅拷贝，不污染调用方传入的原始 dict
        img_path = task_data.pop("image_path", "")
        if img_path and os.path.exists(img_path):
            task_data["image_filename"] = os.path.basename(img_path)
            try:
                with open(img_path, "rb") as img_f:
                    task_data["image_data"] = base64.b64encode(
                        img_f.read()
                    ).decode("utf-8")
            except Exception:
                pass
        data.append(task_data)

    export_obj: dict = {"tasks": data}

    sc = dict(stop_conditions)
    if isinstance(sc.get("image_match_stop"), dict):
        sc["image_match_stop"] = {
            k: v for k, v in sc["image_match_stop"].items() if k != "image_path"
        }
    export_obj["stop_conditions"] = sc

    if stop_image_path and os.path.exists(stop_image_path):
        export_obj["stop_image_filename"] = os.path.basename(stop_image_path)
        try:
            with open(stop_image_path, "rb") as img_f:
                export_obj["stop_image_data"] = base64.b64encode(
                    img_f.read()
                ).decode("utf-8")
        except Exception:
            pass

    return export_obj


def write_scheme_file(path: str, export_obj: dict) -> None:
    """将 export_obj 原子写入磁盘。自动创建目标目录（如不存在）."""
    abs_path = os.path.abspath(path)
    os.makedirs(os.path.dirname(abs_path) or ".", exist_ok=True)
    tmp_path = abs_path + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(export_obj, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, abs_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass
        raise


def parse_scheme_file(path: str) -> tuple[list[dict], dict | None, str, str]:
    """
    解析 .galt 文件，返回：
      (tasks_data, stop_conditions, stop_image_filename, stop_image_data)
    解析失败抛出异常，由调用方捕获并弹错误对话框。
    """
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    if isinstance(data, dict):
        tasks_data = data.get("tasks", [])
        stop_image_filename = data.get("stop_image_filename", "")
        stop_image_data = data.get("stop_image_data", "")
        stop_conditions = data.get("stop_conditions")
    elif isinstance(data, list) and all(isinstance(i, dict) for i in data):
        tasks_data = data
        stop_image_filename = ""
        stop_image_data = ""
        stop_conditions = None
    else:
        raise ValueError("文件格式不正确，需要是有效的方案文件。")

    return tasks_data, stop_conditions, stop_image_filename, stop_image_data


def restore_task_image(item: dict) -> dict:
    """
    检查单条任务配置里的图片路径是否有效，优先使用方案包内嵌数据：
      1. base64 解码还原并以 {stem}_{hash8}.png 存储（消除同名老图错绑 BUG-08）；
      2. 原路径有效直接使用（回退兼容）；
      3. screenshots/ 目录下寻找同名文件兜底。
    返回修改后的 item（原地修改并返回）。
    """
    img_filename = item.get("image_filename", "")
    if not isinstance(img_filename, str):
        img_filename = ""
        item["image_filename"] = img_filename
    img_data = item.get("image_data", "")
    if not isinstance(img_data, str):
        img_data = ""
        item["image_data"] = img_data
    img_path = item.get("image_path", "")
    if not isinstance(img_path, str):
        img_path = ""
        item["image_path"] = img_path

    if img_data:
        try:
            img_bytes = base64.b64decode(img_data)
            target_filename = _build_hashed_filename(
                img_filename, img_bytes, default_stem="task_img"
            )
            restored_path = os.path.join(SCREENSHOTS_DIR, target_filename)
            if not os.path.exists(restored_path):
                _write_bytes_atomic(restored_path, img_bytes)
            item["image_path"] = restored_path
            return item
        except Exception as e:
            logger.error(f"从方案还原图片失败: {e}")

    # 若无 base64 或解析失败，回退尝试原本地路径
    if img_path and os.path.exists(img_path):
        return item

    # 最后尝试同名文件兜底
    if img_filename:
        restored_path = os.path.join(SCREENSHOTS_DIR, os.path.basename(img_filename))
        if os.path.exists(restored_path):
            item["image_path"] = restored_path
            return item

    return item


def restore_stop_image(
    stop_image_filename: str,
    stop_image_data: str,
    current_stop_image_path: str | None,
) -> str | None:
    """
    优先还原导入文件中的停止图片（带 hash8 命名防错绑）；失败时 fallback 当前图片，返回有效路径或 None。
    """
    if not isinstance(stop_image_filename, str):
        stop_image_filename = ""
    if not isinstance(stop_image_data, str):
        stop_image_data = ""
    if not isinstance(current_stop_image_path, str):
        current_stop_image_path = None

    if stop_image_data:
        try:
            img_bytes = base64.b64decode(stop_image_data)
            target_filename = _build_hashed_filename(
                stop_image_filename, img_bytes, default_stem="stop_capture"
            )
            restored_path = os.path.join(SCREENSHOTS_DIR, target_filename)
            if not os.path.exists(restored_path):
                _write_bytes_atomic(restored_path, img_bytes)
            return restored_path
        except Exception as e:
            logger.error(f"从方案还原停止条件图片失败: {e}")

    if stop_image_filename:
        restored_path = os.path.join(SCREENSHOTS_DIR, os.path.basename(stop_image_filename))
        if os.path.exists(restored_path):
            return restored_path

    # 导入文件无图或还原失败 → 沿用当前有效图片
    if current_stop_image_path and os.path.exists(current_stop_image_path):
        return current_stop_image_path

    return None
