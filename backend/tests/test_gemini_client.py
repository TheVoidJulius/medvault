"""Pure-function tests for the AI engine (no database or API client needed)."""

from app.ai import engine
from app.ai.engine import CitationRef, _try_gemini_executive_enhancement
from app.core.config import settings
from app.schemas import SummaryStatement


class _RecordingClient:
    calls: list = []

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, url, json=None, headers=None):
        _RecordingClient.calls.append({"url": url, "headers": headers})

        class _Resp:
            status_code = 500

        return _Resp()


def test_gemini_key_sent_in_header_not_url(monkeypatch):
    """The API key must not appear in the request URL, where it could leak into httpx logs."""
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "secret-test-key")
    monkeypatch.setattr(engine.httpx, "Client", _RecordingClient)
    _RecordingClient.calls = []

    fallback = [SummaryStatement(text="x", citations=[], severity_or_status="Complete")]
    index = {"V-1": CitationRef(tag="V-1", record_type="Visit", record_id=1, visit_id=1,
                                visit_date="2025-01-01", label="Visit", snippet="snippet")}
    result = _try_gemini_executive_enhancement(None, fallback, index)

    assert result is None  # the stubbed 500 response falls back
    assert len(_RecordingClient.calls) == 1
    call = _RecordingClient.calls[0]
    assert "secret-test-key" not in call["url"]
    assert "key=" not in call["url"]
    assert call["headers"] == {"x-goog-api-key": "secret-test-key"}
