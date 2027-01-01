from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError

from helpers.debugger.logger import AbstractLogger
from models.transcription import TranscriptionChunk
from tests.base_test import BaseTest


class TestLogPrivacy(BaseTest):
    def test_refused_registration_keeps_health_data_out_of_the_log(self, capsys):
        payload = self.make_patient_payload()
        payload.update(age=121, ailments="malaltia\n\nsecreta", treatments="pauta-secreta")

        assert self.register_patient(payload).status_code >= 400

        output = capsys.readouterr().out
        assert "ck_patient_age_range" in output
        assert "secreta" not in output

    def test_refused_row_from_a_flush_is_hidden(self, capsys):
        for _ in range(2):
            self.db.add(TranscriptionChunk(session_id="s", chunk_index=None, text="veu\n\nsecreta"))
            with pytest.raises(IntegrityError) as caught:
                self.db.flush()
            self.db.rollback()
        try:
            raise ValueError(f"No s'ha pogut guardar: {caught.value}") from caught.value
        except ValueError as error:
            AbstractLogger.get_instance().error("failed", error=error)

        output = capsys.readouterr().out
        assert "chunk_index" in output
        assert "secreta" not in output
