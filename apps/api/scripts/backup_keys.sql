-- E18-S11: the object keys the nightly backup may copy. The bucket also holds report exports and
-- full-tenant export ZIPs, which must never reach flo-backups, so only listed keys are copied.
-- A role that cannot bypass row-level security errors here instead of silently listing nothing.
SET row_security = off;

-- Objects a tenant deletion removed are left out; the kept types equal
-- retention_map.KEPT_ATTACHMENTS (a test holds them equal).
SELECT v.storage_key
  FROM attachment_version v
  JOIN attachment a ON a.org_id = v.org_id AND a.id = v.attachment_id
 WHERE NOT (a.org_id IN (SELECT org_id FROM tenant_deletion)
            AND a.document_type NOT IN ('purchase_order', 'manual_actual', 'bid', 'award'))
UNION
SELECT id::text FROM import_batch
ORDER BY 1;
