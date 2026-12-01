# Blood Bank & Donor Management System (BBDMS)
CSE 468 – Advanced Database Management System Lab · Md Tashdid Rashid

A web application on top of your MySQL schema: **hospitals request blood → the database finds eligible nearby donors → donors get a live notification → they accept/decline → the blood bank collects, screens and issues the blood.**

## 1. Run it (2 minutes, nothing to install except Flask)

```bash
cd bbdms
pip install -r requirements.txt        # Flask (+ PyMySQL for MySQL mode)
python setup_db.py --yes               # builds the database + demo data
python app.py                          # open http://localhost:5000
```

Default mode is **SQLite** (zero setup, ideal for a live demo). Every demo account's password is `demo123`.

### Run it on real MySQL (recommended for the faculty – your stored procedures are used)
1. Install MySQL 8 and `pip install PyMySQL cryptography`.
2. Copy `.env.example` to `.env` and set `DB_BACKEND=mysql` and your `MYSQL_PASSWORD`.
3. `python setup_db.py --yes` – runs `sql/01_schema_mysql.sql` (your file, unchanged) + `sql/02_extension_mysql.sql`, then seeds demo data. **This drops and recreates `BLOOD_BANK_MANAGEMENT`.**
4. `python app.py`.

In MySQL mode the app calls your procedures: `sp_find_nearby_donors`, `sp_respond_to_donor_request`, `sp_fulfill_request`, `sp_create_blood_unit`, `sp_get_available_blood`. In SQLite mode the same rules run in `services.py` (SQLite has no stored procedures).

> **Honest note:** I tested the full app on SQLite (65 automated checks + real-browser test). I had no MySQL server here, so the MySQL path (procedure calls, script loading) is *not yet run*. Run the steps above once before your presentation; if any line errors, send me the message.

## 2. What was added to your database
`sql/02_extension_mysql.sql`: table `PORTAL_ACCOUNT` (hospital/donor logins), trigger `trg_blood_unit_after_insert` (starts the donor's 90-day clock when blood is collected), trigger `trg_transfer_before_insert` (database refuses to issue a unit that is not Available / is expired). `sql/03_roles_mysql.sql`: GRANT/REVOKE roles. Your original file is split, not changed: test queries live in `sql/99_test_queries_mysql.sql`.

## 3. Show it to your faculty (≈8 minutes)
Use **two browser windows side by side** (one normal, one incognito – or `localhost` and `127.0.0.1`). Home page has one-click demo logins.

1. **Donor window:** log in as **Tanvir Hossain (O+)**. Empty feed, "live" dot. Explain alerts/location consent toggles.
2. **Hospital window:** log in as **Chittagong Medical College Hospital**. Choose **O+, Whole Blood, Critical, 15 km → Send blood request.**
3. **Watch the donor window:** within ~3 s a toast + sound + notification card appears and the tab title shows `(1)`. Tell them: *the SQL matched donors by blood group, availability, opt-in, consent, 18+, 90-day rule and distance.*
4. In the hospital detail table: 5 donors alerted, nearest first. Say **who was skipped and why** (the demo data covers each rule): Mehedi too far, Rima no location consent, Kamrul alerts off, Shirin unavailable, Jamal donated 30 days ago, Sakib under 18.
5. **Donor:** type a note, click **I can donate**. **Hospital window:** toast "Donor accepted", the progress bar advances, and the donor's phone number is revealed (hidden until accept = privacy).
6. **Staff window** (log in as `staff@example.test`): *Hospital requests* → pick the request → **Issue** a unit (an Available O+ Whole Blood unit). Request becomes **Completed** and unanswered alerts are auto-cancelled (hospital window updates live).
7. Show the lifecycle: *Donation desk* → record a donation (unit enters **Quarantine**) → log in as `lab@example.test` → *Lab screening* → all Negative → **Available**. Make one Positive → **Discarded**.
8. Log in as `admin@example.test` → **Audit log**: rows with "trigger / system" are written by your `trg_blood_unit_after_update` trigger.
9. Mention: role-based access (try a hospital URL `/staff` → blocked), CSRF protection, hashed passwords, transactions with rollback, `python tests/test_concurrency.py` (two staff issuing the same unit – only one wins), `python backup.py backup/restore`.

Reset the demo any time: `python setup_db.py --yes`.

## 4. Likely questions from faculty
| Question | Answer |
|---|---|
| How are donors found? | `sp_find_nearby_donors`: filters + `ST_Distance_Sphere` (Haversine in SQLite); results stored in `DONOR_BLOOD_REQUEST` (the notification queue). |
| How do notifications arrive? | Rows go Queued → Sent in the DB; the donor page polls every 3 s. SMS/email/push would plug into `dispatch_queued()` in `services.py`. |
| Where is integrity enforced? | PK/FK/CHECK/UNIQUE constraints, triggers (unit must be Available to be issued), transactions (`FOR UPDATE` row locks in `sp_fulfill_request`). |
| Privacy? | Location only with consent; withdrawing consent deletes coordinates; donor phone shown only after accept. |
| Security? | Password hashing (PBKDF2), CSRF tokens, role checks on every API, parameterised SQL. |

## 5. Known limits (say these before they ask)
- Notifications are in-app polling, not real SMS/push (demo SMS gateway not wired).
- Unit expiry is handled by a housekeeping call when staff/donor pages load (a MySQL `EVENT` would be the production alternative).
- Your SQL schema differs slightly from the proposal's table list (no Recipient/Camp/Branch tables); the app follows your SQL file.

## 6. Layout
`app.py` routes · `services.py` business rules · `db.py` MySQL/SQLite adapter · `setup_db.py` build+seed · `templates/` + `static/` UI · `sql/` all SQL · `tests/` automated tests · `backup.py`.
