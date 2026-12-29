"""
criterion3_factual.py — Factual Verifiability & Cross-Source Consistency
=========================================================================
WEIGHT: 25% of the final score (THE HIGHEST — this is the most important)

WHAT IS THIS CRITERION?
This is the CORE of Verity — it checks whether the article's main claim
is actually TRUE. It extracts the main factual claim from the article,
then checks it against known facts.

Based on ITSAP.00.300 (Canadian Centre for Cyber Security):
  - "Use a fact-checking site to verify the information hasn't been proven false"
  - "Ensure the information is up to date"
  - "Is it an extraordinary claim?"

WHAT IT CHECKS:
  1. The main claim, and whether it holds up (from the shared AI answer)
  2. Date/recency: is the article dated? Is it current?
"""

from datetime import datetime
from gemini_client import get_batch_result  # Our shared Gemini API connection


# ── SUB-CHECK: Date / Recency ─────────────────────────────────────────────
def _check_date_recency(publish_date: str) -> tuple:
    """
    Checks if the article has a publish date and how old it is.

    WHY DOES THIS MATTER?
    Articles WITHOUT dates are a red flag — legitimate news always dates
    their articles. Also, old articles being reshared as "new" is a common
    misinformation tactic.

    Returns (score 0-100, reason).
    """
    if not publish_date or publish_date in ("None", ""):
        return 25, "Article has no visible publish date -- undated content is a red flag"

    try:
        # Try to parse the date string into a datetime object
        date_str = str(publish_date).split("+")[0].split("Z")[0].strip()

        # Try multiple date formats since different sites format dates differently
        for fmt in ["%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S"]:
            try:
                pub_date = datetime.strptime(date_str[:19], fmt)
                break
            except ValueError:
                continue
        else:
            return 50, "Could not parse publish date -- date format unclear"

        # Calculate how old the article is
        age_days = (datetime.now() - pub_date).days

        if age_days < 0:
            return 30, "Publish date is in the future -- suspicious"
        elif age_days <= 7:
            return 90, f"Article is recent (published {age_days} days ago)"
        elif age_days <= 90:
            return 80, f"Article is relatively recent (published {age_days} days ago)"
        elif age_days <= 365:
            return 65, f"Article is {age_days} days old -- verify it is not reshared as new"
        else:
            years = age_days // 365
            return 40, f"Article is {years} year(s) old -- may be outdated"

    except Exception:
        return 50, "Could not determine article recency"


# ══════════════════════════════════════════════════════════════════════════════
# MAIN FUNCTION — called by scorer.py
# ══════════════════════════════════════════════════════════════════════════════
def analyze(article_data: dict) -> dict:
    """
    Runs all factual verifiability checks.

    Parameters:
        article_data: The dictionary from scraper.py

    Returns:
        {"score": 0-100, "reason": "explanation", "core_claim": "the extracted claim"}

    NOTE: We also return "core_claim" so the frontend can show the user
    WHAT specific claim was fact-checked. This is important for transparency.
    """
    title = article_data.get("title", "")
    text = article_data.get("text", "")
    publish_date = article_data.get("publish_date")

    if not text:
        return {"score": 40, "reason": "No article text available for fact verification", "core_claim": ""}

    cached = get_batch_result(text, title, "factual")
    if not cached or "score" not in cached:
        return {
            "score": 50,
            "reason": "The AI fact-check didn't run, so the main claim hasn't been checked.",
            "core_claim": "",
            "is_na": True,
            "badge_text": "Not checked",
        }

    score = max(0, min(100, int(cached["score"])))
    reason = cached.get("reason", "")

    # Pasted text never has a date, so only judge the date on real pages
    if article_data.get("url"):
        date_score, date_reason = _check_date_recency(str(publish_date) if publish_date else "")
        score = round(score * 0.70 + date_score * 0.30)
        if date_score < 30:
            reason = f"{date_reason}. {reason}"

    return {"score": score, "reason": reason, "core_claim": cached.get("core_claim", "")}
