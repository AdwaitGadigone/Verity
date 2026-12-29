"""
backboard_client.py — remembers analyses, using Backboard.io
=============================================================

scorer.py does the scoring. This file wraps it with:
  - a small cache, so the same article comes back instantly
  - Backboard agents that keep a memory of every article that was checked

Saving to Backboard happens in the background, so if it's slow or down
nobody waiting on a score will notice.
"""

import asyncio
import hashlib
import os
import tempfile
import threading

from dotenv import load_dotenv

import scorer

load_dotenv()
BACKBOARD_API_KEY = os.getenv("BACKBOARD_API_KEY", "").strip()
MAX_CACHED = 200

# ── ITSAP.00.300 Framework Summary (uploaded as RAG doc) ──────────────────────
ITSAP_SUMMARY = """Canadian Centre for Cyber Security — ITSAP.00.300
How to Identify Misinformation, Disinformation and Malinformation

KEY QUESTIONS TO ASK:
1. Does it provoke an emotional response? Fear, anger, outrage?
2. Does it contain clickbait or sensational headlines?
3. Can you verify the author and sources cited?
4. Use a fact-checking site to verify the information hasn't been proven false.
5. Ensure the information is up to date.
6. Is it an extraordinary claim? (These require extraordinary evidence)
7. Look for out-of-place design elements (unprofessional logos, animated GIFs)
8. Conduct a reverse image search to ensure images are not copied.

MDM FRAMEWORK DEFINITIONS:
- Valid: Factually correct, based on confirmable data, not misleading
- Misinformation: False information NOT intentionally designed to harm
- Malinformation: Based in truth but exaggerated or distorted to mislead
- Disinformation: Intentionally false, deliberately designed to manipulate
- Unsustainable: Cannot be confirmed or disproved based on available information

TRUSTED CANADIAN SOURCES:
- Government: canada.ca, gc.ca, cyber.gc.ca, statcan.gc.ca
- Public broadcasters: cbc.ca, radio-canada.ca
- Major outlets: theglobeandmail.com, thestar.com, nationalpost.com, macleans.ca
"""

# ── System prompts for Backboard agents (used for RAG + memory, not inference) ─
COORDINATOR_PROMPT = """You are the Coordinator for Verity, Canada's AI-powered news credibility detector.
You store and recall previously analyzed articles for semantic memory."""

ANALYSIS_PROMPT = """You are the Analysis Agent for Verity, a Canadian news credibility tool based on
the official ITSAP.00.300 framework from the Canadian Centre for Cyber Security.
You have access to the Media Bias Fact Check (MBFC) database and ITSAP.00.300 guidelines via documents."""

FACT_PROMPT = """You are the Fact-Checking Agent for Verity, a Canadian news credibility tool.
You verify claims against reputable Canadian sources (CBC, Globe and Mail, Reuters, AP)."""

JUDGE_PROMPT = """You are the Judge Agent for Verity, a Canadian news credibility tool based on ITSAP.00.300.
You remember domain reputations across sessions to improve consistency.
Scoring weights: Domain (20%) + Emotional (20%) + Factual (25%) + Author (15%) + Content (10%) + MDM (10%)"""


AGENTS = {
    "Verity Coordinator":    COORDINATOR_PROMPT,
    "Verity Analysis Agent": ANALYSIS_PROMPT,
    "Verity Fact Agent":     FACT_PROMPT,
    "Verity Judge Agent":    JUDGE_PROMPT,
}


class BackboardOrchestrator:
    def __init__(self):
        self._results: dict = {}   # article hash -> finished result
        self._agent_ids: dict = {}

    def run(self, article_data: dict) -> dict:
        """Scores an article, or returns the saved result if it was just checked."""
        source = article_data.get("url") or article_data.get("text", "")
        key = hashlib.md5(source.encode()).hexdigest()

        if key in self._results:
            return {**self._results[key], "from_cache": True}

        result = scorer.run_all(article_data)

        # Don't hold on to a result where the AI was down
        if result["ai_available"]:
            if len(self._results) >= MAX_CACHED:
                self._results.pop(next(iter(self._results)))
            self._results[key] = result
            # Only links get remembered. Pasted text could be anything.
            if BACKBOARD_API_KEY and article_data.get("url"):
                threading.Thread(target=self._remember, args=(article_data["url"], result),
                                 daemon=True).start()
        return dict(result)

    def _remember(self, url: str, result: dict) -> None:
        try:
            asyncio.run(self._save(url, result))
        except Exception as e:
            print(f"[Backboard] Couldn't save the memory: {e}")

    async def _save(self, url: str, result: dict) -> None:
        from backboard import BackboardClient
        client = BackboardClient(api_key=BACKBOARD_API_KEY)
        try:
            if not self._agent_ids:
                self._agent_ids = await self._find_agents(client)
            await client.add_memory(
                self._agent_ids["Verity Coordinator"],
                f"{url} scored {result['final_score']}/100 ({result['verdict']}, "
                f"{result['mdm_classification']}). {result['verdict_subtext']}",
            )
        finally:
            await client.aclose()

    async def _find_agents(self, client) -> dict:
        """Reuses the agents already on the account and only makes missing ones."""
        ids = {}
        for agent in await client.list_assistants():
            if agent.name in AGENTS:
                ids.setdefault(agent.name, agent.assistant_id)

        for name, prompt in AGENTS.items():
            if name not in ids:
                agent = await client.create_assistant(name=name, system_prompt=prompt)
                ids[name] = agent.assistant_id
                if name == "Verity Analysis Agent":
                    await self._upload_documents(client, agent.assistant_id)
        return ids

    async def _upload_documents(self, client, agent_id) -> None:
        """Gives the Analysis agent the outlet ratings and the ITSAP summary."""
        here = os.path.dirname(os.path.abspath(__file__))
        await client.upload_document_to_assistant(agent_id, os.path.join(here, "mbfc_data.json"))

        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "itsap_summary.txt")
            with open(path, "w", encoding="utf-8") as f:
                f.write(ITSAP_SUMMARY)
            await client.upload_document_to_assistant(agent_id, path)


orchestrator = BackboardOrchestrator()
