#!/usr/bin/env python3
"""Check the rules of the Terraform checks (.kit/rules.md).

Usage (from the folder that holds .kit/, the root of a repository or a folder in one):
    uv run --no-project --python 3.13 .kit/check.py           # files, .gitignore, locks, wiring
    uv run --no-project --python 3.13 .kit/check.py fmt       # terraform fmt on tracked files
    uv run --no-project --python 3.13 .kit/check.py validate  # terraform init and validate
    uv run --no-project --python 3.13 .kit/check.py records   # plans/ and decisions/ (kit only)
    uv run --no-project --python 3.13 .kit/check.py gaps      # all of the above, rule by rule
    uv run --no-project --python 3.13 .kit/check.py lock      # write the provider locks

Owned by the template; do not edit it here. It looks only at files git tracks. Every folder with
.tf files that no other one loads as a module is a configuration, and all of them are checked.
Problems are printed as `path: message`. Exit code 1 if any problem.

Only the standard library is used.
"""

import hashlib
import json
import os
import posixpath
import re
import subprocess
import sys
from fnmatch import fnmatchcase
from pathlib import Path

# File names that may hold secrets. Git must ignore them.
SECRETS = (
    "*.tfstate",
    "*.tfstate.*",
    "*.tfvars",
    "*.tfvars.json",
    "tfplan",
    "*.tfplan",
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
)
ALLOWED = ("*.example", "*.example.*")
REQUIRED_IGNORES = (*SECRETS, ".terraform/")

CONFIGURATION = (".tf", ".tf.json")
TESTS = (".tftest.hcl", ".tftest.json")
FORMATTED = (".tf", ".tftest.hcl", ".tfmock.hcl")
TERRAFORM_LOCK = ".terraform.lock.hcl"
PLATFORMS = ("linux_amd64", "darwin_arm64", "windows_amd64")
# Not `.terraform`: once that has a backend, even `init -backend=false` asks for credentials.
DATA_DIR = ".terraform/kit-check"

TEMPLATES_LOCK = "skill-tools.templates.lock"
CHECKS = "terraform-checks"
KIT = "kit-terraform-aws"
# Template -> (folder, files that must be the ones the lock recorded).
PROTECTED = {
    CHECKS: (".kit/", ("check.py", "check_update.py", "kit.just", "lefthook.yml", "rules.md")),
    KIT: ("", (".github/workflows/kit-check.yml", ".github/workflows/kit-update.yml")),
    "plans": ("plans/", ("lint_plans.py",)),
    "decisions": ("decisions/", ("lint_decisions.py",)),
}
RECORDS = (("plans/lint_plans.py", "plans"), ("decisions/lint_decisions.py", "decisions"))

JUSTFILES = ("justfile", ".justfile")
LEFTHOOKS = ("lefthook.yml", "lefthook.yaml", ".lefthook.yml", ".lefthook.yaml")
# What the pre-commit hook and the CI of the repository have to run.
GATE = (
    (".kit/check.py", re.compile(r"\.kit/check\.py(?!\s+\w)")),
    (
        "just --justfile .kit/kit.just --working-directory . kit-check",
        re.compile(r"--justfile\s+\.kit/kit\.just\s.*\bkit-check\b"),
    ),
    ("just check-local", re.compile(r"\bjust\s+check-local\b")),
)

# Set by git for its hooks. They would redirect the git that terraform runs to fetch modules.
HOOK_VARIABLES = (
    "GIT_DIR",
    "GIT_INDEX_FILE",
    "GIT_WORK_TREE",
    "GIT_PREFIX",
    "GIT_OBJECT_DIRECTORY",
)


# --- git and files ----------------------------------------------------------


def git(*args, stdin=None, ok=(0,)):
    # In a linked worktree the hook's GIT_DIR makes git take this folder for the top of the
    # worktree. GIT_INDEX_FILE stays: `git commit -a` puts what is being committed there.
    env = {name: value for name, value in os.environ.items() if name != "GIT_DIR"}
    result = subprocess.run(["git", *args], input=stdin, stdout=subprocess.PIPE, env=env)
    if result.returncode not in ok:
        raise SystemExit(f"git {args[0]} exited with {result.returncode}")
    return result.stdout.decode("utf-8", "surrogateescape")


def tracked_names(*options):
    return [name for name in git("ls-files", "-z", *options).split("\0") if name]


def tracked_files(*options):
    """Leave out what is deleted but still in the index: terraform would not see it."""
    return [name for name in tracked_names(*options) if Path(name).is_file()]


def read(path):
    try:
        return Path(path).read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return ""


def read_first(folder, names):
    """Read the first of the files that exists, whatever the case of its name."""
    found = {path.name.lower(): path for path in Path(folder).iterdir() if path.is_file()}
    return next((read(found[name]) for name in names if name in found), "")


def join(folder, name):
    return f"{folder}/{name}" if folder else name


def resolve(folder, relative):
    path = posixpath.normpath(join(folder, relative))
    return "" if path == "." else path


def without_comments(text):
    """Drop `#` comments, except a `#` inside quotes or glued to a word."""
    lines = (
        re.sub(r"""^((?:[^'"#]|'[^']*'|"[^"]*"|(?<=\S)#)*?)(?:(?<=\s)|^)#.*$""", r"\1", line)
        for line in text.splitlines()
    )
    return "\n".join(line.rstrip() for line in lines)


# --- secrets ----------------------------------------------------------------


def check_secrets(files):
    for path in files:
        name = path.rsplit("/", 1)[-1].lower()
        if any(fnmatchcase(name, pattern) for pattern in ALLOWED):
            continue
        if any(fnmatchcase(name, pattern) for pattern in SECRETS):
            yield (
                f"{path}: may hold secrets, so it must not be tracked. Run `git rm --cached` on it."
                " If it was pushed, replace the secrets"
            )


def ignored_by(paths):
    """Return {path: (file, pattern)} for the last pattern that matches each path."""
    # Exit code 1: no path matched.
    output = git(
        "check-ignore",
        "-v",
        "--no-index",
        "-z",
        "--stdin",
        stdin="\0".join(paths).encode(),
        ok=(0, 1),
    )
    fields = output.split("\0")
    return {
        path: (source, pattern)
        for source, _, pattern, path in zip(*(fields[i::4] for i in range(4)))
    }


def check_gitignore(folders, lookup=ignored_by):
    """Try a file name for each pattern, so a line in a parent folder is enough."""
    samples = {
        pattern: [
            join(folder, pattern.replace("*", "sample") + ("x" if pattern.endswith("/") else ""))
            for folder in folders
        ]
        for pattern in REQUIRED_IGNORES
    }
    matched = lookup([path for paths in samples.values() for path in paths])
    for pattern, paths in samples.items():
        for path in paths:
            source, by = matched.get(path, ("", ""))
            # A pattern from this device's settings does not work for others. Those are an
            # absolute path or .git/info/exclude; `!` means the file is tracked after all.
            shared = posixpath.basename(source) == ".gitignore" and not os.path.isabs(source)
            if shared and not by.startswith("!"):
                continue
            undone = f", after `{by}` of {source}" if shared else ""
            keep = ". Add `!*.example` below it to keep .env.example" if pattern == ".env.*" else ""
            yield f".gitignore: add the line `{pattern}`{undone} ({path} could be tracked){keep}"
            break


# --- terraform --------------------------------------------------------------


def local_sources(path, text):
    """List the `source = "./..."` of a file, outside comments."""
    if path.endswith(".json"):
        return re.findall(r'"source"\s*:\s*"(\.\.?(?:/[^"]*)?)"', text)
    text = re.sub(
        r'("(?:\\.|[^"\\\n])*")|#[^\n]*|//[^\n]*|/\*[\s\S]*?\*/', lambda m: m[1] or " ", text
    )
    return re.findall(r'(?:^|\{)[ \t]*source[ \t]*=[ \t]*"(\.\.?(?:/[^"]*)?)"', text, re.M)


def terraform_folders(files):
    return {posixpath.dirname(path) for path in files if path.endswith(CONFIGURATION)}


def configurations(files, read=read):
    """List the folders with .tf files that no other folder loads as a module."""
    referenced = set()
    for path in files:
        if not path.endswith((*CONFIGURATION, *TESTS)):
            continue
        folder = posixpath.dirname(path)
        # Sources in a test are relative to the configuration, the parent of its tests/ folder.
        bases = {folder, posixpath.dirname(folder)} if path.endswith(TESTS) else {folder}
        for source in local_sources(path, read(path)):
            referenced |= {resolve(base, source) for base in bases} - {folder}
    return sorted(terraform_folders(files) - referenced)


def check_locks(files, folders):
    if not folders:
        yield (
            "*.tf: no tracked .tf file is a configuration, so nothing would be validated."
            " `git add` the configuration"
        )
    for folder in folders:
        lock = join(folder, TERRAFORM_LOCK)
        if lock not in files:
            yield (
                f"{lock}: not tracked. Run `just kit-lock`, then `git add {lock}`."
                f" If {folder or 'this folder'} is a module, load it from a configuration"
            )


def terraform(*args, folder=""):
    env = {name: value for name, value in os.environ.items() if name not in HOOK_VARIABLES}
    try:
        result = subprocess.run(
            ["terraform", *args],
            cwd=folder or None,
            env=env | {"TF_DATA_DIR": DATA_DIR, "TF_IN_AUTOMATION": "1"},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError:
        return 127, "terraform is not installed (`mise install`)"
    return result.returncode, result.stdout.strip()


def check_format(files):
    # Name the files: `-recursive` also reads ignored ones, and would print values of .tfvars.
    files = [path for path in files if path.endswith(FORMATTED)]
    for start in range(0, len(files), 200):
        code, output = terraform("fmt", "-check", "-diff", "-no-color", *files[start : start + 200])
        if code:
            yield f"{output}\nRun `terraform fmt` on the files above"


def loaded_folders(folder):
    """Folders `terraform init` loaded for a configuration: itself and its local modules."""
    text = read(Path(folder, DATA_DIR, "modules/modules.json"))
    modules = json.loads(text)["Modules"] if text else []
    return {folder} | {resolve(folder, module["Dir"]) for module in modules}


def lock_advice(output):
    """Terraform does not say how to fix a lock made on another OS only."""
    if re.search(
        r"checksums\s+(previously\s+)?recorded\s+in\s+the\s+dependency\s+lock\s+file", output
    ):
        return f"\nIf {TERRAFORM_LOCK} was made on another OS, run `just kit-lock` and commit it"
    return ""


def check_validity(files, folders):
    loaded, failed = set(), False
    for folder in folders:
        print(f"validating {folder or '.'}", flush=True)
        for args in (
            ("init", "-backend=false", "-input=false", "-lockfile=readonly", "-no-color"),
            ("validate", "-no-color"),
        ):
            code, output = terraform(*args, folder=folder)
            if code:
                advice = lock_advice(output)
                yield f"{folder or '.'}: `terraform {args[0]}` failed\n{output}{advice}"
                failed = True
                break
        else:
            loaded |= loaded_folders(folder)
    # What a failed configuration loads is not known.
    for folder in [] if failed else sorted(terraform_folders(files) - loaded):
        yield f"{folder or '.'}: no configuration loads this folder, so it was not validated"


def write_locks(folders):
    platforms = [f"-platform={platform}" for platform in PLATFORMS]
    for folder in folders:
        print(f"locking the providers of {folder or '.'} (this can take minutes)", flush=True)
        for args in (("init", "-backend=false", "-input=false"), ("providers", "lock", *platforms)):
            code, output = terraform(*args, "-no-color", folder=folder)
            if code:
                yield f"{folder or '.'}: `terraform {args[0]}` failed\n{output}"
                break


# --- the template's files and what loads them -------------------------------


def managed_hashes(text):
    """Read {template: {path: sha256}} from the lock, whose layout skill-tools fixes."""
    templates, name, managed = {}, None, False
    for line in text.splitlines():
        if match := re.fullmatch(r"- name: (\S+)", line):
            name, managed = match[1], False
            templates[name] = {}
        elif re.match(r"  \S", line):
            managed = line == "  managed:"
        elif (
            name and managed and (match := re.fullmatch(r"    (\S+): sha256:([0-9a-f]{64})", line))
        ):
            templates[name][match[1]] = match[2]
    return templates


def digest(content):
    """Hash as skill-tools does: a checkout with CRLF is not a change."""
    return hashlib.sha256(content.replace(b"\r\n", b"\n")).hexdigest()


def has_kit(recorded, root=Path()):
    """Whether the whole kit is installed. Losing only its record must not drop its checks."""
    return KIT in recorded or any((root / path).is_file() for path in PROTECTED[KIT][1])


def check_kit_files(lock_text, root=Path()):
    if not lock_text:
        yield f"{TEMPLATES_LOCK}: missing. Commit the one `skill-tools templates install` wrote"
        return
    recorded = managed_hashes(lock_text)
    for template in PROTECTED if has_kit(recorded, root) else (CHECKS,):
        folder, paths = PROTECTED[template]
        for path in paths:
            file = root / folder / path
            expected = recorded.get(template, {}).get(path)
            if expected is None:
                yield (
                    f"{folder}{path}: not recorded as a file of `{template}` in {TEMPLATES_LOCK}."
                    f" Undo `--local`, or install `{template}` again"
                )
            elif not file.is_file() or digest(file.read_bytes()) != expected:
                yield (
                    f"{folder}{path}: differs from the installed `{template}`. Take it back with"
                    f" `skill-tools templates update {template} --theirs {folder}{path}` and put"
                    " your own checks in `check-local`"
                )


def yaml_list(text, key):
    """Items of a top-level list, written inline or as `- item` lines."""
    match = re.search(rf"^{key}:[ \t]*(?:\[([^\]]*)\]|((?:\n+[ \t]*-[ \t]+.*)+))", text, re.M)
    if not match:
        return []
    items = match[1].split(",") if match[1] is not None else re.findall(r"-[ \t]+(.*)", match[2])
    return [item.strip().strip("'\"") for item in items]


def sets(text, key, folder):
    """Whether a line of the YAML sets the key to the folder."""
    return re.search(rf"""^[ \t]*{key}:[ \t]*(['"]?)(?:\./)?{re.escape(folder)}/?\1$""", text, re.M)


def check_justfile(text):
    text = without_comments(text)
    if not re.search(r"""^import\s+(['"])\.kit/kit\.just\1$""", text, re.M):
        yield "justfile: add the line `import '.kit/kit.just'`"
    if not re.search(r"^check:(?:.*\s)?kit-check(?:\s|$)", text, re.M):
        yield "justfile: make `check` depend on `kit-check` (`check: kit-check check-local`)"
    if not re.search(r"^@?check-local\b[^:=]*:(?!=)", text, re.M):
        yield "justfile: add the recipe `check-local:` for this folder's own checks (can be empty)"


def check_lefthook(folder, text):
    """`folder` is this folder in the repository, empty at the root."""
    text = without_comments(text)
    if not folder:
        if ".kit/lefthook.yml" not in yaml_list(text, "extends"):
            yield "lefthook.yml: add `.kit/lefthook.yml` to `extends`"
        return
    jobs = [
        job for job in re.split(r"^[ \t]*-[ \t]+", text, flags=re.M) if sets(job, "root", folder)
    ]
    for command, pattern in GATE:
        if not any(pattern.search(job) for job in jobs):
            yield (
                f"lefthook.yml of the repository root: add a pre-commit job with `root: {folder}/`"
                f" that runs `{command}`"
            )


def check_workflows(folder, texts):
    for text in map(without_comments, texts):
        if all(pattern.search(text) for _, pattern in GATE) and (
            not folder or sets(text, "working-directory", folder)
        ):
            return
    where = f" with `working-directory: {folder}`" if folder else ""
    commands = ", ".join(f"`{command}`" for command, _ in GATE)
    yield f".github/workflows of the repository root: add a workflow{where} that runs {commands}"


def check_wiring():
    folder = git("rev-parse", "--show-prefix").rstrip("\n").rstrip("/")
    top = Path(git("rev-parse", "--show-toplevel").rstrip("\n"))
    yield from check_justfile(read_first(".", JUSTFILES))
    kit = has_kit(managed_hashes(read(TEMPLATES_LOCK)))
    if kit and folder:
        yield f"{KIT}: works only in the root of a repository. Install `{CHECKS}` here instead"
        return
    yield from check_lefthook(folder, read_first(top, LEFTHOOKS))
    if not kit:  # The kit brings its own workflow, compared with the lock.
        workflows = sorted((top / ".github/workflows").glob("*.y*ml"))
        yield from check_workflows(folder, map(read, workflows))


def check_records():
    if not has_kit(managed_hashes(read(TEMPLATES_LOCK))):
        return
    for script, folder in RECORDS:
        result = subprocess.run(
            [sys.executable, script, folder],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            env=os.environ | {"PYTHONIOENCODING": "utf-8"},
        )
        if result.returncode:
            yield result.stdout.strip()


# --- commands ---------------------------------------------------------------


def rules():
    """Yield (rule, problems) for the rules that need no terraform."""
    names, files = tracked_names(), tracked_files()
    folders = configurations(files)
    yield "files that may hold secrets are not tracked", check_secrets(names)
    yield "git ignores files that may hold secrets", check_gitignore(["", *filter(None, folders)])
    yield "provider locks are tracked", check_locks(files, folders)
    yield "files of the template are unchanged", check_kit_files(read(TEMPLATES_LOCK))
    yield "justfile, pre-commit and CI run the checks", check_wiring()


def fmt():
    yield "terraform fmt", check_format(tracked_files())


def validate():
    files = tracked_files()
    yield "terraform validate", check_validity(files, configurations(files))


def records():
    yield "plans and decisions keep their format", check_records()


def gaps():
    for command in (rules, fmt, validate, records):
        yield from command()


def lock():
    # New files too: a lock is made before the first `git add`.
    files = tracked_files("--cached", "--others", "--exclude-standard")
    yield "provider locks", write_locks(configurations(files))


COMMANDS = {command.__name__: command for command in (rules, fmt, validate, records, gaps, lock)}


def main(argv):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    name = argv[0] if argv else "rules"
    if len(argv) > 1 or name not in COMMANDS:
        print(f"usage: check.py [{' | '.join(COMMANDS)}]", file=sys.stderr)
        return 2
    count = 0
    for rule, found in COMMANDS[name]():
        problems = list(found)
        count += len(problems)
        if name == "gaps":
            print(f"[{'gap' if problems else 'ok'}] {rule}")
        for problem in problems:
            print(problem.replace("\n", "\n    ") if name == "gaps" else problem)
    print(f"{name}: {count} errors")
    return 1 if count else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
