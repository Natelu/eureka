"""Share existing HTTP fixtures with the Planner's pooled transport."""
import pytest
import requests


_POST = requests.post
_SESSION_POST = requests.Session.post


@pytest.fixture(autouse=True)
def planner_http_mocks(monkeypatch):
    def post(session, url, **kwargs):
        if requests.post is _POST or "Authorization" not in session.headers:
            return _SESSION_POST(session, url, **kwargs)
        headers = {"Authorization": session.headers["Authorization"], **(kwargs.pop("headers", {}) or {})}
        return requests.post(url, headers=headers, **kwargs)

    monkeypatch.setattr(requests.Session, "post", post)
"""Shared fixtures for measuring actual model dispatches in Worker tests."""
import logging

import pytest


@pytest.fixture
def model_usage(caplog):
    def captured():
        return [record.agent_model_usage for record in caplog.records
                if record.name == "eureka.agent.planner" and hasattr(record, "agent_model_usage")]

    with caplog.at_level(logging.INFO, logger="eureka.agent.planner"):
        yield captured
