"""Load test at full size: 105,000 workers, 900 industries, many people at once.

    uv run python scripts/load_test.py fill            makes the database shramsetu_scale
    uv run python scripts/load_test.py run RATE [SECS] sends RATE requests a second to port 8001
    uv run python scripts/load_test.py drop            removes the database again

README, "Load test", shows how to start the server for it. All people are invented.
"""

import asyncio
import os
import random
import sys
import time
import uuid
from collections import Counter, defaultdict
from datetime import timedelta

from dotenv import dotenv_values
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

NAME = "shramsetu_scale"
SECRET = "load-test-only-not-a-real-secret-0123456789"  # noqa: S105
BASE = "http://127.0.0.1:8001"
DEV = make_url(dotenv_values(".env")["DATABASE_URL"] or "")
BIG = DEV.set(database=NAME)
os.environ.update(
    DATABASE_URL=BIG.render_as_string(hide_password=False),
    APP_ENV="test",
    SECRET_KEY=SECRET,
    SAMPLE_DATA_ENABLED="false",
)

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402

from app.core.clock import ist_date, utcnow  # noqa: E402
from app.core.crypto import digest, sign  # noqa: E402
from app.modules.auth.privacy import NOTICE_VERSION  # noqa: E402

LOGINS = {"worker": 3000, "hr": 300, "area_manager": 10, "admin": 3, "payroll": 3}
FILL = [
    "insert into area(code,name,state) values('N','Neemrana','Rajasthan'),('B','Bawal','Haryana')",
    "insert into industry(area_id,code,name,is_sample)"
    " select 1+n%2,'I'||n,'Industry '||n,false from generate_series(1,900) n",
    "insert into worker(area_id,code,full_name,skill,home_state,enrolled_on,status,is_sample)"
    " select 1+(n%900+1)%2,'W'||n,'Person '||n,'helper','Bihar',current_date,'VERIFIED',true"
    " from generate_series(1,107000) n",
    "insert into user_account(phone,full_name,role,is_active,is_sample,industry_id,worker_id)"
    " select '+9170000'||lpad(n::text,5,'0'),'Admin '||n,'admin',true,true,null::int,null::int"
    " from generate_series(1,3) n union all"
    " select '+9171000'||lpad(n::text,5,'0'),'Pay '||n,'payroll',true,true,null,null"
    " from generate_series(1,3) n union all"
    " select '+9172000'||lpad(n::text,5,'0'),'Manager '||n,'area_manager',true,true,null,null"
    " from generate_series(1,10) n union all"
    " select '+9173000'||lpad(n::text,5,'0'),'HR '||n,'hr',true,true,n,null"
    " from generate_series(1,900) n union all"
    " select '+9190'||lpad(n::text,8,'0'),'Person '||n,'worker',true,true,null,n"
    " from generate_series(1,105000) n",
    "insert into user_account(phone,full_name,role,is_active,is_sample)"
    " select '+9174000'||lpad(n::text,5,'0'),'Owner '||n,'owner',true,true"
    " from generate_series(1,450) n",
    "insert into user_area(user_id,area_id) select id,1+id%2 from user_account"
    " where role in ('area_manager','owner')",
    "insert into assignment(area_id,industry_id,worker_id,skill,wage_class,start_date,cancelled,"
    "created_at) select 1+(w%900+1)%2,w%900+1,w,'helper','UNSKILLED',current_date-300,false,now()"
    " from generate_series(1,105000) w",
    "insert into assignment_wage(assignment_id,from_date,monthly,minimum_wage_id)"
    " select id,start_date,9000,(select min(id) from minimum_wage) from assignment",
    "insert into demand(area_id,industry_id,status,start_date,note,core_activity,core_note,"
    "client_key,created_by,created_at) select i.area_id,i.id,'ACCEPTED',current_date,'',false,'',"
    "'k'||i.id||'-'||g,1,now() from industry i, generate_series(1,5) g",
    "insert into demand_line(demand_id,skill,wage_class,quantity,monthly_wage,filled)"
    " select id,'helper','UNSKILLED',10,9000,id%10 from demand",
    "insert into shift(area_id,industry_id,code,start_time,end_time) select i.area_id,i.id,"
    "t.code,t.a::time,t.b::time from industry i, (values ('A','06:00','14:00'),"
    "('B','14:00','22:00'),('C','22:00','06:00')) t(code,a,b)",
    "insert into roster_entry(area_id,worker_id,shift_id,work_date,starts_at,ends_at,"
    "in_at,out_at)"
    " select *,case when a<now() then a end,case when b<now() then b end from"
    " (select a.area_id,a.worker_id,s.id,d,(d+s.start_time) at time zone 'Asia/Kolkata' as a,"
    "(d+s.start_time+interval '8 hours') at time zone 'Asia/Kolkata' as b"
    " from assignment a join shift s on s.industry_id=a.industry_id"
    " and s.code=(array['A','B','C'])[1+(a.worker_id/900)%3], (select current_date-5+g as d"
    " from generate_series(0,6) g) days) planned",
    "insert into punch(roster_entry_id,kind,at) select r.id,k.kind,"
    "case k.kind when 'IN' then r.starts_at else r.ends_at end from roster_entry r,"
    " (values('IN'),('OUT')) k(kind)"
    " where case k.kind when 'IN' then r.starts_at else r.ends_at end < now()",
    "insert into attendance_sheet(area_id,industry_id,shift_id,work_date,status,version,"
    "submitted_by,submitted_at,approved_by,approved_at,people_due,people_worked)"
    " select s.area_id,s.industry_id,s.id,current_date-g,'APPROVED',1,2,now(),1,now(),38,30+s.id%8"
    " from shift s, generate_series(2,120) g",
    "insert into attendance(area_id,sheet_id,worker_id,assignment_id,work_date,status,overtime)"
    " select r.area_id,h.id,r.worker_id,a.id,h.work_date,'PRESENT',0 from attendance_sheet h"
    " join roster_entry r on r.shift_id=h.shift_id and r.work_date=current_date"
    " join assignment a on a.worker_id=r.worker_id where h.work_date>=current_date-12",
    "insert into ticket(area_id,worker_id,industry_id,created_by,client_key,kind,category,details,"
    "status,private,shared,created_at,due_at,reopened) select 1+(w%900+1)%2,w,w%900+1,1,'t'||w,"
    "case when w%3=0 then 'STAY' else 'WORK' end,'OTHER','x','OPEN',false,false,now(),"
    "now()+(w%9-4)*interval '1 hour',0 from generate_series(1,12000) w",
    "insert into wage_run(area_id,industry_id,month,status,version,problems,blocked,created_by,"
    "submitted_by) select i.area_id,i.id,m::date,'SUBMITTED',1,'[]',false,3,3 from industry i,"
    " generate_series(date_trunc('month',current_date)-interval '6 month',"
    "date_trunc('month',current_date)-interval '1 month','1 month') m",
    "insert into payslip(run_id,worker_id,area_id,monthly,present,half_days,paid_leave,holidays,"
    "weekly_offs,absent,paid_days,overtime_hours,basic,overtime_pay,arrears,gross,epf,esic,"
    "recovered,other,net,employer_epf,employer_esic) select r.id,w.id,r.area_id,16000,24,0,0,0,4,1,"
    "24,0,15000,0,0,15000,1800,113,0,0,13087,1950,488 from worker w join wage_run r"
    " on r.industry_id=w.id%900+1 where w.id<=105000",
    "update wage_run set status='APPROVED',approved_by=1",
    "insert into property(area_id,owner_id,name,address,guests,notes,status,version,checked_by)"
    " select a.area_id,a.user_id,'PG '||a.user_id||'-'||g,'Lane '||g,'ANY','','VERIFIED',1,1"
    " from user_area a join user_account u on u.id=a.user_id and u.role='owner',"
    " generate_series(1,2) g",
    "insert into room(property_id,name,rent,deposit,checked)"
    " select p.id,'R'||g,2000,1000,true from property p, generate_series(1,11) g",
    "insert into bed(room_id,number,closed) select r.id,g,false from room r,generate_series(1,4) g",
    "insert into stay(area_id,property_id,room_id,bed_id,worker_id,status,rent,deposit,start_date,"
    "created_by,created_at) select p.area_id,p.id,r.id,b.id,b.id,'STAYING',2000,0,current_date-30,"
    "1,now() from bed b join room r on r.id=b.room_id join property p on p.id=r.property_id"
    " where b.id<=36000",
    "update scheme set status='VERIFIED',checked_at=now(),checked_by=1",
    f"insert into consent(user_id,version,language,accepted_at) select id,'{NOTICE_VERSION}','hi',"  # noqa: S608
    "now() from user_account",
]


def token(role: str, n: int) -> str:
    return f"load-{role}-{n}"


def drop() -> None:
    with create_engine(DEV, isolation_level="AUTOCOMMIT").connect() as c:
        c.execute(text(f"drop database if exists {NAME} with (force)"))


def fill() -> None:
    drop()
    with create_engine(DEV, isolation_level="AUTOCOMMIT").connect() as c:
        c.execute(text(f"create database {NAME}"))
    command.upgrade(Config("alembic.ini"), "head")
    big = create_engine(BIG)
    for statement in FILL:
        with big.begin() as c:
            started = time.monotonic()
            c.execute(text("set local session_replication_role = 'replica'"))
            c.execute(text(statement))
            if (took := time.monotonic() - started) > 5:
                print(f"{took:.0f} s  {statement[:50]}")
    with big.begin() as c:
        for role, count in LOGINS.items():
            ids = c.scalars(
                text("select id from user_account where role=:r order by id limit :n"),
                {"r": role, "n": count},
            )
            rows = [{"u": u, "h": digest(token(role, n))} for n, u in enumerate(ids)]
            c.execute(
                text(
                    "insert into user_session(token_hash,user_id,created_at,expires_at)"
                    " values(:h,:u,now(),now()+interval '1 day')"
                ),
                rows,
            )
    with big.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        c.execute(text("vacuum analyze"))
        print(c.scalar(text("select pg_size_pretty(pg_database_size(current_database()))")))


# Weight, role, address. The busiest half hour at 105,000 workers is about 80 requests a second:
# one worker in five opens three pages (35), one HR user in five watches a shift board that asks
# every 5 seconds (36), and all others together (9). At 35,000 workers it is a third of that.
MIX = [
    (15, "worker", "/"), (7, "worker", "/my-days"), (6, "worker", "/my-pay"),
    (3, "worker", "/stays"), (3, "worker", "/tickets"), (2, "worker", "/schemes"),
    (2, "worker", "/rooms"), (1, "worker", "/insurance"), (3, "worker", "SEND ticket"),
    (2, "nobody", "ASK login code"),
    (36, "hr", "/api/v1/shifts/live"), (3, "hr", "/"), (3, "hr", "/attendance"),
    (3, "hr", "SEND attendance"), (1, "hr", "/demands"),
    (1, "area_manager", "/"), (2, "area_manager", "/api/v1/shifts/live"),
    (1, "area_manager", "/attendance/queue"), (1, "area_manager", "/tickets"),
    (0.3, "admin", "/"), (0.2, "admin", "/overview"), (0.3, "admin", "/workers?q=Person+555"),
    (0.2, "admin", "/admin/compliance"), (0.3, "payroll", "/"), (0.2, "payroll", "/payroll"),
]  # fmt: skip


async def run(rate: float, seconds: int) -> None:
    import httpx

    big = create_engine(BIG)
    day = ist_date(utcnow()) - timedelta(days=1)
    crews: dict[int, list[tuple[int, list[int]]]] = defaultdict(list)
    with big.connect() as c:
        crew_rows = c.execute(
            text(
                "select s.industry_id, s.id, array_agg(r.worker_id) from shift s"
                " join roster_entry r on r.shift_id=s.id and r.work_date=:d "
                " where s.industry_id<=300 group by 1,2"
            ),
            {"d": day},
        )
        for industry, shift, people in crew_rows:
            crews[industry].append((shift, people))
    rng = random.Random()
    times: dict[str, list[float]] = defaultdict(list)
    wrong: Counter[str] = Counter()
    limits = httpx.Limits(max_connections=400, max_keepalive_connections=400)
    async with httpx.AsyncClient(base_url=BASE, limits=limits, timeout=30) as client:

        async def one(role: str, what: str, due: float) -> None:
            n = rng.randrange(LOGINS.get(role, 1))
            head = {"cookie": f"session={token(role, n)}"}
            if role != "nobody":
                head["x-csrf-token"] = sign("csrf", token(role, n))
            try:
                if what == "SEND ticket":
                    form = {"kind": "STAY", "category": "WATER", "details": "No water"}
                    form["client_key"] = str(uuid.uuid4())
                    found = await client.post("/api/v1/tickets", data=form, headers=head)
                elif what == "SEND attendance":
                    shift, people = rng.choice(crews[n + 1])
                    marks = [{"worker_id": w, "status": "PRESENT"} for w in people]
                    url = f"/api/v1/attendance/sheets/{shift}/{day}"
                    found = await client.put(url, json={"marks": marks}, headers=head)
                elif what == "ASK login code":
                    # Each from another phone and address, as the load balancer would tell us.
                    a, b = rng.randrange(256), rng.randrange(256)
                    head = {"x-forwarded-for": f"10.{a}.{b}.{rng.randrange(256)}"}
                    phone = f"9{rng.randrange(10**9):09}"
                    found = await client.post(
                        "/api/v1/auth/otp", json={"phone": phone}, headers=head
                    )
                else:
                    found = await client.get(what, headers=head)
                if found.status_code >= 300:
                    wrong[f"{found.status_code} {role} {what}"] += 1
            except httpx.HTTPError as exc:
                wrong[f"{type(exc).__name__} {role} {what}"] += 1
            # From the moment the person tapped, so waiting in a queue counts too.
            times[f"{role} {what}"].append((time.perf_counter() - due) * 1000)

        start, tasks = time.perf_counter() + 0.5, []
        weights = [w for w, _, _ in MIX]
        due = start
        while due < start + seconds:
            await asyncio.sleep(max(0.0, due - time.perf_counter()))
            _, role, what = rng.choices(MIX, weights)[0]
            tasks.append(asyncio.create_task(one(role, what, due)))
            due += rng.expovariate(rate)
        await asyncio.gather(*tasks)
        took = time.perf_counter() - start

    def share(values: list[float], part: float) -> float:
        return sorted(values)[min(len(values) - 1, int(len(values) * part))]

    everything = [t for found in times.values() for t in found]
    half, most, worst = (share(everything, part) for part in (0.5, 0.95, 0.99))
    print(
        f"\n{rate:.0f}/s asked, {len(everything) / took:.0f}/s answered, {len(everything)} sent:"
        f" half {half:.0f} ms, p95 {most:.0f} ms, p99 {worst:.0f} ms, errors {sum(wrong.values())}"
    )
    for name, found in sorted(times.items(), key=lambda item: -share(item[1], 0.95)):
        half, most = share(found, 0.5), share(found, 0.95)
        print(f"  {name:38} {len(found):5}  half {half:6.0f}  p95 {most:6.0f}")
    for problem, count in wrong.most_common(10):
        print(f"  WRONG {count} x {problem}")


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["fill"]:
            fill()
        case ["drop"]:
            drop()
        case ["run", rate, *more]:
            asyncio.run(run(float(rate), int(more[0]) if more else 30))
        case _:
            raise SystemExit(__doc__)
