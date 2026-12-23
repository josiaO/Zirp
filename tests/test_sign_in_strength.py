"""Second factor, forced password change, and the password rule."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from sqlalchemy import select

from app.config import settings
from app.infrastructure.secrets import MemorySecretStore, set_secret_store
from app.models import AuditLog, AuthSession, User, UserRecoveryCode, UserSecondFactor
from app.services import bootstrap, login_throttle, passwords, second_factor, step_up
from tests.step_up_help import confirmed
from tests.test_runtime_settings import site  # noqa: F401  (fixture)

NEW = "violet-Tractor-81"


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    set_secret_store(MemorySecretStore())
    login_throttle.reset()
    step_up.reset()
    monkeypatch.setattr(settings, "bootstrap_password", "")
    monkeypatch.setattr(bootstrap, "bootstrap_password_path", lambda: tmp_path / "bootstrap_password.txt")
    yield
    set_secret_store(None)
    login_throttle.reset()
    step_up.reset()


def session():
    import app.db

    return app.db.SessionLocal()


def login(client, password="correct-horse", username="admin", **more):
    return client.post("/auth/login", json={"username": username, "password": password, **more})


def bearer(reply):
    assert reply.status_code == 200, reply.text
    return {"Authorization": f"Bearer {reply.json()['token']}"}


@pytest.fixture()
def clock(monkeypatch):
    now = {"t": 1_800_000_000.0}
    monkeypatch.setattr(second_factor.time, "time", lambda: now["t"])
    return now


def turn_on(client, headers, clock):
    started = client.post("/auth/second-factor/start", headers=headers).json()
    done = client.post("/auth/second-factor/enable", headers=headers,
                       json={"code": second_factor.code_at(started["secret"], clock["t"])})
    assert done.status_code == 200, done.text
    clock["t"] += 30
    return started["secret"], done.json()["recovery_codes"]


# ---- the password rule

@pytest.mark.parametrize("password", [
    "short-one", "password123", "P@ssw0rd2026!", "Welcome12345", "qwertyuiop", "1234567890", "0712345678",
    "aaaaaaaaaaaa", "abababababab", "passwordpassword", "Zirp2026!!!!", "smartpark-2026", "Karibu12345", "neema.moshi99",
])
def test_weak_passwords_are_refused(password):
    assert passwords.problem(password, username="neema.moshi")


@pytest.mark.parametrize("password", [NEW, "correct-horse", "three small boats", "mvua kubwa jana"])
def test_ordinary_long_passwords_are_accepted(password):
    assert passwords.problem(password, username="neema.moshi") == ""


def test_the_rule_applies_when_people_are_added_and_changed(site):
    client, headers = site
    weak = {"username": "neema", "password": "neema-2026-x", "roles": ["Operator"]}
    reply = client.post("/users", headers=headers, json=weak)
    assert reply.status_code == 400 and "user name" in reply.json()["detail"]
    made = client.post("/users", headers=headers, json={**weak, "password": NEW}).json()
    reply = client.patch(f"/users/{made['id']}", headers=headers, json={"password": "password123"})
    assert reply.status_code == 400
    assert login(client, NEW, "neema").status_code == 200


# ---- the forced change

def test_a_password_set_by_an_administrator_works_once(site):
    client, headers = site
    made = client.post("/users", headers=headers, json={"username": "neema", "password": NEW, "roles": ["Admin"]}).json()
    assert client.patch(f"/users/{made['id']}", headers=headers, json={"password": "given-by-boss-7"}).status_code == 200
    reply = login(client, "given-by-boss-7", "neema")
    assert reply.json()["must_change_password"] is True
    mine = bearer(reply)
    for method, path in (("get", "/users"), ("get", "/dashboard"), ("post", "/auth/media-token"), ("post", "/auth/confirm")):
        refused = getattr(client, method)(path, headers=mine)
        assert refused.status_code == 403 and refused.json()["detail"]["code"] == "password_change_required", path
    assert client.get("/auth/me", headers=mine).json()["must_change_password"] is True

    def change(current, new):
        return client.post("/auth/password", headers=mine, json={"current": current, "new": new})

    assert change("wrong-current", NEW).json()["detail"]["code"] == "wrong_current_password"
    assert change("given-by-boss-7", "given-by-boss-7").status_code == 400
    assert change("given-by-boss-7", "password123").status_code == 400
    other = bearer(login(client, "given-by-boss-7", "neema"))
    assert change("given-by-boss-7", "purple-Lantern-4").status_code == 200
    assert client.get("/users", headers=mine).status_code == 200          # this sign-in goes on
    assert client.get("/auth/me", headers=other).status_code == 401       # the others end
    assert login(client, "given-by-boss-7", "neema").status_code == 401
    with session() as db:
        rows = db.scalars(select(AuditLog).where(AuditLog.action == "auth.password_changed")).all()
        assert len(rows) == 1 and "Lantern" not in rows[0].detail


def test_changing_your_own_password_on_the_users_page_is_not_a_reset(site):
    client, headers = site
    me = client.get("/auth/me", headers=headers).json()
    assert client.patch(f"/users/{me['id']}", headers=headers, json={"password": NEW}).status_code == 200
    assert login(client, NEW).json()["must_change_password"] is False


def test_the_first_run_password_must_be_changed_also_on_an_updated_site(site):
    client, _ = site
    bootstrap.bootstrap_password_path().write_text("correct-horse\n", encoding="utf-8")
    reply = login(client)
    assert reply.json()["must_change_password"] is True
    assert client.post("/auth/password", headers=bearer(reply), json={"current": "correct-horse", "new": NEW}).status_code == 200
    assert not bootstrap.bootstrap_password_path().exists()               # it opens nothing any more
    assert login(client, NEW).json()["must_change_password"] is False
    client.get("/auth/setup")
    assert not bootstrap.bootstrap_password_path().exists()               # and is not made up again


def test_reset_admin_ends_sign_ins_and_needs_a_change(site):
    client, headers = site
    with session() as db:
        assert bootstrap.reset_bootstrap_admin(db) == "reset"
    assert client.get("/auth/me", headers=headers).status_code == 401
    assert login(client, bootstrap.effective_bootstrap_password()).json()["must_change_password"] is True


def test_wrong_current_passwords_are_limited(site):
    client, headers = site
    codes = [client.post("/auth/password", headers=headers, json={"current": "no", "new": NEW}).status_code for _ in range(7)]
    assert codes[0] == 403 and codes[-1] == 429


# ---- the second factor

def test_codes_match_the_published_example():
    # RFC 6238 appendix B (SHA-1), last six digits.
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert second_factor.code_at(secret, 59) == "287082"
    assert second_factor.code_at(secret, 1111111109) == "081804"


def test_enrol_and_sign_in(site, clock):
    client, headers = site
    assert client.get("/auth/second-factor", headers=headers).json()["enabled"] is False
    started = client.post("/auth/second-factor/start", headers=headers).json()
    assert started["uri"].startswith("otpauth://totp/") and started["qr_png"]
    assert login(client).status_code == 200                               # nothing changes until a code was typed
    assert client.post("/auth/second-factor/enable", headers=headers, json={"code": "000000"}).status_code == 403
    secret, codes = turn_on(client, headers, clock)
    assert len(codes) == second_factor.RECOVERY_CODES == len(set(codes))

    asked = login(client)
    assert asked.status_code == 401 and asked.json()["detail"]["code"] == "second_factor_required"
    good = second_factor.code_at(secret, clock["t"])
    assert login(client, "wrong-password", code=good).json()["detail"] == "Invalid username or password"
    assert login(client, code=f"{good[:3]} {good[3:]}").status_code == 200
    assert login(client, code=good).status_code == 401                    # each code works once
    clock["t"] += 30
    assert login(client, code=second_factor.code_at(secret, clock["t"] - 30)).status_code == 401
    clock["t"] += 30
    assert login(client, code=second_factor.code_at(secret, clock["t"] - 30)).status_code == 200   # a slow phone
    form = {"username": "admin", "password": "correct-horse"}
    assert client.post("/auth/token", data=form).status_code == 401       # no way round it


def test_secrets_stay_out_of_the_database_and_the_audit_log(site, clock):
    client, headers = site
    secret, codes = turn_on(client, headers, clock)
    with session() as db:
        stored = [row.code_hash for row in db.scalars(select(UserRecoveryCode))]
        text = " ".join(stored + [row.detail for row in db.scalars(select(AuditLog))])
        assert db.scalar(select(UserSecondFactor)).enabled_at is not None
    assert secret not in text and not any(code in text for code in codes)


def test_turning_it_on_ends_other_sign_ins(site, clock):
    client, headers = site
    other = bearer(login(client))
    turn_on(client, headers, clock)
    assert client.get("/auth/me", headers=other).status_code == 401
    assert client.get("/auth/me", headers=headers).status_code == 200


def test_a_recovery_code_works_once(site, clock):
    client, headers = site
    _secret, codes = turn_on(client, headers, clock)
    assert login(client, code=codes[0].upper().replace("-", " ")).status_code == 200
    assert login(client, code=codes[0]).status_code == 401
    assert client.get("/auth/second-factor", headers=headers).json()["recovery_left"] == len(codes) - 1


def test_recovery_codes_still_work_when_the_stored_secret_is_lost(site, clock):
    client, headers = site
    _secret, codes = turn_on(client, headers, clock)
    set_secret_store(MemorySecretStore())
    refused = login(client, code="123456")
    assert refused.status_code == 401 and "recovery code" in refused.json()["detail"]["message"]
    assert login(client, code=codes[1]).status_code == 200


def test_wrong_codes_are_limited_but_a_missing_one_is_not(site, clock):
    client, headers = site
    turn_on(client, headers, clock)
    assert {login(client).status_code for _ in range(8)} == {401}
    codes = [login(client, code="000000").status_code for _ in range(7)]
    assert codes[0] == 401 and codes[-1] == 429


def test_starting_again_cannot_replace_a_working_factor(site, clock):
    client, headers = site
    secret, _codes = turn_on(client, headers, clock)
    assert client.post("/auth/second-factor/start", headers=headers).status_code == 409
    assert login(client, code=second_factor.code_at(secret, clock["t"])).status_code == 200


def test_turning_it_off_needs_the_password_and_a_code(site, clock):
    client, headers = site
    secret, _codes = turn_on(client, headers, clock)
    step_up_free = bearer(login(client, code=second_factor.code_at(secret, clock["t"])))
    clock["t"] += 30
    body = {"code": second_factor.code_at(secret, clock["t"])}
    assert client.post("/auth/second-factor/disable", headers=step_up_free, json=body).json()["detail"]["code"] == "reauth_required"
    assert client.post("/auth/second-factor/disable", headers=headers, json={"code": "000000"}).status_code == 403
    assert client.post("/auth/second-factor/disable", headers=headers, json=body).status_code == 200
    assert login(client).status_code == 200


def test_only_people_who_can_change_the_site_are_offered_it(site):
    client, headers = site
    client.post("/users", headers=headers, json={"username": "cashier", "password": NEW, "roles": ["Operator"]})
    operator = confirmed(client, bearer(login(client, NEW, "cashier")), NEW)
    assert client.get("/auth/second-factor", headers=operator).json()["available"] is False
    assert client.post("/auth/second-factor/start", headers=operator).status_code == 403


def test_the_server_can_turn_it_off_for_someone_who_lost_the_phone(site, clock):
    client, headers = site
    turn_on(client, headers, clock)
    with session() as db:
        assert second_factor.reset(db, "admin") is True
        assert second_factor.reset(db, "admin") is False
        with pytest.raises(LookupError):
            second_factor.reset(db, "nobody")
        assert db.scalar(select(AuthSession)) is None
    assert login(client).status_code == 200


def test_deleting_a_person_removes_their_factor(site, clock):
    client, headers = site
    made = client.post("/users", headers=headers, json={"username": "neema", "password": NEW, "roles": ["Admin"]}).json()
    turn_on(client, confirmed(client, bearer(login(client, NEW, "neema")), NEW), clock)
    assert client.delete(f"/users/{made['id']}", headers=headers).status_code == 200
    with session() as db:
        assert db.scalar(select(UserSecondFactor)) is None and db.scalar(select(UserRecoveryCode)) is None
        assert db.scalar(select(User).where(User.username == "neema")) is None
