# Disaster recovery

Nimbus and Lifeboat are probably VMs you back up too, so practise this **before** you need it. On the screen or console of the Proxmox host itself, as root:

```sh
pvesm status                                  # is the backup storage connected?
pvesm list nas-backup                         # find the backup
qmrestore <volume> <free VM ID> --storage local-lvm       # VM
pct restore <free ID> <volume> --storage local-lvm        # container
```

On a new host, first connect the share again: `pvesm add nfs nas-backup --server <NAS> --export <path> --content backup`.

For a [backup server](incremental.md): `pvesm add pbs backup-server --server <address> --datastore <name> --namespace <namespace> --username <user> --password --fingerprint <fingerprint>`. If the backup server itself is lost but its disks are not, install it again and add the existing datastore.

Keep the NAS login and the Proxmox root password somewhere outside your homelab.

## Keep outside your homelab

- The root password of Proxmox
- The address, share and login of the NAS
- For a backup server: its address, datastore, namespace, login and fingerprint
- The recovery key of each cloud
- This page

## In which order

1. The backup server, if you use one, and a Proxmox host with the backup storage connected
2. The domain controller and DNS
3. Nimbus, with its database
4. Keystone, if other apps sign in through it
5. Lifeboat, and through it the rest

## From the cloud, without Lifeboat

Download the files from the folder `Lifeboat` with a browser; they end in `.bin`. Then decrypt them with [rclone](https://rclone.org) and your recovery key:

```sh
export RCLONE_CONFIG_OPEN_TYPE=crypt RCLONE_CONFIG_OPEN_REMOTE=/folder/with/bin/files
export RCLONE_CONFIG_OPEN_FILENAME_ENCRYPTION=off RCLONE_CONFIG_OPEN_DIRECTORY_NAME_ENCRYPTION=false
export RCLONE_CONFIG_OPEN_PASSWORD=$(rclone obscure '<recovery key>')
rclone copy open: /folder/for/the/result
```

A fresh Lifeboat can also open them: connect the same cloud and enter the recovery key.
