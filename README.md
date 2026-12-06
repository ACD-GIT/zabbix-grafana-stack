# Zabbix + Grafana Monitoring Stack

A self-hosted monitoring stack you can stand up with one command: Zabbix 7.0 LTS on PostgreSQL, Grafana with the Zabbix plugin already wired in, and a small API tool for the bulk jobs that are slow in the web UI.

It reflects how I run monitoring day to day: Zabbix collects and alerts, Grafana gives the team readable dashboards, and hosts and maintenance windows are managed from files and scripts instead of clicks.

## What's in it

```mermaid
flowchart LR
  A[Agents / SNMP devices] -->|10050 / 161| ZS[Zabbix server]
  A2[Active agents] -->|10051| ZS
  ZS --> PG[(PostgreSQL 16)]
  ZW[Zabbix web :8080] --> PG
  G[Grafana :3000] -->|Zabbix API| ZW
  T[tools/zbx.py] -->|Zabbix API| ZW
```

- **docker-compose.yml:** PostgreSQL 16, Zabbix server, Zabbix web (nginx), Zabbix agent 2 for self-monitoring, and Grafana. Healthchecks and `depends_on` conditions start things in the right order. Secrets come from `.env`.
- **Grafana provisioning:** the Zabbix app plugin is installed and enabled, the Zabbix datasource is created from environment variables, and an **Infrastructure overview** dashboard is loaded (active problems, CPU, memory, ICMP latency and interface traffic, filtered by host group and host).
- **tools/zbx.py** (Python standard library only):
  - `import-hosts hosts.csv` creates host groups, hosts with agent or SNMP interfaces, templates and tags. Re-running it updates existing hosts, so the CSV can be the source of truth. `--dry-run` shows the changes first.
  - `maintenance --group "Site North" --hours 4` opens a maintenance window (data still collected, alerts suppressed). Pairs well with a rolling Ansible patch run.

## Run it

```bash
cp .env.example .env      # change every password
docker compose up -d
```

- Zabbix: <http://localhost:8080> (first login `Admin` / `zabbix`; change it, then create a read-only API user for Grafana and put it in `.env`)
- Grafana: <http://localhost:3000> (`admin` / the password from `.env`)

```bash
export ZABBIX_URL=http://localhost:8080 ZABBIX_TOKEN=...   # API token from Users > API tokens
python3 tools/zbx.py import-hosts examples/hosts.csv --dry-run
python3 tools/zbx.py import-hosts examples/hosts.csv
python3 tools/zbx.py maintenance --group "Site North" --hours 2 --name "Patching wave 1"
```

### Hosts CSV

| column | example | notes |
|--------|---------|-------|
| host | `web01` | technical name (unique) |
| name | `Web server 01` | visible name, optional |
| ip / dns | `10.20.0.11` | one of them is required |
| type | `agent` or `snmp` | SNMP uses v2c on port 161 |
| groups | `Linux servers;Site North` | created if missing |
| templates | `Linux by Zabbix agent active` | must already exist |
| tags | `role=web;site=north` | |
| snmp_community | `public` | defaults to the `{$SNMP_COMMUNITY}` macro |

## Production notes

- Put the web UI and Grafana behind a reverse proxy with TLS (or a Cloudflare Tunnel) instead of publishing 8080/3000 directly.
- Back up the `pgdata` volume, or run PostgreSQL outside Docker with TimescaleDB for long history.

## CI

Every push runs the unit tests, then starts the full stack on a GitHub runner, imports the example hosts twice (proving the update path), opens a maintenance window, and checks that Grafana's Zabbix datasource is healthy and the dashboard loaded.
