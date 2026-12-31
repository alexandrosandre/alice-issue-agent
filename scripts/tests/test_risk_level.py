"""Tests for the risk level derived from the risk reviewer's answers and the Risk section."""
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "alice/risk_level.py"
SPEC = importlib.util.spec_from_file_location("risk_level", SCRIPT)
risk_level = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = risk_level
SPEC.loader.exec_module(risk_level)
# The sweep reads back the line the Risk section renders.
SWEEP_SPEC = importlib.util.spec_from_file_location(
    "alice_sweep_for_risk", SCRIPT.parent / "sweep.py")
sweep = importlib.util.module_from_spec(SWEEP_SPEC)
SWEEP_SPEC.loader.exec_module(sweep)

QUIET_ANSWERS = {
    "users_see": "nothing",
    "production_data": "none",
    "undo": "revert_restores",
    "reach": "none",
    "noise": "no",
    "sensitive_ground": "none",
    "team_tooling": "none",
    "left_to_person": "nothing",
}


def assessment(**overrides):
    """Builds an assessment whose answers are all the quietest option unless overridden."""
    answers = {**QUIET_ANSWERS, **overrides}
    return {
        "answers": {
            key: {"answer": answer, "reason": f"reason for {key}"}
            for key, answer in answers.items()
        }
    }


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({}, "Low"),
        ({"users_see": "text"}, "Low"),
        ({"users_see": "indirect"}, "Moderate"),
        ({"reach": "one_account"}, "Moderate"),
        ({"users_see": "interface"}, "Elevated"),
        ({"users_see": "data"}, "High"),
        ({"production_data": "read"}, "High"),
        ({"undo": "leaves_behind"}, "High"),
        ({"reach": "some_accounts"}, "High"),
        ({"noise": "yes"}, "High"),
        ({"noise": "sent"}, "High"),
        ({"sensitive_ground": "ingestion"}, "High"),
        ({"team_tooling": "own_workflow"}, "Moderate"),
        ({"team_tooling": "shared_workflow"}, "Elevated"),
        ({"team_tooling": "delivery"}, "High"),
    ],
)
def test_each_level_is_reached_by_its_answers(overrides, expected):
    """Each row of the Levels table is reached by the answers that define it."""
    level, _set_by = risk_level.derive_level(assessment(**overrides))
    assert level == expected


def test_a_team_only_change_requires_the_team_checks_and_none_of_the_customer_ones():
    """A delivery-path change no customer sees reaches High through Team tooling, and asks for
    running the tool and checking its rollout, not for screenshots, a preview or a flag."""
    answers = assessment(team_tooling="delivery")
    assert risk_level.derive_level(answers) == ("High", ["team_tooling"])
    assert risk_level.required(answers) == [
        "tests", "reproduction", "failing_test", "tool_run", "callers", "rollout",
        "deployed_setup", "independent_check"]


@pytest.mark.parametrize("level", ["Moderate", "Elevated", "High"])
def test_a_customer_change_lists_its_requirements_in_the_level_tables_order(level):
    """A customer-only change renders its checks in the order the level table gives them."""
    answers = {"Moderate": {"users_see": "indirect"}, "Elevated": {"users_see": "interface"},
               "High": {"users_see": "data"}}[level]
    assert risk_level.required(assessment(**answers)) == risk_level.LEVEL_REQUIREMENTS[level]


def test_a_change_on_both_tracks_requires_each_track_at_its_own_level():
    """A customer interface change that also touches one teammate's script asks for the
    customer checks at Elevated plus the team's run of the tool, at the overall level."""
    answers = assessment(users_see="interface", team_tooling="own_workflow")
    assert risk_level.derive_level(answers) == ("Elevated", ["users_see"])
    required = risk_level.required(answers)
    assert {"app_flow", "preview", "tool_run"} <= set(required)
    assert "callers" not in required and "rollout" not in required


def test_highest_answer_decides_and_names_every_question_that_reached_it():
    """The riskiest answer sets the level, and every question at that level is named."""
    level, set_by = risk_level.derive_level(
        assessment(users_see="interface", noise="yes", production_data="written")
    )
    assert level == "High"
    assert set_by == ["production_data", "noise"]


def test_unsettled_answer_counts_as_its_riskiest_option():
    """An answer the reviewer could not settle counts as the riskier option it names."""
    level, set_by = risk_level.derive_level(assessment(users_see=["nothing", "interface"]))
    assert (level, set_by) == ("Elevated", ["users_see"])


def test_unsettled_answer_is_rendered_with_both_labels_and_the_one_counted():
    """The Risk section shows what was unsettled and which option the level counted."""
    section = risk_level.render_risk_section(assessment(reach=["none", "all_accounts"]))
    assert ("### Reach\n\nNo account or all accounts, counted as all accounts. reason for reach"
            in section)
    tied = risk_level.render_risk_section(assessment(reach=["all_accounts", "some_accounts"]))
    assert "### Reach\n\nAll accounts or some accounts, counted as all accounts." in tied


def test_risk_section_lists_only_answers_that_carry_risk_with_a_short_label():
    """Lowest-risk answers are left out, a settled answer shows its short label and the
    reviewer's reason (not the rubric wording), and the checklist splits what to check before
    merging from after release."""
    reviewed = assessment(production_data="written")
    reviewed["before_merge"] = ["the rule's keys match the importer"]
    reviewed["after_release"] = ["the published config has the rule"]
    section = risk_level.render_risk_section(reviewed)
    assert section.startswith("## Risk\n\n**Risk 4 of 4 (High)**, set by Production data.\n")
    assert "### Production data\n\nWrites production data. reason for production_data" in section
    assert "object storage" not in section
    assert "### Undo" not in section and "### Noise" not in section
    assert "### Before merging\n\n- [ ] the rule's keys match the importer" in section
    assert "### After release\n\nValidate 2 days after release" in section
    assert "on its issue.\n\n- [ ] the published config has the rule" in section


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"users_see": "maybe"}, "not one of"),
        ({"users_see": ["interface"]}, "at least two different options"),
        ({"users_see": ["data", "data"]}, "at least two different options"),
    ],
)
def test_malformed_answers_are_refused(overrides, message):
    """An option outside the question's list, or a one-option 'unsettled' list, is refused."""
    with pytest.raises(risk_level.AssessmentError, match=message):
        risk_level.derive_level(assessment(**overrides))


def test_missing_question_or_reason_is_refused():
    """Every question needs an answer and a reason, so no level comes from a partial review."""
    partial = assessment()
    del partial["answers"]["noise"]
    with pytest.raises(risk_level.AssessmentError, match="noise"):
        risk_level.derive_level(partial)

    unreasoned = assessment()
    for reason in (" ", None):
        unreasoned["answers"]["undo"]["reason"] = reason
        with pytest.raises(risk_level.AssessmentError, match="reason"):
            risk_level.derive_level(unreasoned)


def test_questions_for_the_reviewer_hide_the_levels():
    """The reviewer's questions never reveal what level an answer costs."""
    questions = risk_level.render_questions()
    for level in risk_level.LEVELS:
        assert level not in questions
    for key in risk_level.QUESTIONS:
        assert f"`{key}`" in questions


def test_risk_section_shows_evidence_commit_and_what_was_not_verified():
    """The rendered section names the verified commit, shows screenshots with the runs folded
    away, leaves the reviewer's riskiest changes out, and lists what could not be verified."""
    evidence = {
        "commit": "0123456789abcdef0123",
        "runs": [{"command": "cd backend && pytest tests/import", "result": "41 passed"}],
        "screenshots": [{"caption": "Filters sidebar", "url": "https://example.test/a.png"}],
        "recordings": [],
        "preview": None,
        "not_verified": [{"what": "Safari layout", "why": "no Safari in the session"}],
    }
    reviewed = assessment(users_see="interface")
    reviewed["riskiest_changes"] = [{"location": "backend/a.py:1-9", "scenario": "a breaking case"}]
    section = risk_level.render_risk_section(reviewed, evidence)
    assert "backend/a.py:1-9" not in section
    assert "### What was verified (commit 0123456789ab)" in section
    assert ("<details><summary>Runs</summary>\n\n- Run 1: `cd backend && pytest tests/import`: "
            "41 passed\n\n</details>\n\n- Screenshot 1: Filters sidebar (shown under Screenshots)"
            ) in section
    assert "](https://example.test/a.png)" not in section
    shown = risk_level.render_screenshots(evidence)
    assert ("Screenshot 1: Filters sidebar\n\n"
            "![Filters sidebar](https://example.test/a.png)") in shown
    assert risk_level.render_screenshots({"commit": "0123456789ab"}) == ""
    assert "- Safari layout: no Safari in the session" in section
    assert "Preview:" not in section


def test_requirements_are_marked_from_the_evidence_that_proves_them():
    """Each requirement of the level is marked shown (citing the item that proves it), not done
    or not applicable with the reason given, or unproven when nothing names it."""
    evidence = {
        "commit": "0123456789abcdef0123",
        "runs": [
            {"command": "pytest -k repro", "result": "fails on master", "proves": ["reproduction"]},
            {"command": "pytest", "result": "1 failed, then 12 passed",
             "proves": ["tests", "failing_test"]},
        ],
        "not_verified": [{"what": "second check", "why": "the stack did not start",
                          "requirement": "independent_check"}],
        "not_applicable": [{"requirement": "preview", "why": "ingestion has no preview"}],
    }
    section = risk_level.render_risk_section(assessment(noise="yes"), evidence)
    assert "- ✅ reproduce the problem on master (run 1)" in section
    assert "- ✅ add a test that fails before the fix and passes after (run 2)" in section
    assert ": not done, the stack did not start" in section
    assert ": not applicable, ingestion has no preview" in section
    assert "on real read-only data: no evidence" in section
    assert "- Run 2: `pytest`: 1 failed, then 12 passed" in section


def test_low_risk_needs_only_green_ci_and_names_no_question():
    """At the lowest level every question sits at its lowest option, so none is named."""
    section = risk_level.render_risk_section(assessment())
    assert "**Risk 1 of 4 (Low)**.\n\nAt this risk, the PR must show green CI only." in section


def test_evidence_naming_an_unknown_requirement_is_refused():
    """A typo in a requirement name fails loudly instead of leaving a requirement unproven."""
    evidence = {"commit": "0123456789ab", "runs": [{"command": "x", "result": "y",
                                                     "proves": ["reproducton"]}]}
    with pytest.raises(risk_level.EvidenceError, match="reproducton"):
        risk_level.render_risk_section(assessment(), evidence)


def test_a_requirement_not_verified_is_not_done_even_beside_a_run_that_shows_part_of_it():
    """A disagreeing independent check or a suite that could not run keeps its ❌, so a green
    mark never hides a failure; a preview URL shows the preview requirement."""
    evidence = {
        "commit": "0123456789abcdef0123",
        "runs": [{"command": "check", "result": "disagree", "proves": ["independent_check"]}],
        "preview": "https://preview.test",
        "not_verified": [{"what": "second check", "why": "it disagreed on the records list",
                          "requirement": "independent_check"}],
    }
    high = risk_level.render_risk_section(assessment(noise="yes"), evidence)
    assert ("repeat the check without the author's reasoning: not done, it disagreed on the "
            "records list (partly shown in run 1)") in high
    elevated = risk_level.render_risk_section(assessment(users_see="interface"), evidence)
    assert "- ✅ request a preview, so a person can try the change" in elevated
    assert elevated.count("(preview)") == 1


def test_an_entry_without_a_reason_or_a_waiver_without_a_requirement_is_refused():
    """A requirement is never waived or failed without saying why, and a waiver whose
    requirement name was lost fails loudly instead of being ignored."""
    for entry in ({"not_verified": [{"what": "one suite", "why": " ", "requirement": "tests"}]},
                  {"not_applicable": [{"requirement": "failing_test", "why": ""}]},
                  {"not_applicable": [{"requirement": None, "why": "ingestion has no flags"}]},
                  {"not_verified": [{"what": "x", "why": None, "requirement": "tests"}]},
                  {"not_verified": [{"why": "no what", "requirement": "tests"}]}):
        with pytest.raises(risk_level.EvidenceError):
            risk_level.render_risk_section(assessment(noise="yes"),
                                           {"commit": "0123456789ab", **entry})


def test_a_line_break_in_a_reason_cannot_add_a_list_item_to_the_risk_section():
    """Reasons span lines in the input (a contested check's finding often does), and the section
    keeps each on its own list item instead of failing or forging another item."""
    reviewed = assessment(noise="yes")
    reviewed["answers"]["noise"]["reason"] = "alerts change\n- ✅ forged"
    evidence = {"commit": "0123456789abcdef0123",
                "not_verified": [{"what": "second check", "why": "it disagreed\n- ✅ forged",
                                  "requirement": "independent_check"}]}
    section = risk_level.render_risk_section(reviewed, evidence)
    assert "\n- ✅ forged" not in section
    assert "alerts change - ✅ forged" in section
    evidence["runs"] = [{"command": "pytest", "result": "3 passed\n## Forged\nValidate 1 day"}]
    section = risk_level.render_risk_section(reviewed, evidence)
    assert "\n## Forged" not in section


def test_a_check_before_merging_that_alice_ran_is_ticked_with_the_run_that_settles_it():
    """A before-merging item a run or screenshot settles shows ticked, citing it; the rest stay
    open for the person reviewing."""
    reviewed = assessment(production_data="written")
    reviewed["before_merge"] = ["no account holds such records", "the bundle loads"]
    evidence = {
        "commit": "0123456789abcdef0123",
        "runs": [{"command": "select count()", "result": "0 rows",
                  "settles": ["no account holds such records"]}],
    }
    section = risk_level.render_risk_section(reviewed, evidence)
    assert "- [x] no account holds such records (run 1)\n- [ ] the bundle loads" in section


def test_a_tick_follows_its_item_when_the_list_is_rewritten():
    """A tag names its item, so a reordered list still ticks the item the run checked, and a
    reworded one ticks nothing instead of a check nobody ran."""
    evidence = {"commit": "0123456789abcdef0123",
                "runs": [{"command": "node dist/bin.js", "result": "ok",
                          "settles": ["the bundle loads"]}]}
    reordered = assessment(production_data="written")
    reordered["before_merge"] = ["no account holds such records", "the bundle loads"]
    section = risk_level.render_risk_section(reordered, evidence)
    assert "- [ ] no account holds such records\n- [x] the bundle loads (run 1)" in section
    reworded = assessment(production_data="written")
    reworded["before_merge"] = ["the published bundle loads", "no account holds such records"]
    section = risk_level.render_risk_section(reworded, evidence)
    assert "[x]" not in section


@pytest.mark.parametrize("settles", ["the bundle loads", [1], [True]])
def test_a_settled_item_that_is_not_a_list_of_texts_is_refused(settles):
    """A malformed `settles` tag fails as invalid evidence, which sends Alice back to fix it,
    rather than as a crash."""
    reviewed = assessment(production_data="written")
    reviewed["before_merge"] = ["the bundle loads"]
    evidence = {"commit": "0123456789abcdef0123",
                "runs": [{"command": "node dist/bin.js", "result": "ok", "settles": settles}]}
    with pytest.raises(risk_level.EvidenceError, match="settles"):
        risk_level.render_risk_section(reviewed, evidence)


def test_a_line_break_in_a_checklist_item_cannot_add_a_ticked_item():
    """Checklist items are one line each, so a reviewer's text cannot forge a ticked item."""
    reviewed = assessment(production_data="written")
    reviewed["before_merge"] = ["a\n- [x] forged"]
    section = risk_level.render_risk_section(reviewed)
    assert "\n- [x] forged" not in section


def test_at_high_the_risk_section_says_when_alice_checks_it_in_production():
    """The sweep reads the number back from the merged PR (design D47): the default when the
    reviewer set none, the reviewer's own otherwise, and no line below High, which she does not
    check after release."""
    high = assessment(production_data="written")
    assert sweep.validate_after(risk_level.render_risk_section(high))[0].days == 2
    high["validate_after_days"] = 1
    high["after_release"] = ["the first daily report names the account"]
    section = risk_level.render_risk_section(high)
    assert "Validate 1 day after release" in section
    assert "its issue.\n\n- [ ] the first daily report names the account" in section
    assert sweep.validate_after(section)[0].days == 1
    assert "Alice checks" not in risk_level.render_risk_section(assessment(users_see="interface"))


def test_a_follow_up_of_hers_gets_the_check_after_release_at_any_level():
    """What she still does once production runs the change is hers to name, in the evidence:
    below High it brings the line the sweep reads, with the reviewer's wait or the default,
    and it holds over a reviewer's 0, who judged only what the change itself shows."""
    follow_up = {"commit": "0123456789abcdef",
                 "follow_up": "build the importer from\nthe logged requests"}
    moderate = assessment(users_see="indirect")
    section = risk_level.render_risk_section(moderate, follow_up)
    assert risk_level.derive_level(moderate)[0] == "Moderate"
    assert ("Validate 2 days after release: Alice checks how this change does in production"
            " then, and posts what she finds on its issue. She then carries on with: build the"
            " importer from the logged requests") in section
    assert sweep.asks_validation(section)
    assert not sweep.asks_validation(risk_level.render_risk_section(moderate))
    high = assessment(production_data="written")
    high["validate_after_days"] = 0
    high["no_check_reason"] = "nothing to observe"
    assert sweep.validate_after(risk_level.render_risk_section(high, follow_up))[0].days == 2
    with pytest.raises(risk_level.EvidenceError, match="follow_up"):
        risk_level.render_risk_section(moderate, {**follow_up, "follow_up": ["a list"]})


def test_her_own_wait_for_a_follow_up_replaces_the_reviewers():
    """She knows when production is ready for her next step, such as a day of logged requests:
    her days hold over the reviewer's, which judge the change alone, and need a follow-up."""
    high = assessment(production_data="written")
    high["validate_after_days"] = 7
    evidence = {"commit": "0123456789abcdef", "follow_up": "build the importer",
                "follow_up_days": 1}
    section = risk_level.render_risk_section(high, evidence)
    assert sweep.validate_after(section)[0].days == 1
    for wrong in ({"commit": "0123456789abcdef", "follow_up_days": 1},
                  {**evidence, "follow_up_days": 0}, {**evidence, "follow_up_days": 15}):
        with pytest.raises(risk_level.EvidenceError, match="follow_up_days"):
            risk_level.render_risk_section(high, wrong)


@pytest.mark.parametrize("days", [-1, 15, "3"])
def test_a_wait_outside_zero_to_fourteen_days_is_refused(days):
    """The reviewer's number lands in the PR, so a wrong one fails loudly instead of parking
    the check."""
    reviewed = assessment(production_data="written")
    reviewed["validate_after_days"] = days
    with pytest.raises(risk_level.AssessmentError, match="validate_after_days"):
        risk_level.render_risk_section(reviewed)


def test_pass_one_with_null_pass_two_fields_renders():
    """Regression: a pass-1 reviewer returning `"after_release": null` crashed the render,
    and a null wait rendered "None days"."""
    reviewed = assessment(production_data="written")
    reviewed["after_release"] = None
    reviewed["validate_after_days"] = None
    section = risk_level.render_risk_section(reviewed)
    assert "Validate 2 days after release" in section


def test_a_boolean_wait_is_refused():
    """Regression: `true` passed as a whole number and rendered "True day"."""
    reviewed = assessment(production_data="written")
    reviewed["validate_after_days"] = True
    with pytest.raises(risk_level.AssessmentError, match="validate_after_days"):
        risk_level.render_risk_section(reviewed)


def test_the_reviewer_can_rule_out_a_check_after_release_with_a_reason():
    """A change whose effect production cannot show yet (a feature behind a flag that stays off)
    says so in the Risk section, which the sweep reads as no check; 0 without a reason is
    refused, since the PR's reviewer judges that call."""
    reviewed = assessment(production_data="written")
    reviewed["validate_after_days"] = 0
    with pytest.raises(risk_level.AssessmentError, match="no_check_reason"):
        risk_level.render_risk_section(reviewed)
    reviewed["no_check_reason"] = "the new rule ships behind a flag that stays off"
    section = risk_level.render_risk_section(reviewed)
    assert "flag that stays off" in section
    assert sweep.validate_after(section)[0] is None


def test_a_reason_with_a_wait_is_refused():
    """A no-check reason next to a nonzero wait is two contradicting calls; neither is dropped."""
    reviewed = assessment(production_data="written")
    reviewed["validate_after_days"] = 5
    reviewed["no_check_reason"] = "behind a flag"
    with pytest.raises(risk_level.AssessmentError, match="only 0 takes one"):
        risk_level.render_risk_section(reviewed)


def test_a_body_that_retyped_or_lost_a_rendered_part_is_refused():
    """A body holding each rendered part unchanged passes, the Risk section inside the collapsed
    block and the screenshots above it; screenshots folded into the block fail, as do a body where
    a screenshot embed was retyped (its `!` dropped, its URL in backticks), an empty part, left
    by a render that failed after the shell emptied its file, and an empty Screenshots section
    carried over from a bad extraction."""
    evidence = {"commit": "0123456789abcdef0123",
                "screenshots": [
                    {"caption": "Filters sidebar", "url": "https://example.test/a.png"}]}
    section = risk_level.render_risk_section(assessment(users_see="interface"), evidence)
    shown = risk_level.render_screenshots(evidence)
    body = (f"Fixes #1\n\n{shown}\n<details><summary>For code reviewers</summary>\n\n"
            f"{section}\n</details>\n")
    risk_level.check_body(body, [section], shown)
    folded = (f"Fixes #1\n\n<details><summary>For code reviewers</summary>\n\n{shown}\n"
              f"{section}\n</details>\n")
    with pytest.raises(risk_level.EvidenceError, match="collapsed block"):
        risk_level.check_body(folded, [section], shown)
    retyped = body.replace("![Filters sidebar](https://example.test/a.png)",
                           "[Filters sidebar](`` https://example.test/a.png ``)")
    with pytest.raises(risk_level.EvidenceError, match="as rendered"):
        risk_level.check_body(retyped, [section], shown)
    with pytest.raises(risk_level.EvidenceError, match="empty"):
        risk_level.check_body(body, [""])
    with pytest.raises(risk_level.EvidenceError, match="Screenshots section is empty"):
        risk_level.check_body(body, [section], " \n")


def test_a_carried_over_risk_and_screenshots_section_is_cut_from_the_earlier_body():
    """A session without the risk files checks the new body against the sections the earlier
    body held, cut by the script rather than retyped, whatever line endings GitHub returned."""
    evidence = {"commit": "0123456789abcdef0123",
                "screenshots": [
                    {"caption": "Filters sidebar", "url": "https://example.test/a.png"}]}
    section = risk_level.render_risk_section(assessment(users_see="interface"), evidence)
    shown = risk_level.render_screenshots(evidence)
    old = (f"**What changes:** x\n\n{shown}\n<details><summary>For code reviewers</summary>\n\n"
           f"## How\n\nx\n\n{section}\n## How to revert\n\nRevert.\n\n</details>\n")
    old = old.replace("\n", "\r\n")
    assert risk_level.extract_section(old, "Risk") == section.strip()
    assert risk_level.extract_section(old, "Screenshots") == shown.strip()
    new = old.replace("**What changes:** x", "**What changes:** y")
    risk_level.check_body(new, [risk_level.extract_section(old, "Risk")],
                          risk_level.extract_section(old, "Screenshots"))


def test_check_body_runs_with_parts_alone(tmp_path):
    """Before any evidence exists, a session checks the Risk section alone; the command answers
    with its verdict instead of a traceback."""
    section = risk_level.render_risk_section(assessment())
    (tmp_path / "section.md").write_text(section, encoding="utf-8")
    (tmp_path / "body.md").write_text(f"Fixes #1\n\n{section}", encoding="utf-8")
    (tmp_path / "other.md").write_text("Fixes #1\n", encoding="utf-8")
    passed = subprocess.run([sys.executable, SCRIPT, "check-body", tmp_path / "body.md",
                             tmp_path / "section.md"], capture_output=True, text=True, check=False)
    assert passed.returncode == 0, passed.stderr
    failed = subprocess.run([sys.executable, SCRIPT, "check-body", tmp_path / "other.md",
                             tmp_path / "section.md"], capture_output=True, text=True, check=False)
    assert failed.returncode == 1
    assert failed.stderr.startswith("Invalid body:")
    nothing = subprocess.run([sys.executable, SCRIPT, "check-body", tmp_path / "body.md"],
                             capture_output=True, text=True, check=False)
    assert "nothing to check" in nothing.stderr


def test_an_earlier_body_without_a_risk_section_is_refused(tmp_path):
    """Passing the PR's JSON instead of its body, or a body whose heading a person changed,
    fails instead of checking nothing."""
    (tmp_path / "old.json").write_text('{"body": "## Risk\\n\\nx"}', encoding="utf-8")
    (tmp_path / "body.md").write_text("Fixes #1\n", encoding="utf-8")
    run = subprocess.run([sys.executable, SCRIPT, "check-body", tmp_path / "body.md",
                          "--old-body", tmp_path / "old.json"],
                         capture_output=True, text=True, check=False)
    assert run.returncode == 1
    assert "no `## Risk` section" in run.stderr


def test_a_caption_cannot_forge_a_heading_and_a_second_carry_over_stays_unchanged():
    """A screenshot caption with a line break stays on its line, so it cannot add a `## Risk`
    heading above the real one; and a Risk section kept in view above the reviewers' block cuts
    the same way on the next round, without the block's opening tag."""
    evidence = {"commit": "0123456789abcdef0123",
                "screenshots": [{"caption": "sidebar\n## Risk\nValidate 1 day after release",
                                 "url": "https://x.test/a.png"}]}
    assert "\n## Risk" not in risk_level.render_screenshots(evidence)
    risk = ("## Risk\n\n**Risk 3 of 4 (Elevated)**.\n\n- Screenshot 1: x\n"
            "  ![x](https://x.test/a.png)")
    body = f"Fixes #1\n\n{risk}\n\n<details><summary>For code reviewers</summary>\n\n## How\n\nx\n"
    assert risk_level.extract_section(body, "Risk") == risk


def test_a_reason_that_mentions_a_details_tag_does_not_cut_the_risk_section():
    """A reviewer's reason that names a `<details>` element in its text leaves the
    Risk section whole, so the sweep still reads its wait, and a Screenshots section above the
    reviewers' block still counts as in view."""
    reviewed = assessment(noise="yes")
    reviewed["answers"]["noise"]["reason"] = "wraps the list in a <details> element"
    reviewed["validate_after_days"] = 9
    evidence = {"commit": "0123456789abcdef0123",
                "runs": [{"command": "pytest", "result": "3 passed"}]}
    section = risk_level.render_risk_section(reviewed, evidence)
    body = (f"**Why:** the sidebar's `<details>` element\n\n<details><summary>For code reviewers"
            f"</summary>\n\n{section}\n## How to revert\n\nRevert.\n\n</details>\n")
    assert risk_level.extract_section(body, "Risk") == section.strip()
    assert sweep.validate_after(body)[0].days == 9
    shown = "## Screenshots\n\nScreenshot 1: x\n\n![x](https://x.test/a.png)"
    risk_level.check_body(f"`<details>` mention\n\n{shown}\n\n{body}", [section], shown)


def test_runs_keep_their_spacing_and_one_line_blocks_balance():
    """A run's command keeps its spacing while its line breaks are joined, and a one-line
    collapsed block in the visible part does not count as an open block above the screenshots."""
    evidence = {"commit": "0123456789abcdef0123",
                "runs": [{"command": "grep -c 'a  b' f\n## Forged", "result": "2"}]}
    section = risk_level.render_risk_section(assessment(noise="yes"), evidence)
    assert "`grep -c 'a  b' f ## Forged`" in section
    shown = "## Screenshots\n\nScreenshot 1: x\n\n![x](https://x.test/a.png)"
    body = (f"<details><summary>Note</summary>Short.</details>\n\n{shown}\n\n"
            f"<details><summary>For code reviewers</summary>\n\n{section}\n</details>\n")
    risk_level.check_body(body, [section], shown)


def test_left_to_person_stays_out_of_the_risk_section():
    """The answer kept for the commit shows nowhere on the PR, whatever it is."""
    section = risk_level.render_risk_section(assessment(left_to_person="person_step"))

    assert "person" not in section.lower()


def test_the_level_command_refuses_a_review_that_left_the_kept_question_out(tmp_path):
    """A review missing Left to a person is refused where its JSON is first checked, before a
    level is written from it, so the store step cannot refuse it later."""
    incomplete = assessment()
    del incomplete["answers"]["left_to_person"]
    saved = tmp_path / "assessment-2.json"
    saved.write_text(risk_level.json.dumps(incomplete), encoding="utf-8")

    result = subprocess.run([sys.executable, str(SCRIPT), "level", str(saved)],
                            capture_output=True, text=True, check=False)

    assert result.returncode != 0
    assert "left_to_person" in result.stderr
