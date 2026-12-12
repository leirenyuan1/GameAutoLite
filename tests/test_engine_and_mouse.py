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

    def test_engine_failed_click_counts_scan_once_without_delay_cost_pollution(self):
        from engine import EngineThread

        fake_frame = np.zeros((100, 100, 3), dtype=np.uint8)
        fake_tpl = np.zeros((10, 10, 3), dtype=np.uint8)
        cfg = {
            "name": "点击失败任务",
            "image_path": "fake_tpl.png",
            "threshold": 80,
            "search_region": None,
            "region": [10, 10, 20, 20],
            "click_on_match": False,
            "multi_region": False,
            "regions": [],
            "click_count": 1,
            "delay_min": 80,
            "delay_max": 80,
            "cooldown_min": 0,
            "cooldown_max": 0,
        }
        sc = {
            "enabled": False,
            "image_match_stop": {"enabled": True, "image_path": "unused_stop.png", "threshold": 90},
        }
        eng = EngineThread([cfg], scan_interval=0, stop_conditions=sc, run_id=11)
        stats_pkts = []
        eng.stats_updated.connect(stats_pkts.append)

        def fail_click_and_stop(*_args, **_kwargs):
            # 模拟底层点击失败，在首帧末尾停止，避免进入第二帧
            return []

        frame_calls = 0

        def one_frame_shot():
            nonlocal frame_calls
            frame_calls += 1
            if frame_calls > 1:
                eng.stop()
            return fake_frame

        loaded_paths = []

        def fake_load(p):
            loaded_paths.append(p)
            return fake_tpl

        with patch("image_engine.take_screenshot", side_effect=one_frame_shot), \
             patch("image_engine.load_template", side_effect=fake_load), \
             patch("image_engine.find_template_with_score", return_value=(10, 10, 10, 10, 0.95)), \
             patch("mouse_controller.click_in_region", side_effect=fail_click_and_stop):
            eng.run()

        # 总开关关闭时不得预加载条件三停止图
        self.assertNotIn("unused_stop.png", loaded_paths)
        total_scans = sum(p["scan_delta"] for p in stats_pkts) + eng.final_stats_delta.get("scan_delta", 0)
        total_cost = sum(p["scan_cost_delta_ms"] for p in stats_pkts) + eng.final_stats_delta.get("scan_cost_delta_ms", 0.0)
        # 首帧点击失败后未重复计次（仅计 1 次），且扫描耗时不含 80ms 延迟
        self.assertEqual(total_scans, 1)
        self.assertLess(total_cost, 60.0)

    def test_engine_zero_cooldown_skips_cooldown_state_and_safe_cond1_count(self):
        from engine import EngineThread

        fake_frame = np.zeros((100, 100, 3), dtype=np.uint8)
        fake_tpl = np.zeros((10, 10, 3), dtype=np.uint8)
        cfg = {
            "name": "零冷却任务",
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
            "cooldown_min": 0,
            "cooldown_max": 0,
        }
        sc = {
            "enabled": True,
            "task_exec_count": {"enabled": True, "task_name": "零冷却任务", "count": "invalid"},
        }
        eng = EngineThread([cfg], scan_interval=0, stop_conditions=sc, run_id=12)
        states = []
        stops = []
        eng.state_changed.connect(states.append)
        eng.stop_condition_triggered.connect(stops.append)

        clicks = 0

        def click_once_then_stop(*_args, **_kwargs):
            nonlocal clicks
            clicks += 1
            if clicks >= 2:
                eng.stop()
            return [(15, 15, 0.2, 0.2)]

        with patch("image_engine.take_screenshot", return_value=fake_frame), \
             patch("image_engine.load_template", return_value=fake_tpl), \
             patch("image_engine.find_template_with_score", return_value=(10, 10, 10, 10, 0.95)), \
             patch("mouse_controller.click_in_region", side_effect=click_once_then_stop):
            eng.run()

        self.assertFalse(any(s["phase"] == "cooldown" for s in states))
        self.assertEqual(stops, [])


if __name__ == "__main__":
    unittest.main()
