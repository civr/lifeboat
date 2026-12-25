# Incremental backups

With an ordinary NAS every backup is a full one. With Proxmox Backup Server (PBS) as storage, only what changed is sent and stored. You keep working in Lifeboat; you need the screens of PBS only to set it up.

| | NAS or USB disk | Proxmox Backup Server |
| --- | --- | --- |
| Each backup | Full | Only what changed since the last one |
| Reads from the VM | Everything | Only the changes, while the VM stays on. After a restart, and for containers, everything is read once more, but only changes are stored |
| Restore, restore test, retention, protection | Yes | Yes, the same |
| [Copy in the cloud](cloud.md) | Yes | No, see below |

## Where to run it

Use a separate machine, or a VM. **Keep the datastore on other disks than the VMs you back up**, and preferably in another machine. Lifeboat cannot see where those disks are.

If PBS is a VM on a host that you back up to it, leave that VM out: choose **Only the VMs I choose** in the job. A backup server cannot back up itself while it is running. New VMs do not join such a job by themselves; Lifeboat shows them under **Needs attention**.

## Set up PBS

1. [Install Proxmox Backup Server](https://pbs.proxmox.com/docs/installation.html) and add a datastore. Give it a schedule for **garbage collection**, such as daily: only that frees space after old backups are removed.
2. In the datastore, make a **namespace** per Proxmox host, such as `pve1`. Two hosts in one namespace would mix up VMs with the same ID.
3. Under **Access Control**, add a user such as `lifeboat@pbs`, and give it the role **DatastorePowerUser** on `/datastore/<name>`. With DatastoreBackup, old backups cannot be cleaned up.
4. Add a **verify job**, such as weekly. If it finds a damaged backup, Lifeboat shows that too.
5. On the dashboard, choose **Show Fingerprint** and copy it.

## Connect it in Lifeboat

![Connecting a backup server](images/backup-server.png)

1. **Storage > Connect storage**, type **Proxmox Backup Server**. The Proxmox host must be able to reach PBS on port 8007.
2. Create a job, or edit one, and choose the new storage under **Save backups on**.
3. Run it twice. The second run shows under **History** how much was already there.
4. Do a **Test restore**.

When you move a job, the backups on the old storage stay there and are no longer cleaned up. Delete them under **Restore points** once you trust the new ones.

## With a copy in the cloud

PBS stores pieces, not files, so Lifeboat cannot copy its backups to a cloud. Keep a second job for that: your most important VMs to the NAS, for example every Sunday, with the cloud copy in that job.

## Good to know

- The size of a restore point is that of the whole VM, not of what it takes on the disk. See **Storage** for the space in use.
- Restoring single files is not in Lifeboat. Proxmox itself can do it from these backups, with **File Restore**.
