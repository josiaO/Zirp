"""A sign-in stays valid while it is used, and still ends when it is not.

Field report (7 Dec 2026): the control-room desktop signed in at 18:40 and
every camera panel showed "Session expired" from 06:40 the next morning,
because a sign-in ended 12 hours after it was made however busy it was.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import security
from app.db import Base
from app.models import AuthSession, User, UserStatus


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with Session() as session:
        session.add(User(username="operator", full_name="Operator",
                         password_hash="x", status=UserStatus.ACTIVE.value))
        session.commit()
        yield session


def _sign_in(db, *, made_hours_ago: float, expires_in_hours: float) -> tuple[str, int]:
    user = db.scalar(select(User).where(User.username == "operator"))
    token = security.create_session(db, user)
    row = db.scalar(select(AuthSession).order_by(AuthSession.id.desc()))
    now = datetime.now(timezone.utc)
    row.created_at = now - timedelta(hours=made_hours_ago)
    row.expires_at = now + timedelta(hours=expires_in_hours)
    db.commit()
    return token, row.id


def _expires_in_hours(db, row_id: int) -> float:
    db.expire_all()
    value = db.get(AuthSession, row_id).expires_at
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return (value - datetime.now(timezone.utc)).total_seconds() / 3600


def test_a_sign_in_in_use_is_renewed_before_it_ends(db):
    token, row_id = _sign_in(db, made_hours_ago=11, expires_in_hours=1)
    assert security.load_user_from_token(db, token).username == "operator"
    assert _expires_in_hours(db, row_id) == pytest.approx(12, abs=0.05)


def test_a_fresh_sign_in_is_not_rewritten_on_every_request(db):
    token, row_id = _sign_in(db, made_hours_ago=1, expires_in_hours=11)
    security.load_user_from_token(db, token)
    assert _expires_in_hours(db, row_id) == pytest.approx(11, abs=0.05)


def test_an_unused_sign_in_still_ends(db):
    token, _ = _sign_in(db, made_hours_ago=13, expires_in_hours=-1)
    with pytest.raises(HTTPException) as refused:
        security.load_user_from_token(db, token)
    assert refused.value.status_code == 401


def test_no_sign_in_is_renewed_past_30_days(db):
    token, row_id = _sign_in(db, made_hours_ago=30 * 24 - 2, expires_in_hours=1)
    security.load_user_from_token(db, token)
    assert _expires_in_hours(db, row_id) == pytest.approx(2, abs=0.05)
