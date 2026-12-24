from __future__ import annotations

from datetime import datetime, timedelta, timezone
import base64
import hashlib
import hmac
import os
import secrets
import time

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHash, VerificationError, VerifyMismatchError
from fastapi import Depends, HTTPException, Query, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload, selectinload

from .db import get_db, short_session
from .models import AuthSession, Node, Role, User, UserRole, UserStatus
from .services.node_authorization import NodePrincipal, load_node_from_token


def processing_node_permissions(permissions: set[str]) -> set[str]:
    """Return human permissions without applying an installation-role wall.

    Human authorization is independent of the computer on which the person
    signs in. Node credentials use ``NodePrincipal`` and resource assignments
    instead; an Edge Node must not be represented as a restricted human user.
    """
    return set(permissions)


def _node_permission_allowed(permission: str, *, processing_node_allowed: bool = False) -> bool:
    # Kept as a compatibility hook for callers that imported it. Installation
    # role is not an authorization subject; resource-aware node checks happen
    # at the operation boundary in app.services.node_authorization.
    return True


def _processing_node_installation() -> bool:
    try:
        from app.services.node_scope import is_processing_node

        return bool(is_processing_node())
    except Exception:
        return False

_ph = PasswordHasher()
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/token", auto_error=False)
node_oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/node/auth", auto_error=False)


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _ph.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHash, VerificationError):
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(db: Session, user: User, hours: int = 12) -> str:
    token = secrets.token_urlsafe(48)
    db.add(AuthSession(
        user_id=user.id,
        token_hash=_token_hash(token),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=hours),
    ))
    db.commit()
    return token


def user_permissions(user: User) -> set[str]:
    perms: set[str] = set()
    for ur in user.roles:
        perms |= ur.role.permissions()
    return perms


def is_processing_node_account(user: User) -> bool:
    """Whether a shared-database user is reserved for one Processing Node."""
    return any(getattr(getattr(link, "role", None), "name", "") == "Processing Node" for link in user.roles)


def _configured_node_username() -> str:
    try:
        from app.deployment import load_deployment_config

        return load_deployment_config().node_username.strip().casefold()
    except Exception:
        return ""


def _enforce_installation_account_boundary(user: User) -> None:
    """Compatibility no-op: human sessions are not installation-bound.

    Machine authentication is represented by ``NodePrincipal`` and node
    sessions, never by a shared-database User row.
    """
    return None


def authenticate_user(db: Session, username: str, password: str) -> User:
    user = db.scalar(
        select(User)
        .options(selectinload(User.roles).selectinload(UserRole.role))
        .where(User.username == username)
    )
    # Kiosk device service accounts sign in only with their device credential.
    if not user or str(user.username).startswith("kiosk-device:") or not verify_password(user.password_hash, password):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid username or password")
    if user.status != UserStatus.ACTIVE.value:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Account unavailable")
    return user


def authenticate_processing_node(db: Session, username: str, password: str) -> User:
    """Authenticate the desktop on an Edge Node without widening its scope.

    The runtime identity is stored in ``nodes`` and is intentionally separate
    from human users.  The desktop, however, still uses the normal RBAC
    session endpoints for its operator UI.  Older node installations only
    created the machine row, so lazily repairing the small, scoped UI account
    here keeps upgrades/reinstalls idempotent while the node credential remains
    the source of truth.
    """
    from .config import settings
    from .deployment import load_deployment_config
    from .services.node_authorization import verify_node_credential

    expected = load_deployment_config().node_username.strip().casefold()
    supplied = str(username or "").strip().casefold()
    if not expected or supplied != expected:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid node username or password")
    canonical_username = load_deployment_config().node_username.strip()

    from .lane_login import is_lane_login

    # With its own database login this computer cannot read or repair accounts;
    # the node credential, which the setup wizard sets to the same password, decides.
    restricted = is_lane_login(db)
    user = db.scalar(
        select(User)
        .options(selectinload(User.roles).selectinload(UserRole.role))
        .where(func.lower(User.username) == expected)
    )
    is_node_user = bool(user and is_processing_node_account(user))
    if user is not None and not is_node_user:
        # A node username must never silently take over a human account.
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid node username or password")

    if user is not None and user.status != UserStatus.ACTIVE.value:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account unavailable")

    # Prefer the existing scoped UI account.  If setup was interrupted or an
    # older installer created only the node registry row, verify the source
    # credential and repair that account atomically.
    if user is not None and not restricted and verify_password(user.password_hash, password):
        return user

    node = db.scalar(select(Node).where(Node.node_id == str(settings.node_id).strip()))
    if node is None or node.status != "ACTIVE" or node.revoked_at is not None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid node username or password")
    if not verify_node_credential(node.credential_hash, password):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid node username or password")

    if restricted:
        if user is None:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                                detail="This lane computer has no account yet. Pair it again with the site login.")
        return user

    role = db.scalar(select(Role).where(Role.name == "Processing Node"))
    if role is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Processing Node role is not initialized")
    if user is None:
        user = User(
            username=canonical_username,
            full_name="Processing Node",
            password_hash=hash_password(password),
            status=UserStatus.ACTIVE.value,
        )
        db.add(user)
        db.flush()
        db.add(UserRole(user_id=user.id, role_id=role.id))
    else:
        user.password_hash = hash_password(password)
        if not any(link.role_id == role.id for link in user.roles):
            db.add(UserRole(user_id=user.id, role_id=role.id))
    db.commit()
    return user


# A sign-in lasts its lifetime (12 h for people, 24 h for kiosks) from its
# last use, not from when it was made: a control-room desktop that polls the
# cameras day and night was signed out 12 h after sign-in and every camera
# panel showed "Session expired". No sign-in outlives this cap.
SESSION_RENEW_HOURS = 12
SESSION_MAX_AGE = timedelta(days=30)


def _renew_session_in_use(db: Session, row: AuthSession, expires_at: datetime) -> None:
    """Keep a sign-in alive while it is used.

    Once less than half of SESSION_RENEW_HOURS remains, expiry moves to
    SESSION_RENEW_HOURS from now: at most one write per six hours per sign-in,
    and an unused sign-in still ends 6 to 12 hours after its last use.
    Written through its own short transaction so the request's transaction is
    never committed early; a failure leaves the sign-in valid until its
    current expiry.
    """
    created_at = row.created_at
    if created_at is None:
        return
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    lifetime = timedelta(hours=SESSION_RENEW_HOURS)
    now = datetime.now(timezone.utc)
    if expires_at - now > lifetime / 2:
        return
    renewed = min(now + lifetime, created_at + SESSION_MAX_AGE)
    if renewed <= expires_at:
        return
    try:
        with Session(bind=db.get_bind()) as writer:
            writer.execute(
                AuthSession.__table__.update()
                .where(AuthSession.__table__.c.id == row.id)
                .values(expires_at=renewed)
            )
            writer.commit()
    except Exception:
        pass


def revoke_session(db: Session, token: str) -> None:
    row = db.scalar(select(AuthSession).where(AuthSession.token_hash == _token_hash(token)))
    if row:
        db.delete(row)
        db.commit()


def load_user_from_token(db: Session, token: str | None, *, password_change_due: bool = False) -> User:
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    row = db.scalar(select(AuthSession).where(AuthSession.token_hash == _token_hash(token)))
    return _user_for_session(db, row, password_change_due=password_change_due)


def _user_for_session(db: Session, row: AuthSession | None, *, password_change_due: bool = False) -> User:
    """The person behind a sign-in.

    Someone who still has to replace a password that was given to them is
    refused everywhere, except where ``password_change_due=True`` allows it.
    """
    if not row:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired")
    expires_at = row.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at < datetime.now(timezone.utc):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired")
    _renew_session_in_use(db, row, expires_at)
    # Every signed-in request comes through here: the person and the roles in one question, not three.
    user = db.scalars(
        select(User)
        .options(joinedload(User.roles).joinedload(UserRole.role))
        .where(User.id == row.user_id)
    ).unique().one_or_none()
    if not user or user.status != UserStatus.ACTIVE.value:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account unavailable")
    if user.must_change_password and not password_change_due:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail={
            "code": "password_change_required", "message": "Choose your own password first; this one was only for signing in once."})
    _enforce_installation_account_boundary(user)
    return user


# Short-lived media tokens --------------------------------------------------
#
# Browsers cannot send an Authorization header from <img src> or an MJPEG
# stream, so media URLs carry a token in the query string, where it can end up
# in logs and history. Instead of the 12-hour session token the web UI uses a
# media token: valid MEDIA_TOKEN_TTL_SECONDS, accepted only by media routes,
# bound to (and revoked with) its session, and HMAC-signed with a per-install
# key. Format: m1.<session id>.<expiry unix>.<signature>.

MEDIA_TOKEN_TTL_SECONDS = 10 * 60
_MEDIA_TOKEN_PREFIX = "m1"


def _media_token_key() -> bytes:
    from .config import settings

    path = settings.data_dir / "media_token.key"
    try:
        key = path.read_bytes()
        if len(key) >= 32:
            return key
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return path.read_bytes()
    with os.fdopen(fd, "wb") as handle:
        handle.write(key)
    return key


def _media_signature(session_id: int, expires: int, token_hash: str) -> str:
    message = f"{_MEDIA_TOKEN_PREFIX}.{session_id}.{expires}.{token_hash}".encode("ascii")
    digest = hmac.new(_media_token_key(), message, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def issue_media_token(db: Session, session_token: str) -> tuple[str, int]:
    row = db.scalar(select(AuthSession).where(AuthSession.token_hash == _token_hash(session_token)))
    _user_for_session(db, row)
    expires = int(time.time()) + MEDIA_TOKEN_TTL_SECONDS
    signature = _media_signature(row.id, expires, row.token_hash)
    return f"{_MEDIA_TOKEN_PREFIX}.{row.id}.{expires}.{signature}", MEDIA_TOKEN_TTL_SECONDS


def load_user_from_media_token(db: Session, media_token: str) -> User:
    refused = HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Media link expired")
    parts = (media_token or "").split(".")
    if len(parts) != 4 or parts[0] != _MEDIA_TOKEN_PREFIX:
        raise refused
    try:
        session_id, expires = int(parts[1]), int(parts[2])
    except ValueError:
        raise refused
    now = int(time.time())
    if expires < now or expires > now + MEDIA_TOKEN_TTL_SECONDS + 60:
        raise refused
    row = db.get(AuthSession, session_id)
    if row is None or not hmac.compare_digest(parts[3], _media_signature(session_id, expires, row.token_hash)):
        raise refused
    return _user_for_session(db, row)


def current_user(
    token: str | None = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> User:
    """Authorization header only. Tokens in URLs leak into logs and history."""
    return load_user_from_token(db, token)


def current_user_password_due(
    token: str | None = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> User:
    """Like ``current_user``, also for someone who must first choose a new password."""
    return load_user_from_token(db, token, password_change_due=True)


def media_user(
    token: str | None = Depends(oauth2_scheme),
    media_token: str | None = Query(default=None, include_in_schema=False),
    access_token: str | None = Query(default=None, include_in_schema=False),
) -> User:
    """Auth for images and long-lived streams (``<img src>`` cannot send headers).

    Prefer the header, then a short-lived ``media_token``. A session token in
    ``access_token`` is still accepted here (and only here) for older clients.
    Closes the DB before the MJPEG/snapshot response starts.
    """
    db = short_session()
    try:
        if token:
            return load_user_from_token(db, token)
        if media_token:
            return load_user_from_media_token(db, media_token)
        return load_user_from_token(db, access_token)
    finally:
        db.close()


def media_file_user(
    token: str | None = Depends(oauth2_scheme),
    media_token: str | None = Query(default=None, include_in_schema=False),
    access_token: str | None = Query(default=None, include_in_schema=False),
    db: Session = Depends(get_db),
) -> User:
    """Same credentials as media_user, for short file responses (request DB session)."""
    if token:
        return load_user_from_token(db, token)
    if media_token:
        return load_user_from_media_token(db, media_token)
    return load_user_from_token(db, access_token)


def require_media_file(permission: str):
    def dep(user: User = Depends(media_file_user)) -> User:
        perms = user_permissions(user)
        if "*" not in perms and permission not in perms:
            raise HTTPException(status_code=403, detail=f"Missing permission: {permission}")
        return user
    return dep


def optional_media_user(db: Session, request) -> User | None:
    """The signed-in user behind a request, or None. Never raises.

    For routes that are public but show more to staff (receipt photos):
    accepts the Authorization header, ?media_token= or ?access_token=.
    """
    header = str(request.headers.get("authorization") or "")
    bearer = header[7:].strip() if header.lower().startswith("bearer ") else ""
    media_token = request.query_params.get("media_token") or ""
    access_token = request.query_params.get("access_token") or ""
    try:
        if bearer:
            return load_user_from_token(db, bearer)
        if media_token:
            return load_user_from_media_token(db, media_token)
        if access_token:
            return load_user_from_token(db, access_token)
    except HTTPException:
        return None
    return None


def current_node(
    token: str | None = Depends(node_oauth2_scheme),
    db: Session = Depends(get_db),
) -> NodePrincipal:
    """Authenticate a runtime as a node, never as a human User (header only)."""
    return load_node_from_token(db, token)


def require(permission: str, *, processing_node_allowed: bool = False):
    def dep(user: User = Depends(current_user)) -> User:
        if not _node_permission_allowed(permission, processing_node_allowed=processing_node_allowed):
            raise HTTPException(
                status_code=403,
                detail="Processing Nodes cannot access central site data or configuration. Use the Site Server.",
            )
        perms = user_permissions(user)
        if "*" not in perms and permission not in perms:
            raise HTTPException(status_code=403, detail=f"Missing permission: {permission}")
        return user
    return dep


def require_any(*permissions: str):
    def dep(user: User = Depends(current_user)) -> User:
        if _processing_node_installation() and permissions and not all(
            _node_permission_allowed(permission) for permission in permissions
        ):
            raise HTTPException(
                status_code=403,
                detail="Processing Nodes cannot access central site data or configuration. Use the Site Server.",
            )
        perms = user_permissions(user)
        if "*" in perms or any(permission in perms for permission in permissions):
            return user
        raise HTTPException(status_code=403, detail=f"Missing permission: {permissions[0]}")
    return dep


def require_media(permission: str):
    def dep(user: User = Depends(media_user)) -> User:
        if not _node_permission_allowed(permission):
            raise HTTPException(
                status_code=403,
                detail="Processing Nodes can stream only their assigned camera resources.",
            )
        perms = user_permissions(user)
        if "*" not in perms and permission not in perms:
            raise HTTPException(status_code=403, detail=f"Missing permission: {permission}")
        return user
    return dep
