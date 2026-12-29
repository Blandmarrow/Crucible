# Backend tests

**Status: living.**

This file covers the conventions for writing or fixing a backend pytest test: which harness a test drives, what CI installs and how to add a dependency, the skip gates for optional dependencies (cv2, torch, symlinks), the fake LLM server, how `api_env` treats foreign keys, and the coverage, lint and migration-drift commands. The command line that runs the suite is in CLAUDE.md § Commands; the pre-merge gate table is in CLAUDE.md § Verification. The cv2 skip convention and the video fixtures live in `docs/dev/video/tests.md`.

## Which harness

Request-level tests drive `backend.main.app` over httpx (see
`backend/tests/conftest.py`); everything else is service-level. A fake shared across test
files lives in a non-`test_` module beside them, so pytest does not collect it, and imports no
`conftest` if anything outside pytest runs it: `fake_comfy.py` is the example
(`docs/dev/comfyui/run.md` § Testing the run), and `fake_llm.py` the second
(§ The fake LLM server below). Anything needing a
decodable video is gated on cv2 — see `docs/dev/video/tests.md` (§ cv2 in CI, and the skip
convention) before adding a test or a CI dependency there.

## What CI installs

**CI installs
`backend/requirements-ci.txt`** — the floor-pinned, torch-free base set all three CI jobs share
(each adding only its own alembic/uvicorn/cv2 on top); a new import in the app or the
suite's collection path goes there, not into a workflow's install line.

`openai` is in it although no import needs it (every app import of the SDK is lazy). The
fake LLM below serves the real SDK, and a fake checked only against a hand-made stand-in
can drift from what the SDK actually parses. It also means e2e provider calls reach the
network on CI as they do on a dev PC, instead of failing on the missing package. It came
in with M12's phase 0 (PR #178) and reached `main` with M12.

## Gating tests on optional dependencies

Torch is the one
dependency that will never arrive, so a test importing anything under `backend/ml/` past the
pure-numpy modules carries `conftest.needs_torch` (the sibling of `needs_cv2`) — without it
the module *errors* on the runner rather than skipping. Technical-only `quality_score` jobs
(including automated runs' Score stages) import their scorer lazily inside the check branch,
so they run torch-free without stubbing `aesthetic_scorer`; `test_score_chunking.py` pins
that by blocking both `backend.ml.aesthetic_scorer` and `torch` in `sys.modules`. A test
that creates a real symlink
likewise carries `conftest.needs_symlinks` (Windows refuses one without privilege, and
`backend-tests-windows` runs the suite there).

## No real LLM server

The autouse fixture `_no_real_llm_server` in `backend/tests/conftest.py` points
`run_service._LLM_TRANSPORT` at a transport that refuses every connection, for every test.
Test providers use `127.0.0.1:1234`, which is LM Studio's real port on a developer's
machine, so a run test could otherwise list or unload real models, and pass or fail by
what is running. A test that wants a server sets its own transport with `monkeypatch`.

The same fixture covers the two remote captioners (M10 T2). `ollama_captioner._HTTP_TRANSPORT`
gets the refusing transport. The OpenAI SDK is built on `httpx2`, so no `httpx` transport
reaches it: `openai_compat_captioner.make_client` is replaced by `RefusingOpenAIClient`
(in `conftest.py`), whose every request fails as a refused connection would. A test that
wants a server takes the `fake_llm` fixture (below), or patches `caption_image` itself.

A second autouse fixture, `_no_real_download`, does the same for pinned downloads: `backend/downloads.py::_open`, the one call that fetches the LaMa weights and the WordNet dictionary, raises `ConnectionRefusedError`. A test that wants bytes patches `downloads._open` itself, as `test_dictionary.py`'s `serve` does.

A third autouse fixture, `_reset_llm_coordination`, calls `llm_server.reset_state_for_tests()` and `llm_limiter.reset_state_for_tests()` before and after every test so module-level Strata server states, GPU claims, exclusive holds, and limiter slots never leak across tests.

## The fake LLM server

`backend/tests/fake_llm.py` is a fake OpenAI-compatible server, built for M12's analyst
and usable by anything that talks to a provider. It follows `fake_comfy.py`: one handler,
`FakeLLM.handle`, that knows no HTTP library and returns a `Plan` of parts (bytes, a
`Pause`, a `Stall`). Each adapter plays the parts its own way, which is what lets one
handler stream both in-process and over a socket:

- **`openai_client()`**: a real `AsyncOpenAI` whose `http_client` runs on a mock transport.
  The SDK is built on `httpx2`, so the adapter builds the transport from whichever flavour
  the installed SDK's own client class uses. The **`fake_llm` fixture** in `conftest.py`
  patches `make_client` to return this client, overriding the refusal for that test.
  `prompt_generator` and the provider model listing build their own clients, so the
  fixture does not reach them.
- **`transport()`**: an `httpx.MockTransport` for code on plain `httpx`
  (`run_service._LLM_TRANSPORT`). Streamed bodies are async iterators, so async clients only.
- **`serve()`**: a stdlib server on a real port for the e2e suite, whose backend is a
  separate process: `frontend/e2e/serve-llm.mjs` runs it as a third Playwright `webServer`
  on `E2E_LLM_PORT` (default 8197). Its lock covers only `handle`, never a streamed write,
  so a stalled stream does not block other requests.

It answers `/models` and `/chat/completions`, with or without a `/v1` prefix, plain and
streamed (with the usage chunk when `stream_options.include_usage` asks for it). Once a test sets `slots_n_ctx` it also answers `/slots` and `/props`, as llama.cpp
reports its context window. Other paths are 404s, LM Studio's own `/api/v1/models` included, so a run never takes its unload
branch against the fake. Usage counts message text, not image bytes, plus `fake_llm.image_tokens` per image part when a test sets it (an `int` or a `(width, height) -> int` callable for two-point `vision_probe` tests; default `0`, so unconfigured tests stay on text-only usage); a scripted `Reply` can also pass `prompt_tokens` to override the reported `usage.prompt_tokens` directly. Every request is recorded in `requests`
with its headers and parsed body, which is what a privacy test reads; e2e specs read the
same record from `GET /_fake/requests`.

A test scripts replies by pushing `Reply` objects onto `replies`, used first in order.
For deterministic in-process synchronization without wall-clock sleeps, a scripted `Reply`
can carry `on_enter: asyncio.Event` and `gate: asyncio.Event` (implemented as a `Gate`
part in `Plan.parts`, emitted before the body on plain replies and after the first content
chunk on streamed replies): `FakeLLM._wait` sets `on_enter` and awaits `gate` under the
client's read timeout, so tests pause a job or stream at an exact point and release it in a
`try...finally: gate.set()` block (`serve()` rejects `Gate` with `TypeError`).
After `replies`, in this order:

- **A request whose last message is a `tool` answer gets text quoting it** (M12 phase 3,
  `docs/dev/analyst/tools.md`), "The tool returned: …", so a tool round trip ends without
  scripting. A user message right after `tool` answers counts as part of them, since
  `view_images`' pixels arrive that way (batch F3): the reply adds "I see: image 3 red",
  each image's centre colour after its number, so a test proves the pixels arrived. This
  rule sits ahead of the markers on purpose: after `[[fake:tool]]` the marker is still the
  last user message, and would call the tool again forever.
- **A request offering the probe's tool, `crucible_echo`, calls it** with the word its
  prompt asks for, so the tool-call probe passes against the served fake, where e2e cannot
  script replies.
- **Otherwise a `[[fake:…]]` marker in the last user message picks a preset**, so a browser
  spec chooses through prompt text alone: `refusal`, `empty`, `length`, `context-full` (a
  `length` stop well under `max_tokens`, as a full context ends a reply; `length` itself
  reports `max_tokens` as its completion tokens), `overflow` (a 400
  `exceed_context_size_error`), `notes`, `notes-malformed`, `settings`, `settings-malformed`, `actions`,
  `threshold-action`, `actions-malformed`, `invented-ref`, `caption-action`, `recaption-action`,
  `check-action`, `label-action`, `look-for-action`, `caption-edit`, `content-groups`,
  `content-groups-phrases`, `tool`, `refs`, `view` (calls `view_images` with `{}`),
  `search-visual`, `visual-set`, `near-dupes`, `narrow-filter`, `make-set`, `filter-actions`,
  `folder-action`, the Plan-and-Run presets (`plan`, `plan-tier1`, `plan-audit`,
  `plan-make-set`, `plan-caption-edit`, `plan-cal-cap`, `plan-slow-pause`, each running
  `get_guide("plan")` in round 0 and `propose_plan` in round 1),
  `no-usage`, `cached`, `no` (a caption check's "no", with logprobs, so a marker inside one image's
  caption answers that image alone), `slow`, `stall`, `429`, `500` and `401`. An unknown
  marker is a 400 naming it. `slow` and `stall` work on plain requests too, which matters
  because a caption job does not stream: a plain reply waits the same total, and a plain
  stall answers nothing and then drops the connection.
- **Automated plan wakeups with `"slow-summary"`** (`_plan_wakeup_answer`): any
  `[Crucible Plan Update: ...]` wakeup request whose conversation or plan title contains
  `"slow-summary"` (used by `plan-cal-cap` and `plan-slow-pause`) streams a delayed
  (~2.25 s, `chunk_size=12`, `chunk_delay=0.75`) high-token (`prompt_tokens=3000`,
  `completion_tokens=500`) reply so E2E tests deterministically exercise slow paused
  wakeups and post-calibration token cap exhaustion.
- **Vision classifier prompts** (`_vision_classifier_answer`): requests carrying
  `vision_batching.py`'s `"precise visual dataset classifier"` system prompt are answered
  deterministically by inspecting attached image centre pixel colours without scripting —
  returning JSON verdicts for `visual_audit` (`drop` on red when the goal includes
  `drop-red`, `flag_retag` on blue when it includes `flag-blue`, otherwise `keep`) and
  allowed-value JSON objects for multi-axis `attribute_tag` (green maps to allowed value
  index 1 when available, others to index 0).
- **Without a marker, a request with `logprobs: true` gets a confident yes**, which lets the
  logprobs probe pass, **except a question about a bare colour** (`Does this image show:
  "red"?`, red, green or blue), answered by the image's centre
  pixel (`_colour_answer`). That is how one look-for run gets yeses and noes in e2e
  (`frontend/e2e/look-for.spec.ts`), where no marker can differ per image.

**The in-process path honours the client's read timeout.** A mock transport ignores it on
its own, so the fake raises the transport's `ReadTimeout` itself, which the SDK reports as
`APITimeoutError`, as a real socket does; an idle-timeout test works through either
adapter. **How each chat completion ended** lands in `endings`, the same in both
adapters: `done`, `client_gone` (the client cancelled, closed the stream, disconnected or
timed out first) or `timeout` (a stall ran its course). A cancel test reads it to prove
the stream was dropped. `backend/tests/test_fake_llm.py` pins all of this through the
real SDK, and `frontend/e2e/fake-llm.spec.ts` drives a caption job against the served
fake.

## Fast SQLite harness, `wait_for_job` & parallel runs

`api_env` stays file-backed (`tmp_path / "test.db"`) so tests that open a second
`sqlite3.connect` handle or exercise multi-connection pooling match production. Rather than
running `Base.metadata.create_all` (~145 DDL objects under default `synchronous=FULL`) per
test, `conftest.py` builds the empty schema once per worker process via in-memory
`sqlite3.Connection.serialize()` and exposes two helpers that `api_env` and direct-engine
tests share: `init_fast_sqlite_db(db_path)` writes the cached schema bytes, and
`configure_fast_sqlite(engine, foreign_keys=True)` installs per-connection
`PRAGMA synchronous=OFF`, `PRAGMA journal_mode=MEMORY` (never `OFF`, so `ROLLBACK` stays
atomic), `PRAGMA temp_store=MEMORY`, and `PRAGMA foreign_keys=ON` by default. Pass
`foreign_keys=False` only to plant a state the app cannot reach, with a comment saying why.

`api_env`'s FastAPI dependency override (`_override_get_db`) is kept at module level
reading `_ACTIVE_SESSION` rather than a per-test closure: FastAPI caches dependency
callables in `@lru_cache(maxsize=4096)` wrappers keyed on the function object, so a
per-test closure pinned every test's `AsyncEngine` and compiled-statement cache in RAM for
the whole session.

`wait_for_job()` polls on a short adaptive interval (2–10 ms) and waits until both
`job["status"]` is terminal *and* `job_queue.current_job_id != job_id`, guaranteeing that
`JobQueue._after_terminal` (leaf settlement and run/plan advance) has finished before the
test inspects follow-on state.

**Parallel runs (`pytest-xdist`).** `backend/requirements-dev.txt` includes `pytest-xdist`
so both local runs and CI (`backend-tests.yml`) can run `python -m pytest backend/tests/ -q -n auto`.
Each worker is a separate process, isolating module globals and `os.environ`. CI pins
`OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1`, and `MKL_NUM_THREADS=1` so parallel workers
do not oversubscribe vCPUs or stall on OpenBLAS spin-wait barriers under VM CPU steal.

## Coverage, lint and migrations

Coverage is opt-in:
add `--cov=backend` (or `--cov=backend/routers`) — there is no pytest `addopts`, so
CI runs plain. Its config is `.coveragerc` at the repo root, which pytest-cov finds only when
pytest runs from there. It sets `concurrency = greenlet,thread` and omits `backend/tests/` and
`backend/alembic/`. Do not drop the concurrency line: SQLAlchemy's async layer runs each query
in a greenlet, and model and file work goes through `run_in_executor`, so the default tracer
marks every line after an `await db.execute(...)` and every line in a worker thread as missed.
On 2026-11-08 that read `routers/images.py` at 55% against a real 89%, and `comfy.py` at 51%
against 83%. Lint the backend with `ruff check backend` (config in `ruff.toml`,
scoped to `E9`+`F`). Run `python scripts/check_migrations.py`
after a model/migration change (CI job `migration-drift`; see `docs/dev/database.md` § Migration drift check).
