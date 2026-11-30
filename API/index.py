import os
import sqlite3
import time
from flask import Flask, jsonify, request, send_from_directory

app = Flask(__name__, static_folder=".", static_url_path="")

DB_PATH = os.environ.get("HSX_DB_PATH", "hsx_bio_tracker.db")
ADMIN_KEY = os.environ.get("HSX_ADMIN_KEY", "HSxMASTER786")
ONLINE_THRESHOLD_SEC = 25


def get_conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id TEXT PRIMARY KEY,
                uses_count INTEGER NOT NULL DEFAULT 0,
                max_limit INTEGER NOT NULL DEFAULT 0,
                blocked INTEGER NOT NULL DEFAULT 0,
                block_message TEXT NOT NULL DEFAULT 'Apki limit puri ho gai ha. Jab tak admin allow nahi karega, web open nahi hogi.',
                last_seen INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL DEFAULT 0
            )
        """)
        conn.commit()


def ensure_user(conn, user_id: str, default_msg: str | None = None):
    now = int(time.time())
    row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
    if row is None:
        msg = default_msg or "Apki limit puri ho gai ha. Jab tak admin allow nahi karega, web open nahi hogi."
        conn.execute(
            """
            INSERT INTO users (user_id, uses_count, max_limit, blocked, block_message, last_seen, created_at)
            VALUES (?, 0, 0, 0, ?, ?, ?)
            """,
            (user_id, msg, now, now),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
    return row


def is_admin_authorized(req) -> bool:
    provided = req.headers.get("X-Admin-Key") or req.args.get("admin_key") or ""
    if not provided and req.is_json:
        data = req.get_json(silent=True) or {}
        provided = str(data.get("admin_key") or "")
    return provided == ADMIN_KEY


@app.after_request
def add_cors_headers(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Admin-Key"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp


@app.route("/")
def serve_index():
    return send_from_directory(".", "index.html")


@app.route("/admin")
@app.route("/admin.html")
def serve_admin():
    return send_from_directory(".", "admin.html")


@app.route("/api/ping", methods=["POST", "OPTIONS"])
def api_ping():
    if request.method == "OPTIONS":
        return ("", 204)
    data = request.get_json(silent=True) or {}
    user_id = str(data.get("user_id") or "").strip()[:64]
    if not user_id:
        return jsonify({"ok": False, "error": "user_id required"}), 400

    now = int(time.time())
    with get_conn() as conn:
        row = ensure_user(conn, user_id)
        conn.execute("UPDATE users SET last_seen = ? WHERE user_id = ?", (now, user_id))
        conn.commit()
        row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()

    return jsonify({
        "ok": True,
        "user_id": row["user_id"],
        "uses_count": row["uses_count"],
        "max_limit": row["max_limit"],
        "blocked": bool(row["blocked"]),
        "block_message": row["block_message"],
        "server_time": now,
    })


@app.route("/api/use", methods=["POST", "OPTIONS"])
def api_use():
    if request.method == "OPTIONS":
        return ("", 204)
    data = request.get_json(silent=True) or {}
    user_id = str(data.get("user_id") or "").strip()[:64]
    if not user_id:
        return jsonify({"ok": False, "error": "user_id required"}), 400

    now = int(time.time())
    with get_conn() as conn:
        row = ensure_user(conn, user_id)
        if row["blocked"]:
            conn.execute("UPDATE users SET last_seen = ? WHERE user_id = ?", (now, user_id))
            conn.commit()
            return jsonify({
                "ok": False,
                "blocked": True,
                "uses_count": row["uses_count"],
                "max_limit": row["max_limit"],
                "block_message": row["block_message"],
            }), 403

        new_uses = int(row["uses_count"]) + 1
        max_limit = int(row["max_limit"])
        blocked = 1 if (max_limit > 0 and new_uses > max_limit) else 0

        conn.execute(
            "UPDATE users SET uses_count = ?, blocked = ?, last_seen = ? WHERE user_id = ?",
            (new_uses, blocked, now, user_id),
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()

    if updated["blocked"]:
        return jsonify({
            "ok": False,
            "blocked": True,
            "uses_count": updated["uses_count"],
            "max_limit": updated["max_limit"],
            "block_message": updated["block_message"],
        }), 403

    return jsonify({
        "ok": True,
        "blocked": False,
        "uses_count": updated["uses_count"],
        "max_limit": updated["max_limit"],
        "block_message": updated["block_message"],
    })


@app.route("/api/admin/stats", methods=["GET", "OPTIONS"])
def api_admin_stats():
    if request.method == "OPTIONS":
        return ("", 204)
    if not is_admin_authorized(request):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401

    now = int(time.time())
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM users ORDER BY last_seen DESC").fetchall()

    users_list = []
    live_count = 0
    for r in rows:
        online = (now - int(r["last_seen"] or 0)) <= ONLINE_THRESHOLD_SEC
        if online:
            live_count += 1
        users_list.append({
            "user_id": r["user_id"],
            "uses_count": int(r["uses_count"] or 0),
            "max_limit": int(r["max_limit"] or 0),
            "blocked": bool(r["blocked"]),
            "block_message": r["block_message"] or "",
            "last_seen": int(r["last_seen"] or 0),
            "online": online,
        })

    total_count = len(users_list)
    offline_count = max(0, total_count - live_count)

    return jsonify({
        "ok": True,
        "live": live_count,
        "offline": offline_count,
        "total": total_count,
        "users": users_list,
        "server_time": now,
    })


@app.route("/api/admin/user-action", methods=["POST", "OPTIONS"])
def api_admin_user_action():
    if request.method == "OPTIONS":
        return ("", 204)
    if not is_admin_authorized(request):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    user_id = str(data.get("user_id") or "").strip()
    action = str(data.get("action") or "").strip()
    msg = str(data.get("block_message") or "").strip()

    if not user_id:
        return jsonify({"ok": False, "error": "user_id required"}), 400

    with get_conn() as conn:
        row = ensure_user(conn, user_id)
        if action == "lock":
            final_msg = msg or row["block_message"] or "Apki limit puri ho gai ha. Jab tak admin allow nahi karega, web open nahi hogi."
            conn.execute(
                "UPDATE users SET blocked = 1, block_message = ? WHERE user_id = ?",
                (final_msg, user_id),
            )
        elif action == "allow":
            conn.execute("UPDATE users SET blocked = 0 WHERE user_id = ?", (user_id,))
        elif action == "reset":
            conn.execute("UPDATE users SET uses_count = 0, blocked = 0 WHERE user_id = ?", (user_id,))
        elif action == "set_limit":
            try:
                limit_val = max(0, int(data.get("max_limit", 0)))
            except (TypeError, ValueError):
                return jsonify({"ok": False, "error": "Invalid max_limit"}), 400
            conn.execute("UPDATE users SET max_limit = ? WHERE user_id = ?", (limit_val, user_id))
        else:
            return jsonify({"ok": False, "error": "Unknown action"}), 400
        conn.commit()

    return jsonify({"ok": True, "user_id": user_id, "action": action})


init_db()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port, debug=False)
  
