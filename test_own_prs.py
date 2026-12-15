import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import prflow
from own_prs import OwnPRs, digest


class OwnPRTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.own = OwnPRs(prflow)
        self.own.directory = root / "records"
        self.own.worktree_root = root / "worktrees"
        self.own.checkout = root / "repo"
        self.own.checkout.mkdir()
        self.own.git("init", "-q")
        (self.own.checkout / "example.txt").write_text("original\n")
        self.own.git("add", "example.txt")
        self.own.git("-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "fixture")
        self.snapshot = {"pr": 7, "title": "Example", "url": "https://example.test/7", "opened": "",
                         "state": "open", "head": self.own.git("rev-parse", "HEAD").strip(),
                         "feedback": [{"key": "review:1", "self": False, "body": "Update example", "state": "COMMENTED",
                                       "author": "reviewer", "kind": "review"}]}
        self.snapshot["revision"] = digest(self.snapshot)
        self.proposal = {"plan": "Update example.txt and verify its contents.", "has_changes": True}
        self.plan = {**self.proposal, "revision": self.snapshot["revision"]}
        self.plan["id"] = digest(self.plan)
        self.own.save(7, {"snapshot": self.snapshot, "plan": self.plan})

    def test_sync_deduplicates_feedback_and_ignores_author_activity(self):
        self.snapshot["feedback"].append({"key": "comment:2", "self": True})
        self.own.save(7, {"snapshot": self.snapshot})
        with patch.object(prflow, "gh", return_value='[{"number":7,"state":"OPEN"}]'), \
             patch.object(prflow, "notes", return_value={}), \
             patch.object(self.own, "snapshot", return_value=self.snapshot), \
             patch.object(self.own, "notify") as notify, patch.object(self.own, "start_worker") as start:
            self.own.refresh()
            self.assertEqual(self.own.load(7)["seen"], ["review:1"])
            notify.assert_called_once_with("Feedback on your PR", 7, "reviewer")
            start.assert_called_once_with(7)
            record = self.own.load(7)
            record["attempted"] = self.snapshot["revision"]
            self.own.save(7, record)
            self.own.refresh()
            notify.assert_called_once()
            start.assert_called_once()

    def test_draft_runs_in_read_only_mode(self):
        self.own.save(7, {"snapshot": self.snapshot})
        with patch.object(prflow, "gh", return_value="diff"), \
             patch.object(self.own, "snapshot", return_value=self.snapshot), \
             patch.object(self.own, "fetch_head"), patch.object(self.own, "notify"), \
             patch.object(self.own, "codex", return_value=json.dumps(self.proposal)) as model:
            self.own.draft(7)
        self.assertEqual(model.call_args.args[2], "read-only")
        record = self.own.load(7)
        self.assertEqual(record["plan"], self.plan)
        self.assertFalse(record["approved"])
        self.assertFalse(self.own.worktree_root.exists())

    def test_execute_requires_approval_and_rejects_stale_feedback(self):
        plan_id = self.plan["id"]
        with patch.object(self.own, "snapshot", return_value=self.snapshot):
            with self.assertRaisesRegex(ValueError, "Approve the current plan"):
                self.own.execute(7, plan_id)
            self.own.approve(7, plan_id)
        changed = {**self.snapshot, "revision": "new-feedback"}
        with patch.object(self.own, "snapshot", return_value=changed), patch.object(self.own, "codex") as model:
            with self.assertRaisesRegex(ValueError, "feedback changed"):
                self.own.execute(7, plan_id)
        model.assert_not_called()
        self.assertFalse(self.own.worktree_root.exists())

    def test_approved_execution_creates_local_diff_in_detached_worktree(self):
        plan_id = self.plan["id"]

        def edit(prompt, worktree, sandbox):
            self.assertIn(self.proposal["plan"], prompt)
            self.assertEqual(sandbox, "workspace-write")
            (worktree / "example.txt").write_text("updated\n")
            return "Verified the updated contents."

        with patch.object(self.own, "snapshot", return_value=self.snapshot), \
             patch.object(self.own, "fetch_head"), patch.object(self.own, "notify"), \
             patch.object(self.own, "codex", side_effect=edit) as model:
            self.own.approve(7, plan_id)
            model.assert_not_called()
            self.own.execute(7, plan_id)
            model.assert_called_once()
            with self.assertRaises(ValueError):
                self.own.execute(7, plan_id)

        result = self.own.load(7)["result"]
        self.assertIn("+updated", Path(result["patch"]).read_text())
        self.assertEqual(self.own.git("rev-parse", "HEAD", cwd=result["worktree"]).strip(), self.snapshot["head"])
        self.assertEqual((self.own.checkout / "example.txt").read_text(), "original\n")
        self.assertEqual(self.own.items()[0]["fm"]["status"], "own-executed")


if __name__ == "__main__":
    unittest.main()
