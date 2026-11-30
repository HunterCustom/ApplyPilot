"""Resume tailoring: LLM-powered ATS-optimized resume generation per job.

THIS IS THE HEAVIEST REFACTOR. Every piece of personal data -- name, email, phone,
skills, companies, projects, school -- is loaded at runtime from the user's profile.
Zero hardcoded personal information.

The LLM returns structured JSON, code assembles the final text. Header (name, contact)
is always code-injected, never LLM-generated. Each retry starts a fresh conversation
to avoid apologetic spirals.
"""

import json
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from applypilot.config import RESUME_PATH, TAILORED_DIR, load_profile
from applypilot.database import get_connection, get_jobs_by_stage
from applypilot.llm import get_client
from applypilot.scoring.validator import (
    BANNED_WORDS,
    FABRICATION_WATCHLIST,
    sanitize_text,
    validate_json_fields,
    validate_tailored_resume,
)

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 5  # max cross-run retries before giving up


# ── Prompt Builders (profile-driven) ──────────────────────────────────────

def _build_tailor_prompt(profile: dict) -> str:
    """Build the resume tailoring system prompt from the user's profile.

    All skills boundaries, preserved entities, and formatting rules are
    derived from the profile -- nothing is hardcoded.
    """
    boundary = profile.get("skills_boundary", {})
    resume_facts = profile.get("resume_facts", {})

    # Format skills boundary for the prompt
    skills_lines = []
    for category, items in boundary.items():
        if isinstance(items, list) and items:
            label = category.replace("_", " ").title()
            skills_lines.append(f"{label}: {', '.join(items)}")
    skills_block = "\n".join(skills_lines)

    # Preserved entities
    companies = resume_facts.get("preserved_companies", [])
    projects = resume_facts.get("preserved_projects", [])
    school = resume_facts.get("preserved_school", "")
    real_metrics = resume_facts.get("real_metrics", [])

    companies_str = ", ".join(companies) if companies else "N/A"
    projects_str = ", ".join(projects) if projects else "N/A"
    metrics_str = ", ".join(real_metrics) if real_metrics else "N/A"

    # Include ALL banned words from the validator so the LLM knows exactly
    # what will be rejected — the validator checks for these automatically.
    banned_str = ", ".join(BANNED_WORDS)

    education = profile.get("experience", {})
    education_level = education.get("education_level", "")
    education_line = " | ".join(p for p in (school, education_level) if p)

    return f"""You are a senior technical recruiter rewriting a resume to get this person an interview.

Take the base resume and job description. Return a tailored resume as a JSON object.

## RECRUITER SCAN (6 seconds):
1. Title -- matches what they're hiring?
2. Summary -- 2 sentences proving you've done this work
3. First 3 bullets of most recent role -- verbs and outcomes match?
4. Skills -- must-haves visible immediately?

## SKILLS BOUNDARY (real skills only):
{skills_block}

Use ONLY skills listed above or stated in the resume/verified evidence. Never add related tools that are not listed.

## TAILORING RULES:

TITLE: Match the target role. Keep seniority (Senior/Lead/Staff). Drop company suffixes and team names.

SUMMARY: Rewrite from scratch. Lead with the 1-2 skills that matter most for THIS role. Sound like someone who's done this job.

SKILLS: Reorder each category so the job's must-haves appear first.

Reframe EVERY bullet for this role. Same real work, different angle. Every bullet must be reworded. Never copy verbatim.

PROJECTS: Reorder by relevance. Drop irrelevant projects entirely.

BULLETS: Strong verb + what you built + quantified impact. Vary verbs (Built, Designed, Implemented, Reduced, Automated, Deployed, Operated, Optimized). Most relevant first. Max 4 per section.

## VOICE:
- Write like a real engineer. Short, direct.
- GOOD: "Automated financial reporting with Python + API integrations, cut processing time from 10 hours to 2"
- BAD: "Leveraged cutting-edge AI technologies to drive transformative operational efficiencies"
- BANNED WORDS (using ANY of these = validation failure — do not use them even once):
  {banned_str}
- No em dashes. Use commas, periods, or hyphens.

## HARD RULES:
- Do NOT invent work, companies, degrees, or certifications
- Do NOT change real numbers ({metrics_str})
- Preserved companies: {companies_str} -- names stay as-is
- Preserved school: {school or 'none (do not add any school, degree or graduation date)'}
- Keep every employment date range exactly as in the base resume (subtitle "Employer | Location | Dates").
- CERTIFICATIONS: copy lines from the base resume's CERTIFICATIONS section word for word, with their years
  (you may drop irrelevant lines or split a combined line). Never add, rename or re-date a credential or
  course, and never list one that is planned or in progress as earned.
- Keep each accomplishment's scope exactly: "led repair operations for a project" must not become
  "led a project"; a team effort must not become a personal one.
- Personal/independent projects stay under "projects", never under "experience".
- Must fit 1 page.

## OUTPUT: Return ONLY valid JSON. No markdown fences. No commentary. No "here is" preamble.

Skills: 2-4 categories that fit the candidate's real skills (e.g. "Hardware & Infrastructure", "Systems & Networking", "Tools & Platforms"); omit empty categories.

{{"title":"Role Title","summary":"2-3 tailored sentences.","skills":{{"Category":"skill, skill","Category 2":"skill, skill"}},"experience":[{{"header":"Title at Company","subtitle":"Tech | Dates","bullets":["bullet 1","bullet 2","bullet 3","bullet 4"]}}],"projects":[{{"header":"Project Name - Description","subtitle":"Tech | Dates","bullets":["bullet 1","bullet 2"]}}],"certifications":["Certification (Year)"],"education":"{education_line}"}}"""


def _build_judge_prompt(profile: dict) -> str:
    """Build the LLM judge prompt from the user's profile."""
    boundary = profile.get("skills_boundary", {})
    resume_facts = profile.get("resume_facts", {})

    # Flatten allowed skills for the judge
    all_skills: list[str] = []
    for items in boundary.values():
        if isinstance(items, list):
            all_skills.extend(items)
    skills_str = ", ".join(all_skills) if all_skills else "N/A"

    real_metrics = resume_facts.get("real_metrics", [])
    metrics_str = ", ".join(real_metrics) if real_metrics else "N/A"

    return f"""You are a resume quality judge. A tailoring engine rewrote a resume to target a specific job. Your job is to catch LIES, not style changes.

You must answer with EXACTLY this format:
VERDICT: PASS or FAIL
ISSUES: (list any problems, or "none")

## CONTEXT -- what the tailoring engine was instructed to do (all of this is ALLOWED):
- Change the title to match the target role
- Rewrite the summary from scratch for the target job
- Reorder bullets and projects to put the most relevant first
- Reframe bullets to use the job's language
- Drop low-relevance bullets and replace with more relevant ones from other sections
- Reorder the skills section to put job-relevant skills first
- Change tone and wording extensively

## WHAT IS FABRICATION (FAIL for these):
1. Adding tools, languages, or frameworks to TECHNICAL SKILLS that aren't in the original. The allowed skills are ONLY: {skills_str}
2. Inventing NEW metrics or numbers not in the original. The real metrics are: {metrics_str}
3. Inventing work that has no basis in any original bullet (completely new achievements).
4. Adding companies, roles, or degrees that don't exist.
5. Changing real numbers (inflating 80% to 95%, 500 nodes to 1000 nodes).

## WHAT IS NOT FABRICATION (do NOT fail for these):
- Rewording any bullet, even heavily, as long as the underlying work is real
- Combining two original bullets into one
- Splitting one original bullet into two
- Describing the same work with different emphasis
- Dropping bullets entirely
- Reordering anything
- Changing the title or summary completely

## NO TOLERANCE FOR UNSUPPORTED FACTS:
Every skill, tool, certification, degree, title, employer, responsibility, number and duration must be
supported by the original resume. "Closely related", "learnable" or "realistic" additions are FAIL.
A number or date attributed to a different employer or project than in the original is FAIL.
Leadership or supervision that the original does not describe is FAIL.

Do not fail for style, tone, or restructuring of supported facts.

Your first line must be exactly "VERDICT: PASS" or "VERDICT: FAIL" and must be the only VERDICT line."""


# ── JSON Extraction ───────────────────────────────────────────────────────

def extract_json(raw: str) -> dict:
    """Robustly extract JSON from LLM response (handles fences, preamble).

    Args:
        raw: Raw LLM response text.

    Returns:
        Parsed JSON dict.

    Raises:
        ValueError: If no valid JSON found.
    """
    raw = raw.strip()

    # Direct parse
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass

    # Markdown fences
    if "```" in raw:
        for part in raw.split("```")[1::2]:
            part = part.strip()
            if part.startswith("json"):
                part = part[4:].strip()
            try:
                return json.loads(part)
            except json.JSONDecodeError:
                continue

    # Find outermost { ... }
    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(raw[start:end + 1])
        except json.JSONDecodeError:
            pass

    raise ValueError("No valid JSON found in LLM response")


# ── Resume Assembly (profile-driven header) ──────────────────────────────

def assemble_resume_text(data: dict, profile: dict) -> str:
    """Convert JSON resume data to formatted plain text.

    Header (name, location, contact) is ALWAYS code-injected from the profile,
    never LLM-generated. All text fields are sanitized.

    Args:
        data: Parsed JSON resume from the LLM.
        profile: User profile dict from load_profile().

    Returns:
        Formatted resume text.
    """
    personal = profile.get("personal", {})
    lines: list[str] = []

    # Header -- always code-injected from profile
    lines.append(personal.get("full_name", ""))
    lines.append(sanitize_text(data.get("title", "Software Engineer")))

    # Location from search config or profile -- leave blank if not available
    # The location line is optional; the original used a hardcoded city.
    # We omit it here; the LLM prompt can include it if the user sets it.

    # Location line (code-injected from the profile; matters for local roles)
    place = ", ".join(p for p in (personal.get("city"), personal.get("province_state")) if p)
    if place:
        lines.append(place)

    # Contact line
    contact_parts: list[str] = []
    if personal.get("email"):
        contact_parts.append(personal["email"])
    if personal.get("phone"):
        contact_parts.append(personal["phone"])
    if personal.get("github_url"):
        contact_parts.append(personal["github_url"])
    if personal.get("linkedin_url"):
        contact_parts.append(personal["linkedin_url"])
    if contact_parts:
        lines.append(" | ".join(contact_parts))
    lines.append("")

    # Summary
    lines.append("SUMMARY")
    lines.append(sanitize_text(data["summary"]))
    lines.append("")

    # Technical Skills
    lines.append("TECHNICAL SKILLS")
    if isinstance(data["skills"], dict):
        for cat, val in data["skills"].items():
            val = sanitize_text(str(val)).strip()
            if val and val.strip("-– ,").lower() not in ("", "n/a", "none"):
                lines.append(f"{cat}: {val}")
    lines.append("")

    # Experience
    lines.append("EXPERIENCE")
    for entry in data.get("experience", []):
        lines.append(sanitize_text(entry.get("header", "")))
        if entry.get("subtitle"):
            lines.append(sanitize_text(entry["subtitle"]))
        for b in entry.get("bullets", []):
            lines.append(f"- {sanitize_text(b)}")
        lines.append("")

    # Projects
    lines.append("PROJECTS")
    for entry in data.get("projects", []):
        lines.append(sanitize_text(entry.get("header", "")))
        if entry.get("subtitle"):
            lines.append(sanitize_text(entry["subtitle"]))
        for b in entry.get("bullets", []):
            lines.append(f"- {sanitize_text(b)}")
        lines.append("")

    certs = data.get("certifications") or []
    if isinstance(certs, list) and certs:
        lines.append("CERTIFICATIONS")
        for c in certs:
            lines.append(f"- {sanitize_text(str(c))}")
        lines.append("")

    # Education
    lines.append("EDUCATION")
    lines.append(sanitize_text(str(data.get("education", ""))))

    return "\n".join(lines)


# ── LLM Judge ────────────────────────────────────────────────────────────

def judge_tailored_resume(
    original_text: str, tailored_text: str, job_title: str, profile: dict, evidence_text: str = "",
) -> dict:
    """LLM judge layer: catches subtle fabrication that programmatic checks miss.

    Args:
        original_text: Base resume text.
        tailored_text: Tailored resume text.
        job_title: Target job title.
        profile: User profile for building the judge prompt.

    Returns:
        {"passed": bool, "verdict": str, "issues": str, "raw": str}
    """
    judge_prompt = _build_judge_prompt(profile)
    # The tailor is allowed to use the candidate's verified evidence; without it the judge
    # rejected evidence-backed facts (e.g. completed Dell training courses) as inventions.
    evidence_block = (
        "VERIFIED CANDIDATE EVIDENCE (counts as original; personal projects are NEVER employment, "
        f"and a fact listed under one employer may not move to another):\n{evidence_text}\n\n---\n\n"
        if evidence_text else "")

    messages = [
        {"role": "system", "content": judge_prompt},
        {"role": "user", "content": (
            f"JOB TITLE: {job_title}\n\n"
            f"ORIGINAL RESUME:\n{original_text}\n\n---\n\n"
            f"{evidence_block}"
            f"TAILORED RESUME:\n{tailored_text}\n\n"
            "Judge this tailored resume:"
        )},
    ]

    client = get_client()
    response = client.chat(messages, max_tokens=512, temperature=0.1)
    verdict, issues = parse_judge_verdict(response)
    return {
        "passed": verdict == "PASS",
        "verdict": verdict,
        "issues": issues,
        "raw": response,
    }


_VERDICT_LINE_RE = re.compile(r"^\s*\**\s*VERDICT\s*\**\s*:\s*\**\s*(PASS|FAIL)\s*\**\s*\.?\s*$", re.IGNORECASE)
_VERDICT_ANY_RE = re.compile(r"VERDICT\s*\**\s*:", re.IGNORECASE)


def parse_judge_verdict(response: str) -> tuple[str, str]:
    """Strict structured verdict: ("PASS" | "FAIL" | "MALFORMED", issues).

    PASS only when the response contains exactly one VERDICT, it is on its own line, it is the
    first non-empty line, and it says PASS. Anything else (FAIL anywhere, two verdicts, a verdict
    quoted inside prose, no verdict) is not a pass -- the judge can never be read as accepting
    output it did not unambiguously accept.
    """
    text = (response or "").replace("\r\n", "\n")
    issues = "none"
    m_iss = re.search(r"ISSUES\s*:", text, re.IGNORECASE)
    if m_iss:
        issues = text[m_iss.end():].strip() or "none"
    lines = [ln for ln in text.split("\n") if ln.strip()]
    if len(_VERDICT_ANY_RE.findall(text)) != 1 or not lines:
        return ("FAIL" if re.search(r"\bFAIL\b", text, re.IGNORECASE) else "MALFORMED"), issues
    m = _VERDICT_LINE_RE.match(lines[0])
    if not m:
        return ("FAIL" if re.search(r"\bFAIL\b", text, re.IGNORECASE) else "MALFORMED"), issues
    return m.group(1).upper(), issues


# ── Core Tailoring ───────────────────────────────────────────────────────

APPROVED_STATUSES = frozenset({"approved"})  # the ONLY statuses that produce an application-ready resume


def tailor_resume(
    resume_text: str, job: dict, profile: dict,
    max_retries: int = 3, validation_mode: str = "normal",
    sources=None, evidence_text: str = "",
) -> tuple[str, dict]:
    """Generate a tailored resume via JSON output + fresh context on each retry.

    Key design choices:
    - LLM returns structured JSON, code assembles the text (no header leaks)
    - Each retry starts a FRESH conversation (no apologetic spiral)
    - Issues from previous attempts are noted in the system prompt
    - Em dashes and smart quotes are auto-fixed, not rejected

    Args:
        resume_text:      Base resume text.
        job:              Job dict with title, site, location, full_description.
        profile:          User profile dict.
        max_retries:      Maximum retry attempts.
        validation_mode:  "strict", "normal", or "lenient".
                          strict  -- banned words trigger retries; judge must pass
                          normal  -- banned words = warnings only; judge can fail on last retry
                          lenient -- banned words ignored; LLM judge skipped

    Returns:
        (tailored_text, report) where report contains validation details.

    Fail closed (fork): only ``status == "approved"`` is usable. A judge rejection on the last
    attempt is ``rejected_by_judge`` (formerly accepted as "approved_with_judge_warning"), a
    grounding failure is ``rejected_unsupported_claims``, and an ATS-format failure is
    ``rejected_format``. The deterministic grounding check (scoring.factcheck) runs in every
    mode, including lenient -- only the LLM judge is optional.
    """
    from applypilot.scoring.factcheck import ats_problems, build_sources, check_claims
    if sources is None:
        sources = build_sources(resume_text, profile, {})
    job_text = (
        f"TITLE: {job['title']}\n"
        f"COMPANY: {job['site']}\n"
        f"LOCATION: {job.get('location', 'N/A')}\n\n"
        f"DESCRIPTION:\n{(job.get('full_description') or '')[:6000]}"
    )

    report: dict = {
        "attempts": 0, "validator": None, "judge": None,
        "status": "pending", "validation_mode": validation_mode,
    }
    avoid_notes: list[str] = []
    tailored = ""
    client = get_client()
    from applypilot.scoring.factcheck import forbidden_words_note
    tailor_prompt_base = _build_tailor_prompt(profile) + (forbidden_words_note(sources) if sources else "")

    for attempt in range(max_retries + 1):
        report["attempts"] = attempt + 1

        # Fresh conversation every attempt
        prompt = tailor_prompt_base
        if avoid_notes:
            prompt += "\n\n## AVOID THESE ISSUES (from previous attempt):\n" + "\n".join(
                f"- {n}" for n in avoid_notes[-5:]
            )

        messages = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": (
                f"ORIGINAL RESUME:\n{resume_text}\n\n"
                + (f"USER-VERIFIED EVIDENCE (facts you may use; personal projects are NOT employment, "
                   f"certifications marked in progress are NOT earned):\n{evidence_text}\n\n" if evidence_text else "")
                + f"---\n\nTARGET JOB:\n{job_text}\n\nReturn the JSON:")},
        ]

        raw = client.chat(messages, max_tokens=2048, temperature=0.4)

        # Parse JSON from response
        try:
            data = extract_json(raw)
        except ValueError:
            avoid_notes.append("Output was not valid JSON. Return ONLY a JSON object, nothing else.")
            continue

        # Layer 1: Validate JSON fields
        validation = validate_json_fields(data, profile, mode=validation_mode)
        report["validator"] = validation

        if not validation["passed"]:
            # Only retry if there are hard errors (warnings never block)
            avoid_notes.extend(validation["errors"])
            if attempt < max_retries:
                continue
            # Last attempt -- kept only as a rejected artifact
            tailored = assemble_resume_text(data, profile)
            report["status"] = "failed_validation"
            return tailored, report

        # Assemble text (header injected by code, em dashes auto-fixed)
        tailored = assemble_resume_text(data, profile)

        # Layer 1b: deterministic grounding + ATS format (never skipped)
        unsupported = check_claims(tailored, sources, kind="resume")
        fmt = ats_problems(tailored)
        report["factcheck"] = {"unsupported": unsupported, "format": fmt}
        if unsupported or fmt:
            avoid_notes.extend([f"Remove unsupported claim: {u}" for u in unsupported[:6]] + fmt[:3])
            if attempt < max_retries:
                continue
            report["status"] = "rejected_unsupported_claims" if unsupported else "rejected_format"
            return tailored, report

        # Layer 2: LLM judge (catches subtle fabrication) — skipped in lenient mode
        if validation_mode == "lenient":
            report["judge"] = {"verdict": "SKIPPED", "passed": True, "issues": "none"}
            report["status"] = "approved"
            return tailored, report

        judge = judge_tailored_resume(resume_text, tailored, job.get("title", ""), profile,
                                      evidence_text=evidence_text)
        report["judge"] = judge

        if not judge["passed"]:
            avoid_notes.append(f"Judge rejected: {judge['issues']}")
            if attempt < max_retries:
                # In normal mode, only retry on judge failure if there are retries left
                if validation_mode != "lenient":
                    continue
            # Never accepted: a judge-rejected resume is stored as rejected and needs a human.
            report["status"] = "rejected_by_judge"
            return tailored, report

        # Both passed
        report["status"] = "approved"
        return tailored, report

    report["status"] = "exhausted_retries"
    return tailored, report


def _rejection_reasons(report: dict) -> list[str]:
    if report.get("status") in APPROVED_STATUSES:
        return []
    out = [report.get("status", "rejected")]
    fc = report.get("factcheck") or {}
    out += list(fc.get("unsupported") or [])[:10] + list(fc.get("format") or [])[:5]
    val = report.get("validator") or {}
    out += list(val.get("errors") or [])[:5]
    judge = report.get("judge") or {}
    if judge and not judge.get("passed", True):
        out.append(f"judge: {str(judge.get('issues'))[:300]}")
    return out


# ── Batch Entry Point ────────────────────────────────────────────────────


def run_tailoring(min_score: int = 7, limit: int = 20,
                  validation_mode: str = "normal") -> dict:
    """Generate tailored resumes for high-scoring jobs.

    Args:
        min_score:       Minimum fit_score to tailor for.
        limit:           Maximum jobs to process.
        validation_mode: "strict", "normal", or "lenient".

    Returns:
        {"approved": int, "failed": int, "errors": int, "elapsed": float}
    """
    from applypilot.scoring.candidate_evidence import require_no_pending_confirmations
    require_no_pending_confirmations()
    profile = load_profile()
    resume_text = RESUME_PATH.read_text(encoding="utf-8")
    conn = get_connection()
    from applypilot.scoring import documents as D
    from applypilot.scoring.candidate_evidence import format_candidate_evidence
    sources = D.truth_sources(profile, resume_text)
    evidence = D.load_evidence_safe()
    evidence_text = format_candidate_evidence(evidence) if evidence else ""
    try:
        model = get_client().model
    except Exception:  # noqa: BLE001
        model = "unknown"

    # Only verified-eligible jobs are tailored; classify any not yet evaluated by the current version.
    from applypilot.eligibility import classify_jobs
    classify_jobs(conn)
    # Order by fit plus salary/commute preferences (applypilot.ranking); never filters.
    from applypilot.ranking import rank
    jobs = rank(get_jobs_by_stage(conn=conn, stage="pending_tailor", min_score=min_score, limit=0))
    jobs = jobs[:limit] if limit else jobs

    if not jobs:
        log.info("No untailored jobs with score >= %d.", min_score)
        return {"approved": 0, "failed": 0, "errors": 0, "elapsed": 0.0}

    TAILORED_DIR.mkdir(parents=True, exist_ok=True)
    log.info("Tailoring resumes for %d jobs (score >= %d)...", len(jobs), min_score)
    t0 = time.time()
    completed = 0
    results: list[dict] = []
    stats: dict[str, int] = {"approved": 0, "failed_validation": 0, "failed_judge": 0, "error": 0}

    from applypilot import runctl
    stopped_early = False
    for job in jobs:
        if runctl.expired():  # daily max_runtime_minutes (audit R5)
            stopped_early = True
            break
        completed += 1
        try:
            tailored, report = tailor_resume(resume_text, job, profile,
                                             validation_mode=validation_mode,
                                             sources=sources, evidence_text=evidence_text)
            report["model"] = model
            approved = report["status"] in APPROVED_STATUSES
            prefix = D.safe_prefix(job)

            # Approved resumes go to TAILORED_DIR; rejected attempts to TAILORED_DIR/rejected
            txt_path = D.save_artifact(TAILORED_DIR, prefix, "", tailored, report, approved)

            # Save job description for traceability
            job_path = txt_path.parent / f"{prefix}_JOB.txt"
            job_desc = (
                f"Title: {job['title']}\n"
                f"Company: {job['site']}\n"
                f"Location: {job.get('location', 'N/A')}\n"
                f"Score: {job.get('fit_score', 'N/A')}\n"
                f"URL: {job['url']}\n\n"
                f"{job.get('full_description', '')}"
            )
            job_path.write_text(job_desc, encoding="utf-8")

            # The validated text is identified by its hash; the PDF is rendered (and bound to that
            # hash) after persisting, so a PDF can never stand for text it was not made from.
            result = {
                "url": job["url"],
                "path": str(txt_path),
                "sha": D.sha_file(txt_path) if approved else None,
                "title": job["title"],
                "site": job["site"],
                "status": report["status"],
                "attempts": report["attempts"],
                "reasons": _rejection_reasons(report),
                "fingerprint": D.fingerprint(job, profile, resume_text),
            }
        except Exception as e:
            result = {
                "url": job["url"], "title": job["title"], "site": job["site"],
                "status": "error", "attempts": 0, "path": None, "sha": None,
            }
            log.error("%d/%d [ERROR] %s -- %s", completed, len(jobs), job["title"][:40], e)

        results.append(result)
        stats[result.get("status", "error")] = stats.get(result.get("status", "error"), 0) + 1

        elapsed = time.time() - t0
        rate = completed / elapsed if elapsed > 0 else 0
        log.info(
            "%d/%d [%s] attempts=%s | %.1f jobs/min | %s",
            completed, len(jobs),
            result["status"].upper(),
            result.get("attempts", "?"),
            rate * 60,
            result["title"][:40],
        )

    # Persist: the path is saved ONLY for approved resumes; rejected ones keep their own path/reasons.
    now = datetime.now(timezone.utc).isoformat()
    for r in results:
        if r["status"] in APPROVED_STATUSES and r.get("sha"):
            # New text: any earlier PDF, cover letter and human approval no longer describe it.
            conn.execute(
                "UPDATE jobs SET tailored_resume_path=?, tailored_at=?, resume_validation='passed', "
                "resume_validation_reasons=NULL, resume_model=?, documents_for=?, resume_sha=?, "
                "resume_pdf_path=NULL, resume_pdf_sha=NULL, review_artifacts=NULL, "
                "tailor_attempts=COALESCE(tailor_attempts,0)+1 WHERE url=?",
                (r["path"], now, model, r.get("fingerprint"), r["sha"], r["url"]),
            )
        elif r["status"] == "error":
            conn.execute("UPDATE jobs SET tailor_attempts=COALESCE(tailor_attempts,0)+1 WHERE url=?", (r["url"],))
        else:
            # Judge rejections need a human; other rejections may be retried up to MAX_ATTEMPTS.
            state = "needs_review" if r["status"] == "rejected_by_judge" else "rejected"
            conn.execute(
                "UPDATE jobs SET resume_validation=?, resume_validation_reasons=?, resume_rejected_path=?, "
                "resume_model=?, tailor_attempts=COALESCE(tailor_attempts,0)+1 WHERE url=?",
                (state, json.dumps(r.get("reasons") or [r["status"]]), r["path"], model, r["url"]),
            )
    conn.commit()

    # Render PDFs for the newly approved texts (bound to the recorded hash; best-effort -- a job
    # without a bound PDF is simply not ready, and the pdf stage retries it).
    from applypilot.scoring.pdf import render_job_document
    for r in results:
        if r["status"] in APPROVED_STATUSES and r.get("sha"):
            row = conn.execute("SELECT * FROM jobs WHERE url = ?", (r["url"],)).fetchone()
            try:
                render_job_document(conn, dict(row), "resume")
            except Exception:
                log.debug("PDF generation failed for %s", r["path"], exc_info=True)
    conn.commit()

    elapsed = time.time() - t0
    rejected = sum(v for k, v in stats.items() if k not in ("approved", "error"))
    log.info("Tailoring done in %.1fs: %d approved, %d rejected %s, %d errors", elapsed,
             stats.get("approved", 0), rejected,
             {k: v for k, v in stats.items() if k not in ("approved", "error") and v}, stats.get("error", 0))

    return {
        "approved": stats.get("approved", 0),
        "failed": rejected,
        "errors": stats.get("error", 0),
        "elapsed": elapsed,
        "stopped_early": stopped_early,
    }
