import ast
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "scripts" / "make_videos.py"


def test_every_feature_generator_returns_frames() -> None:
    tree = ast.parse(SRC.read_text())
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    features = next(
        n.value for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "FEATURES"
    )
    assert isinstance(features, ast.Dict)
    for name in (v.id for v in features.values):
        returns = [r for r in ast.walk(funcs[name]) if isinstance(r, ast.Return) and r.value is not None]
        assert returns, f"{name}() never returns frames"
        top = [s for s in funcs[name].body if isinstance(s, ast.Return) and s.value is not None]
        assert top, f"{name}() has no top-level `return frames`"
