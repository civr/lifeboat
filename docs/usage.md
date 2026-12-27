# Using Lifeboat

## Overview

The first page answers one question: could I get everything back? **Needs attention** lists what stands in the way. Running and earlier work is under **History**, with the percentage, speed and time left of the VM that is busy. Proxmox gives no percentage for containers.

When a VM fails, the run waits 10 minutes and shows **Second try at** with the time; **Stop** skips that.

**Stop** ends a run through Proxmox. When it stays on **Stopping**, the same button becomes **Force kill**: Nimbus then kills the task on the host itself, lets go of the disk it was waiting for, unlocks the VM and removes the half backup file, and the other jobs go on. The log says when even that did not work. When a run finishes, a note appears in the corner; the **bell** keeps the last ones.

| Status of a VM | Means |
| --- | --- |
| Protected | It has a backup that is recent for the schedule of its job |
| Backup is old | The last backup is older than the schedule allows |
| No active job | There is a backup, but no job makes new ones |
| No backup | There is nothing to restore |

"Only on the host itself" means that the backup is lost together with the host. Use a NAS.

## Jobs

- **What to back up:** every VM on a host, including ones you add later, or only those you choose. To skip one disk, such as a media disk, turn off **Backup** on that disk in Proxmox.
- **Mode:** *Snapshot* keeps the VM running and is right for almost everything. *Stop* shuts the VM down during the backup.
- **A VM that fails** is tried once more after 10 minutes. The others continue.
- **One run at a time per host.** A schedule that was missed while Lifeboat was off runs as soon as it is back.

## Retention

After each backup Proxmox removes what is no longer needed, per VM and per storage. With 7 daily and 4 weekly you keep the newest backup of each of the last 7 days that have one, and then of 4 earlier weeks.

- It also counts and removes backups that were made outside Lifeboat.
- **Protect** (under Restore points) keeps a backup out of every clean-up until you remove the protection.
- Lifeboat refuses two jobs with different retention for the same VM on the same storage, because they would remove each other's backups.
- On a NAS every backup is a full one, so estimate the space: size of one backup × number you keep. A [backup server](incremental.md) stores only the changes.

## Quick backup

**Virtual machines**, choose one, **Quick backup**. Useful before an update. It removes nothing, but a later job on the same storage can clean it up. Tick **Protect** to prevent that.

## Restore

![Restoring a backup](images/restore.png)

A restore always makes a new VM. If the original still exists, the copy gets another ID, new MAC addresses and disconnected network cards, so that both can run side by side. If the original is gone, you can use its old ID and it comes back as it was.

To replace a broken VM: restore it, check the copy, turn the original off, and connect the network of the copy.

## Restore test

Lifeboat restores the backup to a temporary VM without network, boots it, waits for the guest agent and removes it again. In a job, one VM is tested per run and the VMs take turns.

- Install and enable the **QEMU guest agent**. Without it Lifeboat only sees that the VM powered on and gives a warning.
- The test needs free space for the full size of the disks, and free memory. If there is too little, it does not start.
- It proves that the system boots, not that every application inside works.

## Report of a run

![The report of a backup run](images/report.png)

Under **History**, choose a run. The same report is under the job itself.

| Figure | Means |
| --- | --- |
| Read from disks | The full size of the disks that Proxmox went through, and how much of it was empty |
| Stored | Size of the backup files, after compression and without the empty parts |
| Speed | Read per second. A disk with much empty space looks very fast |
| Files checked | Backup files that were read back completely with the right checksums |

- **Not in the backup** names the disks for which **Backup** is turned off in Proxmox.
- **Much larger** or **Much smaller than the backup before it** is a warning: the size changed by half or more, and by at least 1 GiB. It can be normal, for example after a new disk or a large clean-up. It can also mean that ransomware encrypted the VM, because encrypted data hardly compresses, or that data is gone. If you did not expect it, first **Protect** an older restore point, so that no clean-up removes it, and then look at the VM. The next backup is compared with this one, so the warning comes once.
- Lifeboat cannot see this on a backup server, which gives no size per backup, and it says little when most of the data hardly compresses anyway, such as films and photos.
- **Checked** or **Damaged** also shows under **Restore points**. A VM whose only backup is damaged does not count as protected.
- **Check file**, on a restore point, reads an older backup again.

[How it works](how-it-works.md#is-the-backup-good) explains what each result proves.

## Mail and webhook

Under **Settings**:

- **Mail report** after every run or only with problems. It is off until you turn it on. **Send test message** tries what is filled in, saved or not.
- Lifeboat tells Proxmox not to mail about these backups itself. Backup jobs that you made in Proxmox keep their own mail.
- **Webhook** for problems only. It sends JSON with `title`, `status` and `message`; a Home Assistant webhook works.
