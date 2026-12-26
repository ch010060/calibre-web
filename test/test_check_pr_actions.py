"""The local merge check must never accept absent or unrelated workflow runs."""
from unittest import TestCase
from unittest.mock import patch

from scripts import check_pr_actions


class ActionsTest(TestCase):
    def test_requires_both_successes_on_the_current_head(self):
        head = dict(sha="reviewed", ref="topic", repo=dict(id=42))
        pr = dict(state="open", head=head, base=dict(repo=head["repo"], sha="target"))
        push = dict(event="push", head_branch="topic", head_sha="reviewed", head_repository=head["repo"],
                    status="completed", conclusion="success", run_number=1, html_url="example")
        pull = dict(push, event="pull_request", pull_requests=[dict(number=7, base=dict(sha="target"))])

        def result(*runs):
            with patch.object(check_pr_actions, "api", side_effect=[pr, dict(workflow_runs=runs)]), \
                    patch("sys.stdout"), patch("sys.stderr"):
                return check_pr_actions.check(7, "reviewed")

        self.assertEqual(result(push, pull), 0)
        self.assertEqual(result(), 3)
        self.assertEqual(result(push, dict(pull, pull_requests=[dict(number=9)])), 3)
        self.assertEqual(result(pull, dict(push, head_branch="other")), 3)
        self.assertEqual(result(pull, dict(push, status="queued", conclusion=None)), 2)
        self.assertEqual(result(push, pull, dict(pull, run_number=2, conclusion="failure")), 1)
        pr["base"]["sha"] = "advanced"
        self.assertEqual(result(push, pull), 3)
        pr["base"]["sha"] = "target"
        head["sha"] = "new"
        self.assertEqual(result(push, pull), 1)
