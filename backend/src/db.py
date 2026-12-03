"""PostgreSQL connections shared by the Lambda functions of the CRM."""

import functools
import os
import ssl
import time

import boto3
from pg8000.native import Connection, DatabaseError, InterfaceError

_secrets = boto3.client("secretsmanager")
_passwords: dict[str, str] = {}

# SQLSTATE codes seen while a data group moves: the execute step ends the sessions (57P01),
# and the source cluster rejects the database and its role until DNS points to the target.
_RETRYABLE_STATES = {"57P01", "57P02", "57P03", "3D000", "28000", "28P01"}

# Errors of an unreachable database. Right after a move, the data group endpoint can reach a DB instance
# whose certificate does not name the endpoint yet, so TLS errors count as well.
ERRORS = (InterfaceError, DatabaseError, ssl.SSLError)


@functools.cache
def _tls() -> ssl.SSLContext:
    # Amazon RDS global certificate bundle, packaged next to this module by the build task.
    return ssl.create_default_context(cafile=os.path.join(os.path.dirname(os.path.abspath(__file__)), "rds-ca-bundle.pem"))


def password(secret_arn: str) -> str:
    if secret_arn not in _passwords:
        _passwords[secret_arn] = _secrets.get_secret_value(SecretId=secret_arn)["SecretString"]
    return _passwords[secret_arn]


def connect(host: str, database: str, user: str, secret_arn: str, timeout: float = 5) -> Connection:
    return Connection(
        user=user,
        password=password(secret_arn),
        host=host,
        database=database,
        ssl_context=_tls(),
        timeout=timeout,
        application_name="samplecrm",
    )


def is_retryable(error: Exception) -> bool:
    if isinstance(error, (InterfaceError, ssl.SSLError)):
        return True
    if isinstance(error, DatabaseError) and error.args and isinstance(error.args[0], dict):
        code = error.args[0].get("C", "")
        return code in _RETRYABLE_STATES or code.startswith("08")
    return False


def run_with_retry(work, budget_seconds: float = 10, pause_seconds: float = 1):
    """Runs work() again while a data group move keeps the database unreachable."""
    deadline = time.monotonic() + budget_seconds
    while True:
        try:
            return work()
        except ERRORS as error:
            if not is_retryable(error) or time.monotonic() + pause_seconds >= deadline:
                raise
            time.sleep(pause_seconds)


def query(host: str, database: str, user: str, secret_arn: str, sql: str, **params) -> list[dict]:
    """Runs one statement on a new connection and returns the rows as dictionaries.

    Each call resolves the host again, so requests follow a data group move or an
    endpoint switch instead of reusing a session on the previous cluster.
    """

    def work():
        con = connect(host, database, user, secret_arn)
        try:
            rows = con.run(sql, **params) or []
            names = [column["name"] for column in con.columns or []]
            return [dict(zip(names, row)) for row in rows]
        finally:
            con.close()

    return run_with_retry(work)
