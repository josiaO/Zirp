"""The list of visits: every car inside, also when a busy day has pushed it past the newest hundred."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import app.api_main as api_main
from app.db import Base, get_db
from app.models import ParkingSession, Role, User, UserRole
from app.security import hash_password
from app.services.simulation import OPEN_STATUSES

NOW = datetime.now(timezone.utc)


@pytest.fixture(scope="module")
def client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        role = Role(name="Desk", permissions_csv="sessions.view")
        user = User(username="desk", password_hash=hash_password("Desk-pass-1234"))
        db.add_all([role, user])
        db.flush()
        db.add(UserRole(user_id=user.id, role_id=role.id))

        def visit(n, status, hours, left=None, **more):
            db.add(ParkingSession(id=n, plate=f"TEST{n:04d}", status=status, entry_time=NOW - timedelta(hours=hours),
                                  exit_time=left, public_token=f"tok{n}", human_reference=f"R{n}", entry_event_id=f"e{n}", **more))

        visit(1, "ACTIVE", 30)                                    # yesterday's car, still here
        visit(2, "PAID", 5, amount_due=2000, amount_paid=2000)    # paid, has not driven out yet
        visit(3, "WAITING_RECEIPT", 4)
        visit(4, "ACTIVE", 4, parker_kind="SUBSCRIBER")
        for n in range(10, 160):                                  # a busy day after them
            visit(n, "CLOSED", 3, left=NOW - timedelta(hours=2))
        visit(200, "ACTIVE", 1)
        db.commit()

    def use():
        with Session(engine) as db:
            yield db

    api_main.app.dependency_overrides[get_db] = use
    test = TestClient(api_main.app)
    token = test.post("/auth/login", json={"username": "desk", "password": "Desk-pass-1234"}).json()["token"]
    test.headers["Authorization"] = f"Bearer {token}"
    yield test
    api_main.app.dependency_overrides.pop(get_db, None)
    engine.dispose()


def plates(rows):
    return [row["plate"] for row in rows]


def test_the_newest_hundred_hide_cars_that_are_inside(client):
    assert "TEST0001" not in plates(client.get("/sessions").json())


@pytest.mark.parametrize("photos", ["true", "false"])
def test_open_only_is_every_car_inside(client, photos):
    rows = client.get(f"/sessions?open_only=true&limit=5000&photos={photos}").json()
    assert plates(rows) == ["TEST0200", "TEST0004", "TEST0003", "TEST0002", "TEST0001"]
    assert {row["status"] for row in rows} <= OPEN_STATUSES


def test_short_rows_say_the_same_as_full_rows(client):
    full = {row["id"]: row for row in client.get("/sessions?open_only=true").json()}
    short = client.get("/sessions?open_only=true&photos=false").json()
    for row in short:
        assert row == {key: full[row["id"]][key] for key in row}
    assert next(row for row in short if row["id"] == 1)["due_now"] > 0
    assert next(row for row in short if row["id"] == 2)["due_now"] is None
    assert next(row for row in short if row["id"] == 4)["due_now"] is None


def test_all_visits_can_be_paged_and_searched(client):
    first = client.get("/sessions?photos=false&limit=100").json()
    second = client.get(f"/sessions?photos=false&limit=100&before_id={first[-1]['id']}").json()
    assert len(first) == 100 and len(second) == 55 and second[-1]["id"] == 1
    assert plates(client.get("/sessions?photos=false&q=test 0002").json()) == ["TEST0002"]


def test_limits_stay_bounded(client):
    from app.services import visit_list

    assert visit_list.PAGE == 1000 and visit_list.LIGHT_PAGE == 5000
    assert len(client.get("/sessions?limit=0").json()) == 100
    assert client.get("/sessions?limit=-4&photos=false").status_code == 200


def test_browsing_still_needs_the_permission(client):
    assert client.get("/sessions?open_only=true&photos=false", headers={"Authorization": ""}).status_code == 401


def test_the_sign_in_check_asks_the_database_twice_not_four_times():
    """It runs before every request of every screen: the sign-in, then the person with the roles."""
    from sqlalchemy import event

    from app.security import _token_hash, load_user_from_token, user_permissions
    from app.models import AuthSession

    engine = create_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        roles = [Role(name="A", permissions_csv="sessions.view"), Role(name="B", permissions_csv="fees.view")]
        user, nobody = User(username="two", password_hash="x"), User(username="none", password_hash="x")
        db.add_all([*roles, user, nobody])
        db.flush()
        db.add_all([UserRole(user_id=user.id, role_id=role.id) for role in roles])
        db.add_all([AuthSession(user_id=who.id, token_hash=_token_hash(who.username), expires_at=NOW + timedelta(hours=12)) for who in (user, nobody)])
        db.commit()
    asked = []
    event.listen(engine, "before_cursor_execute", lambda _c, _cur, statement, *_a: asked.append(statement))
    with Session(engine) as db:
        assert user_permissions(load_user_from_token(db, "two")) == {"sessions.view", "fees.view"}
        assert len(asked) == 2
        assert user_permissions(load_user_from_token(db, "none")) == set()
    engine.dispose()
