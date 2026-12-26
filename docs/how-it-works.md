# How it works

Lifeboat gives the orders, Nimbus passes them on, and Proxmox does the work.

```mermaid
flowchart LR
  B[Browser] --> L[Lifeboat]
  L -- orders --> N[Nimbus]
  N -- orders --> P[Proxmox]
  P -- backup files --> S[(NAS, USB disk or backup server)]
  P -. "own disk: through Nimbus" .-> D[(Disk of Lifeboat)]
  S -- reads back --> L
  D -- reads back --> L
  L -- encrypted copy --> C[(SharePoint, OneDrive or Google Drive)]
```

- **Proxmox makes the backups** with its own `vzdump` and writes them straight to the storage. Lifeboat only gives the orders, so any backup can also be restored without Lifeboat. With a backup server as storage, Proxmox sends only what changed.
- **Nimbus is the only way in.** It offers `/api/backup`, which passes on a fixed list of Proxmox calls. With the token of Lifeboat, Nimbus refuses to stop or remove a production VM, or to change one that is running.
- **Cloud copies** are made by [rclone](https://rclone.org), inside the container. They are encrypted before they leave.
- **The disk of the machine with Lifeboat** works too, while the host stays closed: see [own disk](own-disk.md).

## What happens during a backup

```mermaid
sequenceDiagram
  participant L as Lifeboat
  participant N as Nimbus
  participant P as Proxmox
  participant S as Storage
  L->>N: Back up VM 105 to backup
  N->>P: vzdump, if the token may do this
  P->>P: Take a snapshot, the VM keeps running
  P->>S: Write the compressed file
  loop Every 3 seconds
    L->>N: Is it finished?
  end
  L->>N: Log of the backup, and what is on the storage?
  Note over L: Is the file really there? How large?
  L->>S: Read the whole file back
  Note over L: Does every checksum match?
  L->>L: Report, mail, copy to the cloud, restore test
```

1. **The order.** At the time of the job Lifeboat asks Proxmox, through Nimbus, to back up the VMs one by one.
2. **The snapshot.** Proxmox freezes the state of the disks for a moment and copies that, while the VM keeps running. With the guest agent installed, the file systems first write what they still hold in memory.
3. **The file.** Proxmox compresses the disks into one file, `vzdump-qemu-105-<date>.vma.zst`, and removes old backups by the retention of the job.
4. **The figures.** Lifeboat reads the log of Proxmox and looks on the storage itself. "Success" without a file there, or with an empty file, counts as failed.
5. **The file check.** After all VMs, Lifeboat reads every new file back.
6. **After that.** Good files go to the cloud and to the restore test, if the job asks for that. A damaged one does not.

## Is the backup good?

There are three levels, and each proves more than the one before:

| Level | What Lifeboat does | What it proves | When |
| --- | --- | --- | --- |
| Backup **Success** | Proxmox finished without an error, and the file is on the storage | The backup was made | Always |
| File check: **Checked** | Reads the whole file and compares it with the checksums that were put in while it was made | Nothing was lost or changed on the way to the storage | After every backup that Lifeboat can read, or with **Check file** |
| **Restore test** | Restores to a temporary VM without network, boots it, and waits for an answer of the guest agent | The system starts from this backup | Per job, one VM per run, or with **Test restore** |

```mermaid
flowchart LR
  F[Backup file] --> R[Read from the storage] --> U[Unpack, keep nothing] --> C{Checksums match?}
  C -- yes --> G[Checked]
  C -- no --> D[Damaged: run fails, mail and webhook]
```

- The checksum is made by Proxmox during the compression. One changed byte, or a missing end of the file, is enough to be found.
- The check changes nothing and needs no extra space, but it reads the full size of the file once more.
- Lifeboat needs to be able to read the storage. For the disk of its own machine that works by itself; for a NAS, set **Cloud access** under **Storage**. Otherwise the log says why a file was not checked.
- "Could not be read" is a warning and not the same as damaged: the file may be fine, but the share did not answer.
- Right after a backup, part of the file may still come from the memory of the storage. For an older backup, use **Check file** to know that the disk still holds it well.
- Only a restore test shows that a system boots. **Test the VMs you cannot do without.**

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
