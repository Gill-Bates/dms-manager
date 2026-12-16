# API authentication

Every endpoint except the health checks needs an API key or a session. Automation uses an API key.

## API key

Send the key as a bearer token:

```bash
curl -H "Authorization: Bearer <api-key>" https://dms.example.org/api/v1/me
```

Replace `<api-key>` with your key and `dms.example.org` with the address of your manager.

- Keys start with `dmsk_`.
- A key has a role and an optional expiry date. Its permissions are those of the role, see
  [Authentication & roles](../security/authentication.md).
- A request that carries a key is checked only against the key. If the key is invalid or expired, the answer is
  HTTP 401, even when a session cookie is also present.
- API-key requests need no CSRF token.

### Create and manage keys

Administrators with the permission `apikeys.manage` manage keys in the GUI under administration or through
`GET`, `POST`, `PATCH` and `DELETE` on `/api/v1/api-keys`.

- The key text is part of the creation answer only once. The manager stores a digest, so a lost key cannot be shown
  again; create a new one.
- Creating a key, and every change that grants more rights, asks for the password of the signed-in administrator. A
  key cannot confirm a password, so these steps need a session.

## Session

The sign-in `POST /api/v1/auth/login` takes the user name and password and sets two cookies:

| Cookie | Attributes | Use |
| --- | --- | --- |
| `dms_session` | `HttpOnly`, `SameSite=Strict`, `Secure` over HTTPS | Identifies the session. |
| `dms_csrf` | `SameSite=Strict`, `Secure` over HTTPS | CSRF token, bound to the session. |

A request with a session cookie that changes data (not `GET`, `HEAD`, `OPTIONS`) needs two more things:

- the header `X-CSRF-Token` with the value of the cookie `dms_csrf`, and
- an `Origin` header that matches the address of the manager. Behind a proxy see [Reverse proxy](../configuration/reverse-proxy.md#origin-check-behind-tls).

`POST /api/v1/auth/logout` ends the session. Lifetime and lockout rules are in
[Authentication & roles](../security/authentication.md#sessions-and-lockout).

## Initial password change

An account with a pending initial password change gets HTTP 428 `password_change_required` on every endpoint except
`GET /api/v1/me`, `POST /api/v1/auth/logout` and `POST /api/v1/me/complete-required-change`. The initial password is
described in [First steps](../getting-started/first-steps.md#initial-administrator).
