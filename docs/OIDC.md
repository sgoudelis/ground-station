# Sign-in through an OpenID Connect provider

An admin can let people sign in through one OpenID Connect provider (Authentik, Keycloak,
Authelia, Entra ID, Google and others) as well as with a password. Membership of a provider
group decides whether a person signs in as an admin or an operator. The feature is off by
default; with it off, nothing changes.

Password sign-in always stays available. Keep the local admin account created during setup:
it is the way back in if the provider is down or misconfigured. Finish the first-run setup
before turning the feature on; the provider button does not appear until setup is done.

## 1. Register Ground Station at the provider

Create a client (Authentik calls it an *OAuth2/OpenID provider* with an *application*) with:

- **Redirect URI:** exactly `<public address>/api/auth/oidc/callback`, for example
  `https://gs.example.org/api/auth/oidc/callback`. Use the address people type into their
  browser, including the port if there is one. Providers compare this value exactly.
- **Client type:** confidential (with a client secret) or public (no secret). Ground Station
  always uses PKCE, so both work.
- **Signing key:** an asymmetric key (RS256, PS256, ES256 or similar). Tokens signed with a
  shared secret (HS256) or not signed at all are refused by design. In Authentik, pick a
  certificate under *Signing Key*; a provider with no signing key issues HS256 tokens, and
  sign-in fails with "The answer from the sign-in provider could not be verified."
- **Scopes:** Ground Station asks for `openid profile email`.
- **Groups claim:** the ID token or the userinfo response must carry a `groups` claim listing
  the person's group names. In Authentik the default `profile` scope mapping already includes
  `groups`. Other providers may need a groups mapper (Keycloak) or a groups claim enabled
  (Entra ID).

The provider must be reachable over `https://`. Plain `http://` is accepted only for a provider
on `localhost`, for testing.

## 2. Configure Ground Station

Open `Settings -> Settings` as an admin and fill in the **Sign-in Provider (OpenID Connect)**
section:

| Setting | Value |
| --- | --- |
| `oidc_enabled` | On |
| `oidc_issuer_url` | The issuer exactly as the provider states it, for example `https://auth.example.org/application/o/ground-station/` for Authentik. Ground Station reads `<issuer>/.well-known/openid-configuration`. |
| `oidc_client_id` | The client ID from step 1. |
| `oidc_client_secret` | The client secret, if the client has one. |
| `oidc_admin_group` | Provider group whose members sign in as admins. |
| `oidc_operator_group` | Provider group whose members sign in as operators. |
| `oidc_redirect_base_url` | Optional. The public address (`https://gs.example.org`) if Ground Station sits behind a proxy that does not pass `X-Forwarded-Proto` and `X-Forwarded-Host`. The Docker image's built-in proxy does; leave it empty there. |

Set an admin group, an operator group, or both. Someone in both groups signs in as an admin.
Someone in neither is refused with "Your provider account is not in a group that has access to
this station." Changes apply immediately, without a restart.

Once saved, the client secret is never shown again, to any role. Leaving the field empty when
saving keeps the stored secret; type a new one to replace it, or use **Clear stored secret** to
remove it.

**The client secret is stored in plain text** in `app_config.json`, in Ground Station's
`data/configs` folder (`backend/data/configs/app_config.json` in a source install, or inside the
data volume you mount in Docker). Ground Station makes the file readable only by the account it
runs as. Keep the data folder private as well, and treat backups of it as secret.

### Behind another reverse proxy

Ground Station limits how many sign-ins one client address can have waiting at the provider,
and that only works when it sees each browser's own address. If another reverse proxy sits in
front of the Docker container, name it in `GS_TRUSTED_PROXIES` (see
[deploy/nginx/README.md](../deploy/nginx/README.md#trusted-proxies)). Without it every browser
appears to come from the proxy, and one client sending many requests can cancel the sign-ins
other people have in progress. Password sign-in keeps working in that case.

## 3. Signing in

The sign-in screen shows **Sign in with SSO** under the password form.

- **First sign-in:** Ground Station creates an account named after the provider's
  `preferred_username` (or the part of the email before `@`). The account has no password.
- **Name already taken:** if a local account already has that name, the sign-in is refused.
  Accounts are matched only by the provider's issuer and subject, never by name or email, so
  nobody can take over a local account by picking its name at the provider. To join them, sign
  in with the local account's password and link it (below).
- **Role:** read from the groups on every sign-in, so a change at the provider applies at the
  next sign-in. The same check runs when someone confirms at the provider to create an API
  token: a person no longer in a mapped group is refused there and keeps only the session
  they already have. The last active admin is never demoted by a group change.
- **Session length:** provider sign-ins last one day; password sessions keep their usual
  length. Signing out of Ground Station does not sign out of the provider.
- **Removing someone:** taking a person out of the groups at the provider refuses their next
  sign-in, and their browser session ends within a day at most. **API tokens they already
  created keep working**, because tokens do not go through the provider. To stop all access,
  also disable the account under **Users** in Ground Station.

## 4. Linking an existing account

A signed-in user opens **API Tokens** from the user menu and chooses **Link provider account**
under **Sign-in methods**. Ground Station asks for the account's current password first, the
same as when creating an API token, because a link is a second way into the account. After
signing in at the provider they come back to the same page, and can then sign in either way. A
provider account can be linked to only one Ground Station account.

An account with no password cannot start a link. An admin sets a password for it first (see
*Admin tools*).

## 5. API tokens for accounts without a password

Creating an API token normally asks for the current password. An account created through the
provider has none, so the dialog offers **Confirm with SSO** instead: the person signs in at the
provider again and returns to the dialog to create the token. An ordinary sign-in does not
count, however recent it is. The confirmation lasts about five minutes; after that, the dialog
asks again.

## 6. Admin tools

**Users** in the admin settings shows how each account signs in: Password, SSO only, or both.
Admins can still set a password for an SSO-only account, which lets that person also sign in with
a password, for example while the provider is unavailable.

To remove a link, edit the account and choose **Remove provider link**. This signs the person
out, and they can link again with their password. It is not offered for an SSO-only account,
because the link is the only way into it: set a password first.

Setting a new password for an account that already has one also removes its link. Someone who
knew the old password could have linked their own provider account, and would otherwise still
get in. Setting the first password of an SSO-only account keeps its link.

Disabling an account also blocks provider sign-in. Deleting an account removes its link too, so
a person who is still in a mapped group gets a new account at their next provider sign-in:
remove them from the group at the provider as well, or disable the account instead of deleting
it.

## Changing the issuer URL

**A link is tied to the exact issuer URL.** If the issuer changes, every existing link stops
matching, and there is no tool yet to move links to the new issuer. This happens when you move
the provider to another domain, and with Authentik also when you rename the application slug,
because Authentik builds the issuer from the slug and the host name.

After such a change:

- People who also have a password sign in with it and link their provider account again.
- **SSO-only accounts are locked out.** Their next provider sign-in is refused with "A local
  account already uses this name", and they have no password to fall back on. Before changing
  the issuer, set a password for each SSO-only account under **Users**, so its owner can sign in
  and link again afterwards.
- Keep at least one admin account with a password at all times.

The stale links stay in the database and do no harm. Changing the issuer back makes them work
again.

## Troubleshooting

| Message | Likely cause |
| --- | --- |
| The answer from the sign-in provider could not be verified. | The provider signs tokens with HS256 or no key, the issuer URL differs from what the provider reports, or the client ID does not match. |
| The sign-in provider could not be reached or returned an error. | Ground Station cannot reach the issuer URL, the URL is not `https://`, or the provider rejected the request (often a redirect URI mismatch). |
| Your provider account is not in a group that has access to this station. | The `groups` claim is missing or does not contain the configured group names exactly. |
| A local account already uses this name. | See *Name already taken* above. If it started after the issuer URL changed, see *Changing the issuer URL*. |
| This sign-in attempt expired or was already used. | More than ten minutes passed at the provider, or the browser went back to an old provider page. Start again. |

The backend log records a more specific reason for each refusal.
