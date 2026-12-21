"""
tests/test_static_analysis.py -- static checks that catch bugs no
compile check or unit test can: every outbound HTTP call has a timeout=,
and the requirements/constraints files stay consistent with the launchers.
"""
import ast
import collections
import functools
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests import app_layout  # noqa: E402

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@functools.lru_cache(maxsize=None)
def parsed(path):
    """The parsed tree of a source file, shared by every guard that walks the
    repo so each file is read and parsed once per process. Callers only read it."""
    with open(path, encoding="utf-8") as f:
        return ast.parse(f.read(), path)


_HTTP_VERBS = ("post", "get", "put", "patch", "delete", "head", "request")


def _find_requests_calls_missing_timeout(path, session_verbs=False):
    """Every network call in `path` that has no `timeout=` keyword:
    session.request(), and urllib's urlopen(). Ruff's S113 (ruff.toml,
    run by the CI `guards` job) covers `requests.<verb>()`, which ruff
    understands and this walker no longer repeats.
    A hung server on one of these leaves a background job stuck at
    "running" forever -- a real, shipped gap this checks for directly
    rather than trusting every call site to remember it. Only
    unambiguous names are matched (`session.request`, `urlopen`), so ordinary `dict.get` / router `.post` decorators aren't.
    With `session_verbs=True` (used for services/), `session.<verb>` and
    `<name>.<verb>` on a name assigned from `requests.Session()` are
    checked too.

    Retired when no raw `httpx`/`urlopen`/`Session` call remains outside
    `lib/http.py` and `engine_backends/` (lib.http always passes timeout=)."""
    tree = parsed(path)
    problems = []
    session_names = set()
    if session_verbs:
        session_names.add("session")
        for node in ast.walk(tree):
            if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                    and isinstance(node.value.func, ast.Attribute)
                    and node.value.func.attr == "Session"):
                session_names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if (session_verbs and isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name)
                and f.value.id in session_names and f.attr in _HTTP_VERBS):
            if not any(kw.arg == "timeout" for kw in node.keywords):
                problems.append(node.lineno)
            continue
        is_http = (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name)
                   and f.value.id == "session" and f.attr == "request")
        is_http = is_http or (isinstance(f, ast.Attribute) and f.attr == "urlopen") \
            or (isinstance(f, ast.Name) and f.id == "urlopen")
        if is_http and not any(kw.arg == "timeout" for kw in node.keywords):
            problems.append(node.lineno)
    return problems


def _py_files_under(dirname):
    out = []
    for root, dirs, files in os.walk(os.path.join(PROJECT_ROOT, dirname)):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        out += [os.path.join(root, f) for f in files if f.endswith(".py")]
    return sorted(out)


_HTTP_CLIENT_MODULES = {"requests", "httpx", "urllib.request", "http.client"}


def _imports_http_client(path):
    for node in ast.walk(parsed(path)):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
        else:
            continue
        if any(n in _HTTP_CLIENT_MODULES or n.split(".")[0] in {"requests", "httpx"} for n in names):
            return True
    return False


def _http_importing_files(root=PROJECT_ROOT):
    """Non-test app files that import an HTTP client, except lib/http.py, the one place that wraps it."""
    candidates = app_layout.root_files(root) + app_layout.source_files(
        app_layout.python_source_folders(root), root)
    skip = os.path.join(root, "lib", "http.py")
    return [f for f in candidates if f != skip and _imports_http_client(f)]


class TestHttpCallsHaveTimeouts:
    """Regression coverage for a real gap: engine_backends' Gemini,
    Google, and Ollama calls, and qa.py's Gemini call, had no timeout=
    at all. Without one, a server that stops responding mid-request
    leaves the job stuck at "running" with no way to notice."""

    def test_modules_that_fetch_through_lib_http(self):
        # Every module that imports an HTTP client itself (outside lib/http.py, which always passes
        # timeout=) is found by its imports, so a new file or package is checked without a list edit.
        files = _http_importing_files()
        names = {os.path.relpath(f, PROJECT_ROOT).replace(os.sep, "/") for f in files}
        assert "engine_backends/gemini.py" in names and "lib/http.py" not in names, names
        problems = {os.path.relpath(f, PROJECT_ROOT): _find_requests_calls_missing_timeout(f)
                    for f in files}
        problems = {f: lines for f, lines in problems.items() if lines}
        assert problems == {}, f"call(s) missing timeout= at line(s): {problems}"

    def test_a_new_module_that_imports_an_http_client_is_found(self, tmp_path):
        (tmp_path / "lib").mkdir()
        (tmp_path / "lib" / "http.py").write_text("import requests\n")
        (tmp_path / "lib" / "__init__.py").write_text("")
        (tmp_path / "newarea").mkdir()
        (tmp_path / "newarea" / "__init__.py").write_text("")
        (tmp_path / "newarea" / "a.py").write_text("def f():\n    from urllib.request import urlopen\n")
        (tmp_path / "newarea" / "b.py").write_text("import http.client\n")
        (tmp_path / "newarea" / "c.py").write_text("from urllib import request\n")
        (tmp_path / "newarea" / "clean.py").write_text("from lib import http\n")
        found = {os.path.relpath(f, tmp_path).replace(os.sep, "/") for f in _http_importing_files(str(tmp_path))}
        assert found == {"newarea/a.py", "newarea/b.py", "newarea/c.py"}

    def test_requests_calls_are_checked_by_ruff_s113(self):
        with open(os.path.join(PROJECT_ROOT, "ruff.toml"), encoding="utf-8") as f:
            assert '"S113"' in f.read(), "ruff.toml no longer selects S113 (requests call without timeout)"

    def test_asmr_vad_model_download(self):
        problems = _find_requests_calls_missing_timeout(os.path.join(PROJECT_ROOT, "asmr_vad.py"))
        assert problems == [], f"requests call(s) missing timeout= at line(s): {problems}"

    def test_sources_http_and_dictionary(self):
        # sources/http_transport.py (session.request), sources/http.py and
        # dictionary.py (urlopen).
        for name in ("sources/http.py", "sources/http_transport.py", "novel/dictionary.py"):
            problems = _find_requests_calls_missing_timeout(os.path.join(PROJECT_ROOT, name))
            assert problems == [], f"{name}: call(s) missing timeout= at line(s): {problems}"

    def test_live_fetch(self):
        # The live stream fetcher's GETs run on a background thread for the
        # whole session; its stall handling relies on the read timeout.
        path = os.path.join(PROJECT_ROOT, "live", "live_fetch.py")
        assert _find_requests_calls_missing_timeout(path, session_verbs=True) == []
        assert "session.get(" in open(path, encoding="utf-8").read(), \
            "the timeout check no longer sees the fetcher's GET"

    def test_installer_service_helper(self):
        # installer/service_checks.py's loopback health check goes through an
        # opener's .open(), which the name-based check above doesn't match,
        # so every .open( call is checked for a timeout here too.
        path = os.path.join(PROJECT_ROOT, "installer", "service_checks.py")
        assert _find_requests_calls_missing_timeout(path) == []
        src = open(path, encoding="utf-8").read()
        opens = re.findall(r"\.open\([^)]*\)", src)
        assert opens, "the check no longer sees the health call"
        assert all("timeout=" in call for call in opens), opens

    def test_source_probe_script(self):
        # The manual reachability probe makes real GETs (session.request).
        problems = _find_requests_calls_missing_timeout(
            os.path.join(PROJECT_ROOT, "scripts", "source_probe.py"), session_verbs=True)
        assert problems == [], f"call(s) missing timeout= at line(s): {problems}"
        src = open(os.path.join(PROJECT_ROOT, "scripts", "source_probe.py"),
                   encoding="utf-8").read()
        assert "session.request(" in src, "the timeout check no longer sees the probe's GET"

    def test_notification_service(self):
        # Step 44: the Discord/ntfy push runs from a timer thread after a
        # job ends; a hung webhook must never hold it (Session.post checked).
        problems = _find_requests_calls_missing_timeout(
            os.path.join(PROJECT_ROOT, "services", "notification_service.py"), session_verbs=True)
        assert problems == [], f"call(s) missing timeout= at line(s): {problems}"
        src = open(os.path.join(PROJECT_ROOT, "services", "notification_service.py"),
                   encoding="utf-8").read()
        assert "session.post(" in src, "the timeout check no longer sees the send call"

    def test_services_and_api_packages(self):
        # B-07: the FastAPI layer's services/ (metadata autofill's page
        # fetch, etc.) and api/ must never make an untimed HTTP call.
        files = (_py_files_under("services") + _py_files_under("api")
                 + _py_files_under("lib"))
        assert files, "services/, api/ and lib/ were not found"
        # lib/http.py's pinned_get is the one raw requests call outside engine_backends/.
        assert os.path.join(PROJECT_ROOT, "lib", "http.py") in files
        problems = {os.path.relpath(f, PROJECT_ROOT):
                    _find_requests_calls_missing_timeout(f, session_verbs=True)
                    for f in files}
        problems = {k: v for k, v in problems.items() if v}
        assert problems == {}, f"call(s) missing timeout=: {problems}"


_HTTPX_CLIENTS = ("OAuth2Client", "AsyncOAuth2Client", "Client", "AsyncClient")
_HTTPX_CALLS = _HTTP_VERBS + ("stream", "fetch_token")


def _find_httpx_calls_missing_timeout(path):
    """(lineno list, number of calls checked) for httpx / Authlib client use
    in `path`: every `OAuth2Client(...)`, `httpx.Client(...)`,
    `httpx.<verb>(...)` and `<client>.<verb>/fetch_token(...)` on a name
    bound by `with ... as <client>` must pass `timeout=`."""
    tree = parsed(path)
    clients = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.withitem) and isinstance(node.optional_vars, ast.Name):
            clients.add(node.optional_vars.id)
    problems, checked = [], 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
        owner = f.value.id if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) else ""
        is_client = (not owner and name in ("OAuth2Client", "AsyncOAuth2Client")) or \
            (owner == "httpx" and name in _HTTPX_CLIENTS)
        is_call = (owner == "httpx" and name in _HTTPX_CALLS) or \
            (owner in clients and name in _HTTPX_CALLS)
        if is_client or is_call:
            checked += 1
            if not any(kw.arg == "timeout" for kw in node.keywords):
                problems.append(node.lineno)
    return sorted(problems), checked


class TestSignInHttpTimeouts:
    """Step 134: Google sign-in talks to Google with Authlib's httpx
    OAuth2Client and httpx, which the requests-based check above can't see."""

    def test_oidc_service(self):
        problems, checked = _find_httpx_calls_missing_timeout(
            os.path.join(PROJECT_ROOT, "services", "oidc_service.py"))
        assert checked >= 4, "the checker no longer sees oidc_service's HTTP calls"
        assert problems == [], f"httpx/Authlib call(s) missing timeout= at line(s): {problems}"

    def test_checker_catches_missing_timeouts(self, tmp_path):
        p = tmp_path / "mod.py"
        p.write_text("import httpx\n"
                     "with OAuth2Client(client_id=1) as c:\n"
                     "    c.fetch_token(u, code=1)\n"
                     "with httpx.Client(timeout=5) as h:\n"
                     "    h.get(u, timeout=5)\n"
                     "httpx.get(u)\n")
        assert _find_httpx_calls_missing_timeout(str(p)) == ([2, 3, 6], 5)


def _find_socket_calls_missing_timeout(path):
    """(lineno list, number checked) for `socket.create_connection(...)`
    without `timeout=`, and for `socket.socket()` bound in a `with` whose
    body never calls `.settimeout(`: a silent peer would otherwise block
    the caller forever."""
    tree = parsed(path)
    problems, checked = [], 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "socket" \
                and node.func.attr == "create_connection":
            checked += 1
            if not any(kw.arg == "timeout" for kw in node.keywords) and len(node.args) < 2:
                problems.append(node.lineno)
        if isinstance(node, ast.With):
            for item in node.items:
                c = item.context_expr
                if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) \
                        and isinstance(c.func.value, ast.Name) and c.func.value.id == "socket" \
                        and c.func.attr == "socket":
                    checked += 1
                    if not any(isinstance(n, ast.Attribute) and n.attr == "settimeout"
                               for b in node.body for n in ast.walk(b)):
                        problems.append(node.lineno)
    return sorted(problems), checked


class TestInstallerAndRemoteHealthTimeouts:
    def test_installer_launcher(self):
        path = os.path.join(PROJECT_ROOT, "installer", "launcher.py")
        assert _find_requests_calls_missing_timeout(path) == []
        src = open(path, encoding="utf-8").read()
        opens = re.findall(r"_OPENER\.open\([^)]*\)", src)
        assert opens, "the check no longer sees the launcher's health call"
        assert all("timeout=" in call for call in opens), opens
        problems, checked = _find_socket_calls_missing_timeout(path)
        assert checked >= 1, "the checker no longer sees the launcher's port probe"
        assert problems == [], f"socket use without a timeout at line(s): {problems}"

    def test_remote_health_service_sockets(self):
        path = os.path.join(PROJECT_ROOT, "services", "remote_health_service.py")
        problems, checked = _find_socket_calls_missing_timeout(path)
        assert checked >= 2, "the checker no longer sees the TLS and listener connections"
        assert problems == [], f"socket use without a timeout at line(s): {problems}"

    def test_socket_checker_catches_missing_timeouts(self, tmp_path):
        p = tmp_path / "mod.py"
        p.write_text("import socket\n"
                     "socket.create_connection((h, 1))\n"
                     "socket.create_connection((h, 1), timeout=3)\n"
                     "with socket.socket() as s:\n"
                     "    s.connect_ex(a)\n"
                     "with socket.socket() as s:\n"
                     "    s.settimeout(1)\n")
        assert _find_socket_calls_missing_timeout(str(p)) == ([2, 4], 4)

    def test_httpx_calls_outside_oidc_service_have_timeouts(self):
        problems = {}
        for f in _project_py_files():
            # The client-name heuristic would flag any `with ... as x` file,
            # so only files that import httpx or Authlib are checked.
            if not re.search(r"^\s*(import|from)\s+(httpx|authlib)\b",
                             open(f, encoding="utf-8").read(), re.M):
                continue
            bad, _ = _find_httpx_calls_missing_timeout(f)
            if bad:
                problems[os.path.relpath(f, PROJECT_ROOT)] = bad
        assert problems == {}, f"httpx/Authlib call(s) missing timeout=: {problems}"


_SDK_CLIENTS = ("Anthropic", "AsyncAnthropic", "OpenAI", "AsyncOpenAI")


def _find_sdk_clients_missing_timeout(path):
    """(lineno list, number checked) for LLM SDK client constructors in
    `path` -- `Anthropic(...)`, `anthropic.Anthropic(...)`, `OpenAI(...)`
    and their Async forms -- that pass no `timeout=` (B-07)."""
    tree = parsed(path)
    problems, checked = [], 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
        if name in _SDK_CLIENTS:
            checked += 1
            if not any(kw.arg == "timeout" for kw in node.keywords):
                problems.append(node.lineno)
    return sorted(problems), checked


def _project_py_files():
    skip = {"__pycache__", "tests", "node_modules", "frontend", ".git", "venv", ".venv", "library",
            "voice_engines"}
    out = []
    for root, dirs, files in os.walk(PROJECT_ROOT):
        dirs[:] = [d for d in dirs if d not in skip and not d.startswith(".")]
        out += [os.path.join(root, f) for f in files if f.endswith(".py")]
    return sorted(out)


class TestSdkClientsHaveTimeouts:
    """B-07: the Anthropic and OpenAI SDK clients were built without
    timeout=, unlike every REST engine."""

    def test_every_sdk_client_has_a_timeout(self):
        problems, checked = {}, 0
        for f in _project_py_files():
            bad, n = _find_sdk_clients_missing_timeout(f)
            checked += n
            if bad:
                problems[os.path.relpath(f, PROJECT_ROOT)] = bad
        assert checked >= 2, "the checker no longer sees engine_backends' SDK clients"
        assert problems == {}, f"SDK client(s) missing timeout=: {problems}"

    def test_checker_catches_missing_timeouts(self, tmp_path):
        p = tmp_path / "mod.py"
        p.write_text("import anthropic\nfrom openai import OpenAI\n"
                     "a = anthropic.Anthropic(api_key=k)\n"
                     "b = OpenAI(api_key=k, timeout=5)\n"
                     "c = AsyncOpenAI(api_key=k)\n")
        assert _find_sdk_clients_missing_timeout(str(p)) == ([3, 5], 3)


class TestTimeoutCheckerItself:
    def test_catches_urlopen_and_session_request_without_timeout(self, tmp_path):
        src = ("import urllib.request\nurllib.request.urlopen(u)\n"
               "session.request('GET', u)\n")
        p = tmp_path / "mod.py"
        p.write_text(src)
        assert _find_requests_calls_missing_timeout(str(p)) == [2, 3]

    def test_accepts_urlopen_and_session_request_with_timeout(self, tmp_path):
        src = ("urllib.request.urlopen(u, timeout=5)\n"
               "session.request('GET', u, timeout=5)\n")
        p = tmp_path / "mod.py"
        p.write_text(src)
        assert _find_requests_calls_missing_timeout(str(p)) == []

    def test_ignores_unrelated_get_post_calls(self, tmp_path):
        src = "session.get(url)\nsome_dict.get('key')\n"
        p = tmp_path / "mod.py"
        p.write_text(src)
        assert _find_requests_calls_missing_timeout(str(p)) == []


class TestSessionVerbTimeouts:
    def test_flags_session_verbs_in_strict_mode_only(self, tmp_path):
        p = tmp_path / "mod.py"
        p.write_text("import requests\ns = requests.Session()\ns.get(u)\n"
                     "session.post(u)\ns.get(u, timeout=3)\nd.get('k')\n")
        assert _find_requests_calls_missing_timeout(str(p), session_verbs=True) == [3, 4]
        assert _find_requests_calls_missing_timeout(str(p)) == []

    def test_safe_fetch_module_is_scanned(self):
        path = os.path.join(PROJECT_ROOT, "services", "safe_fetch.py")
        assert path in _py_files_under("services")
        assert _find_requests_calls_missing_timeout(path, session_verbs=True) == []


class TestConstraintsFile:
    """Regression coverage for a real gap: requirements files only give
    minimum versions (>=), so a fresh install could silently pull in a
    new major version -- exactly how pyannote 4 broke diarization.
    constraints.txt pins known-risky packages' major versions; this
    checks it exists, caps what it's supposed to, and that the setup guide's
    install command actually uses it."""

    def _read_constraints(self):
        path = os.path.join(PROJECT_ROOT, "constraints.txt")
        assert os.path.exists(path), "constraints.txt is missing"
        return open(path, encoding="utf-8").read()

    def test_caps_the_packages_known_to_have_broken_before(self):
        text = self._read_constraints()
        for pinned in ("pyannote.audio<5", "transformers<6", "torch<3",
                       "torchaudio<3", "faster-whisper<2"):
            assert pinned in text, f"missing pin: {pinned}"

    def test_urllib3_has_the_2_6_floor(self):
        """Security review L-1: requests alone allows urllib3 1.26 (no
        read1, CVE-2025-66471); the floor is in the requirements, the
        constraints and start.bat's "already installed?" check."""
        assert "urllib3>=2.6" in self._read_constraints()
        core = open(os.path.join(PROJECT_ROOT, "requirements-core.txt"), encoding="utf-8").read()
        assert "urllib3>=2.8" in core
        text = open(os.path.join(PROJECT_ROOT, "start.bat"), encoding="utf-8").read()
        assert ">= (2, 6)" in text

    def test_yt_dlp_and_edge_tts_are_left_uncapped(self):
        """Both need to stay current against sites/services that change
        often -- capping them would trade a fixable problem for a worse,
        deliberately-frozen one. Checks only actual pin lines, not the
        file's own comments explaining why they're absent."""
        pin_lines = [line for line in self._read_constraints().splitlines()
                     if line.strip() and not line.strip().startswith("#")]
        for line in pin_lines:
            assert not line.lower().startswith("yt-dlp"), line
            assert not line.lower().startswith("edge-tts"), line

    def test_setup_guide_install_command_uses_constraints_txt(self):
        guide = open(os.path.join(PROJECT_ROOT, "docs", "user-guide-setup.md"), encoding="utf-8").read()
        assert "-c constraints.txt" in guide


def _requirements_package_names(filename):
    """Bare package names (lowercased, version specifiers/markers/comments
    stripped) from a requirements file, skipping `-r other-file.txt`
    pointer lines."""
    path = os.path.join(PROJECT_ROOT, filename)
    names = set()
    for line in open(path, encoding="utf-8"):
        line = line.split("#", 1)[0].strip()
        if not line or line.startswith("-r"):
            continue
        name = re.split(r"[<>=!~\[\s]", line, 1)[0].strip()
        if name:
            names.add(name.lower())
    return names


class TestRequirementsFilesConsolidation:
    """Regression coverage for Step 75: `requirements.txt` (the old flat,
    43-package file used by manual installs) and the tiered
    requirements-core/media/optional split (what `start.bat` and the
    Diagnostics tab actually install from) had drifted apart with real
    content missing from each -- the flat file was missing
    `audio-separator`/`funasr`, the tiered split was missing
    `cryptography` (needed for the mangaz.com adapter's page
    decryption). `requirements.txt` is now a thin `-r` pointer over the
    three tiered files instead of its own package list, so it can't
    silently drift out of sync with them again."""

    def _combined_tier_packages(self):
        return (_requirements_package_names("requirements-core.txt")
                | _requirements_package_names("requirements-media.txt")
                | _requirements_package_names("requirements-optional.txt"))

    def test_cryptography_is_in_the_tiered_split(self):
        assert "cryptography" in self._combined_tier_packages()

    def test_audio_separator_and_funasr_are_in_the_tiered_split(self):
        combined = self._combined_tier_packages()
        assert "audio-separator" in combined
        assert "funasr" in combined

    def test_requirements_txt_is_a_thin_pointer_not_a_fifth_package_list(self):
        """requirements.txt must only ever point at the three tiered
        files, never list a package directly -- a direct package line
        here is exactly how the original drift happened, and nothing
        stops it happening again except this check."""
        path = os.path.join(PROJECT_ROOT, "requirements.txt")
        lines = [l.split("#", 1)[0].strip() for l in open(path, encoding="utf-8")]
        lines = [l for l in lines if l]
        assert lines, "requirements.txt is empty"
        assert all(l.startswith("-r ") for l in lines), (
            f"requirements.txt has a direct package line, not just -r pointers: {lines}")
        pointed_at = {l.split()[1] for l in lines}
        assert pointed_at == {
            "requirements-core.txt", "requirements-media.txt", "requirements-optional.txt"}

    def test_no_script_or_doc_installs_the_old_flat_file_directly(self):
        """Nothing outside requirements.txt's own -r pointers (which this
        test doesn't scan) should invoke `pip install -r requirements.txt`
        directly -- README and start.bat/Diagnostics should all go
        through the tiered files (or requirements.txt's own combined
        pointer) so a reader/script can't reintroduce a fifth,
        independently-drifting install path."""
        pattern = re.compile(r"pip install[^\n]*-r\s+requirements\.txt")
        offenders = []
        for root, dirs, files in os.walk(PROJECT_ROOT):
            dirs[:] = [d for d in dirs if d not in (
                ".git", "venv", "library", "__pycache__", "node_modules", "voice_engines")]
            for fname in files:
                if not fname.endswith((".md", ".bat", ".ps1", ".sh")):
                    continue
                path = os.path.join(root, fname)
                text = open(path, encoding="utf-8", errors="ignore").read()
                if pattern.search(text):
                    offenders.append(os.path.relpath(path, PROJECT_ROOT))
        assert offenders == [], (
            f"still installs the flat requirements.txt directly, bypassing the "
            f"tiered split: {offenders}")


class TestRequirementsPackageNameParserItself:
    def test_strips_version_specifiers_and_comments(self, tmp_path):
        p = tmp_path / "req.txt"
        p.write_text("requests>=2.32   # a comment\nurllib3>=2.6\n-r other.txt\n")
        names = set()
        for line in open(p, encoding="utf-8"):
            line = line.split("#", 1)[0].strip()
            if not line or line.startswith("-r"):
                continue
            name = re.split(r"[<>=!~\[\s]", line, 1)[0].strip()
            if name:
                names.add(name.lower())
        assert names == {"requests", "urllib3"}


def _absolute_imports(path):
    """(line, module) for every absolute import in `path`; `from x import y`
    also yields `x.y`, so `from db import foo` and `import db` both show."""
    tree = parsed(path)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.lineno, node.module
            for alias in node.names:
                yield node.lineno, f"{node.module}.{alias.name}"


def _imports_of(dirname, forbidden):
    offenders = []
    for path in _py_files_under(dirname):
        for line, module in _absolute_imports(path):
            if module == forbidden or module.startswith(forbidden + "."):
                offenders.append(f"{os.path.relpath(path, PROJECT_ROOT)}:{line} {module}")
    return offenders


def _repo_modules():
    """Top-level names that resolve to this repo's own code: every root
    .py stem and every package folder with an __init__.py."""
    names = set()
    for entry in os.listdir(PROJECT_ROOT):
        if entry.endswith(".py"):
            names.add(entry[:-3])
        elif os.path.isfile(os.path.join(PROJECT_ROOT, entry, "__init__.py")):
            names.add(entry)
    return names


def _import_linter_packages():
    with open(os.path.join(PROJECT_ROOT, ".importlinter"), encoding="utf-8") as f:
        text = f.read()
    block = text.split("root_packages =", 1)[1].split("\n\n", 1)[0]
    return set(block.split())


# Every app package the import-linter contract does not cover gets the root modules' checks here (live/
# imports each other with jobs/ and engine_backends/; bulk/ still imports services/ upward; scanlate/ and
# voice/ have no layer of their own yet). The layered ones are left out on purpose: lint-imports already
# checks them in CI, and scanning them twice would double-report.
def _root_module_folders():
    return [p for p in app_layout.app_packages() if p not in _import_linter_packages()]


def _root_module_files():
    roots = [os.path.join(PROJECT_ROOT, e) for e in os.listdir(PROJECT_ROOT)
             if e.endswith(".py") and e != "__init__.py"]
    roots += app_layout.source_files(_root_module_folders())
    return sorted(roots)


def _dotted(path):
    rel = os.path.relpath(path, PROJECT_ROOT)[:-3].replace(os.sep, ".")
    return rel.removesuffix(".__init__")


def _imported_modules(path):
    """The module each absolute import in `path` loads: `from db import x`
    is `db`, but `from services import x_service` is `services.x_service`."""
    for node in ast.walk(parsed(path)):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module in ("services", "api"):
                yield from (f"{node.module}.{alias.name}" for alias in node.names)
            else:
                yield node.module


class TestLayering:
    """The layers only call downward (CLAUDE.md): services stay UI- and
    HTTP-free so the CLI and the API share them, and routers reach the
    database only through a service, where ownership and whitelists live.
    `lib/` sits below every layer, so any module may import it; in return
    it imports nothing of the app's own code."""

    def test_services_do_not_import_the_api(self):
        assert _imports_of("services", "api") == []

    def test_lib_imports_no_app_module(self):
        forbidden = _repo_modules() - {"lib"}
        offenders = [f"{os.path.relpath(p, PROJECT_ROOT)}:{line} {module}"
                     for p in _py_files_under("lib")
                     for line, module in _absolute_imports(p)
                     if module.split(".")[0] in forbidden]
        assert "services" in forbidden and "db" in forbidden and "core" in forbidden
        assert offenders == [], (
            "lib/ holds helpers with no domain knowledge; move the dependency "
            f"out or keep the module in services/: {offenders}")

    # Package-to-package order is the import-linter contract in .importlinter.
    # It can't see the single-file root modules, so their two directions are
    # checked here, against the wrong-way imports that existed on 2026-11-15.
    # Remove an entry when you fix it; never add one.
    KNOWN_ROOT_IMPORTS_UP = {
        "bulk.bulk_poll -> services.line_provenance_service",
        "debug_view -> services.line_provenance_service",
        "translate.translation_finish -> services.line_provenance_service",
    }
    KNOWN_DB_IMPORTS_OF_ROOT_MODULES = {
        "db -> applog",
        "db -> portable",
        "db.line_history -> segment_splitting",
        "db.lines -> core",
    }

    def test_root_modules_do_not_import_services_or_api(self):
        found = {f"{_dotted(path)} -> {module}"
                 for path in _root_module_files()
                 for module in _imported_modules(path)
                 if module.split(".")[0] in ("services", "api")}
        new = sorted(found - self.KNOWN_ROOT_IMPORTS_UP)
        assert new == [], (
            "root modules sit below services/ and api/; move the helper down "
            f"instead: {new}")
        assert self.KNOWN_ROOT_IMPORTS_UP <= found, (
            "fixed, so remove from KNOWN_ROOT_IMPORTS_UP: "
            f"{sorted(self.KNOWN_ROOT_IMPORTS_UP - found)}")

    def test_db_does_not_import_root_modules(self):
        roots = {_dotted(p) for p in _root_module_files()}
        found = {f"{_dotted(path)} -> {module}"
                 for path in _py_files_under("db")
                 for module in _imported_modules(path)
                 if module in roots}
        new = sorted(found - self.KNOWN_DB_IMPORTS_OF_ROOT_MODULES)
        assert new == [], f"db/ is the bottom app layer; it imports a root module: {new}"
        assert self.KNOWN_DB_IMPORTS_OF_ROOT_MODULES <= found, (
            "fixed, so remove from KNOWN_DB_IMPORTS_OF_ROOT_MODULES: "
            f"{sorted(self.KNOWN_DB_IMPORTS_OF_ROOT_MODULES - found)}")

    def test_routers_do_not_import_db(self):
        assert _imports_of(os.path.join("api", "routers"), "db") == []

    def test_checker_sees_both_import_forms(self, tmp_path):
        p = tmp_path / "m.py"
        p.write_text("import db\nfrom db import save_lines\nfrom api.auth import x\n"
                     "from . import db as local\n")
        found = [m for _l, m in _absolute_imports(str(p))]
        assert "db" in found and "db.save_lines" in found and "api.auth" in found
        assert "local" not in found and not any(m.startswith(".") for m in found)


def _find_ffmpeg_runs_missing_timeout(source):
    """Line numbers of subprocess.run/check_call/check_output calls that run
    an ffmpeg/ffprobe argument list (a literal, a local variable assigned
    from one, or a *_cmd(...) builder) without timeout=. Popen is left out:
    live capture is a long-lived stream stopped by stop_capture, and the
    cancellable job paths go through background_jobs.run_cancellable."""
    def is_ffmpeg_list(n):
        return (isinstance(n, (ast.List, ast.Tuple)) and n.elts
                and isinstance(n.elts[0], ast.Constant) and n.elts[0].value in ("ffmpeg", "ffprobe"))

    tree = ast.parse(source)
    problems = set()
    for scope in ast.walk(tree):
        if not isinstance(scope, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        names = {t.id for a in ast.walk(scope) if isinstance(a, ast.Assign) and is_ffmpeg_list(a.value)
                 for t in a.targets if isinstance(t, ast.Name)}
        for call in ast.walk(scope):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and call.func.attr in ("run", "check_call", "check_output")
                    and isinstance(call.func.value, ast.Name) and call.func.value.id == "subprocess"
                    and call.args):
                continue
            arg = call.args[0]
            builder = isinstance(arg, ast.Call) and getattr(
                arg.func, "id", getattr(arg.func, "attr", "")).endswith("_cmd")
            if (is_ffmpeg_list(arg) or builder or (isinstance(arg, ast.Name) and arg.id in names)) \
                    and not any(kw.arg == "timeout" for kw in call.keywords):
                problems.add(call.lineno)
    return sorted(problems)


class TestFfmpegRunsHaveTimeouts:
    def test_production_ffmpeg_runs_have_a_timeout(self):
        skip = {"tests", "frontend", "node_modules", ".claude", ".git", "venv", ".venv", "__pycache__", "library", "voice_engines"}
        problems = {}
        for root, dirs, files in os.walk(PROJECT_ROOT):
            dirs[:] = [d for d in dirs if d not in skip]
            for name in files:
                if name.endswith(".py"):
                    path = os.path.join(root, name)
                    with open(path, encoding="utf-8") as f:
                        found = _find_ffmpeg_runs_missing_timeout(f.read())
                    if found:
                        problems[os.path.relpath(path, PROJECT_ROOT)] = found
        assert problems == {}, f"ffmpeg subprocess.run without timeout=: {problems}"

    def test_checker_catches_a_missing_timeout(self):
        bad = "import subprocess\ndef f():\n    cmd = ['ffmpeg', '-i', 'a']\n    subprocess.run(cmd, check=True)\n"
        good = bad.replace("check=True", "check=True, timeout=5")
        assert _find_ffmpeg_runs_missing_timeout(bad) == [4]
        assert _find_ffmpeg_runs_missing_timeout(good) == []


def _find_text_captures_missing_decoding(source):
    """Line numbers of subprocess.run/Popen/check_output calls that pass
    text=True (or universal_newlines=True) with neither encoding= nor
    errors=. On Windows that decodes with the locale code page, and a bad
    byte raises inside subprocess's reader thread, so communicate() returns
    stdout=None and the caller fails far from the cause. errors= alone is
    accepted for child Python processes, which write in the locale code page
    themselves."""
    problems = []
    for call in ast.walk(ast.parse(source)):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and call.func.attr in ("run", "Popen", "check_output")
                and isinstance(call.func.value, ast.Name) and call.func.value.id == "subprocess"):
            continue
        kws = {kw.arg: kw.value for kw in call.keywords}
        textual = any(isinstance(kws.get(k), ast.Constant) and kws[k].value is True
                      for k in ("text", "universal_newlines"))
        if textual and "encoding" not in kws and "errors" not in kws:
            problems.append(call.lineno)
    return problems


class TestSubprocessTextDecoding:
    def test_no_text_capture_without_explicit_decoding(self):
        skip = {"tests", "frontend", "node_modules", ".claude", ".git", "venv", ".venv", "__pycache__", "library", "voice_engines"}
        problems = {}
        for root, dirs, files in os.walk(PROJECT_ROOT):
            dirs[:] = [d for d in dirs if d not in skip]
            for name in files:
                if name.endswith(".py"):
                    path = os.path.join(root, name)
                    found = _find_text_captures_missing_decoding(open(path, encoding="utf-8").read())
                    if found:
                        problems[os.path.relpath(path, PROJECT_ROOT)] = found
        assert problems == {}, f"subprocess text=True without encoding=/errors=: {problems}"

    def test_checker_catches_a_missing_encoding(self):
        bad = "import subprocess\nsubprocess.run(['x'], capture_output=True, text=True)\n"
        assert _find_text_captures_missing_decoding(bad) == [2]
        for fix in ("encoding='utf-8'", "errors='replace'"):
            assert _find_text_captures_missing_decoding(bad.replace("text=True", f"text=True, {fix}")) == []
        assert _find_text_captures_missing_decoding(bad.replace("text=True", "check=True")) == []


# A very large file costs a reader (and a small-context model, which opens it
# with `python tools/repo_map.py <module> --part N`) more than a split would, but
# a hard cap made splits that only moved code around. So this only warns.
SOFT_MODULE_BYTES = 64 * 1024


class TestModuleSize:
    def test_large_modules_are_reported_not_failed(self):
        import warnings
        skip = {"tests", "frontend", "node_modules", ".claude", ".git", "venv", ".venv", "__pycache__", "library", "voice_engines"}
        large = {}
        for root, dirs, files in os.walk(PROJECT_ROOT):
            dirs[:] = [d for d in dirs if d not in skip]
            for name in files:
                if name.endswith(".py") and not name.startswith("test_"):
                    path = os.path.join(root, name)
                    size = os.path.getsize(path)
                    if size > SOFT_MODULE_BYTES:
                        large[os.path.relpath(path, PROJECT_ROOT).replace(os.sep, "/")] = size
        if large:
            warnings.warn(f"Python modules over {SOFT_MODULE_BYTES} bytes: {large}")


# Long functions hide data-integrity bugs (the id-matching and field-ownership
# rules were each broken in one). New functions stay at or under the limit;
# the functions below were already over it, so their entry is the length in
# lines and may shrink but never grow. Retired when the dict is empty.
MAX_FUNCTION_LINES = 100
OVERLONG_FUNCTION_LINES: dict[str, int] = {
    "novel/reader.py::build_reader_html": 223,
    "whisper_transcribe.py::transcribe_for_timing": 175,
    "db/lines.py::save_lines": 104,
    "services/library_restore_service.py::restore_library_backup": 107,
    "upgrade_check.py::_check_in_work": 160,
    "sources/http.py::SourceClient.request": 151,
    "translate/translation_finish.py::finish_translation_run": 149,
    "services/benchmark_lab_service.py::_run_plan": 148,
    "services/page_server.py::translate_image": 148,
    "asr_backend.py::Qwen3ASRVadBackend.transcribe": 144,
    "services/workspace_job_service.py::run_translate_job": 119,
    "video_download.py::download": 138,
    "db/schema_system.py::_init_benchmark_lab_schema": 126,
    "jobs/job_launch.py::start_process_job": 114,
    "db/schema_system.py::_create_job_tables": 118,
    "segment_splitting.py::split_long_segments": 116,
    "db/schema.py::_create_library_tables": 115,
    "db/schema.py::_create_series_tables": 107,
    "scanlate/scanlate_lama.py::_build_lama_generator": 105,
    "services/title_restructure_service.py::_move_novel": 104,
    "sources/adapters/kuaikan.py::_decode_nuxt_state": 103,
}


class TestFunctionLength:
    @staticmethod
    def _function_lengths():
        skip = {"tests", "frontend", "node_modules", ".claude", ".git", "venv", ".venv", "__pycache__", "library", "voice_engines"}
        lengths = {}

        def visit(node, prefix, rel):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    name = prefix + child.name
                    lengths[f"{rel}::{name}"] = child.end_lineno - child.lineno + 1
                    visit(child, name + ".", rel)
                elif isinstance(child, ast.ClassDef):
                    visit(child, prefix + child.name + ".", rel)
                else:
                    visit(child, prefix, rel)

        for root, dirs, files in os.walk(PROJECT_ROOT):
            dirs[:] = [d for d in dirs if d not in skip]
            for name in files:
                if name.endswith(".py") and not name.startswith("test_"):
                    path = os.path.join(root, name)
                    with open(path, encoding="utf-8") as f:
                        tree = ast.parse(f.read())
                    visit(tree, "", os.path.relpath(path, PROJECT_ROOT).replace(os.sep, "/"))
        return lengths

    def test_no_new_function_over_the_limit(self):
        too_long = {q: n for q, n in self._function_lengths().items()
                    if n > MAX_FUNCTION_LINES and q not in OVERLONG_FUNCTION_LINES}
        assert too_long == {}, (
            f"functions over {MAX_FUNCTION_LINES} lines: {too_long}. Extract named steps; "
            "do not add them to OVERLONG_FUNCTION_LINES.")

    def test_listed_functions_never_grow(self):
        lengths = self._function_lengths()
        grown = {q: (limit, lengths[q]) for q, limit in OVERLONG_FUNCTION_LINES.items()
                 if lengths.get(q, 0) > limit}
        assert grown == {}, (
            f"listed long functions grew past their recorded length (limit, now): {grown}. "
            "Put the new code in a helper and do not raise the number in OVERLONG_FUNCTION_LINES.")

    def test_stale_entries_are_reported_not_failed(self):
        # A split PR must not need to edit the list, so entries that are
        # gone or back under the limit only warn; the next cleanup removes them.
        import warnings
        lengths = self._function_lengths()
        stale = sorted(q for q in OVERLONG_FUNCTION_LINES
                       if lengths.get(q, 0) <= MAX_FUNCTION_LINES)
        if stale:
            warnings.warn(f"remove from OVERLONG_FUNCTION_LINES (split or deleted): {stale}")


def _find_calls_missing_creationflags(source):
    """Line numbers of subprocess.run/Popen/check_output/check_call/call
    calls with no creationflags= (or **kwargs that may carry it)."""
    problems = []
    for call in ast.walk(ast.parse(source)):
        if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and call.func.attr in _SUBPROCESS_CALLS
                and isinstance(call.func.value, ast.Name) and call.func.value.id == "subprocess"):
            continue
        if not any(kw.arg in ("creationflags", None) for kw in call.keywords):
            problems.append(call.lineno)
    return problems


# Not the running app: installer, build and dev tooling, and Explorer (a GUI
# program, which opens no console).
_NO_WINDOW_SCAN_SKIP_PREFIXES = ("installer/", "tools/", "scripts/", "tests/", "android/smoke/")
_NO_WINDOW_SCAN_SKIP_FILES = {"run_tests.py", "lib/file_manager.py"}


class TestSubprocessNoWindow:
    """The app runs windowless on a desktop, so a console child started without
    CREATE_NO_WINDOW flashes a cmd window. Retired when every call goes through
    one runner that sets the flag."""

    def test_no_subprocess_call_without_creationflags(self):
        skip = {"tests", "frontend", "node_modules", ".claude", ".git", "venv", ".venv", "__pycache__", "library", "voice_engines"}
        problems = {}
        for root, dirs, files in os.walk(PROJECT_ROOT):
            dirs[:] = [d for d in dirs if d not in skip]
            for name in files:
                if not name.endswith(".py"):
                    continue
                path = os.path.join(root, name)
                rel = os.path.relpath(path, PROJECT_ROOT).replace(os.sep, "/")
                if rel.startswith(_NO_WINDOW_SCAN_SKIP_PREFIXES) or rel in _NO_WINDOW_SCAN_SKIP_FILES:
                    continue
                found = _find_calls_missing_creationflags(open(path, encoding="utf-8").read())
                if found:
                    problems[rel] = found
        assert problems == {}, f"subprocess calls without creationflags=NO_WINDOW (lib.no_window): {problems}"

    def test_checker_catches_a_missing_flag(self):
        bad = "import subprocess\nsubprocess.run(['x'])\n"
        assert _find_calls_missing_creationflags(bad) == [2]
        assert _find_calls_missing_creationflags(bad.replace("['x']", "['x'], creationflags=0")) == []
        assert _find_calls_missing_creationflags(bad.replace("['x']", "['x'], **kw")) == []


# ---------------------------------------------------------------------------
# Capturing subprocess calls go through lib.proc.
# ---------------------------------------------------------------------------

# subprocess.run(capture_output=True) / Popen(stdout=PIPE) kill only the
# child on a timeout, and on Windows wait for the pipe again with no limit,
# so a grandchild that holds it can hang the caller. Anything long-running
# whose output is read goes through lib.proc (own process group, tree
# kill on timeout or cancel, bounded drain). Dev tooling is not scanned;
# installer/ is, because service.py and launcher.py run on users' PCs.
# Retired when there are zero call sites outside lib/proc.py.
_CAPTURE_SCAN_SKIP = {"tests", "frontend", "node_modules", ".claude", ".git", "venv", ".venv",
                      "__pycache__", "scripts", "tools", "library", "voice_engines"}
# Build-time only: never shipped, run on the developer's machine.
_CAPTURE_SCAN_SKIP_FILES = {"installer/build_installer.py", "installer/smoke_child.py", "android/smoke/run_smoke.py"}
_SUBPROCESS_CALLS = {"run", "Popen", "check_output", "check_call", "call"}

# "path::function" -> why it may capture directly. Only short probes belong
# here; a long-running command uses lib.proc. The "pending" entries
# are known gaps with a timeout= but no tree kill; the list only shrinks
# (a stale entry fails the test below).
_CAPTURE_ALLOWED = {
    # Version and hardware probes, seconds long.
    "diagnostics.py::check_ffmpeg": "probe: ffmpeg -version",
    "diagnostics.py::_warn_deno_old": "probe: deno --version",
    "diagnostics_torch.py::nvidia_driver_info": "probe: nvidia-smi",
    "diagnostics_torch.py::compute_capabilities": "probe: nvidia-smi",
    "services/loaded_models_service.py::_gpu_from_nvidia_smi": "probe: nvidia-smi",
    "media_inspect.py::run_ffprobe": "probe: ffprobe",
    "raw_transcript.py::_git_commit": "probe: git rev-parse",
    "services/bug_report_service.py::_git_commit": "probe: git rev-parse",
    "services/line_provenance_service.py::software_version": "probe: git describe",
    "lib/proc_kill.py::kill_tree": "taskkill, 10 s",
    # sc / netsh / icacls calls, timeout= COMMAND_TIMEOUT (120 s); no grandchildren.
    "installer/service_control.py::__call__": "probe: sc/netsh, timeout=120",
    "installer/port_watchdog.py::_sc": "probe: sc query/stop/start, timeout=30",
    # pending: ffmpeg runs bounded by timeout= only.
    "audio_extract.py::_run_ffmpeg": "pending: ffmpeg",
    "voice/dub_narration.py::export_narration_m4b": "pending: ffmpeg",
    "image_ocr/hardsub_ocr.py::extract_frames": "pending: ffmpeg",
    "services/media_peaks_service.py::_decode": "pending: ffmpeg",
    "services/speech_coverage_service.py::_decode_chunk": "pending: ffmpeg",
    "video_export.py::render_preview_clip": "pending: ffmpeg",
    # pending: separate tree-killing runners that should move onto lib.proc.
    "services/lncrawl_service.py::_run_process": "pending: own runner",
}


_ALWAYS_CAPTURING = {"check_output", "getoutput", "getstatusoutput"}


# Allowed functions with more than one capturing call (default 1).
_CAPTURE_MAX_CALLS = {}


def _count_capturing_subprocess_calls(source):
    """{function name or "<module>": number of calls} for the functions (or "<module>") with a call that
    captures output: capture_output=<not False>, stdout=/stderr= (or a positional
    argument) holding PIPE anywhere in its value (so `STDOUT if x else PIPE`
    counts; -1, PIPE imported by name, or a variable bound to PIPE too),
    **kwargs that may carry one, check_output/getoutput/getstatusoutput,
    os.popen, and asyncio.create_subprocess_* with a pipe. Resolves
    `import subprocess as sp` and `from subprocess import run [as r]`."""
    tree = ast.parse(source)
    modules, funcs, pipes = set(), {}, set()
    async_modules, async_funcs, os_modules, popen_names = set(), {}, set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                bound = a.asname or a.name
                if a.name == "subprocess":
                    modules.add(bound)
                elif a.name == "asyncio":
                    async_modules.add(bound)
                elif a.name == "os":
                    os_modules.add(bound)
        elif isinstance(node, ast.ImportFrom) and node.module in (
                "subprocess", "asyncio", "asyncio.subprocess", "os"):
            for a in node.names:
                bound = a.asname or a.name
                if node.module == "subprocess" and a.name in _SUBPROCESS_CALLS | _ALWAYS_CAPTURING:
                    funcs[bound] = a.name
                elif node.module == "asyncio" and a.name.startswith("create_subprocess_"):
                    async_funcs[bound] = a.name
                elif node.module == "os" and a.name == "popen":
                    popen_names.add(bound)
                elif a.name == "PIPE":
                    pipes.add(bound)

    def has_pipe(value):
        for n in ast.walk(value):
            if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
                if isinstance(n.operand, ast.Constant) and n.operand.value == 1:
                    return True
            elif isinstance(n, ast.Name) and n.id in pipes:
                return True
            elif isinstance(n, ast.Attribute) and n.attr == "PIPE":
                return True
        return False

    # A pipe kept in a variable (file-wide, so a rename or a helper does not hide it);
    # two passes let `a = PIPE; b = a` resolve whatever the order.
    for _ in range(2):
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if has_pipe(node.value):
                    pipes |= {t.id for t in targets if isinstance(t, ast.Name)}

    def captures_kw(key, value):
        if key == "capture_output":
            return not (isinstance(value, ast.Constant) and value.value is False)
        return key in ("stdout", "stderr") and has_pipe(value)

    # Per function, the names holding a kwargs dict, and those that visibly carry a
    # capture; a **name that is not a dict built in the same function (a parameter,
    # a call result) is unknown and flagged.
    def kwargs_dicts(scope):
        dict_names, capturing = set(), set()
        for node in ast.walk(scope):
            if not isinstance(node, ast.Assign):
                continue
            for t in node.targets:
                if isinstance(t, ast.Name) and isinstance(node.value, (ast.Dict, ast.Call, ast.IfExp)):
                    dict_names.add(t.id)
                    # Both arms of `{...} if x else {...}` and any dict(...) call inside.
                    for n in ast.walk(node.value):
                        if isinstance(n, ast.Dict) and any(
                                isinstance(k, ast.Constant) and captures_kw(k.value, v)
                                for k, v in zip(n.keys, n.values)):
                            capturing.add(t.id)
                        if isinstance(n, ast.Call) and any(
                                kw.arg and captures_kw(kw.arg, kw.value) for kw in n.keywords):
                            capturing.add(t.id)
                elif (isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name)
                      and isinstance(t.slice, ast.Constant) and captures_kw(t.slice.value, node.value)):
                    capturing.add(t.value.id)
        return dict_names, capturing

    def called(call):
        f = call.func
        if isinstance(f, ast.Attribute):
            base = f.value
            while isinstance(base, ast.Attribute):   # asyncio.subprocess.create_subprocess_exec
                base = base.value
            if not isinstance(base, ast.Name):
                return None
            if base.id in modules and f.value is base:
                return f.attr
            if base.id in os_modules and f.attr == "popen":
                return "popen"
            if base.id in async_modules and f.attr.startswith("create_subprocess_"):
                return f.attr
        if isinstance(f, ast.Name):
            if f.id in popen_names:
                return "popen"
            return funcs.get(f.id) or async_funcs.get(f.id)
        return None

    def captures(name, call, dict_names, capturing_dicts):
        if name in _ALWAYS_CAPTURING or name == "popen":
            return True
        if any(has_pipe(a) for a in call.args[1:]):
            return True
        for kw in call.keywords:
            if kw.arg is None:
                v = kw.value
                if isinstance(v, ast.Name):
                    if v.id in capturing_dicts or v.id not in dict_names:
                        return True
                elif isinstance(v, ast.Dict):
                    if any(isinstance(k, ast.Constant) and captures_kw(k.value, x)
                           for k, x in zip(v.keys, v.values)):
                        return True
                else:
                    return True
            elif captures_kw(kw.arg, kw.value):
                return True
        return False

    found = collections.Counter()

    class Visitor(ast.NodeVisitor):
        def __init__(self):
            self.stack = []
            self.dicts = [kwargs_dicts(tree)]

        def visit_FunctionDef(self, node):
            self.stack.append(node.name)
            self.dicts.append(kwargs_dicts(node))
            self.generic_visit(node)
            self.dicts.pop()
            self.stack.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Call(self, call):
            name = called(call)
            if name and (name in _SUBPROCESS_CALLS | _ALWAYS_CAPTURING | {"popen"}
                         or name.startswith("create_subprocess_")) and captures(name, call, *self.dicts[-1]):
                found[self.stack[-1] if self.stack else "<module>"] += 1
            self.generic_visit(call)

    Visitor().visit(tree)
    return found


def _find_capturing_subprocess_calls(source):
    return set(_count_capturing_subprocess_calls(source))


class TestCapturingSubprocessCallsUseTheRunner:
    """Retired by a subprocess wrapper that structurally cannot be bypassed (every
    call site imports it and the raw module is not importable outside lib/proc.py);
    until then this scan is the only thing that stops a new capture."""

    @staticmethod
    def _scan():
        found = collections.Counter()
        for root, dirs, files in os.walk(PROJECT_ROOT):
            dirs[:] = [d for d in dirs if d not in _CAPTURE_SCAN_SKIP]
            for name in files:
                rel = os.path.relpath(os.path.join(root, name), PROJECT_ROOT).replace(os.sep, "/")
                if (not name.endswith(".py") or name.startswith("test_") or rel == "lib/proc.py"
                        or rel in _CAPTURE_SCAN_SKIP_FILES):
                    continue
                with open(os.path.join(root, name), encoding="utf-8") as f:
                    for fn, n in _count_capturing_subprocess_calls(f.read()).items():
                        found[f"{rel}::{fn}"] = n
        return found

    def test_only_allow_listed_probes_capture_output_directly(self):
        # Counted per function so a second capture inside an allowed one is caught.
        new = sorted(k for k, n in self._scan().items()
                     if k not in _CAPTURE_ALLOWED or n > _CAPTURE_MAX_CALLS.get(k, 1))
        assert new == [], (
            f"subprocess call capturing output outside lib.proc: {new}. A command that can run "
            "for more than a few seconds uses lib.proc.run_captured / stream_tree "
            "(tree kill on timeout and cancel, bounded drain); a short probe is added to "
            "_CAPTURE_ALLOWED with its reason.")

    def test_allow_list_has_no_stale_entries(self):
        stale = sorted(set(_CAPTURE_ALLOWED) - set(self._scan()))
        assert stale == [], f"remove from _CAPTURE_ALLOWED (moved to the runner or deleted): {stale}"

    def test_checker_finds_each_capturing_form(self):
        src = ("import subprocess\nimport subprocess as sp\n"
               "from subprocess import run, PIPE, Popen as P\n"
               "def a():\n    subprocess.run(['x'], capture_output=True)\n"
               "def b():\n    subprocess.Popen(['x'], stdout=subprocess.PIPE)\n"
               "def c():\n    subprocess.check_output(['x'], timeout=5)\n"
               "def d():\n    subprocess.run(['x'], capture_output=False)\n"
               "def e():\n    subprocess.run(['x'], stdout=subprocess.DEVNULL)\n"
               "def f():\n    run(['x'], stdout=PIPE)\n"
               "def g():\n    sp.run(['x'], stderr=sp.PIPE)\n"
               "def h():\n    P(['x'], stdout=-1)\n"
               "def i():\n    subprocess.getoutput('x')\n"
               "def j():\n    run(['x'])\n"
               "subprocess.run(['x'], capture_output=True)\n")
        assert _find_capturing_subprocess_calls(src) == {
            "a", "b", "c", "f", "g", "h", "i", "<module>"}

    def test_checker_finds_indirect_pipes(self):
        src = ("import asyncio, os, subprocess\n"
               "from asyncio import create_subprocess_shell as shell\n"
               "def a(x):\n    subprocess.run(['x'], stderr=subprocess.STDOUT if x else subprocess.PIPE)\n"
               "def b():\n    p = subprocess.PIPE\n    subprocess.Popen(['x'], stdout=p)\n"
               "def c(**kw):\n    subprocess.run(['x'], **kw)\n"
               "def d():\n    kw = {'stdout': subprocess.PIPE}\n    subprocess.run(['x'], **kw)\n"
               "def e():\n    kw = {}\n    kw['stderr'] = -1\n    subprocess.run(['x'], **kw)\n"
               "async def f():\n    await asyncio.create_subprocess_exec('x', stdout=asyncio.subprocess.PIPE)\n"
               "async def g():\n    await shell('x', stdout=-1)\n"
               "def h():\n    os.popen('x')\n"
               "def i():\n    subprocess.Popen(['x'], -1, None, None, subprocess.PIPE)\n"
               "def ok1():\n    kw = {'cwd': '.'}\n    subprocess.run(['x'], **kw)\n"
               "async def ok2():\n    await asyncio.create_subprocess_exec('x')\n"
               "def ok3(log):\n    subprocess.Popen(['x'], stdout=log, stderr=subprocess.STDOUT)\n")
        assert _find_capturing_subprocess_calls(src) == {
            "a", "b", "c", "d", "e", "f", "g", "h", "i"}


_JOB_STARTERS = ("start_job", "start_process_job")


def _job_starts_missing_line_fields(source):
    """Lines of job_launch.start_job / start_process_job calls with no
    line_fields= keyword: through the module (`job_launch.start_job`, any
    alias) or a name imported from jobs.job_launch."""
    tree = ast.parse(source)
    modules, names = set(), {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "jobs":
            modules |= {a.asname or a.name for a in node.names if a.name == "job_launch"}
        elif isinstance(node, ast.ImportFrom) and node.module == "jobs.job_launch":
            names.update({a.asname or a.name: a.name for a in node.names if a.name in _JOB_STARTERS})
        elif isinstance(node, ast.Import):
            modules |= {a.asname for a in node.names if a.name == "jobs.job_launch" and a.asname}
    missing = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        is_start = ((isinstance(fn, ast.Attribute) and fn.attr in _JOB_STARTERS
                     and isinstance(fn.value, ast.Name) and fn.value.id in modules)
                    or (isinstance(fn, ast.Name) and fn.id in names))
        if is_start and not any(kw.arg == "line_fields" for kw in node.keywords):
            missing.append(node.lineno)
    return missing


class TestJobsDeclareTheirLineFields:
    """Every job start names the line columns the job writes, so
    db.job_line_fields can refuse the rest. A start without one runs
    unchecked. Retired once line_fields is a required keyword of
    start_job and start_process_job, which needs every test's direct start
    and fake starter to pass one too."""

    def test_every_job_start_declares_line_fields(self):
        problems, checked = {}, 0
        for f in _project_py_files():
            with open(f, encoding="utf-8") as fh:
                source = fh.read()
            if "job_launch" not in source:
                continue
            checked += source.count("start_job(") + source.count("start_process_job(")
            bad = _job_starts_missing_line_fields(source)
            if bad:
                problems[os.path.relpath(f, PROJECT_ROOT)] = bad
        assert checked >= 50, "the checker no longer sees the services' job starts"
        assert problems == {}, (
            f"job start(s) with no line_fields=: {problems}. Pass the line columns the job "
            "writes, () for none, or db.FULL_SYNC for a job that replaces a title's lines.")

    def test_checker_finds_each_starting_form(self):
        src = ("from jobs import job_launch\nfrom jobs import job_launch as jl\n"
               "from jobs.job_launch import start_job, start_process_job as spj\n"
               "job_launch.start_job('a', f)\n"
               "jl.start_process_job('b', f, line_fields=())\n"
               "start_job('c', f)\n"
               "spj('d', f, args=())\n"
               "other.start_job('e', f)\n")
        assert _job_starts_missing_line_fields(src) == [4, 6, 7]


class TestFrontendNeverSetsRawHtml:
    """The household listener's CSP allows scripts only from the app's own
    files, which closes the inline-script route for an injected string, but
    markup the React client inserts raw would still run event handlers and
    read the CSRF cookie (api/auth.set_csrf_cookie: readable by design, for
    the double submit). So no component may use dangerouslySetInnerHTML or
    innerHTML; text goes through React, and a document the server builds
    (the Reader page) is an iframe src. Retire this test if the frontend
    gains a sanitiser whose output is the only thing ever inserted raw."""

    FORBIDDEN = ("dangerouslySetInnerHTML", ".innerHTML", "outerHTML", "insertAdjacentHTML")

    def test_no_raw_html_insertion_in_frontend_src(self):
        src = os.path.join(PROJECT_ROOT, "frontend", "src")
        if not os.path.isdir(src):
            pytest.skip("no frontend checkout")
        hits = {}
        for root, _dirs, files in os.walk(src):
            for name in files:
                if not name.endswith((".ts", ".tsx")) or ".test." in name:
                    continue
                path = os.path.join(root, name)
                with open(path, encoding="utf-8") as f:
                    for lineno, line in enumerate(f, 1):
                        if any(token in line for token in self.FORBIDDEN):
                            hits.setdefault(os.path.relpath(path, PROJECT_ROOT), []).append(lineno)
        assert hits == {}, f"raw HTML insertion in the frontend: {hits}"
