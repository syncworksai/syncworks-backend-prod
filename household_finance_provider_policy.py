"""Pilot enrollment policy; not a bank client or persistent quota counter."""
from dataclasses import dataclass

@dataclass(frozen=True)
class ProviderPolicy:
    environment: str
    lifetime_limit: int
    products: frozenset

POLICIES = {
    "plaid": ProviderPolicy("trial", 10, frozenset({"transactions", "balance", "liabilities", "investments"})),
    "teller": ProviderPolicy("development", 100, frozenset({"transactions", "balance"})),
}

def enrollment_allowed(provider, *, environment, cumulative_enrollments,
                       requested_products, pilot_authorized=False,
                       free_plan_verified=False):
    """Caller must verify actual provider plan and reserve quota atomically."""
    policy = POLICIES.get(provider)
    return bool(policy and pilot_authorized and free_plan_verified
                and environment == policy.environment
                and type(cumulative_enrollments) is int
                and 0 <= cumulative_enrollments < policy.lifetime_limit
                and requested_products
                and set(requested_products).issubset(policy.products))
