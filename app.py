import os, sqlite3, csv, io, calendar, logging
from datetime import date, datetime, timedelta
from pathlib import Path
from flask import Flask, jsonify, request, render_template, make_response
from aws_services import log_event, upload_csv_backup, aws_status
BASE=Path(__file__).resolve().parent
DB=Path(os.getenv("CAMPUSSPEND_DB",BASE/"campusspend.db"))
CATS={"Food","Travel","Hostel","Education","Shopping","Entertainment","Health","Other"}
PAYMENTS={"UPI","Cash","Card","Bank transfer","Other"}
app=Flask(__name__)

def db():
 c=sqlite3.connect(DB); c.row_factory=sqlite3.Row; c.execute("PRAGMA foreign_keys=ON"); return c
def month_ok(m):
 try: datetime.strptime(m,"%Y-%m"); return True
 except (ValueError,TypeError): return False
def init():
 with db() as c:
  c.executescript("""
  CREATE TABLE IF NOT EXISTS expenses(id INTEGER PRIMARY KEY,title TEXT NOT NULL,amount REAL NOT NULL,category TEXT NOT NULL,spent_on TEXT NOT NULL,payment_method TEXT NOT NULL DEFAULT 'UPI',note TEXT NOT NULL DEFAULT '',created_at TEXT DEFAULT CURRENT_TIMESTAMP);
  CREATE INDEX IF NOT EXISTS ix_exp_date ON expenses(spent_on);
  CREATE TABLE IF NOT EXISTS budgets(id INTEGER PRIMARY KEY,month TEXT NOT NULL,category TEXT NOT NULL,amount REAL NOT NULL,UNIQUE(month,category));
  CREATE TABLE IF NOT EXISTS recurring(id INTEGER PRIMARY KEY,title TEXT NOT NULL,amount REAL NOT NULL,category TEXT NOT NULL,payment_method TEXT NOT NULL,day INTEGER NOT NULL,last_recorded TEXT);
  CREATE TABLE IF NOT EXISTS groups_data(id INTEGER PRIMARY KEY,name TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS members(id INTEGER PRIMARY KEY,group_id INTEGER NOT NULL REFERENCES groups_data(id) ON DELETE CASCADE,name TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS bills(id INTEGER PRIMARY KEY,group_id INTEGER NOT NULL REFERENCES groups_data(id) ON DELETE CASCADE,title TEXT NOT NULL,paid_by TEXT NOT NULL,amount REAL NOT NULL,spent_on TEXT NOT NULL);
  """)
def valid_exp(d):
 try: amt=float(d.get("amount")); datetime.strptime(d.get("spent_on",""),"%Y-%m-%d")
 except (ValueError,TypeError): return "Enter a valid amount and date."
 if not d.get("title","").strip() or len(d["title"])>80 or not 0<amt<=1e7 or d.get("category") not in CATS or d.get("payment_method","UPI") not in PAYMENTS: return "Check the expense details."
 return None
def item(r):
 x=dict(r)
 if "amount" in x: x["amount"]=round(float(x["amount"]),2)
 return x
@app.get("/")
def home(): return render_template("index.html")
@app.get("/api/expenses")
def expenses():
 m=request.args.get("month"); cat=request.args.get("category"); q=request.args.get("search","").strip()
 if m and not month_ok(m): return jsonify(error="Month must be YYYY-MM."),400
 sql="SELECT * FROM expenses WHERE 1=1"; p=[]
 if m: sql+=" AND substr(spent_on,1,7)=?"; p.append(m)
 if cat: sql+=" AND category=?"; p.append(cat)
 if q: sql+=" AND (title LIKE ? OR note LIKE ?)"; p += ["%"+q+"%","%"+q+"%"]
 with db() as c: rows=c.execute(sql+" ORDER BY spent_on DESC,id DESC",p).fetchall()
 return jsonify([item(r) for r in rows])
@app.post("/api/expenses")
def add_expense():
 d=request.get_json(silent=True) or {}; err=valid_exp(d)
 if err:return jsonify(error=err),400
 with db() as c:
  cur=c.execute("INSERT INTO expenses(title,amount,category,spent_on,payment_method,note) VALUES(?,?,?,?,?,?)",(d["title"].strip(),float(d["amount"]),d["category"],d["spent_on"],d.get("payment_method","UPI"),d.get("note","").strip()))
  r=c.execute("SELECT * FROM expenses WHERE id=?",(cur.lastrowid,)).fetchone()
 log_event("expense.created",{"id":r["id"],"amount":r["amount"],"category":r["category"]})
 return jsonify(item(r)),201
@app.put("/api/expenses/<int:i>")
def edit_expense(i):
 d=request.get_json(silent=True) or {}; err=valid_exp(d)
 if err:return jsonify(error=err),400
 with db() as c:
  cur=c.execute("UPDATE expenses SET title=?,amount=?,category=?,spent_on=?,payment_method=?,note=? WHERE id=?",(d["title"].strip(),float(d["amount"]),d["category"],d["spent_on"],d.get("payment_method","UPI"),d.get("note","").strip(),i))
  if not cur.rowcount:return jsonify(error="Expense not found."),404
  r=c.execute("SELECT * FROM expenses WHERE id=?",(i,)).fetchone()
 log_event("expense.updated",{"id":i}); return jsonify(item(r))
@app.delete("/api/expenses/<int:i>")
def remove_expense(i):
 with db() as c: cur=c.execute("DELETE FROM expenses WHERE id=?",(i,))
 if not cur.rowcount:return jsonify(error="Expense not found."),404
 log_event("expense.deleted",{"id":i}); return jsonify(message="Deleted")
@app.get("/api/summary")
def summary():
 m=request.args.get("month") or date.today().strftime("%Y-%m")
 if not month_ok(m):return jsonify(error="Month must be YYYY-MM."),400
 prev=(datetime.strptime(m+"-01","%Y-%m-%d").date()-timedelta(days=1)).strftime("%Y-%m")
 with db() as c:
  total=c.execute("SELECT COALESCE(SUM(amount),0) FROM expenses WHERE substr(spent_on,1,7)=?",(m,)).fetchone()[0]
  count=c.execute("SELECT COUNT(*) FROM expenses WHERE substr(spent_on,1,7)=?",(m,)).fetchone()[0]
  cats=c.execute("SELECT category,SUM(amount) total FROM expenses WHERE substr(spent_on,1,7)=? GROUP BY category ORDER BY total DESC",(m,)).fetchall()
  daily=c.execute("SELECT spent_on day,SUM(amount) total FROM expenses WHERE substr(spent_on,1,7)=? GROUP BY spent_on ORDER BY spent_on",(m,)).fetchall()
  old=c.execute("SELECT COALESCE(SUM(amount),0) FROM expenses WHERE substr(spent_on,1,7)=?",(prev,)).fetchone()[0]
 return jsonify(month=m,total=round(total,2),count=count,average=round(total/count,2) if count else 0,previous_total=round(old,2),categories=[dict(category=x["category"],total=round(x["total"],2)) for x in cats],daily=[dict(day=x["day"],total=round(x["total"],2)) for x in daily])
@app.get("/api/budgets")
def budgets():
 m=request.args.get("month") or date.today().strftime("%Y-%m")
 if not month_ok(m):return jsonify(error="Month must be YYYY-MM."),400
 with db() as c:
  bs=c.execute("SELECT * FROM budgets WHERE month=? ORDER BY category",(m,)).fetchall()
  totals={r["category"]:r["spent"] for r in c.execute("SELECT category,SUM(amount) spent FROM expenses WHERE substr(spent_on,1,7)=? GROUP BY category",(m,))}
  overall=c.execute("SELECT COALESCE(SUM(amount),0) FROM expenses WHERE substr(spent_on,1,7)=?",(m,)).fetchone()[0]
 out=[]
 for b in bs:
  used=float(overall) if b["category"]=="Overall" else float(totals.get(b["category"],0)); limit=float(b["amount"]); pct=used/limit*100
  out.append(dict(id=b["id"],category=b["category"],amount=limit,spent=round(used,2),remaining=round(limit-used,2),percent=round(pct,1),status="over" if pct>=100 else "warning" if pct>=80 else "ok"))
 return jsonify(out)
@app.post("/api/budgets")
def save_budget():
 d=request.get_json(silent=True) or {}; m=d.get("month"); cat=d.get("category","Overall")
 try: amt=float(d.get("amount"))
 except (ValueError,TypeError):return jsonify(error="Enter a valid budget amount."),400
 if not month_ok(m) or cat not in CATS|{"Overall"} or not 0<amt<=1e8:return jsonify(error="Invalid month, category, or amount."),400
 with db() as c:c.execute("INSERT INTO budgets(month,category,amount) VALUES(?,?,?) ON CONFLICT(month,category) DO UPDATE SET amount=excluded.amount",(m,cat,amt))
 log_event("budget.saved",{"month":m,"category":cat,"amount":amt});return jsonify(message="Budget saved"),201
@app.delete("/api/budgets/<int:i>")
def del_budget(i):
 with db() as c:cur=c.execute("DELETE FROM budgets WHERE id=?",(i,))
 if not cur.rowcount:return jsonify(error="Budget not found."),404
 return jsonify(message="Deleted")
@app.get("/api/recurring")
def get_recurring():
 with db() as c:rows=c.execute("SELECT * FROM recurring ORDER BY day,title").fetchall()
 return jsonify([dict(r) for r in rows])
@app.post("/api/recurring")
def add_recurring():
 d=request.get_json(silent=True) or {}
 try:amt=float(d["amount"]);day=int(d["day"])
 except (ValueError,TypeError,KeyError):return jsonify(error="Enter a valid amount and day."),400
 if not d.get("title","").strip() or amt<=0 or day<1 or day>31 or d.get("category") not in CATS or d.get("payment_method","UPI") not in PAYMENTS:return jsonify(error="Invalid recurring expense."),400
 with db() as c:cur=c.execute("INSERT INTO recurring(title,amount,category,payment_method,day) VALUES(?,?,?,?,?)",(d["title"].strip(),amt,d["category"],d.get("payment_method","UPI"),day));r=c.execute("SELECT * FROM recurring WHERE id=?",(cur.lastrowid,)).fetchone()
 return jsonify(dict(r)),201
@app.post("/api/recurring/<int:i>/record")
def record_recurring(i):
 d=request.get_json(silent=True) or {};m=d.get("month") or date.today().strftime("%Y-%m")
 if not month_ok(m):return jsonify(error="Invalid month."),400
 with db() as c:
  r=c.execute("SELECT * FROM recurring WHERE id=?",(i,)).fetchone()
  if not r:return jsonify(error="Recurring item not found."),404
  if r["last_recorded"]==m:return jsonify(error="Already recorded for this month."),409
  y,mo=map(int,m.split("-"));day=min(r["day"],calendar.monthrange(y,mo)[1]);spent=f"{m}-{day:02d}"
  cur=c.execute("INSERT INTO expenses(title,amount,category,spent_on,payment_method,note) VALUES(?,?,?,?,?,?)",(r["title"],r["amount"],r["category"],spent,r["payment_method"],"Recurring expense"))
  c.execute("UPDATE recurring SET last_recorded=? WHERE id=?",(m,i));out=c.execute("SELECT * FROM expenses WHERE id=?",(cur.lastrowid,)).fetchone()
 log_event("recurring.recorded",{"id":i,"month":m});return jsonify(item(out)),201
@app.delete("/api/recurring/<int:i>")
def del_recurring(i):
 with db() as c:cur=c.execute("DELETE FROM recurring WHERE id=?",(i,))
 if not cur.rowcount:return jsonify(error="Not found."),404
 return jsonify(message="Deleted")
@app.get("/api/groups")
def get_groups():
 with db() as c:
  gs=c.execute("SELECT * FROM groups_data ORDER BY id DESC").fetchall();out=[]
  for g in gs:
   members=[x["name"] for x in c.execute("SELECT name FROM members WHERE group_id=?",(g["id"],))]
   bills=[dict(x) for x in c.execute("SELECT * FROM bills WHERE group_id=? ORDER BY id DESC",(g["id"],))]
   out.append(dict(id=g["id"],name=g["name"],members=members,bills=bills))
 return jsonify(out)
@app.post("/api/groups")
def add_group():
 d=request.get_json(silent=True) or {};name=str(d.get("name","")).strip();members=[str(x).strip() for x in d.get("members",[]) if str(x).strip()]
 if not name or len(members)<2 or len(members)>20 or len({x.lower() for x in members})!=len(members):return jsonify(error="Enter a group name and 2–20 unique members."),400
 with db() as c:
  cur=c.execute("INSERT INTO groups_data(name) VALUES(?)",(name,));gid=cur.lastrowid;c.executemany("INSERT INTO members(group_id,name) VALUES(?,?)",[(gid,x) for x in members])
 return jsonify(id=gid,name=name,members=members,bills=[]),201
@app.post("/api/groups/<int:i>/bills")
def add_bill(i):
 d=request.get_json(silent=True) or {}
 try:amt=float(d["amount"]);spent=d.get("spent_on") or date.today().isoformat();datetime.strptime(spent,"%Y-%m-%d")
 except (ValueError,TypeError,KeyError):return jsonify(error="Invalid bill amount or date."),400
 with db() as c:
  names=[x["name"] for x in c.execute("SELECT name FROM members WHERE group_id=?",(i,))]
  if not names:return jsonify(error="Group not found."),404
  if d.get("paid_by") not in names or not d.get("title","").strip() or amt<=0:return jsonify(error="Invalid title, payer, or amount."),400
  cur=c.execute("INSERT INTO bills(group_id,title,paid_by,amount,spent_on) VALUES(?,?,?,?,?)",(i,d["title"].strip(),d["paid_by"],amt,spent))
  c.execute("INSERT INTO expenses(title,amount,category,spent_on,payment_method,note) VALUES(?,?,?,?,?,?)",("Shared: "+d["title"],amt,"Other",spent,"Other","Group bill paid by "+d["paid_by"]))
  bill=c.execute("SELECT * FROM bills WHERE id=?",(cur.lastrowid,)).fetchone()
 return jsonify(dict(bill)),201
@app.get("/api/groups/<int:i>/balances")
def balances(i):
 with db() as c:
  names=[x["name"] for x in c.execute("SELECT name FROM members WHERE group_id=?",(i,))]
  if not names:return jsonify(error="Group not found."),404
  paid={n:0.0 for n in names}
  for b in c.execute("SELECT paid_by,amount FROM bills WHERE group_id=?",(i,)):paid[b["paid_by"]]+=b["amount"]
 total=sum(paid.values());share=total/len(names)
 return jsonify(total=round(total,2),per_person=round(share,2),balances=[dict(name=n,paid=round(paid[n],2),share=round(share,2),balance=round(paid[n]-share,2)) for n in names])
def csv_text(m):
 with db() as c:rows=c.execute("SELECT title,amount,category,spent_on,payment_method,note FROM expenses WHERE substr(spent_on,1,7)=? ORDER BY spent_on",(m,)).fetchall()
 s=io.StringIO();w=csv.writer(s);w.writerow(["Title","Amount INR","Category","Date","Payment","Note"]);w.writerows([tuple(r) for r in rows]);return s.getvalue()
@app.get("/api/export.csv")
def export_csv():
 m=request.args.get("month") or date.today().strftime("%Y-%m")
 if not month_ok(m):return jsonify(error="Invalid month."),400
 res=make_response("\ufeff"+csv_text(m));res.headers["Content-Type"]="text/csv; charset=utf-8";res.headers["Content-Disposition"]=f'attachment; filename="campusspend-{m}.csv"';return res
@app.post("/api/export/s3")
def export_s3():
 d=request.get_json(silent=True) or {};m=d.get("month") or date.today().strftime("%Y-%m")
 if not month_ok(m):return jsonify(error="Invalid month."),400
 result=upload_csv_backup(m,csv_text(m))
 if not result["ok"]:return jsonify(error=result["message"]),503
 log_event("export.s3_uploaded",{"month":m,"key":result["key"]});return jsonify(message="Uploaded CSV backup to S3.",key=result["key"])
@app.get("/api/cloud/status")
def cloud():return jsonify(aws_status())
@app.post("/api/demo-data")
def demo():
 d=date.today();examples=[("Campus lunch",120,"Food",d.isoformat(),"UPI","Campus canteen"),("Metro / bus",65,"Travel",d.isoformat(),"UPI","Commute"),("Notebook",180,"Education",d.isoformat(),"Cash","Stationery"),("Groceries",340,"Food",d.isoformat(),"Card","Shared groceries"),("Laundry",90,"Hostel",d.isoformat(),"UPI","Hostel laundry")]
 with db() as c:c.executemany("INSERT INTO expenses(title,amount,category,spent_on,payment_method,note) VALUES(?,?,?,?,?,?)",examples)
 return jsonify(message="Sample expenses added.",added=len(examples)),201
init()
if __name__=="__main__":app.run(host="0.0.0.0",port=int(os.getenv("PORT","5000")),debug=os.getenv("FLASK_DEBUG")=="1")
