import json
import re
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from app.core.config import Settings, get_settings
from app.integrations.storage import LocalStorage
from app.main import create_app
from tests.helpers import login

APP = Path("app")


def test_models_match_migrations(alembic_config: Config) -> None:
    command.check(alembic_config)


def test_languages_have_the_same_keys() -> None:
    en, hi = (json.loads((APP / f"locales/{lang}.json").read_text()) for lang in ("en", "hi"))
    assert en.keys() == hi.keys()
    assert all(en.values()) and all(hi.values())
    for template in (APP / "web/templates").glob("*.html"):
        for key in re.findall(r"t\('([\w.]+)'\)", template.read_text()):
            assert key in en, f"{template.name}: {key}"


def test_pages_in_both_languages(client: TestClient) -> None:
    login(client, "admin")
    page = client.get("/shifts")
    assert page.status_code == 200 and "Shifts now" in page.text
    assert len(page.content) < 200_000
    assert "default-src 'self'" in page.headers["content-security-policy"]
    link = re.search(r'href="(/shifts/\d+/[\d-]+)"', page.text)
    assert link and client.get(link[1]).status_code == 200
    page = client.get("/lang/hi?next=/shifts")
    assert "अभी की शिफ्ट" in page.text and 'lang="hi"' in page.text


@pytest.mark.parametrize("target", ["https://evil.example", "//evil.example", "/\\evil.example"])
def test_language_switch_only_redirects_locally(client: TestClient, target: str) -> None:
    response = client.get("/lang/hi", params={"next": target}, follow_redirects=False)
    assert response.headers["location"] == "/"


def test_api(client: TestClient) -> None:
    login(client, "admin")
    board = client.get("/api/v1/shifts/live").json()
    assert len(board["shifts"]) == 48
    industry = board["shifts"][0]["industry_id"]
    some = client.get("/api/v1/shifts/live", params={"industry_id": industry}).json()
    assert {s["industry_id"] for s in some["shifts"]} == {industry} and len(some["shifts"]) == 4


def test_unknown_page(client: TestClient) -> None:
    response = client.get("/nothing")
    assert response.status_code == 404 and "यह पेज नहीं है।" in response.text


def test_production_refuses_development_settings() -> None:
    secret = "x" * 32
    with pytest.raises(ValueError, match="SAMPLE_DATA_ENABLED"):
        Settings(
            app_env="production", database_url="x", secret_key=secret, sample_data_enabled=True
        )
    with pytest.raises(ValueError, match="SMS_PROVIDER"):
        Settings(
            app_env="production", database_url="x", secret_key=secret, sample_data_enabled=False
        )


def test_developer_inbox_needs_sample_data(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SAMPLE_DATA_ENABLED", "false")
    get_settings.cache_clear()
    try:
        client = TestClient(create_app())
        assert client.get("/dev/sms").status_code == 404
        assert "/dev/sms" not in client.get("/login").text
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_storage_stays_in_its_folder(tmp_path: Path) -> None:
    storage = LocalStorage(tmp_path / "files")
    storage.save("a/b.txt", b"x")
    assert storage.read("a/b.txt") == b"x"
    with pytest.raises(ValueError, match="escapes"):
        storage.save("../b.txt", b"x")
