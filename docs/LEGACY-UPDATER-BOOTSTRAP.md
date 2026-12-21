# Legacy updater bootstrap migration

## Status

Design checkpoint. This document does not enable migration and must not be treated as an installable updater or release procedure.

## Problem

Installed systems running updater 0.1.0 cannot consume the asynchronous install-job protocol introduced in the current updater. The legacy updater accepts only the three established OTA release assets and its apply allowlist cannot install updater files. Replacing the updater from inside its own worker would also risk terminating the process while it is applying the update.

## Compatibility constraint

Do not change the existing OTA release asset contract or add an updater component to the legacy allowlist. Existing 0.1.0 installations must continue to be able to download and install ordinary dashboard updates.

The existing updater can transactionally replace the allowlisted `dashboard/server.py` file. Therefore a future migration can be bootstrapped by first delivering a dashboard-only compatibility update. That updated dashboard can expose a narrowly scoped, authenticated migration action. The migration payload itself must be a separate signed artifact and must be verified with the already-installed trusted OTA public key before any privileged action.

## Required migration design

1. **Compatibility dashboard update**
   - Deliver migration support only through the already-allowlisted dashboard server entry point.
   - Keep the existing three-file OTA release contract unchanged.
   - Do not expose a generic command, arbitrary URL, file path, or shell argument through the HTTP API.
   - Require the existing administrator token and strict request schemas.
   - Return a durable migration job identifier; do not hold the HTTP request open during service replacement.

2. **Dedicated bootstrap artifact**
   - Publish a dedicated bootstrap artifact separately from ordinary OTA releases.
   - Bind the artifact to a fixed repository, fixed release/tag naming convention, and HTTPS GitHub asset hosts.
   - Verify a detached Ed25519 signature using `/etc/smbkdv/ota-public.pem` before parsing the manifest.
   - Validate schema, target architecture, minimum supported updater version, exact file allowlist, file sizes, and SHA256 digests.
   - Reject redirects to untrusted hosts, symlinks, path traversal, duplicate paths, special files, and unexpected files.
   - Never execute content before signature and digest verification.

3. **Independent migration supervisor**
   - Start a separate systemd-run transient unit or a dedicated one-shot systemd service. Do not replace updater files from a thread running inside the updater daemon.
   - Acquire a migration lock and confirm no OTA job or plan is active.
   - Stage files on the same filesystem as the installation destination.
   - Stop `smbkdv-updater.service`, atomically switch the updater directory and unit if required, run `systemctl daemon-reload`, then start the new service.
   - Keep a complete rollback copy until the new service passes a bounded health/protocol check.
   - On any failure, restore the previous directory and unit, reload systemd, and start the old updater.
   - Persist migration state and logs outside the updater installation directory.

4. **Dashboard job API**
   - Provide fixed operations such as `status`, `check`, and `start`; no arbitrary paths or commands.
   - Authenticate every operation with `X-Admin-Token`.
   - Persist job state so browser reloads and dashboard restarts do not lose progress.
   - Report explicit states: downloading, verifying, staging, stopping_old_updater, installing, starting_new_updater, health_check, rollback, completed, failed.
   - Prevent concurrent migration and OTA installation.

5. **Testing and release gates**
   - Unit-test signature failure, malformed manifests, wrong architecture, unsupported versions, archive traversal, symlinks, special files, digest mismatch, interrupted copy, service-start failure, health-check failure, rollback, and duplicate start requests.
   - Test migration from a disposable VM with updater 0.1.0 and verify that the legacy three-asset OTA flow still works before migration.
   - Test the new updater protocol after migration and verify that a second migration attempt is safely rejected or reported as already migrated.
   - Publish no production bootstrap release until the disposable-VM test passes.

## Explicit non-goals

- Do not make updater a normal OTA component.
- Do not weaken the existing OTA signature verification or archive allowlist.
- Do not run `pip`, `curl | sh`, shell snippets from release metadata, or arbitrary commands supplied by the browser.
- Do not delete old updater backups or migration state automatically.
- Do not attempt migration on a production VM as part of development tests.

## Acceptance criteria

- A system on updater 0.1.0 can receive the compatibility dashboard update using its existing OTA protocol.
- The migration action cannot run without administrator authentication and a verified signed artifact.
- The updater process is stopped before its files are switched.
- A failed migration restores the original updater and leaves the system able to perform the legacy OTA flow.
- A successful migration starts the new updater and passes the asynchronous `job_status` protocol check.
- All existing updater, dashboard, installer, and release-builder tests pass, plus new migration tests.
