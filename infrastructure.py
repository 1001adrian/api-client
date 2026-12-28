import threading
import time
from collections import OrderedDict
from urllib.error import HTTPError
from urllib.error import URLError
from urllib.request import Request
from urllib.request import urlopen

from domain import ApiError
from domain import ApiResponse
from domain import ApiTimeoutError
from domain import CachedResponse
from domain import NetworkError
from domain import ResponseRepository


def response_from_http_error(error):
    headers = {}
    if error.headers:
        headers = dict(error.headers.items())
    try:
        body = error.read()
    except Exception:
        body = b""
    return ApiResponse(error.code, headers, body)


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
                return ApiResponse(received.status, dict(received.headers.items()), received.read())
        except HTTPError as error:
            return response_from_http_error(error)


class TranslatingTransport:
    def __init__(self, transport):
        self.__transport = transport

    def __call__(self, request):
        try:
            return self.__transport(request)
        except ApiError:
            raise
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


class InMemoryResponseRepository(ResponseRepository):
    def __init__(self, cache_policy, clock=time.monotonic):
        self.__cache_policy = cache_policy
        self.__clock = clock
        self.__entries = OrderedDict()
        self.__lock = threading.Lock()

    def find(self, key):
        if not self.__cache_policy.is_enabled():
            return None
        with self.__lock:
            return self.__fresh_entry(key)

    def __fresh_entry(self, key):
        entry = self.__entries.get(key)
        if entry is None:
            return None
        if not entry.is_fresh_at(self.__clock()):
            del self.__entries[key]
            return None
        self.__entries.move_to_end(key)
        return entry

    def save(self, key, document):
        if not self.__cache_policy.is_enabled():
            return
        with self.__lock:
            self.__store(key, document)

    def __store(self, key, document):
        expires_at = self.__cache_policy.expiry_from(self.__clock())
        self.__entries[key] = CachedResponse(key, document, expires_at)
        self.__entries.move_to_end(key)
        while self.__cache_policy.exceeds_capacity(len(self.__entries)):
            self.__entries.popitem(last=False)

    def invalidate(self, key):
        with self.__lock:
            self.__remove_affected(key)

    def __remove_affected(self, key):
        for cached_key in list(self.__entries):
            if cached_key.is_affected_by(key):
                del self.__entries[cached_key]

    def clear(self):
        with self.__lock:
            self.__entries.clear()
