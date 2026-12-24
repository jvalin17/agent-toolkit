"""What the toolkit's setup asks and says about pilot-assist. Reached through pilot_door.py."""

from __future__ import annotations

PILOT_ASSIST_QUESTIONS = (
    {
        "ask": "When /pilot-assist builds something, should it teach you what it built?",
        "recommended": 1,
        "cases": (
            ("Yes", "learning the code, checking each step",
             "After each part it explains the stack, how data moves, new syntax and patterns, then waits for you. A build takes longer.",
             {"pilot_assist_learning": True}),
            ("No", "code you know well, or leaving it to work alone",
             "It builds without stopping to explain. You read the result at the end.", {"pilot_assist_learning": False}),
        ),
    },
    {
        "ask": "Should each run offer you an exam?",
        "recommended": 1,
        "cases": (
            ("Yes, ask me each time", "work that must not break",
             "A second agent writes tests that the building agent never sees. You choose in each run; when you take it, it costs extra tokens and time.",
             {"pilot_assist_exam": True}),
            ("No, never", "small projects, saving tokens", "Only the tests written while building are run.", {"pilot_assist_exam": False}),
        ),
    },
    {
        "ask": "How many agents may review the work?",
        "recommended": 1,
        "cases": (
            ("Up to 4", "a thorough review", "Security gets an agent of its own, the other roles share the rest.", {"role_agent_cap": 4}),
            ("Up to 2", "saving tokens", "The same roles are covered by fewer agents, so each looks less closely.", {"role_agent_cap": 2}),
        ),
    },
)

QUESTION = {
    "part": "Part 2: pilot-assist (optional)",
    "ask": "Do you want to use pilot-assist?",
    "about": "You type /pilot-assist and a task, and the agent takes it from requirements to a commit: plan, tests, code, checks, review.",
    "recommended": 1,
    "cases": (
        ("Yes", "building whole features",
         "It asks its questions first and shows you the plan. Once you approve, it works on and commits without asking. It asks before a push.",
         {"pilot_assist": True, "then": PILOT_ASSIST_QUESTIONS}),
        ("No", "staying in charge of each step",
         "You use the skills one at a time, such as /requirements or /implementation. Nothing suggests pilot-assist.", {"pilot_assist": False}),
    ),
}


def start_questions() -> tuple:
    return (QUESTION,)


def expectations(config: dict) -> list:
    """What the user will notice, in plain sentences."""
    if config.get("pilot_assist") is False:
        return ["/pilot-assist is off. You use the skills one at a time."]
    says = ["/pilot-assist asks its questions first. Once you approve its plan it works on and commits without asking; it asks before a push."]
    if config.get("pilot_assist_learning", True) is not False:
        says.append("/pilot-assist explains what it built and waits for you after each slab.")
    else:
        says.append("/pilot-assist builds without stopping to explain.")
    if config.get("pilot_assist_exam", True) is not False:
        says.append("Each /pilot-assist run that builds something asks whether you want an exam.")
    return says
