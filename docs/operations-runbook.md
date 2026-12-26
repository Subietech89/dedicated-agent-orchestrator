# Operations Runbook

## Upgrade
```bash
./deploy/upgrade.sh 0.1.1
```
Backs up DB, records prior image tag, builds/starts new tag, and runs `verify.sh`.

## Rollback
```bash
./deploy/rollback.sh                                   # image rollback
./deploy/rollback.sh ./backups/orchestrator-pre-*.db   # image + DB rollback
```
Preserves logs from the failed container before switching back.

## Gaming PC Pause / Resume
Pause Node 2 before launching games (Node 1 automatically receives fallback traffic):
```bash
curl -X POST -H "Authorization: Bearer $ORCH_KEY" \
  https://orchestrator.swaneynet.com/api/resources/node-2-gaming-pc/pause \
  -H "Content-Type: application/json" \
  -d '{"reason":"gaming session"}'
```
