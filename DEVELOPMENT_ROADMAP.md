# Development Roadmap

Goal: supervised, then largely autonomous, applications to eligible NC / US-remote IT roles,
with no fabricated qualifications, no duplicate submissions, and no CAPTCHA/access bypass.

## Done
- **Phase 0 / 0b** — apply-tracking safety, final-result parsing, claim ownership, stale-lock recovery.
- **Phase 1** — local Qwen3-14B config, accurate `doctor`.
- **Phase 2** — deterministic eligibility engine + gating.
- **Phase 3 (S1–S4)** — restricted agent, policy hooks, isolated browser, redaction (`fcf9e31`).
- **Phase 3b** — launcher-owned network + submission boundary (`c111464`).
- **Phase 3b audit fixes** (`66b3c45`) — all Codex findings H1–H4, M1–M6, L1–L3 addressed
  (`APPLY_AGENT_SECURITY_PLAN.md` § Audit response).
- **Phase 4 / 5 / 6 code** (`57a5b19`, `82449be`) — posting verification + freshness, cross-source dedupe,
  discovery history, scoring traceability, grounded resume/cover validation (fail-open fixed), candidate
  evidence everywhere, screening answer bank (S6), readiness + review queue, daily orchestrator, reports,
  synthetic end-to-end tests, `DEPLOYMENT.md`.

- **Final release remediation** (`6b990c5`..`319fa82`) — every `FINAL_RELEASE_AUDIT.md` finding R1–R12
  fixed with regression tests (`FINAL_REMEDIATION_REPORT.md`); salary/commute ranking, data-dir
  employer registries, permitted boards, stale-score rescoring.

- **Real-resume integration + first real preparation cycle** (`1ea36d4`..HEAD, 2026-11-30) — candidate
  evidence reconciled (IBM ended 2026-10-27; VMware home-lab only); defects found on real data fixed
  with regression tests: unrecognised resume headings disabled the history check, context-free
  "N years", no evidence holds, tailored resumes without certifications, enrichment 400s on an
  8192-token local context, employer-on-subtitle validator false rejects, judge blind to evidence,
  re-dated/renamed Dell courses passing as credentials, rescoring of unverified postings. Workday
  watchlist: Labcorp, NTT, NTT GDC verified; Dell refuses API search (422). ZipRecruiter disabled (429).

## Next — needs the user (no code blockers)
1. **Review the prepared packages** (`applypilot review --status ready`, then `--show URL`); approve or
   reject each. Nothing is submitted automatically.
2. **Five years professional IT**: provide employer/title/dates of the IT work before May 2023 (or keep
   "3+ years"). Until then documents never claim 5 years.
3. **LM Studio context**: qwen3-14b is loaded with 8192 tokens; enrichment works by shrinking page
   content, but 16k+ would extract long postings more completely (your setting; not changed).
4. **Historical rescoring**: `applypilot daily verify` repeatedly, then `applypilot rescore --limit 100`
   (only postings verified active are rescored; old scores kept in `score_history`).
5. **Independent re-audit** of `6b990c5`..HEAD (`FINAL_REMEDIATION_REPORT.md` § 7 + this cycle's fixes).
6. **Isolated browser host**: build the dedicated VM (`DEPLOYMENT.md` § 8a) before any apply session.
7. **Scheduling**: import `scripts/ApplyPilotDaily.task.xml` only after you have observed a few cycles.


## Later (optional)
- Job-specific receipt parsing for submission evidence (application ID on the confirmation page).
- ATS-specific adapters only where a supervised run shows a need (e.g. Greenhouse question API).
- Rendered (headless) posting verification for script-only career sites.
- Ruff cleanup of upstream files so CI can go green.
