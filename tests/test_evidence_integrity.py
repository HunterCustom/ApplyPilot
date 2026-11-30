"""Regression tests: real-resume headings, category-bound experience years, evidence holds.

Each test reproduces a failure seen with the candidate's real resume layout:
* "PROFESSIONAL EXPERIENCE" was not recognised, so dropped/invented employment dates passed;
* any "N years" in the sources supported any "N years" claim (personal years -> professional);
* unconfirmed candidate facts had no way to block document generation;
* tailored resumes had no CERTIFICATIONS section and the prompt invited unlisted tools.
"""
import atexit
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from applypilot.apply import chrome
from applypilot.scoring import candidate_evidence, cover_letter, factcheck, tailor

atexit.unregister(chrome.cleanup_on_exit)

BASE = """Sam Example
Infrastructure Support

CAREER SUMMARY
Enterprise IT professional with 3+ years of experience supporting enterprise servers and storage.

EXPERTISE
- Dell PowerEdge Servers
- ServiceNow

PROFESSIONAL EXPERIENCE
FIELD TECHNICIAN
Example Corp | Connecticut | February 2025 - Present
- Diagnose and repair Dell PowerEdge servers.

INDEPENDENT PROJECTS
HOME LAB (Independent Project) | 2016 - Present
- Administer Unraid on a Dell R730.

CREDENTIALS
- CompTIA A+ (2026)
"""

EVIDENCE = {"personal_projects": ["14+ years of personal technical experience through independent study."]}


def doc(experience: str, summary: str = "Infrastructure technician supporting Dell PowerEdge servers.") -> str:
    return (f"Sam Example\nSUMMARY\n{summary}\n\nTECHNICAL SKILLS\nHardware: Dell PowerEdge\n\n"
            f"EXPERIENCE\n{experience}\n\nEDUCATION\nSelf-educated\n")


class RealHeadingTests(unittest.TestCase):
    def setUp(self):
        self.sources = factcheck.build_sources(BASE, {}, EVIDENCE)

    def test_dropped_dates_under_professional_experience_heading_are_caught(self):
        problems = factcheck.check_claims(doc("Field Technician\nExample Corp | Connecticut\n- Repaired servers"),
                                          self.sources)
        self.assertTrue(any("dates changed or dropped" in p for p in problems), problems)

    def test_invented_dates_are_caught(self):
        problems = factcheck.check_claims(
            doc("Field Technician\nExample Corp | Connecticut | February 2021 - Present\n- Repaired servers"),
            self.sources)
        self.assertTrue(any("not in the original resume" in p for p in problems), problems)

    def test_month_spelling_is_not_a_date_change(self):
        problems = factcheck.check_claims(
            doc("Field Technician\nExample Corp | Connecticut | Feb 2025 – Present\n- Repaired Dell PowerEdge servers"),
            self.sources)
        self.assertFalse([p for p in problems if "date" in p], problems)

    def test_base_resume_without_experience_section_fails_closed(self):
        sources = factcheck.build_sources("Sam Example\nWORK\nExample Corp 2020 - Present\n", {}, {})
        problems = factcheck.check_claims(doc("Example Corp\n- Repaired servers"), sources)
        self.assertTrue(any("no recognisable EXPERIENCE" in p for p in problems), problems)

    def test_aliases_map_to_canonical_sections(self):
        secs = factcheck._sections(BASE)
        for name in ("SUMMARY", "TECHNICAL SKILLS", "EXPERIENCE", "CERTIFICATIONS"):
            self.assertIn(name, secs)


class ExperienceYearsCategoryTests(unittest.TestCase):
    def setUp(self):
        self.sources = factcheck.build_sources(BASE, {}, EVIDENCE)

    def years_problems(self, summary):
        return [p for p in factcheck.check_claims(doc("x", summary=summary), self.sources)
                if "experience length" in p]

    def test_personal_years_do_not_support_a_professional_claim(self):
        problems = self.years_problems("IT technician with 14+ years of IT experience.")
        self.assertTrue(problems)
        self.assertIn("only as personal", problems[0])

    def test_personal_years_stated_as_personal_pass(self):
        self.assertEqual(self.years_problems("Technician with 14+ years of personal technical experience."), [])

    def test_mixed_sentence_keeps_categories_apart(self):
        self.assertEqual(self.years_problems(
            "Technician with 3+ years of enterprise IT experience and 14+ years of personal technical "
            "experience."), [])

    def test_unstated_professional_years_fail(self):
        self.assertTrue(self.years_problems("Technician with 5 years of professional IT experience."))


class EvidenceHoldTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "candidate_evidence.yaml"
        self.patch = mock.patch.object(candidate_evidence, "EVIDENCE_PATH", self.path)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.dir.cleanup()

    def test_no_file_no_hold(self):
        self.assertEqual(candidate_evidence.pending_confirmations(), [])

    def test_unconfirmed_items_are_holds(self):
        self.path.write_text("enabled: true\nunconfirmed:\n  - 'Employer X end date'\n", encoding="utf-8")
        self.assertEqual(candidate_evidence.pending_confirmations(), ["Employer X end date"])

    def test_malformed_file_is_a_hold(self):
        self.path.write_text("enabled: [true\n", encoding="utf-8")
        self.assertTrue(candidate_evidence.pending_confirmations())
        self.path.write_text("unconfirmed: 'not a list'\n", encoding="utf-8")
        self.assertTrue(candidate_evidence.pending_confirmations())

    def test_document_stages_refuse_while_held(self):
        self.path.write_text("unconfirmed:\n  - 'current employment'\n", encoding="utf-8")
        with mock.patch.object(tailor, "load_profile", side_effect=AssertionError("must refuse first")), \
                mock.patch.object(cover_letter, "load_profile", side_effect=AssertionError("must refuse first")):
            with self.assertRaises(candidate_evidence.EvidenceHold):
                tailor.run_tailoring()
            with self.assertRaises(candidate_evidence.EvidenceHold):
                cover_letter.run_cover_letters()

    def test_readiness_blocks_while_held(self):
        from applypilot import readiness
        self.path.write_text("unconfirmed:\n  - 'current employment'\n", encoding="utf-8")
        from applypilot import opsconfig
        ready, reasons, _ = readiness.evaluate({"url": "https://example.org/j"}, conn=mock.MagicMock(),
                                               cfg=dict(opsconfig.DEFAULTS))
        self.assertFalse(ready)
        self.assertTrue(any("awaiting confirmation: current employment" in r for r in reasons), reasons)


class TailorOutputTests(unittest.TestCase):
    PROFILE: dict = {  # noqa: RUF012 - read-only fixture"personal": {"full_name": "Sam Example"},
               "experience": {"education_level": "Self-educated"}, "resume_facts": {"preserved_school": ""}}

    def test_certifications_section_is_rendered(self):
        text = tailor.assemble_resume_text({"title": "Tech", "summary": "s", "skills": {"Hardware": "Dell"},
                                            "experience": [], "projects": [],
                                            "certifications": ["CompTIA A+ (2026)"],
                                            "education": "Self-educated"}, self.PROFILE)
        self.assertIn("CERTIFICATIONS\n- CompTIA A+ (2026)", text)

    def test_company_in_subtitle_satisfies_preserved_companies(self):
        # Real run 2026-11-30: all 5 resumes rejected because the employer was on the subtitle line.
        from applypilot.scoring import validator
        profile = {**self.PROFILE, "resume_facts": {"preserved_companies": ["Example Corp", "Other Inc"]}}
        data = {"title": "Tech", "summary": "s", "skills": {"Hardware": "Dell"},
                "projects": [{"header": "Home Lab", "bullets": ["Unraid"]}], "education": "Self-educated",
                "experience": [{"header": "Field Technician", "subtitle": "Example Corp | CT | 2025 - 2026",
                                "bullets": ["Repaired servers"]}]}
        errors = validator.validate_json_fields(data, profile)["errors"]
        self.assertNotIn("Company 'Example Corp' missing from experience", errors)
        self.assertIn("Company 'Other Inc' missing from experience", errors)

    def test_training_records_are_sources_but_not_certifications(self):
        ev = {"training": ["Dell manufacturer training: Dell Client Advanced 2026, completed November 17, 2026."]}
        sources = factcheck.build_sources(BASE, {}, ev)
        self.assertTrue(sources.has("client advanced"))
        self.assertFalse(any("Client Advanced" in c for c in sources.certs_earned))
        text = candidate_evidence.format_candidate_evidence(ev)
        self.assertIn("MANUFACTURER TRAINING RECORDS", text)
        self.assertIn("never list these courses individually", text)

    def test_unsupported_outcome_claims_are_caught(self):
        # Phrases from the real approved resumes of 2026-11-30.
        sources = factcheck.build_sources(BASE, {}, {})
        for text in ("Repaired Lexmark printers with high accuracy and efficiency.",
                     "Managed customer communication, maintaining high levels of customer satisfaction.",
                     "Built a workflow to track repairs in real time.",
                     "Strong background in deployment technologies."):
            problems = factcheck.check_claims("SUMMARY\n" + text + "\n", sources, kind="cover")
            self.assertTrue(any("outcome/quality claim" in p for p in problems), text)
        self.assertFalse([p for p in factcheck.check_claims("SUMMARY\nRepaired Dell PowerEdge servers.\n",
                                                            sources, kind="cover") if "outcome" in p])

    def test_merged_accomplishments_are_caught(self):
        base = ("EXPERIENCE\nEngineer\nExample Corp | May 2023 - Feb 2025\n"
                "- Served as the sole field engineer covering Connecticut for a 10-month period.\n"
                "- Led repair operations for an Aetna/CVS project involving more than 3,500 computers.\n")
        sources = factcheck.build_sources(base, {}, {})
        merged = ("SUMMARY\nOver a 10-month period as sole field engineer for Connecticut, I managed more than "
                  "3,500 computers during an Aetna/CVS project.\n")
        self.assertTrue(any("combined in one claim" in p
                            for p in factcheck.check_claims(merged, sources, kind="cover")))
        separate = ("SUMMARY\nI served as the sole field engineer covering Connecticut for a 10-month period.\n"
                    "I led repair operations for an Aetna/CVS project involving more than 3,500 computers.\n")
        self.assertFalse([p for p in factcheck.check_claims(separate, sources, kind="cover")
                          if "combined" in p])

    def test_hyphenated_duration_supports_plural(self):
        base = ("EXPERIENCE\nEngineer\nExample Corp | May 2023 - Feb 2025\n"
                "- Served as the sole field engineer covering Connecticut for a 10-month period.\n")
        sources = factcheck.build_sources(base, {}, {})
        doc = "SUMMARY\nServed as the sole field engineer covering Connecticut for 10 months.\n"
        self.assertFalse([p for p in factcheck.check_claims(doc, sources, kind="cover") if "counts" in p])
        wrong = "SUMMARY\nServed as the sole field engineer covering Connecticut for 10 years.\n"
        self.assertTrue(factcheck.check_claims(wrong, sources, kind="cover"))

    def test_claimed_experience_must_be_in_the_sources(self):
        sources = factcheck.build_sources(BASE, {}, {})
        bad = ("SUMMARY\nYour focus on onboarding aligns with my experience in managing user accounts, "
               "SaaS licenses, and permissions.\n")
        self.assertTrue([p for p in factcheck.check_claims(bad, sources, kind="cover") if "claimed experience" in p])
        ok = "SUMMARY\nLet's discuss how my experience with Dell PowerEdge servers and ServiceNow can apply.\n"
        self.assertFalse([p for p in factcheck.check_claims(ok, sources, kind="cover") if "claimed experience" in p])

    def test_outcome_word_stems_are_caught(self):
        sources = factcheck.build_sources(BASE, {}, {})
        for text in ("Resolved issues efficiently.", "Kept accurate records for audit compliance.",
                     "Reduced delays in resolving incidents."):
            self.assertTrue([p for p in factcheck.check_claims("SUMMARY\n" + text + "\n", sources, kind="cover")
                             if "outcome" in p], text)

    def test_forbidden_words_are_announced_up_front(self):
        note = factcheck.forbidden_words_note(factcheck.build_sources(BASE, {}, {}))
        for w in ("customer satisfaction", "efficien*", "improv*", "audit*"):
            self.assertIn(w, note)
        supported = factcheck.build_sources(BASE + "\n- Improved ticket handling.\n", {}, {})
        self.assertNotIn("improv*", factcheck.forbidden_words_note(supported))

    def test_rules_version_is_part_of_the_document_fingerprint(self):
        from applypilot.scoring import documents
        job = {"title": "t", "full_description": "d", "application_url": "u"}
        a = documents.fingerprint(job, profile={}, resume_text="r")
        with mock.patch.object(factcheck, "RULES_VERSION", "other"):
            self.assertNotEqual(a, documents.fingerprint(job, profile={}, resume_text="r"))

    def test_judge_sees_verified_evidence(self):
        # Real run 2026-11-30: the judge rejected evidence-backed Dell courses as "not in the resume".
        client = mock.Mock()
        client.chat.return_value = "VERDICT: PASS\nISSUES: none"
        with mock.patch.object(tailor, "get_client", return_value=client):
            tailor.judge_tailored_resume("orig", "tailored", "Tech", self.PROFILE,
                                         evidence_text="- Dell Client Advanced 2026, completed")
        user_msg = client.chat.call_args[0][0][1]["content"]
        self.assertIn("VERIFIED CANDIDATE EVIDENCE", user_msg)
        self.assertIn("Dell Client Advanced 2026", user_msg)
        self.assertIn("NEVER employment", user_msg)

    BASE_CERTS = ("EXPERIENCE\nTech\nExample Corp | 2025 - 2026\n- Fixed\n\nCERTIFICATIONS\n"
                  "- CompTIA Server+, Network+, A+ (2026)\n"
                  "- Dell DSP manufacturer training: Client, Foundations, and Security (2023)\n")
    EVIDENCE: dict = {"certifications": [  # noqa: RUF012 - read-only fixture
        "Dell manufacturer training: Dell Client Foundations 2025, course completed November 18, 2026."]}

    def cert_problems(self, lines):
        doc = "CERTIFICATIONS\n" + "\n".join(f"- {ln}" for ln in lines) + "\n"
        sources = factcheck.build_sources(self.BASE_CERTS, {}, self.EVIDENCE)
        return [p for p in factcheck.check_claims(doc, sources, kind="cover") if "certification line" in p]

    def test_redated_or_renamed_course_is_caught(self):
        # Real run 2026-11-30: a course titled "...Foundations 2025" completed in 2026 was shown as
        # "Dell DSP Foundations (2025)" and passed every check.
        self.assertTrue(self.cert_problems(["Dell DSP Foundations (2025)"]))
        self.assertTrue(self.cert_problems(["Dell DSP Client Advanced (2026)"]))

    def test_split_or_shortened_base_lines_pass(self):
        self.assertEqual(self.cert_problems(["CompTIA A+ (2026)", "CompTIA Network+ (2026)",
                                             "Dell DSP manufacturer training: Client (2023)"]), [])

    def test_empty_skill_categories_and_location(self):
        profile = {**self.PROFILE, "personal": {"full_name": "Sam Example", "city": "Burlington",
                                                "province_state": "North Carolina"}}
        text = tailor.assemble_resume_text({"title": "Tech", "summary": "s",
                                            "skills": {"Languages": "-", "Databases": "", "Hardware": "Dell"},
                                            "experience": [], "projects": [], "education": "x"}, profile)
        self.assertNotIn("Languages", text)
        self.assertNotIn("Databases", text)
        self.assertIn("Hardware: Dell", text)
        self.assertIn("Burlington, North Carolina", text.splitlines()[2])

    def test_unearned_certification_in_section_is_caught(self):
        text = "CERTIFICATIONS\n- CCNA (2026)\n"
        problems = factcheck.check_claims(text, factcheck.build_sources(BASE, {}, {}), kind="cover")
        self.assertTrue(any("ccna" in p for p in problems), problems)

    def test_prompt_never_invites_unlisted_tools_or_schools(self):
        prompt = tailor._build_tailor_prompt(self.PROFILE)
        self.assertNotIn("MAY add", prompt)
        self.assertIn("do not add any school", prompt)
        self.assertIn('"education":"Self-educated"', prompt)


if __name__ == "__main__":
    unittest.main()
