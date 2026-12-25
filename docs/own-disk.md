# A disk of the machine that runs Lifeboat

Proxmox writes the backups itself, so it cannot use a disk inside another machine directly. Lifeboat shares that disk over SMB from a small second container, and Nimbus carries it to Proxmox:

```
Proxmox ──> 127.0.0.1 on the host ──> SSH connection opened by Nimbus ──> disk of Lifeboat
```

The host makes no connection of its own, so it can stay closed and may sit in another network.

1. **Mount the disk** on the machine with Docker. Find it with `lsblk -f`; here it is `/dev/sdb`. **`mkfs` erases the disk**, so check the name.

   ```sh
   sudo mkfs.ext4 -L lifeboat /dev/sdb
   sudo mkdir -p /mnt/backup
   echo 'LABEL=lifeboat /mnt/backup ext4 defaults,nofail 0 2' | sudo tee -a /etc/fstab
   sudo mount -a
   ```

2. **Turn sharing on**, in the folder with `compose.yaml`:

   ```sh
   echo COMPOSE_PROFILES=disk >> .env
   docker compose up -d
   ```

   Another folder than `/mnt/backup`? Add `LIFEBOAT_DISK=/your/folder` to `.env`.

3. In Lifeboat: **Storage > Connect storage**, type **Disk of the machine that runs Lifeboat**. Enter the address of this machine. **Nimbus** must be able to reach it on port 445, and must have SSH access to the host (**Hosts** in Nimbus).

Lifeboat makes the password and a folder per Proxmox host by itself. [Copies in the cloud](cloud.md) work without further settings.

## Take care

- **All backups pass through Nimbus.** While Nimbus restarts, such as during an update, a running backup can fail. Start it again then.
- **Nimbus gone, and you need a backup?** The files are on this machine, in `/mnt/backup/<host>/dump`. Copy them to `/var/lib/vz/dump` on a Proxmox host and restore them there.
- **A virtual disk is usually on the same Proxmox host as your VMs.** Then you lose the backups together with the host. Add a copy in the cloud. Lifeboat keeps warning until there is one, unless you tick that the machine is not on that host.
- **Leave the VMs of Lifeboat and Nimbus out** of the job: choose **Only the VMs I choose**. Their own disk writes would wait for a backup that passes through them, and both can hang. Nimbus has [its own backup](https://github.com/civr/project_nimbus#backups-of-nimbus-itself). Turn off **Backup** for the extra disk in the settings of the Lifeboat VM.
- With thin provisioning, do not make the disk larger than what is free under it. A full pool stops every VM on it.
- If the disk is not mounted, sharing stays off, so backups never fill the system disk.
