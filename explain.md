# ShramSetu, and where Shramik.ai can add to it

For our team and for the Shramik.ai team. Written 26 Dec 2026, after reading the code of both projects.
Shramik.ai was read, not run (`main` branch, last change 10 Apr 2026).

## In short

- **ShramSetu** looks after a worker *from the day they join*: job, attendance, pay, complaints, room,
  insurance and government schemes. It is built and tested, but no real worker uses it yet.
- **Shramik.ai** answers one question *before* that: "What can this person really do?" An AI talks with the
  worker in Hindi, looks at a photo of their work and suggests a score. It is a working prototype.
- **They fit together because ShramSetu has a gap here.** Today a worker's skill is one word that somebody
  picked from a list. Nobody checks it.
- **Our proposal:** add a *skill check* and *Hindi voice* to ShramSetu, using Shramik.ai's interview
  questions, scoring and speech code. Leave out its job board, its Karma score and its face check.

---

## Part 1: ShramSetu

### What it is for

We employ workers and send them to factories in industrial areas. The first area is Neemrana in Rajasthan.
The factories pay us; we pay the workers.

Three rules shape everything:

1. **Workers pay us nothing.** No fee, no deduction, no paid plan. The law forbids it (OSH Code, section 49).
2. **Rent is never taken from wages.** We record the stay; the worker pays the room owner directly.
3. **Everybody sees only what they need.** A factory never sees another factory's workers.

It is designed for 105,000 workers, 900 factories and 450 room owners.

### Who uses it

| Person | What they do in the app |
|---|---|
| Worker | Sees shifts, attendance, payslips and rooms; reports problems. Hindi first, simple phone, weak network |
| Factory HR | Asks for workers, sends attendance, sees its invoices |
| Area manager | Checks and assigns workers, approves attendance, solves problems, only in their own areas |
| Payroll | Prepares wages, bank files and invoices |
| Room (PG) owner | Lists rooms and beds, confirms guests |
| Admin | Users, legal checks, private complaints, final approvals |

### A worker's path today

```mermaid
flowchart LR
    A[Joins with phone number] --> B[Identity is checked]
    B --> C[Assigned to a factory]
    C --> D[Shifts and attendance]
    D --> E[Wages and payslip]
    E --> F[Invoice to the factory]
    C --> G[Room, insurance, schemes]
    C --> H[Problems and answers]
```

### What is built

| Part | What it does | Important rule |
|---|---|---|
| Login and privacy | Login by SMS code, consent, record of every change | No full Aadhaar numbers; nobody under 18 |
| Workers | Join alone, with help, or by Excel | A person checks the identity |
| Requests and jobs | HR asks for people, we assign them | Never below the minimum wage; one job at a time |
| Shifts and attendance | Live shift board, daily sheets, worker can object | Whoever sends a sheet cannot approve it |
| Wages | Monthly run, payslips, bank file | Two people; locked after approval |
| Invoices | Wages, statutory costs, service charge, platform fee, GST | Locked; mistakes need a credit note |
| Problems (tickets) | Work, wage, room, safety, harassment | Safety and harassment go straight to admins |
| Rooms | Checked rooms, booking, stays | No bed can be booked twice |
| Insurance and schemes | What covers me, what I may get | "You may be eligible", never a promise |
| Dashboards | Key numbers for each role | Nobody sees a number they could not open |

### How it is built

One Python application (FastAPI) with separate modules, a PostgreSQL database, Redis for background jobs, and
plain web pages that stay light on cheap phones. Each module has its own rules and talks to the others only
through their services, so **a new module can be added without changing the old ones**.

### Where it stands

- 326 automatic tests pass. Every page was tried with wrong logins and other people's record numbers.
- With 105,000 invented workers on a laptop, 95% of requests were answered within 0.2 s at the busiest hour we
  expect.
- Still open before real use: SMS provider, a server, checked wage and tax rates, an approved privacy notice,
  and a pilot with 500 workers ([docs/pilot.md](docs/pilot.md)).

---

## Part 2: Shramik.ai

### What it does

The worker says what they do and talks with an AI in Hindi, English or a mix. For skilled trades the AI asks
trade questions and looks at a photo of a small task. For helpers it asks about reliability, availability and
willingness to learn. At the end there is a score, a summary and a "Skill Passport". Unclear cases go to a person.

### What is really in the code

The README describes the vision. We compared it with the code, so that we plan with what exists.

| Topic | In the code | What that means for us |
|---|---|---|
| Interview in Hindi and English | Yes, with instructions for each trade | **The most valuable part** |
| Scoring by topic, with weights | Yes, 5 profiles: garment, beauty, carpenter, electrician, general labour | Reuse the method |
| Photo of the work | Yes, scored by AI | Reuse as a hint, not as a verdict |
| Hindi speech, both directions | Yes, through Sarvam AI | **Reuse, also outside interviews** |
| Phone interview | Yes, through Twilio (the README says Exotel) | Reuse the idea; calls are not checked for origin |
| Review by a person | Yes | Reuse the idea; we need it for every result |
| Karma score and tiers | Yes, a formula | Leave out |
| "Trained" machine-learning model | No. Its own note says the weights come from the formula. The accuracy figures there have no data behind them in the repository | Do not use or quote |
| WhatsApp interview | Only a label; no connection | Would have to be built |
| Food service trade | Named in the README, no own profile | Would have to be built |
| Hiring | Returns an answer but saves nothing | Not needed, we have assignments |
| **Login and permissions** | **None found.** Whoever reaches the server can read workers, interviews and reviews | **Must not go online with real people as it is** |
| Consent, deleting data | None found | ShramSetu already has both |
| Tests | 4 | We would add tests for all we take over |

None of this is unusual for a prototype. It only decides *how* we join the two.

---

## Part 3: Where Shramik.ai can add to ShramSetu

```mermaid
flowchart LR
    A[Joins] --> B[Identity is checked]
    B --> S[NEW: skill check in Hindi]
    S --> R[NEW: area manager confirms]
    R --> C[Assigned to a fitting job]
    C --> D[Attendance and wages]
    C --> H[Problems]
    V[NEW: Hindi voice] -.-> A
    V -.-> H
```

### 1. Skill check (add first)

**Today:** the skill is one word from a list: helper, packer, loader, housekeeping, machine operator, fitter,
welder, electrician, driver or other. When HR asks for welders, we list people who *say* they weld.

**With Shramik.ai:** after the identity check, the worker is invited to a short talk in Hindi. The AI suggests
a result with reasons. The area manager reads or hears it and decides: *confirmed*, *not confirmed* or *ask again*.

**Gain:** confirmed people come first in the list, fewer wrong placements, fewer replacement requests, and
proof for the factory.

Fit with our skills:

| Our skill | What Shramik.ai has | Work needed |
|---|---|---|
| Electrician | Own profile | Adapt from homes to factories |
| Helper, packer, loader, housekeeping | General labour profile | Shorten |
| Machine operator, fitter, welder | Nothing | New questions, written with experienced people |
| Driver | Nothing | Checking the licence matters more than an interview |

### 2. Hindi voice (add second)

Many workers read little. The same speech code can:

- read a page or a payslip aloud,
- let a worker **say** a problem instead of typing it,
- help to fill in the joining form by voice.

This helps every worker, not only new ones. Safety and harassment reports must not be sent to an outside
speech service unless the worker has clearly agreed.

### 3. Phone line for people without a smartphone (later)

Shramik.ai's phone code shows how. A worker calls, speaks and gets a ticket number by SMS. It costs money per
minute, so we decide after the pilot.

### 4. Skill card for the worker (later)

The worker can show a confirmed skill to others through a link that **they** create and that ends by itself.
In Shramik.ai the passport is open to everyone who has the worker's number in the system; ours must not be.

### What we leave out, and why

| Part | Reason |
|---|---|
| Job board and direct hiring | Our workers are employed by us and assigned by us. Shramik.ai's message, "no middleman", also does not fit a company that supplies workers. Both teams should talk about this openly |
| Karma score (0 to 1000) | One number for a person is hard to explain and to correct. It also gives phone interviews only 60% of the skill points, a disadvantage for people with simple phones |
| Face and hand checks by camera | Sensitive data, heavy for cheap phones, and wrong alarms hurt honest people |
| Its web pages and database | A second app, a second login and a second copy of personal data |

### Rules for the AI

1. **The AI suggests, a person decides.** It never rejects anybody.
2. **It never touches wages.** Pay follows the job's wage class and the minimum wage, not a score.
3. **It is free and voluntary.** Saying no has no disadvantage; an area manager can check the skill in person.
4. The worker sees the result in simple words and can ask for a new check.
5. The AI gets no name, phone number, Aadhaar digits or address, only trade, answers and photo.
6. Sound recordings are deleted after they are written down. Answers and photos are deleted after a fixed time.
7. No points for good English or fine speech.
8. Only from 18. Shramik.ai accepts from 14 and asks for sex and address; we need neither.

---

## Part 4: How to join them

| Way | For | Against |
|---|---|---|
| **A. New module in ShramSetu** (recommended) | One login, one database, our rules and tests apply | The useful parts must be moved over and adapted |
| B. Shramik.ai as a separate service | Both teams work on their own | It first needs login, permissions, consent and tests; two systems to run |
| C. Put ShramSetu into a fork of Shramik.ai | Quick to start | Two different apps in one place. A fork of a public repository is public too |

With way A:

| From Shramik.ai | Goes to ShramSetu |
|---|---|
| Interview instructions (`agents/interview-system-*.md`) | `app/modules/skills/`, rewritten for our trades |
| Topics and weights (`agents/screening_logic.py`) | Rules in the new module, editable by admins |
| Hindi speech (`services/sarvam_speech.py`) | `app/integrations/speech.py`, with a fake one for development |
| AI connection (Azure OpenAI) | `app/integrations/interviewer.py`, with a fake one for development |
| Review of unclear cases | A list for area managers, for **every** result |

### Steps

| Step | What | Finished when |
|---|---|---|
| 0 | Permission, decisions below, where the code lives | Written yes from everybody involved |
| 1 | Skill check **without AI**: area manager asks set questions and confirms | Confirmed people come first in the list |
| 2 | Voice: read aloud, speak a problem | 10 workers have used it without help |
| 3 | AI interview for **one** trade, next to the manager's own check | Both agree often enough, a limit we set before |
| 4 | More trades, one at a time | The same test passes for each |

Step 1 is useful even if the AI never comes. It also gives us the honest comparison we need to judge the AI in
step 3. The pilot of ShramSetu should not wait for any of this.

### What it needs

- Accounts and keys for Azure OpenAI and Sarvam AI, paid per use. We have no price yet; test with 50
  interviews before promising anything.
- A check of where both companies store and process data, and contracts with them.
- A new privacy notice. Our present draft does not mention AI, voice or photos of work.

---

## Part 5: To decide together

1. **Permission.** Shramik.ai has no licence, and its README names five contributors. Without a licence nobody
   else may reuse the code. Can all five agree in writing, or add a licence?
2. **Who owns** the joined result, and who looks after which part?
3. **Way A, B or C?** We recommend A.
4. **Where does the code live?** We recommend a private repository with both teams invited.
5. **First trade for the AI?** We suggest electrician, because the questions exist, or the skill that factories
   ask for most.
6. **Who pays** for AI and speech?
7. Is everybody comfortable that Shramik.ai says "no middleman" while we employ and supply workers?
