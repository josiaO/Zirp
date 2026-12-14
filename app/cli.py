from __future__ import annotations

"""Zirp command line.

    python -m app.cli env ...        settings in .env (see app/env_tool.py)
    python -m app.cli db status|reset  site database facts / reset (see app/db_admin.py)
    python -m app.cli create-admin
    python -m app.cli reset-admin
"""

import argparse
import getpass
import sys


def create_admin():
    from sqlalchemy import select

    from .api_main import ensure_roles
    from .db import SessionLocal, ensure_schema
    from .models import Role, User, UserRole
    from .security import hash_password

    ensure_schema()
    with SessionLocal() as db:
        ensure_roles(db)
        username=input("Admin username: ").strip()
        if db.scalar(select(User).where(User.username == username)):
            raise SystemExit("User already exists")
        full_name=input("Full name: ").strip()
        password=getpass.getpass("Password: ")
        confirm=getpass.getpass("Confirm: ")
        if password != confirm or len(password) < 10:
            raise SystemExit("Passwords must match and be at least 10 characters")
        user=User(username=username, full_name=full_name, password_hash=hash_password(password))
        db.add(user); db.flush()
        admin=db.scalar(select(Role).where(Role.name == "Admin"))
        db.add(UserRole(user_id=user.id, role_id=admin.id))
        db.commit()
        print("Admin created")


def reset_admin():
    from .api_main import ensure_roles
    from .config import settings
    from .db import SessionLocal, ensure_schema
    from .services.bootstrap import effective_bootstrap_password, reset_bootstrap_admin

    ensure_schema()
    with SessionLocal() as db:
        ensure_roles(db)
        action = reset_bootstrap_admin(db)
    print(f"Admin {action}: {settings.bootstrap_username} / {effective_bootstrap_password()}")
    if not str(settings.bootstrap_password or "").strip():
        print("Password file:", settings.data_dir / "bootstrap_password.txt")


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "db":
        from .db_admin import main as db_main

        raise SystemExit(db_main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "env":
        from .env_tool import main as env_main

        raise SystemExit(env_main(sys.argv[2:]))
    p=argparse.ArgumentParser()
    sub=p.add_subparsers(dest="command", required=True)
    sub.add_parser("create-admin")
    sub.add_parser("reset-admin")
    sub.add_parser("env", help="list / set / check settings in .env")
    sub.add_parser("db", help="site database status / reset (factory reset)")
    args=p.parse_args()
    if args.command in {"create-admin", "reset-admin"}:
        _use_site_database()
    if args.command == "create-admin": create_admin()
    elif args.command == "reset-admin": reset_admin()


def _use_site_database() -> None:
    """Point the admin commands at this site's real database.

    Without this they fell back to a local SQLite file on a PostgreSQL Site
    Server: "Admin reset" was printed while the real administrator was left
    unchanged. Must run before app.db is imported.
    """
    import os

    if os.environ.get("SMARTPARK_DATABASE_URL"):
        return  # development: an explicit database wins
    from .deployment import SITE_SERVER, load_deployment_config

    deployment = load_deployment_config()
    if not deployment.configured:
        raise SystemExit("This computer is not set up yet. Open Zirp and finish the setup wizard; "
                         "it creates the first administrator.")
    if deployment.role != SITE_SERVER:
        raise SystemExit("Administrator accounts live on the Site Server. Run this command there.")
    from .database_config import apply_runtime_database_config

    apply_runtime_database_config(deployment.database)


if __name__ == "__main__": main()
