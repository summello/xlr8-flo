"""Per-tenant feature flags (SUP-004): key -> default.

A module that ships unfinished registers here with False.
"""

FEATURES: dict[str, bool] = {
    "assets": True,  # warehouses, stock and the fixed-asset register
}
