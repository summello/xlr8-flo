# Restore drills (OPS-003, REL-006)

On the 1st of each month at 03:00 UTC `.github/workflows/restore-drill.yml` restores the latest
encrypted backup into a throwaway Postgres, reconciles every tenant, verifies 50 sampled attachments
by hash, and commits one evidence file per month, `YYYY-MM.md`, rendered from `TEMPLATE.md`.

The evidence lives on the **`ops/restore-drills`** branch, not here: `main` takes no direct push.
Browse it at `https://github.com/<owner>/<repo>/tree/ops/restore-drills/docs/ops/restore-drills`.
A drill that fails writes no evidence and fails the run; GitHub mails the repository owner.
Setup and manual runs: `infra/SETUP.md`, "Backups and restore drills".
