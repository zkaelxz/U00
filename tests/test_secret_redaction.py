"""B-26: every provider key format the app resolves is redacted by both
shared.redact_secrets and diagnostics_report.redact_for_support."""
import time

import pytest

import diagnostics_report
from engine_backends import shared

SECRETS = {
    "hf": "hf_" + "aB3dE5gH7jK9mN1pQ3sT5vX7zA9cE1gI3k",
    "groq": "gsk_" + "Ab12Cd34Ef56Gh78Ij90Kl12Mn34Op56Qr78St90Uv12Wx34Yz56",
    "deepl_free": "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b:fx",
    "gemini": "AIzaSyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q",
    "openai": "sk-" + "Ab12Cd34Ef56Gh78Ij90Kl12",
    "openai_proj": "sk-proj-" + "Ab12Cd34Ef56Gh78Ij90Kl12_x-y",
    "anthropic": "sk-ant-api03-" + "Ab12Cd34Ef56Gh78Ij90Kl12",
    "jellyfin_header": 'Token="' + "0123456789abcdef0123456789abcdef" + '"',
    "jellyfin_single_quoted": "Token='" + "0123456789abcdef0123456789abcdef" + "'",
    "jellyfin_unquoted": "Token=" + "0123456789abcdef0123456789abcdef",
    "long_prefixed_token": "google_oauth_refresh_access_token=" + "0123456789abcdef0123456789abcdef",
    "long_prefixed_json": '"my-long-prefixed-client-secret": "' + "0123456789abcdef0123456789abcdef" + '"',
    "refresh_token_assign": "refresh_token=" + "0123456789abcdef0123456789abcdef",
    "json_token": '"token":"' + "0123456789abcdef0123456789abcdef" + '"',
    "dict_repr_token": "'access_token': '" + "0123456789abcdef0123456789abcdef" + "'",
    "x_api_key_text": "X-Api-Key: " + "0123456789abcdef0123456789abcdef",
    "apikey_param": "?apikey=" + "0123456789abcdef0123456789abcdef",
    "api_hyphen_key_param": "&api-key=" + "0123456789abcdef0123456789abcdef",
    "apikey_assign": "apikey=" + "0123456789abcdef0123456789abcdef",
    "api_key_param": "?api_key=" + "0123456789abcdef0123456789abcdef",
    "token_param": "&access_token=" + "0123456789abcdef0123456789abcdef",
}

REDACTORS = [shared.redact_secrets, diagnostics_report.redact_for_support]


@pytest.mark.parametrize("redactor", REDACTORS)
@pytest.mark.parametrize("name", sorted(SECRETS))
def test_secret_redacted(redactor, name):
    out = redactor(f"request failed with token {SECRETS[name]} (401)")
    assert SECRETS[name] not in out
    assert "[REDACTED]" in out
    assert "request failed with token" in out


@pytest.mark.parametrize("redactor", REDACTORS)
def test_deepl_pro_key_after_auth_header_redacted(redactor):
    key = "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"
    out = redactor(f"header DeepL-Auth-Key {key} rejected")
    assert key not in out


@pytest.mark.parametrize("redactor", REDACTORS)
@pytest.mark.parametrize("text", [
    "loaded hf_model from cache",
    "hf_hub_download failed for pyannote",
    "gsk_short and sk-short",
    "job 0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b finished",
    "the Groq engine and the DeepL engine",
    "invalid token: expired",
    "api key rejected by the server",
])
def test_ordinary_text_untouched(redactor, text):
    assert redactor(text) == text


def test_signed_url_and_bare_signature_params_are_stripped_for_support():
    text = diagnostics_report.redact_for_support(
        "GET https://cdn.example.com/a/b?token=abc&sig=xyz failed; X-Amz-Signature=deadbeef "
        "access_token=tok1 sig=s2")
    for leaked in ("abc", "xyz", "deadbeef", "tok1", "s2", "?"):
        assert leaked not in text
    assert "https://cdn.example.com/a/b failed" in text


@pytest.mark.parametrize("text", [
    "GET https://api.example.com/v1?key=AIzaSyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q failed",
    "Authorization: Bearer abcdefghij0123456789 rejected",
    "sk-" + "Ab12Cd34Ef56Gh78Ij90Kl12" + " in the body",
])
def test_fetch_and_adaptive_modules_use_the_shared_redactor(text):
    from services import safe_fetch
    from sources import adaptive
    expected = shared.redact_secrets(text)
    assert expected != text
    assert safe_fetch.redact_secrets(text) == expected
    assert adaptive.redact_secrets(text) == expected


@pytest.mark.parametrize("redactor", REDACTORS)
def test_an_unclosed_quote_does_not_hide_the_rest_of_the_message(redactor):
    out = redactor('auth failed Token="0123456789abcdef0123456789abcdef then retry in 5 s')
    assert "0123456789abcdef0123456789abcdef" not in out
    assert out.endswith("then retry in 5 s")


@pytest.mark.parametrize("text", ["max_tokens=4096 exceeded", "token=5 is too small"])
def test_short_or_unrelated_token_params_are_left_readable(text):
    # redact_for_support scrubs every credential-looking param on purpose, so only the shared redactor is held to this.
    assert shared.redact_secrets(text) == text


@pytest.mark.parametrize("redactor", REDACTORS)
@pytest.mark.parametrize("filler", ["a-", "a_", 'x"a-', "a-" * 3 + "token=", 'a-"', "a_token_",
                                    "cookie:", "set-cookie:", "x-a-key:", "a_password=", '"a_pwd":'])
def test_a_long_run_of_prefix_like_text_is_redacted_in_linear_time(redactor, filler):
    import time
    text = filler * (100_000 // len(filler))
    started = time.perf_counter()
    redactor(text)
    # Unbounded prefix repeats backtracked quadratically (20 KB took ~5 s); a linear pass takes milliseconds.
    assert time.perf_counter() - started < 1.0


def test_a_long_run_of_token_words_is_redacted_in_linear_time_by_the_shared_redactor():
    import time
    text = "token-" * 6_000
    started = time.perf_counter()
    shared.redact_secrets(text)
    assert time.perf_counter() - started < 1.0


@pytest.mark.parametrize("redactor", REDACTORS)
@pytest.mark.parametrize("text,leaked", [
    ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA"),
    ("sent Bearer abcdefghij0123456789xyz and failed", "abcdefghij0123456789xyz"),
    ("Cookie: sid=abc123def; theme=dark", "abc123def"),
    ("Set-Cookie: session=abcdef123; Path=/; HttpOnly", "abcdef123"),
    ("X-Auth-Token: abcdefghijkl", "abcdefghijkl"),
    ("X-Service-Key: abcdefghijkl", "abcdefghijkl"),
    ("Api-Key: abcdefghijkl", "abcdefghijkl"),
    ("form: user=bob&password=hunter22&x=1", "hunter22"),
    ("passwd=hunter2", "hunter2"),
    ("pwd=hunter2", "hunter2"),
    ('{"password": "hunter two"}', "hunter two"),
    ("{'passwd': 'hunter2'}", "hunter2"),
    ('{"api_key": "abc"}', "abc"),
    ("GET https://alex:s3cret@host.example/path failed", "s3cret"),
])
def test_more_secret_shapes_redacted(redactor, text, leaked):
    out = redactor(text)
    assert leaked not in out


def test_url_credentials_keep_scheme_and_host():
    out = shared.redact_secrets("GET https://alex:s3cret@host.example/path failed")
    assert out == "GET https://***@host.example/path failed"


@pytest.mark.parametrize("redactor", REDACTORS)
@pytest.mark.parametrize("text", [
    "password reset failed",
    "password: required",
    "Basic information missing",
    "Bearer token missing",
    "Authorization header was absent",
    "cookie: jar",
    "the cookie banner failed",
    "X-Request-Id: abcdefghijkl",
    "the token expired and the key was rotated",
])
def test_ordinary_prose_untouched_more(redactor, text):
    assert redactor(text) == text


@pytest.mark.parametrize("redactor", REDACTORS)
def test_base64_bearer_after_authorization_header_is_fully_redacted(redactor):
    out = redactor("Authorization: Bearer abcdefghijkl+mnop/qrst== rejected")
    assert "mnop" not in out and "qrst" not in out


def test_unclosed_quoted_password_value_stops_at_the_line_end():
    out = shared.redact_secrets('{"password": "hunter2\nnext line stays')
    assert "hunter2" not in out
    assert "next line stays" in out


QUERY_NAMES = ["token", "access_token", "auth_key", "key", "api_key", "apikey", "secret",
               "sign", "sig", "sid", "uid", "session", "X-Amz-Signature", "x-auth-token"]


@pytest.mark.parametrize("sep", ["?", "&", "#", ";"])
@pytest.mark.parametrize("name", QUERY_NAMES)
def test_url_scrub_keeps_the_prose_after_a_query_value(name, sep):
    url = f"https://x.invalid/p{sep}{name}="
    assert (shared.scrub_url_credentials(url + "abcdefgh123，今天更新！")
            == url + "[REDACTED]，今天更新！")


@pytest.mark.parametrize("tail", ["。下一话", "、其他", "」と言った", "）。", "！！新章", "”他说", "……待续"])
def test_url_scrub_stops_at_cjk_punctuation(tail):
    assert (shared.scrub_url_credentials("?token=abcdefgh123" + tail)
            == "?token=[REDACTED]" + tail)


# Punctuation with ASCII right after it can be part of the value, and non-ASCII
# letters always are.
@pytest.mark.parametrize("value", ["abc，def123", "abc！！x9", "abc。-_~", "密码abc", "abc?d=e", "abc;def"])
def test_url_scrub_still_blanks_the_whole_value(value):
    assert shared.scrub_url_credentials(f"?token={value}&page=2") == "?token=[REDACTED]&page=2"


# The kept tail is still scanned.
@pytest.mark.parametrize("tail", ["，内容token=abcdefgh123", "，内容password=hunter2",
                                  "，见?key=abcdefgh123", "，见;sig=abcdefgh123"])
def test_url_scrub_redacts_a_credential_in_the_kept_tail(tail):
    out = shared.scrub_url_credentials("?key=first12345" + tail)
    assert "abcdefgh123" not in out and "hunter2" not in out and "first12345" not in out


def test_url_scrub_finds_a_credential_inside_an_ordinary_value():
    assert shared.scrub_url_credentials("?a=b?token=abc") == "?a=b?token=[REDACTED]"
    assert shared.scrub_url_credentials("?page=1;sid=abc") == "?page=1;sid=[REDACTED]"


@pytest.mark.parametrize("unit", ["key", "token", "-secret", "sign."])
def test_url_scrub_is_linear_on_a_long_parameter_name(unit):
    text = "?" + unit * (60_000 // len(unit))
    started = time.perf_counter()
    assert shared.scrub_url_credentials(text) == text
    # The backtracking pattern took seconds here.
    assert time.perf_counter() - started < 1.0


# Only a trailing run with no ASCII is prose: a later credential in the same run
# has no word boundary or "?" for the other rules to find it by.
@pytest.mark.parametrize("tail", [
    "，密钥sk-Ab12Cd34Ef56Gh78Ij90Kl12", "，内容api_key=Zz99Yy88Xx77", "，签名sign=Zz99Yy88Xx77",
    "，令牌：Zz99Yy88Xx77", "，见/priv/abcdefghijklmnopZz99Yy88Xx77，谢谢",
])
def test_url_scrub_blanks_ascii_later_in_the_same_run(tail):
    out = shared.scrub_url_credentials("?token=abcdefgh123" + tail)
    assert "Ab12Cd34" not in out and "Zz99Yy88" not in out


# A "[REDACTED]" already in the text does not shield what follows it.
@pytest.mark.parametrize("text", [
    "api_key: [REDACTED]，备用Zz99Yy88Xx77",
    "api_key=[REDACTED]，密钥sk-Zz99Yy88Xx77Ww66",
    '{"password": "[REDACTED]， Zz99Yy88 two"}',
    "{'token': '[REDACTED]，Zz99Yy88'}",
    "?key=[REDACTED]，#Zz99Yy88Xx77",
    "token=[REDACTED]，内容<Zz99Yy88Xx77",
])
def test_an_existing_marker_does_not_shield_a_credential(text):
    assert "Zz99Yy88" not in shared.redact_secrets(text)


@pytest.mark.parametrize("unit", ["，今", "，", "a，"])
def test_url_scrub_is_linear_on_a_long_value(unit):
    started = time.perf_counter()
    shared.scrub_url_credentials("?key=" + unit * (60_000 // len(unit)) + "x")
    shared.scrub_url_credentials(";key=，今" * 8_000)
    assert time.perf_counter() - started < 1.0
