"""Custom resource that prepares the database of a tenant inside its data group.

The steps follow the Aurora data groups guide: map the cluster admin user as
EXPECT_NAME_MATCH (a move requires it), create the application role and map it as
DATAGROUP_CONSTRAINED, create the database in the data group tablespace, hand the
database to the role, and let the role create the table it owns.
"""

import re

from pg8000.native import identifier, literal

import db

ADMIN_USER = "postgres"
# Data group naming rules (letters and digits, starting with a letter), in lowercase.
TENANT_NAME = re.compile(r"[a-z][a-z0-9]{0,35}")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS contacts (
    id         bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name       text        NOT NULL,
    email      text        NOT NULL DEFAULT '',
    phone      text        NOT NULL DEFAULT '',
    company    text        NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now()
)"""

SEED_SQL = """
INSERT INTO contacts (name, email, phone, company)
SELECT format('Contato %s %s', initcap(:tenant::text), lpad(i::text, 2, '0')),
       format('contato%s@%s.example', i, :tenant::text),
       format('+55 11 9%s', lpad((i * 4567)::text, 8, '0')),
       format('Cliente %s', chr(64 + (i - 1) % 5 + 1))
  FROM generate_series(1, 20) AS i"""


def handler(event, _context):
    props = event["ResourceProperties"]
    tenant = props["Tenant"]
    if not TENANT_NAME.fullmatch(tenant):
        raise ValueError(f"invalid tenant name: {tenant}")
    if event["RequestType"] == "Delete":
        drop(tenant, props["Host"], props["AdminSecretArn"])
    else:
        provision(tenant, props["Host"], props["AdminSecretArn"], props["TenantSecretArn"])
    return {"PhysicalResourceId": f"crm_{tenant}"}


def drop(tenant: str, host: str, admin_secret: str) -> None:
    """Drops the tenant database, because Aurora deletes only a data group that holds no database."""
    admin = db.run_with_retry(
        lambda: db.connect(host, "postgres", ADMIN_USER, admin_secret), budget_seconds=60, pause_seconds=10
    )
    try:
        admin.run(f"DROP DATABASE IF EXISTS {identifier(f'crm_{tenant}')} WITH (FORCE)")
    finally:
        admin.close()


def provision(tenant: str, host: str, admin_secret: str, tenant_secret: str) -> None:
    role, database = f"{tenant}_app", f"crm_{tenant}"
    # The data group endpoint can take a few minutes to resolve after the data group becomes active.
    admin = db.run_with_retry(
        lambda: db.connect(host, "postgres", ADMIN_USER, admin_secret), budget_seconds=600, pause_seconds=10
    )
    try:
        mapped = {
            (kind, name)
            for kind, name in admin.run(
                "SELECT resource_type, resource_name FROM aurora_datagroup_list_role_access()"
                " WHERE datagroup_name = :data_group",
                data_group=tenant,
            )
        }
        if ("EXPECT_NAME_MATCH", ADMIN_USER) not in mapped:
            _map(admin, tenant, "EXPECT_NAME_MATCH", ADMIN_USER)
        if not admin.run("SELECT 1 FROM pg_roles WHERE rolname = :role", role=role):
            admin.run(f"CREATE ROLE {identifier(role)} LOGIN PASSWORD {literal(db.password(tenant_secret))}")
        if ("DATAGROUP_CONSTRAINED", role) not in mapped:
            _map(admin, tenant, "DATAGROUP_CONSTRAINED", role)
        if not admin.run("SELECT 1 FROM pg_database WHERE datname = :database", database=database):
            admin.run(f"CREATE DATABASE {identifier(database)} TABLESPACE {identifier(tenant)}")
        admin.run(f"ALTER DATABASE {identifier(database)} OWNER TO {identifier(role)}")
    finally:
        admin.close()

    con = db.run_with_retry(lambda: db.connect(host, database, role, tenant_secret), budget_seconds=120)
    try:
        con.run(SCHEMA_SQL)
        if not con.run("SELECT 1 FROM contacts LIMIT 1"):
            con.run(SEED_SQL, tenant=tenant)
    finally:
        con.close()


def _map(con, data_group: str, mapping_type: str, role: str) -> None:
    success, message = con.run(
        "SELECT success, message FROM aurora_datagroup_add_role_access(:data_group, :mapping_type, :role)",
        data_group=data_group,
        mapping_type=mapping_type,
        role=role,
    )[0]
    if not success:
        raise RuntimeError(f"mapping {role} as {mapping_type} to {data_group} failed: {message}")
