"""
tests/test_verity.py — Unit tests for Verity
=============================================
Run with: python -m pytest tests -v
Skip the live Groq tests: add -m "not integration"

Tests cover:
  - gemini_client batch cache (no real API calls needed)
  - All 6 criterion rule-based sub-checks
  - scorer weighted math and trusted-source boost
  - Flask route input validation (/analyze, /speak)
"""

import json
import sys
import os
import hashlib
import importlib
from unittest.mock import patch, MagicMock

# ── Ensure project root is on the path ───────────────────────────────────────
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# ═══════════════════════════════════════════════════════════════════════════════
# HELPERS
# ═══════════════════════════════════════════════════════════════════════════════

FAKE_ARTICLE = {
    "title": "Government Announces New Housing Policy",
    "text": (
        "The federal government announced a new housing policy on Monday. "
        "According to Health Canada, the policy will affect over 2 million Canadians. "
        "Housing Minister Jane Smith said in a statement that the initiative aims to "
        "reduce costs by 15 percent. Statistics Canada data shows homelessness has "
        "risen 8 percent since 2020."
    ),
    "authors": ["Jane Doe"],
    "domain": "cbc.ca",
    "url": "https://cbc.ca/news/housing-policy",
    "homepage_html": "<html><body><p>CBC News</p></body></html>",
    "publish_date": "2025-01-15",
}

FAKE_CLICKBAIT_ARTICLE = {
    "title": "YOU WON'T BELIEVE what the government is hiding!!!",
    "text": "They don't want you to know THE TRUTH about vaccines!!! SHARE BEFORE DELETED!!!",
    "authors": [],
    "domain": "fakenews123.xyz",
    "url": "",
    "homepage_html": "<html><marquee>BREAKING NEWS</marquee><img src='a.gif'/></html>",
    "publish_date": "",
}


# ═══════════════════════════════════════════════════════════════════════════════
# GEMINI CLIENT — batch cache tests (no real API)
# ═══════════════════════════════════════════════════════════════════════════════

class TestBatchCache:
    def setup_method(self):
        """Reset batch cache before each test."""
        import gemini_client
        gemini_client._batch_cache.clear()

    def test_get_batch_result_returns_none_when_empty(self):
        from gemini_client import get_batch_result
        result = get_batch_result("some text", "some title", "emotional")
        assert result is None

    def _make_fake_mega(self, emotional_score=85, mdm="Valid", include_summary=True):
        base = {
            "emotional": {"score": emotional_score, "reason": "Neutral tone"},
            "author":    {"score": 75, "reason": "Named journalist"},
            "content":   {"score": 80, "reason": "Factual content"},
            "mdm":       {"classification": mdm, "reason": "Accurate"},
            "factual":   {"core_claim": "Test claim", "score": 80, "reason": "Confirmed"},
            "final_score": 82,
            "verdict_subtext": "Reliable reporting.",
        }
        if include_summary:
            base["neutral_summary"] = (
                "The article reports on a new federal housing policy.\n\n"
                "The government cites Statistics Canada data showing an 8% rise in homelessness.\n\n"
                "The policy aims to reduce housing costs by 15%.\n\n"
                "No independent verification of the 15% figure is provided.\n\n"
                "Overall, this is a government policy announcement with limited external sourcing."
            )
        return base

    def test_prime_batch_cache_stores_result(self):
        from gemini_client import prime_batch_cache, get_batch_result

        with patch("gemini_client.call_gemini", return_value=self._make_fake_mega()):
            success = prime_batch_cache("article text", "headline", "John Doe")

        assert success is True
        assert get_batch_result("article text", "headline", "emotional")["score"] == 85
        assert get_batch_result("article text", "headline", "mdm")["classification"] == "Valid"
        assert get_batch_result("article text", "headline", "factual")["core_claim"] == "Test claim"

    def test_prime_batch_cache_is_idempotent(self):
        """Calling prime_batch_cache twice with same content only calls Gemini once."""
        from gemini_client import prime_batch_cache

        with patch("gemini_client.call_gemini", return_value=self._make_fake_mega()) as mock_gemini:
            prime_batch_cache("same text", "same title", "author")
            prime_batch_cache("same text", "same title", "author")

        assert mock_gemini.call_count == 1  # Second call hits cache

    def test_cache_key_differs_by_content(self):
        from gemini_client import prime_batch_cache, get_batch_result

        with patch("gemini_client.call_gemini", return_value=self._make_fake_mega(emotional_score=90)):
            prime_batch_cache("text A", "title A", "")
        with patch("gemini_client.call_gemini", return_value=self._make_fake_mega(emotional_score=10)):
            prime_batch_cache("text B", "title B", "")

        assert get_batch_result("text A", "title A", "emotional")["score"] == 90
        assert get_batch_result("text B", "title B", "emotional")["score"] == 10


# ═══════════════════════════════════════════════════════════════════════════════
# NEUTRAL SUMMARY — generation and pass-through tests
# ═══════════════════════════════════════════════════════════════════════════════

class TestNeutralSummary:
    def setup_method(self):
        import gemini_client
        gemini_client._batch_cache.clear()

    def _make_fake_mega_with_summary(self):
        return {
            "emotional": {"score": 85, "reason": "Neutral tone"},
            "author":    {"score": 75, "reason": "Named journalist"},
            "content":   {"score": 80, "reason": "Factual content"},
            "mdm":       {"classification": "Valid", "reason": "Accurate"},
            "factual":   {"core_claim": "Test claim", "score": 80, "reason": "Confirmed"},
            "final_score": 82,
            "verdict_subtext": "Reliable reporting.",
            "neutral_summary": (
                "The article reports on a government housing policy.\n\n"
                "Evidence cited includes Statistics Canada data.\n\n"
                "Context: homelessness has risen 8% since 2020.\n\n"
                "The article does not include independent expert verification.\n\n"
                "This is a straightforward policy announcement with limited external sourcing."
            ),
        }

    def test_neutral_summary_stored_in_cache(self):
        """neutral_summary is stored in batch cache when AI returns it."""
        from gemini_client import prime_mega_cache, get_batch_result
        import gemini_client, hashlib

        with patch("gemini_client.call_gemini", return_value=self._make_fake_mega_with_summary()):
            prime_mega_cache("article text", "headline", "John Doe")

        cache_key = hashlib.md5(("article text"[:3000] + "headline").encode()).hexdigest()
        cached = gemini_client._batch_cache.get(cache_key)
        assert cached is not None
        assert "neutral_summary" in cached
        assert "housing policy" in cached["neutral_summary"]

    def test_neutral_summary_in_scorer_result(self):
        """scorer.run_all() passes neutral_summary through to the result dict."""
        import scorer, gemini_client, hashlib

        fake_mega = self._make_fake_mega_with_summary()
        cache_key = hashlib.md5((FAKE_ARTICLE["text"][:3000] + FAKE_ARTICLE["title"]).encode()).hexdigest()
        gemini_client._batch_cache[cache_key] = fake_mega

        with patch("gemini_client.call_gemini", return_value=fake_mega):
            result = scorer.run_all(FAKE_ARTICLE)

        assert "neutral_summary" in result
        assert len(result["neutral_summary"]) > 0

    def test_neutral_summary_empty_when_ai_fails(self):
        """When AI call fails, neutral_summary is empty string (not missing)."""
        import scorer, gemini_client
        gemini_client._batch_cache.clear()

        with patch("gemini_client.call_gemini", return_value=None):
            result = scorer.run_all(FAKE_ARTICLE)

        assert "neutral_summary" in result
        assert result["neutral_summary"] == ""

    def test_neutral_summary_has_multiple_paragraphs(self):
        """The summary contains paragraph breaks (\\n\\n separators)."""
        from gemini_client import prime_mega_cache, get_batch_result
        import gemini_client, hashlib

        with patch("gemini_client.call_gemini", return_value=self._make_fake_mega_with_summary()):
            prime_mega_cache("article text", "headline", "John Doe")

        cache_key = hashlib.md5(("article text"[:3000] + "headline").encode()).hexdigest()
        summary = gemini_client._batch_cache[cache_key]["neutral_summary"]
        paragraphs = [p for p in summary.split("\n\n") if p.strip()]
        assert len(paragraphs) >= 4

    def test_neutral_summary_missing_from_ai_response_gracefully_handled(self):
        """If AI returns valid JSON without neutral_summary, scorer still works."""
        import scorer, gemini_client, hashlib

        # Mega response without neutral_summary key
        fake_mega_no_summary = {
            "emotional": {"score": 85, "reason": "Neutral"},
            "author":    {"score": 75, "reason": "Named"},
            "content":   {"score": 80, "reason": "Factual"},
            "mdm":       {"classification": "Valid", "reason": "Accurate"},
            "factual":   {"core_claim": "Claim", "score": 80, "reason": "Confirmed"},
            "final_score": 82,
            "verdict_subtext": "Reliable.",
        }
        cache_key = hashlib.md5((FAKE_ARTICLE["text"][:3000] + FAKE_ARTICLE["title"]).encode()).hexdigest()
        gemini_client._batch_cache[cache_key] = fake_mega_no_summary

        with patch("gemini_client.call_gemini", return_value=fake_mega_no_summary):
            result = scorer.run_all(FAKE_ARTICLE)

        assert result["neutral_summary"] == ""
        assert result["final_score"] > 0  # Rest of analysis still works


# ═══════════════════════════════════════════════════════════════════════════════
# CRITERION 1 — Domain (rule-based, no Gemini)
# ═══════════════════════════════════════════════════════════════════════════════

class TestCriterion1Domain:
    def setup_method(self):
        from analyzers import criterion1_domain
        self.c1 = criterion1_domain

    def test_tld_gc_ca_scores_high(self):
        score, _ = self.c1._get_tld_score("canada.gc.ca")
        assert score >= 90

    def test_tld_xyz_scores_low(self):
        score, _ = self.c1._get_tld_score("fakenews.xyz")
        assert score <= 20

    def test_tld_com_scores_neutral(self):
        score, _ = self.c1._get_tld_score("example.com")
        assert 30 <= score <= 80

    def test_typosquatting_detected(self):
        score, reason = self.c1._get_typosquatting_score("cbcnews.ca")
        assert score < 50
        assert len(reason) > 0

    def test_real_outlets_are_not_called_mimics(self):
        for domain in ("montreal.ctvnews.ca", "ici.radio-canada.ca", "aircanada.com"):
            assert self.c1._get_typosquatting_score(domain)[0] >= 70, domain

    def test_pasted_text_has_no_website_score(self):
        assert self.c1.analyze("")["is_na"] is True

    def test_no_typosquatting_on_legit_domain(self):
        score, _ = self.c1._get_typosquatting_score("openai.com")
        assert score >= 70

    def test_contact_pages_present(self):
        html = '<a href="/about">About</a><a href="/contact">Contact</a><a href="/privacy">Privacy</a>'
        score, _ = self.c1._get_contact_score(html)
        assert score >= 70

    def test_contact_pages_missing(self):
        score, _ = self.c1._get_contact_score("<html><body>nothing</body></html>")
        assert score < 50

    def test_analyze_returns_score_and_reason(self):
        with patch("analyzers.criterion1_domain._get_domain_age_score", return_value=(70, "ok")):
            result = self.c1.analyze("cbc.ca", "")
        assert "score" in result
        assert "reason" in result
        assert 0 <= result["score"] <= 100


# ═══════════════════════════════════════════════════════════════════════════════
# CRITERION 2 — Emotional (rule-based parts)
# ═══════════════════════════════════════════════════════════════════════════════

class TestCriterion2Emotional:
    def setup_method(self):
        from analyzers import criterion2_emotional
        self.c2 = criterion2_emotional

    def test_caps_heavy_scores_low(self):
        score, _ = self.c2._score_caps_ratio("THE GOVERNMENT IS HIDING TRUTH FROM ALL CITIZENS NOW")
        assert score < 50

    def test_caps_normal_scores_high(self):
        score, _ = self.c2._score_caps_ratio("The government announced a new policy today.")
        assert score >= 70

    def test_exclamation_heavy_scores_low(self):
        score, _ = self.c2._score_exclamation_density("This is SHOCKING!!! You won't believe it!!! Share now!!!")
        assert score < 50

    def test_exclamation_none_scores_high(self):
        score, _ = self.c2._score_exclamation_density("The prime minister announced a new fiscal policy.")
        assert score >= 80

    def test_clickbait_detected(self):
        score, reason = self.c2._score_clickbait(
            "You won't believe what they're hiding", "shocking truth exposed"
        )
        assert score < 50

    def test_no_clickbait_scores_high(self):
        score, _ = self.c2._score_clickbait(
            "Federal budget released", "Government announces fiscal plan"
        )
        assert score >= 80

    def test_analyze_uses_batch_cache(self):
        """analyze() should use batch cache result, not call Gemini directly."""
        import gemini_client
        gemini_client._batch_cache.clear()

        fake_batch = {
            "emotional": {"score": 88, "reason": "Very neutral"},
            "author":    {"score": 70, "reason": "ok"},
            "content":   {"score": 70, "reason": "ok"},
            "mdm":       {"classification": "Valid", "reason": "ok"},
        }
        with patch("gemini_client.call_gemini", return_value=fake_batch):
            from gemini_client import prime_batch_cache
            prime_batch_cache(FAKE_ARTICLE["text"], FAKE_ARTICLE["title"], "Jane Doe")

        with patch("gemini_client.call_gemini") as mock_direct:
            result = self.c2.analyze(FAKE_ARTICLE)

        mock_direct.assert_not_called()  # Should read from cache, not call Gemini
        assert "score" in result


# ═══════════════════════════════════════════════════════════════════════════════
# CRITERION 4 — Author (rule-based parts)
# ═══════════════════════════════════════════════════════════════════════════════

class TestCriterion4Author:
    def setup_method(self):
        from analyzers import criterion4_author
        self.c4 = criterion4_author

    def test_named_author_scores_high(self):
        score, _ = self.c4._score_byline(["Jane Doe"])
        assert score >= 80

    def test_no_author_scores_low(self):
        score, _ = self.c4._score_byline([])
        assert score <= 20

    def test_generic_byline_scores_low(self):
        score, _ = self.c4._score_byline(["Staff"])
        assert score <= 30

    def test_citations_detected(self):
        score, _ = self.c4._score_source_citations(
            "According to Statistics Canada, the data shows research found. In a statement."
        )
        assert score >= 70

    def test_no_citations_scores_low(self):
        score, _ = self.c4._score_source_citations("This is just an opinion piece with no sources.")
        assert score <= 20


# ═══════════════════════════════════════════════════════════════════════════════
# CRITERION 5 — Content (rule-based parts)
# ═══════════════════════════════════════════════════════════════════════════════

class TestCriterion5Content:
    def setup_method(self):
        from analyzers import criterion5_content
        self.c5 = criterion5_content

    def test_marquee_scores_low(self):
        score, reason = self.c5._check_design_markers("<html><marquee>BREAKING</marquee></html>")
        assert score < 70
        assert "marquee" in reason.lower()

    def test_clean_html_scores_high(self):
        score, _ = self.c5._check_design_markers("<html><body><article><p>News</p></article></body></html>")
        assert score >= 70

    def test_empty_html_returns_neutral(self):
        score, _ = self.c5._check_design_markers("")
        assert score == 60

    def test_image_flag_detects_images(self):
        flag = self.c5._flag_images("<img src='a.jpg'/><img src='b.jpg'/>")
        assert "2" in flag and "image" in flag.lower()

    def test_image_flag_empty_on_no_images(self):
        flag = self.c5._flag_images("<html><body><p>no images</p></body></html>")
        assert flag == ""


# ═══════════════════════════════════════════════════════════════════════════════
# CRITERION 6 — MDM (cache path)
# ═══════════════════════════════════════════════════════════════════════════════

class TestCriterion6MDM:
    def setup_method(self):
        import gemini_client
        gemini_client._batch_cache.clear()
        from analyzers import criterion6_mdm
        self.c6 = criterion6_mdm

    def test_valid_classification_scores_100(self):
        assert self.c6.MDM_SCORES["Valid"] == 100

    def test_disinformation_scores_10(self):
        assert self.c6.MDM_SCORES["Disinformation"] == 10

    def test_analyze_uses_batch_cache(self):
        """analyze() should use batch cache, not call Gemini directly."""
        fake_batch = {
            "emotional": {"score": 70, "reason": "ok"},
            "author":    {"score": 70, "reason": "ok"},
            "content":   {"score": 70, "reason": "ok"},
            "mdm":       {"classification": "Disinformation", "reason": "clearly false"},
            "factual":   {"core_claim": "claim", "score": 20, "reason": "false"},
            "final_score": 15,
            "verdict_subtext": "Disinformation detected.",
        }
        with patch("gemini_client.call_gemini", return_value=fake_batch):
            from gemini_client import prime_batch_cache
            prime_batch_cache(FAKE_CLICKBAIT_ARTICLE["text"], FAKE_CLICKBAIT_ARTICLE["title"], "")

        with patch("gemini_client.call_gemini") as mock_direct:
            result = self.c6.analyze(FAKE_CLICKBAIT_ARTICLE)

        mock_direct.assert_not_called()
        assert result["classification"] == "Disinformation"
        assert result["score"] == 10

    def test_no_text_returns_unsustainable(self):
        result = self.c6.analyze({"text": "", "title": ""})
        assert result["classification"] == "Unsustainable"
        assert result["score"] == 50


# ═══════════════════════════════════════════════════════════════════════════════
# SCORER — weighted math and trusted source boost
# ═══════════════════════════════════════════════════════════════════════════════

class TestScorer:
    def setup_method(self):
        import scorer
        self.scorer = scorer

    def test_weights_sum_to_one(self):
        total = sum(self.scorer.WEIGHTS.values())
        assert abs(total - 1.0) < 1e-9

    def test_trusted_domain_detection(self):
        assert self.scorer._is_trusted("cbc.ca") is True
        assert self.scorer._is_trusted("www.canada.ca") is True
        assert self.scorer._is_trusted("fakenews.xyz") is False
        assert self.scorer._is_trusted("theglobeandmail.com") is True

    def test_trusted_source_boost_author(self):
        results = {
            "domain":    {"score": 90, "reason": "ok"},
            "emotional": {"score": 50, "reason": "ok"},
            "factual":   {"score": 80, "reason": "ok", "core_claim": ""},
            "author":    {"score": 20, "reason": "no byline"},
            "content":   {"score": 50, "reason": "ok"},
            "mdm":       {"score": 50, "reason": "ok", "classification": "Unsustainable"},
        }
        boosted = self.scorer._apply_trusted_source_boost(results, "cbc.ca")
        assert boosted["author"]["score"] >= 70

    def test_trusted_source_boost_mdm(self):
        results = {
            "domain":    {"score": 90, "reason": "ok"},
            "emotional": {"score": 50, "reason": "ok"},
            "factual":   {"score": 80, "reason": "ok", "core_claim": ""},
            "author":    {"score": 80, "reason": "ok"},
            "content":   {"score": 50, "reason": "ok"},
            "mdm":       {"score": 50, "reason": "ok", "classification": "Unsustainable"},
        }
        boosted = self.scorer._apply_trusted_source_boost(results, "canada.ca")
        assert boosted["mdm"]["classification"] == "Valid"
        assert boosted["mdm"]["score"] >= 85

    def test_no_boost_for_unknown_domain(self):
        results = {
            "domain":    {"score": 90, "reason": "ok"},
            "emotional": {"score": 50, "reason": "ok"},
            "factual":   {"score": 80, "reason": "ok", "core_claim": ""},
            "author":    {"score": 20, "reason": "no byline"},
            "content":   {"score": 50, "reason": "ok"},
            "mdm":       {"score": 50, "reason": "ok", "classification": "Unsustainable"},
        }
        boosted = self.scorer._apply_trusted_source_boost(results, "fakenews.xyz")
        assert boosted["author"]["score"] == 20  # Not boosted

    def test_weighted_score_calculation(self):
        """Verify weighted math is correct."""
        results = {
            "domain":    {"score": 100},
            "emotional": {"score": 100},
            "factual":   {"score": 100},
            "author":    {"score": 100},
            "content":   {"score": 100},
            "mdm":       {"score": 100},
        }
        score = sum(results[k]["score"] * self.scorer.WEIGHTS[k] for k in self.scorer.WEIGHTS)
        assert int(round(score)) == 100

    def test_run_criterion_safely_handles_exception(self):
        def bad_func():
            raise ValueError("simulated crash")

        result = self.scorer._run_criterion_safely("test", bad_func)
        assert result["score"] == 50
        assert result.get("error") is True


# ═══════════════════════════════════════════════════════════════════════════════
# FLASK ROUTES — input validation (no real Gemini/ElevenLabs calls)
# ═══════════════════════════════════════════════════════════════════════════════

class TestFlaskRoutes:
    def setup_method(self):
        # Mock heavy dependencies before importing app
        with patch.dict("sys.modules", {
            "backboard_client": MagicMock(orchestrator=MagicMock(run=MagicMock(return_value=None))),
        }):
            import app as flask_app
            flask_app.app.config["TESTING"] = True
            self.client = flask_app.app.test_client()
            self.app = flask_app

    def test_homepage_returns_200(self):
        resp = self.client.get("/")
        assert resp.status_code == 200

    def test_analyze_missing_body_returns_error(self):
        # Empty body causes Flask to fail JSON parsing → 400 or 500 depending on version
        resp = self.client.post("/analyze",
                                data="",
                                content_type="application/json")
        assert resp.status_code in (400, 500)

    def test_analyze_empty_input_returns_400(self):
        resp = self.client.post("/analyze",
                                data=json.dumps({"mode": "url", "input": "   "}),
                                content_type="application/json")
        assert resp.status_code == 400

    def test_old_public_routes_are_gone(self):
        """/history showed everyone's articles and /explain spent voice credits."""
        assert self.client.get("/history").status_code == 404
        assert self.client.post("/explain", json={}).status_code == 404

    def test_analyze_bad_link_explains_itself(self):
        resp = self.client.post("/analyze", json={"mode": "url", "input": "http://127.0.0.1/"})
        assert resp.status_code == 422
        assert "public websites" in resp.get_json()["error"]

    def test_analyze_error_details_stay_private(self):
        with patch.object(self.app.scraper, "scrape_url", side_effect=RuntimeError("secret path")):
            resp = self.client.post("/analyze", json={"mode": "url", "input": "https://cbc.ca/x"})
        assert resp.status_code == 500
        assert "secret" not in resp.get_json()["error"]

    def test_speak_no_key_returns_503(self):
        original = self.app.ELEVENLABS_API_KEY
        self.app.ELEVENLABS_API_KEY = None
        resp = self.client.post("/speak",
                                data=json.dumps({"text": "hello"}),
                                content_type="application/json")
        self.app.ELEVENLABS_API_KEY = original
        assert resp.status_code == 503

    def test_speak_summary_text_no_key_returns_503(self):
        """Summary TTS uses the same /speak route — 503 without API key."""
        original = self.app.ELEVENLABS_API_KEY
        self.app.ELEVENLABS_API_KEY = None
        summary_text = (
            "Israel struck fuel storage facilities in Tehran on Thursday.\n\n"
            "The Israeli military confirmed the strikes via official statement.\n\n"
            "Iranian President Pezeshkian condemned the attacks."
        )
        resp = self.client.post("/speak",
                                data=json.dumps({"text": summary_text}),
                                content_type="application/json")
        self.app.ELEVENLABS_API_KEY = original
        assert resp.status_code == 503

    def test_speak_empty_text_handled(self):
        """Empty text to /speak returns 400 or 503 (not 500 crash)."""
        original = self.app.ELEVENLABS_API_KEY
        self.app.ELEVENLABS_API_KEY = None
        resp = self.client.post("/speak",
                                data=json.dumps({"text": ""}),
                                content_type="application/json")
        self.app.ELEVENLABS_API_KEY = original
        assert resp.status_code in (400, 503)

    def test_speak_accepts_long_summary_text(self):
        """Long summary text (multi-paragraph) doesn't cause /speak to error before TTS."""
        original = self.app.ELEVENLABS_API_KEY
        self.app.ELEVENLABS_API_KEY = None
        long_text = "Para. " * 200  # ~1200 chars — typical summary length
        resp = self.client.post("/speak",
                                data=json.dumps({"text": long_text}),
                                content_type="application/json")
        self.app.ELEVENLABS_API_KEY = original
        # Without key → 503. The point is it doesn't 500 before even hitting ElevenLabs.
        assert resp.status_code == 503


# ═══════════════════════════════════════════════════════════════════════════════
# SCORE CONSISTENCY — weighted math always wins over AI final_score
# ═══════════════════════════════════════════════════════════════════════════════

class TestScoreConsistency:
    """Verify that the final score always comes from weighted math, not AI."""

    def setup_method(self):
        import gemini_client
        gemini_client._batch_cache.clear()

    def _make_mega_with_bad_final_score(self):
        """Simulates what Groq did: criteria average ~83 but final_score=58."""
        return {
            "emotional": {"score": 82, "reason": "Neutral tone"},
            "author":    {"score": 90, "reason": "Named journalist"},
            "content":   {"score": 72, "reason": "Factual content"},
            "mdm":       {"classification": "Valid", "reason": "Accurate reporting"},
            "factual":   {"core_claim": "Israel struck fuel storage in Tehran", "score": 76, "reason": "AP confirmed"},
            "final_score": 58,  # Groq's inconsistent value — should be ignored
            "verdict_subtext": "Reliable war reporting.",
            "neutral_summary": "Para1.\n\nPara2.\n\nPara3.\n\nPara4.\n\nPara5.",
        }

    def test_scorer_ignores_ai_final_score(self):
        """scorer.run_all() uses weighted math, not the AI's final_score field."""
        import scorer, gemini_client, hashlib

        fake_mega = self._make_mega_with_bad_final_score()
        cache_key = hashlib.md5((FAKE_ARTICLE["text"][:3000] + FAKE_ARTICLE["title"]).encode()).hexdigest()
        gemini_client._batch_cache[cache_key] = fake_mega

        with patch("gemini_client.call_gemini", return_value=fake_mega):
            result = scorer.run_all(FAKE_ARTICLE)

        assert result["final_score"] != 58

    def test_mdm_classification_uses_post_boost_value(self):
        """mdm_classification shows the trusted-source boost, not the raw AI value."""
        import scorer

        fake_mega = self._make_mega_with_bad_final_score()
        fake_mega["mdm"]["classification"] = "Misinformation"
        with patch("gemini_client.call_gemini", return_value=fake_mega):
            result = scorer.run_all(FAKE_ARTICLE)

        assert result["mdm_classification"] == "Valid"

    def test_na_checks_are_left_out_of_the_score(self):
        import scorer
        results = {k: {"score": 80} for k in scorer.WEIGHTS}
        results["author"] = {"score": 50, "is_na": True}
        results["domain"] = {"score": 50, "is_na": True}
        assert scorer._weighted_score(results) == 80

    def test_boosted_author_is_not_shown_as_na(self):
        import scorer
        results = {k: {"score": 80, "reason": ""} for k in scorer.WEIGHTS}
        results["author"] = {"score": 50, "reason": "", "is_na": True}
        assert not scorer._apply_trusted_source_boost(results, "cbc.ca")["author"]["is_na"]


# ═══════════════════════════════════════════════════════════════════════════════
# WHEN THE AI IS DOWN — this is what broke the live site in 2026
# ═══════════════════════════════════════════════════════════════════════════════

class TestAIFallback:
    def setup_method(self):
        import gemini_client
        gemini_client._batch_cache.clear()

    def test_retired_model_moves_on_to_the_next_provider(self):
        import gemini_client as ai
        with patch.object(ai, "_clients", ["a", "b"]), \
             patch.object(ai, "_groq_client", object()), \
             patch.object(ai, "_ask_gemini", side_effect=Exception("404 NOT_FOUND")) as gemini, \
             patch.object(ai, "_ask_groq", return_value='{"ok": true}'):
            assert ai.call_gemini("hi") == {"ok": True}
            assert gemini.call_count == 2

    def test_each_attempt_uses_its_own_key(self):
        import gemini_client as ai
        with patch.object(ai, "_clients", ["a", "b"]), \
             patch.object(ai, "_ask_gemini", side_effect=[Exception("429"), '{"ok": true}']) as gemini:
            assert ai.call_gemini("hi") == {"ok": True}
            assert [c.args[0] for c in gemini.call_args_list] == ["a", "b"]

    def test_cut_off_json_moves_on(self):
        import gemini_client as ai
        with patch.object(ai, "_clients", ["a", "b"]), \
             patch.object(ai, "_ask_gemini", side_effect=['{"ok": tr', '{"ok": true}']):
            assert ai.call_gemini("hi") == {"ok": True}

    def test_no_verdict_when_every_provider_fails(self):
        import scorer
        with patch("gemini_client.call_gemini", return_value=None) as call:
            result = scorer.run_all(FAKE_ARTICLE)
        assert call.call_count == 1
        assert result["ai_available"] is False
        assert result["verdict"] == "Couldn't Finish"
        checks = {c["key"]: c for c in result["criteria"]}
        assert checks["factual"]["is_na"] and checks["mdm"]["is_na"]

    def test_failed_results_are_not_remembered(self):
        from backboard_client import BackboardOrchestrator
        orch = BackboardOrchestrator()
        article = dict(FAKE_ARTICLE, url="")
        with patch("scorer.run_all", return_value={"ai_available": False}) as run:
            orch.run(article)
            orch.run(article)
        assert run.call_count == 2

    def test_good_results_are_remembered(self):
        from backboard_client import BackboardOrchestrator
        orch = BackboardOrchestrator()
        article = dict(FAKE_ARTICLE, url="")
        with patch("scorer.run_all", return_value={"ai_available": True}) as run:
            assert "from_cache" not in orch.run(article)
            assert orch.run(article)["from_cache"] is True
        assert run.call_count == 1

    def test_backboard_agents_are_reused(self):
        import asyncio
        from unittest.mock import AsyncMock
        from backboard_client import AGENTS, BackboardOrchestrator
        existing = []
        for i, name in enumerate(AGENTS):
            agent = MagicMock(assistant_id=i)
            agent.name = name
            existing.append(agent)
        client = MagicMock(list_assistants=AsyncMock(return_value=existing),
                           create_assistant=AsyncMock())
        ids = asyncio.run(BackboardOrchestrator()._find_agents(client))
        assert set(ids) == set(AGENTS)
        client.create_assistant.assert_not_called()


# ═══════════════════════════════════════════════════════════════════════════════
# SCRAPER
# ═══════════════════════════════════════════════════════════════════════════════

class TestScraper:
    def test_private_addresses_are_blocked(self):
        import scraper
        for link in ("http://127.0.0.1/", "http://localhost:5001/", "http://192.168.1.1/",
                     "http://169.254.169.254/latest/meta-data", "http://[::1]/",
                     "file:///etc/passwd", "ftp://example.com/", "nonsense"):
            try:
                scraper._check_link(link)
            except scraper.BadLink:
                continue
            raise AssertionError(f"{link} was allowed")

    def test_redirect_to_a_private_address_is_blocked(self):
        import scraper
        redirect = MagicMock(is_redirect=True, headers={"Location": "http://127.0.0.1/"})
        redirect.__enter__.return_value = redirect
        public = [(2, 1, 6, "", ("93.184.216.34", 0))]
        real = scraper.socket.getaddrinfo
        lookup = lambda host, port: public if host == "example.com" else real(host, port)
        with patch("scraper.requests.get", return_value=redirect) as get, \
             patch("scraper.socket.getaddrinfo", side_effect=lookup):
            try:
                scraper.fetch("https://example.com/")
            except scraper.BadLink:
                pass
            else:
                raise AssertionError("followed a redirect to a private address")
        assert get.call_count == 1

    def test_blocked_page_is_not_scored(self):
        import scraper
        with patch("scraper.fetch", return_value=("https://a.com/x", 403, "<p>Access Denied</p>")):
            try:
                scraper.scrape_url("https://a.com/x")
            except scraper.BadLink as e:
                assert "pasting" in str(e)
            else:
                raise AssertionError("scored an error page")

    def test_domain_ignores_tricks(self):
        from scraper import get_domain
        assert get_domain("https://www.CBC.ca/news") == "cbc.ca"
        assert get_domain("https://cbc.ca@evil.com/news") == "evil.com"
        assert get_domain("https://cbc.ca:8080/") == "cbc.ca"

    def test_author_names_are_cleaned_up(self):
        import scraper
        from bs4 import BeautifulSoup
        soup = BeautifulSoup('<meta name="author" content="By Ann Lee and Bo Roy">', "html.parser")
        assert scraper._authors_from_html(soup) == ["Ann Lee", "Bo Roy"]


# ═══════════════════════════════════════════════════════════════════════════════
# INTEGRATION TESTS — live Groq API (skipped if no key)
# ═══════════════════════════════════════════════════════════════════════════════

import pytest

@pytest.mark.integration
class TestGroqIntegration:
    """
    Live integration tests against the Groq API.
    Run with: python -m pytest tests/ -m integration -v
    Skipped automatically if GROQ_API_KEY is not set.
    """

    @pytest.fixture(autouse=True)
    def require_groq(self):
        import os
        from dotenv import load_dotenv
        load_dotenv()
        if not os.getenv("GROQ_API_KEY"):
            pytest.skip("GROQ_API_KEY not set")

    def setup_method(self):
        import gemini_client
        gemini_client._batch_cache.clear()
        self._orig_clients = gemini_client._clients[:]
        gemini_client._clients = []  # Force Groq path

        # Groq's free plan only fits about one article a minute
        self._orig_ask = ask = gemini_client._ask_groq

        def ask_or_skip(prompt):
            try:
                return ask(prompt)
            except Exception as e:
                if "429" in str(e):
                    pytest.skip("Groq rate limit reached")
                raise

        gemini_client._ask_groq = ask_or_skip

    def teardown_method(self):
        import gemini_client
        gemini_client._clients = self._orig_clients
        gemini_client._ask_groq = self._orig_ask

    def test_groq_returns_valid_json(self):
        """Groq responds to a simple JSON prompt."""
        import gemini_client
        result = gemini_client.call_gemini(
            'Return JSON with key "ok" set to true: {"ok": true}'
        )
        assert result is not None
        assert result.get("ok") is True

    def test_groq_mega_cache_primes_successfully(self):
        """prime_mega_cache() populates all required keys via Groq."""
        from gemini_client import prime_mega_cache, get_batch_result
        success = prime_mega_cache(FAKE_ARTICLE["text"], FAKE_ARTICLE["title"], "Jane Doe")
        assert success is True
        assert get_batch_result(FAKE_ARTICLE["text"], FAKE_ARTICLE["title"], "emotional") is not None
        assert get_batch_result(FAKE_ARTICLE["text"], FAKE_ARTICLE["title"], "factual") is not None

    def test_groq_neutral_summary_generated(self):
        """Groq writes a neutral summary."""
        import gemini_client, hashlib
        from gemini_client import prime_mega_cache

        prime_mega_cache(FAKE_ARTICLE["text"], FAKE_ARTICLE["title"], "Jane Doe")
        key = hashlib.md5((FAKE_ARTICLE["text"][:3000] + FAKE_ARTICLE["title"]).encode()).hexdigest()
        root = gemini_client._batch_cache.get(key)

        assert root is not None
        summary = root.get("neutral_summary", "")
        assert len(summary) > 100

    def test_groq_mdm_valid_for_credible_source(self):
        """Groq classifies a clear government article as Valid or Unsustainable."""
        import gemini_client, hashlib
        from gemini_client import prime_mega_cache

        gov_article = dict(
            FAKE_ARTICLE,
            title="Statistics Canada releases 2024 population census data",
            text=(
                "Statistics Canada today published the 2024 national census results. "
                "Canada's population grew to 42.1 million, up 5.4% since 2021. "
                "The census was conducted online and by mail between May and August 2024. "
                "Chief Statistician Anil Arora said response rates were the highest in two decades."
            ),
        )
        prime_mega_cache(gov_article["text"], gov_article["title"], "Stats Canada")
        key = hashlib.md5((gov_article["text"][:3000] + gov_article["title"]).encode()).hexdigest()
        root = gemini_client._batch_cache.get(key)
        assert root.get("mdm", {}).get("classification") in ("Valid", "Unsustainable")

    def test_groq_emotional_high_for_neutral_article(self):
        """Neutral government-style article scores 60+ on emotional."""
        import gemini_client, hashlib
        from gemini_client import prime_mega_cache

        prime_mega_cache(FAKE_ARTICLE["text"], FAKE_ARTICLE["title"], "Jane Doe")
        key = hashlib.md5((FAKE_ARTICLE["text"][:3000] + FAKE_ARTICLE["title"]).encode()).hexdigest()
        root = gemini_client._batch_cache.get(key)
        assert root.get("emotional", {}).get("score", 0) >= 60

    def test_groq_emotional_low_for_clickbait(self):
        """Clickbait article scores below 60 on emotional."""
        import gemini_client, hashlib
        from gemini_client import prime_mega_cache

        prime_mega_cache(
            FAKE_CLICKBAIT_ARTICLE["text"],
            FAKE_CLICKBAIT_ARTICLE["title"], ""
        )
        key = hashlib.md5((FAKE_CLICKBAIT_ARTICLE["text"][:3000] + FAKE_CLICKBAIT_ARTICLE["title"]).encode()).hexdigest()
        root = gemini_client._batch_cache.get(key)
        assert root.get("emotional", {}).get("score", 100) < 60


# ═══════════════════════════════════════════════════════════════════════════════
# FRONTEND HTML STRUCTURE — static analysis of rendered HTML
# ═══════════════════════════════════════════════════════════════════════════════

class TestFrontendHTML:
    """
    Parses the HTML returned by GET / and verifies the element structure
    that script.js depends on.  Fast, no real API calls needed.
    """

    def setup_method(self):
        from unittest.mock import patch, MagicMock
        with patch.dict("sys.modules", {
            "backboard_client": MagicMock(
                orchestrator=MagicMock(run=MagicMock(return_value=None))
            ),
        }):
            import app as flask_app
            flask_app.app.config["TESTING"] = True
            self.client = flask_app.app.test_client()

        resp = self.client.get("/")
        assert resp.status_code == 200
        from bs4 import BeautifulSoup
        self.soup = BeautifulSoup(resp.data, "html.parser")

    def test_landing_section_present(self):
        """Landing section must exist as the default visible section."""
        assert self.soup.find(id="landing-section") is not None

    def test_input_section_starts_hidden(self):
        """Analyzer input section must be hidden until the user navigates to it."""
        section = self.soup.find(id="input-section")
        assert section is not None
        style = section.get("style", "")
        assert "display:none" in style.replace(" ", "")

    def test_loading_section_starts_hidden(self):
        section = self.soup.find(id="loading-section")
        assert section is not None
        style = section.get("style", "")
        assert "display:none" in style.replace(" ", "")

    def test_results_section_starts_hidden(self):
        section = self.soup.find(id="results-section")
        assert section is not None
        style = section.get("style", "")
        assert "display:none" in style.replace(" ", "")

    def test_required_element_ids_present(self):
        """All IDs that script.js references must exist in the rendered HTML."""
        required_ids = [
            "verdict-banner", "result-verdict-title", "result-score",
            "result-mdm-badge", "result-verdict-subtext",
            "criteria-list", "neutral-summary-section", "neutral-summary-body",
            "cache-badge", "core-claim-section", "core-claim-text",
            "url-input", "text-input", "analyze-btn",
            "tab-url", "tab-text", "input-url-wrapper", "input-text-wrapper",
            "speak-btn", "stop-btn",
            "summary-speak-btn", "summary-stop-btn", "summary-toggle-btn",
            "lc-domain", "lc-emotional", "lc-factual",
            "lc-author", "lc-content", "lc-mdm",
            "loading-checklist", "history-container", "history-list",
            "result-article-title",
        ]
        missing = [id_ for id_ in required_ids if self.soup.find(id=id_) is None]
        assert missing == [], f"Missing element IDs: {missing}"

    def test_onclick_functions_defined_in_script(self):
        """Every function referenced in an onclick= attribute must be defined in script.js."""
        import re
        # Collect all onclick values from the HTML
        onclick_values = [
            tag.get("onclick", "")
            for tag in self.soup.find_all(True)
            if tag.get("onclick")
        ]
        # Extract bare function names like foo() or foo('bar')
        called = set()
        for v in onclick_values:
            match = re.match(r"([a-zA-Z_]\w*)\s*\(", v)
            if match:
                called.add(match.group(1))

        # Read script.js and find all top-level function definitions (sync + async)
        script_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "static", "script.js"
        )
        with open(script_path, encoding="utf-8") as f:
            script_src = f.read()
        defined = set(re.findall(r"^(?:async\s+)?function\s+(\w+)\s*\(", script_src, re.MULTILINE))

        missing = called - defined
        assert missing == set(), f"onclick functions not defined in script.js: {missing}"


# ═══════════════════════════════════════════════════════════════════════════════
# FRONTEND CSS — static analysis of style.css
# ═══════════════════════════════════════════════════════════════════════════════

class TestFrontendCSS:
    """
    Reads style.css as plain text and verifies design-system invariants.
    """

    def setup_method(self):
        import re
        css_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "static", "style.css"
        )
        with open(css_path, encoding="utf-8") as f:
            self.css = f.read()
        self.re = re

    def _root_vars(self):
        """Return the set of CSS variable names defined inside :root { ... }."""
        m = self.re.search(r":root\s*\{([^}]+)\}", self.css)
        if not m:
            return set()
        return set(self.re.findall(r"(--.+?):", m.group(1)))

    def test_no_undefined_css_variables(self):
        """Every var(--foo) used in style.css must be declared in :root.
        Exception: single-letter properties like --w are inline element parameters
        set via style="" attributes, not :root declarations."""
        used = set(self.re.findall(r"var\((--[\w-]+)", self.css))
        defined = self._root_vars()
        # Exclude single-character inline parameters (e.g. --w used as animation target)
        inline_params = {v for v in used if len(v) <= 3}
        undefined = (used - defined) - inline_params
        assert undefined == set(), f"CSS variables used but never defined in :root: {undefined}"

    def test_bg_light_not_referenced(self):
        """Bug #1: --bg-light was undefined; confirm it is no longer referenced."""
        assert "--bg-light" not in self.css

    def test_text_heading_not_referenced(self):
        """Bug #1: --text-heading was undefined; confirm it is no longer referenced."""
        assert "--text-heading" not in self.css

    def test_demo_bars_have_staggered_delays(self):
        """Bug #2: demo card bars must have 4 distinct staggered animation-delay values."""
        delays = self.re.findall(
            r"lp-demo-bar-row:nth-child\(\d\).*?animation-delay:\s*([\d.]+s)",
            self.css, self.re.DOTALL
        )
        assert len(delays) == 4, f"Expected 4 staggered bar delays, found: {delays}"
        # All four delays must be different
        assert len(set(delays)) == 4, f"Bar delays are not all distinct: {delays}"

    def test_progress_fill_transition_under_one_second(self):
        """Bug #3: progress-fill transition must be < 1s so results don't feel laggy."""
        m = self.re.search(r"\.progress-fill\s*\{[^}]*transition:[^;]*?([\d.]+)s", self.css)
        assert m is not None, "Could not find .progress-fill transition duration"
        duration = float(m.group(1))
        assert duration < 1.0, f"progress-fill transition is {duration}s — should be < 1s"
