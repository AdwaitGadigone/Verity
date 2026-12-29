"""
app.py — Verity Flask Web Server (the main entry point)
=========================================================

WHAT IS FLASK?
Flask is a Python library that turns your Python script into a web server.
A web server is a program that listens for requests from web browsers and
sends back web pages (HTML) or data (JSON).

Think of it like this:
  1. You type http://localhost:5000 in your browser
  2. Your browser sends a request to Flask
  3. Flask runs a Python function and sends back HTML (the webpage)
  4. Your browser displays it

HOW FLASK WORKS (the basics):
  - @app.route("/") means "when someone visits the homepage, run this function"
  - @app.route("/analyze") means "when someone sends data to /analyze, run this function"
  - request.get_json() reads JSON data sent by the browser
  - jsonify() converts a Python dict into JSON to send back to the browser
  - render_template() sends an HTML file to the browser

WHAT IS A REST API?
When the browser sends a POST request to /analyze with article data, and
Flask sends back JSON with the analysis results — that's a REST API.
It's how the frontend (HTML/CSS/JS) talks to the backend (Python).

HOW TO RUN THIS:
  python app.py
  Then open http://localhost:5000 in your browser

ROUTES IN THIS APP:
  GET  /         → Shows the Verity homepage (index.html)
  POST /analyze  → Takes a URL or text, runs all 6 criteria, returns scores
  POST /speak    → Takes verdict text, returns audio from ElevenLabs
"""

import os

# Flask is the web framework — it's what makes Python serve web pages
# - Flask: the main class that creates the web server
# - request: lets us read data sent by the browser
# - jsonify: converts Python dicts to JSON responses
# - render_template: sends HTML files from the templates/ folder
# - Response: lets us send raw bytes (used for audio)
from flask import Flask, request, jsonify, render_template, Response

# python-dotenv reads API keys from our .env file
from dotenv import load_dotenv

# Our own files (these are the ones WE wrote):
import scraper   # scraper.py — extracts text from article URLs
from backboard_client import orchestrator  # runs the 6 checks and remembers results

# Load API keys from .env file
load_dotenv()
ELEVENLABS_API_KEY = os.getenv("ELEVENLABS_API_KEY")

MAX_SPEECH_CHARS = 5000   # every character read aloud costs credits
MAX_LINK_CHARS = 2000

# ── Create the Flask app ─────────────────────────────────────────────────────
# Flask(__name__) creates a new web server
# __name__ is a Python variable that tells Flask where to find our files
app = Flask(__name__)

# Nothing anyone sends us should be bigger than this
app.config["MAX_CONTENT_LENGTH"] = 512 * 1024


# ══════════════════════════════════════════════════════════════════════════════
# ROUTE 1: Homepage
# ══════════════════════════════════════════════════════════════════════════════
@app.route("/")
def index():
    """
    This function runs when someone visits http://localhost:5000/
    It sends back the index.html file from the templates/ folder.

    In Flask, HTML files MUST be in a folder called 'templates/' —
    that's where render_template() looks for them.
    """
    return render_template("index.html")


# ══════════════════════════════════════════════════════════════════════════════
# ROUTE 2: Analyze an article
# ══════════════════════════════════════════════════════════════════════════════
@app.route("/analyze", methods=["POST"])
def analyze():
    """
    This is the main analysis endpoint — the brain of Verity.

    HOW IT WORKS:
      1. The browser sends us JSON data: {"mode": "url", "input": "https://..."}
      2. We scrape the article or wrap the raw text
      3. We run all 6 criteria scorers (in parallel for speed)
      4. We send back JSON with the score, verdict, and breakdown

    methods=["POST"] means this route only accepts POST requests.
    (POST = sending data TO the server, GET = asking for data FROM the server)
    """
    try:
        # ── Read the data sent by the browser ─────────────────────────────
        # request.get_json() parses the JSON body from the browser's fetch() call
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "No data provided"}), 400

        mode = data.get("mode", "url")          # "url" or "text"
        user_input = str(data.get("input") or "").strip()  # the URL or article text

        if not user_input:
            return jsonify({"error": "No input provided"}), 400

        # ── Step 1: Get the article content ───────────────────────────────
        if mode == "url":
            # User pasted a URL → scrape the article from that website
            if len(user_input) > MAX_LINK_CHARS:
                return jsonify({"error": "That link is too long."}), 400
            if "://" not in user_input:
                user_input = "https://" + user_input
            article_data = scraper.scrape_url(user_input)
        else:
            # User pasted raw text → wrap it in the same format
            article_data = scraper.scrape_text(user_input)

        # If we couldn't get ANY text at all, tell the user
        if not article_data.get("text") and not article_data.get("title"):
            return jsonify({
                "error": "Could not extract content from the provided URL. "
                         "Try pasting the article text instead."
            }), 422  # 422 = "I understood your request but can't process it"

        # ── Step 2: Run the 6 checks ──────────────────────────────────────
        result = orchestrator.run(article_data)

        # Add some extra info for the frontend to display
        result["input_url"] = user_input if mode == "url" else ""
        result["article_title"] = article_data.get("title", "")

        # Send the result back to the browser as JSON
        # 200 = "OK, everything worked"
        return jsonify(result), 200

    except scraper.BadLink as e:
        return jsonify({"error": str(e)}), 422
    except Exception as e:
        # The details go to the log, not to the visitor
        print(f"[ERROR] /analyze: {e}")
        return jsonify({"error": "Something went wrong on our end. Please try again."}), 500


# ══════════════════════════════════════════════════════════════════════════════
# ROUTE 3: Text-to-speech (ElevenLabs)
# ══════════════════════════════════════════════════════════════════════════════
@app.route("/speak", methods=["POST"])
def speak():
    """
    This endpoint converts text to speech using ElevenLabs AI.

    HOW IT WORKS:
      1. The browser sends us JSON: {"text": "Verity analysis complete..."}
      2. We send that text to ElevenLabs' API
      3. ElevenLabs sends back audio (MP3 bytes)
      4. We send those audio bytes to the browser
      5. The browser plays the audio

    WHAT IS ELEVENLABS?
    ElevenLabs is an AI company that generates realistic human-sounding speech.
    We use it for the "Read Verdict Aloud" button — it reads the analysis
    results to the user in a natural voice.
    """
    if not ELEVENLABS_API_KEY:
        return jsonify({"error": "ElevenLabs API key not configured"}), 503

    try:
        data = request.get_json(silent=True)
        text = str(data.get("text") or "") if isinstance(data, dict) else ""
        text = text.strip()[:MAX_SPEECH_CHARS]

        if not text:
            return jsonify({"error": "No text provided"}), 400

        # Import the ElevenLabs SDK (their Python library)
        # We import it here instead of at the top because it's only used
        # for this one feature, and the app still works without it
        from elevenlabs import ElevenLabs

        # Create a connection to ElevenLabs using our API key
        client = ElevenLabs(api_key=ELEVENLABS_API_KEY)

        # Generate speech from text
        # - voice_id: "George" — a deep, authoritative voice that sounds
        #   professional for a fact-checking tool
        # - model_id: "eleven_multilingual_v2" — their best quality model
        # - output_format: MP3 audio at 44100 Hz, 128 kbps
        audio_generator = client.text_to_speech.convert(
            voice_id="JBFqnCBsd6RMkjVDRZzb",  # "George" voice
            text=text,
            model_id="eleven_multilingual_v2",
            output_format="mp3_44100_128",
        )

        # The generator gives us audio in chunks — join them into one blob
        # b"" is an empty bytes object, and b"".join() combines byte chunks
        audio_bytes = b"".join(audio_generator)

        # Send the MP3 audio back to the browser
        # Response() lets us send raw bytes with the right content type
        return Response(
            audio_bytes,
            mimetype="audio/mpeg",  # tells the browser "this is an MP3 file"
            headers={"Content-Disposition": "inline; filename=verdict.mp3"}
        )

    except Exception as e:
        print(f"[ERROR] /speak: {e}")
        return jsonify({"error": "The voice isn't working right now."}), 502


# ══════════════════════════════════════════════════════════════════════════════
# START THE SERVER
# ══════════════════════════════════════════════════════════════════════════════
if __name__ == "__main__":
    # __name__ == "__main__" means "only run this if you ran 'python app.py'"
    # (not if another file imported this file)

    print("=" * 60)
    print("Verity -- Canadian Misinformation Detection Tool")
    print("   Powered by Canadian Centre for Cyber Security (ITSAP.00.300)")
    print("   Running at: http://localhost:5001")
    print("=" * 60)

    # Set FLASK_DEBUG=1 to auto-restart whenever you save a file
    app.run(debug=os.getenv("FLASK_DEBUG") == "1", port=5001)
