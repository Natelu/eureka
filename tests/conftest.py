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
