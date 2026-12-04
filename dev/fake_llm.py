"""A stand-in for llama-server (standard library): OpenAI-compatible /v1/chat/completions and /health, no GPU.

  python dev/fake_llm.py 8181
It plans queries from the task's words, says the sources are enough, extracts {"title": ...}, and writes a short
report that cites [1] and [2] with lines from the sources it was given, so the whole box can run on a PC."""
import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def reply(messages):
    text = messages[-1]["content"] if messages else ""
    if "plan web searches" in text or "web search queries" in text:
        task = re.search(r"(?:Task|Question): (.*)", text)
        words = (task.group(1) if task else "web").split()
        return json.dumps([" ".join(words[:6]), " ".join(words[-5:]) + " overview"])
    if "still missing" in text:
        return '{"enough": true, "queries": []}'
    if "Extract information" in text:
        t = re.search(r'title="([^"]*)"', text)
        return json.dumps({"title": t.group(1) if t else None})
    srcs = re.findall(r"^\[(\d+)\] (.+)$", text, re.M)
    lines = [f"- {title.strip()[:80]} [{n}]" for n, title in srcs[:4]]
    return "Summary from the sources.\n\n## What the sources say\n\n" + "\n".join(lines or ["- nothing"]) + "\n\n## Open questions\n\n- (fake model)"


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(b'{"status": "ok"}')

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        content = reply(body.get("messages") or [])
        if body.get("stream"):
            self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
            for piece in re.findall(r".{1,24}", content, re.S):
                self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": {"content": piece}}]}).encode() + b"\n\n")
            self.wfile.write(b"data: " + json.dumps({"choices": [], "usage": {"completion_tokens": 50}, "timings": {"predicted_per_second": 99.0}}).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")
            return
        out = {"choices": [{"message": {"role": "assistant", "content": content}}], "usage": {"completion_tokens": 50}}
        data = json.dumps(out).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data))); self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 8181), H).serve_forever()
