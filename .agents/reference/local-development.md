# Local development startup

Run the manager from the repository root with `uv run --no-sync python -m app`. Outside the container, its data directory defaults to `data/`, its bind address to `127.0.0.1`, and its port to `8000`. Use `DMS_MANAGER_HOST` and `DMS_MANAGER_PORT` to change the bind address and port.

The local process requires a session signing key and a backup encryption key. For a disposable development database, generate and set them in the shell before starting:

```bash
export DMS_MANAGER_SESSION_KEY="$(uv run --no-sync python -c 'import secrets; print(secrets.token_urlsafe(48))')"
export DMS_MANAGER_BACKUP_KEY="$(uv run --no-sync python -c 'import base64,secrets; print(base64.b64encode(secrets.token_bytes(32)).decode())')"
uv run --no-sync python -m app
```

Keep the backup key if backups need to remain readable. Replacing it does not decrypt earlier backups. For production first-start coverage against DMS 17.0.0, use the manager-first [first-start integration gate](../../tools/integration-gate/first-start/run.sh); it requires the locally built images and root for the temporary `nosymfollow` mount. The gate reports its coverage boundaries, including GUI and API scenarios it does not exercise.
