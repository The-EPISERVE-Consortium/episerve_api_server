"""Scripts of the EPISERVE website may read the API from the browser (CORS), nothing more."""

from fastapi.testclient import TestClient

from app.config import settings
from app.main import app

client = TestClient(app)
SITE = "https://episerve.zib.de"


def preflight(method, origin=SITE, headers="content-type"):
    return client.options("/models/x/check-config", headers={
        "Origin": origin, "Access-Control-Request-Method": method, "Access-Control-Request-Headers": headers})


def test_the_website_and_local_development_are_allowed_by_default():
    assert settings.cors_origins == [SITE, "http://localhost:1313", "http://localhost:5173"]


def test_a_read_from_the_website_carries_the_allow_origin_header():
    response = client.get("/health", headers={"Origin": SITE})
    assert response.headers["access-control-allow-origin"] == SITE
    assert "access-control-allow-credentials" not in response.headers


def test_other_origins_get_no_allow_origin_header():
    assert "access-control-allow-origin" not in client.get("/health", headers={"Origin": "https://evil.example"}).headers
    assert preflight("POST", origin="https://evil.example").status_code == 400


def test_a_json_post_is_allowed_but_no_authorization_header_and_no_delete():
    ok = preflight("POST")
    assert ok.status_code == 200 and ok.headers["access-control-allow-origin"] == SITE
    assert preflight("POST", headers="authorization").status_code == 400
    assert preflight("DELETE").status_code == 400
