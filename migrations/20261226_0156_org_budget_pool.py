"""Organisation budget pool, per currency (E30-S01).

Revision ID: 20261226_0156
Revises: 20261225_0155

Creates two empty tables and changes no existing row. The pool is off until an organization
turns `budget.pool_enforced` on. Downgrade drops both tables.
"""

from __future__ import annotations

from typing import Protocol

revision = "20261226_0156"
down_revision = "20261225_0155"


class MigrationConnection(Protocol):
    def execute(self, query: str) -> object: ...


UPGRADE_SQL = """
CREATE TABLE org_pool_balance (
    org_id uuid NOT NULL REFERENCES organization(id),
    currency char(3) NOT NULL,
    funded numeric(18,4) NOT NULL DEFAULT 0,
    drawn numeric(18,4) NOT NULL DEFAULT 0,
    available numeric(18,4) GENERATED ALWAYS AS (funded - drawn) STORED,
    PRIMARY KEY (org_id, currency),
    CONSTRAINT org_pool_not_overdrawn CHECK (funded - drawn >= 0)
);
CREATE TABLE org_pool_entry (
    id bigserial PRIMARY KEY,
    org_id uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN ('funding','draw','return')),
    amount numeric(18,4) NOT NULL CHECK (amount <> 0),
    currency char(3) NOT NULL,
    reason text NOT NULL,
    effective_date date NOT NULL,
    evidence_ref text CHECK (length(btrim(evidence_ref)) > 0),
    actor_id uuid NOT NULL,
    idempotency_key text,
    ledger_entry_id bigint,
    posted_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, idempotency_key),
    UNIQUE (org_id, ledger_entry_id),
    FOREIGN KEY (org_id, currency) REFERENCES org_pool_balance(org_id, currency),
    FOREIGN KEY (org_id, ledger_entry_id) REFERENCES ledger_entry(org_id, id),
    CONSTRAINT org_pool_entry_shape CHECK (
        (kind = 'funding' AND idempotency_key IS NOT NULL AND ledger_entry_id IS NULL)
        OR (kind <> 'funding' AND amount > 0 AND ledger_entry_id IS NOT NULL
            AND idempotency_key IS NULL))
);
CREATE INDEX org_pool_entry_latest ON org_pool_entry(org_id, id DESC);
ALTER TABLE org_pool_balance ENABLE ROW LEVEL SECURITY;
ALTER TABLE org_pool_balance FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON org_pool_balance
    USING (org_id = current_setting('app.org_id')::uuid)
    WITH CHECK (org_id = current_setting('app.org_id')::uuid);
ALTER TABLE org_pool_entry ENABLE ROW LEVEL SECURITY;
ALTER TABLE org_pool_entry FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON org_pool_entry
    USING (org_id = current_setting('app.org_id')::uuid)
    WITH CHECK (org_id = current_setting('app.org_id')::uuid);
CREATE TRIGGER org_pool_entry_append_only BEFORE UPDATE OR DELETE ON org_pool_entry
    FOR EACH ROW EXECUTE FUNCTION raise_append_only();
CREATE TRIGGER org_pool_entry_append_only_truncate BEFORE TRUNCATE ON org_pool_entry
    FOR EACH STATEMENT EXECUTE FUNCTION raise_append_only();
"""

DOWNGRADE_SQL = """
DROP TABLE org_pool_entry;
DROP TABLE org_pool_balance;
"""


def upgrade(connection: MigrationConnection) -> None:
    """Create the two empty pool tables."""

    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    """Drop them."""

    connection.execute(DOWNGRADE_SQL)
