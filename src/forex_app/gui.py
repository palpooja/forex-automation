"""Window for the guided run. The wizard runs unchanged on a worker thread; its printed text goes to the log panel
and each question it asks appears as buttons or a box at the bottom of the window."""
from __future__ import annotations

import builtins
import ctypes
import getpass
import json
import os
import shutil
import queue
import re
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

from forex_app import __version__, wizard

STEPS = ("Connect to Tally", "Read data", "Rates", "Calculate", "Review", "Import and check")
MARKS = (("Looking for Tally", 0), ("Reading from Tally", 1), ("Closing rates at", 2), ("Checks:", 3),
         ("FINAL REVIEW", 4), ("IMPORT THE APPROVED", 5), ("Tie-out:", 5))
PREFS = Path(os.environ.get("APPDATA", Path.home())) / "ForexAutomation" / "gui.json"
DEFAULT_SAVE = Path(os.path.expandvars(r"%USERPROFILE%\Documents\ForexAutomation\runs"))
GREEN, RED, BLUE, GREY = "#1E7B34", "#B3261E", "#1F4E79", "#6B7280"


def choices(prompt: str) -> list[tuple[str, str]] | None:
    """Buttons for a wizard question as (label, answer); None means a text box."""
    if "Open the Excel" in prompt:
        return [("Open Excel", "y"), ("Skip", "n")]
    if "should the journals be imported" in prompt:
        return [("Yes, correct - import", "y"), ("No, stop", "n")]
    if "(y/n)" in prompt:
        return [("Yes", "y"), ("No", "n")]
    if "C = calculate" in prompt:
        return [("Calculate", "C"), ("Do not calculate", "N")]
    if "Type DONE" in prompt:
        return [("Import done", "done"), ("Do it later", "later")]
    return None


def split_default(prompt: str) -> tuple[str, str]:
    m = re.search(r"\s*\[(.*)\]:\s*$", prompt)
    return (prompt[:m.start()], m[1]) if m else (prompt.rstrip(": ").rstrip(), "")


class _Log:
    def __init__(self, events: queue.Queue):
        self.events = events

    def write(self, text: str) -> None:
        self.events.put(("text", text))

    def flush(self) -> None:
        pass


class App:
    def __init__(self, argv: list[str] | None = None):
        self.argv, self.auto = argv or [], None
        try:
            self.save_to = Path(json.loads(PREFS.read_text(encoding="utf-8"))["save_to"])
        except (OSError, ValueError, KeyError):
            self.save_to = DEFAULT_SAVE
        self.events, self.answers = queue.Queue(), queue.Queue()
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        self.root = root = tk.Tk()
        root.title(f"Forex Automation {__version__}")
        width, height = root.winfo_screenwidth(), root.winfo_screenheight()
        root.geometry(f"{min(1180, width - 60)}x{min(860, height - 120)}+20+20")
        root.minsize(700, 460)
        ttk.Style().configure("TButton", padding=(14, 7), font=("Segoe UI", 10))
        tk.Label(root, text="Forex Gain/Loss Working", font=("Segoe UI", 16, "bold"), fg=BLUE).pack(anchor="w", padx=16,
                                                                                                    pady=(12, 4))
        strip = tk.Frame(root)
        strip.pack(fill="x", padx=16, pady=(0, 8))
        self.steps = [tk.Label(strip, text=f" {i}. {s} ", font=("Segoe UI", 9), fg=GREY, bg="#EEF0F3", pady=5)
                      for i, s in enumerate(STEPS, 1)]
        for label in self.steps:
            label.pack(side="left", padx=(0, 4), expand=True, fill="x")
        self.bottom = tk.Frame(root)
        self.bottom.pack(side="bottom", fill="x", padx=16, pady=12)
        box = tk.Frame(root)
        box.pack(fill="both", expand=True, padx=16)
        bar = ttk.Scrollbar(box)
        bar.pack(side="right", fill="y")
        self.log = tk.Text(box, font=("Consolas", 10), wrap="word", state="disabled", yscrollcommand=bar.set,
                           bg="#FBFBFC", relief="solid", bd=1, padx=8, pady=6)
        self.log.pack(side="left", fill="both", expand=True)
        bar.config(command=self.log.yview)
        self.log.tag_config("pass", foreground=GREEN)
        self.log.tag_config("fail", foreground=RED, font=("Consolas", 10, "bold"))
        self.log.tag_config("head", foreground=BLUE, font=("Consolas", 10, "bold"))
        self.home()
        root.after(50, self.poll)

    def clear(self) -> None:
        for widget in self.bottom.winfo_children():
            widget.destroy()

    def home(self) -> None:
        self.clear()
        self.write("Before you start: open Tally, load the company and leave it on the Gateway of Tally screen.\n")
        row = tk.Frame(self.bottom)
        row.pack(fill="x")
        ttk.Button(row, text="Start new working",
                   command=lambda: self.start(["--save-to", str(self.save_to)])).pack(side="left")
        ttk.Button(row, text="Resume a working...", command=self.resume).pack(side="left", padx=8)
        tk.Label(row, text="When resuming, enter again:", fg=GREY).pack(side="left", padx=(16, 4))
        self.redo = {k: tk.BooleanVar() for k in ("rates", "prior", "decisions")}
        for key, text in (("rates", "Rates"), ("prior", "Last year's file"), ("decisions", "Decisions")):
            ttk.Checkbutton(row, text=text, variable=self.redo[key]).pack(side="left", padx=2)
        where = tk.Frame(self.bottom)
        where.pack(fill="x", pady=(10, 0))
        tk.Label(where, text="Save workings in:", fg=GREY).pack(side="left")
        self.where = tk.Label(where, text=str(self.save_to), font=("Segoe UI", 10, "bold"))
        self.where.pack(side="left", padx=6)
        ttk.Button(where, text="Change...", command=self.change_folder).pack(side="left")

    def change_folder(self) -> None:
        folder = filedialog.askdirectory(title="Save new workings in", initialdir=self.save_to, mustexist=False)
        if folder:
            self.save_to = Path(folder)
            self.where.config(text=str(self.save_to))
            try:
                PREFS.parent.mkdir(parents=True, exist_ok=True)
                PREFS.write_text(json.dumps({"save_to": folder}), encoding="utf-8")
            except OSError:
                pass

    def resume(self) -> None:
        folder = filedialog.askdirectory(title="Choose the working's folder", initialdir=self.save_to)
        if folder:
            self.start(["--run", folder] + [x for k, v in self.redo.items() if v.get() for x in ("--redo", k)])

    def start(self, args: list[str]) -> None:
        self.clear()
        tk.Label(self.bottom, text="Working...", fg=GREY, font=("Segoe UI", 10)).pack(anchor="w")
        threading.Thread(target=self.work, args=(args,), daemon=True).start()

    def work(self, args: list[str]) -> None:
        sys.stdout = sys.stderr = _Log(self.events)
        builtins.input = lambda prompt="": self.ask("ask", prompt)
        getpass.getpass = lambda prompt="": self.ask("secret", prompt)
        wizard.PICK = lambda prompt, options: self.ask("pick", prompt, options)
        try:
            code = wizard.main(self.argv + args, pause=False)
        except Exception as ex:
            print(f"\nSTOPPED - {ex}")
            code = 2
        self.events.put(("done", code))

    def ask(self, kind: str, prompt: str, options=None):
        self.events.put((kind, prompt, options))
        return self.answers.get()

    def reply(self, value) -> None:
        self.clear()
        tk.Label(self.bottom, text="Working...", fg=GREY, font=("Segoe UI", 10)).pack(anchor="w")
        self.answers.put(value)

    def write(self, text: str) -> None:
        if "Resume with:" in text:
            return
        if "Fix the cause." in text:
            text = ("\nNothing was imported. To change something, click Back to start, tick what to enter again, "
                    "then click Resume a working...\n")
        for mark, index in MARKS:
            if mark in text:
                self.mark(index)
        tag = ("pass" if "[PASS]" in text or "Run complete" in text else
               "fail" if "[FAIL]" in text or "STOPPED" in text or "WARNING" in text else
               "head" if text.strip("=\n ").isupper() and text.strip("=\n ") else "")
        self.log.config(state="normal")
        self.log.insert("end", text, tag)
        self.log.see("end")
        self.log.config(state="disabled")

    def mark(self, index: int) -> None:
        for i, label in enumerate(self.steps):
            done = i < index
            label.config(bg=BLUE if i == index else "#D7E8DC" if done else "#EEF0F3",
                         fg="white" if i == index else GREEN if done else GREY,
                         font=("Segoe UI", 9, "bold" if i == index else "normal"))

    def poll(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                if event[0] == "text":
                    self.write(event[1])
                elif event[0] == "done":
                    self.finish(event[1])
                elif self.auto:
                    self.reply(self.auto(self, event))
                else:
                    self.show(*event)
        except queue.Empty:
            pass
        self.root.after(50, self.poll)

    def show(self, kind: str, prompt: str, options) -> None:
        self.clear()
        text, default = split_default(prompt)
        buttons = choices(prompt)
        self.write(f"{prompt}\n" if kind != "secret" and not buttons else "")
        tk.Label(self.bottom, text=text.replace("(y/n)", "").strip(), font=("Segoe UI", 11, "bold"), wraplength=980, justify="left",
                 anchor="w").pack(anchor="w", pady=(0, 6))
        row = tk.Frame(self.bottom)
        row.pack(fill="x")
        if kind == "pick":
            pick = ttk.Combobox(row, values=options, state="readonly", width=60)
            pick.current(0)
            pick.pack(side="left")
            ttk.Button(row, text="OK", command=lambda: self.reply(pick.current())).pack(side="left", padx=8)
            return
        if buttons:
            for label, value in buttons:
                ttk.Button(row, text=label, command=lambda v=value: self.reply(v)).pack(side="left", padx=(0, 8))
            return
        entry = ttk.Entry(row, font=("Segoe UI", 11), width=60, show="*" if kind == "secret" else "")
        entry.insert(0, default)
        entry.pack(side="left")
        entry.focus_set()
        send = lambda *_: self.reply(entry.get())
        entry.bind("<Return>", send)
        ttk.Button(row, text="OK", command=send).pack(side="left", padx=8)
        if "last year's file" in prompt:
            browse = lambda: self.reply(filedialog.askopenfilename(filetypes=[("CSV", "*.csv")]))
            ttk.Button(row, text="Choose file...", command=browse).pack(side="left")
            ttk.Button(row, text="None", command=lambda: self.reply("")).pack(side="left", padx=8)

    def finish(self, code: int) -> None:
        self.clear()
        self.log.update_idletasks()
        self.log.see("end")
        run = wizard._CURRENT_RUN
        tk.Label(self.bottom, text="Finished" if code == 0 else "Stopped - see the message above",
                 font=("Segoe UI", 11, "bold"), fg=GREEN if code == 0 else RED).pack(anchor="w", pady=(0, 6))
        row = tk.Frame(self.bottom)
        row.pack(fill="x")
        if run and run.exists():
            ttk.Button(row, text="Open working folder", command=lambda: os.startfile(run)).pack(side="left", padx=(0, 8))
            excel = sorted(run.glob("forex_working_*.xlsx"), key=lambda p: p.stat().st_mtime)
            if excel:
                ttk.Button(row, text="Save Excel copy as...",
                           command=lambda: self.save_copy(excel[-1])).pack(side="left", padx=(0, 8))
        ttk.Button(row, text="Back to start", command=self.home).pack(side="left", padx=(0, 8))
        ttk.Button(row, text="Close", command=self.root.destroy).pack(side="left")


    def save_copy(self, source: Path) -> None:
        target = filedialog.asksaveasfilename(title="Save the Excel working as", initialfile=source.name,
                                              defaultextension=".xlsx", filetypes=[("Excel", "*.xlsx")])
        if target:
            try:
                shutil.copyfile(source, target)
                self.write(f"\nExcel working saved to {target}\n")
            except OSError as ex:
                self.write(f"\nSTOPPED - could not save the copy: {ex}\n")


def main(argv: list[str] | None = None) -> int:
    App(argv).root.mainloop()
    return 0
