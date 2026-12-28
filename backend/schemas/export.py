"""Pydantic schemas for dataset export provenance records (M13 UI Placement Pass A)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from backend.schemas import UtcDatetime

SidecarStatus = Literal["ok", "stale", "missing"]


class DatasetExportOut(BaseModel):
    """Summary of one durable `DatasetExport` row for `GET /api/v1/datasets/{id}/exports`.

    Deliberately omits the potentially large `image_ids` list so listing recent exports
    stays lightweight.
    """

    id: str
    dataset_id: str
    version_id: str | None = None
    version_name: str | None = None
    version_dirty: bool | None = None
    image_set_id: str | None = None
    image_set_label: str | None = None
    image_set_part: str | None = None
    job_id: str | None = None
    export_kind: str
    output_dir: str
    image_count: int
    created_at: UtcDatetime
    sidecar_status: SidecarStatus = "missing"
    provenance_warning: str | None = None

    model_config = {"from_attributes": True}
