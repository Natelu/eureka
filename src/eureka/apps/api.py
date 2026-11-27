"""Eureka API process. Only process-health routes are enabled at this stage."""
from fastapi import FastAPI

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/health/live")
def live() -> dict[str, str]:
    return {"status": "live"}


@app.get("/health/ready")
def ready() -> dict[str, str]:
    # This process currently serves only probes and has no external dependencies.
    return {"status": "ready"}
