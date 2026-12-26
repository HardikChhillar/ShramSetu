# task.md
Status: [ ] todo  [~] doing  [x] done. Priority: P0 blocks launch.

## Before code (business, P0)
- [ ] URGENT: confirm contractor licence, EPF and ESIC registration cover all current workers in both states
- [ ] URGENT: stop or do not start any Rs 30 charge to workers; get advice on refunding any already collected
- [ ] Bill the Rs 30 to industries in contracts
- [ ] Review each client's core-activity position (OSH s.57)
- [ ] Collect current worker, industry, PG data for import
- [ ] Measure how many workers need housing and how many beds the 150 owners have
- [ ] Verify Rajasthan minimum wage from the official notification
- [ ] Interview 15 workers, 5 HR, 5 PG owners in Neemrana
- [ ] Privacy notice and consent text (Hindi, English)

## Build
- [x] M0 skeleton, Docker, CI, design tokens (CI file written; first run happens when the repo is pushed to GitHub)
  - [x] Early preview of M4a: live shift board and shift change, on sample data (behind login since M1)
  - Research is in research-notes-updated.md (the brief calls it RESEARCH.md); its wage figures are still to be verified
- [x] M1 OTP auth, roles, area scoping, consent, audit
  - Also done: data requests (copy, correct, delete), consent withdrawal, breach log
  - [ ] Before launch: real SMS provider and approved SMS template; production refuses to start without one
  - [ ] Before launch: replace the draft privacy notice with the approved text and change its version
- [x] M2 worker enrolment, verification, bulk import
  - Measured on a laptop: 35,000 workers from Excel, 4 s to check and 13 s to import
  - [ ] Try the import with the real spreadsheets (needs the column headings from the business)
  - [x] Import of which worker is at which industry (added in M4, with the wage check)
  - [ ] Before launch: shared object storage for photos, needed with 2 app servers
- [x] M3 tickets, SLA, escalation
  - Deadlines are set by admins in the app: safety and harassment 4 h, room and water 24 h, wages 48 h, others 72 h
  - [x] M4: link work tickets to the worker's assignment
  - [x] M5: link stay tickets to the room, and let PG owners see the ones that concern them
  - [ ] Before launch: at least 2 admins, so that a complaint about one of them can be handled by another
- [x] M4 demand, replacement, allocation, wage checks
  - Measured on a laptop with 105,000 assigned workers: every M4 list and search under 100 ms, admin alerts 125 ms
  - [ ] Before launch (P0): an admin compares the Rajasthan and Haryana minimum wages with the official notifications and marks them verified; the live system refuses assignments until then
  - [ ] Have a labour-law consultant confirm which skill class (unskilled, semi-skilled, skilled) each trade belongs to; the app only suggests one
  - [ ] Enter the real contractor licences; alerts follow each licence's own worker limit and expiry
  - [ ] Import who works where with the real spreadsheet
  - [x] M4a: count 180 days worked in 12 months for the journey allowance (needs attendance)
  - [x] M4b: raise many wages at once when a minimum wage goes up (now one person at a time)
- [x] M4a attendance
  - Measured on a laptop with 105,000 workers and 2.1 million days: pages 1-82 ms (slowest first load 191 ms), approving 50 sheets 263 ms, an 18,000-row upload 2.2 s
  - [x] M4b: decide how weekly offs and holidays are marked and paid (marks added; weekly offs are unpaid because of the 26, holidays are paid)
  - [x] M4b: a list of everyone who has reached 180 days (built in M4c, under People at work; counts from approved wage runs)
- [x] M4b wage runs, payslips, bank file
  - Rules: a day is monthly wage / 26, overtime twice the hourly rate, a full month without a missed day is never below the monthly wage, no day is paid below the minimum wage. To be confirmed by a labour-law consultant
  - Measured on a laptop with 107,000 workers: a whole month in 74 s (limit was 1 hour), one industry of 2,100 people 1.5 s
  - [ ] 2-month parallel run against the present payroll (compare with the wage register file)
  - [ ] Before launch (P0): an admin verifies the EPF and ESIC rates and ceilings; the live system refuses wage runs until then. The EPF administration charge was not confirmed by any source
  - [ ] The bank's own file format, once the bank is chosen (now a plain CSV)
  - [ ] Files for EPF and ESIC returns (need UAN and ESIC numbers), and the Haryana Labour Welfare Fund before Haryana starts
- [x] M4c industry invoicing
  - Rules: wages + employer's EPF and ESIC + service charge (% of wages, per industry) + platform fee for each worker with a paid day, then GST on everything. CGST and SGST inside one state, IGST between states
  - Issued invoices are locked; a mistake is cancelled with a credit note for the full amount and invoiced again
  - Measured on a laptop with 900 industries and 105,000 workers: month page 163 ms, issuing all 900 in 19 s, 180-day list 661 ms with 12 months of wages
  - [ ] Before launch (P0): an accountant confirms GST 18% on the whole amount, the SAC (sources disagree on 998513), and the invoice and credit note layout; an admin then marks the GST rate verified. The live system refuses invoices until then
  - [ ] Before launch (P0): e-invoicing is compulsory above Rs 5 crore turnover a year, about 400 workers at the sample wage. IRNs are typed in by hand now; decide on a connection to the portal and print its signed QR code
  - [ ] Ask the accountant whether Haryana needs its own GST registration; the app holds one GSTIN of ours
  - [ ] Import the billing details of all industries (Bulk import)
  - [ ] Payments received and overdue invoices are not tracked
- [x] M5 properties, beds, stays
  - [ ] Load the real owners and their rooms: import owners first, then "PG rooms and beds"; an area manager checks each property
  - [ ] Before launch: the approved privacy notice must say that a room's owner sees the worker's name and number after a confirmed booking (in the draft since M5)
- [x] M6 role dashboards
  - Four key numbers on every first page; the full overview (by day, area, industry and month) for admin, area manager, HR and payroll
  - Attendance: approved days only, without weekly offs, holidays and paid leave; a half day counts as half
  - Measured on a laptop with 900 industries and 105,000 workers: admin first-page numbers about 100 ms, admin overview about 300 ms, HR 5 ms
  - [ ] Wages are shown as locked, not as paid: the app does not get the bank's confirmation
- [x] M7 insurance records, scheme matcher
  - Insurance: record only; alerts 30 and 7 days before the end to admins and the area's managers
  - Schemes: nine starting schemes, all UNVERIFIED and hidden from workers until an admin has checked them
  - [ ] An admin compares each scheme with its official page, in both languages, and marks it as checked
  - [ ] Haryana Chirayu: news of a wider income limit from 1 Nov 2026 is not confirmed; check it first
  - [ ] Enter the real insurance policies
  - [ ] e-Shram is left out: it is for workers without EPF or ESIC, and ours normally have them
  - [ ] Before launch: the approved privacy notice must mention insurance and scheme matching (in the draft since M7)
- [ ] M8 security review, restore test, load test, pilot (500 workers, 5 industries, 5 PGs), then expand by area
  - [x] Security review: every route tried without login, without page token, with other people's ids and with hostile input, for all roles; no known weakness in the packages used
  - [x] Restore test: 49 tables, 20,040 rows, all the same after the restore (development data; full size not tried)
  - [x] Load test with 105,000 workers: p95 194 ms at 80 requests a second, no errors (laptop, about 120 a second is its limit)
  - [x] Pilot checklist: docs/pilot.md
  - [ ] Independent security test before real workers' data is entered
  - [ ] Repeat load and restore test on the real server
  - [ ] Pilot with real people, then expand by area

## Debug checklist (run before every release)
- [ ] Each role sees only its own data (try changing IDs in URLs)
- [ ] OTP expiry, resend, rate limit
- [ ] Double tap or weak network creates no duplicate ticket or demand
- [ ] Two users cannot take the same bed or assign the same worker twice
- [ ] Wage below minimum, or missing wage row, is blocked
- [ ] Dates correct in IST, including midnight and night shifts
- [ ] Hindi text fits at 360px
- [ ] Large or wrong-type uploads rejected
- [ ] Logs hold no OTPs, ID numbers or documents
- [ ] Migrations run up and down on a copy of data

- [x] Wage run re-run gives identical totals; no worker paid twice or missed
- [x] No worker-side fee or unauthorised deduction anywhere (checked for wages in M4b and for housing in M5)

## Bug log
| ID | Date | Module | Severity | Steps | Expected / actual | Status | Test added |
|---|---|---|---|---|---|---|---|
| 1 | 26 Dec 2026 | all | High | 120 requests a second | Slower answers / the app stood still, even the health check | Fixed | test_more_people_than_connections |
| 2 | 26 Dec 2026 | attendance, dashboard | High | 30 requests a second with 105,000 workers | Pages open / some failed, others took up to 10 s | Fixed | load test |
| 3 | 26 Dec 2026 | all | Medium | Impossible id, date or characters in an address | Refused / server error 500 | Fixed | test_hostile_input_never_breaks_a_page |
| 4 | 26 Dec 2026 | auth | Low | Wait until a login has ended | Record deleted / kept for ever | Fixed | test_ended_sessions_and_old_login_attempts_are_deleted |
| 5 | 26 Dec 2026 | workers | Low | Open the link of a removed photo | Not found / server error 500 | Fixed | test_a_removed_photo_is_not_found |

## Monthly research review
- [ ] Minimum wages and dearness allowance (both states)
- [ ] EPF / ESIC ceilings and rules
- [ ] Scheme rules; update last-checked dates
- [ ] PM-VBRY (joining window ends 31 Jul 2027)
- [ ] DPDP readiness (May 2027)

## Scale plan (current: 25-35k workers)
| Stage | Workers | Must have |
|---|---|---|
| Launch | up to 35,000 | 2 app servers, managed Postgres with point-in-time recovery, Redis, job worker, object storage, monitoring |
| Growth | 35,000 - 70,000 | connection pooling, partitioned attendance and audit tables, read replica for reports |
| Target | 70,000 - 105,000 | more app and job workers, archive old data, disaster recovery drill |

Load assumptions to test: about 5.5 million punches a month at 105,000 workers (2 a day, 26 days); shift-change peaks; a full wage run finishing within 1 hour.
Upgrade trigger: p95 over 500 ms, database CPU over 60% sustained, or job backlog.

## Later ideas
WhatsApp updates, voice-note tickets, biometric / geo attendance, Bawal / Dharuhera / Manesar rollout, mobile app.
