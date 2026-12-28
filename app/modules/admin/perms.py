"""Staff roles and permissions. Reading is open to every staff member; actions need a permission."""
from typing import Annotated

from fastapi import Depends

from app.core.config import settings
from app.core.deps import require_role
from app.core.errors import forbidden
from app.models import User

ROLES: dict[str, dict] = {
    "owner": {"label": "Owner (super admin)", "perms": {"*"}, "about": "Everything, including adding and removing team members."},
    "manager": {"label": "Manager", "perms": {"providers.review", "people.suspend", "bookings.cancel", "issues.handle", "sos.handle", "wallet.adjust", "catalog.edit", "logs.read"},
                "about": "Everything except team management."},
    "verifier": {"label": "Verifier", "perms": {"providers.review"}, "about": "Reviews provider documents; approve, reject, request more info."},
    "support": {"label": "Support", "perms": {"people.suspend", "bookings.cancel", "issues.handle", "sos.handle"}, "about": "Handles issues, SOS, cancellations and suspensions."},
    "finance": {"label": "Finance", "perms": {"wallet.adjust"}, "about": "Provider dues and wallet adjustments."},
}
ASSIGNABLE = [r for r in ROLES if r != "owner"]


def is_owner(u: User) -> bool:
    return bool(settings.admin_email and u.email and u.email.lower() == settings.admin_email.lower())


def role_of(u: User) -> str:
    return "owner" if is_owner(u) else (u.staff_role if u.staff_role in ROLES else "manager")


def perms_of(u: User) -> set[str]:
    return ROLES[role_of(u)]["perms"]


def has_perm(u: User, perm: str) -> bool:
    p = perms_of(u)
    return "*" in p or perm in p


def require_perm(perm: str):
    async def dep(user: Annotated[User, Depends(require_role("admin"))]) -> User:
        if not has_perm(user, perm):
            raise forbidden(f"Your role ({ROLES[role_of(user)]['label']}) cannot do this")
        return user

    return dep


def Perm(perm: str):  # noqa: N802
    return Annotated[User, Depends(require_perm(perm))]


Owner = Perm("team.manage")
