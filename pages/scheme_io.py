from __future__ import annotations
from typing import TYPE_CHECKING

import copy
import re
import time

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox

from config_manager import (
    export_scheme, write_scheme_file, parse_scheme_file,
    restore_task_image, restore_stop_image,
)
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
    msg.exec()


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


def import_scheme_dialog(main_win: MainWindow) -> None:
    """导入方案，先验证任务结构，再按用户选择应用任务与停止条件。"""
    path, _ = QFileDialog.getOpenFileName(
        main_win, "导入方案", "", "方案文件 (*.galt);;所有文件 (*)"
    )
    if not path:
        return

    try:
        tasks_data, imported_stop_conditions, stop_image_filename, stop_image_data = parse_scheme_file(path)
    except Exception as exc:
        msg = styled_msgbox(main_win)
        msg.setWindowTitle("导入失败")
        msg.setText(f"无法读取文件:\n{exc}")
        exec_msgbox_centered(main_win, msg)
        return

    if not isinstance(tasks_data, list):
        msg = styled_msgbox(main_win)
        msg.setWindowTitle("导入失败")
        msg.setText("方案文件格式无效：tasks 字段不是列表")
        exec_msgbox_centered(main_win, msg)
        return

    msg = styled_msgbox(main_win)
    msg.setWindowTitle("导入方案")
    msg.setText("请选择导入方式：")
    msg.setInformativeText("替换：清空当前任务后导入\n新增：追加到当前任务末尾")
    btn_replace = msg.addButton("替换", QMessageBox.ButtonRole.AcceptRole)
    btn_append = msg.addButton("新增", QMessageBox.ButtonRole.ActionRole)
    msg.addButton("取消", QMessageBox.ButtonRole.RejectRole)
    exec_msgbox_centered(main_win, msg)
    clicked = msg.clickedButton()
    if clicked not in (btn_replace, btn_append):
        return

    is_replace = clicked == btn_replace
    apply_stop_conditions = is_replace

    if (clicked == btn_append and isinstance(imported_stop_conditions, dict)
            and imported_stop_conditions.get("enabled", False)):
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
    valid_raw_items = [copy.deepcopy(item) for item in tasks_data if isinstance(item, dict)]
    skipped_invalid = len(tasks_data) - len(valid_raw_items)
    if not valid_raw_items:
        msg_err = styled_msgbox(main_win)
        msg_err.setWindowTitle("导入失败")
        if is_replace:
            msg_err.setText("方案文件中没有有效的任务条目，已取消替换以保护当前任务列表。")
        else:
            msg_err.setText("方案文件中没有可追加的有效任务条目。")
        exec_msgbox_centered(main_win, msg_err)
        return

    existing_names: set[str] = (
        set() if is_replace
        else {card.name_edit.text().strip() for card in main_win._task_cards}
    )
    kept_names: set[str] = set()
    renamed_map: dict[str, str] = {}
    prepared_items: list[dict] = []
    auto_idx = len(existing_names) + 1

    for item in valid_raw_items:
        restore_task_image(item)
        raw_name = item.get("name")
        orig_name = raw_name.strip() if isinstance(raw_name, str) else ""
        new_name = orig_name
        if not new_name:
            while f"任务{auto_idx}" in existing_names:
                auto_idx += 1
            new_name = f"任务{auto_idx}"
        elif new_name in existing_names:
            suffix = 2
            while f"{new_name}({suffix})" in existing_names:
                suffix += 1
            new_name = f"{new_name}({suffix})"
        item["name"] = new_name
        existing_names.add(new_name)
        if orig_name and new_name == orig_name:
            kept_names.add(orig_name)
        elif (orig_name and new_name != orig_name and orig_name not in kept_names
              and orig_name not in renamed_map):
            renamed_map[orig_name] = new_name
        prepared_items.append(item)

    prepared_stop_sc = copy.deepcopy(imported_stop_conditions) if apply_stop_conditions else None
    restored_stop_img = None
    if apply_stop_conditions:
        if isinstance(prepared_stop_sc, dict):
            tc = prepared_stop_sc.get("task_exec_count")
            if isinstance(tc, dict) and isinstance(tc.get("task_name"), str):
                stripped = tc["task_name"].strip()
                if stripped in renamed_map:
                    tc["task_name"] = renamed_map[stripped]
        restored_stop_img = restore_stop_image(stop_image_filename, stop_image_data, None)

    # ---- 阶段 2：记录回滚快照并原子切换 UI ----
    old_tasks_snapshot = [copy.deepcopy(card.to_dict()) for card in main_win._task_cards]
    old_stop_snapshot = copy.deepcopy(main_win._collect_stop_conditions())
    old_stop_image = main_win._stop_image_path

    try:
        if is_replace:
            main_win._clear_tasks_no_anim()
            main_win._stop_conditions_page.stop_image_path = None
        for item in prepared_items:
            main_win._add_task(item, refresh_combo=False)

        main_win._refresh_stop_task_combo()

        if apply_stop_conditions:
            main_win._stop_conditions_page.apply_stop_conditions(
                prepared_stop_sc,
                stop_image_path=restored_stop_img or "",
                is_replace_mode=is_replace,
            )
            main_win._global_settings["stop_conditions"] = (
                main_win._stop_conditions_page.collect_stop_conditions()
            )
    except Exception as exc:
        main_win._clear_tasks_no_anim()
        for old_item in old_tasks_snapshot:
            main_win._add_task(old_item, refresh_combo=False)
        main_win._refresh_stop_task_combo()
        main_win._stop_conditions_page.apply_stop_conditions(
            old_stop_snapshot,
            stop_image_path=old_stop_image or "",
            is_replace_mode=True,
        )
        msg_fail = styled_msgbox(main_win)
        msg_fail.setWindowTitle("导入失败")
        msg_fail.setText(f"应用方案时出错，已回滚到导入前状态：\n{exc}")
        exec_msgbox_centered(main_win, msg_fail)
        return

    main_win._save_config(notify_on_error=True)
    if skipped_invalid > 0:
        msg_warn = styled_msgbox(main_win)
        msg_warn.setWindowTitle("导入提示")
        msg_warn.setText(f"导入完成，已跳过 {skipped_invalid} 条格式无效的任务记录。")
        exec_msgbox_centered(main_win, msg_warn)
