"""What an approved award took from each requisition line (E30-S11 P3, P5).

Revision ID: 20261225_0150
Revises: 20261219_0149

Awards approved before this revision get a row with `used` NULL. Their share is the one they were
approved with (each rounded alone: half up when awarded, down when nobody priced the line), and
superseding one reverses its posted entry exactly.
"""

from typing import Protocol

revision = "20261225_0150"
down_revision = "20261219_0149"


class MigrationConnection(Protocol):
    def execute(self, query: str) -> object: ...


UPGRADE_SQL = """
CREATE TABLE award_settlement (
 org_id uuid NOT NULL REFERENCES organization(id),
 award_id uuid NOT NULL,
 requisition_line_id uuid NOT NULL REFERENCES requisition_line(id),
 quantity NUMERIC(18,4) NOT NULL CHECK (quantity > 0),
 share NUMERIC(18,4) NOT NULL CHECK (share >= 0),
 used NUMERIC(18,4) CHECK (used >= 0),
 currency char(3) NOT NULL,
 PRIMARY KEY (award_id, requisition_line_id),
 FOREIGN KEY (org_id, award_id) REFERENCES award(org_id, id)
);
CREATE INDEX award_settlement_line_idx ON award_settlement (org_id, requisition_line_id);
DO $$
DECLARE org uuid;
BEGIN
 FOR org IN SELECT id FROM organization ORDER BY id LOOP
  PERFORM set_config('app.org_id', org::text, true);
  INSERT INTO award_settlement (org_id, award_id, requisition_line_id, quantity, share, currency)
  SELECT org_id, award_id, line_id, coalesce(awarded, unpriced),
         CASE WHEN awarded IS NULL THEN trunc(amount * unpriced / total, places)
              ELSE round(amount * awarded / total, places) END,
         currency
    FROM (
      SELECT a.org_id, a.id AS award_id, ql.id AS line_id, ql.amount, ql.quantity AS total,
             ql.currency, CASE
          WHEN ql.currency IN ('BIF','CLP','DJF','GNF','ISK','JPY','KMF','KRW','PYG','RWF','UGX',
                            'UYI','VND','VUV','XAF','XOF','XPF') THEN 0
          WHEN ql.currency IN ('BHD','IQD','JOD','KWD','LYD','OMR','TND') THEN 3
          WHEN ql.currency IN ('CLF','UYW') THEN 4 ELSE 2 END AS places,
               (SELECT sum(al.quantity) FROM award_line al
                 WHERE al.award_id = a.id AND al.rfq_line_id = rl.id) AS awarded,
               CASE WHEN NOT EXISTS (
                 SELECT 1 FROM bid b JOIN bid_line q ON q.org_id = b.org_id AND q.bid_id = b.id
                  WHERE b.org_id = rl.org_id AND b.rfq_id = rl.rfq_id AND q.rfq_line_id = rl.id
                    AND q.quoted AND b.status = 'submitted' AND NOT EXISTS (
                      SELECT 1 FROM bid n WHERE n.org_id = b.org_id AND n.replaces_bid_id = b.id
                         AND n.status = 'submitted')
               ) THEN rl.quantity END AS unpriced
        FROM award a
        JOIN rfq_line rl ON rl.org_id = a.org_id AND rl.rfq_id = a.rfq_id
        JOIN requisition_line ql ON ql.id = rl.requisition_line_id
       WHERE a.org_id = org AND a.status = 'approved') settled
   WHERE coalesce(awarded, unpriced) > 0;
 END LOOP;
END $$;
ALTER TABLE award_settlement ENABLE ROW LEVEL SECURITY;
ALTER TABLE award_settlement FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON award_settlement
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
"""

DOWNGRADE_SQL = "DROP TABLE award_settlement;"


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
