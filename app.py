import io, re, sqlite3, threading
from datetime import datetime, timedelta
from flask import Flask, abort, jsonify, render_template, request, send_file
from flask_socketio import SocketIO, emit, join_room

app = Flask(__name__)
app.config["SECRET_KEY"] = "rahasia-bli-tirta-2026"
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024  # Limit 100MB

# --- DAFTAR PELANGGAN AKTIF ---
# Gunakan tanda # di awal baris untuk memblokir akses pelanggan
ROOM_AKTIF = [
    "bali01",          # Aktif - (Exp: 01 Mei 2026)
    "ngurah-rahasia",  # Aktif - (Exp: 15 Mei 2026)
    #"user-lama-99",   # DIBLOKIR - (Sudah Habis Masa Aktif)
    "vip-kuta",        # Aktif - (Exp: 20 Juni 2026)
]

socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading')
_db_lock = threading.Lock()
active_users = {} 

db = sqlite3.connect(":memory:", check_same_thread=False)
db.row_factory = sqlite3.Row

def init_db():
    with _db_lock:
        db.execute("""
            CREATE TABLE IF NOT EXISTS chat (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room TEXT NOT NULL,
                sender TEXT NOT NULL,
                kind TEXT NOT NULL,
                body TEXT,
                mime TEXT,
                data BLOB,
                parent_msg TEXT,
                created_at TEXT NOT NULL
            )
        """)
        db.commit()

def get_bali_time():
    return (datetime.utcnow() + timedelta(hours=8)).strftime("%H:%M")

# --- ROUTES ---

@app.route("/")
def home(): 
    return "<h1>Sistem Chat Privat Bli Tirta Aktif</h1>"

@app.route("/<room_id>")
def index(room_id):
    """Link Singkat: koyeb.app/nama-room"""
    # 1. Cek apakah ID ada di daftar ROOM_AKTIF
    if room_id not in ROOM_AKTIF:
        return """
        <div style="text-align:center; margin-top:100px; font-family:sans-serif;">
            <h1 style="color:#ff4444;">Akses Terputus!</h1>
            <p style="color:#555;">Masa aktif layanan Anda telah habis atau ID tidak terdaftar.</p>
            <p>Silakan hubungi <b>Bli Tirta</b> untuk perpanjangan sewa.</p>
        </div>
        """, 403

    # 2. Cek format karakter ID (hanya huruf, angka, dan strip)
    if not re.match(r"^[a-z0-9_-]+$", room_id): abort(404)
    
    return render_template("index.html", room=room_id)

@app.route("/media/<int:mid>")
def get_media(mid):
    with _db_lock:
        row = db.execute("SELECT mime, data FROM chat WHERE id=?", (mid,)).fetchone()
    if not row: return "404", 404
    return send_file(io.BytesIO(row["data"]), mimetype=row["mime"])

@app.post("/upload/<room>")
def upload(room):
    file = request.files.get("file")
    sender = request.form.get("sender", "User")
    mimetype = file.mimetype
    filename = file.filename.lower()
    
    if "image" in mimetype: kind = "image"
    elif "video" in mimetype: kind = "video"
    elif "audio" in mimetype or "webm" in filename or "ogg" in filename: kind = "audio"
    else: kind = "file"

    now = get_bali_time()
    with _db_lock:
        cur = db.execute(
            "INSERT INTO chat (room, sender, kind, mime, data, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (room, sender, kind, mimetype, file.read(), now)
        )
        db.commit()
        last_id = cur.lastrowid
        
    msg = {"id": last_id, "sender": sender, "kind": kind, "url": f"/media/{last_id}", "time": now, "room": room}
    socketio.emit("new_msg", msg, to=room)
    return jsonify(msg)

# --- SOCKET.IO EVENTS ---

@socketio.on("join")
def on_join(data):
    room = data.get("room")
    sender = data.get("sender")
    join_room(room)
    active_users[request.sid] = {"name": sender, "room": room}
    users_in_room = [u["name"] for u in active_users.values() if u["room"] == room]
    emit("online_status", {"users": list(set(users_in_room))}, to=room)
    with _db_lock:
        rows = db.execute("SELECT * FROM chat WHERE room=? ORDER BY id ASC", (room,)).fetchall()
    history = []
    for r in rows:
        history.append({
            "id": r["id"], "sender": r["sender"], "kind": r["kind"], 
            "text": r["body"], "url": f"/media/{r['id']}" if r["kind"] != "text" else None, 
            "parent_msg": r["parent_msg"], "time": r["created_at"]
        })
    emit("history", history)

@socketio.on("send_text")
def on_send_text(data):
    now = get_bali_time()
    room = data['room']
    with _db_lock:
        cur = db.execute(
            "INSERT INTO chat (room, sender, kind, body, parent_msg, created_at) VALUES (?, ?, 'text', ?, ?, ?)", 
            (room, data['sender'], data['text'], data.get('parent_msg'), now)
        )
        db.commit()
        data["id"] = cur.lastrowid
    data["kind"] = "text"
    data["time"] = now
    socketio.emit("new_msg", data, to=room)

@socketio.on("typing")
def on_typing(data):
    emit("is_typing", data, include_self=False, to=data['room'])

@socketio.on("edit_msg")
def on_edit_msg(data):
    room = data.get('room')
    with _db_lock:
        db.execute("UPDATE chat SET body = ? WHERE id = ?", (data['new_text'] + " (diedit)", data['id']))
        db.commit()
    socketio.emit("msg_edited", {"id": data['id'], "new_text": data['new_text'] + " (diedit)"}, to=room)

@socketio.on("delete_msg")
def on_delete_msg(data):
    room = data.get('room')
    with _db_lock:
        db.execute("DELETE FROM chat WHERE id = ?", (data['id'],))
        db.commit()
    socketio.emit("msg_deleted", {"id": data['id']}, to=room)

@socketio.on("wipe")
def on_wipe(data):
    room = data.get("room")
    with _db_lock:
        db.execute("DELETE FROM chat WHERE room=?", (room,))
        db.commit()
    socketio.emit("cleared", to=room)

@socketio.on("disconnect")
def on_disconnect():
    if request.sid in active_users:
        user_info = active_users.pop(request.sid)
        room = user_info["room"]
        users_in_room = [u["name"] for u in active_users.values() if u["room"] == room]
        emit("online_status", {"users": list(set(users_in_room))}, to=room)

if __name__ == "__main__":
    init_db()
    socketio.run(app, host="0.0.0.0", port=5001, debug=True)
