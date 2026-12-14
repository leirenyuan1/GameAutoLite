from __future__ import annotations
from typing import TYPE_CHECKING

import base64
import copy
import re
import time

import cv2
import numpy as np
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox

from config_manager import (
    export_scheme, write_scheme_file, parse_scheme_file,
    restore_task_image, restore_stop_image, store_image_bytes,
)
from pages.utils import assign_task_names, config_bool
from styles.colors import (
    CLR_CARD_BG, CLR_CARD_BORDER, CLR_TEXT_MAIN, CLR_BTN_PRIMARY,
)

if TYPE_CHECKING:
    from main_window import MainWindow


def styled_msgbox(main_win: MainWindow) -> QMessageBox:
    """创建置顶且采用项目统一配色的提示框。"""
    msg = QMessageBox(main_win)
    msg.setWindowFlags(msg.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
    msg.setStyleSheet(f"""
        QMessageBox {{ background: {CLR_CARD_BG}; }}
        QMessageBox QLabel {{ color: {CLR_TEXT_MAIN}; font-size: 13px; }}
        QPushButton {{
            background: {CLR_CARD_BG}; border: 1px solid {CLR_CARD_BORDER};
            border-radius: 6px; padding: 6px 16px; font-size: 12px;
            color: {CLR_TEXT_MAIN}; min-width: 60px;
        }}
        QPushButton:hover {{ border-color: {CLR_BTN_PRIMARY}; color: {CLR_BTN_PRIMARY}; }}
    """)
    return msg


def exec_msgbox_centered(main_win: MainWindow, msg: QMessageBox) -> None:
    """显示消息框并在主屏幕居中。"""
    msg.adjustSize()
    screen = QApplication.screenAt(main_win.geometry().center()) or QApplication.primaryScreen()
    if screen is not None:
        geo = screen.availableGeometry()
        msg.move(geo.center().x() - msg.width() // 2, geo.center().y() - msg.height() // 2)
    try:
        msg.exec()
    finally:
        # 调用方还要同步读取 clickedButton()，回到事件循环后再释放。
        msg.deleteLater()


def export_scheme_dialog(main_win: MainWindow) -> None:
    """导出当前任务、停止条件及其图片为方案文件。"""
    if not main_win._task_cards:
        msg = styled_msgbox(main_win)
        msg.setWindowTitle("提示")
        msg.setText("当前没有任务可导出。")
        exec_msgbox_centered(main_win, msg)
        return

    if len(main_win._task_cards) == 1:
        raw_name = main_win._task_cards[0].name_edit.text().strip()
        safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", raw_name).strip(". ") or "方案"
        default_name = f"{safe_name}.galt"
    else:
        default_name = f"方案_{int(time.time())}.galt"
    path, _ = QFileDialog.getSaveFileName(
        main_win, "导出方案", default_name, "方案文件 (*.galt);;所有文件 (*)"
    )
    if not path:
        return

    task_data = [card.to_dict() for card in main_win._task_cards]
    stop_conditions = main_win._collect_stop_conditions()
    export_obj = export_scheme(task_data, stop_conditions, main_win._stop_image_path)

    missing_embed = 0
    for src_task, exp_task in zip(task_data, export_obj.get("tasks", [])):
        src_img = src_task.get("image_path")
        if isinstance(src_img, str) and src_img.strip() and not exp_task.get("image_data"):
            missing_embed += 1
    if (isinstance(main_win._stop_image_path, str) and main_win._stop_image_path.strip()
            and not export_obj.get("stop_image_data")):
        missing_embed += 1

    try:
        # 导出前按导入时的规则检查，防止写出无法还原的方案或覆盖已有的有效备份。
        for task in export_obj["tasks"]:
            _decode_embedded_image(task.get("image_data"), f"任务「{task['name']}」", exporting=True)
        _decode_embedded_image(export_obj.get("stop_image_data"), "停止条件", exporting=True)
        write_scheme_file(path, export_obj)
        msg = styled_msgbox(main_win)
        msg.setWindowTitle("导出成功")
        tip = f"方案已保存到:\n{path}"
        if missing_embed > 0:
            tip += f"\n\n注意：有 {missing_embed} 项图片文件缺失或无法读取，未内嵌到方案文件中。"
        msg.setText(tip)
        exec_msgbox_centered(main_win, msg)
    except Exception as exc:
        msg = styled_msgbox(main_win)
        msg.setWindowTitle("导出失败")
        msg.setText(f"保存文件时出错:\n{exc}")
        exec_msgbox_centered(main_win, msg)


def _import_message(main_win: MainWindow, text: str, title: str = "导入失败") -> None:
    msg = styled_msgbox(main_win)
    msg.setWindowTitle(title)
    msg.setText(text)
    exec_msgbox_centered(main_win, msg)


def _is_task_item(item: object) -> bool:
    """保留仅有名称、图片或旧版参数的任务，不让空对象或无关数据变成空白卡片。"""
    if not isinstance(item, dict):
        return False
    return any(isinstance(item.get(k), str) and item[k].strip() for k in (
        "name", "image_path", "image_filename", "image_data",
    )) or any(item.get(k) is not None for k in (
        "enabled", "threshold", "search_region", "region", "regions", "click_on_match",
        "multi_region", "click_count", "delay_min", "delay_max", "cooldown_min", "cooldown_max",
        "min_delay", "max_delay", "cooldown",
    ))


def _decode_embedded_image(value: object, label: str, *, exporting: bool = False) -> bytes | None:
    """兼容旧方案的缺图和分行 Base64，同时要求预览与识别都能解码。"""
    if value is None or (value == "" and not exporting):
        return None
    if isinstance(value, str):
        try:
            raw = base64.b64decode("".join(value.split()), validate=True)
            if (raw and not QImage.fromData(raw).isNull()
                    and cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR) is not None):
                return raw
        except (ValueError, cv2.error):
            pass
    if exporting:
        raise ValueError(f"{label}的图片已损坏，请重新上传或截图后再导出。")
    raise ValueError(f"{label}的内嵌图片已损坏，请重新导出方案。")


def _restore_images(items: list[dict], stop_filename: str, stop_data: str) -> str | None:
    # 先验证全部内嵌图再写入。仅未内嵌时允许沿用旧版按路径或文件名查找的逻辑。
    images = [_decode_embedded_image(t.get("image_data"), f"任务「{t['name']}」") for t in items]
    stop_bytes = _decode_embedded_image(stop_data, "停止条件")
    for item, raw in zip(items, images):
        if raw is None:
            restore_task_image(item)
        else:
            item["image_path"] = store_image_bytes(item.get("image_filename", ""), raw)
    if stop_bytes is not None:
        return store_image_bytes(stop_filename, stop_bytes, "stop_capture")
    return restore_stop_image(stop_filename, "", None) if stop_filename else None


def _add_task_batch(main_win: MainWindow, items: list[dict]) -> None:
    for item in items:
        main_win._add_task(item, refresh_combo=False)
    main_win._refresh_move_buttons()
    main_win._refresh_stop_task_combo()


def import_scheme_dialog(main_win: MainWindow) -> None:
    """先验证方案，界面和配置均成功更新后才完成导入。"""
    if main_win._config_save_blocked:
        _import_message(main_win, "当前配置受保护，无法保存导入结果。请解决配置读取问题并重启后再试。")
        return
    path, _ = QFileDialog.getOpenFileName(
        main_win, "导入方案", "", "方案文件 (*.galt);;所有文件 (*)"
    )
    if not path:
        return

    try:
        tasks_data, imported_stop_conditions, stop_image_filename, stop_image_data = parse_scheme_file(path)
    except Exception as exc:
        _import_message(main_win, f"无法读取文件:\n{exc}")
        return

    valid_raw_items = [item for item in tasks_data if _is_task_item(item)]
    skipped_invalid = len(tasks_data) - len(valid_raw_items)
    if not valid_raw_items:
        _import_message(main_win, "方案文件中没有有效的任务条目。")
        return

    msg = styled_msgbox(main_win)
    msg.setWindowTitle("导入方案")
    msg.setText("请选择导入方式：")
    if skipped_invalid:
        msg.setInformativeText(f"含 {skipped_invalid} 条无效任务，已禁用替换。选择新增只会追加有效任务。")
    else:
        msg.setInformativeText("替换：清空当前任务后导入\n新增：追加到当前任务末尾")
    btn_replace = msg.addButton("替换", QMessageBox.ButtonRole.AcceptRole)
    btn_replace.setEnabled(not skipped_invalid)
    btn_append = msg.addButton("新增", QMessageBox.ButtonRole.ActionRole)
    msg.addButton("取消", QMessageBox.ButtonRole.RejectRole)
    exec_msgbox_centered(main_win, msg)
    clicked = msg.clickedButton()
    if clicked not in (btn_replace, btn_append) or (clicked == btn_replace and skipped_invalid):
        return

    is_replace = clicked == btn_replace
    apply_stop_conditions = is_replace

    if (clicked == btn_append and isinstance(imported_stop_conditions, dict)
            and config_bool(imported_stop_conditions.get("enabled"))):
        msg_sc = styled_msgbox(main_win)
        msg_sc.setWindowTitle("导入停止条件")
        msg_sc.setText("新增方案包含停止条件，是否覆盖当前的停止条件？")
        msg_sc.setInformativeText(
            "是：将当前的停止条件替换为新增方案的停止条件\n"
            "否：保留当前的停止条件，不做改动"
        )
        btn_sc_yes = msg_sc.addButton("是", QMessageBox.ButtonRole.AcceptRole)
        btn_sc_no = msg_sc.addButton("否", QMessageBox.ButtonRole.NoRole)
        msg_sc.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        exec_msgbox_centered(main_win, msg_sc)
        if msg_sc.clickedButton() not in (btn_sc_yes, btn_sc_no):
            return
        apply_stop_conditions = msg_sc.clickedButton() == btn_sc_yes

    # ---- 阶段 1：清空前全量校验与内存预构建 ----
    existing_names: set[str] = (
        set() if is_replace
        else {card.name_edit.text().strip() for card in main_win._task_cards}
    )
    renamed_map = assign_task_names(valid_raw_items, existing_names)
    prepared_stop_sc = imported_stop_conditions if apply_stop_conditions else None
    missing_target = False
    if isinstance(prepared_stop_sc, dict):
        tc = prepared_stop_sc.get("task_exec_count")
        if isinstance(tc, dict):
            name = tc.get("task_name")
            target = renamed_map.get(name.strip()) if isinstance(name, str) else None
            tc["task_name"] = target or ""
            if not target:
                missing_target = config_bool(tc.get("enabled")) or bool(name)
                tc["enabled"] = False

    try:
        restored_stop_img = _restore_images(
            valid_raw_items,
            stop_image_filename if apply_stop_conditions else "",
            stop_image_data if apply_stop_conditions else "",
        )
    except Exception as exc:
        _import_message(main_win, f"无法还原方案图片，已保留原任务。\n{exc}")
        return

    # ---- 阶段 2：记录回滚快照，保存配置失败时同步恢复界面与内存 ----
    old_tasks_snapshot = [copy.deepcopy(card.to_dict()) for card in main_win._task_cards]
    old_stop_snapshot = copy.deepcopy(main_win._collect_stop_conditions())
    old_stop_image = main_win._stop_image_path
    old_stop_index = main_win.combo_stop_task.currentIndex()
    old_settings = main_win._global_settings.copy()

    try:
        if is_replace:
            main_win._clear_tasks_no_anim()
        _add_task_batch(main_win, valid_raw_items)
        if apply_stop_conditions:
            if missing_target:
                main_win.combo_stop_task.setCurrentIndex(-1)
            main_win._stop_conditions_page.apply_stop_conditions(
                prepared_stop_sc,
                stop_image_path=restored_stop_img or "",
                is_replace_mode=is_replace,
            )
        if main_win._save_config() is False:
            raise OSError("无法保存配置，请检查磁盘空间和目录写入权限。")
    except Exception as exc:
        main_win._global_settings.clear()
        main_win._global_settings.update(old_settings)
        main_win._clear_tasks_no_anim()
        _add_task_batch(main_win, old_tasks_snapshot)
        main_win._stop_conditions_page.apply_stop_conditions(
            old_stop_snapshot,
            stop_image_path=old_stop_image or "",
            is_replace_mode=True,
        )
        main_win.combo_stop_task.setCurrentIndex(old_stop_index)
        _import_message(main_win, f"已恢复导入前的任务和停止条件。\n{exc}")
        return

    if missing_target:
        _import_message(main_win, "方案中找不到停止条件一的目标任务，已取消勾选。请重新选择目标任务。", "导入提示")
