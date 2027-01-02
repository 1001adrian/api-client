<div align="center">

# 🔌 API Client

### Retries, backoff and caching for JSON APIs — without the footguns.

[![CI](https://github.com/1001adrian/api-client/actions/workflows/ci.yml/badge.svg)](https://github.com/1001adrian/api-client/actions/workflows/ci.yml) ![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white) ![58 tests](https://img.shields.io/badge/tests-58%20passing-brightgreen) ![Zero dependencies](https://img.shields.io/badge/dependencies-none%20(stdlib%20only)-blue) ![DDD + Object Calisthenics](https://img.shields.io/badge/design-DDD%20%2B%20Object%20Calisthenics-purple)

</div>

Calling a REST API is easy. Calling it **reliably** is where integrations
break: transient 500s, rate limits with `Retry-After`, slow endpoints, and
the classic disaster of retrying a POST and creating the resource twice.
This client handles all of it — **exponential backoff that respects
`Retry-After`, per-request timeouts, a TTL cache for GETs, typed errors and
validation before any network call** — in pure standard library, organized
as a **DDD bounded context** shaped by **Object Calisthenics**, with **58
fully offline tests** and CI on every push.

**✨ Highlights**

- 🔁 **Retries with judgment** — only transient failures (network, timeout,
  408/429/500/502/503/504); POST/PATCH are never retried unless you opt in
- ⏱️ **`Retry-After` respected** — seconds or HTTP date, capped by `max_delay`
- 🗄️ **TTL cache for GETs** — thread-safe, bounded, mutation-isolated copies
- 🧯 **Typed errors** — `NetworkError`, `ApiTimeoutError`, `HttpStatusError`,
  `InvalidJsonError`, `InvalidRequestError`, `ResponseTooLargeError`, all
  under `ApiError`
- 🔀 **Redirects without credential leaks** — `Authorization`/`Cookie` are
  stripped when a redirect crosses origins, and https→http downgrades,
  foreign schemes and credential-embedding redirect targets are refused
- 🛡️ **Validated before the wire** — base URL, relative paths, header
  injection (CR/LF), timeouts and payload serializability checked up front
- 🧪 **Offline by design** — injectable transport, clock and sleeper; tests
  run against a fake API on localhost

## 🏗️ Architecture

```mermaid
flowchart TD
    Caller["Your code"] --> Facade["Interface — client.py<br/>ApiClient facade"]
    Facade --> App["Application — application.py<br/>RequestExecutor orchestration"]
    App --> Domain["Domain — domain.py<br/>ApiRequest · RequestExecution · RetryPolicy · RetryService"]
    App --> Ports["Ports — transport · ResponseRepository"]
    Ports --> Infra["Infrastructure — infrastructure.py<br/>UrllibTransport · in-memory cache repository"]
```

The domain decides *whether* to retry; infrastructure only knows *how* to
send. `urllib` never leaks past its layer.

## ⚡ Try it in 30 seconds

```python
from client import ApiClient, RetryPolicy

client = ApiClient(
    "https://jsonplaceholder.typicode.com",
    timeout=10,
    retry_policy=RetryPolicy(max_attempts=3, base_delay=0.5, max_delay=8),
    cache_ttl=60,
)
post = client.get_json("/posts/1")
created = client.post_json("/posts", {"title": "hello", "userId": 1})
```

```bash
python3 -m unittest discover -v
```

> **📌 About this project — proudly, and honestly.** Built in **December
> 2026** as a teaching/study project and portfolio piece, drawing on subjects
> I teach (web programming, REST APIs, relational databases, C# for
> beginners). It is not production software, has no clients, and was not
> developed over months — the robustness features, the Object Calisthenics
> refactor and the DDD refactor all happened in that same month, as study
> exercises. The point is the engineering on display: read the code and judge
> the design, the tests and the trade-offs for yourself.

---

## What it demonstrates
- GET, POST, PUT, PATCH and DELETE with JSON bodies (`get_json`, `post_json`,
  `put_json`, `patch_json`, `delete_json`, or the generic `request_json`)
- Retry with configurable exponential backoff, only for transient failures:
  network errors, timeouts and HTTP 408, 429, 500, 502, 503, 504.
  A `Retry-After` header (seconds or HTTP date) is respected, capped by
  `max_delay`. Non-idempotent methods (POST, PATCH) are not retried unless
  the policy opts in with `retry_non_idempotent=True`, so a retry cannot
  silently create a resource twice.
- Redirects are followed safely: credentials (`Authorization`, `Cookie`,
  `Proxy-Authorization`) never cross origins, https is never downgraded to
  http, and a redirect that cannot be followed surfaces as
  `HttpStatusError` instead of a silent `None`. Response bodies are capped
  at 10 MiB (`ResponseTooLargeError` beyond that), so a hostile or broken
  server cannot exhaust memory
- Timeout configurable per client and per request (finite, up to 24h)
- In-memory cache with TTL for successful GET responses (thread-safe,
  bounded size, mutation-isolated copies, `clear_cache()`; `cache_ttl=0`
  disables it). Responses marked `no-store`/`no-cache`/`private`,
  `Vary: *` or carrying `Set-Cookie` are never stored, and a mutation whose
  outcome is unknown (timeout, network error, transient 5xx) invalidates
  the cached entries it may have changed
- Typed errors, all under `ApiError`: `NetworkError`, `ApiTimeoutError`,
  `HttpStatusError` (with `status_code`, `address` and `response_body`),
  `InvalidJsonError`, `InvalidRequestError` and `ResponseTooLargeError`
- Validation before any network call: base URL must be `http`/`https` with a
  host and no embedded credentials, paths must be relative percent-encoded
  ASCII without dot segments (`..`, including encoded forms) or fragments,
  header names and values are checked (including CR/LF injection and
  non-Latin-1 values the wire cannot carry), timeouts and retry/cache
  settings must be finite and sane, and payloads must be JSON serializable
  without lone surrogates
- Injectable transport, sleep function, clock and response repository, so
  tests run fully offline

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
cache expiry with a fake clock and validation checks. A second test module
covers the domain model directly: value objects, aggregate invariants,
retry decisions and the response repository.

## Bounded context: HTTP integration
There is exactly one bounded context here, **HTTP integration**: talking to a
remote JSON API reliably. Inside it, words like *request*, *attempt* and
*transient failure* have the precise meanings below; outside it (for example
in a caller's own business domain) they mean nothing in particular. The
context boundary is the transport seam plus the public `ApiClient` facade:
callers speak in paths, payloads and parsed JSON documents, the domain
speaks in requests, attempts and responses, and `urllib` specifics never
leak past the infrastructure layer. There are no other contexts to map to,
so there is deliberately no context map, no domain events and no event
sourcing — inventing them for a client this size would be decoration, not
design.

## Ubiquitous language
The same terms are used in the code, the tests and this README.

| Term in code | Em português | Meaning in this context |
| --- | --- | --- |
| request (`ApiRequest`) | requisição | One intended call to the API: method, address, headers, body and timeout, already validated |
| execution (`RequestExecution`) | execução | The lifecycle of carrying out one request, from first attempt to a final response or failure |
| attempt (`Attempt`, `AttemptNumber`) | tentativa | One actual send of the request through the transport; an execution has one or more |
| retry policy (`RetryPolicy`) | política de retry | The configured rules: how many attempts, how long to wait between them, whether non-idempotent methods may repeat |
| retry decision (`RetryDecision`) | decisão de retry | The verdict after an attempt: try again after a delay, or give up |
| response (`ApiResponse`) | resposta | What the API answered: status code, headers and body; it parses its own JSON document |
| cached response (`CachedResponse`) | resposta em cache | A stored GET document that stays fresh until its expiry moment |
| transient failure | erro transitório | A failure worth retrying: network error, timeout, or HTTP 408, 429, 500, 502, 503, 504 |
| permanent failure | erro permanente | Any other failure (for example 404 or invalid JSON); retrying would not help |
| idempotent method | método idempotente | A method that can safely repeat (GET, HEAD, PUT, DELETE, OPTIONS); POST and PATCH are not |
| document | documento | The parsed JSON value returned to the caller, unwrapped on purpose |

## Tactical patterns
- **Value objects** validate themselves on construction and compare by
  value: `HttpMethod` (knows if it is idempotent, cacheable, accepts a
  payload), `Timeout`, `Headers` (a first-class collection), `BaseAddress`,
  `ResourcePath`, `EndpointAddress`, `JsonBody`/`RequestBody`, `StatusCode`
  (knows if it is successful, an error, or a transient failure),
  `AttemptNumber`, `CacheKey`, `RetryPolicy`, `CachePolicy` and
  `RetryDecision`. There is no way to build an invalid one and fix it later.
- **Entities** have identity and a lifecycle: `Attempt` (identified by its
  number within an execution) and `CachedResponse` (identified by its
  `CacheKey`, fresh until it expires, handing out mutation-isolated copies
  of its document).
- **Aggregates** guard their invariants and are only touched through their
  root, tell-don't-ask style:
  - `ApiRequest` is the root over method, address, headers, body and
    timeout. It refuses, for example, a GET with a body or an address with
    embedded credentials, and it answers `is_cacheable()`, `cache_key()` and
    `permits_retry_under(policy)` instead of exposing its internals.
  - `RequestExecution` is the root over the request and its
    `AttemptHistory` (another first-class collection). Attempts must be
    recorded in order, an execution cannot finish before its first attempt,
    cannot finish twice, and cannot attempt again once finished. The
    executor tells it to `send_via(transport)` and `finish_with(response)`
    rather than manipulating its state.
- **Domain service**: `RetryService` owns the retry rules that belong to no
  single object — given a request, the attempt just made and its outcome
  (response or failure), it returns a `RetryDecision`. The policy holds the
  numbers; the service applies the language (transient vs. permanent,
  idempotent vs. not, attempts left vs. exhausted).
- **Repository**: `ResponseRepository` is a port declared in the domain
  (`find` a fresh cached response by key, `save` a document, `clear`).
  `InMemoryResponseRepository` in infrastructure implements it with a
  thread-safe, bounded, TTL-expiring store; the domain never knows it is a
  dict. `ApiClient` accepts any implementation via `response_repository=`.
- **Application services**: `ApiClient` runs the use case (build and
  validate the request, consult the repository, execute, translate the
  response into a document or a typed error, store cacheable documents) and
  `RequestExecutor` drives the attempt loop, asking `RetryService` after
  each attempt and sleeping between retries. `ApiClient` is also the
  composition root that wires the default infrastructure in.
- **Anti-corruption layer**: `UrllibTransport` and `TranslatingTransport`
  translate between the domain and `urllib` — including turning `HTTPError`
  back into a normal `ApiResponse` (so status handling and retries see the
  real status code and headers) and `URLError`/timeouts into typed domain
  errors. A transport is any callable receiving an `ApiRequest` and
  returning an `ApiResponse`; tests inject fakes through the same seam.

## Layers
- `domain.py` — value objects, entities, aggregates, `RetryService`, the
  `ResponseRepository` port and the typed errors. No I/O, no `urllib`
  requests, no sleeping; it can be tested without any of that.
- `application.py` — `ApiClient` and `RequestExecutor`, orchestrating the
  domain through ports.
- `infrastructure.py` — `UrllibTransport`, `TranslatingTransport` and
  `InMemoryResponseRepository`.
- `client.py` — the public facade re-exporting the names above, plus the
  `__main__` demo. The public API did not change in the DDD refactor:
  `OutgoingRequest`, `Response` and `Connection` remain as aliases of
  `ApiRequest`, `ApiResponse` and an executor pre-wired with the translating
  transport. One internal name did change: `ResponseCache` became
  `InMemoryResponseRepository`, because that is what it is. A request is
  also now built and validated before the cache is consulted, so an invalid
  per-request timeout or header is rejected even on a cache hit.

## Object Calisthenics, merged with DDD
This project was refactored in December 2026 applying Jeff Bay's Object
Calisthenics, and the DDD refactor kept the rules where they reinforce the
domain model — several of them point the same way: wrapping primitives
(rule 3) is exactly how value objects are born, first-class collections
(rule 4) became `Headers` and `AttemptHistory`, and no getters/setters
(rule 9) is tell-don't-ask on the aggregates. Also kept: no `else` anywhere
(rule 2), small single-purpose classes and methods (rules 1 and 7 as far as
practical), spelled-out names (rule 6) and no comments in the code — the
ubiquitous language carries the explanation instead.

Deliberate relaxations, documented rather than hidden:
- One dot per line (rule 5) and one level of indentation per method
  (rule 1) are followed as a guideline, not a law; a few orchestration
  methods chain a call or nest a loop with a condition where splitting
  further would obscure the flow.
- No class with more than two instance variables (rule 8) does not survive
  contact with aggregates and policies: `ApiRequest`, `RetryPolicy` and the
  repository legitimately hold several value objects. The spirit — no
  grab-bag state — is kept by making each field a named domain concept.
- No getters (rule 9) is relaxed at the seams: exceptions expose
  `status_code`/`address`/`response_body`, a transport reads
  `method`/`address`/`headers`/`body`/`timeout` off the request and
  `status_code`/`headers`/`body` off the response, and a few value objects
  expose their value (`Timeout.seconds()`, `RetryDecision.delay_seconds()`).
  Inside the domain, behavior is asked for, not data.
- The parsed JSON document is returned unwrapped so callers can use it
  directly, and the public names keep their established acronyms
  (`ApiClient`, `get_json`, HTTP, JSON).

## Limitations
- Synchronous only; no streaming, multipart uploads or non-JSON bodies
- The cache is per-process memory: no persistence, no shared cache, and no
  revalidation semantics (`ETag`, `max-age`) beyond the fixed TTL and the
  storage refusals above. The repository port would allow a persistent
  implementation, but none exists
- Response bodies over 10 MiB are rejected rather than streamed; there is
  no total-deadline across a slow-dripping body beyond the socket timeout
- Authentication is just headers you pass in; there is no OAuth/token refresh
- Retry-After is honored up to `max_delay`, never beyond it
- As DDD, this is deliberately small: one bounded context, aggregates whose
  identity is the object instance (no generated IDs), no domain events, no
  CQRS. The patterns earn their place by protecting invariants and naming
  the retry/cache rules; anything heavier would be study theater
