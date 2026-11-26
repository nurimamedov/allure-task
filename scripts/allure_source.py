"""Find Kotlin tests linked to an Allure case through literal @AllureLink annotations."""
from pathlib import Path
import re

SOURCE_TOKEN = re.compile(
    r'//[^\n]*|/\*|"""[\s\S]*?"""|"(?:\\.|[^"\\])*"|'
    r"'(?:\\.|[^'\\])*'|`[^`]+`|[^\W\d]\w*|\S")


def source_tokens(source):
    position = 0
    while match := SOURCE_TOKEN.search(source, position):
        token, position = match.group(), match.end()
        if token == "/*":
            level = 1
            for delimiter in re.finditer(r"/\*|\*/", source[position:]):
                level += 1 if delimiter.group() == "/*" else -1
                if not level:
                    position += delimiter.end()
                    break
            else:
                return
        elif not token.startswith("//"):
            yield token


def declarations(source):
    # shortcut: literal Kotlin annotations only; computed annotations need a compiler-backed index.
    tokens = list(source_tokens(source))
    package, depth, parens, pending_class = "", 0, 0, None
    classes, ids, found = [], [], []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token == "package" and i + 1 < len(tokens):
            package = tokens[i + 1]
            i += 2
            while i + 1 < len(tokens) and tokens[i] == ".":
                package += "." + tokens[i + 1]
                i += 2
            continue
        if token == "@" and i + 1 < len(tokens):
            annotation = tokens[i + 1]
            i += 2
            while i + 1 < len(tokens) and tokens[i] == ".":
                annotation = tokens[i + 1]
                i += 2
            if i < len(tokens) and tokens[i] == "(":
                level = 1
                i += 1
                while i < len(tokens) and level:
                    value = tokens[i]
                    level += (value == "(") - (value == ")")
                    if annotation == "AllureLink" and value.startswith('"'):
                        ids.extend(re.split(r"[,\s_]+", value.strip('"')))
                    i += 1
            continue
        if token == "class" and i + 1 < len(tokens) and (i == 0 or tokens[i - 1] not in ("annotation", "enum", ".")):
            name = tokens[i + 1].strip("`")
            owner = classes[-1][1] + "$" if classes else package + "." if package else ""
            pending_class = (owner + name, parens)
            found.append(("class", owner + name, tuple(ids)))
            ids = []
            i += 2
            continue
        if token == "fun" and i + 1 < len(tokens):
            method = tokens[i + 1].strip("`")
            if classes:
                found.append(("method", classes[-1][1] + "#" + method, tuple(ids)))
            ids = []
        if token in ("val", "var", "object", "typealias"):
            ids = []
        if token == "(":
            parens += 1
        elif token == ")":
            parens -= 1
        elif token == "{":
            depth += 1
            if pending_class and parens == pending_class[1]:
                classes.append((depth, pending_class[0]))
                pending_class = None
        elif token == "}":
            if classes and classes[-1][0] == depth:
                classes.pop()
            depth -= 1
        i += 1
    return found


def allure_lookup(repo, case_id):
    """Return sorted (module, surefire selector) pairs whose @AllureLink names case_id.

    The module is the directory that holds src/test, relative to the repository root.
    """
    root, hits = Path(repo), set()
    for path in root.glob("**/src/test/**/*.kt"):
        if ".git" in path.parts or "target" in path.parts or "build" in path.parts:
            continue
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = path.relative_to(root).as_posix()
        module = rel.split("/src/test/", 1)[0] if not rel.startswith("src/test/") else "."
        hits.update((module, selector) for _, selector, ids in declarations(source) if case_id in ids)
    return sorted(hits)
