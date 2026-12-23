"""Check the structured review without calling the gateway."""

import pytest
from platform_agent.reviewer import Review
from pydantic import ValidationError

PROBLEM = {"file": "README.md", "reason": "The required setup step is missing."}


@pytest.mark.parametrize(("approved", "problems"), [(True, []), (False, [PROBLEM])])
def test_accepts_a_consistent_review(approved, problems):
    result = {"approved": approved, "problems": problems}
    assert Review.model_validate(result).model_dump() == result


@pytest.mark.parametrize(("approved", "problems"), [(True, [PROBLEM]), (False, [])])
def test_rejects_an_inconsistent_review(approved, problems):
    with pytest.raises(ValidationError, match="an approved review must have no problems"):
        Review.model_validate({"approved": approved, "problems": problems})


@pytest.mark.parametrize("problem", [{"file": "README.md"}, {"reason": "The setup step is missing."}])
def test_requires_a_file_and_reason_for_each_problem(problem):
    with pytest.raises(ValidationError, match="Field required"):
        Review.model_validate({"approved": False, "problems": [problem]})
