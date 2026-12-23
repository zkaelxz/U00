"""Link imports from away: the allowed-sites check, its owner-edited list, the alert to the
PC owner, and the comic image filter's ad and page-furniture rules. Mocked, no network."""

import io

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient
from PIL import Image

import db
from api import auth as api_auth
from api.api_config import ApiSettings
from api.server import create_app
from lib import url_guard
from lib.errors import ForbiddenError, InvalidInputError
from services import auth_service, notification_service as ns
from services import sources_registry_service as reg
from services import sources_url_service as urls
from sources import generic_import

READER_URL = "https://www.reader.example/12/345.html"
OTHER_URL = "https://comics.example/read/1"
ADMIN = {"user_id": 1, "is_admin": True}
MEMBER = {"user_id": 7, "is_admin": False}


@pytest.fixture
def alerts(isolated_db, monkeypatch):
    monkeypatch.setattr(url_guard.socket, "getaddrinfo",
                        lambda host, port, **kw: [(2, 1, 6, "", ("93.184.216.34", port))])
    ns.reset_for_tests()
    sent = []
    monkeypatch.setattr(ns, "_enqueue", sent.append)
    yield sent
    ns.reset_for_tests()


def _texts(principal):
    return [e["text"] for e in ns.list_recent(principal) if e["kind"] == "remote"]


def test_at_the_pc_any_public_site_is_accepted_without_an_alert(alerts):
    urls.require_import_allowed(OTHER_URL, local=True, principal=MEMBER)
    assert _texts(ADMIN) == []


def test_from_away_a_site_without_a_reader_is_refused_and_the_owner_hears(alerts):
    with pytest.raises(ForbiddenError) as e:
        urls.require_import_allowed(OTHER_URL, local=False, principal=MEMBER)
    assert e.value.details == {"reason": "SITE_NOT_ALLOWED"}
    assert "Sites allowed from away" in e.value.message and "http" not in e.value.message
    assert _texts(ADMIN) == [
        "Someone away from the PC tried to import a link from comics.example; "
        "it was refused (not an allowed site)."]
    assert _texts(MEMBER) == []


def test_from_away_a_registered_reader_is_allowed_and_reported(alerts, monkeypatch):
    from sources import registry
    monkeypatch.setattr(registry, "adapter_class_for_url",
                        lambda url: object if "reader.example" in url else None)
    urls.require_import_allowed(READER_URL, local=False, principal=MEMBER)
    assert _texts(ADMIN) == ["Someone away from the PC imported a link from www.reader.example "
                             "from away from the PC."]


def test_owner_added_site_covers_its_subdomains_but_not_lookalikes(alerts):
    reg.update_settings({"import_allowed_hosts": ["https://www.Comics.Example/path"]})
    assert reg.get_settings()["import_allowed_hosts"] == ["comics.example"]
    urls.require_import_allowed(OTHER_URL, local=False, alert_allowed=False)
    urls.require_import_allowed("https://cdn.comics.example/x", local=False, alert_allowed=False)
    assert _texts(ADMIN) == []
    with pytest.raises(ForbiddenError):
        urls.require_import_allowed("https://evilcomics.example/x", local=False,
                                    alert_allowed=False)
    assert len(_texts(ADMIN)) == 1 and "refused" in _texts(ADMIN)[0]


@pytest.mark.parametrize("value", ["example", ["not a host"], ["-bad.example"],
                                   [f"s{i}.example" for i in range(reg.MAX_IMPORT_HOSTS + 1)]])
def test_allowed_sites_setting_rejects_what_is_not_a_list_of_hosts(isolated_db, value):
    with pytest.raises(InvalidInputError):
        reg.update_settings({"import_allowed_hosts": value})


def test_push_only_when_the_channel_is_the_owners_alone(alerts, monkeypatch):
    monkeypatch.delenv(ns.DISABLED_ENV, raising=False)
    monkeypatch.setattr(ns, "configured_channels", lambda: ["discord"])
    monkeypatch.setattr(ns, "show_private_titles", lambda: False)
    ns.notify_import_from_away(7, "comics.example", refused=True)
    assert alerts == []
    monkeypatch.setattr(ns, "show_private_titles", lambda: True)
    ns.notify_import_from_away(7, "other.example", refused=True)
    assert [kind for kind, *_ in alerts] == ["remote"]


def test_repeated_away_imports_are_capped(alerts, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(ns.time, "time", lambda: clock[0])
    for _ in range(3):
        ns.notify_import_from_away(7, "comics.example", refused=True)
    assert len(_texts(ADMIN)) == 1
    clock[0] += ns.AWAY_IMPORT_REPEAT_SECONDS
    ns.notify_import_from_away(7, "comics.example", refused=True)
    assert len(_texts(ADMIN)) == 2
    for i in range(ns.AWAY_IMPORT_MAX_PER_HOUR + 5):
        ns.notify_import_from_away(7, f"s{i}.example", refused=True)
    assert len(_texts(ADMIN)) == ns.AWAY_IMPORT_MAX_PER_HOUR


def test_away_comic_import_route_refuses_an_unlisted_site(isolated_db, monkeypatch):
    monkeypatch.setattr(url_guard.socket, "getaddrinfo",
                        lambda host, port, **kw: [(2, 1, 6, "", ("93.184.216.34", port))])
    u = auth_service.add_user("member@example.com")
    s = auth_service.create_session(u["id"])
    h = {"Cookie": f"{api_auth.COOKIE_NAME}={s['session_token']}",
         api_auth.CSRF_HEADER: s["csrf_token"]}
    away = TestClient(create_app(ApiSettings(auth_mode="on")),
                      base_url="https://baihe.example.com", raise_server_exceptions=False)
    did = db.create_drama(title_en="C", media_type="manhua", owner_user_id=u["id"])
    r = away.post("/api/sources/url/import-comic", json={"url": OTHER_URL, "drama_id": did}, headers=h)
    assert r.status_code == 403, r.text
    assert r.json()["error"]["details"] == {"reason": "SITE_NOT_ALLOWED"}
    r = away.post("/api/sources/settings", json={"import_allowed_hosts": ["comics.example"]},
                  headers=h)
    assert r.status_code == 403


# --- the image filter ----------------------------------------------------------

def _c(url, order, w=760, h=1100, tag=None):
    return generic_import.ImageCandidate(url, order, width=w, height=h, sha256=f"h{order}",
                                         tag=tag)


def test_ad_network_images_are_refused_even_when_they_outnumber_the_pages():
    page = "https://comics.example/read/1"
    cands = [_c(f"https://comics.example/p{i}.jpg", i) for i in range(2)]
    cands += [_c(f"https://cdn.exoclick.com/a{i}.jpg", 10 + i) for i in range(4)]
    kept, rejected = generic_import.filter_page_images(cands, page)
    assert [c.url.rsplit("/", 1)[-1] for c in kept] == ["p0.jpg", "p1.jpg"]
    assert {c.reject_reason for c in rejected} == {"served by an ad network"}


def test_ad_network_images_are_not_downloaded():
    class NoFetch:
        def get(self, *a, **kw):
            raise AssertionError("an ad image must not be fetched")

    c = generic_import.ImageCandidate("https://ads.doubleclick.net/x.jpg", 0)
    generic_import.download_candidates([c], "https://comics.example/read/1", NoFetch())
    assert c.reject_reason == "served by an ad network"


def test_a_banner_shaped_image_is_not_a_page():
    kept, rejected = generic_import.filter_page_images(
        [_c("https://comics.example/b.jpg", 0, w=1600, h=420)], "https://comics.example/read/1")
    assert not kept and "banner" in rejected[0].reject_reason


def _tagged(html):
    cands = generic_import.image_candidates(html, "https://comics.example/read/1")
    for c in cands:
        c.width, c.height, c.sha256 = 760, 1100, c.url
    return cands


def test_page_sized_images_in_an_ad_or_related_box_are_dropped():
    pages = "".join(f'<img src="/p{i}.jpg">' for i in range(4))
    html = (f'<div class="reading-content">{pages}</div>'
            '<div class="ad-slot"><img src="/sponsor.jpg"></div>'
            '<aside><img src="/side.jpg"></aside>')
    kept, rejected = generic_import.filter_page_images(_tagged(html), "https://comics.example/read/1")
    assert [c.url.rsplit("/", 1)[-1] for c in kept] == ["p0.jpg", "p1.jpg", "p2.jpg", "p3.jpg"]
    assert {c.url.rsplit("/", 1)[-1] for c in rejected} == {"sponsor.jpg", "side.jpg"}


def test_a_layout_wrapper_named_like_a_sidebar_keeps_the_chapter():
    pages = "".join(f'<img src="/p{i}.jpg">' for i in range(4))
    html = f'<div class="main-col has-sidebar"><div class="reading-content">{pages}</div></div>'
    kept, _ = generic_import.filter_page_images(_tagged(html), "https://comics.example/read/1")
    assert len(kept) == 4


def test_pages_split_over_small_nav_like_wrappers_are_kept():
    html = "".join(f'<div class="chapter-nav-page"><img src="/p{i}a.jpg"><img src="/p{i}b.jpg"></div>'
                   for i in range(3))
    kept, _ = generic_import.filter_page_images(_tagged(html), "https://comics.example/read/1")
    assert len(kept) == 6


def test_away_site_check_and_identify_refuse_an_unlisted_site(alerts):
    from services import sources_tools_service as tools
    with pytest.raises(ForbiddenError):
        tools.start_preflight(OTHER_URL, local=False)
    with pytest.raises(ForbiddenError):
        tools.start_identify_media("https://other.example/x", local=False)
    assert len(_texts(ADMIN)) == 2


def test_extension_pages_without_tags_are_judged_as_before():
    from comic.page_capture_checks import select_page_images

    def jpg(w, h, shade):
        b = io.BytesIO()
        Image.new("RGB", (w, h), (shade, 0, 0)).save(b, "JPEG")
        return b.getvalue()

    images = [{"url": "https://comics.example/read/1", "content": jpg(760, 1100, i * 40)}
              for i in range(3)]
    kept, rejected = select_page_images(images, "https://comics.example/read/1")
    assert len(kept) == 3 and not rejected


def test_from_away_a_page_that_redirects_off_the_allowed_sites_is_not_read(isolated_db):
    from sources.http import PacingPolicy, SourceClient
    from sources.http_transport import Response, UnsafeRedirect

    def transport(method, url, headers, data, timeout):
        return Response(200, {"Content-Type": "text/html"}, b"<html>x</html>",
                        "https://elsewhere.example/page")

    client = SourceClient("generic", transport=transport, sleep=lambda s: None,
                          policy=PacingPolicy(min_delay=0, max_delay=0,
                                              session_break_min_requests=0))
    assert client.get("https://short.example/abc").status_code == 200
    client.page_host_check = urls.import_site_allowed
    with pytest.raises(UnsafeRedirect):
        client.get("https://short.example/abc")
    # images come from CDNs on other hosts and are not checked
    assert client.get("https://short.example/i.jpg", classify_body=False).status_code == 200
