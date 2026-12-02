"""PO base-currency conversion: recorded at draft, submit and issue, frozen at issue (E15-S11)."""

import importlib.util
from pathlib import Path

from flo.kernel.migrate import MigrationConnection

revision = "20261202_0097"
down_revision = "20261202_0094"

# The two 0090 functions, one change each: while `base_frozen_at` is NULL the seven `base_*`
# columns do not count as an edit of an issued PO, and a line's `line_total_base` may be filled
# once from NULL. This lets the one-time back-fill reach M3's issued POs; after it the frozen
# trigger below holds, and a PO issued from now on freezes before its status leaves `approved`.
UPGRADE_SQL = """
ALTER TABLE purchase_order
 ADD COLUMN base_currency char(3),
 ADD COLUMN base_rate NUMERIC CHECK (base_rate > 0),
 ADD COLUMN base_rate_date date,
 ADD COLUMN base_rate_source text,
 ADD COLUMN base_stage text CHECK (base_stage IN ('draft','submit','issue')),
 ADD COLUMN base_total NUMERIC(18,4),
 ADD COLUMN base_frozen_at timestamptz,
 ADD CONSTRAINT purchase_order_base_frozen_stage
  CHECK (base_frozen_at IS NULL OR base_stage = 'issue'),
 ADD CONSTRAINT purchase_order_base_all_or_none CHECK (
  (base_currency IS NULL AND base_rate IS NULL AND base_rate_date IS NULL
   AND base_rate_source IS NULL AND base_stage IS NULL AND base_total IS NULL)
  OR (base_currency IS NOT NULL AND base_rate IS NOT NULL AND base_rate_date IS NOT NULL
   AND base_rate_source IS NOT NULL AND base_stage IS NOT NULL AND base_total IS NOT NULL));
ALTER TABLE po_line ADD COLUMN line_total_base NUMERIC(18,4);

CREATE TABLE po_base_conversion (
 id uuid PRIMARY KEY,
 org_id uuid NOT NULL REFERENCES organization(id),
 po_id uuid NOT NULL,
 stage text NOT NULL CHECK (stage IN ('draft','submit','issue')),
 currency char(3) NOT NULL,
 base_currency char(3) NOT NULL,
 rate NUMERIC NOT NULL CHECK (rate > 0),
 rate_date date NOT NULL,
 rate_source text NOT NULL,
 total NUMERIC(18,4) NOT NULL,
 base_total NUMERIC(18,4) NOT NULL,
 actor_id uuid REFERENCES identity(id),
 recorded_at timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY (org_id, po_id) REFERENCES purchase_order(org_id, id)
);
CREATE INDEX po_base_conversion_po ON po_base_conversion(org_id, po_id, recorded_at);
CREATE TRIGGER po_base_conversion_append_only BEFORE UPDATE OR DELETE ON po_base_conversion
 FOR EACH ROW EXECUTE FUNCTION raise_append_only();
CREATE TRIGGER po_base_conversion_append_only_truncate BEFORE TRUNCATE ON po_base_conversion
 FOR EACH STATEMENT EXECUTE FUNCTION raise_append_only();
ALTER TABLE po_base_conversion ENABLE ROW LEVEL SECURITY;
ALTER TABLE po_base_conversion FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON po_base_conversion
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);

CREATE FUNCTION purchase_order_base_frozen() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF OLD.base_frozen_at IS NOT NULL AND (
  NEW.base_currency, NEW.base_rate, NEW.base_rate_date, NEW.base_rate_source, NEW.base_stage,
  NEW.base_total, NEW.base_frozen_at) IS DISTINCT FROM (
  OLD.base_currency, OLD.base_rate, OLD.base_rate_date, OLD.base_rate_source, OLD.base_stage,
  OLD.base_total, OLD.base_frozen_at) THEN
  RAISE EXCEPTION 'base_conversion_frozen: the base-currency conversion froze at issue'
   USING ERRCODE = 'check_violation';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER purchase_order_base_frozen BEFORE UPDATE ON purchase_order
 FOR EACH ROW EXECUTE FUNCTION purchase_order_base_frozen();

CREATE OR REPLACE FUNCTION purchase_order_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE excluded text[] := ARRAY['status','version','issued_at','issued_by'];
BEGIN
 IF TG_OP = 'UPDATE' AND OLD.status IN ('closed','cancelled')
  AND NEW.status IS DISTINCT FROM OLD.status THEN
  RAISE EXCEPTION 'issued_is_immutable: a closed or cancelled purchase order cannot change status'
   USING ERRCODE = 'check_violation';
 END IF;
 IF NOT (OLD.status IN ('issued','superseded')
  OR (OLD.status IN ('closed','cancelled') AND OLD.issued_at IS NOT NULL)) THEN
  RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
 END IF;
 IF TG_OP = 'DELETE' THEN
  RAISE EXCEPTION 'issued_is_immutable: an issued purchase order cannot be deleted'
   USING ERRCODE = 'check_violation';
 END IF;
 IF OLD.base_frozen_at IS NULL THEN
  excluded := excluded || ARRAY['base_currency','base_rate','base_rate_date','base_rate_source',
   'base_stage','base_total','base_frozen_at'];
 END IF;
 IF (to_jsonb(NEW) - excluded) IS DISTINCT FROM (to_jsonb(OLD) - excluded) THEN
  RAISE EXCEPTION 'issued_is_immutable: an issued purchase order cannot be edited'
   USING ERRCODE = 'check_violation';
 END IF;
 IF NEW.status = OLD.status THEN
  -- no transition: the version stays, and the issue stamp is written once, whole: both columns
  -- empty before, both set after (a partial, clearing or repeated write is refused)
  IF NEW.version <> OLD.version
   OR ((NEW.issued_at IS DISTINCT FROM OLD.issued_at
     OR NEW.issued_by IS DISTINCT FROM OLD.issued_by)
    AND NOT (OLD.issued_at IS NULL AND OLD.issued_by IS NULL
     AND NEW.issued_at IS NOT NULL AND NEW.issued_by IS NOT NULL))
  THEN
   RAISE EXCEPTION 'issued_is_immutable: an issued purchase order cannot be edited'
    USING ERRCODE = 'check_violation';
  END IF;
 ELSIF OLD.status <> 'issued' OR NEW.status NOT IN ('superseded','cancelled','closed')
  OR (NEW.status IN ('closed','cancelled') AND OLD.issued_at IS NULL)
  OR NEW.version <> OLD.version + 1
  OR NEW.issued_at IS DISTINCT FROM OLD.issued_at OR NEW.issued_by IS DISTINCT FROM OLD.issued_by
 THEN
  RAISE EXCEPTION 'issued_is_immutable: that status change is not a lifecycle transition'
   USING ERRCODE = 'check_violation';
 END IF;
 RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION po_line_parent_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE frozen boolean;
BEGIN
 IF TG_OP = 'UPDATE' AND OLD.line_total_base IS NULL AND NEW.line_total_base IS NOT NULL
  AND (to_jsonb(NEW) - 'line_total_base') = (to_jsonb(OLD) - 'line_total_base')
  AND EXISTS (SELECT 1 FROM purchase_order p
   WHERE p.org_id = OLD.org_id AND p.id = OLD.po_id AND p.base_frozen_at IS NULL) THEN
  RETURN NEW;
 END IF;
 SELECT EXISTS (SELECT 1 FROM purchase_order p
  WHERE p.org_id = COALESCE(NEW.org_id, OLD.org_id)
   AND (p.status IN ('issued','superseded')
    OR (p.status IN ('closed','cancelled') AND p.issued_at IS NOT NULL))
   AND p.id IN (CASE WHEN TG_OP <> 'INSERT' THEN OLD.po_id END,
                CASE WHEN TG_OP <> 'DELETE' THEN NEW.po_id END)) INTO frozen;
 IF frozen THEN
  RAISE EXCEPTION 'issued_is_immutable: the lines of an issued purchase order cannot change'
   USING ERRCODE = 'check_violation';
 END IF;
 RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END $$;
"""

# irreversible: the recorded conversions (the history table and every base_* value) are lost on down
DOWNGRADE_HEAD = """
DROP TRIGGER purchase_order_base_frozen ON purchase_order;
DROP FUNCTION purchase_order_base_frozen();
"""
DOWNGRADE_TAIL = """
DROP TABLE po_base_conversion;
ALTER TABLE po_line DROP COLUMN line_total_base;
ALTER TABLE purchase_order
 DROP CONSTRAINT purchase_order_base_all_or_none,
 DROP CONSTRAINT purchase_order_base_frozen_stage,
 DROP COLUMN base_currency, DROP COLUMN base_rate, DROP COLUMN base_rate_date,
 DROP COLUMN base_rate_source, DROP COLUMN base_stage, DROP COLUMN base_total,
 DROP COLUMN base_frozen_at;
"""


def _0090() -> str:
    path = Path(__file__).with_name("20261108_0090_po_terminal_immutable.py")
    spec = importlib.util.spec_from_file_location("_po_terminal_immutable_0090", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return str(module.UPGRADE_SQL)


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_HEAD)
    connection.execute(_0090())  # the functions first: they name no base_* column once restored
    connection.execute(DOWNGRADE_TAIL)
