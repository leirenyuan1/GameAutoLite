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
from contextlib import contextmanager

logger = logging.getLogger(__name__)

if getattr(sys, "frozen", False):
    _app_dir = os.path.dirname(os.path.abspath(sys.executable))
else:
    _app_dir = os.path.dirname(os.path.abspath(__file__))

CONFIG_FILE = os.path.join(_app_dir, "config.json")
SCREENSHOTS_DIR = os.path.join(_app_dir, "screenshots")
_ATOMIC_REPLACE_LOCK = threading.Lock()


def _make_unique_tmp_path(abs_path: str) -> str:
    """同目录短随机名，避免在过长的目标文件名后继续追加后缀。"""
    return os.path.join(os.path.dirname(abs_path), f".gal-{secrets.token_hex(8)}.tmp")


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


@contextmanager
def _atomic_output(dest_path: str, *, binary: bool = False, replace: bool = True):
    """独占创建临时文件，写完再发布。归档新图时禁止覆盖并发创建的同名文件。"""
    abs_path = os.path.abspath(dest_path)
    os.makedirs(os.path.dirname(abs_path), exist_ok=True)
    tmp_path = _make_unique_tmp_path(abs_path)
    stream = open(tmp_path, "xb" if binary else "x", encoding=None if binary else "utf-8")
    cleanup = True
    try:
        with stream:
            yield stream
        if replace:
            _replace_file_atomic(tmp_path, abs_path)
            cleanup = False
        elif os.name == "nt":
            os.rename(tmp_path, abs_path)  # Windows 目标已存在时拒绝覆盖
            cleanup = False
        else:
            os.link(tmp_path, abs_path)  # POSIX rename 会覆盖旧文件
    finally:
        try:
            if cleanup:
                os.remove(tmp_path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.warning(f"清理临时文件失败 ({tmp_path}): {exc}")


def _write_bytes_atomic(dest_path: str, data: bytes, *, replace: bool = True) -> None:
    """原子写入二进制文件，避免写入中断留下坏图。"""
    with _atomic_output(dest_path, binary=True, replace=replace) as out_f:
        out_f.write(data)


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


def store_image_bytes(
    raw_filename: str,
    img_bytes: bytes,
    default_stem: str = "task_img",
    target_dir: str | None = None,
) -> str:
    """只复用内容相同的文件。目录或不同内容占位时，在哈希前加编号另存。"""
    if not img_bytes:
        raise ValueError("图片内容为空。")
    filename = _build_hashed_filename(raw_filename, img_bytes, default_stem)
    stem, ext = os.path.splitext(filename)
    prefix, hash8 = stem.rsplit("_", 1)
    index = 1
    while True:
        path = os.path.join(target_dir or SCREENSHOTS_DIR, filename)
        if not os.path.lexists(path):
            try:
                _write_bytes_atomic(path, img_bytes, replace=False)
                return path
            except FileExistsError:
                if not os.path.lexists(path):
                    raise
        if os.path.isfile(path):
            with open(path, "rb") as existing:
                if existing.read(len(img_bytes) + 1) == img_bytes:
                    return path
        index += 1
        suffix = f"_{index}"
        filename = f"{prefix[:80 - len(suffix)]}{suffix}_{hash8}{ext}"


def archive_local_image(
    src_path: str,
    default_stem: str = "upload_img",
    target_dir: str | None = None,
) -> str:
    """将用户上传的本地图片按内容哈希归档至 screenshots/，异常时回退原路径."""
    if not isinstance(src_path, str) or not src_path.strip() or not os.path.isfile(src_path):
        return src_path
    try:
        with open(src_path, "rb") as img_f:
            img_bytes = img_f.read()
        return store_image_bytes(src_path, img_bytes, default_stem, target_dir)
    except Exception as e:
        logger.warning(f"归档本地图片失败，回退使用原路径 ({src_path}): {e}")
        return src_path


def _local_archive_path(path: str) -> str:
    """升级后优先使用一同迁移的归档图。外部路径、冲突或无法确认的旧图保持原样。"""
    folder, filename = os.path.split(path)
    if os.path.basename(folder).lower() != "screenshots":
        return path
    candidate = os.path.join(SCREENSHOTS_DIR, filename)
    if os.path.normcase(path) == os.path.normcase(candidate) or not os.path.isfile(candidate):
        return path
    try:
        if os.path.isfile(path):
            # 保留仍然有效且内容不同的原图，不能只靠文件名重新绑定。
            with open(candidate, "rb") as local, open(path, "rb") as original:
                return candidate if local.read() == original.read() else path
        if re.fullmatch(r"(?:stop_)?capture_\d{13}\.png", filename):
            return candidate
        suffix = re.search(r"_([0-9a-f]{8})\.[a-z0-9]{1,10}$", filename, re.I)
        if suffix:
            with open(candidate, "rb") as local:
                if hashlib.sha256(local.read()).hexdigest()[:8] == suffix[1].lower():
                    return candidate
    except OSError as exc:
        logger.warning("核对迁移图片失败，保留原路径 (%s): %s", path, exc)
    return path


def _resolve_config_images(data: dict) -> None:
    tasks = data.get("tasks")
    entries = list(tasks) if isinstance(tasks, list) else []
    settings = data.get("settings")
    sc = settings.get("stop_conditions") if isinstance(settings, dict) else None
    if isinstance(sc, dict):
        entries.append(sc.get("image_match_stop"))
    resolved = {}
    for entry in entries:
        path = entry.get("image_path") if isinstance(entry, dict) else None
        if isinstance(path, str) and path:
            if path not in resolved:
                resolved[path] = _local_archive_path(path)
            entry["image_path"] = resolved[path]


def valid_stop_conditions(sc: object) -> bool:
    """旧配置可以缺少停止条件，但不能把结构损坏的条件当作空设置写回。"""
    return sc is None or (isinstance(sc, dict) and all(
        key not in sc or isinstance(sc[key], dict)
        for key in ("task_exec_count", "run_time_limit", "image_match_stop", "no_match_timeout")
    ))


def save_config(settings: dict, tasks: list[dict]) -> bool:
    """将全局设置和任务列表写入 config.json（原子写入，防崩溃写坏文件），返回是否成功."""
    data = {"settings": settings, "tasks": tasks}
    try:
        with _atomic_output(CONFIG_FILE) as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return True
    except Exception as e:
        logger.error(f"保存配置失败: {e}")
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
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("配置文件根节点不是字典对象")
        _resolve_config_images(data)
        return data, None, False
    except FileNotFoundError:
        # exists() 也会把权限错误报告为 False，只有实际打开时确认缺失才允许新建。
        return None, None, False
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
        if isinstance(img_path, str) and img_path and os.path.isfile(img_path):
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

    if isinstance(stop_image_path, str) and stop_image_path and os.path.isfile(stop_image_path):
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
    with _atomic_output(path) as f:
        json.dump(export_obj, f, ensure_ascii=False, indent=2)


def parse_scheme_file(path: str) -> tuple[list[dict], dict | None, str, str]:
    """
    解析 .galt 文件，返回：
      (tasks_data, stop_conditions, stop_image_filename, stop_image_data)
    解析失败抛出异常，由调用方捕获并弹错误对话框。
    """
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    if isinstance(data, dict):
        if data.get("format") == "GameAutoLite browser demo":
            raise ValueError("该文件是网页体验版的演示备份，与桌面端 .galt 方案文件不互通。")
        tasks_data = data.get("tasks", [])
        if not isinstance(tasks_data, list):
            raise ValueError("方案文件格式无效：tasks 字段不是列表。")
        stop_image_filename = data.get("stop_image_filename", "")
        stop_image_data = data.get("stop_image_data", "")
        stop_conditions = data.get("stop_conditions")
        if not valid_stop_conditions(stop_conditions):
            raise ValueError("方案文件中的停止条件格式无效，请检查原方案或重新导出。")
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
            item["image_path"] = store_image_bytes(img_filename, base64.b64decode(img_data))
            return item
        except Exception as e:
            logger.error(f"从方案还原图片失败: {e}")

    # 若无 base64 或解析失败，回退尝试原本地路径
    if img_path and os.path.isfile(img_path):
        return item

    # 最后尝试同名文件兜底
    if img_filename:
        restored_path = os.path.join(SCREENSHOTS_DIR, os.path.basename(img_filename))
        if os.path.isfile(restored_path):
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
            return store_image_bytes(stop_image_filename, base64.b64decode(stop_image_data), "stop_capture")
        except Exception as e:
            logger.error(f"从方案还原停止条件图片失败: {e}")

    if stop_image_filename:
        restored_path = os.path.join(SCREENSHOTS_DIR, os.path.basename(stop_image_filename))
        if os.path.isfile(restored_path):
            return restored_path

    # 导入文件无图或还原失败 → 沿用当前有效图片
    if current_stop_image_path and os.path.isfile(current_stop_image_path):
        return current_stop_image_path

    return None
