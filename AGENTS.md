# jobrake agent instructions

Use the code and docs in this repo as evidence of past decisions, not as a prose template.
Judge changes by whether the code and docs read and work well, not just by ticking rules. Preserve
useful facts, concrete examples, citations, and the author's voice across docs and comments.

## Purpose

jobrake is an async Python package and CLI that reads job postings without sign-in from multiple
boards (public APIs, feeds, and web/mobile app endpoints) and returns them in one shared record
format. The design follows from this purpose; no caller's needs shape it. Runtime dependencies stay
minimal: `httpx` and `beautifulsoup4`.

## Architecture map

- `src/jobrake/models.py`: `JobDict`, `Place`, `make_job`, `make_places`, and `Stopped`.
- `src/jobrake/countries.py`: ISO 3166-1 table and `alpha2` (shared by `@checked` and
  `make_places`).
- `src/jobrake/fetchkit.py`: `Fetcher` protocol, `FetchResult`, `HttpxFetcher`, and
  `RetryingFetcher`.
- `src/jobrake/cache.py`: SQLite cache of `JobDict` rows keyed by `(site, id)` and shared `CACHE`.
- `src/jobrake/utils.py`: `SITE_NAMES`, `site_options`, `@checked`/`Checked`, `menu_codes`,
  `report_progress`, HTML/JSON/date/URL helpers.
- `src/jobrake/cli.py` & `io.py`: builds `jobrake <site> <command>` dynamically from `SITES` and
  renders JSON, JSONL, and CSV.
- `src/jobrake/sites/__init__.py`: `SITES` registry plus public `scrape`, `check`, and `identify`.
- `src/jobrake/sites/responses.py`: shared response readers (`read_json`, `read_xml`, `read_html`,
  `json_ld`), pagination (`collect`, `offset_pages`), `parse_postings`, `failure`, `RateLimited`,
  `UNREADABLE`.
- `src/jobrake/sites/postings.py`: shared detail-fetching loop (`fill_details`), `postings_of`,
  and `readable_url`.
- `src/jobrake/sites/<site>`: one module per site (packages for `linkedin/` and `indeed/`). Exports
  `search` and optionally `postings` or lookups (`places`, `companies`, `attributes`, `filters`).
  Sites supporting `postings` or `identify` also define `card(reference)` (outside `__all__`),
  which parses one posting URL or raises `ValueError`. LinkedIn's `postings` also accepts bare
  numeric posting IDs.
- `tests/`: fully offline suite using `tests/fakes.py` and `tests/fakesite.py`.

**Adding a new site:** add `src/jobrake/sites/<site>.py`, register it in `SITES`
(`sites/__init__.py`) and `SITE_NAMES` (`utils.py`), and add `docs/sites/<site>.md` (listed in
`docs/README.md`). `scrape`, the CLI, and the contract tests in `tests/test_scrape.py` pick it up
automatically.

## Non-goals

- Local filtering or sorting of results, or translating options between sites. Return what the site
  serves.
- Retries for failures other than HTTP 429. Pacing from the first request, unless a site requires it.
- Cleaning up messy descriptions. `html_text` decodes twice-escaped characters for every site. Beyond
  that, ugly text is better than lost text: do not guess what to delete or add a fix for one site.
- Browser-based scraping or optional transport backends.
- Backwards-compatibility shims or deprecation aliases. Remove old names on rename.
- Speculative "just in case" code for response shapes, URL variants, or domains a site has not
  actually been observed serving. Every hypothetical branch adds code and tests for unobserved
  behavior; wait until a real site breaks before generalizing.
- Chasing messy or ambiguous edges—keep refusing custom domains on vendor-hosted ATSs,
  locale-ambiguous dates, per-portal numeric filter IDs, and separate product variants rather than
  guessing or over-engineering.
- Permissive-for-its-own-sake input handling. Stay strict on safety and structure (reject ports,
  userinfo, dot-segments, and malformed hosts), and be permissive only at the sweet spot where it
  costs almost nothing and clearly helps callers (such as ignoring paths on `--board` URLs or
  sharing one URL parser between `board` and `card`).

## Core contracts

- **Naming:** Use `site` (never "provider"). ATS boards declare a required `board: str` (`-b`):
  employer slug, or career site URL for Avature, Cornerstone, iCIMS, SuccessFactors, and Workday.
  `country` accepts ISO 3166-1 alpha-2 or alpha-3 (case-insensitive); `@checked` passes upper-case
  alpha-2 to sites.
- **Records & places:** Identity (`site`, `id`, `url`) and summary (`title`, `company`, `locations`,
  `date`) keys are always present; detail keys are omitted when absent or empty (`None`, blank
  strings, empty lists/dicts; `0` is preserved). `locations` is a list of `Place` in the site's
  order (`[]` when none was extracted). Each `Place` has `name` (site label or joined parts) plus
  only the parts the site gave, with `country_code` normalized to upper-case alpha-2 by
  `make_places`. Never parse structured parts out of a label; deduplicate two places only when
  equal after normalization, and merge two entries into one place only when the site's response
  says so. Empty `locations` never overrides a non-empty one during merges. Site-only fields live
  in `site_data` (documented on that site's page) and move to `JobDict` once a second site shares
  the same meaning.
- **Options:** `search` exposes only server-supported filters as keyword-only
  `Annotated[T, "help"]` (`T` in `str`, `int`, `bool`, `list[str]`, or `| None`), with defaults in
  the signature (`False` for booleans); lookups and `postings` take one positional argument after
  `fetcher`. Shared option names keep one type, meaning, and unit across sites. Every exported site
  function uses `@checked` (with `validator=` for site-specific rules) so both calls and `.check()`
  fail before the first request: `TypeError` for unknown, missing, or wrong-type args, and
  `ValueError` for out-of-range values, blank required strings, blank list entries, or
  site-rejected values (except live-catalog checks like UN Careers duty stations).
- **Failures, `details`, & `postings`:** Failed requests, non-200 responses, and unreadable payloads
  raise `Stopped(partial=...)`. A site that sends fewer postings than it reports, or that caps its
  results, gets a warning, and the search returns what it sent. One that reports postings but sends
  none jobrake can read raises `Stopped`. Add `details` on `search` when search cards lack fields
  the posting endpoint serves, and export `postings(fetcher, references)` when a posting URL alone
  can be read back. `postings_of` validates every reference with `card` before the first request.
  `postings` never raises `Stopped`: it keys results by the input references, maps gone postings to
  `None`, and omits failed references. Details searches put unread URLs in `Stopped.failed` when the
  site exports `postings`, so `postings` can retry them even if a later search drops them.
- **Detail merging:** When `--details` merges a fetched posting into a search card, the posting
  wins for every field with a value (not `None` or `[]`; `site_data` merges key-by-key) while the
  card keeps its `site`, `id`, and `url`. `readable_url` rejects a search card whose URL `card` does
  not read back unchanged.
- **Transport & pacing:** Callers own and close any `Fetcher` they pass in, and custom `Fetcher`s
  must honor `follow_redirects=False` (used by LinkedIn, SuccessFactors, and Wellfound). `@checked`
  wraps the fetcher in a `RetryingFetcher`: requests run at full speed until a site answers HTTP 429,
  then retry up to 3 times after `Retry-After` or 10 seconds, with 10 seconds before each later
  request of that call, overlapping ones included. A `Retry-After` of more than a minute is not
  retried. Only LinkedIn is paced from the start, and it opts out of the `RetryingFetcher`:
  `paced_fetch` pins fabrics, paces process-wide, retries 429s up to 5 times, and handles
  HTTPS-only LinkedIn redirects hop-by-hop. Posting-page reads use 2 workers per fabric, with each
  concurrent call running its own pool. Workday reads 4 postings at a time and sends them without
  cookies, and every other site reads one.
- **Caching:** Only the posting loop (`sites/postings.py`) uses `cache.CACHE`, transparently,
  configured via `JOBRAKE_CACHE_PATH` and `JOBRAKE_CACHE_TTL` (no per-call cache flags). Cached
  rows carry no version and pass through `make_job` on read; rows rejected by the current schema
  count as cache misses, while parser fixes reach cached postings only when their rows expire.
- **CLI & logging:** Library code logs under `jobrake` and never prints. The CLI writes logs and
  progress to stderr and data to stdout. Exit codes: `0` complete, `1` stopped/failed/write error,
  `2` bad arguments, `130`/SIGINT on Ctrl-C (removing any newly created `--output` file on write
  errors or Ctrl-C). Stopped searches and `postings` runs with failed references still write
  collected records, or write nothing when none were collected, so an empty document comes only
  from a command that completed. An unwritable stderr (closed pipe), or closed stdout under
  `-h`/`--version`, keeps the exit status unchanged.

## Docs and style

- Always write `jobrake` in lowercase. The authors are "we". Wrap Markdown prose near 100 columns.
- Keep module docstrings to one line; put rationale and contracts on the symbol that owns them.
  User-facing errors and warnings state what happened, the likely cause when known, and a concrete
  next action.
- A site function's docstring states only what is specific to that site. Shared contracts (pacing,
  `Stopped`, option checks) are documented once, on the symbols that own them.
- Inside `sites/`, use site terminology (`postings`, `cards`, `fields`; Indeed uses `job`). Use
  "job" and "job dict" only where the package promises them (`models`, `scrape`, and the README).
  Describe detail fields as what we extract when present (avoid "the posting states"). Keep
  "hydrate" in code docstrings; README says "fetch" or "fill".
- jobrake states `robots.txt` rules and does not enforce them: following a site's rules is up to the
  user. When `robots.txt` disallows an address jobrake requests, say so under `Terms` on that site's
  page. Do not give `robots.txt` as the reason jobrake leaves something out.
- Tagline at the top of `README.md`: `"The job boards shed new postings every day. Bring a rake."`
- Doc layout:
  - `README.md`: install, real runnable example + output, shared options, formats, sites table,
    pacing/caching overview.
  - `docs/README.md`: docs index linking to the guide, reference, and every site page.
  - `docs/guide.md`: cross-site workflows.
  - `docs/reference.md`: record schema, field matrix, CLI, Python API, configuration.
  - `docs/sites/<site>.md`: standalone guide per site. Standard `##` sections (`Options`, `Lookups`,
    `Fields`, `Requests`, `Terms`) keep that relative order when present; extra `##` sections are
    allowed when helpful.
- Keep CLI `--help` terse (first docstring line + `Annotated` help); put quirks on the site page.
- Write docs in plain, direct English for job seekers and developers. Avoid stiff telegraphic
  wording (`carries`, `holds`, `gives no`, `A record has no...`), internal jargon (`card`, `record`)
  in site pages, em-dash overuse, and copy-pasted sentence templates across pages.
- Skip documenting internals, input normalization, request page sizes, and what `--help` or logs
  already say. State empirically observed site behavior plainly (and note when it is unreliable)
  without repeating `"in our tests"`.
- A comment on a live-site quirk says what the site does and why the code needs it. Add a date only
  when the code would break if the site changed. Leave out sample sizes and how it was tested.
- Keep `CHANGELOG.md` entries concise and user-facing: group edge-case hardening instead of listing
  every fuzzer counterexample or warning-wording tweak separately.

## Testing

- Give each contract one home. Test shared machinery (`@checked`, `read_json`,
  `offset_pages`/`collect`, `postings_of`/`fill_details`, `make_job`, the cache) once, at its owner.
  A site test asserts only what that site decides: its requests, parsing, paging quirks, and which
  answers mean a posting is gone or a read failed.
- Build fixtures from trimmed real responses, noting where and when they were fetched, and keep
  them in the site's own test file. Cut fields the parser never reads, but keep one it deliberately
  leaves out.
- In the happy path, compare whole records (`assert jobs == [{...}]`) so an extra or missing key
  fails. Assert single fields only for targeted edge cases.
- Give each test one scenario, named for the behavior it checks. Use `@pytest.mark.parametrize`
  tables instead of `for` loops or tests that stack several stories.
- Check external contracts against independently written values; a module constant compared with
  itself proves only that it is wired in. Test through public functions, and call private helpers
  only for golden vectors such as `adzuna._sign`.
- Don't assert another module's log or error wording. Assert the outcome, or a fragment the site's
  own code writes.
- Treat file size as a smell test, not a cap: about 100–200 lines for a simple API board and
  250–350 for an HTML or ATS site with `postings`. Past that, look for shared contracts tested
  again.

## Live requests and verification

- The test suite is offline. Ask before making live requests to external boards, and keep any live
  probes small (especially on LinkedIn, where concurrent runs from the same IP share rate limits).
- A change is ready when `prek run --all-files` exits 0 (`ruff check`, `ruff format`, `ty`, and
  `pytest`).

## Git workflow

- Never commit or push directly to `main`, and never force-push `main`. Always work on a
  short-lived local branch (`fix/...`, `feat/...`, `docs/...`).
- Iterate locally until `prek run --all-files` passes, commits are clean, and the diff is vetted
  (no secrets or stray files). GitHub keeps pushed PR commits permanently under `refs/pull/*`, so
  only push clean branches.
- Open a PR and wait for all cross-platform CI checks to pass before merging into `main`
  (fast-forward/rebase or squash), then delete the branch.
- The `main` branch ruleset requires the five job names in `.github/workflows/ci.yml`; update the
  ruleset if any CI job name or matrix Python version changes.
