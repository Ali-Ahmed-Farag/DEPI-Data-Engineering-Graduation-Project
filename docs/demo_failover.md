# Demo backup and automatic failover

This runbook prepares a read-only demo copy from the validated full-source backup and routes the API / Grafana to it automatically when the primary PostgreSQL instance is unavailable.

## What happens automatically

- **External source failure (Metro, FX/Gold API, World Bank, or CBE):** no database restore is needed. A failed extraction does not replace the last successful warehouse snapshot; the API and Grafana continue to read the persisted rows from the primary database.
- **Primary PostgreSQL failure:** FastAPI tries the primary database first and falls back to the pre-restored `demo-postgres` database when a read query fails. Grafana connects through HAProxy; HAProxy uses runtime Docker DNS service discovery and TCP health checks, prefers the primary server, and marks the demo server as its backup. The demo PostgreSQL container has a stronger SQL healthcheck that validates the reader role and required serving view before the router starts.
- **Both databases unavailable:** the API returns HTTP 503. The system must not claim the demo is healthy when no database can serve requests.

The demo database is a **frozen snapshot**. Airflow remains connected directly to the primary PostgreSQL instance and never writes into the demo fallback database.

## 1. Prepare the verified backup

Download `eco_real_backup.dump` from the [team Google Drive folder](https://drive.google.com/drive/folders/1O-u_dPB6MqnOICOzNCt_DY_t5YcwQLYS?usp=drive_link).

From the repository root, place it at `backups/eco_real_backup.dump`.

PowerShell verification:

```powershell
New-Item -ItemType Directory -Force backups | Out-Null
Get-FileHash .\backups\eco_real_backup.dump -Algorithm SHA256
(Get-Item .\backups\eco_real_backup.dump).Length
```

Expected SHA-256:
`0E27E508A6CBE4762E4A36601832CA076768DF9BD2904B50F40E413CBC078F98`

Expected size: `1309340` bytes.

The binary dump is intentionally ignored by Git. Do not commit it.

## 2. Start the project

Copy `.env.example` to `.env`, set the normal project passwords, then run:

```powershell
docker compose up -d --build
docker compose ps
Invoke-RestMethod http://localhost:8000/health
```

On first start, `demo-postgres` verifies the mounted dump's exact size and SHA-256 before running `pg_restore`. It restores into its own persistent `demo-pgdata` volume, not the primary `pgdata` volume. A missing or mismatched dump causes the demo database initialization to fail closed.

The API health response reports `active_database = primary` during normal operation. The demo PostgreSQL service is not published to a host port. Compose considers the demo database healthy only after the read-only `reader` account can query `serving.v_latest_prices`; a failed or incomplete restore therefore keeps the API and router from starting.

## 3. Verify automatic failover safely

This test stops only the primary PostgreSQL container. It does not delete or reset any volume.

```powershell
docker compose stop postgres
Start-Sleep -Seconds 6
Invoke-RestMethod http://localhost:8000/health
Invoke-RestMethod http://localhost:8000/prices/latest
```

Expected health response while primary is stopped:

- `status = degraded`
- `active_database = demo_fallback`
- `primary_available = false`
- `demo_fallback_available = true`

The API endpoints return rows from the verified demo snapshot. Grafana uses `db-router:5432`; HAProxy checks PostgreSQL TCP availability every 2 seconds and selects the `backup` server after the primary has two failed checks. The demo target is gated by its SQL/view healthcheck.

Bring the primary back:

```powershell
docker compose start postgres
Start-Sleep -Seconds 8
Invoke-RestMethod http://localhost:8000/health
```

The API prefers primary again as soon as it is queryable. HAProxy returns new Grafana connections to primary after two successful checks.

## 4. Important boundaries

- Do **not** run `docker compose down -v` as part of a recovery test. It deletes the primary PostgreSQL, Airflow, and Grafana volumes.
- Do not point Airflow's metadata connection or `eco_db` write connection at the demo database. The demo snapshot is for read-only presentation traffic.
- Source/API failure does not trigger database failover: the existing primary DWH snapshot remains the preferred source of truth.
- FastAPI tries the demo database after any PostgreSQL query error. HAProxy's PostgreSQL protocol health check detects an unavailable PostgreSQL server; it is not a full audit of every table or view. A schema-level problem while the primary server still accepts PostgreSQL connections may need manual Grafana datasource failover.
- The demo archive is restored only when the `demo-pgdata` volume is empty. Replacing the file on disk does not overwrite an already initialized demo database. If the first restore fails, correct the archive and remove **only the demo volume** before retrying; never remove the primary `pgdata` volume. In PowerShell, identify the exact volume with `docker volume ls` (the name ends in `_demo-pgdata`) and remove only that volume after stopping the demo service.

## Service overview

| Component | Primary path | Fallback behavior |
|---|---|---|
| FastAPI | `postgres:5432/eco` | Retries reads against `demo-postgres:5432/eco` |
| Grafana | `db-router:5432` → primary PostgreSQL | HAProxy switches to demo PostgreSQL server |
| Airflow | Direct primary PostgreSQL | No failover to demo; pipeline writes remain isolated |
