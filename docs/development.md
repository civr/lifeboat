# Development

Python with FastAPI and SQLite, and a console in plain JavaScript without a build step.

| File | Does |
| --- | --- |
| `app.py` | Web server, sign-in and API |
| `sso.py` | Sign-in with OpenID Connect |
| `disk.py` | Shares a disk of this machine with Proxmox, in a container of its own |
| `look.py` | House style: accent, logo and photo, copied from Bastion or Nimbus |
| `engine.py` | Schedule, backups, restores, restore tests, reports |
| `cloud.py` | Cloud copies with rclone |
| `pve.py` | Calls to Proxmox, through Nimbus |
| `db.py` | Database |
| `static/` | The console. `style.css` and `icons.js` copy the look of Nimbus, and the sign-in page, notifications and motion of Bastion; change them when those change |
| `mock_nimbus.py` | A pretend Nimbus with Proxmox hosts, for the tests |

```sh
pip install -r requirements.txt httpx2
python -m unittest test_lifeboat     # the cloud tests need rclone in the PATH
LIFEBOAT_DATA=./data python app.py   # http://localhost:8080
```

The other end of `/api/backup` is `backend/app/routers/backup.py` in [project_nimbus](https://github.com/civr/project_nimbus). A new Proxmox call must be allowed there too.

Every push to `main` builds the image, runs the tests inside it and publishes it as `ghcr.io/civr/lifeboat:latest` (`.github/workflows/release.yml`). To run your own changes: `docker compose up -d --build`.
