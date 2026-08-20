"""
app.py

Flask backend for a reusable, domain-specific AI chatbot.

Routes:
    GET  /            -> serves the chat UI (templates/index.html)
    POST /api/chat     -> processes a chat message and returns a JSON reply

The chatbot's domain/purpose comes from chatbot_config.py.
Domain knowledge comes from Firebase Firestore (firebase_config.py).
Answers are generated with the Google GenAI SDK (Gemini).
"""

import os
import traceback

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from google import genai
from google.genai import types

import firebase_config
from chatbot_config import CHATBOT_TITLE, build_system_prompt

load_dotenv()

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")

MAX_HISTORY_MESSAGES = 20  # cap how much conversation history we forward
MAX_MESSAGE_LENGTH = 4000

app = Flask(__name__)

_gemini_client = None
if GEMINI_API_KEY:
    _gemini_client = genai.Client(api_key=GEMINI_API_KEY)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.route("/", methods=["GET"])
def index():
    return render_template("index.html", chatbot_title=CHATBOT_TITLE)


@app.route("/api/chat", methods=["POST"])
def chat():
    try:
        if _gemini_client is None:
            return jsonify({"reply": "Server configuration error: GEMINI_API_KEY is not set."}), 500

        payload = request.get_json(silent=True) or {}

        user_message = (payload.get("message") or "").strip()
        history = payload.get("history") or []

        if not user_message:
            return jsonify({"reply": "Please enter a message."}), 400

        if len(user_message) > MAX_MESSAGE_LENGTH:
            return jsonify({"reply": "Your message is too long. Please shorten it and try again."}), 400

        if not isinstance(history, list):
            history = []

        # Keep only the most recent N turns, and only well-formed entries.
        clean_history = []
        for turn in history[-MAX_HISTORY_MESSAGES:]:
            if not isinstance(turn, dict):
                continue
            role = turn.get("role")
            text = turn.get("text")
            if role in ("user", "assistant") and isinstance(text, str) and text.strip():
                clean_history.append({"role": role, "text": text.strip()[:MAX_MESSAGE_LENGTH]})

        # 1. Retrieve domain knowledge from Firestore (Firebase-first).
        knowledge_text, kb_error = firebase_config.fetch_knowledge_base_text()

        # 2. Assemble the full context for Gemini.
        system_prompt = build_system_prompt()

        kb_section = (
            f"# CURRENT KNOWLEDGE BASE (from Firestore)\n{knowledge_text}\n"
            if knowledge_text
            else "# CURRENT KNOWLEDGE BASE (from Firestore)\n(No knowledge base data is currently available.)\n"
        )
        if kb_error:
            kb_section += f"\n(Note: knowledge base retrieval issue: {kb_error})\n"

        contents = []
        for turn in clean_history:
            gemini_role = "user" if turn["role"] == "user" else "model"
            contents.append(
                types.Content(role=gemini_role, parts=[types.Part.from_text(text=turn["text"])])
            )
        contents.append(types.Content(role="user", parts=[types.Part.from_text(text=user_message)]))

        full_system_instruction = f"{system_prompt}\n\n{kb_section}"

        # 3. Call Gemini.
        response = _gemini_client.models.generate_content(
            model=GEMINI_MODEL,
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=full_system_instruction,
                temperature=0.4,
            ),
        )

        reply_text = (getattr(response, "text", None) or "").strip()
        if not reply_text:
            reply_text = "I'm sorry, I couldn't generate a response. Please try again."

        return jsonify({"reply": reply_text})

    except Exception:  # noqa: BLE001
        # Never leak stack traces or secrets to the client.
        app.logger.error("Error in /api/chat:\n%s", traceback.format_exc())
        return jsonify({"reply": "Something went wrong while processing your request. Please try again."}), 500


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
