---
title: Docker setup and configuration
summary: Step-by-step Docker Compose install — key environment variables, storage volumes, extra_hosts for C-MOVE, and the key system and DICOM server configuration.
updated: '2026-12-06'
status: current
audience: admin-staff
---

*Goal: install the DRAW client with Docker Compose, configure the deployment
environment (environment variables, storage volume, C-MOVE host entries), and
then set up the key system and DICOM server configuration in the web UI.*

**Prerequisites**

- A host with Docker and the Docker Compose plugin
- A folder (or network share) where DICOM files will be stored
- The `docker_install/` folder shipped with the deployment:
  `example.env`, `example.docker-compose.yml`, `example.nginx.conf`

## Step 1 — Place the files

Copy the contents of `docker_install/` into your deployment directory and
rename:

```bash
cp example.env                 .env
cp example.docker-compose.yml  docker-compose.yml
cp example.nginx.conf          nginx.conf
```

## Architecture

![Docker Compose stack architecture](img/docker-architecture.svg)

The eight long-running services (plus the one-shot `migrate` container) and
their key relationships: the browser reaches the app through nginx
(`frontend-proxy`), modalities and remote PACS reach the DICOM service on
port 11112, and all application containers address `db`, `memcached` and
`rabbitmq` by service name. The three storage volumes at the bottom are
configured in Steps 2–3 below.

## Step 2 — Set the key environment variables (.env)

These **must** be changed for a production install:

| Variable | What to set |
|---|---|
| `DJANGO_SECRET_KEY` | A freshly generated Django secret key |
| `DJANGO_DB_PASSWORD` / `POSTGRES_PASSWORD` | One secure password; both values must match |
| `DJANGO_SUPERUSER_USERNAME` / `_PASSWORD` / `_EMAIL` | The Django admin superuser (never leave `admin`/`admin`) |
| `DJANGO_FIELD_ENCRYPTION_KEY` | A 32-bit URL-safe **Fernet** key (ends in `=`); used to encrypt the API bearer/refresh tokens |

Review and set for your site:

- `DJANGO_DEBUG` — `False` in production
- `DJANGO_ALLOWED_HOSTS` — your real domain/IP, not `*`
- `CSRF_TRUSTED_ORIGINS` — the origin users open, e.g. `http://your-server:8002`
- `DJANGO_DB_NAME` must match `POSTGRES_DB`
- `DJANGO_DB_HOST`/`POSTGRES_USER`, `MEMCACHED_LOCATION`, `RABBITMQ_URL` — the
  compose defaults (`db`, `postgres`, `memcached:11211`,
  `pyamqp://guest:guest@rabbitmq:5672`) are correct for this stack; change
  only if the topologies differ.

If the DICOM datastore is on a **network share**, also set
`NETWORK_USER`, `NETWORK_DOMAIN`, `NETWORK_PASSWORD` and `NETWORK_PATH`
(e.g. `//server/share`) — they are consumed by the CIFS volume in Step 3.

## Step 3 — Configure the storage volume

The `dicomdata` volume holds the DICOM datastore (mounted at
`/app/datastore` in the app containers). In `docker-compose.yml`, uncomment
**one** of the two `volumes:` sections at the bottom:

**Local folder (bind mount):**

```yaml
volumes:
  postgres_data:
  app_data:
  dicomdata:
    driver: local
    driver_opts:
      o: bind
      type: none
      device: "/path/to/local/dicomdata"   # e.g. D:/dicomdata on Windows
```

**Network share (CIFS):**

```yaml
volumes:
  postgres_data:
  app_data:
  dicomdata:
    driver_opts:
      type: cifs
      o: "username=${NETWORK_USER},domain=${NETWORK_DOMAIN},password=${NETWORK_PASSWORD},rw,uid=1000,gid=1000,file_mode=0660,dir_mode=0770"
      device: ${NETWORK_PATH}
```

The `uid=1000,gid=1000` options match the `appuser` (UID 1000) the
containers run as. `postgres_data` (database) and `app_data` (application
code) are named volumes and need no configuration. The bind-mounted
`./logs` and `./staticfiles` directories on the host must be writable by
UID 1000 (`sudo chown -R 1000:1000 ./logs ./staticfiles`).

## Step 4 — extra_hosts (only for C-MOVE)

C-ECHO and C-FIND need no extra configuration. If the DICOM server must run
**C-MOVE** retrievals (the remote system pushes the files back to us), the
remote machine must be resolvable by name. Uncomment the `extra_hosts` block
in the **`django-web` and `dicom-scp`** services (outbound Query/Retrieve
runs in `dicom-scp`):

```yaml
    extra_hosts:
      - "ctkstore=172.12.12.21"
      - "varian=172.16.23.1"
```

Add one entry per remote machine. Remote nodes that use `extra_hosts` must
be identified **by hostname, not IP address**, in the remote-node
configuration.

## Step 5 — Ports

Default host-side ports; change only the left-hand (host) value on a
collision: `8002` (nginx → the app), `5433` (Postgres), `5675`/`15675`
(RabbitMQ / management), `11212` (memcached), and **`11112`** (DICOM SCP —
modalities and PACS push to `<host>:11112`). The container-side port stays
fixed; only the host port may change (e.g. `"11113:11112"` to run DICOM on a
different host port, then point the senders there).

## Step 6 — Start and verify

```bash
docker compose up -d
docker compose logs -f migrate     # one-shot migrator, then the services start
docker compose ps                  # all services Up / healthy
docker logs -f dicom-scp           # DICOM association + handler lines
```

Only the `migrate` container runs DB migrations; the web, Celery and DICOM
services wait for it. Then open `http://<host>:8002`, log in as the
superuser, and send a C-ECHO test (e.g. from a modality or test tool) to
`<host>:11112` once the DICOM service is enabled below.

## Key system configuration (Configuration → Configuration)

The site-level settings that connect this client to the DRAW API and define
where DICOM data lives — full details in
[System configuration](/help/how-to/system-configuration/):

- **Draw base url** and **Client id** — API server address (must end with
  `/`) and the case-sensitive client ID issued for your center.
- **Draw bearer token** / **Draw refresh token** — issued by the DRAW API
  server; stored encrypted (this is what `DJANGO_FIELD_ENCRYPTION_KEY`
  protects).
- **DICOM folder** (`folder_configuration`) — default `/app/datastore` for
  Docker installs; must match the `dicomdata` volume from Step 3. This is
  the same path the DICOM server stores into.
- **Data pull start datetime** and the **Exclude localizer series** /
  **Exclude secondary capture** filters — control which series the pipeline
  picks up from the folder.

## Key DICOM server configuration (Configuration → DICOM Configuration)

The built-in DICOM SCP runs as a separate container (`dicom-scp`) — full
details in [Configure the DICOM server](/help/how-to/configure-dicom-server/).
The settings that matter on setup:

- **Network Configuration** — **AE Title** (max 16 chars, e.g. `DRAW_SCP`),
  **Host** (`0.0.0.0`), **Port** (default 11112 — must match the compose
  port mapping).
- **service_enabled** — the listener stays *stopped* on a fresh install
  until this is switched on; the service then starts automatically (no
  restart buttons in the UI).
- **DIMSE Services** — which of C-ECHO / C-STORE / C-FIND / C-MOVE / C-GET
  are enabled (C-MOVE additionally needs the `extra_hosts` entries from
  Step 4 and the remote node registered for incoming C-STORE).
- **Security & Access Control** — **Require Calling AE Validation** so only
  registered AE titles can connect; register each modality/PACS as a
  **Remote DICOM Node** (host:port, in/out AE titles, capabilities) and use
  **Test Connection** (C-ECHO) to confirm.
- **Storage Configuration** — storage structure (default: Patient/Study/
  Series hierarchy), file naming, and optional retention/cleanup settings.
- **Logging & Monitoring** — enable file and connection logging while you
  commission modalities; check the
  [Log Console](/help/how-to/view-logs/) for association events.

Configuration changes are picked up by the running service automatically
(the listener restarts itself when AE Title/Host/Port change) — no manual
restart is needed.

## Troubleshooting

**Q: The web app is up but the DICOM port is refused.**
A: Check `docker compose ps` for `dicom-scp` (it requires `db`, `memcached`
and `rabbitmq`), then confirm **service_enabled** is on in the DICOM
configuration — a fresh install does not start the listener until it is
enabled.

**Q: A modality cannot push (C-STORE) or C-ECHO fails.**
A: In order: (1) the modality's *calling* AE title is registered under
Remote DICOM Nodes (and **Require Calling AE Validation** is on), (2)
`<host>:11112` is reachable, (3) the listener is up (see above). See
[Configure the DICOM server](/help/how-to/configure-dicom-server/) for the
full troubleshooting list.

**Q: C-MOVE from a remote PACS fails with an unknown destination (A801).**
A: The destination AE title is not registered, or the remote machine is not
resolvable by name — add it to `extra_hosts` (Step 4) in both `django-web`
and `dicom-scp`, restart the stack, and identify the remote node by
hostname.

**Q: After a Docker image upgrade, new features/migrations seem missing.**
A: The `app_data` volume keeps the first image's code; recreate it (safe
with Postgres) with `docker compose down && docker volume rm
<project>_app_data && docker compose up -d`. Verify with `docker compose
run --rm django-web python manage.py showmigrations dicom_handler | tail`.

## Related

- [System configuration](/help/how-to/system-configuration/)
- [Configure the DICOM server](/help/how-to/configure-dicom-server/)
- [Query a remote PACS](/help/how-to/query-remote-pacs/)
- [View the Log Console](/help/how-to/view-logs/)
- [Monitor automatic DICOM series processing](/help/how-to/monitor-series-processing/)
