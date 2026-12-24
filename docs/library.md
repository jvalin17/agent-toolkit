# Using the toolkit from another product

The toolkit is a Python package. Install a release and import it, run its commands, or talk to its MCP server. All three read the same skills, roles and host files.

```bash
pip install "git+https://github.com/jvalin17/agent-toolkit@v0.2.0"
```

Python 3.9 or later. Nothing outside the standard library is required. Two extras: `agent-toolkit[signed]` for signed gates (PyJWT) and `agent-toolkit[learn]` for `roles/learn.py` (httpx).

## Three ways in

| Way in | Use it when | Runs in |
|---|---|---|
| `import agent_toolkit` | Your product is Python and wants plain function calls | Your process |
| `agent-toolkit-mcp` | Your product speaks MCP, or is not Python | Its own process |
| `atk`, `agent-toolkit-setup` | A person or a script at a terminal | Its own process |

## The library

```python
import agent_toolkit

found = agent_toolkit.role_context("/path/to/project")
[role["name"] for role in found["roles"]]          # ['frontend', 'backend']
found["context"]                                   # text to put in the model's context

plan = agent_toolkit.build_plan("backend", "bug_fix", ["backend", "qa"])
agent_toolkit.plan_to_text(plan)

agent_toolkit.get_skill("precommit")["stub"]       # the short entry text of a skill
agent_toolkit.get_module("precommit", "verify")    # one module of it, pulled when needed

status = agent_toolkit.gate_status("/path/to/project")
status.commit_ready, status.commit_missing         # (False, ('precommit',))

report = agent_toolkit.doctor("/path/to/project")
report.ok, report.problems, report.text
```

### The public surface

| Name | Gives |
|---|---|
| `__version__`, `API_VERSION` | The release, and the number of the surface below (now `1`) |
| `toolkit_root()` | Folder holding the skills, roles, hooks and host files |
| `list_roles()`, `list_skills()`, `list_agents()` | Catalogs: `{"name", "description"}` |
| `role_context(project_dir, roles=None, max_roles=4)` | Detected roles and the context text for them |
| `get_role(name, depth="compact")` | Text of one role (`compact`, `checks`, `full`) |
| `get_skill(name)`, `get_module(skill, module)` | A skill's entry text and module list; the text of one module |
| `build_plan(primary_role, task_type, active_roles)`, `plan_to_text(plan)` | Ordered steps for a task, and the same as text |
| `select_model(task_type, available=None)` | Model tier for a kind of task |
| `resolve_host(payload=None)`, `bootstrap_text(host_id=None)` | Settings and short rules text for an AI coding tool |
| `gate_status(project_dir)` → `GateStatus` | Whether a commit and a push would pass now, as the commit hook would decide, and what they need. Under signed gates it asks the token verifier. `enforced` is false for a project with no `gates.json`, where the hooks let everything through |
| `doctor(project_dir)` → `DoctorReport` | The `atk doctor` report as data |
| `tool_names()`, `call_tool(tool, /, **arguments)` | The MCP tools, called in process |
| `ToolError` | Raised for an unknown tool, skill, module, role, folder, role depth or kind of task, and for a tool called without an argument it needs |

### What is stable

- The names in `agent_toolkit.__all__`, their signatures and the keys shown above keep their meaning while `API_VERSION` is the same. A breaking change raises `API_VERSION` and the major version. `tests/test_public_api.py` fails when a name or signature changes.
- New names and new keys in returned dicts can arrive in any release.
- Everything else is internal: the modules under `hooks/`, `scripts/`, `roles/` and `gate/`, the layout of the files, and the text of skills and roles. Text is content and changes often; do not parse it.
- Before 1.0, a minor release (0.3.0) may still change the surface. It will say so in its notes and raise `API_VERSION`.

### Limits to know about

- **It shares your process.** The toolkit's own modules find each other by folder, so the first call puts those folders on `sys.path`. Their names are plain (`gate`, `doctor`, `context`, `atk`). If your product has modules with the same names, use the MCP server or the commands instead.
- **The library does not install hooks.** Blocking a commit is done by hooks in the AI coding tool, set up with `install.sh` from a git checkout ([install-and-updates.md](install-and-updates.md)). The library reports gate state; it does not enforce it.
- **`doctor` from the package expects a checkout to hold the hooks.** It reports hooks registered from a git checkout as fine, and does not check that checkout's skill links; run `atk doctor` from the checkout for those.
- **The setup scripts run `python3` from your `PATH`.** `agent-toolkit-setup --gate-mode signed` needs PyJWT in that Python: install the `signed` extra into it.
- **`gate_status` reads, it does not run.** It says whether the gate files for a commit or push are in place. Producing them is the skills' and `finalize_report.py`'s work.

## The MCP server

```bash
agent-toolkit-mcp          # JSON-RPC over stdin and stdout; 15 tools
```

`initialize` reports the release as `serverInfo.version`. The tools are listed in the [README](../README.md#mcp-tools-15).

## The commands

```bash
atk --version
atk --project /path/to/project doctor
atk --project /path/to/project commit -m "message"
agent-toolkit-setup --status
```

## Releases

The release number is in `agent_toolkit/_version.py`. `setup.sh`, the README install lines and the git tag name the same release; tests keep the files in step. To cut one: change the number, change the install lines (README, `setup.sh`, this page), merge, then tag the merge commit `v<number>`.

CI builds the wheel on every pull request, installs it into a clean environment and runs `atk`, `agent-toolkit-setup` and `agent-toolkit-mcp` from an empty folder (the `package` job). The same check runs locally with `pip install build && bash scripts/check-wheel.sh`.
