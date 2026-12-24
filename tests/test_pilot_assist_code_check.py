"""The pilot-assist code check: common errors and security flaws on the lines a run added.

A script that reads the added lines from git and holds each against a table of patterns, the same
way for every language. A finding blocks precommit; lines the run did not change, and tests, are
left alone.
"""

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks"))

import pilot_door  # noqa: E402
import pilot_assist_code_check as code_check  # noqa: E402
from next_steps import FALLBACK, specific_step  # noqa: E402
import pilot_assist_record as work_record  # noqa: E402
from pilot_assist_record import close_run, start_run  # noqa: E402

GIT = ("git", "-c", "user.name=Ana Torres", "-c", "user.email=ana.torres@example.com")
NULL_USE = "used at once"

FLAGGED = [
    # a null used as if it never were
    ("orders/parse.py", 'order_id = re.match(r"ORD-(\\d+)", reference).group(1)', "match()/search() gives None"),
    ("orders/parse.py", "year = DATE_PATTERN.search(line).group('year')", "match()/search() gives None"),
    ("orders/view.py", 'city = customer.get("address")["city"]', ".get() gives None when the key is missing"),
    ("orders/view.py", 'name = payload.get("user").get("name").strip()', ".get() gives None when the key is missing"),
    ("orders/settings.py", 'region = os.getenv("SHOP_REGION").lower()', "os.getenv() gives None"),
    ("web/cart.js", "const total = document.querySelector('#cart-total').textContent;", "a lookup in the page gives null"),
    ("web/cart.ts", "const price = items.find(item => item.sku === sku).price;", "find()/match() gives nothing"),
    ("web/cart.ts", "const major = version.match(/^(\\d+)\\./)[1];", "find()/match() gives nothing"),
    ("web/session.js", "const user = JSON.parse(localStorage.getItem('user'));", "getItem() gives null"),
    ("web/cart.ts", "const email = order.customer!.email;", "`!` tells the compiler"),
    ("app/Cart.kt", "val total = cart.items!!.sumOf { it.price }", "`!!` crashes when the value is null"),
    ("ios/Cart.swift", "let total = cart.total!.formatted()", "a forced unwrap crashes"),
    ("ios/Cart.swift", "let order = try! decoder.decode(Order.self, from: data)", "a forced unwrap crashes"),
    ("src/cart.rs", "let total = parse_total(&line).unwrap();", "unwrap() panics"),
    ("src/Cart.java", "String city = customers.stream().filter(c -> c.id == id).findFirst().get().getCity();", "Optional.get() throws"),
    ("src/Cart.java", "String city = addresses.get(customerId).getCity();", "a map's get() gives null"),
    ("src/Cart.cs", "var city = customers.FirstOrDefault(c => c.Id == id).City;", "...OrDefault() gives null"),
    ("app/cart.rb", "city = Customer.find_by(email: email).address", "find/match gives nil"),
    ("src/Cart.php", "$city = $customers->find($id)->city;", "find()/first() gives null"),
    ("cart/load.go", "order, _ := store.Load(orderID)", "the error this call returns is thrown away"),
    # common errors
    ("orders/sync.py", "    except:", "this except hides every error"),
    ("orders/sync.py", "    except Exception: pass", "this except hides every error"),
    ("web/sync.js", "try { await save(order); } catch (error) {}", "this catch hides every error"),
    ("src/Sync.java", "} catch (IOException e) { }", "this catch hides every error"),
    ("orders/basket.py", "def add_item(item, basket=[]):", "a list, dict or set as a default argument"),
    ("orders/basket.py", 'if status is "paid":', "`is` compares identity"),
    # security flaws
    ("orders/settings.py", 'PAYMENTS_API_KEY = "shop-payments-key-7Qm2xLp9"', "a password, key or token is written into the code"),
    ("web/config.js", "const dbPassword = 'Tr0ub4dor&3';", "a password, key or token is written into the code"),
    ("config/app.rb", 'secret_token: "9f86d081884c7d659a2feaa0c55ad015"', "a password, key or token is written into the code"),
    ("src/Config.java", 'private static final String API_TOKEN = "shop-api-token-4Kd8vRt1";', "a password, key or token"),
    ("deploy/key.py", 'KEY = """-----BEGIN RSA PRIVATE KEY-----', "a private key is written into the code"),
    ("orders/store.py", 'cursor.execute(f"SELECT total FROM orders WHERE id = {order_id}")', "SQL built by putting values into the text"),
    ("orders/store.py", 'query = "SELECT * FROM orders WHERE email = \'%s\'" % email', "SQL built by putting values into the text"),
    ("web/store.js", "db.query(`DELETE FROM orders WHERE id = ${req.params.id}`);", "SQL built by putting values into the text"),
    ("src/Store.java", 'String sql = "SELECT * FROM orders WHERE email = \'" + email + "\'";', "SQL built by putting values into the text"),
    ("src/Store.php", '$sql = "SELECT * FROM orders WHERE id = $id";', "SQL built by putting values into the text"),
    ("orders/rules.py", "discount = eval(rule_text)", "eval() runs whatever text it is given"),
    ("web/rules.js", "const discount = eval(req.body.rule);", "eval() runs whatever text it is given"),
    ("orders/export.py", 'subprocess.run(f"zip {name}.zip {name}.csv", shell=True)', "shell=True lets a value"),
    ("orders/export.py", 'os.system("rm -rf " + folder)', "os.system() with a command built from a value"),
    ("web/export.js", "exec(`convert ${req.query.file} out.png`);", "exec() with a command built from a value"),
    ("src/export.php", "system('convert ' . $file . ' out.png');", "a shell command built from a value"),
    ("orders/cache.py", "basket = pickle.loads(request.data)", "this runs code hidden in the data it loads"),
    ("orders/cache.py", "settings = yaml.load(handle)", "yaml.load() without a safe loader"),
    ("orders/client.py", "response = requests.post(url, json=order, verify=False)", "this switches the certificate check off"),
    ("web/client.js", "const agent = new https.Agent({ rejectUnauthorized: false });", "this switches the certificate check off"),
    ("cart/client.go", "tls := &tls.Config{InsecureSkipVerify: true}", "this switches the certificate check off"),
    ("web/cart.js", "banner.innerHTML = 'Welcome back, ' + user.name;", "a page built from an unescaped value"),
    ("web/Cart.jsx", "<div dangerouslySetInnerHTML={{ __html: order.note }} />", "a page built from an unescaped value"),
    ("deploy/install.sh", "chmod 777 /var/shop/uploads", "mode 777 lets every account"),
    ("orders/export.py", "os.chmod(path, 0o777)", "mode 777 lets every account"),
    ("orders/export.py", "name = tempfile.mktemp()", "tempfile.mktemp() gives a name another program can take"),
    ("orders/server.py", 'app.run(host="0.0.0.0", debug=True)', "debug=True on a server"),
    ("orders/reset.py", "reset_token = str(random.randint(100000, 999999))", "a secret made with an ordinary random generator"),
    ("web/reset.js", "const resetToken = Math.random().toString(36).slice(2);", "a secret made with an ordinary random generator"),
]

CLEAN = [
    ("orders/parse.py", 'found = re.match(r"ORD-(\\d+)", reference)'),
    ("orders/view.py", 'city = customer.get("address", {}).get("city", "")'),
    ("orders/view.py", 'address = customer.get("address")'),
    ("orders/client.py", 'total = requests.get(f"{base}/orders/{order_id}", timeout=5).json()["total"]'),
    ("orders/client.py", 'status = client.get("/health").status_code'),
    ("orders/settings.py", 'region = os.getenv("SHOP_REGION", "eu").lower()'),
    ("orders/settings.py", 'STRIPE_API_KEY = os.environ["STRIPE_API_KEY"]'),
    ("orders/settings.py", 'API_KEY_HEADER = "X-Api-Key"'),
    ("orders/settings.py", 'PASSWORD_ENV = "SHOP_DB_PASSWORD"'),
    ("orders/settings.py", 'password = "<your password here>"'),
    ("orders/forms.py", 'password_field = "password"'),
    ("orders/forms.py", 'error = "The password must be at least 12 characters"'),
    ("orders/store.py", 'cursor.execute("SELECT total FROM orders WHERE id = ?", (order_id,))'),
    ("orders/store.py", 'log.info("Select a shipping option from the list for %s", order_id)'),
    ("orders/rules.py", "discount = ast.literal_eval(rule_text)"),
    ("orders/export.py", 'subprocess.run(["zip", f"{name}.zip", f"{name}.csv"], check=True)'),
    ("orders/cache.py", "settings = yaml.safe_load(handle)"),
    ("orders/cache.py", "settings = yaml.load(handle, Loader=yaml.SafeLoader)"),
    ("orders/sync.py", "    except ConnectionError as error:"),
    ("orders/basket.py", "def add_item(item, basket=None):"),
    ("orders/basket.py", "if status is None:"),
    ("orders/basket.py", "if discount is not None and total != 0:"),
    ("orders/basket.py", "# os.system('rm -rf ' + folder) was removed in 2.1"),
    ("orders/basket.py", 'MAX_ITEMS = 30  # a basket longer than this is "large"'),
    ("web/cart.js", "const limit = 30; // eval(rule) was removed in 2.1"),
    ("orders/settings.py", 'TOKEN_TYP = "GATE+JWT"'),
    ("orders/reset.py", "reset_token = secrets.token_urlsafe(32)"),
    ("web/cart.js", "const total = document.querySelector('#cart-total')?.textContent ?? '';"),
    ("web/cart.ts", "const price = items.find(item => item.sku === sku)?.price ?? 0;"),
    ("web/cart.ts", "if (order.total !== previous.total) { render(order); }"),
    ("web/cart.js", "banner.textContent = 'Welcome back, ' + user.name;"),
    ("web/cart.js", "banner.innerHTML = '';"),
    ("web/sync.js", "try { await save(order); } catch (error) { log.error(error); }"),
    ("web/api.js", "const order = await fetch(url).then(response => response.json());"),
    ("app/Cart.kt", "val total = cart.items?.sumOf { it.price } ?: 0"),
    ("app/Cart.kt", "if (a != b) return"),
    ("ios/Cart.swift", "guard let total = cart.total else { return }"),
    ("ios/Cart.swift", "if total != previous { render() }"),
    ("src/cart.rs", "let total = parse_total(&line)?;"),
    ("src/Cart.java", 'String city = customers.stream().filter(c -> c.id == id).findFirst().map(Customer::getCity).orElse("");'),
    ("src/Cart.cs", "var city = customers.FirstOrDefault(c => c.Id == id)?.City;"),
    ("cart/load.go", "order, err := store.Load(orderID)"),
    ("orders/export.py", 'os.system("clear")'),
    ("web/cart.js", "if (banner.innerHTML === previous) { return; }"),
    ("deploy/install.sh", "chmod 640 /var/shop/uploads/config"),
]


class TestALine:
    @pytest.mark.parametrize("path, line, finding", FLAGGED)
    def test_a_flaw_on_the_line_is_found_and_says_what_to_do(self, path, line, finding):
        found = code_check.check_line(path, line)

        assert len(found) == 1, found
        assert found[0].startswith(finding)
        assert ". " in found[0], "every finding says what is wrong and then what to do"

    @pytest.mark.parametrize("path, line", CLEAN)
    def test_sound_code_is_left_alone(self, path, line):
        assert code_check.check_line(path, line) == []

    def test_a_null_finding_says_the_value_is_used_at_once(self):
        assert NULL_USE in code_check.check_line("orders/view.py", 'city = customer.get("address")["city"]')[0]

    def test_a_pattern_for_one_language_is_not_applied_to_another(self):
        assert code_check.check_line("src/Cart.java", "if (!!ready) { start(); }") == []
        assert code_check.check_line("app/Cart.kt", "val ready = flags!!") != []


@pytest.fixture
def shop(tmp_path):
    """A committed project with one flaw already in it, and an open pilot-assist run."""
    project = tmp_path / "shop"
    (project / "orders").mkdir(parents=True)
    (project / "orders" / "store.py").write_text(
        "def total(cursor, order_id):\n"
        '    cursor.execute(f"SELECT total FROM orders WHERE id = {order_id}")\n'
        "    return cursor.fetchone()[0]\n"
    )
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    subprocess.run(["git", "add", "-A"], cwd=project, check=True)
    subprocess.run([*GIT, "commit", "-q", "-m", "orders store"], cwd=project, check=True)
    start_run(project, "show the customer's city on the order page", "prompt")
    return project


class TestAtPrecommit:
    def test_a_flaw_on_an_added_line_blocks_and_names_file_line_and_fix(self, shop):
        (shop / "orders" / "view.py").write_text('def city(customer):\n    return customer.get("address")["city"]\n')

        blocking, notes = code_check.checked_at_precommit(shop)

        assert blocking == [
            "code check: 1 findings on added lines — orders/view.py:2 .get() gives None when the key is missing, "
            "and its result is used at once. Handle the missing case before using the value"
        ]
        assert notes == ["CODE CHECK (non-blocking): the added lines of 1 source and settings files were checked for common errors and security flaws"]

    def test_a_flaw_that_was_there_before_the_run_is_left_alone(self, shop):
        with (shop / "orders" / "store.py").open("a") as handle:
            handle.write("\n\ndef count(cursor):\n    cursor.execute(\"SELECT COUNT(*) FROM orders\")\n    return cursor.fetchone()[0]\n")

        assert code_check.checked_at_precommit(shop)[0] == []

    def test_a_flaw_added_to_an_existing_file_is_found_at_its_line(self, shop):
        with (shop / "orders" / "store.py").open("a") as handle:
            handle.write("\n\ndef remove(cursor, order_id):\n    cursor.execute(\"DELETE FROM orders WHERE id = \" + order_id)\n")

        blocking, _notes = code_check.checked_at_precommit(shop)

        assert blocking[0].startswith("code check: 1 findings on added lines — orders/store.py:7 SQL built by putting values into the text")

    def test_code_in_any_language_is_checked_the_same_way(self, shop):
        (shop / "web").mkdir()
        (shop / "web" / "cart.ts").write_text("export const price = (items: Item[], sku: string) => items.find(i => i.sku === sku).price;\n")
        (shop / "app").mkdir()
        (shop / "app" / "Cart.kt").write_text("fun total(cart: Cart) = cart.items!!.sumOf { it.price }\n")

        blocking, _notes = code_check.checked_at_precommit(shop)

        assert blocking[0].startswith("code check: 2 findings on added lines — app/Cart.kt:1 `!!` crashes")
        assert "; web/cart.ts:1 find()/match() gives nothing" in blocking[0]

    def test_tests_and_files_that_are_not_code_are_not_checked(self, shop):
        (shop / "tests").mkdir()
        (shop / "tests" / "test_view.py").write_text('def test_city():\n    password = "Tr0ub4dor&3"\n    assert eval(password)\n')
        (shop / "README.md").write_text('Set `password = "Tr0ub4dor&3"` in your shell.\n')

        blocking, notes = code_check.checked_at_precommit(shop)

        assert blocking == []
        assert notes[0].startswith("CODE CHECK (non-blocking): the added lines of 0 source and settings files")

    def test_more_than_ten_findings_are_counted_and_the_first_ten_listed(self, shop):
        (shop / "orders" / "rules.py").write_text("".join(f"rule_{n} = eval(text_{n})\n" for n in range(12)))

        blocking, _notes = code_check.checked_at_precommit(shop)

        assert blocking[0].startswith("code check: 12 findings on added lines — orders/rules.py:1 eval()")
        assert blocking[0].count("orders/rules.py:") == 10 and blocking[0].endswith("; and 2 more")

    def test_outside_a_run_nothing_is_checked(self, shop):
        (shop / "orders" / "rules.py").write_text("discount = eval(rule_text)\n")
        close_run(shop, "the user ended it")

        assert code_check.checked_at_precommit(shop) == ([], [])

    def test_the_user_can_switch_it_off_in_gates_json(self, shop):
        (shop / "orders" / "rules.py").write_text("discount = eval(rule_text)\n")
        (shop / "gates.json").write_text(json.dumps({"mode": "default", "pilot_assist_code_check": False}))

        assert code_check.checked_at_precommit(shop) == (
            [], ['CODE CHECK (non-blocking): switched off for this project ("pilot_assist_code_check": false in gates.json)'],
        )

    def test_a_project_with_no_commit_yet_is_checked_whole(self, tmp_path):
        project = tmp_path / "new"
        project.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        (project / "rules.py").write_text("discount = eval(rule_text)\n")
        start_run(project, "discount rules", "prompt")

        assert code_check.checked_at_precommit(project)[0][0].startswith("code check: 1 findings on added lines — rules.py:1 eval()")

    def test_a_crash_while_checking_blocks(self, shop, monkeypatch):
        monkeypatch.setattr(code_check, "check_project", lambda project: 1 / 0)

        blocking, _notes = code_check.checked_at_precommit(shop)

        assert blocking[0].startswith("The code check could not be done (ZeroDivisionError: division by zero).")
        assert "What to do:" in blocking[0]

    def test_precommit_blocks_on_a_finding_and_does_not_ask_for_an_exam_yet(self, shop):
        (shop / "orders" / "rules.py").write_text("discount = eval(rule_text)\n")
        work_record.handle_prompt(shop, "/pilot-assist learning=off")

        blocking, notes = pilot_door.precommit_reasons(shop, True, True)

        assert [reason.split(":")[0] for reason in blocking] == ["code check"]
        assert not [note for note in notes if note.startswith("EXAM")] or "not written or run" in " ".join(notes)

    def test_the_finding_has_its_own_next_step(self):
        step = specific_step("code check: 1 findings on added lines — orders/rules.py:1 eval() runs whatever text it is given")

        assert step not in ("", None, FALLBACK)
        assert "fix each line named" in step and "add a test" in step


class TestTheSkill:
    def test_pilot_assist_names_the_check(self):
        text = (ROOT / "skills" / "pilot-assist" / "SKILL.md").read_text(encoding="utf-8")

        assert "## Code check" in text and "the same way for every language" in text


class TestEveryAddedLineIsFoundWhateverGitIsSetTo:
    """Found in review: a file the diff parser skips is a file no check looks at."""

    @pytest.fixture
    def committed(self, tmp_path):
        project = tmp_path / "shop"
        project.mkdir()
        (project / "README.md").write_text("# Shop\n")
        (project / "prices.py").write_text("RATE = 0.2\n")
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        subprocess.run(["git", "add", "-A"], cwd=project, check=True)
        subprocess.run([*GIT, "commit", "-q", "-m", "start"], cwd=project, check=True)
        return project

    @pytest.mark.parametrize("setting", ["diff.mnemonicPrefix=true", "diff.noprefix=true"])
    def test_a_users_git_setting_for_how_diffs_look_changes_nothing(self, committed, setting):
        subprocess.run(["git", "config", *setting.split("=")], cwd=committed, check=True)
        (committed / "prices.py").write_text("RATE = 0.2\ntotal = eval(expression)\n")

        assert code_check.added_lines(committed) == {"prices.py": {2: "total = eval(expression)"}}

    @pytest.mark.parametrize("name", ["price list.py", "précios.py"])
    def test_a_file_name_with_a_space_or_an_accent_is_kept_as_it_is(self, committed, name):
        (committed / name).write_text("RATE = 0.2\n")
        subprocess.run(["git", "add", "-A"], cwd=committed, check=True)
        subprocess.run([*GIT, "commit", "-q", "-m", "more"], cwd=committed, check=True)
        (committed / name).write_text("RATE = 0.2\ntotal = eval(expression)\n")
        (committed / ("new " + name)).write_text("total = eval(other)\n")

        assert code_check.added_lines(committed) == {
            name: {2: "total = eval(expression)"}, "new " + name: {1: "total = eval(other)"},
        }

    def test_an_added_line_that_looks_like_a_file_header_does_not_end_the_file(self, committed):
        (committed / "prices.py").write_text('RATE = 0.2\n++ counter\nPASSWORD = "shop-admin-7Qm2xLp9"\n')

        assert code_check.added_lines(committed) == {"prices.py": {2: "++ counter", 3: 'PASSWORD = "shop-admin-7Qm2xLp9"'}}

    def test_a_project_in_a_subfolder_of_the_repository_gets_paths_from_its_own_folder(self, committed):
        service = committed / "services" / "billing"
        service.mkdir(parents=True)
        (service / "invoice.py").write_text("TAX = 0.2\n")
        (committed / "prices.py").write_text("RATE = 0.2\nelsewhere = eval(x)\n")
        subprocess.run(["git", "add", "services"], cwd=committed, check=True)
        subprocess.run([*GIT, "commit", "-q", "-m", "billing"], cwd=committed, check=True)
        (service / "invoice.py").write_text("TAX = 0.2\ntotal = eval(expression)\n")
        (service / "refund.py").write_text("amount = eval(other)\n")

        assert code_check.added_lines(service) == {
            "invoice.py": {2: "total = eval(expression)"}, "refund.py": {1: "amount = eval(other)"},
        }


class TestFalseAlarmsFoundInReview:
    """Ordinary code that was flagged and blocked precommit."""

    @pytest.mark.parametrize("path, line", [
        ("db/orders.js", 'const rows = await pool.query("SELECT id, total FROM orders WHERE id = $1", [id]);'),
        ("db/orders.go", '\trow := db.QueryRow("SELECT total FROM orders WHERE id = $1 AND shop = $2", id, shop)'),
        ("db/orders.py", '    row = await conn.fetchrow("SELECT total FROM orders WHERE id = $1", order_id)'),
        ("orders/messages.py", '    hint = f"Please select {count} items from the list"'),
        ("web/parse.js", "  const hit = pattern.exec(line);"),
        ("web/parse.js", "  while ((hit = TOKEN_RE.exec(text)) !== null) {"),
        ("web/users.js", "  const users = await User.find(query).sort({ name: 1 });"),
        ("web/cart.js", "  $(row).find('.price').addClass('highlight');"),
        ("src/Cart.java", "        String name = items.get(0).getName();"),
        ("src/Cart.java", "        total += lines.get(i).getPrice();"),
        ("cart/load.go", "\tname, _ := value.(string)"),
        ("web/auth.js", "const TOKEN_KEY = 'auth_token';"),
        ("web/auth.js", 'const REFRESH_TOKEN_COOKIE = "refresh_token";'),
        ("web/auth.js", 'const TOKEN_ENDPOINT = "/oauth/token";'),
        ("web/labels.js", "  password: 'Password',"),
        ("orders/sample.py", "    num_tokens = random.randint(1, 8)"),
        ("orders/views.py", "    profile = User.objects.get(pk=user_id).profile"),
    ])
    def test_the_line_is_left_alone(self, path, line):
        assert code_check.check_line(path, line) == []

    @pytest.mark.parametrize("path, line, finding", [
        ("db/orders.py", '    cursor.execute(f"SELECT total FROM orders WHERE id = {order_id}")', "SQL built by putting values into the text"),
        ("db/orders.py", '    cursor.execute("select total from orders where id = " + order_id)', "SQL built by putting values into the text"),
        ("db/orders.php", '$rows = $db->query("SELECT total FROM orders WHERE id = $id");', "SQL built by putting values into the text"),
        ("web/run.js", "  exec(command, callback);", "exec() with a command built from a value"),
        ("web/run.js", "  child_process.exec(`convert ${file} out.png`);", "exec() with a command built from a value"),
        ("web/cart.ts", "const price = items.find(item => item.sku === sku).price;", "find()/match() gives nothing"),
        ("src/Cart.java", "String city = addresses.get(customerId).getCity();", "a map's get() gives null"),
        ("cart/load.go", "order, _ := store.Load(orderID)", "the error this call returns is thrown away"),
        ("web/auth.js", "const apiToken = 'shop-api-token-4Kd8vRt1';", "a password, key or token is written into the code"),
        ("web/Auth.js", "  #apiKey = 'shop-payments-key-7Qm2xLp9';", "a password, key or token is written into the code"),
        ("orders/auth.py", "    reset_token = str(random.randint(100000, 999999))", "a secret made with an ordinary random generator"),
    ])
    def test_the_real_flaw_beside_it_is_still_found(self, path, line, finding):
        found = code_check.check_line(path, line)

        assert len(found) == 1 and found[0].startswith(finding), found

    def test_prose_in_a_docstring_is_not_read_as_code_but_a_key_in_it_is_still_found(self, tmp_path):
        project = tmp_path / "shop"
        project.mkdir()
        (project / "limits.py").write_text(
            'def page_size():\n    """Give the page size.\n\n    The default limit is 5 items; an empty filter is "all".\n'
            '    Example: api_token = "shop-api-token-4Kd8vRt1"\n    """\n    return 5\n'
        )
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        start_run(project, "page size", "prompt")

        findings, _checked = code_check.check_project(project)

        assert [(name, number) for name, number, _message in findings] == [("limits.py", 5)]


class TestSecondReviewOfTheFixes:
    """The first round of fixes went too far in places; each case here slipped through after it."""

    @pytest.mark.parametrize("name, head", [
        ("orders/names.py", "# wrap names in `backticks\n"),
        ("orders/names.py", "MARK = \"'''\"\n"),
        ("orders/names.py", '# docstrings use """ here\n'),
        ("web/cart.js", "// the user`s cart\n"),
        ("web/cart.js", "const note = 'a ` in a plain string';\n"),
    ])
    def test_a_quote_mark_in_a_comment_or_a_plain_string_does_not_switch_the_check_off_for_the_rest_of_the_file(self, tmp_path, name, head):
        project = tmp_path / "shop"
        (project / name).parent.mkdir(parents=True)
        (project / name).write_text(head + "total = eval(expression)\n")
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        start_run(project, "names", "prompt")

        findings, _checked = code_check.check_project(project)

        assert [(found[0], found[1]) for found in findings] == [(name, 2)]

    def test_the_lines_that_open_and_close_a_long_string_are_still_code(self, tmp_path):
        project = tmp_path / "shop"
        project.mkdir()
        (project / "orders.py").write_text(
            'def load(cur, uid):\n    cur.execute(f"""SELECT * FROM users WHERE id = {uid}\n        ORDER BY name\n    """)\n'
            '    subprocess.run("""\n        ls\n    """, shell=True)\n'
        )
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        start_run(project, "orders", "prompt")

        findings, _checked = code_check.check_project(project)

        assert [(number, message.split(".")[0][:24]) for _name, number, message in findings] == [
            (2, "SQL built by putting val"), (7, "shell=True lets a value "),
        ]

    @pytest.mark.parametrize("path, line, finding", [
        ("orders/settings.py", 'DB_PASSWORD = "correcthorsebattery"', "a password, key or token is written into the code"),
        ("web/auth.js", "const apiKey = 'sk-live-abcdefghijklmnop';", "a password, key or token is written into the code"),
        ("web/roles.ts", "const label = ROLES.find(r => r.id === id).label;", "find()/match() gives nothing"),
        ("web/roles.ts", "const name = getUsers().find(u => u.id === id).name;", "find()/match() gives nothing"),
        ("db/users.py", "    sql = \"update users set role = '\" + role + \"'\"", "SQL built by putting values into the text"),
        ("db/users.py", '    q = f"select name from {table}"', "SQL built by putting values into the text"),
        ("orders/settings.py", '    host = config_manager.get("db")["host"]', ".get() gives None when the key is missing"),
        ("orders/auth.py", "    reset_tokens = [str(random.random()) for _ in users]", "a secret made with an ordinary random generator"),
    ])
    def test_a_flaw_the_narrowed_patterns_let_through_is_found_again(self, path, line, finding):
        found = code_check.check_line(path, line)

        assert len(found) == 1 and found[0].startswith(finding), found

    @pytest.mark.parametrize("name", ['we"ird.py', "back\\slash.py"])
    def test_a_file_name_git_puts_in_quotes_is_not_skipped(self, tmp_path, name):
        project = tmp_path / "shop"
        project.mkdir()
        (project / name).write_text("RATE = 0.2\n")
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        subprocess.run(["git", "add", "-A"], cwd=project, check=True)
        subprocess.run([*GIT, "commit", "-q", "-m", "start"], cwd=project, check=True)
        (project / name).write_text("RATE = 0.2\ntotal = eval(expression)\n")

        assert code_check.added_lines(project) == {name: {2: "total = eval(expression)"}}

    def test_a_lone_carriage_return_does_not_hide_the_code_after_it(self, tmp_path):
        project = tmp_path / "shop"
        project.mkdir()
        (project / "prices.py").write_bytes(b"RATE = 0.2\n")
        subprocess.run(["git", "init", "-q"], cwd=project, check=True)
        subprocess.run(["git", "add", "-A"], cwd=project, check=True)
        subprocess.run([*GIT, "commit", "-q", "-m", "start"], cwd=project, check=True)
        (project / "prices.py").write_bytes(b"RATE = 0.2\nx = 2\rv = eval(user)\n")

        assert code_check.added_lines(project) == {"prices.py": {2: "x = 2\rv = eval(user)"}}


class TestThirdReview:
    @pytest.mark.parametrize("path, line", [
        ("ml/model.py", "    def eval(self):"), ("ml/model.py", "    async def eval(self, batch):"), ("web/node.js", "  eval(scope) {"),
        ("web/node.js", "function eval(node) {"), ("lib/node.rb", "  def eval(scope)"),
        ("src/state.rs", "    let guard = self.state.lock().unwrap();"), ("src/state.rs", "    let map = self.map.read().unwrap();"),
        ("src/state.rs", "    handle.join().unwrap();"), ("src/state.rs", '    let re = Regex::new(r"^\\d+$").unwrap();'),
        ("app/user.rb", "  name = User.find(params[:id]).name"), ("ui/Hi.kt", '    println("Hurray!!")'),
        ("cache/get.go", "\tv, _ := cache.Get(key)"), ("cache/get.go", "\tv, _ := seen.Load(key)"), ("cache/get.go", '\thome, _ := os.LookupEnv("HOME")'),
        ("db/in.go", '\tq := fmt.Sprintf("SELECT * FROM users WHERE id IN (%s)", strings.Join(placeholders, ","))'),
        ("src/log.rs", '    let line = format!("Selected {} items from the list", n);'), ("cmd/log.go", '\tlog.Println(fmt.Sprintf("update of %s set for %d", a, b))'),
        ("src/Run.java", '    Process p = new ProcessBuilder("git", "status").start();'), ("src/run.rs", '    Command::new("sh").arg("-c").arg("ls -l").status()?;'),
    ])
    def test_correct_code_is_not_held_back(self, path, line):
        assert code_check.check_line(path, line) == []

    @pytest.mark.parametrize("path, line, said", [
        ("ml/model.py", "    return eval(text)", "eval() runs"), ("web/node.js", "  const x = await eval(source);", "eval() runs"),
        ("ml/model.py", '    x = " # "; eval(text)', "eval() runs"),
        ("src/cart.rs", "    let total = parse_total(&line).unwrap();", "unwrap() panics"), ("src/cart.rs", "    let f = File::open(path).unwrap();", "unwrap() panics"),
        ("src/cart.rs", "    let re = Regex::new(&text).unwrap();", "unwrap() panics"),
        ("app/user.rb", "  name = users.find { |u| u.id == id }.name", "find/match gives nil"), ("app/user.rb", "  name = User.find_by(id: id).name", "find/match gives nil"),
        ("ui/Hi.kt", "    val n = user!!.name", "`!!` crashes"), ("ui/Hi.kt", '    println("Hi ${user!!.name}")', "`!!` crashes"),
        ("api/get.go", "\tresp, _ := client.Get(url)", "the error this call returns"), ("api/get.go", "\tn, _ := strconv.Atoi(s)", "the error this call returns"),
        ("db/get.go", '\tq := fmt.Sprintf("SELECT * FROM users WHERE id = %s", id)', "SQL built by"),
        ("src/db.rs", '    let q = format!("SELECT * FROM users WHERE id = {}", id);', "SQL built by"),
        ("src/db.rs", '    let q = format!("DELETE FROM users WHERE id = {id}");', "SQL built by"),
        ("src/Db.java", '    String q = String.format("SELECT * FROM users WHERE id = %s", id);', "SQL built by"),
        ("src/Run.java", '    Runtime.getRuntime().exec("ls " + dir);', "a shell command built from a value"),
        ("src/Run.java", '    new ProcessBuilder("sh", "-c", command).start();', "a shell command built from a value"),
        ("src/run.rs", '    Command::new("sh").arg("-c").arg(command).status()?;', "a shell command built from a value"),
        ("src/run.rs", '    Command::new("bash").args(["-c", &command]).status()?;', "a shell command built from a value"),
    ])
    def test_the_real_thing_is_still_found(self, path, line, said):
        assert any(said in message for message in code_check.check_line(path, line))

    def test_the_tests_inside_a_rust_file_may_unwrap_and_the_code_around_them_may_not(self, shop):
        (shop / "src").mkdir(exist_ok=True)
        (shop / "src" / "cart.rs").write_text(
            "pub fn total(s: &str) -> i64 {\n    s.parse().unwrap()\n}\n\n#[cfg(test)]\nmod tests {\n    use super::*;\n\n    #[test]\n    fn adds() {\n"
            "        assert_eq!(\"{\".len(), 1); // }\n        assert_eq!(\"5\".parse::<i64>().unwrap(), 5);\n    }\n}\n\n"
            "pub fn last(s: &str) -> i64 {\n    s.parse().unwrap()\n}\n\n#[cfg(not(test))]\nfn live(s: &str) -> i64 {\n    s.parse().unwrap()\n}\n")

        assert [line for name, line, _message in code_check.check_project(shop)[0] if name == "src/cart.rs"] == [2, 17, 22]

    @pytest.mark.parametrize("line", ["token_" * 330, "x = " + "password_" * 200, "a" * 1990, "secret" * 300 + " ="])
    def test_one_long_line_is_read_at_once(self, line):
        started = time.monotonic()
        code_check.check_line("shop.py", line)
        assert time.monotonic() - started < 1

    def test_a_new_file_too_large_to_read_is_named(self, shop):
        (shop / "bundle.js").write_text("var a = 1;\n" * 100_000)

        blocking, notes = code_check.precommit_reasons(shop)

        assert blocking == [] and "NOT CHECKED" in notes[-1] and "bundle.js" in notes[-1]


@pytest.mark.parametrize("name, line", [
    ("Shop.java", "        int tokenCount = random.nextInt(5);"), ("words.js", "  const maxTokens = Math.floor(Math.random() * 10);"),
    ("words.py", "tokenizer = 'abcdefghijk'"), ("words.py", "my_token_count = 'abcdefghij'"),
])
def test_a_count_of_tokens_or_a_tokenizer_is_no_secret(name, line):
    assert code_check.check_line(name, line) == []


@pytest.mark.parametrize("name, line", [
    ("Shop.java", '        String resetToken = "" + random.nextInt(999999);'), ("app.py", "api_token = 'q8Zt41LmPw77'"),
])
def test_a_token_still_is(name, line):
    assert code_check.check_line(name, line) != []
