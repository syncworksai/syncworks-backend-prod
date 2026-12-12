"""Pure authorization policy for future household finance API integration."""
from dataclasses import dataclass

@dataclass(frozen=True)
class AccountGrant:
    household_id: str
    owner_id: str
    shared_member_ids: frozenset[str] = frozenset()
    assistant_allowed: bool = False

def can_read_account(grant, *, actor_id, household_id, active_member_ids, via_assistant=False):
    if not actor_id or not household_id or household_id != grant.household_id:
        return False
    if actor_id not in active_member_ids or grant.owner_id not in active_member_ids:
        return False
    if via_assistant and not grant.assistant_allowed:
        return False
    return actor_id == grant.owner_id or actor_id in grant.shared_member_ids
