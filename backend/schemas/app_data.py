from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints

CategoryName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


class PresetCreate(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    model: str = Field(default="", max_length=500)
    style: str = Field(default="", max_length=100)
    prompt: str = Field(default="", max_length=100_000)


class PromptGenPresetCreate(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    instructions: str = Field(default="", max_length=20000)


class CategoryCreate(BaseModel):
    name: CategoryName


class CategoryRename(BaseModel):
    """Plain strings on purpose. `Dataset.category` is neither stripped nor bounded, so a
    rename can name anything a dataset holds: it has to match the declared row exactly
    (or "foo " would rename "foo") and must not fail after the datasets have moved."""

    old_name: str
    new_name: str


class CaptioningWorkflowPut(BaseModel):
    # A dict and never None: clearing the value is DELETE, because NULL means "never saved".
    value: dict[str, Any]


BarActionId = Annotated[str, StringConstraints(min_length=1, max_length=40)]


class SelectionBarPrefs(BaseModel):
    """The gallery selection bar's choice. The ids are the frontend's: an id this
    server does not know is kept, and the client drops what it no longer offers."""

    v: Literal[1]
    order: list[BarActionId] = Field(max_length=64)
    shown: list[BarActionId] = Field(max_length=64)


class SelectionBarPut(BaseModel):
    # Never None: going back to the defaults is DELETE, because NULL means "never saved".
    value: SelectionBarPrefs


class ComfyGenSettings(BaseModel):
    """A plan's "Generate prompts" form. The bounds mirror GeneratePromptsJobRequest,
    so what is saved here is also what a run would accept."""

    instructions: str = Field(default="", max_length=20000)
    provider_id: str = Field(default="", max_length=36)
    model: str = Field(default="", max_length=500)
    batch_size: int = Field(default=5, ge=1, le=10)
    temperature: float = Field(default=0.9, ge=0.0, le=2.0)
    target_count: int = Field(default=20, ge=1, le=200)


class LegacyImportRequest(BaseModel):
    """What one browser still holds in its own storage. A section left out is not
    touched. Entries are typed `Any` on purpose: each is validated on its own, so one
    bad entry is reported rather than rejecting the whole body with a 422."""

    presets: list[Any] | None = None
    categories: list[Any] | None = None
    captioning_workflow: Any = None
    comfy_gen_settings: dict[str, Any] | None = None
