"""Request-level tests for app-stored prompts, categories, workflow blobs and ComfyUI settings."""
from sqlalchemy import text

from backend.routers.app_data import MAX_WORKFLOW_BYTES
from backend.tests.conftest import API, api_env, run

BASE = f"{API}/app-data"
PRESET = {"name": "p", "model": "m", "style": "s", "prompt": "text"}


async def _create_plan(env, name: str = "plan") -> str:
    ds = await env.create_dataset(f"{name}-ds")
    r = await env.client.post(f"{API}/comfy/plans", json={"dataset_id": ds["id"], "name": name, "workflow_json": {}})
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def _is_sql_null(env, table: str, column: str) -> bool:
    async with env.Session() as session:
        result = await session.execute(text(f"SELECT {column} IS NULL FROM {table}"))
        return bool(result.scalar_one())


# --- presets --------------------------------------------------------------


def test_presets_crud(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            r = await env.client.post(f"{BASE}/presets", json=PRESET)
            assert r.status_code == 200, r.text
            preset_id = r.json()["id"]

            # A preset saved before a model was chosen has none, and that must stay valid.
            r = await env.client.post(f"{BASE}/presets", json={**PRESET, "name": "no-model", "model": ""})
            assert r.status_code == 200, r.text

            names = [p["name"] for p in (await env.client.get(f"{BASE}/presets")).json()]
            assert names == ["p", "no-model"]

            assert (await env.client.delete(f"{BASE}/presets/{preset_id}")).status_code == 200
            assert (await env.client.delete(f"{BASE}/presets/{preset_id}")).status_code == 404

            r = await env.client.post(f"{BASE}/presets", json={**PRESET, "name": "   "})
            assert r.status_code == 422

    run(scenario())


def test_prompt_gen_presets_crud(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            url = f"{BASE}/prompt-gen-presets"
            r = await env.client.post(url, json={"name": "a", "instructions": "be brief"})
            assert r.status_code == 200, r.text
            preset_id = r.json()["id"]
            assert r.json()["instructions"] == "be brief"

            r = await env.client.post(url, json={"name": "b", "instructions": ""})
            assert r.status_code == 200, r.text

            names = [p["name"] for p in (await env.client.get(url)).json()]
            assert names == ["a", "b"]

            assert (await env.client.delete(f"{url}/{preset_id}")).status_code == 200
            assert (await env.client.delete(f"{url}/{preset_id}")).status_code == 404

            r = await env.client.post(url, json={"name": "   ", "instructions": "x"})
            assert r.status_code == 422
            r = await env.client.post(url, json={"name": "big", "instructions": "x" * 20001})
            assert r.status_code == 422

    run(scenario())


def test_prompt_gen_and_caption_presets_are_separate_lists(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            gen_url = f"{BASE}/prompt-gen-presets"
            r = await env.client.post(f"{BASE}/presets", json={**PRESET, "name": "cap"})
            assert r.status_code == 200, r.text
            assert (await env.client.get(gen_url)).json() == []

            r = await env.client.post(gen_url, json={"name": "gen", "instructions": "i"})
            assert r.status_code == 200, r.text
            caption_names = [p["name"] for p in (await env.client.get(f"{BASE}/presets")).json()]
            assert caption_names == ["cap"]
            assert [p["name"] for p in (await env.client.get(gen_url)).json()] == ["gen"]

    run(scenario())


# --- categories -----------------------------------------------------------


def test_categories_crud_handles_a_name_with_a_slash(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            for _ in range(2):
                r = await env.client.post(f"{BASE}/categories", json={"name": "a/b"})
                assert r.status_code == 200, r.text
            assert (await env.client.get(f"{BASE}/categories")).json() == ["a/b"]

            r = await env.client.post(f"{BASE}/categories/rename", json={"old_name": "a/b", "new_name": "c/d"})
            assert r.json() == {"renamed": True}
            assert (await env.client.get(f"{BASE}/categories")).json() == ["c/d"]

            r = await env.client.delete(f"{BASE}/categories", params={"name": "c/d"})
            assert r.json() == {"deleted": 1}
            assert (await env.client.get(f"{BASE}/categories")).json() == []

    run(scenario())


def test_renaming_an_undeclared_category_does_not_declare_it(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            r = await env.client.post(f"{BASE}/categories/rename", json={"old_name": "x", "new_name": "y"})
            assert r.json() == {"renamed": False}
            assert (await env.client.get(f"{BASE}/categories")).json() == []

    run(scenario())


def test_a_category_name_only_a_dataset_could_hold_never_fails_or_touches_another(tmp_path):
    """`Dataset.category` is neither stripped nor bounded, and by the time these routes run
    the datasets have already changed, so a 422 here would report a false failure."""
    async def scenario():
        async with api_env(tmp_path) as env:
            await env.client.post(f"{BASE}/categories", json={"name": "foo"})

            r = await env.client.delete(f"{BASE}/categories", params={"name": "foo "})
            assert r.json() == {"deleted": 0}
            r = await env.client.delete(f"{BASE}/categories", params={"name": "   "})
            assert r.status_code == 200, r.text

            r = await env.client.post(f"{BASE}/categories/rename", json={"old_name": "foo ", "new_name": "bar"})
            assert r.json() == {"renamed": False}
            assert (await env.client.get(f"{BASE}/categories")).json() == ["foo"]

            r = await env.client.post(f"{BASE}/categories/rename", json={"old_name": "foo", "new_name": "x" * 300})
            assert r.status_code == 200, r.text
            assert (await env.client.get(f"{BASE}/categories")).json() == []

    run(scenario())


def test_renaming_onto_an_existing_category_merges_them(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            await env.client.post(f"{BASE}/categories", json={"name": "x"})
            await env.client.post(f"{BASE}/categories", json={"name": "y"})
            r = await env.client.post(f"{BASE}/categories/rename", json={"old_name": "x", "new_name": "y"})
            assert r.status_code == 200, r.text
            assert (await env.client.get(f"{BASE}/categories")).json() == ["y"]

    run(scenario())


# --- captioning workflow --------------------------------------------------


def test_workflow_round_trip_and_delete_restores_sql_null(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            url = f"{BASE}/captioning-workflow"
            assert (await env.client.get(url)).json() == {"value": None}

            # With no settings row yet: DELETE must not fail, and PUT must create the row.
            assert (await env.client.delete(url)).status_code == 200
            r = await env.client.put(url, json={"value": {"customPrompt": "hello"}})
            assert r.status_code == 200, r.text
            assert (await env.client.get(url)).json() == {"value": {"customPrompt": "hello"}}

            assert (await env.client.delete(url)).status_code == 200
            assert (await env.client.get(url)).json() == {"value": None}
            # SQL NULL and not JSON `null`, or the import's "only if never saved" misfires.
            assert await _is_sql_null(env, "threshold_settings", "captioning_workflow")

    run(scenario())


def test_workflow_put_refuses_null_and_oversized_values(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            url = f"{BASE}/captioning-workflow"
            assert (await env.client.put(url, json={"value": None})).status_code == 422
            r = await env.client.put(url, json={"value": {"customPrompt": "x" * MAX_WORKFLOW_BYTES}})
            assert r.status_code == 413
            assert (await env.client.get(url)).json() == {"value": None}

    run(scenario())


def test_the_run_form_round_trips_apart_from_the_captioning_workflow(tmp_path):
    """The Runs page's remembered form (M6 §6): its own column, NULL until saved, back
    to SQL NULL on delete, and never touching the captioning workflow beside it."""
    async def scenario():
        async with api_env(tmp_path) as env:
            url = f"{BASE}/run-form"
            assert (await env.client.get(url)).json() == {"value": None}
            await env.client.put(f"{BASE}/captioning-workflow", json={"value": {"customPrompt": "keep"}})
            form = {"v": 1, "form": {"stages": ["generate"]}, "byDataset": {"d1": {"planId": "p", "subfolder": "s"}}}
            r = await env.client.put(url, json={"value": form})
            assert r.status_code == 200, r.text
            assert (await env.client.get(url)).json() == {"value": form}
            assert (await env.client.put(url, json={"value": {"x": "y" * MAX_WORKFLOW_BYTES}})).status_code == 413
            assert (await env.client.delete(url)).status_code == 200
            assert (await env.client.get(url)).json() == {"value": None}
            assert await _is_sql_null(env, "threshold_settings", "run_form")
            r = await env.client.get(f"{BASE}/captioning-workflow")
            assert r.json() == {"value": {"customPrompt": "keep"}}

    run(scenario())


def test_the_selection_bar_round_trips_and_refuses_a_bad_shape(tmp_path):
    """The gallery selection bar's choice (review pass ruling 6): NULL until saved, a
    typed body, unknown ids kept for the client to drop, back to SQL NULL on delete, and
    the run form beside it untouched."""
    async def scenario():
        async with api_env(tmp_path) as env:
            url = f"{BASE}/selection-bar"
            assert (await env.client.get(url)).json() == {"value": None}
            # With no settings row yet: DELETE must not fail, and PUT must create the row.
            assert (await env.client.delete(url)).status_code == 200
            await env.client.put(f"{BASE}/run-form", json={"value": {"keep": True}})

            choice = {"v": 1, "order": ["compare", "caption", "gone-action"], "shown": ["compare"]}
            r = await env.client.put(url, json={"value": choice})
            assert r.status_code == 200, r.text
            assert (await env.client.get(url)).json() == {"value": choice}

            for bad in (
                None,
                {"v": 2, "order": [], "shown": []},
                {"v": 1, "order": ["x" * 41], "shown": []},
                {"v": 1, "order": ["a"] * 65, "shown": []},
                {"v": 1, "order": [""], "shown": []},
                {"v": 1, "order": []},
            ):
                assert (await env.client.put(url, json={"value": bad})).status_code == 422, bad
            assert (await env.client.get(url)).json() == {"value": choice}

            assert (await env.client.delete(url)).status_code == 200
            assert (await env.client.get(url)).json() == {"value": None}
            assert await _is_sql_null(env, "threshold_settings", "selection_bar")
            assert (await env.client.get(f"{BASE}/run-form")).json() == {"value": {"keep": True}}

    run(scenario())


def test_workflow_save_leaves_thresholds_alone(tmp_path):
    """The workflow lives on the singleton settings row, so writing it first must seed
    that row with the real defaults rather than leaving other settings blank."""
    async def scenario():
        async with api_env(tmp_path) as env:
            await env.client.put(f"{BASE}/captioning-workflow", json={"value": {"a": 1}})
            r = await env.client.get(f"{API}/settings/thresholds")
            assert r.status_code == 200, r.text
            assert r.json()["blur_threshold"] == 100.0

            r = await env.client.patch(f"{API}/settings/thresholds", json={"blur_threshold": 50.0})
            assert r.status_code == 200, r.text
            assert (await env.client.get(f"{BASE}/captioning-workflow")).json() == {"value": {"a": 1}}

    run(scenario())


def test_ollama_max_concurrent_default_round_trip_and_bounds(tmp_path):
    """The app-wide Ollama requests-in-flight setting (M10 T2): default 1, 1 to 16."""
    async def scenario():
        async with api_env(tmp_path) as env:
            r = await env.client.get(f"{API}/settings/thresholds")
            assert r.status_code == 200, r.text
            assert r.json()["ollama_max_concurrent"] == 1

            for bad in (0, 17):
                r = await env.client.patch(f"{API}/settings/thresholds", json={"ollama_max_concurrent": bad})
                assert r.status_code == 422, f"{bad}: {r.text}"

            r = await env.client.patch(f"{API}/settings/thresholds", json={"ollama_max_concurrent": 3})
            assert r.status_code == 200 and r.json()["ollama_max_concurrent"] == 3, r.text
            assert (await env.client.get(f"{API}/settings/thresholds")).json()["ollama_max_concurrent"] == 3
            # Another setting's PATCH leaves it alone.
            await env.client.patch(f"{API}/settings/thresholds", json={"blur_threshold": 50.0})
            assert (await env.client.get(f"{API}/settings/thresholds")).json()["ollama_max_concurrent"] == 3

    run(scenario())


# --- comfy gen settings ---------------------------------------------------


def test_gen_settings_stay_null_until_saved_and_do_not_bump_updated_at(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            plan_id = await _create_plan(env)
            url = f"{API}/comfy/plans/{plan_id}/gen-settings"
            assert (await env.client.get(url)).json() == {"value": None}

            before = (await env.client.get(f"{API}/comfy/plans/{plan_id}")).json()["updated_at"]
            r = await env.client.put(url, json={"instructions": "be brief", "batch_size": 3})
            assert r.status_code == 200, r.text
            value = (await env.client.get(url)).json()["value"]
            assert value["instructions"] == "be brief"
            assert value["batch_size"] == 3
            assert value["target_count"] == 20

            # ComfyPage keys the workflow editor on updated_at.
            after = (await env.client.get(f"{API}/comfy/plans/{plan_id}")).json()["updated_at"]
            assert after == before

    run(scenario())


def test_gen_settings_bounds_and_missing_plan(tmp_path):
    async def scenario():
        async with api_env(tmp_path) as env:
            plan_id = await _create_plan(env)
            url = f"{API}/comfy/plans/{plan_id}/gen-settings"
            assert (await env.client.put(url, json={"instructions": "x" * 20001})).status_code == 422
            assert (await env.client.put(url, json={"batch_size": 11})).status_code == 422
            assert (await env.client.get(f"{API}/comfy/plans/nope/gen-settings")).status_code == 404
            assert (await env.client.put(f"{API}/comfy/plans/nope/gen-settings", json={})).status_code == 404

    run(scenario())
