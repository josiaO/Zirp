"""SQLAlchemy models: identity (was app/models/10_identity.py)."""

from __future__ import annotations

from datetime import datetime
from sqlalchemy import BigInteger, Boolean, ForeignKey, Integer, String, Text, false as sql_false, true as sql_true
from sqlalchemy.types import JSON
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.db import Base

from .base import AwareDateTime, UserStatus, utcnow

class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(160), default="")
    # Read only where a password is checked: a lane PC's own database login may not read it (app/lane_login.py).
    password_hash: Mapped[str] = mapped_column(String(300), deferred=True)
    status: Mapped[str] = mapped_column(String(30), default=UserStatus.ACTIVE.value)
    # The password came from somebody else (first run, a reset): it only lets its owner choose a new one.
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sql_false())
    created_at: Mapped[datetime] = mapped_column(AwareDateTime(), default=utcnow)
    roles: Mapped[list["UserRole"]] = relationship(back_populates="user", cascade="all, delete-orphan")

class Role(Base):
    __tablename__ = "roles"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    permissions_csv: Mapped[str] = mapped_column(Text, default="")
    system_role: Mapped[bool] = mapped_column(Boolean, default=False)
    users: Mapped[list["UserRole"]] = relationship(back_populates="role")

    def permissions(self) -> set[str]:
        return {p.strip() for p in self.permissions_csv.split(",") if p.strip()}

class UserRole(Base):
    __tablename__ = "user_roles"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id"), primary_key=True)
    user: Mapped[User] = relationship(back_populates="roles")
    role: Mapped[Role] = relationship(back_populates="users")

class AuthSession(Base):
    __tablename__ = "auth_sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(AwareDateTime())
    created_at: Mapped[datetime] = mapped_column(AwareDateTime(), default=utcnow)
    # When the password was typed again for a protected change (app/services/step_up.py).
    confirmed_at: Mapped[datetime | None] = mapped_column(AwareDateTime(), nullable=True)


class UserSecondFactor(Base):
    """Two-step sign-in of one person (app/services/second_factor.py). The secret itself is not here."""
    __tablename__ = "user_second_factors"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    enabled_at: Mapped[datetime | None] = mapped_column(AwareDateTime(), nullable=True)
    # The 30-second step of the last code used: no code works twice.
    last_step: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")


class UserRecoveryCode(Base):
    """One unused recovery code, as a hash. The row goes when the code is used."""
    __tablename__ = "user_recovery_codes"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    code_hash: Mapped[str] = mapped_column(String(64))


class KioskDevice(Base):
    """A revocable credential for one kiosk PC (modelled on ``Node``).

    The device signs in with its credential instead of a person's password,
    so the kiosk does not log out mid-shift. It acts through a dedicated
    Kiosk Operator service account that can never sign in by password.
    """
    __tablename__ = "kiosk_devices"
    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id"), index=True)
    name: Mapped[str] = mapped_column(String(160), default="")
    status: Mapped[str] = mapped_column(String(30), default="ACTIVE", index=True)
    credential_hash: Mapped[str] = mapped_column(String(300), default="")
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(AwareDateTime(), default=utcnow)
    last_seen_at: Mapped[datetime | None] = mapped_column(AwareDateTime(), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(AwareDateTime(), nullable=True)
    # DESKTOP: the operator desktop in kiosk mode (person confirms cash).
    # ANDROID_CASH: a kiosk with a banknote validator (device reports notes).
    kind: Mapped[str] = mapped_column(String(20), default="DESKTOP", server_default="DESKTOP")
    # An attendant stands at the kiosk and gives change. Off = unattended mode.
    attended: Mapped[bool] = mapped_column(Boolean, default=True, server_default=sql_true())
    # Highest note sequence number the device has reported; a jump is a gap.
    last_note_seq: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    app_version: Mapped[str] = mapped_column(String(60), default="", server_default="")
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(AwareDateTime(), nullable=True)
    health: Mapped[dict] = mapped_column(JSON, default=dict)
