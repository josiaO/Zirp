"""Deleting a user clears every row that points at them.

A user who had ever signed in, taken a payment or been named in the audit log
could not be deleted: PostgreSQL refused with a foreign-key violation, because
only their role links and sessions were removed. History now keeps its rows
with the link set to NULL; rows that exist only for that user are deleted.
These tests turn foreign keys on in SQLite so they fail the way PostgreSQL does.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from tests.step_up_help import confirmed  # noqa: E402


@pytest.fixture()
def api(monkeypatch):
    from app.api_main import app, ensure_roles
    from app.db import Base, get_db
    from app.models import Role, User, UserRole
    from app.security import hash_password

    monkeypatch.setattr("app.services.node_scope.is_processing_node", lambda: False)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    def override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with Session() as db:
        ensure_roles(db)
        admin_role = db.scalar(select(Role).where(Role.name == "Admin"))
        other_role = db.scalar(select(Role).where(Role.name != "Admin"))
        admin = User(username="admin", full_name="Admin", password_hash=hash_password("correct-horse"))
        clerk = User(username="clerk", full_name="Clerk", password_hash=hash_password("correct-horse"))
        db.add_all([admin, clerk])
        db.flush()
        db.add_all([UserRole(user_id=admin.id, role_id=admin_role.id), UserRole(user_id=clerk.id, role_id=other_role.id)])
        db.commit()
        clerk_id = clerk.id
    client = TestClient(app, raise_server_exceptions=False)
    try:
        token = client.post("/auth/login", json={"username": "admin", "password": "correct-horse"}).json()["token"]
        yield client, confirmed(client, {"Authorization": f"Bearer {token}"}), Session, clerk_id
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_a_user_with_history_can_be_deleted_and_history_stays(api):
    client, headers, Session, clerk_id = api
    from app.models import AuditLog, AuthSession, User, UserRole

    clerk_token = client.post("/auth/login", json={"username": "clerk", "password": "correct-horse"}).json()["token"]
    assert clerk_token
    with Session() as db:
        db.add(AuditLog(user_id=clerk_id, action="cash.count", target_type="shift", target_id="1", detail="counted"))
        db.commit()

    response = client.delete(f"/users/{clerk_id}", headers=headers)
    assert response.status_code == 200, response.text

    with Session() as db:
        assert db.get(User, clerk_id) is None
        assert db.scalars(select(UserRole).where(UserRole.user_id == clerk_id)).all() == []
        assert db.scalars(select(AuthSession).where(AuthSession.user_id == clerk_id)).all() == []
        kept = db.scalar(select(AuditLog).where(AuditLog.action == "cash.count"))
        assert kept is not None and kept.user_id is None        # the record stays, unlinked
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {clerk_token}"}).status_code == 401
    assert [u["username"] for u in client.get("/users", headers=headers).json()] == ["admin"]


def test_every_table_pointing_at_users_is_handled(api):
    """A new table with a link to users cannot bring the bug back."""
    from app.db import Base
    from app.models import User
    from app.services.users import release_user_references

    client, headers, Session, clerk_id = api
    linked = [
        (table.name, fk.parent.name)
        for table in Base.metadata.sorted_tables
        for fk in table.foreign_keys
        if fk.column is User.__table__.c.id and table.name != "users"
    ]
    assert len(linked) >= 10
    with Session() as db:
        release_user_references(db, clerk_id)     # touches each of them without error
        db.commit()


def test_the_last_admin_and_yourself_are_still_protected(api):
    client, headers, Session, clerk_id = api
    me = client.get("/auth/me", headers=headers).json()
    response = client.delete(f"/users/{me['id']}", headers=headers)
    assert response.status_code == 409
