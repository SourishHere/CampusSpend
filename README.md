# CampusSpend

Student Expense Tracker & Budget Companion built with Flask, SQLite, HTML/CSS/JavaScript and Chart.js.

## Features
- Expense create, edit, delete, search and month/category filters.
- Monthly dashboard, daily spending chart and category breakdown.
- Overall and category budgets with 80% warning and overspending alerts.
- Recurring expense templates with one-click monthly recording and duplicate protection.
- Group bill splitting with equal-share balances.
- Monthly CSV download and optional Amazon S3 encrypted CSV backup.
- Optional Amazon DynamoDB event logging for expense and budget activity.
- Responsive dashboard and dark mode.

## Run locally
\`\`\`bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
\`\`\`
Open http://localhost:5000.

## AWS integration
Create an S3 bucket (keep Block Public Access enabled) and a DynamoDB table with partition key \`event_id\` (String). Configure \`AWS_REGION\`, \`AWS_S3_BUCKET\`, and \`AWS_DDB_TABLE\`. Use an IAM role or the AWS credential provider chain; never commit access keys.

The app uploads month-specific CSV exports to S3 with server-side encryption and writes application event records to DynamoDB. Minimum IAM actions: \`s3:PutObject\` on \`arn:aws:s3:::YOUR_BUCKET/exports/*\` and \`dynamodb:PutItem\` on your table ARN. \`/api/cloud/status\` only reports configuration presence; verify live permissions by successfully uploading a CSV.

## Container
Dockerfile included for container deployment. The app listens on port 8080 in the container. Configure AWS environment variables and attach the IAM role to the running service. SQLite is for a single-instance demo, not a multi-instance production database.

## Limitations
This is a learning project, not a payment processor. Shared bills are divided equally; no payments are initiated. Do not enter bank credentials or card details.
