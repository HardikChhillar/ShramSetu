"""The menu of each role: the sidebar on a computer, the bar at the bottom on a phone."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Link:
    key: str  # its name is the text home.<key>
    url: str
    icon: str
    hue: str = "teal"  # a colour helps people who read little to find the same thing again


@dataclass(frozen=True)
class Tab:
    key: str  # its name is the text tab.<key>
    url: str
    icon: str


ME = Link("me", "/me", "person", "blue")
TICKETS = Link("tickets", "/tickets", "raise", "rose")
STAYS = Link("stays", "/stays", "STAY", "violet")
GATES = Link("gates", "/gates", "gate", "blue")
BOARD = Link("board", "/shifts", "ATTENDANCE", "amber")
CHECKS = (
    Link("approve_days", "/attendance/queue", "check", "green"),
    Link("disputes", "/disputes", "OTHER", "amber"),
    Link("demands", "/demands", "people", "blue"),
    Link("waiting", "/workers?status=PENDING", "person", "teal"),
    Link("skill_checks", "/skill-check", "tool", "violet"),
    Link("places", "/properties?check=true", "STAY", "violet"),
    Link("stays", "/stays", "ROOM", "blue"),
    TICKETS,
    Link("policies", "/insurance", "shield", "green"),
)
PEOPLE = (
    Link("people", "/assignments", "people", "teal"),
    Link("attendance", "/attendance", "calendar", "green"),
    GATES,
    BOARD,
    Link("workers", "/workers", "person", "violet"),
)
MONEY = (
    Link("wage_runs", "/payroll", "WAGES", "green"),
    Link("invoices", "/billing", "paper", "blue"),
    Link("bank", "/payroll/bank", "bank", "violet"),
)
Groups = tuple[tuple[str, tuple[Link, ...]], ...]

MENU: dict[str, Groups] = {
    "worker": (
        (
            "",
            (
                Link("my_pay", "/my-pay", "WAGES", "green"),
                Link("my_days", "/my-days", "calendar", "blue"),
                Link("my_room", "/stays", "STAY", "violet"),
                TICKETS,
                Link("my_cover", "/insurance", "shield", "teal"),
                Link("skill_check", "/skill-check", "tool", "amber"),
                Link("schemes", "/schemes", "gift", "rose"),
                ME,
            ),
        ),
    ),
    "hr": (
        (
            "",
            (
                Link("send_days", "/attendance", "calendar", "green"),
                Link("fill", "/demands", "people", "blue"),
                Link("replacement", "/assignments", "swap", "amber"),
                BOARD,
                GATES,
                Link("my_invoices", "/invoices", "paper", "violet"),
                TICKETS,
                ME,
            ),
        ),
    ),
    "owner": (
        ("", (STAYS, Link("my_places", "/properties", "ROOM", "blue"), TICKETS, ME)),
    ),
    "payroll": (("", (*MONEY, ME)),),
    "area_manager": (
        ("today", CHECKS),
        ("people", (Link("enrol", "/workers/enrol", "plus", "amber"), *PEOPLE)),
        ("setup", (ME,)),
    ),
    "admin": (
        ("today", (*CHECKS, Link("compliance", "/admin/compliance", "scale", "amber"))),
        ("people", (*PEOPLE, Link("industries", "/admin/industries", "WORK", "blue"))),
        ("money", (*MONEY, Link("wages", "/admin/wages", "scale", "amber"))),
        (
            "setup",
            (
                Link("imports", "/admin/imports", "upload", "blue"),
                Link("users", "/admin/users", "people", "violet"),
                Link("areas", "/admin/areas", "pin", "rose"),
                Link("schemes_admin", "/admin/schemes", "gift", "green"),
                Link("deadlines", "/admin/deadlines", "ATTENDANCE", "amber"),
                Link("requests", "/admin/requests", "paper", "teal"),
                Link("breaches", "/admin/breaches", "SAFETY", "rose"),
                Link("audit", "/admin/audit", "check", "blue"),
                ME,
            ),
        ),
    ),
}  # fmt: skip

HOME = Tab("home", "/", "home")
MORE = Tab("more", "/#menu", "menu")
PROBLEMS = Tab("tickets", "/tickets", "raise")
TABS: dict[str, tuple[Tab, ...]] = {
    "worker": (
        HOME,
        Tab("days", "/my-days", "calendar"),
        Tab("raise", "/tickets/new", "raise"),
        Tab("pay", "/my-pay", "WAGES"),
        Tab("me", "/me", "person"),
    ),
    "hr": (
        HOME,
        Tab("days", "/attendance", "calendar"),
        Tab("people", "/demands", "people"),
        PROBLEMS,
        MORE,
    ),
    "owner": (HOME, Tab("stays", "/stays", "ROOM"), Tab("places", "/properties", "WORK"), PROBLEMS),
    "payroll": (
        HOME,
        Tab("wages", "/payroll", "WAGES"),
        Tab("invoices", "/billing", "paper"),
        Tab("bank", "/payroll/bank", "bank"),
    ),
    "area_manager": (
        HOME,
        Tab("approve", "/attendance/queue", "check"),
        Tab("workers", "/workers", "people"),
        PROBLEMS,
        MORE,
    ),
}
TABS["admin"] = TABS["area_manager"]


def current(urls: list[str], path: str) -> str:
    """The menu entry a page belongs to: the longest address that the page's own begins with."""
    fits = [u for u in urls if u == path or (u != "/" and path.startswith(u + "/"))]
    return max(fits, key=len, default="")
