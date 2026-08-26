from __future__ import annotations

import os
from pathlib import Path

from agent_framework.foundry import FoundryAgent
from agent_framework_devui import serve
from azure.identity import AzureCliCredential

from contoso_lab.config import get_settings
from contoso_lab.devui_workflow import build_iteration3_workflow


def _discard_missing_ssl_cert_override() -> None:
    ssl_cert_file = os.environ.get("SSL_CERT_FILE")
    if ssl_cert_file and not Path(ssl_cert_file).is_file():
        os.environ.pop("SSL_CERT_FILE", None)


def main() -> None:
    _discard_missing_ssl_cert_override()
    settings = get_settings()
    if not settings.foundry_project_endpoint:
        raise SystemExit("FOUNDRY_PROJECT_ENDPOINT is not configured in pro-code/.env")

    credential = AzureCliCredential()
    references = [
        (settings.complaint_advisor_agent_name, settings.complaint_advisor_agent_version),
        (settings.intake_agent_name, settings.intake_agent_version),
        (settings.policy_agent_name, settings.policy_agent_version),
        (settings.response_writer_agent_name, settings.response_writer_agent_version),
        (settings.order_lookup_agent_name, settings.order_lookup_agent_version),
        (settings.history_agent_name, settings.history_agent_version),
        (settings.resolution_agent_name, settings.resolution_agent_version),
    ]
    agents = [
        FoundryAgent(
            project_endpoint=settings.foundry_project_endpoint,
            agent_name=name,
            agent_version=version,
            credential=credential,
            name=f"{name}-v{version}",
        )
        for name, version in references
    ]
    workflow = build_iteration3_workflow()

    serve(
        entities=[*agents, workflow],
        port=8080,
        auto_open=True,
        instrumentation_enabled=True,
        mode="developer",
        auth_enabled=False,
    )


if __name__ == "__main__":
    main()
