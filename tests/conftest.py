"""Shared test isolation: never read the developer's private candidate evidence.

Tests run with APPLYPILOT_DIR pointing at a real data directory; without this, a test's result
would depend on that directory's candidate_evidence.yaml (including its ``unconfirmed`` holds).
Tests that need evidence patch ``candidate_evidence.EVIDENCE_PATH`` themselves.
"""
import pytest

from applypilot.scoring import candidate_evidence


@pytest.fixture(autouse=True)
def _isolated_candidate_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(candidate_evidence, "EVIDENCE_PATH", tmp_path / "no_candidate_evidence.yaml")
