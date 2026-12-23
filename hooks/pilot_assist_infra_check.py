#!/usr/bin/env python3
"""Infrastructure, settings and migrations in a /pilot-assist run: what a script can check without running anything real.

The code check looks at code. This looks at the files around it, on the
lines the run added:

- **Any settings file** (Terraform, YAML, ``.env``, JSON, TOML, properties,
  Dockerfile, SQL): a password, key or token written into it.
- **Terraform:** a bucket open to everyone, a database reachable from the
  internet, storage with encryption switched off, a firewall rule that lets
  the whole internet in on a port other than 80 or 443.
- **Dockerfile:** an image with no fixed version (``latest`` or no tag), a
  container that runs as root, a script downloaded and run in one go.
- **Kubernetes and Compose YAML:** a privileged container, one that runs as
  root, the host's network, an image with no fixed version.
- **Migrations:** a change that throws data away (a dropped table or
  column, a truncate, a delete with no condition) blocks unless the user has
  set ``"pilot_assist_destructive_migrations": true`` in gates.json. When
  the project names a command that applies its migrations to a scratch
  database (``"migration_check_command"``), that command is run and must
  succeed; without one, plain ``.sql`` migrations are tried on an empty
  SQLite database and the result is a note, because SQLite does not speak
  every dialect.

Nothing here applies anything to a real system.

Standard library only.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Dict, List, Tuple

Finding = Tuple[str, int, str]

CONFIG_DESTRUCTIVE = "pilot_assist_destructive_migrations"
CONFIG_COMMAND = "migration_check_command"
SETTINGS = (".tf", ".tfvars", ".yaml", ".yml", ".env", ".json", ".toml", ".ini", ".cfg", ".conf", ".properties", ".sql", ".hcl")
NOT_SETTINGS = re.compile(r"(?:^|/)(?:package(?:-lock)?\.json|tsconfig[\w.]*\.json|[\w.-]*lock[\w.-]*|node_modules/)|\.min\.|(?:example|sample|template|dist)\b", re.IGNORECASE)
MIGRATION_PATH = re.compile(r"(?:^|/)(?:migrations?|migrate|versions|changelogs?|flyway|liquibase)/", re.IGNORECASE)
MAX_LISTED = 8

SECRET_NAME = r"(?:password|passwd|pwd|secret|api_?key|access_?key|token|private_?key|client_?secret|auth_?key)"
SECRET = re.compile(
    r"^\s*(?:-\s*)?(?:export\s+|set\s+|ENV\s+|ARG\s+)?[\"']?(?P<name>[\w.\-]*" + SECRET_NAME + r"[\w.\-]*)[\"']?\s*(?::|=|\s)\s*"
    r"[\"']?(?P<value>[^\s\"'#,;]{6,})",
    re.IGNORECASE,
)
NOT_A_SECRET_NAME = re.compile(
    r"(name|names|ref|file|path|url|uri|env|type|key_?id|id|length|ttl|expiry|expiration|timeout|enabled|required|policy|rotation|"
    r"header|field|prefix|suffix|version|arn|mount|volume|provider|algorithm|alg|endpoint|scope|claim)s?$",
    re.IGNORECASE,
)
A_REFERENCE = re.compile(
    r"^(?:\$|<|\{\{|%|!|\[|\(|var\.|local\.|data\.|module\.|aws_|google_|azurerm_|random_|vault|secretsmanager|ssm:|arn:|ENC\[|sops|"
    r"file\(|env\(|os\.|process\.|null|none|true|false|changeme|change-me|todo|xxx+|\*+|your[-_]|example|placeholder|dummy|redacted)",
    re.IGNORECASE,
)

PUBLIC_ACL = re.compile(r"\bacl\s*=\s*\"public-read(?:-write)?\"|\bpublic_access\s*=\s*true|allUsers|AllUsers")
PUBLIC_DATABASE = re.compile(r"\bpublicly_accessible\s*=\s*true|\bpublic_network_access_enabled\s*=\s*true|authorized_networks.*0\.0\.0\.0/0")
NOT_ENCRYPTED = re.compile(r"\b(?:storage_)?encrypted\s*=\s*false|\bencryption\w*\s*=\s*false|\bkms_encrypted\s*=\s*false")
EVERYONE = re.compile(r"\"0\.0\.0\.0/0\"|\"::/0\"")
WEB_PORT = re.compile(r"\b(?:from_port|to_port|port|ports)\s*=\s*\[?\s*\"?(?:80|443)\"?\s*\]?\s*$")
ANY_PORT = re.compile(r"\b(?:from_port|to_port|port|ports)\s*=")
FROM = re.compile(r"^\s*FROM\s+(?:--platform=\S+\s+)?(?P<image>\S+)(?:\s+AS\s+(?P<stage>\S+))?\s*$", re.IGNORECASE)
PIPED_SCRIPT = re.compile(r"\b(?:curl|wget)\b[^|;&]*\|\s*(?:sudo\s+)?(?:sh|bash|zsh|python\d?)\b")
YAML_IMAGE = re.compile(r"^\s*-?\s*image\s*:\s*[\"']?(?P<image>[^\s\"'#]+)")
YAML_FLAWS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"^\s*-?\s*privileged\s*:\s*true\b"), "a privileged container can take over the machine it runs on. Remove it, or grant the one capability that is needed"),
    (re.compile(r"^\s*-?\s*allowPrivilegeEscalation\s*:\s*true\b"), "this lets a process in the container become root. Set it to false"),
    (re.compile(r"^\s*-?\s*runAsUser\s*:\s*0\b|^\s*-?\s*runAsNonRoot\s*:\s*false\b|^\s*-?\s*user\s*:\s*[\"']?(?:root|0)[\"']?\s*$"), "the container runs as root. Run it as a user with no special rights"),
    (re.compile(r"^\s*-?\s*hostNetwork\s*:\s*true\b|^\s*-?\s*network_mode\s*:\s*[\"']?host\b|^\s*-?\s*hostPID\s*:\s*true\b"), "the container shares the host's network or processes. Give it its own"),
]
DESTRUCTIVE = re.compile(
    r"\bDROP\s+(?:TABLE|COLUMN|DATABASE|SCHEMA)\b|\bALTER\s+TABLE\b.*\bDROP\b|\bTRUNCATE\b|\bDELETE\s+FROM\s+[\w.\"`]+\s*;?\s*$|"
    r"\b(?:drop_table|drop_column|remove_column|remove_columns|drop_index|dropTable|dropColumn|removeColumn|DropColumn|DropTable)\s*\(|"
    r"\bop\.drop_(?:table|column)\(|\bmigrations\.(?:RemoveField|DeleteModel)\(|^\s*(?:drop_table|remove_column)\s+:",
    re.IGNORECASE,
)
SQL_COMMENT = re.compile(r"^\s*(?:--|#|//|/\*|\*)")


def kind_of(relative: str) -> str:
    """What kind of settings file this is; "" when the infrastructure check leaves it alone."""
    name = Path(relative).name
    lower = name.lower()
    if any(part.startswith(".") for part in Path(relative).parts[:-1]) and not relative.startswith(".github/"):
        return ""  # a hidden folder
    if lower == "dockerfile" or lower.startswith("dockerfile.") or lower.endswith(".dockerfile"):
        return "docker"
    if lower.startswith(".env") or lower.endswith(".env"):
        return "" if NOT_SETTINGS.search(lower) else "env"
    if NOT_SETTINGS.search(relative) or not lower.endswith(SETTINGS):
        return ""
    if lower.endswith((".tf", ".tfvars", ".hcl")):
        return "terraform"
    if lower.endswith((".yaml", ".yml")):
        return "yaml"
    if lower.endswith(".sql"):
        return "sql"
    return "settings"


def is_migration(relative: str) -> bool:
    return bool(MIGRATION_PATH.search(relative)) or (relative.lower().endswith(".sql") and "seed" not in relative.lower())


def _secret(line: str) -> bool:
    found = SECRET.match(line)
    if not found:
        return False
    name, value = found.group("name"), found.group("value")
    if NOT_A_SECRET_NAME.search(name) or A_REFERENCE.match(value) or len(set(value)) <= 2:
        return False
    if re.fullmatch(r"[A-Za-z_\-./: ]+", value) and re.search(SECRET_NAME, value, re.IGNORECASE):
        return False  # the name of the thing, not the thing
    if re.fullmatch(r"[A-Z][A-Z0-9_]*", value):
        return False  # the name of a variable
    return True


def _untagged(image: str) -> bool:
    if image.lower() in ("scratch",) or image.startswith(("$", "{")):
        return False
    if "@sha256:" in image:
        return False
    last = image.rsplit("/", 1)[-1]
    return ":" not in last or last.endswith(":latest")


def _block_around(lines: List[str], index: int) -> List[str]:
    """The Terraform block this line is in: from the nearest line above that opens a block to the line that closes it."""
    depth, start = 0, 0
    for above in range(index, -1, -1):
        depth += lines[above].count("}") - lines[above].count("{")
        if depth < 0:
            start = above
            break
    depth, end = 0, len(lines) - 1
    for below in range(start, len(lines)):
        depth += lines[below].count("{") - lines[below].count("}")
        if depth <= 0 and below > start:
            end = below
            break
    return lines[start:end + 1]


def findings(relative: str, lines: List[str], added: Dict[int, str]) -> List[Finding]:
    """What is wrong on the added lines of this settings file."""
    kind = kind_of(relative)
    if not kind:
        return []
    found: List[Finding] = []

    def flag(number: int, message: str) -> None:
        if (relative, number, message) not in found:
            found.append((relative, number, message))

    for number, text in sorted(added.items()):
        if SQL_COMMENT.match(text) and kind != "env":
            continue
        if _secret(text):
            flag(number, "a password, key or token is written into this file. Keep it in a secrets store or the environment and refer to it here")
        if kind == "terraform":
            if PUBLIC_ACL.search(text):
                flag(number, "this opens the storage to everyone on the internet. Keep it private and grant access to who needs it")
            if PUBLIC_DATABASE.search(text):
                flag(number, "this makes the database reachable from the internet. Keep it on the private network")
            if NOT_ENCRYPTED.search(text):
                flag(number, "encryption is switched off here, so the data is stored in plain form. Switch it on")
            if EVERYONE.search(text) and 0 < number <= len(lines):
                block = _block_around(lines, number - 1)
                inbound = any(re.search(r"\bingress\b|direction\s*=\s*\"(?:INGRESS|Inbound)\"|source_ranges", one, re.IGNORECASE) for one in block) \
                    or re.search(r"ingress|source_ranges", text)
                ports = [one for one in block if ANY_PORT.search(one)]
                if inbound and not (ports and all(WEB_PORT.search(one) for one in ports)):
                    flag(number, "this lets the whole internet in on a port that is not a web port. Name the addresses that need it")
        elif kind == "docker":
            image = FROM.match(text)
            if image and _untagged(image.group("image")):
                stages = {match.group("stage") for match in (FROM.match(one) for one in lines) if match and match.group("stage")}
                if image.group("image") not in stages:
                    flag(number, "the image has no fixed version, so the build changes without anyone changing it. Name a version")
            if PIPED_SCRIPT.search(text):
                flag(number, "a script is downloaded and run in one go, unseen. Download a fixed version, check it, then run it")
        elif kind == "yaml":
            for pattern, message in YAML_FLAWS:
                if pattern.search(text):
                    flag(number, message)
            image = YAML_IMAGE.match(text)
            if image and _untagged(image.group("image")):
                flag(number, "the image has no fixed version, so what runs changes without anyone changing it. Name a version")
        if PIPED_SCRIPT.search(text) and kind == "yaml":
            flag(number, "a script is downloaded and run in one go, unseen. Download a fixed version, check it, then run it")
    if kind == "docker" and added and len(added) >= len([line for line in lines if line.strip()]) * 0.5:
        # A Dockerfile this run wrote (most of it is new) that never leaves root.
        if any(FROM.match(line) for line in lines) and not any(re.match(r"^\s*USER\s+(?!root\b|0\b)\S+", line, re.IGNORECASE) for line in lines):
            last_from = max(index for index, line in enumerate(lines, start=1) if FROM.match(line))
            flag(last_from, "the container runs as root: the file has no USER line. Add a user with no special rights and switch to it")
    return found


# --- Migrations -----------------------------------------------------------------------------


def destructive(relative: str, added: Dict[int, str]) -> List[Finding]:
    if not is_migration(relative):
        return []
    return [
        (relative, number, f"`{' '.join(text.split())[:80]}` throws data away")
        for number, text in sorted(added.items()) if DESTRUCTIVE.search(text) and not SQL_COMMENT.match(text)
    ]


def try_on_sqlite(project_dir: Path, names: List[str]) -> Tuple[bool, str]:
    """Apply every .sql migration in the folders of these files, in name order, to an empty SQLite database."""
    folders = sorted({str(Path(name).parent) for name in names})
    scripts = sorted(path for folder in folders for path in (Path(project_dir) / folder).glob("*.sql"))
    scripts = [path for path in scripts if not re.search(r"(?:down|rollback|undo)", path.name, re.IGNORECASE)]
    database = sqlite3.connect(":memory:")
    try:
        for path in scripts:
            try:
                database.executescript(path.read_text(encoding="utf-8", errors="replace"))
            except sqlite3.Error as exc:
                return False, f"{path.relative_to(project_dir).as_posix()}: {exc}"
        return True, f"{len(scripts)} files"
    finally:
        database.close()


def migration_reasons(project_dir: Path) -> Tuple[List[str], List[str]]:
    """(what blocks, notes) for the migrations this run added."""
    try:
        from pilot_assist_state import run_is_going

        import pilot_assist_code_check as code_check

        project_dir = Path(project_dir)
        if not run_is_going(project_dir):
            return [], []
        config = code_check._config(project_dir)
        added = {name: lines for name, lines in code_check.added_lines(project_dir).items() if lines and is_migration(name)}
        if not added:
            return [], []
        blocking: List[str] = []
        notes: List[str] = []
        lost = [found for name, lines in sorted(added.items()) for found in destructive(name, lines)]
        if lost and config.get(CONFIG_DESTRUCTIVE) is not True:
            listed = "; ".join(f"{name}:{number} {message}" for name, number, message in lost[:MAX_LISTED])
            blocking.append(f"migration loses data: {len(lost)} changes — {listed}")
        elif lost:
            notes.append(f'MIGRATIONS (non-blocking): {len(lost)} changes throw data away; allowed by "{CONFIG_DESTRUCTIVE}": true in gates.json')
        command = config.get(CONFIG_COMMAND)
        if command:
            from gate.attest import _run_repo_command

            result = _run_repo_command(command, project_dir, CONFIG_COMMAND)
            if result.passed:
                notes.append(f"MIGRATIONS (non-blocking): {result.name} applied the migrations to the scratch database")
            else:
                blocking.append(f"migration does not apply: {result.name} failed — {' '.join(result.detail.split())[:300]}")
        else:
            plain = sorted(name for name in added if name.lower().endswith(".sql"))
            if plain:
                ok, detail = try_on_sqlite(project_dir, plain)
                notes.append(
                    f"MIGRATIONS (non-blocking): applied to an empty SQLite database without error ({detail})" if ok else
                    f"MIGRATIONS (non-blocking): could not be applied to an empty SQLite database ({detail}). SQLite does not speak every "
                    f'dialect, so this blocks nothing: name a command that applies them to a scratch database as "{CONFIG_COMMAND}" in gates.json'
                )
            else:
                notes.append(
                    f"MIGRATIONS (non-blocking): {len(added)} migration files were added and not applied anywhere: "
                    f'name a command that applies them to a scratch database as "{CONFIG_COMMAND}" in gates.json'
                )
        return blocking, notes
    except Exception as exc:  # noqa: BLE001 — a crash must read as "not checked", never as "passed"
        return [
            f"The migration check could not be done ({type(exc).__name__}: {exc}). This is a fault in the toolkit, "
            "not in your work. What to do: stop and tell the user this message."
        ], []
