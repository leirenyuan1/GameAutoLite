"""引擎循环、结构化状态、停止条件截断、部分点击入账与鼠标轨迹回归测试。"""
import os
import threading
import time
import unittest
from unittest.mock import patch

import numpy as np

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PyQt6.QtWidgets import QApplication

try:
    from _test_helpers import setup_isolated_env
except ImportError:
    from tests._test_helpers import setup_isolated_env


class EngineAndMouseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        setup_isolated_env(self, prefix="gal_engine_test_")

    def _patch(self, target, *args, **kwargs):
        patcher = patch(target, *args, **kwargs)
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def _mock_engine(self, *, count=1, conditions=None, frames=1, second_task=False, multi=False):
        from engine import EngineThread

        cfg = {
            "name": "任务A", "image_path": "shared.png", "threshold": 85,
            "click_count": count, "region": [5, 5, 10, 10],
            "multi_region": multi, "regions": [[5, 5, 10, 10]],
            "delay_min": 0, "delay_max": 0,
        }
        tasks = [cfg, dict(cfg, name="任务B")] if second_task else [cfg]
        eng = EngineThread(tasks, scan_interval=0, stop_conditions=conditions, run_id=31)
        self.triggers, self.stops, self.stats = [], [], []
        eng.task_triggered.connect(self.triggers.append)
        eng.stop_condition_triggered.connect(self.stops.append)
        eng.stats_updated.connect(self.stats.append)

        shot_calls = 0

        def next_frame():
            nonlocal shot_calls
            shot_calls += 1
            if shot_calls > frames:
                eng.stop()
            return np.zeros((25, 25, 3), dtype=np.uint8)

        self.shot = self._patch("image_engine.take_screenshot", side_effect=next_frame)
        self.load = self._patch("image_engine.load_template", return_value=object())
        self.match = self._patch(
            "image_engine.find_template_with_score", return_value=(5, 5, 10, 10, 0.96)
        )
        return eng

    def test_image_engine_raw_view_and_solid_template_matching(self):
        import image_engine

        bgra = np.zeros((2, 3, 4), dtype=np.uint8)
        bgra[:, :, :3] = (10, 20, 30)

        class RawOnlyShot:
            width = 3
            height = 2

            def __init__(self, data):
                self.raw = bytearray(data)

            @property
            def bgra(self):
                raise AssertionError("有 raw 时不应读取会复制缓冲区的 bgra 属性")

        bgr = image_engine.screenshot_to_bgr(RawOnlyShot(bgra.tobytes()))
        self.assertEqual(tuple(int(v) for v in bgr[0, 0]), (10, 20, 30))

        scene = np.zeros((40, 60, 3), dtype=np.uint8)
        white = np.full((4, 5, 3), 255, dtype=np.uint8)
        scene[12:16, 27:32] = white
        found = image_engine.find_best_match(scene, white)
        self.assertEqual(found[:4], (27, 12, 5, 4))
        self.assertAlmostEqual(found[4], 1.0, places=12)
        self.assertEqual(image_engine.find_template_with_score(scene, white, 1.0)[:4], found[:4])
        self.assertIsNone(image_engine.find_template_with_score(scene, white, 1.0001))

        roi_found = image_engine.find_template_with_score(scene, white, 0.99, (20, 8, 25, 20))
        self.assertEqual(roi_found[:4], (27, 12, 5, 4))
        self.assertIsNone(image_engine.find_template_with_score(scene, white, 0.99, (0, 0, 15, 10)))

        black_scene = np.full((30, 40, 3), 255, dtype=np.uint8)
        black = np.zeros((3, 4, 3), dtype=np.uint8)
        black_scene[21:24, 6:10] = black
        black_found = image_engine.find_best_match(black_scene, black)
        self.assertEqual(black_found[:4], (6, 21, 4, 3))
        self.assertAlmostEqual(black_found[4], 1.0, places=12)
        self.assertIsNone(image_engine.find_template_with_score(black_scene, black, 0.01, (0, 0, 5, 5)))

    def test_overlay_selection_clips_result_and_crop_to_frozen_frame(self):
        from PyQt6.QtCore import QPoint
        import overlay_selector

        frame = np.zeros((100, 100, 3), dtype=np.uint8)
        with patch("image_engine.take_screenshot", return_value=frame):
            ov = overlay_selector._OverlayWidget(need_crop=True)
        self.addCleanup(ov.close)
        ov._screen_dpr = lambda: 1.0
        self.assertEqual(ov._physical_region(90, 90, 30, 30), (90, 90, 10, 10))
        ov._start_pos = QPoint(90, 90)
        ov._end_pos = QPoint(120, 120)
        ov._finalize()
        self.assertEqual(ov._result, (90, 90, 10, 10))
        self.assertEqual(ov._cropped_bgr.shape, (10, 10, 3))

    def test_run_deadline_truncates_click_wait_and_settles_partial_once(self):
        eng = self._mock_engine(count=10, multi=True, conditions={
            "enabled": True, "run_time_limit": {"enabled": True, "minutes": 0.001},
        })

        def fake_multi(regions, count, stop_event=None, **_kwargs):
            clicks = []
            for i in range(count):
                if stop_event.wait(0.02):
                    break
                clicks.append((5 + i, 5, 0.1, 0.1))
            return clicks

        with patch("mouse_controller.click_in_regions", side_effect=fake_multi):
            eng.run()

        self.assertGreaterEqual(len(eng.final_partial_clicks["clicks"]), 1)
        self.assertLess(len(eng.final_partial_clicks["clicks"]), 10)
        self.assertEqual([s["kind"] for s in self.stops], ["run_time_limit"])
        self.assertEqual(self.triggers, [])
        self.assertEqual(eng.failure_reason, "")

    def test_manual_stop_on_last_click_defers_one_complete_trigger(self):
        eng = self._mock_engine(count=2)
        clicks = [(5, 5, 0.1, 0.1), (6, 5, 0.2, 0.1)]

        def finish_clicks(*_args, **_kwargs):
            eng.stop()
            return clicks

        with patch("mouse_controller.click_in_region_multi", side_effect=finish_clicks):
            eng.run()

        self.assertEqual(eng.failure_reason, "")
        self.assertEqual(self.triggers, [])
        self.assertEqual(self.stops, [])
        self.assertIsNone(eng.final_partial_clicks)
        self.assertEqual(eng.final_task_trigger, {
            "run_id": 31, "name": "任务A", "score": 96.0, "clicks": clicks,
            "delay_ms": 0, "cooldown_ms": 0,
        })

    def test_stop_during_match_keeps_whole_scan_batch_for_finalization(self):
        eng = self._mock_engine(frames=3)

        def match(*_args, **_kwargs):
            if self.match.call_count == 1:
                clock.return_value = 0.5  # 第一批正常上报。
                return None
            if self.match.call_count == 2:
                clock.return_value = 0.8
                return None
            # 第三帧匹配期间跨过下一次上报点，主线程已经断连并置停。
            with eng.task_result_lock:
                eng.stats_updated.disconnect()
                eng.stop()
            clock.return_value = 1.1
            return (5, 5, 10, 10, 0.96)

        self.match.side_effect = match
        with patch("engine.time.monotonic", return_value=0.0) as clock, \
             patch.object(eng, "_click_task") as click:
            eng.run()
        click.assert_not_called()
        self.assertEqual(eng.failure_reason, "")
        self.assertEqual([packet["scan_delta"] for packet in self.stats], [1])
        self.assertEqual(eng.final_stats_delta["scan_delta"], 2)
        self.assertEqual(eng.final_stats_delta["run_id"], 31)

    def test_deadline_on_last_click_emits_one_complete_trigger(self):
        eng = self._mock_engine(count=2, conditions={
            "enabled": True, "run_time_limit": {"enabled": True, "minutes": 1},
        })
        clicks = [(5, 5, 0.1, 0.1), (6, 5, 0.2, 0.1)]

        def finish_clicks(*_args, **_kwargs):
            clock.return_value = 60.0
            return clicks

        with patch("engine.time.monotonic", return_value=0.0) as clock, \
             patch("mouse_controller.click_in_region_multi", side_effect=finish_clicks):
            eng.run()

        self.assertEqual(eng.failure_reason, "")
        self.assertEqual([s["kind"] for s in self.stops], ["run_time_limit"])
        self.assertEqual(self.triggers, [{
            "run_id": 31, "name": "任务A", "score": 96.0, "clicks": clicks,
            "delay_ms": 0, "cooldown_ms": 0,
        }])
        self.assertIsNone(eng.final_partial_clicks)
        self.assertIsNone(eng.final_task_trigger)

    def test_stop_between_move_and_press_blocks_all_three_press_sites(self):
        import mouse_controller as mouse

        event = threading.Event()

        def stop_after_move(*_args, stop_event, **_kwargs):
            stop_event.set()
            return True

        with patch.object(mouse, "_real_click", return_value=True) as press, \
             patch.object(mouse, "_bezier_move", side_effect=stop_after_move) as move, \
             patch.object(mouse, "_micro_move", side_effect=stop_after_move) as micro:
            self.assertEqual(mouse.click_in_region(0, 0, 10, 10, stop_event=event), [])
            event.clear()
            self.assertEqual(mouse.click_in_region_multi(0, 0, 10, 10, 2, stop_event=event), [])
            press.assert_not_called()
            event.clear()
            move.side_effect = None
            move.return_value = True
            points = mouse.click_in_region_multi(
                0, 0, 10, 10, 2, interval_range=(0.0, 0.0), stop_event=event
            )
            micro.assert_called_once()
            press.assert_called_once()
            self.assertEqual(len(points), 1)

    def test_partial_device_failure_reports_once_and_only_complete_task_stops(self):
        eng = self._mock_engine(count=2, frames=2, second_task=True, conditions={
            "enabled": True, "task_exec_count": {"enabled": True, "task_name": "任务A", "count": 1},
        })
        with patch("mouse_controller._bezier_move", return_value=True), \
             patch("mouse_controller._micro_move", side_effect=[False, True]), \
             patch("mouse_controller._real_click", return_value=True) as press:
            eng.run()

        self.assertEqual(press.call_count, 3)
        self.assertEqual(self.shot.call_count, 2)
        self.assertEqual([t["name"] for t in self.triggers], ["任务A", "任务A"])
        partial, complete = self.triggers
        self.assertIs(partial["partial"], True)
        self.assertEqual(partial["run_id"], 31)
        self.assertEqual(len(partial["clicks"]), 1)
        self.assertNotIn("partial", complete)
        self.assertEqual(len(complete["clicks"]), 2)
        self.assertIsNone(eng.final_partial_clicks)
        self.assertEqual([s["kind"] for s in self.stops], ["task_exec_count"])
        self.assertEqual(eng.failure_reason, "")

    def test_empty_click_discards_frame_before_next_task(self):
        eng = self._mock_engine(second_task=True)
        with patch("mouse_controller.click_in_region", return_value=[]) as click:
            eng.run()
        click.assert_called_once()
        self.match.assert_called_once()
        self.assertEqual(self.shot.call_count, 2)
        self.assertEqual(self.triggers, [])
        self.assertIsNone(eng.final_partial_clicks)

    def test_stop_image_and_task_share_template_and_release_it(self):
        eng = self._mock_engine(conditions={
            "enabled": True, "image_match_stop": {"enabled": True, "image_path": "shared.png"},
        })
        with patch("image_engine.find_template", side_effect=[None, (0, 0, 2, 2)]) as stop_match, \
             patch("mouse_controller.click_in_region", return_value=[(5, 5, 0.0, 0.0)]):
            eng.run()
        self.load.assert_called_once_with("shared.png")
        self.assertIs(stop_match.call_args.args[1], self.match.call_args.args[1])
        self.assertEqual([s["kind"] for s in self.stops], ["image_match_stop"])
        self.assertEqual(eng._template_cache, {})
        self.assertEqual(eng.failure_reason, "")

    def test_engine_exception_reports_reason_and_releases_cache(self):
        eng = self._mock_engine(frames=2)
        self.match.side_effect = [None, RuntimeError("模拟识别异常")]
        states = []
        eng.state_changed.connect(states.append)
        with self.assertLogs("engine", level="ERROR"), patch("image_engine.close_thread_sct") as close:
            eng.run()
        close.assert_called_once()
        self.assertEqual(eng.failure_reason, "模拟识别异常")
        self.assertEqual(states[-1]["phase"], "stopped")
        self.assertEqual(eng._template_cache, {})
        self.assertEqual(eng.final_stats_delta.get("scan_delta", 0), 1)

    def test_multi_region_skips_nonfinite_coordinates(self):
        import mouse_controller as mouse

        invalid = [(float("inf"), 2, 3, 4), (1, 2, 3, float("-inf")), (1, float("nan"), 3, 4)]
        valid = (7, 9, 11, 12)
        with patch.object(mouse, "click_in_region", return_value=[]) as click:
            self.assertEqual(mouse.click_in_regions(invalid), [])
            click.assert_not_called()
            mouse.click_in_regions(invalid + [valid])
            click.assert_called_once()
            self.assertEqual(click.call_args.args, valid)

    def test_bezier_follows_elapsed_time_after_skipping_samples(self):
        import mouse_controller as mouse

        with patch.object(mouse, "win32api") as api, patch.object(mouse, "time") as timer, \
             patch.object(mouse, "random") as rng, patch.object(mouse, "_high_res_timer"):
            api.GetCursorPos.return_value = (0, 0)
            # 固定 60 个采样点，控制点不偏移。模拟短间隔唤醒和连续跳帧。
            rng.uniform.return_value = 0.4
            rng.randint.side_effect = lambda lo, hi: 60 if lo == 60 else 0
            timer.perf_counter.side_effect = (0.0, 0.0, 0.001, 0.002, 0.003, 0.2, 0.201, 0.3, 0.301, 0.4)
            self.assertTrue(mouse._bezier_move(240, 0))
        self.assertEqual([c.args[0] for c in api.SetCursorPos.call_args_list],
                         [(0, 0), (93, 0), (199, 0), (240, 0)])

    def test_mouse_controller_bounds_and_interruption(self):
        import mouse_controller

        self.assertEqual(mouse_controller.click_in_region(10, 10, 0, 5), [])
        self.assertEqual(mouse_controller.click_in_region_multi(10, 10, 5, -1, count=3), [])
        self.assertEqual(mouse_controller.click_in_regions([[0, 0, -5, 10], "bad"], count=2), [])

        with patch.object(mouse_controller.win32api, "GetCursorPos", return_value=(100, 100)), \
             patch.object(mouse_controller.win32api, "SetCursorPos") as mock_set, \
             patch.object(mouse_controller.win32api, "mouse_event"), \
             patch.object(mouse_controller, "_high_res_timer"), \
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
