import os, sqlite3, secrets, hashlib, hmac, json, io, csv, logging
from contextlib import contextmanager
from werkzeug.security import generate_password_hash, check_password_hash
from pathlib import Path
from datetime import datetime, timezone
from flask import Flask, request, jsonify, render_template, session, redirect, url_for
from aws_services import log_event, aws_status
BASE=Path(__file__).resolve().parent
DB=Path(os.getenv("SANTASORTED_DB",BASE/"secret_santa.db"))
DB.parent.mkdir(parents=True,exist_ok=True)
secret=os.getenv("FLASK_SECRET_KEY")
if not secret and os.getenv("APP_ENV")=="production": raise RuntimeError("Set FLASK_SECRET_KEY in production.")
app=Flask(__name__); app.secret_key=secret or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True,SESSION_COOKIE_SAMESITE="Lax",SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE")=="1",MAX_CONTENT_LENGTH=1_000_000)
@contextmanager
def conn():
 c=sqlite3.connect(DB,timeout=15);c.row_factory=sqlite3.Row;c.execute("PRAGMA foreign_keys=ON");c.execute("PRAGMA journal_mode=WAL");c.execute("PRAGMA busy_timeout=15000")
 try:
  yield c
  c.commit()
 except Exception:
  c.rollback()
  raise
 finally: c.close()
def digest(v):return generate_password_hash(v,method="scrypt")
def init():
 with conn() as c:
  c.executescript("""
  CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY,name TEXT NOT NULL,budget REAL NOT NULL,drawn INTEGER NOT NULL DEFAULT 0,created TEXT NOT NULL,host_hash TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS participants(id TEXT PRIMARY KEY,event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,name TEXT NOT NULL,pin_hash TEXT NOT NULL,wishlist TEXT NOT NULL DEFAULT '',active INTEGER NOT NULL DEFAULT 1,UNIQUE(event_id,name));
  CREATE TABLE IF NOT EXISTS assignments(event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,giver_id TEXT NOT NULL REFERENCES participants(id),receiver_id TEXT NOT NULL REFERENCES participants(id),PRIMARY KEY(event_id,giver_id),UNIQUE(event_id,receiver_id));
  """)
init()
def fail(msg,code=400):return jsonify(error=msg),code
def event_for(eid):
 with conn() as c:return c.execute("SELECT * FROM events WHERE id=?",(eid,)).fetchone()
def current_participant(eid):
 pid=session.get("participant:"+eid)
 if not pid:return None
 with conn() as c:return c.execute("SELECT * FROM participants WHERE id=? AND event_id=? AND active=1",(pid,eid)).fetchone()
def host_ok(eid):
 e=event_for(eid);return bool(e and session.get("host:"+eid)==e["host_hash"])
@app.get("/")
def home():return render_template("index.html")
@app.get("/api/status")
def status():return jsonify(aws=aws_status(),mode="SQLite local database; AWS audit logging optional")
@app.post("/api/events")
def create_event():
 d=request.get_json(silent=True) or {};name=str(d.get("name","")).strip();host=str(d.get("host","")).strip();password=str(d.get("password",""))
 try:budget=float(d.get("budget"))
 except (TypeError,ValueError):return fail("Enter a valid spending limit.")
 if not 2<=len(name)<=70 or not host or len(host)>40 or len(password)<8 or not 1<=budget<=100000:return fail("Add an event name, host name, password (8+ characters), and a valid budget.")
 eid=secrets.token_urlsafe(6).replace("-","").replace("_","")[:8].upper();token=secrets.token_urlsafe(24)
 with conn() as c:c.execute("INSERT INTO events VALUES(?,?,?,?,?,?)",(eid,name,budget,0,datetime.now(timezone.utc).isoformat(),digest(token)))
 session["host:"+eid]=digest(token);log_event("event.created",{"event_id":eid})
 return jsonify(id=eid,name=name,budget=budget,host_token=token,invite_url=request.host_url.rstrip("/")+"/join/"+eid),201
@app.get("/join/<eid>")
def join_page(eid):
 if not event_for(eid):return render_template("index.html",missing_event=True)
 return render_template("index.html",join_event=eid)
@app.get("/api/events/<eid>")
def event_info(eid):
 e=event_for(eid)
 if not e:return fail("Event not found.",404)
 with conn() as c:people=c.execute("SELECT name,active FROM participants WHERE event_id=? ORDER BY name",(eid,)).fetchall()
 return jsonify(id=eid,name=e["name"],budget=e["budget"],drawn=bool(e["drawn"]),participants=[dict(x) for x in people],host=host_ok(eid))
@app.post("/api/events/<eid>/host-login")
def host_login(eid):
 e=event_for(eid);d=request.get_json(silent=True) or {}
 if not e or not check_password_hash(e["host_hash"],str(d.get("token",""))):return fail("Invalid organiser access key.",403)
 session["host:"+eid]=e["host_hash"];return jsonify(ok=True)
@app.post("/api/events/<eid>/join")
def join(eid):
 e=event_for(eid);d=request.get_json(silent=True) or {};name=str(d.get("name","")).strip();pin=str(d.get("pin",""))
 if not e:return fail("Event not found.",404)
 if e["drawn"]:return fail("Registration is closed because the draw is complete.",409)
 if not 2<=len(name)<=40 or len(pin)<6:return fail("Use a name (2–40 characters) and a passphrase of at least 6 characters.")
 pid=secrets.token_urlsafe(12)
 try:
  with conn() as c:c.execute("INSERT INTO participants(id,event_id,name,pin_hash) VALUES(?,?,?,?)",(pid,eid,name,digest(pin)))
 except sqlite3.IntegrityError:return fail("That participant name is already taken in this event.")
 session["participant:"+eid]=pid
 log_event("participant.joined",{"event_id":eid})
 return jsonify(ok=True,name=name),201
@app.post("/api/events/<eid>/participant-login")
def participant_login(eid):
 d=request.get_json(silent=True) or {};name=str(d.get("name","")).strip();pin=str(d.get("pin",""))
 with conn() as c:p=c.execute("SELECT * FROM participants WHERE event_id=? AND name=? AND active=1",(eid,name)).fetchone()
 if not p or not check_password_hash(p["pin_hash"],pin):return fail("Name or passphrase is incorrect.",403)
 session["participant:"+eid]=p["id"];return jsonify(ok=True,name=p["name"])
@app.get("/api/events/<eid>/me")
def me(eid):
 p=current_participant(eid)
 if not p:return fail("Sign in as a participant first.",401)
 e=event_for(eid)
 with conn() as c:
  a=c.execute("SELECT p.name,p.wishlist FROM assignments a JOIN participants p ON p.id=a.receiver_id WHERE a.event_id=? AND a.giver_id=?",(eid,p["id"])).fetchone()
 return jsonify(name=p["name"],wishlist=p["wishlist"],drawn=bool(e["drawn"]),recipient=dict(a) if a else None,budget=e["budget"])
@app.put("/api/events/<eid>/wishlist")
def wishlist(eid):
 p=current_participant(eid)
 if not p:return fail("Sign in first.",401)
 d=request.get_json(silent=True) or {};w=str(d.get("wishlist","")).strip()
 if len(w)>1500:return fail("Wishlist must be under 1,500 characters.")
 with conn() as c:c.execute("UPDATE participants SET wishlist=? WHERE id=?",(w,p["id"]))
 return jsonify(ok=True)
@app.post("/api/events/<eid>/draw")
def draw(eid):
 if not host_ok(eid):return fail("Organiser access required.",403)
 e=event_for(eid)
 if e["drawn"]:return fail("The draw has already happened. Assignments cannot be redrawn.",409)
 with conn() as c:people=c.execute("SELECT id FROM participants WHERE event_id=? AND active=1 ORDER BY id",(eid,)).fetchall()
 ids=[p["id"] for p in people]
 if len(ids)<3:return fail("At least 3 participants are required for a fair Secret Santa draw.")
 # Shuffle until no one is assigned to themselves. The assignment is stored only server-side.
 receivers=ids[:]
 for _ in range(1000):
  secrets.SystemRandom().shuffle(receivers)
  if all(a!=b for a,b in zip(ids,receivers)):break
 else:return fail("Could not generate assignments. Please try again.")
 with conn() as c:
  c.executemany("INSERT INTO assignments(event_id,giver_id,receiver_id) VALUES(?,?,?)",[(eid,a,b) for a,b in zip(ids,receivers)])
  c.execute("UPDATE events SET drawn=1 WHERE id=?",(eid,))
 log_event("event.draw_completed",{"event_id":eid,"participants":len(ids)})
 return jsonify(ok=True,message="Secret Santa assignments are ready. Each participant can sign in to reveal their own recipient.")
@app.post("/api/events/<eid>/participants/<pid>/remove")
def remove_participant(eid,pid):
 if not host_ok(eid):return fail("Organiser access required.",403)
 e=event_for(eid)
 if e["drawn"]:return fail("Participants cannot be removed after the draw. This protects existing assignments.",409)
 with conn() as c:
  cur=c.execute("UPDATE participants SET active=0 WHERE id=? AND event_id=?",(pid,eid))
 if not cur.rowcount:return fail("Participant not found.",404)
 return jsonify(ok=True)
@app.post("/api/logout/<eid>")
def logout(eid):
 session.pop("participant:"+eid,None);session.pop("host:"+eid,None);return jsonify(ok=True)
@app.get("/health")
def health():return jsonify(status="ok")
if __name__=="__main__":app.run(host="0.0.0.0",port=int(os.getenv("PORT","5000")),debug=os.getenv("FLASK_DEBUG")=="1")
