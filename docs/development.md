# Development

Python with FastAPI and SQLite, and a console in plain JavaScript without a build step.

| File | Does |
| --- | --- |
| `app.py` | Web server, sign-in and API |
| `engine.py` | Schedule, backups, restores, restore tests, reports |
| `cloud.py` | Cloud copies with rclone |
| `pve.py` | Calls to Proxmox, through Nimbus |
| `db.py` | Database |
| `static/` | The console. The colours are at the top of `style.css` and follow Bastion |
| `mock_nimbus.py` | A pretend Nimbus with Proxmox hosts, for the tests |

```sh
pip install -r requirements.txt httpx2
python -m unittest test_lifeboat     # the cloud tests need rclone in the PATH
LIFEBOAT_DATA=./data python app.py   # http://localhost:8080
```

The other end of `/api/backup` is `backend/app/routers/backup.py` in [project_nimbus](https://github.com/civr/project_nimbus). A new Proxmox call must be allowed there too.
