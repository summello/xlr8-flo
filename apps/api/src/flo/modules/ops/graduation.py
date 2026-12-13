"""The non-business rows of the graduation plan, `docs/claude-plan.md` section 7, as data.

`action` and `cost` are copied verbatim from the plan; a test fails when they drift.
"""

from __future__ import annotations

from dataclasses import dataclass

# E19-S06 Blocked B2 (operator, 12 Dec 2026): the free plan's real quota is about 100 compute
# hours and production was suspended at about 110 (19 Nov 2026). These supersede section 7's
# "> 150 h/mo" until the operator amends it.
NEON_COMPUTE_LIMIT_SECONDS = 100 * 3600
NEON_COMPUTE_TRIGGER_SECONDS = 80 * 3600


@dataclass(frozen=True, slots=True)
class Trigger:
    id: str
    label: str
    metric: str | None  # the platform_quota_state row it reads; None when nothing measures it
    threshold_text: str
    action: str
    cost: str
    owner: str = "Operator"


GRADUATION_TRIGGERS: tuple[Trigger, ...] = (
    Trigger(
        "neon_storage",
        "Neon storage",
        "neon_storage",
        "> 400 MB (78 % of cap)",
        "Archive audit partitions to R2 first; then Neon Launch",
        "$19/mo",
    ),
    Trigger(
        "neon_compute",
        "Neon compute",
        "neon_compute",
        "> 80 h/mo",  # B2, not the plan's 150 h
        "Neon Launch",
        "included",
    ),
    Trigger(
        "cloud_run_requests",
        "Cloud Run requests",
        "cloud_run_requests",
        "> 1.6M/mo",
        "Still free; set `min-instances=1` for latency",
        "~$8–15/mo",
    ),
    Trigger(
        "cold_start_complaints",
        "Cold start complaints",
        None,
        "Any customer-reported",
        "`min-instances=1` immediately",
        "~$8–15/mo",
    ),
    Trigger(
        "r2_storage",
        "R2 storage",
        "r2_storage",
        "> 8 GB",
        "Pay-as-you-go",
        "~$0.15/mo per 10 GB",
    ),
    Trigger("email_sends", "Email", "email_sends", "> 80/day sustained", "Resend Pro", "$20/mo"),
    Trigger("ci_minutes", "CI minutes", None, "> 1,600/mo", "Trim matrix, then pay", "~$10/mo"),
    Trigger(
        "artifact_registry",
        "Artifact Registry",
        "artifact_registry",
        "> 0.4 GB",
        "Prune to 3 images (automate first)",
        "~$0",
    ),
    Trigger(
        "security_requirements",
        "Security",
        None,
        "First customer requiring SOC 2 / full AV / SSO",
        "Keycloak or a managed IdP; full AV scanning",
        "~$25–50/mo",
    ),
)
