"""Infrastructure, settings and migrations in a pilot-assist run, and the test runners of other kinds of project."""

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT))

import pilot_door  # noqa: E402
import pilot_assist_code_check as code_check  # noqa: E402
import pilot_assist_exam_run as runner  # noqa: E402
import pilot_assist_infra_check as infra  # noqa: E402
from gate import attest  # noqa: E402
from next_steps import FALLBACK, specific_step  # noqa: E402
from pilot_assist_record import close_run, start_run  # noqa: E402

GIT = ("git", "-c", "user.name=Ana Torres", "-c", "user.email=ana.torres@example.com")


@pytest.fixture(autouse=True)
def nothing_of_this_machine(monkeypatch):
    """Whoever runs the tests may have keys and database addresses set; the messages name what is held back."""
    for name in runner.held_back():
        monkeypatch.delenv(name)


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


LIVE_KEY = "sk_" + "live_" + "shopMadeUpValue1234"  # put together here so that no file holds a key-shaped text


class TestSecondReviewOfTheSettingsCheck:
    @pytest.mark.parametrize("name", [
        "template.yaml", "cloudformation/template.yml", "k8s/clock.yaml", "deploy/unlock-service.yaml", "config/redlock.yml",
        "terraform/dist/main.tf", ".circleci/config.yml", ".k8s/deploy.yaml",
    ])
    def test_these_files_are_checked_too(self, name):
        assert _found(name, "  DB_PASSWORD: Tr0ub4dor&3-prod") == [(1, SECRET)]

    def test_a_containerfile_and_a_dockerfile_in_a_hidden_tool_folder_are_dockerfiles(self):
        assert infra.kind_of("Containerfile") == "docker" and infra.kind_of(".devcontainer/Dockerfile") == "docker"
        assert infra.kind_of("infra/block-storage.tf") == "terraform"

    @pytest.mark.parametrize("name", ["yarn.lock", "poetry.lock", "pnpm-lock.yaml", ".terraform.lock.hcl", ".terraform/modules/x/main.tf", ".venv/x.cfg"])
    def test_lock_files_and_tool_state_are_still_left_alone(self, name):
        assert infra.kind_of(name) == ""

    @pytest.mark.parametrize("name, source, line", [
        ("deploy/app.yaml", "env:\n  - name: DB_PASSWORD\n    value: hunter2hunter2\n", 3),
        ("deploy/app.yaml", "env:\n  - {name: API_KEY, value: shop-key-7Qm2xLp9}\n", 2),
        ("config/app.yaml", "api-key: shop-payments-key-7Qm2xLp9\n", 1),
        ("config/prod.env", "PASSWORD=HUNTER2\n", 1),
        ("config/app.yaml", "PASSWORD: SUPERSECRET123\n", 1),
        ("config/settings.json", '{"auth": {"token": "abcdef123456"}}\n', 1),
        ("config/app.properties", "db.url=Server=db;Database=shop;User Id=app;Password=Tr0ub4dor3prod;\n", 1),
        ("config/prod.env", "DATABASE_URL=postgres://app:Tr0ub4dor3prod@db.shopcorp.internal/shop\n", 1),
        ("db/init.sql", "CREATE USER app WITH PASSWORD 'Tr0ub4dor3prod';\n", 1),
        ("config/prod.env", "STRIPE_KEY=" + LIVE_KEY + "\n", 1),
        ("config/prod.env", "\ufeffSMTP_PASSWORD=Tr0ub4dor&3-prod\n", 1),
    ])
    def test_secrets_in_these_shapes_are_found(self, name, source, line):
        assert _found(name, source) == [(line, SECRET)]

    @pytest.mark.parametrize("name, line", [
        (".github/workflows/ci.yml", "          POSTGRES_PASSWORD: postgres"),
        (".github/settings.yml", "  secret-scanning: enabled"),
        ("Dockerfile", "ENV TOKEN_EXPIRY_SECONDS=3600000"),
        ("config/app.toml", "token_lifetime = 3600000"),
        ("config/settings.json", '  "access_token_lifetime": 3600000,'),
        ("config/app.yaml", "PASSWORD_HASHER: argon2id"),
        ("config/app.toml", "password_hash = bcrypt_sha256"),
        ("config/model.json", '  "tokenizer": "cl100k_base",'),
        ("config/app.toml", 'token_pattern = "abc[0-9]+def"'),
        ("config/mail.json", '  "password_reset_template": "reset2.html",'),
        ("locales/en.json", '  "forgot_password": "Forgot your password?",'),
        ("api/openapi.yaml", "        token: {type: string}"),
        ("deploy/app.yaml", "  tokenReviewer: system:auth-delegator"),
        ("deploy/app.yaml", "  passwordSecret: db-credentials"),
        ("deploy/app.yaml", "  serviceAccountToken: projected"),
        ("infra/main.tf", "  secret_string = jsonencode({ password = random_password.p.result })"),
        ("config/prod.env", "DATABASE_URL=postgres://app:${DB_PASSWORD}@db/shop"),
        ("config/prod.env", "DB_PASSWORD_ENV=DB_PASSWORD"),
    ])
    def test_these_are_no_secrets(self, name, line):
        assert _found(name, line) == []

    @pytest.mark.parametrize("line", [
        '        privileged: "true"', "        privileged: yes", '    user: "0:0"',
        "      securityContext: {privileged: true, runAsUser: 0}",
    ])
    def test_a_privileged_or_root_container_written_another_way_is_found(self, line):
        assert len(_found("deploy/api.yaml", "spec:\n" + line + "\n")) >= 1

    @pytest.mark.parametrize("source, line", [
        ('resource "aws_vpc_security_group_ingress_rule" "ssh" {\n  cidr_ipv4 = "0.0.0.0/0"\n  from_port = 22\n  to_port = 22\n}\n', 2),
        ('resource "aws_db_instance" "shop" {\n  publicly_accessible = "true"\n}\n', 2),
        ('resource "azurerm_network_security_rule" "ssh" {\n  direction = "Inbound"\n  destination_port_range = "22"\n  source_address_prefix = "*"\n}\n', 4),
    ])
    def test_terraform_written_the_newer_way_is_found(self, source, line):
        assert [number for number, _message in _found("infra/main.tf", source)] == [line]

    @pytest.mark.parametrize("source", [
        'resource "google_compute_firewall" "web" {\n  source_ranges = ["0.0.0.0/0"]\n  allow {\n    protocol = "tcp"\n    ports = ["80", "443"]\n  }\n}\n',
        'data "aws_iam_policy_document" "p" {\n  statement {\n    principals {\n      identifiers = ["AllUsersGroup"]\n    }\n  }\n}\n',
    ])
    def test_ordinary_terraform_is_left_alone(self, source):
        assert _found("infra/main.tf", source) == []

    @pytest.mark.parametrize("line", [
        "RUN wget -qO- https://get.example.org/install.sh | sudo -E bash -",
        'RUN bash -c "$(curl -fsSL https://get.example.org/install.sh)"',
        "RUN bash <(curl -s https://get.example.org/install.sh)",
    ])
    def test_a_script_downloaded_and_run_another_way_is_found(self, line):
        assert _found("Dockerfile", "FROM python:3.12-slim\n" + line + "\nUSER app\n") == [(2, "a script is downloaded and run in one go, unseen")]

    def test_a_dockerfile_that_is_sound_another_way_is_left_alone(self):
        assert _found("Dockerfile", "FROM node:20 as Build\nRUN npm ci\nFROM build AS final\nUSER node\n") == []
        assert _found("Dockerfile", "FROM golang:1.22 AS build\nRUN go build -o /app\nFROM gcr.io/distroless/static-debian12:nonroot\nCOPY --from=build /app /app\n") == []

    def test_an_old_dockerfile_with_two_lines_edited_is_not_asked_for_a_user(self):
        lines = ["FROM python:3.12-slim", "RUN pip install flask==3.0.3", "CMD [\"python\", \"app.py\"]"]

        assert infra.findings("Dockerfile", lines, {2: lines[1], 3: lines[2]}) == []

    def test_a_compose_image_that_is_built_here_needs_no_version(self):
        assert _found("docker-compose.yml", "services:\n  api:\n    build: .\n    image: myapp\n") == []

    def test_settings_that_are_test_data_are_not_checked(self, project):
        for name in ("tests/fixtures/settings.json", "tests/docker-compose.yml", "e2e/.env.test"):
            (project / name).parent.mkdir(parents=True, exist_ok=True)
            (project / name).write_text('"client_secret": "shop-client-9Zx3mNq7"\nDB_PASSWORD=Tr0ub4dor3prod\n')

        assert code_check.checked_at_precommit(project)[0] == []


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

    def _write(self, project, relative, source):
        (project / relative).parent.mkdir(parents=True, exist_ok=True)
        (project / relative).write_text(source)

    @pytest.mark.parametrize("relative, source", [
        ("db/migrations/0001_create.down.sql", "DROP TABLE things;\n"),
        ("db/migrations/0001_create.rollback.sql", "DROP TABLE things;\n"),
        ("db/migrations/U1__create.sql", "DROP TABLE things;\n"),
        ("alembic/versions/a1_things.py", "def upgrade():\n    op.create_table('things')\n\n\ndef downgrade():\n    op.drop_table('things')\n"),
        ("migrations/20260101_things.js", "exports.up = (knex) => knex.schema.createTable('things');\nexports.down = (knex) => knex.schema.dropTable('things');\n"),
        ("db/migrate/20260101_things.rb", "class Things < ActiveRecord::Migration[7.1]\n  def up\n    create_table :things\n  end\n\n  def down\n    drop_table :things\n  end\nend\n"),
        ("db/migrations/002_nickname.sql", "ALTER TABLE users ALTER COLUMN nickname DROP NOT NULL;\n"),
        ("db/migrations/002_email.sql", "ALTER TABLE users DROP CONSTRAINT users_email_key;\nALTER TABLE users ALTER COLUMN plan DROP DEFAULT;\n"),
        ("db/migrations/002_note.sql", "ALTER TABLE users ADD COLUMN note TEXT; -- then drop table later\nINSERT INTO notes VALUES ('drop table users');\n"),
        ("queries/users.sql", "-- name: DeleteUser :exec\nDELETE FROM users\nWHERE id = $1;\n"),
        ("tests/fixtures/reset.sql", "DROP TABLE IF EXISTS users;\n"),
        ("src/versions/api.py", "def clear(cache, name):\n    cache.drop_table(name)\n"),
    ])
    def test_a_way_back_a_constraint_a_query_file_and_a_remark_lose_no_data(self, project, relative, source):
        self._write(project, relative, source)

        assert infra.migration_reasons(project)[0] == []

    @pytest.mark.parametrize("relative, source, line", [
        ("database/migrations/2026_drop_users.php", "<?php\nSchema::dropIfExists('users');\n", 2),
        ("db/changelog/007-users.xml", '<changeSet id="7" author="ana">\n  <dropTable tableName="users"/>\n</changeSet>\n', 2),
        ("db/changelog/007-users.yaml", "databaseChangeLog:\n  - changeSet:\n      changes:\n        - dropTable:\n            tableName: users\n", 4),
        ("migrations/20260101_users.js", "exports.up = (knex) => knex.schema.dropTableIfExists('users');\n", 1),
        ("alembic/versions/a2_wipe.py", 'def upgrade():\n    op.execute("DELETE FROM users")\n', 2),
        ("Migrations/20260101_Wipe.cs", 'migrationBuilder.Sql("DELETE FROM Users");\n', 1),
        ("db/migrate/20260101_contact.rb", "class Contact < ActiveRecord::Migration[7.1]\n  def change\n    remove_columns :users, :email, :phone\n  end\nend\n", 3),
        ("db/migrate/20260102_contact.rb", "class Contact < ActiveRecord::Migration[7.1]\n  def change\n    change_table :users do |t|\n      t.remove :email\n    end\n  end\nend\n", 4),
        ("db/migrations/003_email.sql", "ALTER TABLE users\n  DROP email;\n", 1),
        ("db/migrations/003_wipe.sql", "DELETE FROM users WHERE 1=1;\n", 1),
        ("db/migrations/004_wipe.sql", "DELETE FROM public.users u;\n", 1),
        ("db/migrations/005_drop.sql", "/* tidy up */ DROP TABLE users;\n", 1),
        ("sql/reseed_migration.sql", "DROP TABLE users;\n", 1),
    ])
    def test_the_other_ways_of_throwing_data_away_block_too(self, project, relative, source, line):
        self._write(project, relative, source)

        blocking, _notes = infra.migration_reasons(project)

        assert len(blocking) == 1 and blocking[0].startswith(f"migration loses data: 1 changes — {relative}:{line} "), blocking

    def test_the_sqlite_try_never_writes_a_file_and_does_not_skip_a_name_that_only_holds_the_word_down(self, project, monkeypatch):
        monkeypatch.chdir(project)
        self._add(project, "001_refunds.sql", MIGRATION)
        self._add(project, "002_download_counts.sql", "THIS IS NOT SQL;\n")
        self._add(project, "003_attach.sql", "ATTACH DATABASE 'attached_by_check.db' AS other;\n")

        blocking, notes = infra.migration_reasons(project)

        assert blocking == [] and "db/migrations/002_download_counts.sql" in notes[0]
        (project / "db" / "migrations" / "002_download_counts.sql").write_text("SELECT 1;\n")
        blocking, notes = infra.migration_reasons(project)
        assert "db/migrations/003_attach.sql: it attaches or writes another database file, so it was not tried" in notes[0]
        assert not list(project.rglob("attached_by_check.db"))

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

        def fake(project_dir, ask, seconds, environment=None):
            seen.append((ask["command"], ask["key"]))
            return "alembic upgrade head", False, "relation \"orders\" does not exist"

        monkeypatch.setattr("pilot_assist_exam_run.ask_attest", fake)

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

        blocking, _notes = pilot_door.precommit_reasons(project, True, True)

        found = [reason for reason in blocking if reason.startswith("migration loses data")]
        assert len(found) == 1
        step = specific_step(found[0])
        assert step not in ("", None, FALLBACK) and "Stop and tell the user" in step and "you never do" in step


class TestTestRunnersOfOtherProjects:
    @pytest.mark.parametrize("marker, program, command", [
        ("go.mod", "go", ["go", "test", "./..."]),
        ("Cargo.toml", "cargo", ["cargo", "test"]),
        ("pom.xml", "mvn", ["mvn", "-q", "test"]),
        ("build.gradle.kts", "gradle", ["gradle", "test"]),
        ("shop.csproj", "dotnet", ["dotnet", "test", "--nologo"]),
        ("Package.swift", "swift", ["swift", "test"]),
        ("mix.exs", "mix", ["mix", "test"]),
    ])
    def test_the_usual_command_is_found_when_its_program_is_installed(self, tmp_path, monkeypatch, marker, program, command):
        (tmp_path / marker).write_text("")
        monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}" if name == program else None)

        assert attest._test_command_for(tmp_path) == command

    def test_a_wrapper_script_in_the_project_is_preferred(self, tmp_path, monkeypatch):
        (tmp_path / "build.gradle").write_text("")
        (tmp_path / "gradlew").write_text("#!/bin/sh\n")
        (tmp_path / "gradlew").chmod(0o755)
        monkeypatch.setattr("shutil.which", lambda name: None)

        assert attest._test_command_for(tmp_path) == ["./gradlew", "test"]

    def test_a_project_whose_program_is_not_installed_is_still_said_to_have_no_runner(self, tmp_path, monkeypatch):
        (tmp_path / "go.mod").write_text("module shop\n")
        monkeypatch.setattr("shutil.which", lambda name: None)
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)

        result = attest.detect_and_run_tests(tmp_path, {})

        assert result.passed is True
        assert result.detail == "go is not installed — tests skipped; set test_command in gates.json to make them count"

    def test_a_folder_with_no_project_in_it_still_has_no_runner(self, tmp_path, monkeypatch):
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)

        assert attest.detect_and_run_tests(tmp_path, {}).detail == "no test runner detected — skipped"

    @pytest.mark.parametrize("marker, program, command", [
        ("phpunit.xml", "vendor/bin/phpunit", ["vendor/bin/phpunit"]),
        (".rspec", "bundle", ["bundle", "exec", "rspec"]),
        ("go.mod", "go", ["go", "test", "./..."]),
    ])
    def test_a_package_json_with_no_test_script_does_not_hide_the_projects_real_tests(self, tmp_path, monkeypatch, marker, program, command):
        (tmp_path / "package.json").write_text(json.dumps({"scripts": {"build": "vite build"}}))
        (tmp_path / marker).write_text("")
        if "/" in program:
            (tmp_path / program).parent.mkdir(parents=True)
            (tmp_path / program).write_text("#!/bin/sh\nexit 1\n")
        monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}" if name == program else None)
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        ran = []
        monkeypatch.setattr(attest, "run_command", lambda cmd, cwd, timeout=600: ran.append(cmd) or attest.CheckResult("tests", False, "1 failed"))

        result = attest.detect_and_run_tests(tmp_path, {})

        assert ran == [command] and result.passed is False

    @pytest.mark.parametrize("package", ['{"scripts": {"test": "vitest run"}}', "{not json"])
    def test_a_javascript_project_gets_the_command_it_always_got(self, tmp_path, monkeypatch, package):
        (tmp_path / "package.json").write_text(package)
        monkeypatch.setattr("shutil.which", lambda name: None)
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        ran = []
        monkeypatch.setattr(attest, "run_command", lambda cmd, cwd, timeout=600: ran.append(cmd) or attest.CheckResult("tests", True))

        attest.detect_and_run_tests(tmp_path, {})

        assert ran == [["npm", "test", "--if-present"]]

    def test_a_wrapper_script_that_may_not_be_run_fails_the_check_and_does_not_crash_the_gate(self, tmp_path):
        (tmp_path / "gradlew").write_text("#!/bin/sh\nexit 0\n")
        (tmp_path / "gradlew").chmod(0o644)

        result = attest.run_command(["./gradlew", "test", "--quiet"], tmp_path)

        assert result.passed is False and "Permission denied" in result.detail

    def test_the_tests_of_a_go_project_are_really_run(self, tmp_path, monkeypatch):
        (tmp_path / "go.mod").write_text("module shop\n")
        monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/go" if name == "go" else None)
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        ran = []
        monkeypatch.setattr(attest, "run_command", lambda command, cwd, timeout=600: ran.append(command) or attest.CheckResult("go test", False, "FAIL shop"))

        result = attest.detect_and_run_tests(tmp_path, {})

        assert ran == [["go", "test", "./..."]] and result.passed is False


class TestWhatABreakageMustNotGetPast:
    """Each of these passed with the code broken on purpose in the third review."""

    def test_a_crash_in_the_migration_check_blocks_and_is_not_read_as_no_finding(self, project, monkeypatch):
        (project / "db" / "migrations").mkdir(parents=True)
        (project / "db" / "migrations" / "002_drop.sql").write_text("DROP TABLE refunds;\n")
        monkeypatch.setattr(infra, "destructive", lambda *args: 1 / 0)

        blocking, notes = infra.migration_reasons(project)

        assert notes == [] and len(blocking) == 1
        assert blocking[0].startswith("The migration check could not be done (ZeroDivisionError")

    def test_the_notes_of_the_migration_check_and_the_ui_gate_reach_the_precommit_report(self, project, tmp_path, monkeypatch):
        monkeypatch.setattr("pilot_assist_exam_run._home", lambda home=None: tmp_path / "home")
        (project / "db" / "migrations").mkdir(parents=True)
        (project / "db" / "migrations" / "001_refunds.sql").write_text(MIGRATION)
        (project / "gates.json").write_text(json.dumps({"pilot_assist_ui_gate": False}))

        _blocking, notes = pilot_door.precommit_reasons(project, True, True)

        assert any(note.startswith("MIGRATIONS (non-blocking): applied to an empty SQLite database") for note in notes)
        assert any(note.startswith("UI GATE (non-blocking): switched off") for note in notes)

    @pytest.mark.parametrize("line, flawed", [
        ("        allowPrivilegeEscalation: true", True), ("        allowPrivilegeEscalation: false", False),
        ("      run: curl -sSL https://get.example.org/install.sh | bash", True),
    ])
    def test_yaml_flaws_one_by_one(self, line, flawed):
        assert bool(_found("deploy/api.yaml", "spec:\n" + line + "\n")) is flawed

    def test_user_root_is_no_user_and_a_digest_is_a_fixed_version(self):
        assert [message for _n, message in _found("Dockerfile", "FROM python:3.12-slim\nUSER root\n")] == [
            "the container runs as root: its last USER line says so"]
        assert _found("Dockerfile", "FROM python@sha256:0f1e2d3c4b5a69788796a5b4c3d2e1f00f1e2d3c4b5a69788796a5b4c3d2e1f0\nUSER app\n") == []

    def test_a_terraform_block_is_read_from_the_whole_file_when_one_line_was_added(self):
        lines = 'resource "aws_security_group" "db" {\n  ingress {\n    from_port = 5432\n    to_port = 5432\n    cidr_blocks = ["0.0.0.0/0"]\n  }\n}\n'.splitlines()

        assert [number for _name, number, _message in infra.findings("infra/network.tf", lines, {5: lines[4]})] == [5]
        assert infra.findings("infra/network.tf", [], {5: lines[4]}) == []

    def test_only_true_allows_a_destructive_migration(self, project):
        (project / "db" / "migrations").mkdir(parents=True)
        (project / "db" / "migrations" / "002_drop.sql").write_text("DROP TABLE refunds;\n")
        (project / "gates.json").write_text(json.dumps({"pilot_assist_destructive_migrations": "yes"}))

        assert len(infra.migration_reasons(project)[0]) == 1

    def test_the_wrapper_comes_before_the_program_and_every_runner_has_its_entry(self, tmp_path, monkeypatch):
        monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
        for marker, wrapper, command in (("build.gradle", "gradlew", ["./gradlew", "test"]), ("pom.xml", "mvnw", ["./mvnw", "-q", "test"])):
            folder = tmp_path / wrapper
            folder.mkdir()
            (folder / marker).write_text("")
            (folder / wrapper).write_text("#!/bin/sh\n")
            (folder / wrapper).chmod(0o755)
            assert attest._test_command_for(folder) == command
        for marker, command in ((".rspec", ["bundle", "exec", "rspec"]), ("shop.sln", ["dotnet", "test", "--nologo"]), ("shop.fsproj", ["dotnet", "test", "--nologo"])):
            folder = tmp_path / marker.replace(".", "_")
            folder.mkdir()
            (folder / marker).write_text("")
            assert attest._test_command_for(folder) == command
        php = tmp_path / "php"
        (php / "vendor" / "bin").mkdir(parents=True)
        (php / "phpunit.xml").write_text("")
        (php / "vendor" / "bin" / "phpunit").write_text("#!/bin/sh\n")
        assert attest._test_command_for(php) == ["vendor/bin/phpunit"]


class TestThirdReview:
    def _add(self, project, name, text):
        path = project / "db" / "migrations" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    @pytest.mark.parametrize("name", ["010_drop_users_down.sql", "010_drop_users_undo.sql", "010_drop_users_rollback.sql"])
    def test_a_name_that_only_ends_like_a_way_back_is_a_migration_like_any_other(self, project, name):
        self._add(project, name, "DROP TABLE users;\n")

        assert infra.migration_reasons(project)[0][0].startswith("migration loses data: 1 changes")

    @pytest.mark.parametrize("name, up", [("010_users_down.sql", "010_users_up.sql"), ("010_users_down.sql", "010_users.sql"), ("010_users.down.sql", None)])
    def test_the_way_back_of_a_migration_that_is_there_is_not(self, project, name, up):
        self._add(project, name, "DROP TABLE users;\n")
        if up:
            self._add(project, up, "CREATE TABLE users (id int);\n")

        assert infra.migration_reasons(project)[0] == []

    def test_a_very_large_migration_is_read_like_any_other(self, project):
        self._add(project, "011_load.sql", "INSERT INTO users (id, name) VALUES (1, 'Maria Garcia');\n" * 40_000 + "DROP TABLE users;\n")
        started = time.monotonic()

        blocking, _notes = infra.migration_reasons(project)

        assert "011_load.sql:40001" in blocking[0]
        assert time.monotonic() - started < 20

    def test_one_too_large_even_for_that_blocks_instead_of_passing_unread(self, project, monkeypatch):
        monkeypatch.setattr(infra, "MAX_MIGRATION_BYTES", 100)
        self._add(project, "011_load.sql", "SELECT 1;\n" * 40)

        blocking, _notes = infra.migration_reasons(project)

        assert blocking == ["migration not read: db/migrations/011_load.sql is too large to be checked for lost data; split it"]

    @pytest.mark.parametrize("sql, lost", [
        ("DO $$ BEGIN EXECUTE 'DROP TABLE users'; END $$;", True), ("PREPARE s FROM 'DROP TABLE users';", True),
        ("DO $$ BEGIN EXECUTE format('ALTER TABLE %I DROP COLUMN email', t); END $$;", True),
        ("DO $$ BEGIN EXECUTE 'CREATE TABLE users (id int)'; END $$;", False), ("INSERT INTO notes VALUES ('never EXECUTE a DROP TABLE');", False),
    ])
    def test_sql_run_from_a_text_is_read_too(self, sql, lost):
        assert bool(infra.destructive("db/migrations/012_x.sql", {1: sql}, {1: sql})) is lost

    def test_a_long_way_back_is_read_at_once(self):
        lines = dict(enumerate(["def downgrade():"] + ["    op.drop_table('x')"] * 40_000, start=1))
        started = time.monotonic()

        assert len(infra._down_lines(lines)) == 40_001
        assert time.monotonic() - started < 1

    def test_the_command_does_not_get_the_users_database_unless_gates_json_names_one(self, project, monkeypatch):
        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.setenv("DATABASE_URL", "postgres://shop:hunter2@db.example.com/shop")
        self._add(project, "001_x.sql", "SELECT 1;\n")
        tool = project / "node_modules" / ".bin" / "jest"  # a program of the project that gates.json may name
        tool.parent.mkdir(parents=True)
        tool.write_text('#!/bin/sh\necho "database: $DATABASE_URL" >&2\ntest -n "$DATABASE_URL"\n')
        tool.chmod(0o755)
        settings = {"migration_check_command": "node_modules/.bin/jest"}
        (project / "gates.json").write_text(json.dumps(settings))

        blocking, _notes = infra.migration_reasons(project)
        (project / "gates.json").write_text(json.dumps({**settings, "migration_check_env": {"DATABASE_URL": "sqlite:///scratch.db"}}))
        allowed, notes = infra.migration_reasons(project)

        assert blocking[0].startswith("migration does not apply: node_modules/.bin/jest failed — database:")
        assert "DATABASE_URL" in blocking[0].split("held back")[1] and "migration_check_env" in blocking[0] and "hunter2" not in blocking[0]
        assert allowed == [] and "applied the migrations to the scratch database" in notes[0]
