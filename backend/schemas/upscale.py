from pydantic import BaseModel, Field


class UpscaleModelInfo(BaseModel):
    name: str
    path: str
    scale: int | None


class UpscaleRunRequest(BaseModel):
    dataset_id: str
    image_ids: list[str] | None = None  # None = whole dataset
    model_path: str
    replace: bool = False
    target_width: int | None = None
    target_height: int | None = None
    # Shrink the result so its short side is this, never enlarging it: the analyst's
    # upscale action sends the dataset's target resolution (ml/upscaler._shrink_to_short_side).
    target_short_side: int | None = Field(None, gt=0)
    subfolder: str | None = None
    label: str | None = None
    quality_flags: list[str] | None = None
