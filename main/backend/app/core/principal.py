from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Principal:
    id: int
    username: str
    full_name: str | None
    email: str | None
    roles: tuple[str, ...]
    permissions: frozenset[str]
    scope_unit_id: int | None = None
    is_active: bool = True
    token_version: int = 0
    extra: dict = field(default_factory=dict, compare=False, hash=False)

    def has(self, *perms: str) -> bool:
        return all(p in self.permissions for p in perms)

    def has_any(self, *perms: str) -> bool:
        return any(p in self.permissions for p in perms)
