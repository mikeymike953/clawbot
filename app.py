import os
import requests
from flask import Flask, request, jsonify, send_from_directory

import traffic

app = Flask(__name__)

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
BASE_URL = f"https://api.telegram.org/bot{TOKEN}"

# ---- Helper: Send message ----
def send_message(chat_id, text):
    url = f"{BASE_URL}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text
    }
    requests.post(url, json=payload)

# ---- Telegram Webhook Endpoint ----
@app.route("/telegram", methods=["POST"])
def telegram_webhook():
    data = request.get_json()

    if "message" in data:
        chat_id = data["message"]["chat"]["id"]
        text = data["message"].get("text", "")

        # Basic assistant logic
        if text.lower() == "ping":
            send_message(chat_id, "pong")
        elif text.lower().lstrip("/") in ("traffic", "commute", "commutes"):
            try:
                send_message(chat_id, traffic.text_summary())
            except Exception:
                send_message(chat_id, "Traffic data is unavailable right now. Try again in a minute.")
        else:
            send_message(chat_id, f"You said: {text}")

    return jsonify(success=True)

# ---- Live traffic app ----
@app.route("/")
def index():
    return send_from_directory("static", "index.html")


@app.route("/api/traffic")
def api_traffic():
    try:
        resp = jsonify(traffic.get_live())
    except Exception:
        return jsonify(error="Caltrans PeMS data is unavailable right now"), 503
    resp.headers["Cache-Control"] = "public, max-age=30"
    return resp


@app.route("/api/commutes")
def api_commutes():
    try:
        return jsonify(commutes=traffic.all_commutes())
    except Exception:
        return jsonify(error="Caltrans PeMS data is unavailable right now"), 503


def _point(arg):
    try:
        lat, lon = (float(x) for x in arg.split(","))
    except (AttributeError, ValueError):
        return None
    return (lat, lon) if 32.0 <= lat <= 42.5 and -125.0 <= lon <= -114.0 else None


@app.route("/api/geocode")
def api_geocode():
    try:
        return jsonify(results=traffic.geocode(request.args.get("q", "")))
    except Exception:
        return jsonify(error="Address search is unavailable right now"), 503


@app.route("/api/route")
def api_route():
    start, end = _point(request.args.get("from")), _point(request.args.get("to"))
    if not start or not end:
        return jsonify(error="Give from and to as lat,lon inside California"), 400
    try:
        return jsonify(traffic.plan_route(traffic.get_live(), start, end))
    except Exception:
        return jsonify(error="Caltrans PeMS data is unavailable right now"), 503


@app.route("/health")
def health():
    return jsonify(status="healthy")

# ---- Auto-register webhook on startup ----
# ---- Auto-register webhook on startup ----
def set_webhook():
    render_url = os.environ.get("RENDER_EXTERNAL_URL")
    if render_url and TOKEN:
        webhook_url = f"{render_url}/telegram"
        requests.get(f"{BASE_URL}/setWebhook", params={"url": webhook_url})

set_webhook()
