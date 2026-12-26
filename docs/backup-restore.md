# Backup, Restore & Hivekeep Transition

## Automated Pre-Migration Backups
Every schema migration creates a timestamped SQLite online backup with `.sha256` checksum and `.meta.json` manifest. If backup creation fails, the migration aborts safely.

## Manual Backup / Restore
```bash
./deploy/backup.sh manual
./deploy/restore.sh ./backups/orchestrator-manual-<TIMESTAMP>.db
```

## Hivekeep Transition
Before removing Hivekeep, capture its inspect output, mounts, stopped volume tarball, SHA-256 checksum, and archive listing:
```bash
./deploy/hivekeep-backup.sh hivekeep
```
Do **not** remove Hivekeep until the orchestrator has passed staging/production verification.
