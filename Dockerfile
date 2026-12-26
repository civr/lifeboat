FROM rclone/rclone:1.76 AS rclone

FROM python:3.13-slim
COPY --from=rclone /usr/local/bin/rclone /usr/local/bin/rclone
WORKDIR /app
# Samba is only used by the service "disk", which shares a disk of this machine with Proxmox. zstd and lzop check backup files.
RUN apt-get update && apt-get install -y --no-install-recommends samba samba-common-bin zstd lzop && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd -u 10001 lifeboat && install -d -o lifeboat /data /disk
COPY app.py cloud.py db.py disk.py engine.py look.py pve.py sso.py ./
COPY static static
USER lifeboat
ARG VERSION
ENV PYTHONUNBUFFERED=1 LIFEBOAT_VERSION=$VERSION
VOLUME /data
EXPOSE 8080
HEALTHCHECK CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/',timeout=5)"
CMD ["python", "app.py"]
