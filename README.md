# tracepatch

[![CI](https://github.com/rajathgadagkar/tracepatch/actions/workflows/ci.yml/badge.svg)](https://github.com/rajathgadagkar/tracepatch/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Type Checked: mypy strict](https://img.shields.io/badge/mypy-strict-blue.svg)](https://mypy-lang.org/)
[![Linted with Ruff](https://img.shields.io/badge/lint-ruff-261230.svg)](https://docs.astral.sh/ruff/)

**AI-powered local test-failure triage and minimal patch synthesis CLI.**

`tracepatch` parses Python and `pytest` stack traces, slices only the relevant functions and 1-hop callees via **AST static analysis**, correlates failures with local **Git diff hunks**, synthesizes a minimal unified diff + regression test, and **verifies the patch in an isolated sandbox** before touching your working tree.

---

## Why `tracepatch`?

Most AI debugging wrappers paste entire files or raw terminal logs into an LLM and print an unverified code block. That leads to bloated prompts, noisy context, and broken patches.

`tracepatch` treats test-failure triage as a **systems + static analysis** problem:

1. **Frame Ranking:** Separates in-repo production frames from test harnesses and third-party site-packages, ranking the deepest non-test repository frame highest.
2. **AST Context Slicing (1-Hop Call Graph):** Uses Python's `ast` module to extract only the enclosing function/method/class (including decorators) and its intra-file callees within a configurable character budget — cutting prompt size by **~85%** on multi-module repos.
3. **Git Diff Correlation:** Inspects staged/unstaged diffs and recent commits to flag hunks that overlap failing stack frames or recently edited production modules.
4. **Isolated Sandbox Verification (`--verify`):** Copies your repository into a temporary sandbox, applies the unified diff with path-traversal protection, and re-runs `pytest` to prove the fix passes before you ever apply it.
5. **Works Offline & With Any Model:** Ships with a deterministic offline static-analysis provider (`heuristic`) for zero-API-key usage and CI testing, plus zero-dependency HTTP clients for **OpenAI-compatible APIs**, **Google Gemini**, and **local Ollama**.

---

## Architecture

```mermaid
flowchart LR
    A["pytest / Stack Trace"] --> B["Trace Parser\n(Frame Ranking & Node IDs)"]
    B --> C["AST Context Slicer\n(Enclosing Symbols + 1-Hop Callees)"]
    B --> D["Git Diff Correlator\n(Overlapping Hunks + Commits)"]
    C --> E["Budgeted ContextBundle"]
    D --> E
    E --> F{"Provider\n(OpenAI | Gemini | Ollama | Heuristic)"}
    F --> G["TriageReport\n(Root Cause + Unified Diff + Test)"]
    G --> H["Isolated Sandbox Verifier\n(Apply Diff + Re-run pytest)"]
    H --> I["Terminal / Markdown / JSON Output"]
```

---

## Installation

### From source (recommended)

```bash
git clone https://github.com/rajathgadagkar/tracepatch.git
cd tracepatch
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

> **Requirements:** Python 3.10+ (only one lightweight runtime dependency: `rich`).

---

## Quickstart (Zero API Key Required)

Try `tracepatch` immediately on the included demo repository (`examples/demo_bug`):

```bash
tracepatch run --repo examples/demo_bug --provider heuristic --verify
```

### Example Output

```text
╭───────────────────────── tracepatch Triage Summary ──────────────────────────╮
│  Provider       heuristic (static-ast-v1)                                    │
│  Exception      ZeroDivisionError: division by zero                          │
│  Failing Test   test_metrics.py::test_average_latency_empty_window           │
│  Primary Frame  metrics.py:14 in compute_average_latency()                   │
│  AST Context    3 slices | 470 / 762 chars (38.3% saved)                     │
│  Confidence     85%                                                          │
╰──────────────────────────────────────────────────────────────────────────────╯
╭───────────────────────────────── Diagnosis ──────────────────────────────────╮
│ Unguarded division by zero (`count`) at metrics.py:14.                       │
│                                                                              │
│ `compute_average_latency` divides by `count` without checking whether it is  │
│ zero.                                                                        │
╰──────────────────────────────────────────────────────────────────────────────╯
╭─────────────────────────── Proposed Minimal Patch ───────────────────────────╮
│ --- a/metrics.py                                                             │
│ +++ b/metrics.py                                                             │
│ @@ -11,4 +11,6 @@                                                            │
│      """Return average latency in milliseconds across samples."""            │
│      total = sum(sanitize_latency(v) for v in samples)                       │
│      count = len(samples)                                                    │
│ +    if count == 0:                                                          │
│ +        return 0.0                                                          │
│      return total / count                                                    │
╰──────────────────────────────────────────────────────────────────────────────╯
╭──────────────────────────── Sandbox Verification ────────────────────────────╮
│ VERIFIED — Patch applied cleanly and `pytest` passed in isolated sandbox.    │
╰──────────────────────────────────────────────────────────────────────────────╯
```

---

## CLI Usage

### 1. Run tests, triage failures, and verify in sandbox

```bash
# Auto-selects OpenAI / Gemini / Ollama if configured, else falls back to heuristic
tracepatch run --verify

# Custom test command and direct patch application (only applies if --verify passes)
tracepatch run --cmd "pytest tests/test_billing.py" --verify --apply

# Export structured JSON or Markdown (useful for CI annotations or PR comments)
tracepatch run --verify --format markdown
tracepatch run --verify --format json
```

### 2. Analyze an existing traceback file or piped `pytest` output

```bash
# Pipe pytest output directly into tracepatch
pytest | tracepatch analyze - --verify

# Analyze a saved CI failure log
tracepatch analyze ci_failure.log --repo . --format markdown
```

### 3. Run the built-in benchmark & evaluation suite

```bash
tracepatch eval --provider heuristic --format markdown
```

### CLI Flags Reference

| Flag | Commands | Default | Description |
| :--- | :--- | :--- | :--- |
| `--repo PATH` | `run`, `analyze` | `.` | Target repository root for path resolution, AST slicing, and Git diff correlation |
| `--cmd COMMAND` | `run`, `analyze` | `pytest` | Test command to run or use during sandbox verification |
| `--provider NAME` | all | `auto` | One of `auto`, `openai`, `gemini`, `ollama`, `heuristic` |
| `--model NAME` | all | provider default | Override the model name (e.g., `gpt-4o`, `gemini-2.5-flash`, `qwen2.5-coder:7b`) |
| `--verify` | `run`, `analyze` | `false` | Apply the proposed patch in an isolated temp sandbox and re-run tests |
| `--apply` | `run`, `analyze` | `false` | Apply the proposed patch to the workspace (gated on passing `--verify` when combined) |
| `--max-chars N` | `run`, `analyze` | `8000` | Character budget for AST context slicing |
| `--format FMT` | all | `terminal` | Output format: `terminal`, `markdown`, or `json` |

---

## Provider Configuration

`tracepatch` uses zero-dependency standard-library HTTP clients (`urllib.request`) for all LLM providers. With `--provider auto`, it checks credentials in the following order:

| Provider | Environment Variables | Default Model | Notes |
| :--- | :--- | :--- | :--- |
| **OpenAI-Compatible** | `OPENAI_API_KEY`, optional `OPENAI_BASE_URL` | `gpt-4o-mini` | Works with OpenAI, Groq, Together, DeepSeek, or any OpenAI-compatible endpoint |
| **Google Gemini** | `GEMINI_API_KEY` | `gemini-2.5-flash` | Uses native JSON response mode |
| **Local Ollama** | `OLLAMA_HOST` (default `http://localhost:11434`) | `qwen2.5-coder:7b` | 100% local, private, zero API cost |
| **Offline Heuristic** | *(none required)* | `static-ast-v1` | Deterministic static-analysis & Git-diff regression fallback |

Override any model via `--model <name>` or `TRACEPATCH_MODEL=<name>`.

---

## Built-in Benchmark Results

`tracepatch eval` executes 5 self-contained multi-file repositories covering common failure classes and measures **root-cause localization accuracy**, **sandbox-verified patch pass rate**, **AST context compression**, and **end-to-end latency** (including running `pytest` before and after patching):

| Case | Category | Localized | Patch Verified | AST Context Saved | Latency |
| :--- | :--- | :---: | :---: | :---: | :---: |
| `zero_div_metrics` | ZeroDivisionError | PASS | PASS | 80.8% (349/1815 chars) | 301.2 ms |
| `missing_webhook_key` | KeyError | PASS | PASS | 81.9% (336/1860 chars) | 302.0 ms |
| `none_config_deref` | AttributeError (NoneType) | PASS | PASS | 87.3% (219/1727 chars) | 301.7 ms |
| `off_by_one_loop` | IndexError (off-by-one) | PASS | PASS | 82.2% (298/1672 chars) | 300.9 ms |
| `git_diff_regression` | Git-Diff Regression | PASS | PASS | 94.8% (85/1636 chars) | 345.9 ms |

**Summary (`heuristic`):** Localization `100%` | Verified Patch Pass Rate `100%` | Avg Context Saved `85.4%` | Avg Latency `310.3 ms`

---

## Project Structure

```text
tracepatch/
├── .github/workflows/ci.yml       # Matrix CI (Python 3.10–3.13): ruff, mypy, pytest, evals
├── pyproject.toml                 # Packaging, ruff, mypy --strict, and pytest config
├── examples/demo_bug/             # Runnable demo repo with an intentional edge-case bug
├── src/tracepatch/
│   ├── cli.py                     # CLI entrypoint (`run`, `analyze`, `eval`)
│   ├── engine.py                  # End-to-end triage & verification orchestrator
│   ├── trace_parser.py            # Python & pytest traceback parser + frame ranker
│   ├── ast_context.py             # AST symbol slicer + 1-hop intra-file callee graph
│   ├── git_context.py             # Git diff hunk & recent commit correlator
│   ├── verifier.py                # Safe unified diff applicator + temp sandbox runner
│   ├── renderer.py                # Rich terminal, Markdown, and JSON renderers
│   ├── evals.py                   # Built-in multi-repo benchmark harness
│   ├── models.py                  # Strictly typed dataclasses
│   └── providers/
│       ├── base.py                # Provider interface & structured prompt builder
│       ├── heuristic.py           # Offline deterministic static-analysis provider
│       └── llm.py                 # OpenAI-compatible, Gemini, and Ollama providers
└── tests/                         # Unit & integration test suite
```

---

## Development & Quality Checks

```bash
# Format & lint
ruff format --check src tests
ruff check src tests

# Strict static type checking
mypy src/tracepatch

# Run unit & integration tests
pytest -v

# Run benchmark suite
tracepatch eval --provider heuristic --format markdown
```

---

## Roadmap

- [ ] Multi-language AST slicing via Tree-sitter (TypeScript/Jest, Go, Rust)
- [ ] Cross-file 1-hop import resolution for deeper call-graph context
- [ ] Automatic GitHub Actions PR comment integration (`--format markdown`)
- [ ] Interactive multi-patch candidate selection when confidence < 0.7

---

## License

MIT License — see [LICENSE](LICENSE) for details.
