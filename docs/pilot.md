# Pilot: 500 workers, 5 companies, 5 PGs

Nothing here has been done yet, except what is ticked. The pilot area is Neemrana.

## 1. Decide and get (business)

- [ ] SMS provider with an approved (DLT) template. The app refuses to start in production without one
- [ ] Approved privacy notice in Hindi and English. It must cover rooms and owners, insurance and scheme
      matching. Then raise `NOTICE_VERSION`
- [ ] Minimum wages, EPF, ESIC and GST rates compared with the official pages and marked as checked
- [ ] Consent text for attendance by face, and which gate each company wants
- [ ] Labour-law consultant: overtime, leave, recoveries and skill classes
- [ ] Accountant: SAC code, GST registration and invoice layout
- [ ] Bank's file format for salary payments
- [ ] Contract licences and insurance policies entered
- [ ] At least 2 admins, 1 area manager, 1 payroll user, and 1 HR user per company
- [ ] A phone number that workers can call when the app does not help them

## 2. Server (technical)

- [ ] Server in India: at least 4 CPUs and 8 GB, with HTTPS. Cookies do not work without HTTPS in production
- [ ] Own settings file for the server. `compose.yaml` is for development: it loads sample data
- [ ] `APP_ENV=production`, `SAMPLE_DATA_ENABLED=false`, and a new `SECRET_KEY` and database password
- [ ] `WEB_CONCURRENCY` = number of CPUs. Keep processes x `DB_CONNECTIONS` (10) plus 20 below the
      database's `max_connections` (100)
- [ ] `FORWARDED_ALLOW_IPS` = address of the load balancer, never `*` on an open port. Without it everyone
      seems to have one address, and login stops for all after 100 codes an hour
- [ ] Balancer checks `/healthz` (process is up); monitoring checks `/readyz` (database and Redis)
- [ ] Database and Redis not reachable from outside, Redis with a password
- [ ] The app's database user is not the owner of the tables; migrations run as another user
- [ ] Photos on shared private storage before a second web server is added
- [ ] Alerts: p95 over 500 ms, database CPU over 60%, jobs waiting, disk over 80%, errors 500 and 503

## 3. Backup

- [x] Backup and restore tried on the development database (26 Dec 2026)
- [ ] `scripts/backup.py save` every night, copied to another place; passphrase kept apart from the copies
- [ ] `scripts/backup.py test` on the server before the first worker is entered, then every month
- [ ] Agree how much may be lost. A nightly copy can lose one day; less needs point-in-time recovery

## 4. Load the data (in this order)

- [ ] 5 companies, with shifts, HR users, contracts and rates
- [ ] 5 owners, then rooms and beds; the area manager visits and checks each property
- [ ] 20 workers first; check them by hand; then the other 480
- [ ] Assignments with wages, then bank details, each checked by a second person
- [ ] Every worker logs in once, with help if needed, and reads the notice

## 5. Run

| Weeks | What |
|---|---|
| 1 | 1 company, about 50 workers, 1 PG |
| 2 | All 5 companies and 5 PGs |
| 3 to 10 | Two full wage months next to today's way of paying. Pay from the old one until both agree |

Every day: sheets sent and approved, tickets past their deadline, failed SMS, errors, last backup.
Every week: talk to 10 workers and each HR user. What did they not understand?

## 6. Goals (proposal, to be agreed)

- [ ] 80% of workers have logged in; 90% of sheets are sent on the same day
- [ ] 90% of tickets are answered within their deadline
- [ ] Two wage months without an unexplained difference of even Rs 1
- [ ] Pages answer within 500 ms (p95)

## 7. Stop at once if

- somebody sees another person's data: close the app, note the time, enter it in the "Breach log"
- a wage is wrong and nobody can explain it: pay the old way
- a harassment or safety ticket is seen by the party complained about
- a worker was asked for money

## 8. Expand

One area at a time, after two clean wage months. Before each step repeat the release checklist in
[task.md](../task.md) and the load test on the real server. Move to a bigger server when p95 is over
500 ms, database CPU stays over 60% or jobs pile up.
