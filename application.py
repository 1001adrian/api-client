import time

from domain import ApiRequest
from domain import ApiTimeoutError
from domain import BaseAddress
from domain import CachePolicy
from domain import Headers
from domain import HttpMethod
from domain import JsonBody
from domain import NetworkError
from domain import RequestExecution
from domain import ResourcePath
from domain import ResponseTooLargeError
from domain import RetryPolicy
from domain import RetryService
from domain import Timeout
from infrastructure import InMemoryResponseRepository
from infrastructure import TranslatingTransport
from infrastructure import UrllibTransport


class RequestExecutor:
    def __init__(self, transport, retry_service, sleep=time.sleep):
        self.__transport = transport
        self.__retry_service = retry_service
        self.__sleep = sleep

    def __call__(self, request):
        execution = RequestExecution(request)
        while True:
            response = self.__attempt(execution)
            if response is not None:
                return response

    def __attempt(self, execution):
        try:
            response = execution.send_via(self.__transport)
        except (NetworkError, ApiTimeoutError) as failure:
            return self.__after_failure(execution, failure)
        return self.__after_response(execution, response)

    def __after_failure(self, execution, failure):
        decision = self.__retry_service.decide_after_failure(
            execution.request(), execution.current_attempt(), failure
        )
        if not decision.should_retry():
            execution.fail_with(failure)
            raise failure
        self.__sleep(decision.delay_seconds())
        return None

    def __after_response(self, execution, response):
        decision = self.__retry_service.decide_after_response(
            execution.request(), execution.current_attempt(), response
        )
        if not decision.should_retry():
            return execution.finish_with(response)
        self.__sleep(decision.delay_seconds())
        return None


class ApiClient:
    def __init__(
        self,
        base_url,
        transport=None,
        timeout=10,
        headers=None,
        retry_policy=None,
        cache_ttl=60,
        cache_max_entries=128,
        sleep=time.sleep,
        clock=time.monotonic,
        response_repository=None,
    ):
        self.__base_address = BaseAddress(base_url)
        self.__default_timeout = Timeout(timeout)
        default_headers = Headers({"Accept": "application/json"})
        self.__default_headers = default_headers.merged_with(Headers(headers))
        self.__executor = RequestExecutor(
            TranslatingTransport(transport or UrllibTransport()),
            RetryService(retry_policy or RetryPolicy()),
            sleep,
        )
        self.__response_repository = response_repository or InMemoryResponseRepository(
            CachePolicy(cache_ttl, cache_max_entries), clock
        )

    def get_json(self, path, timeout=None, headers=None):
        return self.request_json("GET", path, timeout=timeout, headers=headers)

    def post_json(self, path, payload=None, timeout=None, headers=None):
        return self.request_json("POST", path, payload, timeout=timeout, headers=headers)

    def put_json(self, path, payload=None, timeout=None, headers=None):
        return self.request_json("PUT", path, payload, timeout=timeout, headers=headers)

    def patch_json(self, path, payload=None, timeout=None, headers=None):
        return self.request_json("PATCH", path, payload, timeout=timeout, headers=headers)

    def delete_json(self, path, payload=None, timeout=None, headers=None):
        return self.request_json("DELETE", path, payload, timeout=timeout, headers=headers)

    def clear_cache(self):
        self.__response_repository.clear()

    def request_json(self, method, path, payload=None, timeout=None, headers=None):
        request = self.__build_request(method, path, payload, timeout, headers)
        cached = self.__cached_document(request)
        if cached is not None:
            return cached.document()
        try:
            response = self.__executor(request)
        except (ApiTimeoutError, NetworkError, ResponseTooLargeError):
            if request.mutates_resource():
                self.__response_repository.invalidate(request.cache_key())
            raise
        return self.__document_from(request, response)

    def __build_request(self, method, path, payload, timeout, headers):
        http_method = HttpMethod(method)
        body = JsonBody(http_method, payload)
        return ApiRequest(
            http_method,
            self.__base_address.address_for(ResourcePath(path)),
            self.__request_headers(headers, body),
            body.as_bytes(),
            self.__resolved_timeout(timeout),
        )

    def __resolved_timeout(self, timeout):
        if timeout is None:
            return self.__default_timeout.seconds()
        return timeout

    def __request_headers(self, headers, body):
        merged = self.__default_headers.merged_with(Headers(headers))
        if not body.is_present():
            return merged
        return merged.with_default("Content-Type", "application/json")

    def __cached_document(self, request):
        if not request.is_cacheable():
            return None
        return self.__response_repository.find(request.cache_key())

    def __document_from(self, request, response):
        self.__invalidate_after_mutation(request, response)
        response.raise_if_error(request.address)
        document = response.document(request.address)
        if request.is_cacheable() and response.is_successful() and not response.forbids_storage():
            self.__store_in_cache(request, document)
        return document

    def __store_in_cache(self, request, document):
        try:
            self.__response_repository.save(request.cache_key(), document)
        except RecursionError:
            return

    def __invalidate_after_mutation(self, request, response):
        if not request.mutates_resource():
            return
        if not response.is_successful() and not response.indicates_transient_failure():
            return
        self.__response_repository.invalidate(request.cache_key())
