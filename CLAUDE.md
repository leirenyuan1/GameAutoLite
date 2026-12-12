# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 项目概览

GameAutoLite 是 Windows PyQt6 桌面工具：循环截屏、OpenCV 模板匹配、鼠标轨迹与按压点击，并提供停止条件、全局热键、悬浮窗、局域网手机监控与数据看板。当前实现包含 v4.1+ 看板排行限高与 `FullTaskStatsDialog` 全量明细、鼠标 1ms 计时分辨率申请与 `_micro_move` 连击微步进、统一原生浅底深字 `QToolTip`，以及单文件浏览器演示 `docs/index.html`。

`docs/index.html` 是纯前端浏览器模拟演示：预置任务、分数、轨迹与手机界面均为示例数据，不控制真实桌面，不发起外部请求；网页保存状态与桌面配置相互独立。

## 常用命令、打包规范与回归测试

源码运行：

~~~~powershell
git clone https://github.com/leirenyuan1/GameAutoLite.git
cd GameAutoLite
python -m pip install -r requirements.txt
python main.py
python main.py --admin
~~~~

首次启动会按程序流程请求 UAC 提权；`--admin` 用于已提权实例。`main.py` 在提权后创建命名互斥体 `Local\GameAutoLite_SingleInstance`，避免重复进程造成配置与全局热键冲突。

Python 离屏回归命令：

~~~~powershell
python -B -m unittest discover -s tests -v
~~~~

当前 `tests/` 下包含 `test_dashboard_limits.py`、`test_refactor_regressions.py`、`test_config_and_scheme.py`、`test_engine_and_mouse.py`、`test_remote_server.py`、`test_ui_edge_cases.py` 与 `test_core_modules.py` 共 7 个测试文件（以及共享隔离助手 `_test_helpers.py`；测试总数以实际发现数量为准）。测试使用 `QT_QPA_PLATFORM=offscreen`、临时目录和热键桩，只在主动运行时执行，不随应用启动或打包自动运行。

浏览器 Demo 回归命令：

~~~~powershell
node tests/phase4_regressions.cjs all --playwright <playwright模块路径> --out <临时输出目录>
~~~~

浏览器套件当前为 70 项；以运行输出为准。它离线加载 `docs/index.html` 并阻断外部请求；默认输出目录 `tests/phase4-results/` 已由 `.gitignore` 忽略。

安装项目依赖及 PyInstaller：

~~~~powershell
python -m pip install -r requirements.txt
python -m pip install pyinstaller
~~~~

打包期间仅临时收缩当前 PowerShell 进程的 `$env:PATH`，并在 `finally` 中恢复，不修改系统全局 `PATH`。只以 `main.py` 为入口并添加 `icon.ico`；不要把仓库根目录、`tests/` 或 `docs/` 放进 `--add-data`。发布前检查 `dist/GameAutoLite/` 没有误带本项目测试和演示文件。

~~~~powershell
$python = (Get-Command python).Source
$pythonDir = Split-Path -Parent $python
$originalPath = $env:PATH
try {
    $env:PATH = "$env:SystemRoot\System32;$env:SystemRoot;$pythonDir;$(Join-Path $pythonDir 'Scripts');$PWD"
    & $python -m PyInstaller --noconfirm --windowed --icon=icon.ico --name=GameAutoLite --add-data "icon.ico;." main.py
} finally {
    $env:PATH = $originalPath
}
~~~~

`config.json` 与 `screenshots/` 位于程序目录；`config_manager.save_config()` 通过临时文件和 `os.replace` 原子写配置。

## 架构分层

### 入口与主窗口

- `main.py`：日志 → UAC 提权 → 单实例锁 → 强制 `QT_SCALE_FACTOR=1` → QApplication + `CheckboxStyle` → `MainWindow`。
- `main_window.py`：`SideBar + QStackedWidget` 五页结构（任务列表 / 停止条件 / 全局设置 / 远程监控 / 数据看板，索引 0~4）。持有任务卡片、`EngineThread`、`HotkeyManager`、远程 HTTP 服务与悬浮窗，负责配置加载装配、引擎启停、跨页协调和窗口生命周期。停止条件控件联动与序列化位于 `StopConditionsPage`，设置控件读写位于 `SettingsPage`，方案交互位于 `pages/scheme_io.py`；主窗口仍保留子控件快捷引用、委托方法与 `@property _stop_image_path` 代理。加载配置时先应用设置，再恢复置顶/`_restore_hotkeys()`/常驻悬浮窗；构建任务卡片后调用 `_refresh_stop_task_combo()`，再恢复停止条件。

### 核心层（不依赖 Qt Widgets）

- `engine.py`：`EngineThread(QThread)` 携带单次运行标识 `run_id`，循环“截图 → 按任务顺序匹配 → 随机延迟 → 点击 → 冷却”。停止条件由 `sc_enabled` 总开关控制，统一采用 `time.monotonic()` 计时并在延迟/冷却/扫描等待期间按运行时间上限截断（`_sleep_interruptible` / `_sleep_until_or_stop`）。信号包括 `state_changed(run_id, state, detail)`、`stop_condition_triggered(run_id, reason)`、`status_update`、`stop_condition_met`、`stats_updated`（500ms 节流）与 `task_triggered`。失败模板的 `None` 结果写入 `_template_cache`，缓存仅在本轮引擎运行有效；`click_count <= 0` 不执行点击。连击中途被中断时的部分点击存入 `final_partial_clicks`，连同余量 `final_stats_delta` 在线程退出后供主线程收割，finally 中关闭当前线程截图句柄。
- `image_engine.py`：用线程局部存储复用当前线程的 mss 实例，`close_thread_sct()` 显式释放 GDI；截图使用 `np.frombuffer + cv2.cvtColor(BGRA2BGR)` 单次转换，失败会关闭句柄重建重试一次，再失败回退 `PIL.ImageGrab.grab()`。中文路径模板读取使用 `np.fromfile + cv2.imdecode`（框选截图保存则由 `pages/utils.py` 的 `capture_screen_region_image()` 使用 `cv2.imencode` 配合 `config_manager._write_bytes_atomic()` 原子落盘）；不要直接调用 `cv2.imread`/`cv2.imwrite`。`find_best_match` / `find_template_with_score` 支持 `search_region`，返回值始终是换算回全屏的绝对物理坐标 `(x, y, w, h, score)`。
- `mouse_controller.py`：随机轨迹与点击核心。区域内均匀随机取点、四阶贝塞尔曲线、控制点随机偏移、路径抖动、惯性速度曲线、真实按下/停留/松开。严禁替换为封装 click 或取区域中心点，不要简化随机性。
- `overlay_selector.py`：全屏框选器，冻结底图、选区镂空原色、4 倍准星放大镜；`get_region`（单选）、`get_regions`（多选 Enter/Backspace）、`get_region_with_image`（框选同时从冻结帧内存切片）。用独立 QEventLoop 阻塞等待。
- `config_manager.py`：`config.json` 原子写入（唯一 `.tmp` + `os.replace`，失败清理 `.tmp` 并返回 `bool`）；`load_config_status()` / `load_config_result()` 区分缺文件、IO 读取异常（`OSError` 仅告警不误建备份并标记保护原文件）与坏配置，损坏 JSON 或非 dict 根节点会自动备份为 `*.corrupt.<timestamp>.bak` 后回退默认配置（若备份失败同样标记保护原文件）。本地上传图通过 `archive_local_image()` 按内容 `sha256` 前 8 位生成 `stem_hash8.ext` 并原子写入去重归档到 `screenshots/`；`.galt` 方案文件采用临时文件原子写入与两阶段事务导入，导出副本剔除本机绝对 `image_path` 仅内嵌 base64 并按相同规则还原。配置结构为 `{"settings": {...}, "tasks": [...]}`，看板历史在 `settings.stats_history`。
- `remote_server.py`：多线程 HTTP 服务，从 8080 起尝试最多 10 个端口（Windows 下禁用 `allow_reuse_address` 确保端口冲突探测准确），客户端连接设 10s 超时，`_safe_write()` 吞掉客户端早断异常；`/screenshot` 带 400ms JPEG 短缓存与 1280px 限宽等比缩放。手机端模板位于 `pages/remote_template.py` 的 `MOBILE_HTML_TEMPLATE` 普通字符串常量（内含兼容无痕模式的 `localStorage` `try...catch` 封装、基于 `AbortController` 的超时控制与未鉴权时隐藏操作卡片），跨层按需导入且无循环依赖；不要改为 f-string 或外部 HTML。`/toggle` 解析可选 `action`（`start`/`stop`/`toggle`）后经 `QMetaObject.invokeMethod(..., Qt.ConnectionType.QueuedConnection)` 转发主线程 `_handle_remote_action`。
- `hotkey_manager.py`：`keyboard` 全局热键，回调在钩子线程，必须用 `invokeMethod(QueuedConnection)` 转发主线程。

### UI 层

- `pages/`：任务列表、停止条件、全局设置、远程监控、数据看板；还包含 `remote_template.py`、`scheme_io.py` 与 `utils.py`。`DashboardPage` 是 `QScrollArea`，维护 session/history 模型；`get_scatter_snapshot()` 与 `get_full_stats_snapshot()` 是弹窗读取数据的只读接口。
- `widgets/`：`task_card.py`、`sidebar.py`、`floating_widget.py`、`hotkey_capture_dialog.py`、`nav_item.py`，以及抽离的 `dashboard_charts.py`（`ScatterPoint`、物理坐标纯函数、`make_dashboard_card`、`TrendChartWidget`、`ClickScatterWidget`、`ClickScatterDialog`、`FullTaskStatsDialog`）和 `match_highlight_overlay.py`。`task_card.py` 保留 `_MatchHighlightOverlay` 兼容别名。
- `styles/`：`colors.py`、`qss.py`、SVG 图标库 `icons.py`、`checkbox_style.py`（必须在 QApplication 创建后设置）。`get_secondary_btn_qss()` 保留 `padding`/`hover_color` 参数；`get_tooltip_qss()` 使用白底 `#FFFFFF`、边框 `#D6E9FA`、正文 `#1A2B3C` 的原生浅底深字气泡。

### 演示与测试资源

- `docs/index.html` 是单文件浏览器 Demo，存储键为 `gameautolite.demo.config.v1` 和 `gameautolite.demo.stats.v1`；网页状态与桌面配置相互独立。`docs/assets/` 中四张 SVG 是文档示意图，预置内容为模拟数据。`tests/` 是主动运行的开发回归，不由 `main.py` 启动或打入桌面包。

## 关键设计约定

- **坐标与 DPI**：`main.py` 为全局强制 `QT_SCALE_FACTOR=1`（确保主进程与各组件使用一致物理像素坐标）；应用级 ToolTip 样式由 `main.py` 调用 `get_tooltip_qss()` 设置；overlay、`mss` 与 Win32 鼠标 API 共用物理像素坐标约定。overlay 与命中高亮均通过 `screen.devicePixelRatio()` 处理缩放转换；看板散点按屏幕物理尺寸 Letterbox 等比映射。新增截图、鼠标或看板坐标功能沿用此契约。多屏、混合 DPI、热插拔需真机验证。
- **状态文本协议**：引擎主链路优先通过结构化信号 `state_changed(run_id, state, detail)` 与 `stop_condition_triggered(run_id, reason)` 驱动 UI，同时保留 `status_update` / `stop_condition_met` 中文状态日志输出。`MainWindow` 通过 `_run_generation` 过滤陈旧信号，`_on_status_update()` 对旧文本路径采用锚定判断，`_parse_stop_reason_lines()` 委托停止条件页以锚定正则解析原因（避免任务名含 `」` 或 `运行中` 误判）。改动引擎状态或信号协议时同步检查上述消费者。
- **远程状态协议**：`_remote_status_cache` 包含 `icon1/2/3`（`{"key","color"}`）、`line1/2/3`、`is_running`、`stop_reason`、`run_duration`、`total_matches`。`_set_sidebar_icon()` 是同步侧栏图标和 `_status_icons` 的唯一写入口。远程页面 JS 的渲染协议与 `pages/remote_template.py` 保持一致。
- **远程鉴权**：`start_server()` 每次启动生成不持久化的 `secrets.token_urlsafe(9)`。GET `/` 与 `/ping` 豁免；GET `/status`、`/screenshot` 和 POST `/toggle` 要求 `X-Auth-Token`，用 `hmac.compare_digest` 比较，空 token 拒绝。手机端链接以 `#tk=<token>` 传递令牌，401 后暂停轮询并显示令牌输入卡。JSON、页面和成功截图响应设置 `Cache-Control: no-store`；截图准备失败的 500 文本响应不带该头。
- **线程安全**：引擎、keyboard 钩子及 HTTP 请求线程不得操作 Qt 控件或调用 `styles/icons.py` 的 `QPixmap`/`QIcon`；使用 Qt 信号或 `QMetaObject.invokeMethod(..., Qt.ConnectionType.QueuedConnection)` 回到主线程。
- **引擎生命周期**：`_start_engine()` 启动前校验任务名、模板可加载性及全无效停止条件二次确认。常规 `_stop_engine()` 先断开信号再等待最多 3 秒，超时设置 `_engine_dying`，并补检查 `not old_engine.isRunning()` 防止微秒级竞态卡死；触发条件停止后在 800ms 窗口内防抖热键重开。关窗 `closeEvent()` 在引擎等待超时后只记日志，不设置同一超时标志；不要混淆两条路径。
- **遥测单一信源**：`stats_updated` 最多每 500ms 聚合一包，`task_triggered` 在实际完整点击完成后发出。线程退出余量保存于 `final_stats_delta`，连击中断未计次点击保存于 `final_partial_clicks`，主线程断开信号后统一收割并经 `_finalize_stopped_engine()` 归档（部分点击仅记点击与散点，不计匹配与得分），不从 worker 末尾重复 emit。`on_engine_stopped()` 合并 session/history，`load_stats_history()` 对负数/布尔/NaN/Inf 进行净洗，`export_stats_history()` 在历史加载损坏时返回空快照，改名通过 `on_task_renamed()` 合并统计。
- **任务字段与 ROI**：`CollapsibleTaskCard.to_dict()` 包含 `name, enabled, image_path, threshold, search_region, region, click_on_match, multi_region, regions, click_count, delay_min, delay_max, cooldown_min, cooldown_max`。`search_region` 是模板匹配 ROI；`region`/`regions` 是点击区域；`click_on_match` 表示点击匹配框。不要混淆三种范围。`from_dict()` 兼容旧延迟与点击模式字段；图片路径交给 `QPixmap` 前需由调用方确认类型。
- **鼠标移动与点击契约**：区域内均匀随机选点，`_bezier_move()` 使用四阶贝塞尔曲线，控制点最大偏移按 `max(2, min(120, int(dist * 0.35)))` 自适应，并沿加减速时间轴查表推进；`_high_res_timer()` 请求 `timeBeginPeriod(1)`，但不保证操作系统每次调度都达到 1ms。连击第 2 至 N 次使用带 `±1px` 微颤的 `_micro_move()`；`click_in_regions(..., count)` 在同次连击固定于一个选中区域。保留随机取点、路径微抖和按下/停留/松开步骤，不替换为中心点或直线。`_real_click()` 在 `finally` 中松开；移动速度使用 `max(0.1, float(speed))` 防护；`click_in_region()` 与 `click_in_region_multi()` 对 `w <= 0 or h <= 0` 早退；落点上界为 `[x, x + max(0, w - 1)]`。
- **看板全量统计**：`task_stats` 保留全量历史，不裁剪。有效任务 `<= 6` 时全展示；多于 6 个时显示 Top 5 与「其他 (共N项)」，并提供「查看全部 (N)」`FullTaskStatsDialog`。弹窗使用 `get_scatter_snapshot()`/`get_full_stats_snapshot()` 只读快照取数，不跨模块读取私有属性；声明 `WA_QuitOnClose=False` 与 `WA_DeleteOnClose`。排行分母为 `max(total_matches, sum_m)`，`QFontMetrics` 动态计算 `lbl_s` 宽度，`lbl_n` 使用 11px；不恢复固定 `setFixedWidth(135)`。`_update_history_clicks_display()` 不调用 `refresh_data()`，避免重置弹窗滚动条。
- **设置与停止条件容错**：`MainWindow._load_config()` 处理配置根类型；先恢复设置，再处理任务卡片，调用 `_refresh_stop_task_combo()` 后才 `apply_stop_conditions(sc if isinstance(sc, dict) else {})`。`SettingsPage.apply_ui_settings()` 校验 dict、使用 `bool(...)` 归一化复选值，数值解析排除 bool；只对相关控件局部屏蔽信号，扫描间隔保留合法 0ms。`StopConditionsPage.apply_stop_conditions()` 的 `_safe_threshold` 使用 `math.isfinite` 并捕获 `OverflowError`。
- **配置故障处理与缺图保护**：`config_manager.load_config_status()` / `load_config_result()` 区分文件不存在、临时 `OSError`（仅提示不误建 `.corrupt.*.bak`，并在主窗口置 `_config_save_blocked=True` 暂停自动保存以防默认配置冲掉原文件）与 JSON/结构损坏；损坏 JSON 或非 dict 根节点会自动备份为 `*.corrupt.<timestamp>.bak` 后回退默认配置（若备份失败同样锁定自动保存），并在 `MainWindow.showEvent()`（非 offscreen 模式）延迟弹窗提示。`tasks` 或历史字段异常时逐项过滤并保留合法部分。任务卡片与停止条件页遇到缺失或损坏图片文件时保留原路径并提示未找到，不因保存而静默清空路径。
- **方案导入**：`pages/scheme_io.py` 采用两阶段事务：先校验 `tasks` 为列表并预构建任务、校验图片与停止条件，再截取回滚快照执行清空与恢复，任一步失败自动回滚；停止条件“否”按钮用 `NoRole` 且 Esc 可取消；新增模式不静默清空停止条件；`kept_names` 防同文件重名错绑；`restore_stop_image(..., None)` 避免旧停止图残留；导出时会统计并提示未内嵌的缺图任务；导入结束调用 `_save_config()`。
- **配置保存与关窗**：`_save_config(notify_on_error=...)` 先同步设置并保存统计历史，磁盘写入失败时返回 `False` 并按需弹窗告警。`closeEvent()` 按实现注销热键、抑制悬浮窗、关闭卡片高亮与看板详情弹窗及 `QToolTip`；若引擎运行则断开信号、停止、等待并收割遥测；之后同步设置、异步停止远程服务、仅在有效拖动后保存并关闭悬浮窗、保存配置、关闭当前线程 `mss` 句柄，再调用基类。
- **窗口与排版**：主窗口最小尺寸 550×500；看板 KPI 为 2×2，卡片允许缩至可用宽度。排行文本用 `QFontMetrics`/`setMinimumWidth` 适配，不以固定宽度静默裁切。
- **Tooltip 与样式**：沿用 `styles/qss.py:get_tooltip_qss()` 的白底深字原生气泡。容器背景使用类型或 `objectName` 作用域选择器，避免污染后代或原生 `QToolTip`；切页、关闭弹窗和选区时调用 `QToolTip.hideText()`。保留应用级样式入口与独立窗口的必要样式。
- **选区竞态**：`MainWindow._is_selecting` 阻止并发框选；`_toggle_engine()` 首行拦截 `_suppress_floating`/`_is_selecting`。`prepare_selection_mode()` 异常时回滚；隐藏前停 `_preview_timer`、清理卡片高亮、悬浮窗动画与 Tooltip。主窗/悬浮窗/散点弹窗/完整统计弹窗任一可见并隐藏时处理事件、调用 `_flush_dwm()`；恢复时恢复窗口、raise 弹窗并复位 DWM 属性。显卡与驱动残影表现以实测为准。
- **高亮计时器**：`CollapsibleTaskCard._highlight_timer` 只连接 `_close_overlay_only()`，不提前中断测试按钮的 2 秒回显；显式调用 `close_highlight_overlay()` 仍会立即关闭 overlay。
- **离屏测试隔离**：构造 `MainWindow` 或运行离屏测试，复用 `tests/_test_helpers.py` 的 `setup_isolated_env()`，除隔离 `CONFIG_FILE`、`load_config`、`save_config` 并禁用真实热键，还须把 `SCREENSHOTS_DIR` 打桩到临时目录，覆盖按值导入的所有模块：`config_manager`、`pages.stop_conditions_page`、`widgets.task_card`（及 `main_window` 的配置读写桩）。不得读写项目的 `config.json` 或 `screenshots/`。
- **图标规范**：新增图标只扩展 `styles/icons.py` 的 `_BODY`；桌面使用 `set_label_icon`/`button_icon`/`IconButton`，手机端由 `pages/remote_template.py` 读取 `_BODY` 生成内联 SVG 并使用 `currentColor`。后台线程不渲染 `QPixmap`/`QIcon`。

## 验收与回归检查

- 运行 `python -B -m unittest discover -s tests -v`。测试使用离屏 Qt、临时路径与热键桩；7 个测试文件覆盖看板限高与统计净洗、重构回归、图片哈希归档与事务导入、引擎单调时钟截断与部分点击、远程指令与并发安全、UI 细节与悬浮窗状态，以及图像匹配/ROI、框选器、高亮浮窗与热键管理核心模块，测试数量以实际发现为准。
- 离屏构造主窗口时按上文“离屏测试隔离”约定执行；不得使用仓库默认配置或截图路径。
- 浏览器回归运行 `node tests/phase4_regressions.cjs all --playwright <playwright模块路径> --out <临时输出目录>`；测试数量以运行结果为准。桌面端与浏览器 Demo 的验证范围不可互相替代。
- 保留核心回归检查：任务卡片 `to_dict/from_dict`、启用状态与 ROI 往返；主窗口五页、无启用任务及启停控件；引擎多任务循环使用假截图和假点击；看板 420px 历史行宽；overlay DPR 与冻结帧切片；远程令牌正确/错误/空值分支。
- 真机另行检查 UAC 提权、单实例、真实截图和鼠标输入、`mss` 失败回退、高 DPI overlay、手机端 401 令牌输入及网络恢复。未验证的功能不要从浏览器 Demo 推断桌面表现。
