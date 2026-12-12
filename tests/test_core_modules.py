"""核心底层模块与新增改进项回归测试：image_engine、overlay_selector、MatchHighlightOverlay、HotkeyManager、scheme_io 与新特性验证。"""
import io
import json
import os
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PyQt6.QtCore import QEvent, QPointF, Qt
from PyQt6.QtGui import QKeyEvent, QMouseEvent
from PyQt6.QtWidgets import QApplication

try:
    from _test_helpers import setup_isolated_env
except ImportError:
    from tests._test_helpers import setup_isolated_env


def _save_bgr_png(path: str, bgr: np.ndarray) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    ok, enc = cv2.imencode(".png", bgr)
    assert ok
    with open(path, "wb") as f:
        f.write(enc.tobytes())


class CoreModulesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.stack, self.tmp, self.cfg_path, self.shots_dir = setup_isolated_env(
            self, prefix="gal_core_test_", mock_config_io=False
        )

    def test_image_engine_load_template_and_roi_matching(self):
        import image_engine

        self.assertIsNone(image_engine.load_template(os.path.join(self.tmp, "missing.png")))

        corrupt_path = os.path.join(self.tmp, "corrupt.png")
        with open(corrupt_path, "wb") as f:
            f.write(b"not-a-valid-png")
        self.assertIsNone(image_engine.load_template(corrupt_path))

        # 构造带纹理特征的模板与全屏底图，支持中文文件名读取
        rng = np.random.default_rng(42)
        bg = rng.integers(0, 60, size=(160, 200, 3), dtype=np.uint8)
        tpl = rng.integers(120, 255, size=(16, 20, 3), dtype=np.uint8)
        bg[40:56, 60:80] = tpl

        cn_path = os.path.join(self.tmp, "中文模板_测试.png")
        _save_bgr_png(cn_path, tpl)
        loaded = image_engine.load_template(cn_path)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.shape, (16, 20, 3))

        # 全屏匹配与 ROI 匹配均返回绝对物理坐标
        res_full = image_engine.find_best_match(bg, loaded)
        self.assertIsNotNone(res_full)
        self.assertEqual(res_full[:4], (60, 40, 20, 16))
        self.assertGreater(res_full[4], 0.99)

        res_roi = image_engine.find_template_with_score(bg, loaded, 0.9, search_region=(50, 30, 60, 50))
        self.assertIsNotNone(res_roi)
        self.assertEqual(res_roi[:4], (60, 40, 20, 16))

        # 越界 ROI 自动钳制到图像边界且坐标无偏移
        res_clamp = image_engine.find_template_with_score(bg, loaded, 0.9, search_region=(50, 30, 500, 500))
        self.assertIsNotNone(res_clamp)
        self.assertEqual(res_clamp[:4], (60, 40, 20, 16))

        # ROI 小于模板时返回 None
        self.assertIsNone(image_engine.find_best_match(bg, loaded, search_region=(0, 0, 10, 10)))

        # 简单 find_template 接口
        self.assertEqual(image_engine.find_template(bg, loaded, 0.9), (60, 40, 20, 16))

    def test_image_engine_take_screenshot_bgra_and_pil_fallback(self):
        import image_engine
        from PIL import Image, ImageGrab

        # 1. mss 正常路径（BGRA -> 连续 BGR）
        bgra = np.zeros((10, 12, 4), dtype=np.uint8)
        bgra[:, :, 0] = 10   # B
        bgra[:, :, 1] = 20   # G
        bgra[:, :, 2] = 30   # R
        bgra[:, :, 3] = 255  # A
        fake_shot = SimpleNamespace(bgra=bgra.tobytes(), width=12, height=10)
        fake_sct = SimpleNamespace(
            monitors=[None, {"left": 0, "top": 0, "width": 12, "height": 10}],
            grab=Mock(return_value=fake_shot),
            close=Mock(),
        )
        image_engine.close_thread_sct()
        with patch("image_engine.mss.mss", return_value=fake_sct):
            frame = image_engine.take_screenshot()
        self.assertEqual(frame.shape, (10, 12, 3))
        self.assertTrue(frame.flags["C_CONTIGUOUS"])
        self.assertEqual(tuple(int(v) for v in frame[0, 0]), (10, 20, 30))
        image_engine.close_thread_sct()

        # 2. mss 连续失败后回退至 PIL.ImageGrab.grab()
        pil_rgb = Image.new("RGB", (8, 6), (40, 50, 60))
        with patch("image_engine.mss.mss", side_effect=RuntimeError("mss broken")), \
             patch.object(ImageGrab, "grab", return_value=pil_rgb) as mock_grab:
            fallback = image_engine.take_screenshot()
        self.assertTrue(mock_grab.called)
        self.assertEqual(fallback.shape, (6, 8, 3))
        self.assertEqual(tuple(int(v) for v in fallback[0, 0]), (60, 50, 40))

    def test_overlay_selector_left_right_click_esc_multi_and_dpr_crop(self):
        import overlay_selector

        frame = np.zeros((300, 400, 3), dtype=np.uint8)
        frame[40:120, 20:80] = (11, 22, 33)

        with patch("image_engine.take_screenshot", return_value=frame):
            ov = overlay_selector._OverlayWidget(prompt="测试框选", need_crop=True)
            self.addCleanup(ov.close)
            ov._screen_dpr = lambda: 2.0

            # 右键点击必须被忽略，不触发拖拽
            r_press = QMouseEvent(
                QEvent.Type.MouseButtonPress,
                QPointF(10, 20),
                Qt.MouseButton.RightButton,
                Qt.MouseButton.RightButton,
                Qt.KeyboardModifier.NoModifier,
            )
            ov.mousePressEvent(r_press)
            self.assertFalse(ov._dragging)

            # 左键拖拽 (10,20) -> (40,60)，按 DPR=2.0 换算为物理 (20,40,60,80) 并正确切片
            l_press = QMouseEvent(
                QEvent.Type.MouseButtonPress,
                QPointF(10, 20),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            l_release = QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                QPointF(40, 60),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
            ov.mousePressEvent(l_press)
            self.assertTrue(ov._dragging)
            ov.grab()  # 验证 paintEvent（含 8 方向描边与放大镜）无异常
            ov.mouseReleaseEvent(l_release)

            self.assertEqual(ov._result, (20, 40, 60, 80))
            self.assertIsNotNone(ov._cropped_bgr)
            self.assertEqual(ov._cropped_bgr.shape, (80, 60, 3))
            self.assertEqual(tuple(int(v) for v in ov._cropped_bgr[0, 0]), (11, 22, 33))

            # 多选模式：框选 2 块、Backspace 回撤 1 块、Enter 确认
            ov2 = overlay_selector._OverlayWidget(prompt="多选", need_crop=False)
            self.addCleanup(ov2.close)
            ov2._multi_mode = True
            ov2._screen_dpr = lambda: 1.5
            for p1, p2 in ((QPointF(10, 10), QPointF(30, 30)), (QPointF(50, 50), QPointF(80, 70))):
                ov2.mousePressEvent(QMouseEvent(
                    QEvent.Type.MouseButtonPress, p1, Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                ))
                ov2.mouseReleaseEvent(QMouseEvent(
                    QEvent.Type.MouseButtonRelease, p2, Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                ))
            self.assertEqual(len(ov2._regions), 2)
            ov2.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Backspace, Qt.KeyboardModifier.NoModifier))
            self.assertEqual(len(ov2._regions), 1)
            ov2.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier))
            self.assertEqual(ov2._result, [(15, 15, 30, 30)])

            # Esc 取消返回 None
            ov2.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
            self.assertIsNone(ov2._result)

    def test_match_highlight_overlay_clamp_and_paint(self):
        from widgets.match_highlight_overlay import MatchHighlightOverlay

        for passed, rx, ry in ((True, 2, 2), (False, 99999, 99999)):
            ov = MatchHighlightOverlay("测试任务超长名称验证截断", 96.4, passed, rx, ry, 40, 30)
            self.addCleanup(ov.close)
            self.assertEqual(ov._tag_below, ry < 28)
            screen_geo = QApplication.primaryScreen().geometry()
            self.assertGreaterEqual(ov.x(), 0)
            self.assertGreaterEqual(ov.y(), 0)
            self.assertLessEqual(ov.x() + ov.width(), screen_geo.width())
            self.assertLessEqual(ov.y() + ov.height(), screen_geo.height())
            pm = ov.grab()
            self.assertFalse(pm.isNull())

    def test_scheme_io_export_strips_local_path_and_imports_roundtrip(self):
        import main_window
        from pages import scheme_io

        task_img = os.path.join(self.shots_dir, "src_task.png")
        stop_img = os.path.join(self.shots_dir, "src_stop.png")
        _save_bgr_png(task_img, np.full((12, 12, 3), 180, dtype=np.uint8))
        _save_bgr_png(stop_img, np.full((10, 10, 3), 90, dtype=np.uint8))

        with patch.object(main_window, "load_config", Mock(return_value=None)), \
             patch.object(main_window, "save_config", Mock(return_value=True)):
            win = main_window.MainWindow()
            self.addCleanup(win.close)
            card = win._task_cards[0]
            card.name_edit.setText("导出任务:非法/字符")
            card._image_path = task_img
            card._click_on_match = True
            win._stop_conditions_page.stop_image_path = stop_img
            win.chk_stop_enabled.setChecked(True)
            win.chk_stop_cond3.setChecked(True)

            galt_path = os.path.join(self.tmp, "exported.galt")
            with patch.object(scheme_io.QFileDialog, "getSaveFileName", return_value=(galt_path, "")) as mock_save, \
                 patch.object(scheme_io, "exec_msgbox_centered"):
                scheme_io.export_scheme_dialog(win)

            # 默认文件名中的非法字符已被清理
            suggested = mock_save.call_args.args[2]
            for bad_ch in '<>:"/\\|?*':
                self.assertNotIn(bad_ch, suggested)

            with open(galt_path, "r", encoding="utf-8") as f:
                exported = json.load(f)
            # 本机绝对路径必须脱敏移除，仅保留内嵌 base64 与文件名
            self.assertNotIn("image_path", exported["tasks"][0])
            self.assertTrue(exported["tasks"][0].get("image_data"))
            self.assertTrue(exported.get("stop_image_data"))

            # 追加导入应增加卡片且还原图片
            with patch.object(scheme_io.QFileDialog, "getOpenFileName", return_value=(galt_path, "")), \
                 patch.object(scheme_io, "exec_msgbox_centered") as mock_exec:
                def _choose_append(_win, msg):
                    for btn in msg.buttons():
                        if btn.text() in ("新增", "否"):
                            self.stack.enter_context(patch.object(msg, "clickedButton", return_value=btn))
                            break
                mock_exec.side_effect = _choose_append
                scheme_io.import_scheme_dialog(win)
            self.assertEqual(len(win._task_cards), 2)
            self.assertTrue(os.path.isfile(win._task_cards[1]._image_path))

    def test_new_enhancements_sidebar_config_oserror_broken_task_hotkeys_and_remote_cache(self):
        import config_manager
        import main_window
        import remote_server
        from pages.utils import safe_int, NoWheelComboBox, NoWheelSlider
        from styles.colors import CLR_SIDEBAR_BG

        # 1. config_manager: OSError 不应误建 .corrupt.*.bak
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write('{"settings": {}}')
        with patch("builtins.open", side_effect=PermissionError("locked by av")):
            data, warn = config_manager.load_config_result()
        self.assertIsNone(data)
        self.assertIn("无法读取配置文件", warn)
        self.assertEqual([fn for fn in os.listdir(self.tmp) if ".corrupt." in fn], [])

        # 2. SideBar 恢复浅蓝底色 + 热键禁用联动与小写归一化 + 启动前拦截坏图任务
        with patch.object(main_window, "load_config", Mock(return_value=None)), \
             patch.object(main_window, "save_config", Mock(return_value=True)):
            win = main_window.MainWindow()
            self.addCleanup(win.close)
            self.assertIn(CLR_SIDEBAR_BG, win.sidebar.styleSheet())
            self.assertTrue(win.sidebar.testAttribute(Qt.WidgetAttribute.WA_StyledBackground))

            sp = win._settings_page
            sp.apply_ui_settings({"hotkeys_enabled": False, "hotkeys": ["F9", "f9", " Ctrl+A "]})
            self.assertFalse(sp._btn_add_hotkey.isEnabled())
            self.assertEqual([h["key"] for h in sp._hotkeys], ["f9", "ctrl+a"])
            sp.chk_hotkeys_enabled.setChecked(True)
            self.assertTrue(sp._btn_add_hotkey.isEnabled())

            # 损坏任务图启动前被明确拦截
            bad_img = os.path.join(self.shots_dir, "corrupt_task.png")
            os.makedirs(self.shots_dir, exist_ok=True)
            with open(bad_img, "wb") as f:
                f.write(b"not-an-image")
            card = win._task_cards[0]
            card._image_path = bad_img
            card._click_on_match = True
            with patch.object(main_window.EngineThread, "start") as mock_start:
                win._start_engine()
            mock_start.assert_not_called()
            self.assertEqual(win.sidebar.status_line1.text(), "图片无效")

        # 3. 远程 /screenshot 限宽 1280px 缩放 + 400ms 短缓存
        big_frame = np.full((1440, 2560, 3), 120, dtype=np.uint8)
        fake_server = SimpleNamespace(
            main_window=SimpleNamespace(_remote_status_lock=threading.Lock(), _remote_status_cache={}),
            token="tok",
            _screenshot_cache_lock=threading.Lock(),
            _screenshot_cache_ts=0.0,
            _screenshot_cache_bytes=b"",
        )

        def _req_screenshot():
            raw = b"GET /screenshot HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Auth-Token: tok\r\n\r\n"
            buf_in, buf_out = io.BytesIO(raw), io.BytesIO()
            req = SimpleNamespace(
                makefile=lambda mode, *a, **kw: buf_in if "r" in mode else buf_out,
                sendall=buf_out.write,
            )
            remote_server.StatusHandler(req, ("127.0.0.1", 55555), fake_server)
            _, _, body = buf_out.getvalue().partition(b"\r\n\r\n")
            return body

        with patch("remote_server.take_screenshot", return_value=big_frame) as mock_shot, \
             patch("remote_server.close_thread_sct"):
            jpeg1 = _req_screenshot()
            jpeg2 = _req_screenshot()
        self.assertEqual(mock_shot.call_count, 1)  # 400ms 内命中缓存
        self.assertEqual(jpeg1, jpeg2)
        decoded = cv2.imdecode(np.frombuffer(jpeg1, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(decoded.shape[1], remote_server.SCREENSHOT_MAX_WIDTH)
        self.assertEqual(decoded.shape[0], 720)

        # 4. 共享工具 safe_int / NoWheel*
        self.assertEqual(safe_int(True, 7), 7)
        self.assertEqual(safe_int("42", 0), 42)
        self.assertEqual(safe_int("bad", 9), 9)
        ev = SimpleNamespace(ignored=False, ignore=lambda: setattr(ev, "ignored", True))
        NoWheelComboBox().wheelEvent(ev)
        self.assertTrue(ev.ignored)
        ev2 = SimpleNamespace(ignored=False, ignore=lambda: setattr(ev2, "ignored", True))
        NoWheelSlider().wheelEvent(ev2)
        self.assertTrue(ev2.ignored)


class HotkeyManagerTests(unittest.TestCase):
    def test_hotkey_manager_register_unregister_and_dispatch(self):
        import hotkey_manager

        mgr = hotkey_manager.HotkeyManager()
        callbacks = {}
        next_id = [100]

        def fake_add(key, cb):
            if key == "badkey":
                raise ValueError("invalid key")
            hid = next_id[0]
            next_id[0] += 1
            callbacks[key] = (hid, cb)
            return hid

        removed = []

        def fake_remove(hid):
            removed.append(hid)

        target = SimpleNamespace()
        with patch.object(hotkey_manager.keyboard, "add_hotkey", side_effect=fake_add), \
             patch.object(hotkey_manager.keyboard, "remove_hotkey", side_effect=fake_remove), \
             patch.object(hotkey_manager.QMetaObject, "invokeMethod") as mock_invoke:
            res = mgr.register_all(target, "_toggle_engine", [
                {"key": " F8 ", "enabled": True},
                {"key": "f8", "enabled": True},      # 去重
                {"key": "f9", "enabled": False},     # 禁用跳过
                {"key": "badkey", "enabled": True},  # 异常容错
            ])
            self.assertEqual(res, ["f8"])
            # 触发钩子回调应通过 QueuedConnection 转发
            callbacks["f8"][1]()
            mock_invoke.assert_called_once_with(
                target, "_toggle_engine", Qt.ConnectionType.QueuedConnection
            )
            mgr.unregister_all()
            self.assertEqual(removed, [100])
            self.assertEqual(mgr._registered_keys, {})


if __name__ == "__main__":
    unittest.main()
