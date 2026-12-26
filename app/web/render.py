from collections.abc import Callable
from datetime import date, datetime
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.core.clock import IST
from app.core.config import get_settings
from app.core.i18n import LANGUAGES, translate
from app.modules.auth.deps import csrf_token
from app.web import nav

HERE = Path(__file__).parent
templates = Jinja2Templates(HERE / "templates")


def ist_time(value: datetime | None) -> str:
    return value.astimezone(IST).strftime("%H:%M") if value else "–"


def ist_stamp(value: datetime | None) -> str:
    return value.astimezone(IST).strftime("%d/%m/%Y %H:%M") if value else "–"


def day(value: date | None) -> str:
    return value.strftime("%d/%m/%Y") if value else "–"


def rupees(value: Decimal) -> str:
    """Grouped the Indian way: 1,23,456.70. Whole amounts have no paise."""
    whole, paise = f"{abs(value):.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    groups = [head[max(end - 2, 0) : end] for end in range(len(head), 0, -2)][::-1]
    sign = "-" if value < 0 else ""
    return f"{sign}₹{','.join([*groups, tail])}{'' if paise == '00' else '.' + paise}"


def short(value: Decimal, t: Callable[[str], str]) -> str:
    """Large amounts in lakh and crore, rounded down: 1575000000 as 157.50 crore."""
    for size, unit in ((Decimal(10_000_000), "crore"), (Decimal(100_000), "lakh")):
        if abs(value) >= size:
            return f"₹{value * 100 // size / 100:.2f} {t('unit.' + unit)}"
    return rupees(value.quantize(Decimal(1), ROUND_DOWN))


def count(value: int | Decimal) -> str:
    """Grouped the Indian way, with a decimal only where there is one."""
    whole = rupees(Decimal(int(value))).replace("₹", "")
    return whole if value == int(value) else f"{whole}.{str(value).split('.')[1].rstrip('0')}"


def hours(value: Decimal) -> str:
    """2.00 as 2 and 1.50 as 1.5."""
    return f"{value.normalize():f}"


templates.env.filters.update(hours=hours, ist=ist_time, stamp=ist_stamp, day=day, rupees=rupees)
templates.env.filters.update(short=short, count=count)


def language(request: Request) -> str:
    """Their own choice, else Hindi for workers and signed-out pages, else English."""
    chosen = request.cookies.get("lang")
    if chosen in LANGUAGES:
        return chosen
    actor = getattr(request.state, "actor", None)
    return "hi" if actor is None or actor.role == "worker" else "en"


def render(request: Request, name: str, status: int = 200, **context: Any) -> HTMLResponse:
    lang = language(request)
    actor = getattr(request.state, "actor", None)
    # Someone who has not enrolled yet has nowhere to go.
    role = actor.role if actor and (actor.role != "worker" or actor.worker_id) else ""
    menu, tabs = nav.MENU.get(role, ()), nav.TABS.get(role, ())
    context |= {
        "menu": menu,
        "tabs": tabs,
        "here": nav.current([link.url for _, links in menu for link in links], request.url.path),
        "here_tab": nav.current([tab.url for tab in tabs], request.url.path),
        "lang": lang,
        "t": lambda key: translate(lang, key),
        "actor": actor,
        "csrf": csrf_token(request),
        "sample": get_settings().sample_data_enabled,
    }
    return templates.TemplateResponse(request, name, context, status_code=status)
