import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import zbx  # noqa: E402


class FakeAPI:
    def __init__(self, hosts=None, groups=None, templates=None):
        self.calls = []
        self.hosts = hosts or []
        self.groups = groups or {}
        self.templates = templates or {}

    def call(self, method, params):
        self.calls.append((method, params))
        if method == "hostgroup.get":
            return [{"name": n, "groupid": i} for n, i in self.groups.items() if n in params["filter"]["name"]]
        if method == "hostgroup.create":
            return {"groupids": [f"g-{params['name']}"]}
        if method == "template.get":
            return [{"host": n, "templateid": i} for n, i in self.templates.items() if n in params["filter"]["host"]]
        if method == "host.get":
            return self.hosts
        return {}


def write_csv(text):
    f = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8")
    f.write(text)
    f.close()
    return f.name


HEADER = "host,name,ip,dns,type,groups,templates,tags,snmp_community\n"


class ZbxTests(unittest.TestCase):
    def test_snmp_interface(self):
        iface = zbx.build_interface({"type": "snmp", "ip": "10.0.0.2", "snmp_community": "lab"})
        self.assertEqual(iface["type"], zbx.SNMP)
        self.assertEqual(iface["port"], "161")
        self.assertEqual(iface["details"]["community"], "lab")

    def test_dns_interface(self):
        iface = zbx.build_interface({"type": "agent", "ip": "", "dns": "web01.lan"})
        self.assertEqual(iface["useip"], 0)
        self.assertEqual(iface["port"], "10050")

    def test_tags(self):
        self.assertEqual(zbx.parse_tags("role=web; site=north"),
                         [{"tag": "role", "value": "web"}, {"tag": "site", "value": "north"}])

    def test_missing_group_rejected(self):
        path = write_csv(HEADER + "web01,,10.0.0.1,,agent,,,,\n")
        with self.assertRaises(ValueError):
            zbx.read_hosts(path)

    def test_import_creates_and_updates(self):
        path = write_csv(HEADER + "new01,,10.0.0.1,,agent,Linux;Lab,T1,role=web,\n"
                                  "old01,,10.0.0.2,,agent,Linux,,,\n")
        api = FakeAPI(hosts=[{"host": "old01", "hostid": "42",
                              "interfaces": [{"interfaceid": "7", "main": "1", "type": "1"}]}],
                      groups={"Linux": "1"}, templates={"T1": "100"})
        zbx.import_hosts(api, path, dry=False)
        methods = [m for m, _ in api.calls]
        self.assertIn(("hostgroup.create"), methods)  # Lab was missing
        create = next(p for m, p in api.calls if m == "host.create")
        self.assertEqual(create["templates"], [{"templateid": "100"}])
        self.assertEqual({g["groupid"] for g in create["groups"]}, {"1", "g-Lab"})
        update = next(p for m, p in api.calls if m == "host.update")
        self.assertEqual(update["hostid"], "42")
        self.assertEqual(update["interfaces"][0]["interfaceid"], "7")

    def test_dry_run_changes_nothing(self):
        path = write_csv(HEADER + "new01,,10.0.0.1,,agent,Lab,,,\n")
        api = FakeAPI()
        zbx.import_hosts(api, path, dry=True)
        self.assertFalse([m for m, _ in api.calls if m.endswith((".create", ".update"))])


if __name__ == "__main__":
    unittest.main()
