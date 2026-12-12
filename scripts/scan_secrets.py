"""Look for secrets in the repository. Prints WHERE (file and line), never the value.

  python scripts/scan_secrets.py             files tracked by git, as they are now
  python scripts/scan_secrets.py --history   every line ever committed on every branch

Exit code 1 if anything is found.
"""

import re
import subprocess
import sys

PATTERNS = {
    "google api key": re.compile(r"AIza[0-9A-Za-z_\-]{35}"),
    "openai-style key": re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}"),
    "github token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),
    "aws access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "private key block": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "slack token": re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    # KEY=value with a real-looking value (not empty, not a placeholder)
    "api key assignment": re.compile(
        r"(?i)\b(GEMINI_API_KEY|API_KEY|SECRET|TOKEN)\s*[=:]\s*['\"]?"
        r"(?!your-key-here|TOP-SECRET-VALUE|\s|$|['\"]|<|\$|\{)([A-Za-z0-9_\-]{16,})"),
}
# A file that must never be committed, under any name
FORBIDDEN_FILES = re.compile(r"(^|/)\.env($|\.(?!example$))")


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", check=True).stdout


def scan_lines(where: str, path: str, lines, found: list[str]) -> None:
    for number, line in lines:
        for name, pattern in PATTERNS.items():
            if pattern.search(line):
                found.append(f"{where}  {path}:{number}  ({name})")


def scan_tree() -> list[str]:
    found: list[str] = []
    for path in git("ls-files").splitlines():
        if FORBIDDEN_FILES.search(path):
            found.append(f"tree  {path}  (a secrets file is tracked)")
            continue
        try:
            text = open(path, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        scan_lines("tree", path, enumerate(text.splitlines(), 1), found)
    return found


def scan_history() -> list[str]:
    found: list[str] = []
    names = git("log", "--all", "--name-only", "--pretty=format:").splitlines()
    for path in sorted({n for n in names if n and FORBIDDEN_FILES.search(n)}):
        found.append(f"history  {path}  (a secrets file was committed at some point)")
    commits = git("rev-list", "--all").split()
    for commit in commits:
        diff = git("show", "--no-color", "--pretty=format:", "--unified=0", commit)
        path, number = "?", 0
        for line in diff.splitlines():
            if line.startswith("+++ "):
                path = line[6:] if line.startswith("+++ b/") else line[4:]
            elif line.startswith("@@"):
                m = re.search(r"\+(\d+)", line)
                number = int(m.group(1)) - 1 if m else 0
            elif line.startswith("+"):
                number += 1
                scan_lines(commit[:8], path, [(number, line[1:])], found)
    print(f"checked {len(commits)} commits")
    return found


def main() -> int:
    found = scan_history() if "--history" in sys.argv else scan_tree()
    for item in dict.fromkeys(found):
        print(item)
    print(f"{len(set(found))} finding(s)" if found else "no secrets found")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
