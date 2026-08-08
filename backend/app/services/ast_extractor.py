from dataclasses import dataclass

from tree_sitter import Language, Node, Parser

import tree_sitter_javascript as tsjavascript
import tree_sitter_python as tspython

_PY_LANGUAGE = Language(tspython.language())
_JS_LANGUAGE = Language(tsjavascript.language())

_PARSERS = {
    "python": Parser(_PY_LANGUAGE),
    "javascript": Parser(_JS_LANGUAGE),
}

_FUNCTION_NODE_TYPES = {
    "python": {"function_definition"},
    "javascript": {"function_declaration", "method_definition", "arrow_function", "function_expression"},
}

_EXTENSION_LANGUAGE = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    # tree-sitter-javascript parses the JS subset of TS/TSX well enough for
    # function-boundary extraction; a dedicated TS grammar is future work.
    ".ts": "javascript",
    ".tsx": "javascript",
}


@dataclass
class FunctionFragment:
    name: str
    language: str
    start_line: int  # 1-indexed, inclusive
    end_line: int  # 1-indexed, inclusive
    source: str


def detect_language(file_path: str) -> str | None:
    for ext, lang in _EXTENSION_LANGUAGE.items():
        if file_path.endswith(ext):
            return lang
    return None


def _function_name(node: Node, language: str) -> str:
    if language == "python":
        for child in node.children:
            if child.type == "identifier":
                return child.text.decode()
        return "<anonymous>"

    for child in node.children:
        if child.type in ("identifier", "property_identifier"):
            return child.text.decode()

    # `const name = () => {}` carries its name on the variable_declarator,
    # not on the arrow_function node itself.
    parent = node.parent
    if parent is not None and parent.type == "variable_declarator":
        for child in parent.children:
            if child.type == "identifier":
                return child.text.decode()
    return "<anonymous>"


def _overlaps(start_line: int, end_line: int, ranges: list[tuple[int, int]]) -> bool:
    return any(start_line <= r_end and end_line >= r_start for r_start, r_end in ranges)


def extract_functions(
    source: str, file_path: str, changed_line_ranges: list[tuple[int, int]]
) -> list[FunctionFragment]:
    """Parse `source` and return only the functions/methods overlapping at
    least one of `changed_line_ranges` (1-indexed, inclusive) — the AST for
    the rest of the file is discarded, not just left unused.
    """
    language = detect_language(file_path)
    if language is None or not changed_line_ranges:
        return []

    parser = _PARSERS[language]
    tree = parser.parse(source.encode())
    function_types = _FUNCTION_NODE_TYPES[language]
    fragments: list[FunctionFragment] = []

    def walk(node: Node) -> None:
        if node.type in function_types:
            start_line = node.start_point[0] + 1
            end_line = node.end_point[0] + 1
            if _overlaps(start_line, end_line, changed_line_ranges):
                fragments.append(
                    FunctionFragment(
                        name=_function_name(node, language),
                        language=language,
                        start_line=start_line,
                        end_line=end_line,
                        source=node.text.decode(),
                    )
                )
        for child in node.children:
            walk(child)

    walk(tree.root_node)
    return fragments
