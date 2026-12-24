# How it works

```
Browser ──> Lifeboat ──> Nimbus ──> Proxmox ──> NAS or USB disk
                │                                    │
                └── cloud copies: reads over SMB <───┘
                          └── encrypts ──> SharePoint, OneDrive, Google Drive
```

- **Proxmox makes the backups** with its own `vzdump` and writes them straight to the storage. Lifeboat only gives the orders, so any backup can also be restored without Lifeboat.
- **Nimbus is the only way in.** It offers `/api/backup`, which passes on a fixed list of Proxmox calls. With the token of Lifeboat, Nimbus refuses to stop or remove a production VM, or to change one that is running.
- **Cloud copies** are made by [rclone](https://rclone.org), inside the container.

## Safeguards

- A restore never overwrites a VM.
- A test VM is only started when all its network cards are disconnected and all its disks are copies. Passthrough hardware and host folders are taken off first.
- A test VM is only removed when it carries the mark of that test, both in Lifeboat and in Nimbus.
- Two hosts cannot use the same share for the same VM IDs, because Proxmox would mix up their backups.

## Security

- **Whoever signs in to Lifeboat can delete backups.** Use HTTPS, and keep it off the internet.
- The volume `lifeboat-data` holds the Nimbus token, cloud secrets, recovery keys, and NAS and mail passwords **in plain text**. Treat it as a secret.
- Backups on your own storage are not encrypted, unless the storage does that. Cloud copies are.
- Stored passwords and tokens are never sent to another address than they were entered for.

## Limits

- **Every backup is a full one.** Compressed, but not incremental, so it takes more space than Veeam.
- **Whole VMs only.** No restore of single files, and nothing special for Active Directory or SQL. Take care with more than one domain controller: restoring an old copy next to a live one can damage the domain.
- No roles: everyone who can sign in, with the password or through [Keystone](sign-in.md), can do everything.
- Proxmox reserves some settings for `root@pam`. Restoring VMs with passthrough hardware, or containers with host folders mounted, may therefore fail through Nimbus.
