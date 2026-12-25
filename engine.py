"""
引擎调度线程 (engine.py)
"""

import logging
import random
import threading
import time

from PyQt6.QtCore import QThread, pyqtSignal

import image_engine
import mouse_controller

logger = logging.getLogger(__name__)


class _DeadlineStopEvent:
    """让鼠标已有的停止检查和等待同时响应手动停止和运行期限。"""

    def __init__(self, event: threading.Event, deadline: float):
        self._event = event
        self._deadline = deadline

    def set(self) -> None:
        self._event.set()

    def is_set(self) -> bool:
        return self._event.is_set() or time.monotonic() >= self._deadline

    def wait(self, timeout: float | None = None) -> bool:
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            return True
        wait_sec = remaining if timeout is None else min(timeout, remaining)
        return self._event.wait(timeout=wait_sec) or self.is_set()


class EngineThread(QThread):
    """引擎调度线程：循环截图 → 匹配 → 点击。"""

    status_update = pyqtSignal(str)
    stop_condition_met = pyqtSignal(str)
    # ↑ 停止条件触发，参数为原因描述（空字符串表示正常停止）
    state_changed = pyqtSignal(dict)            # 结构化状态包
    stop_condition_triggered = pyqtSignal(dict) # 结构化停止条件包
    stats_updated = pyqtSignal(dict)            # 增量遥测包
    task_triggered = pyqtSignal(dict)           # 单次任务触发包

    def __init__(self, task_configs: list[dict], scan_interval: int = 200,
                 move_speed: float = 1.0, click_speed: float = 1.0,
                 stop_conditions: dict | None = None, run_id: int = 0, parent=None, *,
                 preloaded_templates: dict[str, object] | None = None):
        super().__init__(parent)
        self._task_configs = task_configs
        self._scan_interval = scan_interval
        self._move_speed = move_speed
        self._click_speed = click_speed
        self._stop_conditions = stop_conditions or {}
        self._run_id = int(run_id)
        self._stop_event = threading.Event()
        # 复用启动时已验证的图像。复制映射，结束时清理本轮缓存不会影响调用方。
        self._template_cache = dict(preloaded_templates or {})
        self._last_status_text: str = ""
        self._last_state_key: tuple | None = None
        self.task_result_lock = threading.RLock()
        self.final_stats_delta: dict = {}
        self.final_task_trigger: dict | None = None
        self.final_partial_clicks: dict | None = None
        self.failure_reason: str = ""

    def _get_template(self, path: str):
        """停止图和任务共用本轮缓存，包括解码失败的 None。"""
        if path not in self._template_cache:
            self._template_cache[path] = image_engine.load_template(path)
        return self._template_cache[path]

    def _emit_status(self, text: str) -> None:
        """相同状态文本不重复 emit 信号，防止高频重绘 (BUG-10)."""
        if text != self._last_status_text:
            self._last_status_text = text
            self.status_update.emit(text)

    def _emit_state(
        self,
        phase: str,
        text: str,
        task_name: str = "",
        delay_ms: int = 0,
        cooldown_ms: int = 0,
    ) -> None:
        """同时发射结构化状态信号与兼容文本信号."""
        key = (phase, task_name, delay_ms, cooldown_ms)
        if key != self._last_state_key:
            self._last_state_key = key
            self.state_changed.emit({
                "run_id": self._run_id,
                "phase": phase,
                "task_name": task_name,
                "delay_ms": delay_ms,
                "cooldown_ms": cooldown_ms,
            })
        self._emit_status(text)

    def _emit_stop_condition(
        self,
        kind: str,
        reason: str,
        task_name: str = "",
        count: int = 0,
        minutes: int | float = 0,
    ) -> None:
        """同时发射结构化停止事件信号与兼容文本信号."""
        self.stop_condition_triggered.emit({
            "run_id": self._run_id,
            "kind": kind,
            "task_name": task_name,
            "count": count,
            "minutes": minutes,
            "reason": reason,
        })
        self.stop_condition_met.emit(reason)

    @staticmethod
    def _safe_positive_float(val) -> float:
        if isinstance(val, bool) or val is None:
            return 0.0
        try:
            num = float(val)
            return num if num > 0 else 0.0
        except (ValueError, TypeError, OverflowError):
            return 0.0

    @staticmethod
    def _safe_positive_int(val) -> int:
        if isinstance(val, bool) or val is None:
            return 0
        try:
            num = int(val)
            return num if num > 0 else 0
        except (ValueError, TypeError, OverflowError):
            return 0

    def _check_time_deadlines(
        self,
        sc_enabled: bool,
        cond2: dict,
        cond4: dict,
        start_mono: float,
        last_match_mono: float,
        include_idle: bool = True,
    ) -> bool:
        """检查条件二（运行时间）与条件四（无匹配超时）是否已到期，到期则发信号并置停."""
        if not sc_enabled:
            return False
        now_mono = time.monotonic()
        if cond2.get("enabled"):
            limit_min = self._safe_positive_float(cond2.get("minutes"))
            if limit_min > 0 and now_mono >= start_mono + limit_min * 60.0:
                self._emit_stop_condition(
                    "run_time_limit",
                    f"已运行 {cond2['minutes']} 分钟，自动停止",
                    minutes=cond2["minutes"],
                )
                self._stop_event.set()
                return True
        if include_idle and cond4.get("enabled"):
            idle_min = self._safe_positive_float(cond4.get("minutes"))
            if idle_min > 0 and (now_mono - last_match_mono) / 60.0 >= idle_min:
                self._emit_stop_condition(
                    "no_match_timeout",
                    f"{cond4['minutes']} 分钟无匹配，自动停止",
                    minutes=cond4["minutes"],
                )
                self._stop_event.set()
                return True
        return False

    def _sleep_until_or_stop(
        self,
        seconds: float,
        sc_enabled: bool,
        cond2: dict,
        cond4: dict,
        start_mono: float,
        last_match_mono: float,
        include_idle: bool = False,
    ) -> bool:
        """按剩余停止条件截止时间截断等待；返回 True 表示收到停止请求或条件到期."""
        wait_sec = max(0.0, float(seconds))
        max_rem: float | None = None
        now_mono = time.monotonic()
        if sc_enabled:
            if cond2.get("enabled"):
                limit_min = self._safe_positive_float(cond2.get("minutes"))
                if limit_min > 0:
                    rem2 = max(0.0, start_mono + limit_min * 60.0 - now_mono)
                    max_rem = rem2 if max_rem is None else min(max_rem, rem2)
            if include_idle and cond4.get("enabled"):
                idle_min = self._safe_positive_float(cond4.get("minutes"))
                if idle_min > 0:
                    rem4 = max(0.0, last_match_mono + idle_min * 60.0 - now_mono)
                    max_rem = rem4 if max_rem is None else min(max_rem, rem4)

        actual_wait = min(wait_sec, max_rem) if max_rem is not None else wait_sec
        self._sleep_interruptible(actual_wait)
        if self._stop_event.is_set():
            return True
        return self._check_time_deadlines(
            sc_enabled, cond2, cond4, start_mono, last_match_mono, include_idle=include_idle
        )

    def run(self) -> None:
        start_mono = time.monotonic()
        # 遥测增量计数器与节流时间戳
        cycle_scan_delta = 0
        cycle_scan_cost_ms = 0.0
        last_scan_cost_ms = 0.0
        last_stats_emit_mono = start_mono

        def _record_scan(cost_ms: float) -> None:
            nonlocal cycle_scan_delta, cycle_scan_cost_ms, last_scan_cost_ms, last_stats_emit_mono
            cycle_scan_delta += 1
            cycle_scan_cost_ms += cost_ms
            last_scan_cost_ms = cost_ms

            now_mono = time.monotonic()
            if now_mono - last_stats_emit_mono < 0.5:
                return
            # 与主线程断连、置停互斥。停机后保留整批扫描数据，由 finally 统一结算。
            with self.task_result_lock:
                if self._stop_event.is_set():
                    return
                self.stats_updated.emit({
                    "run_id": self._run_id,
                    "scan_delta": cycle_scan_delta,
                    "scan_cost_delta_ms": cycle_scan_cost_ms,
                    "last_cost_ms": last_scan_cost_ms,
                    "elapsed_sec": now_mono - start_mono,
                })
                cycle_scan_delta = 0
                cycle_scan_cost_ms = 0.0
                last_stats_emit_mono = now_mono

        try:
            self._emit_state("scanning", "运行中...")
            task_match_counts: dict[str, int] = {}
            last_match_mono = start_mono
            stop_image_template = None

            sc = self._stop_conditions
            sc_enabled = sc.get("enabled", False)
            cond1 = sc.get("task_exec_count", {})
            cond2 = sc.get("run_time_limit", {})
            cond3 = sc.get("image_match_stop", {})
            cond4 = sc.get("no_match_timeout", {})

            # 仅运行时限约束点击过程；无匹配超时仍在原有检查点判定。
            click_stop = self._stop_event
            if sc_enabled and cond2.get("enabled"):
                minutes = self._safe_positive_float(cond2.get("minutes"))
                if minutes > 0:
                    click_stop = _DeadlineStopEvent(self._stop_event, start_mono + minutes * 60.0)

            # 预加载条件三的模板（仅在总开关和条件三均开启时加载）
            if sc_enabled and cond3.get("enabled"):
                img_path = cond3.get("image_path", "")
                if img_path:
                    stop_image_template = self._get_template(img_path)

            while not self._stop_event.is_set():
                # ===== 停止条件检查（总开关开启时才检查）=====
                if self._check_time_deadlines(
                    sc_enabled, cond2, cond4, start_mono, last_match_mono, include_idle=True
                ):
                    break

                # 1. 截全屏 (开始记录纯扫描耗时起点)
                t_scan_start = time.perf_counter()
                try:
                    screenshot = image_engine.take_screenshot()
                except Exception as e:
                    logger.error(f"截图失败: {e}")
                    self._emit_state("screenshot_error", "截图失败, 1秒后重试...")
                    if self._sleep_until_or_stop(
                        1.0, sc_enabled, cond2, cond4, start_mono, last_match_mono, include_idle=True
                    ):
                        break
                    continue

                # 条件三：识别到指定图片（截图成功后、遍历任务前）
                if sc_enabled and cond3.get("enabled") and stop_image_template is not None:
                    threshold = cond3.get("threshold", 90) / 100.0
                    if image_engine.find_template(screenshot, stop_image_template, threshold):
                        cost_ms = (time.perf_counter() - t_scan_start) * 1000.0
                        cycle_scan_delta += 1
                        cycle_scan_cost_ms += cost_ms
                        last_scan_cost_ms = cost_ms
                        self._emit_stop_condition("image_match_stop", "识别到指定停止图片，自动停止")
                        self._stop_event.set()
                        break

                # 2. 按列表从上到下顺序扫描
                matched = False
                scan_recorded = False
                for cfg in self._task_configs:
                    if self._stop_event.is_set():
                        break

                    click_count = self._safe_positive_int(cfg.get("click_count", 1))
                    if not click_count:
                        continue
                    template = self._get_template(cfg["image_path"])
                    if template is None:
                        continue

                    result = image_engine.find_template_with_score(
                        screenshot,
                        template,
                        cfg["threshold"] / 100.0,
                        search_region=cfg.get("search_region"),
                    )
                    if result is not None:
                        rx, ry, rw, rh = result[:4]
                        score = result[4]

                        # 纯扫描耗时统计终点：每帧仅计一次，且严格在延迟/移动/点击前采样
                        _record_scan((time.perf_counter() - t_scan_start) * 1000.0)
                        scan_recorded = True

                        # 3. 匹配成功 → 随机延迟（受运行时限截止截断）
                        _dmin, _dmax = cfg["delay_min"], cfg["delay_max"]
                        delay_ms = random.randint(_dmin, max(_dmin, _dmax))
                        self._emit_state(
                            "matched",
                            f"匹配到「{cfg['name']}」, 延迟 {delay_ms}ms 后点击",
                            task_name=cfg["name"],
                            delay_ms=delay_ms,
                        )
                        if self._sleep_until_or_stop(
                            delay_ms / 1000.0,
                            sc_enabled, cond2, cond4, start_mono, last_match_mono,
                            include_idle=False,
                        ):
                            break

                        # 预先计算冷却时间
                        _cmin = cfg.get("cooldown_min", 0)
                        _cmax = cfg.get("cooldown_max", 0)
                        cooldown_ms = random.randint(_cmin, max(_cmin, _cmax))

                        # 4. 尝试点击后不再复用当前截图，即使没有完成整组点击。
                        try:
                            click_results = self._click_task(
                                cfg, (rx, ry, rw, rh), click_count, click_stop
                            ) or []
                        except Exception as e:
                            logger.error(f"点击失败: {e}")
                            break

                        complete = len(click_results) == click_count
                        payload = {
                            "run_id": self._run_id,
                            "name": cfg["name"],
                            "score": round(score * 100, 1),
                            "clicks": click_results,
                            "delay_ms": delay_ms,
                            "cooldown_ms": cooldown_ms,
                        }
                        # 与主线程断开信号、置停互斥，单次结果只走信号或收尾属性之一。
                        with self.task_result_lock:
                            stopped = self._stop_event.is_set()
                            if stopped or (not complete and click_stop.is_set()):
                                if complete:
                                    self.final_task_trigger = payload
                                elif click_results:
                                    self.final_partial_clicks = payload
                                if not stopped:
                                    self._check_time_deadlines(
                                        sc_enabled, cond2, cond4, start_mono, last_match_mono, include_idle=False
                                    )
                                break
                            if not click_results:
                                break
                            if not complete:
                                # 设备中途失败，引擎仍运行。只上报已完成的点击。
                                payload["partial"] = True
                            self.task_triggered.emit(payload)
                        if not complete:
                            break

                        matched = True
                        # 从点击完成时开始计时，冷却结束后再检查无匹配超时。
                        last_match_mono = time.monotonic()

                        # 条件一：任务执行次数（达标即停，不再空等完整冷却）
                        if sc_enabled and cond1.get("enabled"):
                            task_name = cfg["name"]
                            target_name = cond1.get("task_name", "")
                            target_count = self._safe_positive_int(cond1.get("count"))
                            if target_count > 0 and task_name == target_name:
                                task_match_counts[task_name] = task_match_counts.get(task_name, 0) + 1
                                if task_match_counts[task_name] >= target_count:
                                    self._emit_stop_condition(
                                        "task_exec_count",
                                        f"「{task_name}」已执行 {target_count} 次，自动停止",
                                        task_name=task_name,
                                        count=target_count,
                                    )
                                    self._stop_event.set()
                                    break

                        if self._check_time_deadlines(
                            sc_enabled, cond2, cond4, start_mono, last_match_mono, include_idle=False
                        ):
                            break

                        # 5. 点击后冷却（受运行时限截止截断；冷却为 0ms 时不发射多余状态）
                        if cooldown_ms > 0:
                            self._emit_state(
                                "cooldown",
                                f"点击完成, 冷却 {cooldown_ms}ms",
                                task_name=cfg["name"],
                                cooldown_ms=cooldown_ms,
                            )
                            if self._sleep_until_or_stop(
                                cooldown_ms / 1000.0,
                                sc_enabled, cond2, cond4, start_mono, last_match_mono,
                                include_idle=False,
                            ):
                                break

                        # 6. 本轮结束, 跳出任务循环, 回到步骤1
                        break

                if not matched and not self._stop_event.is_set():
                    if not scan_recorded:
                        cost_ms = (time.perf_counter() - t_scan_start) * 1000.0
                        _record_scan(cost_ms)

                    self._emit_state("scanning", "运行中...")
                    if self._scan_interval > 0:
                        if self._sleep_until_or_stop(
                            self._scan_interval / 1000.0,
                            sc_enabled, cond2, cond4, start_mono, last_match_mono,
                            include_idle=True,
                        ):
                            break
        except Exception as e:
            self.failure_reason = str(e).strip() or type(e).__name__
            logger.exception(f"引擎线程异常退出: {e}")
        finally:
            self._template_cache.clear()
            # 循环退出后若有余量，缓存到实例属性供主线程原子结算，无需重复 emit 避免多线程时序下重复累加
            if cycle_scan_delta > 0:
                self.final_stats_delta = {
                    "run_id": self._run_id,
                    "scan_delta": cycle_scan_delta,
                    "scan_cost_delta_ms": cycle_scan_cost_ms,
                    "last_cost_ms": last_scan_cost_ms,
                    "elapsed_sec": time.monotonic() - start_mono,
                }
            self._emit_state("stopped", "已停止")
            image_engine.close_thread_sct()

    def _click_task(self, cfg: dict, match_region: tuple, count: int, stop_event) -> list:
        options = dict(move_speed=self._move_speed, click_speed=self._click_speed, stop_event=stop_event)
        if cfg.get("multi_region", False):
            return mouse_controller.click_in_regions(cfg["regions"], count=count, **options)
        region = match_region if cfg.get("click_on_match", False) else cfg["region"]
        if count == 1:
            return mouse_controller.click_in_region(*region, **options)
        return mouse_controller.click_in_region_multi(*region, count=count, **options)

    def _sleep_interruptible(self, seconds: float) -> None:
        """可被打断的 sleep，使用 Event.wait 实现毫秒级精确等待与即时响应 (BUG-07, BUG-10)."""
        self._stop_event.wait(timeout=max(0.0, seconds))

    def stop(self) -> None:
        self._stop_event.set()

