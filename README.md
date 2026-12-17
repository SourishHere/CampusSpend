# CampusSpend

**Student Expense Tracker & Budget Companion** — a clean, responsive dashboard for recording everyday student spending and understanding monthly money habits.

> Day 1 foundation: Flask application, local SQLite persistence, expense CRUD API, monthly summary API, responsive dashboard, and interactive charts.

## Features implemented

- Add, edit, view, and delete expenses.
- Categorize spending: Food, Travel, Hostel, Education, Shopping, Entertainment, Health, and Other.
- Record date, amount, payment method, and optional notes.
- Monthly dashboard with total spend, transaction count, average transaction, and top category.
- Daily spending line chart and category doughnut chart.
- Search and category filtering.
- INR formatting and responsive desktop/mobile layout.
- Dark mode and sample data for a quick demo.
- Server-side validation and parameterized SQL queries.

## Tech stack

- **Frontend:** HTML, CSS, vanilla JavaScript, Chart.js
- **Backend:** Python, Flask, REST-style JSON endpoints
- **Database (Day 1):** SQLite for a zero-configuration local development environment

AWS services will be integrated in subsequent milestones. The current Day 1 version does not claim to use AWS services yet.

## Run locally

Python 3.10+ recommended.

```bash
python -m venv .venv
source .venv/bin/activate       # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
python app.py
```

Open http://localhost:5000.

The SQLite database is created automatically as `campusspend.db` in the project directory. To use a different path, set `CAMPUSSPEND_DB`.

## API

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/api/expenses` | List expenses; supports `month`, `category`, and `search` query parameters |
| POST | `/api/expenses` | Create an expense |
| PUT | `/api/expenses/<id>` | Update an expense |
| DELETE | `/api/expenses/<id>` | Delete an expense |
| GET | `/api/summary?month=YYYY-MM` | Monthly totals, category breakdown, daily totals, and recent activity |
| POST | `/api/demo-data` | Insert sample expenses for demonstration |

### Example create request

```json
{
  "title": "Campus lunch",
  "amount": 120,
  "category": "Food",
  "spent_on": "2026-12-17",
  "payment_method": "UPI",
  "note": "Lunch at the canteen"
}
```

## Project roadmap

- [x] Day 1 — application foundation, expense CRUD, dashboard, and charts
- [ ] Day 2 — budgets, recurring expenses, and richer analytics
- [ ] Day 3 — groups, bill splitting, settlements, and exports
- [ ] Day 4 — AWS deployment, cloud integrations, testing, and submission polish

## Notes

This is a hackathon learning project, not a financial institution or payment processor. Never enter bank credentials, card numbers, or other sensitive payment information.
