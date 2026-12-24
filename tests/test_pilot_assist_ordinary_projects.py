"""The settings, migration, UI and clean-up checks on files as projects really write them.

Every case here is one that a check got wrong: an ordinary line that was blocked, or lost data that passed.
"""

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))
sys.path.insert(0, str(ROOT))

import pilot_assist_cleanup as cleanup  # noqa: E402
import pilot_assist_code_check as code_check  # noqa: E402
import pilot_assist_feature_log as feature_log  # noqa: E402
import pilot_assist_infra_check as infra  # noqa: E402
import pilot_assist_test_check as test_check  # noqa: E402
import pilot_assist_ui_gate as ui_gate  # noqa: E402
from gate import attest  # noqa: E402
from pilot_assist_prompt import on_prompt  # noqa: E402
from pilot_assist_record import start_run  # noqa: E402


def _git(project, *args):
    return subprocess.run(
        ["git", "-c", "user.name=Ana Torres", "-c", "user.email=ana.torres@example.com", *args],
        cwd=str(project), check=True, capture_output=True, text=True,
    ).stdout


@pytest.fixture
def project(tmp_path):
    project = tmp_path / "shop"
    project.mkdir()
    (project / ".gitignore").write_text(".scratch/\n.session/\n")
    _git(project, "init", "-q")
    _git(project, "add", "-A")
    _git(project, "commit", "-q", "-m", "start")
    start_run(project, "shop work", "prompt")
    return project


def _write(project, relative, text):
    path = project / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _lost(relative, text):
    lines = dict(enumerate(text.split("\n"), start=1))
    return [number for _name, number, _message in infra.destructive(relative, lines, lines)]


def _flaws(relative, text):
    lines = text.split("\n")
    return [number for _name, number, _message in infra.findings(relative, lines, dict(enumerate(lines, start=1)))]


class TestDataLossIsFoundWhateverTheFileIsCalled:
    @pytest.mark.parametrize("name", [
        "migrations/005_drop_down_options.sql", "migrations/006_drop_down.sql", "db/V8__drop_rollback_log.sql", "db/V9__drop_seed_table.sql",
    ])
    def test_a_word_in_the_name_does_not_make_it_the_way_back_or_test_data(self, name):
        assert _lost(name, "DROP TABLE options;") == [1]

    def test_the_same_for_a_migration_in_code(self):
        assert _lost("db/migrate/20240101_remove_drop_down_options.rb", "def change\n  drop_table :options\nend") == [2]

    @pytest.mark.parametrize("name", ["migrations/001_refunds.down.sql", "migrations/001/down.sql", "db/U7__refunds.sql", "db/seeds/users.sql"])
    def test_the_real_way_back_and_seed_folders_stay_exempt(self, name):
        assert _lost(name, "DROP TABLE refunds;") == []

    @pytest.mark.parametrize("sql, line", [
        ("INSERT INTO notes VALUES ('it\\'s fine');\nDROP TABLE users;", 2),
        ("INSERT INTO paths VALUES ('C:\\');\nDROP TABLE users;", 2),
        ("SELECT a FROM t WHERE b #>> '{x}' = 'y'; DROP TABLE users;", 1),
    ])
    def test_quotes_and_operators_of_each_dialect_hide_nothing(self, sql, line):
        assert _lost("migrations/007_users.sql", sql) == [line]

    def test_a_column_dropped_by_sql_in_code_is_found_and_a_constraint_is_not_data(self):
        code = 'def upgrade():\n    op.execute("ALTER TABLE users DROP email")\n    op.execute("ALTER TABLE users DROP CONSTRAINT users_email_key")\n'
        assert _lost("migrations/versions/a1_users.py", code) == [2]

    def test_a_helper_below_the_way_back_is_not_part_of_it(self):
        code = "def upgrade():\n    _clear()\n\n\ndef downgrade():\n    op.drop_table('refunds')\n\n\ndef _clear():\n    op.drop_table('users')\n"
        assert _lost("migrations/versions/a1_users.py", code) == [10]


class TestTheWayBackIsExemptInEveryTool:
    @pytest.mark.parametrize("name, code", [
        ("src/migrations/1-Refunds.ts", "  public async down(queryRunner: QueryRunner): Promise<void> {\n    await queryRunner.query(`DROP TABLE refunds`)\n  }"),
        ("migrations/1_refunds.ts", "export async function down(knex: Knex): Promise<void> {\n  await knex.schema.dropTable('refunds')\n}"),
        ("migrations/1_refunds.ts", "export const down = async (knex) => {\n  await knex.schema.dropTable('refunds')\n}"),
        ("migrations/0007_refunds.py", "operations = [migrations.RunSQL(\n    sql=\"CREATE TABLE x (id int)\",\n    reverse_sql=\"DROP TABLE x\",\n)]"),
        ("db/migrate/2024_refunds.rb", "reversible do |dir|\n  dir.up { create_table :x }\n  dir.down { drop_table :x }\nend"),
        ("db/migrate/2024_refunds.rb", "reversible do |dir|\n  dir.down do\n    drop_table :x\n  end\nend"),
        ("Migrations/2024_Refunds.cs", "    protected override void Down(MigrationBuilder b)\n    {\n        b.DropTable(\"Refunds\");\n    }"),
        ("migrations/versions/a1.py", 'def downgrade():\n    op.execute("""\nDROP TABLE refunds\n""")\n'),
        ("migrations/001_refunds.sql", "-- +goose Up\nCREATE TABLE refunds (id int);\n-- +goose Down\nDROP TABLE refunds;"),
        ("db/migrations/001_refunds.sql", "-- migrate:up\nCREATE TABLE refunds (id int);\n\n-- migrate:down\nDROP TABLE refunds;"),
    ])
    def test_undoing_the_migration_is_not_losing_data(self, name, code):
        assert _lost(name, code) == []

    @pytest.mark.parametrize("name, code, line", [
        ("migrations/001_refunds.sql", "-- +goose Up\nDROP TABLE users;\n-- +goose Down\nDROP TABLE refunds;", 2),
        ("db/migrate/2024_refunds.rb", "reversible do |dir|\n  dir.down { drop_table :x }\nend\ndrop_table :users", 4),
        ("src/migrations/1-Refunds.ts", "  public async down(q) {\n    await q.dropTable('a')\n  }\n\n  public async up(q) {\n    await q.dropTable('users')\n  }", 6),
    ])
    def test_what_the_migration_itself_drops_is_still_found(self, name, code, line):
        assert _lost(name, code) == [line]

    @pytest.mark.parametrize("sql", [
        'CREATE TABLE "new_User" (id INTEGER);\nINSERT INTO "new_User" (id) SELECT id FROM "User";\nDROP TABLE "User";\nALTER TABLE "new_User" RENAME TO "User";',
        "ALTER TABLE users DROP KEY idx_email;",
        "UPDATE items SET price = TRUNCATE(price, 2) WHERE price > 0;",
    ])
    def test_a_table_built_again_an_index_and_a_rounding_function_lose_nothing(self, sql):
        assert _lost("migrations/008_users.sql", sql) == []

    def test_a_table_dropped_with_nothing_copied_out_of_it_is_lost_also_when_another_takes_its_name(self):
        assert _lost("migrations/008_users.sql", 'DROP TABLE "User";\nALTER TABLE "new_User" RENAME TO "User";') == [1]


class TestOrdinarySettingsAreNotSecrets:
    @pytest.mark.parametrize("name, text", [
        ("k8s/app.yaml", "- name: TOKEN_URL\n  value: https://auth.example.com/oauth2/token"),
        ("k8s/app.yaml", "- name: DB_PASSWORD_FILE\n  value: /run/secrets/db1/password"),
        ("locales/de.json", '{"resetPassword": "Zurücksetzen"}'), ("locales/ja.json", '{"resetPassword": "パスワードを再設定"}'),
        ("model.toml", "max_tokens = 128_000"), ("schema/users.sql", "  password VARCHAR2(255) NOT NULL,"),
        ("data/team.yaml", "image: /assets/ana.png"),
        (".github/workflows/ci.yml", "      - run: curl -s https://api.example.com/health?a=1 | python3 -m json.tool"),
    ])
    def test_no_finding(self, name, text):
        assert _flaws(name, text) == []

    def test_a_real_secret_in_the_same_shapes_is_found(self):
        assert _flaws("k8s/app.yaml", "- name: DB_PASSWORD\n  value: hunter2-Xk9q") == [2]
        assert _flaws("locales/de.json", '{"password": "Zur9cksetzen-x1"}') == [1]

    @pytest.mark.parametrize("ports", ["  from_port = 443 # HTTPS\n  to_port = 443 # HTTPS", '  ports = [\n    "80",\n    "443",\n  ]'])
    def test_web_ports_with_a_remark_or_over_several_lines_are_web_ports(self, ports):
        assert _flaws("main.tf", f'ingress {{\n{ports}\n  cidr_blocks = ["0.0.0.0/0"]\n}}') == []

    def test_another_port_among_them_is_found(self):
        assert _flaws("main.tf", 'ingress {\n  ports = [\n    "443",\n    "22",\n  ]\n  cidr_blocks = ["0.0.0.0/0"]\n}') == [6]


class TestWhatWasMissedInSettings:
    def test_the_settings_of_an_environment_called_test_are_checked_and_test_data_is_not(self, project):
        for name in ("environments/test/main.tf", "k8s/overlays/test/db.tf", "tests/fixtures/main.tf", "src/test/resources/main.tf"):
            _write(project, name, "publicly_accessible = true\n")

        assert sorted(name for name, _line, _message in code_check.check_project(project)[0]) == ["environments/test/main.tf", "k8s/overlays/test/db.tf"]

    def test_an_image_is_excused_only_by_the_build_of_its_own_service(self):
        compose = "services:\n  web:\n    build: .\n  db:\n    image: postgres\n"
        assert _flaws("compose.yaml", compose) == [5]
        assert _flaws("compose.yaml", "services:\n  web:\n    image: shop/web\n    ports: ['80:80']\n    build: .\n") == []

    @pytest.mark.parametrize("dockerfile, lines", [
        ("FROM node:20 AS build\nUSER node\nFROM nginx:1.27\nCOPY . .", [3]),
        ("FROM node:20\nUSER node\nUSER root\nCMD node a.js", [1]),
        ("FROM node:20\nUSER node\nRUN curl -sSL https://get.example.com/i.sh \\\n  | bash", [3]),
        ("FROM node:20\nUSER node\nRUN curl -s 'https://get.example.com/i?a=1&b=2' | bash", [3]),
        ("FROM node:20 AS base\nUSER node\nFROM base\nCMD node a.js", []),
        ("FROM node:20\nUSER root\nRUN apt-get update\nUSER node", []),
    ])
    def test_the_user_a_container_ends_as_and_a_piped_script_over_two_lines(self, dockerfile, lines):
        assert _flaws("Dockerfile", dockerfile) == lines


class TestTheChecksStayFast:
    @pytest.mark.parametrize("name, text", [
        ("data.json", '"' + "a-b.c-" * 14_000 + '"'),
        ("migrations/1_x.sql", "ALTER TABLE a ADD b int " * 10_000),
        ("migrations/1_x.sql", "ALTER TABLE a ADD b int;\n" * 30_000),
    ])
    def test_a_huge_line_statement_or_file(self, name, text):
        started = time.monotonic()
        _flaws(name, text)
        _lost(name, text)
        assert time.monotonic() - started < 5


def _controls(project, name, text):
    _write(project, name, text)
    return ui_gate._counted(project).get(name, (0, 0))


class TestAControlIsCountedOnce:
    @pytest.mark.parametrize("name, text, expected", [
        ("src/Save.tsx", '<Button\n  variant="primary"\n  onClick={save}\n>\n  Save\n</Button>\n', (1, 0)),
        ("src/Save.tsx", "<form\n  onSubmit={(event) => save(event)}\n>\n  <input\n    onChange={(e) => a > 3 && set(e)}\n  />\n</form>\n", (0, 2)),
        ("src/useSave.ts", "const onSubmit = async (data: Order) => save(data)\nconst onClick = () => go<Order>()\n", (0, 0)),
        ("src/Card.tsx", "<div\n  className='card'\n  onClick={open}\n>\n", (1, 0)),
        ("src/Save.tsx", '<input\n  type="submit"\n  value="Pay"\n/>\n<input type="hidden" />\n', (1, 0)),
        ("web/page.html", "<!--\n<button>Old</button>\n-->\n<button>New</button>\n", (1, 0)),
        ("lib/page.dart", "// ElevatedButton(onPressed: pay)\n/* TextButton( */\nElevatedButton.icon(onPressed: pay)\n", (1, 0)),
        ("web/upload.html", '<input type="file" accept="image/*">\n<button>Send</button>\n<p>any */* type</p>\n', (1, 1)),
        ("web/js/jquery.min.js", "a='<button>x</button>'\n", (0, 0)), ("dist/app.js", "a='<button>x</button>'\n", (0, 0)),
        ("src/mail/Inbox.tsx", "<button onClick={open}>Open</button>\n", (1, 0)), ("templates/mail/receipt.html", "<a href='x'>Pay</a>\n", (0, 0)),
    ])
    def test_as_people_write_them(self, project, name, text, expected):
        assert _controls(project, name, text) == expected

    def test_a_handler_given_to_an_old_element_is_a_new_control_and_an_edited_button_line_inside_a_tag_is_not(self, project):
        _write(project, "src/Card.tsx", "<div\n  className='card'\n>\n</div>\n<button\n  onClick={open}\n>\n</button>\n")
        _git(project, "add", "-A")
        _git(project, "commit", "-q", "-m", "card")

        assert _controls(project, "src/Card.tsx", "<div\n  className='card'\n  onClick={show}\n>\n</div>\n<button\n  onClick={close}\n>\n</button>\n") == (1, 0)

    def test_many_unclosed_tags_on_one_line_are_read_quickly(self, project):
        started = time.monotonic()
        _controls(project, "web/page.html", "<input " * 20_000)
        assert time.monotonic() - started < 5


class TestTheCleanUpDeletesWhatWasSeen:
    def test_a_file_changed_after_the_list_was_shown_is_kept_and_named(self, project):
        for name in ("docs/a.md", "docs/b.md"):
            _write(project, name, "one\n")
        _git(project, "add", "-A")
        _git(project, "commit", "-q", "-m", "docs")
        cleanup.show(project)
        _write(project, "docs/a.md", "one\ntwo, written after the list\n")

        on_prompt("yes", project)
        done, message = cleanup.delete(project)

        assert (project / "docs" / "a.md").is_file() and not (project / "docs" / "b.md").exists()
        assert not done and "docs/a.md was changed after the list was shown, so it was kept" in message

    def test_every_file_is_on_the_list(self, project):
        for number in range(205):
            _write(project, f"docs/{number}.md", "x\n")
        _git(project, "add", "-A")
        _git(project, "commit", "-q", "-m", "docs")
        _write(project, "z/notes.md", "only here\n")

        shown = cleanup.show(project)

        assert "z/notes.md   (not in git: gone for good)" in shown and " more" not in shown

    @pytest.mark.parametrize("settings, why", [
        ("{not json", "gates.json cannot be read"), ('{"cleanup_keep": "docs/"}', '"cleanup_keep" in gates.json must be a list'),
    ])
    def test_a_keep_list_that_cannot_be_used_stops_it(self, project, settings, why):
        _write(project, "docs/a.md", "x\n")
        _write(project, "gates.json", settings)

        assert why in cleanup.plan(project)["refused"] and cleanup.plan(project)["delete"] == []


class TestTestsThatDidNotRunAreNotTestsThatPassed:
    @pytest.fixture
    def outside_pytest(self, monkeypatch, tmp_path):
        """No program is on PATH. (Each test also takes PYTEST_CURRENT_TEST away: attest runs nothing while it is set.)"""
        (tmp_path / "bin").mkdir()
        monkeypatch.setenv("PATH", str(tmp_path / "bin"))
        return tmp_path / "bin"

    def test_a_project_with_no_go_is_not_said_to_have_passed(self, tmp_path, outside_pytest, monkeypatch):
        monkeypatch.delenv("PYTEST_CURRENT_TEST")
        app = tmp_path / "app"
        app.mkdir()
        (app / "go.mod").write_text("module shop\n")
        result = attest.detect_and_run_tests(app, {})

        assert result.passed and attest.not_run(result.detail)
        assert feature_log._suite((result.passed, result.detail)).startswith("not run (")

    def test_the_test_check_blames_no_test_when_none_could_run(self, project, monkeypatch):
        _write(project, "price.go", "package price\n\nfunc Big(total int) bool {\n\treturn total >= 50\n}\n")
        detail = "go is not installed — tests skipped; set test_command in gates.json to make them count"

        blocking, notes = test_check.check(project, {}, run_tests=lambda: (True, detail))

        assert blocking == [] and "not done, because the project's tests were not run" in notes[0]

    @pytest.mark.parametrize("package", [{"scripts": {"build": "vite build"}}, {"scripts": {"test": 'echo "Error: no test specified" && exit 1'}}])
    def test_a_package_json_without_real_tests_does_not_hide_that_they_did_not_run(self, tmp_path, outside_pytest, package, monkeypatch):
        monkeypatch.delenv("PYTEST_CURRENT_TEST")
        app = tmp_path / "app"
        app.mkdir()
        (app / "package.json").write_text(json.dumps(package))
        (app / "phpunit.xml").write_text("<phpunit/>")

        assert attest.detect_and_run_tests(app, {}).detail.startswith("vendor/bin/phpunit is not installed — tests skipped")

    def test_output_that_is_not_utf8_does_not_crash_the_gate(self, tmp_path):
        result = attest.run_command([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'caf\\xe9 failed'); sys.exit(1)"], tmp_path)

        assert not result.passed and "failed" in result.detail
