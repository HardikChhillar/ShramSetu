# future_task.md

What comes next, in order. [task.md](task.md) says what is done and what still blocks the launch; this
file says what to build after that, and why. A task moves to task.md when work on it starts.

Size: S = up to a day of building, M = a few days, L = a week or more. These are rough guesses.

## 1. Make the gate ready for real companies

Built on 27 Dec 2026: each company chooses hand, face, fingerprint, or face and fingerprint.
Not yet tried with a real machine, a real tablet or real workers.

| | Task | Why | Needs | Size |
|---|---|---|---|---|
| [ ] | Try one real fingerprint machine with `scripts/gate_bridge.py` | Written without a machine to test on; each brand differs a little | One machine that can push punches ("ADMS") and a computer beside it | S |
| [ ] | One week at one gate: face, fingerprint and hand sheet side by side | We must know how often a face is not recognised, or taken for someone else, with our workers and our light. Then set `FOUND`, `CLEAR` and `WITH_NUMBER` in `app/modules/gate/service.py` | 50 to 100 workers who agree, one tablet, one guard | M |
| [ ] | Written consent for faces, checked by a lawyer | A face cannot be changed like a password. The text in the app is a draft | Lawyer, data protection rules | S |
| [ ] | Decide the rule for people who say no | No pressure: by hand must stay just as good | Business | S |
| [ ] | Stop printed photos and phone pictures (blink or turn the head) | Today only the guard prevents this | Choice of software; ask before adding it | M |
| [ ] | Tablet keeps working without a network | Now a face needs the network; fingerprint punches are already kept and sent later | Decision: faces of one company would have to be stored on the tablet, encrypted | L |
| [ ] | Alert when a gate has been silent for a whole shift | A broken gate is otherwise noticed only on the sheet | Nothing | S |
| [ ] | More than about 20 faces a second | One laptop process manages about 21 to 26 a second. All companies changing shift at once would need more: more processes, or own servers for faces | Real numbers from the pilot | M |

## 2. Shift planning (a gap found while building the gate)

Outside the sample data nobody can plan who works which shift. The gate copes: it takes the shift that
starts nearest to the arrival. But "missing" and "late" on the shift board mean little without a plan.

- [ ] M: HR plans a week for each shift, copies last week, and uploads a file
- [ ] S: a worker sees next week's shifts and gets an SMS when a shift changes
- [ ] S: a warning for less than 8 hours between two shifts, or no day off in 7 days (limits to be checked by the
      labour-law consultant)

## 3. More from the Shramik.ai idea

Built: a skill check with questions read aloud, spoken or typed answers, decided by an area manager. The code is
ours. Shramik.ai has no licence, so nothing was copied.

- [ ] S: trade experts check the questions; then set `VERIFIED = True` in `app/modules/skillcheck/questions.py`
- [ ] S: tell the worker by SMS when the skill check is decided
- [ ] M: ticket by voice in Hindi. Not through the browser's own voice service, because a complaint about
      harassment must not go to another company without a contract
- [ ] M: a better Hindi voice (for example Sarvam) if the phone's own voice is not good enough. Needs an account, a
      contract and a changed privacy notice
- [ ] M: a phone number to call for people without a smartphone: next shift, last wage, raise a problem
- [ ] M: a skill card with a QR code that the worker decides to show
- [ ] L: video or photo of the work itself as proof of a skill
- [ ] If code of Shramik.ai is to be used: a licence agreed by all five people named in its README

## 4. Money

- [ ] M: files for EPF and ESIC returns. Needs UAN and ESIC numbers of workers and the current official formats
- [ ] S: Haryana Labour Welfare Fund, before Haryana starts
- [ ] M: read the bank's answer file, so that a worker sees "paid" and failed payments are listed (today: the day the
      wages were sent to the bank, for the whole company)
- [ ] M: e-invoicing connection with signed QR code (compulsory above Rs 5 crore turnover)
- [ ] S: days to pay for each company from its contract (now 30 for all), and a reminder before and after
- [ ] S: interest or a stop on new workers when a company is long overdue: business decision first

## 5. Safe and steady operation

- [ ] M: shared private file storage; needed before a second web server
- [ ] M: monitoring and alerts (slow pages, errors, waiting jobs, full disk)
- [ ] S: tests on GitHub in parallel, about 3 minutes instead of 9
- [ ] M: attendance and audit tables split by month, before 70,000 workers
- [ ] S: page that shows a worker everything we hold about them, as a file
- [ ] M: independent security test, again after each big change

## 6. Later ideas

- [ ] WhatsApp messages next to SMS (needs an approved business account)
- [ ] Attendance by phone location, for small sites without a gate
- [ ] Canteen and bus lists from the shift plan
- [ ] Training videos for the trades where most people get "not yet"
- [ ] Bengali and Odia, after counting which languages workers want
- [ ] Bawal, Dharuhera and Manesar, one area at a time after the pilot

## We will not build

- Any fee, paid tier or deduction for workers
- A score that follows a worker around, or automatic hiring and firing
- Watching faces during work; a face is used at the gate only, after agreement
- Fingerprints on our server, Aadhaar numbers, or a face check against Aadhaar
- Wages that depend only on a machine: HR sends the sheet, our staff approve it
