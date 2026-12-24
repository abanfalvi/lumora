"""Every agent module builds: prompts load, state schemas accept the middleware, graphs compile."""

import importlib

import pytest


@pytest.mark.parametrize(
    "module",
    [
        "src.orchestration.agent",
        "src.auditor.agent",
        "src.agents.persona_identity.persona_workflow",
        "src.agents.content_production.manager.agent",
        "src.agents.engagement_community.comments_management.specialist_agent",
    ],
)
def test_agent_module_imports(module):
    importlib.import_module(module)
