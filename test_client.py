import json
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from urllib.error import URLError

from client import ApiClient
from client import ApiError
from client import ApiTimeoutError
from client import HttpStatusError
from client import InvalidJsonError
from client import InvalidRequestError
from client import NetworkError
from client import Response
from client import ResponseTooLargeError
from client import RetryPolicy


class FakeApiHandler(BaseHTTPRequestHandler):
    counters = {}
    counters_lock = threading.Lock()
    redirect_target = None
    received_headers = {}

    @classmethod
    def reset_counters(cls):
        with cls.counters_lock:
            cls.counters = {}

    @classmethod
    def count_call(cls, route):
        with cls.counters_lock:
            cls.counters[route] = cls.counters.get(route, 0) + 1
            return cls.counters[route]

    @classmethod
    def calls_to(cls, route):
        with cls.counters_lock:
            return cls.counters.get(route, 0)

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        self.__handle()

    def do_POST(self):
        self.__handle()

    def do_PUT(self):
        self.__handle()

    def do_PATCH(self):
        self.__handle()

    def do_DELETE(self):
        self.__handle()

    def __handle(self):
        route = self.path
        call_number = self.count_call(route)
        length = int(self.headers.get("Content-Length") or 0)
        raw_body = b""
        if length:
            raw_body = self.rfile.read(length)
        if route == "/slow":
            time.sleep(0.6)
            self.__send_json(200, {"slow": True})
            return
        if route == "/flaky" and call_number < 3:
            self.__send_json(500, {"error": "boom"})
            return
        if route == "/rate-limited" and call_number == 1:
            self.__send_json(429, {"error": "slow down"}, {"Retry-After": "0"})
            return
        if route == "/always-error":
            self.__send_json(500, {"error": "boom"})
            return
        if route == "/missing":
            self.__send_json(404, {"error": "not found"})
            return
        if route == "/invalid-json":
            self.__send_bytes(200, b"not json", "text/plain")
            return
        if route == "/empty":
            self.__send_bytes(204, b"", "application/json")
            return
        if route == "/created":
            self.__send_json(201, {"created": True})
            return
        if route == "/counted":
            self.__send_json(200, {"calls": call_number})
            return
        if route == "/redirect-cross":
            self.__send_redirect(f"{self.redirect_target}/landing")
            return
        if route == "/redirect-same":
            self.__send_redirect("/echo")
            return
        if route in ("/redirect-loop", "/redirect-file"):
            location = "/redirect-loop" if route == "/redirect-loop" else "file:///etc/passwd"
            self.__send_redirect(location)
            return
        if route == "/landing":
            FakeApiHandler.received_headers = dict(self.headers)
            self.__send_json(200, {"landed": True})
            return
        if route == "/big":
            self.__send_big()
            return
        if route == "/echo":
            received = None
            if raw_body:
                received = json.loads(raw_body)
            self.__send_json(
                200,
                {
                    "method": self.command,
                    "received": received,
                    "content_type": self.headers.get("Content-Type"),
                    "x_test": self.headers.get("X-Test"),
                    "authorization_received": self.headers.get("Authorization") is not None,
                },
            )
            return
        self.__send_json(200, {"id": 1, "title": "hello"})

    def __send_redirect(self, location):
        try:
            self.send_response(302)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def __send_big(self):
        chunk = b"x" * 65536
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(11 * 1024 * 1024))
            self.end_headers()
            for _ in range(11 * 16):
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def __send_json(self, status, document, extra_headers=None):
        body = json.dumps(document).encode("utf-8")
        self.__send_bytes(status, body, "application/json", extra_headers)

    def __send_bytes(self, status, body, content_type, extra_headers=None):
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for name, value in (extra_headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            if body:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass


class ScriptedTransport:
    def __init__(self, outcomes):
        self.__outcomes = list(outcomes)
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        outcome = self.__outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def json_response(status, document, headers=None):
    return Response(status, headers or {}, json.dumps(document).encode("utf-8"))


class RecordingSleeper:
    def __init__(self):
        self.delays = []

    def __call__(self, seconds):
        self.delays.append(seconds)


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class TestApiClientWithFakeServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeApiHandler)
        cls.server.daemon_threads = True
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        FakeApiHandler.reset_counters()

    def make_client(self, **overrides):
        options = {
            "retry_policy": RetryPolicy(max_attempts=3, base_delay=0.01, max_delay=0.05),
            "cache_ttl": 0,
            "timeout": 5,
        }
        options.update(overrides)
        return ApiClient(self.base_url, **options)

    def test_get_success(self):
        self.assertEqual(self.make_client().get_json("/posts/1"), {"id": 1, "title": "hello"})

    def test_retry_recovers_from_transient_500(self):
        self.assertEqual(self.make_client().get_json("/flaky"), {"id": 1, "title": "hello"})
        self.assertEqual(FakeApiHandler.calls_to("/flaky"), 3)

    def test_retry_exhaustion_raises_http_status_error(self):
        with self.assertRaises(HttpStatusError) as raised:
            self.make_client().get_json("/always-error")
        self.assertEqual(raised.exception.status_code, 500)
        self.assertIn(b"boom", raised.exception.response_body)
        self.assertEqual(FakeApiHandler.calls_to("/always-error"), 3)

    def test_client_error_is_not_retried(self):
        with self.assertRaises(HttpStatusError) as raised:
            self.make_client().get_json("/missing")
        self.assertEqual(raised.exception.status_code, 404)
        self.assertEqual(FakeApiHandler.calls_to("/missing"), 1)

    def test_rate_limit_with_retry_after_is_retried(self):
        self.assertEqual(self.make_client().get_json("/rate-limited"), {"id": 1, "title": "hello"})
        self.assertEqual(FakeApiHandler.calls_to("/rate-limited"), 2)

    def test_per_request_timeout_overrides_default(self):
        client = self.make_client(retry_policy=RetryPolicy(max_attempts=1))
        started = time.monotonic()
        with self.assertRaises(ApiTimeoutError):
            client.get_json("/slow", timeout=0.05)
        self.assertLess(time.monotonic() - started, 0.5)

    def test_cache_serves_second_get_without_new_call(self):
        client = self.make_client(cache_ttl=60)
        self.assertEqual(client.get_json("/counted"), {"calls": 1})
        self.assertEqual(client.get_json("/counted"), {"calls": 1})
        self.assertEqual(FakeApiHandler.calls_to("/counted"), 1)

    def test_cache_expires_after_ttl_and_clear_cache_works(self):
        client = self.make_client(cache_ttl=0.05)
        self.assertEqual(client.get_json("/counted"), {"calls": 1})
        time.sleep(0.08)
        self.assertEqual(client.get_json("/counted"), {"calls": 2})
        client.clear_cache()
        self.assertEqual(client.get_json("/counted"), {"calls": 3})

    def test_post_put_patch_delete_send_json(self):
        client = self.make_client()
        for send, method in (
            (client.post_json, "POST"),
            (client.put_json, "PUT"),
            (client.patch_json, "PATCH"),
            (client.delete_json, "DELETE"),
        ):
            document = send("/echo", {"name": "adrian"}, headers={"X-Test": "yes"})
            self.assertEqual(document["method"], method)
            self.assertEqual(document["received"], {"name": "adrian"})
            self.assertEqual(document["content_type"], "application/json")
            self.assertEqual(document["x_test"], "yes")

    def test_empty_body_becomes_none_and_created_status_is_success(self):
        client = self.make_client()
        self.assertIsNone(client.delete_json("/empty"))
        self.assertEqual(client.post_json("/created", {"name": "adrian"}), {"created": True})

    def test_post_is_not_cached_and_not_retried_by_default(self):
        client = self.make_client(cache_ttl=60)
        client.post_json("/echo", {"name": "adrian"})
        client.post_json("/echo", {"name": "adrian"})
        self.assertEqual(FakeApiHandler.calls_to("/echo"), 2)
        with self.assertRaises(HttpStatusError):
            client.post_json("/always-error", {"name": "adrian"})
        self.assertEqual(FakeApiHandler.calls_to("/always-error"), 1)

    def test_invalid_json_raises_typed_error(self):
        with self.assertRaises(InvalidJsonError):
            self.make_client().get_json("/invalid-json")
        self.assertEqual(FakeApiHandler.calls_to("/invalid-json"), 1)

    def test_cross_origin_redirect_strips_credentials(self):
        other = ThreadingHTTPServer(("127.0.0.1", 0), FakeApiHandler)
        other.daemon_threads = True
        threading.Thread(target=other.serve_forever, daemon=True).start()
        FakeApiHandler.redirect_target = f"http://127.0.0.1:{other.server_address[1]}"
        FakeApiHandler.received_headers = {}
        try:
            client = self.make_client(
                headers={"Authorization": "Bearer token", "Cookie": "session=abc"}
            )
            self.assertEqual(client.get_json("/redirect-cross"), {"landed": True})
        finally:
            FakeApiHandler.redirect_target = None
            other.shutdown()
            other.server_close()
        self.assertNotIn("Authorization", FakeApiHandler.received_headers)
        self.assertNotIn("Cookie", FakeApiHandler.received_headers)

    def test_same_origin_redirect_keeps_credentials(self):
        client = self.make_client(headers={"Authorization": "Bearer token"})
        document = client.get_json("/redirect-same")
        self.assertTrue(document["authorization_received"])

    def test_redirect_loop_and_foreign_scheme_surface_as_status_error(self):
        client = self.make_client()
        for route in ("/redirect-loop", "/redirect-file"):
            with self.assertRaises(HttpStatusError) as raised:
                client.get_json(route)
            self.assertEqual(raised.exception.status_code, 302)

    def test_oversized_response_body_is_rejected(self):
        with self.assertRaises(ResponseTooLargeError):
            self.make_client().get_json("/big")

    def test_connection_refused_raises_network_error(self):
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
        probe.close()
        client = ApiClient(
            f"http://127.0.0.1:{closed_port}",
            timeout=2,
            retry_policy=RetryPolicy(max_attempts=1),
            cache_ttl=0,
        )
        with self.assertRaises(NetworkError):
            client.get_json("/posts/1")


class TestRetryAndValidationWithFakeTransport(unittest.TestCase):
    def make_client(self, transport, sleeper=None, **overrides):
        options = {
            "transport": transport,
            "retry_policy": RetryPolicy(
                max_attempts=3, base_delay=0.1, max_delay=10, backoff_factor=2
            ),
            "cache_ttl": 0,
            "sleep": sleeper or RecordingSleeper(),
        }
        options.update(overrides)
        return ApiClient("https://example.test", **options)

    def test_exponential_backoff_delays(self):
        sleeper = RecordingSleeper()
        transport = ScriptedTransport(
            [json_response(503, {}), json_response(503, {}), json_response(200, {"id": 1})]
        )
        client = self.make_client(transport, sleeper)
        self.assertEqual(client.get_json("/posts/1"), {"id": 1})
        self.assertEqual(sleeper.delays, [0.1, 0.2])
        self.assertEqual(len(transport.requests), 3)

    def test_retry_after_is_respected_and_capped_by_max_delay(self):
        sleeper = RecordingSleeper()
        transport = ScriptedTransport(
            [json_response(429, {}, {"Retry-After": "30"}), json_response(200, {"id": 1})]
        )
        client = self.make_client(
            transport,
            sleeper,
            retry_policy=RetryPolicy(max_attempts=2, base_delay=0.1, max_delay=3),
        )
        self.assertEqual(client.get_json("/posts/1"), {"id": 1})
        self.assertEqual(sleeper.delays, [3])

    def test_network_and_timeout_errors_are_retried_then_typed(self):
        sleeper = RecordingSleeper()
        recovering = ScriptedTransport([URLError("down"), json_response(200, {"id": 1})])
        self.assertEqual(self.make_client(recovering, sleeper).get_json("/posts/1"), {"id": 1})
        failing = ScriptedTransport([TimeoutError(), TimeoutError(), TimeoutError()])
        with self.assertRaises(ApiTimeoutError):
            self.make_client(failing, sleeper).get_json("/posts/1")
        self.assertEqual(len(failing.requests), 3)

    def test_non_idempotent_retry_is_opt_in(self):
        transport = ScriptedTransport([json_response(500, {}), json_response(200, {"ok": True})])
        client = self.make_client(
            transport,
            retry_policy=RetryPolicy(max_attempts=2, base_delay=0, retry_non_idempotent=True),
        )
        self.assertEqual(client.post_json("/things", {"name": "adrian"}), {"ok": True})
        self.assertEqual(len(transport.requests), 2)

    def test_cache_uses_injected_clock_and_isolates_mutations(self):
        clock = FakeClock()
        outcomes = [json_response(200, {"items": [1]}), json_response(200, {"items": [2]})]
        transport = ScriptedTransport(outcomes)
        client = self.make_client(transport, cache_ttl=10, clock=clock)
        first = client.get_json("/things")
        first["items"].append(99)
        self.assertEqual(client.get_json("/things"), {"items": [1]})
        clock.now += 11
        self.assertEqual(client.get_json("/things"), {"items": [2]})
        self.assertEqual(len(transport.requests), 2)

    def test_put_invalidates_cached_get_for_same_resource(self):
        transport = ScriptedTransport(
            [
                json_response(200, {"id": 1, "title": "before"}),
                json_response(200, {"id": 1, "title": "after"}),
                json_response(200, {"id": 1, "title": "after"}),
            ]
        )
        client = self.make_client(transport, cache_ttl=60)
        self.assertEqual(client.get_json("/things/1"), {"id": 1, "title": "before"})
        self.assertEqual(client.get_json("/things/1"), {"id": 1, "title": "before"})
        self.assertEqual(
            client.put_json("/things/1", {"title": "after"}),
            {"id": 1, "title": "after"},
        )
        self.assertEqual(client.get_json("/things/1"), {"id": 1, "title": "after"})
        self.assertEqual(
            [request.method for request in transport.requests],
            ["GET", "PUT", "GET"],
        )

    def test_delete_invalidates_cached_get_for_same_resource(self):
        transport = ScriptedTransport(
            [
                json_response(200, {"id": 1, "title": "before"}),
                json_response(200, {"deleted": True}),
                json_response(404, {"error": "not found"}),
            ]
        )
        client = self.make_client(transport, cache_ttl=60)
        self.assertEqual(client.get_json("/things/1"), {"id": 1, "title": "before"})
        self.assertEqual(client.delete_json("/things/1"), {"deleted": True})
        with self.assertRaises(HttpStatusError):
            client.get_json("/things/1")
        self.assertEqual(
            [request.method for request in transport.requests],
            ["GET", "DELETE", "GET"],
        )

    def test_failed_mutation_keeps_cache_and_unrelated_entries_survive(self):
        transport = ScriptedTransport(
            [
                json_response(200, {"id": 1}),
                json_response(200, {"id": 2}),
                json_response(404, {"error": "not found"}),
                json_response(200, {"id": 1, "title": "after"}),
            ]
        )
        client = self.make_client(transport, cache_ttl=60)
        self.assertEqual(client.get_json("/things/1"), {"id": 1})
        self.assertEqual(client.get_json("/other/2"), {"id": 2})
        with self.assertRaises(HttpStatusError):
            client.put_json("/things/1", {"title": "after"})
        self.assertEqual(client.get_json("/things/1"), {"id": 1})
        self.assertEqual(
            client.put_json("/things/1", {"title": "after"}),
            {"id": 1, "title": "after"},
        )
        self.assertEqual(client.get_json("/other/2"), {"id": 2})
        self.assertEqual(len(transport.requests), 4)

    def test_timed_out_mutation_invalidates_cached_get(self):
        transport = ScriptedTransport(
            [
                json_response(200, {"id": 1, "title": "before"}),
                TimeoutError("timed out"),
                TimeoutError("timed out"),
                TimeoutError("timed out"),
                json_response(200, {"id": 1, "title": "after"}),
            ]
        )
        client = self.make_client(transport, cache_ttl=60)
        self.assertEqual(client.get_json("/things/1"), {"id": 1, "title": "before"})
        with self.assertRaises(ApiTimeoutError):
            client.put_json("/things/1", {"title": "after"})
        self.assertEqual(client.get_json("/things/1"), {"id": 1, "title": "after"})
        self.assertEqual(
            [request.method for request in transport.requests],
            ["GET", "PUT", "PUT", "PUT", "GET"],
        )

    def test_no_store_response_is_not_cached(self):
        transport = ScriptedTransport(
            [
                json_response(200, {"id": 1}, {"Cache-Control": "no-store"}),
                json_response(200, {"id": 2}, {"Cache-Control": "private, max-age=60"}),
                json_response(200, {"id": 3}),
            ]
        )
        client = self.make_client(transport, cache_ttl=60)
        self.assertEqual(client.get_json("/things/1"), {"id": 1})
        self.assertEqual(client.get_json("/things/1"), {"id": 2})
        self.assertEqual(client.get_json("/things/1"), {"id": 3})
        self.assertEqual(len(transport.requests), 3)

    def test_request_carries_method_address_headers_body_and_timeout(self):
        transport = ScriptedTransport([json_response(200, {"ok": True})])
        client = self.make_client(transport, timeout=5, headers={"Authorization": "Bearer token"})
        client.post_json("/things", {"name": "adrian"}, timeout=2, headers={"X-Test": "yes"})
        request = transport.requests[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.address, "https://example.test/things")
        self.assertEqual(request.timeout, 2)
        self.assertEqual(json.loads(request.body), {"name": "adrian"})
        self.assertEqual(request.headers["Authorization"], "Bearer token")
        self.assertEqual(request.headers["X-Test"], "yes")
        self.assertEqual(request.headers["Content-Type"], "application/json")

    def test_validation_rejects_bad_inputs_before_any_call(self):
        transport = ScriptedTransport([])
        for bad_base_url in ("example.test", "ftp://example.test", "https://", "https://user:pass@example.test"):
            with self.assertRaises(InvalidRequestError):
                ApiClient(bad_base_url, transport=transport)
        client = self.make_client(transport)
        with self.assertRaises(InvalidRequestError):
            client.get_json("https://other.test/posts/1")
        with self.assertRaises(InvalidRequestError):
            client.get_json("/posts/1", timeout=0)
        with self.assertRaises(InvalidRequestError):
            client.get_json("/posts/1", headers={"X-Test": "ok\r\nInjected: yes"})
        with self.assertRaises(InvalidRequestError):
            client.get_json("/posts/1", headers={"Bad Name": "yes"})
        with self.assertRaises(InvalidRequestError):
            client.post_json("/things", {"not_serializable": object()})
        with self.assertRaises(InvalidRequestError):
            RetryPolicy(max_attempts=0)
        self.assertEqual(transport.requests, [])

    def test_transient_mutation_failure_invalidates_cached_get(self):
        transport = ScriptedTransport(
            [
                json_response(200, {"id": 1, "title": "before"}),
                json_response(500, {"error": "boom"}),
                json_response(200, {"id": 1, "title": "after"}),
            ]
        )
        client = self.make_client(
            transport, cache_ttl=60, retry_policy=RetryPolicy(max_attempts=1)
        )
        self.assertEqual(client.get_json("/things/1"), {"id": 1, "title": "before"})
        with self.assertRaises(HttpStatusError):
            client.put_json("/things/1", {"title": "after"})
        self.assertEqual(client.get_json("/things/1"), {"id": 1, "title": "after"})
        self.assertEqual(
            [request.method for request in transport.requests],
            ["GET", "PUT", "GET"],
        )

    def test_unhandled_redirect_status_is_an_error_not_none(self):
        transport = ScriptedTransport([Response(302, {}, b"")])
        with self.assertRaises(HttpStatusError) as raised:
            self.make_client(transport).get_json("/things/1")
        self.assertEqual(raised.exception.status_code, 302)

    def test_vary_star_and_set_cookie_responses_are_not_cached(self):
        transport = ScriptedTransport(
            [
                json_response(200, {"id": 1}, {"Vary": "*"}),
                json_response(200, {"id": 2}, {"Set-Cookie": "session=abc"}),
                json_response(200, {"id": 3}),
            ]
        )
        client = self.make_client(transport, cache_ttl=60)
        self.assertEqual(client.get_json("/things/1"), {"id": 1})
        self.assertEqual(client.get_json("/things/1"), {"id": 2})
        self.assertEqual(client.get_json("/things/1"), {"id": 3})
        self.assertEqual(len(transport.requests), 3)

    def test_deep_and_surrogate_json_documents_are_typed_errors(self):
        deep = Response(200, {}, b"[" * 20000 + b"]" * 20000)
        with self.assertRaises(InvalidJsonError):
            self.make_client(ScriptedTransport([deep])).get_json("/things/1")
        surrogate = Response(200, {}, b'{"title": "bad\\ud800x"}')
        with self.assertRaises(InvalidJsonError):
            self.make_client(ScriptedTransport([surrogate])).get_json("/things/1")

    def test_validation_rejects_escapes_non_finite_and_unencodable_inputs(self):
        transport = ScriptedTransport([])
        client = self.make_client(transport)
        for bad_path in ("../admin", "%2e%2e/admin", "..%2fadmin", "a\\b", "x#frag", "/usuários"):
            with self.assertRaises(InvalidRequestError):
                client.get_json(bad_path)
        with self.assertRaises(InvalidRequestError):
            client.get_json("/things/1", headers={"X-Test": "valor-🔑"})
        for bad_timeout in (float("nan"), float("inf"), 90000):
            with self.assertRaises(InvalidRequestError):
                client.get_json("/things/1", timeout=bad_timeout)
        with self.assertRaises(InvalidRequestError):
            RetryPolicy(base_delay=float("nan"))
        with self.assertRaises(InvalidRequestError):
            RetryPolicy(backoff_factor=float("inf"))
        with self.assertRaises(InvalidRequestError):
            ApiClient("https://example.test", transport=transport, cache_ttl=float("inf"))
        deep_payload = current = []
        for _ in range(20000):
            child = []
            current.append(child)
            current = child
        with self.assertRaises(InvalidRequestError):
            client.post_json("/things", deep_payload)
        with self.assertRaises(InvalidRequestError):
            client.post_json("/things", {"title": "bad\ud800x"})
        self.assertEqual(transport.requests, [])

    def test_typed_errors_share_api_error_base(self):
        error_types = (
            NetworkError,
            ApiTimeoutError,
            HttpStatusError,
            InvalidJsonError,
            InvalidRequestError,
            ResponseTooLargeError,
        )
        for error_type in error_types:
            self.assertTrue(issubclass(error_type, ApiError))


if __name__ == "__main__":
    unittest.main()
