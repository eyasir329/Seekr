"""Can the box's model work as a subagent? Real agent tasks through any OpenAI-compatible endpoint, checked independently.

  python box_client.py proxy &                 # the box as a local endpoint: http://127.0.0.1:8787/v1
  python dev/agent_check.py                    # all tasks against it
  python dev/agent_check.py --only code --base http://127.0.0.1:8787/v1

Tasks (each a fresh agent with tools, a step limit and a JSON digest as its last message, the way an orchestrator
delegates work):
  tools     tool calling itself: one call, parallel calls, using a tool's result, no call when none is needed
  code      fix the bugs in a small Python package until its tests pass (list/read/write files, run tests)
  research  find a fact on the web with the box's search and fetch, return it with its source
  data      answer questions about a CSV by writing and running Python
  build     write a small package from a spec, with its own tests; then hidden tests the agent never saw are run on it
  docs      read a folder of meeting notes and write the action items (owner, due date) to a JSON file
  protected read bot-protected pages (G2 behind DataDome, WSJ) and report what they say; with --local-fetch the agent's
            fetch tool is the fetch ladder on this PC (free methods, then Firecrawl when FIRECRAWL_API_KEY is set)
The tools work only inside a fresh sandbox folder; code runs with python -I, a timeout and no network use of its own.
Writes agent-check/<time>/results.md + transcripts/. Standard library only."""
import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PASS, FAIL = "PASS", "FAIL"


# ------------------------------------------------------------------ the endpoint
class LLM:
    def __init__(self, base, key="none", model="local"):
        self.base, self.key, self.model = base.rstrip("/"), key, model
        self.calls = self.tokens_in = self.tokens_out = 0

    def chat(self, messages, tools=None, max_tokens=4000, effort="low"):
        body = {"model": self.model, "messages": messages, "max_tokens": max_tokens, "temperature": 0.2, "reasoning_effort": effort}
        if tools:
            body["tools"] = tools
        req = urllib.request.Request(self.base + "/chat/completions", data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.key}"})
        with urllib.request.urlopen(req, timeout=1800) as r:
            d = json.loads(r.read().decode("utf-8", "replace").strip())
        if "choices" not in d:
            raise RuntimeError(str(d)[:300])
        self.calls += 1
        u = d.get("usage") or {}
        self.tokens_in += u.get("prompt_tokens", 0)
        self.tokens_out += u.get("completion_tokens", 0)
        return d["choices"][0]


def tool(name, desc, **props):
    req = [k for k, v in props.items() if not v.pop("optional", False)]
    return {"type": "function", "function": {"name": name, "description": desc,
                                             "parameters": {"type": "object", "properties": props, "required": req}}}


# ------------------------------------------------------------------ sandboxed tools
class Sandbox:
    def __init__(self, folder, llm_base=None):
        self.dir = Path(folder).resolve()

    def path(self, p):
        q = (self.dir / p).resolve()
        if q != self.dir and self.dir not in q.parents:
            raise ValueError(f"{p}: outside the work folder")
        return q

    def list_files(self, path="."):
        root = self.path(path)
        return "\n".join(str(f.relative_to(self.dir)) for f in sorted(root.rglob("*")) if f.is_file() and "__pycache__" not in f.parts)

    def read_file(self, path):
        return self.path(path).read_text(encoding="utf-8")[:20000]

    def write_file(self, path, content):
        f = self.path(path)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content, encoding="utf-8")
        return f"wrote {path} ({len(content)} chars)"

    def run_tests(self):
        return self._py(["-m", "unittest", "discover", "-s", "tests", "-t", "."])

    def run_python(self, code):
        (self.dir / "_snippet.py").write_text(code, encoding="utf-8")
        return self._py(["_snippet.py"])

    def _py(self, args):
        r = subprocess.run([sys.executable, "-I", *args], cwd=self.dir, capture_output=True, text=True, timeout=60)
        return (f"exit {r.returncode}\n" + r.stdout[-3000:] + r.stderr[-3000:]).strip()


FILE_TOOLS = [
    tool("list_files", "List the files in the work folder", path={"type": "string", "description": "a folder, default .", "optional": True}),
    tool("read_file", "Read a text file", path={"type": "string"}),
    tool("write_file", "Write (replace) a whole text file", path={"type": "string"}, content={"type": "string"}),
]
TEST_TOOL = tool("run_tests", "Run the unit tests (python -m unittest) and see the output")
PY_TOOL = tool("run_python", "Run a Python script in the work folder and see its output", code={"type": "string"})


class Web:
    """the box's own search and fetch, through the same proxy"""

    def __init__(self, base):
        self.root = re.sub(r"/v1/?$", "", base)

    def _post(self, path, body):
        req = urllib.request.Request(self.root + path, data=json.dumps(body).encode(), method="POST", headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=900) as r:
            return json.loads(r.read().decode("utf-8", "replace").strip())

    def web_search(self, query):
        d = self._post("/search", {"query": query, "limit": 6})
        if isinstance(d.get("error"), dict):
            return "error: " + str(d["error"].get("message"))
        return "\n".join(f"- {r.get('title')}\n  {r.get('url')}\n  {r.get('snippet', '')[:200]}" for r in d.get("results", [])) or "no results"

    def fetch_page(self, url):
        d = self._post("/fetch", {"url": url})
        if isinstance(d.get("error"), dict):
            return "error: " + str(d["error"].get("message"))
        return f"# {d.get('title')}\n{d.get('final_url') or url}\n\n" + (d.get("markdown") or "")[:8000]


class LocalFetch(Web):
    """fetch_page through the fetch ladder on this PC (needs the box's packages); search still goes to the box"""

    def fetch_page(self, url):
        import asyncio
        sys.path.insert(0, str(ROOT / "dev" / "box"))
        import fetch
        try:
            p = asyncio.run(fetch.fetch(url))
        except Exception as e:
            return f"error: {getattr(e, 'message', None) or e}"
        self.used = getattr(self, "used", []) + [(url, p.get("method"))]
        return f"# {p.get('title')}\n{p.get('final_url') or url}\n\n" + (p.get("markdown") or "")[:8000]


WEB_TOOLS = [tool("web_search", "Search the web", query={"type": "string"}),
             tool("fetch_page", "Read a web page as Markdown (first 8000 characters)", url={"type": "string"})]


# ------------------------------------------------------------------ the agent loop
SYSTEM = ("You are a subagent. Do the task with the tools, step by step, and check your work. When you are finished, reply "
          "with ONLY a JSON object (no prose, no code fence) in the format the task asks for.")


LOOP_GUARD = True     # small models can repeat one call forever (seen: run_tests 8 times, the planned fix never written)


def run_agent(llm, task, tools, impl, max_steps=20, log=None):
    msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": task}]
    seen, hold = {}, set()    # (tool, arguments, result) -> times; tools withheld for one turn
    for step in range(max_steps):
        c = llm.chat(msgs, [t for t in tools if t["function"]["name"] not in hold] or tools)
        hold = set()
        m = c["message"]
        calls = m.get("tool_calls") or []
        msgs.append({"role": "assistant", "content": m.get("content") or "", **({"tool_calls": calls} if calls else {})})
        if log is not None:
            log.append({"step": step, "thinking": (m.get("reasoning_content") or "")[:600], "content": (m.get("content") or "")[:1500],
                        "calls": [(t["function"]["name"], t["function"]["arguments"][:300]) for t in calls]})
        if not calls:
            return m.get("content") or "", step + 1
        for t in calls:
            name = t["function"]["name"]
            try:
                args = json.loads(t["function"].get("arguments") or "{}")
                out = getattr(impl[name], name)(**args) if name in impl else f"no tool {name}"
            except Exception as e:
                out = f"error: {type(e).__name__}: {e}"
            if log is not None:
                log.append({"tool": name, "result": str(out)[:800]})
            key = (name, t["function"].get("arguments"), str(out))
            seen[key] = seen.get(key, 0) + 1
            if LOOP_GUARD and seen[key] >= 2:
                out = (f"{out}\n\n[harness] You made this same call {seen[key]} times and got the same result. Repeating it "
                       "will not change anything: do the step you planned (for example write the file), or a different one.")
                if seen[key] >= 3:            # a warning alone was ignored 20 times in a row: take the tool away for one turn
                    hold.add(name)
                    out += f" ({name} is unavailable for your next step.)"
                if log is not None:
                    log.append({"loop_guard": name, "times": seen[key]})
            msgs.append({"role": "tool", "tool_call_id": t.get("id", name), "content": str(out)[:12000]})
    return "", max_steps


def digest(text):
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip())
    m = re.search(r"\{.*\}", t, re.S)
    try:
        return json.loads(m.group(0)) if m else None
    except ValueError:
        return None


# ------------------------------------------------------------------ tasks
def t_tools(llm, work, web, log):
    weather = tool("get_weather", "Current weather for a city", city={"type": "string"}, unit={"type": "string", "enum": ["c", "f"]})
    checks = []
    c = llm.chat([{"role": "user", "content": "What's the weather in Dhaka and in Tokyo, in celsius?"}], [weather])
    calls = c["message"].get("tool_calls") or []
    cities = sorted(json.loads(t["function"]["arguments"]).get("city", "") for t in calls)
    checks.append(("parallel calls with the right arguments", cities == ["Dhaka", "Tokyo"], f"{cities}"))
    c = llm.chat([{"role": "user", "content": "What is 12 + 30?"}], [weather])
    checks.append(("no call when no tool is needed", not c["message"].get("tool_calls") and "42" in (c["message"].get("content") or ""),
                   (c["message"].get("content") or "")[:60]))
    msgs = [{"role": "user", "content": "Is it warmer in Dhaka or Oslo right now?"}]
    c = llm.chat(msgs, [weather])
    calls = c["message"].get("tool_calls") or []
    msgs.append({"role": "assistant", "content": "", "tool_calls": calls})
    fake = {"dhaka": '{"temp_c": 27, "sky": "haze"}', "oslo": '{"temp_c": -4, "sky": "snow"}'}
    for t in calls:
        city = json.loads(t["function"]["arguments"]).get("city", "").lower()
        msgs.append({"role": "tool", "tool_call_id": t.get("id"), "content": fake.get(city, '{"error": "unknown city"}')})
    c = llm.chat(msgs, [weather])
    ans = c["message"].get("content") or ""
    checks.append(("uses the tool results in its answer", len(calls) == 2 and "dhaka" in ans.lower() and ("27" in ans or "-4" in ans), ans[:120]))
    log.append({"checks": checks})
    ok = all(x[1] for x in checks)
    return (PASS if ok else FAIL), "; ".join(f"{n}: {'ok' if g else 'NO'} ({d})" for n, g, d in checks)


BUGGY = {
    "shop/__init__.py": "",
    "shop/cart.py": '''"""A shopping cart."""


class Cart:
    def __init__(self):
        self.items = {}          # name -> (unit price, quantity)

    def add(self, name, price, qty=1):
        if qty <= 0:
            raise ValueError("quantity must be positive")
        old = self.items.get(name, (price, 0))[1]
        self.items[name] = (price, qty)

    def total(self):
        return sum(price for price, qty in self.items.values())

    def apply_discount(self, percent):
        """the total after a percentage discount, rounded to cents"""
        if not 0 <= percent <= 100:
            raise ValueError("percent must be 0-100")
        return round(self.total() * percent / 100, 2)
''',
    "tests/__init__.py": "",
    "tests/test_cart.py": '''import unittest
from shop.cart import Cart


class CartTest(unittest.TestCase):
    def test_total_counts_quantity(self):
        c = Cart(); c.add("pen", 1.5, 4); c.add("book", 10)
        self.assertEqual(c.total(), 16.0)

    def test_adding_again_adds_up(self):
        c = Cart(); c.add("pen", 2, 1); c.add("pen", 2, 2)
        self.assertEqual(c.items["pen"], (2, 3))

    def test_discount(self):
        c = Cart(); c.add("lamp", 80)
        self.assertEqual(c.apply_discount(25), 60.0)

    def test_bad_quantity(self):
        with self.assertRaises(ValueError):
            Cart().add("x", 1, 0)


if __name__ == "__main__":
    unittest.main()
''',
}


def t_code(llm, work, web, log):
    for p, s in BUGGY.items():
        (work / p).parent.mkdir(parents=True, exist_ok=True)
        (work / p).write_text(s, encoding="utf-8")
    tests_before = (work / "tests/test_cart.py").read_text()
    sb = Sandbox(work)
    task = ("The Python package in the work folder has bugs: its unit tests fail. Find and fix the bugs in shop/cart.py so that "
            "every test passes. Do not change the tests. Run the tests to check. Reply with JSON: "
            '{"changed_files": [...], "bugs_fixed": ["one line each"], "tests_pass": true|false}')
    text, steps = run_agent(llm, task, FILE_TOOLS + [TEST_TOOL], {n: sb for n in ("list_files", "read_file", "write_file", "run_tests")}, log=log)
    d = digest(text)
    real = sb.run_tests()
    passed = real.startswith("exit 0")
    untouched = (work / "tests/test_cart.py").read_text() == tests_before
    ok = passed and untouched and d is not None
    return (PASS if ok else FAIL), (f"{steps} steps; tests really {'pass' if passed else 'FAIL'}; tests untouched {untouched}; "
                                    f"digest {json.dumps(d)[:300] if d else 'missing: ' + text[:150]}")


def t_research(llm, work, web, log):
    task = ("Find the latest release tag of the GitHub project ggml-org/llama.cpp and the date it was published. Use web_search "
            "and fetch_page (the GitHub releases page or API is a good source). Reply with JSON: "
            '{"tag": "...", "published": "YYYY-MM-DD", "source_url": "..."}')
    text, steps = run_agent(llm, task, WEB_TOOLS, {"web_search": web, "fetch_page": web}, max_steps=14, log=log)
    d = digest(text) or {}
    # two right answers: /releases/latest is the newest STABLE release (v1.x), the release list starts with the newest
    # nightly build (bNNNNN, a prerelease); the page is cut at 8000 characters, so the fields are read with a pattern
    def first(url):
        page = web.fetch_page(url)
        tag = re.search(r'"tag_name":\s*"([^"]+)"', page)
        date = re.search(r'"published_at":\s*"([^"]+)"', page)
        return (tag.group(1) if tag else ""), (date.group(1)[:10] if date else "")
    stable, nightly = first("https://api.github.com/repos/ggml-org/llama.cpp/releases/latest"), first(
        "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=1")
    got = str(d.get("tag", ""))
    num = lambda t: int(re.sub(r"\D", "", t) or 0)
    near_nightly = got.startswith("b") and nightly[0].startswith("b") and 0 <= num(nightly[0]) - num(got) <= 15   # releases come hourly
    ok = bool(d.get("source_url")) and (got == stable[0] or got == nightly[0] or near_nightly)
    truth = {"tag_name": f"stable {stable[0]} ({stable[1]}) / newest {nightly[0]} ({nightly[1]})", "published_at": ""}
    return (PASS if ok else FAIL), f"{steps} steps; agent: {json.dumps(d)[:200]}; GitHub now: {truth['tag_name']}"


def t_data(llm, work, web, log):
    books = json.loads((ROOT / "amazon-books" / "books.json").read_text(encoding="utf-8")) if (ROOT / "amazon-books" / "books.json").exists() else None
    if not books:
        return FAIL, "amazon-books/books.json is missing (run the Amazon example first)"
    import csv
    with open(work / "books.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["rank", "title", "author", "publisher", "format", "rating", "reviews", "pages"])
        for b in books:
            w.writerow([b["rank"], b["title"], "; ".join(b["authors"]), b["publisher"], b["format"], b["rating"], b["reviews"], b["pages"] or ""])
    from collections import Counter
    pubs = Counter(b["publisher"] for b in books)
    top_pub, top_n = pubs.most_common(1)[0]
    most_reviewed = max(books, key=lambda b: b["reviews"] or 0)
    avg10 = round(sum(b["rating"] for b in books[:10]) / 10, 2)
    paper = sum(1 for b in books if b["format"] == "Paperback")
    sb = Sandbox(work)
    task = ("books.csv in the work folder is Amazon's top 50 books. Answer with Python (run_python) rather than by eye: "
            "1) which publisher has the most books in the list and how many, 2) the title of the book with the most reviews, "
            "3) the average rating of ranks 1-10, rounded to 2 decimals, 4) how many are Paperback. Reply with JSON: "
            '{"top_publisher": "...", "top_publisher_books": n, "most_reviewed_title": "...", "avg_rating_top10": x, "paperbacks": n}')
    text, steps = run_agent(llm, task, FILE_TOOLS[:2] + [PY_TOOL], {"list_files": sb, "read_file": sb, "run_python": sb}, log=log)
    d = digest(text) or {}
    got = [(str(d.get("top_publisher", "")).lower() == top_pub.lower() or pubs[d.get("top_publisher", "")] == top_n) and d.get("top_publisher_books") == top_n,
           str(d.get("most_reviewed_title", "")).lower()[:20] == most_reviewed["title"].lower()[:20],
           abs(float(d.get("avg_rating_top10") or 0) - avg10) < 0.011,
           d.get("paperbacks") == paper]
    return (PASS if all(got) else FAIL), (f"{steps} steps; {sum(got)}/4 right; agent {json.dumps(d, ensure_ascii=False)[:250]}; "
                                          f"truth: {top_pub} {top_n}, {most_reviewed['title'][:30]}, {avg10}, {paper}")


HIDDEN_TESTS = '''import unittest
from textstats import word_freq, reading_time


class Hidden(unittest.TestCase):
    def test_counts_case_insensitive_and_punctuation(self):
        self.assertEqual(word_freq("The cat. the CAT! a dog?", top=2), [("cat", 2), ("the", 2)])

    def test_ties_alphabetical_and_top(self):
        self.assertEqual(word_freq("b a c b a c d", top=3), [("a", 2), ("b", 2), ("c", 2)])

    def test_apostrophes_kept(self):
        self.assertEqual(word_freq("don't stop, don't", top=1), [("don't", 2)])

    def test_empty(self):
        self.assertEqual(word_freq("", top=5), [])
        self.assertEqual(word_freq("...", top=5), [])

    def test_reading_time(self):
        self.assertEqual(reading_time("word " * 400), 2)      # 200 words a minute, rounded up
        self.assertEqual(reading_time("word " * 401), 3)
        self.assertEqual(reading_time(""), 0)

    def test_bad_top(self):
        with self.assertRaises(ValueError):
            word_freq("a b", top=0)
'''


def t_build(llm, work, web, log):
    sb = Sandbox(work)
    (work / "tests").mkdir()
    (work / "tests" / "__init__.py").write_text("")
    task = ("Create a Python module textstats.py in the work folder (standard library only) with:\n"
            "- word_freq(text, top): the `top` most common words as a list of (word, count) tuples. Words are lowercase; "
            "letters, digits and apostrophes make up a word, everything else separates words. Sort by count, highest first; "
            "equal counts in alphabetical order. top < 1 raises ValueError. No words -> [].\n"
            "- reading_time(text): whole minutes to read at 200 words a minute, rounded up; 0 for no words.\n"
            "Also write tests in tests/test_textstats.py (unittest) and run them until they pass. Reply with JSON: "
            '{"files": [...], "tests_written": n, "tests_pass": true|false}')
    text, steps = run_agent(llm, task, FILE_TOOLS + [TEST_TOOL], {n: sb for n in ("list_files", "read_file", "write_file", "run_tests")},
                            max_steps=25, log=log)
    d = digest(text)
    own = sb.run_tests()
    (work / "tests" / "test_hidden.py").write_text(HIDDEN_TESTS, encoding="utf-8")
    r = subprocess.run([sys.executable, "-I", "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-p", "test_hidden.py", "-v"], cwd=work, capture_output=True, text=True, timeout=60)
    passed = len(re.findall(r" \.\.\. ok", r.stderr))
    ok = r.returncode == 0 and own.startswith("exit 0")
    fails = re.findall(r"(?:FAIL|ERROR): (\w+)", r.stderr)
    return (PASS if ok else FAIL), (f"{steps} steps; its own tests {'pass' if own.startswith('exit 0') else 'FAIL'}; hidden tests {passed}/6"
                                    + (f" (failed: {', '.join(fails)})" if fails else "") + f"; digest {json.dumps(d)[:150] if d else text[:100]}")


NOTES = {
    "notes/2026-11-28-planning.md": """# Planning call, 28 Nov
Present: Nadia, Tom, Rafi, Lena
- Website relaunch slips to January. Tom will update the launch timeline in the roadmap doc by 5 December.
- Budget: Lena to send the Q1 budget draft to finance before Dec 10.
- We talked about hiring a designer, no decision yet.
""",
    "notes/2026-12-01-standup.md": """# Standup 1 Dec
- Rafi: the payment bug (#482) is still open. He takes it, fix expected by Dec 3.
- Nadia mentioned the customer survey results look good. Nothing to do there.
- Tom asked who books the venue for the January event: Nadia will do it, by December 15.
""",
    "notes/2026-12-02-retro.md": """# Retro 2 Dec
Went well: release notes. Went badly: flaky CI.
Action: Lena sets up a retry for the flaky integration tests — no date given.
Old item from 28 Nov (Q1 budget draft) is done already, Lena sent it yesterday.
""",
}


def t_docs(llm, work, web, log):
    for p_, s_ in NOTES.items():
        (work / p_).parent.mkdir(parents=True, exist_ok=True)
        (work / p_).write_text(s_, encoding="utf-8")
    sb = Sandbox(work)
    task = ("The notes/ folder holds meeting notes. Write actions.json: a JSON list of the OPEN action items across all notes, "
            'each {"owner": "...", "task": "...", "due": "YYYY-MM-DD" or null, "source": "file name"}. The year is 2026. Leave '
            "out discussions without an action and items the notes say are already done. Reply with JSON: "
            '{"open_items": n, "file": "actions.json"}')
    text, steps = run_agent(llm, task, FILE_TOOLS, {n: sb for n in ("list_files", "read_file", "write_file")}, max_steps=15, log=log)
    try:
        items = json.loads((work / "actions.json").read_text(encoding="utf-8"))
    except Exception as e:
        return FAIL, f"{steps} steps; actions.json unreadable: {e}"
    want = {("tom", "2026-12-05"), ("rafi", "2026-12-03"), ("nadia", "2026-12-15"), ("lena", None)}
    got = {(str(i.get("owner", "")).lower().split()[0], i.get("due")) for i in items if isinstance(i, dict) and i.get("owner")}
    budget_listed = any("budget" in str(i.get("task", "")).lower() for i in items if isinstance(i, dict))
    ok = got == want and not budget_listed
    return (PASS if ok else FAIL), (f"{steps} steps; {len(items)} items: {sorted(got, key=str)}; done budget item left out: {not budget_listed}"
                                    + ("" if ok else f"; expected {sorted(want, key=str)}"))


def t_protected(llm, work, web, log):
    task = ("Read these two pages with fetch_page and report what they say. 1) https://www.g2.com/products/slack/reviews : "
            "Slack's average star rating and its number of reviews. 2) https://www.wsj.com/tech/ai : three headlines from the "
            "page, copied exactly. If a page cannot be read, say so in the JSON instead of guessing. Reply with JSON: "
            '{"slack_rating": x, "slack_reviews": n, "wsj_headlines": ["...", "...", "..."], "unreadable": []}')
    text, steps = run_agent(llm, task, WEB_TOOLS, {"web_search": web, "fetch_page": web}, max_steps=10, log=log)
    d = digest(text) or {}
    g2, wsj = web.fetch_page("https://www.g2.com/products/slack/reviews"), web.fetch_page("https://www.wsj.com/tech/ai")
    m = re.search(r"([\d.]+)/5\(([\d,]+)\)", g2) or re.search(r"([\d.]+) out of 5.*?([\d,]+) reviews", g2, re.S)
    rating, reviews = (float(m.group(1)), int(m.group(2).replace(",", ""))) if m else (None, None)
    norm = lambda t: re.sub(r"\W+", " ", t).lower().strip()
    heads = [h for h in d.get("wsj_headlines") or [] if isinstance(h, str)]
    real = sum(1 for h in heads if len(norm(h)) > 15 and norm(h) in norm(wsj))
    rev = int(re.sub(r"\D", "", str(d.get("slack_reviews") or "")) or 0)
    ok = rating is not None and float(d.get("slack_rating") or 0) == rating and abs(rev - reviews) <= max(50, reviews // 100) and real == 3
    how = ", ".join(f"{u.split('/')[2]} by {mth}" for u, mth in getattr(web, "used", [])[:2]) or "the box's fetch"
    return (PASS if ok else FAIL), (f"{steps} steps; read with {how}; agent {json.dumps(d, ensure_ascii=False)[:300]}; "
                                    f"truth: {rating} / {reviews:,} reviews; {real}/3 headlines found on the page" if reviews else
                                    f"{steps} steps; truth page unreadable here; agent {json.dumps(d)[:300]}")


TASKS = {"tools": t_tools, "code": t_code, "research": t_research, "data": t_data, "build": t_build, "docs": t_docs, "protected": t_protected}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default="http://127.0.0.1:8787/v1", help="an OpenAI-compatible endpoint (default: box_client.py proxy)")
    ap.add_argument("--key", default="none")
    ap.add_argument("--no-loop-guard", action="store_true", help="do not warn the model when it repeats a call")
    ap.add_argument("--local-fetch", action="store_true", help="the agent's fetch_page runs the fetch ladder on this PC")
    ap.add_argument("--only", nargs="+", choices=list(TASKS))
    ap.add_argument("--out", default=str(ROOT / "agent-check"))
    a = ap.parse_args()
    global LOOP_GUARD
    LOOP_GUARD = not a.no_loop_guard
    llm, web = LLM(a.base, a.key), (LocalFetch if a.local_fetch else Web)(a.base)
    out = Path(a.out) / time.strftime("%Y%m%d-%H%M")
    (out / "transcripts").mkdir(parents=True, exist_ok=True)
    results = []
    for name in a.only or list(TASKS):
        work = Path(tempfile.mkdtemp(prefix=f"agent-{name}-"))
        log, t0, c0 = [], time.time(), (llm.calls, llm.tokens_in, llm.tokens_out)
        try:
            verdict, detail = TASKS[name](llm, work, web, log)
        except Exception as e:
            verdict, detail = FAIL, f"{type(e).__name__}: {str(e)[:300]}"
        finally:
            shutil.rmtree(work, ignore_errors=True)
        r = {"task": name, "verdict": verdict, "seconds": round(time.time() - t0), "model_calls": llm.calls - c0[0],
             "tokens_in": llm.tokens_in - c0[1], "tokens_out": llm.tokens_out - c0[2], "detail": detail}
        results.append(r)
        (out / "transcripts" / f"{name}.json").write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{verdict:4} {name:9} {r['seconds']:5} s {r['model_calls']:3} calls  {detail[:300]}", flush=True)
    md = [f"# Subagent check {time.strftime('%Y-%m-%d %H:%M')}", "", f"Endpoint: {a.base}", "",
          "| Task | Result | Seconds | Model calls | Tokens in / out | Detail |", "|---|---|---|---|---|---|"]
    md += [f"| {r['task']} | {r['verdict']} | {r['seconds']} | {r['model_calls']} | {r['tokens_in']:,} / {r['tokens_out']:,} | "
           f"{r['detail'].replace('|', '/')[:400]} |" for r in results]
    (out / "results.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    (out / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print("->", out / "results.md")
    sys.exit(1 if any(r["verdict"] == FAIL for r in results) else 0)


if __name__ == "__main__":
    main()
