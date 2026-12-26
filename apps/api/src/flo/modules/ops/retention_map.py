"""The data map of a tenant deletion (E18-S08 P1; TEN-009, PRIV-002, PRIV-003, D-70).

Every table with an `org_id` or a foreign key to `identity` is classified here, and
`unclassified` fails the build for one that is not. `docs/ops/data-retention.md` is the prose.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

# Days a backup object lives, per prefix of `flo-backups`. A test holds the database values to
# `.github/workflows/backup.yml` and the attachment value to `infra/SETUP.md`: the production
# image ships neither file, so the certificate cannot read them.
BACKUP_RETENTION_DAYS: Final = {"db_daily": 30, "db_monthly": 365, "attachments": 365}


@dataclass(frozen=True)
class Deidentify:
    """The row is kept; each column takes this SQL expression (restricted to `where`)."""

    columns: Mapping[str, str]
    where: str = "true"


# P3: attachments on these stay, as evidence behind the money.
KEPT_ATTACHMENTS: Final = ("purchase_order", "manual_actual", "bid", "award")

RETAIN: Final = "retain"
DELETE: Final = "delete"  # swept by org_id, in the order listed
# `delete`, but never by the sweep: role grants go one by one through the identity service.
BY_SERVICE: Final = "delete-by-service"
# Keyed by a person, not by the organization: `modules/org/deletion.py` handles each by name.
IDENTITY: Final = "identity"

_DELETED_EMAIL = "'deleted-' || gen_random_uuid() || '@invalid'"
# P16: a purchase order that was ever issued is immutable, so its recipients stay.
PO_ISSUED: Final = (
    "(status IN ('issued','superseded') "
    "OR (status IN ('closed','cancelled') AND issued_at IS NOT NULL))"
)

# `identity` columns for a person whose only membership is the deleted organization (P2).
IDENTITY_COLUMNS: Final = {
    "email": _DELETED_EMAIL,
    "display_name": "NULL",
    "locale": "NULL",
    "time_zone": "NULL",
    "theme": "'system'",
    "onboarding_tour": "'pending'",
    "password_hash": "%(password_hash)s",
    "updated_at": "now()",
}

_RETAINED = """
approval_contributor approval_decision approval_delegation approval_instance approval_task
attachment_version audit_log authorization_scope award award_line award_settlement
balance_drift_report
bid bid_line bid_requirement budget_change_request catalogue_event catalogue_item
custom_field_definition custom_field_rule custom_field_value document_tag email_event
fiscal_calendar fiscal_period fiscal_period_event fixed_asset label_group label_tag
ledger_entry ledger_evidence manual_actual master_record
migration_0053_change migration_0062_grant migration_0066_grant migration_0070_grant
migration_0088_grant migration_0108_grant migration_0115_grant migration_0116_grant
migration_report_publish_grant note note_revision numbering_counter numbering_format
org_address org_pool_balance org_pool_entry org_setting org_unit organization
po_attachment_vendor_mark
po_base_conversion po_change
po_line po_version project project_balance project_milestone project_phase project_risk
project_sponsor project_status_event reconcile_run reporting_ledger_day
reporting_summary_state requisition requisition_line requisition_revision
requisition_sponsor requisition_status_event rfq rfq_attachment_visibility rfq_comparison
rfq_criterion rfq_evaluator rfq_evaluator_declaration rfq_invitee rfq_invitee_version
rfq_line rfq_requirement rfq_score rfq_version role role_permission shared_view
stock_assignment stock_balance stock_count stock_layer stock_movement stock_movement_layer
tenant_deletion tenant_withdrawal vendor vendor_change vendor_document vendor_local_disable
vendor_onboarding vendor_question vendor_questionnaire vendor_questionnaire_version
vendor_score vendor_score_dispute vendor_unit warehouse warehouse_category
warehouse_custodian warehouse_location workflow_definition workflow_version
""".split()

# Deletion order: a referencing table comes before the table it references.
_DELETED = """
import_row import_result import_batch custom_field_search invitation_token invitation
notification notification_preference document_subscription feedback user_grid_preference
pending_object assistant_connection report_export tenant_export_part tenant_export mau_day job
outbox idempotency_key
email_message_route email_suppression vendor_identifier identity_membership organization_code
""".split()

RETENTION: Final[Mapping[str, str | Deidentify]] = {
    **dict.fromkeys(_RETAINED, RETAIN),
    "attachment": Deidentify(
        {"deleted_at": "now()"},
        f"deleted_at IS NULL AND document_type NOT IN {KEPT_ATTACHMENTS}",
    ),
    # A sole trader's bank details and tax number are a person's.
    "vendor_sensitive": Deidentify(
        dict.fromkeys(
            ("tax_id", "bank_account_name", "bank_account_number", "bank_routing"), "NULL"
        )
    ),
    "vendor_contact": Deidentify(
        {"name": "'Deleted contact'", "email": _DELETED_EMAIL, "phone": "NULL"}
    ),
    "po_transmission": Deidentify(
        {"recipient_name": "'Deleted contact'", "recipient_email": _DELETED_EMAIL}
    ),
    "purchase_order": Deidentify(
        {
            "recipients": "(SELECT jsonb_agg(r || jsonb_build_object("
            f"'name', 'Deleted contact', 'email', {_DELETED_EMAIL})) "
            "FROM jsonb_array_elements(recipients) r)"
        },
        f"NOT {PO_ISSUED} AND jsonb_array_length(recipients) > 0",
    ),
    "user_role": BY_SERVICE,
    **dict.fromkeys(_DELETED, DELETE),
    **dict.fromkeys(
        (
            "identity",
            "auth_session",
            "password_reset",
            "mfa_factor",
            "mfa_recovery_code",
            "mfa_totp_consumption",
            "mfa_security_event",
            "session_security_event",
            "signup_request",
            "signup_token",  # link hashes of a signup request; deleted with it by cascade
            "identity_external",  # the Google account id of a person
            "oidc_login",  # a sign-in in flight
            "trial_claim",  # keyed hashes only; outlives the tenant (E30-S09 P3)
        ),
        IDENTITY,
    ),
}

# Tables whose triggers refuse an update, always or once a row is final, so whatever personal text
# they hold stays. `test_deletion.py` compares the list with the triggers in the database.
APPEND_ONLY: Final = (
    "approval_decision",
    "attachment_version",
    "audit_log",
    "balance_drift_report",
    "bid",
    "bid_line",
    "bid_requirement",
    "catalogue_event",
    "custom_field_definition",
    "custom_field_rule",
    "fiscal_period_event",
    "ledger_entry",
    "ledger_evidence",
    "mfa_security_event",
    "note_revision",
    "org_pool_entry",
    "po_base_conversion",
    "po_line",
    "po_version",
    "project_status_event",
    "reconcile_run",
    "requisition_revision",
    "requisition_status_event",
    "rfq_evaluator_declaration",
    "rfq_invitee_version",
    "rfq_score",
    "rfq_version",
    "session_security_event",
    "shared_view",
    "stock_assignment",
    "stock_movement",
    "stock_movement_layer",
    "vendor_question",
    "vendor_questionnaire_version",
    "vendor_score",
    "vendor_score_dispute",
    "workflow_version",
)


def audit_tables(connection: Any) -> list[str]:
    """The audit log and each month detached from it: an ordinary table until it is archived."""
    return ["audit_log"] + [
        str(row[0])
        for row in connection.execute(
            "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace "
            "AND relkind = 'r' AND NOT relispartition "
            r"AND relname ~ '^audit_log_\d{4}_\d{2}$' ORDER BY relname"
        ).fetchall()
    ]


def unclassified(connection: Any) -> list[str]:
    """Problems with the map: a tenant or identity table it misses, or a column that is gone."""
    found = {
        str(row[0])
        for row in connection.execute(
            """
            SELECT c.relname FROM pg_class c
             WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p')
               AND NOT c.relispartition
               AND (c.relname = 'identity'
                    OR EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid
                                AND a.attname = 'org_id' AND NOT a.attisdropped)
                    OR EXISTS (SELECT 1 FROM pg_constraint f WHERE f.conrelid = c.oid
                                AND f.contype = 'f' AND f.confrelid = 'identity'::regclass))
            """
        ).fetchall()
    }
    columns = {
        (str(row[0]), str(row[1]))
        for row in connection.execute(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'public'"
        ).fetchall()
    }
    tables = {table for table, _ in columns}
    problems = [f"unclassified table: {table}" for table in sorted(found - set(RETENTION))]
    problems += [f"missing table: {table}" for table in sorted(set(RETENTION) - tables)]
    replaced = {t: rule.columns for t, rule in RETENTION.items() if isinstance(rule, Deidentify)}
    replaced["identity"] = IDENTITY_COLUMNS
    problems += [
        f"missing column: {table}.{column}"
        for table, names in replaced.items()
        for column in names
        if (table, column) not in columns
    ]
    return problems
