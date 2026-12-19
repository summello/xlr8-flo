# Attachment scanning (E19-S04)

Every upload passes the basic checks (allow-list, signature, size, macro refusal). With the hash
lookup **on**, it also meets one reputation lookup. Requirements: COL-005, COL-007, ACC-009, D-14.

## What happens to an upload

| Lookup answer | Result |
|---|---|
| Off (no key) | Stored as `basic_checks_passed`, downloadable. No outbound call. |
| Known malware | Refused with "This file matches known malware and was not stored." Nothing stored; audit `attachment.refused`, reason `known_malware`. |
| Not known | `basic_checks_passed`. This is **not** "clean": a file nobody has reported is not a safe file. |
| Timeout, error, rate limit | Stored as `pending`, cannot be opened (409 `file_unavailable`). The job `attachment-reputation` retries (five attempts, queue backoff) and settles it to `basic_checks_passed` or `quarantined`. |

A quarantined file cannot be opened by anyone, and its uploader gets one in-app notice
(`attachment.quarantined`, no file name). Releasing a quarantined file by hand is not built.

Only the SHA-256 leaves the system, to abuse.ch MalwareBazaar (`mb-api.abuse.ch`). Never the file,
its name or the tenant. List it as a subprocessor for E20-S01 with that scope.

## Terms and residual risk

MalwareBazaar is free under fair use, but **commercial use may require a paid Spamhaus subscription**.
Read the abuse.ch terms before turning it on. Residual risk with it on: a new or targeted file has no
reputation and passes as `basic_checks_passed`. External sharing stays off for the same reason: vendor-marked
PO files are not sent (D-M2-8).

## Turn it on

The key is not wired into the deploy on purpose (a `--set-secrets` entry naming a missing secret fails the release).

1. Create the secret `flo-malware-hash-api-key` and grant `flo-runtime` access, as `infra/SETUP.md` does for the others.
2. Open one pull request adding `MALWARE_HASH_API_KEY=flo-malware-hash-api-key:latest` to `--set-secrets`
   in `.github/workflows/ci.yml` and to `REQUIRED_SECRET_REFERENCES` in `check_deploy_resources.py`.

A secret added by hand on the Cloud Run service is dropped by the next deploy.

## attachment_scan_stuck

- **Severity:** warning. **Owner:** operator.
- **Means:** five lookup attempts got no answer, so an upload is still `pending` and cannot be opened.
- **Check:** the log record's `org_id` and `version_id`; that the key is valid and `mb-api.abuse.ch` answers.
- **Do:** fix the key or wait out the outage, then ask the uploader to upload the file again. Nothing re-queues it.

## Path to full antivirus

`Scanner`, `ScanVerdict` and `BasicChecksScanner` are unchanged. The lookup is its own port
(`HashReputation` in `kernel/ports/scan.py`). A full AV adapter widens `ScanVerdict` with `clean` and
`pending`, values the `scan_status` column already allows. Full AV is a hard gate at graduation (D-14).
