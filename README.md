# Lifeboat

Backup console for Proxmox VE: jobs, storage, restores and automatic restore tests, in one small Docker container.

Lifeboat works through **Nimbus**, so the Proxmox hosts can stay closed to everything else. Proxmox makes the backups itself (vzdump) and writes them straight to your storage; no backup data passes through Nimbus or Lifeboat.

## 1. Create an API token in Nimbus

You need a Nimbus version with backup support. As an administrator, go to **Settings > API Tokens > Create token** and choose the access **Backups only**. That token opens nothing else in Nimbus, and Nimbus refuses every Proxmox call that backups do not need.

## 2. Start Lifeboat

```sh
docker compose up -d --build
docker compose logs lifeboat     # shows the first password
```

Open `http://<docker-host>:8090`. Use HTTPS through your reverse proxy for anything but a first try, and keep it off the internet: whoever signs in can delete backups. The container only needs to reach Nimbus.

## 3. First backup

1. **Hosts > Connect Nimbus.** Enter the address and the token. The Proxmox hosts then appear by themselves.
2. **Storage > Connect storage.** Use a NAS or USB disk, not a disk of the host itself. Give each standalone host its own share.
3. **Jobs > New job**, then **Run now**.
4. **Restore points > Test restore**, to know that the backup works.

Install and enable the QEMU guest agent in your VMs. Without it a restore test can only see that the VM powered on, not that the OS booted.

## Good to know

- **Every backup is a full one.** Compressed, but not incremental, so it takes more space than Veeam. Watch the retention.
- **Whole VMs only.** There is no restore of single files, and no application restore for Active Directory or SQL.
- **Retention is done by Proxmox** per VM and storage. It also removes older backups made outside Lifeboat, unless they are protected.
- **Backups are not encrypted**, unless the storage does that.
- A restore never overwrites a VM. Restored copies are disconnected from the network by default.
- A restore test needs free space for the full size of the disks and free memory for the VM. Otherwise it does not start.
- Proxmox reserves some settings for `root@pam`. Restoring VMs with passthrough hardware, or containers with host folders mounted, may therefore fail through Nimbus.
- During a Nimbus update, a running backup continues. Lifeboat waits up to 10 minutes for Nimbus to come back.
- One run at a time per host. A schedule missed while Lifeboat was off runs as soon as it is back.
- The volume `lifeboat-data` holds the Nimbus token in plain text. Treat it as a secret.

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

## Development

```sh
pip install -r requirements.txt httpx2
python -m unittest test_lifeboat   # runs against mock_nimbus.py
```
