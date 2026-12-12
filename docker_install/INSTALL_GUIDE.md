# Draw Client 2.0 — Docker Setup Guide (Step by Step)

A step-by-step guide for installing and configuring Draw Client 2.0 with
Docker Compose. For the in-app equivalent (post-install configuration of the
system and the DICOM server), see the *Docker setup and configuration* page in
the Help Center (`/help/how-to/docker-setup-and-configuration/`).

## What this stack runs

| Service | Role |
|---|---|
| `db` | PostgreSQL 17 (application database) |
| `migrate` | One-shot container: runs `collectstatic`, DB migrations and superuser creation, then exits |
| `django-web` | Django web application (internal port 8000) |
| `frontend-proxy` | Nginx reverse proxy (default external port 8002) |
| `dicom-scp` | Standalone DICOM service — the only process listening on port 11112 (C-STORE / C-ECHO / C-FIND / C-MOVE / C-GET) plus the Query/Retrieve job poller |
| `celery` / `celery-beat` | Celery workers and beat scheduler (image processing pipeline) |
| `rabbitmq` | Message broker (management UI on port 15675 by default) |
| `memcached` | Django cache (AE validation on the DICOM SCP path) |

Prerequisites: a host with Docker and the Docker Compose plugin, and a folder
where DICOM files will be stored (a local folder or a network share).

![Docker Compose stack architecture](docker-architecture.svg)

## Step 1 — Place the files

Copy the contents of this `docker_install/` folder to your deployment
directory and rename the example files:

```bash
cp example.env                 .env
cp example.docker-compose.yml  docker-compose.yml
cp example.nginx.conf          nginx.conf
```

All later steps edit `.env` and `docker-compose.yml` in that directory.

## Step 2 — Edit the environment file (.env)

### Values you must change

| Variable | What to set |
|---|---|
| `DJANGO_SECRET_KEY` | Generate a new one (e.g. https://djecrety.ir/ or `python -c 'from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())'`) |
| `DJANGO_DB_PASSWORD` | A secure database password (must equal `POSTGRES_PASSWORD`) |
| `POSTGRES_PASSWORD` | Same value as `DJANGO_DB_PASSWORD` |
| `DJANGO_SUPERUSER_USERNAME` | Superuser username for the Django admin |
| `DJANGO_SUPERUSER_PASSWORD` | Superuser password (use a real one, not `admin`) |
| `DJANGO_SUPERUSER_EMAIL` | Superuser email |
| `DJANGO_FIELD_ENCRYPTION_KEY` | A 32-bit URL-safe **Fernet** key — see below |

### Fernet key

`DJANGO_FIELD_ENCRYPTION_KEY` is a URL-safe Fernet encryption key (32 bits,
base64 — it ends with `=`). It is used to encrypt sensitive fields, most
importantly the DRAW API bearer and refresh tokens. Generate one at
https://fernetkeygen.com/ (or `python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'`).

### Values you should review

| Variable | Notes |
|---|---|
| `DJANGO_DEBUG` | Keep `False` in production |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated domains/IPs, e.g. `draw.example.com,10.0.0.5` — do not leave as `*` in production |
| `CSRF_TRUSTED_ORIGINS` | Origins the browser calls, e.g. `http://your-server:8002` |
| `CSRF_COOKIE_SECURE` | Set `True` when serving over HTTPS |
| `DJANGO_DB_HOST` / `DJANGO_DB_PORT` | Defaults (`db` / `5432`) are correct for this compose file — they address the Postgres *container*, not the host |
| `DJANGO_DB_NAME` | Must match `POSTGRES_DB` |
| `POSTGRES_USER` / `POSTGRES_DB` | Defaults (`postgres` / `drawclient`) are fine |
| `MEMCACHED_LOCATION` | Default `memcached:11211` is correct for this compose file |
| `RABBITMQ_URL` | Default `pyamqp://guest:guest@rabbitmq:5672` is correct for this compose file |

### Network-share (CIFS) variables — only for CIFS storage

If the DICOM datastore lives on a network share (Step 3, option B), set:

| Variable | Meaning |
|---|---|
| `NETWORK_USER` | Username for the network share |
| `NETWORK_DOMAIN` | Domain for the network share |
| `NETWORK_PASSWORD` | Password for the network share |
| `NETWORK_PATH` | Share path, e.g. `//server/share` |

## Step 3 — Configure the DICOM data volume

The `dicomdata` volume is where DICOM files are stored; it is mounted at
`/app/datastore` in every application container. `postgres_data` and
`app_data` are named volumes (database and application code) and need no
changes.

In `docker-compose.yml`, **uncomment exactly one** of the two `volumes:`
sections at the bottom.

### Option A — Local folder (bind mount)

```yaml
volumes:
  postgres_data:
  app_data:
  dicomdata:
    driver: local
    driver_opts:
      o: bind
      type: none
      device: "/mnt/share/dicom_processing_test/datastore"
```

Replace `device:` with the path to your local datastore folder (it is created
on first start if missing; on Windows you can use e.g. `D:/dicomdata`).

### Option B — Network share (CIFS)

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

The `${NETWORK_*}` variables are read from the `.env` file (Step 2, CIFS
variables). The `uid=1000,gid=1000` options match the `appuser` (UID 1000)
the application runs as inside the containers.

## Step 4 — extra_hosts (only if you will use C-MOVE)

C-FIND and C-ECHO work without any extra configuration. If the DICOM server
must perform **C-MOVE** (retrieval where the remote system pushes the files
*back* to us), the remote system has to be reachable by name. Add the remote
machine's hostnames to `extra_hosts` (uncomment the block) in **both** the
`django-web` and `dicom-scp` services — outbound Query/Retrieve runs in
`dicom-scp`:

```yaml
    extra_hosts:
      - "ctkstore=172.12.12.21"
      - "varian=172.16.23.1"
```

You can add as many entries as needed. When the application talks to a remote
service that was configured with `extra_hosts`, the remote node must be
identified **by hostname, not IP address** (the hostnames above are the names
registered on the remote system).

## Step 5 — Ports

The compose file publishes the following host ports by default; change the
*host-side* number (left of `:`) if it collides with other services:

| Service | Default mapping | What it exposes |
|---|---|---|
| `db` | `5433:5432` | PostgreSQL (host-side access/debugging) |
| `rabbitmq` | `5675:5672` | AMQP broker |
| `rabbitmq` | `15675:15672` | RabbitMQ management UI |
| `memcached` | `11212:11211` | Memcached |
| `frontend-proxy` | `8002:80` | The application (this is the URL users open) |
| `dicom-scp` | `11112:11112` | DICOM SCP — modalities/PACS push to `host:11112` |

Example — move the host-side Postgres port from 5433 to 5436:

```yaml
  db:
    ...
    ports:
      - "5436:5432"   # host port 5436 -> container port 5432
```

Only the host-side port changes; the container-side port stays the same, so no
`.env` or Django setting needs to change. **Do not** change the
`11112:11112` mapping to a different *container* port — the DICOM service
binds 11112 inside the container. If you must run DICOM on another host port,
use e.g. `"11113:11112"` and point the modalities at the new host port.

## Step 6 — Host directory permissions

The containers run as `appuser` (UID/GID 1000). The bind-mounted
`./logs` and `./staticfiles` directories must be writable by that user:

```bash
sudo chown -R 1000:1000 ./logs
sudo chown -R 1000:1000 ./staticfiles
```

(Or, less secure but simpler: `chmod -R 777 ./logs ./staticfiles`.)
Custom CA certificates can be placed in `./certs` — the folder is mounted
read-only into `/usr/local/share/ca-certificates`.

## Step 7 — Start and verify

```bash
docker compose up -d
docker compose logs -f migrate      # one-shot migrator: collectstatic, migrate, createsuperuser
```

The `migrate` container is the **only** container that runs migrations;
`django-web`, `celery`, `celery-beat` and `dicom-scp` wait for it to finish
before starting, so you never get parallel-migration errors. Migrations are
safe to re-run:

```bash
docker compose run --rm migrate
```

Then check the rest:

```bash
docker compose ps            # all services should be Up / healthy
docker logs -f dicom-scp     # DICOM association + handler lines
```

1. **Web app** — open `http://<host>:8002` in a browser and log in with the
   superuser you created in `.env`.
2. **Database** — `docker compose exec db pg_isready -U postgres -d drawclient`.
3. **DICOM port** — the listener should be up: the `dicom-scp` healthcheck
   does a TCP connect to 11112. (On a fresh install the *listener* stays
   stopped until you enable the service in the app — see Step 8.)
4. **DICOM connectivity** — from a modality or `dcm4che`-style test tool,
   send a C-ECHO to `<host>:11112`.

## Step 8 — First-run configuration in the app

After the stack is up, do the site configuration in the web UI:

1. **Configuration → Configuration (System Configuration)** — set the DRAW API
   base URL, client ID, and bearer/refresh tokens, and confirm the **DICOM
   folder** points at the datastore (default `/app/datastore` for Docker
   installs).
2. **Configuration → DICOM Configuration** — set the AE title, host, port
   and storage structure. Register your modalities/PACS as
   **Remote DICOM Nodes** (AE titles, directions, capabilities). The
   `dicom-scp` container's listener accepts C-STORE/C-ECHO as soon as the
   container is up.

Both pages are covered in the Help Center: *System configuration*
(`/help/how-to/system-configuration/`) and *Configure the DICOM server*
(`/help/how-to/configure-dicom-server/`).

## Day-2 operations notes

- **DICOM service**: `docker compose stop|start dicom-scp`, logs via
  `docker logs -f dicom-scp`. Queued Query/Retrieve jobs stay `pending` while
  it is down and are picked up when it returns. Optional tuning:
  `DICOM_QR_POLL_INTERVAL`, `DICOM_QR_WORKERS`, `DICOM_JOB_STALE_SECONDS`
  (defaults are fine).
- **Long migrations** (e.g. the study/series dedupe + concurrent unique-index
  migration): stop the long-running containers first, run the migrator, then
  start:
  `docker compose stop django-web celery celery-beat && docker compose run --rm migrate && docker compose up -d`
- **After a Docker image upgrade**: the named volume `app_data` keeps the
  *first* image's code. If a newly released migration is missing from the
  running containers, recreate the volume (safe with Postgres, since only app
  code lives in it — **but if you switched the database to SQLite inside
  `/app`, back up first**):
  `docker compose down && docker volume rm <project>_app_data && docker compose up -d`
  Verify with: `docker compose run --rm django-web python manage.py showmigrations dicom_handler | tail`
