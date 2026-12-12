"""远程监控 HTTP 服务鉴权、显式动作、断连保护与网卡优先级回归测试。"""
import io
import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch


class _FakeRequest:
    def __init__(self, raw_http: bytes, broken_write: bool = False):
        self._in = io.BytesIO(raw_http)
        self._out = io.BytesIO()
        self._broken_write = broken_write

    def makefile(self, mode: str, *_args, **_kwargs):
        if "r" in mode:
            return self._in
        if self._broken_write:
            out = io.BytesIO()

            def _raise_broken(_data):
                raise BrokenPipeError("client disconnected")

            out.write = _raise_broken  # type: ignore[method-assign]
            return out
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
        broken_write: bool = False,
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
        req = _FakeRequest(raw_req, broken_write=broken_write)
        remote_server.StatusHandler(req, ("127.0.0.1", 54321), self.fake_server)
        if broken_write:
            return 0, {}, b""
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

    def test_broken_pipe_during_write_is_swallowed_safely(self):
        self._dispatch(
            "/status",
            headers={"X-Auth-Token": "secret-token-123"},
            broken_write=True,
        )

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


if __name__ == "__main__":
    unittest.main()
