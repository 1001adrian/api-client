import copy
import json
import math
import random
import re
from abc import ABC
from abc import abstractmethod
from datetime import UTC
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.parse import unquote
from urllib.parse import urlparse

IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "PUT", "DELETE", "OPTIONS"})
SUPPORTED_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"})
TRANSIENT_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
HEADER_NAME_PATTERN = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
MAX_RESPONSE_BODY_BYTES = 10 * 1024 * 1024
MAX_TIMEOUT_SECONDS = 24 * 60 * 60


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


class ResponseTooLargeError(ApiError):
    pass


class HttpStatusError(ApiError):
    def __init__(self, status_code, address, response_body=b""):
        super().__init__(f"HTTP {status_code} from {address}")
        self.status_code = int(status_code)
        self.address = str(address)
        self.response_body = response_body


def validated_non_negative(name, value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidRequestError(f"{name} must be a number, got {value!r}")
    if not math.isfinite(value):
        raise InvalidRequestError(f"{name} must be a finite number, got {value!r}")
    if value < 0:
        raise InvalidRequestError(f"{name} must not be negative, got {value!r}")
    return value


class HttpMethod:
    def __init__(self, name):
        normalized_name = str(name).upper()
        if normalized_name not in SUPPORTED_METHODS:
            raise InvalidRequestError(f"unsupported HTTP method: {name!r}")
        self.__name = normalized_name

    def is_idempotent(self):
        return self.__name in IDEMPOTENT_METHODS

    def accepts_payload(self):
        return self.__name not in ("GET", "HEAD")

    def is_cacheable(self):
        return self.__name == "GET"

    def mutates_resource(self):
        return self.__name in ("POST", "PUT", "PATCH", "DELETE")

    def __str__(self):
        return self.__name

    def __repr__(self):
        return f"HttpMethod({self.__name!r})"

    def __eq__(self, other):
        return self.__name == str(other)

    def __hash__(self):
        return hash(self.__name)


class Timeout:
    def __init__(self, seconds):
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            raise InvalidRequestError(f"timeout must be a number of seconds, got {seconds!r}")
        if not math.isfinite(seconds) or seconds <= 0 or seconds > MAX_TIMEOUT_SECONDS:
            message = f"timeout must be 0 to {MAX_TIMEOUT_SECONDS} seconds, got {seconds!r}"
            raise InvalidRequestError(message)
        self.__seconds = seconds

    def seconds(self):
        return self.__seconds

    def __float__(self):
        return float(self.__seconds)

    def __eq__(self, other):
        return isinstance(other, Timeout) and self.__seconds == other.seconds()

    def __hash__(self):
        return hash(self.__seconds)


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
        unprintable = any(
            ord(character) < 32 or 127 <= ord(character) < 160 or ord(character) > 255
            for character in value
        )
        if unprintable:
            message = f"header {name!r} value must be printable Latin-1 text"
            raise InvalidRequestError(message)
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
        return tuple(sorted((name.lower(), value) for name, value in self.__entries.values()))

    def __eq__(self, other):
        return isinstance(other, Headers) and self.cache_key() == other.cache_key()

    def __hash__(self):
        return hash(self.cache_key())


class BaseAddress:
    def __init__(self, text):
        if not isinstance(text, str) or not text.strip():
            raise InvalidRequestError(f"base_url must be a non-empty string, got {text!r}")
        if any(ord(character) <= 32 or ord(character) >= 127 for character in text):
            message = f"base_url must be printable ASCII, percent-encoded: {text!r}"
            raise InvalidRequestError(message)
        if "\\" in text:
            raise InvalidRequestError(f"base_url must not contain backslashes: {text!r}")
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

    def address_for(self, resource_path):
        return EndpointAddress(f"{self.__text}/{resource_path}")

    def __call__(self, resource_path):
        return str(self.address_for(resource_path))

    def __str__(self):
        return self.__text

    def __eq__(self, other):
        return isinstance(other, BaseAddress) and self.__text == str(other)

    def __hash__(self):
        return hash(self.__text)


class ResourcePath:
    def __init__(self, text):
        if not isinstance(text, str):
            raise InvalidRequestError(f"path must be a string, got {text!r}")
        if any(ord(character) <= 32 or ord(character) >= 127 for character in text):
            message = f"path must be printable ASCII without whitespace, percent-encoded: {text!r}"
            raise InvalidRequestError(message)
        if "://" in text:
            raise InvalidRequestError(f"path must be relative to the base_url, got {text!r}")
        if "\\" in text or "#" in text:
            raise InvalidRequestError(f"path must not contain backslashes or a fragment: {text!r}")
        decoded_path = unquote(text.split("?", 1)[0])
        if "\\" in decoded_path or any(
            segment in (".", "..") for segment in decoded_path.split("/")
        ):
            raise InvalidRequestError(f"path must not contain dot segments: {text!r}")
        self.__text = text.lstrip("/")

    def __str__(self):
        return self.__text

    def __eq__(self, other):
        return isinstance(other, ResourcePath) and self.__text == str(other)

    def __hash__(self):
        return hash(self.__text)


class EndpointAddress:
    def __init__(self, text):
        if any(ord(character) <= 32 or ord(character) >= 127 for character in str(text)):
            message = f"address must be printable ASCII, percent-encoded: {text!r}"
            raise InvalidRequestError(message)
        if "\\" in str(text):
            raise InvalidRequestError(f"address must not contain backslashes: {text!r}")
        parsed = urlparse(str(text))
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise InvalidRequestError(f"address must be an http or https URL with a host: {text!r}")
        if parsed.username or parsed.password:
            raise InvalidRequestError("address must not embed credentials; use headers instead")
        self.__text = str(text)

    def is_related_to(self, other):
        if not isinstance(other, EndpointAddress):
            return False
        if self.__origin() != other.__origin():
            return False
        own_segments = self.__path_segments()
        other_segments = other.__path_segments()
        shared_length = min(len(own_segments), len(other_segments))
        return own_segments[:shared_length] == other_segments[:shared_length]

    def __origin(self):
        parsed = urlparse(self.__text)
        return (parsed.scheme, parsed.netloc)

    def __path_segments(self):
        parsed = urlparse(self.__text)
        segments = parsed.path.split("/")
        return tuple(segment for segment in segments if segment)

    def __str__(self):
        return self.__text

    def __eq__(self, other):
        return isinstance(other, EndpointAddress) and self.__text == str(other)

    def __hash__(self):
        return hash(self.__text)


def contains_lone_surrogate(value):
    pending = [value]
    while pending:
        current = pending.pop()
        if isinstance(current, str) and any(
            0xD800 <= ord(character) <= 0xDFFF for character in current
        ):
            return True
        if isinstance(current, dict):
            pending.extend(current.keys())
            pending.extend(current.values())
        if isinstance(current, (list, tuple)):
            pending.extend(current)
    return False


class JsonBody:
    def __init__(self, method, payload):
        self.__encoded = self.__encode(HttpMethod(method), payload)

    def __encode(self, method, payload):
        if payload is None:
            return None
        if not method.accepts_payload():
            raise InvalidRequestError(f"{method} requests must not carry a JSON payload")
        if contains_lone_surrogate(payload):
            raise InvalidRequestError("payload must not contain lone surrogate characters")
        try:
            return json.dumps(payload).encode("utf-8")
        except (TypeError, ValueError, RecursionError) as error:
            raise InvalidRequestError(f"payload is not JSON serializable: {error}") from error

    def is_present(self):
        return self.__encoded is not None

    def as_bytes(self):
        return self.__encoded


class RequestBody:
    def __init__(self, encoded):
        if encoded is not None and not isinstance(encoded, (bytes, bytearray)):
            raise InvalidRequestError(f"request body must be bytes or None, got {encoded!r}")
        self.__encoded = None
        if encoded is not None:
            self.__encoded = bytes(encoded)

    def is_present(self):
        return self.__encoded is not None

    def as_bytes(self):
        return self.__encoded

    def __eq__(self, other):
        return isinstance(other, RequestBody) and self.__encoded == other.as_bytes()

    def __hash__(self):
        return hash(self.__encoded)


class StatusCode:
    def __init__(self, value):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ApiError(f"status code must be an integer, got {value!r}")
        self.__value = value

    def is_successful(self):
        return 200 <= self.__value < 300

    def is_error(self):
        return not self.is_successful()

    def indicates_transient_failure(self):
        return self.__value in TRANSIENT_STATUS_CODES

    def __int__(self):
        return self.__value

    def __str__(self):
        return str(self.__value)

    def __eq__(self, other):
        return self.__value == int(other)

    def __hash__(self):
        return hash(self.__value)


class CacheKey:
    def __init__(self, method, address, headers):
        self.__method = HttpMethod(method)
        self.__address = EndpointAddress(address)
        self.__headers = headers

    def is_affected_by(self, other):
        if not isinstance(other, CacheKey):
            return False
        return self.__address.is_related_to(other.__address)

    def __eq__(self, other):
        if not isinstance(other, CacheKey):
            return False
        return self.__identity() == other.__identity()

    def __identity(self):
        return (str(self.__method), str(self.__address), self.__headers.cache_key())

    def __hash__(self):
        return hash(self.__identity())

    def __repr__(self):
        return f"CacheKey({self.__method} {self.__address})"


class ApiRequest:
    def __init__(self, method, address, headers, body, timeout):
        self.__method = HttpMethod(method)
        self.__address = EndpointAddress(address)
        self.__headers = self.__validated_headers(headers)
        self.__body = RequestBody(body)
        self.__timeout = Timeout(timeout)
        if self.__body.is_present() and not self.__method.accepts_payload():
            raise InvalidRequestError(f"{self.__method} requests must not carry a JSON payload")

    def __validated_headers(self, headers):
        if isinstance(headers, Headers):
            return headers
        return Headers(headers)

    @property
    def method(self):
        return str(self.__method)

    @property
    def address(self):
        return str(self.__address)

    @property
    def headers(self):
        return self.__headers.as_dict()

    @property
    def body(self):
        return self.__body.as_bytes()

    @property
    def timeout(self):
        return self.__timeout.seconds()

    def is_cacheable(self):
        return self.__method.is_cacheable()

    def mutates_resource(self):
        return self.__method.mutates_resource()

    def has_body(self):
        return self.__body.is_present()

    def cache_key(self):
        return CacheKey(self.__method, self.__address, self.__headers)

    def permits_retry_under(self, retry_policy):
        return retry_policy.permits_retry_of(self.__method)

    def __repr__(self):
        return f"ApiRequest({self.__method} {self.__address})"


class ApiResponse:
    def __init__(self, status_code, headers, body):
        self.__status_code = StatusCode(status_code)
        self.__headers = {str(name).lower(): value for name, value in dict(headers or {}).items()}
        self.__body = body or b""
        if len(self.__body) > MAX_RESPONSE_BODY_BYTES:
            message = f"response body exceeds {MAX_RESPONSE_BODY_BYTES} bytes"
            raise ResponseTooLargeError(message)

    @property
    def status_code(self):
        return int(self.__status_code)

    @property
    def headers(self):
        return dict(self.__headers)

    @property
    def body(self):
        return self.__body

    def is_successful(self):
        return self.__status_code.is_successful()

    def forbids_storage(self):
        directives = {
            part.strip().split("=", 1)[0]
            for part in str(self.__headers.get("cache-control", "")).lower().split(",")
        }
        if directives & {"no-store", "no-cache", "private"}:
            return True
        if "set-cookie" in self.__headers:
            return True
        varied = {part.strip() for part in str(self.__headers.get("vary", "")).split(",")}
        return "*" in varied

    def indicates_transient_failure(self):
        return self.__status_code.indicates_transient_failure()

    def raise_if_error(self, address):
        if self.__status_code.is_error():
            raise HttpStatusError(self.__status_code, address, self.__body)

    def document(self, address):
        if not self.__body.strip():
            return None
        try:
            document = json.loads(self.__body)
        except (ValueError, TypeError, UnicodeDecodeError, RecursionError) as error:
            raise InvalidJsonError(f"invalid JSON from {address}") from error
        if contains_lone_surrogate(document):
            raise InvalidJsonError(f"invalid JSON from {address}")
        return document

    def retry_after_seconds(self):
        raw_value = self.__headers.get("retry-after")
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
            moment = moment.replace(tzinfo=UTC)
        return max(0.0, (moment - datetime.now(UTC)).total_seconds())

    def __repr__(self):
        return f"ApiResponse({self.__status_code})"


class AttemptNumber:
    def __init__(self, value):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise InvalidRequestError(f"attempt number must be a positive integer, got {value!r}")
        self.__value = value

    def next(self):
        return AttemptNumber(self.__value + 1)

    def has_reached(self, limit):
        return self.__value >= limit

    def __int__(self):
        return self.__value

    def __str__(self):
        return str(self.__value)

    def __eq__(self, other):
        return self.__value == int(other)

    def __hash__(self):
        return hash(self.__value)


class Attempt:
    def __init__(self, number, outcome):
        self.__number = AttemptNumber(int(number))
        self.__outcome = outcome

    def number(self):
        return self.__number

    def produced_response(self):
        return isinstance(self.__outcome, ApiResponse)

    def failed_transiently(self):
        if isinstance(self.__outcome, (NetworkError, ApiTimeoutError)):
            return True
        if isinstance(self.__outcome, ApiResponse):
            return self.__outcome.indicates_transient_failure()
        return False


class AttemptHistory:
    def __init__(self):
        self.__attempts = []

    def record(self, attempt):
        expected_number = AttemptNumber(len(self.__attempts) + 1)
        if attempt.number() != expected_number:
            raise ApiError(f"attempts must be recorded in order, expected {expected_number}")
        self.__attempts.append(attempt)

    def count(self):
        return len(self.__attempts)

    def next_number(self):
        return AttemptNumber(len(self.__attempts) + 1)

    def last(self):
        if not self.__attempts:
            return None
        return self.__attempts[-1]


class RequestExecution:
    def __init__(self, request):
        self.__request = request
        self.__attempts = AttemptHistory()
        self.__finished = False

    def request(self):
        return self.__request

    def is_finished(self):
        return self.__finished

    def attempt_count(self):
        return self.__attempts.count()

    def current_attempt(self):
        last_attempt = self.__attempts.last()
        if last_attempt is None:
            raise ApiError("no attempt has been made yet")
        return last_attempt.number()

    def send_via(self, transport):
        if self.__finished:
            raise ApiError("a finished execution cannot make another attempt")
        attempt_number = self.__attempts.next_number()
        try:
            response = transport(self.__request)
        except ApiError as failure:
            self.__attempts.record(Attempt(attempt_number, failure))
            raise
        self.__attempts.record(Attempt(attempt_number, response))
        return response

    def finish_with(self, response):
        self.__finish()
        return response

    def fail_with(self, failure):
        self.__finish()
        return failure

    def __finish(self):
        if self.__finished:
            raise ApiError("an execution can only finish once")
        if self.__attempts.count() == 0:
            raise ApiError("an execution cannot finish before its first attempt")
        self.__finished = True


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
        if not math.isfinite(backoff_factor):
            raise InvalidRequestError(f"backoff_factor must be finite, got {backoff_factor!r}")
        if backoff_factor < 1:
            raise InvalidRequestError(f"backoff_factor must be at least 1, got {backoff_factor!r}")
        self.__max_attempts = max_attempts
        self.__base_delay = base_delay
        self.__max_delay = max_delay
        self.__backoff_factor = backoff_factor
        self.__jitter = jitter
        self.__retry_non_idempotent = retry_non_idempotent

    def permits_retry_of(self, method):
        if HttpMethod(method).is_idempotent():
            return True
        return self.__retry_non_idempotent

    def has_attempts_left_after(self, attempt):
        return not AttemptNumber(int(attempt)).has_reached(self.__max_attempts)

    def allows_another_attempt(self, method, attempt):
        if not self.has_attempts_left_after(attempt):
            return False
        return self.permits_retry_of(method)

    def delay_after(self, attempt, retry_after=None):
        try:
            exponential_delay = self.__base_delay * self.__backoff_factor ** (int(attempt) - 1)
        except OverflowError:
            exponential_delay = self.__max_delay
        delay = min(exponential_delay, self.__max_delay)
        if retry_after is not None:
            delay = max(delay, min(retry_after, self.__max_delay))
        if self.__jitter > 0:
            delay = delay + random.uniform(0, self.__jitter)
        return delay


class RetryDecision:
    def __init__(self, should_retry, delay_seconds):
        self.__should_retry = should_retry
        self.__delay_seconds = delay_seconds

    @classmethod
    def retrying_after(cls, delay_seconds):
        return cls(True, delay_seconds)

    @classmethod
    def giving_up(cls):
        return cls(False, 0)

    def should_retry(self):
        return self.__should_retry

    def delay_seconds(self):
        return self.__delay_seconds


class RetryService:
    def __init__(self, retry_policy):
        self.__retry_policy = retry_policy

    def decide_after_response(self, request, attempt, response):
        if not response.indicates_transient_failure():
            return RetryDecision.giving_up()
        return self.__decide(request, attempt, response.retry_after_seconds())

    def decide_after_failure(self, request, attempt, failure):
        if not isinstance(failure, (NetworkError, ApiTimeoutError)):
            return RetryDecision.giving_up()
        return self.__decide(request, attempt, None)

    def __decide(self, request, attempt, retry_after):
        if not self.__retry_policy.has_attempts_left_after(attempt):
            return RetryDecision.giving_up()
        if not request.permits_retry_under(self.__retry_policy):
            return RetryDecision.giving_up()
        return RetryDecision.retrying_after(self.__retry_policy.delay_after(attempt, retry_after))


class CachePolicy:
    def __init__(self, ttl_seconds, max_entries):
        validated_non_negative("cache_ttl", ttl_seconds)
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries < 1:
            message = f"cache_max_entries must be a positive integer, got {max_entries!r}"
            raise InvalidRequestError(message)
        self.__ttl_seconds = ttl_seconds
        self.__max_entries = max_entries

    def is_enabled(self):
        return self.__ttl_seconds > 0

    def expiry_from(self, moment):
        return moment + self.__ttl_seconds

    def exceeds_capacity(self, entry_count):
        return entry_count > self.__max_entries


class CachedResponse:
    def __init__(self, key, document, expires_at):
        self.__key = key
        self.__document = copy.deepcopy(document)
        self.__expires_at = expires_at

    def key(self):
        return self.__key

    def is_fresh_at(self, moment):
        return moment < self.__expires_at

    def document(self):
        return copy.deepcopy(self.__document)


class ResponseRepository(ABC):
    @abstractmethod
    def find(self, key):
        raise NotImplementedError

    @abstractmethod
    def save(self, key, document):
        raise NotImplementedError

    def invalidate(self, key):
        self.clear()

    @abstractmethod
    def clear(self):
        raise NotImplementedError
