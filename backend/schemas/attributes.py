"""Pydantic schemas for first-class dataset attributes (M13 Phase 3)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from backend.schemas import UtcDatetime


class AttributeValueDef(BaseModel):
    key: str = Field(..., min_length=1, max_length=64)
    label: str = Field(default="", max_length=128)
    desc: str = Field(default="", max_length=500)


class AttributeAxisCreate(BaseModel):
    key: str = Field(..., min_length=1, max_length=64)
    display_name: str = Field(..., min_length=1, max_length=128)
    kind: Literal["single", "multi"]
    allowed_values: list[AttributeValueDef] = Field(..., min_length=1, max_length=64)
    rubric: str = Field(default="", max_length=4000)
    sort_order: int | None = None


class AttributeAxisUpdate(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=128)
    allowed_values: list[AttributeValueDef] | None = Field(default=None, min_length=1, max_length=64)
    rubric: str | None = Field(default=None, max_length=4000)
    sort_order: int | None = None
    prune_removed: bool = False


class AttributeAxisOut(BaseModel):
    id: str
    dataset_id: str
    key: str
    display_name: str
    kind: Literal["single", "multi"]
    allowed_values: list[AttributeValueDef]
    rubric: str = ""
    rubric_hash: str
    sort_order: int
    created_at: UtcDatetime
    updated_at: UtcDatetime
    value_counts: dict[str, int] = {}
    tagged_count: int = 0
    untagged_count: int = 0
    stale_count: int = 0


class AttributeAxesListOut(BaseModel):
    dataset_id: str
    total_images: int
    axes: list[AttributeAxisOut]


class AttributeAxisUpdateOut(AttributeAxisOut):
    pruned_assignments: int = 0


class AttributeCrosstabOut(BaseModel):
    axis_a: str
    axis_b: str
    row_keys: list[str]
    col_keys: list[str]
    matrix: dict[str, dict[str, int]]
    total_images: int


class AttributeSummaryOut(BaseModel):
    dataset_id: str
    total_images: int
    axes: list[AttributeAxisOut]
    crosstab: AttributeCrosstabOut | None = None


class AttributeAssignRequest(BaseModel):
    image_ids: list[str] = Field(..., min_length=1)
    axis_id: str = Field(..., min_length=1, max_length=64)
    set_values: list[str] | None = None
    add: list[str] | None = None
    remove: list[str] | None = None
    clear: bool = False


class AttributeAssignOut(BaseModel):
    updated: int
