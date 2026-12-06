"""A tag stores one of 14 pre-verified swatch ids, assigned once from its name (E16-S08, TAG-008/009)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261203_0123"
down_revision = "20261203_0122"

# The array order is MASTER §2.4's and is frozen by golden vectors. `*` and `+`, not `<<` / `|`:
# Postgres gives every non-arithmetic operator one precedence.
UPGRADE_SQL = """
CREATE FUNCTION tag_swatch(tag_name text) RETURNS text LANGUAGE sql STRICT AS $fn$
 SELECT (ARRAY['slate','blue','azure','cyan','teal','green','lime','gold',
               'amber','orange','rose','magenta','violet','indigo'])
  [1 + ((get_byte(h, 0)::bigint * 16777216 + get_byte(h, 1) * 65536
         + get_byte(h, 2) * 256 + get_byte(h, 3)) % 14)::int]
 FROM (SELECT sha256(convert_to(tag_name, 'UTF8')) AS h) AS digest
$fn$;
ALTER TABLE label_tag ADD COLUMN swatch text CONSTRAINT label_tag_swatch CHECK (swatch IN
 ('slate','blue','azure','cyan','teal','green','lime','gold','amber','orange','rose','magenta','violet','indigo'));
DO $migration$
DECLARE org uuid;
BEGIN
 FOR org IN SELECT id FROM organization LOOP
  PERFORM set_config('app.org_id', org::text, true);
  UPDATE label_tag SET swatch = tag_swatch(name) WHERE org_id = org;
 END LOOP;
END
$migration$;
ALTER TABLE label_tag ALTER COLUMN swatch SET NOT NULL;
CREATE FUNCTION label_tag_default_swatch() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
 NEW.swatch := coalesce(NEW.swatch, tag_swatch(NEW.name));
 RETURN NEW;
END
$fn$;
CREATE TRIGGER label_tag_default_swatch BEFORE INSERT ON label_tag
 FOR EACH ROW EXECUTE FUNCTION label_tag_default_swatch();
"""

# irreversible: drops every chosen swatch; a re-up re-derives from current names.
DOWNGRADE_SQL = """
DROP TRIGGER label_tag_default_swatch ON label_tag;
DROP FUNCTION label_tag_default_swatch();
ALTER TABLE label_tag DROP COLUMN swatch;
DROP FUNCTION tag_swatch(text);
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
