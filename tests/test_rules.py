"""One or more positive cases per rule, plus negatives that guard against noise."""


def php(namespace, body, uses=""):
    return f"<?php\nnamespace {namespace};\n{uses}\n{body}\n"


def model(body, name="User"):
    return php("App\\Models", f"class {name} extends Model\n{{\n{body}\n}}",
               "use Illuminate\\Database\\Eloquent\\Model;")


def rel(kind, name="profile", related="Profile"):
    return f"    public function {name}() {{ return $this->{kind}({related}::class); }}"


def controller(body, uses="use App\\Models\\User;"):
    return php("App\\Http\\Controllers", f"class C\n{{\n{body}\n}}", uses)


def ids(findings):
    return {f["rule_id"] for f in findings}


def only(findings, rule):
    return [f for f in findings if f["rule_id"] == rule]


M, CTL = "app/Models/User.php", "app/Http/Controllers/C.php"


def test_relationship_has_one_to_has_many(run):
    use = controller("    public function s(User $u) { return $u->profile->bio; }")
    found = only(run({M: model(rel("hasOne")), CTL: use}, {M: model(rel("hasMany"))}), "MG001")
    assert found[0]["kind"] == "confirmed_error" and found[0]["affected"]["file"] == CTL


def test_relationship_ignores_other_model_and_builder_use(run):
    use = controller("    public function s(Team $t, User $u) { count($t->orders); $u->orders()->get(); }",
                     "use App\\Models\\User;\nuse App\\Models\\Team;")
    base = {M: model(rel("hasMany", "orders", "Order")), CTL: use,
            "app/Models/Team.php": model(rel("hasMany", "orders", "Order"), "Team")}
    found = run(base, {M: model(rel("hasOne", "orders", "Order"))})
    assert [f["severity"] for f in found] == ["medium"]
    assert found[0]["affected"]["file"] == M      # only the "no usage found" note


def test_relationship_removed(run):
    use = controller("    public function s(User $u) { return User::with('profile')->get(); }")
    found = run({M: model(rel("hasOne")), CTL: use}, {M: model("")})
    assert "MG002" in ids(found)


def test_removed_and_renamed_method(run):
    use = controller("    public function s(User $u) { return $u->fullName(); }")
    base = {M: model("    public function fullName() { return $this->name; }"), CTL: use}
    found = only(run(base, {M: model("    public function displayName() { return $this->name; }")}), "MG012")
    assert "renamed to displayName" in found[0]["title"] and found[0]["kind"] == "confirmed_error"


def test_method_moved_to_trait_is_not_reported(run):
    use = controller("    public function s(User $u) { return $u->hi(); }")
    trait = php("App\\Models", "trait Greets { public function hi() { return 1; } }")
    found = run({M: model("    public function hi() { return 1; }"), CTL: use},
                {M: model("    use Greets;"), "app/Models/Greets.php": trait})
    assert found == []


def test_removed_scope(run):
    use = controller("    public function s() { return User::active()->get(); }")
    found = run({M: model("    public function scopeActive($q) { return $q; }"), CTL: use}, {M: model("")})
    assert only(found, "MG012")


def test_new_required_parameter(run):
    use = controller("    public function s(User $u) { return $u->total(); }")
    found = run({M: model("    public function total($a = 1) { return $a; }"), CTL: use},
                {M: model("    public function total($a) { return $a; }")})
    assert only(found, "MG013")


def test_removed_class(run):
    use = controller("    public function s() { return new Mailer(); }", "use App\\Services\\Mailer;")
    service = "app/Services/Mailer.php"
    found = run({service: php("App\\Services", "class Mailer {}"), CTL: use}, {service: None})
    assert only(found, "MG014")


ROUTES = """<?php
use App\\Http\\Controllers\\C;
use Illuminate\\Support\\Facades\\Route;
Route::middleware(['auth'])->prefix('admin')->name('admin.')->group(function () {
    Route::get('/a', [C::class, 'a'])->name('a');
    Route::resource('posts', C::class)->only(['index']);
});
"""


def test_controller_method_removed_but_routed(run):
    body = "    public function a() {}\n    public function index() {}"
    found = run({CTL: controller(body), "routes/web.php": ROUTES},
                {CTL: controller("    public function a() {}")})
    hit = only(found, "MG010")[0]
    assert "admin/posts" in hit["title"] and hit["kind"] == "confirmed_error"


def test_route_name_removed_and_middleware_dropped(run):
    view = "resources/views/x.blade.php"
    base = {CTL: controller("    public function a() {}\n    public function index() {}"),
            "routes/web.php": ROUTES, view: "<a href=\"{{ route('admin.a') }}\">a</a>\n"}
    changed = ROUTES.replace("->name('a')", "->name('b')").replace("'auth'", "")
    found = run(base, {"routes/web.php": changed})
    assert only(found, "MG020")[0]["affected"]["file"] == view
    assert only(found, "MG022")[0]["severity"] == "high"


def test_route_uri_changed(run):
    body = controller("    public function a() {}\n    public function index() {}")
    found = run({CTL: body, "routes/web.php": ROUTES},
                {"routes/web.php": ROUTES.replace("'/a'", "'/z'")})
    assert only(found, "MG021")


def test_fillable_guarded_casts_hidden(run):
    base = model("""    protected $fillable = ['name', 'phone'];
    protected $guarded = ['admin'];
    protected $hidden = ['password'];
    protected function casts(): array { return ['born_at' => 'datetime']; }""")
    new = model("""    protected $fillable = ['name'];
    protected $guarded = [];
    protected $hidden = [];
    protected function casts(): array { return []; }""")
    use = controller("""    public function s(User $u) {
        User::create(['name' => 'a', 'phone' => '1']);
        return $u->born_at->format('Y');
    }""")
    found = run({M: base, CTL: use}, {M: new})
    assert {"MG030", "MG031", "MG032", "MG033"} <= ids(found)
    assert only(found, "MG030")[0]["affected"] == {"file": CTL, "line": 7, "side": "target"}
    assert only(found, "MG032")[0]["affected"]["file"] == CTL


def migration(up, down=""):
    return ("<?php\nuse Illuminate\\Database\\Migrations\\Migration;\n"
            "use Illuminate\\Support\\Facades\\Schema;\n"
            "return new class extends Migration {\n"
            f"    public function up(): void {{\n{up}\n    }}\n"
            f"    public function down(): void {{\n{down}\n    }}\n}};\n")


def test_dangerous_migration(run):
    use = controller("    public function s(User $u) { return $u->phone; }")
    up = """Schema::table('users', function ($table) {
            $table->dropColumn('phone');
            $table->string('code');
            $table->string('nick')->nullable();
        });
        Schema::dropIfExists('logs');"""
    found = only(run({CTL: use}, {"database/migrations/2026_01_01_x.php": migration(up)}), "MG040")
    titles = " | ".join(f["title"] for f in found)
    assert "users.phone" in titles and "drops table 'logs'" in titles
    assert "users.code" in titles and "users.nick" not in titles
    assert any(f["affected"]["file"] == CTL for f in found)


def test_down_method_is_ignored(run):
    path = "database/migrations/2025_01_01_x.php"
    assert run({}, {path: migration("", "Schema::dropIfExists('x');")}) == []


def test_edited_existing_migration(run):
    path = "database/migrations/2025_01_01_x.php"
    assert ids(run({path: migration("")}, {path: migration("$a = 1;")})) == {"MG042"}


def request(rules):
    return php("App\\Http\\Requests",
               f"class R extends FormRequest {{ public function rules(): array {{ return [{rules}]; }} }}",
               "use Illuminate\\Foundation\\Http\\FormRequest;")


def test_validation_changes(run):
    path = "app/Http/Requests/R.php"
    use = controller("    public function s(R $r) { return $r->validated()['nick']; }")
    found = run({path: request("'name' => 'required|max:100', 'nick' => 'string', 'age' => 'integer'"),
                 CTL: use},
                {path: request("'name' => 'string|max:20', 'age' => 'integer', 'vat' => 'required'")})
    assert ids(found) == {"MG050", "MG051", "MG052", "MG053"}
    assert only(found, "MG050")[0]["affected"]["file"] == CTL


def test_inline_validate(run):
    a = controller("    public function s($request) { $request->validate(['a' => 'required']); }")
    b = controller("    public function s($request) { $request->validate(['a' => 'nullable']); }")
    assert ids(run({CTL: a}, {CTL: b})) == {"MG051"}


def test_syntax_and_compile_errors(run):
    found = run({"app/A.php": "<?php\n", "app/B.php": "<?php\n"},
                {"app/A.php": "<?php\nfunction (\n", "app/B.php": "<?php\nclass B { function a(){} function a(){} }\n"})
    assert [f["rule_id"] for f in found] == ["MG000", "MG000"]


def test_harmless_change_has_no_findings(run):
    a = controller("    public function a() { return 1; }")
    assert run({CTL: a}, {CTL: a.replace("return 1", "return 2")}) == []
