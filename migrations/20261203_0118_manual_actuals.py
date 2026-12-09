"""E14-S10: manual actuals with mandatory evidence, and their approval document type."""

from typing import Protocol

revision = "20261203_0118"
down_revision = "20261203_0117"


class MigrationConnection(Protocol):
    def execute(self, query: str) -> object: ...


_TYPES = (
    "'project','requisition','project_request','budget_change','vendor',"
    "'rfq','award','po','po_change'"
)

UPGRADE_SQL = f"""
CREATE TABLE manual_actual (
 id uuid PRIMARY KEY, org_id uuid NOT NULL REFERENCES organization(id),
 project_id uuid NOT NULL,
 amount numeric(18,4) NOT NULL CHECK (amount > 0), currency char(3) NOT NULL,
 effective_date date NOT NULL,
 reason text NOT NULL CHECK (char_length(btrim(reason)) BETWEEN 10 AND 500),
 commitment_entry_id bigint,
 evidence_attachment_id uuid,
 status text NOT NULL CHECK (status IN ('pending_approval','posted','rejected','withdrawn')),
 ledger_entry_id bigint,
 requested_by uuid NOT NULL REFERENCES identity(id), idempotency_key text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(), decided_at timestamptz,
 UNIQUE (org_id, id), UNIQUE (org_id, idempotency_key),
 FOREIGN KEY (org_id, project_id) REFERENCES project(org_id, id),
 FOREIGN KEY (org_id, commitment_entry_id) REFERENCES ledger_entry(org_id, id),
 FOREIGN KEY (org_id, ledger_entry_id) REFERENCES ledger_entry(org_id, id),
 FOREIGN KEY (org_id, evidence_attachment_id) REFERENCES attachment(org_id, id),
 CHECK ((status = 'posted') = (ledger_entry_id IS NOT NULL)),
 CHECK ((status = 'pending_approval') = (decided_at IS NULL))
);
ALTER TABLE manual_actual ENABLE ROW LEVEL SECURITY;
ALTER TABLE manual_actual FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON manual_actual
 USING(org_id=current_setting('app.org_id')::uuid)
 WITH CHECK(org_id=current_setting('app.org_id')::uuid);

-- Deferred: the attachment authorizer needs the row first. The row is re-read, because NEW is
-- the row as it was when the event fired.
CREATE FUNCTION manual_actual_evidence() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF NOT EXISTS (SELECT 1 FROM manual_actual m
   JOIN attachment a ON a.org_id = m.org_id AND a.id = m.evidence_attachment_id
  WHERE m.org_id = NEW.org_id AND m.id = NEW.id AND a.deleted_at IS NULL
   AND a.document_type = 'manual_actual' AND a.document_id = m.id) THEN
  RAISE EXCEPTION 'manual_actual_evidence_required' USING ERRCODE = 'check_violation';
 END IF;
 RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER manual_actual_evidence AFTER INSERT OR UPDATE ON manual_actual
 DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION manual_actual_evidence();

ALTER TABLE workflow_definition DROP CONSTRAINT workflow_definition_document_type_check;
ALTER TABLE workflow_definition ADD CONSTRAINT workflow_definition_document_type_check
 CHECK (document_type IN ({_TYPES},'manual_actual'));
"""

# irreversible: down drops every manual actual row (their ledger entries stay), and refuses (CHECK
# violation) while a `manual_actual` workflow exists; every other row survives untouched.
DOWNGRADE_SQL = f"""
ALTER TABLE workflow_definition DROP CONSTRAINT workflow_definition_document_type_check;
ALTER TABLE workflow_definition ADD CONSTRAINT workflow_definition_document_type_check
 CHECK (document_type IN ({_TYPES}));
DROP TABLE manual_actual;
DROP FUNCTION manual_actual_evidence();
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
