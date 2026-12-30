"""One tool's parser within scripts/extractors.py: finding it, replacing it, and checking a replacement.

A parser is the function registered with @extractor("<tool>"), plus the top-level functions and
constants named after it (karpenter_rows, KYVERNO_WORDING). An automated repair may change one
parser and nothing else, and only with the code allowed here: the helpers in extractors.py, a few
builtins, and plain string, list, dict and regular expression methods. That leaves no way to import
anything, open a file, read the environment or reach another host.

Everything here reads the code without running it, so jobs that hold secrets can use it.
"""

import ast
import functools
import symtable
import unicodedata

PARSERS_FILE = "scripts/extractors.py"
MAX_LINES = 150
HELPERS = {"UpstreamChanged", "commit_sha", "contiguous", "file_commit", "has_tag", "listdir", "minor_list", "minor_range", "minors",
           "need", "paged", "plain", "read", "released_branches", "stable_releases", "table_rows", "table_under",
           "tables_under", "version_key", "versioned"}
MODULES = {"re", "urllib", "yaml"}
BUILTINS = {"all", "any", "bool", "dict", "enumerate", "filter", "int", "isinstance", "len", "list", "map", "max", "min",
            "next", "range", "reversed", "set", "sorted", "str", "sum", "tuple", "zip"}
ATTRIBUTES = {
    # strings
    "count", "endswith", "find", "index", "isdigit", "join", "lower", "lstrip", "partition", "removeprefix",
    "removesuffix", "replace", "rpartition", "rsplit", "rstrip", "split", "splitlines", "startswith", "strip", "upper",
    # lists, dicts and sets
    "add", "append", "extend", "get", "insert", "items", "keys", "pop", "remove", "reverse", "setdefault", "sort",
    "union", "update", "values",
    # regular expressions
    "DOTALL", "I", "IGNORECASE", "M", "MULTILINE", "S", "end", "escape", "findall", "finditer", "fullmatch", "group",
    "groups", "match", "search", "span", "start", "sub",
    # yaml.safe_load, yaml.load(..., Loader=yaml.BaseLoader), urllib.parse.quote and the errors of CATCHABLE
    "BaseLoader", "HTTPError", "YAMLError", "code", "error", "load", "parse", "quote", "safe_load",
}
CATCHABLE = {"urllib.error.HTTPError", "yaml.YAMLError"}  # never UpstreamChanged, and so never Exception
NODES = (
    ast.FunctionDef, ast.arguments, ast.arg, ast.Lambda, ast.Return, ast.Assign, ast.AugAssign, ast.For, ast.While,
    ast.If, ast.Raise, ast.Try, ast.ExceptHandler, ast.Expr, ast.Pass, ast.Break, ast.Continue, ast.BoolOp, ast.BinOp,
    ast.UnaryOp, ast.IfExp, ast.Dict, ast.Set, ast.List, ast.Tuple, ast.ListComp, ast.SetComp, ast.DictComp,
    ast.GeneratorExp, ast.comprehension, ast.Compare, ast.Call, ast.keyword, ast.JoinedStr, ast.FormattedValue,
    ast.Constant, ast.Attribute, ast.Subscript, ast.Slice, ast.Starred, ast.Name, ast.NamedExpr, ast.Load, ast.Store,
    ast.boolop, ast.unaryop, ast.cmpop, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.BitOr, ast.BitAnd,
)


@functools.lru_cache(maxsize=8)
def parse(text):
    return ast.parse(text)


def registered(node):
    """The tool a top-level function is the parser of, or None."""
    for item in getattr(node, "decorator_list", []):
        if isinstance(item, ast.Call) and isinstance(item.func, ast.Name) and item.func.id == "extractor" \
                and len(item.args) == 1 and isinstance(item.args[0], ast.Constant) and not item.keywords:
            return item.args[0].value
    return None


def name_of(node):
    if isinstance(node, ast.FunctionDef):
        return node.name
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        return node.targets[0].id
    return ""


def span(node):
    """First and last line of a top-level statement, decorators included."""
    return min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", []))]), node.end_lineno


def split(text, tool):
    """(the parser's statements, every other top-level statement). Raises ValueError if the tool has no one parser."""
    tree = parse(text)
    parsers = {node.name: registered(node) for node in tree.body if registered(node) is not None}
    own = [name for name, registered_tool in parsers.items() if registered_tool == tool]
    if len(own) != 1:
        raise ValueError(f"found {len(own)} parsers for {tool}, expected one")

    def owner(node):  # the longest parser name it is named after, so istio_x_rows would belong to istio_x, not istio
        name = name_of(node).lower()
        return max((p for p in parsers if name == p or name.startswith(p + "_")), key=len, default=None)
    mine = [node for node in tree.body if owner(node) == own[0]]
    return mine, [node for node in tree.body if node not in mine]


def source(text, nodes):
    """The statements' own lines, two blank lines apart. Comments between statements are left out."""
    lines = text.split("\n")
    return "\n\n\n".join("\n".join(lines[first - 1:last]) for first, last in map(span, nodes)) + "\n"


def parser_source(text, tool):
    return source(text, split(text, tool)[0])


def replace(text, tool, proposal):
    """extractors.py with the tool's parser replaced by the proposal. Raises ValueError."""
    try:
        mine, others = split(proposal, tool)
    except SyntaxError as exc:
        raise ValueError(f"not valid Python: {exc.msg} (line {exc.lineno})") from None
    if others:
        raise ValueError("the proposal holds more than the parser and what is named after it")
    old, _ = split(text, tool)
    main = next(node for node in old if registered(node))
    lines = text.split("\n")
    for node in sorted(old, key=lambda n: n.lineno, reverse=True):  # from the end, so earlier line numbers stay valid
        first, last = span(node)
        if node is main:
            lines[first - 1:last] = source(proposal, mine).rstrip("\n").split("\n")
            continue
        while last < len(lines) and not lines[last].strip():
            last += 1  # the blank lines after it go too
        del lines[first - 1:last]
    return "\n".join(lines)


def outside(text, mine, others):
    """Everything but the parser, for comparison. Only blank lines between statements are ignored."""
    owned = {n for node in mine for n in range(span(node)[0], span(node)[1] + 1)}
    inside = {n for node in others for n in range(span(node)[0], span(node)[1] + 1)}
    return ([ast.dump(node) for node in others],
            [line for n, line in enumerate(text.split("\n"), 1) if n not in owned and (n in inside or line.strip())])


def symbols(table):
    """Every name in the functions of a symbol table, with how it is used there."""
    for child in table.get_children():
        yield from symbols(child)
    if table.get_type() != "module":
        yield from table.get_symbols()


def literal(node):
    try:
        ast.literal_eval(node)
        return True
    except ValueError:
        return False


def code_problems(text, mine, tool):
    """Why the parser's own code is not allowed (empty if it is)."""
    problems = set()
    own_names = {name_of(node) for node in mine}
    for node in mine:
        if isinstance(node, ast.Assign):
            if not literal(node.value):
                problems.add(f"{name_of(node)} is not a plain constant")
            continue
        if len(node.decorator_list) != (1 if registered(node) else 0):
            problems.add(f"{node.name} has another decorator")
        if not all(literal(d) for d in [*node.args.defaults, *(d for d in node.args.kw_defaults if d)]):
            problems.add(f"{node.name} has a default argument that is not a plain constant")
        for inner in (n for part in [node.args, *node.body] for n in ast.walk(part)):
            if not isinstance(inner, NODES):
                problems.add(f"line {getattr(inner, 'lineno', '?')}: {type(inner).__name__} is not allowed")
            elif isinstance(inner, ast.FunctionDef) and (inner.decorator_list or inner.returns or inner.type_params):
                problems.add(f"line {inner.lineno}: an inner function has a decorator or annotation")
            elif isinstance(inner, ast.arg) and inner.annotation:
                problems.add(f"line {inner.lineno}: annotations are not allowed")
            elif isinstance(inner, ast.Attribute) and (inner.attr not in ATTRIBUTES or not isinstance(inner.ctx, ast.Load)):
                problems.add(f"line {inner.lineno}: attribute .{inner.attr} is not allowed")
            elif isinstance(inner, ast.Try) and inner.finalbody:
                problems.add(f"line {inner.lineno}: finally is not allowed")
            elif isinstance(inner, ast.ExceptHandler):
                caught = inner.type.elts if isinstance(inner.type, ast.Tuple) else [inner.type]
                if not all(item is not None and ast.unparse(item) in CATCHABLE for item in caught):
                    problems.add(f"line {inner.lineno}: only {' and '.join(sorted(CATCHABLE))} may be caught")
            elif isinstance(inner, ast.Raise) and inner.exc is not None and not (
                    isinstance(inner.exc, ast.Call) and ast.unparse(inner.exc.func) == "UpstreamChanged"):
                problems.add(f"line {inner.lineno}: only UpstreamChanged may be raised")
        if node.returns or node.type_params:
            problems.add(f"{node.name}: annotations are not allowed")
    body = source(text, mine)
    used = list(symbols(symtable.symtable(body, tool, "exec")))
    unknown = {s.get_name() for s in used if s.is_global()} - HELPERS - MODULES - BUILTINS - own_names
    problems |= {f"{name} is not a name a parser may use" for name in unknown}
    # a parser with a need() of its own could look strict and never stop
    problems |= {f"{s.get_name()} is a shared name and may not be redefined" for s in used
                 if s.get_name() in HELPERS | MODULES and (s.is_assigned() or s.is_parameter() or s.is_namespace())}
    if body.count("\n") > MAX_LINES:
        problems.add(f"the parser is over {MAX_LINES} lines")
    if any(c != "\n" and unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in body):
        problems.add("the parser holds invisible characters")
    return sorted(problems)


def check_parser(before, after, tool):
    """Why the change from before to after is not a repair of this one parser (empty if it is)."""
    try:
        old, new = split(before, tool), split(after, tool)
    except (SyntaxError, ValueError) as exc:
        return [f"{PARSERS_FILE}: {exc}"]
    problems = code_problems(after, new[0], tool)
    if outside(before, *old) != outside(after, *new):
        problems.append(f"{PARSERS_FILE}: something other than the {tool} parser changed")
    return problems
