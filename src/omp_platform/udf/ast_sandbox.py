"""Restricted Fluent C dialect. No compiler, includes or user macros run in this pass."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re
import stat

from omp_platform.security import resolve_confined_path
from omp_platform.security.paths import file_stamp
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict


class UdfError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class SourceAudit:
    source_sha256: str | None
    violations: tuple[str, ...]
    entries: tuple[tuple[str, str], ...] = ()

    @property
    def verdict(self):
        return Verdict.FAIL if self.violations else MECHANICAL_MAX_VERDICT


def read_regular(path: Path, limit: int = 1024**2) -> bytes:
    path = Path(path).absolute()
    path = resolve_confined_path(path, [path.anchor], must_exist=True)
    if not stat.S_ISREG(path.lstat().st_mode):
        raise UdfError("S2_INVALID_FILE")
    before = file_stamp(path, exclusive=True)
    if before[2] > limit:
        raise UdfError("S2_FILE_SIZE")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if file_stamp(path, exclusive=True) != before:
        raise UdfError("S2_FILE_CHANGED")
    return data


def audit_source(path: Path) -> SourceAudit:
    if Path(path).suffix.lower() not in {".c", ".h"}:
        return SourceAudit(None, ("S2_EXTERNAL_BINARY_DENIED",))
    try:
        return audit_source_bytes(read_regular(path))
    except (OSError, ValueError):
        return SourceAudit(None, ("S2_INVALID_FILE",))


def audit_source_bytes(data: bytes) -> SourceAudit:
    digest = sha256(data).hexdigest()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError:
        return SourceAudit(digest, ("S2_INVALID_UTF8",))
    return _audit(text, digest, expanded=False)


def audit_expanded_c_ast(expanded_source: str, *, entries=()) -> SourceAudit:
    return _audit(expanded_source, sha256(expanded_source.encode()).hexdigest(),
                  expanded=True, entries=entries)


_ID = r"[A-Za-z_]\w*"
_SIGNATURES = {
    "DEFINE_SOURCE": "double {0}(int {1}, void *{2}, double *{3}, int {4})",
    "DEFINE_PROFILE": "void {0}(void *{1}, int {2})",
    "DEFINE_PROPERTY": "double {0}(int {1}, void *{2})",
}
MATH = frozenset("sin cos tan asin acos atan atan2 sqrt fabs exp log log10 pow fmin fmax floor ceil "
                 "fmod sinh cosh tanh hypot expm1 log1p round".split())
NUMERIC = frozenset("C_T C_R C_P C_U C_V C_W C_VOLUME C_MU_L F_T F_P F_PROFILE MAX MIN".split())
_FORBIDDEN = re.compile(
    r"\b(?:extern|asm|__asm__?|__asm|system|popen|fopen|freopen|open|remove|rename|exec\w*|spawn\w*|"
    r"fork|CreateProcess\w*|LoadLibrary\w*|GetProcAddress|dlopen|dlsym|socket|connect|WSAStartup|"
    r"WinExec|ShellExecute\w*|getenv|putenv|setjmp|longjmp|signal|exit|abort|_popen|_Pragma|__\w+)\b",
    re.I,
)
_DS_ERROR = "S2_DEFINE_SOURCE_MISSING_DS"


def clean_directives(text: str, *, allow_macros=False) -> str:
    """Validate every include before invoking a compiler, including in raw expansion probes."""
    text = text.replace("\r\n", "\n")
    if re.search(r"[\x00-\x08\x0b-\x1f]", text):
        raise UdfError("S2_PREPROCESSOR_DENIED")
    # Do not interpret comment markers inside literals as covering a directive.
    def mask(match):
        token = match[0]
        if token.startswith("/"):
            return " " + "\n" * token.count("\n")
        return token

    text = re.sub(r'''//[^\n]*|/\*[\s\S]*?\*/|"[^"\n]*"|'[^'\n]*' ''', mask, text, flags=re.X)
    for line in text.split("\n"):
        if re.search(r"\\|\?\?|%:|_Pragma|__pragma|__has_|__embed", line):
            raise UdfError("S2_PREPROCESSOR_DENIED")
        if "#" not in line:
            continue
        if re.fullmatch(r'\s*#\s*include\s*(?:"udf\.h"|<math\.h>|<float\.h>)\s*', line):
            continue
        if re.match(r"\s*#\s*define\s+", line):
            if allow_macros:
                continue
            if re.fullmatch(r"\s*#\s*define\s+[A-Z][A-Z_0-9]*\s+[-+()]*(?:\d+\.?\d*|\.\d+)"
                            r"(?:[eE][-+]?\d+)?[fFlLuU]*\)*\s*", line):
                continue
        raise UdfError("S2_PREPROCESSOR_DENIED")
    return text


def _normalize(text, entries):
    def signature(match):
        kind, raw = match.groups()
        args = [s.strip() for s in raw.split(",")]
        if (kind not in _SIGNATURES or len(args) != (5 if kind == "DEFINE_SOURCE" else 3)
                or len(set(args)) != len(args) or args[0] in entries
                or not all(re.fullmatch(_ID, arg, re.ASCII) for arg in args)):
            raise UdfError("S2_ENTRY_DENIED")
        entries[args[0]] = kind
        return _SIGNATURES[kind].format(*args)

    text = re.sub(r"\b(DEFINE_\w+)\s*\(([^()]*)\)(?=\s*\{)", signature, text)
    text = re.sub(r"\bbegin_f_loop\s*\((\w+)\s*,\s*(\w+)\)", r"for (\1=0; \1<1; ++\1)", text)
    return re.sub(r"\bend_f_loop\s*\(\w+\s*,\s*\w+\)", ";", text)


def _walk(root):
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.named_children))


def _text(node):
    return node.text.decode()


def _writes(stmt, ds, index):
    if stmt.type != "expression_statement" or not stmt.named_children:
        return False
    expr = stmt.named_children[0]
    while expr.type == "parenthesized_expression":
        expr = expr.named_children[0]
    if expr.type != "assignment_expression" or _text(expr.child_by_field_name("operator")) != "=":
        return False
    left = expr.child_by_field_name("left")
    return (left.type == "subscript_expression" and _text(left.child_by_field_name("argument")) == ds
            and _text(left.child_by_field_name("index")) == index)


def _check_paths(body, ds, index):
    # Track reachable *unassigned* fallthroughs and switch breaks. A write kills
    # a path. A return reached while still live is an immediate counterexample.
    for node in _walk(body):
        if node.type in {"goto_statement", "labeled_statement", "continue_statement",
                         "for_statement", "while_statement", "do_statement"}:
            raise UdfError(_DS_ERROR)
        if node.type == "compound_statement" and node.parent.type == "parenthesized_expression":
            raise UdfError(_DS_ERROR)
        if node.type == "identifier" and _text(node) in (ds, index):
            parent = node.parent
            if _text(node) == ds:
                if (parent.type != "subscript_expression" or parent.child_by_field_name("argument") != node
                        or _text(parent.child_by_field_name("index")) != index):
                    raise UdfError(_DS_ERROR)
                continue
            target = node
            while parent.type == "parenthesized_expression":
                target, parent = parent, parent.parent
            if (parent.type in {"pointer_expression", "declaration", "update_expression", "array_declarator"}
                    or parent.type == "init_declarator" and parent.child_by_field_name("declarator") == target
                    or parent.type == "assignment_expression" and parent.child_by_field_name("left") == target):
                raise UdfError(_DS_ERROR)
        if node.type == "case_statement" and node.parent.parent.type != "switch_statement":
            raise UdfError(_DS_ERROR)

    def sequence(nodes, live):
        broken = False
        for node in nodes:
            if not live:
                break
            live, br = flow(node)
            broken |= br
        return live, broken

    def flow(node):
        kind = node.type
        if kind == "return_statement":
            raise UdfError(_DS_ERROR)
        if kind == "break_statement":
            return False, True
        if kind in {"compound_statement", "else_clause"}:
            return sequence(node.named_children, True)
        if kind == "if_statement":
            yes, yb = flow(node.child_by_field_name("consequence"))
            other = node.child_by_field_name("alternative")
            no, nb = flow(other) if other else (True, False)
            return yes or no, yb or nb
        if kind == "switch_statement":
            default = broken = live = False
            for case in node.child_by_field_name("body").named_children:
                if case.type != "case_statement":
                    raise UdfError(_DS_ERROR)
                value = case.child_by_field_name("value")
                default |= value is None
                live, br = sequence(case.named_children[1 if value else 0:], True)
                broken |= br
            return not default or live or broken, False
        return not _writes(node, ds, index), False

    if any(flow(body)):
        raise UdfError(_DS_ERROR)


def _inspect(root, entries, expanded):
    helpers = set()
    seen = set()
    for top in root.named_children:
        if not expanded and top.type in {"preproc_include", "preproc_def"}:
            continue
        if top.type != "function_definition":
            raise UdfError("S2_TOP_LEVEL_DENIED")
        decl = top.child_by_field_name("declarator")
        if decl.type != "function_declarator":
            raise UdfError("S2_TOP_LEVEL_DENIED")
        name = _text(decl.child_by_field_name("declarator"))
        if name in seen:
            raise UdfError("S2_ENTRY_DENIED")
        seen.add(name)
        if any(c.type == "storage_class_specifier" and _text(c) == "static" for c in top.children):
            # Helper parameters and locals are scalar. No writable aliases or
            # Fluent field access from a supposedly pure computation.
            for node in _walk(top):
                if node.type in {"pointer_declarator", "array_declarator", "subscript_expression"}:
                    raise UdfError("S2_HELPER_NOT_PURE")
                if node.type == "call_expression":
                    callee = _text(node.child_by_field_name("function"))
                    if callee in NUMERIC or callee.startswith("udf_"):
                        raise UdfError("S2_HELPER_NOT_PURE")
            helpers.add(name)
            continue
        if name not in entries:
            raise UdfError("S2_ENTRY_DENIED")
        args = []
        for param in decl.child_by_field_name("parameters").named_children:
            ids = [_text(n) for n in _walk(param) if n.type == "identifier"]
            if len(ids) != 1:
                raise UdfError("S2_ENTRY_DENIED")
            args.extend(ids)
        kind = entries[name]
        if len(args) != (4 if kind == "DEFINE_SOURCE" else 2) or len(set(args)) != len(args):
            raise UdfError("S2_ENTRY_DENIED")
        if kind == "DEFINE_SOURCE":
            _check_paths(top.child_by_field_name("body"), *args[-2:])
    if set(entries) != seen - helpers or (expanded and not seen):
        raise UdfError("S2_ENTRY_DENIED")
    allowed = MATH | NUMERIC | helpers
    if expanded:
        allowed |= {"udf_profile", "udf_face_count"} | {"udf_" + name for name in NUMERIC}
    for n in _walk(root):
        if n.type == "function_definition" and n.parent != root:
            raise UdfError("S2_TOP_LEVEL_DENIED")
        if n.type == "call_expression":
            fn = n.child_by_field_name("function")
            if fn.type != "identifier" or _text(fn) not in allowed:
                raise UdfError("S2_CALL_DENIED")
        if n.type in {"pointer_expression", "abstract_pointer_declarator", "attribute_specifier",
                      "ms_declspec_modifier", "gnu_asm_expression", "type_definition",
                      "parenthesized_declarator", "goto_statement", "labeled_statement"}:
            raise UdfError("S2_UNSAFE_SYNTAX")
        if n.type in {"function_declarator", "storage_class_specifier"} and n.parent.type != "function_definition":
            raise UdfError("S2_UNSAFE_SYNTAX")
        if n.type == "pointer_declarator" and n.parent.type != "parameter_declaration":
            raise UdfError("S2_UNSAFE_SYNTAX")
        if n.type == "compound_statement" and n.parent.type == "parenthesized_expression":
            raise UdfError("S2_UNSAFE_SYNTAX")
        if n.type == "type_identifier" and _text(n) not in {"real", "cell_t", "face_t", "Thread"}:
            raise UdfError("S2_UNSAFE_SYNTAX")


def _audit(text, digest, *, expanded, entries=()):
    try:
        from tree_sitter import Language, Parser
        import tree_sitter_c

        text = clean_directives(text)
        if expanded and "#" in text or "..." in text or _FORBIDDEN.search(text):
            raise UdfError("S2_UNSAFE_SYNTAX")
        bindings = dict(entries)
        if not expanded:
            text = _normalize(text, bindings)
        root = Parser(Language(tree_sitter_c.language())).parse(text.encode()).root_node
        if root.has_error:
            raise UdfError("S2_AST_PARSE_ERROR")
        _inspect(root, bindings, expanded)
        return SourceAudit(digest, (), tuple(bindings.items()))
    except ImportError:
        return SourceAudit(digest, ("UDF_AST_UNAVAILABLE",))
    except UdfError as exc:
        return SourceAudit(digest, (exc.code,))
    except (RecursionError, ValueError, AttributeError, IndexError, KeyError):
        return SourceAudit(digest, ("S2_AST_PARSE_ERROR",))
