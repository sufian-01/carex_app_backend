import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog, AuthEvent, User


def mask(identifier: str) -> str:
    if "@" in identifier:
        name, _, dom = identifier.partition("@")
        return f"{name[:1]}•••@{dom}"[:80]
    return (identifier[:2] + "••••••" + identifier[-4:])[:80] if len(identifier) > 6 else "••••"


def audit(db: AsyncSession, actor: User, action: str, entity_type: str, entity_id: object, **meta) -> None:
    db.add(AuditLog(actor_id=actor.id, action=action, entity_type=entity_type, entity_id=str(entity_id), meta=meta))


def auth_event(db: AsyncSession, role: str, identifier: str, event: str, ip: str | None = None, user_id: uuid.UUID | None = None) -> None:
    db.add(AuthEvent(user_id=user_id, role=role, identifier=mask(identifier), event=event, ip=ip))
