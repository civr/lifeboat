# Signing in with Keystone or another provider

Lifeboat supports OpenID Connect. Set it up under **Settings › Single sign-on**.

## Keystone

1. In Lifeboat, choose **Keystone** as the provider. Lifeboat shows the three addresses that Keystone needs.
2. In Keystone, go to **Admin › Applications › Add › My own app**, choose OpenID Connect and enter:

   | In Keystone | Value |
   |---|---|
   | Redirect URI | `https://<lifeboat>/api/sso/callback` |
   | After signing out | `https://<lifeboat>/` |
   | Tile address | `https://<lifeboat>/api/sso/start` |

   ![The settings for Keystone](images/sign-in.png)

3. Copy the client ID and client secret to Lifeboat, fill in the address of Keystone, and save. Lifeboat checks the address straight away.
4. Sign out and choose **Sign in with Keystone**.

**Address of Lifeboat** must be the address in your browser, including `https://` and a port if you use one. If it differs from what Keystone has, Keystone refuses the sign-in.

## Another provider

Choose **Another OpenID Connect provider** and register Lifeboat there as a web app (authorization code with PKCE). You can also set the claim that holds the groups, and the scopes.

## Who gets in

Everyone who gets in can restore and delete backups. So only members of one group may sign in, `admins` unless you change it. Lifeboat has no roles.

Removing someone from the group stops the next sign-in. It does not end a session that is already open; restart Lifeboat for that.

## The password keeps working

Keystone may run on a VM that you need to restore with Lifeboat. That is why the Lifeboat password always works too. Keep it somewhere outside your homelab. Forgotten? See [Installation](installation.md).
