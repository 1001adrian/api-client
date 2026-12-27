import unittest
from urllib.error import URLError

from client import ApiClient
from client import ApiError
from client import HttpStatus
from client import Response
from client import ResponseBody


def response_with(status_value, content):
    return Response(HttpStatus(status_value), ResponseBody(content))


class RecordingTransport:
    def __init__(self, response):
        self.__response = response
        self.__recorded_call = None

    def __call__(self, address, timeout):
        self.__recorded_call = (str(address), timeout)
        return self.__response

    def verify_call(self, test_case, expected_address, expected_timeout):
        test_case.assertEqual(self.__recorded_call, (expected_address, expected_timeout))


class FailingTransport:
    def __init__(self, error):
        self.__error = error

    def __call__(self, address, timeout):
        raise self.__error


class TestApiClient(unittest.TestCase):
    def test_success(self):
        transport = RecordingTransport(response_with(200, b'{"id": 1}'))
        client = ApiClient("https://example.test/", transport, timeout=5)
        self.assertEqual(client.get_json("/posts/1"), {"id": 1})
        transport.verify_call(self, "https://example.test/posts/1", 5)

    def test_http_error(self):
        transport = RecordingTransport(response_with(404, b"{}"))
        with self.assertRaises(ApiError):
            ApiClient("https://example.test", transport).get_json("/nope")

    def test_invalid_json(self):
        transport = RecordingTransport(response_with(200, b"not json"))
        with self.assertRaises(ApiError):
            ApiClient("https://example.test", transport).get_json("/posts/1")

    def test_network_error(self):
        transport = FailingTransport(URLError("down"))
        with self.assertRaises(ApiError):
            ApiClient("https://example.test", transport).get_json("/posts/1")

    def test_timeout_error(self):
        transport = FailingTransport(TimeoutError())
        with self.assertRaises(ApiError):
            ApiClient("https://example.test", transport).get_json("/posts/1")


if __name__ == "__main__":
    unittest.main()
