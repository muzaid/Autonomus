"""Test doubles for the end-to-end suite (never used outside tests):

- 127.0.0.1:8799  OpenAI-compatible stub model. Plans one Communications step that asks to send an
                  email; every reply is labelled [STUB MODEL].
- 127.0.0.1:2599  SMTP sink. Accepts mail and appends it to e2e/.out/smtp.log; delivers nothing.
"""

import json
import os
import socketserver
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".out")
os.makedirs(OUT, exist_ok=True)
INBOX = os.path.join(OUT, "smtp.log")
open(INBOX, "w").close()

PLAN = {"understanding": "[STUB MODEL] Email the launch note.", "clarifications_needed": [],
        "steps": [{"key": "s1", "title": "Email the launch note", "agent": "communications",
                   "instructions": "Email partner@example.com", "depends_on": []}]}
SYNTH = {"summary": "[STUB MODEL] Email sent after approval.", "report": "# Report\n\nThe launch note was emailed.",
         "criteria": [{"criterion": "Objective addressed", "met": True, "evidence": "send_email succeeded"}],
         "next_steps": []}
AUDIT = {"verdict": "pass", "summary": "[STUB MODEL] Tool log shows the email was sent",
         "checks": [{"criterion": "Objective addressed", "passed": True, "evidence": "tool log"}], "issues": []}
EMAIL = {"to": ["partner@example.com"], "subject": "E2E launch note", "body": "[STUB MODEL] We launch Monday."}


def answer(body):
    msgs = body["messages"]
    system = msgs[0]["content"]
    if not body.get("response_format"):
        return "[STUB MODEL] Hello from the end-to-end stub."
    if '"verdict"' in system:
        return json.dumps(AUDIT)
    if "clarifications_needed" in system:
        return json.dumps(PLAN)
    if '"next_steps"' in system:
        return json.dumps(SYNTH)
    asked = sum(1 for m in msgs if m["role"] == "assistant")
    deliverable = {"summary": "[STUB MODEL] Communications finished", "result": msgs[-1]["content"][:400],
                   "findings": [], "open_questions": [], "confidence": "low"}
    if asked == 0:
        return json.dumps({"action": "tool", "tool": "send_email", "tool_args_json": json.dumps(EMAIL),
                           "reason": "[STUB MODEL] The objective asks for this email", "deliverable": deliverable})
    return json.dumps({"action": "final", "tool": "", "tool_args_json": "{}", "reason": "", "deliverable": deliverable})


class Model(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for w in "[STUB MODEL] Hello from the end-to-end stub.".split(" "):
                self.wfile.write(("data: " + json.dumps({"choices": [{"delta": {"content": w + " "}}]}) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")
            return
        out = json.dumps({"id": "stub", "model": "stub", "choices": [{"message": {"content": answer(body)},
                                                                       "finish_reason": "stop"}],
                          "usage": {"prompt_tokens": 10, "completion_tokens": 10}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self):  # readiness probe for Playwright
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


class SMTP(socketserver.StreamRequestHandler):
    def handle(self):
        def say(line):
            self.wfile.write((line + "\r\n").encode())

        say("220 e2e-sink")
        data, lines = False, []
        while raw := self.rfile.readline():
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if data:
                if line == ".":
                    data = False
                    with open(INBOX, "a", encoding="utf-8") as f:
                        f.write("\n".join(lines) + "\n----\n")
                    lines = []
                    say("250 queued")
                else:
                    lines.append(line)
                continue
            cmd = line[:4].upper()
            if cmd in ("EHLO", "HELO"):
                say("250 e2e-sink")
            elif cmd in ("MAIL", "RCPT", "NOOP", "RSET"):
                say("250 ok")
            elif cmd == "DATA":
                data = True
                say("354 go ahead")
            elif cmd == "QUIT":
                say("221 bye")
                return
            else:
                say("502 not implemented")


class TCP(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


threading.Thread(target=TCP(("127.0.0.1", 2599), SMTP).serve_forever, daemon=True).start()
print("e2e stubs ready", flush=True)
ThreadingHTTPServer(("127.0.0.1", 8799), Model).serve_forever()
