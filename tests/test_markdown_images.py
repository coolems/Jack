"""The markdown image lane: how the AI SHOWS a picture to the user (2026-12-14).

The user's requirement: "I want you to present an image to me in the UI - not
necessarily to have a tool like show_image." So the presentation lane is the answer
text itself: the AI writes a markdown image whose target is a workspace file, and the
chat renderer paints it. These tests pin the two halves that make that true:

  1. markdown-blocks.js turns a workspace-relative target into a PENDING <img>
     (data-path, no src) and keeps dropping unsafe schemes;
  2. the prompt carries the SHOWING IMAGES rule, so the model actually writes it.

The JS half runs the real file through Node (no browser needed): mdWorkspaceImage +
mdInline are extracted and exercised on the exact shapes the model writes.
"""
import json
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "CLIENT"
UI = CLIENT / "static" / "ui"

# The repo root ALSO ships an `app` package; whichever resolves first wins, so pin the
# CLIENT one explicitly before importing app.prompts.
if str(CLIENT) in sys.path:
    sys.path.remove(str(CLIENT))
sys.path.insert(0, str(CLIENT))
import app  # noqa: E402
if not str(Path(app.__file__).resolve()).startswith(str(CLIENT)):
    sys.modules.pop("app", None)
    sys.path.remove(str(CLIENT))
    sys.path.insert(0, str(CLIENT))
    import app  # noqa: F811


def _extract_functions(source: str, names) -> str:
    """Pull top-level `function name(...) { ... }` blocks out of a classic script.

    Brace counting is enough for these files (no strings containing unbalanced
    braces in the extracted functions); it keeps the test honest by running the REAL
    code instead of a copy.
    """
    out = []
    for name in names:
        m = re.search(r"^function %s\(" % re.escape(name), source, re.MULTILINE)
        if not m:
            raise AssertionError(f"function {name} not found in markdown-blocks.js")
        i = source.index("{", m.end() - 1)
        depth = 0
        for j in range(i, len(source)):
            if source[j] == "{":
                depth += 1
            elif source[j] == "}":
                depth -= 1
                if depth == 0:
                    out.append(source[m.start():j + 1])
                    break
        else:
            raise AssertionError(f"unbalanced braces in {name}")
    return "\n".join(out)


def _run_node(script: str) -> str:
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node not available")
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        raise AssertionError(f"node failed: {proc.stderr[:800]}")
    return proc.stdout.strip()


class MarkdownImageLaneTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = (UI / "markdown-blocks.js").read_text(encoding="utf-8")
        cls.fns = _extract_functions(cls.src, ["mdAttr", "mdSafeUrl", "mdWorkspaceImage",
                                               "mdEmphasis", "mdInline"])

    def _md_inline(self, text: str) -> str:
        script = (
            self.fns
            + "\nconst out = mdInline(" + json.dumps(text) + ");"
            + "\nprocess.stdout.write(out);"
        )
        return _run_node(script)

    def test_workspace_relative_target_becomes_a_pending_image(self):
        html = self._md_inline("![Mercedes](.temp/images/mercedes.jpg)")
        self.assertIn('class="md-img md-img-pending"', html)
        self.assertIn('data-path=".temp/images/mercedes.jpg"', html)
        # No src yet: the token pass (message.js mdImages) fills it through the
        # authenticated download endpoint.
        self.assertNotIn("src=", html)
        self.assertIn('data-name="Mercedes"', html)

    def test_windows_style_path_is_normalised(self):
        html = self._md_inline("![car](.temp\\images\\car.png)")
        self.assertIn('data-path=".temp/images/car.png"', html)

    def test_http_target_is_used_as_is(self):
        # A real, verified-stable Wikimedia URL (the exact shape the model writes after a
        # web search): it must ride through as a direct <img src>, no token pass.
        html = self._md_inline(
            "![Mercedes AMG C192](https://upload.wikimedia.org/wikipedia/commons/"
            "thumb/5/57/Mercedes-AMG_C192_1X7A0832.jpg/1280px-Mercedes-AMG_C192_1X7A0832.jpg)")
        self.assertIn("src=\"https://upload.wikimedia.org/wikipedia/commons/", html)
        self.assertNotIn("md-img-pending", html)
        # A remote image can fail (404 / hotlink block / offline): it must degrade to the
        # small file tag, never a broken-image icon.
        self.assertIn("onerror=", html)
        self.assertIn("messageImageError", html)
        self.assertIn('title="Click to open full size"', html)

    def test_absolute_and_escape_targets_are_dropped(self):
        for target in ("C:\\Users\\me\\car.jpg", "/etc/passwd.png", "../outside.png"):
            html = self._md_inline(f"![x]({target})")
            self.assertNotIn("<img", html, target)
            self.assertIn("![x]", html, target)   # raw source kept, nothing injected

    def test_javascript_scheme_is_dropped(self):
        html = self._md_inline("![x](javascript:alert(1))")
        self.assertNotIn("<img", html)


class ShowImageRuleTests(unittest.TestCase):
    """The prompt must tell the model the markdown-image lane exists."""

    def test_rule_exists_and_is_appended_idempotently(self):
        import sys
        sys.path.insert(0, str(CLIENT))
        from app.prompts import SHOW_IMAGES_RULE, with_show_images_rule
        self.assertIn("## SHOWING IMAGES TO THE USER", SHOW_IMAGES_RULE)
        self.assertIn("![short caption](.temp/images/car.jpg)", SHOW_IMAGES_RULE)
        once = with_show_images_rule("base prompt")
        self.assertIn(SHOW_IMAGES_RULE, once)
        twice = with_show_images_rule(once)
        self.assertEqual(once, twice)

    def test_handler_appends_the_rule(self):
        src = (CLIENT / "app" / "websocket" / "handler.py").read_text(encoding="utf-8")
        self.assertIn("with_show_images_rule", src)
        self.assertIn("turn_prompt = with_show_images_rule(turn_prompt)", src)


if __name__ == "__main__":
    unittest.main()