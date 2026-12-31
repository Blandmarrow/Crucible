"""HTTP-level test infrastructure.

Every other test module in this package exercises services and helpers directly.
That is why a hard crash in a router — `_register_file_sync` growing a third
return value while a caller still unpacked two — shipped with a green suite: no
test had ever driven a request through the real app.

This module closes that. `api_env()` drives `backend.main.app` over
`httpx.ASGITransport` against a throwaway SQLite file, with `settings.datasets_dir`
pointed at the same temp directory, so a test can call the endpoints a user calls.

Deliberately no `pytest_asyncio`: it is not in the venv, and the existing tests use
a hand-rolled `run(scenario())` (`asyncio.run`) helper. `api_env` is an async
context manager used inside such a scenario, so no plugin and no new dependency:

    def test_something(tmp_path):
        async def scenario():
            async with api_env(tmp_path) as env:
                r = await env.client.post("/api/v1/datasets/", json={"name": "d"})
                assert r.status_code == 201
        run(scenario())

The live `dataset_manager.db` at the repo root is never touched: the app's own
engine is never connected to (nothing calls `init_db`), `get_db` is overridden via
FastAPI dependency overrides, and `backend.database.AsyncSessionLocal` — which the
background job runners import at call time — is swapped for the temp one and
restored afterwards.
"""
import asyncio
import functools
import importlib.util
import io
import os
import sqlite3
import tempfile
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

import backend.database as database
import backend.models  # noqa: F401 — register every model on Base
from backend.config import settings
from backend.database import Base, get_db

API = "/api/v1"


@pytest.fixture(autouse=True)
def _no_real_llm_server(monkeypatch):
    """Keep every automated run's LLM-server call off the network.

    `run_service._LLM_TRANSPORT` carries the run's model listing (the start check, M6
    §6) and its unloads, and `llm_server` reads it at call time for the Strata GPU
    handoff (M6 §9), which every `comfy_generate` job runs. Its default is the real network, and the tests' providers point
    at `127.0.0.1:1234` — LM Studio's real port on a dev machine — so a test could list,
    or unload, the developer's own models. Every call now fails as a refused connection
    would, which is what CI sees; a test that wants a server sets its own transport.

    The two remote captioners get the same treatment (M10 T2). Ollama's clients are
    built on `ollama_captioner._HTTP_TRANSPORT`. The OpenAI SDK is built on `httpx2`,
    so no `httpx` transport reaches it: `openai_compat_captioner.make_client` is
    replaced by a client whose every request fails as a refused connection would. A
    test that wants a server patches `make_client` (or `caption_image`) itself.
    """
    from backend.ml import ollama_captioner, openai_compat_captioner
    from backend.services import run_service

    def _refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no LLM server in tests", request=request)

    monkeypatch.setattr(run_service, "_LLM_TRANSPORT", httpx.MockTransport(_refuse))
    monkeypatch.setattr(ollama_captioner, "_HTTP_TRANSPORT", httpx.MockTransport(_refuse))
    monkeypatch.setattr(openai_compat_captioner, "make_client", lambda *a, **k: RefusingOpenAIClient())


@pytest.fixture(autouse=True)
def _no_real_download(monkeypatch):
    """Keep every pinned download (`backend/downloads.py`) off the network.

    `downloads._open` is the one call that fetches the LaMa weights and the WordNet
    dictionary; here it fails as a refused connection would. A test that wants bytes
    patches `downloads._open` itself (see `test_dictionary.py`'s `serve`).
    """
    from backend import downloads

    def _refuse(url, timeout):
        raise ConnectionRefusedError(f"no network in tests: {url}")

    monkeypatch.setattr(downloads, "_open", _refuse)


@pytest.fixture(autouse=True)
def _clear_clip_text_cache():
    """Keep `clip_text`'s in-memory phrase LRU cache isolated between tests."""
    from backend.ml import clip_text

    clip_text.clear_phrase_cache()
    yield
    clip_text.clear_phrase_cache()


@pytest.fixture(autouse=True)
def _reset_llm_coordination():
    """Keep `llm_server`, `llm_limiter`, and `model_probes` module-level state isolated between tests."""
    from backend.services import llm_limiter, llm_server, model_probes

    llm_server.reset_state_for_tests()
    llm_limiter.reset_for_tests()
    model_probes.reset_for_tests()
    yield
    llm_server.reset_state_for_tests()
    llm_limiter.reset_for_tests()
    model_probes.reset_for_tests()


class RefusingOpenAIClient:
    """An `AsyncOpenAI` stand-in whose every chat request fails as a refused
    connection would. See `_no_real_llm_server`."""

    class _Completions:
        async def create(self, **_kwargs):
            raise ConnectionError("no LLM server in tests")

    def __init__(self):
        self.chat = type("_Chat", (), {"completions": self._Completions()})()
        self.closed = False

    async def close(self):
        self.closed = True

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        await self.close()


@pytest.fixture
def fake_llm(monkeypatch):
    """A `FakeLLM` (`backend/tests/fake_llm.py`) that `make_client` now returns a real
    `AsyncOpenAI` for, overriding `_no_real_llm_server`'s refusal for this test. Script
    replies with `fake_llm.replies.append(Reply(...))` or a `[[fake:…]]` marker, and
    read what was sent in `fake_llm.requests`. Code that builds its own client
    (`prompt_generator`, the provider model listing) is not covered."""
    from backend.ml import openai_compat_captioner
    from backend.tests.fake_llm import FakeLLM

    fake = FakeLLM()
    monkeypatch.setattr(
        openai_compat_captioner, "make_client",
        lambda base_url, api_key, timeout_s: fake.openai_client(api_key=api_key, timeout=timeout_s),
    )
    return fake


@pytest.fixture(autouse=True)
def _fresh_gpu_thread():
    """Give every test its own GPU thread (`device.run_on_gpu`, PM-035).

    The executor is a module global, so one test's call left blocked on it — a
    fake inference waiting on an Event the test never set, after a failure — would
    make every later GPU path in the session hang instead of fail. Dropping it
    without waiting leaves any stuck thread behind for that test alone.
    """
    yield
    from backend.ml import device

    device._reset_gpu_executor_for_tests(wait=False)


# Sentinel for "the variable was absent", which is not the same state as "" — clearing an
# override pops HF_TOKEN rather than blanking it, and
# test_settings_secrets.py::test_clearing_with_no_env_value_removes_the_variable asserts on
# exactly that distinction. `os.environ.get(var, "")` would erase it.
_ENV_UNSET = object()

# The per-test cv2 guard, defined once. Modules that need a decodable video for
# only *some* of their tests import this rather than declaring an identical
# `skipif` of their own — three had it copied before it lived here, which is the
# same drift `backend/media_types.py`'s header describes for extension sets. Use
# a module-level `pytest.importorskip("cv2")` only where every test in the file
# needs a container; per-test keeps the media-free cases running on a machine
# without opencv, including the structural mirror guards CLAUDE.md relies on.
needs_cv2 = pytest.mark.skipif(
    importlib.util.find_spec("cv2") is None, reason="opencv is not installed"
)

# The same guard for torch, which — unlike cv2 — CI will never have: every job
# installs `backend/requirements-ci.txt`, whose header explains why a torch-sized
# wheel stays out of it. A test that imports anything under `backend/ml/` past the
# pure-numpy modules therefore *errors* on the runner rather than skipping, and
# `find_spec` is the only way to ask without triggering the import. Applied
# per-test, not per-module: the files that need it (`test_scorer_failure_contract.py`)
# also hold cases that only touch the ORM, and those must keep running in CI.
needs_torch = pytest.mark.skipif(
    importlib.util.find_spec("torch") is None, reason="torch is not installed"
)


def _can_symlink() -> bool:
    with tempfile.TemporaryDirectory() as d:
        try:
            os.symlink(d, os.path.join(d, "probe"), target_is_directory=True)
        except (OSError, NotImplementedError):
            return False
    return True


# The same guard for a test that creates a real symlink. POSIX always can; Windows
# refuses (`OSError`, WinError 1314) unless Developer Mode is on or the process is
# elevated, which is the normal state of a dev box and not one CI can assume.
# Probed once, at collection, by actually making a link — no platform check
# predicts it. A test that only monkeypatches `is_symlink`/`is_junction` without
# creating a link does not need it.
needs_symlinks = pytest.mark.skipif(
    not _can_symlink(), reason="this platform/account cannot create symlinks"
)


def run(coro):
    """Run one async scenario. Mirrors the helper the other test modules use."""
    return asyncio.run(coro)


_EMPTY_SCHEMA_BYTES: bytes | None = None
_ACTIVE_SESSION: async_sessionmaker[AsyncSession] | None = None


def _empty_schema_bytes() -> bytes:
    """Build the empty SQLite schema once per worker process via sync sqlite3 + serialize().

    Guarantees 100% parity with `Base.metadata.create_all` (~16 ms once per worker vs
    ~380 ms per `api_env()` call under default `synchronous=FULL`).
    """
    global _EMPTY_SCHEMA_BYTES
    if _EMPTY_SCHEMA_BYTES is None:
        raw_con = sqlite3.connect(":memory:")
        try:
            sync_engine = create_engine("sqlite://", creator=lambda: raw_con)
            try:
                Base.metadata.create_all(sync_engine)
                _EMPTY_SCHEMA_BYTES = raw_con.serialize()
            finally:
                sync_engine.dispose()
        finally:
            raw_con.close()
    return _EMPTY_SCHEMA_BYTES


def init_fast_sqlite_db(db_path: Path) -> Path:
    """Write a pre-built empty Crucible schema SQLite file to `db_path` (~0.8 ms)."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db_path.write_bytes(_empty_schema_bytes())
    return db_path


def configure_fast_sqlite(engine: AsyncEngine, *, foreign_keys: bool = True) -> None:
    """Install fast throwaway-DB SQLite PRAGMAs on every connection of `engine`.

    Uses `journal_mode=MEMORY` (never `OFF`) so `ROLLBACK` / IntegrityError atomicity
    stays intact while eliminating per-commit fsyncs and rollback-journal file churn.
    `foreign_keys=True` stays on by default to match production (PM-016).
    """

    @event.listens_for(engine.sync_engine, "connect")
    def _fast_pragmas(dbapi_conn, _record):  # pragma: no cover - trivial
        cur = dbapi_conn.cursor()
        if foreign_keys:
            cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA synchronous=OFF")
        cur.execute("PRAGMA journal_mode=MEMORY")
        cur.execute("PRAGMA temp_store=MEMORY")
        cur.close()


async def _override_get_db():
    """Module-level FastAPI dependency override for `api_env()`.

    Kept at module level (rather than a per-test closure inside `api_env`) because
    FastAPI caches dependency callables in `@lru_cache(maxsize=4096)` wrappers keyed on
    the function object — a per-test closure pinned every test's `Session`/`AsyncEngine`/
    `_compiled_cache` in RAM for the whole pytest session.
    """
    assert _ACTIVE_SESSION is not None, "api_env() is not active"
    async with _ACTIVE_SESSION() as session:
        yield session


def enforce_foreign_keys(engine: AsyncEngine) -> None:
    """Install the `PRAGMA foreign_keys=ON` backend/database.py puts on the app engine.

    For any test that builds its own engine: the pragma is per connection and not
    persisted in the file, so an engine without this listener runs every FK in the
    schema unenforced — `ondelete` cascades included.
    """

    @event.listens_for(engine.sync_engine, "connect")
    def _fk_on(dbapi_conn, _record):  # pragma: no cover - trivial
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()


@dataclass
class ApiEnv:
    """Everything a request-level test needs."""
    client: httpx.AsyncClient
    Session: async_sessionmaker[AsyncSession]
    datasets_dir: Path

    async def create_dataset(self, name: str = "ds", **provenance) -> dict:
        """POST a dataset and return its JSON (the usual first line of a scenario)."""
        r = await self.client.post(f"{API}/datasets/", json={"name": name, **provenance})
        assert r.status_code == 201, r.text
        return r.json()


@asynccontextmanager
async def api_env(tmp_path: Path, *, foreign_keys: bool = True):
    # Snapshotted *before* the import below, not beside the module globals further down:
    # `backend.main` calls `secrets_service.sync_env(None)` at import, so the very first
    # api_env in a session projects `settings.hf_token` — the developer's real .env value,
    # or whatever the test monkeypatched onto the singleton — into a variable that may
    # have been absent. That write happens on the import line, and a snapshot taken after
    # it would record the leak as the value to restore.
    prev_hf_token = os.environ.get("HF_TOKEN", _ENV_UNSET)

    from backend.main import app

    global _ACTIVE_SESSION

    datasets_dir = tmp_path / "datasets"
    datasets_dir.mkdir(parents=True, exist_ok=True)
    db_path = init_fast_sqlite_db(tmp_path / "test.db")
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")

    # `foreign_keys` is on by default, because production is: SQLite defaults
    # `foreign_keys` OFF *per connection*, and this harness builds its own engine,
    # so it would never get the `PRAGMA foreign_keys=ON` backend/database.py
    # installs on the app engine. Run without it and every FK is unenforced — a
    # blind spot that once hid a real IntegrityError
    # (test_duplicate_video_fk_enforced.py) and lets a fixture insert rows
    # production would refuse. Pass `foreign_keys=False` only for a scenario that
    # must plant a state the app cannot reach (a dangling reference left by an
    # older build, say), and say why at the call site.
    configure_fast_sqlite(engine, foreign_keys=foreign_keys)

    Session = async_sessionmaker(engine, expire_on_commit=False)

    prev_datasets_dir = settings.datasets_dir
    prev_session_local = database.AsyncSessionLocal
    prev_active_session = _ACTIVE_SESSION
    settings.datasets_dir = datasets_dir
    # Background job runners do `from backend.database import AsyncSessionLocal`
    # *inside* the coroutine, so patching the module attribute reaches them.
    database.AsyncSessionLocal = Session
    _ACTIVE_SESSION = Session
    app.dependency_overrides[get_db] = _override_get_db

    # ASGITransport does not run the app's lifespan, and the lifespan would touch
    # the real database (init_db). Start just the piece a request-level test needs:
    # the background job worker, without which every enqueued job stays "pending".
    #
    # `job_queue` is a module-level singleton whose asyncio.Queue was created at
    # import time, and each scenario runs on a fresh `asyncio.run` loop — so the
    # queue has to be rebuilt here or `put()` raises "bound to a different event
    # loop". The worker resolves its session factory from its own module global, so
    # that is patched separately from `backend.database`.
    import backend.workers.job_queue as job_queue_mod
    from backend.workers.job_queue import job_queue

    prev_worker_session_local = job_queue_mod.AsyncSessionLocal
    job_queue_mod.AsyncSessionLocal = Session
    job_queue._queue = asyncio.Queue()
    job_queue._cancel_requested = set()
    job_queue._current_job_id = None
    job_queue._current_job_type = None
    await job_queue.start()
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            yield ApiEnv(client=client, Session=Session, datasets_dir=datasets_dir)
    finally:
        # `stop()` is bounded (GPT-012): a job still in flight is asked to stop
        # cooperatively, then force-cancelled after the grace, so a scenario that
        # returns mid-job costs at most a few seconds here rather than hanging the
        # run. The shorter grace keeps that cost small. A scenario should still
        # `wait_for_job(...)` before returning: a job cut short at teardown is a
        # job whose outcome the test never checked.
        await job_queue.stop(grace=2.0)
        job_queue_mod.AsyncSessionLocal = prev_worker_session_local
        _ACTIVE_SESSION = prev_active_session
        if prev_active_session is None:
            app.dependency_overrides.pop(get_db, None)
        settings.datasets_dir = prev_datasets_dir
        database.AsyncSessionLocal = prev_session_local
        # Runs before `monkeypatch.undo()`: `api_env` exits inside the test body while
        # monkeypatch unwinds at teardown, so where a test also recorded HF_TOKEN with
        # monkeypatch, that recorded value is what this restore just wrote back.
        if prev_hf_token is _ENV_UNSET:
            os.environ.pop("HF_TOKEN", None)
        else:
            os.environ["HF_TOKEN"] = prev_hf_token
        await engine.dispose()


@functools.lru_cache(maxsize=64)
def _png_bytes_cached(color: tuple[int, ...], size: tuple[int, int], text_items: tuple[tuple[str, str], ...]) -> bytes:
    from PIL import Image as PilImage
    from PIL import PngImagePlugin

    info = PngImagePlugin.PngInfo()
    for k, v in text_items:
        info.add_text(k, v)
    buf = io.BytesIO()
    PilImage.new("RGB", size, color).save(buf, "PNG", pnginfo=info)
    return buf.getvalue()


def png_bytes(color=(10, 120, 200), size=(16, 16), **text) -> bytes:
    """A real PNG, optionally carrying tEXt chunks (Author/Copyright/…).

    Shared by every request-level test that needs a file to upload; kept here so
    a new smoke test does not reach into another test module for it.
    """
    return _png_bytes_cached(tuple(color), tuple(size), tuple(sorted(text.items())))


@functools.lru_cache(maxsize=64)
def _jpeg_bytes_cached(color: tuple[int, ...], size: tuple[int, int]) -> bytes:
    from PIL import Image as PilImage

    buf = io.BytesIO()
    PilImage.new("RGB", size, color).save(buf, "JPEG", quality=95)
    return buf.getvalue()


def jpeg_bytes(color=(200, 60, 20), size=(16, 16)) -> bytes:
    """A real JPEG. Companion to `png_bytes` for tests that need two files whose
    stems can collide but whose extensions differ (thumbnail-stem clobber cases)."""
    return _jpeg_bytes_cached(tuple(color), tuple(size))


@functools.lru_cache(maxsize=64)
def _bmp_bytes_cached(colour: tuple[int, ...], size: tuple[int, int]) -> bytes:
    from PIL import Image as PilImage

    buf = io.BytesIO()
    PilImage.new("RGB", size, colour).save(buf, "BMP")
    return buf.getvalue()


def bmp_bytes(colour=(200, 90, 40), size=(32, 24)) -> bytes:
    """A real BMP — the fixture for the PNG-fallback paths.

    `.bmp` is in `media_types.IMAGE_EXTENSIONS` and is one of the four suffixes
    `utils.normalize_image_format` refuses to write back, so every save path
    reached with one of these writes a `.png` beside it instead (PM-009). Prefer
    it to `.avif`, also in the set: AVIF is a build-time Pillow feature, so a
    fixture in that format may not be readable in CI.
    """
    return _bmp_bytes_cached(tuple(colour), tuple(size))


@functools.lru_cache(maxsize=64)
def _mp4_bytes_cached(frames: int, size: tuple[int, int], fps: float) -> bytes:
    import tempfile

    import cv2
    import numpy as np

    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "fixture.mp4"
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, size)
        assert writer.isOpened(), "cv2 could not open an mp4v VideoWriter"
        for i in range(frames):
            writer.write(np.full((size[1], size[0], 3), (i * 5) % 255, np.uint8))
        writer.release()
        return path.read_bytes()


def mp4_bytes(frames: int = 25, size=(64, 48), fps: float = 25.0) -> bytes:
    """A real, decodable .mp4 — the video counterpart of `png_bytes`.

    The repo ships no sample media, so video fixtures are synthesized. cv2's
    VideoWriter cannot write to a buffer, hence the temp file. `mp4v` is the
    fourcc to use: `avc1` needs an h264 encoder that is not present in the
    opencv-python wheel, and its writer silently fails to open. 50 frames at
    64x48 come to about 3.4 KB.

    Each frame gets a different flat colour so shot/frame-picking code has
    something to distinguish, and the file stays trivially compressible.
    """
    return _mp4_bytes_cached(frames, tuple(size), fps)


@functools.lru_cache(maxsize=64)
def _mp4_shots_bytes_cached(shots: int, frames_per_shot: int, size: tuple[int, int], fps: float) -> bytes:
    import tempfile

    import cv2
    import numpy as np

    palette = [
        (40, 40, 220), (40, 220, 40), (220, 40, 40),
        (220, 220, 40), (220, 40, 220), (40, 220, 220),
    ]
    w, h = size
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "shots.mp4"
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, size)
        assert writer.isOpened(), "cv2 could not open an mp4v VideoWriter"
        for s in range(shots):
            base = np.full((h, w, 3), palette[s % len(palette)], np.uint8)
            # A moving bright block: without any change inside a shot the encoder
            # emits near-identical frames and every sharpness score ties.
            for i in range(frames_per_shot):
                frame = base.copy()
                x = (i * 7) % max(w - 40, 1)
                frame[h // 3: h // 3 + 40, x: x + 40] = 255
                writer.write(frame)
        writer.release()
        return path.read_bytes()


def mp4_shots_bytes(
    shots: int = 3,
    frames_per_shot: int = 30,
    size=(320, 240),
    fps: float = 25.0,
) -> bytes:
    """A real .mp4 with hard cuts between distinctly-coloured shots.

    Two departures from `mp4_bytes`, both forced:

    - **320x240, not 64x48.** `AdaptiveDetector` auto-sizes its edge kernel from
      the frame size, and at 64x48 that degenerates — it finds nothing at all on
      a file whose cuts are obvious to the eye.
    - **>= 24 frames per shot.** `min_scene_len` defaults to 15 frames and the
      extraction job raises it further; a shorter shot is merged into its
      neighbour and the fixture silently tests a different thing.

    Each shot is a flat saturated colour with a little texture, so
    `frame_colour()` can read a written frame back and say which shot it came
    from — the video equivalent of `test_video_poster.py::_grey`.
    """
    return _mp4_shots_bytes_cached(shots, frames_per_shot, tuple(size), fps)


@functools.lru_cache(maxsize=64)
def _mp4_telecine_bytes_cached(frames: int, size: tuple[int, int], fps: float, shift: int) -> bytes:
    import tempfile

    import cv2
    import numpy as np

    w, h = size
    yy, xx = np.mgrid[0:h, 0:w]

    def source(t: int) -> np.ndarray:
        """One progressive 24 fps frame: the grating panned by `t * shift`."""
        v = (np.sin((xx + yy + t * shift) / 3.0) * 60 + 128).astype(np.uint8)
        return np.dstack([v] * 3)

    def weave(a: np.ndarray, b: np.ndarray) -> np.ndarray:
        """Even rows from one instant, odd rows from the next — a combed frame."""
        out = a.copy()
        out[1::2] = b[1::2]
        return out

    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "telecine.mp4"
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, size)
        assert writer.isOpened(), "cv2 could not open an mp4v VideoWriter"
        for i in range(frames):
            src = i * 4 // 5  # 24 -> 30
            writer.write(
                weave(source(src), source(src + 1)) if i % 5 in (3, 4) else source(src)
            )
        writer.release()
        return path.read_bytes()


def mp4_telecine_bytes(
    frames: int = 60,
    size=(320, 240),
    fps: float = 29.97,
    shift: int = 7,
) -> bytes:
    """A real .mp4 carrying a 3:2 pulldown pattern — the telecine fixture.

    `probe_samples`' telecine pass is gated on ~29.97/30 fps, so **every other
    `mp4_*` helper here (all 25.0 fps) leaves that branch unreachable** — not
    under-asserted, never executed. That gate is the whole reason this fixture
    exists; `fps` must stay inside `abs(fps - 29.97) < 0.2` or the pass it is
    written for silently does not run and the test still passes.

    Three constraints, each of which quietly breaks detection if changed:

    - **The pan must be whole-frame.** `combing_ratio` averages row differences
      over the *entire* frame, so a small moving object dilutes to nothing: a
      50x60 block on this fixture's grating peaks at 0.65, under the 0.9
      threshold. A full-frame pan of a diagonal grating reads 2.77 combed
      against 0.51 clean — wide margins on both sides, so encoder noise cannot
      flip a frame.
    - **The grating must be diagonal.** `combing_ratio` returns 0.0 when
      same-parity rows are identical (`d2 < COMBING_D2_FLOOR`), which a purely
      horizontal pan of purely horizontal stripes produces. The diagonal gives
      both the vertical detail `d2` needs and the horizontal structure a pan can
      move.
    - **>= `PROBE_TELECINE_RUN` frames after the midpoint.** The pass seeks to
      the middle sample and reads 20 *consecutive* frames from there; 60 leaves
      room. `telecine_from_series` needs `TELECINE_MIN_SAMPLES` (13) of them.

    The 5-frame cadence is 3 clean : 2 combed, which is what 24 fps film becomes
    at 30: duty 0.40, mid-range of `TELECINE_DUTY_RANGE`. Phase alignment does
    not matter — the decision is a lag-5 autocorrelation.
    """
    return _mp4_telecine_bytes_cached(frames, tuple(size), fps, shift)


@functools.lru_cache(maxsize=64)
def _mp4_corrupt_bytes_cached(
    keep_frac: float, shots: int, frames_per_shot: int, size: tuple[int, int], fps: float
) -> bytes:
    full = _mp4_shots_bytes_cached(shots, frames_per_shot, size, fps)
    return full[: int(len(full) * keep_frac)]


def mp4_corrupt_bytes(
    keep_frac: float = 0.6,
    *,
    shots: int = 3,
    frames_per_shot: int = 30,
    size=(320, 240),
    fps: float = 25.0,
) -> bytes:
    """A real mp4 with its tail cut off — a file cv2 cannot open at all.

    Named for what it *is*, not for what it was meant to be. The intent was a
    "posters fine, dies partway through extraction" fixture, and truncation does
    not produce one: `cv2.VideoWriter` puts the `moov` atom at the **end** of
    the file, so cutting the tail removes the index and `isOpened()` returns
    False. Verified — 0 frames grabbed.

    That makes it the right fixture for the *ingest gate* and for
    `detect_shots` refusing to fall back on a file that will not open, and the
    wrong one for the consecutive-failure circuit breaker. Test that by
    injecting failures into `render_shot`, which is deterministic; a fixture
    that happens to die at the right moment is not.
    """
    return _mp4_corrupt_bytes_cached(keep_frac, shots, frames_per_shot, tuple(size), fps)


def frame_colour(path) -> tuple[int, int, int]:
    """Dominant RGB of an extracted frame, for asserting *which shot* it came
    from. Reads the median rather than the mean so the moving white block in
    `mp4_shots_bytes` does not shift the answer."""
    import numpy as np
    from PIL import Image as PilImage

    with PilImage.open(path) as img:
        arr = np.asarray(img.convert("RGB")).reshape(-1, 3)
    return tuple(int(v) for v in np.median(arr, axis=0))


async def upload_video(env, dataset_id: str, name: str = "a.mp4", data: bytes | None = None) -> dict:
    """Upload one video through the gallery upload endpoint and return its row."""
    r = await env.client.post(
        f"{API}/images/upload",
        params={"dataset_id": dataset_id},
        files=[("files", (name, data if data is not None else mp4_bytes(), "video/mp4"))],
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["videos"], f"video was not ingested: {body}"
    filename = body["videos"][0]
    listing = (await env.client.get(f"{API}/videos/", params={"dataset_id": dataset_id})).json()
    return next(v for v in listing if v["filename"] == filename)


async def upload_image(
    env, dataset_id: str, name: str = "a.png", data: bytes | None = None, subfolder: str = ""
) -> dict:
    """Upload one image and return its row. The endpoint returns filenames only."""
    r = await env.client.post(
        f"{API}/images/upload",
        params={"dataset_id": dataset_id, "subfolder": subfolder},
        files=[("files", (name, data or png_bytes(), "image/png"))],
    )
    assert r.status_code == 201, r.text
    filename = r.json()["files"][0]
    listing = (await env.client.get(f"{API}/images/", params={"dataset_id": dataset_id})).json()
    return next(i for i in listing if i["filename"] == filename)


async def wait_for_job(env: ApiEnv, job_id: str, timeout: float = 20.0) -> dict:
    """Poll a background job to a terminal state and return its row.

    Jobs are queued coroutines, so a test that returns straight after the 202 sees
    nothing; this is the request-level equivalent of awaiting the worker.

    Waits until both the row is terminal *and* `job_queue.current_job_id != job_id`
    so post-terminal settlement (`_after_terminal`: leaf tables + run/plan advance)
    has finished before the caller inspects follow-on state.

    **Always call this before a scenario that enqueued a job returns.** A job left
    in flight is stopped by `api_env`'s teardown (`job_queue.stop(grace=2.0)`),
    so the scenario's outcome goes unchecked and teardown waits out the grace.
    """
    from backend.workers.job_queue import job_queue

    deadline = asyncio.get_running_loop().time() + timeout
    delay = 0.002
    while True:
        r = await env.client.get(f"{API}/jobs/{job_id}")
        assert r.status_code == 200, r.text
        job = r.json()
        if (
            job["status"] in ("completed", "failed", "cancelled")
            and job_queue.current_job_id != job_id
        ):
            return job
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(
                f"job {job_id} still {job['status']} "
                f"(current_job_id={job_queue.current_job_id!r}) after {timeout}s"
            )
        await asyncio.sleep(delay)
        delay = min(delay * 1.5, 0.01)
