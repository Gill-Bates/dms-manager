# Backup & update

There are two separate levels: the management data backup, which DMS Manager creates and restores, and the data of the
mail server itself, which stays your responsibility.

## Management data backup

The backup holds the SQLite database of the manager: users, roles, API key hashes, settings, change sets, desired-state
and configuration snapshots, apply history, drift records, execution journals and the audit log. A manual backup
also holds the stored dashboard metrics. It does not hold mail data, DMS configuration, DKIM keys, Sieve filters or
Rspamd learning data; the backup never claims to restore a complete mail server.

- **Format:** AES-256-GCM. The header (versions, manifest, key ID) is authenticated. Beside each backup file
  `<file>.dmsbak` there is a checksum file `<file>.sha256`.
- **Consistency:** the database is copied with the SQLite online backup, so the application keeps running.
- **Key:** `DMS_MANAGER_BACKUP_KEY` or `DMS_MANAGER_BACKUP_KEY_FILE` (base64 text of 32 random bytes). Earlier keys go
  into `DMS_MANAGER_BACKUP_PREVIOUS_KEY_FILES`, so older backups stay readable. Without a key the application does not
  start, and there is no unencrypted backup.
- **Location:** `/var/backups/dms-manager` in the container, `docker/manager/backups` on the host in the Compose stack.
  Store the key apart from the backup files; otherwise the encryption protects nothing.

!!! danger "Keep the key"
    A backup can only be restored with the key that encrypted it (or one listed as an earlier key).

### Create a backup

Creating, listing, downloading and restoring need the permission `settings.manage`, which administrators have. In the
GUI, open *Administration* and select the *Backup* tab (`/ui/administration#admin-backup`). The tab lists the backups of the backup
directory with name, creation time and size. *Create management backup* adds a verified backup to the list. *Download*
saves the encrypted file in the browser; every download is audited as `backup.download`, never with file content. With
the API:

```bash
curl -X POST -H "Authorization: Bearer <api-key>" https://dms.example.org/api/v1/backups
```

The response names the file, checksum, size and whether it was verified. Every attempt is written to the audit log
(`backup.create`).

### Restore a backup

In the GUI, use *Restore* on a row of the *Backup* tab, or *Restore from file* to upload a `.dmsbak` file from your
computer. Both open a dialog: enter your password and confirm the replacement; *Restore management backup* stays
disabled until both are given. An upload is limited to 32 MiB and only the `.dmsbak` format of this application is
accepted; a file above the limit or in another format is refused before anything is stored, and the upload is not kept.
An upload carries no metrics file, so its restore ends as *Restore incomplete* (a warning): the management data is
restored, the stored metrics are not. A restored backup runs through the same checks as one from the list. With the API,
send the same inputs for a listed backup:

```bash
curl -X POST -H "Authorization: Bearer <api-key>" -H "Content-Type: application/json" \
  -d '{"file": "management-backup-manual-<timestamp>.dmsbak", "confirmed": true, "reauth_password": "<your-password>"}' \
  https://dms.example.org/api/v1/backups/restore
```

1. The file must be in the backup directory. Paths and hidden files are rejected with `backup_not_found`.
2. Without `confirmed: true` the API answers `confirmation_required`.
3. Before replacing anything, the manager checks checksum, compatibility (the backup's schema version and schema
   fingerprint must exactly match the running application's schema), key and database integrity. A failed check leaves the running data unchanged.
4. It then writes a safety backup of the current data (`safety_backup` in the response) and replaces the content.
5. Audit log entries made after the backup was taken are kept, as are the current passwords, roles and active state of
   users and API keys. All sessions end, so everyone signs in again.
6. The restore protocol with the check results is in the response and in the backup directory; the action is logged as
   `backup.restore`. If the response says `protocol_persisted: false`, the restore succeeded and only the protocol file
   could not be written. The result `partial` means the metric data could not be restored.

## Update

1. Create a backup and store the key and the file outside the host.
2. Deploy the new image and restart the application.
3. DMS Manager initializes a new database directly from its current schema and does not upgrade older databases.
   A restore rejects a backup whose schema does not exactly match the running application before replacing the
   live database.
4. `GET /api/v1/compatibility/check?target_version=<version>` checks a target DMS version. A version that is not in the
   capability matrix is not supported.

To roll back, deploy the old application version and restore the backup from step 1. An older application cannot open a
newer schema, and the restore rejects it.

## DMS configuration backup

The coverage of the DMS data is shown on the *System* page, tab *Overview*, under *Backup coverage* and at
`GET /api/v1/backups/coverage`. Creating or restoring a DMS configuration backup is not available in the GUI or the
API yet. Until then only the management data backup exists.

The coverage lists these DMS data as not saved. The recovery coverage of the mail server stays *partial* until each
procedure is tested, and none is.

| Data | Back up on the host |
| --- | --- |
| Mail data | `docker/mailserver/mail`, stopped or as a snapshot |
| DKIM keys | `rspamd/dkim` in `docker/mailserver/config` |
| Sieve filters | The Sieve directories within the mail data |
| Rspamd learning data | The statistics files in `docker/mailserver/state` |
| Mail state (queue, Dovecot indexes) | `docker/mailserver/state` |
| Other DMS configuration (TLS, overrides) | The remaining files in `docker/mailserver/config` |
