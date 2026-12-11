import tempfile
import unittest
from pathlib import Path

from clean_prompt_records import audit, entries


class PromptCleanupTest(unittest.TestCase):
    def test_cleanup_preserves_human_bodies_and_only_removes_known_copies(self):
        human = "我发的长问题\n\n## 详细背景\n" + "请结合下面的英文分析。\n" * 50
        dispatch = ("You are running as a local coding agent for a Multica workspace.\n\n"
                    "Your assigned issue ID is: abc\nmultica issue get abc --output json")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "2026-12-10" / "prompt-codex.md"
            path.parent.mkdir()
            path.write_text(
                "# 2026-12-10 Codex 我的提问\n\n> 共 4 条\n\n"
                f"## 1. 09:00\n\n{human}\n\n"
                f"## 2. 09:01\n\n{dispatch}\n\n"
                "## 3. 09:02\n\n继续\n\n"
                "## 4. 09:02\n\n继续\n\n", encoding="utf-8"
            )
            provenance = {("codex", "2026-12-10 09:02", "继续"):
                          ["subagent-session", None]}
            original = entries(path.read_text(encoding="utf-8"))
            plan, = audit(root, provenance)
            self.assertEqual(["2", "4"], [r["number"] for r in plan["removed"]])
            cleaned = entries(plan["cleaned"])
            self.assertEqual([row[1:] for row in (original[0], original[2])],
                             [row[1:] for row in cleaned])
            self.assertIn("> 共 2 条", plan["cleaned"])
            path.write_text(plan["cleaned"], encoding="utf-8")
            self.assertEqual([], audit(root, provenance))


if __name__ == "__main__":
    unittest.main()
