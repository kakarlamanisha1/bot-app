# backend/app.py
from flask import Flask, request, jsonify, session as flask_session
from flask_sqlalchemy import SQLAlchemy
from flask_cors import CORS
import os
from datetime import datetime
from openai import OpenAI
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__, static_folder=None)
CORS(app, origins=["https://bot-app-frontend.onrender.com"], supports_credentials=True)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "super-secret-key")

# Use DATABASE_URL if provided, otherwise default to local sqlite
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///chat.db")
app.config["SQLALCHEMY_DATABASE_URI"] = DATABASE_URL
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db = SQLAlchemy(app)

# Initialize OpenAI client
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
if not OPENAI_API_KEY:
    raise RuntimeError("Please set OPENAI_API_KEY in environment or .env")
openai_client = OpenAI(api_key=OPENAI_API_KEY)

# -------------------------
# Models
# -------------------------
class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(150), unique=True, nullable=False)
    password = db.Column(db.String(200), nullable=False)  # NOTE: hash in production

class ChatSession(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    messages = db.Column(db.JSON, nullable=False)  # a list of {"role":"user"/"assistant", "content": "..."}
    user = db.relationship("User", backref=db.backref("sessions", lazy=True))

# -------------------------
# Helpers
# -------------------------
def current_user_id():
    return flask_session.get("user_id")

# -------------------------
# Routes: Auth
# -------------------------
@app.route("/signup", methods=["POST"])
def signup():
    data = request.json or {}
    username = data.get("username", "").strip()
    password = data.get("password", "")
    if not username or not password:
        return jsonify({"error": "username and password are required"}), 400
    if User.query.filter_by(username=username).first():
        return jsonify({"error": "username already exists"}), 400
    user = User(username=username, password=password)
    db.session.add(user)
    db.session.commit()
    return jsonify({"message": "account created"}), 201

@app.route("/login", methods=["POST"])
def login():
    data = request.json or {}
    username = data.get("username", "").strip()
    password = data.get("password", "")
    user = User.query.filter_by(username=username, password=password).first()
    if not user:
        return jsonify({"error": "invalid credentials"}), 401
    flask_session["user_id"] = user.id
    return jsonify({"message": "logged in", "user": {"id": user.id, "username": user.username}})

@app.route("/logout", methods=["POST"])
def logout():
    flask_session.clear()
    return jsonify({"message": "logged out"})

# -------------------------
# Routes: Sessions & Chat
# -------------------------
@app.route("/sessions", methods=["GET"])
def list_sessions():
    uid = current_user_id()
    if not uid:
        return jsonify({"error": "unauthorized"}), 401
    sessions = ChatSession.query.filter_by(user_id=uid).order_by(ChatSession.created_at.desc()).all()
    result = []
    for s in sessions:
        result.append({
            "id": s.id,
            "title": s.title,
            "created_at": s.created_at.isoformat(),
            # don't include messages here to keep list light; front-end can request session details
        })
    return jsonify(result)

@app.route("/sessions/<int:sid>", methods=["GET"])
def get_session(sid):
    uid = current_user_id()
    if not uid:
        return jsonify({"error": "unauthorized"}), 401
    s = ChatSession.query.filter_by(id=sid, user_id=uid).first()
    if not s:
        return jsonify({"error": "session not found"}), 404
    return jsonify({
        "id": s.id,
        "title": s.title,
        "created_at": s.created_at.isoformat(),
        "messages": s.messages
    })

@app.route("/sessions/<int:sid>", methods=["DELETE"])
def delete_session(sid):
    uid = current_user_id()
    if not uid:
        return jsonify({"error": "unauthorized"}), 401
    s = ChatSession.query.filter_by(id=sid, user_id=uid).first()
    if not s:
        return jsonify({"error": "session not found"}), 404
    db.session.delete(s)
    db.session.commit()
    return jsonify({"message": "deleted"})

@app.route("/sessions/<int:sid>/rename", methods=["POST"])
def rename_session(sid):
    uid = current_user_id()
    if not uid:
        return jsonify({"error": "unauthorized"}), 401
    data = request.json or {}
    new_title = data.get("title", "").strip()
    if not new_title:
        return jsonify({"error": "title required"}), 400
    s = ChatSession.query.filter_by(id=sid, user_id=uid).first()
    if not s:
        return jsonify({"error": "session not found"}), 404
    s.title = new_title
    db.session.commit()
    return jsonify({"message": "renamed", "title": new_title})

@app.route("/chat", methods=["POST"])
def chat():
    """
    Request JSON:
    { "message": "hi", "session_id": 123 }  # session_id optional
    Response:
    { "session_id": 123, "reply": "..." }
    """
    uid = current_user_id()
    if not uid:
        return jsonify({"error": "unauthorized"}), 401

    data = request.json or {}
    user_msg = data.get("message", "").strip()
    session_id = data.get("session_id")

    if not user_msg:
        return jsonify({"error": "message required"}), 400

    # find or create session
    if session_id:
        sess = ChatSession.query.filter_by(id=session_id, user_id=uid).first()
        if not sess:
            return jsonify({"error": "session not found"}), 404
    else:
        title = f"Chat - {datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')}"
        sess = ChatSession(user_id=uid, title=title, messages=[])
        db.session.add(sess)
        db.session.commit()

    # append user's message
    msgs = sess.messages or []
    msgs.append({"role": "user", "content": user_msg})

    # Call OpenAI Chat Completions (gpt-4o-mini)
    try:
        response = openai_client.chat.completions.create(
            model="gpt-4o-mini",  # you selected model A
            messages=msgs
        )
        bot_reply = response.choices[0].message.content
    except Exception as e:
        # fallback error response
        bot_reply = f"Error from OpenAI: {str(e)}"

    msgs.append({"role": "assistant", "content": bot_reply})

    # update session messages
    sess.messages = msgs
    db.session.commit()

    return jsonify({"session_id": sess.id, "reply": bot_reply})

# -------------------------
# Init DB + run
# -------------------------
if __name__ == "__main__":
    with app.app_context():
        db.create_all()
    port = int(os.getenv("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=True)
