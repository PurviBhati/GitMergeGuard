"""MG010, MG020-MG023: route changes and route -> controller consistency."""
from __future__ import annotations

from dataclasses import dataclass
import re

from ..findings import Finding, Location
from ..index import Index
from . import Context

VERBS = {"get", "post", "put", "patch", "delete", "options", "any", "match", "view", "redirect"}
RESOURCE_ACTIONS = {"index": "get", "create": "get", "store": "post", "show": "get",
                    "edit": "get", "update": "put", "destroy": "delete"}


@dataclass
class Route:
    verb: str
    uri: str
    name: str | None
    controller: str | None
    action: str | None
    middleware: tuple
    path: str
    line: int


def _strings(lit: dict | None) -> list[str]:
    if not lit:
        return []
    if lit["t"] in ("str", "class"):
        return [lit["v"]]
    if lit["t"] == "array":
        return [s for _, v in lit["v"] for s in _strings(v)]
    return []


def _middleware_aliases(index: Index) -> dict[str, str]:
    """Resolve app-defined middleware aliases to their class names when possible."""
    aliases: dict[str, str] = {}
    for path, source in index.sources.items():
        if path not in ("bootstrap/app.php", "app/Http/Kernel.php"):
            continue
        php = index.files.get(path)
        if not php:
            continue
        pattern = r"(['\"])([^'\"]+)\1\s*=>\s*([\\A-Za-z_][\\A-Za-z0-9_]*)::class"
        for match in re.finditer(pattern, source):
            alias, class_name = match.group(2), match.group(3).lstrip("\\")
            if "\\" not in class_name and class_name in php.imports:
                class_name = php.imports[class_name]
            aliases[alias] = class_name
    return aliases


def _middleware_key(value: str, aliases: dict[str, str]) -> tuple[str, str]:
    name, separator, parameters = value.partition(":")
    identity = aliases.get(name, name).lstrip("\\")
    # Class names are case-insensitive in PHP. Alias names and parameters stay
    # case-sensitive because Laravel can use them as arbitrary lookup values.
    if "\\" in identity or identity[:1].isupper():
        identity = identity.casefold()
    return identity, parameters if separator else ""


def _framework_middleware(index: Index, route: Route) -> list[tuple[str, str]]:
    """Read literal global and implicit web/api group middleware declarations."""
    result: list[tuple[str, str]] = []
    surface = "api" if route.path == "routes/api.php" else "web"
    for info in index.classes.values():
        if info.short != "Kernel":
            continue
        global_prop = info.props.get("middleware")
        if global_prop and global_prop.get("value"):
            result.extend((value, f"{info.path}:{global_prop['line']}") for value in _strings(global_prop["value"]))
        groups = info.props.get("middlewareGroups", {}).get("value")
        if groups and groups.get("t") == "array":
            for key, values in groups["v"]:
                if key and key.get("v") == surface:
                    result.extend((value, f"{info.path}:{info.props['middlewareGroups']['line']}")
                                  for value in _strings(values))

    bootstrap = index.files.get("bootstrap/app.php")
    if bootstrap:
        for chain in bootstrap.chains:
            if chain.root.get("name") != "middleware":
                continue
            for segment in chain.segs:
                args = segment.get("args") or []
                if segment["name"] in ("append", "prepend"):
                    values = [value for arg in args for value in _strings(arg)]
                    result.extend((value, f"bootstrap/app.php:{segment['line']}") for value in values)
                elif segment["name"] == "appendToGroup" and len(args) > 1:
                    group = args[0].get("v")
                    if group == surface:
                        result.extend((value, f"bootstrap/app.php:{segment['line']}")
                                      for value in _strings(args[1]))
    return result


def _controller_middleware(index: Index, route: Route) -> tuple[list[tuple[str, str]], bool]:
    """Read literal controller middleware from properties, constructors and middleware()."""
    if not route.controller:
        return [], False
    controller = route.controller.lstrip("\\")
    route_file = index.files.get(route.path)
    if route_file and "\\" not in controller:
        controller = route_file.imports.get(controller, controller)
        if "\\" not in controller and route_file.namespace:
            controller = f"{route_file.namespace}\\{controller}"
    if controller not in index.classes:
        resolved = index.by_short(controller.rsplit("\\", 1)[-1])
        if not resolved:
            return [], True
        controller = resolved

    found: list[tuple[str, str]] = []
    unknown = False
    for info in index.lineage(controller):
        if info.path not in index.files:
            continue
        prop = info.props.get("middleware")
        if prop and prop.get("value"):
            found.extend((value, f"{info.path}:{prop['line']}") for value in _strings(prop["value"]))
        declared = info.methods.get("middleware")
        if declared:
            for returned in declared.returns:
                values = _strings(returned)
                found.extend((value, f"{info.path}:{declared.line}") for value in values)
                if not values:
                    unknown = True

        for chain in index.files[info.path].chains:
            if chain.cls != info.fqcn or chain.method != "__construct":
                continue
            for position, segment in enumerate(chain.segs):
                if segment["name"] != "middleware":
                    continue
                args = segment.get("args") or []
                values = [value for arg in args for value in _strings(arg)]
                if not values:
                    unknown = True
                    continue
                only: set[str] | None = None
                excluded: set[str] = set()
                for scope in chain.segs[position + 1:]:
                    scoped_values = {value for arg in (scope.get("args") or []) for value in _strings(arg)}
                    if scope["name"] == "only":
                        only = scoped_values
                    elif scope["name"] == "except":
                        excluded = scoped_values
                if only is not None and route.action not in only:
                    continue
                if route.action in excluded:
                    continue
                found.extend((value, f"{info.path}:{segment['line']}") for value in values)
    return found, unknown


def extract(index: Index) -> list[Route]:
    routes: list[Route] = []
    aliases = _middleware_aliases(index)
    for path, php in index.files.items():
        if not path.startswith("routes/"):
            continue
        chains = [c for c in php.chains if c.root["kind"] == "static" and c.root["name"].endswith("Route")]
        groups = []
        for chain in chains:
            if any(s["name"] == "group" for s in chain.segs):
                attrs = {"prefix": "", "name": "", "middleware": [], "without": [], "controller": None}
                for seg in chain.segs:
                    args = seg["args"] or []
                    if seg["name"] in ("prefix", "name", "as") and args:
                        attrs["prefix" if seg["name"] == "prefix" else "name"] = "".join(_strings(args[0]))
                    elif seg["name"] == "middleware":
                        attrs["middleware"] += [s for a in args for s in _strings(a)]
                    elif seg["name"] == "withoutMiddleware":
                        attrs["without"] += [s for a in args for s in _strings(a)]
                    elif seg["name"] == "controller" and args:
                        attrs["controller"] = args[0].get("v")
                    elif seg["name"] == "group" and args and args[0]["t"] == "array":
                        for key, value in args[0]["v"]:
                            k = (key or {}).get("v")
                            if k in ("prefix", "as"):
                                attrs["prefix" if k == "prefix" else "name"] = "".join(_strings(value))
                            elif k == "middleware":
                                attrs["middleware"] += _strings(value)
                            elif k == "withoutMiddleware":
                                attrs["without"] += _strings(value)
                groups.append((chain.pos, chain.end, attrs))
        for chain in chains:
            head = chain.segs[0] if chain.segs else None
            call = next((s for s in chain.segs if s["name"] in VERBS | {"resource", "apiResource"}), None)
            if not head or not call or any(s["name"] == "group" for s in chain.segs):
                continue
            outer = sorted((g for g in groups if g[0] < chain.pos and chain.end <= g[1]), key=lambda g: g[0])
            prefix = "/".join(a["prefix"].strip("/") for _, _, a in outer if a["prefix"])
            name_prefix = "".join(a["name"] for _, _, a in outer)
            middleware = [m for _, _, a in outer for m in a["middleware"]]
            removed_middleware = [m for _, _, a in outer for m in a["without"]]
            group_controller = next((a["controller"] for _, _, a in reversed(outer) if a["controller"]), None)
            args = call["args"] or []
            name, only, excluded = None, None, []
            for seg in chain.segs:
                values = [s for a in (seg["args"] or []) for s in _strings(a)]
                if seg["name"] == "name" and values:
                    name = values[0]
                elif seg["name"] == "middleware":
                    middleware += values
                elif seg["name"] == "withoutMiddleware":
                    removed_middleware += values
                elif seg["name"] == "only":
                    only = values
                elif seg["name"] == "except":
                    excluded = values
            uri_index = 1 if call["name"] == "match" else 0
            if len(args) <= uri_index or args[uri_index]["t"] != "str":
                continue
            uri = "/".join(x for x in (prefix, args[uri_index]["v"].strip("/")) if x) or "/"
            removed_keys = {_middleware_key(value, aliases) for value in removed_middleware}
            middleware = [value for value in middleware if _middleware_key(value, aliases) not in removed_keys]
            if call["name"] in ("resource", "apiResource"):
                controller = args[1].get("v") if len(args) > 1 else None
                base = args[0]["v"].strip("/").replace("/", ".")
                for action, verb in RESOURCE_ACTIONS.items():
                    if call["name"] == "apiResource" and action in ("create", "edit"):
                        continue
                    if (only is not None and action not in only) or action in excluded:
                        continue
                    suffix = {"create": "/create", "show": "/{id}", "edit": "/{id}/edit",
                              "update": "/{id}", "destroy": "/{id}"}.get(action, "")
                    routes.append(Route(verb, uri + suffix, f"{name_prefix}{base}.{action}", controller,
                                        action, tuple(middleware), path, call["line"]))
                continue
            controller = action = None
            handler = args[uri_index + 1] if len(args) > uri_index + 1 else None
            if handler and handler["t"] == "array" and len(handler["v"]) == 2:
                controller, action = handler["v"][0][1].get("v"), handler["v"][1][1].get("v")
            elif handler and handler["t"] == "class":
                controller, action = handler["v"], "__invoke"
            elif handler and handler["t"] == "str":
                if "@" in handler["v"]:
                    controller, action = handler["v"].split("@", 1)
                    controller = index.by_short(controller) or controller
                else:
                    controller, action = group_controller, handler["v"]
            routes.append(Route(call["name"], uri, name_prefix + name if name else None,
                                controller, action, tuple(middleware), path, call["line"]))
    return routes


def run(ctx: Context) -> list[Finding]:
    before, after = extract(ctx.base), extract(ctx.target)
    base_aliases = _middleware_aliases(ctx.base)
    target_aliases = _middleware_aliases(ctx.target)
    findings: list[Finding] = []
    target = ctx.target

    # MG010: a route that points at a missing controller or method.
    old_broken = {(r.controller, r.action) for r in before
                  if r.controller in ctx.base.classes and not ctx.base.has_method(r.controller, r.action)}
    for route in after:
        cls = route.controller
        if not cls or (cls, route.action) in old_broken:
            continue
        missing_class = cls not in target.classes and cls in ctx.base.classes
        missing_method = cls in target.classes and not target.has_method(cls, route.action)
        if not (missing_class or missing_method):
            continue
        old = ctx.base.classes.get(cls)
        method = old.methods.get(route.action) if old else None
        changed = (Location(old.path, method.line if method else old.line, "base")
                   if old and ctx.change_for(old.path) else Location(route.path, route.line))
        findings.append(Finding(
            "MG010", "critical",
            f"Route {route.verb.upper()} {route.uri} points to missing {cls.rsplit(chr(92), 1)[-1]}::{route.action}()",
            "Requests to this route will fail with a server error.", changed,
            Location(route.path, route.line), "Restore the action or update the route definition.",
            "high", "confirmed_error", {"affected_code": target.line_text(route.path, route.line)}))

    # Route files are mounted with different Laravel groups (notably /api for
    # routes/api.php). Matching only on verb + URI can pair an API route with a
    # web route that has the same source URI and report the API middleware as
    # removed from the web route.
    after_by_key = {(r.path, r.verb, r.uri): r for r in after}
    after_names = {r.name for r in after if r.name}
    for route in before:
        now = after_by_key.get((route.path, route.verb, route.uri))
        evidence = {"before": ctx.base.line_text(route.path, route.line)}
        old_location = Location(route.path, route.line, "base")
        if now is None:
            findings.append(Finding(
                "MG021", "medium", f"Route {route.verb.upper()} {route.uri} was removed or changed",
                "Clients, links or redirects using this verb and URI will get 404/405.",
                old_location, old_location, "Keep the old route, redirect it, or update all consumers.",
                "medium", evidence=evidence))
        else:
            before_controller, before_unknown = _controller_middleware(ctx.base, route)
            after_controller, after_unknown = _controller_middleware(ctx.target, now)
            before_framework = _framework_middleware(ctx.base, route)
            after_framework = _framework_middleware(ctx.target, now)
            before_stack = ([(m, f"{route.path}:{route.line}") for m in route.middleware]
                            + before_controller + before_framework)
            after_stack = ([(m, f"{now.path}:{now.line}") for m in now.middleware]
                           + after_controller + after_framework)
            after_keys = {_middleware_key(m, target_aliases) for m, _ in after_stack}
            lost_entries = []
            seen_lost = set()
            for middleware, source in before_stack:
                key = _middleware_key(middleware, base_aliases)
                if key not in after_keys and key not in seen_lost:
                    lost_entries.append((middleware, source))
                    seen_lost.add(key)
            lost = [middleware for middleware, _ in lost_entries]
            if lost:
                guard = any(m.startswith(("auth", "can:", "verified", "throttle", "signed")) for m in lost)
                uncertain = before_unknown or after_unknown
                changed_path, changed_line = lost_entries[0][1].rsplit(":", 1)
                findings.append(Finding(
                    "MG022", "medium" if uncertain else "high" if guard else "medium",
                    f"Middleware removed from {route.verb.upper()} {route.uri}: {', '.join(lost)}",
                    ("The effective middleware stack changed. A controller's middleware could not be fully resolved, so the remaining protection is uncertain."
                     if uncertain else
                     "The effective middleware stack no longer contains this middleware in the route or parsed controller declarations. Global or runtime-added middleware may still apply."),
                    Location(changed_path, int(changed_line), "base" if changed_path != now.path else "target"),
                    Location(now.path, now.line),
                    "Check the effective Laravel route middleware list. Restore the middleware if no equivalent protection applies.",
                    "low" if uncertain else "medium", evidence={
                        **evidence,
                        "before_effective_middleware": [m for m, _ in before_stack],
                        "after_effective_middleware": [m for m, _ in after_stack],
                        "controller_middleware_before": [m for m, _ in before_controller],
                        "controller_middleware_after": [m for m, _ in after_controller],
                        "framework_middleware_before": [m for m, _ in before_framework],
                        "framework_middleware_after": [m for m, _ in after_framework],
                        "after": target.line_text(now.path, now.line),
                    }))
        if route.name and route.name not in after_names:
            findings.extend(_name_users(ctx, route, old_location, evidence))
    return findings


def _name_users(ctx: Context, route: Route, changed: Location, evidence: dict) -> list[Finding]:
    out = []
    for path, php in ctx.target.files.items():
        for chain in php.chains:
            calls = []
            if chain.root["kind"] == "func" and chain.root["name"] in ("route", "to_route"):
                calls.append((chain.root.get("args"), chain.line))
            calls += [(s["args"], s["line"]) for s in chain.segs if s["name"] == "route" and s["args"]]
            for args, line in calls:
                if args and args[0].get("v") == route.name:
                    out.append(Finding(
                        "MG020", "critical", f"Route name '{route.name}' no longer exists but is still used",
                        "Generating this URL throws RouteNotFoundException.", changed,
                        Location(path, line), "Restore the route name or update this reference.",
                        "high", "confirmed_error",
                        {**evidence, "affected_code": ctx.target.line_text(path, line)}))
    return out
