"""Small REST client with injectable transport for testability."""
import json, urllib.request, urllib.error

class ApiError(Exception):
    pass

def _urllib_transport(url, timeout):
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status, response.read()

class ApiClient:
    def __init__(self, base_url, transport=_urllib_transport, timeout=10):
        self.base_url = base_url.rstrip("/")
        self.transport = transport
        self.timeout = timeout
    def get_json(self, path):
        url = f"{self.base_url}/{path.lstrip('/')}"
        try:
            status, body = self.transport(url, self.timeout)
        except urllib.error.URLError as e:
            raise ApiError(f"network error calling {url}: {e}") from e
        except TimeoutError as e:
            raise ApiError(f"timeout calling {url}") from e
        if status >= 400:
            raise ApiError(f"HTTP {status} from {url}")
        try:
            return json.loads(body)
        except (ValueError, TypeError) as e:
            raise ApiError(f"invalid JSON from {url}") from e

if __name__ == "__main__":
    client = ApiClient("https://jsonplaceholder.typicode.com")
    post = client.get_json("/posts/1")
    print(post["id"], post["title"])
