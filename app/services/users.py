from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, selectinload

from app.models import AuthSession, Role, User, UserRole, UserStatus
from app.security import hash_password, user_permissions
from app.services import passwords

# Kiosk devices sign in through a service account named "kiosk-device:<id>".
# Those accounts belong to the kiosk, not to a person: they are created,
# revoked and deleted with the device under Kiosk devices. The server, not each
# client, keeps them out of the people list, so every client (desktop, browser
# console, portal) shows the same users after a kiosk is deleted.
SERVICE_ACCOUNT_PREFIX = "kiosk-device:"
SERVICE_ACCOUNT_MESSAGE = ("This is a kiosk's sign-in account. Manage it under Kiosk devices: "
                           "deleting or revoking the kiosk takes care of its account.")


def is_service_account(user: User | None) -> bool:
    return user is not None and str(user.username or "").startswith(SERVICE_ACCOUNT_PREFIX)


def require_person_account(user: User | None) -> None:
    """Refuse a people-management action on a kiosk's service account."""
    if is_service_account(user):
        raise HTTPException(409, SERVICE_ACCOUNT_MESSAGE)


def load_user(db: Session, user_id: int) -> User | None:
    return db.scalar(
        select(User)
        .options(selectinload(User.roles).selectinload(UserRole.role))
        .where(User.id == user_id)
    )


def load_users(db: Session, *, include_service_accounts: bool = False) -> list[User]:
    query = select(User).options(selectinload(User.roles).selectinload(UserRole.role)).order_by(User.id)
    if not include_service_accounts:
        query = query.where(~User.username.startswith(SERVICE_ACCOUNT_PREFIX))
    return list(db.scalars(query).all())


def user_dict(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "full_name": user.full_name,
        "status": user.status,
        "created_at": user.created_at,
        "roles": [ur.role.name for ur in user.roles],
        "permissions": sorted(user_permissions(user)),
    }


def validate_password(password: str, username: str) -> str:
    reason = passwords.problem(password, username=username)
    if reason:
        raise HTTPException(400, reason)
    return password


def validate_status(status: str) -> str:
    allowed = {item.value for item in UserStatus}
    if status not in allowed:
        raise HTTPException(400, f"Invalid status. Use one of: {', '.join(sorted(allowed))}")
    return status


def set_user_roles(db: Session, user: User, role_names: list[str]) -> None:
    names = [name.strip() for name in role_names if name.strip()]
    if not names:
        raise HTTPException(400, "A user needs at least one role")
    roles = list(db.scalars(select(Role).where(Role.name.in_(names))).all())
    found = {role.name for role in roles}
    missing = [name for name in names if name not in found]
    if missing:
        raise HTTPException(400, f"Unknown roles: {', '.join(missing)}")
    db.execute(delete(UserRole).where(UserRole.user_id == user.id))
    db.flush()
    for role in roles:
        db.add(UserRole(user_id=user.id, role_id=role.id))
    db.flush()


def is_admin(user: User) -> bool:
    return any(ur.role.name == "Admin" for ur in user.roles)


def admin_count(db: Session) -> int:
    admin = db.scalar(select(Role).where(Role.name == "Admin"))
    if not admin:
        return 0
    return db.scalar(select(func.count()).select_from(UserRole).where(UserRole.role_id == admin.id)) or 0


def ensure_not_last_admin(db: Session, user: User, next_roles: list[str] | None = None, deleting: bool = False) -> None:
    if not is_admin(user):
        return
    dropping_admin = deleting or (next_roles is not None and "Admin" not in next_roles)
    if dropping_admin and admin_count(db) <= 1:
        raise HTTPException(409, "Cannot remove or delete the last Admin")


def create_user(db: Session, *, username: str, full_name: str, password: str, status: str, roles: list[str]) -> User:
    if str(username or "").startswith(SERVICE_ACCOUNT_PREFIX):
        raise HTTPException(400, f"Usernames starting with '{SERVICE_ACCOUNT_PREFIX}' are reserved for kiosk devices")
    if db.scalar(select(User).where(User.username == username)):
        raise HTTPException(409, "Username already exists")
    user = User(
        username=username,
        full_name=full_name,
        password_hash=hash_password(validate_password(password, username)),
        status=validate_status(status),
    )
    db.add(user)
    db.flush()
    set_user_roles(db, user, roles)
    db.commit()
    db.expire_all()
    loaded = load_user(db, user.id)
    assert loaded is not None
    return loaded


def update_user(db: Session, user: User, *, full_name: str | None, password: str | None, status: str | None, roles: list[str] | None,
                must_change: bool = False) -> User:
    """*must_change*: somebody else chose this password, so it works for one sign-in only."""
    require_person_account(user)
    ensure_not_last_admin(db, user, next_roles=roles)
    security_changed = bool(password) or status is not None or roles is not None
    if full_name is not None:
        user.full_name = full_name
    if password:
        user.password_hash = hash_password(validate_password(password, user.username))
        user.must_change_password = must_change
    if status is not None:
        user.status = validate_status(status)
    if roles is not None:
        set_user_roles(db, user, roles)
    if security_changed:
        # Existing bearer sessions must not survive a password, role, or
        # account-status change.  The caller can log in again with the new
        # credentials/permissions.
        db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
    db.commit()
    db.expire_all()
    loaded = load_user(db, user.id)
    assert loaded is not None
    return loaded


def change_own_password(db: Session, user: User, token: str | None, current: str, new: str) -> None:
    """The person chooses a new password. This sign-in goes on; every other one ends."""
    from app.security import _token_hash
    from app.services import step_up
    from app.services.audit import write_audit
    from app.services.bootstrap import forget_first_password

    require_person_account(user)
    step_up.check_password(db, user, current, doing="changing the own password", code="wrong_current_password")
    if new == current:
        raise HTTPException(400, "Choose a password that is different from the current one.")
    user.password_hash = hash_password(validate_password(new, user.username))
    user.must_change_password = False
    db.execute(delete(AuthSession).where(AuthSession.user_id == user.id, AuthSession.token_hash != _token_hash(token or "")))
    write_audit(db, user, "auth.password_changed", "user", str(user.id), f"{user.username} changed their own password")
    forget_first_password(user)


def delete_user(db: Session, user: User, acting_user_id: int) -> None:
    if user.id == acting_user_id:
        raise HTTPException(409, "Cannot delete the signed-in account")
    require_person_account(user)
    ensure_not_last_admin(db, user, deleting=True)
    release_user_references(db, user.id)
    db.expire(user)                    # its role links are already gone; don't delete them twice
    db.delete(user)
    db.commit()


def release_user_references(db: Session, user_id: int) -> None:
    """Clear every row that points at a user, so the user row can go.

    Found from the model metadata, so a table added later is covered too:
    rows that exist only for that user (role links, sign-in sessions) are
    deleted; history that merely names the user (audit log, payments, cash
    counts, reviews) is kept with the link set to NULL. Without this a user
    who had ever signed in could not be deleted (foreign-key violation).
    """
    from sqlalchemy import update

    from app.db import Base

    users_id = User.__table__.c.id
    for table in Base.metadata.sorted_tables:
        if table.name == User.__tablename__:
            continue
        for fk in table.foreign_keys:
            if fk.column is not users_id:
                continue
            column = fk.parent
            if column.nullable and not column.primary_key:
                db.execute(update(table).where(column == user_id).values({column.name: None}))
            else:
                db.execute(delete(table).where(column == user_id))
