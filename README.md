# Secret Santa, Sorted 🎁

A festive Secret Santa exchange app for college groups, friends and teams. Create an exchange, invite participants with a short code, collect private wishlists, and run a one-time Secret Santa draw. Each participant can reveal only their own recipient and that person's wishlist.

## Features
- Create an exchange with a spending limit and a generated organiser access key.
- Join by exchange code and register with a unique name + private passphrase.
- Participant-specific wishlist editing.
- Cryptographically shuffled assignment generation; no self-assignment and one recipient per giver.
- Private reveal: a participant sees only their own recipient and wishlist.
- Organiser can remove participants before the draw; assignments lock permanently after drawing.
- Mobile-responsive festive interface.
- SQLite persistence for local/single-instance deployment.
- Optional DynamoDB audit events through boto3.
- Docker support and health endpoint at `/health`.

## Run in GitHub Codespaces / locally
```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```
Open port 5000. Set `FLASK_SECRET_KEY` to a long random value before any shared deployment.

## How to use
1. Create an exchange. Save the generated organiser access key displayed once.
2. Share the exchange code/link with participants.
3. Participants join with their name and a passphrase (6+ characters).
4. Once at least 3 people have joined, the organiser runs the draw.
5. Each participant signs in and privately sees their recipient and recipient wishlist.

The organiser access key is returned once at event creation. Save it securely: it is required to regain organiser access from another browser or device. Do not share the key.

## AWS deployment
The container is ready to run on an AWS compute service such as EC2. Set `APP_ENV=production` and a strong `FLASK_SECRET_KEY`; the app refuses to start in production without it. For a persistent single-instance deployment, mount a persistent EBS volume and set `SANTASORTED_DB` to a file on that volume. Set `FLASK_SECRET_KEY` from AWS Systems Manager Parameter Store or Secrets Manager. Use HTTPS via an Application Load Balancer or reverse proxy.

Optional DynamoDB audit logging:
- Create a table with partition key `event_id` (String).
- Set `AWS_REGION` and `AWS_DDB_TABLE`.
- Attach an EC2 instance role with `dynamodb:PutItem` permission on that table.
- The app writes minimal event audit records; it does not store participant passwords or wishlists in DynamoDB.

## Security and limitations
- Participant passphrases and organiser access keys are stored using Werkzeug scrypt password hashes.
- Session cookies are HttpOnly and SameSite=Lax; set `COOKIE_SECURE=1` behind HTTPS.
- No email/SMS invitations; share the generated invite URL manually.
- Draws are irreversible; remove dropouts before drawing. This MVP does not support redraw or post-draw reassignment.
- SQLite is intended for one application instance. Do not horizontally scale without migrating the data layer to a shared database such as DynamoDB/RDS.
- Do not put real personal, financial, or sensitive information in wishlists.

## Demo flow (under 3 minutes)
Create exchange → join as 3 participants in separate private/incognito sessions → add wishlists → draw → reveal each recipient → show that each participant sees only their own assignment.
