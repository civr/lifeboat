# Lifeboat

Backup console for Proxmox VE: jobs, storage, restores, automatic restore tests, encrypted cloud copies and mail reports, in one small Docker container.

Lifeboat works through **Nimbus**, so the Proxmox hosts can stay closed to everything else. Proxmox makes the backups itself (vzdump) and writes them straight to your storage; no backup data passes through Nimbus. Only cloud copies pass through Lifeboat.

## 1. Create an API token in Nimbus

You need a Nimbus version with backup support. As an administrator, go to **Settings > API Tokens > Create token** and choose the access **Backups only**. That token opens nothing else in Nimbus, and Nimbus refuses every Proxmox call that backups do not need.

## 2. Start Lifeboat

```sh
docker compose up -d --build
docker compose logs lifeboat     # shows the first password
```

Open `http://<docker-host>:8090`. Use HTTPS through your reverse proxy for anything but a first try, and keep it off the internet: whoever signs in can delete backups. The container needs to reach Nimbus and, for cloud copies, your NAS (SMB, port 445) and the internet.

## 3. First backup

1. **Hosts > Connect Nimbus.** Enter the address and the token. The Proxmox hosts then appear by themselves.
2. **Storage > Connect storage.** Use a NAS or USB disk, not a disk of the host itself. Give each standalone host its own share.
3. **Jobs > New job**, then **Run now**.
4. **Restore points > Test restore**, to know that the backup works.

Install and enable the QEMU guest agent in your VMs. Without it a restore test can only see that the VM powered on, not that the OS booted.

## 4. A copy in the cloud (optional)

Lifeboat encrypts every copy before it leaves your network. File names (VM ID, name and date) stay readable.

1. **Cloud > Connect cloud**, with the details from the steps below. Store the **recovery key** outside your homelab: without it the copies are worthless.
2. **Storage > Cloud access.** Proxmox does not hand out backup files, so Lifeboat reads them from the NAS over SMB. Storage that is only NFS needs an SMB share of the same folder too. This does not work for a USB disk in the host.
3. Edit the job, choose the cloud and how many copies to keep per VM.

To get one back: **Restore points**, choose the copy, **Download to storage**. After that it is an ordinary restore point.

### SharePoint or OneDrive for work

You need to be an administrator of the Microsoft 365 tenant.

1. In the Entra admin center: **App registrations > New registration**. Note the tenant ID and client ID.
2. **API permissions > Microsoft Graph > Application permissions > Sites.Selected**, then **Grant admin consent**. On its own this gives access to nothing.
3. **Certificates & secrets > New client secret**. Note its value and put the end date in your calendar: after that day copies fail.
4. Give the app access to one site only, for example with PnP PowerShell. For OneDrive use its address, `https://company-my.sharepoint.com/personal/name_company_com`:

```powershell
Grant-PnPAzureADAppSitePermission -AppId <client ID> -DisplayName Lifeboat -Site https://company.sharepoint.com/sites/backup -Permissions Write
```

Use a separate site for this. Microsoft accepts files up to 250 GB, and a tenant has limited SharePoint storage, so watch the sizes. Lifeboat deletes old copies permanently, not to the recycle bin. If your tenant does not allow that, the run ends with a warning. A personal OneDrive (outlook.com) is not supported.

### Google Drive

1. In the Google Cloud console make a project and enable the **Google Drive API**.
2. Set up the **OAuth consent screen** and **publish** the app. In testing mode Google withdraws access after 7 days.
3. **Credentials > Create credentials > OAuth client ID**, type **Desktop app**. Note the client ID and secret.
4. In Lifeboat, follow the sign-in link and paste back the address you end on. Lifeboat can only see files it made itself.

## Good to know

- **Every backup is a full one.** Compressed, but not incremental, so it takes more space than Veeam. Watch the retention.
- **Whole VMs only.** There is no restore of single files, and no application restore for Active Directory or SQL.
- **A VM that fails is tried again** once, 10 minutes later.
- **Protect** keeps a restore point out of every clean-up until you remove the protection.
- **Retention is done by Proxmox** per VM and storage. It also removes older backups made outside Lifeboat, unless they are protected.
- **Backups on your own storage are not encrypted**, unless the storage does that. Cloud copies are.
- A restore never overwrites a VM. Restored copies are disconnected from the network by default.
- A restore test needs free space for the full size of the disks and free memory for the VM. Otherwise it does not start.
- Proxmox reserves some settings for `root@pam`. Restoring VMs with passthrough hardware, or containers with host folders mounted, may therefore fail through Nimbus.
- During a Nimbus update, a running backup continues. Lifeboat waits up to 10 minutes for Nimbus to come back.
- One run at a time per host. A schedule missed while Lifeboat was off runs as soon as it is back.
- The volume `lifeboat-data` holds the Nimbus token, cloud secrets, recovery keys and NAS and mail passwords in plain text. Treat it as a secret.

Forgot the password? `docker compose exec lifeboat python app.py reset-password`

## If Nimbus or Lifeboat is gone

Both are probably VMs you back up too, so practise this once. On the screen or console of the Proxmox host itself, as root:

```sh
pvesm status                                  # is the backup storage connected?
pvesm list nas-backup                         # find the backup
qmrestore <volume> <free VM ID> --storage local-lvm       # VM
pct restore <free ID> <volume> --storage local-lvm        # container
```

On a new host, first connect the share again: `pvesm add nfs nas-backup --server <NAS> --export <path> --content backup`.

Keep the NAS login and the Proxmox root password somewhere outside your homelab.

### From the cloud, without Lifeboat

Download the files from the folder `Lifeboat` with a browser; they end in `.bin`. Then decrypt them with [rclone](https://rclone.org) and your recovery key:

```sh
export RCLONE_CONFIG_OPEN_TYPE=crypt RCLONE_CONFIG_OPEN_REMOTE=/folder/with/bin/files
export RCLONE_CONFIG_OPEN_FILENAME_ENCRYPTION=off RCLONE_CONFIG_OPEN_DIRECTORY_NAME_ENCRYPTION=false
export RCLONE_CONFIG_OPEN_PASSWORD=$(rclone obscure '<recovery key>')
rclone copy open: /folder/for/the/result
```

A fresh Lifeboat can also open them: connect the same cloud and enter the recovery key.

## Development

```sh
pip install -r requirements.txt httpx2
python -m unittest test_lifeboat   # runs against mock_nimbus.py; the cloud tests need rclone in the PATH
```
