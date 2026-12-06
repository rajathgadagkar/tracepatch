"""Typed data models for tracepatch analysis, context slicing, and verification."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class StackFrame:
    """A single frame extracted from a Python or pytest stack trace."""

    file_path: str
    line_number: int
    function_name: str
    code_line: str = ""
    in_repo: bool = False
    is_test_file: bool = False
    relevance_score: float = 0.0


@dataclass(frozen=True)
class ParsedTraceback:
    """Structured representation of a parsed test/runtime failure."""

    exception_type: str
    exception_message: str
    frames: list[StackFrame] = field(default_factory=list)
    failing_test: str | None = None
    assertion_details: list[str] = field(default_factory=list)
    raw_excerpt: str = ""

    @property
    def in_repo_frames(self) -> list[StackFrame]:
        return [frame for frame in self.frames if frame.in_repo]

    @property
    def primary_frame(self) -> StackFrame | None:
        in_repo = self.in_repo_frames
        if not in_repo:
            return self.frames[-1] if self.frames else None
        return max(in_repo, key=lambda frame: frame.relevance_score)


@dataclass(frozen=True)
class CodeSlice:
    """An AST-bounded snippet of source code extracted for a stack frame or callee."""

    file_path: str
    symbol_name: str
    symbol_kind: str  # "function", "async_function", "method", "class", "module_window"
    start_line: int
    end_line: int
    highlight_line: int | None
    source: str
    reason: str  # e.g., "stack_frame", "callee_dependency"


@dataclass(frozen=True)
class GitHunk:
    """A changed hunk from git diff touching a file."""

    file_path: str
    start_line: int
    line_count: int
    diff_text: str
    overlaps_frame: bool = False


@dataclass(frozen=True)
class GitContext:
    """Recent git changes correlated with the failing stack frames."""

    branch: str = ""
    is_git_repo: bool = False
    hunks: list[GitHunk] = field(default_factory=list)
    recent_commits: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ContextBundle:
    """Surgical context payload sent to the reasoning provider."""

    traceback: ParsedTraceback
    slices: list[CodeSlice]
    git_context: GitContext
    total_repo_chars: int
    sliced_chars: int

    @property
    def compression_ratio(self) -> float:
        if self.total_repo_chars <= 0:
            return 0.0
        saved = max(0, self.total_repo_chars - self.sliced_chars)
        return saved / self.total_repo_chars


@dataclass(frozen=True)
class VerificationResult:
    """Result of applying a candidate patch in an isolated sandbox and running tests."""

    applied_cleanly: bool
    tests_passed: bool
    command: str
    exit_code: int
    stdout: str
    stderr: str
    error: str | None = None


@dataclass(frozen=True)
class TriageReport:
    """Final structured diagnosis, patch, and optional verification outcome."""

    provider: str
    model: str
    root_cause: str
    confidence: float
    explanation: str
    proposed_patch: str
    regression_test: str
    verification_command: str
    context_bundle: ContextBundle
    verification: VerificationResult | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["context_bundle"]["compression_ratio"] = round(
            self.context_bundle.compression_ratio, 4
        )
        return data
