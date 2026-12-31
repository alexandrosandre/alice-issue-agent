#!/usr/bin/env python3
"""Derives a change's risk level from the risk reviewer's answers and renders the PR's
Risk section.

The reviewer answers eight questions, six about what customers could experience, one about the
team's own tooling and one about what the change leaves for a person to do; this script, not the
reviewer, turns the answers into a level and the requirements the PR must show, so the reviewer
never sees what its answers cost (`docs/design.md`, "Risk").

Usage:
  risk_level.py questions                  print the questions and answers for the reviewer
  risk_level.py level ASSESSMENT           print {"level", "title", "requirements"} as JSON
  risk_level.py render ASSESSMENT [--evidence EVIDENCE]
                                           print the PR's Risk section as Markdown
  risk_level.py screenshots EVIDENCE       print the description's Screenshots section, or
                                           nothing without screenshots
  risk_level.py check-body BODY [PART...] [--evidence EVIDENCE | --old-body OLD]
                                           fail unless the PR body holds each rendered part (the
                                           Risk section) unchanged and the Screenshots section in
                                           view, rendered from EVIDENCE, or both sections as the
                                           earlier body OLD holds them, when they are carried over

ASSESSMENT is the reviewer's JSON:
  {
    "answers": {"<question>": {"answer": "<option>" | ["<option>", "<option>", ...],
                               "reason": "<why, citing path:line>"}, ...one per question},
    "riskiest_changes": [{"location": "<path:lines>", "scenario": "<what would break it>"}],
    "residual_risk": "<second pass only>",
    "before_merge": ["<what the PR's reviewer should check, riskiest first>"],
    "after_release": ["<what someone should check once it ships>"],
    "validate_after_days": <second pass only: days production runs it before Alice checks,
                            1-14, or 0 when a check after this release would show nothing>,
    "no_check_reason": "<second pass, with 0 only: why>"
  }
A list answer means the reviewer could not settle between those options; it counts as the
riskiest of them.

EVIDENCE is alice-verify-change's JSON, where `proves` and `requirement` name keys of
REQUIREMENTS:
  {
    "commit": "<sha verified>",
    "runs": [{"command": "...", "result": "...", "proves": ["<requirement>", ...],
              "settles": ["<a pass-2 before_merge item it settles, its text verbatim>"]}],
    "screenshots": [{"caption": "...", "url": "...", "proves": [...], "settles": [...]}],
    "recordings": [{"caption": "...", "url": "...", "proves": [...], "settles": [...]}],
    "preview": "<url>" | null,        (a preview URL shows the `preview` requirement)
    "not_verified": [{"what": "...", "why": "...", "requirement": "<requirement>"}],
                       (`requirement` is left out when the item proves no requirement)
    "not_applicable": [{"requirement": "<requirement>", "why": "..."}],
    "follow_up": "<what Alice still does on this work once production runs the change>",
                       (left out when the change leaves her nothing; with it she checks the
                        change after its release at any level, design D47)
    "follow_up_days": <with follow_up only: the days, 1-14, production runs the change before
                       that step can start; it replaces the reviewer's wait>
  }
"""
import argparse
import json
import sys
from pathlib import Path

LEVELS = ["Low", "Moderate", "Elevated", "High"]

# At High, or below it when the evidence names a follow-up of hers, Alice checks the change in
# production this many days after the release that ships it (design D47), unless the reviewer's
# second pass set another number; the sweep reads the number back from the merged PR's Risk
# section, where the PR's reviewer may have edited it.
DEFAULT_VALIDATE_AFTER_DAYS = 2
MAX_VALIDATE_AFTER_DAYS = 14
VALIDATE_AFTER_LINE = (
    "Validate {days} after release: Alice checks how this change does in production then, and"
    " posts what she finds on its issue."
)
FOLLOW_UP_LINE = " She then carries on with: {follow_up}"
# The reviewer's 0: a check after this release would show nothing, such as a feature behind a
# flag that stays off (the PR that switches it on gets the check).
NO_CHECK_LINE = "Alice does not check this change in production after its release: {reason}"

# What each level requires the PR to show beyond green CI, which GitHub shows. The evidence tags
# each run, screenshot or recording with the requirements it proves, so the Risk section marks
# every requirement as shown or not without anyone ticking it by hand.
REQUIREMENTS = {
    "tests": "run the affected test suites, with a test for the changed logic",
    "reproduction": "reproduce the problem on master",
    "failing_test": "add a test that fails before the fix and passes after",
    "app_flow": (
        "drive the changed flow on the local stack and show it in screenshots or a recording"
    ),
    "end_to_end": (
        "run the end-to-end flows on the local stack, before and after, on real read-only data"
    ),
    "tool_run": (
        "run the changed tool, script, CI job or skill the way the team runs it, before and after,"
        " and show its output; for a skill or rule, a fresh agent following it on a real case"
    ),
    "callers": (
        "run it for each kind of caller it reaches (each operating system and shell, setup"
        " script, CI job, skill or session that invokes it), or name the ones not run"
    ),
    "rollout": (
        "name each environment the change reaches and how (merge, a pipeline, an update by"
        " hand, a dependency bot), and check what that step will apply: the final head, the patch"
        " as posted, a change already prepared, the first run to watch"
    ),
    "deployed_setup": (
        "confirm, read-only, that production provides what the change newly needs from where it"
        " runs (a permission, a runtime or library version, the environments a template reaches)"
    ),
    "independent_check": "have a second agent repeat the check without the author's reasoning",
    "feature_flag": "put the change behind a feature flag, where its area has them",
    "preview": (
        "request a preview, so a person can try the change; the PR's preview comment says whether"
        " it deployed"
    ),
}
# The independent check starts at Moderate: it takes minutes and has changed PRs before hand-over
# (design D34).
LEVEL_REQUIREMENTS = {
    "Low": [],
    "Moderate": ["tests", "reproduction", "failing_test", "independent_check"],
    "Elevated": ["tests", "reproduction", "failing_test", "app_flow", "independent_check",
                 "preview"],
    "High": ["tests", "reproduction", "failing_test", "app_flow", "end_to_end",
             "deployed_setup", "independent_check", "feature_flag", "preview"],
}

# What a change to the team's own tooling must show at the level its Team tooling answer reaches.
# The team's risk is not the customers': a tooling change is checked by running the tool where the
# team runs it, not by screenshots, previews or feature flags. A PR shows the requirements of both
# lists at the levels their questions reach.
TEAM_LEVEL_REQUIREMENTS = {
    "Low": [],
    "Moderate": ["tests", "reproduction", "failing_test", "tool_run", "independent_check"],
    "Elevated": ["tests", "reproduction", "failing_test", "tool_run", "callers",
                 "independent_check"],
    "High": ["tests", "reproduction", "failing_test", "tool_run", "callers", "rollout",
             "deployed_setup", "independent_check"],
}
TEAM_QUESTION = "team_tooling"

# Each question's options in order of risk, with the wording the reviewer sees, the level the
# option reaches, and the short label the PR's Risk section shows. The first six questions are
# about the customers using the product; Team tooling is about the teammates and coding agents
# who run or rely on the team's own tools; Left to a person reaches no level and stays out of the
# Risk section, and is kept with the other answers for the commit they judged
# (`evidence.py answers`). TODO: word the options for your product.
KEPT_QUESTION = "left_to_person"
QUESTIONS = {
    "users_see": {
        "title": "What users see",
        "question": "What does the change alter in what customers see or get?",
        "options": {
            "nothing": (
                "nothing changes (comments, docs, tests, refactors that keep behavior, the team's "
                "own tooling)",
                "Low",
                "nothing changes",
            ),
            "text": (
                "only text that is not a control (copy, labels, messages)", "Low", "text only"
            ),
            "indirect": (
                "behavior that customers do not see directly (a backend path, a job's internals)",
                "Moderate",
                "behavior customers do not see directly",
            ),
            "interface": ("interface behavior: a control, a layout, an interaction", "Elevated",
                          "interface behavior"),
            "data": (
                "the data we show customers: numbers, reports, alerts, records, generated answers",
                "High",
                "the data we show customers",
            ),
        },
    },
    "production_data": {
        "title": "Production data",
        "question": (
            "What does the change alter in how production data is read or written? A change "
            "that keeps the same reads and writes answers none; one that does several of these "
            "answers the last of them in this list."
        ),
        "options": {
            "none": ("none", "Low", "none"),
            "read": ("it reads production data it did not read before, or reads it differently",
                     "High", "reads production data"),
            "written": (
                "it writes production data (a database, the warehouse, object storage, sent "
                "email) or writes it differently",
                "High",
                "writes production data",
            ),
            "schema": ("it changes a schema or needs a migration", "High",
                       "changes a schema"),
        },
    },
    "undo": {
        "title": "Undo",
        "question": "If this change is reverted after release, what remains?",
        "options": {
            "revert_restores": ("a revert restores everything", "Low",
                                "a revert restores everything"),
            "leaves_behind": (
                "something stays behind: written data, sent email, a released client library, "
                "a changed external contract",
                "High",
                "something stays behind",
            ),
        },
    },
    "reach": {
        "title": "Reach",
        "question": (
            "Whose stored or computed results does the change alter (configuration, incoming "
            "data, reports, notifications, alerts, generated answers)? A change only to how the "
            "web app looks or is operated, or only to development tooling, answers none."
        ),
        "options": {
            "none": ("no customer account's results change", "Low", "no account"),
            "one_account": ("one customer account", "Moderate", "one account"),
            "some_accounts": ("some customer accounts", "High", "some accounts"),
            "all_accounts": ("all customer accounts, or every account using one integration",
                             "High", "all accounts"),
        },
    },
    "noise": {
        "title": "Noise",
        "question": (
            "Does the change alter what customers are told or alerted about: notification "
            "content or timing, alert trigger conditions, emails, alarms? When it changes both "
            "what they see in the product and a notification they are sent, answer `sent`."
        ),
        "options": {
            "no": ("no", "Low", "no"),
            "yes": ("yes, what they are told or shown in the product (an alert's trigger "
                    "conditions, an alarm, wording)", "High", "changes what customers are told"),
            "sent": ("yes, a notification they are sent: an email, a scheduled report, a chat "
                     "message, its content or its timing", "High",
                     "changes a notification customers are sent"),
        },
    },
    "sensitive_ground": {
        "title": "Sensitive ground",
        "question": (
            "Which sensitive area does the change touch, if any? When it touches several, name "
            "the first of them in this list."
        ),
        "options": {
            "none": ("none", "Low", "none"),
            "authentication": ("authentication", "High", "authentication"),
            "billing": ("billing", "High", "billing"),
            "data_isolation": ("data isolation between customer accounts", "High",
                               "data isolation"),
            "ingestion": ("the ingestion pipeline, where a bug loses incoming data", "High",
                          "ingestion"),
            "public_clients": ("the public client libraries and APIs", "High",
                               "the public clients"),
        },
    },
    TEAM_QUESTION: {
        "title": "Team tooling",
        "question": (
            "What does the change alter in the tools the team works with (CI, deploys and "
            "infrastructure code, release scripts, the local stack, coding agents' skills and "
            "AGENTS.md rules, Alice's own pipeline, scripts a teammate runs), and what would "
            "break for the team if it were wrong? Answer for the tooling the change alters "
            "itself: a test or check updated along with the product change it tests belongs to "
            "that change. Prompts and context the product itself runs on are the product, not "
            "team tooling."
        ),
        "options": {
            "none": ("no team tooling changes, or only its wording", "Low", "none"),
            "own_workflow": (
                "a tool, script or skill one teammate runs by hand or rarely, where a mistake "
                "costs them a retry",
                "Moderate",
                "one teammate's workflow",
            ),
            "shared_workflow": (
                "something every teammate's or agent session's daily work goes through, where a "
                "mistake blocks or misleads the team until it is reverted (worktree and "
                "local-stack setup, a CI check on every PR, the review and merge skills, an "
                "AGENTS.md rule, Alice's own pipeline)",
                "Elevated",
                "the team's daily workflow",
            ),
            "delivery": (
                "the path that ships or protects production, where a mistake blocks releases or "
                "slows the response to an incident (deploy templates and pipelines, "
                "infrastructure shared with production, release scripts, alarms and paging)",
                "High",
                "the delivery path",
            ),
        },
    },
    KEPT_QUESTION: {
        "title": "Left to a person",
        "question": (
            "For the change to be complete and working once it is merged and released the normal "
            "way, must a person still do something the diff does not carry?"
        ),
        "options": {
            "nothing": ("nothing: merging and the normal release are enough", "Low", "nothing"),
            "person_step": (
                "a person must act: apply a change the diff could not carry (a CI workflow "
                "file, which the author may not push), run a production step (a DDL, a setting "
                "or config write, a manual deploy or infrastructure run), or finish a part of "
                "what the issue asks that the diff leaves out",
                "Low",
                "a person must act",
            ),
        },
    },
}


class AssessmentError(ValueError):
    """The reviewer's JSON does not follow the contract."""


class EvidenceError(ValueError):
    """The verification evidence does not follow the contract; the session that wrote it fixes
    it, not the reviewer."""


def candidate_options(question_key, answer):
    """Returns the options an answer names: one when settled, two or more when unsettled."""
    options = QUESTIONS[question_key]["options"]
    candidates = answer if isinstance(answer, list) else [answer]
    if isinstance(answer, list) and len(set(answer)) < 2:
        raise AssessmentError(
            f"{question_key}: an unsettled answer lists at least two different options"
        )
    for option in candidates:
        if option not in options:
            raise AssessmentError(
                f"{question_key}: {option!r} is not one of {', '.join(options)}"
            )
    return candidates


def option_level(question_key, option):
    """Returns the level one option of one question reaches."""
    return QUESTIONS[question_key]["options"][option][1]


def riskiest_option(question_key, answer):
    """Returns the option an answer counts as: the riskiest one it names, the later in the
    question's order among options at the same level."""
    order = list(QUESTIONS[question_key]["options"])
    return max(
        candidate_options(question_key, answer),
        key=lambda option: (LEVELS.index(option_level(question_key, option)), order.index(option)),
    )


def is_text(value):
    """Whether a value is non-blank text."""
    return isinstance(value, str) and bool(value.strip())


def one_line(text):
    """The text on one line: a line break inside a list item would start a new item, a forged
    one, in the PR's Risk section."""
    return " ".join(text.split())


def validate_assessment(assessment):
    """Fails loudly on a missing question, an unknown option or a missing reason."""
    answers = assessment.get("answers")
    if not isinstance(answers, dict):
        raise AssessmentError("the assessment has no 'answers' object")
    missing = [key for key in QUESTIONS if key not in answers]
    unknown = [key for key in answers if key not in QUESTIONS]
    if missing or unknown:
        raise AssessmentError(f"answers missing: {missing}; unknown questions: {unknown}")
    for key, entry in answers.items():
        if not is_text(entry.get("reason")):
            raise AssessmentError(f"{key}: every answer gives its reason")
        candidate_options(key, entry.get("answer"))
    days = assessment.get("validate_after_days")
    # bool is an int to isinstance, and `true` would render as "True days".
    if days is not None and (not isinstance(days, int) or isinstance(days, bool)
                             or not 0 <= days <= MAX_VALIDATE_AFTER_DAYS):
        raise AssessmentError(
            f"validate_after_days: a whole number of days from 0 to {MAX_VALIDATE_AFTER_DAYS}")
    if (days == 0) != is_text(assessment.get("no_check_reason")):
        raise AssessmentError(
            "validate_after_days: 0 needs no_check_reason saying why, and only 0 takes one")


def derive_level(assessment):
    """Returns the level and the questions that set it: the highest level any answer reaches."""
    validate_assessment(assessment)
    reached = {
        key: option_level(key, riskiest_option(key, entry["answer"]))
        for key, entry in assessment["answers"].items()
    }
    level = max(reached.values(), key=LEVELS.index)
    set_by = [key for key in QUESTIONS if key != KEPT_QUESTION and reached[key] == level]
    return level, set_by


def required(assessment):
    """Returns what the PR must show: the customer requirements at the level the six customer
    questions reach, joined with the team requirements at the level Team tooling reaches, in the
    order REQUIREMENTS lists them."""
    validate_assessment(assessment)
    reached = {key: option_level(key, riskiest_option(key, entry["answer"]))
               for key, entry in assessment["answers"].items()}
    customer_level = max((level for key, level in reached.items() if key != TEAM_QUESTION),
                         key=LEVELS.index)
    names = (set(LEVEL_REQUIREMENTS[customer_level])
             | set(TEAM_LEVEL_REQUIREMENTS[reached[TEAM_QUESTION]]))
    return [name for name in REQUIREMENTS if name in names]


def describe_answer(question_key, answer):
    """Renders an answer as its short label; an unsettled one names every option left and the
    one it counts as."""
    options = QUESTIONS[question_key]["options"]
    if not isinstance(answer, list):
        return options[answer][2]
    named = " or ".join(options[option][2] for option in answer)
    return f"{named}, counted as {options[riskiest_option(question_key, answer)][2]}"


def render_questions():
    """Returns the reviewer's questions and options, without the levels they reach."""
    lines = []
    for number, (key, question) in enumerate(QUESTIONS.items(), start=1):
        lines.append(f"{number}. `{key}` ({question['title']}): {question['question']}")
        for option, (wording, _level, _label) in question["options"].items():
            lines.append(f"   - `{option}`: {wording}")
    return "\n".join(lines)


def evidence_items(evidence):
    """Returns the evidence's runs, screenshots and recordings in the order the PR numbers them,
    each as (name, item), e.g. ("run 2", {...})."""
    items = []
    for kind, key in (("run", "runs"), ("screenshot", "screenshots"), ("recording", "recordings")):
        items += [(f"{kind} {number}", item)
                  for number, item in enumerate(evidence.get(key, []), start=1)]
    return items


def validate_evidence(evidence):
    """Fails loudly on a requirement name the level table does not know, a not-verified or
    not-applicable entry without a reason, and a not-applicable entry without a requirement."""
    named = [requirement for _name, item in evidence_items(evidence)
             for requirement in item.get("proves", [])]
    for key in ("not_verified", "not_applicable"):
        for item in evidence.get(key, []):
            if not is_text(item.get("why")):
                raise EvidenceError(f"every {key} entry gives its reason: {item}")
            if key == "not_verified" and not is_text(item.get("what")):
                raise EvidenceError(f"every not_verified entry says what: {item}")
            if key == "not_applicable" or "requirement" in item:
                named.append(item.get("requirement"))
    unknown = sorted(str(name) for name in set(named) - set(REQUIREMENTS))
    if unknown:
        raise EvidenceError(f"evidence names unknown requirements: {unknown}")
    if evidence.get("follow_up") is not None and not is_text(evidence["follow_up"]):
        raise EvidenceError("follow_up says in words what Alice does after the release")
    days = evidence.get("follow_up_days")
    if days is not None and (not evidence.get("follow_up") or not isinstance(days, int)
                             or isinstance(days, bool)
                             or not 1 <= days <= MAX_VALIDATE_AFTER_DAYS):
        raise EvidenceError("follow_up_days: a whole number of days from 1 to"
                            f" {MAX_VALIDATE_AFTER_DAYS}, beside a follow_up")


def render_requirements(requirements, evidence):
    """Marks each requirement: not done whenever something it needs was not verified, even
    beside a run that shows part of it; else shown, not applicable or unproven."""
    if not requirements:
        return ["At this risk, the PR must show green CI only."]
    lines = ["At this risk, the PR must:", ""]
    evidence = evidence or {}
    items = evidence_items(evidence)
    for requirement in requirements:
        text = REQUIREMENTS[requirement]
        proofs = [name for name, item in items if requirement in item.get("proves", [])]
        if requirement == "preview" and evidence.get("preview"):
            proofs.append("preview")
        reasons = {key: [one_line(item["why"]) for item in evidence.get(key, [])
                         if item.get("requirement") == requirement]
                   for key in ("not_verified", "not_applicable")}
        if reasons["not_verified"]:
            shown = f" (partly shown in {', '.join(proofs)})" if proofs else ""
            lines.append(f"- ❌ {text}: not done, {'; '.join(reasons['not_verified'])}{shown}")
        elif proofs:
            lines.append(f"- ✅ {text} ({', '.join(proofs)})")
        elif reasons["not_applicable"]:
            lines.append(f"- ➖ {text}: not applicable, {'; '.join(reasons['not_applicable'])}")
        else:
            lines.append(f"- ❌ {text}: no evidence")
    return lines


def render_verification(evidence):
    """Renders what was verified, at which commit, and what was not, numbered as the
    requirements cite it."""
    if evidence is None:
        return ["### What was verified", "", "Nothing yet."]
    lines = [f"### What was verified (commit {evidence['commit'][:12]})", ""]
    items = evidence_items(evidence)
    # Joining the lines keeps a run from starting a heading or list item; its spacing stays, so
    # a reviewer can copy the command as it ran.
    runs = [f"- {name.capitalize()}: `{' '.join(item['command'].splitlines())}`: "
            f"{' '.join(item['result'].splitlines())}"
            for name, item in items if name.startswith("run")]
    # A person looks at what was shown; the runs stay one click away for the marks citing them.
    if runs:
        lines += ["<details><summary>Runs</summary>", ""] + runs + ["", "</details>", ""]
    for name, item in items:
        if name.startswith("run"):
            continue
        if name.startswith("screenshot"):
            caption = one_line(item["caption"])
            lines.append(f"- {name.capitalize()}: {caption} (shown under Screenshots)")
        else:
            lines.append(f"- {name.capitalize()}: [{one_line(item['caption'])}]({item['url']})")
    if evidence.get("preview"):
        lines.append(f"- Preview: {evidence['preview']}")
    not_verified = evidence.get("not_verified", [])
    if not_verified:
        lines += ["", "**Not verified**", ""]
        lines += [f"- {one_line(item['what'])}: {one_line(item['why'])}"
                  for item in not_verified]
    return lines


def render_screenshots(evidence):
    """Renders the screenshots for the description's visible part, numbered as the Risk section
    cites them, since reviewers see screenshots without clicking (design D30) while the Risk
    section sits in the code reviewers' collapsed block; empty without screenshots."""
    validate_evidence(evidence)
    shots = [(name, item) for name, item in evidence_items(evidence)
             if name.startswith("screenshot")]
    if not shots:
        return ""
    lines = ["## Screenshots", ""]
    for name, item in shots:
        caption = one_line(item["caption"])
        lines += [f"{name.capitalize()}: {caption}", "", f"![{caption}]({item['url']})", ""]
    return "\n".join(lines)


def risk_title(level):
    """The level as the PR names it, e.g. "Risk 4 of 4 (High)"."""
    return f"Risk {LEVELS.index(level) + 1} of {len(LEVELS)} ({level})"


def render_risk_section(assessment, evidence=None):
    """Renders the PR's Risk section from the reviewer's answers and the verification evidence."""
    level, set_by = derive_level(assessment)
    if evidence:
        validate_evidence(evidence)
    # At Low every question is at Low, so naming them all says nothing.
    set_by_text = ("" if level == LEVELS[0] else
                   ", set by " + ", ".join(QUESTIONS[key]["title"] for key in set_by))
    lines = ["## Risk", "", f"**{risk_title(level)}**{set_by_text}.", ""]
    lines += render_requirements(required(assessment), evidence)
    # An answer at its question's lowest-risk option tells the reader nothing, so it is left out.
    for key, question in QUESTIONS.items():
        if key == KEPT_QUESTION:
            continue
        entry = assessment["answers"][key]
        if entry["answer"] == next(iter(question["options"])):
            continue
        answer = describe_answer(key, entry["answer"])
        lines += ["", f"### {question['title']}", "",
                  f"{answer[0].upper()}{answer[1:]}. {one_line(entry['reason'])}"]
    # The riskiest changes stay out of the PR: they steer the verification; a reviewer skips them.
    lines += [""] + render_verification(evidence)
    if assessment.get("residual_risk"):
        lines += ["", "### Residual risk", "", one_line(assessment["residual_risk"])]
    before_merge = assessment.get("before_merge", [])
    # A tag names its item's text, not its place, so a rewritten list leaves a stale tag
    # ticking nothing instead of whatever item took its place; Alice tags again from the new list.
    settled = {}
    for name, item in evidence_items(evidence or {}):
        texts = item.get("settles", [])
        if not isinstance(texts, list) or not all(isinstance(text, str) for text in texts):
            raise EvidenceError(f"{name} settles a list of item texts, not {texts!r}")
        for text in texts:
            settled.setdefault(one_line(text), []).append(name)
    if before_merge:
        lines += ["", "### Before merging", ""]
        lines += [f"- [x] {one_line(item)} ({', '.join(settled[one_line(item)])})"
                  if one_line(item) in settled else f"- [ ] {one_line(item)}"
                  for item in before_merge]
    # Pass 1 leaves the pass-2 fields out or null.
    after_release = assessment.get("after_release") or []
    # Her own follow-up needs production whatever the level, and she knows when it can start:
    # the reviewer, who judges only what the change does, sets the wait when she named none.
    follow_up = (evidence or {}).get("follow_up")
    if level == "High" or follow_up:
        days = (evidence or {}).get("follow_up_days") or assessment.get("validate_after_days")
        if days == 0 and not follow_up:
            when = NO_CHECK_LINE.format(reason=one_line(assessment["no_check_reason"]))
        else:
            days = days or DEFAULT_VALIDATE_AFTER_DAYS
            when = VALIDATE_AFTER_LINE.format(days=f"{days} day{'s' if days != 1 else ''}")
            if follow_up:
                when += FOLLOW_UP_LINE.format(follow_up=one_line(follow_up))
        lines += ["", "### After release", "", when]
        if after_release:
            lines.append("")
    elif after_release:
        lines += ["", "### After release", ""]
    lines += [f"- [ ] {one_line(item)}" for item in after_release]
    return "\n".join(lines) + "\n"


def open_blocks(lines):
    """Returns how many collapsed blocks the lines open but do not close. Only lines that start
    with a tag count, as the renderer and the description write them, and both tags on such a
    line count, so a one-line block balances and a reason or a command that mentions `<details>`
    in its text changes nothing."""
    tag_lines = [line.strip() for line in lines
                 if line.strip().startswith(("<details", "</details>"))]
    return (sum(line.count("<details") for line in tag_lines)
            - sum(line.count("</details>") for line in tag_lines))


def extract_section(body, title):
    """Returns a body's `## <title>` section up to the next level-two heading, or "" without
    one; for Screenshots, also up to the code reviewers' collapsed block, and never past the
    closing tag of a block the section did not open."""
    lines = body.replace("\r\n", "\n").split("\n")
    start = next((index for index, line in enumerate(lines)
                  if line.strip() == f"## {title}"), None)
    if start is None:
        return ""
    end = len(lines)
    for index in range(start + 1, len(lines)):
        line = lines[index]
        if line.startswith("## ") or (title == "Screenshots" and line.startswith("<details")):
            end = index
            break
    section = lines[start:end]
    # Drop a closing tag of a block the section sits in, or the opener of a block that follows.
    while section and open_blocks(section) != 0:
        section.pop()
    return "\n".join(section).strip()


def check_body(body, parts, shown=None):
    """Fails loudly when the PR body does not hold each rendered part verbatim, a part is
    empty, or the rendered Screenshots section (`shown`) sits inside a collapsed block: a part
    retyped into the body has dropped the `!` of its screenshot embeds and wrapped their URLs in
    backticks, which shows the reviewer broken images, and an empty part is a render that failed
    after the shell emptied its file. Line endings are compared as `\n`,
    since a body edited on GitHub comes back with `\r\n`."""
    body = body.replace("\r\n", "\n")
    parts = [part.replace("\r\n", "\n") for part in parts]
    shown = shown.replace("\r\n", "\n") if shown is not None else None
    for part in parts:
        if not part.strip():
            raise EvidenceError("a rendered part is empty: render it again")
        if part.strip() not in body:
            raise EvidenceError("the PR body does not hold a rendered part as rendered: insert"
                                " the file's text unchanged instead of retyping it")
    if shown is None:
        return
    if not shown.strip() or shown.strip() == "## Screenshots":
        raise EvidenceError("the Screenshots section is empty: extract or render it again")
    if shown.strip() not in body:
        raise EvidenceError("the PR body does not hold the Screenshots section as rendered")
    before = body[:body.index(shown.strip())].split("\n")
    if open_blocks(before) > 0:
        raise EvidenceError("the section holding the screenshots sits inside a collapsed block:"
                            " move it above the code reviewers' block, where reviewers see it"
                            " without clicking")


def main():
    """Runs the command-line interface."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("questions", help="print the reviewer's questions")
    level_parser = commands.add_parser("level", help="print the level as JSON")
    level_parser.add_argument("assessment")
    render_parser = commands.add_parser("render", help="print the PR's Risk section")
    render_parser.add_argument("assessment")
    render_parser.add_argument("--evidence")
    screenshots_parser = commands.add_parser("screenshots",
                                             help="print the description's Screenshots section")
    screenshots_parser.add_argument("evidence")
    check_parser = commands.add_parser("check-body",
                                       help="check the PR body holds the rendered parts verbatim")
    check_parser.add_argument("body")
    check_parser.add_argument("parts", nargs="*")
    shown_source = check_parser.add_mutually_exclusive_group()
    shown_source.add_argument("--evidence")
    shown_source.add_argument("--old-body",
                              help="the earlier PR body whose Risk and Screenshots carry over")
    arguments = parser.parse_args()

    if arguments.command == "questions":
        print(render_questions())
        return
    if arguments.command == "check-body":
        try:
            if not arguments.parts and not arguments.old_body:
                raise EvidenceError("name the rendered Risk section, or the earlier body with"
                                    " --old-body: there is nothing to check")
            parts = [Path(part).read_text(encoding="utf-8") for part in arguments.parts]
            shown = None
            if arguments.evidence:
                shown = render_screenshots(
                    json.loads(Path(arguments.evidence).read_text(encoding="utf-8"))) or None
            elif arguments.old_body:
                old = Path(arguments.old_body).read_text(encoding="utf-8")
                risk = extract_section(old, "Risk")
                if not risk:
                    raise EvidenceError("the earlier body has no `## Risk` section to carry over:"
                                        " pass the body text itself, not the JSON")
                parts.append(risk)
                shown = extract_section(old, "Screenshots") or None
            check_body(Path(arguments.body).read_text(encoding="utf-8"), parts, shown)
        except EvidenceError as error:
            sys.exit(f"Invalid body: {error}")
        return
    if arguments.command == "screenshots":
        try:
            sys.stdout.write(render_screenshots(
                json.loads(Path(arguments.evidence).read_text(encoding="utf-8"))))
        except EvidenceError as error:
            sys.exit(f"Invalid evidence: {error}")
        return
    assessment = json.loads(Path(arguments.assessment).read_text(encoding="utf-8"))
    try:
        if arguments.command == "level":
            level = derive_level(assessment)[0]
            print(json.dumps({"level": level, "title": risk_title(level),
                              "requirements": required(assessment)}))
            return
        evidence = (json.loads(Path(arguments.evidence).read_text(encoding="utf-8"))
                    if arguments.evidence else None)
        sys.stdout.write(render_risk_section(assessment, evidence))
    except AssessmentError as error:
        sys.exit(f"Invalid assessment: {error}")
    except EvidenceError as error:
        sys.exit(f"Invalid evidence: {error}")


if __name__ == "__main__":
    main()
