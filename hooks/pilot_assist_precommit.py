"""What a pilot-assist run adds to precommit and to the review. Reached through pilot_door.py."""

from __future__ import annotations

from pathlib import Path


def reasons(project_dir: Path, tests_passed: bool, ready_so_far: bool) -> tuple:
    """In a pilot-assist run: the requirement comparison, the plan match, the code check, the test check, then the exam.

    The plan match is the scripted review's part that precommit can do: every
    requirement has a slab, every slab names a requirement, and the list is
    as it was frozen.

    The code check is a script over the added lines (common errors and security
    flaws). The app check starts the app when endpoints were added. The test check breaks added lines on purpose and expects the
    project's tests to fail. The exam is optional (the user is asked after the
    requirements). The last three run the project's tests or the app, so each
    comes only when nothing before it blocks. All of it is the same for every
    language.
    """
    from pilot_assist_app_check import checked_at_precommit as app_checked
    from pilot_assist_code_check import checked_at_precommit as code_checked
    from pilot_assist_decisions import precommit_notes as decision_notes
    from pilot_assist_exam import checked_at_precommit
    from pilot_assist_test_check import checked_at_precommit as tests_checked
    from pilot_assist_infra_check import migration_reasons as migrations_checked
    from pilot_assist_learning import precommit_reasons as learning_checked
    from pilot_assist_ui_gate import checked_at_precommit as ui_checked

    from pilot_assist_requirements import checked_at_precommit as requirements_checked
    from pilot_assist_review import checked_at_precommit as plan_checked

    from pilot_assist_roles import remember_inputs

    remember_inputs(project_dir)  # what each role asked for, kept before the review
    blocking, notes = requirements_checked(project_dir, tests_passed)
    plan_blocking, plan_notes = plan_checked(project_dir)
    blocking, notes = blocking + plan_blocking, notes + plan_notes
    code_blocking, code_notes = code_checked(project_dir)
    blocking, notes = blocking + code_blocking, notes + code_notes
    migration_blocking, migration_notes = migrations_checked(project_dir)
    blocking, notes = blocking + migration_blocking, notes + migration_notes
    ui_blocking, ui_notes = ui_checked(project_dir)
    blocking, notes = blocking + ui_blocking, notes + ui_notes
    learn_blocking, learn_notes = learning_checked(project_dir)
    blocking, notes = blocking + learn_blocking, notes + learn_notes
    app_blocking, app_notes = app_checked(project_dir, ready_so_far and tests_passed and not blocking)
    blocking, notes = blocking + app_blocking, notes + app_notes
    test_blocking, test_notes = tests_checked(project_dir, ready_so_far and tests_passed and not blocking)
    blocking, notes = blocking + test_blocking, notes + test_notes
    exam_blocking, exam_notes = checked_at_precommit(project_dir, ready_so_far and tests_passed and not blocking)
    from pilot_assist_state import precommit_notes as step_notes

    return blocking + exam_blocking, notes + exam_notes + decision_notes(project_dir) + step_notes(project_dir)


def reviewer_reasons(project_dir: Path) -> list:
    """The scripted review (requirements, plan and tests matched by code) must be green, and every role heard."""
    from pilot_assist_review import checked_at_reviewer
    from pilot_assist_roles import reviewer_gaps

    return checked_at_reviewer(project_dir) + reviewer_gaps(project_dir)


def put_back_leftovers(project_dir: Path) -> list:
    from pilot_assist_test_check import RESTORED_NOTE, restore_leftover

    return [RESTORED_NOTE] if restore_leftover(project_dir) else []
