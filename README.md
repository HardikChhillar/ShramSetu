# ShramSetu

Workforce, grievance and housing platform. Plan and status: [task.md](task.md).

Attendance, complaints and worker housing are usually tracked in disconnected lists, where nobody can enforce who sees what. ShramSetu keeps them in one system with role-based access.

![Admin home with sample data](docs/screenshots/admin-home.png)

## Run

```sh
colima start --cpu 2 --memory 2   # if Docker is not running
cp .env.example .env              # first time only; set the password in both places and SECRET_KEY
docker compose up -d --build
```

Open <http://localhost:8000>. Stop with `docker compose down`, then `colima stop`.

## Tests and limitations

`uv run pytest` (needs `docker compose up -d db redis`): 356 passed, 1 skipped on 29 December 2026. It takes about 12 minutes.

- Not deployed. All sample people, companies and numbers are invented.
- SMS is faked; production needs a real SMS provider.

## Sample data

`setup` loads one area (Neemrana) with 12 invented industries, 1,200 invented workers and 48 shifts.
`clock` and `worker` then add punches as they fall due by the real time in India, so the board moves
most around shift changes. Rosters are created daily for yesterday, today and tomorrow.

## Log in

SMS is faked in development. Enter a demo number at <http://localhost:8000/login>, then read the code
at <http://localhost:8000/dev/sms>. That inbox exists only when `SAMPLE_DATA_ENABLED=true`.

| Role | Number |
|---|---|
| Admin | 9000000001 |
| Area manager (Neemrana) | 9000000002 |
| Industry HR (Aravali Auto Parts) | 9000000003 |
| Payroll | 9000000004 |
| PG owner | 9000000005 |
| Worker | 9000000006 |

Limits: one code per 30 seconds, 5 an hour and 10 a day per number, 5 tries per code.
First admin on a new system: `python -m app.cli create-admin PHONE "FULL NAME"`.

Production refuses to start with sample data or the fake SMS sender, so it needs a real SMS adapter
first. Behind a proxy, set uvicorn's `--forwarded-allow-ips`, or every visitor shares one address in
the per-address limit.

## Enrol and import

- A worker can join by logging in with their own number and filling in one form.
- An area manager can enrol someone who is with them: the worker reads out an SMS code and agrees to
  the notice, which is shown in Hindi. The manager then checks an identity document.
- An admin can import workers, industries and owners from CSV or Excel under **Bulk import**, where
  empty files to fill in can be downloaded. The upload is only checked at first; nothing is added
  until the admin confirms. Rows with problems can be downloaded, corrected and uploaded again.
- An import that stops continues from the last finished group of 500 rows.

Full Aadhaar numbers are never stored. Unknown columns are ignored, a 12-digit number in a known
column is removed and reported, and the uploaded file is deleted once it has been read.

## Tickets

- OPEN → ASSIGNED → IN_PROGRESS → RESOLVED → CLOSED. The worker can reopen within 7 days of the
  answer; after that an answered ticket closes by itself.
- Safety, harassment and "about our staff" tickets are private: only admins and the worker see them,
  and admins get an SMS at once. An admin can name the staff member it is about, who then cannot open
  it, even as an admin.
- Industry HR sees a work ticket only after our staff share it, without the worker's name or photo.
- A ticket past its deadline is marked and admins get an SMS. `clock` (`python -m app.scheduler`)
  starts this check every minute, so it must also run in production.
- A ticket that cannot be sent stays on the phone for up to 7 days and is sent again while the app is
  open. Logging out deletes it, after a warning.
- Ticket history is in `ticket_event`, not in the audit log, which every admin can read.

## Requests for workers and jobs

- DRAFT → SUBMITTED → ACCEPTED → PARTLY_FILLED → FILLED → CLOSED, or CANCELLED. HR asks, our staff
  accept and assign. A replacement request keeps the old person at work until the new one starts.
- Nobody can be assigned below the minimum wage for that state, skill class and date, or where no
  minimum wage is entered. Requests, assignments, raises and the import all use the same check. In
  production an unverified minimum wage also blocks.
- Work in an industry's main activity needs one of the exceptions of OSH Code s.57, written down.
- A worker has one job at a time and a request cannot be overfilled. The database enforces both.
- Wages have a start date and are never overwritten, so payroll can look up any past day.
- **Legal checks** (admin) shows licence limits and expiry, people below the current minimum wage,
  and how many workers come from another state.
- The import **Who works where** is for people already at work: worker code, industry code, wage
  class, monthly wage and joining date.

## Attendance

- The industry sends one sheet per shift and day, on the page or as a CSV/Excel file. People planned on
  the shift are filled in from the punches. A file with any problem changes nothing.
- SUBMITTED → APPROVED, or SENT_BACK to be corrected. Whoever sent a sheet cannot approve it, and a
  sheet that changed after it was opened, or that misses planned people, cannot be approved.
- An approved day changes only through a correction with a reason. The old value is kept and the
  worker gets an SMS. Database triggers refuse any other change.
- Workers see their days and can dispute one, once, within 7 days of its approval or correction. A day
  that nobody entered can be reported for 31 days. The industry's HR does not see disputes.
- A night shift belongs to the date it starts. One worker has one entry a day.
- Days can be entered up to 62 days back. HR or our staff set up shifts under **Attendance**.

## Screens

- The menu of each role is in `app/web/nav.py`; pictures are in `app/web/static/icons.svg`, colours in `tokens.css`.
- The ready sentences for a problem are the texts `say.CATEGORY.1` to `.4` in `app/locales/`. The ticket keeps them in the
  language the worker used.
- After changing a file in `app/web/static`, raise the number of `CACHE` in `static/js/sw.js`.

## Attendance at the gate

- Each company chooses under **Attendance at the gate** (`/gates`): by hand, by face, by fingerprint, or face and
  fingerprint. HR, the area manager or an admin can change it; devices of another kind stop at once.
- A punch only fills in the sheet. The first of a shift is IN, the last is OUT, a second touch within 5 minutes counts
  as the same. Without a plan, the shift that starts nearest to the arrival is taken.
- Punches that did not count are listed for HR for 7 days, so nobody silently loses a day.
- **Tablet for faces**: add a device, open `/gate` on the tablet, type its key once. The camera works only over https
  (or on localhost). Matching is in `app/integrations/faces.py`, with OpenCV and two open models that
  `uv run python scripts/get_models.py` puts into `models/`; Docker does this by itself.
- Our staff save a face on the worker's page, with the worker present and after reading out the notice. The worker
  can delete it under **My information**. It is deleted 30 days after the last job ends, and when consent is taken back.
- We keep 128 numbers per face, never the photo. They must not reach logs, exports or the audit log.
- **Fingerprint machine**: use the gate number as the user number in the machine, then run
  `python3 gate_bridge.py https://ADDRESS --serial SERIAL` on a computer beside it. It keeps punches while there is no network.
  Any other program can send them to `POST /api/v1/gate/punches` with `Authorization: Bearer KEY`.

## Skill check

- A checked worker answers questions about their trade under **Skill check**. The area manager sees the answers and
  decides; the points only help. It is never shown to companies and never changes a wage.
- Questions are in `app/modules/skillcheck/questions.py`, UNVERIFIED until trade experts have read them.
- Reading aloud and speaking use the phone's own voice. The microphone is allowed on this page only.

## Wages

- One run per industry and month: DRAFT → SUBMITTED → APPROVED (locked). Payroll or an admin sends it,
  a different person approves. Database triggers refuse any change to a locked run.
- A run is calculated only from approved attendance, after the month is over. It stops while someone
  has a day without an entry, so weekly offs and paid holidays must be marked too.
- The arithmetic is in `app/modules/payroll/calculation.py`, without a database. Submitting and
  approving calculate again and refuse if anything differs from what was on the screen.
- When attendance or a wage of a locked month changes, the industry's next run pays or takes back the
  difference by itself. It looks back 12 months.
- Deductions: EPF, ESIC, money paid too much, and only advances, income tax or court orders by hand.
  Together never more than half of the pay (Code on Wages s.18). There is no fee, rent or fine.
- Bank details need two people: one enters them, another checks them. The bank file holds only checked
  accounts. The app never moves money.
- `EPF_*` and `ESIC_*` rates are data, under **Minimum wages and limits**. In production, unverified
  ones stop a run.
- Existing bank details can be loaded with the import **Bank details of workers**. Format the account
  column as text, or the spreadsheet drops zeros at the start and digits after the 15th.

## Invoices

- Made from a locked wage run, one that counts per run. Payroll or an admin issues; only admins change
  our details, an industry's terms, or cancel an invoice.
- The arithmetic and the GSTIN check are in `app/modules/billing/gst.py`, without a database.
- An invoice keeps a copy of everything it says. A database trigger refuses changes, except filling in
  the IRN and the credit note, once each. Numbers follow each other without a gap in a financial year.
- Wage corrections need no credit note: they are in the next month's run, so also in its invoice.
- HR sees its own industry's invoices, and where e-invoicing applies only after the IRN is entered.
- The GST rate is data, under **Minimum wages and limits**. In production an unverified one stops
  invoices, but never wages.

## Rooms

- Owners, or our staff for them, enter a property with rooms, beds and rent under **My properties**.
  Workers of that area see it only after an area manager or admin has checked it. Changed details, a new
  photo, a new room or more beds need a new check when the owner makes them; a new rent does not, and
  counts for new bookings only.
- A stay goes from request to confirmed, staying and left (`app/modules/housing/service.py`). Exclusion
  constraints in the database stop two people holding one bed, and one person holding two.
- The owner sees a worker's name and number only after confirming. The number goes when the stay ends.
- Rent is shown and recorded, never collected. Nothing in housing is connected to wages.
- A problem about a room is linked to the stay. The owner sees it only after our staff share it, without
  the worker's name or photo. The company's HR never sees it.
- Load many rooms with the import **PG rooms and beds**, one row per room. The owners must exist first.

## Dashboards

- `app/modules/dashboard/service.py` only combines numbers. Each comes from the module that owns it, with
  that module's own access rules, so nobody sees a count of something they could not open.
- Attendance is read from totals stored on each sheet, set by `recount` on approval and correction. Code
  that changes approved marks another way must call it too.
- Percentages are rounded down, so 100% means everyone. Money comes from locked wage runs and valid
  invoices only.

## Insurance and schemes

- Insurance (`app/modules/insurance`) is a record only: no premium, no sale, no claim. A policy covers one
  worker, the workers at one industry, or everyone we employ (admins only). Workers see what covers them
  today.
- The scheduler queues `insurance_alerts` every hour. It works from 9:00 to 20:00 IST and tells admins and
  the managers of that area 30 and 7 days before the end, once each, with one SMS per person. A renewal
  or a stop ends the alerts.
- Schemes (`app/modules/schemes`) are rows with rules that admins edit. Workers see a scheme only after an
  admin compared it with the official page. Any change takes it away until the next check, and after 180
  days it counts as "check again".
- The result is "may be eligible", "we need to know more" or "does not seem to fit". Unknown facts are never
  guessed. Answers to the questions are sent by POST, used once and not stored or logged.

## Backup and restore

```sh
export BACKUP_PASSPHRASE=...                # keep it apart from the backups; without it they are useless
uv run python scripts/backup.py save        # encrypted database and private files in backups/<time>/
uv run python scripts/backup.py test        # restores the newest into <name>_restore and compares it
```

`test` compares row counts and checksums of every table, then drops the copy. The real database is not
touched.

## Load test

Needs about 1 GB of free disk space. It uses its own database, with 105,000 invented workers.

```sh
export PYTHONPATH=.
uv run python scripts/load_test.py fill
docker run -d --name shramsetu-load --network shramsetu_default -p 127.0.0.1:8001:8000 \
  -e APP_ENV=test -e SECRET_KEY=load-test-only-not-a-real-secret-0123456789 \
  -e REDIS_URL=redis://redis:6379/0 -e FORWARDED_ALLOW_IPS='*' -e WEB_CONCURRENCY=2 \
  -e DATABASE_URL="postgresql+psycopg://shramsetu:PASSWORD@db:5432/shramsetu_scale" shramsetu-app
uv run python scripts/load_test.py run 80 40     # requests a second, seconds
docker rm -f shramsetu-load && uv run python scripts/load_test.py drop
```

26 Dec 2026, laptop, 2 CPUs shared by web and database, limit 500 ms for p95:

| Requests a second | p95 | Errors |
|---|---|---|
| 80 (expected peak at full size) | 194 ms | 0 |
| 120 | 556 ms | 0 |
| 160 (more than it can do) | 17 s | 0 |

The peak of 80 is an estimate; the comment at `MIX` in the script explains it.

## Pilot

Checklist for the server, the data and the first weeks: [docs/pilot.md](docs/pilot.md).

## Rules for new code

- Services take an `Actor` and limit queries to what it may see. Out-of-scope records answer 404.
- Mark models holding personal data `__audited__ = True`. Bulk inserts skip the audit log, so call
  `audit.record` for them.
- Show private files only through `signed_url`, after a permission check.
- Get the database session through `Db`. It lets in only as many requests as there are connections.
- Punch times are read from `roster_entry.in_at` and `out_at`; a trigger copies them from `punch`.
- `tests/test_security.py` tries every route with no login, no page token, other people's ids and
  hostile input. A route with a new kind of id must be added to its `TABLES`.
- Job arguments are ids only. They end up in Redis and in logs.
- Change `NOTICE_VERSION` in `app/modules/auth/privacy.py` when the notice text changes. Everyone is
  then asked to agree again.

## Check

```sh
docker compose up -d db redis
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest
```

Tests use a separate database (`shramsetu_test`), recreated on every run.
New migration: `uv run alembic revision --autogenerate -m "what changed"`.
