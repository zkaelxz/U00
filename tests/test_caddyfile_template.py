"""
The Caddy template for household access (deploy/caddy/Caddyfile.template).

Parses the template with a small Caddyfile reader and checks what the guide
(docs/household-access.md) promises: Caddy proxies only to the household
listener, sets the forwarding headers itself and drops X-Baihe-*, refuses an
uncleaned path first, and refuses every local_only() route at the proxy (defence
in depth: Baihe refuses them itself), so a new local_only() route that the
template doesn't cover fails here. Path matching follows Caddy's `path`
matcher for the forms the template may use: a trailing `*` alone is a plain
prefix match, a leading `*` alone a suffix match, and `*` inside a pattern
matches within one path segment (Go's path.Match). A pattern mixing those forms
is refused by the test rather than modelled.
"""

import re
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from api import auth as api_auth
from api.api_config import ApiSettings
from api.server import create_app
from services import auth_service

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "deploy" / "caddy" / "Caddyfile.template"
DECISION_DOC = ROOT / "docs" / "route-permissions.md"

UPSTREAM = "127.0.0.1:{$BAIHE_API_HOUSEHOLD_PORT}"
SITE = "{$BAIHE_DOMAIN}"
OTHER_FOLDER_IMPORT = 'import "C:/Program Files/Other Sites/caddy/*.caddy"'
# Household-permission routes the proxy refuses on purpose. None today: bulk
# translate, the last one, passes since members may bulk translate from their
# own device (owner decision 2026-10-14).
BLOCKED_ON_PURPOSE = set()
# The one /api/library/admin/* route that passes; every other route there stays
# PC-only or admin-only.
LIBRARY_ADMIN_HOUSEHOLD = ("POST", "/api/library/admin/bulk/translate")


# --- a minimal Caddyfile reader -------------------------------------------

def _strip_comments(text):
    return "\n".join(re.sub(r"(^|\s)#.*$", "", line) for line in text.splitlines())


def _tokens(line):
    return [m.group(1) if m.group(1) is not None else m.group(2)
            for m in re.finditer(r'"([^"]*)"|(\S+)', line)]


def _parse(text):
    """Nested blocks: each node is {"tokens": [...], "children": [...]}."""
    root = {"tokens": [], "children": []}
    stack = [root]
    for raw in _strip_comments(text).splitlines():
        toks = _tokens(raw)
        if not toks:
            continue
        if toks == ["}"]:
            stack.pop()
            continue
        opens = toks[-1] == "{"
        node = {"tokens": toks[:-1] if opens else toks, "children": []}
        stack[-1]["children"].append(node)
        if opens:
            stack.append(node)
    assert len(stack) == 1, "unbalanced braces in the template"
    return root


def _walk(node):
    for child in node["children"]:
        yield child
        yield from _walk(child)


def _site():
    tree = _parse(TEMPLATE.read_text(encoding="utf-8"))
    # The global options block is the one with no tokens before its brace.
    sites = [n for n in tree["children"] if n["tokens"] and n["tokens"][0] != "import"]
    assert [n["tokens"] for n in sites] == [[SITE]], sites
    return sites[0]


def _global():
    tree = _parse(TEMPLATE.read_text(encoding="utf-8"))
    (block,) = [n for n in tree["children"] if not n["tokens"]]
    return block


def _directive(node, name):
    return [c for c in node["children"] if c["tokens"][0] == name]


# --- Caddy's path and method matching -------------------------------------

def _check_pattern(pattern):
    """Only the forms whose Caddy semantics the reader models: a leading or
    trailing `*` must be the pattern's only `*`."""
    if pattern.startswith("*") or pattern.endswith("*"):
        assert pattern.count("*") == 1, f"multi-wildcard path pattern {pattern!r}"


def _path_match(pattern, path):
    _check_pattern(pattern)
    p, s = pattern.lower(), path.lower()
    if p.startswith("*"):
        return s.endswith(p[1:])
    if p.endswith("*"):
        return s.startswith(p[:-1])
    return re.fullmatch("".join("[^/]*" if ch == "*" else re.escape(ch) for ch in p), s) is not None


def _conditions(block):
    """(methods or None, paths or None, [negated sub-conditions]) of a matcher block."""
    methods, paths, nots = None, None, []
    patterns = []
    for c in block["children"]:
        kind, args = c["tokens"][0], c["tokens"][1:]
        if kind == "method":
            methods = (methods or set()) | {a.upper() for a in args}
        elif kind == "path":
            for a in args:
                _check_pattern(a)
            paths = (paths or []) + args
        elif kind == "path_regexp":
            patterns += args
        elif kind == "not":
            assert not args, "use the block form of `not` in PC-only matchers"
            nots.append(_conditions(c))
        else:
            raise AssertionError(f"unexpected matcher {kind!r} in a PC-only matcher")
    return methods, paths, nots, patterns


def _matches(cond, method, path):
    methods, paths, nots, patterns = cond
    if methods is not None and method not in methods:
        return False
    if paths is not None and not any(_path_match(p, path) for p in paths):
        return False
    # Caddy's path_regexp searches the path; these patterns anchor themselves.
    if patterns and not any(re.search(p, path) for p in patterns):
        return False
    return not any(_matches(n, method, path) for n in nots)


UNCLEAN = "@unclean_path"


def _unclean_regex():
    """The regexp of the uncleaned-path matcher (RE2 syntax; the parts used
    here mean the same in Python's re)."""
    (m,) = [c for c in _site()["children"] if c["tokens"][0] == UNCLEAN]
    assert m["tokens"][1:3] == ["vars_regexp", "{http.request.uri.path}"] and not m["children"]
    return re.compile(m["tokens"][3])


def _blocking_matchers():
    """Matchers of every `respond @x 4xx` placed before the proxy in the
    route, except the uncleaned-path one (tested on its own)."""
    site = _site()
    named = {c["tokens"][0]: c for c in site["children"] if c["tokens"][0].startswith("@")}
    (route,) = _directive(site, "route")
    order = [c["tokens"][0] for c in route["children"]]
    assert order.index("reverse_proxy") > max(i for i, d in enumerate(order) if d == "respond")
    out = []
    for c in _directive(route, "respond"):
        name, status = c["tokens"][1], c["tokens"][2]
        if name == UNCLEAN:
            continue
        assert status in ("403", "404")
        block = named[name]
        assert len(block["tokens"]) == 1 and block["children"], f"{name} must be a matcher block"
        out.append(_conditions(block))
    return out


def _blocked(method, path, matchers):
    return any(_matches(m, method, path) for m in matchers)


def _sample(path):
    # The proxy passes only real member permission names in that segment.
    path = path.replace("{permission}", "engines.paid")
    return re.sub(r"\{[^}]+\}", "7", path)


# --- route tables ---------------------------------------------------------

@pytest.fixture(scope="module")
def routes():
    app = create_app(ApiSettings(household_port=8610, google_client_id="cid", google_client_secret="s3cr3t-value", public_url="https://baihe.example.com"), listener="household")
    return [(path, methods, decls) for _r, path, methods, decls
            in api_auth.iter_route_declarations(app)]


def _doc_local_only():
    found = []
    for line in DECISION_DOC.read_text(encoding="utf-8").splitlines():
        if line.startswith("| `") and line.rstrip().endswith("| local_only() |"):
            found.extend(re.findall(r"`([A-Z]+) (/[^`]+)`", line))
    assert found, "no local_only() rows in the route table"
    return found


# --- tests ----------------------------------------------------------------

def test_proxies_only_to_the_household_port():
    site = _site()
    proxies = [n for n in _walk(site) if n["tokens"][0] == "reverse_proxy"]
    assert [p["tokens"][1:] for p in proxies] == [[UPSTREAM]]


def test_no_admin_or_bridge_port_and_no_literal_port_anywhere():
    text = _strip_comments(TEMPLATE.read_text(encoding="utf-8"))
    for port in ("8600", "8601", "8610", "8756"):
        assert port not in text
    assert not re.search(r":\d", text), "ports come from placeholders only"


def test_no_real_domain_address_or_secret():
    text = TEMPLATE.read_text(encoding="utf-8")
    for name in re.findall(r"\b(?:[a-z0-9-]+\.)+[a-z]{2,}\b", text, re.I):
        if name.lower().endswith((".md", ".py", ".json", ".template", ".log")):
            continue
        if name.lower().startswith("http.request."):   # a Caddy placeholder
            continue
        if name in auth_service.MEMBER_PERMISSIONS:   # a permission name in an admin path
            continue
        assert name.lower().endswith("example.com") or name.lower() == "github.com", name
    assert set(re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text)) == {"127.0.0.1"}
    assert not re.search(r"@(?!example\.com)[a-z0-9-]+\.[a-z]", text, re.I), "no real e-mail"
    assert not re.search(r"GOCSPX-|AIza|sk-[A-Za-z0-9]|[A-Za-z0-9+_-]{32,}", text)


def test_forwarding_headers_set_by_caddy_and_x_baihe_stripped():
    (proxy,) = [n for n in _walk(_site()) if n["tokens"][0] == "reverse_proxy"]
    ups = [c["tokens"][1:] for c in proxy["children"] if c["tokens"][0] == "header_up"]
    assert ["X-Forwarded-For", "{remote_host}"] in ups
    assert ["X-Forwarded-Proto", "{scheme}"] in ups
    assert ["X-Forwarded-Host", "{host}"] in ups
    # Go canonicalises header names, and Caddy's wildcard delete compares
    # against the canonical form, so the case here matters.
    assert ["-X-Baihe-*"] in ups
    assert ["-Forwarded"] in ups and ["-X-Real-Ip"] in ups


@pytest.mark.parametrize("path", [
    "/api/system/shutdown", "/api/settings", "/api/settings/keys/openai",
    "/api/library/admin/storage", "/api/diagnostics", "/api/diagnostics/log",
    "/api/admin/users/1/revoke-admin", "/api/admin/other",
    "/api/admin/users/1/deactivate/x", "/api/admin/users/1/2/deactivate",
    "/api/docs", "/api/openapi.json"])
def test_admin_paths_refused_for_any_method(path):
    matchers = _blocking_matchers()
    for method in ("GET", "HEAD", "POST", "DELETE", "PUT", "PATCH"):
        assert _blocked(method, path, matchers), f"{method} {path}"


ADMIN_VIEWS = [("GET", "/api/admin/users"), ("GET", "/api/admin/audit"),
               ("GET", "/api/admin/users/{user_id}/devices"), ("GET", "/api/diagnostics/resources")]
# Member-account changes an admin may make from away (owner decision
# 2026-10-30); the app refuses any that target an admin account, except
# a name (owner decision 2026-11-25), as it lets an admin delete a deactivated member.
ADMIN_AWAY_WRITES = [
    ("POST", "/api/admin/users/{user_id}/activate"),
    ("POST", "/api/admin/users/{user_id}/deactivate"),
    ("DELETE", "/api/admin/users/{user_id}/ollama-key"),
    ("POST", "/api/admin/users/{user_id}/permissions/{permission}"),
    ("DELETE", "/api/admin/users/{user_id}/permissions/{permission}"),
    ("POST", "/api/admin/users/{user_id}/revoke-sessions"),
    ("POST", "/api/admin/users/{user_id}/paid-limit"),
    ("POST", "/api/admin/users/{user_id}/job-limit"),
    ("POST", "/api/admin/users/{user_id}/display-name"),
    ("POST", "/api/admin/users/{user_id}/devices/{device_session_id}/revoke"),
    ("DELETE", "/api/admin/users/{user_id}"),
]


# admin.users routes the app keeps at the PC: Remove admin always targets an
# admin, a new person could sign in from the internet, and the address to send
# that person is read only where they can be added.
PC_ONLY_ADMIN_USERS = {("POST", "/api/admin/users/{user_id}/revoke-admin"),
                       ("POST", "/api/admin/users"),
                       ("GET", "/api/admin/household-link")}


def test_member_account_changes_pass_and_nothing_else_there(routes):
    """Exactly the admin.users routes other than Remove admin, Add a person
    and its household link, and only for their own method; each with a path that only looks
    like one is refused."""
    matchers = _blocking_matchers()
    away = {(m, p) for p, methods, decls in routes for m in methods
            if decls and decls[0][0] == "permission"
            and decls[0][1] in auth_service.ADMIN_AWAY_WRITE_PERMISSIONS}
    assert set(ADMIN_AWAY_WRITES) == away - PC_ONLY_ADMIN_USERS
    for method, path in ADMIN_AWAY_WRITES:
        assert not _blocked(method, _sample(path), matchers), f"{method} {path}"
        for other in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"):
            if (other, path) not in ADMIN_AWAY_WRITES:
                assert _blocked(other, _sample(path), matchers), f"{other} {path}"
        assert _blocked(method, _sample(path) + "/x", matchers), f"{method} {path}/x"
    assert _blocked("POST", "/api/admin/users/7/revoke-admin", matchers)
    assert _blocked("POST", "/api/admin/users", matchers)
    assert _blocked("GET", "/api/admin/household-link", matchers)
    for method in ("POST", "DELETE"):
        for perm in auth_service.MEMBER_PERMISSIONS:
            assert not _blocked(method, f"/api/admin/users/7/permissions/{perm}", matchers), perm
        for perm in auth_service.ADMIN_FLAG_PERMISSIONS + ("nope",):
            assert _blocked(method, f"/api/admin/users/7/permissions/{perm}", matchers), perm


def test_only_the_admin_views_pass_and_only_for_reads(routes):
    """Admin view routes (admin.users.read) pass so an admin can see the
    users and the audit log from away; every other method on them, and
    every admin write route but the member-account changes, is refused."""
    matchers = _blocking_matchers()
    views = {(m, p) for p, methods, decls in routes for m in methods
             if decls and decls[0][0] == "permission"
             and decls[0][1] in auth_service.ADMIN_VIEW_PERMISSIONS}
    assert views == set(ADMIN_VIEWS)
    for _m, path in ADMIN_VIEWS:
        for method in ("GET", "HEAD"):
            assert not _blocked(method, path, matchers), f"{method} {path}"
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            assert _blocked(method, path, matchers), f"{method} {path}"
    writes = sorted(f"{m} {p}" for p, methods, decls in routes for m in methods
                    if p.startswith("/api/admin/") and (m, p) not in ADMIN_VIEWS + ADMIN_AWAY_WRITES
                    and not _blocked(m, _sample(p), matchers))
    assert not writes, writes


def test_every_local_only_route_is_refused(routes):
    matchers = _blocking_matchers()
    local = {(m, p) for p, methods, decls in routes if decls == [("local_only", None)]
             for m in methods}
    assert local, "the app has no local_only() routes?"
    documented = set(_doc_local_only())
    assert documented, "no local_only() routes in the decision doc's table"
    missing = sorted(f"{m} {p}" for m, p in local | documented
                     if not _blocked(m, _sample(p), matchers)
                     or (m == "GET" and not _blocked("HEAD", _sample(p), matchers)))
    assert not missing, (
        "local_only() routes the Caddy template does not refuse; add them to a "
        "PC-only matcher in deploy/caddy/Caddyfile.template:\n  " + "\n  ".join(missing))


def test_household_routes_are_not_refused(routes):
    matchers = _blocking_matchers()
    wrong = []
    for path, methods, decls in routes:
        if len(decls) != 1 or decls[0][0] == "local_only":
            continue
        kind, perm = decls[0]
        if (kind == "permission" and perm.startswith("admin.")
                and perm not in auth_service.ADMIN_HOUSEHOLD_PERMISSIONS):
            continue
        for m in methods:
            if (m, path) in PC_ONLY_ADMIN_USERS:
                continue
            if (m, path) not in BLOCKED_ON_PURPOSE and _blocked(m, _sample(path), matchers):
                wrong.append(f"{m} {path} ({perm or kind})")
    assert not wrong, "household routes the template refuses:\n  " + "\n  ".join(wrong)
    for method, path in [("GET", "/"), ("GET", "/assets/app.js"), ("GET", "/api/health"),
                         ("GET", "/api/auth/login"), ("POST", "/api/diagnostics/bug-reports")]:
        assert not _blocked(method, path, matchers), f"{method} {path}"


def test_blocked_on_purpose_routes_still_exist_with_a_household_permission(routes):
    table = {(m, p): decls for p, methods, decls in routes for m in methods}
    for key in BLOCKED_ON_PURPOSE:
        assert key in table, key
        assert table[key][0][0] == "permission" and not table[key][0][1].startswith("admin.")


def test_only_bulk_translate_passes_under_library_admin(routes):
    """Bulk translate passes, and only as a POST; every other route under
    /api/library/admin/ (backup, restore, export, bulk delete, status, lists,
    storage) is refused at the proxy, whatever its permission."""
    matchers = _blocking_matchers()
    table = {(m, p): decls for p, methods, decls in routes for m in methods}
    assert table[LIBRARY_ADMIN_HOUSEHOLD] == [("permission", "jobs.start")]
    method, path = LIBRARY_ADMIN_HOUSEHOLD
    assert not _blocked(method, path, matchers)
    for other in ("GET", "HEAD", "PUT", "PATCH", "DELETE"):
        assert _blocked(other, path, matchers), other
    for near in ("/api/library/admin/bulk/translate/x", "/api/library/admin/bulk/translates",
                 "/api/library/admin/bulk", "/api/library/admin/bulk/delete"):
        assert _blocked("POST", near, matchers), near
    reachable = sorted(f"{m} {p}" for p, methods, _d in routes for m in methods
                       if p.startswith("/api/library/admin/")
                       and (m, p) != LIBRARY_ADMIN_HOUSEHOLD
                       and not _blocked(m, _sample(p), matchers))
    assert not reachable, reachable


def test_path_matcher_model_follows_caddy():
    assert _path_match("/api/dramas/*/cover", "/api/dramas/7/cover")
    assert not _path_match("/api/dramas/*/cover", "/api/dramas/7/x/cover")
    assert _path_match("/api/settings/*", "/api/settings/keys/x")
    assert not _path_match("/api/settings/*", "/api/settings")
    for mixed in ("/api/a/*/b*", "*/api/*", "*a*"):
        with pytest.raises(AssertionError):
            _path_match(mixed, "/api/a/7/b")


def test_no_multi_wildcard_path_patterns():
    site = _site()
    patterns = [a for n in _walk(site) if n["tokens"][0] == "path" for a in n["tokens"][1:]]
    assert patterns
    for pattern in patterns:
        _check_pattern(pattern)


BAD_PATHS = ["/api/../api/settings", "/api/./settings", "/api/settings/.", "/api/x/..",
             "/api//settings", "//api/settings", "/api/%2e%2e/settings", "/api/%2E/settings",
             "/api/.%2e/x", "/api%2f%2fsettings", "/api/%2f/x", "/..", "/.",
             "/\\\\host\\share\\x", "/api\\settings", "/%5C%5Chost%5Cshare", "/assets/a%5cb.js"]
GOOD_PATHS = ["/", "/api/health", "/assets/app.js", "/.well-known/x", "/api/a.b/c",
              "/api/..x/y", "/api/x../y", "/api/%2e%2ex"]


def test_unclean_paths_refused_first():
    (route,) = _directive(_site(), "route")
    first = route["children"][0]["tokens"]
    assert first[:2] == ["respond", UNCLEAN] and first[2] == "400"
    rx = _unclean_regex()
    for path in BAD_PATHS:
        assert rx.search(path), path
    for path in GOOD_PATHS:
        assert not rx.search(path), path


def test_unclean_path_matcher_passes_every_route(routes):
    rx = _unclean_regex()
    hit = sorted({p for p, _m, _d in routes if rx.search(_sample(p))})
    assert not hit, hit


def test_caddy_admin_api_off():
    assert ["admin", "off"] in [c["tokens"] for c in _global()["children"]]


def test_certificates_never_depend_on_outside_port_80():
    """The certificate check runs over 443 only: the HTTP check is disabled."""
    (issuer,) = [c for c in _global()["children"] if c["tokens"][:2] == ["cert_issuer", "acme"]]
    assert ["disable_http_challenge"] in [c["tokens"] for c in issuer["children"]]


def test_site_top_level_directives_pinned():
    """A new top-level directive (another proxy, a file server, a redirect)
    must be reviewed and added here on purpose."""
    tokens = sorted(c["tokens"][0] for c in _site()["children"])
    assert tokens == sorted([
        "request_body", "@compressible", "encode", "header", "header", "header", "header",
        "header", "log", UNCLEAN, "@not_upload", "@pc_only", "@pc_only_post", "@pc_only_delete",
        "route"])
    (route,) = _directive(_site(), "route")
    assert [c["tokens"][0] for c in route["children"]] == [
        "respond", "respond", "respond", "respond", "rate_limit", "reverse_proxy"]


def test_sign_in_is_rate_limited(routes):
    (route,) = _directive(_site(), "route")
    (limit,) = _directive(route, "rate_limit")
    zones = [z for z in limit["children"] if z["tokens"][0] == "zone"]
    paths = {p for z in zones for n in _walk(z) if n["tokens"][0] == "path"
             for p in n["tokens"][1:]}
    assert paths == {"/api/auth/login", "/api/auth/callback", "/api/auth/app/confirm",
                     "/api/auth/app/redeem"}
    # A limit on a path the app doesn't serve guards nothing.
    assert paths <= {p for p, _methods, _decls in routes}
    for z in zones:
        assert _directive(z, "key")[0]["tokens"][1] == "{remote_host}"


def test_the_generated_config_keeps_admin_off_and_the_pc_only_refusals():
    from installer import service_config
    text = service_config.render_caddyfile(TEMPLATE.read_text(encoding="utf-8"),
                                           "baihe.example.com", 8610, "C:/caddy/logs")
    tree = _parse(text)
    assert ["admin", "off"] in [c["tokens"] for n in tree["children"] if not n["tokens"]
                                for c in n["children"]]
    (site,) = [n for n in tree["children"] if n["tokens"] and n["tokens"][0] != "import"]
    (route,) = _directive(site, "route")
    assert [c["tokens"] for c in _directive(route, "respond")] == [
        ["respond", UNCLEAN, "400"], ["respond", "@pc_only", "404"],
        ["respond", "@pc_only_post", "404"], ["respond", "@pc_only_delete", "404"]]
    named = {c["tokens"][0]: _conditions(c) for c in site["children"]
             if c["tokens"][0] in ("@pc_only", "@pc_only_post", "@pc_only_delete")}
    for method, path in (("GET", "/api/library/admin/storage"), ("POST", "/api/system/shutdown"),
                         ("POST", "/api/media/dramas/7/remove"), ("DELETE", "/api/dramas/7")):
        assert any(_matches(m, method, path) for m in named.values()), f"{method} {path}"


def test_a_sites_file_is_imported_after_the_baihe_site_and_the_refusals_stay():
    from installer import service_config
    text = service_config.render_caddyfile(TEMPLATE.read_text(encoding="utf-8"), "baihe.example.com",
                                           8610, "C:/caddy/logs", "C:/caddy-data/extra-sites.caddy")
    assert text.rstrip().endswith('import "C:/caddy-data/extra-sites.caddy"')
    assert text.index("respond @pc_only 404") < text.rindex("import ")
    without = service_config.render_caddyfile(TEMPLATE.read_text(encoding="utf-8"), "baihe.example.com",
                                              8610, "C:/caddy/logs")
    assert re.findall(r"^import .*$", without, re.M) == []
    with pytest.raises(Exception, match="character"):
        service_config.render_caddyfile(TEMPLATE.read_text(encoding="utf-8"), "baihe.example.com",
                                        8610, "C:/caddy/logs", 'C:/x"y.caddy')


def test_no_other_folder_is_imported_and_the_installer_never_names_the_old_one():
    """Other sites go in extra-sites.caddy; the Home Cloud folder is no longer
    read, and nothing in the installer may name it, so no uninstall, Setup or
    reset can touch it."""
    text = TEMPLATE.read_text(encoding="utf-8")
    assert not re.search(r"(?m)^import ", text)
    assert "Home Cloud" not in text
    root = TEMPLATE.parents[2] / "installer"
    for path in root.rglob("*"):
        if path.is_file() and path.suffix in {".py", ".iss", ".ps1", ".go"}:
            assert "Home Cloud" not in path.read_text(encoding="utf-8", errors="ignore"), path


def test_a_sites_file_inside_an_imported_folder_is_refused():
    """Caddy fails with "ambiguous site definition" when a file is imported
    twice, so Setup must not write a Caddyfile that does it."""
    from installer import service_config
    template = TEMPLATE.read_text(encoding="utf-8").replace(
        SITE + " {", OTHER_FOLDER_IMPORT + "\n\n" + SITE + " {", 1)
    inside = "c:\\program files\\other sites\\caddy\\extra.caddy"
    with pytest.raises(Exception, match="can't sit in a folder"):
        service_config.render_caddyfile(template, "baihe.example.com", 8610, "C:/caddy/logs", inside)
    service_config.render_caddyfile(template, "baihe.example.com", 8610, "C:/caddy/logs",
                                    "C:/caddy-data/extra-sites.caddy")


def _filter_rules(log):
    (fmt,) = [n for n in _walk(log) if n["tokens"][:2] == ["format", "filter"]]
    return [c["tokens"] for c in fmt["children"]]


def test_access_log_drops_query_strings_and_credentials():
    (log,) = _directive(_site(), "log")
    rules = _filter_rules(log)
    assert ["request>uri", "regexp", "[?].*", ""] in rules
    for field in ("request>headers>Cookie", "request>headers>X-Csrf-Token",
                  "resp_headers>Set-Cookie", "resp_headers>Location"):
        assert [field, "delete"] in rules


def test_caddy_own_log_drops_query_strings_and_credentials():
    (log,) = [c for c in _global()["children"] if c["tokens"] == ["log", "default"]]
    rules = _filter_rules(log)
    assert ["request>uri", "regexp", "[?].*", ""] in rules
    for field in ("request>headers>Cookie", "request>headers>Authorization",
                  "request>headers>X-Csrf-Token"):
        assert [field, "delete"] in rules


EXTENSION_PAGE_ROUTES = ("/api/ext-bridge/page", "/api/ext-bridge/pages")
# A member's picture for Text translate: up to the app's 30 MB image cap, which
# the route counts itself before reading the body.
PICTURE_READ_ROUTE = "/api/translate/read-image"


def kind_in(decls, wanted):
    return any(kind == wanted for kind, _perm in decls)


def test_only_upload_routes_skip_the_body_size_limit(routes):
    """The app caps an upload from away at the PC's Settings limit before it
    reads the body, so only those routes go past the proxy's 8 MB cap. The
    extension's page routes do too: a 12-page batch is larger, and the route
    counts the body against the bridge's own cap after the token is checked.
    So does the picture read, which a member's phone posts under engines.paid."""
    (block,) = _directive(_site(), "@not_upload")
    assert block["tokens"] == ["@not_upload", "not"]
    upload_matcher = _conditions(block)
    uploads = 0
    for path, methods, decls in routes:
        upload = any(kind == "permission" and {"media.upload", "media.upload_member"} & set(perm.split(" + "))
                     for kind, perm in decls) or (
            kind_in(decls, "device_token") and path in EXTENSION_PAGE_ROUTES) or (
            path == PICTURE_READ_ROUTE)
        for m in methods:
            assert _matches(upload_matcher, m, _sample(path)) is upload, f"{m} {path}"
            uploads += upload
    assert uploads == 15
    assert not _matches(upload_matcher, "GET", "/api/media/dramas/7/upload")


def test_body_size_limited_and_security_headers_set():
    site = _site()
    (body,) = _directive(site, "request_body")
    assert body["tokens"] == ["request_body", "@not_upload"]
    assert _directive(body, "max_size")[0]["tokens"][1] == "8MB"
    headers = _directive(site, "header")
    names = {c["tokens"][0] for h in headers for c in h["children"]}
    names |= {h["tokens"][1] for h in headers if len(h["tokens"]) > 1}
    assert {"Strict-Transport-Security", "?X-Content-Type-Options", "?X-Frame-Options",
            "?Content-Security-Policy", "?Referrer-Policy", "-Server", "-Via"} <= names
    # Caddy merges the `?` fields of one block into a single condition (set
    # them all only if all are absent), so one app header would cancel the rest.
    for h in headers:
        assert len([c for c in h["children"] if c["tokens"][0].startswith("?")]) <= 1
