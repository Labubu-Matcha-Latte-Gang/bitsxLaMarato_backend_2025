from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

from application.services.pdf_generation_service import PDFGenerationService
from application.services.qr_service import QRService
from application.services.user_service import UserService
from helpers.enums.qr_code_format import QRCodeFormat
from tests.base_test import BaseTest


class TestQRResource(BaseTest):
    def _qr_url(self) -> str:
        return f"{self.api_prefix}/qr"

    def _login_patient(self):
        patient = self.create_patient_model()
        token = self.login_and_get_token(patient.email, self.default_password)
        return patient, token

    def test_patient_can_generate_svg_qr(self):
        patient, token = self._login_patient()

        response = self.client.post(
            self._qr_url(),
            headers=self.auth_headers(token),
            json={"timezone": "Europe/Madrid"},
        )

        assert response.status_code == 200
        assert response.mimetype == "image/svg+xml"
        disposition = response.headers.get("Content-Disposition", "")
        assert patient.email.split("@")[0] in disposition
        assert response.data.startswith(b"<?xml")

    def test_patient_can_request_png_qr(self):
        _, token = self._login_patient()

        response = self.client.post(
            self._qr_url(),
            headers=self.auth_headers(token),
            json={"format": QRCodeFormat.PNG.value},
        )

        assert response.status_code == 200
        assert response.mimetype == "image/png"
        assert response.data.startswith(b"\x89PNG")

    def test_invalid_timezone_returns_500(self):
        _, token = self._login_patient()

        response = self.client.post(
            self._qr_url(),
            headers=self.auth_headers(token),
            json={"timezone": "Invalid/Zone"},
        )

        assert response.status_code == 500
        body = response.get_json()
        assert "zona horària" in (body or {}).get("message", "").lower()

    def test_doctor_can_generate_qr_for_assigned_patient(self):
        patient = self.create_patient_model()
        doctor = self.create_doctor_model(patients=[patient.email])
        token = self.login_and_get_token(doctor.email, self.default_password)

        response = self.client.post(
            self._qr_url(),
            headers=self.auth_headers(token),
            json={"patient_email": patient.email},
        )

        assert response.status_code == 200
        assert response.mimetype in {"image/png", "image/svg+xml"}

    def test_doctor_cannot_generate_qr_for_unassigned_patient(self):
        patient = self.create_patient_model()
        doctor = self.create_doctor_model()
        token = self.login_and_get_token(doctor.email, self.default_password)

        response = self.client.post(
            self._qr_url(),
            headers=self.auth_headers(token),
            json={"patient_email": patient.email},
        )

        assert response.status_code == 403

    def test_missing_jwt_returns_401(self):
        response = self.client.post(
            self._qr_url(),
            json={},
        )

        assert response.status_code == 401

    def test_invalid_payload_triggers_422(self):
        _, token = self._login_patient()

        response = self.client.post(
            self._qr_url(),
            headers=self.auth_headers(token),
            json={"format": "pdf"},
        )

        assert response.status_code == 422

    def test_link_token_opens_the_report_and_nothing_else(self, monkeypatch):
        patient, token = self._login_patient()
        other = self.create_patient_model()
        links = []
        generate = QRService.generate_qr_code
        monkeypatch.setattr(
            QRService, "generate_qr_code", lambda self, qr: links.append(qr.data) or generate(self, qr)
        )
        monkeypatch.setattr(UserService, "get_patient_data", self._only_own_data)
        monkeypatch.setattr(
            PDFGenerationService, "generate_patient_report", lambda *_args: (b"%PDF", "01/01/2027")
        )
        self.client.post(self._qr_url(), headers=self.auth_headers(token), json={})
        link = urlsplit(links[0])
        link_token = parse_qs(link.query)["access_token"][0]

        assert self.client.get(f"{link.path}?{link.query}").status_code == 200
        assert (
            self.client.get(f"{self.api_prefix}/report/{other.email}?{link.query}").status_code == 403
        )

        # First the one that hands out sessions: if it fails, no other route is called.
        headers = self.auth_headers(link_token)
        assert self.client.get(f"{self.api_prefix}/user/login", headers=headers).status_code == 401

        # Every other route that takes a session, found from the app itself.
        checked = 0
        for rule in self.app.url_map.iter_rules():
            if not rule.rule.startswith(self.api_prefix) or "/report/" in rule.rule:
                continue
            path = re.sub(r"<[^>]+>", patient.email, rule.rule)
            for method in rule.methods - {"HEAD", "OPTIONS"}:
                if self.client.open(path, method=method).status_code != 401:
                    continue
                response = self.client.open(path, method=method, headers=headers)
                assert response.status_code == 401, (method, rule.rule, response.status_code)
                checked += 1
        assert checked > 15

    @staticmethod
    def _only_own_data(_service, requester, patient, **_kwargs):
        if requester.email != patient.email:
            raise PermissionError("No tens permís.")
        return {}
