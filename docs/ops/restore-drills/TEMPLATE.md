# Restore drill ${MONTH}

Rendered by `.github/workflows/restore-drill.yml` (`envsubst`). Do not edit by hand.

| | |
|---|---|
| Backup key | `${BACKUP_KEY}` |
| Backup bytes | ${BACKUP_BYTES} |
| Backup sha256 | `${BACKUP_SHA}` |
| Backup finished at | ${BACKUP_FINISHED} |
| Restore duration (s) | ${RESTORE_SECONDS} |
| `pg_restore` exit | ${PG_RESTORE_EXIT} |
| Reconciled organizations | ${ORGANIZATIONS} |
| Drift rows | ${DRIFT_ROWS} |
| Rows: project | ${COUNT_project} |
| Rows: ledger_entry | ${COUNT_ledger_entry} |
| Rows: purchase_order | ${COUNT_purchase_order} |
| Rows: audit_log | ${COUNT_audit_log} |
| Rows: attachment_version | ${COUNT_attachment_version} |
| Attachments sampled / verified | ${SAMPLED} / ${VERIFIED} |
| Workflow run | ${RUN_URL} |
| Git sha | `${GIT_SHA}` |
