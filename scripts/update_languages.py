#!/usr/bin/env python3
"""Rewrite src/languages.rs with the language breakdown and star count of a GitHub
user's repos.

Clones the user's public repos (leaving out forks, archived repos and anything in
EXCLUDE) and sums the bytes per language of the lines that git blame traces to the
user's own commits. Code by other contributors is not counted. The top languages get their own bar segment; the rest become "Other".

Run by .github/workflows/languages.yml every week. To run it by hand:

    GITHUB_TOKEN=... python3 scripts/update_languages.py

Needs git; otherwise standard library only, so the workflow needs no installs.
"""

import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

USER = "x7lex"
EXCLUDE = {"x7lex"}  # The profile README repo has no code
TOP = 4  # Languages shown on their own; the rest are grouped as "Other"

# Bar colours, tuned to read on the dark panel. Unlisted languages use FALLBACK
COLORS = {
    "Python": "#e8c547",
    "Rust": "#dea584",
    "TypeScript": "#5a9be6",
    "JavaScript": "#f1e05a",
    "CSS": "#a77bdc",
    "HTML": "#e34c26",
    "Java": "#ed8b00",
    "Shell": "#89e051",
    "Go": "#00add8",
    "C": "#a8b9cc",
    "C++": "#f34b7d",
    "Lua": "#6c78e0",
}
FALLBACK = "#6b7280"

# Files that count, by extension (or by full name). Anything else is ignored
EXTENSIONS = {
    ".py": "Python",
    ".rs": "Rust",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".mts": "TypeScript",
    ".cts": "TypeScript",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".css": "CSS",
    ".html": "HTML",
    ".java": "Java",
    ".sh": "Shell",
    ".go": "Go",
    ".c": "C",
    ".h": "C",
    ".cpp": "C++",
    ".cc": "C++",
    ".hpp": "C++",
    ".lua": "Lua",
    ".nix": "Nix",
    ".bat": "Batchfile",
    "Dockerfile": "Dockerfile",
}
# Third-party or generated code, skipped wherever these folders appear
SKIP_DIRS = {"node_modules", "vendor", "third_party", "dist", "build", "target", ".next"}

OUT = Path(__file__).resolve().parent.parent / "src" / "languages.rs"


def get(path):
    req = urllib.request.Request(
        f"https://api.github.com/{path}",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "languages-script"},
    )
    if token := os.environ.get("GITHUB_TOKEN"):
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req) as res:
        return json.load(res)


def git(*args):
    return subprocess.run(["git", *args], check=True, stdout=subprocess.PIPE).stdout


def my_commits(repo):
    """SHAs of the commits GitHub attributes to USER, whatever name or email they used."""
    shas = set()
    page = 1
    while True:
        batch = get(f"repos/{repo}/commits?author={USER}&per_page=100&page={page}")
        shas.update(c["sha"] for c in batch)
        if len(batch) < 100:
            return shas
        page += 1


def source_files(clone):
    """(path, language) for each source file at HEAD."""
    for entry in git("-C", clone, "ls-tree", "-r", "-z", "HEAD").split(b"\0"):
        if not entry.startswith(b"100"):  # Regular files only: no symlinks or submodules
            continue
        path = Path(os.fsdecode(entry.split(b"\t", 1)[1]))
        lang = EXTENSIONS.get(path.suffix.lower()) or EXTENSIONS.get(path.name)
        if lang and not SKIP_DIRS.intersection(path.parts):
            yield str(path), lang


def my_bytes(clone, path, shas):
    """Bytes of the file whose lines were last changed by one of the commits in shas."""
    size = 0
    mine = False
    header = True
    # Per line: a "<sha> ..." header, some metadata, then the line itself after a tab
    for row in git("-C", clone, "blame", "-w", "--line-porcelain", "HEAD", "--", path).split(b"\n"):
        if header:
            mine = row[:40].decode() in shas
            header = False
        elif row.startswith(b"\t"):
            if mine:
                size += len(row)  # The tab stands in for the newline
            header = True
    return size


def measure(repo):
    """Bytes per language that USER committed to the repo."""
    shas = my_commits(repo)
    totals = {}
    if not shas:
        return totals
    with tempfile.TemporaryDirectory() as clone:
        git("clone", "--quiet", "--no-checkout", f"https://github.com/{repo}.git", clone)
        files = list(source_files(clone))
        with ThreadPoolExecutor(4) as pool:
            sizes = pool.map(lambda f: my_bytes(clone, f[0], shas), files)
            for (_, lang), size in zip(files, sizes):
                totals[lang] = totals.get(lang, 0) + size
    return totals


def fetch():
    """Bytes per language, the number of repos measured, and total stars."""
    owned = [r for r in get(f"users/{USER}/repos?type=owner&per_page=100") if not r["private"]]
    # Stars count every public repo you own, like the shields.io badge in your README
    stars = sum(r["stargazers_count"] for r in owned)
    repos = [r for r in owned if not (r["fork"] or r["archived"] or r["name"] in EXCLUDE)]
    totals = {}
    measured = 0
    for r in repos:
        try:
            languages = measure(r["full_name"])
        except urllib.error.HTTPError as e:
            if e.code != 451:
                raise
            print(f"Skipping {r['full_name']}: blocked by GitHub (HTTP 451)", file=sys.stderr)
            continue
        measured += 1
        for lang, size in languages.items():
            totals[lang] = totals.get(lang, 0) + size
    return totals, measured, stars


def shares(totals):
    """Top languages plus "Other", as percentages with one decimal that add up to 100."""
    total = sum(totals.values())
    ranked = sorted(totals.items(), key=lambda kv: kv[1], reverse=True)
    rows = [(name, size) for name, size in ranked[:TOP]]
    rest = sum(size for _, size in ranked[TOP:])
    if rest:
        rows.append(("Other", rest))
    # Largest-remainder rounding to tenths, so the bar always fills exactly
    exact = [size * 1000 / total for _, size in rows]
    tenths = [int(x) for x in exact]
    by_remainder = sorted(range(len(rows)), key=lambda i: exact[i] - tenths[i], reverse=True)
    for i in by_remainder[: 1000 - sum(tenths)]:
        tenths[i] += 1
    return [(name, t / 10) for (name, _), t in zip(rows, tenths) if t > 0]


def plural(n, word):
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def render(rows, repo_count, stars):
    caption = f"languages · {plural(repo_count, 'public repo')} · {plural(stars, 'star')}"
    lines = [
        "//! Generated by scripts/update_languages.py. Don't edit by hand: the",
        "//! weekly workflow overwrites it.",
        "",
        "use crate::content::Language;",
        "",
        "/// Shown above the language bar",
        f'pub const LANGUAGES_CAPTION: &str = "{caption}";',
        "",
        "pub const LANGUAGES: &[Language] = &[",
    ]
    for name, share in rows:
        color = FALLBACK if name == "Other" else COLORS.get(name, FALLBACK)
        lines.append(f'    Language {{ name: "{name}", share: {share:.1f}, color: "{color}" }},')
    lines.append("];")
    return "\n".join(lines) + "\n"


def main():
    if len(sys.argv) == 2:  # Testing: read {"repos": n, "stars": n, "languages": {"Lang": bytes}}
        data = json.loads(Path(sys.argv[1]).read_text())
        totals, count, stars = data["languages"], data["repos"], data["stars"]
    else:
        totals, count, stars = fetch()
    if not totals:
        sys.exit("No language data found; leaving src/languages.rs as it is")
    OUT.write_text(render(shares(totals), count, stars))
    print(OUT.read_text())


if __name__ == "__main__":
    main()
