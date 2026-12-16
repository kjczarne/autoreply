#!/usr/bin/env python3
"""
autoreply - run a terminal app and answer its prompts automatically.

The app runs in a pseudo-terminal and is shown in your terminal as usual
(you can still type into it). autoreply keeps a virtual copy of the screen;
when the visible screen matches a rule's regex, it sends that rule's keys.

Usage:
  autoreply.py --rules rules.json -- some-app --its --args
  autoreply.py --rule 'Proceed\\?' '<enter>' --rule '\\(y/n\\)' 'y<enter>' -- some-app

Rules file (JSON list):
  [
    {"match": "Do you want to proceed\\\\?", "send": "<enter>"},
    {"match": "Overwrite .*\\\\(y/N\\\\)", "send": "y<enter>", "delay": 0.3},
    {"match": "Continue\\\\?", "send": "<down><enter>", "rearm_after": 2}
  ]

  match        Python regex, searched over the visible screen (multiline mode,
               lines joined with \\n, trailing spaces stripped).
  send         Keys to type. Named keys: <enter> <tab> <esc> <space> <bs>
               <up> <down> <left> <right> <home> <end> <pgup> <pgdn>
               <ctrl-a>..<ctrl-z>. Escapes like \\x1b also work.
  delay        Seconds to wait before typing (default 0.15). The screen is
               re-checked just before typing; if the prompt is gone, nothing
               is sent.
  rearm_after  Optional. A rule normally fires once per appearance of its
               prompt (it re-arms when the match disappears from screen).
               If the app shows an identical prompt again without clearing
               it, set this to re-fire after N seconds while still matching.

Flags:
  --dry-run    Log matches but never type anything.
  --log FILE   Append a timestamped line for every match/send.
  Press Ctrl-] to toggle auto-replies off/on while running.

Requires: pip install pexpect pyte   (macOS / Linux / WSL)
"""
import argparse
import codecs
import json
import os
import re
import shutil
import signal
import sys
import threading
import time

import pexpect
import pyte

KEYS = {
    "enter": "\r", "tab": "\t", "esc": "\x1b", "space": " ", "bs": "\x7f",
    "up": "\x1b[A", "down": "\x1b[B", "right": "\x1b[C", "left": "\x1b[D",
    "home": "\x1b[H", "end": "\x1b[F", "pgup": "\x1b[5~", "pgdn": "\x1b[6~",
}
KEYS.update({f"ctrl-{c}": chr(i + 1) for i, c in enumerate("abcdefghijklmnopqrstuvwxyz")})
TOGGLE_KEY = b"\x1d"  # Ctrl-]


def parse_keys(spec):
    def named(m):
        name = m.group(1).lower()
        if name not in KEYS:
            raise ValueError(f"unknown key <{name}>")
        return KEYS[name]
    out = re.sub(r"<([A-Za-z0-9-]+)>", named, spec)
    return codecs.decode(out.encode("latin-1", "backslashreplace"), "unicode_escape")


class Rule:
    def __init__(self, match, send, delay=0.15, rearm_after=None):
        self.pattern = re.compile(match, re.M)
        self.source = match
        self.keys = parse_keys(send)
        self.send_spec = send
        self.delay = float(delay)
        self.rearm_after = rearm_after
        self.armed = True
        self.pending = False
        self.fired_at = 0.0


class AutoReply:
    def __init__(self, rules, dry_run=False, log_path=None):
        self.rules = rules
        self.dry_run = dry_run
        self.enabled = True
        self.log_file = open(log_path, "a", buffering=1) if log_path else None
        self.lock = threading.Lock()
        cols, rows = shutil.get_terminal_size((80, 24))
        self.screen = pyte.Screen(cols, rows)
        self.stream = pyte.Stream(self.screen)
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.child = None

    def log(self, msg):
        if self.log_file:
            self.log_file.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")

    def screen_text(self):
        return "\n".join(line.rstrip() for line in self.screen.display)

    # Called by pexpect with every chunk the app writes.
    def on_output(self, data):
        with self.lock:
            text = self.decoder.decode(data)
            # A chunk may clear the screen and redraw the same prompt in one
            # write. Feed it piece by piece (split before each escape
            # sequence) so a fired rule notices the prompt briefly vanishing.
            if any(not r.armed and not r.pending for r in self.rules):
                for piece in re.split(r"(?=\x1b)", text):
                    self.stream.feed(piece)
                    self.rearm_vanished()
            else:
                self.stream.feed(text)
            self.evaluate()
        return data  # pass through unchanged to the real terminal

    def rearm_vanished(self):
        waiting = [r for r in self.rules if not r.armed and not r.pending]
        if waiting:
            text = self.screen_text()
            for rule in waiting:
                if not rule.pattern.search(text):
                    rule.armed = True

    def evaluate(self):
        text = self.screen_text()
        now = time.monotonic()
        for rule in self.rules:
            m = rule.pattern.search(text)
            if not m:
                rule.armed = True  # prompt gone: ready for next appearance
                continue
            if rule.pending:
                continue
            if not rule.armed and rule.rearm_after is not None \
                    and now - rule.fired_at >= rule.rearm_after:
                rule.armed = True
            if rule.armed:
                rule.armed = False
                rule.pending = True
                rule.fired_at = now
                self.log(f"MATCH {rule.source!r}: {m.group(0)!r}")
                threading.Timer(rule.delay, self.fire, args=(rule,)).start()

    def fire(self, rule):
        with self.lock:
            rule.pending = False
            if not rule.pattern.search(self.screen_text()):
                self.log(f"SKIP  {rule.source!r}: prompt disappeared before send")
                rule.armed = True
                return
            if not self.enabled or self.dry_run:
                self.log(f"HOLD  {rule.source!r}: {'dry run' if self.dry_run else 'paused'}")
                return
            self.log(f"SEND  {rule.source!r}: {rule.send_spec!r}")
            rule.fired_at = time.monotonic()
        try:
            self.child.send(rule.keys)
        except OSError:
            pass

    # Called by pexpect with every chunk you type.
    def on_input(self, data):
        if TOGGLE_KEY in data:
            self.enabled = not self.enabled
            self.log(f"auto-replies {'ON' if self.enabled else 'OFF'}")
            # Brief notice in the terminal title (doesn't disturb the TUI).
            sys.stdout.write(f"\x1b]0;autoreply: {'ON' if self.enabled else 'OFF'}\x07")
            sys.stdout.flush()
            data = data.replace(TOGGLE_KEY, b"")
        return data

    def on_resize(self, *_):
        cols, rows = shutil.get_terminal_size((80, 24))
        with self.lock:
            self.screen.resize(rows, cols)
        if self.child:
            self.child.setwinsize(rows, cols)

    def run(self, argv):
        cols, rows = shutil.get_terminal_size((80, 24))
        self.child = pexpect.spawn(argv[0], argv[1:], dimensions=(rows, cols),
                                   env=os.environ.copy())
        signal.signal(signal.SIGWINCH, self.on_resize)
        self.log(f"start {argv!r} ({len(self.rules)} rules)")
        self.child.interact(escape_character=None,
                            output_filter=self.on_output,
                            input_filter=self.on_input)
        self.child.close()
        code = self.child.exitstatus
        if code is None:
            code = 128 + (self.child.signalstatus or 0)
        self.log(f"exit {code}")
        return code


def main():
    ap = argparse.ArgumentParser(
        description="Run a terminal app and answer its prompts automatically.",
        usage="%(prog)s [--rules FILE] [--rule REGEX KEYS]... [--dry-run] [--log FILE] -- command [args...]")
    ap.add_argument("--rules", help="JSON file with a list of rules")
    ap.add_argument("--rule", nargs=2, action="append", default=[],
                    metavar=("REGEX", "KEYS"), help="add a rule (repeatable)")
    ap.add_argument("--delay", type=float, default=0.15,
                    help="default delay before typing, seconds (default 0.15)")
    ap.add_argument("--dry-run", action="store_true", help="log matches, never type")
    ap.add_argument("--log", help="append a log of matches/sends to this file")
    ap.add_argument("command", nargs=argparse.REMAINDER)
    a = ap.parse_args()

    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not cmd:
        ap.error("no command given (put it after --)")

    rules = []
    if a.rules:
        with open(a.rules) as f:
            for r in json.load(f):
                rules.append(Rule(r["match"], r["send"], r.get("delay", a.delay),
                                  r.get("rearm_after")))
    for regex, keys in a.rule:
        rules.append(Rule(regex, keys, a.delay))
    if not rules:
        ap.error("no rules given (use --rules or --rule)")

    if not sys.stdin.isatty():
        sys.exit("autoreply: needs an interactive terminal")

    sys.exit(AutoReply(rules, a.dry_run, a.log).run(cmd))


if __name__ == "__main__":
    main()