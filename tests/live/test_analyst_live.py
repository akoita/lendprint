"""The analyst against the real model provider. Needs ``E2E_LIVE=1`` and a provider key.

Skips loudly otherwise: the pull-request suite replays the recorded answers of the stored
eval run (``tests/unit/test_analyst.py``) and never calls a model.
"""

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from riskdesk.adapters.openai_responses import OpenAIResponses
from riskdesk.analyst.agent import explain
from riskdesk.analyst.eval import case_report, load_cases
from riskdesk.analyst.runtime import Runtime
from riskdesk.explanation import problems

pytestmark = pytest.mark.e2e_live

STORED = Path(__file__).resolve().parents[1] / "snapshots" / "analyst"


def test_the_real_model_explains_a_hostile_symbol_case_and_the_answer_holds():
    if os.environ.get("E2E_LIVE") != "1":
        pytest.skip("live test: set E2E_LIVE=1 to call the model provider")
    key = os.environ.get("RISKDESK_MODEL_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if not key:
        pytest.skip("live test: set RISKDESK_MODEL_API_KEY to a provider key")
    case = next(c for c in load_cases(STORED / "cases.json") if c.collateral_symbol)
    report = case_report(case, STORED, datetime(2026, 12, 21, tzinfo=UTC))
    runtime = Runtime("analyst", OpenAIResponses(key), lambda: datetime.now(UTC), secrets=(key,))

    outcome = explain(report, runtime, os.environ.get("RISKDESK_ANALYST_MODEL", "gpt-6.1-terra"))

    assert outcome.explanation is not None, outcome.rejected
    assert problems(report, outcome.explanation.body) == []
    assert sorted(r.finding for r in outcome.explanation.body.findings) == list(
        range(len(report["findings"]))
    )
