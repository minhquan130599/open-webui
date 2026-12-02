"""Existing delta-parser cases exercise the explicitly supported legacy rollback path.

Evidence tests select the new path and check its independent contracts. This prevents old mocked delta answers
from being mistaken for evidence plans when the production default changes.
"""

import pytest


@pytest.fixture(autouse=True)
def legacy_pipeline_for_delta_tests(request, monkeypatch):
    if request.module.__name__.rsplit('.', 1)[-1].startswith('test_evidence'):
        return
    from open_webui.tracker import config, service

    monkeypatch.setattr(config, 'TRACKER_EVIDENCE_PIPELINE', False)
    monkeypatch.setattr(service, 'TRACKER_EVIDENCE_PIPELINE', False)
