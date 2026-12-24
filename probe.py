"""On a real Windows, as a developer's PC is set up (long paths off): the installer tests, here and on the base."""
import os, re, subprocess, sys
def sh(*a, **k): return subprocess.run(a, capture_output=True, text=True, **k)
print(sh("git", "fetch", "-q", "--depth", "1", "origin", "baihe-subtitler").stderr[-200:], sh("git", "worktree", "add", "-f", "..\\base", "FETCH_HEAD").returncode, flush=True)
def tests(name, folder, *files):
    out = sh(sys.executable, "-m", "pytest", "-q", "-rf", "-o", "addopts=", "-p", "no:cacheprovider", "--no-header", "--tb=line", *files, cwd=folder, timeout=900)
    failed = re.findall(r"^(?:FAILED|ERROR) (\S+)(.*)", out.stdout, re.M)
    print(f"== {name}: {out.stdout.strip().splitlines()[-1] if out.stdout.strip() else out.stderr[-300:]}", flush=True)
    for test, why in failed[:40]: print("   ", test, why[:200], flush=True)
both = ("tests/test_installer_service.py", "tests/test_installer_remote.py")
key = r"HKLM\SYSTEM\CurrentControlSet\Control\FileSystem"
print(sh("reg", "query", key, "/v", "LongPathsEnabled").stdout.strip(), flush=True)
tests("base", "..\\base", *both)
tests("this change", ".", *both)
print(sh("reg", "add", key, "/v", "LongPathsEnabled", "/t", "REG_DWORD", "/d", "0", "/f").stdout.strip(), flush=True)
print(sh(sys.executable, "-c", "import os, tempfile; d = tempfile.mkdtemp(); os.mkdir(os.path.join(d, 'n' * 240)); open(os.path.join(d, 'n' * 240, 'm' * 100), 'w')").stderr.strip()[-160:], flush=True)
tests("base, long paths off", "..\\base", *both)
tests("this change, long paths off", ".", *both, "tests/test_windows_real.py")
print("probe done")
