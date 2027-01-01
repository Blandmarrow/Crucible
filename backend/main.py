import asyncio
import os
import signal
import threading
import time
import warnings
import logging
from contextlib import asynccontextmanager
from pathlib import Path

# Disable TorchDynamo so torch.compile is never attempted during inference
# (single-image inference gains nothing from it anyway). torch ships no triton on
# Windows, so compile would fail there outright; SAM3 users install triton-windows
# separately, which makes triton importable but is not a reason to enable compile.
os.environ.setdefault("TORCHDYNAMO_DISABLE", "1")
# HuggingFace symlink warning: expected on Windows without Developer Mode — cache still works fine
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

# torchao: no Triton on Windows — expected, no runtime effect
warnings.filterwarnings("ignore", message=".*Detected no triton.*")
# sam3 imports the deprecated timm.models.layers path; third-party, nothing to fix here.
# NOTE: sam3's other import-time warning ("CUDA is not available ... Disabling
# autocast") is deliberately NOT filtered - it is the clearest signal that the venv
# has a CPU-only torch, which is otherwise only visible as unexplained slowness.
warnings.filterwarnings(
    "ignore", category=FutureWarning, message=".*timm.models.layers is deprecated.*"
)
# pydantic: HuggingFace internals use Field(repr=, frozen=) in a way Pydantic v2 flags; no runtime effect
try:
    from pydantic.warnings import UnsupportedFieldAttributeWarning
    warnings.filterwarnings("ignore", category=UnsupportedFieldAttributeWarning)
except ImportError:
    pass
# torch.distributed: Windows doesn't support process stream redirects; logged via logging not warnings
logging.getLogger("torch.distributed.elastic.multiprocessing.redirects").setLevel(logging.ERROR)

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.config import settings
from backend.database import init_db
from backend.ml.model_manager import ModelInUseError
from backend.request_guard import RequestGuardMiddleware
from backend.utils import FileInUseError
from backend.version import __version__

# Project the .env/OS-env HF_TOKEN into the process environment, where the ten HuggingFace-hub
# loaders — none of which pass token= — will find it. Stays here, between the config and router
# imports, so it applies in contexts that never run the lifespan (notably conftest.api_env).
# row=None means "DB not consulted"; the lifespan re-runs this against the DB below.
from backend.services.secrets_service import sync_env

sync_env(None)
from backend.services import dictionary_service
from backend.routers import analyst_plans, app_data, attributes, booru, captions, captioning, chats, comfy, content_groups, datasets, detection, dictionary, docs, export, filesystem, health, images, inpaint, jobs, labels, look_for, lut, models, note_attachments, notes, providers, quality, run_recipes, runs, settings as settings_router, system, tag_consolidation, training, upscaling, versioning, videos
from backend.workers.job_queue import job_queue, mark_interrupted_jobs, sweep_old_jobs


_background_tasks: set[asyncio.Task] = set()
_startup_warnings: list[dict[str, str]] = []


@asynccontextmanager
async def lifespan(app: FastAPI):
    _startup_warnings.clear()
    settings.ensure_dirs()
    await init_db()
    # Before anything reads a stored path: settle the root's on-disk case, then
    # rebase paths if the install/datasets folder was moved, before the orphan
    # sweep and queue run.
    await _settle_root_spelling()
    await _relocate_datasets_root()
    await _seed_secret_env()
    await mark_interrupted_jobs()
    # Right after: a run the shutdown left `running` is set `paused`, its child
    # having just been failed above, for an explicit resume
    # (docs/dev/comfyui/automation.md).
    await _reconcile_interrupted_runs()
    await _reconcile_interrupted_tag_runs()
    await _reconcile_interrupted_visual_audits()
    await _reconcile_interrupted_plans()
    # An analyst reply the last process was streaming left a `partial` row.
    await _sweep_interrupted_chats()
    await _sweep_old_jobs()
    await _sweep_orphan_dataset_folders()
    # A dictionary install the last process did not finish left a .part or .tmp
    # behind; neither is ever trusted, so they just go (docs/dev/captioning/dictionary.md).
    dictionary_service.sweep_leftovers()
    await job_queue.start()
    # Integrity check + rotating backup, ComfyUI metadata sweep, and Strata VRAM reset:
    # I/O or local-server probes that nothing requested by the user needs to block startup on.
    # Fire and forget, after the app is already serving. Strong references keep tasks from
    # being garbage-collected mid-run (asyncio only holds a weak one).
    for coro in (
        _startup_db_maintenance(),
        _startup_comfy_metadata_sweep(),
        _reset_strata_vram_on_startup(),
    ):
        task = asyncio.create_task(coro)
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)
    yield
    # Replies still streaming end as `error: interrupted`, with their usage recorded.
    await _stop_chats()
    await dictionary_service.shutdown()
    await job_queue.stop()
    await _reset_strata_vram_on_shutdown()


async def _settle_root_spelling() -> None:
    """Give the datasets root one spelling, rows included. Never fatal to startup.

    A failure keeps the typed spelling and leaves the rows as they are; the file
    browser's case-tolerant matches still cope (PM-034).
    """
    from backend.database import AsyncSessionLocal
    from backend.services.root_spelling import settle_root_spelling

    try:
        async with AsyncSessionLocal() as session:
            await settle_root_spelling(session)
    except Exception:
        logging.getLogger(__name__).exception("Datasets-root spelling repair failed")


async def _relocate_datasets_root() -> None:
    """Rebase stored dataset paths if the install or datasets folder was moved.
    Never fatal to startup; strict safety checks decline any mismatch so the
    orphan sweep's refusals still fire (services/root_relocation.py)."""
    from backend.database import AsyncSessionLocal
    from backend.services.root_relocation import relocate_datasets_root

    try:
        async with AsyncSessionLocal() as session:
            await relocate_datasets_root(session, warnings_out=_startup_warnings)
    except Exception:
        logging.getLogger(__name__).exception("Datasets-root relocation failed")


async def _seed_secret_env() -> None:
    """Re-project HF_TOKEN from the DB, so a token saved in Settings survives a restart.

    Must run after init_db() — the DB has to exist to be read — and is awaited rather than
    fired-and-forgotten, since a model load must not race it. One indexed single-row read.
    Never fatal: a failure here leaves the .env value that import time already projected.
    """
    from backend.database import AsyncSessionLocal
    from backend.services.secrets_service import sync_env_from_db

    try:
        async with AsyncSessionLocal() as session:
            await sync_env_from_db(session)
    except Exception:
        logging.getLogger(__name__).exception("Secret environment seeding failed")


async def _startup_db_maintenance() -> None:
    """Back up the database off the startup path. Never fatal to the app."""
    from backend.services.db_maintenance import run_startup_maintenance_sync

    try:
        await asyncio.get_running_loop().run_in_executor(None, run_startup_maintenance_sync)
    except Exception:
        logging.getLogger(__name__).exception("Startup database maintenance failed")
    finally:
        _background_tasks.discard(asyncio.current_task())


async def _startup_comfy_metadata_sweep() -> None:
    """Re-read ComfyUI metadata an older parser stored. Fire and forget, never fatal."""
    from backend.services.generation_metadata_sweep import reparse_stale_comfy_metadata

    try:
        await reparse_stale_comfy_metadata()
    except Exception:
        logging.getLogger(__name__).exception("ComfyUI metadata sweep failed")
    finally:
        _background_tasks.discard(asyncio.current_task())


async def _reconcile_interrupted_runs() -> None:
    """Pause every automated run a shutdown cut off. Never fatal to startup."""
    from backend.services.run_service import reconcile_interrupted_runs

    try:
        await reconcile_interrupted_runs()
    except Exception:
        logging.getLogger(__name__).exception("Run reconciliation failed")


async def _reconcile_interrupted_tag_runs() -> None:
    """Pause any attribute tag run a shutdown left `running` or `calibrating`. Never fatal to startup."""
    from backend.database import AsyncSessionLocal
    from backend.services.attribute_tagger import reconcile_interrupted_tag_runs

    try:
        async with AsyncSessionLocal() as session:
            await reconcile_interrupted_tag_runs(session)
    except Exception:
        logging.getLogger(__name__).exception("Attribute tag run reconciliation failed")


async def _reconcile_interrupted_visual_audits() -> None:
    """Pause any visual audit run a shutdown left `running`. Never fatal to startup."""
    from backend.database import AsyncSessionLocal
    from backend.services.visual_audit_service import reconcile_interrupted_visual_audits

    try:
        async with AsyncSessionLocal() as session:
            await reconcile_interrupted_visual_audits(session)
    except Exception:
        logging.getLogger(__name__).exception("Visual audit run reconciliation failed")


async def _reconcile_interrupted_plans() -> None:
    """Pause any analyst plan a shutdown left `running` or `waking`. Never fatal to startup."""
    from backend.database import AsyncSessionLocal
    from backend.services.analyst_plan_service import reconcile_interrupted_plans

    try:
        async with AsyncSessionLocal() as session:
            await reconcile_interrupted_plans(session)
    except Exception:
        logging.getLogger(__name__).exception("Analyst plan reconciliation failed")


async def _sweep_interrupted_chats() -> None:
    """Turn analyst replies a crash left `partial` into `error: interrupted`, and actions
    it left `running` into `failed`. Never fatal to startup (services/chat_runner/persistence.py,
    services/analyst_actions/jobs.py)."""
    from backend.services import analyst_actions, chat_runner

    try:
        n = await chat_runner.mark_interrupted()
        if n:
            logging.getLogger(__name__).info("Marked %d interrupted analyst replies", n)
    except Exception:
        logging.getLogger(__name__).exception("Analyst chat sweep failed")
    try:
        n = await analyst_actions.mark_interrupted()
        if n:
            logging.getLogger(__name__).info("Marked %d interrupted analyst actions", n)
    except Exception:
        logging.getLogger(__name__).exception("Analyst action sweep failed")


async def _stop_chats() -> None:
    """Stop the analyst replies still streaming at shutdown. Never fatal."""
    from backend.services import chat_runner

    try:
        await chat_runner.stop_all()
    except Exception:
        logging.getLogger(__name__).exception("Stopping analyst replies failed")


async def _reset_strata_vram_on_startup() -> None:
    """Reset any stranded Strata VRAM reserve left by an earlier crash. Never fatal."""
    from backend.services import llm_server

    try:
        await llm_server.on_startup()
    except Exception:
        logging.getLogger(__name__).exception("Startup Strata VRAM reset failed")


async def _reset_strata_vram_on_shutdown() -> None:
    """Restore Strata's startup VRAM reserve on graceful shutdown. Never fatal."""
    from backend.services import llm_server

    try:
        await llm_server.on_shutdown()
    except Exception:
        logging.getLogger(__name__).exception("Shutdown Strata VRAM reset failed")


async def _sweep_old_jobs() -> None:
    """Apply the background_jobs retention policy. Never fatal to startup."""
    try:
        await sweep_old_jobs()
    except Exception:
        logging.getLogger(__name__).exception("Job retention sweep failed")


async def _sweep_orphan_dataset_folders() -> None:
    """Reconcile data/datasets/ against the DB at startup, moving folders with no row
    into `.orphaned/` (and removing only empty ones)."""
    from backend.database import AsyncSessionLocal
    from backend.services.dataset_service import sweep_orphan_dataset_folders

    try:
        async with AsyncSessionLocal() as session:
            await sweep_orphan_dataset_folders(session)
    except Exception:
        logging.getLogger(__name__).exception("Orphan dataset-folder sweep failed")


app = FastAPI(
    title="Crucible",
    version=__version__,
    lifespan=lifespan,
)

# The only middleware, and the first thing every request meets — the API, the SSE
# streams and the SPA catch-all alike (GPT-007; see backend/request_guard.py). There is
# deliberately no CORSMiddleware: every page is served from the origin it calls (the
# Vite dev proxy forwards the browser's own Host), so no cross-origin reader is
# legitimate, and allowing `http://localhost:5173` let any other dev server on that
# port read every response.
app.add_middleware(RequestGuardMiddleware)


@app.exception_handler(FileInUseError)
async def file_in_use_handler(request: Request, exc: FileInUseError):
    """A file the app could not delete or rename because something holds it open.

    App-level rather than per-route so every site that adopts
    `utils.unlink_retrying`/`rename_retrying` inherits the translation — the
    `filesystem.py` routes have the same exposure and are not converted yet.
    409 (not 500): the request was well-formed and retrying later can work.
    """
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(ModelInUseError)
async def model_in_use_handler(request: Request, exc: ModelInUseError):
    """An unload refused because a running job holds a lease on the model.

    App-level for the same reason as `FileInUseError`: `model_manager.unload` is
    reachable from several routes, and each one should answer 409 (retry when the
    job finishes) rather than 500 — or, before leases, break the job (GPT-032).
    """
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(RequestValidationError)
async def validation_handler(request: Request, exc: RequestValidationError):
    """422 without the rejected value echoed back.

    FastAPI's default handler returns each error entry verbatim, and pydantic puts the
    input it refused in `input` — so `PATCH /settings/secrets` with an over-long
    `hf_token`, or `POST /providers` with a bad `api_key`, answered with the submitted
    secret in the response body. Dropping `input` (and `ctx`, which carries the same
    value for some error types) is what makes "the plaintext appears in no response" a
    property of the app rather than of the happy path.

    App-level rather than per-route, on the same reasoning as the `FileInUseError`
    handler above: a secret can reach a validation error through any endpoint that grows
    one, and a per-route defence is a rule every future route has to remember.

    Nothing is lost. `msg` already restates what `ctx` holds — pydantic renders a
    `value_error` as `"Value error, <the ValueError's text>"` and a constraint failure as
    `"String should have at most 500 characters"` — and `loc` still names the field, which
    is all `frontend/src/utils/apiError.ts` reads. `jsonable_encoder` matches FastAPI's
    own default: `loc` arrives as a tuple, and a couple of entries are hand-built outside
    pydantic.

    Scope: rejected *values* only. A secret reaching a 500 traceback or a log line is a
    different exposure and this handler does not touch it.
    """
    detail = [
        {k: v for k, v in e.items() if k not in ("input", "ctx")}
        for e in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(detail)})


PREFIX = "/api/v1"
app.include_router(datasets.router, prefix=PREFIX)
app.include_router(images.router, prefix=PREFIX)
app.include_router(videos.router, prefix=PREFIX)
app.include_router(captions.router, prefix=PREFIX)
app.include_router(captioning.router, prefix=PREFIX)
app.include_router(quality.router, prefix=PREFIX)
app.include_router(models.router, prefix=PREFIX)
app.include_router(booru.router, prefix=PREFIX)
app.include_router(dictionary.router, prefix=PREFIX)
app.include_router(export.router, prefix=PREFIX)
app.include_router(export.dataset_exports_router, prefix=PREFIX)
app.include_router(jobs.router, prefix=PREFIX)
app.include_router(system.router, prefix=PREFIX)
app.include_router(filesystem.router, prefix=PREFIX)
app.include_router(detection.router, prefix=PREFIX)
app.include_router(upscaling.router, prefix=PREFIX)
app.include_router(lut.router, prefix=PREFIX)
app.include_router(inpaint.router, prefix=PREFIX)
app.include_router(settings_router.router, prefix=PREFIX)
app.include_router(providers.router, prefix=PREFIX)
app.include_router(labels.router, prefix=PREFIX)
app.include_router(versioning.router, prefix=PREFIX)
app.include_router(tag_consolidation.router, prefix=PREFIX)
app.include_router(comfy.router, prefix=PREFIX)
app.include_router(runs.router, prefix=PREFIX)
app.include_router(run_recipes.router, prefix=PREFIX)
app.include_router(app_data.router, prefix=PREFIX)
app.include_router(health.router, prefix=PREFIX)
app.include_router(notes.router, prefix=PREFIX)
app.include_router(note_attachments.router, prefix=PREFIX)
app.include_router(chats.router, prefix=PREFIX)
app.include_router(look_for.router, prefix=PREFIX)
app.include_router(content_groups.router, prefix=PREFIX)
app.include_router(attributes.router, prefix=PREFIX)
app.include_router(analyst_plans.router, prefix=PREFIX)
app.include_router(training.router, prefix=PREFIX)
app.include_router(docs.router, prefix=PREFIX)

_RESTART_SENTINEL = Path(__file__).parent.parent / ".restart"
_SHUTDOWN_SENTINEL = Path(__file__).parent.parent / ".shutdown"
_START_TIME = time.time()


# `manage.* dev` sets CRUCIBLE_DEV_RELOAD=1 because it runs uvicorn with --reload. There
# `os.getpid()` is the reloader's *worker*: killing it leaves the reloader parent alive and
# idle, so the manage script's restart loop never sees uvicorn end (docs/dev/http-edge.md).
_DEV_RELOAD_TRIGGER = Path(__file__).parent / "_dev_reload_trigger.py"


def _dev_reload() -> bool:
    return os.environ.get("CRUCIBLE_DEV_RELOAD") == "1"


def _dev_reload_restart() -> None:
    """Ask uvicorn's own reloader to respawn the worker, by changing a watched file.

    Non-hidden `*.py` under `backend/`: --reload ignores dotfiles by default. The file is
    gitignored and never imported; only its mtime and content matter to the reloader.
    """
    _DEV_RELOAD_TRIGGER.write_text(f"# touched by POST /restart at {time.time()!r}\n", encoding="utf-8")


def _dev_reload_shutdown() -> None:
    """End the whole dev backend: the reloader parent first, then this worker.

    Signalling the parent alone would orphan the worker on Windows (os.kill there is
    TerminateProcess, which does not reach children), so the worker also ends itself.
    """
    time.sleep(0.5)  # let the 204 reach the client first; Windows kills are not graceful
    os.kill(os.getppid(), signal.SIGTERM)
    os.kill(os.getpid(), signal.SIGTERM)


@app.post("/api/v1/shutdown", status_code=204)
async def shutdown():
    _SHUTDOWN_SENTINEL.touch()
    target = _dev_reload_shutdown if _dev_reload() else (lambda: os.kill(os.getpid(), signal.SIGTERM))
    threading.Thread(target=target, daemon=True).start()


@app.get("/api/v1/health", status_code=200)
async def health():
    return {
        "status": "ok",
        "start_time": _START_TIME,
        "version": __version__,
        "startup_warnings": list(_startup_warnings),
    }


@app.post("/api/v1/restart", status_code=204)
async def restart():
    def _do_restart():
        _SHUTDOWN_SENTINEL.unlink(missing_ok=True)
        if _dev_reload():
            _dev_reload_restart()
            return
        _RESTART_SENTINEL.touch()
        os.kill(os.getpid(), signal.SIGTERM)
    threading.Thread(target=_do_restart, daemon=True).start()


# The built SPA has exactly one class of cacheable file: the content-hashed
# /assets/* bundles (served by the StaticFiles mount below), whose filenames
# change whenever their contents do. Everything served by literal path keeps a
# *stable* URL across rebuilds — index.html plus the unhashed root files it
# references (favicon.svg, favicon-32.png, apple-touch-icon.png, …). Those must
# be revalidated, or a logo/markup change only appears after a manual browser
# cache clear. no-cache makes the browser revalidate (a cheap 304 when
# unchanged); it does not disable caching.
_NO_CACHE = {"Cache-Control": "no-cache"}


def mount_spa(target: FastAPI, dist: Path) -> None:
    """Serve the built React frontend in `dist` from `target`.

    A function rather than inline module code so the containment guard can be
    tested against a throwaway `dist` (`test_spa_fallback_containment.py`): the
    real `frontend/dist` exists only after `npm run build`, which no job that runs
    pytest does, so a test against the real one was skipped in every CI run
    (GPT-003). Call it last, so API routes take priority over the catch-all.
    """
    # Mount static assets (JS/CSS/images) at their exact paths
    target.mount("/assets", StaticFiles(directory=str(dist / "assets")), name="assets")

    index_html = dist / "index.html"
    dist_root = dist.resolve()

    # Catch-all: serve index.html for any unmatched path so React Router handles
    # client-side navigation on hard refresh / direct URL access.
    @target.get("/{full_path:path}", include_in_schema=False)
    async def spa_fallback(full_path: str):
        # Containment first, then is_file() — the same order every router uses, and
        # for the same reason: `full_path` is raw client input and this is a
        # FileResponse. Starlette percent-decodes the path parameter, so `%2e%2e`
        # arrives as `..` having survived the normalization every well-behaved
        # client does on literal `../`; and `Path.__truediv__` *discards* the left
        # side when the right is absolute, so a leading `/` (sent as `//etc/passwd`)
        # escapes without needing dots at all. Anything not inside dist falls
        # through to the SPA, which is what an unknown route should do regardless.
        candidate = dist / full_path
        try:
            resolved = candidate.resolve()
        except OSError:
            resolved = None
        if resolved is not None and resolved.is_relative_to(dist_root) and resolved.is_file():
            return FileResponse(str(resolved), headers=_NO_CACHE)
        # Otherwise hand off to the SPA so React Router owns the route.
        return FileResponse(str(index_html), headers=_NO_CACHE)


# Serve built React frontend — must come last so API routes take priority
frontend_dist = Path(__file__).parent.parent / "frontend" / "dist"
if frontend_dist.exists():
    mount_spa(app, frontend_dist)
