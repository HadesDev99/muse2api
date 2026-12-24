"""Static regression: hatch_gw must never block cookie import."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_IMPORT = ("hatch_sess",)


def python_constant(path: Path, name: str):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            target = node.targets[0] if isinstance(node, ast.Assign) else node.target
            if isinstance(target, ast.Name) and target.id == name:
                return tuple(ast.literal_eval(node.value))
    raise AssertionError(f"{name} not found in {path}")


engine = python_constant(ROOT / "src" / "muse2api" / "engine.py", "ESSENTIAL_COOKIES")
store = python_constant(ROOT / "src" / "muse2api" / "store.py", "ESSENTIAL_COOKIES")

assert engine == store == EXPECTED_IMPORT, (engine, store)
assert "hatch_gw" not in engine
admin = (ROOT / "src" / "muse2api" / "static" / "admin.html").read_text(encoding="utf-8")
assert "muse.ai 的 4 条核心 cookie" not in admin
assert "muse.ai's 4 core cookies" not in admin
assert "không chặn nhập" in admin
assert "Required cookies:" in admin
assert "does not block import" in admin
print("PASS: server requires only hatch_sess; hatch_vml is optional")
