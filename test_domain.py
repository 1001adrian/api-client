import json
import unittest
from urllib.request import Request

from application import ApiClient
from domain import ApiError
from domain import ApiRequest
from domain import ApiResponse
from domain import Attempt
from domain import AttemptHistory
from domain import CachePolicy
from domain import CachedResponse
from domain import Headers
from domain import HttpMethod
from domain import HttpStatusError
from domain import InvalidJsonError
from domain import InvalidRequestError
from domain import NetworkError
from domain import RequestExecution
from domain import ResponseRepository
from domain import RetryPolicy
from domain import ResponseTooLargeError
from domain import RetryService
from domain import StatusCode
from domain import Timeout
from infrastructure import InMemoryResponseRepository
from infrastructure import SafeRedirectHandler


def make_request(method="GET", headers=None, body=None):
    return ApiRequest(method, "https://example.test/things", headers or {}, body, 5)


def json_response(status, document=None, headers=None):
    return ApiResponse(status, headers or {}, json.dumps(document or {}).encode("utf-8"))


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class TestValueObjects(unittest.TestCase):
    def test_http_method_normalizes_and_classifies_itself(self):
        method = HttpMethod("get")
        self.assertEqual(method, "GET")
        self.assertEqual(hash(method), hash("GET"))
        self.assertTrue(method.is_idempotent())
        self.assertTrue(method.is_cacheable())
        self.assertFalse(method.accepts_payload())
        self.assertFalse(HttpMethod("POST").is_idempotent())
        self.assertTrue(HttpMethod("POST").accepts_payload())
        with self.assertRaises(InvalidRequestError):
            HttpMethod("FETCH")

    def test_timeout_validates_itself(self):
        self.assertEqual(Timeout(2).seconds(), 2)
        self.assertEqual(Timeout(2), Timeout(2))
        for invalid in (0, -1, "2", True, float("nan"), float("inf"), 90000):
            with self.assertRaises(InvalidRequestError):
                Timeout(invalid)

    def test_headers_are_a_first_class_collection_with_value_equality(self):
        headers = Headers({"Accept": "application/json"})
        merged = headers.merged_with(Headers({"X-Test": "yes"}))
        self.assertEqual(merged.as_dict(), {"Accept": "application/json", "X-Test": "yes"})
        self.assertEqual(headers.as_dict(), {"Accept": "application/json"})
        self.assertEqual(Headers({"accept": "application/json"}).cache_key(), headers.cache_key())
        with_default = merged.with_default("Accept", "text/html")
        self.assertEqual(with_default.as_dict()["Accept"], "application/json")
        self.assertEqual(Headers({"X-Test": "café"}).as_dict(), {"X-Test": "café"})
        with self.assertRaises(InvalidRequestError):
            Headers({"X-Test": "valor-🔑"})

    def test_status_code_classifies_itself(self):
        self.assertTrue(StatusCode(200).is_successful())
        self.assertTrue(StatusCode(404).is_error())
        self.assertTrue(StatusCode(302).is_error())
        self.assertFalse(StatusCode(204).is_error())
        self.assertFalse(StatusCode(404).indicates_transient_failure())
        for transient in (408, 429, 500, 502, 503, 504):
            self.assertTrue(StatusCode(transient).indicates_transient_failure())
        with self.assertRaises(ApiError):
            StatusCode("200")


class TestApiRequestAggregate(unittest.TestCase):
    def test_request_enforces_its_invariants_on_construction(self):
        with self.assertRaises(InvalidRequestError):
            make_request("GET", body=b"{}")
        with self.assertRaises(InvalidRequestError):
            ApiRequest("GET", "https://user:pass@example.test/things", {}, None, 5)
        with self.assertRaises(InvalidRequestError):
            ApiRequest("GET", "ftp://example.test/things", {}, None, 5)
        with self.assertRaises(InvalidRequestError):
            make_request("GET", headers={"Bad Name": "yes"})

    def test_cache_key_uses_method_address_and_headers_by_value(self):
        first = make_request(headers={"Accept": "application/json"})
        second = make_request(headers={"accept": "application/json"})
        different = make_request(headers={"Accept": "text/html"})
        self.assertEqual(first.cache_key(), second.cache_key())
        self.assertEqual(hash(first.cache_key()), hash(second.cache_key()))
        self.assertNotEqual(first.cache_key(), different.cache_key())
        self.assertTrue(first.is_cacheable())
        self.assertFalse(make_request("POST").is_cacheable())


class TestApiResponse(unittest.TestCase):
    def test_response_tells_whether_it_is_an_error_or_transient(self):
        self.assertTrue(json_response(503).indicates_transient_failure())
        self.assertTrue(json_response(201).is_successful())
        with self.assertRaises(HttpStatusError) as raised:
            json_response(404, {"error": "missing"}).raise_if_error("https://example.test/things")
        self.assertEqual(raised.exception.status_code, 404)
        json_response(200).raise_if_error("https://example.test/things")

    def test_response_parses_its_own_document(self):
        self.assertEqual(json_response(200, {"id": 1}).document("https://example.test"), {"id": 1})
        self.assertIsNone(ApiResponse(204, {}, b"").document("https://example.test"))
        with self.assertRaises(InvalidJsonError):
            ApiResponse(200, {}, b"not json").document("https://example.test")


class TestSafeRedirectHandler(unittest.TestCase):
    def redirect(self, origin, target):
        request = Request(
            origin,
            headers={"Authorization": "Bearer token", "Cookie": "session=abc"},
        )
        handler = SafeRedirectHandler()
        return handler.redirect_request(request, None, 302, "Found", {}, target)

    def test_https_downgrade_and_foreign_schemes_are_refused(self):
        self.assertIsNone(
            self.redirect("https://example.test/x", "http://example.test/y")
        )
        self.assertIsNone(self.redirect("https://example.test/x", "file:///etc/passwd"))
        self.assertIsNone(
            self.redirect("https://example.test/x", "https://user:pass@other.test/y")
        )

    def test_cross_origin_redirect_strips_credentials_same_origin_keeps_them(self):
        crossed = self.redirect("https://example.test/x", "https://other.test/y")
        self.assertNotIn("Authorization", crossed.headers)
        self.assertNotIn("Cookie", crossed.headers)
        kept = self.redirect("https://example.test/x", "https://example.test/y")
        self.assertEqual(kept.headers["Authorization"], "Bearer token")


class TestResponseLimits(unittest.TestCase):
    def test_oversized_body_is_rejected_and_personalized_responses_forbid_storage(self):
        with self.assertRaises(ResponseTooLargeError):
            ApiResponse(200, {}, b"x" * (10 * 1024 * 1024 + 1))
        self.assertTrue(ApiResponse(200, {"Vary": "*"}, b"{}").forbids_storage())
        self.assertTrue(ApiResponse(200, {"Set-Cookie": "s=1"}, b"{}").forbids_storage())
        self.assertFalse(ApiResponse(200, {}, b"{}").forbids_storage())


class TestRetryService(unittest.TestCase):
    def make_service(self, **policy_options):
        options = {"max_attempts": 3, "base_delay": 0.1, "max_delay": 10}
        options.update(policy_options)
        return RetryService(RetryPolicy(**options))

    def test_transient_response_is_retried_with_backoff_delay(self):
        decision = self.make_service().decide_after_response(make_request(), 1, json_response(503))
        self.assertTrue(decision.should_retry())
        self.assertEqual(decision.delay_seconds(), 0.1)

    def test_permanent_response_and_non_transient_failure_are_not_retried(self):
        service = self.make_service()
        decision = service.decide_after_response(make_request(), 1, json_response(404))
        self.assertFalse(decision.should_retry())
        failure = InvalidJsonError("bad json")
        self.assertFalse(service.decide_after_failure(make_request(), 1, failure).should_retry())

    def test_network_failure_is_retried_until_attempts_run_out(self):
        service = self.make_service()
        failure = NetworkError("down")
        self.assertTrue(service.decide_after_failure(make_request(), 1, failure).should_retry())
        self.assertFalse(service.decide_after_failure(make_request(), 3, failure).should_retry())
        decision = service.decide_after_response(make_request(), 3, json_response(503))
        self.assertFalse(decision.should_retry())

    def test_non_idempotent_request_is_only_retried_when_policy_opts_in(self):
        post = make_request("POST", body=b"{}")
        decision = self.make_service().decide_after_response(post, 1, json_response(500))
        self.assertFalse(decision.should_retry())
        opted_in = self.make_service(retry_non_idempotent=True)
        self.assertTrue(opted_in.decide_after_response(post, 1, json_response(500)).should_retry())


class TestRequestExecutionAggregate(unittest.TestCase):
    def test_execution_records_attempts_in_order_and_finishes_once(self):
        execution = RequestExecution(make_request())
        outcomes = [NetworkError("down"), json_response(200, {"id": 1})]

        def transport(request):
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        with self.assertRaises(NetworkError):
            execution.send_via(transport)
        self.assertEqual(execution.attempt_count(), 1)
        self.assertEqual(execution.current_attempt(), 1)
        response = execution.send_via(transport)
        self.assertEqual(execution.finish_with(response).status_code, 200)
        self.assertTrue(execution.is_finished())
        with self.assertRaises(ApiError):
            execution.finish_with(response)
        with self.assertRaises(ApiError):
            execution.send_via(transport)

    def test_execution_cannot_finish_before_its_first_attempt(self):
        execution = RequestExecution(make_request())
        with self.assertRaises(ApiError):
            execution.finish_with(json_response(200))

    def test_attempt_history_rejects_out_of_order_attempts(self):
        history = AttemptHistory()
        with self.assertRaises(ApiError):
            history.record(Attempt(2, json_response(200)))
        history.record(Attempt(1, json_response(503)))
        self.assertTrue(history.last().failed_transiently())
        self.assertEqual(history.next_number(), 2)


class TestResponseRepository(unittest.TestCase):
    def test_cached_response_knows_when_it_stops_being_fresh(self):
        key = make_request().cache_key()
        cached = CachedResponse(key, {"items": [1]}, expires_at=1010.0)
        self.assertTrue(cached.is_fresh_at(1009.0))
        self.assertFalse(cached.is_fresh_at(1010.0))
        cached.document()["items"].append(99)
        self.assertEqual(cached.document(), {"items": [1]})

    def test_cache_policy_owns_ttl_and_capacity_rules(self):
        policy = CachePolicy(10, 2)
        self.assertTrue(policy.is_enabled())
        self.assertEqual(policy.expiry_from(1000.0), 1010.0)
        self.assertFalse(policy.exceeds_capacity(2))
        self.assertTrue(policy.exceeds_capacity(3))
        self.assertFalse(CachePolicy(0, 2).is_enabled())

    def test_in_memory_repository_finds_expires_evicts_and_clears(self):
        clock = FakeClock()
        repository = InMemoryResponseRepository(CachePolicy(10, 2), clock)
        self.assertIsInstance(repository, ResponseRepository)
        first_key = ApiRequest("GET", "https://example.test/a", {}, None, 5).cache_key()
        second_key = ApiRequest("GET", "https://example.test/b", {}, None, 5).cache_key()
        third_key = ApiRequest("GET", "https://example.test/c", {}, None, 5).cache_key()
        repository.save(first_key, {"id": 1})
        self.assertEqual(repository.find(first_key).document(), {"id": 1})
        repository.save(second_key, {"id": 2})
        repository.save(third_key, {"id": 3})
        self.assertIsNone(repository.find(first_key))
        clock.now += 11
        self.assertIsNone(repository.find(second_key))
        repository.save(first_key, {"id": 1})
        repository.clear()
        self.assertIsNone(repository.find(first_key))

    def test_disabled_cache_policy_stores_nothing(self):
        repository = InMemoryResponseRepository(CachePolicy(0, 2), FakeClock())
        key = make_request().cache_key()
        repository.save(key, {"id": 1})
        self.assertIsNone(repository.find(key))

    def test_client_uses_an_injected_response_repository(self):
        class RecordingRepository(ResponseRepository):
            def __init__(self):
                self.saved = []
                self.find_calls = 0

            def find(self, key):
                self.find_calls += 1
                return None

            def save(self, key, document):
                self.saved.append(document)

            def clear(self):
                self.saved = []

        repository = RecordingRepository()
        client = ApiClient(
            "https://example.test",
            transport=lambda request: json_response(200, {"id": 1}),
            response_repository=repository,
        )
        self.assertEqual(client.get_json("/things"), {"id": 1})
        self.assertEqual(repository.find_calls, 1)
        self.assertEqual(repository.saved, [{"id": 1}])


if __name__ == "__main__":
    unittest.main()
