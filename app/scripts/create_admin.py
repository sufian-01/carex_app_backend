"""Create an admin who can review providers. Usage: python -m app.scripts.create_admin you@example.com"""
import asyncio
import sys

from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import User
from app.modules.auth.service import normalize_identifier


async def main(raw: str) -> None:
    channel, ident = normalize_identifier(raw)
    col = User.email if channel == "email" else User.phone
    async with SessionLocal() as db:
        if await db.scalar(select(User.id).where(User.role == "admin", col == ident)):
            print("admin already exists")
            return
        db.add(User(role="admin", name="CareX Admin", **{channel: ident}))
        await db.commit()
    print(f"admin created: {ident}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python -m app.scripts.create_admin <email-or-phone>")
    asyncio.run(main(sys.argv[1]))
