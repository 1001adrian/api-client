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
