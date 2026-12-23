"""The structured answer from the reviewer agent."""

from pydantic import Field, model_validator

from .runtime import Answer


class Problem(Answer):
    file: str = Field(
        description="Repository-relative path, or 'the whole pull request' if not file-specific"
    )
    reason: str = Field(description="What is wrong or missing and why it matters")


class Review(Answer):
    approved: bool
    problems: list[Problem]

    @model_validator(mode="after")
    def check_verdict(self) -> "Review":
        if self.approved == bool(self.problems):
            raise ValueError("an approved review must have no problems, and a rejected review must list them")
        return self
