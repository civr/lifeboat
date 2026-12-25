# A disk of the machine that runs Lifeboat

Proxmox writes the backups itself, so it cannot use a disk inside another machine directly. Lifeboat shares that disk with Proxmox over SMB, from a small second container.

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

3. In Lifeboat: **Storage > Connect storage**, type **Disk of the machine that runs Lifeboat**. Enter the address of this machine. Proxmox must be able to reach it on port 445.

Lifeboat makes the password and a folder per Proxmox host by itself. [Copies in the cloud](cloud.md) work without further settings.

## Take care

- **A virtual disk is usually on the same Proxmox host as your VMs.** Then you lose the backups together with the host. Add a copy in the cloud. Lifeboat keeps warning until there is one, unless you tick that the machine is not on that host.
- **Leave the Lifeboat VM out** of the job: choose **Only the VMs I choose**. And turn off **Backup** for the extra disk in the settings of that VM.
- With thin provisioning, do not make the disk larger than what is free under it. A full pool stops every VM on it.
- If the disk is not mounted, sharing stays off, so backups never fill the system disk.
