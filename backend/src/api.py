"""HTTP API of the CRM: the contacts of the tenant named in the Cognito ID token."""

import base64
import json
import logging
import os

import db

log = logging.getLogger()
log.setLevel(logging.INFO)

# Tenant id -> {"host", "database", "user", "secret"}. The host is the data group endpoint of the tenant.
TENANTS: dict[str, dict] = json.loads(os.environ.get("TENANTS", "{}"))

FIELDS = {"name": "nome", "email": "e-mail", "phone": "telefone", "company": "empresa"}
MAX_LENGTH = 200

LIST_SQL = "SELECT id, name, email, phone, company FROM contacts ORDER BY name, id"
INSERT_SQL = """
    INSERT INTO contacts (name, email, phone, company)
    VALUES (:name, :email, :phone, :company)
    RETURNING id, name, email, phone, company"""
UPDATE_SQL = """
    UPDATE contacts SET name = :name, email = :email, phone = :phone, company = :company
    WHERE id = :id
    RETURNING id, name, email, phone, company"""
DELETE_SQL = "DELETE FROM contacts WHERE id = :id RETURNING id"


def handler(event, _context):
    claims = event["requestContext"]["authorizer"]["jwt"]["claims"]
    tenant = TENANTS.get(claims.get("custom:tenant_id", ""))
    if tenant is None:
        return _response(403, {"message": "Usuário sem tenant associado."})
    try:
        return _route(event, tenant)
    # Database errors come first: ssl.SSLCertVerificationError is also a ValueError.
    except db.ERRORS:
        log.exception("database unavailable")
        return _response(503, {"message": "Banco de dados indisponível."})
    except ValueError as error:
        return _response(400, {"message": str(error)})


def _route(event: dict, tenant: dict) -> dict:
    route = event["routeKey"]
    if route == "GET /api/contacts":
        return _response(200, _query(tenant, LIST_SQL))
    if route == "POST /api/contacts":
        return _response(201, _query(tenant, INSERT_SQL, **_contact(event))[0])
    contact_id = _contact_id(event)
    if route == "PUT /api/contacts/{id}":
        rows = _query(tenant, UPDATE_SQL, id=contact_id, **_contact(event))
        return _response(200, rows[0]) if rows else _not_found()
    if route == "DELETE /api/contacts/{id}":
        rows = _query(tenant, DELETE_SQL, id=contact_id)
        return _response(204) if rows else _not_found()
    return _not_found()


def _query(tenant: dict, sql: str, **params) -> list[dict]:
    return db.query(tenant["host"], tenant["database"], tenant["user"], tenant["secret"], sql, **params)


def _contact(event: dict) -> dict:
    body = event.get("body") or "{}"
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode()
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        raise ValueError("Corpo da requisição inválido.") from None
    if not isinstance(data, dict):
        raise ValueError("Corpo da requisição inválido.")
    contact = {}
    for field, label in FIELDS.items():
        value = data.get(field, "")
        if not isinstance(value, str):
            raise ValueError(f"O campo {label} deve ser texto.")
        value = value.strip()
        if len(value) > MAX_LENGTH:
            raise ValueError(f"O campo {label} excede {MAX_LENGTH} caracteres.")
        contact[field] = value
    if not contact["name"]:
        raise ValueError("O nome é obrigatório.")
    return contact


def _contact_id(event: dict) -> int:
    raw = (event.get("pathParameters") or {}).get("id", "")
    if not (raw.isascii() and raw.isdigit()) or not 0 < int(raw) < 2**63:
        raise ValueError("Identificador de contato inválido.")
    return int(raw)


def _not_found() -> dict:
    return _response(404, {"message": "Contato não encontrado."})


def _response(status: int, body=None) -> dict:
    if body is None:
        return {"statusCode": status}
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json"},
        "body": json.dumps(body, ensure_ascii=False),
    }
