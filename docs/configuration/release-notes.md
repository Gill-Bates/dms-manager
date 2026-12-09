# Release notes

## 0.4.0

### Fresh manager database required

Before 1.0 the manager has no database upgrade. It creates a new database from the current schema and refuses to
start on a non-empty database with a different schema, without changing it. The startup message then points to this
page.

The manager never deletes or moves the database itself. Supported upgrades of the database come with the 1.x line.
Until then, discard the development database and start with an empty one.

If you upgrade from an earlier version:

1. Stop the stack and move the old manager database out of the way (a copy is enough for reference).
2. Start the stack again. The manager creates an empty database and prints a new initial administrator password, see
   [First start](../first-start.md#initial-administrator). Users and staged changes of the old database are gone.
3. Backups made by an older schema cannot be restored. Create a new backup after the setup, see
   [Backup & update](../features/backup-restore.md).

### Changes that matter on upgrade

- The deployment export and the apply class `container_recreate` are removed, together with the `deployment_exports` table, the
  status `awaiting_external_apply` and the route `/api/v1/change-sets/{id}/awaiting`. The new database schema rejects an old
  database and old backups; use a fresh manager database as described above.
- `dms-prepare` accepts an existing session or backup key only with mode `0400`, `0600` or `0440`. A key with
  another mode, such as `0644`, stops the job at the next `docker compose up` and names the `chmod` command. No key
  is changed or rotated. See [First start](../first-start.md#start-the-stack).

The full list of changes is in the [changelog](https://github.com/Gill-Bates/dms-manager/blob/main/CHANGELOG.md).
