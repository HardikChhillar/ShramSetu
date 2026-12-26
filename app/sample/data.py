"""Invented people and companies. Nothing here refers to a real person or business."""

from datetime import date, time

from app.core.permissions import Role

AREA = ("NEEMRANA", "Neemrana", "Rajasthan")
WORKERS_PER_INDUSTRY = 100

INDUSTRIES = [
    "Aravali Auto Parts", "Bluepeak Packaging", "Citrine Electricals", "Deccan Moulding",
    "Everline Textiles", "Fairway Appliances", "Granite Castings", "Harit Foods",
    "Indus Fasteners", "Jyoti Glassworks", "Kaveri Polymers", "Lotus Wire & Cable",
]  # fmt: skip

# Four timetables, so shift changes are spread through the day.
TIMETABLES: list[dict[str, tuple[time, time]]] = [
    {"A": (time(6), time(14)), "B": (time(14), time(22)), "C": (time(22), time(6)),
     "G": (time(9), time(17, 30))},
    {"A": (time(8), time(16)), "B": (time(16), time(0)), "C": (time(0), time(8)),
     "G": (time(9, 30), time(18))},
    {"A": (time(7), time(15)), "B": (time(15), time(23)), "C": (time(23), time(7)),
     "G": (time(10), time(18, 30))},
    {"A": (time(6, 30), time(14, 30)), "B": (time(14, 30), time(22, 30)),
     "C": (time(22, 30), time(6, 30)), "G": (time(8, 30), time(17))},
]  # fmt: skip
SHIFT_MIX = "AAABBBCCGG"

FIRST = [
    "Aarti", "Ajay", "Amit", "Anita", "Arun", "Bablu", "Chandan", "Deepak", "Dinesh", "Farhan",
    "Geeta", "Gopal", "Imran", "Kavita", "Kishan", "Lalita", "Mahesh", "Manoj", "Meena", "Mukesh",
    "Naresh", "Pooja", "Prakash", "Rahul", "Rajesh", "Rekha", "Salim", "Sanjay", "Sunita", "Vikas",
]  # fmt: skip
LAST = [
    "Ansari", "Bairwa", "Das", "Gurjar", "Jatav", "Khan", "Kumar", "Kumari", "Mahto", "Mandal",
    "Meena", "Paswan", "Prajapati", "Rawat", "Saini", "Sharma", "Singh", "Verma", "Yadav",
]  # fmt: skip
SKILLS = ["helper", "helper", "helper", "packer", "machine_operator", "loader", "fitter", "welder"]
HOME_STATES = [
    "Bihar", "Uttar Pradesh", "Rajasthan", "Madhya Pradesh", "Jharkhand", "West Bengal", "Odisha",
]  # fmt: skip

USERS: list[tuple[str, Role, str]] = [
    ("+919000000001", "admin", "Demo Admin"),
    ("+919000000002", "area_manager", "Demo Area Manager"),
    ("+919000000003", "hr", "Demo HR"),
    ("+919000000004", "payroll", "Demo Payroll"),
    ("+919000000005", "owner", "Demo PG Owner"),
    ("+919000000006", "worker", "Demo Worker"),
]

WAITING = [
    ("Suresh Paswan", date(1994, 3, 12), "helper", "Bihar"),
    ("Kavita Saini", date(1999, 11, 2), "packer", "Rajasthan"),
    ("Imran Ansari", date(1988, 6, 25), "welder", "Uttar Pradesh"),
    ("Suresh Paswan", date(1994, 3, 12), "loader", "Bihar"),  # the same person, entered twice
]
