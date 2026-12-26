#!/usr/bin/env python3
"""Build a throwaway repository full of made-up leaks and run pushpeek on it.

python3 demo.py             show the result in your terminal
python3 demo.py --svg FILE  also draw it as an image, which is how the README picture is made
"""
import os
import subprocess
import sys
import tempfile
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "tests"))
from test_pushpeek import photo  # noqa: E402

FAKE_KEY = "AKIA" + "MADEUPKEYFORDEMO"  # made up, joined here so scanners ignore this file
FAKE_MAIL = "sam" + "@" + "blue-kettle.notreal"


def build(repo):
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    for who in ("AUTHOR", "COMMITTER"):
        env.update({"GIT_" + who + "_NAME": "Sam Baker", "GIT_" + who + "_EMAIL": FAKE_MAIL,
                    "GIT_" + who + "_DATE": "2026-01-02T03:04:05Z"})

    def git(*args):
        subprocess.run(["git", *args], cwd=str(repo), env=env, check=True)

    def commit(message, **files):
        for name, data in files.items():
            path = repo / name.replace("__", "/").replace("_dot_", ".")
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(data if isinstance(data, bytes) else data.encode())
        git("add", "-A", "-f")
        git("commit", "-q", "-m", message)

    git("init", "-q", "-b", "main")
    commit("First version", _dot_env="PASSWORD=made-up\n", site__index_dot_html="<h1>Blue Kettle</h1>\n",
           site__team_dot_jpg=photo(True))
    (repo / ".env").unlink()
    commit("Remove the .env file", upload_dot_py="import boto3\n\nKEY = '" + FAKE_KEY + "'\n")
    commit("Add orders", orders_dot_csv="name,phone\nSample Person,999-999-" + "0000\n")


def draw(text, target):
    colors = {"STOP": "#ff7b72", "LOOK": "#e3b341"}
    rows, size = text.rstrip().split("\n"), 20
    wide = max(len(row) for row in rows) * 9 + 48
    tall = len(rows) * size + 72
    out = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" role="img" '
           'aria-label="pushpeek stopping a push from a made-up repository">' % (wide, tall, wide, tall),
           '<rect width="100%" height="100%" rx="10" fill="#0d1117"/>',
           '<g font-family="ui-monospace,SFMono-Regular,Menlo,Consolas,monospace" font-size="14" '
           'fill="#c9d1d9">',
           '<text x="24" y="36" fill="#7ee787">$ pushpeek</text>']
    for number, row in enumerate(rows):
        color = colors.get(row[:4])
        fill = ' fill="%s"' % color if color else ""
        out.append('<text x="24" y="%d"%s>%s</text>' % (60 + number * size, fill, escape(row).replace(" ", "\u00a0")))
    Path(target).write_text("\n".join(out + ["</g>", "</svg>", ""]), encoding="utf-8")


def main():
    with tempfile.TemporaryDirectory() as tmp:
        build(Path(tmp))
        env = dict(os.environ, XDG_CONFIG_HOME=tmp)  # keep your own private words out of the demo
        done = subprocess.run([sys.executable, str(HERE / "pushpeek.py"), tmp], env=env, stdout=subprocess.PIPE)
    text = done.stdout.decode()
    print(text, end="")
    if sys.argv[1:2] == ["--svg"]:
        draw(text, sys.argv[2])
    return 0 if done.returncode == 1 else 1


if __name__ == "__main__":
    sys.exit(main())
