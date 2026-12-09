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
