from typing import Literal

from pydantic import BaseModel


class CaptionUpdate(BaseModel):
    caption_text: str
    caption_style: str = ""


class FindReplaceRequest(BaseModel):
    find: str
    replace: str
    use_regex: bool = False
    image_ids: list[str] | None = None


class BulkEditRequest(BaseModel):
    operation: Literal["prepend", "append", "remove", "find_replace", "clear"]
    text: str = ""  # unused by "clear"
    replacement: str = ""
    use_regex: bool = False
    # Literal whole words, case-sensitive, for `remove` and `find_replace`; ignored with
    # `use_regex` (decision 21's batch E amendment, ruling 3).
    whole_word: bool = False
    image_ids: list[str] | None = None
    quality_flags: list[str] | None = None
    subfolder: str | None = None


class BulkEditResponse(BaseModel):
    affected: int
    skipped: int


class TagStatItem(BaseModel):
    tag: str
    count: int


class CaptionOut(BaseModel):
    image_id: str
    caption_text: str
    caption_style: str
    captioned_by: str
