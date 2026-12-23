"""Infrastructure, settings and migrations in a pilot-assist run, and the test runners of other kinds of project."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT))

import finalize_checks as fc  # noqa: E402
import pilot_assist_code_check as code_check  # noqa: E402
import pilot_assist_infra_check as infra  # noqa: E402
from gate import attest  # noqa: E402
from next_steps import FALLBACK, specific_step  # noqa: E402
from pilot_assist_record import close_run, start_run  # noqa: E402

GIT = ("git", "-c", "user.name=Ana Torres", "-c", "user.email=ana.torres@example.com")
SECRET = "a password, key or token is written into this file"


def _found(name, source):
    lines = source.splitlines()
    return [(number, message.split(".")[0]) for _name, number, message in infra.findings(name, lines, dict(enumerate(lines, start=1)))]


@pytest.fixture
def project(tmp_path):
    project = tmp_path / "shop"
    project.mkdir()
    (project / "README.md").write_text("# Shop\n")
    (project / ".gitignore").write_text(".scratch/\n.session/\n")
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    subprocess.run(["git", "add", "-A"], cwd=project, check=True)
    subprocess.run([*GIT, "commit", "-q", "-m", "start"], cwd=project, check=True)
    start_run(project, "shop infrastructure", "prompt")
    return project


class TestSecretsInSettingsFiles:
    @pytest.mark.parametrize("name, line", [
        ("infra/main.tf", '  password = "Tr0ub4dor&3-prod"'),
        ("infra/prod.tfvars", 'db_password = "Tr0ub4dor&3-prod"'),
        ("deploy/app.yaml", "  DB_PASSWORD: Tr0ub4dor&3-prod"),
        ("deploy/app.yaml", "        - API_TOKEN=shop-api-token-4Kd8vRt1"),
        ("config/prod.env", "SMTP_PASSWORD=Tr0ub4dor&3-prod"),
        (".env", "export API_KEY=shop-payments-key-7Qm2xLp9"),
        ("Dockerfile", "ENV API_TOKEN shop-api-token-4Kd8vRt1"),
        ("config/app.properties", "spring.datasource.password=Tr0ub4dor&3-prod"),
        ("config/settings.json", '  "client_secret": "shop-client-9Zx3mNq7",'),
    ])
    def test_a_secret_written_into_the_file_is_found(self, name, line):
        assert _found(name, line) == [(1, SECRET)]

    @pytest.mark.parametrize("name, line", [
        ("infra/main.tf", "  password = var.db_password"),
        ("infra/main.tf", "  password = random_password.db.result"),
        ("infra/main.tf", '  secret_name = "shop/prod/db"'),
        ("deploy/app.yaml", "  DB_PASSWORD: ${DB_PASSWORD}"),
        ("deploy/app.yaml", "            secretKeyRef:"),
        ("deploy/app.yaml", "              secretName: shop-db-credentials"),
        ("deploy/app.yaml", "  password_file: /run/secrets/db_password"),
        ("config/prod.env", "SMTP_PASSWORD="),
        ("config/prod.env", "SMTP_PASSWORD=changeme"),
        ("config/prod.env", "TOKEN_TTL=3600000"),
        ("config/settings.json", '  "token_url": "https://auth.shopcorp.com/oauth/token",'),
        ("deploy/app.yaml", "  # password: Tr0ub4dor&3-prod was the old one"),
        (".env.example", "API_KEY=shop-payments-key-7Qm2xLp9"),
        ("package-lock.json", '  "token": "shop-payments-key-7Qm2xLp9"'),
    ])
    def test_a_reference_a_placeholder_or_a_name_is_left_alone(self, name, line):
        assert _found(name, line) == []


class TestTerraform:
    def test_a_public_bucket_a_public_database_and_storage_without_encryption_are_found(self):
        source = (
            'resource "aws_s3_bucket" "invoices" {\n  acl = "public-read"\n}\n'
            'resource "aws_db_instance" "shop" {\n  publicly_accessible = true\n  storage_encrypted = false\n}\n'
        )

        assert _found("infra/main.tf", source) == [
            (2, "this opens the storage to everyone on the internet"),
            (5, "this makes the database reachable from the internet"),
            (6, "encryption is switched off here, so the data is stored in plain form"),
        ]

    def test_the_whole_internet_let_in_on_the_database_port_is_found(self):
        source = 'resource "aws_security_group" "db" {\n  ingress {\n    from_port = 5432\n    to_port = 5432\n    cidr_blocks = ["0.0.0.0/0"]\n  }\n}\n'

        assert _found("infra/network.tf", source) == [(5, "this lets the whole internet in on a port that is not a web port")]

    @pytest.mark.parametrize("source", [
        'resource "aws_security_group" "web" {\n  ingress {\n    from_port = 443\n    to_port = 443\n    cidr_blocks = ["0.0.0.0/0"]\n  }\n}\n',
        'resource "aws_security_group" "app" {\n  egress {\n    from_port = 0\n    to_port = 0\n    cidr_blocks = ["0.0.0.0/0"]\n  }\n}\n',
    ])
    def test_a_web_port_open_to_all_and_traffic_going_out_are_ordinary(self, source):
        assert _found("infra/network.tf", source) == []


class TestDockerfile:
    def test_no_fixed_version_root_and_a_piped_script_are_found(self):
        source = "FROM python\nRUN curl -sSL https://get.example.org/install.sh | sh\nCOPY . /app\nCMD [\"python\", \"app.py\"]\n"

        assert _found("Dockerfile", source) == [
            (1, "the image has no fixed version, so the build changes without anyone changing it"),
            (2, "a script is downloaded and run in one go, unseen"),
            (1, "the container runs as root: the file has no USER line"),
        ]

    def test_a_fixed_version_a_named_stage_and_a_user_are_sound(self):
        source = "FROM python:3.12-slim AS build\nRUN pip install -r requirements.txt\nFROM build\nUSER app\nCMD [\"python\", \"app.py\"]\n"

        assert _found("Dockerfile", source) == []

    def test_latest_is_no_fixed_version(self):
        assert _found("docker/api.Dockerfile", "FROM node:latest\nUSER node\n") == [
            (1, "the image has no fixed version, so the build changes without anyone changing it")]


class TestKubernetesAndCompose:
    def test_privileged_root_host_network_and_an_unpinned_image_are_found(self):
        source = "spec:\n  hostNetwork: true\n  containers:\n    - image: shopcorp/api\n      securityContext:\n        privileged: true\n        runAsUser: 0\n"

        assert [number for number, _message in _found("deploy/api.yaml", source)] == [2, 4, 6, 7]

    def test_a_pinned_image_and_an_ordinary_user_are_sound(self):
        source = "services:\n  api:\n    image: shopcorp/api:2.4.1\n    user: \"1000\"\n  db:\n    image: postgres@sha256:0f1e2d3c4b5a69788796a5b4c3d2e1f00f1e2d3c4b5a69788796a5b4c3d2e1f0\n"

        assert _found("docker-compose.yml", source) == []


class TestItIsPartOfTheCodeCheckAtPrecommit:
    def test_a_flaw_in_a_settings_file_blocks_like_a_flaw_in_code(self, project):
        (project / "infra").mkdir()
        (project / "infra" / "main.tf").write_text('resource "aws_db_instance" "shop" {\n  password = "Tr0ub4dor&3-prod"\n}\n')

        blocking, notes = code_check.checked_at_precommit(project)

        assert blocking == [f"code check: 1 findings on added lines — infra/main.tf:2 {SECRET}. Keep it in a secrets store or the environment and refer to it here"]
        assert notes[0].startswith("CODE CHECK (non-blocking): the added lines of 1 source and settings files")

    def test_only_added_lines_are_looked_at(self, project):
        (project / "deploy.yaml").write_text("env:\n  DB_PASSWORD: Tr0ub4dor&3-prod\n")
        subprocess.run(["git", "add", "-A"], cwd=project, check=True)
        subprocess.run([*GIT, "commit", "-q", "-m", "old"], cwd=project, check=True)
        (project / "deploy.yaml").write_text("env:\n  DB_PASSWORD: Tr0ub4dor&3-prod\n  REGION: eu-west-1\n")

        assert code_check.checked_at_precommit(project)[0] == []


MIGRATION = "CREATE TABLE refunds (id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL, amount_cents INTEGER NOT NULL);\n"


class TestMigrations:
    def _add(self, project, name, source):
        (project / "db" / "migrations").mkdir(parents=True, exist_ok=True)
        (project / "db" / "migrations" / name).write_text(source)

    @pytest.mark.parametrize("name, source, shown", [
        ("002_drop.sql", "ALTER TABLE orders DROP COLUMN legacy_total;\n", "ALTER TABLE orders DROP COLUMN legacy_total;"),
        ("002_drop.sql", "DROP TABLE refunds;\n", "DROP TABLE refunds;"),
        ("002_wipe.sql", "TRUNCATE orders;\n", "TRUNCATE orders;"),
        ("002_wipe.sql", "DELETE FROM orders;\n", "DELETE FROM orders;"),
        ("0002_drop.py", "def upgrade():\n    op.drop_column('orders', 'legacy_total')\n", "op.drop_column('orders', 'legacy_total')"),
        ("20261223_drop.rb", "class Drop < ActiveRecord::Migration[7.1]\n  def change\n    remove_column :orders, :legacy_total\n  end\nend\n", "remove_column :orders, :legacy_total"),
    ])
    def test_a_change_that_throws_data_away_blocks_and_is_shown(self, project, name, source, shown):
        self._add(project, name, source)

        blocking, _notes = infra.migration_reasons(project)

        assert len(blocking) == 1 and blocking[0].startswith("migration loses data: 1 changes — db/migrations/" + name)
        assert f"`{shown}` throws data away" in blocking[0]

    def test_a_change_that_keeps_the_data_passes(self, project):
        self._add(project, "002_refunds.sql", MIGRATION + "ALTER TABLE refunds ADD COLUMN reason TEXT;\nDELETE FROM refunds WHERE amount_cents = 0;\n")

        assert infra.migration_reasons(project)[0] == []

    def test_the_user_can_allow_it_and_the_report_still_says_so(self, project):
        self._add(project, "002_drop.sql", "DROP TABLE refunds;\n")
        (project / "gates.json").write_text(json.dumps({"pilot_assist_destructive_migrations": True}))

        blocking, notes = infra.migration_reasons(project)

        assert blocking == []
        assert notes[0] == 'MIGRATIONS (non-blocking): 1 changes throw data away; allowed by "pilot_assist_destructive_migrations": true in gates.json'

    def test_plain_sql_is_tried_on_an_empty_sqlite_database(self, project):
        self._add(project, "001_refunds.sql", MIGRATION)
        self._add(project, "002_reason.sql", "ALTER TABLE refunds ADD COLUMN reason TEXT;\n")

        assert infra.migration_reasons(project) == ([], ["MIGRATIONS (non-blocking): applied to an empty SQLite database without error (2 files)"])

    def test_sql_that_does_not_run_there_is_a_note_that_names_the_file_and_blocks_nothing(self, project):
        self._add(project, "001_refunds.sql", MIGRATION)
        self._add(project, "002_reason.sql", "ALTER TABLE refund ADD COLUMN reason TEXT;\n")

        blocking, notes = infra.migration_reasons(project)

        assert blocking == []
        assert notes[0].startswith("MIGRATIONS (non-blocking): could not be applied to an empty SQLite database (db/migrations/002_reason.sql: no such table: refund)")
        assert '"migration_check_command"' in notes[0]

    def test_the_projects_own_command_is_run_and_must_succeed(self, project, monkeypatch):
        self._add(project, "001_refunds.sql", MIGRATION)
        (project / "gates.json").write_text(json.dumps({"migration_check_command": "alembic upgrade head"}))
        seen = []

        def fake(command, cwd, key):
            seen.append((command, key))
            return attest.CheckResult(name="alembic upgrade head", passed=False, detail="relation \"orders\" does not exist")

        monkeypatch.setattr(attest, "_run_repo_command", fake)

        blocking, _notes = infra.migration_reasons(project)

        assert seen == [("alembic upgrade head", "migration_check_command")]
        assert blocking == ['migration does not apply: alembic upgrade head failed — relation "orders" does not exist']

    def test_migrations_in_code_with_no_command_are_said_to_be_untried(self, project):
        self._add(project, "0002_refunds.py", "def upgrade():\n    op.add_column('orders', sa.Column('refunded', sa.Boolean()))\n")

        assert infra.migration_reasons(project) == ([], [
            'MIGRATIONS (non-blocking): 1 migration files were added and not applied anywhere: name a command that applies them to a '
            'scratch database as "migration_check_command" in gates.json'
        ])

    def test_no_migration_or_no_run_says_nothing(self, project):
        assert infra.migration_reasons(project) == ([], [])
        self._add(project, "002_drop.sql", "DROP TABLE refunds;\n")
        close_run(project, "the user ended it")

        assert infra.migration_reasons(project) == ([], [])

    def test_it_reaches_precommit_and_tells_the_agent_to_stop_and_never_allow_it_itself(self, project, tmp_path, monkeypatch):
        monkeypatch.setattr("pilot_assist_exam_run._home", lambda home=None: tmp_path / "home")
        self._add(project, "002_drop.sql", "DROP TABLE refunds;\n")

        blocking, _notes = fc._pilot_assist_reasons(project, True, True)

        found = [reason for reason in blocking if reason.startswith("migration loses data")]
        assert len(found) == 1
        step = specific_step(found[0])
        assert step not in ("", None, FALLBACK) and "Stop and tell the user" in step and "you never do" in step


class TestTestRunnersOfOtherProjects:
    @pytest.mark.parametrize("marker, program, command", [
        ("go.mod", "go", ["go", "test", "./..."]),
        ("Cargo.toml", "cargo", ["cargo", "test", "--quiet"]),
        ("pom.xml", "mvn", ["mvn", "-q", "test"]),
        ("build.gradle.kts", "gradle", ["gradle", "test", "--quiet"]),
        ("shop.csproj", "dotnet", ["dotnet", "test", "--nologo"]),
        ("Package.swift", "swift", ["swift", "test"]),
        ("mix.exs", "mix", ["mix", "test"]),
    ])
    def test_the_usual_command_is_found_when_its_program_is_installed(self, tmp_path, monkeypatch, marker, program, command):
        (tmp_path / marker).write_text("")
        monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}" if name == program else None)

        assert attest._other_test_command(tmp_path) == command

    def test_a_wrapper_script_in_the_project_is_preferred(self, tmp_path, monkeypatch):
        (tmp_path / "build.gradle").write_text("")
        (tmp_path / "gradlew").write_text("#!/bin/sh\n")
        monkeypatch.setattr("shutil.which", lambda name: None)

        assert attest._other_test_command(tmp_path) == ["./gradlew", "test", "--quiet"]

    def test_a_project_whose_program_is_not_installed_is_still_said_to_have_no_runner(self, tmp_path, monkeypatch):
        (tmp_path / "go.mod").write_text("module shop\n")
        monkeypatch.setattr("shutil.which", lambda name: None)
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)

        result = attest.detect_and_run_tests(tmp_path, {})

        assert result.passed is True and result.detail == "no test runner detected — skipped"

    def test_the_tests_of_a_go_project_are_really_run(self, tmp_path, monkeypatch):
        (tmp_path / "go.mod").write_text("module shop\n")
        monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/go" if name == "go" else None)
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        ran = []
        monkeypatch.setattr(attest, "run_command", lambda command, cwd, timeout=600: ran.append(command) or attest.CheckResult("go test", False, "FAIL shop"))

        result = attest.detect_and_run_tests(tmp_path, {})

        assert ran == [["go", "test", "./..."]] and result.passed is False
