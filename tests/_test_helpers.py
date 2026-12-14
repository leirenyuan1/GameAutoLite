"""离屏测试共享环境隔离辅助工具（不以 test_ 开头，不会被 unittest discover 视为测试模块）。"""
from __future__ import annotations

import os
import tempfile
from contextlib import ExitStack
from importlib import import_module
from unittest.mock import Mock, patch


def setup_isolated_env(
    test_case,
    prefix: str = "gal_test_",
    *,
    mock_config_io: bool = True,
) -> tuple[ExitStack, str, str, str]:
    """
    为离屏测试建立临时目录隔离并打桩 HotkeyManager、CONFIG_FILE、SCREENSHOTS_DIR。
    返回 (stack, tmp_dir, cfg_path, shots_dir)，并在 test_case.addCleanup 中自动清理。
    """
    stack = ExitStack()
    test_case.addCleanup(stack.close)
    tmp_dir = stack.enter_context(tempfile.TemporaryDirectory(prefix=prefix))
    cfg_path = os.path.join(tmp_dir, "config.json")
    shots_dir = os.path.join(tmp_dir, "screenshots")

    import config_manager

    replacements: dict[str, object] = {
        "CONFIG_FILE": cfg_path,
        "SCREENSHOTS_DIR": shots_dir,
    }
    if mock_config_io:
        replacements["load_config_status"] = Mock(return_value=(None, None, False))
        replacements["save_config"] = Mock(return_value=True)

    # 先导入，再逐一隔离。避免模块首次导入时永久绑定本用例的临时路径或 Mock。
    modules = [config_manager, import_module("pages.stop_conditions_page"),
               import_module("widgets.task_card"), import_module("main_window")]

    from hotkey_manager import HotkeyManager
    for name, val in {"register_all": [], "unregister_all": None}.items():
        stack.enter_context(patch.object(HotkeyManager, name, return_value=val))

    for mod in modules:
        for name, val in replacements.items():
            if hasattr(mod, name):
                stack.enter_context(patch.object(mod, name, val))

    return stack, tmp_dir, cfg_path, shots_dir
