"""What each builder and each pass can read, found from the source alone.

cache.py and checks/verdicts.py used one key over every file. That key is
safe, but one edited parameter then rebuilds every solid and runs every pass
again. This module gives each builder and each pass a key of its own, so an
edit moves only the keys of the code that can read it.

The key must never be too narrow, because a narrow key serves a stale solid.
So the analysis does not follow Python name resolution. It uses a rule that is
wider than any resolution:

- Each top-level function, class, method and assignment of a tracked file is
  a node with the name it binds.
- A node refers to every node whose name occurs in its source as an
  identifier, as an attribute name, or as a string. The module that the name
  comes from does not matter. Two nodes that share a name are both taken.
- The key of a name is a hash over every node that its references reach,
  plus SALT.

As a result, a call through an alias, a re-export, a method, a table of
functions or `getattr()` with a literal name is always inside the set. A
parameter is a node of params.py, so `params.WALL` in a function body puts
`WALL` and the assignment that sets it in the key.

A node is hashed as its syntax tree without docstrings. A comment, a blank
line or a rationale docstring therefore does not move a key.

The rule cannot see three things, and each one has a guard:

- Code that runs when a module loads and is not an assignment. Such a
  statement goes into the `<init>` node of its module, and every node of
  every module depends on it.
- A name that is built at run time, such as `globals()[name]`. The names in
  DYNAMIC are refused: a tracked file that uses one makes every key depend on
  that whole file.
- A data file. SALT holds the hash of each board, font and glyph file, and
  the versions of the geometry libraries, so those move every key.

`audit.py` proves the rule against a real run. It records each function that
a builder or a pass calls and each parameter that it reads. It fails if one
is outside the set that this module gave.
"""

import ast
import functools
import hashlib
import symtable
from pathlib import Path

HERE = Path(__file__).resolve().parent

DYNAMIC = {"eval", "exec", "globals", "locals", "__import__", "importlib", "__dict__"}
"""Names that reach code or values without naming them. See the module text."""

INIT = "<init>"


def tracked():
    """Every source file that a builder or a pass can run."""
    paths = [HERE / name for name in ("params.py", "board.py", "cache.py", "deps.py")]
    paths += sorted((HERE / "model").glob("*.py"))
    paths += sorted((HERE / "checks").glob("*.py"))
    return [path for path in paths if path.exists()]


def data_files():
    """Every file that is read as data, not as code."""
    import board

    paths = [
        board.KICAD_PCB,
        board.POS_CSV,
        board.BOARD_ONLY_STEP,
        board.ASSEMBLY_STEP,
        board.LEGACY_BOARD_ONLY_STEP,
        board.LEGACY_POS_CSV,
    ]
    for directory in (HERE / "fonts", HERE / "glyphs"):
        paths += sorted(p for p in directory.rglob("*") if p.is_file())
    return paths


def _strip_docstrings(tree):
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if (
            isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            node.body = body[1:] or [ast.Pass()]
    return tree


def _digest(node):
    return hashlib.sha256(ast.dump(node).encode()).hexdigest()


def _scope_globals(table):
    """Every name that this scope, or a scope inside it, reads as a global."""
    names = {symbol.get_name() for symbol in table.get_symbols() if symbol.is_global()}
    for child in table.get_children():
        names |= _scope_globals(child)
    return names


SAFE_DECORATORS = {
    "solid", "cache", "lru_cache", "cached_property", "wraps", "property",
    "staticmethod", "classmethod", "dataclass", "contextmanager", "_check",
}
"""Decorators that return the function, or a wrapper that only calls it.

`_check` also adds the pass to CHECKS. Only main() reads that list, and no
builder and no pass does, so that side effect is in no key. A decorator that
is not in this set can do anything when its module loads, so its function goes
to the `<init>` node of the module."""


class Graph:
    """The nodes of every tracked file, and the names each one refers to.

    A node is (module, digest, global refs, member refs). A global ref is a
    name that Python resolves in a module namespace. A member ref is an
    attribute name on an object that is not a module, so only a method or a
    class attribute can answer it.
    """

    def __init__(self, paths):
        self.paths = list(paths)
        self.stems = {path.stem for path in self.paths} | {"case", "model", "checks"}
        self.nodes = {}
        self.members = set()
        """Names of nodes that are a method or a class attribute."""
        self.lines = {}
        """{path: [(first line, last line, name)]}, to map a frame to its node."""
        self.inits = set()
        self.own = {}
        """{module: names that only this module can give to its own code}"""
        for path in self.paths:
            self._read(path)

    def _refs(self, node, module_globals, aliases, renamed):
        """(global refs, member refs) of one node.

        `module_globals` is the set of names that the node reads as globals,
        or None at module level, where every loaded name is one.
        """
        parents = {}
        for parent in ast.walk(node):
            for child in ast.iter_child_nodes(parent):
                parents[child] = parent
        wide = set()
        narrow = set()
        local = set()
        loose = False
        # A decorator, a default value and an annotation run in the scope
        # round the function, so every name in them is a global.
        outer = set()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            header = [*node.decorator_list, node.args]
            if node.returns is not None:
                header.append(node.returns)
            for part in header:
                outer |= {id(item) for item in ast.walk(part)}
        for item in ast.walk(node):
            if isinstance(item, ast.Name):
                if (
                    module_globals is not None
                    and item.id not in module_globals
                    and id(item) not in outer
                ):
                    continue
                local.add(item.id)
                if item.id in renamed:
                    wide.add(renamed[item.id])
                parent = parents.get(item)
                is_base = isinstance(parent, ast.Attribute) and parent.value is item
                if item.id in aliases and not is_base:
                    # A tracked module is used as a value here, so any object
                    # in this node can be that module.
                    loose = True
            elif isinstance(item, ast.Constant) and isinstance(item.value, str):
                if item.value.isidentifier():
                    wide.add(item.value)
            elif isinstance(item, ast.ImportFrom):
                # An import inside a function binds a local name, which the
                # scope filter above drops. The name it takes is a global of
                # another module, so it is a reference.
                wide.update(alias.name for alias in item.names)
                if not item.module:
                    loose = True
            elif isinstance(item, ast.Import):
                loose = True
        for item in ast.walk(node):
            if not isinstance(item, ast.Attribute):
                continue
            base = item.value
            on_module = (
                isinstance(base, ast.Name)
                and base.id in aliases
                and (
                    module_globals is None
                    or base.id in module_globals
                    or id(base) in outer
                )
            )
            if on_module or loose:
                wide.add(item.attr)
            narrow.add(item.attr)
        return wide, narrow, local

    def _add(self, path, name, node, scope, aliases, renamed, member=False, extra=()):
        module = str(path.relative_to(HERE))
        wide, narrow, local = self._refs(node, scope, aliases, renamed)
        local |= set(extra)
        self.nodes.setdefault(name, []).append((module, _digest(node), wide, narrow, local))
        if member:
            self.members.add(name)
        first = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])
        self.lines.setdefault(str(path), []).append((first, node.end_lineno, name))

    def _imports(self, tree):
        """(names that are a tracked module here, {local name: imported name})."""
        aliases = set()
        renamed = {}
        for item in ast.walk(tree):
            if isinstance(item, ast.Import):
                for alias in item.names:
                    root = alias.name.split(".")[0]
                    last = alias.name.split(".")[-1]
                    if alias.asname:
                        if last in self.stems:
                            aliases.add(alias.asname)
                    elif root in self.stems:
                        aliases.add(root)
            elif isinstance(item, ast.ImportFrom):
                for alias in item.names:
                    local = alias.asname or alias.name
                    if alias.name in self.stems:
                        aliases.add(local)
                    if alias.asname and alias.asname != alias.name:
                        renamed[alias.asname] = alias.name
        return aliases, renamed

    @staticmethod
    def _own(tree):
        """The names that this module binds itself and never imports.

        Python reads a global name from the namespace of the module that holds
        the code. If the module binds the name and imports nothing with that
        name, no other module can supply it. A star import can supply any
        name, so a module with one owns nothing.
        """
        bound = set()
        imported = set()
        for statement in tree.body:
            if isinstance(statement, ast.ImportFrom):
                if any(alias.name == "*" for alias in statement.names):
                    return frozenset()
                imported |= {alias.asname or alias.name for alias in statement.names}
            elif isinstance(statement, ast.Import):
                imported |= {(a.asname or a.name).split(".")[0] for a in statement.names}
            elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                bound.add(statement.name)
            else:
                bound |= {
                    item.id
                    for item in ast.walk(statement)
                    if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store)
                }
        return frozenset(bound - imported)

    def _read(self, path):
        text = path.read_text()
        tree = _strip_docstrings(ast.parse(text))
        table = symtable.symtable(text, str(path), "exec")
        scopes = {}
        for child in table.get_children():
            scopes.setdefault(child.get_name(), []).append(child)
        module = str(path.relative_to(HERE))
        aliases, renamed = self._imports(tree)
        self.own[module] = self._own(tree)
        init = f"{INIT}:{module}"
        used = set()
        for item in ast.walk(tree):
            if isinstance(item, ast.Name):
                used.add(item.id)
            elif isinstance(item, ast.Attribute):
                used.add(item.attr)
        if used & DYNAMIC and path.name != "deps.py":
            whole = ast.parse(text)
            whole.lineno, whole.end_lineno = 1, len(text.splitlines())
            self._add(path, init, whole, None, aliases, renamed)
            self.inits.add(init)

        def scope_of(statement):
            for candidate in scopes.get(statement.name, ()):
                if candidate.get_lineno() in (
                    statement.lineno,
                    *(d.lineno for d in statement.decorator_list),
                ):
                    return candidate
            raise RuntimeError(f"deps: no scope for {statement.name} in {path}")

        def decorators_safe(statement):
            for decorator in statement.decorator_list:
                target = decorator.func if isinstance(decorator, ast.Call) else decorator
                name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")
                if name not in SAFE_DECORATORS:
                    return False
            return True

        top_names = {
            item.id
            for statement in tree.body
            if isinstance(statement, (ast.Assign, ast.AnnAssign))
            for item in ast.walk(statement)
            if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store)
        }
        for statement in tree.body:
            if isinstance(statement, (ast.Import, ast.ImportFrom, ast.Pass)):
                continue
            if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant):
                continue
            if self._is_main_guard(statement):
                continue
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self._add(
                    path, statement.name, statement,
                    _scope_globals(scope_of(statement)), aliases, renamed,
                )
                if not decorators_safe(statement):
                    self._add(path, init, statement, None, aliases, renamed)
                    self.inits.add(init)
            elif isinstance(statement, ast.ClassDef):
                self._class(path, statement, scope_of(statement), aliases, renamed)
            elif self._is_guard(statement):
                continue
            else:
                simple = isinstance(statement, (ast.Assign, ast.AnnAssign, ast.AugAssign))
                targets = (
                    statement.targets if isinstance(statement, ast.Assign)
                    else [statement.target] if simple else []
                )
                plain = simple and all(
                    isinstance(leaf, (ast.Name, ast.Tuple, ast.List, ast.Starred))
                    for target in targets
                    for leaf in ast.walk(target)
                    if not isinstance(leaf, ast.expr_context)
                )
                names = {
                    item.id
                    for item in ast.walk(statement)
                    if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store)
                }
                receiver = None if plain else self._receiver(statement, top_names)
                if receiver:
                    names = {receiver}
                for name in names:
                    self._add(path, name, statement, None, aliases, renamed)
                if not plain and not receiver:
                    # A loop, a test or a call. It can change what any name
                    # holds when the module loads.
                    self._add(path, init, statement, None, aliases, renamed)
                    self.inits.add(init)

    MUTATORS = {
        "update", "append", "extend", "add", "setdefault", "insert", "pop",
        "remove", "clear", "sort", "discard",
    }

    @classmethod
    def _receiver(cls, statement, top_names):
        """The module-level name that this statement changes in place, or None.

        `TABLE[key] = value` and `TABLE.update(...)` change the object that
        TABLE names and nothing else, so the statement is part of the TABLE
        node. Every reader of the table names it, and so takes the statement.
        """
        target = None
        if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
            target = statement.targets[0]
            if not isinstance(target, (ast.Subscript, ast.Attribute)):
                return None
            target = target.value
        elif isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
            func = statement.value.func
            if not (isinstance(func, ast.Attribute) and func.attr in cls.MUTATORS):
                return None
            target = func.value
        if isinstance(target, ast.Name) and target.id in top_names:
            return target.id
        return None

    @staticmethod
    def _is_guard(statement):
        """True for `assert`, and for an `if` that only raises.

        A guard stops the run or does nothing. It changes no value, so a
        result that exists does not depend on it.
        """
        if isinstance(statement, ast.Assert):
            return True
        return (
            isinstance(statement, ast.If)
            and not statement.orelse
            and all(isinstance(item, ast.Raise) for item in statement.body)
        )

    def _class(self, path, statement, scope, aliases, renamed):
        """A class is one node without its plain methods. Each method is a
        node too.

        A method refers to its class, so the bases and the class attributes
        are in its key. The class refers to its special methods, because
        Python calls those without their names. It does not refer to the
        others. If it did, one read of `solids.front` would take every other
        property of that class.
        """
        methods = [
            item
            for item in statement.body
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]
        special = [m.name for m in methods if m.name.startswith("__")]
        shell = ast.ClassDef(
            name=statement.name,
            bases=statement.bases,
            keywords=statement.keywords,
            body=[item for item in statement.body if item not in methods] or [ast.Pass()],
            decorator_list=statement.decorator_list,
        )
        ast.copy_location(shell, statement)
        shell.end_lineno = statement.end_lineno
        self._add(path, statement.name, shell, None, aliases, renamed, extra=special)
        children = {}
        for child in scope.get_children():
            children.setdefault(child.get_name(), []).append(child)
        for item in shell.body:
            for leaf in ast.walk(item):
                if isinstance(leaf, ast.Name) and isinstance(leaf.ctx, ast.Store):
                    self._add(
                        path, leaf.id, item, None, aliases, renamed,
                        member=True, extra=[statement.name],
                    )
        for method in methods:
            table = next(
                c for c in children[method.name]
                if c.get_lineno() in (method.lineno, *(d.lineno for d in method.decorator_list))
            )
            self._add(
                path, method.name, method, _scope_globals(table), aliases, renamed,
                member=True, extra=[statement.name],
            )

    @staticmethod
    def _is_main_guard(statement):
        return (
            isinstance(statement, ast.If)
            and isinstance(statement.test, ast.Compare)
            and isinstance(statement.test.left, ast.Name)
            and statement.test.left.id == "__name__"
        )

    @functools.cache
    def closure(self, name):
        """Every (name, module) node that `name` can reach, itself included."""
        seen = set()
        stack = [(name, None), *((init, None) for init in self.inits)]
        while stack:
            current, home = stack.pop()
            for entry in self.nodes.get(current, ()):
                module = entry[0]
                if home is not None and module != home:
                    continue
                if (current, module) in seen:
                    continue
                seen.add((current, module))
                _, _, wide, narrow, local = entry
                stack.extend((ref, None) for ref in wide)
                stack.extend((ref, None) for ref in narrow & self.members)
                own = self.own[module]
                stack.extend((ref, module if ref in own else None) for ref in local)
        return frozenset(seen)

    def names(self, name):
        return frozenset(member for member, _ in self.closure(name))

    @functools.cache
    def key(self, name):
        """The hash of everything that `name` can read, without the salt."""
        if name not in self.nodes:
            raise KeyError(f"deps: no tracked file defines {name!r}")
        digest = hashlib.sha256()
        for member, module in sorted(self.closure(name)):
            for entry in sorted(self.nodes[member], key=lambda n: n[:2]):
                if entry[0] == module:
                    digest.update(f"{member}\0{module}\0{entry[1]}\0".encode())
        return digest.hexdigest()

    def owner(self, filename, line):
        """The innermost node that holds this line of a tracked file, or None."""
        best = None
        for first, last, name in self.lines.get(filename, ()):
            if first <= line <= last and (best is None or first >= best[0]):
                best = (first, name)
        return best[1] if best else None


@functools.cache
def graph():
    return Graph(tracked())


@functools.cache
def salt():
    """A hash of every input that is not tracked source."""
    digest = hashlib.sha256()
    root = HERE.parent
    for path in data_files():
        name = str(path.relative_to(root)) if path.is_relative_to(root) else str(path)
        content = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ""
        digest.update(f"{name}\0{content}\0".encode())
    for package in ("build123d", "cadquery-ocp", "trimesh", "numpy"):
        digest.update(f"{package}\0{_version(package)}\0".encode())
    return digest.hexdigest()


def _version(package):
    from importlib import metadata

    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return ""


@functools.cache
def key(name):
    """The 16-digit key of one builder, pass or parameter name."""
    return hashlib.sha256(f"{graph().key(name)}\0{salt()}".encode()).hexdigest()[:16]


def closure(name):
    """Every node name that `name` can reach."""
    return graph().names(name)
