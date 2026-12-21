"""Discovers the app's own package folders and source files for the static guards, so a new package is covered without editing a list."""
import os

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Test code is not app code: it patches, fakes and fetches on purpose.
NOT_APP_FOLDERS = frozenset({"tests"})
# Third-party code copied in; its style and calls are not ours to fix.
VENDORED_PREFIXES = ("scanlate/hi_sam/",)

_SKIP_DIRS = {"__pycache__", "node_modules", ".git", ".claude", "venv", ".venv", "tmp", "library"}


def app_packages(root=PROJECT_ROOT):
    """Top-level folders with an `__init__.py`, minus the opt-outs above."""
    return sorted(e for e in os.listdir(root)
                  if e not in NOT_APP_FOLDERS and not e.startswith(".")
                  and os.path.isfile(os.path.join(root, e, "__init__.py")))


def python_source_folders(root=PROJECT_ROOT):
    """App packages plus the top-level folders of plain scripts (installer/, tools/, ...)
    that hold `.py` files without being packages."""
    folders = set(app_packages(root))
    for e in os.listdir(root):
        path = os.path.join(root, e)
        if (e in NOT_APP_FOLDERS or e in _SKIP_DIRS or e.startswith(".") or not os.path.isdir(path)):
            continue
        if any(f.endswith(".py") for _r, dirs, files in _walk(path) for f in files):
            folders.add(e)
    return sorted(folders)


def _walk(top):
    for r, dirs, files in os.walk(top):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not d.startswith(".")]
        yield r, dirs, files


def source_files(folders, root=PROJECT_ROOT):
    """Every non-test `.py` file under the given top-level folders, vendored code left out."""
    out = []
    for folder in folders:
        for r, _dirs, files in _walk(os.path.join(root, folder)):
            for f in files:
                path = os.path.join(r, f)
                rel = os.path.relpath(path, root).replace(os.sep, "/")
                if f.endswith(".py") and not f.startswith("test_") and not rel.startswith(VENDORED_PREFIXES):
                    out.append(path)
    return sorted(out)


def root_files(root=PROJECT_ROOT):
    return sorted(os.path.join(root, f) for f in os.listdir(root)
                  if f.endswith(".py") and f != "__init__.py" and not f.startswith("test_"))
