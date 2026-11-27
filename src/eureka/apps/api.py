"""Eureka API process. Process-health and optional DingTalk OAuth callback."""
from fastapi import FastAPI

from eureka.apps.oauth_callback import OAuthSettings, oauth_router

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
oauth_settings = OAuthSettings.from_env()
if oauth_settings is not None:
    app.include_router(oauth_router(oauth_settings))


@app.get("/health/live")
def live() -> dict[str, str]:
    return {"status": "live"}


@app.get("/health/ready")
def ready() -> dict[str, str]:
    # This process currently serves only probes and has no external dependencies.
    return {"status": "ready"}
