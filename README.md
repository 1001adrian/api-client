# REST API Client / Integration Example
> **About this project:** This is a teaching/study project created in December 2026
> as portfolio material. It is based on topics commonly taught in Brazilian
> programming courses and on subjects I teach (web programming, REST APIs,
> relational databases and C# for beginners). It is not production software,
> has no clients, and was not developed over months. The robustness features
> below were added in December 2026 as a study exercise, in the same spirit.

A small, dependency-free (Python standard library only) synchronous JSON REST
client built on `urllib`, with the pieces a real integration usually needs:
retries with exponential backoff, per-request timeouts, a TTL cache for GETs,
typed errors and input validation.

## What it demonstrates
- GET, POST, PUT, PATCH and DELETE with JSON bodies (`get_json`, `post_json`,
  `put_json`, `patch_json`, `delete_json`, or the generic `request_json`)
- Retry with configurable exponential backoff, only for transient failures:
  network errors, timeouts and HTTP 408, 429, 500, 502, 503, 504.
  A `Retry-After` header (seconds or HTTP date) is respected, capped by
  `max_delay`. Non-idempotent methods (POST, PATCH) are not retried unless
  the policy opts in with `retry_non_idempotent=True`, so a retry cannot
  silently create a resource twice.
- Timeout configurable per client and per request
- In-memory cache with TTL for successful GET responses (thread-safe,
  bounded size, mutation-isolated copies, `clear_cache()`; `cache_ttl=0`
  disables it)
- Typed errors, all under `ApiError`: `NetworkError`, `ApiTimeoutError`,
  `HttpStatusError` (with `status_code`, `address` and `response_body`),
  `InvalidJsonError` and `InvalidRequestError`
- Validation before any network call: base URL must be `http`/`https` with a
  host and no embedded credentials, paths must be relative, header names and
  values are checked (including CR/LF injection), timeouts and retry/cache
  settings must be sane, and payloads must be JSON serializable
- Injectable transport, sleep function and clock, so tests run fully offline

## Usage
```python
from client import ApiClient, ApiError, HttpStatusError, RetryPolicy

client = ApiClient(
    "https://jsonplaceholder.typicode.com",
    timeout=10,
    headers={"Authorization": "Bearer <token>"},
    retry_policy=RetryPolicy(max_attempts=3, base_delay=0.5, max_delay=8),
    cache_ttl=60,
)

post = client.get_json("/posts/1")                 # cached for 60s
fresh = client.get_json("/posts/1", timeout=2)     # per-request timeout
created = client.post_json("/posts", {"title": "hello", "userId": 1})
updated = client.put_json("/posts/1", {"title": "hello again"})
client.delete_json("/posts/1")                     # 204/empty body -> None

try:
    client.get_json("/missing")
except HttpStatusError as error:
    print(error.status_code, error.response_body)
except ApiError as error:
    print("request failed:", error)
```

Defaults: 3 attempts with 0.5s base delay doubling up to 8s, 10s timeout,
60s GET cache holding at most 128 entries, `Accept: application/json` on
every request and `Content-Type: application/json` whenever a body is sent.
Per-request headers merge over the client defaults.

## How to run
```bash
python3 client.py        # fetches one post (needs internet)
python3 -m unittest -v   # offline tests, no external network
```

The tests spin up a fake HTTP API with `http.server` on an ephemeral
localhost port (flaky 500s, 429 with `Retry-After`, a slow route, a counting
route for the cache, an echo route for methods/headers/bodies) plus a
scripted fake transport for deterministic backoff, `Retry-After` capping,
cache expiry with a fake clock and validation checks.

## Architecture
- `ApiClient` validates and builds each request, owns the cache and turns a
  `Response` into a parsed document or a typed error.
- `Connection` owns the retry loop: it calls the transport, translates
  `urllib` failures into typed errors and sleeps between attempts according
  to the `RetryPolicy`. Note that `urllib` raises `HTTPError` for 4xx/5xx;
  the transport converts that back into a normal `Response` so status
  handling and retries see the real status code and headers.
- A transport is any callable receiving an `OutgoingRequest`
  (`method`, `address`, `headers`, `body`, `timeout`) and returning a
  `Response` (`status_code`, `headers`, `body`). Production uses
  `UrllibTransport`; tests inject fakes through the same seam used for
  mocking in larger codebases. (This seam changed in the December 2026
  robustness pass: it used to receive just an address and a timeout, which
  could not express methods, bodies or headers.)
- `RetryPolicy`, `ResponseCache`, `Headers`, `BaseAddress` and
  `ResourcePath` each own one concern and validate their own inputs.

## Object Calisthenics refactor (December 2026)
This project was refactored in December 2026 as a study exercise applying
Jeff Bay's Object Calisthenics rules, and the robustness pass kept that
spirit where it helps clarity: no `else` anywhere, small single-purpose
classes and methods, wrapped/validated primitives instead of bare strings
and numbers, first-class collections (`Headers`, `ResponseCache`), spelled
out names and no comments in the code.

Deliberate exceptions, in favor of common sense over purism: data carriers
(`OutgoingRequest`, `Response`) and exceptions expose plain attributes,
configuration-heavy classes hold more than two instance variables, the
parsed JSON document is returned unwrapped so callers can use it directly,
and the public names keep their established acronyms (`ApiClient`,
`get_json`, HTTP, JSON).

## Limitations
- Synchronous only; no streaming, multipart uploads or non-JSON bodies
- The cache is per-process memory: no persistence, no shared cache, and no
  HTTP cache semantics (`ETag`, `Cache-Control`) beyond the fixed TTL
- Authentication is just headers you pass in; there is no OAuth/token refresh
- Retry-After is honored up to `max_delay`, never beyond it
