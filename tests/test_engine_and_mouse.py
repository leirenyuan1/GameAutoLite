"""引擎循环、结构化状态、停止条件截断、部分点击入账与鼠标轨迹回归测试。"""
import os
import threading
import time
import unittest
from unittest.mock import patch

import numpy as np

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PyQt6.QtWidgets import QApplication


class EngineAndMouseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_mouse_controller_bounds_and_interruption(self):
        import mouse_controller

        self.assertEqual(mouse_controller.click_in_region(10, 10, 0, 5), [])
        self.assertEqual(mouse_controller.click_in_region_multi(10, 10, 5, -1, count=3), [])
        self.assertEqual(mouse_controller.click_in_regions([[0, 0, -5, 10], "bad"], count=2), [])

        with patch.object(mouse_controller.win32api, "GetCursorPos", return_value=(100, 100)), \
             patch.object(mouse_controller.win32api, "SetCursorPos") as mock_set, \
             patch.object(mouse_controller.win32api, "mouse_event"), \
             patch.object(mouse_controller.time, "sleep"):
            pts = mouse_controller.click_in_region_multi(
                200, 300, 40, 20, count=3, interval_range=(0.0, 0.0), move_speed=2.0, click_speed=2.0
            )
            self.assertEqual(len(pts), 3)
            for tx, ty, nx, ny in pts:
                self.assertTrue(200 <= tx <= 239)
                self.assertTrue(300 <= ty <= 319)
                self.assertTrue(0.0 <= nx < 1.0)
                self.assertTrue(0.0 <= ny < 1.0)
            self.assertTrue(mock_set.called)

            stop_ev = threading.Event()
            stop_ev.set()
            self.assertEqual(
                mouse_controller.click_in_region(0, 0, 50, 50, stop_event=stop_ev),
                [],
            )

    def test_engine_structured_signals_and_partial_clicks_on_stop(self):
        from engine import EngineThread

        fake_frame = np.zeros((100, 100, 3), dtype=np.uint8)
        fake_tpl = np.zeros((10, 10, 3), dtype=np.uint8)
        cfg = {
            "name": "关闭运行中「测试」弹窗",
            "image_path": "fake_tpl.png",
            "threshold": 80,
            "search_region": None,
            "region": [10, 10, 20, 20],
            "click_on_match": False,
            "multi_region": False,
            "regions": [],
            "click_count": 4,
            "delay_min": 0,
            "delay_max": 0,
            "cooldown_min": 0,
            "cooldown_max": 0,
        }

        eng = EngineThread([cfg], scan_interval=10, run_id=7)
        states = []
        eng.state_changed.connect(states.append)

        def fake_multi(x, y, w, h, count, stop_event=None, **_kw):
            stop_event.set()
            return [(12, 14, 0.1, 0.2), (13, 15, 0.15, 0.25)]

        with patch("image_engine.take_screenshot", return_value=fake_frame), \
             patch("image_engine.load_template", return_value=fake_tpl), \
             patch("image_engine.find_template_with_score", return_value=(10, 10, 10, 10, 0.95)), \
             patch("mouse_controller.click_in_region_multi", side_effect=fake_multi):
            eng.run()

        self.assertTrue(any(
            s["phase"] == "matched" and s["task_name"] == "关闭运行中「测试」弹窗" and s["run_id"] == 7
            for s in states
        ))
        self.assertIsNotNone(eng.final_partial_clicks)
        self.assertEqual(len(eng.final_partial_clicks["clicks"]), 2)
        self.assertEqual(eng.final_partial_clicks["name"], "关闭运行中「测试」弹窗")

    def test_engine_run_time_limit_interrupts_long_cooldown_immediately(self):
        from engine import EngineThread

        fake_frame = np.zeros((100, 100, 3), dtype=np.uint8)
        fake_tpl = np.zeros((10, 10, 3), dtype=np.uint8)
        cfg = {
            "name": "长冷却任务",
            "image_path": "fake_tpl.png",
            "threshold": 80,
            "search_region": None,
            "region": [10, 10, 20, 20],
            "click_on_match": False,
            "multi_region": False,
            "regions": [],
            "click_count": 1,
            "delay_min": 0,
            "delay_max": 0,
            "cooldown_min": 60000,
            "cooldown_max": 60000,
        }
        sc = {
            "enabled": True,
            "run_time_limit": {"enabled": True, "minutes": 0.002},  # 120ms
        }
        eng = EngineThread([cfg], scan_interval=10, stop_conditions=sc, run_id=3)
        stops = []
        eng.stop_condition_triggered.connect(stops.append)

        t0 = time.monotonic()
        with patch("image_engine.take_screenshot", return_value=fake_frame), \
             patch("image_engine.load_template", return_value=fake_tpl), \
             patch("image_engine.find_template_with_score", return_value=(10, 10, 10, 10, 0.99)), \
             patch("mouse_controller.click_in_region", return_value=[(15, 15, 0.25, 0.25)]):
            eng.run()
        elapsed = time.monotonic() - t0

        self.assertLess(elapsed, 2.0)
        self.assertEqual(len(stops), 1)
        self.assertEqual(stops[0]["kind"], "run_time_limit")
        self.assertEqual(stops[0]["run_id"], 3)

    def test_engine_negative_cache_loads_broken_template_once_per_run(self):
        from engine import EngineThread

        fake_frame = np.zeros((100, 100, 3), dtype=np.uint8)
        cfg = {
            "name": "坏图任务",
            "image_path": "missing_or_broken.png",
            "threshold": 80,
            "search_region": None,
            "region": [10, 10, 20, 20],
            "click_on_match": False,
            "multi_region": False,
            "regions": [],
            "click_count": 1,
            "delay_min": 0,
            "delay_max": 0,
            "cooldown_min": 0,
            "cooldown_max": 0,
        }
        sc = {"enabled": True, "run_time_limit": {"enabled": True, "minutes": 0.002}}
        eng = EngineThread([cfg], scan_interval=1, stop_conditions=sc, run_id=9)

        with patch("image_engine.take_screenshot", return_value=fake_frame), \
             patch("image_engine.load_template", return_value=None) as mock_load:
            eng.run()

        self.assertEqual(mock_load.call_count, 1)


if __name__ == "__main__":
    unittest.main()
