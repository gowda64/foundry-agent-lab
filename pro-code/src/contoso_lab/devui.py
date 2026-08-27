from __future__ import annotations

from agent_framework_devui import register_cleanup, serve

from .devui_iteration1 import build_iteration1_agent
from .devui_iteration2 import build_iteration2_workflow
from .devui_iteration3 import build_iteration3_workflow


def main() -> None:
    iteration1_agent, credential = build_iteration1_agent()
    iteration2 = build_iteration2_workflow()
    iteration3 = build_iteration3_workflow()

    register_cleanup(iteration1_agent, credential.close)
    serve(
        entities=[iteration1_agent, iteration2, iteration3],
        host="127.0.0.1",
        port=8080,
        auto_open=True,
        instrumentation_enabled=True,
        auth_enabled=False,
    )


if __name__ == "__main__":
    main()