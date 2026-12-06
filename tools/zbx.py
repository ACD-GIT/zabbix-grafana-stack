#!/usr/bin/env python3
"""Small Zabbix API tool for bulk work the web UI makes slow.

  zbx.py import-hosts hosts.csv [--dry-run]
      Create or update hosts from a CSV: host groups, agent or SNMP interface,
      templates and tags. Existing hosts are updated, so the CSV can be the
      source of truth and re-run safely.

  zbx.py maintenance --group "Site North" --hours 4 --name "Patching wave 1"
      Open a maintenance window (data still collected, no alerts) for a host
      group, e.g. right before an Ansible patch run.

Connection: ZABBIX_URL (e.g. http://localhost:8080) plus either ZABBIX_TOKEN
or ZABBIX_USER / ZABBIX_PASSWORD (optional ZABBIX_TIMEOUT, seconds). Standard library only. Tested on Zabbix 7.0.
"""
import argparse
import csv
import json
import os
import sys
import time
import urllib.request

AGENT, SNMP = 1, 2
TAG_SEP = ";"


class ZabbixAPI:
    def __init__(self, url, token=None, user=None, password=None):
        self.url = url.rstrip("/") + "/api_jsonrpc.php"
        self.token = token
        self._id = 0
        # linking large templates on a busy server can take a while
        self.timeout = float(os.environ.get("ZABBIX_TIMEOUT", "120"))
        if not token:
            self.token = self.call("user.login", {"username": user, "password": password}, auth=False)

    def call(self, method, params, auth=True):
        self._id += 1
        body = json.dumps({"jsonrpc": "2.0", "method": method, "params": params, "id": self._id}).encode()
        req = urllib.request.Request(self.url, data=body, headers={"Content-Type": "application/json-rpc"})
        if auth:
            req.add_header("Authorization", f"Bearer {self.token}")
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            data = json.load(r)
        if "error" in data:
            e = data["error"]
            raise RuntimeError(f"{method}: {e.get('message')} {e.get('data')}")
        return data["result"]


def split(value):
    return [v.strip() for v in (value or "").split(TAG_SEP) if v.strip()]


def parse_tags(value):
    tags = []
    for t in split(value):
        k, _, v = t.partition("=")
        tags.append({"tag": k.strip(), "value": v.strip()})
    return tags


def read_hosts(path):
    """CSV columns: host,name,ip,dns,type,groups,templates,tags,snmp_community"""
    rows = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for n, r in enumerate(csv.DictReader(f), start=2):
            if not (r.get("host") or "").strip():
                continue
            if not (r.get("ip") or r.get("dns")):
                raise ValueError(f"line {n}: {r['host']} needs an ip or dns")
            if not split(r.get("groups")):
                raise ValueError(f"line {n}: {r['host']} needs at least one group")
            kind = (r.get("type") or "agent").strip().lower()
            if kind not in ("agent", "snmp"):
                raise ValueError(f"line {n}: type must be agent or snmp, not {kind!r}")
            rows.append({k: (v or "").strip() for k, v in r.items()} | {"type": kind})
    return rows


def build_interface(row):
    use_ip = bool(row.get("ip"))
    iface = {
        "type": SNMP if row["type"] == "snmp" else AGENT,
        "main": 1,
        "useip": 1 if use_ip else 0,
        "ip": row.get("ip", ""),
        "dns": row.get("dns", ""),
        "port": "161" if row["type"] == "snmp" else "10050",
    }
    if row["type"] == "snmp":
        iface["details"] = {"version": 2, "bulk": 1, "community": row.get("snmp_community") or "{$SNMP_COMMUNITY}"}
    return iface


def build_host_params(row, group_ids, template_ids):
    return {
        "host": row["host"],
        "name": row.get("name") or row["host"],
        "groups": [{"groupid": group_ids[g]} for g in split(row["groups"])],
        "templates": [{"templateid": template_ids[t]} for t in split(row.get("templates"))],
        "tags": parse_tags(row.get("tags")),
        "interfaces": [build_interface(row)],
    }


def ensure_groups(api, names, dry):
    existing = {g["name"]: g["groupid"] for g in api.call("hostgroup.get", {"filter": {"name": sorted(names)}, "output": ["groupid", "name"]})}
    for n in sorted(set(names) - existing.keys()):
        print(f"+ host group {n}")
        existing[n] = "dry-run" if dry else api.call("hostgroup.create", {"name": n})["groupids"][0]
    return existing


def template_ids(api, names):
    if not names:
        return {}
    found = {t["host"]: t["templateid"] for t in api.call("template.get", {"filter": {"host": sorted(names)}, "output": ["templateid", "host"]})}
    missing = set(names) - found.keys()
    if missing:
        raise SystemExit(f"templates not found in Zabbix: {', '.join(sorted(missing))}")
    return found


def import_hosts(api, path, dry):
    rows = read_hosts(path)
    groups = ensure_groups(api, {g for r in rows for g in split(r["groups"])}, dry)
    templates = template_ids(api, {t for r in rows for t in split(r.get("templates"))})
    existing = {h["host"]: h for h in api.call("host.get", {
        "filter": {"host": [r["host"] for r in rows]}, "output": ["hostid", "host"], "selectInterfaces": ["interfaceid", "main", "type"]})}
    created = updated = 0
    for r in rows:
        params = build_host_params(r, groups, templates)
        h = existing.get(r["host"])
        if h is None:
            print(f"+ host {r['host']} ({r['type']})")
            if not dry:
                api.call("host.create", params)
            created += 1
        else:
            params["hostid"] = h["hostid"]
            main = next((i for i in h["interfaces"] if i["main"] == "1" and int(i["type"]) == params["interfaces"][0]["type"]), None)
            if main:
                params["interfaces"][0]["interfaceid"] = main["interfaceid"]
            print(f"~ host {r['host']}")
            if not dry:
                api.call("host.update", params)
            updated += 1
    print(f"{'(dry run) ' if dry else ''}{created} created, {updated} updated")


def maintenance(api, group, hours, name, dry):
    g = api.call("hostgroup.get", {"filter": {"name": [group]}, "output": ["groupid"]})
    if not g:
        raise SystemExit(f"host group not found: {group}")
    start = int(time.time())
    end = start + int(hours * 3600)
    params = {
        "name": name, "active_since": start, "active_till": end,
        "maintenance_type": 0,  # with data collection
        "groups": [{"groupid": g[0]["groupid"]}],
        "timeperiods": [{"timeperiod_type": 0, "start_date": start, "period": end - start}],
    }
    print(f"maintenance '{name}' on {group} for {hours}h")
    if not dry:
        print("created maintenanceid", api.call("maintenance.create", params)["maintenanceids"][0])


def main(argv=None):
    p = argparse.ArgumentParser(description="Zabbix bulk tool")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("import-hosts")
    a.add_argument("csv")
    a.add_argument("--dry-run", action="store_true")
    m = sub.add_parser("maintenance")
    m.add_argument("--group", required=True)
    m.add_argument("--hours", type=float, default=2)
    m.add_argument("--name", default="Ansible maintenance")
    m.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)

    url = os.environ.get("ZABBIX_URL", "http://localhost:8080")
    api = ZabbixAPI(url, os.environ.get("ZABBIX_TOKEN"), os.environ.get("ZABBIX_USER"), os.environ.get("ZABBIX_PASSWORD"))
    if args.cmd == "import-hosts":
        import_hosts(api, args.csv, args.dry_run)
    else:
        maintenance(api, args.group, args.hours, args.name, args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
