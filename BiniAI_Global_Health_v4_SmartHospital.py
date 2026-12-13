import os, io, re, time, hmac, struct, base64, hashlib, secrets, asyncio, sqlite3
from urllib.parse import quote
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
app.secret_key = os.environ.get("BINIAI_SECRET_KEY", "BiniAI_Global_Enterprise_v4_5_DireDawa_2026")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "biniai_v4_5_enterprise.db")

def generate_totp_secret(length=16):
    return "".join(secrets.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567") for _ in range(length))

def verify_totp(secret, token, window=1):
    token = str(token).strip()
    if not token.isdigit() or len(token) != 6:
        return False
    try:
        key = base64.b32decode(secret.upper() + "=" * ((8 - len(secret) % 8) % 8))
        counter = int(time.time() // 30)
        for step in range(-window, window + 1):
            digest = hmac.new(key, struct.pack(">Q", counter + step), hashlib.sha1).digest()
            offset = digest[-1] & 0x0F
            code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1000000
            if f"{code:06d}" == token:
                return True
        return False
    except Exception:
        return False

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def ensure_col(c, tbl, col, typ):
    c.execute(f"PRAGMA table_info({tbl})")
    if col not in [r[1] for r in c.fetchall()]:
        c.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} {typ}")

def init_db():
    conn = get_db()
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS hospitals (
        id INTEGER PRIMARY KEY AUTOINCREMENT, slug TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
        specialty TEXT NOT NULL, director TEXT NOT NULL, city TEXT NOT NULL, phone TEXT NOT NULL,
        plan TEXT DEFAULT 'Enterprise SaaS', active INTEGER DEFAULT 1)""")
    ensure_col(c, "hospitals", "plan", "TEXT DEFAULT 'Enterprise SaaS'")

    c.execute("""CREATE TABLE IF NOT EXISTS doctors (
        id INTEGER PRIMARY KEY AUTOINCREMENT, hospital_slug TEXT NOT NULL, name TEXT NOT NULL,
        department TEXT NOT NULL, room TEXT NOT NULL, phone TEXT DEFAULT '+251911000000', available INTEGER DEFAULT 1)""")
    ensure_col(c, "doctors", "phone", "TEXT DEFAULT '+251911000000'")

    c.execute("""CREATE TABLE IF NOT EXISTS patients (
        id INTEGER PRIMARY KEY AUTOINCREMENT, hospital_slug TEXT NOT NULL, ticket_no TEXT NOT NULL,
        full_name TEXT NOT NULL, age INTEGER, gender TEXT, phone TEXT, language TEXT DEFAULT 'am',
        symptoms TEXT, triage_level TEXT, department TEXT, assigned_doctor TEXT, room TEXT,
        ai_advice TEXT, lab_test TEXT DEFAULT 'None', lab_result TEXT DEFAULT 'Pending',
        prescription TEXT DEFAULT '', dosage_guide TEXT DEFAULT '', next_appointment TEXT DEFAULT '',
        reminder_sent INTEGER DEFAULT 0, status TEXT DEFAULT 'Waiting', created_at TEXT)""")
    for col, typ in [("prescription", "TEXT DEFAULT ''"), ("dosage_guide", "TEXT DEFAULT ''"),
                     ("next_appointment", "TEXT DEFAULT ''"), ("reminder_sent", "INTEGER DEFAULT 0")]:
        ensure_col(c, "patients", col, typ)

    c.execute("CREATE TABLE IF NOT EXISTS system_settings (key TEXT PRIMARY KEY, value TEXT)")

    if c.execute("SELECT COUNT(*) FROM hospitals WHERE slug='diredawa-referral'").fetchone()[0] == 0:
        c.execute("INSERT INTO hospitals (slug, name, specialty, director, city, phone, plan) VALUES (?,?,?,?,?,?,?)",
                  ("diredawa-referral", "Dire Dawa International Referral & Smart Hospital", "Multi-Specialty Hospital",
                   "Dr. Biniyam Tachbele", "Dire Dawa, Ethiopia", "+251-25-111-0000", "Flagship Enterprise"))

    if c.execute("SELECT COUNT(*) FROM doctors WHERE hospital_slug='diredawa-referral'").fetchone()[0] == 0:
        docs = [
            ("diredawa-referral", "Dr. Biniyam Tachbele", "Internal Medicine & Cardiology", "Room 101", "+251911223344"),
            ("diredawa-referral", "Dr. Selamawit Bekele", "Pediatrics & Child Health", "Room 102", "+251911223345"),
            ("diredawa-referral", "Dr. Mohammed Ahmed", "Emergency & Trauma Care", "Emergency Bay 1", "+251911223346"),
            ("diredawa-referral", "Dr. Fatuma Hassan", "Obstetrics & Gynecology", "Room 204", "+251911223347")
        ]
        c.executemany("INSERT INTO doctors (hospital_slug, name, department, room, phone) VALUES (?,?,?,?,?)", docs)

    if not c.execute("SELECT value FROM system_settings WHERE key='totp_secret'").fetchone():
        c.execute("INSERT INTO system_settings (key, value) VALUES ('totp_secret', ?)", (generate_totp_secret(),))
    if not c.execute("SELECT value FROM system_settings WHERE key='admin_pin'").fetchone():
        c.execute("INSERT INTO system_settings (key, value) VALUES ('admin_pin', '2026')")
    conn.commit()
    conn.close()

init_db()

LANG_CONFIG = {
    "am": {"name": "አማርኛ (Amharic)", "edge": "am-ET-MekdesNeural", "gtts": "am",
           "welcome": "እንኳን ወደ ድሬዳዋ ዓለም አቀፍ ሪፈራል እና ስማርት ሆስፒታል በደህና መጡ። እባክዎ ስምዎን እና የህመም ምልክትዎን ያስገቡ።",
           "call_tv": "ታካሚ ቁጥር {ticket}፣ {name}፣ እባክዎ ወደ {room}፣ {doctor} ጋር ይግቡ።"},
    "en": {"name": "English", "edge": "en-US-AriaNeural", "gtts": "en",
           "welcome": "Welcome to Dire Dawa International Referral and Smart Hospital. Please enter your name and symptoms.",
           "call_tv": "Ticket number {ticket}, {name}, please proceed to {room} to see {doctor}."},
    "om": {"name": "Afaan Oromoo", "edge": "so-SO-UbaxNeural", "gtts": "so",
           "welcome": "Baga gara Hospitaala Riferaalaa fi Ismaartii Dirree Dhawaatti nagaan dhuftan. Maqaa fi mallattoo dhukkubaa galchaa.",
           "call_tv": "Lakkoofsa dabaree {ticket}, {name}, maaloo gara {room}, {doctor} bira seenaa."},
    "so": {"name": "Af-Soomaali", "edge": "so-SO-UbaxNeural", "gtts": "so",
           "welcome": "Ku soo dhawoow Isbitaalka Caalamiga ah ee Diridhaba. Fadlan geli magacaaga iyo calaamadaha xanuunka.",
           "call_tv": "Lambarka safka {ticket}, {name}, fadlan u gudub {room}, la kulan {doctor}."},
    "ti": {"name": "ትግርኛ (Tigrinya)", "edge": "am-ET-MekdesNeural", "gtts": "am",
           "welcome": "እንቋዕ ናብ ዓለምለኻዊ ሪፈራልን ስማርትን ሆስፒታል ድሬዳዋ ብደሓን መጻእኩም። ስምኩምን ምልክት ሕማምኩምን ኣእትዉ።",
           "call_tv": "ተራ ቁጽሪ {ticket}፣ {name}፣ በጃኹም ናብ {room}፣ ናብ {doctor} እተዉ።"},
    "aa": {"name": "Qafar af (Afar)", "edge": "so-SO-UbaxNeural", "gtts": "so",
           "welcome": "Dire Dawa Baad Riferaal kee Smart Hospitaalak nagay temeeten. Ku magaq kee biyak asta culus.",
           "call_tv": "Safi ixxima {ticket}, {name}, maganak {room}, {doctor} fan culus."}
}

HEALTH_EDUTAINMENT = [
    {"lang": "አማርኛ", "title": "💧 ንጹህ ውሃ መጠጣት", "tip": "በቀን ቢያንስ 8 ብርጭቆ ውሃ መጠጣት ኩላሊትዎን እና ልብዎን ከበሽታ ይጠብቃል!"},
    {"lang": "Afaan Oromoo", "title": "🥗 Nyaata Madaalamaa", "tip": "Kuduraalee fi muduraalee guyyaa guyyaan nyaachuun dhiibbaa dhiigaa fi sukkaara irraa isin eega."},
    {"lang": "Af-Soomaali", "title": "🚶‍♂️ Jimicsiga Maalinlaha ah", "tip": "Maalin kasta 30 daqiiqo oo socod ah waxay xoojisaa wadnahaaga iyo caafimaadkaaga guud."},
    {"lang": "English", "title": "🩺 Preventive Checkups", "tip": "Scan the TV QR code on your phone to track your live queue, appointment reminders, and digital prescriptions!"}
]

def normalize_phonetics(text, lang):
    t = text.strip()
    if lang == "om":
        for a, b in [(r"dh", "d"), (r"ny", "n"), (r"ph", "p"), (r"ch", "sh")]:
            t = re.sub(a, b, t, flags=re.IGNORECASE)
    elif lang == "aa":
        t = re.sub(r"q", "k", t, flags=re.IGNORECASE)
        t = re.sub(r"c", "a", t, flags=re.IGNORECASE)
    return t

def analyze_triage(symptoms, lang="am"):
    s = (symptoms or "").lower()
    if any(k in s for k in ["chest", "bleed", "heart", "breath", "accident", "ደረት", "ደም", "ልብ", "መተንፈስ", "laphee", "laabta"]):
        tr, dp, rm, dc = "EMERGENCY (Red)", "Emergency & Trauma Care", "Emergency Bay 1", "Dr. Mohammed Ahmed"
    elif any(k in s for k in ["pregnant", "labor", "እርግዝና", "ምጥ", "ulfa", "uur", "ጥንሲ"]):
        tr, dp, rm, dc = "URGENT (Yellow)", "Obstetrics & Gynecology", "Room 204", "Dr. Fatuma Hassan"
    elif any(k in s for k in ["child", "baby", "ህጻን", "ልጅ", "daa'ima", "ilmo", "ቆልዓ"]):
        tr, dp, rm, dc = "PRIORITY (Orange)", "Pediatrics & Child Health", "Room 102", "Dr. Selamawit Bekele"
    else:
        tr, dp, rm, dc = "STANDARD (Green)", "Internal Medicine & Cardiology", "Room 101", "Dr. Biniyam Tachbele"
    adv = {
        "am": f"የAI ምርመራ፡ ሁኔታዎ {tr} ተብሎ ተለይቷል። ወደ {dp} ({rm})፣ {dc} ጋር ተመድበዋል።",
        "en": f"AI Triage: Classified as {tr}. Assigned to {dp} ({rm}) with {dc}.",
        "om": f"Sakatta'iinsa AI: Haalli keessan {tr}. Gara {dp} ({rm}), {dc} ramadamtanittu.",
        "so": f"Qiimeynta AI: Xaaladdaadu waa {tr}. Waxaa laguu diray {dp} ({rm}), {dc}.",
        "ti": f"AI መርመራ፡ ኩነታትኩም {tr}። ናብ {dp} ({rm}) ምስ {dc} ተመዲብኩም ኣለኹም።",
        "aa": f"AI Cusba: {tr}. {dp} ({rm}) kee {dc} fan ruubsime."
    }
    return tr, dp, rm, dc, adv.get(lang, adv["en"])

async def _edge_bytes(text, voice):
    comm = edge_tts.Communicate(text, voice)
    buf = bytearray()
    async for ch in comm.stream():
        if ch["type"] == "audio":
            buf.extend(ch["data"])
    return bytes(buf)

@app.route("/api/tts", methods=["GET", "POST"])
def api_tts():
    data = request.get_json(silent=True) or {}
    text = (request.args.get("text") or data.get("text") or "").strip()
    lang = (request.args.get("lang") or data.get("lang") or "am").strip().lower()
    if not text:
        return jsonify({"error": "empty"}), 400
    text = normalize_phonetics(text[:500], lang)
    cfg = LANG_CONFIG.get(lang, LANG_CONFIG["en"])
    if HAS_EDGE_TTS:
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            mp3 = loop.run_until_complete(asyncio.wait_for(_edge_bytes(text, cfg["edge"]), timeout=8.0))
            loop.close()
            if mp3 and len(mp3) > 200:
                return Response(mp3, mimetype="audio/mpeg")
        except Exception:
            pass
    if HAS_GTTS:
        try:
            tts = gTTS(text=text, lang=cfg["gtts"], slow=False)
            b = io.BytesIO()
            tts.write_to_fp(b)
            b.seek(0)
            return send_file(b, mimetype="audio/mpeg")
        except Exception:
            pass
    return jsonify({"fallback": True}), 206

@app.route("/", methods=["GET", "POST"])
def index():
    conn = get_db()
    msg = None
    if request.method == "POST" and request.form.get("action") == "add_hospital":
        name = request.form.get("name", "").strip()
        city = request.form.get("city", "Dire Dawa, Ethiopia").strip()
        director = request.form.get("director", "").strip()
        phone = request.form.get("phone", "").strip()
        plan = request.form.get("plan", "Enterprise SaaS").strip()
        if name:
            slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") + "-" + secrets.token_hex(2)
            conn.execute("INSERT INTO hospitals (slug, name, specialty, director, city, phone, plan) VALUES (?,?,?,?,?,?,?)",
                         (slug, name, "Multi-Specialty Smart Clinic", director or "Medical Director", city, phone, plan))
            conn.execute("INSERT INTO doctors (hospital_slug, name, department, room, phone) VALUES (?,?,?,?,?)",
                         (slug, director or "Dr. Chief Specialist", "General & Internal Medicine", "Room 101", phone or "+251911000000"))
            conn.commit()
            msg = f"✅ New SaaS Hospital '{name}' activated!"
    hospitals = conn.execute("SELECT * FROM hospitals WHERE active=1").fetchall()
    conn.close()
    return render_template_string(HOME_HTML, hospitals=hospitals, msg=msg)

@app.route("/care/<slug>")
def care_page(slug):
    conn = get_db()
    hosp = conn.execute("SELECT * FROM hospitals WHERE slug=?", (slug,)).fetchone()
    conn.close()
    if not hosp:
        return "Hospital not found", 404
    base_url = request.host_url.rstrip("/")
    return render_template_string(CARE_HTML, hosp=hosp, langs=LANG_CONFIG, base_url=base_url)

@app.route("/ticket/<slug>/<ticket_no>")
def mobile_ticket_qr(slug, ticket_no):
    conn = get_db()
    hosp = conn.execute("SELECT * FROM hospitals WHERE slug=?", (slug,)).fetchone()
    pat = conn.execute("SELECT * FROM patients WHERE hospital_slug=? AND ticket_no=?", (slug, ticket_no)).fetchone()
    conn.close()
    if not hosp or not pat:
        return "Ticket not found", 404
    wa_text = quote(f"🏥 {hosp['name']}\nTicket: {pat['ticket_no']}\nPatient: {pat['full_name']}\nDoctor: {pat['assigned_doctor']} ({pat['room']})\nRx/Medications: {pat['prescription'] or 'Pending'}\nDosage: {pat['dosage_guide'] or 'As directed'}\nNext Appointment: {pat['next_appointment'] or 'None'}")
    return render_template_string(MOBILE_QR_HTML, hosp=hosp, pat=pat, wa_text=wa_text)

@app.route("/api/triage/<slug>", methods=["POST"])
def api_triage(slug):
    d = request.get_json(silent=True) or {}
    name = (d.get("full_name") or "Patient").strip()
    age = d.get("age") or 30
    gender = d.get("gender") or "Male"
    phone = (d.get("phone") or "").strip()
    lang = (d.get("language") or "am").strip().lower()
    sym = (d.get("symptoms") or "General checkup").strip()
    tr, dp, rm, dc, adv = analyze_triage(sym, lang)

    conn = get_db()
    cnt = conn.execute("SELECT COUNT(*) FROM patients WHERE hospital_slug=?", (slug,)).fetchone()[0]
    tno = f"DD-{101 + cnt}"
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    conn.execute("""INSERT INTO patients (hospital_slug, ticket_no, full_name, age, gender, phone, language,
        symptoms, triage_level, department, assigned_doctor, room, ai_advice, status, created_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'Waiting',?)""",
        (slug, tno, name, age, gender, phone, lang, sym, tr, dp, dc, rm, adv, now))
    conn.commit()
    conn.close()
    qr_link = f"{request.host_url.rstrip('/')}/ticket/{slug}/{tno}"
    return jsonify({"success": True, "ticket_no": tno, "triage": tr, "dept": dp, "room": rm,
                    "doctor": dc, "advice": adv, "spoken": f"{tno}. {adv}", "qr_link": qr_link})

@app.route("/tv/<slug>")
def tv_screen(slug):
    conn = get_db()
    hosp = conn.execute("SELECT * FROM hospitals WHERE slug=?", (slug,)).fetchone()
    pats = conn.execute("SELECT * FROM patients WHERE hospital_slug=? ORDER BY id DESC LIMIT 10", (slug,)).fetchall()
    conn.close()
    if not hosp:
        return "Hospital not found", 404
    base_url = request.host_url.rstrip("/")
    return render_template_string(TV_HTML, hosp=hosp, pats=pats, langs=LANG_CONFIG,
                                  edu=HEALTH_EDUTAINMENT, base_url=base_url)

@app.route("/api/tv/<slug>")
def api_tv(slug):
    conn = get_db()
    rows = [dict(r) for r in conn.execute("SELECT * FROM patients WHERE hospital_slug=? ORDER BY id DESC LIMIT 10", (slug,)).fetchall()]
    conn.close()
    return jsonify({"patients": rows})

@app.route("/portal", methods=["GET", "POST"])
def portal():
    conn = get_db()
    if request.method == "POST":
        act = request.form.get("action")
        pid = request.form.get("pid")
        if act == "call":
            conn.execute("UPDATE patients SET status='Called' WHERE id=?", (pid,))
        elif act == "complete":
            conn.execute("UPDATE patients SET status='Completed' WHERE id=?", (pid,))
        elif act == "clinical":
            conn.execute("""UPDATE patients SET lab_test=?, lab_result=?, prescription=?, dosage_guide=?, next_appointment=? WHERE id=?""",
                         (request.form.get("lab_test", ""), request.form.get("lab_result", ""),
                          request.form.get("prescription", ""), request.form.get("dosage_guide", ""),
                          request.form.get("next_appointment", ""), pid))
        elif act == "reminded":
            conn.execute("UPDATE patients SET reminder_sent=1 WHERE id=?", (pid,))
        conn.commit()

    pats = conn.execute("SELECT * FROM patients ORDER BY id DESC LIMIT 40").fetchall()
    docs = conn.execute("SELECT * FROM doctors").fetchall()
    doc_summaries = []
    for d in docs:
        d_pats = [p for p in pats if p["assigned_doctor"] == d["name"] and p["status"] != "Completed"]
        summary_txt = f"Dr. {d['name']} ({d['department']}): You have {len(d_pats)} active patients today: " + ", ".join([f"{p['ticket_no']} {p['full_name']}" for p in d_pats])
        doc_summaries.append({"doc": d, "count": len(d_pats), "msg": quote(summary_txt)})
    conn.close()
    base_url = request.host_url.rstrip("/")
    return render_template_string(PORTAL_HTML, pats=pats, doc_summaries=doc_summaries, base_url=base_url)

@app.route("/owner", methods=["GET", "POST"])
def owner():
    conn = get_db()
    sec = conn.execute("SELECT value FROM system_settings WHERE key='totp_secret'").fetchone()["value"]
    pin = conn.execute("SELECT value FROM system_settings WHERE key='admin_pin'").fetchone()["value"]
    err = None
    if request.method == "POST":
        code = request.form.get("code", "").strip()
        if code == pin or verify_totp(sec, code):
            session["owner_ok"] = True
        else:
            err = "Invalid 2FA Code or PIN"
    if not session.get("owner_ok"):
        conn.close()
        return render_template_string(LOGIN_HTML, err=err, sec=sec)

    total = conn.execute("SELECT COUNT(*) FROM patients").fetchone()[0]
    emerg = conn.execute("SELECT COUNT(*) FROM patients WHERE triage_level LIKE 'EMERGENCY%'").fetchone()[0]
    done = conn.execute("SELECT COUNT(*) FROM patients WHERE status='Completed'").fetchone()[0]
    waiting = conn.execute("SELECT COUNT(*) FROM patients WHERE status='Waiting'").fetchone()[0]
    rx_count = conn.execute("SELECT COUNT(*) FROM patients WHERE prescription != ''").fetchone()[0]
    appt_count = conn.execute("SELECT COUNT(*) FROM patients WHERE next_appointment != ''").fetchone()[0]
    hosp_count = conn.execute("SELECT COUNT(*) FROM hospitals").fetchone()[0]

    # Department breakdown
    dept_rows = conn.execute("SELECT department, COUNT(*) as cnt FROM patients GROUP BY department").fetchall()
    conn.close()

    # Executive AI Decision Analysis (Strengths & Improvements)
    strengths = []
    improvements = []
    if total > 0 and (done / total) >= 0.5:
        strengths.append(f"High clinical throughput: {done}/{total} ({int(done/total*100)}%) patients completed treatment smoothly.")
    else:
        strengths.append("6-Language Neural Voice Triage & QR Queue tracking are actively routing patients across departments.")
    if rx_count > 0:
        strengths.append(f"Digital E-Prescription & Dosage SMS/QR guidance active for {rx_count} patients, reducing medication errors.")
    if emerg > 0:
        strengths.append(f"Rapid Emergency Red-Triage isolated {emerg} critical cases immediately to Emergency Bay 1.")

    if waiting > 3:
        improvements.append(f"Queue Bottleneck Alert: {waiting} patients currently waiting. Recommend assigning an extra OPD doctor during peak hours.")
    else:
        improvements.append("Maintain proactive follow-up SMS reminders for all chronic care patients to ensure 100% appointment adherence.")
    if total > 0 and rx_count < done:
        improvements.append("Ensure all completed visits include structured digital dosage instructions before pharmacy discharge.")

    exec_sms = quote(f"📊 BiniAI Executive Daily Report:\nHospitals: {hosp_count} | Patients: {total} (Completed: {done}, Waiting: {waiting}, Emergency: {emerg})\nStrength: {strengths[0]}\nAction Item: {improvements[0]}")
    return render_template_string(OWNER_HTML, total=total, emerg=emerg, done=done, waiting=waiting,
                                  rx_count=rx_count, appt_count=appt_count, hosp_count=hosp_count,
                                  dept_rows=dept_rows, strengths=strengths, improvements=improvements,
                                  sec=sec, exec_sms=exec_sms)

AUDIO_JS = """<script>
let aud = null;
async function speakNow(text, lang) {
    if (!text) return;
    if (aud) { aud.pause(); aud = null; }
    try {
        const r = await fetch('/api/tts', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({text, lang})});
        if (r.status === 200) {
            aud = new Audio(URL.createObjectURL(await r.blob()));
            await aud.play();
            return;
        }
    } catch(e){}
    if ('speechSynthesis' in window) {
        window.speechSynthesis.cancel();
        const u = new SpeechSynthesisUtterance(text);
        u.lang = {am:'am-ET',en:'en-US',om:'om-ET',so:'so-SO',ti:'ti-ET',aa:'aa-ET'}[lang] || 'en-US';
        window.speechSynthesis.speak(u);
    }
}
</script>"""

HOME_HTML = """<!DOCTYPE html><html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>BiniAI Global Health SaaS v4.5 Enterprise</title>
<style>
body{font-family:'Segoe UI',sans-serif;background:#0b132b;color:#f8fafc;margin:0}
.top{background:#1c2541;padding:15px 24px;display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid #3a506b;flex-wrap:wrap;gap:10px}
.top a{text-decoration:none;padding:9px 15px;border-radius:8px;font-weight:700;font-size:13px;margin-left:8px}
.wrap{max-width:1100px;margin:24px auto;padding:0 16px}
.hero{background:linear-gradient(135deg,#1e3a8a,#0f172a);border:1px solid #3b82f6;border-radius:14px;padding:24px;margin-bottom:24px}
.card{background:#1c2541;border:1px solid #334155;border-radius:12px;padding:20px;margin-bottom:14px;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px}
.btn{text-decoration:none;padding:10px 16px;border-radius:8px;font-weight:700;font-size:13px;display:inline-block;margin-right:6px}
input,select{padding:10px;border-radius:8px;border:1px solid #475569;background:#0f172a;color:#fff;margin-right:8px;margin-bottom:8px}
</style></head><body>
<div class="top">
  <div><strong style="color:#5bc0be;font-size:19px;">🌐 BiniAI Global Health SaaS v4.5</strong> <span style="background:#059669;padding:3px 9px;border-radius:12px;font-size:11px;">MULTI-HOSPITAL ENTERPRISE</span></div>
  <div>
    <a href="/portal" style="background:#10b981;color:#052e16;">🩺 Doctor, Lab, Rx & Alerts</a>
    <a href="/owner" style="background:#f59e0b;color:#451a03;">📊 Owner AI Decision Report</a>
  </div>
</div>
<div class="wrap">
  <div class="hero">
    <h2 style="margin:0 0 8px;">World-First 6-Language Neural Voice, Smart TV QR, E-Prescription & Hospital AI Suite</h2>
    <p style="margin:0;color:#cbd5e1;">Integrated OPD, Emergency, Lab, Pharmacy Dosage SMS/QR, Appointment Follow-ups, Edutainment Smart TV & Executive AI Analytics across <strong>Amharic, English, Afaan Oromoo, Af-Soomaali, Tigrinya & Qafar af</strong>.</p>
  </div>
  {% if msg %}<div style="background:#065f46;padding:12px;border-radius:8px;margin-bottom:16px;">{{ msg }}</div>{% endif %}

  <h3>🏥 Active Smart Hospitals & Clinics (Multi-Tenant SaaS)</h3>
  {% for h in hospitals %}
  <div class="card">
    <div>
      <h3 style="margin:0 0 4px;color:#38bdf8;">{{ h['name'] }} <span style="font-size:11px;background:#334155;padding:3px 8px;border-radius:10px;color:#34d399;">{{ h['plan'] }}</span></h3>
      <div style="font-size:13px;color:#94a3b8;">Director: {{ h['director'] }} | City: {{ h['city'] }} | Tel: {{ h['phone'] }}</div>
    </div>
    <div>
      <a href="/care/{{ h['slug'] }}" class="btn" style="background:#0ea5e9;color:#fff;">🗣️ 6-Lang Patient AI ↗</a>
      <a href="/tv/{{ h['slug'] }}" class="btn" style="background:#8b5cf6;color:#fff;">📺 Smart TV + QR ↗</a>
    </div>
  </div>
  {% endfor %}

  <div style="background:#1e293b;padding:20px;border-radius:12px;border:1px solid #334155;margin-top:24px;">
    <h4 style="margin:0 0 12px;color:#38bdf8;">➕ Onboard New Hospital / Clinic Branch (SaaS Rental)</h4>
    <form method="POST">
      <input type="hidden" name="action" value="add_hospital">
      <input type="text" name="name" placeholder="Hospital / Clinic Name" required>
      <input type="text" name="director" placeholder="Medical Director">
      <input type="text" name="city" placeholder="City (e.g. Dire Dawa, Harar, Jigjiga)">
      <input type="text" name="phone" placeholder="Phone (+251...)">
      <select name="plan"><option>Enterprise SaaS ($299/mo)</option><option>Clinic Pro ($149/mo)</option></select>
      <button type="submit" style="padding:10px 18px;background:#10b981;color:#052e16;border:none;border-radius:8px;font-weight:700;cursor:pointer;">🚀 Deploy Hospital</button>
    </form>
  </div>
</div></body></html>"""

CARE_HTML = """<!DOCTYPE html><html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{ hosp['name'] }} - 6-Lang Patient AI</title>
<style>
body{font-family:'Segoe UI',sans-serif;background:#0f172a;color:#f8fafc;margin:0}
.hd{background:#1e293b;padding:14px 20px;display:flex;justify-content:space-between;align-items:center}
.wrap{max-width:820px;margin:20px auto;padding:0 16px}
.lgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px;margin:12px 0}
.lbtn{background:#1e293b;border:2px solid #334155;padding:11px;border-radius:10px;text-align:center;cursor:pointer;font-weight:700}
.lbtn.active{border-color:#0ea5e9;background:#0c4a6e}
.box{background:#1e293b;padding:20px;border-radius:14px;border:1px solid #334155}
input,select,textarea{width:100%;padding:11px;border-radius:8px;border:1px solid #475569;background:#0f172a;color:#fff;margin:6px 0 12px;box-sizing:border-box}
.btn{background:#10b981;color:#052e16;border:none;padding:14px;border-radius:10px;font-weight:800;font-size:16px;width:100%;cursor:pointer}
.res{display:none;background:#064e3b;border:1px solid #10b981;padding:18px;border-radius:12px;margin-top:16px}
</style></head><body>
<div class="hd"><strong style="color:#38bdf8;">🏥 {{ hosp['name'] }}</strong><div><a href="/tv/{{ hosp['slug'] }}" style="color:#a78bfa;margin-right:12px;">📺 Smart TV</a><a href="/" style="color:#94a3b8;">← Home</a></div></div>
<div class="wrap"><div class="box">
  <strong>1. Select Language / ቋንቋ ይምረጡ (6 Neural Voices)</strong>
  <div class="lgrid">
    {% for k, v in langs.items() %}
    <div class="lbtn {% if k=='am' %}active{% endif %}" onclick="setL('{{ k }}', this)">{{ v['name'] }}</div>
    {% endfor %}
  </div>
  <form onsubmit="goTriage(event)">
    <input type="hidden" id="lang" value="am">
    <label>Full Name / ሙሉ ስም</label><input id="fn" required placeholder="e.g. Abebe Kebede">
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;">
      <div><label>Age / እድሜ</label><input id="age" type="number" value="30"></div>
      <div><label>Gender / ጾታ</label><select id="gen"><option>Male</option><option>Female</option></select></div>
    </div>
    <label>Phone (For Appointment & Dosage SMS/WhatsApp) / ስልክ ቁጥር</label><input id="ph" placeholder="+2519...">
    <label>Symptoms / የህመም ምልክቶች</label><textarea id="sym" rows="3" required placeholder="Describe symptoms..."></textarea>
    <button class="btn" type="submit">🩺 Get AI Triage, Voice Ticket & Mobile QR</button>
  </form>
  <div id="res" class="res">
    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;">
      <div>
        <div id="rT" style="font-size:24px;font-weight:800;color:#34d399;"></div>
        <div id="rM" style="font-weight:700;margin:6px 0;"></div>
        <p id="rA"></p>
        <a id="rLink" href="#" target="_blank" style="color:#38bdf8;font-weight:700;">📱 Open Digital Ticket, Rx & Follow-up Page ↗</a>
      </div>
      <div style="background:#fff;padding:8px;border-radius:10px;text-align:center;">
        <img id="rQr" src="" width="130" height="130" alt="QR Code"><div style="color:#0f172a;font-size:11px;font-weight:700;">Scan for Mobile Pass</div>
      </div>
    </div>
  </div>
</div></div>
{{ audio_js | safe }}
<script>
const W = { {% for k, v in langs.items() %}"{{ k }}": {{ v['welcome'] | tojson }},{% endfor %} };
function setL(c, el){
  document.getElementById('lang').value = c;
  document.querySelectorAll('.lbtn').forEach(b=>b.classList.remove('active'));
  el.classList.add('active');
  speakNow(W[c], c);
}
async function goTriage(e){
  e.preventDefault();
  const lang = document.getElementById('lang').value;
  const r = await fetch('/api/triage/{{ hosp["slug"] }}', {method:'POST', headers:{'Content-Type':'application/json'},
    body:JSON.stringify({full_name:fn.value, age:age.value, gender:gen.value, phone:ph.value, language:lang, symptoms:sym.value})});
  const d = await r.json();
  if(d.success){
    res.style.display='block';
    rT.innerText = 'Ticket: ' + d.ticket_no + ' (' + d.triage + ')';
    rM.innerText = d.dept + ' | ' + d.room + ' | ' + d.doctor;
    rA.innerText = d.advice;
    rLink.href = d.qr_link;
    rQr.src = 'https://api.qrserver.com/v1/create-qr-code/?size=150x150&data=' + encodeURIComponent(d.qr_link);
    speakNow(d.spoken, lang);
  }
}
</script></body></html>""".replace("{{ audio_js | safe }}", AUDIO_JS)

MOBILE_QR_HTML = """<!DOCTYPE html><html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Digital Patient Pass - {{ pat['ticket_no'] }}</title>
<style>
body{font-family:'Segoe UI',sans-serif;background:#0f172a;color:#f8fafc;margin:0;padding:16px}
.card{max-width:480px;margin:auto;background:#1e293b;border:1px solid #38bdf8;border-radius:16px;padding:22px}
.pill{background:#065f46;color:#34d399;padding:4px 12px;border-radius:20px;font-weight:700;font-size:13px}
.sec{background:#0f172a;padding:14px;border-radius:10px;margin-top:12px;border:1px solid #334155}
.wa{display:block;text-align:center;background:#22c55e;color:#052e16;text-decoration:none;padding:12px;border-radius:10px;font-weight:800;margin-top:14px}
</style></head><body><div class="card">
  <div style="display:flex;justify-content:space-between;align-items:center;">
    <strong style="color:#38bdf8;">🏥 {{ hosp['name'] }}</strong><span class="pill">{{ pat['status'] }}</span>
  </div>
  <h1 style="margin:12px 0 4px;color:#34d399;">{{ pat['ticket_no'] }} — {{ pat['full_name'] }}</h1>
  <div style="color:#94a3b8;font-size:14px;">{{ pat['department'] }} | <strong>{{ pat['room'] }}</strong> | {{ pat['assigned_doctor'] }}</div>

  <div class="sec">
    <strong style="color:#38bdf8;">💊 E-Prescription & Medication Usage Guide:</strong><br>
    <div><strong>Medications:</strong> {{ pat['prescription'] or 'Pending Doctor Review' }}</div>
    <div><strong>Dosage & Timing:</strong> {{ pat['dosage_guide'] or 'Follow pharmacist instructions' }}</div>
  </div>

  <div class="sec">
    <strong style="color:#fbbf24;">📅 Follow-Up Appointment Reminder:</strong><br>
    <div>{{ pat['next_appointment'] or 'No follow-up date scheduled yet' }}</div>
  </div>

  <div class="sec">
    <strong style="color:#a78bfa;">🔬 Laboratory Results:</strong><br>
    <div>{{ pat['lab_test'] }}: <strong>{{ pat['lab_result'] }}</strong></div>
  </div>

  <a class="wa" href="https://wa.me/{{ (pat['phone'] or '')|replace('+','')|replace(' ','') }}?text={{ wa_text }}" target="_blank">📲 Send Prescription & Appointment to WhatsApp / SMS</a>
</div></body></html>"""

TV_HTML = """<!DOCTYPE html><html><head><meta charset="UTF-8"><title>Smart TV & Edutainment - {{ hosp['name'] }}</title>
<style>
body{font-family:'Segoe UI',sans-serif;background:#020617;color:#f8fafc;margin:0;padding:18px}
.top{display:flex;justify-content:space-between;align-items:center;background:#1e293b;padding:16px 22px;border-radius:14px;border:1px solid #38bdf8;margin-bottom:16px}
.layout{display:grid;grid-template-columns:2.2fr 1fr;gap:16px}
table{width:100%;border-collapse:collapse;background:#0f172a;border-radius:12px;overflow:hidden}
th,td{padding:14px;border-bottom:1px solid #1e293b;text-align:left;font-size:17px}
th{background:#1e293b;color:#38bdf8;font-size:13px}
.side{display:flex;flex-direction:column;gap:14px}
.qbox{background:#1e293b;border:1px solid #10b981;border-radius:14px;padding:18px;text-align:center}
.edu{background:linear-gradient(135deg,#312e81,#1e1b4b);border:1px solid #818cf8;border-radius:14px;padding:18px}
.called{background:#065f46;color:#34d399;padding:5px 12px;border-radius:16px;font-weight:800}
</style></head><body>
<div class="top">
  <div><h2 style="margin:0;color:#38bdf8;">📺 {{ hosp['name'] }} — Smart Queue, QR & Health Edutainment TV</h2><small id="vst" style="color:#34d399;">Click Enable TV Voice once for automatic loudspeaker calls</small></div>
  <button onclick="unlockTv()" style="background:#10b981;color:#052e16;border:none;padding:12px 18px;border-radius:10px;font-weight:800;cursor:pointer;">🔊 Enable TV Voice</button>
</div>
<div class="layout">
  <div>
    <table><thead><tr><th>Ticket</th><th>Patient</th><th>Room & Doctor</th><th>Status</th><th>Voice</th></tr></thead>
    <tbody id="tvb">
      {% for p in pats %}
      <tr>
        <td><strong>{{ p['ticket_no'] }}</strong></td><td>{{ p['full_name'] }}</td><td>{{ p['room'] }} ({{ p['assigned_doctor'] }})</td>
        <td>{% if p['status']=='Called' %}<span class="called">📢 CALLING</span>{% else %}{{ p['status'] }}{% endif %}</td>
        <td><button onclick="callP('{{ p['ticket_no'] }}','{{ p['full_name'] }}','{{ p['room'] }}','{{ p['assigned_doctor'] }}','{{ p['language'] }}')" style="background:#0ea5e9;color:#fff;border:none;padding:6px 12px;border-radius:6px;cursor:pointer;">🔊 Call</button></td>
      </tr>
      {% endfor %}
    </tbody></table>
  </div>
  <div class="side">
    <div class="qbox">
      <strong style="color:#34d399;font-size:16px;">📱 Scan for Mobile Service & Queue</strong>
      <div style="background:#fff;padding:10px;border-radius:12px;display:inline-block;margin:10px 0;">
        <img src="https://api.qrserver.com/v1/create-qr-code/?size=160x160&data={{ base_url }}/care/{{ hosp['slug'] }}" width="150" height="150">
      </div>
      <div style="font-size:13px;color:#cbd5e1;">Scan with your phone camera to register in 6 languages, track queue & get digital prescriptions!</div>
    </div>
    <div class="edu">
      <div style="font-size:12px;color:#a5b4fc;font-weight:700;">🎓 HEALTH EDUTAINMENT / የጤና ትምህርት</div>
      <h3 id="eduT" style="margin:8px 0;color:#fff;">{{ edu[0]['title'] }}</h3>
      <p id="eduB" style="margin:0;color:#e0e7ff;line-height:1.5;font-size:15px;">{{ edu[0]['tip'] }}</p>
    </div>
  </div>
</div>
{{ audio_js | safe }}
<script>
let unlocked = false, seen = new Set(), eduIdx = 0;
const EDU = {{ edu | tojson }};
const TPL = { {% for k, v in langs.items() %}"{{ k }}": {{ v['call_tv'] | tojson }},{% endfor %} };
function unlockTv(){ unlocked = true; vst.innerText = '🔊 Loudspeaker Active'; speakNow('Smart TV Voice & Edutainment Active.', 'en'); }
function callP(t, n, r, d, l){
  const m = (TPL[l]||TPL['am']).replace('{ticket}',t).replace('{name}',n).replace('{room}',r).replace('{doctor}',d);
  speakNow(m, l||'am');
}
setInterval(()=>{
  eduIdx = (eduIdx + 1) % EDU.length;
  eduT.innerText = EDU[eduIdx].title + ' (' + EDU[eduIdx].lang + ')';
  eduB.innerText = EDU[eduIdx].tip;
}, 8000);
setInterval(async ()=>{
  try {
    const r = await fetch('/api/tv/{{ hosp["slug"] }}');
    const d = await r.json();
    tvb.innerHTML = '';
    d.patients.forEach(p=>{
      if(p.status==='Called' && unlocked && !seen.has(p.id)){ seen.add(p.id); callP(p.ticket_no, p.full_name, p.room, p.assigned_doctor, p.language); }
      const st = p.status==='Called' ? '<span class="called">📢 CALLING</span>' : p.status;
      tvb.innerHTML += `<tr><td><strong>${p.ticket_no}</strong></td><td>${p.full_name}</td><td>${p.room} (${p.assigned_doctor})</td><td>${st}</td><td><button onclick="callP('${p.ticket_no}','${p.full_name}','${p.room}','${p.assigned_doctor}','${p.language}')" style="background:#0ea5e9;color:#fff;border:none;padding:6px 12px;border-radius:6px;">🔊 Call</button></td></tr>`;
    });
  } catch(e){}
}, 5000);
</script></body></html>""".replace("{{ audio_js | safe }}", AUDIO_JS)

PORTAL_HTML = """<!DOCTYPE html><html><head><meta charset="UTF-8"><title>Specialist, Lab, Rx & Follow-up Portal</title>
<style>
body{font-family:'Segoe UI',sans-serif;background:#0f172a;color:#f8fafc;margin:0;padding:18px}
.top{display:flex;justify-content:space-between;align-items:center;background:#1e293b;padding:14px 20px;border-radius:12px;margin-bottom:18px}
.doc-bar{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px;margin-bottom:20px}
.dcard{background:#1e293b;border:1px solid #38bdf8;border-radius:12px;padding:14px}
table{width:100%;border-collapse:collapse;background:#1e293b;border-radius:12px;overflow:hidden}
th,td{padding:10px;border-bottom:1px solid #334155;text-align:left;font-size:13px;vertical-align:top}
th{background:#020617;color:#38bdf8}
input{padding:6px;border-radius:6px;border:1px solid #475569;background:#0f172a;color:#fff;width:100%;margin-bottom:4px;box-sizing:border-box}
.btn{padding:6px 10px;border:none;border-radius:6px;font-weight:700;cursor:pointer;font-size:12px;text-decoration:none;display:inline-block;margin-top:3px}
</style></head><body>
<div class="top"><strong>🩺 Integrated Clinical, Lab, E-Prescription & Appointment Alert Portal</strong><a href="/" style="color:#38bdf8;">← Home</a></div>

<h4 style="margin:0 0 10px;color:#34d399;">📲 Daily Specialist Patient Roster Alerts (Send to Doctor's Phone)</h4>
<div class="doc-bar">
  {% for ds in doc_summaries %}
  <div class="dcard">
    <strong>{{ ds['doc']['name'] }}</strong><br><small style="color:#94a3b8;">{{ ds['doc']['department'] }} ({{ ds['doc']['room'] }})</small>
    <div style="margin:8px 0;font-weight:700;color:#38bdf8;">Active Patients Today: {{ ds['count'] }}</div>
    <a class="btn" style="background:#22c55e;color:#052e16;" href="https://wa.me/{{ ds['doc']['phone']|replace('+','') }}?text={{ ds['msg'] }}" target="_blank">📲 Send Roster to Doctor</a>
  </div>
  {% endfor %}
</div>

<table><thead><tr><th>Ticket & Patient</th><th>Triage & Symptoms</th><th>Lab, E-Prescription & Dosage Guide</th><th>Follow-Up Appointment</th><th>Queue Actions</th></tr></thead>
<tbody>
{% for p in pats %}
<tr>
  <td><strong>{{ p['ticket_no'] }}</strong> — {{ p['full_name'] }}<br><small>{{ p['phone'] }} | {{ p['language']|upper }}</small><br>
      <a href="/ticket/{{ p['hospital_slug'] }}/{{ p['ticket_no'] }}" target="_blank" style="color:#38bdf8;font-size:11px;">📱 Mobile QR Pass ↗</a></td>
  <td><strong>{{ p['triage_level'] }}</strong><br>{{ p['symptoms'] }}<br><small style="color:#94a3b8;">{{ p['assigned_doctor'] }}</small></td>
  <td colspan="2">
    <form method="POST" style="display:grid;grid-template-columns:1.5fr 1fr;gap:8px;">
      <input type="hidden" name="action" value="clinical"><input type="hidden" name="pid" value="{{ p['id'] }}">
      <div>
        <input name="lab_test" value="{{ p['lab_test'] }}" placeholder="Lab Test (e.g. CBC, Malaria)">
        <input name="lab_result" value="{{ p['lab_result'] }}" placeholder="Lab Result">
        <input name="prescription" value="{{ p['prescription'] }}" placeholder="💊 Prescribed Drugs (e.g. Amoxicillin 500mg)">
        <input name="dosage_guide" value="{{ p['dosage_guide'] }}" placeholder="🕒 Dosage Guide (e.g. 1 tab 3x/day after food)">
      </div>
      <div>
        <input type="date" name="next_appointment" value="{{ p['next_appointment'] }}">
        <button type="submit" class="btn" style="background:#6366f1;color:#fff;width:100%;">💾 Save Rx & Appt</button>
        {% if p['phone'] %}
        <a class="btn" style="background:#22c55e;color:#052e16;width:100%;text-align:center;box-sizing:border-box;"
           href="https://wa.me/{{ p['phone']|replace('+','')|replace(' ','') }}?text=Hello%20{{ p['full_name'] }},%20Prescription:%20{{ p['prescription'] }}%20({{ p['dosage_guide'] }}).%20Next%20Appointment:%20{{ p['next_appointment'] }}%20Link:%20{{ base_url }}/ticket/{{ p['hospital_slug'] }}/{{ p['ticket_no'] }}" target="_blank">
           📲 Send Rx & Reminder to Patient
        </a>
        {% endif %}
      </div>
    </form>
  </td>
  <td>
    <form method="POST">
      <input type="hidden" name="pid" value="{{ p['id'] }}">
      <button name="action" value="call" class="btn" style="background:#0ea5e9;color:#fff;width:100%;">📢 Call TV</button>
      <button name="action" value="complete" class="btn" style="background:#10b981;color:#052e16;width:100%;">✅ Complete</button>
    </form>
    <div style="font-size:11px;margin-top:4px;color:#fbbf24;">Status: {{ p['status'] }}</div>
  </td>
</tr>
{% endfor %}
</tbody></table></body></html>"""

LOGIN_HTML = """<!DOCTYPE html><html><head><meta charset="UTF-8"><title>Owner 2FA Login</title>
<style>body{font-family:'Segoe UI',sans-serif;background:#020617;color:#fff;display:flex;justify-content:center;align-items:center;height:100vh;margin:0}
.b{background:#1e293b;padding:28px;border-radius:14px;border:1px solid #38bdf8;width:340px;text-align:center}
input{width:100%;padding:12px;margin:12px 0;border-radius:8px;border:1px solid #475569;background:#0f172a;color:#fff;font-size:18px;text-align:center;box-sizing:border-box}
button{width:100%;padding:12px;background:#10b981;color:#052e16;border:none;border-radius:8px;font-weight:800;cursor:pointer}</style></head>
<body><div class="b"><h2>🔐 Owner Executive 2FA</h2><p style="font-size:13px;color:#94a3b8;">Enter 6-digit Authenticator Code or PIN (Default: 2026)</p>
{% if err %}<div style="color:#f87171;">{{ err }}</div>{% endif %}
<form method="POST"><input name="code" placeholder="000000" required autofocus><button type="submit">Unlock AI Report</button></form>
<div style="font-size:12px;color:#38bdf8;margin-top:10px;">2FA Key: {{ sec }}</div><br><a href="/" style="color:#94a3b8;font-size:13px;">← Home</a></div></body></html>"""

OWNER_HTML = """<!DOCTYPE html><html><head><meta charset="UTF-8"><title>Owner Executive AI Decision Report</title>
<style>
body{font-family:'Segoe UI',sans-serif;background:#0f172a;color:#f8fafc;margin:0;padding:22px}
.top{display:flex;justify-content:space-between;align-items:center;background:#1e293b;padding:16px 22px;border-radius:12px;margin-bottom:20px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin-bottom:20px}
.st{background:#1e293b;padding:16px;border-radius:12px;border:1px solid #334155}
.st .n{font-size:28px;font-weight:800;color:#38bdf8;margin-top:4px}
.ai-box{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-bottom:20px}
.card{background:#1e293b;padding:18px;border-radius:12px;border:1px solid #334155}
</style></head><body>
<div class="top">
  <strong>📊 Executive AI Hospital Analytics & Decision Report</strong>
  <div>
    <a href="https://wa.me/?text={{ exec_sms }}" target="_blank" style="background:#22c55e;color:#052e16;padding:8px 14px;border-radius:8px;text-decoration:none;font-weight:800;font-size:13px;margin-right:10px;">📲 Send Daily Report to Owner Phone</a>
    <a href="/" style="color:#38bdf8;text-decoration:none;">← Home</a>
  </div>
</div>
<div class="grid">
  <div class="st"><small>SaaS Hospitals</small><div class="n">{{ hosp_count }}</div></div>
  <div class="st"><small>Total Patients</small><div class="n">{{ total }}</div></div>
  <div class="st"><small>Completed</small><div class="n" style="color:#34d399;">{{ done }}</div></div>
  <div class="st"><small>Waiting</small><div class="n" style="color:#fbbf24;">{{ waiting }}</div></div>
  <div class="st"><small>Emergency</small><div class="n" style="color:#f87171;">{{ emerg }}</div></div>
  <div class="st"><small>E-Prescriptions</small><div class="n" style="color:#a78bfa;">{{ rx_count }}</div></div>
  <div class="st"><small>Follow-up Appts</small><div class="n" style="color:#38bdf8;">{{ appt_count }}</div></div>
</div>
<div class="ai-box">
  <div class="card" style="border-color:#10b981;">
    <h3 style="margin-top:0;color:#34d399;">✅ Daily System Strengths (ጠንካራ ጎኖች)</h3>
    <ul>{% for s in strengths %}<li style="margin-bottom:8px;">{{ s }}</li>{% endfor %}</ul>
  </div>
  <div class="card" style="border-color:#f59e0b;">
    <h3 style="margin-top:0;color:#fbbf24;">⚠️ Areas for Improvement (መታረም ያለባቸው ጉዳዮች)</h3>
    <ul>{% for i in improvements %}<li style="margin-bottom:8px;">{{ i }}</li>{% endfor %}</ul>
  </div>
</div>
<div class="card">
  <h3 style="margin-top:0;color:#38bdf8;">🏥 Department-by-Department Daily Statistics</h3>
  <ul>{% for d in dept_rows %}<li><strong>{{ d['department'] }}:</strong> {{ d['cnt'] }} patients</li>{% else %}<li>No patient records yet today.</li>{% endfor %}</ul>
</div></body></html>"""

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)
