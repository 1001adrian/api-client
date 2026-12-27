import copy
import json
import random
import re
import threading
import time
from collections import OrderedDict
from datetime import datetime
from datetime import timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import Request
from urllib.request import urlopen

IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "PUT", "DELETE", "OPTIONS"})
SUPPORTED_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"})
RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
HEADER_NAME_PATTERN = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
MISSING_FROM_CACHE = object()


class ApiError(Exception):
    pass


class InvalidRequestError(ApiError, ValueError):
    pass


class NetworkError(ApiError):
    pass


class ApiTimeoutError(ApiError, TimeoutError):
    pass


class InvalidJsonError(ApiError):
    pass


class HttpStatusError(ApiError):
    def __init__(self, status_code, address, response_body=b""):
        super().__init__(f"HTTP {status_code} from {address}")
        self.status_code = status_code
        self.address = str(address)
        self.response_body = response_body


def validated_timeout(seconds):
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        raise InvalidRequestError(f"timeout must be a number of seconds, got {seconds!r}")
    if seconds <= 0:
        raise InvalidRequestError(f"timeout must be positive, got {seconds!r}")
    return seconds


def validated_non_negative(name, value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidRequestError(f"{name} must be a number, got {value!r}")
    if value < 0:
        raise InvalidRequestError(f"{name} must not be negative, got {value!r}")
    return value


class RetryPolicy:
    def __init__(
        self,
        max_attempts=3,
        base_delay=0.5,
        max_delay=8.0,
        backoff_factor=2.0,
        jitter=0.0,
        retry_non_idempotent=False,
    ):
        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int):
            raise InvalidRequestError(f"max_attempts must be an integer, got {max_attempts!r}")
        if max_attempts < 1:
            raise InvalidRequestError(f"max_attempts must be at least 1, got {max_attempts!r}")
        validated_non_negative("base_delay", base_delay)
        validated_non_negative("max_delay", max_delay)
        validated_non_negative("jitter", jitter)
        if isinstance(backoff_factor, bool) or not isinstance(backoff_factor, (int, float)):
            raise InvalidRequestError(f"backoff_factor must be a number, got {backoff_factor!r}")
        if backoff_factor < 1:
            raise InvalidRequestError(f"backoff_factor must be at least 1, got {backoff_factor!r}")
        self.__max_attempts = max_attempts
        self.__base_delay = base_delay
        self.__max_delay = max_delay
        self.__backoff_factor = backoff_factor
        self.__jitter = jitter
        self.__retry_non_idempotent = retry_non_idempotent

    def allows_another_attempt(self, method, attempt):
        if attempt >= self.__max_attempts:
            return False
        if method in IDEMPOTENT_METHODS:
            return True
        return self.__retry_non_idempotent

    def delay_after(self, attempt, retry_after=None):
        exponential_delay = self.__base_delay * self.__backoff_factor ** (attempt - 1)
        delay = min(exponential_delay, self.__max_delay)
        if retry_after is not None:
            delay = max(delay, min(retry_after, self.__max_delay))
        if self.__jitter > 0:
            delay = delay + random.uniform(0, self.__jitter)
        return delay


class Headers:
    def __init__(self, entries=None):
        self.__entries = {}
        for name, value in dict(entries or {}).items():
            self.__store(name, value)

    def __store(self, name, value):
        if not isinstance(name, str) or not HEADER_NAME_PATTERN.match(name):
            raise InvalidRequestError(f"invalid header name: {name!r}")
        if not isinstance(value, str):
            raise InvalidRequestError(f"header {name!r} value must be a string, got {value!r}")
        if any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise InvalidRequestError(f"header {name!r} value contains control characters")
        self.__entries[name.lower()] = (name, value)

    def merged_with(self, other):
        combined = Headers(self.as_dict())
        for name, value in other.as_dict().items():
            combined.__store(name, value)
        return combined

    def with_default(self, name, value):
        if name.lower() in self.__entries:
            return Headers(self.as_dict())
        return self.merged_with(Headers({name: value}))

    def as_dict(self):
        return dict(self.__entries.values())

    def cache_key(self):
        return tuple(sorted((name, value) for name, value in self.__entries.values()))


class BaseAddress:
    def __init__(self, text):
        if not isinstance(text, str) or not text.strip():
            raise InvalidRequestError(f"base_url must be a non-empty string, got {text!r}")
        if any(character.isspace() for character in text):
            raise InvalidRequestError(f"base_url must not contain whitespace: {text!r}")
        parsed = urlparse(text)
        if parsed.scheme not in ("http", "https"):
            raise InvalidRequestError(f"base_url must use http or https: {text!r}")
        if not parsed.netloc or not parsed.hostname:
            raise InvalidRequestError(f"base_url must include a host: {text!r}")
        if parsed.username or parsed.password:
            raise InvalidRequestError("base_url must not embed credentials; use headers instead")
        if parsed.query or parsed.fragment:
            raise InvalidRequestError(f"base_url must not contain a query or fragment: {text!r}")
        self.__text = text.rstrip("/")

    def __call__(self, resource_path):
        return f"{self.__text}/{resource_path}"


class ResourcePath:
    def __init__(self, text):
        if not isinstance(text, str):
            raise InvalidRequestError(f"path must be a string, got {text!r}")
        if any(character.isspace() or ord(character) < 32 for character in text):
            raise InvalidRequestError(f"path must not contain whitespace or control characters: {text!r}")
        if "://" in text:
            raise InvalidRequestError(f"path must be relative to the base_url, got {text!r}")
        self.__text = text.lstrip("/")

    def __str__(self):
        return self.__text


class OutgoingRequest:
    def __init__(self, method, address, headers, body, timeout):
        self.method = method
        self.address = address
        self.headers = headers
        self.body = body
        self.timeout = timeout


class Response:
    def __init__(self, status_code, headers, body):
        self.status_code = status_code
        self.headers = {str(name).lower(): value for name, value in dict(headers or {}).items()}
        self.body = body or b""

    def retry_after_seconds(self):
        raw_value = self.headers.get("retry-after")
        if raw_value is None:
            return None
        try:
            return max(0.0, float(raw_value))
        except (TypeError, ValueError):
            return self.__retry_after_from_http_date(raw_value)

    def __retry_after_from_http_date(self, raw_value):
        try:
            moment = parsedate_to_datetime(str(raw_value))
        except (TypeError, ValueError):
            return None
        if moment is None:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return max(0.0, (moment - datetime.now(timezone.utc)).total_seconds())


class ResponseCache:
    def __init__(self, ttl_seconds, max_entries, clock):
        validated_non_negative("cache_ttl", ttl_seconds)
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries < 1:
            raise InvalidRequestError(f"cache_max_entries must be a positive integer, got {max_entries!r}")
        self.__ttl_seconds = ttl_seconds
        self.__max_entries = max_entries
        self.__clock = clock
        self.__entries = OrderedDict()
        self.__lock = threading.Lock()

    def get(self, key):
        if self.__ttl_seconds == 0:
            return MISSING_FROM_CACHE
        with self.__lock:
            return self.__fresh_value(key)

    def __fresh_value(self, key):
        entry = self.__entries.get(key)
        if entry is None:
            return MISSING_FROM_CACHE
        expires_at, value = entry
        if self.__clock() >= expires_at:
            del self.__entries[key]
            return MISSING_FROM_CACHE
        self.__entries.move_to_end(key)
        return copy.deepcopy(value)

    def put(self, key, value):
        if self.__ttl_seconds == 0:
            return
        with self.__lock:
            self.__store(key, value)

    def __store(self, key, value):
        self.__entries[key] = (self.__clock() + self.__ttl_seconds, copy.deepcopy(value))
        self.__entries.move_to_end(key)
        while len(self.__entries) > self.__max_entries:
            self.__entries.popitem(last=False)

    def clear(self):
        with self.__lock:
            self.__entries.clear()


class UrllibTransport:
    def __call__(self, request):
        outgoing = Request(
            request.address,
            data=request.body,
            headers=request.headers,
            method=request.method,
        )
        try:
            with urlopen(outgoing, timeout=request.timeout) as received:
                return Response(received.status, dict(received.headers.items()), received.read())
        except HTTPError as error:
            return response_from_http_error(error)


def response_from_http_error(error):
    headers = {}
    if error.headers:
        headers = dict(error.headers.items())
    try:
        body = error.read()
    except Exception:
        body = b""
    return Response(error.code, headers, body)


class Connection:
    def __init__(self, transport, retry_policy, sleep):
        self.__transport = transport
        self.__retry_policy = retry_policy
        self.__sleep = sleep

    def __call__(self, request):
        attempt = 1
        while True:
            response = self.__attempt(request, attempt)
            if response is not None:
                return response
            attempt += 1

    def __attempt(self, request, attempt):
        try:
            response = self.__send(request)
        except (NetworkError, ApiTimeoutError):
            if not self.__retry_policy.allows_another_attempt(request.method, attempt):
                raise
            self.__sleep(self.__retry_policy.delay_after(attempt))
            return None
        if response.status_code not in RETRYABLE_STATUS_CODES:
            return response
        if not self.__retry_policy.allows_another_attempt(request.method, attempt):
            return response
        self.__sleep(self.__retry_policy.delay_after(attempt, response.retry_after_seconds()))
        return None

    def __send(self, request):
        try:
            return self.__transport(request)
        except HTTPError as error:
            return response_from_http_error(error)
        except TimeoutError as error:
            raise ApiTimeoutError(f"timeout calling {request.address}") from error
        except URLError as error:
            raise self.__translated_url_error(request, error) from error
        except OSError as error:
            raise NetworkError(f"network error calling {request.address}: {error}") from error

    def __translated_url_error(self, request, error):
        if isinstance(error.reason, TimeoutError) or "timed out" in str(error.reason):
            return ApiTimeoutError(f"timeout calling {request.address}")
        return NetworkError(f"network error calling {request.address}: {error.reason}")


def encoded_json_body(method, payload):
    if payload is None:
        return None
    if method in ("GET", "HEAD"):
        raise InvalidRequestError(f"{method} requests must not carry a JSON payload")
    try:
        return json.dumps(payload).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise InvalidRequestError(f"payload is not JSON serializable: {error}") from error


def parsed_json_body(response, address):
    if not response.body.strip():
        return None
    try:
        return json.loads(response.body)
    except (ValueError, TypeError, UnicodeDecodeError) as error:
        raise InvalidJsonError(f"invalid JSON from {address}") from error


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
    ):
        self.__base_address = BaseAddress(base_url)
        self.__default_timeout = validated_timeout(timeout)
        self.__default_headers = Headers({"Accept": "application/json"}).merged_with(Headers(headers))
        self.__connection = Connection(transport or UrllibTransport(), retry_policy or RetryPolicy(), sleep)
        self.__cache = ResponseCache(cache_ttl, cache_max_entries, clock)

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
        self.__cache.clear()

    def request_json(self, method, path, payload=None, timeout=None, headers=None):
        normalized_method = str(method).upper()
        if normalized_method not in SUPPORTED_METHODS:
            raise InvalidRequestError(f"unsupported HTTP method: {method!r}")
        address = self.__base_address(ResourcePath(path))
        body = encoded_json_body(normalized_method, payload)
        request_headers = self.__request_headers(headers, body)
        cache_key = (normalized_method, address, request_headers.cache_key())
        cached = self.__cached_value(normalized_method, cache_key)
        if cached is not MISSING_FROM_CACHE:
            return cached
        request = OutgoingRequest(
            normalized_method,
            address,
            request_headers.as_dict(),
            body,
            validated_timeout(self.__resolved_timeout(timeout)),
        )
        response = self.__connection(request)
        return self.__document_from(normalized_method, cache_key, address, response)

    def __resolved_timeout(self, timeout):
        if timeout is None:
            return self.__default_timeout
        return timeout

    def __request_headers(self, headers, body):
        merged = self.__default_headers.merged_with(Headers(headers))
        if body is None:
            return merged
        return merged.with_default("Content-Type", "application/json")

    def __cached_value(self, method, cache_key):
        if method != "GET":
            return MISSING_FROM_CACHE
        return self.__cache.get(cache_key)

    def __document_from(self, method, cache_key, address, response):
        if response.status_code >= 400:
            raise HttpStatusError(response.status_code, address, response.body)
        document = parsed_json_body(response, address)
        if method == "GET" and 200 <= response.status_code < 300:
            self.__cache.put(cache_key, document)
        return document


if __name__ == "__main__":
    client = ApiClient("https://jsonplaceholder.typicode.com")
    post = client.get_json("/posts/1")
    print(post["id"], post["title"])
