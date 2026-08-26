from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys

from .config import get_settings
from .data_sources import load_sample_complaints, validate_seed_data_files
from .errors import FoundryConfigurationError
from .iteration1_grounded_advisor import run_iteration1
from .iteration2_first_workflow import run_iteration2
from .iteration3_full_system import run_iteration3


_SOURCE_CITATION = re.compile(r"【[^】]*source】")
_WIDTH = 78


def _color(text: str, code: str) -> str:
    if not sys.stdout.isatty() or os.getenv("NO_COLOR") is not None:
        return text
    return f"\033[{code}m{text}\033[0m"


def _format_iteration1_result(result: str, complaint: str | None, agent_version: str) -> str:
    cleaned = _SOURCE_CITATION.sub(_color("[Foundry IQ source]", "36"), result)
    cleaned = cleaned.replace("**", "")

    formatted_lines: list[str] = []
    for line in cleaned.splitlines():
        if line.startswith("STEP "):
            formatted_lines.extend(("", _color(line, "1;36"), _color("-" * _WIDTH, "36")))
        elif "POLICY_UNCLEAR:" in line:
            formatted_lines.append(_color(line, "1;33"))
        elif "MANAGER APPROVAL REQUIRED" in line:
            formatted_lines.append(_color(line, "1;31"))
        else:
            formatted_lines.append(line)

    complaint_label = f"Sample complaint {complaint}" if complaint else "Custom complaint"
    header = [
        _color("=" * _WIDTH, "36"),
        _color("  CONTOSO RETAIL | ITERATION 1 - GROUNDED COMPLAINT ADVISOR", "1;36"),
        _color("=" * _WIDTH, "36"),
        f"  Input   : {complaint_label}",
        f"  Agent   : complaint-advisor v{agent_version}",
        "  Runtime : Microsoft Agent Framework + Foundry IQ",
        "  Status  : Live grounded response",
        _color("=" * _WIDTH, "36"),
    ]
    footer = [
        "",
        _color("=" * _WIDTH, "36"),
        _color("  END OF GROUNDED ADVISOR RESPONSE", "1;36"),
        _color("=" * _WIDTH, "36"),
    ]
    return "\n".join(header + formatted_lines + footer)


def load_complaint_by_number(number: str) -> str:
    settings = get_settings()
    cases = load_sample_complaints(settings.data_dir)
    try:
        return cases[number]
    except KeyError as exc:
        available = ", ".join(sorted(cases))
        raise SystemExit(f"Unknown complaint '{number}'. Available complaints: {available}") from exc


async def main() -> None:
    parser = argparse.ArgumentParser(description="Contoso Foundry Agent Lab")
    parser.add_argument("iteration", choices=["iteration1", "iteration2", "iteration3", "validate-data"])
    parser.add_argument("--complaint", help="Complaint number from sample-complaints.md")
    parser.add_argument("--text", help="Raw complaint text")
    parser.add_argument(
        "--auto-approve",
        action="store_true",
        help="Automatically approve human-gated Iteration 3 decisions for non-interactive demos.",
    )
    args = parser.parse_args()

    settings = get_settings()
    if args.iteration == "validate-data":
        files = validate_seed_data_files(settings.data_dir)
        print("Seed files ready for Foundry IQ / tool upload:")
        for path in files:
            print(f"- {path}")
        return

    if args.text:
        complaint_text = args.text
    elif args.complaint:
        complaint_text = load_complaint_by_number(args.complaint)
    else:
        raise SystemExit("Provide --complaint N or --text 'complaint body'")

    try:
        if args.iteration == "iteration1":
            result = await run_iteration1(complaint_text)
        elif args.iteration == "iteration2":
            result = await run_iteration2(complaint_text)
        else:
            result = await run_iteration3(complaint_text, auto_approve=args.auto_approve)
    except FoundryConfigurationError as exc:
        raise SystemExit(str(exc)) from exc

    if args.iteration == "iteration1":
        print(_format_iteration1_result(result, args.complaint, settings.complaint_advisor_agent_version))
    else:
        print(result)


if __name__ == "__main__":
    asyncio.run(main())
