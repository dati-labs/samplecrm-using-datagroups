"""Operator actions of the demonstration, invoked by the mise tasks.

The clusters are reachable only inside the VPC, so the SQL of the data group
documentation runs here: load per data group, a load generator and the list of
databases per data group.
"""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

import db

ADMIN_USER = "postgres"
ADMIN_SECRET_ARN = os.environ.get("ADMIN_SECRET_ARN", "")
# Cluster identifier -> writer endpoint.
CLUSTERS: dict[str, str] = json.loads(os.environ.get("CLUSTERS", "{}"))
TENANTS: dict[str, dict] = json.loads(os.environ.get("TENANTS", "{}"))
SAMPLE_SECONDS = 10

# "Finding the busiest data group with SQL" in the Aurora data groups guide.
BUSIEST_SQL = """
SELECT t.spcname AS data_group,
       count(*) AS databases,
       sum(s.numbackends) AS connections,
       sum(s.xact_commit + s.xact_rollback) AS transactions
  FROM pg_database d
  JOIN pg_tablespace t ON t.oid = d.dattablespace
  JOIN pg_stat_database s ON s.datid = d.oid
 WHERE has_database_privilege(d.oid, 'CONNECT')
 GROUP BY t.spcname
 ORDER BY transactions DESC"""

# "Checking the I/O of each data group with SQL" in the same guide.
IO_SQL = """
SELECT datagroup_name, metric_name, metric_value, metric_unit, last_updated
  FROM aurora_datagroup_metrics()
 ORDER BY datagroup_name, metric_name"""

# "Finding the data groups and their databases with SQL" in the same guide.
DATABASES_SQL = """
SELECT d.datname, t.spcname
  FROM pg_database d
  JOIN pg_tablespace t ON t.oid = d.dattablespace
 ORDER BY t.spcname, d.datname"""


def handler(event, _context):
    action = event.get("action")
    if action == "metrics":
        return metrics()
    if action == "load":
        return load(event["tenant"], int(event.get("seconds", 120)), int(event.get("workers", 8)))
    if action == "databases":
        return databases(event["host"])
    raise ValueError(f"unknown action: {action}")


def _admin(host: str):
    return db.connect(host, "postgres", ADMIN_USER, ADMIN_SECRET_ARN)


def metrics() -> dict:
    """Connections, transactions per second and IOPS of each data group, per cluster."""
    sessions, result = {}, {}
    for cluster, host in CLUSTERS.items():
        try:
            con = _admin(host)
            sessions[cluster] = (con, {row[0]: int(row[3]) for row in con.run(BUSIEST_SQL)})
        except db.ERRORS as error:
            result[cluster] = {"error": str(error)}
    # pg_stat_database counts transactions since the last reset, so the rate needs two samples.
    time.sleep(SAMPLE_SECONDS)
    for cluster, (con, before) in sessions.items():
        try:
            io = {}
            for name, metric, value, _unit, _updated in con.run(IO_SQL):
                io.setdefault(name, {})[metric] = float(value)
            result[cluster] = [
                {
                    "data_group": name,
                    "databases": int(count),
                    "connections": int(connections),
                    "transactions_per_second": round((int(total) - before.get(name, int(total))) / SAMPLE_SECONDS, 1),
                    "read_iops": io.get(name, {}).get("READ_IOPS"),
                    "write_iops": io.get(name, {}).get("WRITE_IOPS"),
                }
                for name, count, connections, total in con.run(BUSIEST_SQL)
            ]
        except db.ERRORS as error:
            result[cluster] = {"error": str(error)}
        finally:
            con.close()
    return result


def load(tenant_id: str, seconds: int, workers: int) -> dict:
    """Keeps several sessions writing to one tenant, the noisy neighbor of the demonstration."""
    tenant = TENANTS[tenant_id]
    seconds, workers = min(max(seconds, 1), 600), min(max(workers, 1), 32)
    deadline = time.monotonic() + seconds

    def worker(_index: int) -> int:
        transactions = 0
        while time.monotonic() < deadline:
            try:
                con = db.connect(tenant["host"], tenant["database"], tenant["user"], tenant["secret"])
                try:
                    while time.monotonic() < deadline:
                        # Insert and delete in one transaction, so the CRM screen never lists the rows.
                        con.run("START TRANSACTION")
                        row_id = con.run(
                            "INSERT INTO contacts (name, company) VALUES ('Carga sintética', 'ops') RETURNING id"
                        )[0][0]
                        con.run("SELECT count(*) FROM contacts")
                        con.run("DELETE FROM contacts WHERE id = :id", id=row_id)
                        con.run("COMMIT")
                        transactions += 1
                finally:
                    con.close()
            except db.ERRORS:
                time.sleep(1)  # The data group may be moving; connect again.
        return transactions

    with ThreadPoolExecutor(workers) as pool:
        total = sum(pool.map(worker, range(workers)))
    return {"tenant": tenant_id, "seconds": seconds, "workers": workers, "transactions": total}


def databases(host: str) -> list[dict]:
    con = _admin(host)
    try:
        return [{"database": name, "data_group": group} for name, group in con.run(DATABASES_SQL)]
    finally:
        con.close()
