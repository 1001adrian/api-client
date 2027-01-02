import time

from application import ApiClient
from application import RequestExecutor
from domain import ApiError
from domain import ApiRequest
from domain import ApiResponse
from domain import ApiTimeoutError
from domain import Attempt
from domain import AttemptHistory
from domain import AttemptNumber
from domain import BaseAddress
from domain import CacheKey
from domain import CachePolicy
from domain import CachedResponse
from domain import EndpointAddress
from domain import Headers
from domain import HttpMethod
from domain import HttpStatusError
from domain import InvalidJsonError
from domain import InvalidRequestError
from domain import JsonBody
from domain import NetworkError
from domain import RequestBody
from domain import RequestExecution
from domain import ResourcePath
from domain import ResponseRepository
from domain import ResponseTooLargeError
from domain import RetryDecision
from domain import RetryPolicy
from domain import RetryService
from domain import StatusCode
from domain import Timeout
from infrastructure import InMemoryResponseRepository
from infrastructure import TranslatingTransport
from infrastructure import UrllibTransport

OutgoingRequest = ApiRequest
Response = ApiResponse


class Connection(RequestExecutor):
    def __init__(self, transport, retry_policy, sleep=time.sleep):
        super().__init__(TranslatingTransport(transport), RetryService(retry_policy), sleep)


__all__ = [
    "ApiClient",
    "ApiError",
    "ApiRequest",
    "ApiResponse",
    "ApiTimeoutError",
    "Attempt",
    "AttemptHistory",
    "AttemptNumber",
    "BaseAddress",
    "CacheKey",
    "CachePolicy",
    "CachedResponse",
    "Connection",
    "EndpointAddress",
    "Headers",
    "HttpMethod",
    "HttpStatusError",
    "InMemoryResponseRepository",
    "InvalidJsonError",
    "InvalidRequestError",
    "JsonBody",
    "NetworkError",
    "OutgoingRequest",
    "RequestBody",
    "RequestExecution",
    "RequestExecutor",
    "ResourcePath",
    "Response",
    "ResponseRepository",
    "ResponseTooLargeError",
    "RetryDecision",
    "RetryPolicy",
    "RetryService",
    "StatusCode",
    "Timeout",
    "TranslatingTransport",
    "UrllibTransport",
]


if __name__ == "__main__":
    client = ApiClient("https://jsonplaceholder.typicode.com")
    post = client.get_json("/posts/1")
    print(post["id"], post["title"])
