"""Role- and attribute-based access control.

Two layers:
* **Roles** gate API capabilities (viewer < editor < admin).
* **Document ACLs** gate data: a user sees a document only if
  ``doc.security_level <= user.clearance_level`` AND the document's department
  is one of the user's departments (or ``all``). Admins bypass the department
  rule but never the clearance rule.

The ACL is enforced *inside* the SQL query (``chunk_acl_clause``) so documents
a user cannot see are never retrieved, never reach the LLM context, and never
appear in citations. Filtering after retrieval would leak via top-k gaps,
timing, and bugs.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from sqlalchemy import ColumnElement, and_, or_

from app.database.models import ALL_DEPARTMENTS, DocumentChunk, Role


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    username: str
    roles: frozenset[str]
    departments: frozenset[str]
    clearance_level: int
    token_id: str | None = field(default=None, compare=False)

    @property
    def is_admin(self) -> bool:
        return Role.ADMIN.value in self.roles

    def has_role(self, role: Role) -> bool:
        """Roles are hierarchical: admin ⊃ editor ⊃ viewer."""
        rank = {Role.VIEWER: 0, Role.EDITOR: 1, Role.ADMIN: 2}
        return any(
            rank.get(Role(r), -1) >= rank[role] for r in self.roles if r in Role._value2member_map_
        )

    def can_access(self, department: str, security_level: int) -> bool:
        if security_level > self.clearance_level:
            return False
        if self.is_admin or department == ALL_DEPARTMENTS:
            return True
        return department in self.departments

    def acl_fingerprint(self) -> str:
        """Stable key of everything that affects what this user may see.
        Used to scope caches so two users never share a cached answer
        unless their visibility is identical."""
        depts = "*" if self.is_admin else ",".join(sorted(self.departments))
        return f"c{self.clearance_level}:d[{depts}]"


def chunk_acl_clause(principal: Principal) -> ColumnElement[bool]:
    level_ok = DocumentChunk.security_level <= principal.clearance_level
    if principal.is_admin:
        return level_ok
    dept_ok = or_(
        DocumentChunk.department == ALL_DEPARTMENTS,
        DocumentChunk.department.in_(sorted(principal.departments)),
    )
    return and_(level_ok, dept_ok)
