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
  succeed (it does not get the user's own database address; the scratch
  database is named in ``"migration_check_env"``); without one, plain ``.sql`` migrations are tried on an empty
  SQLite database and the result is a note, because SQLite does not speak
  every dialect.

Nothing here applies anything to a real system.

Standard library only.
"""

from __future__ import annotations

import bisect
import re
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional, Tuple

Finding = Tuple[str, int, str]

CONFIG_DESTRUCTIVE = "pilot_assist_destructive_migrations"
CONFIG_COMMAND = "migration_check_command"
CONFIG_ENV = "migration_check_env"
COMMAND_SECONDS = 660  # the command itself is given ten minutes
MAX_MIGRATION_BYTES = 50_000_000
SETTINGS = (".tf", ".tfvars", ".yaml", ".yml", ".env", ".json", ".toml", ".ini", ".cfg", ".conf", ".properties", ".sql", ".hcl")
# Lock files, build output of package managers and examples: nobody wrote these lines for this project.
NOT_SETTINGS = re.compile(
    r"(?:^|/)(?:package(?:-lock)?\.json|tsconfig[\w.]*\.json|node_modules/)|(?:^|[/.\-_])lock(?:\.(?:json|ya?ml|hcl|toml))?$|\.lock$|\.min\.|"
    r"(?:example|sample)\b",
    re.IGNORECASE,
)
# Hidden folders that hold a tool's own state, not the project's settings.
TOOL_STATE = frozenset({
    ".git", ".terraform", ".venv", ".idea", ".vscode", ".cache", ".scratch", ".session", ".gates", ".claude", ".next", ".nuxt", ".tox",
    ".mypy_cache", ".pytest_cache", ".gradle", ".serverless", ".aws-sam", ".agent-toolkit",
})
MIGRATION_PATH = re.compile(r"(?:^|/)(?:migrations?|migrate|changelogs?|flyway|liquibase|alembic)/", re.IGNORECASE)
# A .sql file outside those folders is a migration only when its name says so: 003_refunds.sql, V7__refunds.sql, reseed_migration.sql.
MIGRATION_NAME = re.compile(r"(?:^|/)(?:[VUR]\d+(?:[._]\d+)*__[^/]*|\d{3,}[_-][^/]*|[^/]*migrat[^/]*)\.sql$", re.IGNORECASE)
NOT_A_MIGRATION = re.compile(r"(?:^|/)(?:tests?|spec|fixtures?|testdata|queries|seeds?)/|(?:^|/)seeds?\.\w+$", re.IGNORECASE)
# Settings kept for the tests. A folder called test further down is often an environment (environments/test, overlays/test).
IS_TEST_DATA = re.compile(r"(?:^|/)(?:tests|__tests__|specs?|e2e|testdata|fixtures?)/|^test/|(?:^|/)src/test/|(?:_test|_spec|\.test|\.spec)\.\w+$", re.IGNORECASE)
# The way back of a migration: its own file (001_x.down.sql, U1__x.sql), or a part of the file (def downgrade, exports.down).
# Only as the last word of the name: 005_drop_down_options.sql drops something, and so does 006_drop_down.sql.
DOWN_FILE = re.compile(r"(?:^|\.)(?:down|downgrade|rollback|undo)\.\w+$|^U\d+(?:[._]\d+)*__", re.IGNORECASE)
# 001_x_down.sql: no tool that only applies files knows this as a way back, so it counts as one only beside the migration it undoes.
DOWN_ENDING = re.compile(r"(?<!drop)[_\-](?:down|downgrade|rollback|undo)(?=\.\w+$)", re.IGNORECASE)
_PART = (
    r"^\s*(?:def\s+(?:self\.)?(?:%(words)s)\b|async\s+def\s+(?:%(words)s)\b|(?:module\.)?exports\.%(word)s\b|"
    r"(?:(?:export|default|public|protected|private|static|override|async|const|let|var)\s+)*(?:(?:function|void)\s+)?%(word)s\s*(?:\(|:|=)|"
    r"\w+\.%(word)s\s*(?:do\b|\{)|--\s*(?:\+goose\s+|\+migrate\s+|migrate:)%(word)s\b)"
)
DOWN_STARTS = re.compile(_PART % {"words": "downgrade|down", "word": "[dD]own"})
UP_STARTS = re.compile(_PART % {"words": "upgrade|up|change", "word": "[uU]p"})
DOWN_IS_A_MARKER = re.compile(r"^\s*--")
REVERSE_SQL = re.compile(r"\breverse_sql\s*=")  # Django: the SQL that undoes the step
MAX_LISTED = 8
MAX_LINE_CHARS = 2000

SECRET_NAME = r"(?:password|passwd|pwd|secret|api[-_]?key|access[-_]?key|token|private[-_]?key|client[-_]?secret|auth[-_]?key)"
SECRET = re.compile(
    # At the start of the line, or after the { , ; that starts another pair on the same line.
    r"(?:^\s*(?:-\s*)?(?:export\s+|set\s+|ENV\s+|ARG\s+)?|[{,;]\s*)[\"']?(?P<name>[\w.\-]*" + SECRET_NAME + r"[\w.\-]*)[\"']?\s*(?::|=|\s)\s*"
    r"[\"']?(?P<value>[^\s\"'#,;}]{6,})",
    re.IGNORECASE,
)
NOT_A_SECRET_NAME = re.compile(
    r"(name|names|ref|file|path|url|uri|env|type|key_?id|id|length|ttl|expiry|expiration|timeout|enabled|required|policy|rotation|"
    r"header|field|prefix|suffix|version|arn|mount|volume|provider|algorithm|alg|endpoint|scope|claim|hasher|hash|lifetime|seconds|"
    r"minutes|hours|days|izer|pattern|template|reviewer|scanning|string)s?$",
    re.IGNORECASE,
)
A_REFERENCE = re.compile(
    r"^(?:\$|<|\{|%|!|\[|\(|var\.|local\.|data\.|module\.|aws_|google_|azurerm_|random_|vault|secretsmanager|ssm:|arn:|ENC\[|sops|"
    r"[a-z_][a-z0-9_]*\(|env\(|os\.|process\.|null|none|true|false|changeme|change-me|todo|xxx+|\*+|your[-_]|example|placeholder|dummy|redacted)",
    re.IGNORECASE,
)
# What a local database or a CI service is started with: no secret to anyone.
A_DEFAULT = frozenset({"postgres", "password", "root", "test", "testing", "admin", "secret", "mysql", "guest", "changeit", "development", "localdev"})
# The value itself is shaped like a key, whatever it is called. (Split so that this file holds no key-shaped text.)
KEY_SHAPED = re.compile(r"\b(?:sk_" + r"live_|rk_" + r"live_)[0-9A-Za-z]{10,}|\bAKIA[0-9A-Z]{16}\b|-----BEGIN [A-Z ]*PRIVATE KEY-----")
URL_PASSWORD = re.compile(r"\b[a-z][a-z0-9+.\-]*://[^/\s:@]+:(?P<value>[^@\s/]{3,})@", re.IGNORECASE)
SQL_PASSWORD = re.compile(r"\b(?:WITH\s+)?PASSWORD\s+'(?P<value>[^']{4,})'", re.IGNORECASE)
YAML_NAMED = re.compile(r"\bname\s*:\s*[\"']?(?P<name>[\w.\-]*" + SECRET_NAME + r"[\w.\-]*)[\"']?\s*(?:,|$)", re.IGNORECASE)
YAML_VALUE = re.compile(r"\bvalue\s*:\s*[\"']?(?P<value>[^\s\"'#,;}]{6,})")

PUBLIC_ACL = re.compile(r"\bacl\s*=\s*\"public-read(?:-write)?\"|\bpublic_access\s*=\s*\"?true|\b[aA]llUsers\b")
PUBLIC_DATABASE = re.compile(r"\bpublicly_accessible\s*=\s*\"?true|\bpublic_network_access_enabled\s*=\s*\"?true|authorized_networks.*0\.0\.0\.0/0")
NOT_ENCRYPTED = re.compile(r"\b(?:storage_)?encrypted\s*=\s*false|\bencryption\w*\s*=\s*false|\bkms_encrypted\s*=\s*false")
EVERYONE = re.compile(r"\"0\.0\.0\.0/0\"|\"::/0\"|\bsource_address_prefix\s*=\s*\"(?:\*|Internet)\"")
WEB_PORT = re.compile(r"\b(?:from_port|to_port|port|ports|destination_port_range)\s*=\s*\[?\s*(?:\"?(?:80|443)\"?\s*,?\s*)+\]?\s*$")
ANY_PORT = re.compile(r"\b(?:from_port|to_port|port|ports|destination_port_range)\s*=")
INBOUND = re.compile(r"ingress|direction\s*=\s*\"(?:INGRESS|Inbound)\"|source_ranges|source_address_prefix", re.IGNORECASE)
FROM = re.compile(r"^\s*FROM\s+(?:--platform=\S+\s+)?(?P<image>\S+)(?:\s+AS\s+(?P<stage>\S+))?\s*$", re.IGNORECASE)
PIPED_SCRIPT = re.compile(
    r"\b(?:curl|wget)\b(?:[^|;&]|&(?!&))*\|\s*(?:sudo\s+(?:-\S+\s+)*)?(?:(?:sh|bash|zsh)\b|python\d?\b(?!\s+-[mc]\b))|"
    r"\b(?:sh|bash|zsh)\s+(?:-c\s+)?[\"']?(?:\$\(|<\()\s*(?:curl|wget)\b"
)
YAML_IMAGE = re.compile(r"^\s*-?\s*image\s*:\s*[\"']?(?P<image>[^\s\"'#]+)")
YES = r"[\"']?(?:true|yes|on)\b"
YAML_FLAWS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"\bprivileged\s*:\s*" + YES, re.IGNORECASE), "a privileged container can take over the machine it runs on. Remove it, or grant the one capability that is needed"),
    (re.compile(r"\ballowPrivilegeEscalation\s*:\s*" + YES, re.IGNORECASE), "this lets a process in the container become root. Set it to false"),
    (re.compile(r"\brunAsUser\s*:\s*[\"']?0\b|\brunAsNonRoot\s*:\s*[\"']?(?:false|no|off)\b|^\s*-?\s*user\s*:\s*[\"']?(?:root|0)(?::\w+)?[\"']?\s*$"), "the container runs as root. Run it as a user with no special rights"),
    (re.compile(r"\bhostNetwork\s*:\s*" + YES + r"|\bnetwork_mode\s*:\s*[\"']?host\b|\bhostPID\s*:\s*" + YES), "the container shares the host's network or processes. Give it its own"),
]
# Dropping a rule about the data (NOT NULL, a default, a constraint, an index) loses no data.
KEEPS_THE_DATA = r"(?:NOT\s+NULL|DEFAULT|CONSTRAINT|INDEX|IDENTITY|EXPRESSION|FOREIGN\s+KEY|PRIMARY\s+KEY|CHECK|UNIQUE|KEY\s+\S)"
SQL_DESTRUCTIVE = re.compile(
    r"\bDROP\s+(?:TABLE|COLUMN|DATABASE|SCHEMA)\b|\bTRUNCATE\b(?!\s*\()", re.IGNORECASE,
)
# SQL that is run from a text: PostgreSQL's EXECUTE '...', MySQL's PREPARE x FROM '...'.
SQL_IN_A_TEXT = re.compile(
    r"\b(?:EXECUTE\s+(?:IMMEDIATE\s+)?(?:format\s*\(\s*)?|PREPARE\s+\w+\s+FROM\s+)E?'[^']*\b(?:DROP\s+(?:TABLE|COLUMN|DATABASE|SCHEMA)|TRUNCATE)\b",
    re.IGNORECASE)
ALTER_TABLE = re.compile(r"\bALTER\s+TABLE\b", re.IGNORECASE)
DROPS_A_COLUMN = re.compile(r"\bDROP\s+(?!" + KEEPS_THE_DATA + r")", re.IGNORECASE)
DROPPED_TABLE = re.compile(r"\bDROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?P<name>[\w.\"`\[\]]+)\s*$", re.IGNORECASE)
DELETE = re.compile(r"\bDELETE\s+FROM\b", re.IGNORECASE)
A_CONDITION = re.compile(r"\bWHERE\b(?!\s*\(?\s*(?:1\s*=\s*1|true)\s*\)?\s*$)", re.IGNORECASE)
# Migrations written in code or in Liquibase: the call that drops.
CODE_DESTRUCTIVE = re.compile(
    r"\b(?:drop_table|drop_column|drop_columns|remove_column|remove_columns|remove_reference|remove_belongs_to|dropTable|dropTableIfExists|"
    r"dropColumn|dropColumns|removeColumn|DropColumn|DropTable|dropIfExists|dropSchema)\b\s*(?:\(|:|\s+:|\s*$)|"
    r"\bSchema::drop(?:IfExists)?\(|\bt\.remove\s+:|\bmigrations\.(?:RemoveField|DeleteModel)\(|<drop(?:Table|Column)\b"
)
# SQL handed to the database from code, on one line: op.execute("DELETE FROM users")
SQL_IN_CODE = re.compile(
    r"\bDROP\s+(?:TABLE|COLUMN|DATABASE|SCHEMA)\b|\bALTER\s+TABLE\s+\S+\s+DROP\s+(?!" + KEEPS_THE_DATA + r")|\bTRUNCATE\s+(?:TABLE\s+)?[\w.\"`]+|\bDELETE\s+FROM\s+[\w.\"`\[\]]+\s*[\"'`]?\s*\)?\s*;?\s*$",
    re.IGNORECASE,
)
SQL_COMMENT = re.compile(r"^\s*(?:--|#|//|/\*|\*)")


def kind_of(relative: str) -> str:
    """What kind of settings file this is; "" when the infrastructure check leaves it alone."""
    name = Path(relative).name
    lower = name.lower()
    if any(part in TOOL_STATE or part == "node_modules" for part in Path(relative).parts[:-1]):
        return ""  # a tool's own state
    if lower in ("dockerfile", "containerfile") or lower.startswith(("dockerfile.", "containerfile.")) or lower.endswith(".dockerfile"):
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
    """A file that changes the schema or the data: by its folder, or a .sql file whose name says so. Never test data, queries or seeds."""
    if NOT_A_MIGRATION.search(relative):
        return False
    return bool(MIGRATION_PATH.search(relative) or MIGRATION_NAME.search(relative))


def is_way_back(relative: str, project_dir: Optional[Path] = None) -> bool:
    """The file that undoes a migration. Dropping what the migration made is its whole job."""
    path = Path(relative)
    if DOWN_FILE.search(path.name):
        return True
    if project_dir is None or not DOWN_ENDING.search(path.name):
        return False
    return any((Path(project_dir) / path.parent / DOWN_ENDING.sub(ending, path.name)).is_file() for ending in ("", "_up", "-up"))


def _is_a_value(value: str) -> bool:
    """A value that could be a secret: not a reference, a default, a number or a plain word."""
    if A_REFERENCE.match(value) or value.lower() in A_DEFAULT or len(set(value)) <= 2:
        return False
    if value.replace("_", "").isdigit():
        return False  # a count, a port, a number of seconds
    if re.fullmatch(r"(?:[^\W\d]|[\-./:? \u2026\u3001\u3002\uff01\uff1f])+", value):  # letters of any language
        return False  # a word or the name of a thing: a secret has a digit or a sign in it
    return True


def _secret(line: str, above: str = "") -> bool:
    line = line.lstrip("\ufeff")
    if KEY_SHAPED.search(line):
        return True
    if len(line) > MAX_LINE_CHARS:
        return False  # built by a program, not written by hand
    for shape in (URL_PASSWORD, SQL_PASSWORD):
        found = shape.search(line)
        if found and _is_a_value(found.group("value")):
            return True
    pair = YAML_VALUE.search(line)
    named = pair and (YAML_NAMED.search(line) or YAML_NAMED.search(above))
    if pair and named and _is_a_value(pair.group("value")) and not NOT_A_SECRET_NAME.search(named.group("name")):
        return True  # - name: DB_PASSWORD / value: ... on one line or two
    for found in SECRET.finditer(line):
        name, value = found.group("name"), found.group("value")
        if not NOT_A_SECRET_NAME.search(name) and _is_a_value(value):
            return True
    return False


def _untagged(image: str) -> bool:
    if image.lower() in ("scratch",) or image.startswith(("$", "{")):
        return False
    if "@sha256:" in image:
        return False
    if image.startswith(("/", ".")) or re.search(r"\.(?:png|jpe?g|gif|svg|webp|avif|ico)$", image, re.IGNORECASE):
        return False  # a picture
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


def _ports_of(block: List[str]) -> List[str]:
    """The lines of a block that name ports, without remarks; a list over several lines as one."""
    found: List[str] = []
    is_open = False
    for line in (re.sub(r"\s*(?:#|//).*$", "", one) for one in block):
        if is_open:
            found[-1] += " " + line.strip()
        elif ANY_PORT.search(line):
            found.append(line)
        else:
            continue
        is_open = "[" in found[-1] and "]" not in found[-1]
    return found


def _same_service(lines: List[str], index: int) -> List[str]:
    """The YAML lines that stand beside this one: the other settings of the same service."""
    def indent(line: str) -> int:
        return len(line) - len(line.lstrip())

    mine = indent(lines[index])
    beside: List[str] = []
    for step in (-1, 1):
        at = index + step
        while 0 <= at < len(lines) and (not lines[at].strip() or indent(lines[at]) >= mine):
            if lines[at].strip() and indent(lines[at]) == mine:
                beside.append(lines[at])
            at += step
    return beside


def _joined(lines: List[str], index: int, text: str) -> str:
    """A shell command that goes on over the next lines, as one line."""
    while text.rstrip().endswith("\\") and index + 1 < len(lines) and len(text) <= MAX_LINE_CHARS:
        index += 1
        text = text.rstrip()[:-1] + " " + lines[index].strip()
    return text


def _ends_as(lines: List[str]) -> str:
    """The user the last stage of a Dockerfile runs as; "" when no USER line says so."""
    users: Dict[str, str] = {}
    user = ""
    stage = ""
    for line in lines:
        image = FROM.match(line)
        if image:
            user = users.get(image.group("image").lower(), "")  # a stage built on an earlier one starts as its user
            stage = (image.group("stage") or "").lower()
        named = re.match(r"^\s*USER\s+(\S+)", line, re.IGNORECASE)
        if named:
            user = named.group(1)
        if stage:
            users[stage] = user
    return user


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
        if len(text) > MAX_LINE_CHARS and not KEY_SHAPED.search(text):
            continue
        if _secret(text, lines[number - 2] if 2 <= number <= len(lines) + 1 else ""):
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
                inbound = any(INBOUND.search(one) for one in block)
                ports = _ports_of(block)
                if inbound and not (ports and all(WEB_PORT.search(one) for one in ports)):
                    flag(number, "this lets the whole internet in on a port that is not a web port. Name the addresses that need it")
        elif kind == "docker":
            image = FROM.match(text)
            if image and _untagged(image.group("image")):
                stages = {match.group("stage").lower() for match in (FROM.match(one) for one in lines) if match and match.group("stage")}
                if image.group("image").lower() not in stages:
                    flag(number, "the image has no fixed version, so the build changes without anyone changing it. Name a version")
            if PIPED_SCRIPT.search(_joined(lines, number - 1, text)):
                flag(number, "a script is downloaded and run in one go, unseen. Download a fixed version, check it, then run it")
        elif kind == "yaml":
            for pattern, message in YAML_FLAWS:
                if pattern.search(text):
                    flag(number, message)
            image = YAML_IMAGE.match(text)
            # Compose: the image is built from this project
            built_here = bool(image) and 0 < number <= len(lines) and any(re.match(r"^\s*build\s*:", one) for one in _same_service(lines, number - 1))
            if image and _untagged(image.group("image")) and not built_here:
                flag(number, "the image has no fixed version, so what runs changes without anyone changing it. Name a version")
        if kind == "yaml" and PIPED_SCRIPT.search(_joined(lines, number - 1, text)):
            flag(number, "a script is downloaded and run in one go, unseen. Download a fixed version, check it, then run it")
    froms = [index for index, line in enumerate(lines, start=1) if FROM.match(line)]
    if kind == "docker" and froms and all(index in added for index in froms):
        # A Dockerfile this run wrote (every FROM line is new) that never leaves root.
        last = FROM.match(lines[froms[-1] - 1]).group("image").lower()  # type: ignore[union-attr]
        user = _ends_as(lines)
        if re.match(r"(?:root|0)(?::|$)", user, re.IGNORECASE):
            flag(froms[-1], "the container runs as root: its last USER line says so. End with a user that has no special rights")
        elif not user and any(re.match(r"^\s*USER\s", line, re.IGNORECASE) for line in lines) and "nonroot" not in last:
            flag(froms[-1], "the container runs as root: the USER line is in an earlier stage and does not count for this one. Add one here")
        elif not user and "nonroot" not in last:  # an image tagged nonroot already runs as a plain user
            flag(froms[-1], "the container runs as root: the file has no USER line. Add a user with no special rights and switch to it")
    return found


# --- Migrations -----------------------------------------------------------------------------


def _sql_statements(lines: Dict[int, str], backslash_escapes: bool = False) -> List[Tuple[int, int, str]]:
    """(first line, last line, text) of each statement, with remarks and quoted text taken out.

    ``backslash_escapes``: read \\' inside quotes as a quote (MySQL). In standard SQL the backslash is a letter like any other.
    """
    statements: List[Tuple[int, int, str]] = []
    text, first, in_remark, quote = "", 0, False, ""
    for number in sorted(lines):
        line, position = lines[number], 0
        while position < len(line):
            char, pair = line[position], line[position:position + 2]
            if in_remark:
                if pair == "*/":
                    in_remark, position = False, position + 1
            elif quote:
                if char == "\\" and backslash_escapes:
                    position += 1
                elif char == quote:
                    quote = ""
            elif pair == "/*":
                in_remark, position = True, position + 1
            elif pair == "--" or (char == "#" and pair not in ("#>", "#-")):  # `#>` and `#-` are JSON operators in PostgreSQL
                break
            elif char in "'":
                quote = char
            elif char == ";":
                if text.strip():
                    statements.append((first, number, text))
                text, first = "", 0
            else:
                if not first and not char.isspace():
                    first = number
                text += char
            position += 1
        text += " "
    if text.strip():
        statements.append((first, max(lines), text))
    return statements


def _down_lines(lines: Dict[int, str]) -> set:
    """Line numbers inside the part of a migration that undoes it.

    A part ends where the next one starts, and at the next line that stands as far left as its first line and does
    not open or close it: what comes after (a helper, another step) is not part of it. In SQL only a marker ends it.
    """
    inside, found, indent, in_text = False, set(), 0, False
    marked = False  # the first part that undoes it starts at a marker of the SQL tools
    for number in sorted(lines):
        line = lines[number]
        if DOWN_STARTS.match(line):
            marked = marked if found else bool(DOWN_IS_A_MARKER.match(line))
            inside, indent, in_text = True, len(line) - len(line.lstrip()), False
        elif UP_STARTS.match(line):
            inside = False
        elif inside and not in_text and line.strip() and not marked:
            if len(line) - len(line.lstrip()) <= indent and not re.match(r"\s*(?:[)\]}{]|end\b)", line):
                inside = False
        if inside:
            found.add(number)
            if (line.count('"""') + line.count("'''") + line.count("`")) % 2:
                in_text = not in_text  # SQL in a text over several lines may stand anywhere
    return found


def _built_again(statements: List[Tuple[int, int, str]]) -> set:
    """Tables that are copied into a new one, dropped, and replaced by it (how SQLite changes a table): nothing is lost."""
    def plain(name: str) -> str:
        return re.sub(r"[\"`\[\]]", "", name).lower()

    copied = {plain(name) for _f, _l, text in statements if re.search(r"\bINSERT\s+INTO\b", text, re.IGNORECASE)
              for name in re.findall(r"\bFROM\s+([\w.\"`\[\]]+)", text, re.IGNORECASE)}
    renamed = {plain(name) for _f, _l, text in statements for name in re.findall(r"\bRENAME\s+TO\s+([\w.\"`\[\]]+)", text, re.IGNORECASE)}
    return copied & renamed


def _loses_data(text: str, built_again: set) -> bool:
    dropped = DROPPED_TABLE.search(text.strip())
    if dropped and re.sub(r"[\"`\[\]]", "", dropped.group("name")).lower() in built_again:
        return False
    if SQL_DESTRUCTIVE.search(text) or (DELETE.search(text) and not A_CONDITION.search(text.strip())):
        return True
    altered = ALTER_TABLE.search(text)
    return bool(altered and DROPS_A_COLUMN.search(text, altered.end()))


def destructive(relative: str, added: Dict[int, str], lines: Dict[int, str], project_dir: Optional[Path] = None) -> List[Finding]:
    """Changes on the added lines that throw data away. ``lines`` is the whole file, by line number."""
    if not is_migration(relative) or is_way_back(relative, project_dir):
        return []
    lines = lines or added

    def shown(text: str) -> str:
        return f"`{' '.join(text.split())[:80]}` throws data away"

    if relative.lower().endswith(".sql"):
        way_back = _down_lines(lines)
        numbers = sorted(added)
        found: Dict[int, Finding] = {}
        # Read both ways where the dialects differ: a quote taken wrongly would hide what comes after it.
        for backslash_escapes in ((False, True) if any("\\" in line for line in lines.values()) else (False,)):
            statements = _sql_statements(lines, backslash_escapes)
            built_again = _built_again(statements)
            for first, last, text in statements:
                at = bisect.bisect_left(numbers, first)
                if at < len(numbers) and numbers[at] <= last and first not in way_back and _loses_data(text, built_again):
                    found.setdefault(first, (relative, first, shown(text + ";")))
        for number in numbers:
            if SQL_IN_A_TEXT.search(added[number]) and number not in way_back and not SQL_COMMENT.match(added[number]):
                found.setdefault(number, (relative, number, shown(added[number])))
        return [found[first] for first in sorted(found)]
    way_back = _down_lines(lines)
    return [
        (relative, number, shown(text))
        for number, text in sorted(added.items())
        if number not in way_back and not SQL_COMMENT.match(text) and not REVERSE_SQL.search(text) and (CODE_DESTRUCTIVE.search(text) or SQL_IN_CODE.search(text))
    ]


WRITES_A_FILE = re.compile(r"\b(?:ATTACH|VACUUM)\b", re.IGNORECASE)


def try_on_sqlite(project_dir: Path, names: List[str]) -> Tuple[bool, str]:
    """Apply every .sql migration in the folders of these files, in name order, to an empty SQLite database held in memory."""
    folders = sorted({str(Path(name).parent) for name in names})
    scripts = sorted(path for folder in folders for path in (Path(project_dir) / folder).glob("*.sql"))
    scripts = [path for path in scripts if not is_way_back(path.relative_to(project_dir).as_posix(), project_dir)]
    database = sqlite3.connect(":memory:")
    try:
        for path in scripts:
            text = path.read_text(encoding="utf-8", errors="replace")
            where = path.relative_to(project_dir).as_posix()
            if WRITES_A_FILE.search(text):  # these can make a file on disk, and this check writes nothing
                return False, f"{where}: it attaches or writes another database file, so it was not tried"
            try:
                database.executescript(text)
            except sqlite3.Error as exc:
                return False, f"{where}: {exc}"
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
        changed = {name: lines for name, lines in code_check.added_lines(project_dir).items() if is_migration(name)}
        added = {name: lines for name, lines in changed.items() if lines}
        blocking = [
            f"migration not read: {name} is too large to be checked for lost data; split it"
            for name in sorted(changed) if code_check.too_large(project_dir, name)
        ]
        if not added:
            return blocking, []
        notes: List[str] = []
        lost = [
            found for name, lines in sorted(added.items())
            for found in destructive(name, lines, code_check._whole_file(project_dir, name), project_dir)
        ]
        if lost and config.get(CONFIG_DESTRUCTIVE) is not True:
            listed = "; ".join(f"{name}:{number} {message}" for name, number, message in lost[:MAX_LISTED])
            blocking.append(f"migration loses data: {len(lost)} changes — {listed}")
        elif lost:
            notes.append(f'MIGRATIONS (non-blocking): {len(lost)} changes throw data away; allowed by "{CONFIG_DESTRUCTIVE}": true in gates.json')
        command = config.get(CONFIG_COMMAND)
        if command:
            import pilot_assist_exam_run as runner

            named = config.get(CONFIG_ENV)
            wrong = runner.settings_problem(named)
            if wrong:
                return blocking + [f"migration does not apply: {wrong} ({CONFIG_ENV} in gates.json)"], notes
            try:
                name, passed, detail = runner.ask_attest(
                    project_dir, {"command": command, "key": CONFIG_COMMAND}, COMMAND_SECONDS, runner._environment(project_dir, named))
            except runner.OutOfTime:
                name, passed, detail = str(command), False, "it did not finish in time"
            if passed:
                notes.append(f"MIGRATIONS (non-blocking): {name} applied the migrations to the scratch database")
            else:
                missed = runner.what_was_held_back(named, f'"{CONFIG_ENV}" in gates.json')
                blocking.append(
                    f"migration does not apply: {name} failed — {' '.join(detail.split())[:300]}" + (f" ({missed})" if missed else ""))
        else:
            plain = sorted(name for name in added if name.lower().endswith(".sql") and not is_way_back(name, project_dir))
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
