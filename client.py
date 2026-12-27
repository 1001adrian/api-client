import json
from urllib.error import URLError
from urllib.request import Request
from urllib.request import urlopen


class ApiError(Exception):
    pass


class Headers:
    def __init__(self, entries):
        self.__entries = entries

    def __call__(self):
        return dict(self.__entries)


class ResourcePath:
    def __init__(self, text):
        self.__text = str.lstrip(text, "/")

    def __str__(self):
        return self.__text


class EndpointAddress:
    def __init__(self, text):
        self.__text = text

    def __str__(self):
        return self.__text


class BaseAddress:
    def __init__(self, text):
        self.__text = str.rstrip(text, "/")

    def __call__(self, resource_path):
        return EndpointAddress(f"{self.__text}/{resource_path}")


class Timeout:
    def __init__(self, seconds):
        self.__seconds = seconds

    def __call__(self):
        return self.__seconds


class HttpStatus:
    def __init__(self, value):
        self.__value = value

    def __call__(self, address):
        if self.__value >= 400:
            raise ApiError(f"HTTP {self.__value} from {address}")


class ResponseBody:
    def __init__(self, content):
        self.__content = content

    def __call__(self, address):
        try:
            return json.loads(self.__content)
        except (ValueError, TypeError) as error:
            raise ApiError(f"invalid JSON from {address}") from error


class Response:
    def __init__(self, status, body):
        self.__status = status
        self.__body = body

    def __call__(self, address):
        self.__status(address)
        return self.__body(address)


class UrllibTransport:
    def __init__(self, headers):
        self.__headers = headers

    def __call__(self, address, timeout):
        request = Request(str(address), headers=self.__headers())
        with urlopen(request, timeout=timeout) as response:
            status = HttpStatus(response.status)
            body = ResponseBody(response.read())
            return Response(status, body)


class Connection:
    def __init__(self, transport, timeout):
        self.__transport = transport
        self.__timeout = timeout

    def __call__(self, address):
        try:
            return self.__transport(address, self.__timeout())
        except URLError as error:
            raise ApiError(f"network error calling {address}: {error}") from error
        except TimeoutError as error:
            raise ApiError(f"timeout calling {address}") from error


def default_transport():
    return UrllibTransport(Headers({"Accept": "application/json"}))


class ApiClient:
    def __init__(self, base_url, transport=None, timeout=10):
        self.__base_address = BaseAddress(base_url)
        self.__connection = Connection(transport or default_transport(), Timeout(timeout))

    def get_json(self, path):
        address = self.__base_address(ResourcePath(path))
        response = self.__connection(address)
        return response(address)


if __name__ == "__main__":
    client = ApiClient("https://jsonplaceholder.typicode.com")
    post = client.get_json("/posts/1")
    print(post["id"], post["title"])
