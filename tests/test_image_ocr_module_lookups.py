"""Module names spelled as text (sys.modules lookups, spawn target) still resolve after the OCR modules moved into image_ocr/."""
import ast
import importlib.util
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Each lookup is guarded by `is not None`, so a stale name never raises: VRAM just
# stays held and the Loaded models panel goes empty. That is why this reads the names.
LOOKUP_FILES = ("whisper_models.py", "vram.py", "services/loaded_models_service.py",
                "jobs/warm_worker.py", "image_ocr/ocr.py", "image_ocr/ocr_worker.py")
THIRD_PARTY = {"torch", "huggingface_hub.constants"}


def _is_sys_modules_get(node):
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get" and ast.unparse(node.func.value) == "sys.modules"
            and node.args and isinstance(node.args[0], ast.Constant))


def _strings(node):
    return [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]


def _looked_up(path):
    """(module, attribute or None) for every module name a file looks up in sys.modules."""
    with open(os.path.join(ROOT, path), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    found = set()
    for node in ast.walk(tree):
        if _is_sys_modules_get(node):
            found.add((node.args[0].value, None))
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "getattr" and len(node.args) >= 2:
            if _is_sys_modules_get(node.args[0]) and isinstance(node.args[1], ast.Constant):
                found.add((node.args[0].args[0].value, node.args[1].value))
        if isinstance(node, ast.For) and isinstance(node.iter, ast.Tuple):
            for elt in node.iter.elts:
                if isinstance(elt, ast.Tuple) and len(_strings(elt)) == 2:
                    found.add(tuple(_strings(elt)))
            if all(isinstance(e, ast.Constant) for e in node.iter.elts):
                found.update((name, None) for name in _strings(node.iter) if "." in name)
    return {(m, a) for m, a in found if m not in THIRD_PARTY}


def _defines(module_name, attribute):
    spec = importlib.util.find_spec(module_name)
    assert spec is not None and spec.origin, f"{module_name} is not a module of this repo"
    with open(spec.origin, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name == attribute:
            return True
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        if any(getattr(t, "id", None) == attribute for t in targets):
            return True
    return False


@pytest.mark.parametrize("path", LOOKUP_FILES)
def test_every_module_name_looked_up_in_sys_modules_exists(path):
    for module_name, attribute in sorted(_looked_up(path), key=str):
        assert importlib.util.find_spec(module_name) is not None, f"{path}: no module {module_name}"
        if attribute:
            assert _defines(module_name, attribute), f"{path}: {module_name} has no {attribute}"


def test_the_ocr_lookups_were_found():
    # Guards the scan itself: it must see the names this move changed.
    names = {m for path in LOOKUP_FILES for m, _a in _looked_up(path)}
    assert {"image_ocr.ocr", "image_ocr.ocr_worker"} <= names


def test_methods_called_on_the_looked_up_ocr_modules_exist():
    for module_name, attribute in (("image_ocr.ocr", "release_models"), ("image_ocr.ocr", "loaded_gpu_models"),
                                   ("image_ocr.ocr_worker", "stop"), ("image_ocr.ocr_worker", "on_gpu"),
                                   ("image_ocr.ocr_worker", "stop_gpu_unless_room")):
        assert _defines(module_name, attribute), f"{module_name} has no {attribute}"


def test_releasing_models_stops_the_loaded_text_reader(monkeypatch):
    from image_ocr import ocr, ocr_worker
    stopped = []
    monkeypatch.setattr(ocr_worker, "stop", lambda: stopped.append(True))
    ocr.release_models(empty_cuda=False)
    assert stopped == [True]


def test_releasing_gpu_models_reaches_the_ocr_module(monkeypatch):
    import whisper_models
    from image_ocr import ocr
    released = []
    monkeypatch.setattr(ocr, "release_models", lambda **kw: released.append(kw))
    whisper_models.release_gpu_models()
    assert released == [{"empty_cuda": False}]


def test_loaded_models_panel_sees_the_ocr_module(monkeypatch):
    from image_ocr import ocr
    from services import loaded_models_service
    monkeypatch.setattr(ocr, "loaded_gpu_models", lambda with_objects=False: [("Manga OCR", "cuda", None)])
    rows = loaded_models_service._app_rows()
    assert rows["state"] == "ok"
    assert any(m["kind"] == "Text reading (OCR)" and m["name"] == "Manga OCR" for m in rows["models"])


def test_text_reader_child_starts_from_the_package():
    # The helper is a spawn child that re-imports its target by dotted name; a name the
    # child cannot import only shows when the first page is read.
    from image_ocr import ocr_worker
    process, conn = ocr_worker._start()
    try:
        conn.send(("stop",))
        process.join(120)
        assert process.exitcode == 0
    finally:
        if process.is_alive():
            process.kill()
        conn.close()
