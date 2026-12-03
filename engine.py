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
                 stop_conditions: dict | None = None, run_id: int = 0, parent=None):
        super().__init__(parent)
        self._task_configs = task_configs
        self._scan_interval = scan_interval
        self._move_speed = move_speed
        self._click_speed = click_speed
        self._stop_conditions = stop_conditions or {}
        self._run_id = int(run_id)
        self._stop_event = threading.Event()
        self._template_cache: dict[str, object] = {}
        self._last_status_text: str = ""
        self._last_state_key: tuple | None = None
        self.final_stats_delta: dict = {}
        self.final_partial_clicks: dict | None = None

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
            if limit_min > 0 and (now_mono - start_mono) / 60.0 >= limit_min:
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
        try:
            self._emit_state("scanning", "运行中...")
            start_mono = time.monotonic()
            task_match_counts: dict[str, int] = {}
            last_match_mono = start_mono
            stop_image_template = None
            matched = False

            # 遥测增量计数器与节流时间戳
            cycle_scan_delta = 0
            cycle_scan_cost_ms = 0.0
            last_scan_cost_ms = 0.0
            last_stats_emit_mono = start_mono

            sc = self._stop_conditions
            sc_enabled = sc.get("enabled", False)
            cond1 = sc.get("task_exec_count", {})
            cond2 = sc.get("run_time_limit", {})
            cond3 = sc.get("image_match_stop", {})
            cond4 = sc.get("no_match_timeout", {})

            # 预加载条件三的模板
            if cond3.get("enabled"):
                img_path = cond3.get("image_path", "")
                if img_path:
                    stop_image_template = image_engine.load_template(img_path)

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
                result = None
                for cfg in self._task_configs:
                    if self._stop_event.is_set():
                        break

                    img_path = cfg["image_path"]
                    if img_path not in self._template_cache:
                        self._template_cache[img_path] = image_engine.load_template(img_path)
                    template = self._template_cache[img_path]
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

                        # 纯扫描耗时统计终点：严格在延迟/移动/点击前采样
                        cost_ms = (time.perf_counter() - t_scan_start) * 1000.0
                        cycle_scan_delta += 1
                        cycle_scan_cost_ms += cost_ms
                        last_scan_cost_ms = cost_ms

                        now_mono = time.monotonic()
                        if now_mono - last_stats_emit_mono >= 0.5 and cycle_scan_delta > 0:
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

                        # 4. 执行点击并采集物理落点列表
                        click_results: list[tuple[int, int, float, float]] = []
                        try:
                            click_count = cfg.get("click_count", 1)
                            if cfg.get("multi_region", False):
                                c = mouse_controller.click_in_regions(
                                    cfg["regions"],
                                    move_speed=self._move_speed,
                                    click_speed=self._click_speed,
                                    stop_event=self._stop_event,
                                    count=click_count,
                                )
                                if c:
                                    click_results.extend(c)
                            else:
                                c = None
                                if click_count > 0:
                                    tx_reg, ty_reg, tw_reg, th_reg = (
                                        (rx, ry, rw, rh) if cfg.get("click_on_match", False) else cfg["region"]
                                    )
                                    if click_count == 1:
                                        c = mouse_controller.click_in_region(
                                            tx_reg, ty_reg, tw_reg, th_reg,
                                            move_speed=self._move_speed,
                                            click_speed=self._click_speed,
                                            stop_event=self._stop_event,
                                        )
                                    elif click_count > 1:
                                        c = mouse_controller.click_in_region_multi(
                                            tx_reg, ty_reg, tw_reg, th_reg, count=click_count,
                                            move_speed=self._move_speed,
                                            click_speed=self._click_speed,
                                            stop_event=self._stop_event,
                                        )
                                if c:
                                    click_results.extend(c)
                        except Exception as e:
                            logger.error(f"点击失败: {e}")

                        # 移动或点击途中若被打断：不发射完整触发包，但若已有部分落点则留给主线程补记点击数 (Q12)
                        if self._stop_event.is_set():
                            if click_results:
                                self.final_partial_clicks = {
                                    "run_id": self._run_id,
                                    "name": cfg["name"],
                                    "clicks": list(click_results),
                                    "score": round(score * 100, 1),
                                }
                            break

                        # 若未产生任何有效点击（如底层失败），不发射触发记录
                        if not click_results:
                            continue

                        # 紧贴点击完成之后立即发射单次任务触发包
                        self.task_triggered.emit({
                            "run_id": self._run_id,
                            "name": cfg["name"],
                            "score": round(score * 100, 1),
                            "clicks": click_results,
                            "delay_ms": delay_ms,
                            "cooldown_ms": cooldown_ms,
                        })

                        matched = True
                        # 匹配成功后立即重置无匹配计时器（避免冷却计入空转时间）
                        last_match_mono = time.monotonic()

                        # 条件一：任务执行次数（达标即停，不再空等完整冷却）
                        if sc_enabled and cond1.get("enabled"):
                            task_name = cfg["name"]
                            target_name = cond1.get("task_name", "")
                            if task_name == target_name:
                                task_match_counts[task_name] = task_match_counts.get(task_name, 0) + 1
                                if task_match_counts[task_name] >= cond1["count"]:
                                    self._emit_stop_condition(
                                        "task_exec_count",
                                        f"「{task_name}」已执行 {cond1['count']} 次，自动停止",
                                        task_name=task_name,
                                        count=cond1["count"],
                                    )
                                    self._stop_event.set()
                                    break

                        if self._check_time_deadlines(
                            sc_enabled, cond2, cond4, start_mono, last_match_mono, include_idle=False
                        ):
                            break

                        # 5. 点击后冷却（受运行时限截止截断）
                        self._emit_state(
                            "cooldown",
                            f"点击完成, 冷却 {cooldown_ms}ms",
                            task_name=cfg["name"],
                            cooldown_ms=cooldown_ms,
                        )
                        if cooldown_ms > 0 and self._sleep_until_or_stop(
                            cooldown_ms / 1000.0,
                            sc_enabled, cond2, cond4, start_mono, last_match_mono,
                            include_idle=False,
                        ):
                            break

                        # 6. 本轮结束, 跳出任务循环, 回到步骤1
                        break

                if not matched and not self._stop_event.is_set():
                    cost_ms = (time.perf_counter() - t_scan_start) * 1000.0
                    cycle_scan_delta += 1
                    cycle_scan_cost_ms += cost_ms
                    last_scan_cost_ms = cost_ms

                    now_mono = time.monotonic()
                    if now_mono - last_stats_emit_mono >= 0.5 and cycle_scan_delta > 0:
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

                    self._emit_state("scanning", "运行中...")
                    if self._scan_interval > 0:
                        if self._sleep_until_or_stop(
                            self._scan_interval / 1000.0,
                            sc_enabled, cond2, cond4, start_mono, last_match_mono,
                            include_idle=True,
                        ):
                            break

            # 循环退出后若有余量，缓存到实例属性供主线程原子结算，无需重复 emit 避免多线程时序下重复累加
            if cycle_scan_delta > 0:
                delta_pkt = {
                    "run_id": self._run_id,
                    "scan_delta": cycle_scan_delta,
                    "scan_cost_delta_ms": cycle_scan_cost_ms,
                    "last_cost_ms": last_scan_cost_ms,
                    "elapsed_sec": time.monotonic() - start_mono,
                }
                self.final_stats_delta = delta_pkt
                cycle_scan_delta = 0
                cycle_scan_cost_ms = 0.0

            self._emit_state("stopped", "已停止")
        finally:
            image_engine.close_thread_sct()

    def _sleep_interruptible(self, seconds: float) -> None:
        """可被打断的 sleep，使用 Event.wait 实现毫秒级精确等待与即时响应 (BUG-07, BUG-10)."""
        self._stop_event.wait(timeout=max(0.0, seconds))

    def stop(self) -> None:
        self._stop_event.set()

