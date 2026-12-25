"""远程监控 HTTP 服务鉴权、显式动作、断连保护与网卡优先级回归测试。"""
import io
import json
import shutil
import subprocess
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock, patch


class _FakeRequest:
    def __init__(self, raw_http: bytes):
        self._in = io.BytesIO(raw_http)
        self._out = io.BytesIO()

    def makefile(self, mode: str, *_args, **_kwargs):
        if "r" in mode:
            return self._in
        return self._out

    def sendall(self, data: bytes):
        self._out.write(data)


def _parse_http_response(raw: bytes) -> tuple[int, dict[str, str], bytes]:
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    status_code = int(lines[0].split(" ", 2)[1])
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return status_code, headers, body


class RemoteServerTests(unittest.TestCase):
    def setUp(self):
        self.dummy_win = SimpleNamespace(
            _remote_status_lock=threading.Lock(),
            _remote_status_cache={
                "icon1": {"key": "zap", "color": "#7A9AB8"},
                "line1": "就绪",
                "icon2": {"key": "mouse", "color": "#7A9AB8"},
                "line2": "—",
                "icon3": {"key": "timer", "color": "#7A9AB8"},
                "line3": "—",
                "is_running": False,
                "stop_reason": "",
                "run_duration": "00:00:00",
                "total_matches": 0,
            },
        )
        self.fake_server = SimpleNamespace(
            main_window=self.dummy_win,
            token="secret-token-123",
        )

    def _dispatch(
        self,
        path: str,
        method: str = "GET",
        headers: dict | None = None,
        body: bytes = b"",
    ) -> tuple[int, dict[str, str], bytes]:
        import remote_server

        hdrs = dict(headers or {})
        hdrs.setdefault("Host", "127.0.0.1:8080")
        if body:
            hdrs.setdefault("Content-Length", str(len(body)))
        head_lines = [f"{method} {path} HTTP/1.1"]
        for k, v in hdrs.items():
            head_lines.append(f"{k}: {v}")
        raw_req = ("\r\n".join(head_lines) + "\r\n\r\n").encode("utf-8") + body
        req = _FakeRequest(raw_req)
        remote_server.StatusHandler(req, ("127.0.0.1", 54321), self.fake_server)
        return _parse_http_response(req._out.getvalue())

    def test_auth_exempt_and_token_protected_routes(self):
        code, headers, html = self._dispatch("/")
        self.assertEqual(code, 200)
        self.assertEqual(headers.get("cache-control"), "no-store")
        self.assertIn(b"safeGetToken", html)

        code, _, raw = self._dispatch("/ping")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw.decode("utf-8")), {"status": "ok"})

        for path, method in (("/status", "GET"), ("/screenshot", "GET"), ("/toggle", "POST")):
            code, _, _ = self._dispatch(path, method=method)
            self.assertEqual(code, 401)
            code, _, _ = self._dispatch(path, method=method, headers={"X-Auth-Token": "wrong"})
            self.assertEqual(code, 401)

        self.fake_server.token = ""
        code, _, _ = self._dispatch("/status", headers={"X-Auth-Token": ""})
        self.assertEqual(code, 401)

        self.fake_server.token = "secret-token-123"
        code, _, raw = self._dispatch("/status", headers={"X-Auth-Token": "secret-token-123"})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw.decode("utf-8"))["line1"], "就绪")

    def test_toggle_parses_explicit_action(self):
        import remote_server

        with patch.object(remote_server.QMetaObject, "invokeMethod") as mock_invoke:
            code, _, raw = self._dispatch(
                "/toggle",
                method="POST",
                headers={"X-Auth-Token": "secret-token-123", "Content-Type": "application/json"},
                body=json.dumps({"action": "stop"}).encode("utf-8"),
            )
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(raw.decode("utf-8"))["action"], "stop")
            self.assertEqual(mock_invoke.call_args.args[1], "_toggle_engine")

            self.dummy_win._handle_remote_action = lambda _act: None
            code, _, raw = self._dispatch(
                "/toggle",
                method="POST",
                headers={"X-Auth-Token": "secret-token-123", "Content-Type": "application/json"},
                body=json.dumps({"action": "start"}).encode("utf-8"),
            )
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(raw.decode("utf-8"))["action"], "start")
            self.assertEqual(mock_invoke.call_args.args[1], "_handle_remote_action")

    def test_invalid_toggle_request_never_dispatches_a_switch(self):
        import remote_server

        self.dummy_win._handle_remote_action = Mock()
        auth = {"X-Auth-Token": self.fake_server.token}
        with patch.object(remote_server.QMetaObject, "invokeMethod") as invoke:
            for path, body, headers in (
                ("/toggle?action=", b"", {}), ("/toggle?action=unknown", b"", {}),
                ("/toggle", b'{"action": "stop"', {}), ("/toggle", b'{"action":false}', {}),
                ("/toggle", b'[]', {}), ("/toggle", b'{}', {"Content-Length": "50"}),
                ("/toggle", b"", {"Content-Length": "-1"}),
                ("/toggle", b"", {"Content-Length": "invalid"}),
                ("/toggle", b"", {"Content-Length": "4097"}),
            ):
                with self.subTest(path=path, body=body, headers=headers):
                    code, _, _ = self._dispatch(path, "POST", auth | headers, body)
                    self.assertEqual(code, 400)
                    invoke.assert_not_called()
            for path, body, expected in (
                ("/toggle", b"", "toggle"), ("/toggle", b"{}", "toggle"),
                ("/toggle?action=start", b'{"action":" STOP "}', "stop"),
            ):
                code, _, raw = self._dispatch(path, "POST", auth, body)
                self.assertEqual(code, 200)
                self.assertEqual(json.loads(raw)["action"], expected)
            self.assertEqual(invoke.call_count, 3)

    def test_broken_pipe_during_write_is_swallowed_safely(self):
        from remote_server import StatusHandler

        # 默认无缓冲写入使用 sendall，第一次发响应头，第二次发正文。
        for fail_at in (1, 2):
            with self.subTest(fail_at=fail_at):
                req = _FakeRequest(b"GET /ping HTTP/1.1\r\nHost: localhost\r\n\r\n")
                writes = [None] * (fail_at - 1) + [BrokenPipeError("client disconnected")]
                with patch.object(req, "sendall", side_effect=writes) as send:
                    StatusHandler(req, ("127.0.0.1", 54321), self.fake_server)
                    self.assertEqual(send.call_count, fail_at)

    def test_ip_priority_ordering(self):
        import remote_server

        self.assertTrue(remote_server._is_blacklisted_ip("127.0.0.1"))
        self.assertTrue(remote_server._is_blacklisted_ip("169.254.1.2"))
        self.assertFalse(remote_server._is_blacklisted_ip("192.168.1.10"))
        self.assertLess(remote_server._ip_priority("192.168.1.10"), remote_server._ip_priority("100.80.1.2"))
        self.assertLess(remote_server._ip_priority("100.80.1.2"), remote_server._ip_priority("198.18.0.1"))

    def test_socket_timeout_port_reuse_and_query_action_parsing(self):
        import sys
        import remote_server

        if sys.platform == "win32":
            self.assertFalse(remote_server.RemoteHTTPServer.allow_reuse_address)

        timeouts = []

        class _TimedFakeRequest(_FakeRequest):
            def settimeout(self, val):
                timeouts.append(val)

        raw_req = b"GET /ping HTTP/1.1\r\nHost: 127.0.0.1:8080\r\n\r\n"
        req = _TimedFakeRequest(raw_req)
        remote_server.StatusHandler(req, ("127.0.0.1", 54322), self.fake_server)
        self.assertEqual(timeouts, [10.0])

        with patch.object(remote_server.QMetaObject, "invokeMethod"):
            code, _, raw = self._dispatch(
                "/toggle?foo=1&action=stop",
                method="POST",
                headers={"X-Auth-Token": "secret-token-123"},
            )
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(raw.decode("utf-8"))["action"], "stop")

    def test_failed_thread_start_releases_bound_server(self):
        import remote_server

        with patch.object(remote_server, "RemoteHTTPServer") as factory, \
                patch.object(remote_server, "threading") as threads, \
                patch.object(remote_server.secrets, "token_urlsafe", return_value="test"):
            threads.Thread.return_value.start.side_effect = RuntimeError("线程创建失败")
            with self.assertRaisesRegex(RuntimeError, "线程创建失败"):
                remote_server.start_server(self.dummy_win)
            factory.return_value.server_close.assert_called_once_with()
            factory.return_value.shutdown.assert_not_called()

    def test_ui_failure_stops_service_and_blocks_restart_until_closed(self):
        from pages.remote_monitor_page import RemoteMonitorPage

        # 仅调用页面逻辑，主窗、控件、定时器和服务均为替身。
        page = Mock(_server=None, _shutdown_thread=None)
        page._stop_service = RemoteMonitorPage._stop_service.__get__(page)
        page._update_ui_running.side_effect = RuntimeError("界面初始化失败")
        server, thread = self.fake_server, object()
        with patch("remote_server.start_server", return_value=(server, thread, 8080)) as start, \
                patch("remote_server.stop_server_async") as stop:
            RemoteMonitorPage._toggle_service(page)
            stop.assert_called_once_with(server, thread)
            self.assertIsNone(page._server)
            self.assertIsNone(page._thread)
            self.assertIsNone(page._port)
            self.assertIsNone(page._token)
            self.assertIsNone(page._main_win._remote_server)
            self.assertIsNone(page._main_win._remote_thread)
            page._update_ui_stopped.assert_called_once_with()
            page.chk_toggle.setChecked.assert_called_with(False)
            page._shutdown_timer.start.assert_called_once()

            stop.return_value.is_alive.side_effect = [True, False]
            RemoteMonitorPage._check_shutdown(page)
            RemoteMonitorPage._toggle_service(page)
            start.assert_called_once()
            page.chk_toggle.setEnabled.assert_called_with(False)
            RemoteMonitorPage._check_shutdown(page)
            page._shutdown_timer.stop.assert_called_once()
            page.chk_toggle.setEnabled.assert_called_with(True)
            page._update_ui_running.side_effect = None
            RemoteMonitorPage._toggle_service(page)
            self.assertEqual(start.call_count, 2)
            self.assertIs(page._main_win._remote_server, server)

    def test_address_change_and_stop_reset_copy_feedback(self):
        from pages.remote_monitor_page import RemoteMonitorPage

        page = Mock(_server=self.fake_server, _port=8080, _token="test")
        page._set_access_url = RemoteMonitorPage._set_access_url.__get__(page)
        page._restore_copy_btn = RemoteMonitorPage._restore_copy_btn.__get__(page)
        RemoteMonitorPage._on_ip_selected(page, "192.168.1.20")
        self.assertEqual(page._current_url, "http://192.168.1.20:8080/#tk=test")
        page._update_qrcode.assert_called_once_with(page._current_url)
        page._copy_btn_timer.stop.assert_called_once()
        page.btn_copy.setText.assert_called_with("复制链接")
        page.btn_copy.setEnabled.assert_called_with(True)
        RemoteMonitorPage._update_ui_stopped(page)
        self.assertEqual(page._current_url, "")
        page.label_url.setText.assert_called_with("")
        page.qrcode_label.clear.assert_called_once()
        self.assertEqual(page._copy_btn_timer.stop.call_count, 2)

    def _request_fake_screenshot(self):
        return self._dispatch("/screenshot", headers={"X-Auth-Token": self.fake_server.token})

    def test_simultaneous_screenshots_share_one_capture(self):
        # 让首个模拟截图等到第二个请求争用缓存锁，避免靠 sleep 猜测线程时序。
        lock = threading.Lock()
        waiting = threading.Event()

        class CacheLock:
            def __enter__(self):
                if not lock.acquire(blocking=False):
                    waiting.set()
                    lock.acquire()

            def __exit__(self, *_):
                lock.release()

        def capture():
            self.assertTrue(waiting.wait(3))
            return SimpleNamespace(shape=(480, 640, 3))

        self.fake_server._screenshot_cache_lock = CacheLock()
        with patch("remote_server.take_screenshot", side_effect=capture) as take, \
                patch("remote_server.close_thread_sct") as close, \
                patch("remote_server.cv2.imencode", return_value=(True, memoryview(b"jpeg"))) as encode, \
                ThreadPoolExecutor(max_workers=2) as pool:
            requests = [pool.submit(self._request_fake_screenshot) for _ in range(2)]
            for request in requests:
                code, _, data = request.result(timeout=5)
                self.assertEqual((code, data), (200, b"jpeg"))
            take.assert_called_once_with()
            encode.assert_called_once()
            close.assert_called_once_with()

    def test_screenshot_error_retry_and_cache_expiry(self):
        self.fake_server._screenshot_cache_lock = threading.Lock()
        frame = SimpleNamespace(shape=(480, 640, 3))
        with patch("remote_server.take_screenshot", side_effect=[RuntimeError(), frame, frame]) as take, \
                patch("remote_server.close_thread_sct") as close, \
                patch("remote_server.cv2.imencode") as encode, patch("remote_server.time") as clock:
            encode.side_effect = [(True, memoryview(b"first")), (True, memoryview(b"second"))]
            clock.monotonic.return_value = 10.0
            self.assertEqual(self._request_fake_screenshot()[0], 500)
            self.assertEqual(self._request_fake_screenshot()[2], b"first")
            clock.monotonic.return_value = 10.3
            self.assertEqual(self._request_fake_screenshot()[2], b"first")
            clock.monotonic.return_value = 10.5
            self.assertEqual(self._request_fake_screenshot()[2], b"second")
            self.assertEqual(take.call_count, 3)
            self.assertEqual(close.call_count, 3)

    @unittest.skipUnless(shutil.which("node"), "手机模板离线模拟需要 Node.js")
    def test_mobile_stopping_and_response_body_timeouts(self):
        from pages.remote_template import MOBILE_HTML_TEMPLATE

        # 通过标准输入执行实际模板，全程使用假的 DOM、请求和计时器。
        script = MOBILE_HTML_TEMPLATE.split("<script>", 1)[1].split("</script>", 1)[0]
        mocks = r"""
const assert = require('assert').strict;
const elements = {}, timers = new Map();
const location = {hash: ''}, localStorage = {
    getItem: () => '', setItem(key, value) { this[key] = value; }, removeItem(key) { delete this[key]; }
};
const document = {
    getElementById(id) { return elements[id] || (elements[id] = {style: {}}); },
    querySelectorAll() { return []; }
};
const setTimeout = (fn, ms) => { timers.set(ms, fn); return ms; };
const clearTimeout = ms => timers.delete(ms);
const polls = new Set();
const setInterval = fn => { polls.add(fn); return fn; };
const clearInterval = fn => polls.delete(fn);
const flush = () => new Promise(resolve => setImmediate(resolve));
let requests = 0, aborted = false;
let AbortController = class { abort() { aborted = true; } };
let body = () => Promise.resolve({});
let fetch = async () => { requests++; return {ok: true, json: body, blob: body}; };
"""
        checks = r"""
(async () => {
    const btn = elements['toggle-btn'];
    authState = 'valid';
    renderStatus({is_running: true});
    assert.equal(btn.className, 'btn btn-stop');
    toggleEngine();
    await flush();
    assert(!timers.has(3000));
    renderStatus({is_running: false, is_stopping: true});
    timers.get(1500)();
    assert(btn.disabled && btn.innerHTML.includes('正在停止'));
    toggleEngine();
    assert.equal(requests, 1);
    renderStatus({is_running: false});
    assert(!btn.disabled && btn.className === 'btn btn-start');

    body = () => new Promise(() => {});
    loadScreenshot();
    await flush();
    timers.get(8000)();
    await flush();
    assert(aborted && !elements['screenshot-btn'].disabled);
    assert(elements['screenshot-error'].textContent.includes('超时'));

    AbortController = undefined;
    updateStatus();
    await flush();
    timers.get(2000)();
    await flush();
    assert(!statusInFlight && !timers.has(2000));
    assert(elements['status-bar'].textContent.includes('连接断开'));

    // 连续提交时，较早的请求无论成功还是失败都不能改变当前连接。
    const pending = [];
    fetch = () => new Promise(resolve => pending.push(resolve));
    const reply = running => ({ok: true, json: async () => ({is_running: running})});
    const input = elements['token-input'];
    input.value = 'first'; submitToken();
    input.value = 'second'; submitToken();
    pending[1](reply(true)); await flush();
    pending[0]({ok: false, status: 401}); await flush();
    assert.equal(localStorage.rm_token, 'second');
    assert(authState === 'valid' && lastRunningState && polls.size === 1);
    updateStatus(); loadScreenshot();
    pending[2]({ok: false, status: 401}); await flush();
    assert(authState === 'idle' && polls.size === 0);
    input.value = 'third'; submitToken();
    input.value = 'fourth'; submitToken();
    pending[5]({ok: false, status: 401}); await flush();
    pending[4](reply(false)); pending[3]({ok: true, blob: async () => new Blob(['old'])});
    await flush();
    assert(authState === 'idle' && polls.size === 0 && !localStorage.rm_token);
    assert(!screenshotUrl && !elements['screenshot-btn'].disabled);
})().catch(err => { console.error(err); process.exitCode = 1; });
"""
        result = subprocess.run(
            ["node", "-"], input=mocks + script + checks, encoding="utf-8",
            capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
