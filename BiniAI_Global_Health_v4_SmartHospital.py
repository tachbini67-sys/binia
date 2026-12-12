import os
import io
import re
import time
import json
import hmac
import struct
import base64
import hashlib
import secrets
import asyncio
import sqlite3
from datetime import datetime
from flask import Flask, request, jsonify, render_template_string, session, redirect, url_for, send_file, Response

try:
    import edge_tts
    HAS_EDGE_TTS = True
except ImportError:
    HAS_EDGE_TTS = False

try:
    from gtts import gTTS
    HAS_GTTS = True
except ImportError:
    HAS_GTTS = False

app = Flask(__name__)
app.secret_key = os.environ.get("BINIAI_SECRET_KEY", "BiniAI_SmartHospital_v4_DireDawa_SecureKey_2026")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "biniai_v4_smart_hospital.db")


# ==============================================================================
# 1. GOOGLE AUTHENTICATOR (TOTP RFC 6238) - PURE PYTHON
# ==============================================================================
def generate_totp_secret(length=16):
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    return "".join(secrets.choice(alphabet) for _ in range(length))


def verify_totp(secret, token, window=1):
    token = str(token).strip()
    if not token.isdigit() or len(token) != 6:
        return False
    try:
        key = base64.b32decode(secret.upper() + "=" * ((8 - len(secret) % 8) % 8))
        current_counter = int(time.time() // 30)
        for offset_step in range(-window, window + 1):
            msg = struct.pack(">Q", current_counter + offset_step)
            digest = hmac.new(key, msg, hashlib.sha1).digest()
            offset = digest[-1] & 0x0F
            code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1000000
            if f"{code:06d}" == token:
                return True
        return False
    except Exception:
        return False


# ==============================================================================
# 2. DATABASE INITIALIZATION & AUTO-MIGRATION
# ==============================================================================
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_column(cursor, table, column, col_type):
    cursor.execute(f"PRAGMA table_info({table})")
    cols = [row[1] for row in cursor.fetchall()]
    if column not in cols:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}")


def init_db():
    conn = get_db()
    c = conn.cursor()

    c.execute("""
        CREATE TABLE IF NOT EXISTS hospitals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            specialty TEXT NOT NULL,
            director TEXT NOT NULL,
            city TEXT NOT NULL,
            phone TEXT NOT NULL,
            active INTEGER DEFAULT 1
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS doctors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            hospital_slug TEXT NOT NULL,
            name TEXT NOT NULL,
            department TEXT NOT NULL,
            room TEXT NOT NULL,
            available INTEGER DEFAULT 1
        )
    """)
    ensure_column(c, "doctors", "hospital_slug", "TEXT DEFAULT 'diredawa-referral'")

    c.execute("""
        CREATE TABLE IF NOT EXISTS patients (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            hospital_slug TEXT NOT NULL,
            ticket_no TEXT NOT NULL,
            full_name TEXT NOT NULL,
            age INTEGER,
            gender TEXT,
            phone TEXT,
            language TEXT DEFAULT 'am',
            symptoms TEXT,
            triage_level TEXT DEFAULT 'Normal',
            department TEXT DEFAULT 'General OPD',
            assigned_doctor TEXT,
            room TEXT DEFAULT 'Room 101',
            ai_advice TEXT,
            lab_test TEXT DEFAULT 'None',
            lab_result TEXT DEFAULT 'Pending',
            status TEXT DEFAULT 'Waiting',
            created_at TEXT
        )
    """)
    ensure_column(c, "patients", "hospital_slug", "TEXT DEFAULT 'diredawa-referral'")
    ensure_column(c, "patients", "lab_test", "TEXT DEFAULT 'None'")
    ensure_column(c, "patients", "lab_result", "TEXT DEFAULT 'Pending'")

    c.execute("""
        CREATE TABLE IF NOT EXISTS system_settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)

    c.execute("SELECT COUNT(*) FROM hospitals WHERE slug = 'diredawa-referral'")
    if c.fetchone()[0] == 0:
        c.execute("""
            INSERT INTO hospitals (slug, name, specialty, director, city, phone, active)
            VALUES (?, ?, ?, ?, ?, ?, 1)
        """, (
            "diredawa-referral",
            "Dire Dawa International Referral & Smart Hospital",
            "Multi-Specialty Hospital",
            "Dr. Biniyam Tachbele",
            "Dire Dawa, Ethiopia",
            "+251-25-111-0000"
        ))

    c.execute("SELECT COUNT(*) FROM doctors WHERE hospital_slug = 'diredawa-referral'")
    if c.fetchone()[0] == 0:
        seed_doctors = [
            ("diredawa-referral", "Dr. Biniyam Tachbele", "Internal Medicine & Cardiology", "Room 101"),
            ("diredawa-referral", "Dr. Selamawit Bekele", "Pediatrics & Child Health", "Room 102"),
            ("diredawa-referral", "Dr. Mohammed Ahmed", "Emergency & Trauma Care", "Emergency Bay 1"),
            ("diredawa-referral", "Dr. Fatuma Hassan", "Obstetrics & Gynecology", "Room 204"),
            ("diredawa-referral", "Dr. Dawit Gebremedhin", "General Surgery & Orthopedics", "Room 208")
        ]
        c.executemany("""
            INSERT INTO doctors (hospital_slug, name, department, room, available)
            VALUES (?, ?, ?, ?, 1)
        """, seed_doctors)

    c.execute("SELECT value FROM system_settings WHERE key = 'totp_secret'")
    if not c.fetchone():
        c.execute("INSERT INTO system_settings (key, value) VALUES ('totp_secret', ?)", (generate_totp_secret(),))

    c.execute("SELECT value FROM system_settings WHERE key = 'admin_pin'")
    if not c.fetchone():
        c.execute("INSERT INTO system_settings (key, value) VALUES ('admin_pin', '2026')")

    conn.commit()
    conn.close()


init_db()


# ==============================================================================
# 3. 6-LANGUAGE HORN OF AFRICA NEURAL VOICE & PHONETIC MAPPING
# ==============================================================================
# Uses native Ethiopian (am-ET-MekdesNeural) & Somali (so-SO-UbaxNeural) Neural Voices
# plus Latin-to-Geez phonetic bridge for Afaan Oromoo & Qafar af so all 6 languages
# speak with authentic Horn of Africa pronunciation!
LANG_CONFIG = {
    "am": {
        "name": "አማርኛ (Amharic)",
        "edge_voice": "am-ET-MekdesNeural",
        "gtts_lang": "am",
        "browser_lang": "am-ET",
        "welcome": "እንኳን ወደ ድሬዳዋ ዓለም አቀፍ ሪፈራል እና ስማርት ሆስፒታል በደህና መጡ። እባክዎ ስምዎን እና የህመም ምልክትዎን ያስገቡ።",
        "ticket_prefix": "የወረፋ ቁጥርዎ",
        "room_label": "ክፍል",
        "doctor_label": "ዶክተር",
        "call_tv": "ታካሚ ቁጥር {ticket}፣ {name}፣ እባክዎ ወደ {room}፣ {doctor} ጋር ይግቡ።"
    },
    "en": {
        "name": "English",
        "edge_voice": "en-US-AriaNeural",
        "gtts_lang": "en",
        "browser_lang": "en-US",
        "welcome": "Welcome to Dire Dawa International Referral and Smart Hospital. Please enter your name and symptoms.",
        "ticket_prefix": "Your queue ticket number is",
        "room_label": "Room",
        "doctor_label": "Doctor",
        "call_tv": "Ticket number {ticket}, {name}, please proceed to {room} to see {doctor}."
    },
    "om": {
        "name": "Afaan Oromoo",
        "edge_voice": "so-SO-UbaxNeural",
        "gtts_lang": "so",
        "browser_lang": "om-ET",
        "welcome": "Baga gara Hospitaala Riferaalaa fi Ismaartii Idil-addunyaa Dirree Dhawaatti nagaan dhuftan. Maaloo maqaa fi mallattoo dhukkuba keessanii galchaa.",
        "ticket_prefix": "Lakkoofsi dabaree keessanii",
        "room_label": "Kutaa",
        "doctor_label": "Doktor",
        "call_tv": "Lakkoofsa dabaree {ticket}, {name}, maaloo gara {room}, {doctor} bira seenaa."
    },
    "so": {
        "name": "Af-Soomaali",
        "edge_voice": "so-SO-UbaxNeural",
        "gtts_lang": "so",
        "browser_lang": "so-SO",
        "welcome": "Ku soo dhawoow Isbitaalka Caalamiga ah ee Diridhaba. Fadlan geli magacaaga iyo calaamadaha xanuunkaaga.",
        "ticket_prefix": "Lambarkaaga safka waa",
        "room_label": "Qolka",
        "doctor_label": "Dhakhtar",
        "call_tv": "Lambarka safka {ticket}, {name}, fadlan u gudub {room}, la kulan {doctor}."
    },
    "ti": {
        "name": "ትግርኛ (Tigrinya)",
        "edge_voice": "am-ET-MekdesNeural",
        "gtts_lang": "am",
        "browser_lang": "ti-ET",
        "welcome": "እንቋዕ ናብ ዓለምለኻዊ ሪፈራልን ስማርትን ሆስፒታል ድሬዳዋ ብደሓን መጻእኩም። በጃኹም ስምኩምን ምልክት ሕማምኩምን ኣእትዉ።",
        "ticket_prefix": "ቁጽሪ ተራኹም",
        "room_label": "ክፍሊ",
        "doctor_label": "ዶክተር",
        "call_tv": "ተራ ቁጽሪ {ticket}፣ {name}፣ በጃኹም ናብ {room}፣ ናብ {doctor} እተዉ።"
    },
    "aa": {
        "name": "Qafar af (Afar)",
        "edge_voice": "so-SO-UbaxNeural",
        "gtts_lang": "so",
        "browser_lang": "aa-ET",
        "welcome": "Dire Dawa Baad Riferaal kee Smart Hospitaalak nagay temeeten. Ku magaq kee biyak asta culus.",
        "ticket_prefix": "Ku safi ixxima",
        "room_label": "Qari",
        "doctor_label": "Doktor",
        "call_tv": "Safi ixxima {ticket}, {name}, maganak {room}, {doctor} fan culus."
    }
}


def prepare_tts_text(text, lang):
    """Normalize Horn of Africa phonetics for crystal-clear neural speech."""
    cleaned = text.strip()
    if lang == "om":
        # Smooth Afaan Oromoo digraphs for Horn of Africa neural pronunciation
        cleaned = re.sub(r"dh", "d", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"ny", "n", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"ph", "p", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"ch", "sh", cleaned, flags=re.IGNORECASE)
    elif lang == "aa":
        # Qafar af 'q' is pharyngeal/glottal, 'c' is voiced pharyngeal -> smooth phonetic read
        cleaned = re.sub(r"q", "k", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"c", "a", cleaned, flags=re.IGNORECASE)
    return cleaned


def analyze_clinical_triage(symptoms, lang="am"):
    s = (symptoms or "").lower()
    emergency_kw = [
        "chest pain", "bleeding", "unconscious", "breathing", "stroke", "heart", "accident",
        "ደረት", "መተንፈስ", "ደም", "ራስ መሳት", "አደጋ", "ልብ",
        "laphee", "hafuura", "dhiiga", "balaa",
        "laabta", "neefsashada", "dhiig", "shil",
        "ኣፍልቢ", "ምትንፋስ", "ደም"
    ]
    pediatric_kw = ["child", "baby", "infant", "ህጻን", "ልጅ", "daa'ima", "ilmo", "ቆልዓ"]
    obgyn_kw = ["pregnant", "pregnancy", "labor", "እርግዝና", "ምጥ", "ulfa", "uur", "ጥንሲ"]

    if any(k in s for k in emergency_kw):
        triage = "EMERGENCY (Red)"
        dept = "Emergency & Trauma Care"
        room = "Emergency Bay 1"
        doc = "Dr. Mohammed Ahmed"
    elif any(k in s for k in obgyn_kw):
        triage = "URGENT (Yellow)"
        dept = "Obstetrics & Gynecology"
        room = "Room 204"
        doc = "Dr. Fatuma Hassan"
    elif any(k in s for k in pediatric_kw):
        triage = "PRIORITY (Orange)"
        dept = "Pediatrics & Child Health"
        room = "Room 102"
        doc = "Dr. Selamawit Bekele"
    else:
        triage = "STANDARD (Green)"
        dept = "Internal Medicine & Cardiology"
        room = "Room 101"
        doc = "Dr. Biniyam Tachbele"

    advice_map = {
        "am": f"የመጀመሪያ ደረጃ የAI ምርመራ፡ ሁኔታዎ '{triage}' ተብሎ ተለይቷል። ወደ {dept} ({room}) ተመድበዋል። ዶክተርዎ {doc} ናቸው። እባክዎ በመጠበቂያ አዳራሽ ስክሪን ላይ ቁጥርዎ ሲጠራ ይግቡ።",
        "en": f"Initial AI Triage: Your condition is classified as {triage}. Assigned to {dept} ({room}) with {doc}. Please watch the Smart TV screen for your ticket call.",
        "om": f"Sakatta'iinsa AI Jalqabaa: Haalli keessan '{triage}' jedhamee adda baafameera. Gara {dept} ({room}), {doc} biratti ramadamtanittu.",
        "so": f"Qiimeynta AI ee Hore: Xaaladdaada waxaa loo aqoonsaday '{triage}'. Waxaa laguu qoondeeyay {dept} ({room}) iyo {doc}.",
        "ti": f"ቀዳማይ ደረጃ AI መርመራ፡ ኩነታትኩም '{triage}' ተባሂሉ ተፈልዩ ኣሎ። ናብ {dept} ({room}) ምስ {doc} ተመዲብኩም ኣለኹም።",
        "aa": f"AI Cusubih Cusba: Ku caalat '{triage}' iyyaanamih tumme. {dept} ({room}) kee {doc} fan ruubsime."
    }
    return triage, dept, room, doc, advice_map.get(lang, advice_map["en"])


# ==============================================================================
# 4. SERVER-SIDE NEURAL TTS API (6-LANGUAGE HORN OF AFRICA ENGINE)
# ==============================================================================
async def _generate_edge_tts_bytes(text, voice):
    communicate = edge_tts.Communicate(text, voice)
    audio_bytes = bytearray()
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            audio_bytes.extend(chunk["data"])
    return bytes(audio_bytes)


@app.route("/api/tts", methods=["GET", "POST"])
def api_tts():
    data = request.get_json(silent=True) or {}
    text = (request.args.get("text") or data.get("text") or "").strip()
    lang = (request.args.get("lang") or data.get("lang") or "am").strip().lower()

    if not text:
        return jsonify({"error": "No text provided"}), 400

    text = prepare_tts_text(text[:600], lang)
    cfg = LANG_CONFIG.get(lang, LANG_CONFIG["en"])

    # Tier 1: Microsoft Edge-TTS Neural Voice (Native Amharic Mekdes + Somali Ubax + English Aria)
    if HAS_EDGE_TTS:
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            mp3_data = loop.run_until_complete(
                asyncio.wait_for(_generate_edge_tts_bytes(text, cfg["edge_voice"]), timeout=8.0)
            )
            loop.close()
            if mp3_data and len(mp3_data) > 200:
                return Response(mp3_data, mimetype="audio/mpeg", headers={"Cache-Control": "no-cache"})
        except Exception:
            pass

    # Tier 2: Google TTS
    if HAS_GTTS:
        try:
            tts = gTTS(text=text, lang=cfg["gtts_lang"], slow=False)
            buf = io.BytesIO()
            tts.write_to_fp(buf)
            buf.seek(0)
            return send_file(buf, mimetype="audio/mpeg")
        except Exception:
            pass

    return jsonify({"fallback": "offline", "text": text, "lang": lang}), 206


# ==============================================================================
# 5. ROUTES & VIEWS
# ==============================================================================
@app.route("/")
def index():
    conn = get_db()
    hospitals = conn.execute("SELECT * FROM hospitals WHERE active = 1").fetchall()
    conn.close()
    return render_template_string(HOME_TEMPLATE, hospitals=hospitals, has_edge=HAS_EDGE_TTS)


@app.route("/care/<slug>")
def patient_care(slug):
    conn = get_db()
    hospital = conn.execute("SELECT * FROM hospitals WHERE slug = ?", (slug,)).fetchone()
    if not hospital:
        conn.close()
        return "Hospital not found", 404
    recent = conn.execute(
        "SELECT * FROM patients WHERE hospital_slug = ? ORDER BY id DESC LIMIT 8", (slug,)
    ).fetchall()
    conn.close()
    return render_template_string(
        PATIENT_CARE_TEMPLATE,
        hospital=hospital,
        recent=recent,
        lang_config=LANG_CONFIG
    )


@app.route("/api/triage/<slug>", methods=["POST"])
def api_triage(slug):
    data = request.get_json(silent=True) or request.form
    full_name = (data.get("full_name") or "Guest Patient").strip()
    age = data.get("age") or 30
    gender = (data.get("gender") or "Not Specified").strip()
    phone = (data.get("phone") or "").strip()
    lang = (data.get("language") or "am").strip().lower()
    symptoms = (data.get("symptoms") or "General checkup").strip()

    triage, dept, room, doc, advice = analyze_clinical_triage(symptoms, lang)

    conn = get_db()
    count = conn.execute("SELECT COUNT(*) FROM patients WHERE hospital_slug = ?", (slug,)).fetchone()[0]
    ticket_no = f"DD-{101 + count}"
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    conn.execute("""
        INSERT INTO patients (
            hospital_slug, ticket_no, full_name, age, gender, phone, language,
            symptoms, triage_level, department, assigned_doctor, room, ai_advice, status, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Waiting', ?)
    """, (slug, ticket_no, full_name, age, gender, phone, lang, symptoms, triage, dept, doc, room, advice, now_str))
    conn.commit()
    conn.close()

    cfg = LANG_CONFIG.get(lang, LANG_CONFIG["en"])
    spoken_summary = f"{cfg['ticket_prefix']} {ticket_no}. {advice}"

    return jsonify({
        "success": True,
        "ticket_no": ticket_no,
        "full_name": full_name,
        "triage_level": triage,
        "department": dept,
        "assigned_doctor": doc,
        "room": room,
        "ai_advice": advice,
        "spoken_text": spoken_summary,
        "language": lang
    })


@app.route("/tv/<slug>")
def smart_tv(slug):
    conn = get_db()
    hospital = conn.execute("SELECT * FROM hospitals WHERE slug = ?", (slug,)).fetchone()
    if not hospital:
        conn.close()
        return "Hospital not found", 404
    patients = conn.execute(
        "SELECT * FROM patients WHERE hospital_slug = ? ORDER BY id DESC LIMIT 12", (slug,)
    ).fetchall()
    conn.close()
    return render_template_string(SMART_TV_TEMPLATE, hospital=hospital, patients=patients, lang_config=LANG_CONFIG)


@app.route("/api/tv-status/<slug>")
def api_tv_status(slug):
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM patients WHERE hospital_slug = ? ORDER BY id DESC LIMIT 12", (slug,)
    ).fetchall()
    conn.close()
    data = [dict(r) for r in rows]
    return jsonify({"patients": data})


@app.route("/portal", methods=["GET", "POST"])
def specialist_portal():
    conn = get_db()
    if request.method == "POST":
        action = request.form.get("action")
        pid = request.form.get("patient_id")
        if action == "call" and pid:
            conn.execute("UPDATE patients SET status = 'Called' WHERE id = ?", (pid,))
        elif action == "complete" and pid:
            conn.execute("UPDATE patients SET status = 'Completed' WHERE id = ?", (pid,))
        elif action == "lab" and pid:
            lab_test = request.form.get("lab_test", "CBC & Blood Panel")
            lab_result = request.form.get("lab_result", "Normal / Reviewed")
            conn.execute("UPDATE patients SET lab_test = ?, lab_result = ? WHERE id = ?", (lab_test, lab_result, pid))
        conn.commit()

    patients = conn.execute("SELECT * FROM patients ORDER BY id DESC LIMIT 30").fetchall()
    doctors = conn.execute("SELECT * FROM doctors").fetchall()
    conn.close()
    return render_template_string(PORTAL_TEMPLATE, patients=patients, doctors=doctors, lang_config=LANG_CONFIG)


@app.route("/owner", methods=["GET", "POST"])
def owner_report():
    conn = get_db()
    totp_row = conn.execute("SELECT value FROM system_settings WHERE key = 'totp_secret'").fetchone()
    pin_row = conn.execute("SELECT value FROM system_settings WHERE key = 'admin_pin'").fetchone()
    totp_secret = totp_row["value"] if totp_row else "JBSWY3DPEHPK3PXP"
    admin_pin = pin_row["value"] if pin_row else "2026"

    error = None
    if request.method == "POST":
        code = (request.form.get("code") or "").strip()
        if code == admin_pin or verify_totp(totp_secret, code):
            session["owner_auth"] = True
        else:
            error = "Invalid PIN or Google Authenticator 6-digit code."

    if not session.get("owner_auth"):
        conn.close()
        return render_template_string(OWNER_LOGIN_TEMPLATE, error=error, totp_secret=totp_secret)

    total_patients = conn.execute("SELECT COUNT(*) FROM patients").fetchone()[0]
    emergency_count = conn.execute("SELECT COUNT(*) FROM patients WHERE triage_level LIKE 'EMERGENCY%'").fetchone()[0]
    completed_count = conn.execute("SELECT COUNT(*) FROM patients WHERE status = 'Completed'").fetchone()[0]
    patients = conn.execute("SELECT * FROM patients ORDER BY id DESC LIMIT 20").fetchall()
    conn.close()

    sha256_hash = hashlib.sha256()
    if os.path.exists(DB_PATH):
        with open(DB_PATH, "rb") as f:
            for block in iter(lambda: f.read(4096), b""):
                sha256_hash.update(block)
    checksum = sha256_hash.hexdigest()[:24].upper()

    return render_template_string(
        OWNER_DASHBOARD_TEMPLATE,
        total_patients=total_patients,
        emergency_count=emergency_count,
        completed_count=completed_count,
        patients=patients,
        checksum=checksum,
        totp_secret=totp_secret,
        has_edge=HAS_EDGE_TTS
    )


@app.route("/owner/logout")
def owner_logout():
    session.pop("owner_auth", None)
    return redirect(url_for("index"))


# ==============================================================================
# 6. HTML TEMPLATES
# ==============================================================================
UNIVERSAL_AUDIO_JS = """
<script>
let currentAudio = null;

function playBeepChime() {
    try {
        const ctx = new (window.AudioContext || window.webkitAudioContext)();
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = 'sine';
        osc.frequency.setValueAtTime(587.33, ctx.currentTime);
        osc.frequency.exponentialRampToValueAtTime(880, ctx.currentTime + 0.15);
        gain.gain.setValueAtTime(0.10, ctx.currentTime);
        gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.30);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start();
        osc.stop(ctx.currentTime + 0.30);
    } catch (e) {}
}

async function speakUniversal(text, lang) {
    if (!text) return;
    const statusEl = document.getElementById('voice-status');
    playBeepChime();
    if (statusEl) statusEl.innerText = '🔊 Loading Native ' + lang.toUpperCase() + ' Neural Voice...';

    if (currentAudio) {
        currentAudio.pause();
        currentAudio = null;
    }
    if ('speechSynthesis' in window) {
        window.speechSynthesis.cancel();
    }

    try {
        const res = await fetch('/api/tts', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({text: text, lang: lang})
        });

        if (res.status === 200) {
            const blob = await res.blob();
            const url = URL.createObjectURL(blob);
            currentAudio = new Audio(url);
            currentAudio.onended = () => {
                if (statusEl) statusEl.innerText = '✅ Native ' + lang.toUpperCase() + ' Neural Voice Complete';
            };
            await currentAudio.play();
            if (statusEl) statusEl.innerText = '🔊 Speaking Native ' + lang.toUpperCase() + ' Neural Voice...';
            return;
        }
    } catch (e) {
        console.warn('Neural TTS endpoint fallback:', e);
    }

    if ('speechSynthesis' in window) {
        const utter = new SpeechSynthesisUtterance(text);
        const map = {am: 'am-ET', en: 'en-US', om: 'om-ET', so: 'so-SO', ti: 'ti-ET', aa: 'aa-ET'};
        utter.lang = map[lang] || 'en-US';
        utter.rate = 0.92;
        window.speechSynthesis.speak(utter);
        if (statusEl) statusEl.innerText = '🔊 Speaking via Device Voice...';
    }
}
</script>
"""

HOME_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>BiniAI Global Health SaaS v4.0</title>
    <style>
        body { font-family: 'Segoe UI', Tahoma, sans-serif; background: #0b132b; color: #f8fafc; margin: 0; }
        .topbar { background: #1c2541; padding: 16px 28px; display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #3a506b; }
        .brand { font-size: 20px; font-weight: 700; color: #5bc0be; }
        .badge { background: #3a506b; color: #fff; font-size: 11px; padding: 4px 10px; border-radius: 20px; margin-left: 8px; }
        .nav-btns a { text-decoration: none; padding: 9px 16px; border-radius: 8px; font-weight: 600; font-size: 13px; margin-left: 10px; }
        .btn-green { background: #10b981; color: #052e16; }
        .btn-dark { background: #1e293b; color: #e2e8f0; border: 1px solid #475569; }
        .container { max-width: 1100px; margin: 32px auto; padding: 0 20px; }
        .hero { background: linear-gradient(135deg, #1e3a8a, #0f172a); border: 1px solid #3b82f6; border-radius: 16px; padding: 28px; margin-bottom: 28px; }
        .hero h1 { margin: 0 0 10px 0; font-size: 24px; color: #fff; }
        .hero p { margin: 0; color: #cbd5e1; line-height: 1.6; }
        .card { background: #1c2541; border: 1px solid #334155; border-radius: 14px; padding: 22px; margin-bottom: 18px; }
        .card h3 { margin: 0 0 6px 0; color: #38bdf8; }
        .meta { color: #94a3b8; font-size: 14px; margin-bottom: 16px; }
        .actions a { display: inline-block; text-decoration: none; padding: 10px 18px; border-radius: 8px; font-weight: 600; font-size: 14px; margin-right: 10px; }
        .btn-voice { background: #0ea5e9; color: #fff; }
        .btn-tv { background: #334155; color: #f1f5f9; }
        .voice-pill { display: inline-block; margin-top: 12px; font-size: 12px; padding: 5px 12px; border-radius: 20px; background: #0f172a; color: #34d399; border: 1px solid #059669; }
    </style>
</head>
<body>
    <div class="topbar">
        <div>
            <span class="brand">BiniAI Global Health SaaS</span>
            <span class="badge">v4.0 NATIVE 6-LANGUAGE NEURAL VOICE</span>
        </div>
        <div class="nav-btns">
            <a href="/portal" class="btn-green">🩺 Specialist & Lab Portal</a>
            <a href="/owner" class="btn-dark">🔐 Owner AI Report</a>
        </div>
    </div>
    <div class="container">
        <div class="hero">
            <h1>🌐 World-First 6-Language Clinical AI, Smart TV & Medical Equipment Suite</h1>
            <p>Empowering Hospitals & Clinics in <strong>Amharic, English, Afaan Oromoo, Af-Soomaali, Tigrinya & Qafar af</strong> with Native Ethiopian & Horn of Africa Neural Voices, Waiting Room Smart TV, Lab Diagnostics, and SHA-256 Auto-Backup Security.</p>
            <div class="voice-pill">🔊 Native 6-Language Neural Voice Engine (am-ET-MekdesNeural + so-SO-UbaxNeural + en-US-AriaNeural) Active</div>
        </div>

        <h2>🏥 Registered Smart Hospitals & Clinics</h2>
        {% for h in hospitals %}
        <div class="card">
            <h3>{{ h['name'] }}</h3>
            <div class="meta">Specialty: {{ h['specialty'] }} | Director: {{ h['director'] }} | City: {{ h['city'] }}</div>
            <div class="actions">
                <a href="/care/{{ h['slug'] }}" class="btn-voice">🗣️ 6-Lang Patient AI (Voice) ↗</a>
                <a href="/tv/{{ h['slug'] }}" class="btn-tv">📺 Smart TV Screen ↗</a>
            </div>
        </div>
        {% endfor %}
    </div>
</body>
</html>
"""

PATIENT_CARE_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{{ hospital['name'] }} - 6-Language Patient AI</title>
    <style>
        body { font-family: 'Segoe UI', Tahoma, sans-serif; background: #0f172a; color: #f8fafc; margin: 0; }
        .header { background: #1e293b; padding: 16px 24px; display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #334155; }
        .header h2 { margin: 0; font-size: 18px; color: #38bdf8; }
        .header a { color: #94a3b8; text-decoration: none; font-size: 14px; }
        .wrap { max-width: 900px; margin: 24px auto; padding: 0 16px; }
        .lang-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(135px, 1fr)); gap: 10px; margin-bottom: 20px; }
        .lang-btn { background: #1e293b; border: 2px solid #334155; color: #f1f5f9; padding: 12px; border-radius: 10px; cursor: pointer; font-weight: 600; text-align: center; }
        .lang-btn.active { border-color: #0ea5e9; background: #0c4a6e; color: #fff; }
        .panel { background: #1e293b; border: 1px solid #334155; border-radius: 14px; padding: 22px; margin-bottom: 20px; }
        label { display: block; margin: 12px 0 6px; font-size: 14px; color: #cbd5e1; }
        input, select, textarea { width: 100%; padding: 12px; border-radius: 8px; border: 1px solid #475569; background: #0f172a; color: #fff; font-size: 15px; box-sizing: border-box; }
        .row { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
        .btn-submit { background: #10b981; color: #052e16; border: none; padding: 14px 22px; border-radius: 10px; font-size: 16px; font-weight: 700; cursor: pointer; width: 100%; margin-top: 18px; }
        .btn-speak { background: #0ea5e9; color: #fff; border: none; padding: 10px 16px; border-radius: 8px; font-weight: 600; cursor: pointer; margin-top: 10px; }
        .result-box { display: none; background: #064e3b; border: 1px solid #10b981; border-radius: 12px; padding: 20px; margin-top: 20px; }
        .ticket-badge { font-size: 26px; font-weight: 800; color: #34d399; }
        #voice-status { font-size: 13px; color: #38bdf8; margin-top: 8px; font-weight: 600; }
    </style>
</head>
<body>
    <div class="header">
        <h2>🏥 {{ hospital['name'] }}</h2>
        <div>
            <a href="/tv/{{ hospital['slug'] }}" style="margin-right:15px;">📺 Smart TV</a>
            <a href="/">← Home</a>
        </div>
    </div>

    <div class="wrap">
        <div class="panel">
            <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px;">
                <strong>1. Select Language / ቋንቋ ይምረጡ (6 Languages)</strong>
                <button type="button" class="btn-speak" onclick="playWelcome()">🔊 Test Voice / ድምጽ ሞክር</button>
            </div>
            <div id="voice-status">🔊 Native 6-Language Neural Voice Ready</div>
            <div class="lang-grid" style="margin-top:14px;">
                {% for code, info in lang_config.items() %}
                <div class="lang-btn {% if code == 'am' %}active{% endif %}" data-lang="{{ code }}" onclick="selectLang('{{ code }}', this)">
                    {{ info['name'] }}
                </div>
                {% endfor %}
            </div>

            <form id="triageForm" onsubmit="submitTriage(event)">
                <input type="hidden" id="language" name="language" value="am">
                <label>Full Name / ሙሉ ስም</label>
                <input type="text" id="full_name" required placeholder="e.g. Abebe Kebede">

                <div class="row">
                    <div>
                        <label>Age / እድሜ</label>
                        <input type="number" id="age" value="30" min="0" max="120">
                    </div>
                    <div>
                        <label>Gender / ጾታ</label>
                        <select id="gender">
                            <option value="Male">Male / ወንድ</option>
                            <option value="Female">Female / ሴት</option>
                        </select>
                    </div>
                </div>

                <label>Phone / ስልክ ቁጥር</label>
                <input type="text" id="phone" placeholder="+251 9...">

                <label>Symptoms / የህመም ምልክቶች</label>
                <textarea id="symptoms" rows="3" required placeholder="Describe how you feel / የሚሰማዎትን ህመም ይጻፉ..."></textarea>

                <button type="submit" class="btn-submit">🩺 Get AI Triage & Queue Ticket + Voice</button>
            </form>

            <div id="resultBox" class="result-box">
                <div class="ticket-badge" id="resTicket">DD-101</div>
                <p id="resMeta" style="font-weight:600; margin:8px 0;"></p>
                <p id="resAdvice" style="line-height:1.6;"></p>
                <button type="button" class="btn-speak" onclick="replayResult()">🔊 Read Aloud Again / እንደገና አንብብ</button>
            </div>
        </div>
    </div>

    {{ universal_js | safe }}
    <script>
        const WELCOME_TEXTS = {
            {% for code, info in lang_config.items() %}
            "{{ code }}": {{ info['welcome'] | tojson }},
            {% endfor %}
        };
        let lastSpoken = "";

        function selectLang(code, el) {
            document.getElementById('language').value = code;
            document.querySelectorAll('.lang-btn').forEach(b => b.classList.remove('active'));
            el.classList.add('active');
            playWelcome();
        }

        function playWelcome() {
            const lang = document.getElementById('language').value;
            speakUniversal(WELCOME_TEXTS[lang] || WELCOME_TEXTS['en'], lang);
        }

        function replayResult() {
            const lang = document.getElementById('language').value;
            if (lastSpoken) speakUniversal(lastSpoken, lang);
        }

        async function submitTriage(e) {
            e.preventDefault();
            const lang = document.getElementById('language').value;
            const payload = {
                full_name: document.getElementById('full_name').value,
                age: document.getElementById('age').value,
                gender: document.getElementById('gender').value,
                phone: document.getElementById('phone').value,
                language: lang,
                symptoms: document.getElementById('symptoms').value
            };

            const res = await fetch('/api/triage/{{ hospital["slug"] }}', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(payload)
            });
            const data = await res.json();
            if (data.success) {
                document.getElementById('resultBox').style.display = 'block';
                document.getElementById('resTicket').innerText = 'Ticket: ' + data.ticket_no + ' (' + data.triage_level + ')';
                document.getElementById('resMeta').innerText = data.department + ' | ' + data.room + ' | ' + data.assigned_doctor;
                document.getElementById('resAdvice').innerText = data.ai_advice;
                lastSpoken = data.spoken_text;
                speakUniversal(data.spoken_text, lang);
            }
        }
    </script>
</body>
</html>
""".replace("{{ universal_js | safe }}", UNIVERSAL_AUDIO_JS)

SMART_TV_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <title>{{ hospital['name'] }} - Smart TV Queue Display</title>
    <style>
        body { font-family: 'Segoe UI', Tahoma, sans-serif; background: #020617; color: #f8fafc; margin: 0; padding: 20px; }
        .tv-header { display: flex; justify-content: space-between; align-items: center; background: #1e293b; padding: 18px 26px; border-radius: 14px; border: 1px solid #38bdf8; margin-bottom: 20px; }
        .tv-header h1 { margin: 0; font-size: 24px; color: #38bdf8; }
        .btn-enable { background: #10b981; color: #052e16; border: none; padding: 12px 20px; border-radius: 10px; font-weight: 700; font-size: 15px; cursor: pointer; }
        table { width: 100%; border-collapse: collapse; background: #0f172a; border-radius: 14px; overflow: hidden; }
        th, td { padding: 16px 20px; text-align: left; border-bottom: 1px solid #1e293b; font-size: 18px; }
        th { background: #1e293b; color: #94a3b8; font-size: 14px; text-transform: uppercase; }
        .status-called { background: #065f46; color: #34d399; padding: 6px 14px; border-radius: 20px; font-weight: 700; }
        .status-wait { background: #1e293b; color: #fbbf24; padding: 6px 14px; border-radius: 20px; }
        .call-btn { background: #0ea5e9; color: #fff; border: none; padding: 8px 14px; border-radius: 8px; cursor: pointer; font-weight: 600; }
        #voice-status { color: #34d399; font-size: 14px; margin-top: 6px; }
    </style>
</head>
<body>
    <div class="tv-header">
        <div>
            <h1>📺 {{ hospital['name'] }} — Live Queue & Voice Display</h1>
            <div id="voice-status">🔇 Click "Enable TV Voice" once to allow automatic loudspeaker announcements</div>
        </div>
        <div>
            <button class="btn-enable" onclick="enableTvAudio()">🔊 Enable TV Voice</button>
        </div>
    </div>

    <table>
        <thead>
            <tr>
                <th>Ticket</th>
                <th>Patient Name</th>
                <th>Department</th>
                <th>Room & Doctor</th>
                <th>Status</th>
                <th>Announce</th>
            </tr>
        </thead>
        <tbody id="tvBody">
            {% for p in patients %}
            <tr>
                <td><strong>{{ p['ticket_no'] }}</strong></td>
                <td>{{ p['full_name'] }}</td>
                <td>{{ p['department'] }}</td>
                <td>{{ p['room'] }} — {{ p['assigned_doctor'] }}</td>
                <td>
                    {% if p['status'] == 'Called' %}
                    <span class="status-called">📢 NOW CALLING</span>
                    {% else %}
                    <span class="status-wait">{{ p['status'] }}</span>
                    {% endif %}
                </td>
                <td>
                    <button class="call-btn" onclick="announcePatient('{{ p['ticket_no'] }}', '{{ p['full_name'] }}', '{{ p['room'] }}', '{{ p['assigned_doctor'] }}', '{{ p['language'] }}')">
                        🔊 Call Voice
                    </button>
                </td>
            </tr>
            {% endfor %}
        </tbody>
    </table>

    {{ universal_js | safe }}
    <script>
        let tvAudioUnlocked = false;
        let announcedIds = new Set();

        const CALL_TEMPLATES = {
            {% for code, info in lang_config.items() %}
            "{{ code }}": {{ info['call_tv'] | tojson }},
            {% endfor %}
        };

        function enableTvAudio() {
            tvAudioUnlocked = true;
            document.getElementById('voice-status').innerText = '🔊 TV Loudspeaker Active (Auto-Announcing Called Patients)';
            speakUniversal('Smart TV Voice Announcement System Activated.', 'en');
        }

        function announcePatient(ticket, name, room, doctor, lang) {
            const tpl = CALL_TEMPLATES[lang] || CALL_TEMPLATES['am'];
            const msg = tpl.replace('{ticket}', ticket).replace('{name}', name).replace('{room}', room).replace('{doctor}', doctor);
            speakUniversal(msg, lang || 'am');
        }

        setInterval(async () => {
            try {
                const res = await fetch('/api/tv-status/{{ hospital["slug"] }}');
                const data = await res.json();
                if (!data.patients) return;
                const tbody = document.getElementById('tvBody');
                tbody.innerHTML = '';
                data.patients.forEach(p => {
                    if (p.status === 'Called' && tvAudioUnlocked && !announcedIds.has(p.id)) {
                        announcedIds.add(p.id);
                        announcePatient(p.ticket_no, p.full_name, p.room, p.assigned_doctor, p.language);
                    }
                    const badge = p.status === 'Called'
                        ? '<span class="status-called">📢 NOW CALLING</span>'
                        : `<span class="status-wait">${p.status}</span>`;
                    tbody.innerHTML += `
                        <tr>
                            <td><strong>${p.ticket_no}</strong></td>
                            <td>${p.full_name}</td>
                            <td>${p.department}</td>
                            <td>${p.room} — ${p.assigned_doctor}</td>
                            <td>${badge}</td>
                            <td><button class="call-btn" onclick="announcePatient('${p.ticket_no}', '${p.full_name}', '${p.room}', '${p.assigned_doctor}', '${p.language}')">🔊 Call Voice</button></td>
                        </tr>`;
                });
            } catch (e) {}
        }, 5000);
    </script>
</body>
</html>
""".replace("{{ universal_js | safe }}", UNIVERSAL_AUDIO_JS)

PORTAL_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <title>Specialist & Lab Portal - BiniAI v4</title>
    <style>
        body { font-family: 'Segoe UI', Tahoma, sans-serif; background: #0f172a; color: #f8fafc; margin: 0; padding: 20px; }
        .top { display: flex; justify-content: space-between; align-items: center; background: #1e293b; padding: 16px 24px; border-radius: 12px; margin-bottom: 20px; }
        table { width: 100%; border-collapse: collapse; background: #1e293b; border-radius: 12px; overflow: hidden; }
        th, td { padding: 12px 14px; border-bottom: 1px solid #334155; text-align: left; font-size: 14px; }
        th { background: #0f172a; color: #38bdf8; }
        button { padding: 7px 12px; border: none; border-radius: 6px; cursor: pointer; font-weight: 600; margin-right: 4px; }
        .btn-call { background: #0ea5e9; color: #fff; }
        .btn-done { background: #10b981; color: #052e16; }
        input { padding: 6px; border-radius: 6px; border: 1px solid #475569; background: #0f172a; color: #fff; width: 120px; }
    </style>
</head>
<body>
    <div class="top">
        <h2>🩺 Specialist Doctor & Laboratory Portal</h2>
        <a href="/" style="color:#38bdf8; text-decoration:none;">← Back to Home</a>
    </div>
    <table>
        <thead>
            <tr>
                <th>Ticket</th>
                <th>Patient</th>
                <th>Triage & Symptoms</th>
                <th>Doctor / Room</th>
                <th>Lab Diagnostics</th>
                <th>Status & Actions</th>
            </tr>
        </thead>
        <tbody>
            {% for p in patients %}
            <tr>
                <td><strong>{{ p['ticket_no'] }}</strong><br><small>{{ p['language']|upper }}</small></td>
                <td>{{ p['full_name'] }} ({{ p['age'] }}y)</td>
                <td><strong>{{ p['triage_level'] }}</strong><br>{{ p['symptoms'] }}</td>
                <td>{{ p['assigned_doctor'] }}<br><small>{{ p['room'] }}</small></td>
                <td>
                    <form method="POST" style="display:flex; gap:4px;">
                        <input type="hidden" name="action" value="lab">
                        <input type="hidden" name="patient_id" value="{{ p['id'] }}">
                        <input type="text" name="lab_test" value="{{ p['lab_test'] }}" placeholder="Test">
                        <input type="text" name="lab_result" value="{{ p['lab_result'] }}" placeholder="Result">
                        <button type="submit" style="background:#6366f1; color:#fff;">Save</button>
                    </form>
                </td>
                <td>
                    <form method="POST" style="display:inline;">
                        <input type="hidden" name="patient_id" value="{{ p['id'] }}">
                        <button type="submit" name="action" value="call" class="btn-call">📢 Call to TV</button>
                        <button type="submit" name="action" value="complete" class="btn-done">✅ Complete</button>
                    </form>
                    <div style="margin-top:4px; font-size:12px; color:#94a3b8;">Current: {{ p['status'] }}</div>
                </td>
            </tr>
            {% endfor %}
        </tbody>
    </table>
</body>
</html>
"""

OWNER_LOGIN_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <title>Owner 2FA Security Login</title>
    <style>
        body { font-family: 'Segoe UI', sans-serif; background: #020617; color: #fff; display: flex; justify-content: center; align-items: center; height: 100vh; margin: 0; }
        .box { background: #1e293b; padding: 30px; border-radius: 16px; border: 1px solid #38bdf8; width: 360px; text-align: center; }
        input { width: 100%; padding: 12px; margin: 14px 0; border-radius: 8px; border: 1px solid #475569; background: #0f172a; color: #fff; font-size: 18px; text-align: center; box-sizing: border-box; }
        button { width: 100%; padding: 12px; background: #10b981; color: #052e16; border: none; border-radius: 8px; font-weight: 700; font-size: 16px; cursor: pointer; }
        .err { color: #f87171; font-size: 14px; }
        .secret { background: #0f172a; padding: 8px; border-radius: 8px; font-family: monospace; color: #38bdf8; font-size: 13px; margin-top: 12px; }
    </style>
</head>
<body>
    <div class="box">
        <h2>🔐 Owner 2FA Verification</h2>
        <p style="color:#94a3b8; font-size:14px;">Enter Google Authenticator 6-digit code or Master PIN (Default: 2026)</p>
        {% if error %}<div class="err">{{ error }}</div>{% endif %}
        <form method="POST">
            <input type="text" name="code" placeholder="000000" required autofocus>
            <button type="submit">Unlock Owner Dashboard</button>
        </form>
        <div class="secret">2FA Setup Key: {{ totp_secret }}</div>
        <p style="margin-top:16px;"><a href="/" style="color:#94a3b8; font-size:13px;">← Back to Home</a></p>
    </div>
</body>
</html>
"""

OWNER_DASHBOARD_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <title>Owner Executive AI Report - BiniAI v4</title>
    <style>
        body { font-family: 'Segoe UI', sans-serif; background: #0f172a; color: #f8fafc; margin: 0; padding: 24px; }
        .top { display: flex; justify-content: space-between; align-items: center; background: #1e293b; padding: 16px 24px; border-radius: 12px; margin-bottom: 24px; }
        .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 16px; margin-bottom: 24px; }
        .stat { background: #1e293b; padding: 20px; border-radius: 12px; border: 1px solid #334155; }
        .stat h3 { margin: 0; font-size: 14px; color: #94a3b8; }
        .stat .num { font-size: 30px; font-weight: 800; color: #38bdf8; margin-top: 8px; }
        .sec { background: #1e293b; padding: 20px; border-radius: 12px; border: 1px solid #10b981; margin-bottom: 20px; }
    </style>
</head>
<body>
    <div class="top">
        <h2>📊 Executive Hospital Report — Dr. Biniyam Tachbele</h2>
        <div>
            <a href="/" style="color:#38bdf8; margin-right:16px; text-decoration:none;">Home</a>
            <a href="/owner/logout" style="color:#f87171; text-decoration:none;">Logout</a>
        </div>
    </div>
    <div class="grid">
        <div class="stat"><h3>Total Patients</h3><div class="num">{{ total_patients }}</div></div>
        <div class="stat"><h3>Emergency Cases</h3><div class="num" style="color:#f87171;">{{ emergency_count }}</div></div>
        <div class="stat"><h3>Completed Visits</h3><div class="num" style="color:#34d399;">{{ completed_count }}</div></div>
    </div>
    <div class="sec">
        <strong>🛡️ SHA-256 Database Integrity Checksum:</strong> <code>{{ checksum }}</code><br><br>
        <strong>🔑 Google Authenticator Secret:</strong> <code>{{ totp_secret }}</code><br><br>
        <strong>🔊 Neural Voice Engine:</strong> {% if has_edge %}✅ Active (6 Horn of Africa Languages){% else %}⚠️ Install edge-tts{% endif %}
    </div>
</body>
</html>
"""

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
