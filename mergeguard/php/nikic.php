<?php
// nikic/PHP-Parser (v5) backend. Emits the structure described in model.py.
// Parses source received on stdin; never executes it.
require $argv[1];

use PhpParser\Node;
use PhpParser\Node\Expr;
use PhpParser\Node\Stmt;
use PhpParser\NodeTraverser;
use PhpParser\NodeVisitor\NameResolver;
use PhpParser\NodeVisitorAbstract;
use PhpParser\ParserFactory;
use PhpParser\PrettyPrinter\Standard;

function name_of($n): ?string
{
    if ($n instanceof Node\Name) {
        $resolved = $n->getAttribute('resolvedName');
        return ($resolved ?? $n)->toString();
    }
    if ($n instanceof Node\Identifier) {
        return $n->toString();
    }
    if ($n instanceof Node\NullableType) {
        return name_of($n->type);
    }
    if ($n instanceof Node\UnionType || $n instanceof Node\IntersectionType) {
        return name_of($n->types[0]);
    }
    return null;
}

function literal($n): array
{
    $line = $n->getStartLine();
    if ($n instanceof Node\Scalar\String_) {
        return ['t' => 'str', 'v' => $n->value, 'line' => $line];
    }
    if ($n instanceof Node\Scalar\Int_ || $n instanceof Node\Scalar\Float_) {
        return ['t' => 'num', 'v' => (string) $n->value, 'line' => $line];
    }
    if ($n instanceof Expr\Variable && is_string($n->name)) {
        return ['t' => 'var', 'v' => $n->name, 'line' => $line];
    }
    if ($n instanceof Expr\ClassConstFetch && $n->name instanceof Node\Identifier
        && $n->name->toString() === 'class' && $n->class instanceof Node\Name) {
        return ['t' => 'class', 'v' => name_of($n->class), 'line' => $line];
    }
    if ($n instanceof Expr\Array_) {
        $items = [];
        foreach ($n->items as $item) {
            $items[] = [$item->key ? literal($item->key) : null, literal($item->value)];
        }
        return ['t' => 'array', 'v' => $items, 'line' => $line];
    }
    $text = (new Standard())->prettyPrintExpr($n);
    return ['t' => 'other', 'v' => substr(preg_replace('/\s+/', '', $text), 0, 300), 'line' => $line];
}

function call_args(array $args): array
{
    $out = [];
    foreach ($args as $a) {
        if ($a instanceof Node\Arg) {
            $out[] = literal($a->value);
        }
    }
    return $out;
}

/** Flattens nested fetch/call nodes into {root, segs}. */
function chain_of(Expr $e): ?array
{
    $segs = [];
    while (true) {
        if (($e instanceof Expr\PropertyFetch || $e instanceof Expr\NullsafePropertyFetch)
            && $e->name instanceof Node\Identifier) {
            $segs[] = ['name' => $e->name->toString(), 'kind' => 'prop', 'args' => null, 'line' => $e->name->getStartLine()];
            $e = $e->var;
        } elseif (($e instanceof Expr\MethodCall || $e instanceof Expr\NullsafeMethodCall)
            && $e->name instanceof Node\Identifier) {
            $segs[] = ['name' => $e->name->toString(), 'kind' => 'method', 'args' => call_args($e->args), 'line' => $e->name->getStartLine()];
            $e = $e->var;
        } elseif ($e instanceof Expr\ArrayDimFetch) {
            $dim = $e->dim ? literal($e->dim) : null;
            $text = $dim === null ? '' : ($dim['t'] === 'str' ? "'{$dim['v']}'" : (string) (is_array($dim['v']) ? '' : $dim['v']));
            $segs[] = ['name' => $text, 'kind' => 'index', 'args' => null, 'line' => $e->getStartLine()];
            $e = $e->var;
        } else {
            break;
        }
    }
    $segs = array_reverse($segs);
    if ($e instanceof Expr\Variable && is_string($e->name)) {
        $root = ['kind' => 'var', 'name' => $e->name];
    } elseif ($e instanceof Expr\StaticCall && $e->class instanceof Node\Name && $e->name instanceof Node\Identifier) {
        $root = ['kind' => 'static', 'name' => name_of($e->class)];
        array_unshift($segs, ['name' => $e->name->toString(), 'kind' => 'static', 'args' => call_args($e->args), 'line' => $e->name->getStartLine()]);
    } elseif (($e instanceof Expr\ClassConstFetch || $e instanceof Expr\StaticPropertyFetch)
        && $e->class instanceof Node\Name && $e->name instanceof Node\Identifier) {
        $root = ['kind' => 'static', 'name' => name_of($e->class)];
        array_unshift($segs, ['name' => $e->name->toString(), 'kind' => 'const', 'args' => null, 'line' => $e->getStartLine()]);
    } elseif ($e instanceof Expr\New_ && $e->class instanceof Node\Name) {
        $root = ['kind' => 'new', 'name' => name_of($e->class)];
    } elseif ($e instanceof Expr\FuncCall && $e->name instanceof Node\Name) {
        $root = ['kind' => 'func', 'name' => $e->name->toString(), 'args' => call_args($e->args)];
    } else {
        return null;
    }
    return ['root' => $root, 'segs' => $segs];
}

class Collector extends NodeVisitorAbstract
{
    public array $classes = [];
    public array $chains = [];
    public array $refs = [];
    public array $imports = [];
    public string $namespace = '';
    private array $classStack = [];
    private array $methodStack = [];
    private array $context = [];   // spl_object_id => extra chain fields
    private array $inner = [];     // spl_object_id of nodes already part of an outer chain

    public function enterNode(Node $node)
    {
        if ($node instanceof Stmt\Namespace_ && $node->name) {
            $this->namespace = $node->name->toString();
        } elseif ($node instanceof Stmt\Use_ || $node instanceof Stmt\GroupUse) {
            $prefix = $node instanceof Stmt\GroupUse ? $node->prefix->toString() . '\\' : '';
            foreach ($node->uses as $use) {
                $full = $prefix . $use->name->toString();
                $this->imports[$use->getAlias()->toString()] = $full;
                $this->refs[] = [$full, 0];
            }
        } elseif ($node instanceof Stmt\ClassLike) {
            $this->addClass($node);
        } elseif ($node instanceof Stmt\ClassMethod) {
            $this->methodStack[] = $node->name->toString();
        }

        if (($node instanceof Expr\StaticCall || $node instanceof Expr\ClassConstFetch
                || $node instanceof Expr\New_) && $node->class instanceof Node\Name) {
            $this->refs[] = [name_of($node->class), $node->getStartLine()];
        }
        if ($node instanceof Expr\Assign && $node->var instanceof Expr\Variable && is_string($node->var->name)) {
            $this->context[spl_object_id($node->expr)]['assigned_to'] = $node->var->name;
        }
        if ($node instanceof Stmt\Foreach_) {
            $var = $node->valueVar instanceof Expr\Variable ? $node->valueVar->name : '_';
            $this->context[spl_object_id($node->expr)]['foreach_var'] = $var;
        }
        if (($node instanceof Expr\FuncCall && $node->name instanceof Node\Name)
            || ($node instanceof Expr\StaticCall && $node->class instanceof Node\Name && $node->name instanceof Node\Identifier)
            || (($node instanceof Expr\MethodCall) && $node->name instanceof Node\Identifier)) {
            $callee = $node instanceof Expr\StaticCall
                ? name_of($node->class) . '::' . $node->name->toString()
                : $node->name->toString();
            foreach ($node->args as $arg) {
                if ($arg instanceof Node\Arg) {
                    $this->context[spl_object_id($arg->value)]['arg_of'] = $callee;
                }
            }
        }
        if ($node instanceof Expr) {
            $this->addChain($node);
        }
    }

    public function leaveNode(Node $node)
    {
        if ($node instanceof Stmt\ClassLike) {
            array_pop($this->classStack);
        } elseif ($node instanceof Stmt\ClassMethod) {
            array_pop($this->methodStack);
        }
    }

    private function addChain(Expr $node): void
    {
        $isLink = $node instanceof Expr\PropertyFetch || $node instanceof Expr\NullsafePropertyFetch
            || $node instanceof Expr\MethodCall || $node instanceof Expr\NullsafeMethodCall
            || $node instanceof Expr\ArrayDimFetch;
        if ($isLink) {
            $this->inner[spl_object_id($node->var)] = true;
        }
        if (isset($this->inner[spl_object_id($node)])) {
            return;
        }
        $chain = chain_of($node);
        if ($chain === null) {
            return;
        }
        $this->chains[] = $chain + ($this->context[spl_object_id($node)] ?? []) + [
            'line' => $node->getStartLine(),
            'pos' => $node->getStartFilePos(),
            'end' => $node->getEndFilePos(),
            'cls' => end($this->classStack) ?: null,
            'method' => end($this->methodStack) ?: null,
        ];
    }

    private function addClass(Stmt\ClassLike $node): void
    {
        $name = isset($node->namespacedName) ? $node->namespacedName->toString() : 'anonymous@' . $node->getStartLine();
        $this->classStack[] = $name;
        $methods = [];
        $props = [];
        $traits = [];
        foreach ($node->getTraitUses() as $use) {
            foreach ($use->traits as $t) {
                $traits[] = name_of($t);
            }
        }
        foreach ($node->getProperties() as $property) {
            foreach ($property->props as $p) {
                $props[$p->name->toString()] = [
                    'line' => $p->getStartLine(), 'type' => name_of($property->type),
                    'value' => $p->default ? literal($p->default) : null,
                ];
            }
        }
        foreach ($node->getMethods() as $m) {
            $params = [];
            foreach ($m->params as $p) {
                $params[] = ['name' => $p->var->name, 'type' => name_of($p->type),
                    'optional' => $p->default !== null || $p->variadic];
                if ($p->flags !== 0) {
                    $props[$p->var->name] = ['line' => $p->getStartLine(), 'type' => name_of($p->type), 'value' => null];
                }
            }
            $returns = [];
            foreach ((new PhpParser\NodeFinder())->findInstanceOf($m->stmts ?? [], Stmt\Return_::class) as $r) {
                if ($r->expr) {
                    $returns[] = literal($r->expr);
                }
            }
            $body = (new Standard())->prettyPrint($m->stmts ?? []);
            $methods[] = [
                'name' => $m->name->toString(), 'line' => $m->getStartLine(), 'end_line' => $m->getEndLine(),
                'visibility' => $m->isPrivate() ? 'private' : ($m->isProtected() ? 'protected' : 'public'),
                'static' => $m->isStatic(), 'params' => $params, 'return_type' => name_of($m->returnType),
                'src' => '{' . preg_replace('/\s+/', '', $body) . '}', 'returns' => $returns,
            ];
        }
        $kind = $node instanceof Stmt\Trait_ ? 'trait' : ($node instanceof Stmt\Interface_ ? 'interface'
            : ($node instanceof Stmt\Enum_ ? 'enum' : 'class'));
        $this->classes[] = [
            'fqcn' => $name, 'kind' => $kind, 'line' => $node->getStartLine(), 'end_line' => $node->getEndLine(),
            'extends' => $node instanceof Stmt\Class_ && $node->extends ? name_of($node->extends) : null,
            'traits' => $traits, 'methods' => $methods, 'props' => (object) $props,
        ];
    }
}

$parser = (new ParserFactory())->createForNewestSupportedVersion();
$input = json_decode(stream_get_contents(STDIN), true);
$out = [];
foreach ($input['files'] as $path => $code) {
    try {
        $ast = $parser->parse($code);
        $names = new NodeTraverser();
        $names->addVisitor(new NameResolver(null, ['replaceNodes' => false]));
        $ast = $names->traverse($ast);
        $collector = new Collector();
        $walk = new NodeTraverser();
        $walk->addVisitor($collector);
        $walk->traverse($ast);
        $out[$path] = [
            'namespace' => $collector->namespace, 'imports' => (object) $collector->imports,
            'classes' => $collector->classes, 'chains' => $collector->chains, 'class_refs' => $collector->refs,
        ];
    } catch (PhpParser\Error $e) {
        $out[$path] = ['error' => ['message' => $e->getRawMessage(), 'line' => $e->getStartLine()]];
    }
}
echo json_encode((object) $out, JSON_INVALID_UTF8_SUBSTITUTE);
