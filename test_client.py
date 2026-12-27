import json, unittest, urllib.error
from client import ApiClient, ApiError

class TestApiClient(unittest.TestCase):
    def test_success(self):
        fake = lambda url, timeout: (200, json.dumps({"id": 1}).encode())
        self.assertEqual(ApiClient("https://example.test", fake).get_json("/posts/1"), {"id": 1})
    def test_http_error(self):
        fake = lambda url, timeout: (404, b"{}")
        with self.assertRaises(ApiError):
            ApiClient("https://example.test", fake).get_json("/nope")
    def test_invalid_json(self):
        fake = lambda url, timeout: (200, b"not json")
        with self.assertRaises(ApiError):
            ApiClient("https://example.test", fake).get_json("/posts/1")
    def test_network_error(self):
        def fake(url, timeout):
            raise urllib.error.URLError("down")
        with self.assertRaises(ApiError):
            ApiClient("https://example.test", fake).get_json("/posts/1")

if __name__ == "__main__":
    unittest.main()
