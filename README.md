# REST API Client / Integration Example
> **About this project:** This is a teaching/study project created in December 2026
> as portfolio material. It is based on topics commonly taught in Brazilian
> programming courses and on subjects I teach (web programming, REST APIs,
> relational databases and C# for beginners). It is not production software,
> has no clients, and was not developed over months.

## What it demonstrates
- Consuming a public REST API (JSONPlaceholder) with `urllib`
- Error handling: HTTP errors, timeouts and invalid JSON become clear exceptions
- Injectable transport so tests run offline with a fake response

## How to run
```bash
python3 client.py        # fetches one post (needs internet)
python3 -m unittest -v   # offline tests with a fake transport
```

## Architecture decisions
- The transport is a parameter: production uses `urllib`, tests inject fakes.
  This is the same seam used for mocking in larger codebases.
- A transport is any callable receiving an address and a timeout in seconds
  and returning a `Response`; `ApiClient` itself only joins the base address
  with the resource path and asks the response for its parsed document.

## Object Calisthenics refactor (December 2026)
This project was refactored in December 2026 as a study exercise applying
Jeff Bay's Object Calisthenics rules, keeping the same behavior and tests:

1. **One level of indentation per method** — no nested blocks inside a
   method; conditionals, `try` and `with` each stand alone in small methods.
2. **Never use `else`** — there is no `else` anywhere in the code or tests.
3. **Wrap primitives and strings** — `BaseAddress`, `ResourcePath`,
   `EndpointAddress`, `Timeout`, `HttpStatus` and `ResponseBody` wrap the
   raw strings, numbers and bytes instead of passing them around bare.
4. **First-class collections** — the request headers live in a `Headers`
   class whose only job is holding that collection.
5. **One dot per line (Law of Demeter)** — no chained attribute access;
   objects are callable (`status(address)`, `body(address)`) so callers
   never reach through one object to talk to another.
6. **Don't abbreviate** — names are spelled out (`resource_path`,
   `recorded_call`, `expected_timeout`); established acronyms that are part
   of the public names (`ApiClient`, `get_json`, HTTP, JSON) are kept.
7. **Keep entities small** — every class is well under 50 lines.
8. **At most two instance variables per class** — for example `ApiClient`
   holds only a base address and a connection; `Response` holds only a
   status and a body.
9. **No getters, setters or public properties** — state is private
   (name-mangled) and behavior is requested, not extracted: tell, don't ask.

Deliberate exceptions, in favor of common sense over purism: the parsed
JSON document is returned unwrapped so callers can use it directly, the
public names keep their acronyms, and lines such as
`json.loads(self.__content)` contain two dots without any chained access
(one belongs to `self`), which does not violate Demeter.
