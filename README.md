# Lifeboat

Backup console for Proxmox VE, in one small Docker container. It works through **Nimbus**, so the Proxmox hosts can stay closed to everything else.

![The overview of Lifeboat](docs/images/overview.png)

- **Jobs** on a schedule, with retention per day, week and month, and a second try when a VM fails
- **Incremental backups**, with Proxmox Backup Server as storage behind it
- **Restore** as a new VM; an existing VM is never overwritten
- **File check** after every backup: reads the file back and compares its checksums, with [size, speed and result per VM](docs/usage.md#report-of-a-run)
- **A warning when a backup is suddenly much larger or smaller** than the one before it, a sign of ransomware or lost data
- **Restore tests**: boots a backup without network, checks it and removes it again
- **A disk of the machine that runs Lifeboat** as backup storage, next to a NAS or USB disk
- **Encrypted copies** in SharePoint, OneDrive for work or Google Drive
- **Quick backup** of one VM, and restore points that no clean-up may touch
- **Reports** by mail, and a webhook for Home Assistant
- **Sign in with Keystone** or another OpenID Connect provider, with roles for administrators, operators and viewers
- **Notifications** in the corner and under the bell when a run finishes
- The same look as Bastion, Nimbus and Keystone, and it [takes over your own accent, logo and photo](docs/installation.md#your-own-look)

Not in Lifeboat: restoring single files. See [How it works](docs/how-it-works.md).

## Quick start

```sh
git clone https://github.com/civr/lifeboat && cd lifeboat
docker compose up -d
docker compose logs lifeboat     # shows the first password
```

Open `http://<docker-host>:8090` and connect Nimbus. The steps are in [Installation](docs/installation.md).

## Documentation

| Read this | To |
| --- | --- |
| [Installation](docs/installation.md) | set it up, make the first backup, update |
| [Using Lifeboat](docs/usage.md) | work with jobs, retention, restores, tests and reports |
| [A disk of this machine](docs/own-disk.md) | use a second disk of the Lifeboat server |
| [Incremental backups](docs/incremental.md) | store only what changed |
| [Signing in](docs/sign-in.md) | sign in with Keystone or another provider |
| [Copies in the cloud](docs/cloud.md) | connect SharePoint, OneDrive or Google Drive |
| [Disaster recovery](docs/disaster-recovery.md) | get everything back when Nimbus or Lifeboat is gone. **Read and practise this first.** |
| [How it works](docs/how-it-works.md) | see what happens during a backup, when you can trust it, and the security and limits |
| [Troubleshooting](docs/troubleshooting.md) | find out why something does not work |
| [Development](docs/development.md) | change the code |
