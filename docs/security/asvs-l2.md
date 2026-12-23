# OWASP ASVS 5.0.0 Level 2 self-assessment (SEC-001)

Story E19-S02, assessed on the code of 17 Dec 2026 against [`asvs-5.0.0.csv`](asvs-5.0.0.csv): every Level 1 and
Level 2 requirement, 253 rows. Level 3 is out of scope. A `pass` means the cited code was read or the cited
test exists; `apps/api/tests/gates/test_asvs.py` checks ids, statuses and that every cited path and test exists.
Nothing was tested against production; account-side settings are `planned` with owner `operator`.

## Summary

| Status | Rows |
|---|---|
| pass | 125 |
| fail | 43 |
| n/a | 72 |
| planned | 13 |

No open `critical` or `high`.

### Fail

- medium: V1.2.2, V3.3.1, V3.3.3, V3.7.2, V6.1.1, V6.2.2, V6.2.3, V6.3.3, V7.4.5, V7.5.1, V13.2.1, V14.1.1, V14.1.2, V14.2.1, V14.2.2, V14.3.2, V16.2.1, V16.2.4, V16.3.2
- low: V2.1.1, V2.1.2, V2.1.3, V3.4.3, V5.1.1, V6.1.2, V6.2.11, V6.5.5, V7.1.1, V7.1.2, V7.4.3, V7.5.2, V8.1.2, V11.1.1, V11.2.2, V13.1.1, V13.2.5, V14.2.4, V15.1.1, V15.1.3, V15.2.3, V15.3.2, V16.1.1, V16.3.3

### Planned

- V4.1.2 (low, operator)
- V5.4.3 (medium, E19-S04)
- V12.1.1 (medium, operator)
- V12.1.2 (low, operator)
- V12.2.1 (medium, operator)
- V12.2.2 (low, operator)
- V12.3.1 (medium, operator)
- V12.3.2 (medium, operator)
- V13.2.2 (medium, operator)
- V13.2.3 (low, operator)
- V13.3.2 (low, operator)
- V13.4.3 (low, operator)
- V15.2.1 (low, E19-S04)

### Fixed during this assessment

- High (V11.3.3, V14.2.4): `POST /api/v1/auth/mfa/enroll` stored its response, the TOTP seed and all recovery codes in
  plaintext, in `idempotency_key` for 24 hours. The route now bypasses idempotency storage
  (`apps/api/tests/security/test_mfa_enrolment_not_stored.py`).

## Requirements

### V1 Encoding and Sanitization

| Id | Level | Status | Severity | Owner | Evidence or reason |
|---|---|---|---|---|---|
| V1.1.1 | 2 | pass | - | - | `apps/api/src/flo/kernel/identity/policy.py` `apps/api/tests/identity/test_policy.py::test_unicode_is_nfkc_normalized_without_trimming_whitespace` |
| V1.1.2 | 2 | pass | - | - | `apps/api/src/flo/modules/reporting/render.py` `apps/api/tests/reporting/test_export_render.py::test_names_are_inert` |
| V1.2.1 | 1 | pass | - | - | `apps/api/tests/reporting/test_export_render.py::test_names_are_inert` `apps/api/tests/security/test_asvs_claims.py::test_web_source_has_no_raw_html_eval_or_post_message` |
| V1.2.2 | 1 | fail | medium | - | Built URLs are encoded and the SPA links only same-origin paths, but `safeReturn` returns `//host` for the input `/.//host`, which the organisation chooser passes to `location.assign`. |
| V1.2.3 | 1 | pass | - | - | `apps/api/tests/security/test_asvs_claims.py::test_web_source_has_no_raw_html_eval_or_post_message` `apps/api/src/flo/modules/reporting/render.py` |
| V1.2.4 | 1 | pass | - | - | `apps/api/src/flo/kernel/db/repo.py` `apps/api/src/flo/modules/customfields/search.py` `apps/api/tests/isolation/test_cross_tenant_sweep.py::test_b_reads_and_writes_every_route_with_a_ids_and_changes_nothing` |
| V1.2.5 | 1 | pass | - | - | `apps/api/tests/security/test_asvs_claims.py::test_api_source_has_no_dynamic_execution_or_unsafe_deserialisation` |
| V1.2.6 | 2 | n/a | - | - | No LDAP directory is used. |
| V1.2.7 | 2 | n/a | - | - | No XPath queries are built. |
| V1.2.8 | 2 | n/a | - | - | No LaTeX processor is used. |
| V1.2.9 | 2 | n/a | - | - | No regular expression is built from user input. |
| V1.3.1 | 1 | n/a | - | - | No WYSIWYG or HTML input is accepted; all text is rendered as text. |
| V1.3.2 | 1 | pass | - | - | `apps/api/tests/security/test_asvs_claims.py::test_api_source_has_no_dynamic_execution_or_unsafe_deserialisation` `apps/api/tests/security/test_asvs_claims.py::test_web_source_has_no_raw_html_eval_or_post_message` |
| V1.3.3 | 2 | pass | - | - | `apps/api/src/flo/modules/collaboration/scan_rules.py` `apps/api/tests/kernel/test_scan.py::test_safe_name_preserves_extension_and_strips_paths_controls` |
| V1.3.4 | 2 | pass | - | - | `apps/api/tests/kernel/test_scan.py::test_refused_signatures` `apps/api/src/flo/modules/collaboration/scan_rules.py` |
| V1.3.5 | 2 | n/a | - | - | No user-supplied Markdown, CSS or expression language is interpreted. |
| V1.3.6 | 2 | pass | - | - | `apps/api/src/flo/kernel/config.py` `apps/api/src/flo/kernel/adapters/resend.py` |
| V1.3.7 | 2 | pass | - | - | `apps/api/src/flo/modules/reporting/render.py` `apps/api/tests/security/test_asvs_claims.py::test_api_source_has_no_dynamic_execution_or_unsafe_deserialisation` |
| V1.3.8 | 2 | n/a | - | - | No JNDI (not a Java application). |
| V1.3.9 | 2 | n/a | - | - | No memcache. |
| V1.3.10 | 2 | pass | - | - | `apps/api/src/flo/modules/vendors/eligibility.py` `apps/api/src/flo/modules/notifications/catalogue.py` |
| V1.3.11 | 2 | pass | - | - | `apps/api/src/flo/kernel/adapters/resend.py` `apps/api/tests/kernel/test_outbox.py::test_adapters_set_the_subject_only_when_given_and_refuse_header_injection` |
| V1.4.1 | 2 | n/a | - | - | Python and TypeScript are memory-safe with arbitrary-precision or checked numbers; no native code is written. |
| V1.4.2 | 2 | n/a | - | - | Python and TypeScript are memory-safe with arbitrary-precision or checked numbers; no native code is written. |
| V1.4.3 | 2 | n/a | - | - | Python and TypeScript are memory-safe with arbitrary-precision or checked numbers; no native code is written. |
| V1.5.1 | 1 | pass | - | - | `apps/api/tests/imports/test_xlsx_safety.py::test_xlsx_rejects_planted_unsafe_content` `apps/api/src/flo/modules/imports/xlsx_reader.py` |
| V1.5.2 | 2 | pass | - | - | `apps/api/tests/security/test_asvs_claims.py::test_api_source_has_no_dynamic_execution_or_unsafe_deserialisation` |

### V2 Validation and Business Logic

| Id | Level | Status | Severity | Owner | Evidence or reason |
|---|---|---|---|---|---|
| V2.1.1 | 1 | fail | low | - | Validation rules live in Pydantic schemas and story packets; no single document defines them. |
| V2.1.2 | 2 | fail | low | - | Cross-field rules are in the code and packets, not documented as a set. |
| V2.1.3 | 2 | fail | low | - | Plan limits are documented (docs/ops/plans.md); other business limits are not. |
| V2.2.1 | 1 | pass | - | - | `apps/api/src/flo/kernel/errors/handler.py` `apps/api/tests/kernel/test_errors.py::test_validation_uses_field_paths_without_echoing_submitted_input` |
| V2.2.2 | 1 | pass | - | - | `apps/api/tests/isolation/test_real_sessions.py::test_real_session_bootstrap_login_tenancy_and_idempotency` `apps/api/src/flo/api/imports.py` |
| V2.2.3 | 2 | pass | - | - | `apps/api/src/flo/modules/budget/ledger_rules.py` `apps/api/tests/budget/test_ledger_schema.py::test_python_rules_equal_parsed_sql_and_database` |
| V2.3.1 | 1 | pass | - | - | `apps/api/tests/approvals/test_decisions.py::test_assignment_final_step_and_adapter_guard` `apps/api/src/flo/modules/approvals/service.py` |
| V2.3.2 | 2 | pass | - | - | `apps/api/tests/budget/test_concurrency.py::test_concurrent_reservation_cannot_overspend` |
| V2.3.3 | 2 | pass | - | - | `apps/api/tests/kernel/test_outbox.py::test_business_change_and_outbox_row_commit_or_roll_back_together` `apps/api/tests/approvals/test_decisions.py::test_callback_insufficient_budget_rolls_back_every_effect` |
| V2.3.4 | 2 | pass | - | - | `apps/api/tests/budget/test_concurrency.py::test_lock_precedes_availability_validation` |
| V2.4.1 | 2 | pass | - | - | Sign-in, reset, MFA, signup, invitation, search, import, export, upload and the email webhook are throttled; the edge rule is in `docs/ops/security-operations.md`. `apps/api/tests/security/test_throttle.py::test_exactly_the_named_routes_are_throttled` |

### V3 Web Frontend Security

| Id | Level | Status | Severity | Owner | Evidence or reason |
|---|---|---|---|---|---|
| V3.2.1 | 1 | pass | - | - | `apps/api/src/flo/api/collaboration.py` `apps/api/tests/collaboration/test_attachments.py::test_download_headers_checksum_versions_soft_delete_and_audit` `apps/api/tests/session/test_http.py::test_all_seven_headers_are_present_by_name_even_on_errors` |
| V3.2.2 | 1 | pass | - | - | `apps/api/tests/security/test_asvs_claims.py::test_web_source_has_no_raw_html_eval_or_post_message` |
| V3.3.1 | 1 | fail | medium | - | The session cookie is `__Host-`; the readable CSRF cookie `flo_csrf` is Secure but has neither prefix. |
| V3.3.2 | 2 | pass | - | - | `apps/api/src/flo/kernel/session/csrf.py` `apps/api/tests/session/test_http.py::test_login_sets_exact_secure_cookie_attributes_and_rotates_existing_session` |
| V3.3.3 | 2 | fail | medium | - | `flo_csrf` has no `__Host-` prefix. Forging the header still needs a CORS preflight, which the API never grants. |
| V3.3.4 | 2 | pass | - | - | `apps/api/tests/session/test_http.py::test_login_sets_exact_secure_cookie_attributes_and_rotates_existing_session` |
| V3.4.1 | 1 | pass | - | - | `apps/api/src/flo/kernel/session/middleware.py` `apps/web/public/_headers` `apps/web/src/security-headers.test.ts` |
| V3.4.2 | 1 | pass | - | - | `apps/api/tests/test_health.py::test_api_emits_no_cors_headers_or_middleware` |
| V3.4.3 | 2 | fail | low | - | Both policies set `object-src 'none'`, but `base-uri` is `'self'` where the requirement asks `'none'`. |
| V3.4.4 | 2 | pass | - | - | `apps/api/tests/session/test_http.py::test_all_seven_headers_are_present_by_name_even_on_errors` `apps/web/public/_headers` |
| V3.4.5 | 2 | pass | - | - | `apps/api/tests/session/test_http.py::test_all_seven_headers_are_present_by_name_even_on_errors` `apps/web/public/_headers` |
| V3.4.6 | 2 | pass | - | - | `apps/api/tests/session/test_http.py::test_all_seven_headers_are_present_by_name_even_on_errors` `apps/web/public/_headers` |
| V3.5.1 | 1 | pass | - | - | `apps/api/tests/session/test_http.py::test_every_unsafe_method_rejects_missing_and_mismatched_csrf` |
| V3.5.2 | 1 | pass | - | - | `apps/api/tests/session/test_http.py::test_every_unsafe_method_rejects_missing_and_mismatched_csrf` `apps/api/tests/test_health.py::test_api_emits_no_cors_headers_or_middleware` |
| V3.5.3 | 1 | pass | - | - | `apps/api/src/flo/kernel/session/csrf.py` `apps/api/tests/session/test_http.py::test_every_unsafe_method_rejects_missing_and_mismatched_csrf` |
| V3.5.4 | 2 | pass | - | - | `docs/claude-plan.md` `infra/cloudflare/wrangler.toml` |
| V3.5.5 | 2 | pass | - | - | `apps/api/tests/security/test_asvs_claims.py::test_web_source_has_no_raw_html_eval_or_post_message` |
| V3.7.1 | 2 | pass | - | - | `apps/web/package.json` |
| V3.7.2 | 2 | fail | medium | - | Same defect as 1.2.2: a crafted `return` value reaches `location.assign` as a protocol-relative URL. |

### V4 API and Web Service

| Id | Level | Status | Severity | Owner | Evidence or reason |
|---|---|---|---|---|---|
| V4.1.1 | 1 | pass | - | - | `apps/api/src/flo/kernel/errors/handler.py` `apps/api/tests/kernel/test_errors.py::test_all_emitted_4xx_and_5xx_responses_are_problem_json_with_recovery_on_4xx` |
| V4.1.2 | 2 | planned | low | operator | Cloudflare `Always Use HTTPS` redirects API calls too; confirm or limit it to pages (`docs/ops/security-operations.md`). |
| V4.1.3 | 2 | pass | - | - | `apps/web/worker/api-proxy.ts` `apps/api/tests/session/test_client_address.py::test_trusted_address_boundary` |
| V4.2.1 | 2 | pass | - | - | `apps/api/tests/security/test_asvs_claims.py::test_the_server_parser_refuses_ambiguous_message_lengths` |
| V4.3.1 | 2 | n/a | - | - | No GraphQL or data-layer expression language. |
| V4.3.2 | 2 | n/a | - | - | No GraphQL. |
| V4.4.1 | 1 | n/a | - | - | No WebSockets. |
| V4.4.2 | 2 | n/a | - | - | No WebSockets. |
| V4.4.3 | 2 | n/a | - | - | No WebSockets. |
| V4.4.4 | 2 | n/a | - | - | No WebSockets. |

### V5 File Handling

| Id | Level | Status | Severity | Owner | Evidence or reason |
|---|---|---|---|---|---|
| V5.1.1 | 2 | fail | low | - | Allowed types and the 10 MiB limit are enforced in code but not written down with malicious-file behaviour. |
| V5.2.1 | 1 | pass | - | - | `apps/api/src/flo/kernel/multipart.py` `apps/api/tests/imports/test_upload.py::test_oversized_stream_stops_before_reading_the_rest` `apps/api/tests/collaboration/test_attachments.py::test_size_boundary_multipart_and_opaque_key` |
| V5.2.2 | 1 | pass | - | - | `apps/api/tests/kernel/test_scan.py::test_allowed_signatures` `apps/api/tests/kernel/test_scan.py::test_refused_signatures` |
| V5.2.3 | 2 | pass | - | - | `apps/api/tests/imports/test_xlsx_safety.py::test_uncompressed_size_checked_before_read` `apps/api/tests/imports/test_xlsx_safety.py::test_member_count_limit` `apps/api/src/flo/modules/collaboration/scan_rules.py` |
| V5.3.1 | 1 | pass | - | - | `apps/api/src/flo/kernel/ports/storage.py` `apps/api/tests/kernel/test_storage.py::test_object_round_trips_through_storage_port_and_remains_private` |
| V5.3.2 | 1 | pass | - | - | `apps/api/tests/kernel/test_storage.py::test_user_filename_cannot_be_used_as_a_storage_key` |
| V5.4.1 | 2 | pass | - | - | `apps/api/src/flo/api/collaboration.py` `apps/api/tests/kernel/test_scan.py::test_safe_name_preserves_extension_and_strips_paths_controls` |
| V5.4.2 | 2 | pass | - | - | `apps/api/src/flo/api/collaboration.py` `apps/api/tests/collaboration/test_attachments.py::test_download_headers_checksum_versions_soft_delete_and_audit` |
| V5.4.3 | 2 | planned | medium | E19-S04 | No antivirus or reputation check; accepted compensating controls under D-14 until then. |

### V6 Authentication

| Id | Level | Status | Severity | Owner | Evidence or reason |
|---|---|---|---|---|---|
| V6.1.1 | 1 | fail | medium | - | Limits are listed in threat-models.md, but the per-email window lets a third party lock an account for 15 minutes; no mitigation is documented. |
| V6.1.2 | 2 | fail | low | - | No context-specific word list is documented. |
| V6.1.3 | 2 | pass | - | - | `docs/security/threat-models.md` |
| V6.2.1 | 1 | pass | - | - | `apps/api/tests/identity/test_policy.py::test_fifteen_lowercase_characters_pass_and_fourteen_fail` `apps/api/tests/identity/test_policy.py::test_mfa_policy_uses_eight_character_minimum` |
| V6.2.2 | 1 | fail | medium | - | A password can be changed only through the reset API; the SPA has no change or reset screen. |
| V6.2.3 | 1 | fail | medium | - | No change-password function that takes the current and the new password. |
| V6.2.4 | 1 | pass | - | - | `apps/api/tests/identity/test_policy.py::test_compromised_password_is_rejected_regardless_of_length` `apps/api/tests/identity/test_policy.py::test_bundled_blocklist_contains_exactly_one_hundred_thousand_hashes` |
| V6.2.5 | 1 | pass | - | - | `apps/api/tests/identity/test_policy.py::test_policy_has_no_composition_rule` |
| V6.2.6 | 1 | pass | - | - | `apps/web/src/features/auth/Screens.tsx` |
| V6.2.7 | 1 | pass | - | - | `apps/web/src/features/auth/Screens.tsx` |
| V6.2.8 | 1 | pass | - | - | `apps/api/src/flo/kernel/identity/policy.py` `apps/api/tests/identity/test_policy.py::test_unicode_is_nfkc_normalized_without_trimming_whitespace` |
| V6.2.9 | 2 | pass | - | - | `apps/api/tests/identity/test_policy.py::test_maximum_is_a_256_character_dos_bound` |
| V6.2.10 | 2 | pass | - | - | `apps/api/tests/identity/test_policy.py::test_policy_has_no_composition_rule` `apps/api/src/flo/kernel/identity/policy.py` |
| V6.2.11 | 2 | fail | low | - | No context-specific word list is applied to new passwords. |
| V6.2.12 | 2 | pass | - | - | `apps/api/src/flo/kernel/identity/policy.py` `apps/api/tests/identity/test_policy.py::test_compromised_password_is_rejected_regardless_of_length` |
| V6.3.1 | 1 | pass | - | - | `apps/api/tests/identity/test_throttle.py::test_identity_limit_uniformity_expiry_and_no_argon2` `apps/api/tests/identity/test_mfa.py::test_repeated_failures_lock_only_the_factor_and_append_security_events` |
| V6.3.2 | 1 | pass | - | - | `apps/api/src/flo/modules/org/bootstrap.py` |
| V6.3.3 | 2 | fail | medium | - | MFA is mandatory for privileged roles only (AUTH-006); other users may sign in with a password of at least 15 characters. |
| V6.3.4 | 2 | pass | - | - | `docs/security/threat-models.md` `apps/api/tests/identity/test_invitations.py::test_mfa_pending_session_cannot_accept` |
| V6.4.1 | 1 | pass | - | - | `apps/api/tests/identity/test_invitations.py::test_new_accept_session_role_membership_and_single_use` `apps/api/tests/identity/test_reset.py::test_token_is_256_bits_hashed_at_rest_and_confined_to_expiring_outbox` |
| V6.4.2 | 1 | pass | - | - | `apps/api/src/flo/api/auth.py` |
| V6.4.3 | 2 | pass | - | - | `apps/api/tests/identity/test_reset.py::test_token_works_once_and_success_revokes_every_session` `apps/api/src/flo/kernel/identity/mfa_middleware.py` |
| V6.4.4 | 2 | n/a | - | - | No in-product factor replacement for a lost device exists; only the one-time recovery codes restore access. |
| V6.5.1 | 2 | pass | - | - | `apps/api/tests/identity/test_mfa.py::test_totp_drift_window_and_consumed_time_steps_are_enforced` `apps/api/tests/identity/test_mfa.py::test_recovery_code_is_single_use_and_warns_at_three_remaining` |
| V6.5.2 | 2 | pass | - | - | `apps/api/src/flo/kernel/identity/mfa.py` `apps/api/tests/identity/test_mfa.py::test_enrollment_secret_is_encrypted_and_activation_requires_a_real_code` |
| V6.5.3 | 2 | pass | - | - | `apps/api/src/flo/kernel/identity/mfa.py` |
| V6.5.4 | 2 | pass | - | - | `apps/api/src/flo/kernel/identity/mfa.py` |
| V6.5.5 | 2 | fail | low | - | TOTP accepts one step of drift each way, so a code lives up to 90 s; reset links live 30 minutes. |
| V6.6.1 | 2 | n/a | - | - | No SMS or telephone one-time codes. |
| V6.6.2 | 2 | n/a | - | - | No out-of-band authentication factor. |
| V6.6.3 | 2 | n/a | - | - | No out-of-band authentication factor. |
| V6.8.1 | 2 | n/a | - | - | No external identity provider (Phase 2 SSO). |
| V6.8.2 | 2 | n/a | - | - | No external identity provider (Phase 2 SSO). |
| V6.8.3 | 2 | n/a | - | - | No external identity provider (Phase 2 SSO). |
| V6.8.4 | 2 | n/a | - | - | No external identity provider (Phase 2 SSO). |

### V7 Session Management

| Id | Level | Status | Severity | Owner | Evidence or reason |
|---|---|---|---|---|---|
| V7.1.1 | 2 | fail | low | - | Timeouts are recorded (8 h idle, 12 h absolute) with no written justification against NIST SP 800-63B. |
| V7.1.2 | 2 | fail | low | - | Concurrent sessions are unlimited; documented as fact in threat-models.md, with no decided behaviour. |
| V7.1.3 | 2 | n/a | - | - | No federation. |
| V7.2.1 | 1 | pass | - | - | `apps/api/src/flo/kernel/session/middleware.py` `apps/api/tests/session/test_store.py::test_token_is_256_bits_and_only_its_sha256_hash_is_stored` |
| V7.2.2 | 1 | pass | - | - | `apps/api/tests/session/test_store.py::test_every_privilege_change_rotates_id_and_token_and_revokes_the_old_row` |
| V7.2.3 | 1 | pass | - | - | `apps/api/tests/session/test_store.py::test_token_is_256_bits_and_only_its_sha256_hash_is_stored` |
| V7.2.4 | 1 | pass | - | - | `apps/api/tests/session/test_http.py::test_login_sets_exact_secure_cookie_attributes_and_rotates_existing_session` |
| V7.3.1 | 2 | pass | - | - | `apps/api/tests/session/test_store.py::test_idle_timeout_expires_an_inactive_session` |
| V7.3.2 | 2 | pass | - | - | `apps/api/tests/session/test_store.py::test_idle_timeout_refreshes_on_activity_but_absolute_timeout_never_moves` |
| V7.4.1 | 1 | pass | - | - | `apps/api/tests/session/test_http.py::test_listing_revocation_and_revoke_all_others_take_effect_on_next_request` |
| V7.4.2 | 1 | pass | - | - | `apps/api/src/flo/modules/identity/service.py` `apps/api/src/flo/kernel/session/store.py` |
| V7.4.3 | 2 | fail | low | - | After a factor change the user can revoke other sessions from the account menu one at a time; no prompt and no "end all others" control. |
| V7.4.4 | 2 | pass | - | - | `apps/web/src/features/auth/AccountMenu.tsx` |
| V7.4.5 | 2 | fail | medium | - | An administrator can end a user's sessions only by deactivating the account. |
| V7.5.1 | 2 | fail | medium | - | MFA enrolment asks for the password only, also when it replaces an active factor. |
| V7.5.2 | 2 | fail | low | - | Users can list and revoke sessions, without authenticating again. |
| V7.6.1 | 2 | n/a | - | - | No relying party or identity provider. |
| V7.6.2 | 2 | pass | - | - | `apps/api/src/flo/api/auth.py` `apps/api/src/flo/api/invitations.py` |

### V8 Authorization

| Id | Level | Status | Severity | Owner | Evidence or reason |
|---|---|---|---|---|---|
| V8.1.1 | 1 | pass | - | - | `docs/requirements.md` `docs/m1-conventions.md` `docs/ops/authorization.md` `apps/api/src/flo/modules/identity/explain.py` |
| V8.1.2 | 2 | fail | low | - | Field-level rules (vendor sensitive fields, sealed bids) are enforced but not documented as a set. |
| V8.2.1 | 1 | pass | - | - | `apps/api/src/flo/kernel/authz.py` `apps/api/tests/authz/test_enforcement.py::test_route_guard_rejects_a_planted_unclassified_route_then_passes` |
| V8.2.2 | 1 | pass | - | - | `apps/api/tests/authz/test_enforcement.py::test_bu_authorization_returns_404_outside_scope_and_403_for_missing_action` `apps/api/tests/isolation/test_cross_tenant_sweep.py::test_b_reads_and_writes_every_route_with_a_ids_and_changes_nothing` |
| V8.2.3 | 2 | pass | - | - | `apps/api/tests/vendors/test_sensitive.py::test_list_and_detail_carry_only_the_masked_form` `apps/api/tests/sourcing/test_sealed.py::test_no_bid_figure_leaves_the_server_before_the_deadline_for_any_role` |
| V8.3.1 | 1 | pass | - | - | `apps/api/src/flo/kernel/authz.py` `apps/api/tests/vendors/test_sensitive.py::test_reveal_is_refused_by_the_server_for_every_other_role` |
| V8.4.1 | 2 | pass | - | - | `apps/api/tests/isolation/test_cross_tenant_sweep.py::test_b_reads_and_writes_every_route_with_a_ids_and_changes_nothing` `apps/api/tests/isolation/test_rls.py::test_rls_alone_hides_foreign_rows` |

### V9 Self-contained Tokens

| Id | Level | Status | Severity | Owner | Evidence or reason |
|---|---|---|---|---|---|
| V9.1.1 | 1 | n/a | - | - | No self-contained tokens: sessions and links are opaque random values looked up server-side. |
| V9.1.2 | 1 | n/a | - | - | No self-contained tokens: sessions and links are opaque random values looked up server-side. |
| V9.1.3 | 1 | n/a | - | - | No self-contained tokens: sessions and links are opaque random values looked up server-side. |
| V9.2.1 | 1 | n/a | - | - | No self-contained tokens: sessions and links are opaque random values looked up server-side. |
| V9.2.2 | 2 | n/a | - | - | No self-contained tokens: sessions and links are opaque random values looked up server-side. |
| V9.2.3 | 2 | n/a | - | - | No self-contained tokens: sessions and links are opaque random values looked up server-side. |
| V9.2.4 | 2 | n/a | - | - | No self-contained tokens: sessions and links are opaque random values looked up server-side. |

### V10 OAuth and OIDC

| Id | Level | Status | Severity | Owner | Evidence or reason |
|---|---|---|---|---|---|
| V10.1.1 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.1.2 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.2.1 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.2.2 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.3.1 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.3.2 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.3.3 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.3.4 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.4.1 | 1 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.4.2 | 1 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.4.3 | 1 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.4.4 | 1 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.4.5 | 1 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.4.6 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.4.7 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.4.8 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.4.9 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.4.10 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.4.11 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.5.1 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.5.2 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.5.3 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.5.4 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.5.5 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.6.1 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.6.2 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.7.1 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.7.2 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |
| V10.7.3 | 2 | n/a | - | - | No OAuth or OIDC client, resource server or provider (Phase 2 SSO). |

### V11 Cryptography

| Id | Level | Status | Severity | Owner | Evidence or reason |
|---|---|---|---|---|---|
| V11.1.1 | 2 | fail | low | - | No written key-management or rotation policy. |
| V11.1.2 | 2 | pass | - | - | `docs/security/threat-models.md` |
| V11.2.1 | 2 | pass | - | - | `apps/api/src/flo/kernel/identity/mfa.py` `apps/api/src/flo/kernel/identity/hashing.py` |
| V11.2.2 | 2 | fail | low | - | Argon2 parameters rehash on sign-in and MFA ciphertext is versioned, but there is no key-rotation or re-encryption path. |
| V11.2.3 | 2 | pass | - | - | `apps/api/src/flo/kernel/identity/mfa.py` `apps/api/src/flo/kernel/session/store.py` |
| V11.3.1 | 1 | pass | - | - | `apps/api/src/flo/kernel/identity/mfa.py` |
| V11.3.2 | 1 | pass | - | - | `apps/api/src/flo/kernel/identity/mfa.py` |
| V11.3.3 | 2 | pass | - | - | `apps/api/src/flo/kernel/identity/mfa.py` `apps/api/tests/security/test_mfa_enrolment_not_stored.py` |
| V11.4.1 | 1 | pass | - | - | `apps/api/src/flo/kernel/identity/mfa.py` `apps/api/src/flo/kernel/session/store.py` |
| V11.4.2 | 2 | pass | - | - | `apps/api/src/flo/kernel/identity/hashing.py` `apps/api/tests/identity/test_hashing.py::test_stored_hash_is_salted_argon2id_with_configured_parameters` |
| V11.4.3 | 2 | pass | - | - | `apps/api/src/flo/kernel/session/store.py` |
| V11.4.4 | 2 | n/a | - | - | No key is derived from a password; the MFA key is random. |
| V11.5.1 | 2 | pass | - | - | `apps/api/tests/session/test_store.py::test_token_is_256_bits_and_only_its_sha256_hash_is_stored` `apps/api/tests/identity/test_reset.py::test_token_is_256_bits_hashed_at_rest_and_confined_to_expiring_outbox` |
| V11.6.1 | 2 | pass | - | - | `apps/api/src/flo/kernel/identity/mfa.py` `infra/SETUP.md` |

### V12 Secure Communication

| Id | Level | Status | Severity | Owner | Evidence or reason |
|---|---|---|---|---|---|
| V12.1.1 | 1 | planned | medium | operator | Set the Cloudflare minimum TLS version to 1.2 (`docs/ops/security-operations.md`); not verifiable from the repository. |
| V12.1.2 | 2 | planned | low | operator | Cipher suites are Cloudflare account settings; confirm the recommended set. |
| V12.1.3 | 2 | n/a | - | - | No mTLS client-certificate authentication. |
| V12.2.1 | 1 | planned | medium | operator | HSTS is sent; `Always Use HTTPS` and Full (strict) are account settings to confirm. |
| V12.2.2 | 1 | planned | low | operator | Cloudflare and Google managed certificates; confirm on the live origin. |
| V12.3.1 | 2 | planned | medium | operator | HTTPS to providers; the database URL must carry `sslmode=require` or stricter, which the application does not enforce. |
| V12.3.2 | 2 | planned | medium | operator | HTTP clients verify certificates; `sslmode=require` does not verify the database certificate, so set `verify-full` in the production secret. |
| V12.3.3 | 2 | pass | - | - | `apps/web/worker/api-proxy.ts` `apps/web/src/api-proxy.test.ts` |
| V12.3.4 | 2 | pass | - | - | `apps/web/worker/api-proxy.ts` |

### V13 Configuration

| Id | Level | Status | Severity | Owner | Evidence or reason |
|---|---|---|---|---|---|
| V13.1.1 | 2 | fail | low | - | External services are named across docs/claude-plan.md and infra/SETUP.md; no single list of communication needs. |
| V13.2.1 | 2 | fail | medium | - | Service calls use static secrets (origin secret, database password, API keys), not short-term or certificate credentials. |
| V13.2.2 | 2 | planned | medium | operator | Tests run application connections as a login without `BYPASSRLS` (`apps/api/tests/isolation/test_restricted_login.py`). Switching production to that login is an operator step that is still open (`infra/SETUP.md`, "Database logins"). The API login owns its tables on purpose: it creates monthly audit partitions and their policies, and forced row-level security applies to the owner too. |
| V13.2.3 | 2 | planned | low | operator | No default credential is shipped; confirm production secrets were generated (infra/SETUP.md). |
| V13.2.4 | 2 | pass | - | - | `apps/api/src/flo/kernel/config.py` `apps/api/src/flo/kernel/adapters/resend.py` `apps/web/worker/api-proxy.ts` |
| V13.2.5 | 2 | fail | low | - | No network-level egress allow-list; outbound hosts are fixed in code only. |
| V13.3.1 | 2 | pass | - | - | `infra/SETUP.md` `.github/workflows/ci.yml` |
| V13.3.2 | 2 | planned | low | operator | Confirm the runtime identity can read only its own secrets, per secret and not project-wide. |
| V13.4.1 | 1 | pass | - | - | `.dockerignore` `apps/api/Containerfile` |
| V13.4.2 | 2 | pass | - | - | `apps/api/src/flo/api/health.py` `apps/api/tests/security/test_asvs_claims.py::test_trace_is_refused_and_api_documentation_is_not_served` |
| V13.4.3 | 2 | planned | low | operator | The API serves no files; confirm Pages and R2 expose no listing. |
| V13.4.4 | 2 | pass | - | - | `apps/api/tests/security/test_asvs_claims.py::test_trace_is_refused_and_api_documentation_is_not_served` |
| V13.4.5 | 2 | pass | - | - | `apps/api/tests/security/test_asvs_claims.py::test_trace_is_refused_and_api_documentation_is_not_served` `apps/api/tests/test_health.py::test_cloud_run_origin_authentication_hides_every_api_path` |

### V14 Data Protection

| Id | Level | Status | Severity | Owner | Evidence or reason |
|---|---|---|---|---|---|
| V14.1.1 | 2 | fail | medium | - | No data classification; only vendor bank and tax fields are treated as a sensitive class. |
| V14.1.2 | 2 | fail | medium | - | No documented protection requirements per data class. |
| V14.2.1 | 1 | fail | medium | - | Password-reset tokens travel in the query string (`/reset?token=`); invitation tokens in the path. |
| V14.2.2 | 2 | fail | medium | - | API responses other than attachment downloads set no `Cache-Control`; `errors.csv` has an extension Cloudflare caches by default. |
| V14.2.3 | 2 | pass | - | - | `apps/web/public/_headers` `apps/web/src/security-headers.test.ts` |
| V14.2.4 | 2 | fail | low | - | Controls exist for vendor fields, MFA seeds and tokens, but there is no classification to check them against. |
| V14.3.1 | 1 | pass | - | - | `apps/web/src/features/auth/AccountMenu.tsx` |
| V14.3.2 | 2 | fail | medium | - | No `Cache-Control: no-store` default on API responses. |
| V14.3.3 | 2 | pass | - | - | `apps/web/src/lib/theme.ts` `apps/web/src/components/grid/DataGrid.tsx` |

### V15 Secure Coding and Architecture

| Id | Level | Status | Severity | Owner | Evidence or reason |
|---|---|---|---|---|---|
| V15.1.1 | 1 | fail | low | - | No written remediation time frames for vulnerable or outdated components. |
| V15.1.2 | 2 | pass | - | - | `.github/workflows/ci.yml` |
| V15.1.3 | 2 | fail | low | - | Heavy operations (import, export, rollups) are queued or capped but not listed with their defences. |
| V15.2.1 | 1 | planned | low | E19-S04 | Image and dependency scans gate the deploy and CodeQL runs; without time frames (15.1.1) compliance cannot be judged. |
| V15.2.2 | 2 | pass | - | - | Imports and reports are queued and capped; synchronous export and upload are rate limited. `apps/api/src/flo/kernel/throttle.py` `apps/api/tests/reporting/test_export.py::test_sync_and_background_exports_share_one_window` |
| V15.2.3 | 2 | fail | low | - | The `/_dev` component gallery routes (fixture data only) ship in the production SPA bundle. |
| V15.3.1 | 1 | pass | - | - | `apps/api/tests/vendors/test_sensitive.py::test_list_and_detail_carry_only_the_masked_form` `apps/api/src/flo/api/auth.py` |
| V15.3.2 | 2 | fail | low | - | The urllib clients for the email provider, FX feed and metrics follow redirects; hosts are fixed and trusted. |
| V15.3.3 | 2 | pass | - | - | `apps/api/src/flo/modules/identity/schemas.py` `apps/api/tests/isolation/test_real_sessions.py::test_real_session_bootstrap_login_tenancy_and_idempotency` |
| V15.3.4 | 2 | pass | - | - | `apps/web/worker/api-proxy.ts` `apps/api/tests/session/test_client_address.py::test_spoof_regression_detects_unconditional_header_trust` |
| V15.3.5 | 2 | pass | - | - | `apps/api/src/flo/kernel/errors/handler.py` `apps/api/pyproject.toml` |
| V15.3.6 | 2 | pass | - | - | `apps/web/tsconfig.json` `apps/api/tests/security/test_asvs_claims.py::test_web_source_has_no_raw_html_eval_or_post_message` |
| V15.3.7 | 2 | pass | - | - | `apps/api/src/flo/api/imports.py` `apps/api/src/flo/kernel/multipart.py` |

### V16 Security Logging and Error Handling

| Id | Level | Status | Severity | Owner | Evidence or reason |
|---|---|---|---|---|---|
| V16.1.1 | 2 | fail | low | - | No log inventory. |
| V16.2.1 | 2 | fail | medium | - | No logging configuration: records reach stderr with the message only, without level, logger or correlation id. |
| V16.2.2 | 2 | pass | - | - | `apps/api/src/flo/kernel/audit/writer.py` `apps/api/tests/kernel/test_audit.py::test_writer_creates_month_partition_and_uses_utc_microsecond_timestamp` |
| V16.2.3 | 2 | pass | - | - | `apps/api/src/flo/kernel/logging.py` `apps/api/src/flo/kernel/audit/writer.py` |
| V16.2.4 | 2 | fail | medium | - | No structured or common log format; INFO records are dropped because no handler is configured. |
| V16.2.5 | 2 | pass | - | - | `apps/api/tests/identity/test_no_enumeration.py::test_passwords_do_not_appear_in_results_errors_logs_or_stored_rows` `apps/api/tests/notifications/test_no_sensitive_logs.py::test_no_notification_path_logs_sensitive_values` `apps/api/tests/vendors/test_sensitive.py::test_the_reveal_response_is_not_logged` |
| V16.3.1 | 2 | pass | - | - | `apps/api/src/flo/kernel/identity/throttle.py` `apps/api/tests/identity/test_mfa.py::test_repeated_failures_lock_only_the_factor_and_append_security_events` `apps/api/tests/identity/test_throttle.py::test_concurrent_failures_keep_every_row_and_purge` |
| V16.3.2 | 2 | fail | medium | - | Failed authorization decisions (403, concealed 404) are not logged. |
| V16.3.3 | 2 | fail | low | - | Sign-in throttling is logged; validation and business-rule bypass attempts are not. |
| V16.3.4 | 2 | pass | - | - | `apps/api/src/flo/kernel/errors/handler.py` `apps/api/tests/kernel/test_errors.py::test_unhandled_exception_is_generic_but_full_traceback_is_correlated_server_side` |
| V16.4.1 | 2 | pass | - | - | `apps/api/src/flo/kernel/identity/throttle.py` `apps/api/src/flo/modules/search/service.py` |
| V16.4.2 | 2 | pass | - | - | `apps/api/tests/kernel/test_audit.py::test_business_change_and_audit_row_commit_or_roll_back_together` `apps/api/tests/approvals/test_decisions.py::test_decision_append_only_as_application_role_and_tenant_rls` |
| V16.4.3 | 2 | pass | - | - | `infra/SETUP.md` `apps/api/src/flo/modules/ops/monitors.py` |
| V16.5.1 | 2 | pass | - | - | `apps/api/tests/kernel/test_errors.py::test_unhandled_exception_is_generic_but_full_traceback_is_correlated_server_side` `apps/api/tests/test_health.py::test_readyz_does_not_disclose_dependency_error_details` |
| V16.5.2 | 2 | pass | - | - | `apps/api/tests/kernel/test_outbox.py::test_ambiguous_timeout_retry_delivers_once_and_records_provider_id` `apps/api/tests/test_health.py::test_database_failure_degrades_readiness_but_not_liveness` |
| V16.5.3 | 2 | pass | - | - | `apps/api/tests/kernel/test_idempotency.py::test_crash_rolls_back_claim_and_effect_so_the_same_key_is_reusable` `apps/api/src/flo/kernel/authz.py` |

### V17 WebRTC

| Id | Level | Status | Severity | Owner | Evidence or reason |
|---|---|---|---|---|---|
| V17.1.1 | 2 | n/a | - | - | No WebRTC. |
| V17.2.1 | 2 | n/a | - | - | No WebRTC. |
| V17.2.2 | 2 | n/a | - | - | No WebRTC. |
| V17.2.3 | 2 | n/a | - | - | No WebRTC. |
| V17.2.4 | 2 | n/a | - | - | No WebRTC. |
| V17.3.1 | 2 | n/a | - | - | No WebRTC. |
| V17.3.2 | 2 | n/a | - | - | No WebRTC. |
