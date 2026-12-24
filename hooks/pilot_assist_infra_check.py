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
NOT_A_MIGRATION = re.compile(r"(?:^|/)(?:tests?|spec|fixtures?|testdata|queries|seeds?)/|(?:^|[/_.\-])seeds?(?:[_.\-]|$)", re.IGNORECASE)
# The way back of a migration: its own file (001_x.down.sql, U1__x.sql), or a part of the file (def downgrade, exports.down).
DOWN_FILE = re.compile(r"(?:^|[._\-])(?:down|downgrade|rollback|undo)(?:[._\-]|$)|^U\d+(?:[._]\d+)*__", re.IGNORECASE)
DOWN_STARTS = re.compile(
    r"^\s*(?:(?:async\s+)?def\s+(?:downgrade|down)\b|exports\.down\b|module\.exports\.down\b|(?:public\s+|protected\s+)?(?:async\s+)?function\s+down\b|"
    r"(?:async\s+)?down\s*(?:\(|:|=)|(?:protected\s+|public\s+)?override\s+void\s+Down\b)"
)
UP_STARTS = re.compile(
    r"^\s*(?:(?:async\s+)?def\s+(?:upgrade|up|change)\b|exports\.up\b|module\.exports\.up\b|(?:public\s+|protected\s+)?(?:async\s+)?function\s+up\b|"
    r"(?:async\s+)?up\s*(?:\(|:|=)|(?:protected\s+|public\s+)?override\s+void\s+Up\b)"
)
MAX_LISTED = 8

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
    r"[a-z_]+\(|env\(|os\.|process\.|null|none|true|false|changeme|change-me|todo|xxx+|\*+|your[-_]|example|placeholder|dummy|redacted)",
    re.IGNORECASE,
)
# What a local database or a CI service is started with: no secret to anyone.
A_DEFAULT = frozenset({"postgres", "password", "root", "test", "testing", "admin", "secret", "mysql", "guest", "changeit", "development", "localdev"})
# The value itself is shaped like a key, whatever it is called. (Split so that this file holds no key-shaped text.)
KEY_SHAPED = re.compile(r"\b(?:sk_" + r"live_|rk_" + r"live_)[0-9A-Za-z]{10,}|\bAKIA[0-9A-Z]{16}\b|-----BEGIN [A-Z ]*PRIVATE KEY-----")
URL_PASSWORD = re.compile(r"\b[a-z][a-z0-9+.\-]*://[^/\s:@]+:(?P<value>[^@\s/]{3,})@", re.IGNORECASE)
SQL_PASSWORD = re.compile(r"\b(?:WITH\s+)?PASSWORD\s+'(?P<value>[^']{4,})'", re.IGNORECASE)
YAML_NAMED = re.compile(r"\bname\s*:\s*[\"']?[\w.\-]*" + SECRET_NAME + r"[\w.\-]*[\"']?\s*(?:,|$)", re.IGNORECASE)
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
    r"\b(?:curl|wget)\b[^|;&]*\|\s*(?:sudo\s+(?:-\S+\s+)*)?(?:sh|bash|zsh|python\d?)\b|"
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
KEEPS_THE_DATA = r"(?:NOT\s+NULL|DEFAULT|CONSTRAINT|INDEX|IDENTITY|EXPRESSION|FOREIGN\s+KEY|PRIMARY\s+KEY|CHECK|UNIQUE)\b"
SQL_DESTRUCTIVE = re.compile(
    r"\bDROP\s+(?:TABLE|COLUMN|DATABASE|SCHEMA)\b|\bALTER\s+TABLE\b.*?\bDROP\s+(?!" + KEEPS_THE_DATA + r")|\bTRUNCATE\b",
    re.IGNORECASE | re.DOTALL,
)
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
    r"\bDROP\s+(?:TABLE|COLUMN|DATABASE|SCHEMA)\b|\bTRUNCATE\s+(?:TABLE\s+)?[\w.\"`]+|\bDELETE\s+FROM\s+[\w.\"`\[\]]+\s*[\"'`]?\s*\)?\s*;?\s*$",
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


def is_way_back(relative: str) -> bool:
    """The file that undoes a migration. Dropping what the migration made is its whole job."""
    return bool(DOWN_FILE.search(Path(relative).name))


def _is_a_value(value: str) -> bool:
    """A value that could be a secret: not a reference, a default, a number or a plain word."""
    if A_REFERENCE.match(value) or value.lower() in A_DEFAULT or len(set(value)) <= 2:
        return False
    if value.isdigit():
        return False  # a count, a port, a number of seconds
    if re.fullmatch(r"[A-Za-z_\-./:? ]+", value):
        return False  # a word or the name of a thing: a secret has a digit or a sign in it
    return True


def _secret(line: str, above: str = "") -> bool:
    line = line.lstrip("\ufeff")
    if KEY_SHAPED.search(line):
        return True
    for shape in (URL_PASSWORD, SQL_PASSWORD):
        found = shape.search(line)
        if found and _is_a_value(found.group("value")):
            return True
    pair = YAML_VALUE.search(line)
    if pair and _is_a_value(pair.group("value")) and (YAML_NAMED.search(line) or YAML_NAMED.search(above)):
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
                ports = [one for one in block if ANY_PORT.search(one)]
                if inbound and not (ports and all(WEB_PORT.search(one) for one in ports)):
                    flag(number, "this lets the whole internet in on a port that is not a web port. Name the addresses that need it")
        elif kind == "docker":
            image = FROM.match(text)
            if image and _untagged(image.group("image")):
                stages = {match.group("stage").lower() for match in (FROM.match(one) for one in lines) if match and match.group("stage")}
                if image.group("image").lower() not in stages:
                    flag(number, "the image has no fixed version, so the build changes without anyone changing it. Name a version")
            if PIPED_SCRIPT.search(text):
                flag(number, "a script is downloaded and run in one go, unseen. Download a fixed version, check it, then run it")
        elif kind == "yaml":
            for pattern, message in YAML_FLAWS:
                if pattern.search(text):
                    flag(number, message)
            image = YAML_IMAGE.match(text)
            near = lines[max(number - 6, 0):number + 5]
            built_here = any(re.match(r"^\s*build\s*:", one) for one in near)  # Compose: the image is built from this project
            if image and _untagged(image.group("image")) and not built_here:
                flag(number, "the image has no fixed version, so what runs changes without anyone changing it. Name a version")
        if PIPED_SCRIPT.search(text) and kind == "yaml":
            flag(number, "a script is downloaded and run in one go, unseen. Download a fixed version, check it, then run it")
    froms = [index for index, line in enumerate(lines, start=1) if FROM.match(line)]
    if kind == "docker" and froms and all(index in added for index in froms):
        # A Dockerfile this run wrote (every FROM line is new) that never leaves root.
        last = FROM.match(lines[froms[-1] - 1]).group("image").lower()  # type: ignore[union-attr]
        leaves_root = any(re.match(r"^\s*USER\s+(?!root\b|0\b)\S+", line, re.IGNORECASE) for line in lines)
        if not leaves_root and "nonroot" not in last:  # an image tagged nonroot already runs as a plain user
            flag(froms[-1], "the container runs as root: the file has no USER line. Add a user with no special rights and switch to it")
    return found


# --- Migrations -----------------------------------------------------------------------------


def _sql_statements(lines: Dict[int, str]) -> List[Tuple[int, int, str]]:
    """(first line, last line, text) of each statement, with remarks and quoted text taken out."""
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
                if char == quote:
                    quote = ""
            elif pair == "/*":
                in_remark, position = True, position + 1
            elif pair == "--" or char == "#":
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
    """Line numbers inside the part of a migration that undoes it."""
    inside, found = False, set()
    for number in sorted(lines):
        if DOWN_STARTS.match(lines[number]):
            inside = True
        elif UP_STARTS.match(lines[number]):
            inside = False
        if inside:
            found.add(number)
    return found


def destructive(relative: str, added: Dict[int, str], lines: Dict[int, str]) -> List[Finding]:
    """Changes on the added lines that throw data away. ``lines`` is the whole file, by line number."""
    if not is_migration(relative) or is_way_back(relative):
        return []
    lines = lines or added

    def shown(text: str) -> str:
        return f"`{' '.join(text.split())[:80]}` throws data away"

    if relative.lower().endswith(".sql"):
        return [
            (relative, first, shown(text + ";"))
            for first, last, text in _sql_statements(lines)
            if any(first <= number <= last for number in added)
            and (SQL_DESTRUCTIVE.search(text) or (DELETE.search(text) and not A_CONDITION.search(text.strip())))
        ]
    way_back = _down_lines(lines)
    return [
        (relative, number, shown(text))
        for number, text in sorted(added.items())
        if number not in way_back and not SQL_COMMENT.match(text) and (CODE_DESTRUCTIVE.search(text) or SQL_IN_CODE.search(text))
    ]


WRITES_A_FILE = re.compile(r"\b(?:ATTACH|VACUUM)\b", re.IGNORECASE)


def try_on_sqlite(project_dir: Path, names: List[str]) -> Tuple[bool, str]:
    """Apply every .sql migration in the folders of these files, in name order, to an empty SQLite database held in memory."""
    folders = sorted({str(Path(name).parent) for name in names})
    scripts = sorted(path for folder in folders for path in (Path(project_dir) / folder).glob("*.sql"))
    scripts = [path for path in scripts if not is_way_back(path.name)]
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
        added = {name: lines for name, lines in code_check.added_lines(project_dir).items() if lines and is_migration(name)}
        if not added:
            return [], []
        blocking: List[str] = []
        notes: List[str] = []
        lost = [
            found for name, lines in sorted(added.items())
            for found in destructive(name, lines, code_check._whole_file(project_dir, name))
        ]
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
            plain = sorted(name for name in added if name.lower().endswith(".sql") and not is_way_back(name))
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
