"""Create the first admin: `python -m app.cli create-admin PHONE "FULL NAME"`"""

import argparse

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import models  # noqa: F401  (registers every table)
from app.core.db import session_factory
from app.modules.auth.models import User
from app.modules.auth.schemas import UserInput


def create_admin(session: Session, phone: str, name: str) -> None:
    data = UserInput(phone=phone, full_name=name, role="admin")
    session.add(User(phone=data.phone, full_name=data.full_name, role="admin"))
    session.commit()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("create-admin")
    command.add_argument("phone")
    command.add_argument("name")
    args = parser.parse_args()
    with session_factory()() as db:
        try:
            create_admin(db, args.phone, args.name)
        except ValidationError:
            raise SystemExit("Give a 10-digit Indian mobile number and a name.") from None
        except IntegrityError:
            raise SystemExit("That phone number already has an account.") from None
    print("Admin created. They can now log in with an SMS code.")
