"""Versioned, portable ground truth. Never store Mongo or chunk IDs here."""
import json
from pathlib import Path
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

DEFAULT_DATASET = Path(__file__).with_name("oilon.json")

class Case(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str = Field(pattern=r"^[a-z0-9_-]{1,80}$")
    question: str = Field(min_length=1, max_length=1000)
    expected_answer: str = Field(min_length=1, max_length=4000)
    expected_document_id: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{2,100}$")
    expected_page: int | None = Field(default=None, ge=1, strict=True)
    expected_terms: list[Annotated[str, Field(min_length=1, max_length=300)]] = Field(max_length=30)
    should_abstain: bool = Field(strict=True)
    parameter: Literal["burner_power", "motor_power", "fuel", "missing"]
    reviewed: bool = Field(strict=True)
    annotation_note: str = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def validate_gold(self):
        if self.should_abstain:
            if self.expected_document_id is not None or self.expected_page is not None:
                raise ValueError("An abstention has no relevant source")
        elif not self.expected_document_id or not self.expected_terms:
            raise ValueError("Positive cases require a stable document key and expected terms")
        return self

class Dataset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(min_length=1, max_length=80)
    page_convention: Literal["physical_pdf_1_based"]
    cases: list[Case] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def unique_ids(self):
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("Duplicate evaluation IDs")
        return self

def load_dataset(path: Path = DEFAULT_DATASET) -> Dataset:
    if path.stat().st_size > 1024 * 1024:
        raise ValueError("Evaluation dataset exceeds 1 MiB")
    return Dataset.model_validate_json(path.read_text(encoding="utf-8"))

class DocumentBinding(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    filename: str = Field(min_length=1, max_length=255)
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def no_paths(self):
        if "/" in self.filename or "\\" in self.filename or self.filename in {".", ".."}:
            raise ValueError("Document binding must be a filename, not a local path")
        return self

def load_bindings(path: Path) -> dict[str, DocumentBinding]:
    if path.stat().st_size > 1024 * 1024:
        raise ValueError("Document mapping exceeds 1 MiB")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not data or len(data) > 200:
        raise ValueError("Document mapping must be a nonempty object")
    return {key: DocumentBinding.model_validate(value) for key, value in data.items()}
