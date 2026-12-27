# Troubleshooting

Start with **History**: choose the run and read its log. The log of Lifeboat itself: `docker compose logs lifeboat`.

| Message or problem | What to do |
| --- | --- |
| Nimbus does not accept this token | Make a new token in Nimbus with access **Backups only** and enter it under **Hosts** |
| There is no Nimbus with backup support at this address | Update Nimbus, or check the address |
| Nimbus sends this address on to another one | Enter the final address, usually with `https://` |
| No hosts appear | Only active Proxmox hosts in Nimbus are shown, no KVM or cloud hosts |
| Storage is **Not available** | Check in Proxmox whether the NAS is on and the share is reachable. A USB disk must be mounted at exactly the folder you entered |
| Not allowed for backups: datastore … | Update Nimbus; the older version does not know backup servers yet |
| permission check failed, or old backups on the backup server stay | Give the user there the role **DatastorePowerUser** |
| Damaged | A verify job on the backup server found errors. Make a new backup and check the disks there |
| The password no longer works after an update | An update keeps it. The log of the new container does not show the first password again, so use the one you set. If the jobs are gone too, the volume was removed (`docker compose down -v` does that) |
| I still see an old version | The version is at the bottom of the sign-in page. Run `git pull`, `docker compose pull` and `docker compose up -d`, and check that the browser opens the right machine |
| No way from Nimbus to … on port 445 | Allow port 445 from the machine that runs Nimbus to the machine that runs Lifeboat. Proxmox needs no rule |
| Could not offer the disk to … | Nimbus needs SSH access to the host: check the root password under **Hosts** in Nimbus. Port 445 on the host itself must be free |
| The disk is not shared yet | `docker compose logs disk` says why. Port 445 is taken when Samba already runs on the machine itself: `systemctl disable --now smbd` |
| No answer from the guest agent | Install `qemu-guest-agent` in the VM, enable **QEMU Guest Agent** under Options in Proxmox, and restart the VM |
| Not enough free space or memory for a test | Choose a storage with more room for the test. The full size of the disks counts, not the used part |
| Temporary VM was not removed | Look in Proxmox for `restore-test-…` and remove it by hand |
| A run does not stop | Choose **Stop** and then **Force kill** under **History** or **Jobs** |
| The task cannot be killed | It waits for a NAS or disk that does not answer; nothing can end it before that is back. Look at that storage first, otherwise restart the host. Other jobs already go on |
| VM is locked (backup) | Left by a backup that was broken off. Lifeboat unlocks the VM and tries again by itself, unless another backup runs on that host. For another kind of lock: **More Actions › Unlock VM** in Nimbus |
| Interrupted by a restart | Lifeboat stopped during the run. The backup itself may have finished; look under Restore points |
| Cannot open the share | Check the login and the share name. The account needs read access, and write access to bring copies back |
| There is no folder 'dump' there | Enter the folder that holds `dump`. Proxmox makes `dump` with the first backup |
| Cloud copies suddenly fail | Microsoft: the client secret may have expired. Google: the app may still be in testing mode |
| Old copy could not be removed | Your tenant may not allow permanent deletion. Remove it by hand and choose **Check contents** |
| … is not in a group that may use Lifeboat | Add the person to one of the groups in Keystone, or change the groups under **Settings › Security › Single sign-on** |
| This provider calls itself … | Enter the address of Keystone exactly as Keystone itself knows it |
| Mail could not be sent | Choose **Send test message** under **Settings › Notifications**; it shows the error |
| Mail about backups while the report is off | That comes from Proxmox itself (`vzdump backup status`). Update Lifeboat and Nimbus: from then on Lifeboat turns it off for its own backups |
