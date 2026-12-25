# Installation

You need Docker with Compose, a Nimbus with backup support, and a NAS or USB disk for the backups.

## 1. Create an API token in Nimbus

You need a Nimbus version with backup support. As an administrator, go to **Settings > API Tokens > Create token** and choose the access **Backups only**. That token opens nothing else in Nimbus, and Nimbus refuses every Proxmox call that backups do not need.

## 2. Start Lifeboat

```sh
docker compose up -d
docker compose logs lifeboat     # shows the first password
```

Open `http://<docker-host>:8090`. Use HTTPS through your reverse proxy for anything but a first try, and keep it off the internet: with the password anyone can delete backups. The container needs to reach Nimbus and, for cloud copies, your NAS (SMB, port 445) and the internet.

## 3. First backup

1. **Hosts > Connect Nimbus.** Enter the address and the token. The Proxmox hosts then appear by themselves.
2. **Storage > Connect storage.** Use a NAS or USB disk, not a disk of the host itself. Give each standalone host its own share.
3. **Jobs > New job**, then **Run now**.
4. **Restore points > Test restore**, to know that the backup works.

Install and enable the QEMU guest agent in your VMs. Without it a restore test can only see that the VM powered on, not that the OS booted.

![Connecting and choosing what to back up](images/job.png)

## After that

- Change the password under **Settings**, or [sign in with Keystone](sign-in.md).
- Turn on the **mail report** there, so that you hear about it when a backup fails.
- Practise [disaster recovery](disaster-recovery.md) once.
- Save space and time with [incremental backups](incremental.md).
- Add a [copy in the cloud](cloud.md) of your most important VMs.

## Your own look

**Settings › Appearance › Branding**: enter the address of your Bastion and choose **Copy**. Lifeboat takes over the colours, the logo, the icon and the photo behind the sign-in page. From Nimbus it takes over the pictures; it tries that by itself when you connect Nimbus for the first time. Copy again after you change something there.

You can also set everything yourself: title, logo, icon and colours under **Branding**, and the photo, welcome title and text under **Sign-in page**. Changes show straight away, but others only see them after **Save**.

## Updating

```sh
docker compose pull && docker compose up -d
```

Settings, jobs and history are in the volume `lifeboat-data` and stay. Update when no job is running: a run that is interrupted is marked as failed.

## Settings of the container

| Setting | Default | |
| --- | --- | --- |
| Port | `8090` | The left number under `ports` in `compose.yaml` |
| `TZ` | `Europe/Amsterdam` | Time zone of the schedules |

Forgot the password? This makes a new one: `docker compose exec lifeboat python app.py reset-password`
