import pytest

from mergeguard import MergeGuardError
from mergeguard.index import Index
from mergeguard.php import blade, parser
from mergeguard.project import inspect_project

CODE = r"""<?php
namespace App\Services;

use App\Models\{User, Order as Purchase};
use Illuminate\Database\Eloquent\Model;

class Report extends Base
{
    use Loggable;

    protected $fillable = ['a', 'b'];

    public function __construct(private Mailer $mailer) {}

    public function run(User $user, $limit = 5): array
    {
        $rows = $user->orders;
        foreach ($rows as $row) { echo "{$row->total}"; }
        return Purchase::query()->get()->toArray();
    }
}
"""


def parse(source, path="app/x.php", backend="tokenizer"):
    files, _ = parser.parse_sources({path: source}, backend)
    return files[path]


def test_classes_methods_properties_imports():
    f = parse(CODE)
    assert f.namespace == "App\\Services"
    assert f.imports["Purchase"] == "App\\Models\\Order" and f.imports["User"] == "App\\Models\\User"
    cls = f.classes[0]
    assert cls.fqcn == "App\\Services\\Report"
    assert cls.extends == "App\\Services\\Base" and cls.traits == ["App\\Services\\Loggable"]
    assert set(cls.methods) == {"__construct", "run"}
    run = cls.methods["run"]
    assert run.required_params == 1 and run.params[0]["type"] == "App\\Models\\User"
    assert [v["v"] for _, v in cls.props["fillable"]["value"]["v"]] == ["a", "b"]
    assert cls.props["mailer"]["type"] == "App\\Services\\Mailer"


def test_method_calls_and_type_inference():
    f = parse(CODE)
    assigned = next(c for c in f.chains if c.assigned_to == "rows")
    assert [s["name"] for s in assigned.segs] == ["orders"] and assigned.method == "run"
    assert any(c.foreach_var == "row" for c in f.chains)
    index = Index({f.path: f}, {f.path: CODE})
    assert index.var_type(f.path, assigned, "user") == ("App\\Models\\User", "typed")


def test_syntax_error_has_line():
    f = parse("<?php\nfunction a( {\n}\n")
    assert f.error and f.error["line"] == 2


def test_parsing_does_not_execute(tmp_path):
    marker = tmp_path / "ran"
    parse(f"<?php\nfile_put_contents('{marker}', 'x');\n")
    assert parser.lint(f"<?php\nfile_put_contents('{marker}', 'x');\n") is None
    assert not marker.exists()


def test_blade_conversion_keeps_line_numbers():
    source = "<div>\n  {{ $a->b }}\n\n@foreach ($user->orders as $o)\n  {!! $o->x !!}\n@endforeach\n"
    f = parse(source, "resources/views/a.blade.php")
    assert not f.error
    lines = {c.line for c in f.chains if c.segs}
    assert lines == {2, 4, 5}
    assert "@foreach" not in blade.to_php(source)


def test_blade_component_bound_attributes():
    f = parse('<div :class="{ open: x }">\n<x-list :items="$user->orders->pluck(\'id\')" />\n</div>\n',
              "resources/views/b.blade.php")
    assert not f.error
    assert [(c.line, [s["name"] for s in c.segs]) for c in f.chains if c.segs] == [(2, ["orders", "pluck"])]


@pytest.mark.parametrize("composer", ['{"require": {"php": "^8.2"}}', "not json", "[]"])
def test_non_laravel_project_is_rejected(composer):
    with pytest.raises(MergeGuardError):
        inspect_project(["composer.json"], {"composer.json": composer})


def test_locked_version_is_read():
    info = inspect_project(["composer.json", "artisan"], {
        "composer.json": '{"require": {"php": "^8.2", "laravel/framework": "^11.0"}}',
        "composer.lock": '{"packages": [{"name": "laravel/framework", "version": "v11.5.0"}]}'})
    assert info["laravel_locked_version"] == "11.5.0" and info["has_artisan"]


@pytest.mark.skipif(not parser.nikic_available(), reason="nikic/PHP-Parser not installed in php-tools/")
def test_nikic_backend_matches_tokenizer():
    a, b = parse(CODE, backend="tokenizer"), parse(CODE, backend="nikic")
    assert a.imports == b.imports
    assert [(c.fqcn, c.extends, sorted(c.methods)) for c in a.classes] == \
           [(c.fqcn, c.extends, sorted(c.methods)) for c in b.classes]

    def chains(f):
        return sorted((c.line, c.root["name"], [s["name"] for s in c.segs], c.assigned_to, c.foreach_var)
                      for c in f.chains if c.segs)
    assert chains(a) == chains(b)
