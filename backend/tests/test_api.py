import json
import os
import ssl
import unittest
from unittest import mock

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-2")
os.environ["TENANTS"] = json.dumps(
    {"acme": {"host": "acme.example", "database": "crm_acme", "user": "acme_app", "secret": "arn:acme"}}
)

from pg8000.native import InterfaceError  # noqa: E402

import api  # noqa: E402


def request(route, tenant="acme", body=None, contact_id=None):
    return {
        "routeKey": route,
        "requestContext": {"authorizer": {"jwt": {"claims": {"custom:tenant_id": tenant}}}},
        "body": None if body is None else json.dumps(body),
        "pathParameters": None if contact_id is None else {"id": contact_id},
    }


class ApiTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(api.db, "query", return_value=[{"id": 1, "name": "Ana"}])
        self.query = patcher.start()
        self.addCleanup(patcher.stop)

    def test_lists_contacts_of_the_tenant_database(self):
        response = api.handler(request("GET /api/contacts"), None)
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(json.loads(response["body"]), [{"id": 1, "name": "Ana"}])
        self.assertEqual(self.query.call_args.args[:4], ("acme.example", "crm_acme", "acme_app", "arn:acme"))

    def test_rejects_user_without_known_tenant(self):
        response = api.handler(request("GET /api/contacts", tenant="globex"), None)
        self.assertEqual(response["statusCode"], 403)
        self.query.assert_not_called()

    def test_creates_contact_with_trimmed_fields(self):
        response = api.handler(request("POST /api/contacts", body={"name": " Ana ", "email": "ana@x.example"}), None)
        self.assertEqual(response["statusCode"], 201)
        self.assertEqual(
            self.query.call_args.kwargs, {"name": "Ana", "email": "ana@x.example", "phone": "", "company": ""}
        )

    def test_validates_contact_fields(self):
        for body in ({}, {"name": "  "}, {"name": "Ana", "phone": 11}, {"name": "x" * 201}, ["Ana"]):
            with self.subTest(body=body):
                self.assertEqual(api.handler(request("POST /api/contacts", body=body), None)["statusCode"], 400)
        self.query.assert_not_called()

    def test_validates_contact_id(self):
        for contact_id in ("abc", "0", "-1", "²", "9" * 30):
            with self.subTest(contact_id=contact_id):
                response = api.handler(request("DELETE /api/contacts/{id}", contact_id=contact_id), None)
                self.assertEqual(response["statusCode"], 400)

    def test_reports_missing_contact(self):
        self.query.return_value = []
        response = api.handler(request("PUT /api/contacts/{id}", body={"name": "Ana"}, contact_id="7"), None)
        self.assertEqual(response["statusCode"], 404)
        self.assertEqual(self.query.call_args.kwargs["id"], 7)

    def test_deletes_contact(self):
        self.assertEqual(api.handler(request("DELETE /api/contacts/{id}", contact_id="1"), None)["statusCode"], 204)

    def test_reports_unavailable_database(self):
        for error in (InterfaceError("network error"), ssl.SSLCertVerificationError("hostname mismatch")):
            with self.subTest(error=error):
                self.query.side_effect = error
                self.assertEqual(api.handler(request("GET /api/contacts"), None)["statusCode"], 503)


if __name__ == "__main__":
    unittest.main()
