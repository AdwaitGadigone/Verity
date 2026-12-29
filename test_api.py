"""Checks that every AI key works. Run: python test_api.py"""

import gemini_client as ai

PROMPT = 'Return this JSON: {"ok": true}'


def check(name, ask):
    try:
        ask()
        print(f"{name}: works")
    except Exception as e:
        print(f"{name}: FAILED - {str(e)[:200]}")


if __name__ == "__main__":
    print(f"Gemini model: {ai.GEMINI_MODEL}\nGroq model: {ai.GROQ_MODEL}\n")
    for i, client in enumerate(ai._clients, 1):
        check(f"Gemini key {i}", lambda: ai._ask_gemini(client, PROMPT))
    if ai._groq_client:
        check("Groq", lambda: ai._ask_groq(PROMPT))
