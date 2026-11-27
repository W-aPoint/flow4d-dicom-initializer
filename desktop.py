"""Bilingual desktop launcher for the 4D Flow DICOM sorter."""
from __future__ import annotations

import os
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

TITLE = "4D Flow DICOM 初始化工具 / 4D Flow DICOM Initializer"


def sorter_arguments(source: str, destination: str, *, batch: bool, copy: bool) -> list[str]:
    arguments = ["--source", source]
    if destination:
        arguments.extend(["--destination", destination])
    if batch:
        arguments.append("--batch")
    if copy:
        arguments.append("--copy")
    return arguments


def sorter_command() -> list[str]:
    if getattr(sys, "frozen", False):
        executable = Path(sys.executable).with_name("Flow4D-DICOM-Sorter.exe")
        if not executable.is_file():
            raise FileNotFoundError("请将两个 EXE 放在同一目录 / Keep both EXEs in the same folder.")
        return [str(executable)]
    return [sys.executable, "-B", str(Path(__file__).with_name("sort_flow4d.py"))]


class InitializerWindow:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.source = tk.StringVar()
        self.destination = tk.StringVar()
        self.batch = tk.BooleanVar()
        self.status = tk.StringVar(value="就绪 / Ready")
        self.events: Queue[str | int] = Queue(maxsize=500)
        self.running = False

        root.title(TITLE)
        root.geometry("850x600")
        root.minsize(620, 430)
        root.protocol("WM_DELETE_WINDOW", self.close)
        frame = ttk.Frame(root, padding=16)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(6, weight=1)

        ttk.Label(frame, text="原病例目录 / Source folder").grid(row=0, column=0, sticky="w")
        self.directory_row(frame, 1, self.source)
        ttk.Label(frame, text="输出父目录（可选） / Output parent folder (optional)").grid(
            row=2, column=0, sticky="w", pady=(12, 0)
        )
        self.directory_row(frame, 3, self.destination)
        ttk.Checkbutton(
            frame, text="批量处理下一级病例 / Batch process immediate case folders", variable=self.batch
        ).grid(row=4, column=0, sticky="w", pady=(8, 0))

        actions = ttk.Frame(frame)
        actions.grid(row=5, column=0, sticky="ew", pady=12)
        self.preview_button = ttk.Button(
            actions, text="只读预览 / Preview", command=lambda: self.start(copy=False)
        )
        self.preview_button.pack(side="left")
        self.copy_button = ttk.Button(
            actions, text="创建初始化副本 / Create copy", command=lambda: self.start(copy=True)
        )
        self.copy_button.pack(side="left", padx=(8, 0))

        self.log = ScrolledText(frame, wrap="word", state="disabled", height=15, font="TkFixedFont")
        self.log.grid(row=6, column=0, sticky="nsew")
        ttk.Label(frame, textvariable=self.status).grid(row=7, column=0, sticky="w", pady=(6, 0))

    def directory_row(self, parent: ttk.Frame, row: int, variable: tk.StringVar) -> None:
        line = ttk.Frame(parent)
        line.grid(row=row, column=0, sticky="ew")
        line.columnconfigure(0, weight=1)
        ttk.Entry(line, textvariable=variable).grid(row=0, column=0, sticky="ew")
        ttk.Button(
            line, text="浏览 / Browse", command=lambda: self.browse(variable)
        ).grid(row=0, column=1, padx=(8, 0))

    def browse(self, variable: tk.StringVar) -> None:
        path = filedialog.askdirectory(parent=self.root, mustexist=True)
        if path:
            variable.set(path)

    def start(self, *, copy: bool) -> None:
        source = self.source.get().strip()
        if not source or not Path(source).is_dir():
            messagebox.showerror(TITLE, "请选择已有的源目录 / Select an existing source folder.", parent=self.root)
            return
        arguments = sorter_arguments(source, self.destination.get().strip(), batch=self.batch.get(), copy=copy)
        self.running = True
        self.preview_button.state(["disabled"])
        self.copy_button.state(["disabled"])
        self.status.set("处理中 / Working")
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        Thread(target=self.run, args=(arguments,), daemon=True).start()
        self.root.after(75, self.drain_events)

    def run(self, arguments: list[str]) -> None:
        result = 2
        try:
            environment = dict(os.environ, PYTHONIOENCODING="utf-8")
            with subprocess.Popen(
                [*sorter_command(), *arguments],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=environment,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ) as process:
                assert process.stdout is not None
                for line in process.stdout:
                    self.events.put(line)
                result = process.wait()
        except (OSError, ValueError) as error:
            self.events.put(f"{error}\n")
        finally:
            self.events.put(result)

    def drain_events(self) -> None:
        lines = []
        for _ in range(100):
            try:
                message = self.events.get_nowait()
            except Empty:
                break
            if isinstance(message, int):
                self.running = False
                self.preview_button.state(["!disabled"])
                self.copy_button.state(["!disabled"])
                status = "完成 / Complete" if message == 0 else f"失败 / Failed ({message})"
                self.status.set(status)
                break
            lines.append(message)
        if lines:
            self.log.configure(state="normal")
            self.log.insert("end", "".join(lines))
            self.log.see("end")
            self.log.configure(state="disabled")
        if self.running:
            self.root.after(75, self.drain_events)

    def close(self) -> None:
        if self.running:
            messagebox.showinfo(
                TITLE, "请等待当前任务结束 / Wait for the current task to finish.", parent=self.root
            )
        else:
            self.root.destroy()


def main() -> None:
    root = tk.Tk()
    InitializerWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
