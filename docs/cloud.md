# Copies in the cloud

A NAS in the same house does not help against fire, theft or ransomware. A second copy elsewhere does.

![Connecting a cloud](images/cloud.png)

Lifeboat encrypts every copy before it leaves your network. File names (VM ID, name and date) stay readable.

## Set it up

1. **Cloud > Connect cloud**, with the details from the steps below. Store the **recovery key** outside your homelab: without it the copies are worthless.
2. **Storage > Cloud access.** Proxmox does not hand out backup files, so Lifeboat reads them from the NAS over SMB. Storage that is only NFS needs an SMB share of the same folder too. This does not work for a USB disk in the host or for a [backup server](incremental.md#with-a-copy-in-the-cloud).
3. Edit the job, choose the cloud and how many copies to keep per VM.

## Get one back

**Restore points**, choose the copy, **Download to storage**. After that it is an ordinary restore point.

## SharePoint or OneDrive for work

You need to be an administrator of the Microsoft 365 tenant.

1. In the Entra admin center: **App registrations > New registration**. Note the tenant ID and client ID.
2. **API permissions > Microsoft Graph > Application permissions > Sites.Selected**, then **Grant admin consent**. On its own this gives access to nothing.
3. **Certificates & secrets > New client secret**. Note its value and put the end date in your calendar: after that day copies fail.
4. Give the app access to one site only, for example with PnP PowerShell. For OneDrive use its address, `https://company-my.sharepoint.com/personal/name_company_com`:

```powershell
Grant-PnPAzureADAppSitePermission -AppId <client ID> -DisplayName Lifeboat -Site https://company.sharepoint.com/sites/backup -Permissions Write
```

Use a separate site for this. Microsoft accepts files up to 250 GB, and a tenant has limited SharePoint storage, so watch the sizes. Lifeboat deletes old copies permanently, not to the recycle bin. If your tenant does not allow that, the run ends with a warning. A personal OneDrive (outlook.com) is not supported.

## Google Drive

1. In the Google Cloud console make a project and enable the **Google Drive API**.
2. Set up the **OAuth consent screen** and **publish** the app. In testing mode Google withdraws access after 7 days.
3. **Credentials > Create credentials > OAuth client ID**, type **Desktop app**. Note the client ID and secret.
4. In Lifeboat, follow the sign-in link and paste back the address you end on. Lifeboat can only see files it made itself.

## Good to know

- Copies run after the backup, one at a time per cloud. A long upload does not hold up the next backup.
- Every copy is a full one. With 100 Mbit/s upload, 50 GB takes a little over an hour. Set an **upload limit** if it gets in the way.
- Older copies are only removed after a new one has arrived. If the upload fails, they stay.
- **Check contents** compares the list in Lifeboat with what is really in the cloud.
- A cloud copy is not immutable: whoever controls Lifeboat or the Microsoft or Google account can delete it.
