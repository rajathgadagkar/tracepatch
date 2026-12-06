"""Unit tests for unified diff application and isolated sandbox verification."""

from __future__ import annotations

from pathlib import Path

from tracepatch.verifier import apply_unified_diff, verify_patch_in_sandbox


def test_apply_unified_diff_rejects_path_traversal(tmp_path: Path) -> None:
    malicious_diff = """\
--- a/../../etc/passwd
+++ b/../../etc/passwd
@@ -1,1 +1,1 @@
-root:x:0:0
+hacked
"""
    ok, err = apply_unified_diff(tmp_path, malicious_diff)
    assert ok is False
    assert "outside repository" in err


def test_verify_patch_in_sandbox_leaves_original_repo_untouched(tmp_path: Path) -> None:
    mod = tmp_path / "math_ops.py"
    original_src = "def safe_div(a: float, b: float) -> float:\n    return a / b\n"
    mod.write_text(original_src, encoding="utf-8")

    test = tmp_path / "test_math_ops.py"
    test.write_text(
        "from math_ops import safe_div\n\ndef test_div_zero():\n    assert safe_div(10, 0) == 0.0\n",
        encoding="utf-8",
    )

    patch = """\
--- a/math_ops.py
+++ b/math_ops.py
@@ -1,2 +1,4 @@
 def safe_div(a: float, b: float) -> float:
+    if b == 0:
+        return 0.0
     return a / b
"""
    result = verify_patch_in_sandbox(tmp_path, patch, "pytest")
    assert result.applied_cleanly is True
    assert result.tests_passed is True
    assert result.exit_code == 0
    # Original file must remain unmodified
    assert mod.read_text(encoding="utf-8") == original_src
