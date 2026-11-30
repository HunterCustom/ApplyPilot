"""Optional, locally stored evidence for job-fit scoring.

Evidence is separate from the submitted resume. Only user-reviewed facts should
be included; professional work and personal projects must remain distinguishable.
"""
from pathlib import Path

import yaml

from applypilot.config import APP_DIR

EVIDENCE_PATH = APP_DIR / "candidate_evidence.yaml"
CATEGORIES = ("professional_experience", "certifications", "training", "personal_projects")
MAX_ITEMS_PER_CATEGORY = 40
MAX_ITEM_CHARS = 450
MAX_EVIDENCE_CHARS = 10000


def load_candidate_evidence(path=None):
    """Load optional evidence YAML. No file means resume-only scoring."""
    path = Path(path) if path is not None else EVIDENCE_PATH
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a YAML mapping")
    if data.get("enabled") is not True:
        return {}
    validated = {}
    for category in CATEGORIES:
        items = data.get(category, [])
        if not isinstance(items, list):
            raise ValueError(f"{category} must be a list")
        if len(items) > MAX_ITEMS_PER_CATEGORY:
            raise ValueError(f"{category} exceeds {MAX_ITEMS_PER_CATEGORY} entries")
        clean = []
        for item in items:
            if not isinstance(item, str) or not item.strip():
                raise ValueError(f"{category} entries must be nonempty strings")
            if len(item) > MAX_ITEM_CHARS:
                raise ValueError(f"{category} entry exceeds {MAX_ITEM_CHARS} characters")
            clean.append(item.strip())
        validated[category] = clean
    return validated


class EvidenceHold(RuntimeError):
    """Candidate facts await confirmation; no application document may be generated."""


def pending_confirmations(path=None) -> list[str]:
    """Facts the candidate has not yet confirmed (``unconfirmed:`` list in the evidence file).

    While any are listed, resume/cover generation and readiness refuse: a document could
    otherwise state an unconfirmed fact (e.g. a current-employment claim). A malformed file is
    itself a hold (fail closed). No file means no holds."""
    path = Path(path) if path is not None else EVIDENCE_PATH
    if not path.exists():
        return []
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        return [f"{path.name} is unreadable: {exc.__class__.__name__}"]
    if not isinstance(data, dict):
        return [f"{path.name} must contain a YAML mapping"]
    items = data.get("unconfirmed") or []
    if not isinstance(items, list):
        return [f"{path.name}: 'unconfirmed' must be a list"]
    return [str(i).strip() for i in items if str(i).strip()]


def require_no_pending_confirmations(path=None) -> None:
    holds = pending_confirmations(path)
    if holds:
        raise EvidenceHold("candidate evidence awaiting confirmation (edit 'unconfirmed:' in "
                           "candidate_evidence.yaml once resolved): " + "; ".join(holds))


def format_candidate_evidence(evidence):
    """Return a bounded, clearly labelled candidate-evidence section."""
    if not evidence:
        return ""
    headings = {
        "professional_experience": "USER-VERIFIED PROFESSIONAL EXPERIENCE",
        "certifications": "USER-VERIFIED CERTIFICATIONS",
        "training": ("USER-VERIFIED MANUFACTURER TRAINING RECORDS (background only: not certifications; "
                     "never list these courses individually or with their own years)"),
        "personal_projects": "USER-VERIFIED PERSONAL PROJECTS (NOT EMPLOYMENT)",
    }
    parts = []
    for category in CATEGORIES:
        if evidence.get(category):
            lines = "\n".join(f"- {entry}" for entry in evidence[category])
            parts.append(f"{headings[category]}:\n{lines}")
    result = "\n\n".join(parts)
    if len(result) > MAX_EVIDENCE_CHARS:
        raise ValueError("Candidate evidence exceeds maximum prompt length")
    return result
