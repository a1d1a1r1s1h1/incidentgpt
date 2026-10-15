"""The console's login logic: credentials, signed sessions, safe redirects.

Pure functions only -- the HTTP behaviour is covered in test_login_gate.py.
Everything reads its configuration from an explicit `env` mapping so no
test depends on, or leaks into, the real process environment.
"""
import pytest
from incidentgpt.api import auth

GOOD = {
    "INCIDENTGPT_OPERATOR_USER": "operator",
    "INCIDENTGPT_OPERATOR_PASSWORD": "correct-horse-battery",
    "INCIDENTGPT_SESSION_SECRET": "0123456789abcdef-secret",
}


# --- configuration is fail-closed ------------------------------------


def test_a_complete_configuration_is_configured():
    assert auth.configured(GOOD)


@pytest.mark.parametrize(
    "missing",
    ["INCIDENTGPT_OPERATOR_USER", "INCIDENTGPT_OPERATOR_PASSWORD", "INCIDENTGPT_SESSION_SECRET"],
)
def test_any_missing_setting_means_not_configured(missing):
    env = {k: v for k, v in GOOD.items() if k != missing}
    assert not auth.configured(env)


def test_a_blank_setting_means_not_configured():
    assert not auth.configured({**GOOD, "INCIDENTGPT_OPERATOR_PASSWORD": ""})


def test_a_short_session_secret_means_not_configured():
    assert not auth.configured({**GOOD, "INCIDENTGPT_SESSION_SECRET": "short"})


# --- credentials ------------------------------------------------------


def test_the_right_credentials_are_accepted():
    assert auth.check_credentials("operator", "correct-horse-battery", GOOD)


def test_a_wrong_password_is_rejected():
    assert not auth.check_credentials("operator", "wrong", GOOD)


def test_a_wrong_username_is_rejected():
    assert not auth.check_credentials("someone", "correct-horse-battery", GOOD)


def test_nothing_is_accepted_when_not_configured():
    assert not auth.check_credentials("operator", "correct-horse-battery", {})
    assert not auth.check_credentials("", "", {})


def test_empty_credentials_are_never_accepted_even_if_configured_blank():
    # A blank configured password must not let a blank submission in.
    assert not auth.check_credentials("", "", {**GOOD, "INCIDENTGPT_OPERATOR_USER": ""})


# --- sessions ---------------------------------------------------------


def test_an_issued_session_verifies_to_its_username():
    token = auth.issue_session("operator", now=1_000, env=GOOD)
    assert auth.verify_session(token, now=1_001, env=GOOD) == "operator"


def test_a_session_expires():
    token = auth.issue_session("operator", now=1_000, ttl=60, env=GOOD)
    assert auth.verify_session(token, now=1_059, env=GOOD) == "operator"
    assert auth.verify_session(token, now=1_060, env=GOOD) is None


def test_a_tampered_signature_is_rejected():
    token = auth.issue_session("operator", now=1_000, env=GOOD)
    payload, signature = token.split(".")
    flipped = ("0" if signature[0] != "0" else "1") + signature[1:]
    assert auth.verify_session(f"{payload}.{flipped}", now=1_001, env=GOOD) is None


def test_a_tampered_payload_is_rejected():
    forged = auth.issue_session("someone-else", now=1_000, env=GOOD)
    real = auth.issue_session("operator", now=1_000, env=GOOD)
    # Pair one token's payload with the other's signature.
    assert auth.verify_session(forged.split(".")[0] + "." + real.split(".")[1], now=1_001, env=GOOD) is None


def test_a_session_signed_with_another_secret_is_rejected():
    token = auth.issue_session("operator", now=1_000, env=GOOD)
    other = {**GOOD, "INCIDENTGPT_SESSION_SECRET": "a-completely-different-secret"}
    assert auth.verify_session(token, now=1_001, env=other) is None


@pytest.mark.parametrize("junk", [None, "", "abc", "a.b", "....", "not base64!.deadbeef"])
def test_garbage_tokens_are_rejected_not_raised(junk):
    assert auth.verify_session(junk, now=1_000, env=GOOD) is None


def test_no_session_verifies_when_not_configured():
    token = auth.issue_session("operator", now=1_000, env=GOOD)
    assert auth.verify_session(token, now=1_001, env={}) is None


def test_issuing_a_session_when_not_configured_raises():
    with pytest.raises(RuntimeError):
        auth.issue_session("operator", now=1_000, env={})


# --- where a login may send you afterwards ---------------------------


@pytest.mark.parametrize(
    "value",
    ["/ui", "/ui/incidents/abc-123", "/ui/incidents/abc/workspace", "/ui?limit=5", "/"],
)
def test_local_paths_are_allowed(value):
    assert auth.safe_next(value) == value


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "//evil.example",
        "https://evil.example",
        "http://evil.example/ui",
        "/\\evil.example",
        "javascript:alert(1)",
        "ui",
        "/login",
        "/login?next=/ui",
        "/ui\r\nSet-Cookie: x=y",
    ],
)
def test_anything_that_could_leave_the_site_goes_home(value):
    assert auth.safe_next(value) == "/"
