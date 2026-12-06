"""Base provider protocol and shared prompt construction."""

from __future__ import annotations

from abc import ABC, abstractmethod

from tracepatch.models import ContextBundle, TriageReport

SYSTEM_PROMPT = """\
You are tracepatch, a precision Python debugging and patch synthesis engine.
You receive:
1. A parsed stack trace and failing test identifier.
2. AST-sliced source code for the implicated functions and their 1-hop callees.
3. Correlated local git diff hunks and recent commits.

Return ONLY a valid JSON object with these exact keys:
{
  "root_cause": "One-sentence technical root cause.",
  "confidence": 0.0 to 1.0,
  "explanation": "Concise step-by-step explanation referencing exact file paths and line numbers.",
  "proposed_patch": "Valid unified diff (--- a/path\\n+++ b/path\\n@@ ... @@) implementing the minimal fix. Empty string if unsure.",
  "regression_test": "Standalone pytest test function reproducing and preventing this bug.",
  "verification_command": "Exact pytest command to verify the fix."
}
Do not wrap the JSON in markdown fences unless necessary; ensure the unified diff applies cleanly.
"""


def build_user_prompt(bundle: ContextBundle, default_command: str) -> str:
    """Serialize a ContextBundle into a compact, high-signal prompt."""
    tb = bundle.traceback
    sections: list[str] = [
        "## Failure Summary",
        f"- Exception: `{tb.exception_type}: {tb.exception_message}`",
    ]
    if tb.failing_test:
        sections.append(f"- Failing Test: `{tb.failing_test}`")
    sections.append(f"- Default Verification Command: `{default_command}`")

    if tb.assertion_details:
        sections.append("\n## Assertion Details")
        sections.extend(f"- {detail}" for detail in tb.assertion_details[:6])

    if bundle.slices:
        sections.append("\n## AST-Sliced Code Context")
        for s in bundle.slices:
            sections.append(
                f"\n### `{s.file_path}` :: `{s.symbol_name}` "
                f"(lines {s.start_line}-{s.end_line}, reason={s.reason})\n"
                f"```python\n{s.source}\n```"
            )

    if bundle.git_context.is_git_repo and bundle.git_context.hunks:
        sections.append("\n## Correlated Git Diff Hunks")
        for hunk in bundle.git_context.hunks[:4]:
            tag = "OVERLAPS FRAME" if hunk.overlaps_frame else "related"
            sections.append(
                f"\n### `{hunk.file_path}` (line {hunk.start_line}, {tag})\n"
                f"```diff\n{hunk.diff_text}\n```"
            )

    if bundle.git_context.recent_commits:
        sections.append("\n## Recent Commits Touching Implicated Files")
        sections.extend(f"- {commit}" for commit in bundle.git_context.recent_commits[:5])

    return "\n".join(sections)


class TriageProvider(ABC):
    """Abstract base class for triage & patch synthesis providers."""

    name: str
    model: str

    @abstractmethod
    def analyze(self, bundle: ContextBundle, verification_command: str) -> TriageReport:
        """Analyze a ContextBundle and return a structured TriageReport."""
