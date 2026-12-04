"""Builds the Kaggle notebook from its sources. Usage: python dev/build_nb.py [out.ipynb]   (default: seekr.ipynb)

dev/notebook/NN_name.md / .py   one notebook cell each, in file-name order
dev/box/*.py                    the box modules, written to disk on Kaggle by %%writefile cells placed after 09_box_files.md"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if len(sys.argv) > 1 and sys.argv[1].startswith("-"):
    sys.exit("usage: python dev/build_nb.py [out.ipynb]  (no options)")
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE.parent / "seekr.ipynb"
MODULES = ["safety.py", "detect.py", "extract.py", "websearch.py", "fetch.py", "search.py", "images.py", "research.py", "server.py"]   # dependencies first


def cell(kind, text):
    lines = text.rstrip("\n").split("\n")
    c = {"cell_type": kind, "metadata": {}, "source": [line + "\n" for line in lines[:-1]] + [lines[-1]]}
    if kind == "code":
        c.update(outputs=[], execution_count=None)
    return c


missing = sorted(set(p.name for p in (HERE / "box").glob("*.py")) - set(MODULES))
if missing:
    sys.exit(f"dev/box has modules the notebook would not write: {missing} (add them to MODULES)")
cells = []
for f in sorted((HERE / "notebook").iterdir()):
    if f.suffix not in (".md", ".py"):
        continue
    cells.append(cell("markdown" if f.suffix == ".md" else "code", f.read_text(encoding="utf-8")))
    if f.name.startswith("09_"):
        cells += [cell("code", f"%%writefile llmbox/{m}\n" + (HERE / "box" / m).read_text(encoding="utf-8")) for m in MODULES]

nb = {"cells": cells, "nbformat": 4, "nbformat_minor": 4,
      "metadata": {"accelerator": "GPU", "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
                   "language_info": {"name": "python"}}}
OUT.write_text(json.dumps(nb, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
print("wrote", OUT, "with", len(cells), "cells")
