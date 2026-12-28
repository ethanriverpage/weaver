# Single sign-on (OIDC)

Weaver's console can sign in through an OpenID Connect provider you already run, such as Authentik, Authelia, Pocket ID, Keycloak or Kanidm. It uses the authorization code flow with PKCE (S256) and a nonce. Only identities on an allowlist get in, and they become the one operator, so a sign-in through the provider is the same as a password sign-in: a session cookie, a CSRF token, and the auth events log. API tokens and CardDAV app passwords don't change.

## 1. Create the client at the provider

| Setting | Value |
|---|---|
| Client type | Confidential (with a secret) is the default. A public client with PKCE also works: leave `WEAVER_OIDC_CLIENT_SECRET` unset. |
| Redirect URI | `https://<your Weaver>/auth/oidc/callback` (from `WEAVER_BASE_URL`) |
| Scopes | `openid email profile` |
| Token endpoint auth | `client_secret_basic` |

In Authentik, create an **OAuth2/OpenID Provider** and an **Application**. The issuer is `https://<authentik>/application/o/<application slug>/`. In Authelia, add a client under `identity_providers.oidc.clients` with `redirect_uris` as above and `token_endpoint_auth_method: client_secret_basic`. In Pocket ID, add an OIDC client; the issuer is the Pocket ID URL.

## 2. Configure Weaver

```bash
WEAVER_OIDC_ISSUER=https://auth.example.com/application/o/weaver/
WEAVER_OIDC_CLIENT_ID=weaver
WEAVER_OIDC_CLIENT_SECRET=…
WEAVER_OIDC_ALLOWED=you@example.com          # comma-separated subjects or verified emails
WEAVER_OIDC_NAME=Authentik                   # the button says "Sign in with Authentik"
```

All three of issuer, client id and allowed must be set before the button appears. Weaver reads the provider's `/.well-known/openid-configuration` (cached for an hour); its `issuer` must match `WEAVER_OIDC_ISSUER`, and its endpoints must be https outside `local`/`test`.

**The allowlist** matches the id_token's `sub`, or its `email` only when `email_verified` is true. The subject is the stricter choice: an email can be reassigned at the provider, a subject can't.

## 3. Turn the password off (optional)

The password login stays as break-glass. To allow only single sign-on, set `WEAVER_PASSWORD_LOGIN=off`. This only takes effect while single sign-on is configured, so a typo can't lock you out. To get back in if the provider is down, set it to `on` and restart.

## What's checked

- `state` is single use and expires after 15 minutes. The PKCE verifier and the nonce never leave the server.
- The id_token comes straight from the provider's token endpoint over TLS, which OpenID Connect accepts in place of checking its signature (OIDC Core 3.1.3.7). Its issuer, audience (and `azp` when there are several), expiry and nonce are checked.
- `next` only ever goes to a path on Weaver, never another host.
- Every success and failure is in `/admin/auth-events`, with `method: oidc` and the reason for a failure (`not_allowed`, `bad_nonce`, `expired`, …).
