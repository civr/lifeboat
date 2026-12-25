# Signing in with Keystone or another provider

Lifeboat supports OpenID Connect. Set it up under **Settings › Security › Single sign-on**.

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
4. Turn on **Enable single sign-on** and save. Then sign out and choose **Sign in with Keystone**.

**Address of Lifeboat** must be the address in your browser, including `https://` and a port if you use one. If it differs from what Keystone has, Keystone refuses the sign-in.

### Give roles in Keystone

Instead of group names you can give the role itself. In Keystone, open Lifeboat under **Applications**, enter `admin, operator, viewer` under **Roles in this app** and save. Then choose a role for Lifeboat with each group under **Groups**. This works next to the groups below; the highest role counts.

Lifeboat keeps no list of people, so there is nothing to synchronise: every sign-in takes the role from Keystone.

## Without a click

With **Go straight to the provider** on, which is the standard, opening Lifeboat signs you in through Keystone by itself, also from its tile there. After signing out you stay on the sign-in page. For the password, open `https://<lifeboat>/?choose`.

## Another provider

Choose **Another OpenID Connect provider** and register Lifeboat there as a web app (authorization code with PKCE). You can also set the claim that holds the groups, and the scopes.

## Who gets in

Only people with a role from Keystone, or members of a group that you enter. That decides what they may do:

| | Viewer | Operator | Administrator |
|---|---|---|---|
| See VMs, jobs, backups and history | Yes | Yes | Yes |
| Run and stop jobs, quick backup | | Yes | Yes |
| Restore, test a restore, download a cloud copy | | Yes | Yes |
| Protect a backup | | Yes | Yes |
| Remove protection, delete a backup | | | Yes |
| Change jobs, storage, clouds and settings | | | Yes |

- Administrators are the group `admins`, unless you change it. The other two groups are optional.
- Someone in more than one group gets the highest role.
- The Lifeboat password always gives the role of administrator.
- A change of groups counts from the next sign-in. It does not change a session that is already open (at most 12 hours); restart Lifeboat to end those.

## The password keeps working

Keystone may run on a VM that you need to restore with Lifeboat. That is why the Lifeboat password always works too. Keep it somewhere outside your homelab. Forgotten? See [Installation](installation.md).
