# How it works

```
Browser ──> Lifeboat ──> Nimbus ──> Proxmox ──> NAS, USB disk or backup server
                │                                    │
                └── cloud copies: reads over SMB <───┘
                          └── encrypts ──> SharePoint, OneDrive, Google Drive
```

- **Proxmox makes the backups** with its own `vzdump` and writes them straight to the storage. Lifeboat only gives the orders, so any backup can also be restored without Lifeboat. With a backup server as storage, Proxmox sends only what changed.
- **Nimbus is the only way in.** It offers `/api/backup`, which passes on a fixed list of Proxmox calls. With the token of Lifeboat, Nimbus refuses to stop or remove a production VM, or to change one that is running.
- **Cloud copies** are made by [rclone](https://rclone.org), inside the container.

## Safeguards

- A restore never overwrites a VM.
- A test VM is only started when all its network cards are disconnected and all its disks are copies. Passthrough hardware and host folders are taken off first.
- A test VM is only removed when it carries the mark of that test, both in Lifeboat and in Nimbus.
- Two hosts cannot use the same share for the same VM IDs, because Proxmox would mix up their backups.

## Security

- **An administrator of Lifeboat can delete backups.** Give others the role of [operator or viewer](sign-in.md#who-gets-in). Use HTTPS, and keep it off the internet.
- The volume `lifeboat-data` holds the Nimbus token, cloud secrets, recovery keys, and NAS and mail passwords **in plain text**. Treat it as a secret.
- Backups on your own storage are not encrypted, unless the storage does that. Cloud copies are.
- Stored passwords and tokens are never sent to another address than they were entered for.

## Limits

- **On a NAS or USB disk every backup is a full one.** For less space and time, use a [backup server](incremental.md) as storage. Those backups cannot be copied to a cloud.
- **Whole VMs only.** No restore of single files, and nothing special for Active Directory or SQL. Take care with more than one domain controller: restoring an old copy next to a live one can damage the domain.
- Roles come from groups in Keystone or another provider. There are no separate accounts in Lifeboat itself, and a role counts for all hosts.
- Proxmox reserves some settings for `root@pam`. Restoring VMs with passthrough hardware, or containers with host folders mounted, may therefore fail through Nimbus.
