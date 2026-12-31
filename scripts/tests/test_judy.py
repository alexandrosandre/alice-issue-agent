#!/usr/bin/env python3
"""Tests for Judy, the rules that decide whether Alice may merge a pull request herself."""
import base64
import functools
import importlib.util
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("alice_judy", REPO_ROOT / "scripts/alice/judy.py")
judy = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = judy
SPEC.loader.exec_module(judy)
# pylint: disable-next=wrong-import-position
from risk_level import QUESTIONS  # judy.py put scripts/alice on the path

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
PERSON = {"login": "dev-one", "type": "User"}
ALICE = {"login": "alice-bot", "type": "User"}
REVIEW_BOT = {"login": "bob-reviewer[bot]", "type": "Bot"}
DEVELOPER_APP = {"login": "a-developers-app[bot]", "type": "Bot"}
COMMIT = "c1" * 20


def review(commit: str = COMMIT, recorded_at: str = "2026-12-10T08:00:00Z", **answers) -> dict:
    """Her risk review's stored answers (evidence.py answers): every question at an option
    that reaches Low, but for the ones given."""
    lowest = {
        key: next(name for name, option in question["options"].items() if option[1] == "Low")
        for key, question in QUESTIONS.items()}
    return {"pr": 20, "commit": commit, "recorded_at": recorded_at,
            "answers": {key: {"answer": answer, "reason": "Read in the diff."}
                        for key, answer in (lowest | answers).items()}}


def facts(**changes) -> "judy.Facts":
    """A pull request that qualifies under every rule."""
    values = {
        "head": COMMIT, "draft": False, "mergeable_state": "clean",
        "files": ["backend/reports.py", "backend/tests/test_reports.py"],
        "body": "Fixes #1\n\nA change.", "ci_ran": True, "reviewed": True,
        "check_conclusions": ["success", "skipped"],
        "acted": set(), "labels": set(),
        "last_activity": NOW - timedelta(hours=3), "review": review(),
    }
    return judy.Facts(**(values | changes))


def blockers(**changes) -> list[str]:
    return judy.verdict(facts(**changes)).blockers


def committed(email: str, hours_ago: float, parents: int = 1) -> dict:
    stamp = (NOW - timedelta(hours=hours_ago)).isoformat().replace("+00:00", "Z")
    name = email.split("@")[0]
    return {"event": "committed", "committer": {"email": email, "name": name, "date": stamp},
            "author": {"email": email, "name": name}, "parents": [{}] * parents}


class VerdictTests(unittest.TestCase):
    """Every rule must hold for a go, and the verdict names the commit it was reached on."""

    def test_a_change_nobody_touched_outside_the_protected_areas_is_a_go_on_its_head(self):
        """The case Judy exists for: a go, bound to the head the rules were checked on, at the
        level master's questions give the stored answers."""
        verdict = judy.verdict(facts())
        self.assertTrue(verdict.go, verdict.blockers)
        self.assertEqual((verdict.commit, verdict.level), (COMMIT, "Low"))

    def test_she_may_merge_an_hour_after_its_last_activity(self):
        """The rules letting it through is not yet the moment: the wait counts from the PR's
        latest activity, whoever caused it."""
        verdict = judy.verdict(facts(last_activity=NOW - timedelta(minutes=20)))
        self.assertTrue(verdict.go)
        self.assertEqual(verdict.ready_at, NOW + timedelta(minutes=40))

    def test_each_fact_holds_it_back_alone(self):
        """One fact against it is enough to leave the PR to its reviewer."""
        cases = {
            "a draft": {"draft": True},
            "a person's hold": {"labels": {"alice-block-automerge"}},
            "a person acted": {"acted": {"dev-one"}},
            "a conflict with master": {"mergeable_state": "dirty"},
            "a state GitHub has not worked out": {"mergeable_state": "unknown"},
            "a failed check": {"check_conclusions": ["success", "failure"]},
            "a check still running": {"check_conclusions": ["success", None]},
            "no check that counts": {"check_conclusions": []},
            "its own CI never ran": {"ci_ran": False},
            "Bob's review of its head has not finished": {"reviewed": False},
            "no stored risk review": {"review": None},
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.assertEqual(len(blockers(**change)), 1, blockers(**change))

    def test_protected_areas_always_take_a_person(self):
        """Her own pipeline, skills, manual, design and CI, wherever the skills are installed, the
        reviewer of her pull requests, the settings and hooks her sessions load, what builds and
        releases the project, table definitions and authentication are never hers to merge,
        however small the change."""
        for path in (
                "scripts/alice/judy.py", "scripts/github/rest.py", "routines/alice/PROMPT.md",
                "routines/alice-learn-from-outcomes/PROMPT.md",
                "scripts/tests/test_judy.py", "scripts/tests/test_ledger.py",
                "scripts/bob/review.py", ".github/workflows/bob-review.yml",
                "skills/alice/SKILL.md", ".claude/skills/alice-assess-risk/SKILL.md",
                ".agents/skills/ship-it/references/alice-steps.md",
                ".claude/agents/alice-transcript-reader.md",
                ".claude/settings.json", ".claude/hooks/setup.sh",
                "docs/manual.md", "docs/design.md", ".github/workflows/alice-sweep.yml",
                "deploy/release.sh", "infra/network.tf", "frontend/Dockerfile",
                "backend/migrations/0042_add_column.sql", "backend/auth/sign_in.py"):
            with self.subTest(path):
                self.assertEqual(len(blockers(files=[path])), 1, path)

    def test_size_and_everything_else_hold_nothing_back(self):
        """The protected list is narrow, and no size is too large. The rules and skills of other
        agents and of the shared pipeline, other workflows, dependencies and product code pass,
        forty files at once."""
        self.assertFalse(blockers(files=[
            "backend/importers/orders.py", "frontend/src/pages/Reports.tsx", "clients/js/main.ts",
            "AGENTS.md", "backend/AGENTS.md", ".claude/README.md", "config.yaml",
            "skills/lgtm/SKILL.md", "skills/design/SKILL.md", "docs/architecture.md",
            "routines/dream/PROMPT.md", ".github/workflows/backend.yml", "uv.lock",
            "frontend/package.json", "backend/tests/test_orders.py",
            *(f"backend/file_{n}.py" for n in range(40))]))

    def test_a_file_moved_out_of_a_protected_area_still_counts_there(self):
        """GitHub lists a renamed file under its new path only; its earlier path is a change to
        the protected area it left."""
        files = [{"filename": "backend/rest.py", "previous_filename": "scripts/github/rest.py"}]
        self.assertEqual(blockers(files=judy.changed_paths(files)),
                         ["it changes her own pipeline"])

    def test_a_check_github_calls_unstable_is_read_check_by_check(self):
        """GitHub reports `unstable` for any check that is not green; the counted checks
        decide, so a pull request whose only red check was left out still passes."""
        self.assertFalse(blockers(mergeable_state="unstable"))
        self.assertFalse(blockers(mergeable_state="blocked"))
        self.assertEqual(len(blockers(mergeable_state="unstable",
                                      check_conclusions=["success", "failure"])), 1)

    def test_a_step_for_a_person_keeps_it_until_it_is_ticked_as_done(self):
        """What the description lists for a person before the merge holds the PR while any of
        it is not ticked: a task-list item, a plain bullet or text on the heading's line, which
        nobody can tick. Once every item is ticked it qualifies. The lists for after the merge
        and of what was not checked hold nothing."""
        listed = ("Fixes #1\n\n**Before merge**\n- [ ] Run the DDL below\n- [x] Merge #12 first\n\n"
                  "> [!NOTE]\n> **What changes.** Nothing.\n\n**After merge**\n- [ ] Release.\n\n"
                  "**Not checked**\n- [ ] The home page.\n")
        self.assertEqual(blockers(body=listed), [
            "its description lists 1 steps for a person before the merge that are not ticked"
            " as done"])
        self.assertFalse(blockers(body=listed.replace("- [ ] Run", "- [x] Run")))
        self.assertFalse(blockers(body=listed.replace("- [ ] Run", "- [X] Run")
                                  .replace("\n", "\r\n")))
        for name, body in {
            "plain bullets": "**Before merge:**\n- Decide whether to keep the limit.\n- Run it.\n",
            "text on the heading's line": "**Before merge:** Decide whether to keep the limit.\n",
            "another pull request to wait for":
                "**Before merge**\n- [ ] #18 changes the same list; either can merge first.\n",
            "something to check":
                "**Before merge**\n- [ ] Check whether #19 merged: if so, close this PR.\n",
            "a blank line under the heading": "**Before merge**\n\n- [ ] Run the DDL below.\n",
            "a blank line between items":
                "**Before merge**\n- [x] Merge #12 first.\n\n- [ ] Run the DDL below.\n\nText.\n",
            "a numbered list": "**Before merge**\n1. Run the DDL below.\n",
            "a lead-in sentence": "**Before merge**\nRun these in order:\n- [ ] The DDL.\n",
            "a code block between items": (
                "**Before merge**\n- [x] Run this:\n\n```sql\nALTER TABLE x;\n```\n"
                "- [ ] Then that.\n"),
        }.items():
            with self.subTest(name):
                self.assertEqual(len(blockers(body=body)), 1)
        for name, body in {
            "nothing to do, said on the heading's line": "**Before merge:** Nothing.\n",
            "an open item of the next list":
                "**Before merge**\n- [x] Done.\n\n**After merge**\n- [ ] x\n",
            "an open item after a quote":
                "**Before merge**\n- [x] Done.\n\n> [!NOTE]\n> - [ ] x\n",
        }.items():
            with self.subTest(name):
                self.assertFalse(blockers(body=body))

    def test_a_workflow_change_handed_over_is_a_step_of_the_before_merge_list(self):
        """She may not push a workflow file, so the change waits in the description as a patch.
        Until the Before merge list carries a step for it, the PR is a person's; with one, that
        step's tick decides, as for every other step. A command that names a workflow file, a
        mention in the prose, or one in a list for after the merge hands over nothing."""
        workflow = ".github/workflows/backend.yml"
        patch = f"```diff\n--- a/{workflow}\n+++ b/{workflow}\n@@\n+      - x\n```\n"
        unlisted = ["its description hands over a workflow change that its Before merge list"
                    " does not carry"]
        self.assertEqual(blockers(body=patch), unlisted)
        self.assertEqual(blockers(body="**Before merge**\n- [x] Merge #12 first.\n\n" + patch),
                         unlisted)
        headerless = f"Add it to `{workflow}`:\n\n```diff\n@@ on:\n  paths:\n+   - x/**\n```\n"
        self.assertEqual(blockers(body=headerless), unlisted)
        listed = "**Before merge**\n- [ ] Apply the workflow patch under How.\n\n" + patch
        self.assertEqual(len(blockers(body=listed)), 1)
        self.assertFalse(blockers(body=listed.replace("[ ]", "[x]")))
        for name, body in {
            "a command": f"```bash\nactionlint {workflow}\n```\n",
            "prose": f"It leaves `{workflow}` as it is.",
            "a check for after the merge":
                f"**After merge**\n- [ ] Check that {workflow} still runs nightly.\n",
        }.items():
            with self.subTest(name):
                self.assertFalse(blockers(body=body))

    def test_authentication_billing_and_data_isolation_keep_it_for_a_person(self):
        """A stored answer that the change touches authentication, billing or the isolation of
        one customer's data, or that leaves it unsettled, keeps the PR for a person; ingestion
        and the public client libraries, which reach the same level, do not."""
        for answer in ("authentication", "billing", "data_isolation", ["none", "billing"]):
            with self.subTest(answer):
                self.assertEqual(len(blockers(review=review(sensitive_ground=answer))), 1)
        for answer in ("ingestion", "public_clients", ["none", "ingestion"]):
            with self.subTest(answer):
                self.assertFalse(blockers(review=review(sensitive_ground=answer)))

    def test_a_notification_customers_are_sent_keeps_it_for_a_person(self):
        """A stored answer that the change alters an email, a report or a message customers
        are sent, or that leaves it unsettled, keeps the PR for a person; one that it alters
        what they are told or shown in the product does not."""
        for answer in ("sent", ["no", "sent"], ["yes", "sent"]):
            with self.subTest(answer):
                self.assertEqual(blockers(review=review(noise=answer)), [
                    "her risk review found a notification customers are sent changed, or"
                    " could not rule it out"])
        for answer in ("yes", ["no", "yes"]):
            with self.subTest(answer):
                self.assertFalse(blockers(review=review(noise=answer)))

    def test_no_other_answer_of_the_review_holds_it_back_but_its_level_under_a_limit(self):
        """The other stored answers hold nothing by themselves, a step the review found left
        to a person included, which the description's own list decides; they give the level,
        which a limit below it holds back."""
        risky = facts(review=review(sensitive_ground="ingestion", users_see="data", noise="yes",
                                    left_to_person="person_step"))
        self.assertTrue(judy.verdict(risky, None).go)
        self.assertEqual(judy.verdict(risky, 4).level, "High")
        self.assertEqual(judy.verdict(risky, 2).blockers, ["Risk 4 of 4 is above the limit of 2"])

    def test_under_a_limit_the_level_must_be_the_heads(self):
        """A review of an earlier commit says nothing of what a later push or a merge's
        conflict resolution added, so under a limit its level does not count; with no limit,
        or the limit of 4 that every level passes, the stored review need not be the head's."""
        stale = facts(review=review("e0" * 20))
        self.assertTrue(judy.verdict(stale, None).go)
        self.assertTrue(judy.verdict(stale, 4).go)
        self.assertEqual(len(judy.verdict(stale, 2).blockers), 1)
        self.assertIn("judged an earlier commit", judy.verdict(stale, 2).blockers[0])

    def test_answers_todays_questions_cannot_read_give_no_level(self):
        """A stored review with an option master no longer knows, or a question missing, fails
        closed: its level is unknown, whatever the limit."""
        for name, stored in {
            "an unknown option": review(users_see="everything"),
            "a question missing": review() | {
                "answers": {"users_see": review()["answers"]["users_see"]}},
        }.items():
            with self.subTest(name):
                self.assertEqual(judy.verdict(facts(review=stored), None).blockers,
                                 ["its stored risk review gives no level by today's questions"])


class ChecksTests(unittest.TestCase):
    """Which checks on the head commit count, and whether its CI ran at all."""

    workflow_runs = [
        {"check_suite_id": 1, "event": "pull_request", "status": "completed",
         "conclusion": "success", "path": ".github/workflows/preview-publish.yml"},
        {"check_suite_id": 2, "event": "workflow_dispatch", "status": "completed",
         "conclusion": "success", "path": ".github/workflows/deploy-branch.yml"},
        {"check_suite_id": 3, "event": "pull_request_review", "status": "completed",
         "conclusion": "success", "path": ".github/workflows/alice-nudge.yml"},
        {"check_suite_id": 4, "event": "issue_comment", "status": "completed",
         "conclusion": "success", "path": ".github/workflows/assistant.yml"},
        {"check_suite_id": 5, "event": "pull_request", "status": "completed",
         "conclusion": "success", "path": ".github/workflows/alice-nudge.yml"},
    ]

    @staticmethod
    def check(name: str, conclusion: str | None, suite: int) -> dict:
        return {"name": name, "conclusion": conclusion, "check_suite": {"id": suite}}

    def test_what_tests_nothing_on_the_head_and_the_preview_deployment_are_left_out(self):
        """The preview's deploy job fails for reasons outside the change, and a run that a
        review or comment started, or Alice's nudge, tests nothing: a skipped one must not read
        as a green check, nor a failed one hold the PR. The preview's build jobs, a deploy job
        of any other workflow, a check of another app and a commit status count."""
        check_runs = [
            self.check("deploy", "failure", 1), self.check("frontend", "success", 1),
            self.check("deploy", "cancelled", 2), self.check("nudge", "skipped", 3),
            self.check("assistant", "failure", 4), self.check("nudge", "skipped", 5),
            self.check("Another review app", "neutral", 9),
        ]
        statuses = [{"state": "success"}, {"state": "pending"}]
        self.assertEqual(judy.counted_checks(check_runs, self.workflow_runs, statuses),
                         ["success", "cancelled", "neutral", "success", None])

    def test_a_workflow_run_that_failed_before_any_job_started_is_a_failed_check(self):
        """A run that ends in a startup failure has no check run to show it: its own
        conclusion counts, the proof-of-CI workflow's included, while a run whose jobs did
        report is read from their checks alone."""
        def finished(suite, conclusion, path, event="pull_request"):
            return {"check_suite_id": suite, "event": event, "status": "completed",
                    "conclusion": conclusion, "path": f".github/workflows/{path}"}
        tested = self.check("test", "success", 7)
        runs = [finished(7, "success", "backend.yml"),
                finished(8, "startup_failure", "pull-request-checks.yml")]
        self.assertEqual(judy.counted_checks([tested], runs, []), ["success", "startup_failure"])
        # A reviewer's run that never started, and a run a newer one replaced, test nothing.
        others = [finished(7, "success", "backend.yml"),
                  finished(9, "startup_failure", "bob-review.yml", "pull_request_target"),
                  {"check_suite_id": 10, "event": "dynamic", "status": "completed",
                   "conclusion": "startup_failure",
                   "path": "dynamic/agents/another-reviewer"},
                  finished(11, "cancelled", "frontend.yml")]
        self.assertEqual(judy.counted_checks([tested], others, []), ["success"])

    def test_a_workflow_run_still_under_way_is_an_unfinished_check(self):
        """A run that is queued, or whose later jobs have not started, has no red or pending
        check run yet: the head is not green until the run is over. That holds for a preview
        still building its images; one that reached its deploy job, and a nudge still
        sleeping, hold nothing."""
        def under_way(suite, path, event="pull_request"):
            return {"check_suite_id": suite, "event": event, "status": "in_progress",
                    "conclusion": None, "path": path}
        preview = ".github/workflows/preview-publish.yml"
        runs = [
            under_way(7, ".github/workflows/backend.yml"), under_way(8, preview),
            under_way(9, ".github/workflows/alice-nudge.yml", "pull_request_review")]
        tested = self.check("test", "success", 7)
        self.assertEqual(judy.counted_checks([tested], runs, []), ["success", None, None])
        deploying = self.check("deploy", None, 8)
        self.assertEqual(judy.counted_checks([tested, deploying], runs, []), ["success", None])

    def test_the_ci_ran_once_the_workflow_every_head_runs_finished_there(self):
        """A push whose CI never registered leaves only runs that other events started; the
        workflow that runs on every head of a pull request is the proof, once it succeeded.
        One still running, or cancelled before any job started, proves nothing."""
        witness = {"check_suite_id": 6, "event": "pull_request", "status": "in_progress",
                   "conclusion": None,
                   "path": ".github/workflows/pull-request-checks.yml"}
        self.assertFalse(judy.ci_ran(self.workflow_runs))
        self.assertFalse(judy.ci_ran(self.workflow_runs + [witness]))
        finished = witness | {"status": "completed"}
        self.assertFalse(judy.ci_ran(self.workflow_runs + [finished | {"conclusion": "cancelled"}]))
        self.assertTrue(judy.ci_ran(self.workflow_runs + [finished | {"conclusion": "success"}]))

    def test_bob_reviewed_the_commit_once_its_review_job_succeeded_there(self):
        """Bob is the one review of her pull requests, so a head it never saw was reviewed by
        nobody: a workflow that was off, a run that skipped the review for a draft, one that
        failed or is still running, a job of that name in another workflow, and a run of the
        branch's own copy of Bob's workflow are no review.
        What became of its findings is not read."""
        def bob_run(suite, conclusion, event="pull_request_target"):
            return {"check_suite_id": suite, "event": event,
                    "status": "completed" if conclusion else "in_progress",
                    "conclusion": conclusion, "path": ".github/workflows/bob-review.yml"}
        review_job = functools.partial(self.check, "bob-review")
        self.assertFalse(judy.bob_reviewed([self.check("test", "success", 1)], self.workflow_runs))
        cases = {
            "skipped for a draft": ([review_job("skipped", 20)], [bob_run(20, "skipped")]),
            "failed": ([review_job("failure", 20)], [bob_run(20, "failure")]),
            "still running": ([review_job(None, 20)], [bob_run(20, None)]),
            "another workflow's job": ([review_job("success", 1)], [bob_run(20, "skipped")]),
            "the branch's own copy of the workflow": (
                [review_job("success", 20)], [bob_run(20, "success", "pull_request")]),
        }
        for name, (check_runs, runs) in cases.items():
            with self.subTest(name):
                self.assertFalse(judy.bob_reviewed(check_runs, self.workflow_runs + runs))
        # Bob's runs are judged here alone: a second run of its that was cancelled, beside the
        # one that reviewed the head, is no failed check, and one still running none either.
        runs = self.workflow_runs + [bob_run(20, "cancelled"), bob_run(21, "success"),
                                     bob_run(22, None)]
        check_runs = [review_job("cancelled", 20), review_job("success", 21),
                      review_job(None, 22)]
        self.assertEqual(judy.counted_checks(check_runs, runs, []), [])
        self.assertTrue(judy.bob_reviewed(check_runs, runs))
        # The run that skipped the draft sits beside the one that reviewed it once ready.
        self.assertTrue(judy.bob_reviewed(
            [review_job("skipped", 20), review_job("success", 21)],
            self.workflow_runs + [bob_run(20, "skipped"), bob_run(21, "success")]))


class GitHubCallTests(unittest.TestCase):
    """How a call to GitHub that did not answer reaches the sweep."""

    def test_every_failure_is_the_error_the_sweep_reads_as_no_self_merge(self):
        """A refusal, no answer in time (both a GhError) and an answer that is not JSON must
        not pass as facts nor stop the sweep: each is a RuntimeError; only a missing path the
        caller asked about reads as none."""
        def answering(result):
            return mock.patch.object(judy, "run_gh", mock.Mock(side_effect=result))
        with answering(['[{"sha": "c1"}]']):
            self.assertEqual(judy.gh("example-org/monorepo", "commits"), [{"sha": "c1"}])
        missing = judy.GhError("gh api failed: gh: Not Found (HTTP 404)")
        with answering([missing, missing]):
            self.assertIsNone(
                judy.gh("example-org/monorepo", "contents/pr-20", missing_is_none=True))
            with self.assertRaises(RuntimeError):
                judy.gh("example-org/monorepo", "pulls/20")
        for failure in (judy.GhError("gh api gave no answer in 120s"), ["<html>Bad Gateway"]):
            with answering(failure if isinstance(failure, list) else [failure]):
                with self.assertRaises(RuntimeError):
                    judy.gh("example-org/monorepo", "pulls/20", missing_is_none=True)


class ReadFactsTests(unittest.TestCase):
    """Reading one pull request's facts from GitHub."""

    def read(self, **changes) -> "judy.Facts":
        """`read_facts` over GitHub's answers for a quiet, green pull request, each replaced
        by the one in `changes` under its path's first words."""
        answers = {
            "pulls/20": {"head": {"sha": COMMIT}, "draft": False, "mergeable_state": "clean",
                         "labels": [], "body": None, "created_at": "2026-12-10T08:00:00Z",
                         "changed_files": 1},
            "issues/20/timeline": [committed("alice-bot@example.com", 3) | {"sha": COMMIT}],
            "pulls/20/files": [{"filename": "backend/reports.py"}],
            "check-runs": {"total_count": 2, "check_runs": [
                {"name": "test", "conclusion": "success", "check_suite": {"id": 6}},
                {"name": "bob-review", "conclusion": "success", "check_suite": {"id": 7}}]},
            "actions/runs": {"total_count": 2, "workflow_runs": [
                {"check_suite_id": 6, "event": "pull_request", "status": "completed",
                 "conclusion": "success",
                 "path": ".github/workflows/pull-request-checks.yml"},
                {"check_suite_id": 7, "event": "pull_request_target", "status": "completed",
                 "conclusion": "success", "path": ".github/workflows/bob-review.yml"}]},
            "status": {"total_count": 0, "statuses": []},
        } | changes

        def gh(_repository, path, **_):
            return answers[max((key for key in answers if key in path), key=len)]
        with mock.patch.object(judy, "gh", gh), \
                mock.patch.object(judy, "stored_review", return_value=review()):
            return judy.read_facts("example-org/monorepo", 20)

    def test_a_quiet_green_pull_request_reads_as_one_judy_lets_through(self):
        """The facts as read from GitHub's own answer shapes pass every rule."""
        self.assertEqual(judy.verdict(self.read()).blockers, [])

    def test_a_listing_github_cut_short_stops_the_read(self):
        """More files than GitHub lists, or more check runs, workflow runs or statuses than
        one page holds, would leave a protected path or a red check unread: the read fails,
        which the sweep takes as no self-merge."""
        for name, change in {
            "files": {"pulls/20": {"head": {"sha": COMMIT}, "draft": False, "labels": [],
                                   "created_at": "2026-12-10T08:00:00Z", "changed_files": 3001}},
            "check runs": {"check-runs": {"total_count": 101, "check_runs": []}},
            "workflow runs": {"actions/runs": {"total_count": 101, "workflow_runs": []}},
            "statuses": {"status": {"total_count": 101, "statuses": []}},
        }.items():
            with self.subTest(name), self.assertRaises(RuntimeError):
                self.read(**change)


class StoredReviewTests(unittest.TestCase):
    """Reading her risk review's answers from the evidence branch."""

    def read(self, files: dict[str, dict]) -> dict | None:
        """`stored_review` over an evidence branch holding `files` (path to stored JSON)."""
        def gh(_repository, path, missing_is_none=False, **_):
            folder = path.removeprefix("contents/").split("?")[0]
            if folder in files:
                return {"content": base64.b64encode(json.dumps(files[folder]).encode()).decode()}
            names = {other.removeprefix(folder + "/").split("/")[0]
                     for other in files if other.startswith(folder + "/")}
            if not names:
                self.assertTrue(missing_is_none, path)
                return None
            return [{"name": name, "path": f"{folder}/{name}",
                     "type": "file" if name.endswith(".json") else "dir"} for name in sorted(names)]
        with mock.patch.object(judy, "gh", gh):
            return judy.stored_review("example-org/monorepo", 20)

    def test_the_latest_answers_count_whichever_commit_they_judged(self):
        """A review repeated after a push stores a second file under the new commit: the
        latest by its recorded time is the one read."""
        early = review("a" * 40, "2026-12-09T08:00:00Z")
        late = review("b" * 40, "2026-12-10T09:30:00Z", users_see="data")
        stored = self.read({
            f"pr-20/{'a' * 40}/review-facts-20261209T080000Z.json": early,
            f"pr-20/{'b' * 40}/review-facts-20261210T093000Z.json": late,
            f"pr-20/{'b' * 40}/screenshot.png": {},
        })
        self.assertEqual(stored, late)

    def test_no_answers_or_a_file_the_store_step_could_not_have_written_reads_as_none(self):
        """Anyone who can push to the evidence branch can put a file there: one whose content
        names another pull request, commit or time than its path is no stored review."""
        self.assertIsNone(self.read({}))
        with mock.patch.object(judy, "gh", lambda *_, **__: {"type": "file", "name": "pr-20"}):
            self.assertIsNone(judy.stored_review("example-org/monorepo", 20))
        self.assertIsNone(self.read({
            f"pr-20/{'a' * 40}/review-facts-20261209T080000Z.json": review("b" * 40)}))


class TimelineTests(unittest.TestCase):
    """Who counts as having acted on the pull request, and when it was last active."""

    def test_anyone_but_alice_and_the_automations_counts_as_having_acted(self):
        """A person's review, comment or commit hands the decision to people, and so does a
        comment through a developer's own GitHub App, or any bot nobody listed; the review
        bots, her own commits and comments, and merges of master do not."""
        stamp = "2026-12-10T09:00:00Z"
        quiet = [
            {"event": "reviewed", "user": REVIEW_BOT, "submitted_at": stamp},
            {"event": "commented", "actor": {"login": "github-actions[bot]", "type": "Bot"},
             "created_at": stamp},
            {"event": "commented", "actor": ALICE, "created_at": stamp},
            committed("alice-bot@example.com", 5),
            # What GitHub writes for her: a merge or a rebase of "Update branch" that her
            # account asked for, whose author is her address or her GitHub one.
            committed("alice-bot@example.com", 4, parents=2) | {
                "committer": {"email": "noreply@github.com", "name": "GitHub"}},
            {"event": "committed", "parents": [{}],
             "author": {"email": "1234+alice-bot@users.noreply.github.com", "name": "alice-bot"},
             "committer": {"email": "noreply@github.com", "name": "GitHub"}},
            committed("alice-bot@example.com", 4, parents=2),
            {"event": "labeled", "actor": PERSON, "created_at": stamp},
        ]
        self.assertEqual(judy.acted(quiet), set())
        for name, (event, who) in {
            "review": ({"event": "reviewed", "user": PERSON, "submitted_at": stamp}, "dev-one"),
            "comment": ({"event": "commented", "actor": PERSON, "created_at": stamp}, "dev-one"),
            "a developer's App": ({"event": "commented", "actor": DEVELOPER_APP,
                                   "created_at": stamp}, "a-developers-app[bot]"),
            "commit": (committed("dev-two@example.com", 2), "dev-two"),
            "her commit, amended or rebased by a person": (
                committed("alice-bot@example.com", 2) | {
                    "committer": {"email": "dev-two@example.com", "name": "dev-two"}}, "dev-two"),
            "a force push": ({"event": "head_ref_force_pushed", "actor": PERSON,
                              "created_at": stamp}, "dev-one"),
            "a merge a person made themselves, which can carry their edits": (
                committed("dev-two@example.com", 2, parents=2), "dev-two"),
            "a conflict a person resolved in GitHub's editor, or their Update branch": (
                committed("dev-two@example.com", 2, parents=2) | {
                    "committer": {"email": "noreply@github.com", "name": "GitHub"}}, "dev-two"),
            "a comment on one of its commits": (
                {"event": "commit-commented", "comments": [{"user": PERSON}]}, "dev-one"),
        }.items():
            with self.subTest(name):
                self.assertEqual(judy.acted(quiet + [event]), {who})

    def test_the_hold_counts_from_the_latest_event_of_any_kind(self):
        """A bot's late review or her own late push restarts the wait; entries without a time,
        such as the sweep's round records, are skipped."""
        timeline = [
            committed("alice-bot@example.com", 5),
            {"event": "reviewed", "user": REVIEW_BOT, "submitted_at": "2026-12-10T11:30:00Z"},
            {"event": "alice-round", "round": object()},
        ]
        self.assertEqual(judy.last_activity(timeline, "2026-12-09T00:00:00Z"),
                         datetime(2026, 12, 10, 11, 30, tzinfo=timezone.utc))
        self.assertEqual(judy.last_activity([], "2026-12-09T00:00:00Z"),
                         datetime(2026, 12, 9, tzinfo=timezone.utc))

    def test_only_the_sweeps_own_unedited_notice_for_this_commit_counts(self):
        """The hold starts with the sweep's own notice for the head being merged: a copy posted
        by Alice, a notice anyone edited since, and the notice of an earlier commit do not."""
        def notice(login, edited=False):
            return {"event": "commented", "actor": {"login": login, "type": "User"},
                    "created_at": "2026-12-10T09:00:00Z",
                    "updated_at": "2026-12-10T09:30:00Z" if edited else "2026-12-10T09:00:00Z",
                    "body": judy.notice(facts())}
        sweep_bot = "github-actions[bot]"
        self.assertTrue(judy.noticed([notice(sweep_bot)], sweep_bot, COMMIT))
        self.assertFalse(judy.noticed([notice("alice-bot")], sweep_bot, COMMIT))
        self.assertFalse(judy.noticed([notice(sweep_bot, edited=True)], sweep_bot, COMMIT))
        self.assertFalse(judy.noticed([notice(sweep_bot)], sweep_bot, "d2" * 20))

    def test_the_notice_says_when_she_takes_her_own_recommended_options(self):
        """A description that lists decisions for its reviewer merges on her recommendations,
        so the notice tells the watchers that silence accepts them."""
        self.assertNotIn("recommends", judy.notice(facts()))
        self.assertIn("she merges on the option she recommends", judy.notice(
            facts(body="> **Your decisions**\n> 1. **Wording**")))


class BacktestTests(unittest.TestCase):
    """How the backtest reads what a person first did on a finished pull request."""

    def test_the_first_thing_a_person_did_names_the_reaction(self):
        """An approval with no text is `approved`; text makes it remarks; an earlier comment or
        commit of a person comes first; bots never count."""
        pull = {"merged_at": "2026-12-01T12:00:00Z"}
        approval = {"user": PERSON, "state": "APPROVED", "body": "",
                    "submitted_at": "2026-12-01T10:00:00Z"}
        bot = {"user": REVIEW_BOT, "state": "COMMENTED", "body": "Bug here",
               "submitted_at": "2026-12-01T08:00:00Z"}
        self.assertEqual(judy.first_reaction(pull, [bot, approval], [], []), "approved")
        self.assertEqual(judy.first_reaction(
            pull, [approval | {"body": "Please also rename it"}], [], []), "approved with remarks")
        earlier = {"user": PERSON, "body": "Why this way?", "created_at": "2026-12-01T09:00:00Z"}
        self.assertEqual(judy.first_reaction(pull, [approval], [earlier], []), "commented")
        self.assertEqual(judy.first_reaction(pull, [bot], [], []), "nothing")


if __name__ == "__main__":
    unittest.main()
