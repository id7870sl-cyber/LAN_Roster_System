Set-Location "E:\AI_資料夾\LAN_Roster_System"
New-Item -ItemType Directory -Force -Path "templates" | Out-Null
@'
import os, socket, sqlite3, threading, calendar
from datetime import datetime, date
from flask import Flask, render_template, request, jsonify

app = Flask("LAN_Roster_System")
DB_PATH = os.path.join(os.getcwd(), "local_test_data/roster.db")
db_lock = threading.Lock()
SHIFT_TYPES = ["日班", "夜班", "休假", "特休", "加班"]
TEAMS = ["A班", "B班", "C班", "D班"]

def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn

def write_log(cur, action_type, target_info, detail, client_ip):
    cur.execute(
        "INSERT INTO audit_logs (created_at, action_type, target_info, detail, client_ip) VALUES (?, ?, ?, ?, ?)",
        (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), action_type, target_info, detail, client_ip)
    )

def init_db():
    with db_lock:
        conn = get_db()
        cur = conn.cursor()
        cur.execute("CREATE TABLE IF NOT EXISTS employees (id INTEGER PRIMARY KEY AUTOINCREMENT, emp_name TEXT UNIQUE NOT NULL, team TEXT NOT NULL, sort_order INTEGER NOT NULL)")
        cur.execute("CREATE TABLE IF NOT EXISTS schedules (id INTEGER PRIMARY KEY AUTOINCREMENT, emp_name TEXT NOT NULL, shift_date TEXT NOT NULL, shift_type TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(emp_name, shift_date))")
        cur.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        cur.execute("CREATE TABLE IF NOT EXISTS audit_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, action_type TEXT NOT NULL, target_info TEXT NOT NULL, detail TEXT NOT NULL, client_ip TEXT NOT NULL)")
        if cur.execute("SELECT COUNT(*) FROM employees").fetchone()[0] == 0:
            order = 1
            for t in TEAMS:
                for i in range(1, 13):
                    cur.execute("INSERT INTO employees (emp_name, team, sort_order) VALUES (?, ?, ?)", (f"{t}-{i:02d}", t, order))
                    order += 1
        for k, v in {"admin_password": "1234", "max_leave_per_shift": "2", "max_ot_per_shift": "3", "max_ot_days_per_month": "4"}.items():
            cur.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))
        conn.commit()
        conn.close()

def get_settings(cur):
    return {r["key"]: r["value"] for r in cur.execute("SELECT key, value FROM settings").fetchall()}

def check_pwd(cur, pwd):
    return pwd == get_settings(cur).get("admin_password", "1234")

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/api/roster")
def api_roster():
    year = int(request.args.get("year", datetime.now().year))
    month = int(request.args.get("month", datetime.now().month))
    days = calendar.monthrange(year, month)[1]
    conn = get_db()
    cur = conn.cursor()
    emps = [dict(r) for r in cur.execute("SELECT emp_name, team, sort_order FROM employees ORDER BY sort_order ASC").fetchall()]
    rows = cur.execute("SELECT emp_name, shift_date, shift_type FROM schedules WHERE shift_date LIKE ?", (f"{year:04d}-{month:02d}-%",)).fetchall()
    scheds = {}
    ot_cnt = {e["emp_name"]: 0 for e in emps}
    for r in rows:
        scheds[f"{r['emp_name']}|{r['shift_date']}"] = r["shift_type"]
        if r["shift_type"] == "加班" and r["emp_name"] in ot_cnt:
            ot_cnt[r["emp_name"]] += 1
    stats = {}
    for d in range(1, days + 1):
        ds = f"{year:04d}-{month:02d}-{d:02d}"
        stats[ds] = {
            "day": sum(1 for e in emps if scheds.get(f"{e['emp_name']}|{ds}") == "日班"),
            "night": sum(1 for e in emps if scheds.get(f"{e['emp_name']}|{ds}") == "夜班")
        }
    s = get_settings(cur)
    conn.close()
    return jsonify({
        "year": year, "month": month, "days_in_month": days, "employees": emps,
        "schedules": scheds, "ot_counts": ot_cnt, "daily_stats": stats,
        "settings": {
            "max_leave_per_shift": int(s.get("max_leave_per_shift", 2)),
            "max_ot_per_shift": int(s.get("max_ot_per_shift", 3)),
            "max_ot_days_per_month": int(s.get("max_ot_days_per_month", 4))
        }
    })
'@ | Set-Content -Path "app.py" -Encoding UTF8
@'
@app.route("/api/verify_password", methods=["POST"])
def api_verify_password():
    pwd = (request.get_json(silent=True) or {}).get("password", "")
    conn = get_db()
    ok = check_pwd(conn.cursor(), pwd)
    conn.close()
    return jsonify({"ok": True}) if ok else (jsonify({"error": "密碼錯誤"}), 401)

@app.route("/api/update_shift", methods=["POST"])
def api_update_shift():
    data = request.get_json(silent=True) or {}
    pwd = request.headers.get("X-Admin-Password") or data.get("password", "")
    emp, sdate, nshift = data.get("emp_name", ""), data.get("shift_date", ""), data.get("shift_type", "")
    if nshift not in SHIFT_TYPES and nshift != "":
        return jsonify({"error": "無效班別"}), 400
    with db_lock:
        conn = get_db()
        cur = conn.cursor()
        if not check_pwd(cur, pwd):
            conn.close()
            return jsonify({"error": "管理員密碼錯誤"}), 401
        erow = cur.execute("SELECT team FROM employees WHERE emp_name = ?", (emp,)).fetchone()
        if not erow:
            conn.close()
            return jsonify({"error": "找不到員工"}), 404
        team = erow["team"]
        s = get_settings(cur)
        if nshift in ("休假", "特休"):
            c = cur.execute("SELECT COUNT(*) FROM schedules sc JOIN employees e ON sc.emp_name=e.emp_name WHERE e.team=? AND sc.shift_date=? AND sc.shift_type IN ('休假','特休') AND sc.emp_name!=?", (team, sdate, emp)).fetchone()[0]
            if c + 1 > int(s.get("max_leave_per_shift", 2)):
                conn.close()
                return jsonify({"error": f"{team} 在 {sdate} 請假/特休已達上限 ({s['max_leave_per_shift']}人)"}), 400
        if nshift == "加班":
            cd = cur.execute("SELECT COUNT(*) FROM schedules sc JOIN employees e ON sc.emp_name=e.emp_name WHERE e.team=? AND sc.shift_date=? AND sc.shift_type='加班' AND sc.emp_name!=?", (team, sdate, emp)).fetchone()[0]
            if cd + 1 > int(s.get("max_ot_per_shift", 3)):
                conn.close()
                return jsonify({"error": f"{team} 在 {sdate} 加班已達上限 ({s['max_ot_per_shift']}人)"}), 400
            cm = cur.execute("SELECT COUNT(*) FROM schedules WHERE emp_name=? AND shift_date LIKE ? AND shift_type='加班' AND shift_date!=?", (emp, sdate[:7] + "%", sdate)).fetchone()[0]
            if cm + 1 > int(s.get("max_ot_days_per_month", 4)):
                conn.close()
                return jsonify({"error": f"{emp} 本月加班已達上限 ({s['max_ot_days_per_month']}天)"}), 400
        orow = cur.execute("SELECT shift_type FROM schedules WHERE emp_name=? AND shift_date=?", (emp, sdate)).fetchone()
        oshift = orow["shift_type"] if orow else "未排班"
        now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if nshift == "":
            cur.execute("DELETE FROM schedules WHERE emp_name=? AND shift_date=?", (emp, sdate))
            nlabel = "未排班"
        else:
            cur.execute("INSERT INTO schedules (emp_name, shift_date, shift_type, updated_at) VALUES (?, ?, ?, ?) ON CONFLICT(emp_name, shift_date) DO UPDATE SET shift_type=excluded.shift_type, updated_at=excluded.updated_at", (emp, sdate, nshift, now_s))
            nlabel = nshift
        if oshift != nlabel:
            write_log(cur, "單格改班", f"{emp} ({sdate})", f"{sdate} [{emp}]：{oshift} -> {nlabel}", request.remote_addr or "unknown")
        conn.commit()
        conn.close()
        return jsonify({"ok": True})

@app.route("/api/generate_4x2", methods=["POST"])
def api_generate_4x2():
    data = request.get_json(silent=True) or {}
    pwd = request.headers.get("X-Admin-Password") or data.get("password", "")
    year, month = int(data.get("year", datetime.now().year)), int(data.get("month", datetime.now().month))
    ctype = data.get("cycle_type", "8day_rotate")
    with db_lock:
        conn = get_db()
        cur = conn.cursor()
        if not check_pwd(cur, pwd):
            conn.close()
            return jsonify({"error": "管理員密碼錯誤"}), 401
        emps = cur.execute("SELECT emp_name, team FROM employees").fetchall()
        days = calendar.monthrange(year, month)[1]
        base_d = date(2026, 1, 1)
        now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        p8 = ["日班", "日班", "休假", "休假", "夜班", "夜班", "休假", "休假"]
        o8 = {"A班": 0, "B班": 2, "C班": 4, "D班": 6}
        o4 = {"A班": 0, "B班": 2, "C班": 0, "D班": 2}
        for d in range(1, days + 1):
            delta = (date(year, month, d) - base_d).days
            ds = f"{year:04d}-{month:02d}-{d:02d}"
            for e in emps:
                t = e["team"]
                if ctype == "4day_fixed":
                    idx = (delta + o4.get(t, 0)) % 4
                    st = ["日班", "日班", "休假", "休假"][idx] if t in ("A班", "B班") else ["夜班", "夜班", "休假", "休假"][idx]
                else:
                    st = p8[(delta + o8.get(t, 0)) % 8]
                cur.execute("INSERT INTO schedules (emp_name, shift_date, shift_type, updated_at) VALUES (?, ?, ?, ?) ON CONFLICT(emp_name, shift_date) DO UPDATE SET shift_type=excluded.shift_type, updated_at=excluded.updated_at", (e["emp_name"], ds, st, now_s))
        write_log(cur, "自動排班", f"{year:04d}-{month:02d}", f"產生 {year}年{month}月 4班2輪排班（{ctype}）", request.remote_addr or "unknown")
        conn.commit()
        conn.close()
        return jsonify({"ok": True})

@app.route("/api/settings", methods=["POST"])
def api_settings():
    data = request.get_json(silent=True) or {}
    pwd = request.headers.get("X-Admin-Password") or data.get("password", "")
    npwd = data.get("new_password", "").strip()
    ml, mos, mom = int(data.get("max_leave_per_shift", 2)), int(data.get("max_ot_per_shift", 3)), int(data.get("max_ot_days_per_month", 4))
    with db_lock:
        conn = get_db()
        cur = conn.cursor()
        if not check_pwd(cur, pwd):
            conn.close()
            return jsonify({"error": "原密碼錯誤"}), 401
        cur.execute("UPDATE settings SET value=? WHERE key='max_leave_per_shift'", (str(ml),))
        cur.execute("UPDATE settings SET value=? WHERE key='max_ot_per_shift'", (str(mos),))
        cur.execute("UPDATE settings SET value=? WHERE key='max_ot_days_per_month'", (str(mom),))
        msg = f"上限更新：請假={ml}人、加班={mos}人、月加班={mom}天"
        if npwd:
            cur.execute("UPDATE settings SET value=? WHERE key='admin_password'", (npwd,))
            msg += "（密碼已變更）"
        write_log(cur, "系統設定", "上限與密碼", msg, request.remote_addr or "unknown")
        conn.commit()
        conn.close()
        return jsonify({"ok": True})

@app.route("/api/logs")
def api_logs():
    kw = request.args.get("keyword", "").strip()
    conn = get_db()
    cur = conn.cursor()
    if kw:
        rows = cur.execute("SELECT * FROM audit_logs WHERE target_info LIKE ? OR detail LIKE ? ORDER BY id DESC LIMIT 100", (f"%{kw}%", f"%{kw}%")).fetchall()
    else:
        rows = cur.execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT 100").fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

def get_lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"

def start_server():
    init_db()
    print(f"系統啟動！本機：http://127.0.0.1:5000 | 區網：http://{get_lan_ip()}:5000 | 預設密碼：1234")
    app.run(host="0.0.0.0", port=5000, threaded=True)
'@ | Add-Content -Path "app.py" -Encoding UTF8

Set-Content -Path "啟動班表系統.ps1" -Value "Set-Location `$PSScriptRoot`nStart-Process 'http://127.0.0.1:5000'`npython -c 'import app; app.start_server()'" -Encoding UTF8
python -m py_compile app.py
python -c "import app; app.init_db(); print('✅ app.py 編譯與48人資料庫建立成功！')"

if __name__ == '__main__':
    start_server()
