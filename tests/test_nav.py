import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.web.nav import MENU, TABS, current
from tests.helpers import login


@pytest.mark.parametrize("role", list(MENU))
def test_every_menu_entry_opens(client: TestClient, role: str) -> None:
    names = json.loads(Path("app/locales/hi.json").read_text())
    icons = Path("app/web/static/icons.svg").read_text()
    links = [link for _, group in MENU[role] for link in group]
    assert len({link.url for link in links}) == len(links)
    login(client, role)
    for link in links:
        assert f"home.{link.key}" in names and f'id="{link.icon}"' in icons
        page = client.get(link.url)
        assert page.status_code == 200, link.url
        assert 'class="side"' in page.text and 'class="tabbar"' in page.text
    for tab in TABS[role]:
        assert f"tab.{tab.key}" in names and f'id="{tab.icon}"' in icons
        assert client.get(tab.url.split("#")[0]).status_code == 200


def test_the_menu_marks_where_you_are() -> None:
    urls = ["/", "/tickets", "/tickets/new", "/payroll", "/payroll/bank"]
    assert current(urls, "/tickets/12") == "/tickets"
    assert current(urls, "/tickets/new") == "/tickets/new"
    assert current(urls, "/payroll/bank/3") == "/payroll/bank"
    assert current(urls, "/ticketsx") == ""
    assert current(urls, "/") == "/"


def test_no_menu_before_login(client: TestClient) -> None:
    assert 'class="tabbar"' not in client.get("/login").text
