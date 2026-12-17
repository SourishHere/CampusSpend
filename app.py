from __future__ import annotations

import os
import sqlite3
from datetime import date, datetime
from pathlib import Path

from flask import Flask, jsonify, render_template, request

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("CAMPUSSPEND_DB", BASE_DIR / "campusspend.db"))
CATEGORIES = {"Food", "Travel", "Hostel", "Education", "Shopping", "Entertainment", "Health", "Other"}
PAYMENT_METHODS = {"UPI", "Cash", "Card", "Bank transfer", "Other"}

app = Flask(__name__)
app.config["JSON_SORT_KEYS"] = False


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                amount REAL NOT NULL CHECK(amount > 0),
                category TEXT NOT NULL,
                spent_on TEXT NOT NULL,
                payment_method TEXT NOT NULL DEFAULT 'UPI',
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_expenses_spent_on ON expenses(spent_on)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_expenses_category ON expenses(category)")


def expense_dict(row):
    item = dict(row)
    item["amount"] = round(float(item["amount"]), 2)
    return item


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/expenses")
def list_expenses():
    month = request.args.get("month", "")
    category = request.args.get("category", "")
    search = request.args.get("search", "").strip()
    clauses, params = [], []
    if month:
        try:
            datetime.strptime(month, "%Y-%m")
            clauses.append("substr(spent_on, 1, 7) = ?")
            params.append(month)
        except ValueError:
            return jsonify(error="Month must use YYYY-MM format."), 400
    if category:
        clauses.append("category = ?")
        params.append(category)
    if search:
        clauses.append("(title LIKE ? OR note LIKE ?)")
        params.extend([f"%{search}%", f"%{search}%"])
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM expenses" + where + " ORDER BY spent_on DESC, id DESC", params).fetchall()
    return jsonify([expense_dict(row) for row in rows])


@app.post("/api/expenses")
def create_expense():
    data = request.get_json(silent=True) or {}
    error = validate_expense(data)
    if error:
        return jsonify(error=error), 400
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO expenses (title, amount, category, spent_on, payment_method, note) VALUES (?, ?, ?, ?, ?, ?)",
            (data["title"].strip(), float(data["amount"]), data["category"], data["spent_on"],
             data.get("payment_method", "UPI"), data.get("note", "").strip())
        )
        row = conn.execute("SELECT * FROM expenses WHERE id = ?", (cur.lastrowid,)).fetchone()
    return jsonify(expense_dict(row)), 201


@app.put("/api/expenses/<int:expense_id>")
def update_expense(expense_id):
    data = request.get_json(silent=True) or {}
    error = validate_expense(data)
    if error:
        return jsonify(error=error), 400
    with get_db() as conn:
        cur = conn.execute(
            """UPDATE expenses SET title=?, amount=?, category=?, spent_on=?, payment_method=?, note=?
               WHERE id=?""",
            (data["title"].strip(), float(data["amount"]), data["category"], data["spent_on"],
             data.get("payment_method", "UPI"), data.get("note", "").strip(), expense_id)
        )
        if not cur.rowcount:
            return jsonify(error="Expense not found."), 404
        row = conn.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()
    return jsonify(expense_dict(row))


@app.delete("/api/expenses/<int:expense_id>")
def delete_expense(expense_id):
    with get_db() as conn:
        cur = conn.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
    if not cur.rowcount:
        return jsonify(error="Expense not found."), 404
    return jsonify(message="Expense deleted.")


def validate_expense(data):
    title = data.get("title")
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > 80:
        return "Title is required and must be 80 characters or fewer."
    try:
        amount = float(data.get("amount"))
        if not 0 < amount <= 10_000_000:
            return "Amount must be greater than zero and no more than ₹1 crore."
    except (TypeError, ValueError):
        return "Enter a valid amount."
    if data.get("category") not in CATEGORIES:
        return "Choose a valid category."
    try:
        datetime.strptime(data.get("spent_on", ""), "%Y-%m-%d")
    except (TypeError, ValueError):
        return "Choose a valid expense date."
    if data.get("payment_method", "UPI") not in PAYMENT_METHODS:
        return "Choose a valid payment method."
    if len(str(data.get("note", ""))) > 240:
        return "Note must be 240 characters or fewer."
    return None


@app.get("/api/summary")
def summary():
    month = request.args.get("month") or date.today().strftime("%Y-%m")
    try:
        datetime.strptime(month, "%Y-%m")
    except ValueError:
        return jsonify(error="Month must use YYYY-MM format."), 400
    with get_db() as conn:
        total = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE substr(spent_on,1,7)=?", (month,)
        ).fetchone()[0]
        count = conn.execute(
            "SELECT COUNT(*) FROM expenses WHERE substr(spent_on,1,7)=?", (month,)
        ).fetchone()[0]
        categories = conn.execute(
            """SELECT category, SUM(amount) AS total FROM expenses
               WHERE substr(spent_on,1,7)=? GROUP BY category ORDER BY total DESC""", (month,)
        ).fetchall()
        recent = conn.execute(
            "SELECT * FROM expenses WHERE substr(spent_on,1,7)=? ORDER BY spent_on DESC, id DESC LIMIT 5",
            (month,)
        ).fetchall()
        daily = conn.execute(
            """SELECT spent_on AS day, SUM(amount) AS total FROM expenses
               WHERE substr(spent_on,1,7)=? GROUP BY spent_on ORDER BY spent_on""", (month,)
        ).fetchall()
    return jsonify({
        "month": month, "total": round(float(total), 2), "count": count,
        "average": round(float(total) / count, 2) if count else 0,
        "categories": [{"category": r["category"], "total": round(float(r["total"]), 2)} for r in categories],
        "recent": [expense_dict(r) for r in recent],
        "daily": [{"day": r["day"], "total": round(float(r["total"]), 2)} for r in daily],
    })


@app.post("/api/demo-data")
def add_demo_data():
    today = date.today()
    examples = [
        ("Campus lunch", 120, "Food", today.isoformat(), "UPI", "Lunch at the campus canteen"),
        ("Metro / bus", 65, "Travel", today.isoformat(), "UPI", "Daily commute"),
        ("Notebook and pens", 180, "Education", today.replace(day=max(1, today.day - 2)).isoformat(), "Cash", "Semester supplies"),
        ("Weekend groceries", 340, "Food", today.replace(day=max(1, today.day - 4)).isoformat(), "Card", "Shared groceries"),
        ("Hostel laundry", 90, "Hostel", today.replace(day=max(1, today.day - 6)).isoformat(), "UPI", "Laundry"),
    ]
    with get_db() as conn:
        conn.executemany(
            "INSERT INTO expenses (title, amount, category, spent_on, payment_method, note) VALUES (?, ?, ?, ?, ?, ?)",
            examples
        )
    return jsonify(message="Demo expenses added.", added=len(examples)), 201


init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "5000")), debug=os.getenv("FLASK_DEBUG") == "1")
