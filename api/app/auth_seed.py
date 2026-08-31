"""Seed the five roles and a first HR Admin user.

    docker compose exec api python -m app.auth_seed

Set CIP_ADMIN_EMAIL / CIP_ADMIN_PASSWORD in the environment, or accept the
printed defaults and change the password immediately.
"""
from __future__ import annotations

import os
import secrets

from app.auth import Role, User, hash_password
from app.db import SessionLocal
from app.rbac import ROLE_DESCRIPTIONS, ROLE_HR_ADMIN, ROLE_PERMISSIONS


def main() -> None:
    db = SessionLocal()
    try:
        for key in ROLE_PERMISSIONS:
            if not db.get(Role, key):
                db.add(Role(key=key, name=key.replace("_", " ").title(),
                            description=ROLE_DESCRIPTIONS.get(key, "")))
        db.flush()

        email = os.environ.get("CIP_ADMIN_EMAIL", "admin@interfile.co.za")
        existing = db.query(User).filter(User.email == email).one_or_none()
        if existing:
            print(f"Admin already exists: {email}")
            db.commit()
            return

        password = os.environ.get("CIP_ADMIN_PASSWORD") or secrets.token_urlsafe(12)
        user = User(email=email, display_name="HR Admin", password_hash=hash_password(password),
                    roles=[db.get(Role, ROLE_HR_ADMIN)])
        db.add(user)
        db.commit()
        print("Seeded roles.")
        print(f"HR Admin:  {email}")
        if not os.environ.get("CIP_ADMIN_PASSWORD"):
            print(f"Password:  {password}   <-- change this now")
    finally:
        db.close()


if __name__ == "__main__":
    main()
