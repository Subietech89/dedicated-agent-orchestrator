# Deployment Guide

1. Prepare `.env` from `.env.example` with a strong `ORCHESTRATOR_SECRET_KEY` and admin password.
2. Validate staging first using `docker-compose.staging.yml` with separate credentials and DB.
3. Run `./deploy/install.sh` to validate Compose config, build/start the container, and verify `/health`.
4. Manually add the reverse-proxy block from `deploy/caddy/Caddyfile.example` (note `flush_interval -1` for SSE).
5. Optionally add private LAN DNS from `deploy/unbound/orchestrator.conf.example`.
6. Run `./deploy/verify.sh https://orchestrator.lan.example` (read-only verification, replacing with your hostname).
7. Keep the orchestrator private on your LAN (e.g. `10.10.10.0/24`); add remote/VPN access only when explicitly opted in, and do not expose it through public Cloudflare Tunnel routes.
