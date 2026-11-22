"""Provider-independent contracts for a future, unsaved job-description preview."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


MAX_IMPORT_TEXT_BYTES = 24_000
FIELD_LENGTHS = {"company_name": 150, "job_title": 200, "location": 150}


class JobDescriptionImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    # Keep the user's exact text for review; do not interpret instructions in it.
    job_description: str = Field(repr=False)

    @field_validator("job_description")
    @classmethod
    def validate_description(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Job description must contain text")
        try:
            size = len(value.encode("utf-8"))
        except UnicodeError:
            raise ValueError("Job description must be valid UTF-8") from None
        if size > MAX_IMPORT_TEXT_BYTES:
            raise ValueError("Job description is too large")
        return value


class ImportFieldSuggestion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    value: str | None = Field(repr=False)
    state: Literal["suggested", "uncertain", "missing"]

    @field_validator("value")
    @classmethod
    def normalize_value(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("Suggested value cannot be blank")
        return value

    @model_validator(mode="after")
    def validate_state(self):
        if (self.state == "missing") != (self.value is None):
            raise ValueError("Missing suggestions must have no value; other suggestions need one")
        return self


class JobDescriptionImportPreview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    company_name: ImportFieldSuggestion
    job_title: ImportFieldSuggestion
    location: ImportFieldSuggestion

    @field_validator("company_name", "job_title", "location")
    @classmethod
    def validate_application_lengths(cls, suggestion: ImportFieldSuggestion, info):
        if suggestion.value is not None and len(suggestion.value) > FIELD_LENGTHS[info.field_name]:
            raise ValueError("Suggestion exceeds the application field limit")
        return suggestion
