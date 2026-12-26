# Generic OIDC SSO Setup

Dedicated Agent Orchestrator includes a standards-compliant OpenID Connect (**Authorization Code + PKCE S256 + JWKS signature verification**) client that works with:

- **Pocket ID**
- **Authentik**
- **Authelia**
- **Keycloak**
- Any IdP exposing `/.well-known/openid-configuration`

Local admin password login stays **enabled by default** (`ORCHESTRATOR_ALLOW_LOCAL_LOGIN=true`) as a break-glass failover path if your IdP container is ever unreachable. Machine **API keys** and **MCP credentials** remain completely independent from human SSO login.

## Environment Variables

```env
ORCHESTRATOR_ALLOW_LOCAL_LOGIN=true
ORCHESTRATOR_OIDC_ENABLED=true
ORCHESTRATOR_OIDC_PROVIDER_NAME=Pocket ID
ORCHESTRATOR_OIDC_ISSUER_URL=https://auth.lan.example
ORCHESTRATOR_OIDC_CLIENT_ID=your-client-id
ORCHESTRATOR_OIDC_CLIENT_SECRET=your-client-secret
# Optional; defaults to {ORCHESTRATOR_PUBLIC_URL}/api/auth/oidc/callback
ORCHESTRATOR_OIDC_REDIRECT_URI=https://orchestrator.lan.example/api/auth/oidc/callback
ORCHESTRATOR_OIDC_SCOPES=openid profile email groups
ORCHESTRATOR_OIDC_GROUPS_CLAIM=groups
ORCHESTRATOR_OIDC_ADMIN_GROUP=orchestrator-admins
# Optional comma-separated email allowlist (empty = allow any authenticated IdP user)
ORCHESTRATOR_OIDC_ALLOWED_EMAILS=
# Scopes granted to SSO users NOT in ORCHESTRATOR_OIDC_ADMIN_GROUP
ORCHESTRATOR_OIDC_DEFAULT_SCOPES=read,execute,control
ORCHESTRATOR_OIDC_TLS_VERIFY=true
```

## Redirect / Callback URL

Register the following callback URL in your IdP client configuration:

```text
{ORCHESTRATOR_PUBLIC_URL}/api/auth/oidc/callback
```

## Scope Mapping & Security

- Users whose IdP `groups` claim (configurable via `ORCHESTRATOR_OIDC_GROUPS_CLAIM`) contains `ORCHESTRATOR_OIDC_ADMIN_GROUP` receive full scopes (`read`, `execute`, `control`, `admin`).
- All other allowed SSO users receive `ORCHESTRATOR_OIDC_DEFAULT_SCOPES` (defaults to `read,execute,control` — no `admin` scope).
- Federated user accounts are created with an unguessable random password hash so local password login cannot authenticate into them.
- Set `ORCHESTRATOR_COOKIE_SECURE=true` whenever serving behind HTTPS (recommended).

## Provider-Specific Notes

- **Pocket ID:** Issuer URL is your Pocket ID base URL (e.g., `https://id.lan.example`). Enable PKCE and add the exact callback URL.
- **Authentik:** Issuer URL is `https://auth.lan.example/application/o/<slug>/` (trailing slash optional; normalized automatically).
- **Authelia:** Ensure the OIDC client allows `authorization_code` grant and `S256` PKCE, and includes the `groups` claim in the ID token or `/userinfo`.
- **Keycloak:** Issuer URL is `https://sso.lan.example/realms/<realm>`. Add a Group Membership mapper if your realm does not include `groups` in the ID token by default.
