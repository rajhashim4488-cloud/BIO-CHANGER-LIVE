import os
import sqlite3
import time
from flask import Flask, jsonify, request, send_from_directory

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = "/tmp/hsx_users.db" if os.path.exists("/tmp") else os.path.join(BASE_DIR, "hsx_users.db")
ADMIN_KEY = os.environ.get("HSX_ADMIN_KEY", "HSxMASTER786")
DEFAULT_BLOCK_MSG = "Apki limit puri ho gai ha. Jab tak admin allow nahi karega, web open nahi hogi."
ONLINE_WINDOW_SEC = 25

app = Flask(__name__, static_folder=BASE_DIR, static_url_path="")


def get_db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id TEXT PRIMARY KEY,
                uses_count INTEGER NOT NULL DEFAULT 0,
                max_limit INTEGER NOT NULL DEFAULT 0,
                blocked INTEGER NOT NULL DEFAULT 0,
                block_message TEXT NOT NULL DEFAULT '',
                first_seen INTEGER NOT NULL,
                last_seen INTEGER NOT NULL
            )
        """)
        conn.commit()


init_db()


@app.after_request
def add_cors_headers(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Admin-Key"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp


@app.route("/")
def serve_index():
    return send_from_directory(BASE_DIR, "index.html")


@app.route("/admin")
@app.route("/admin.html")
def serve_admin():
    return send_from_directory(BASE_DIR, "admin.html")


@app.route("/<path:filename>")
def serve_static_file(filename):
    full_path = os.path.join(BASE_DIR, filename)
    if os.path.isfile(full_path):
        return send_from_directory(BASE_DIR, filename)
    return send_from_directory(BASE_DIR, "index.html")


@app.route("/api/ping", methods=["POST", "OPTIONS"])
def api_ping():
    if request.method == "OPTIONS":
        return ("", 204)
    data = request.get_json(silent=True) or {}
    user_id = str(data.get("user_id", "")).strip()[:64]
    if not user_id:
        return jsonify({"error": "user_id required"}), 400

    now = int(time.time())
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            conn.execute(
                """
                INSERT INTO users (user_id, uses_count, max_limit, blocked, block_message, first_seen, last_seen)
                VALUES (?, 0, 0, 0, ?, ?, ?)
                """,
                (user_id, DEFAULT_BLOCK_MSG, now, now),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        else:
            conn.execute("UPDATE users SET last_seen = ? WHERE user_id = ?", (now, user_id))
            conn.commit()
            row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()

    return jsonify({
        "user_id": row["user_id"],
        "uses_count": row["uses_count"],
        "max_limit": row["max_limit"],
        "blocked": bool(row["blocked"]),
        "block_message": row["block_message"] or DEFAULT_BLOCK_MSG,
    })


@app.route("/api/use", methods=["POST", "OPTIONS"])
def api_use():
    if request.method == "OPTIONS":
        return ("", 204)
    data = request.get_json(silent=True) or {}
    user_id = str(data.get("user_id", "")).strip()[:64]
    if not user_id:
        return jsonify({"error": "user_id required"}), 400

    now = int(time.time())
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            conn.execute(
                """
                INSERT INTO users (user_id, uses_count, max_limit, blocked, block_message, first_seen, last_seen)
                VALUES (?, 0, 0, 0, ?, ?, ?)
                """,
                (user_id, DEFAULT_BLOCK_MSG, now, now),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()

        if row["blocked"]:
            conn.execute("UPDATE users SET last_seen = ? WHERE user_id = ?", (now, user_id))
            conn.commit()
            return jsonify({
                "allowed": False,
                "blocked": True,
                "uses_count": row["uses_count"],
                "max_limit": row["max_limit"],
                "block_message": row["block_message"] or DEFAULT_BLOCK_MSG,
            }), 403

        new_uses = int(row["uses_count"]) + 1
        max_limit = int(row["max_limit"])
        should_block = 1 if (max_limit > 0 and new_uses > max_limit) else 0
        msg = row["block_message"] or DEFAULT_BLOCK_MSG

        conn.execute(
            """
            UPDATE users
            SET uses_count = ?, blocked = ?, last_seen = ?
            WHERE user_id = ?
            """,
            (new_uses, should_block, now, user_id),
        )
        conn.commit()

    if should_block:
        return jsonify({
            "allowed": False,
            "blocked": True,
            "uses_count": new_uses,
            "max_limit": max_limit,
            "block_message": msg,
        }), 403

    return jsonify({
        "allowed": True,
        "blocked": False,
        "uses_count": new_uses,
        "max_limit": max_limit,
        "block_message": msg,
    })


def is_admin_authorized():
    key = request.headers.get("X-Admin-Key", "") or request.args.get("key", "")
    return key == ADMIN_KEY


@app.route("/api/admin/stats", methods=["GET", "OPTIONS"])
def api_admin_stats():
    if request.method == "OPTIONS":
        return ("", 204)
    if not is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 401

    now = int(time.time())
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM users ORDER BY last_seen DESC").fetchall()

    users_list = []
    live_count = 0
    for r in rows:
        is_online = (now - int(r["last_seen"])) <= ONLINE_WINDOW_SEC
        if is_online:
            live_count += 1
        users_list.append({
            "user_id": r["user_id"],
            "uses_count": int(r["uses_count"]),
            "max_limit": int(r["max_limit"]),
            "blocked": bool(r["blocked"]),
            "block_message": r["block_message"] or DEFAULT_BLOCK_MSG,
            "online": is_online,
            "last_seen": int(r["last_seen"]),
        })

    total_count = len(users_list)
    offline_count = max(0, total_count - live_count)

    return jsonify({
        "live": live_count,
        "offline": offline_count,
        "total": total_count,
        "users": users_list,
    })


@app.route("/api/admin/user-action", methods=["POST", "OPTIONS"])
def api_admin_user_action():
    if request.method == "OPTIONS":
        return ("", 204)
    if not is_admin_authorized():
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    user_id = str(data.get("user_id", "")).strip()
    action = str(data.get("action", "")).strip()
    block_msg = str(data.get("block_message", "")).strip() or DEFAULT_BLOCK_MSG

    if not user_id or action not in ("lock", "allow", "reset", "set_limit"):
        return jsonify({"error": "Invalid request"}), 400

    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            return jsonify({"error": "User not found"}), 404

        if action == "lock":
            conn.execute(
                "UPDATE users SET blocked = 1, block_message = ? WHERE user_id = ?",
                (block_msg, user_id),
            )
        elif action == "allow":
            conn.execute(
                "UPDATE users SET blocked = 0 WHERE user_id = ?",
                (user_id,),
            )
        elif action == "reset":
            conn.execute(
                "UPDATE users SET uses_count = 0, blocked = 0 WHERE user_id = ?",
                (user_id,),
            )
        elif action == "set_limit":
            try:
                max_limit = int(data.get("max_limit", 0))
            except (TypeError, ValueError):
                return jsonify({"error": "Invalid max_limit"}), 400
            if max_limit < 0:
                return jsonify({"error": "max_limit must be >= 0"}), 400
            conn.execute(
                "UPDATE users SET max_limit = ? WHERE user_id = ?",
                (max_limit, user_id),
            )
        conn.commit()

    return jsonify({"ok": True})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port, debug=False)
                 
