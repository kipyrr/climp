"""The "Make a montage..." window (tkinter: ships with Python, nothing to install).

Two screens in one window:

1. Pick: clips folder newest first with a thumbnail and the date/time; click a
   row to tick it. Ticked clips go into the montage order on the right, which
   Up/Down/Remove or dragging rearranges. "Find kills" runs detection on a
   worker thread.
2. Review: kill times per clip, each with a checkbox. Unticking a kill or
   moving a slider re-plans at once without detecting again. "Make montage"
   starts the background render.

Since chunk 5 "Automatic" is on by default: Climp picks the timing, the
order, what to leave out and the length, and the review screen says what it
decided and why. Kip can just click Make montage. Unticking Automatic brings
back his own order and the two sliders (and the old "last 5 s kept" rule).

Every Tk call happens on this window's own thread. Worker threads (thumbnails,
detection) never touch a widget: they post to a queue that ``_poll`` drains.
The window can close while a montage renders; the render belongs to the
MontageController, and the tray shows its progress.

All decisions live in picker.py; this file only draws them.
"""

from __future__ import annotations

import gc
import logging
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Callable

from climp.montage.picker import (
    SLIDER_MAX_S,
    SLIDER_STEP_S,
    THUMB_DIR,
    THUMB_HEIGHT,
    THUMB_WIDTH,
    ClipEntry,
    MontageController,
    MontageSession,
    detect_all,
    fmt_kill,
    fmt_length,
    list_clips,
    make_thumb,
)

log = logging.getLogger(__name__)

PAGE = 40                 # clips listed at once; "Show more" adds another page
POLL_MS = 100
TICK, UNTICK = "☑", "☐"
KILLS_PER_ROW = 8


class MontageWindow:
    def __init__(self, controller: MontageController, clips_root: Path,
                 session: MontageSession | None = None,
                 lister: Callable[[Path], list[ClipEntry]] = list_clips,
                 thumb_maker: Callable[[ClipEntry], Path | None] | None = None,
                 detector=None, thumb_dir: Path = THUMB_DIR) -> None:
        self.controller = controller
        self.clips_root = Path(clips_root)
        self.session = session or MontageSession()
        self._lister = lister
        self._thumb_maker = thumb_maker or (lambda e: make_thumb(e, thumb_dir))
        self._detector = detector
        self._posted: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._thumb_queue: queue.Queue = queue.Queue()
        self._entries: list[ClipEntry] = []
        self._shown = 0
        self._by_iid: dict[str, ClipEntry] = {}
        self._iid_for: dict[Path, str] = {}
        self._images: dict[str, tk.PhotoImage] = {}
        self._kill_vars: list[tk.BooleanVar] = []
        self._detecting = False
        self._screen = "pick"
        self._drag_from: int | None = None
        self._replan_after: str | None = None
        self._workers: list[threading.Thread] = []
        self.root: tk.Tk | None = None

    # --- lifecycle ------------------------------------------------------------

    def build(self) -> tk.Tk:
        root = self.root = tk.Tk()
        root.title("Climp - Make a montage")
        root.geometry("1040x720")
        root.minsize(820, 560)
        root.protocol("WM_DELETE_WINDOW", self.close)

        style = ttk.Style(root)
        style.configure("Clips.Treeview", rowheight=THUMB_HEIGHT + 8)
        style.configure("Flag.TLabel", foreground="#b35c00")
        style.configure("Head.TLabel", font=("Segoe UI", 10, "bold"))
        style.configure("Why.TLabel", foreground="#555555")
        style.configure("Plan.TLabel", font=("Segoe UI", 10), foreground="#1d4f91")

        self._blank = tk.PhotoImage(master=root, width=THUMB_WIDTH, height=THUMB_HEIGHT)

        self.body = ttk.Frame(root, padding=8)
        self._build_pick()
        self._build_review()
        self._build_bottom()           # packed first, so the clip list can never push it off
        self.body.pack(fill="both", expand=True)

        self._load_clips()
        self.set_auto(self.session.auto)
        self._spawn(self._thumb_worker, "climp-montage-thumbs")
        self._show_pick()
        root.after(POLL_MS, self._poll)
        root.lift()
        root.focus_force()
        return root

    def _spawn(self, target, name: str) -> None:
        t = threading.Thread(target=target, name=name, daemon=True)
        self._workers.append(t)
        t.start()

    def run(self) -> None:
        """Build, then block in this thread until the window closes."""
        try:
            self.build().mainloop()
        finally:
            self.teardown()

    def teardown(self) -> None:
        """Free every Tk object on this thread.

        Tk objects must be destroyed by the thread that made them, or Tcl
        aborts the whole process ("async handler deleted by the wrong
        thread"). So wait for the workers (they hold this window), empty the
        queue of posted updates, drop every reference and collect here.
        """
        self._stop.set()
        for t in self._workers:
            t.join(timeout=60)
            if t.is_alive():
                log.warning("montage worker %s still running after close", t.name)
        while not self._posted.empty():
            self._posted.get_nowait()
        if self.root is not None:
            try:
                self.root.destroy()
            except tk.TclError:
                pass
        keep = {"controller", "session", "_stop", "_workers"}
        for name in [n for n in vars(self) if n not in keep]:
            setattr(self, name, None)
        gc.collect()

    def close(self) -> None:
        self._stop.set()
        if self.root is not None:
            self.root.quit()       # leave mainloop; teardown destroys

    def post(self, fn: Callable[[], None]) -> None:
        """Run ``fn`` on the window's thread. Safe from any thread."""
        self._posted.put(fn)

    def _poll(self) -> None:
        if self.root is None:
            return
        while True:
            try:
                fn = self._posted.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                log.exception("montage window update failed")
        if self.controller.raise_requested.is_set():
            self.controller.raise_requested.clear()
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        self._show_job()
        self.root.after(POLL_MS, self._poll)

    # --- pick screen ------------------------------------------------------------

    def _build_pick(self) -> None:
        f = self.pick = ttk.Frame(self.body)
        f.columnconfigure(0, weight=3)
        f.columnconfigure(1, weight=2)
        f.rowconfigure(0, weight=1)

        left = ttk.LabelFrame(f, text=f"Clips in {self.clips_root}  (click to tick)", padding=4)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        left.rowconfigure(0, weight=1)
        left.columnconfigure(0, weight=1)
        self.tree = ttk.Treeview(left, show="tree", style="Clips.Treeview", selectmode="none")
        self.tree.column("#0", width=520)
        sb = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.bind("<ButtonRelease-1>", self._on_tree_click)
        self.tree.tag_configure("ticked", background="#cfe3ff")
        more = ttk.Frame(left)
        more.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        self.count_label = ttk.Label(more, text="")
        self.count_label.pack(side="left")
        self.more_button = ttk.Button(more, text=f"Show {PAGE} more", command=self._show_more)
        self.more_button.pack(side="right")

        right = ttk.LabelFrame(f, text="Montage order", padding=4)
        right.grid(row=0, column=1, sticky="nsew")
        right.rowconfigure(0, weight=1)
        right.columnconfigure(0, weight=1)
        self.order_box = tk.Listbox(right, activestyle="none", exportselection=False)
        self.order_box.grid(row=0, column=0, sticky="nsew")
        self.order_box.bind("<Button-1>", self._drag_start)
        self.order_box.bind("<B1-Motion>", self._drag_move)
        buttons = ttk.Frame(right)
        buttons.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        ttk.Button(buttons, text="Up", command=lambda: self._move_selected(-1)).pack(side="left")
        ttk.Button(buttons, text="Down", command=lambda: self._move_selected(1)).pack(side="left", padx=4)
        ttk.Button(buttons, text="Remove", command=self._remove_selected).pack(side="left")
        self.order_hint = ttk.Label(right, text="", foreground="gray", wraplength=360,
                                    justify="left")
        self.order_hint.grid(row=2, column=0, sticky="w")

    def _load_clips(self) -> None:
        try:
            self._entries = self._lister(self.clips_root)
        except Exception:
            log.exception("could not list %s", self.clips_root)
            self._entries = []
        self._show_more()

    def _show_more(self) -> None:
        start, self._shown = self._shown, min(len(self._entries), self._shown + PAGE)
        for entry in self._entries[start:self._shown]:
            iid = self.tree.insert("", "end", text=self._row_text(entry), image=self._blank,
                                   tags=self._row_tags(entry))
            self._by_iid[iid] = entry
            self._iid_for[entry.path] = iid
            self._thumb_queue.put((iid, entry))
        self.count_label.configure(text=f"Showing {self._shown} of {len(self._entries)} clips"
                                   if self._entries else "No clips found in this folder.")
        self.more_button.configure(state="normal" if self._shown < len(self._entries) else "disabled")

    def _row_tags(self, entry: ClipEntry) -> tuple[str, ...]:
        return ("ticked",) if self.session.is_selected(entry.path) else ()

    def _row_text(self, entry: ClipEntry) -> str:
        mark = TICK if self.session.is_selected(entry.path) else UNTICK
        return f"  {mark}   {entry.label}"

    def _thumb_worker(self) -> None:
        while not self._stop.is_set():
            try:
                iid, entry = self._thumb_queue.get(timeout=0.25)
            except queue.Empty:
                continue
            try:
                path = self._thumb_maker(entry)
            except Exception:
                log.debug("thumbnail failed", exc_info=True)
                path = None
            if path is not None and not self._stop.is_set():
                self.post(lambda iid=iid, path=path: self._set_thumb(iid, path))

    def _set_thumb(self, iid: str, path: Path) -> None:
        try:
            img = tk.PhotoImage(master=self.root, file=str(path))
        except tk.TclError:
            return
        self._images[iid] = img
        if self.tree.exists(iid):
            self.tree.item(iid, image=img)

    def _on_tree_click(self, event) -> None:
        iid = self.tree.identify_row(event.y)
        if iid and iid in self._by_iid:
            self.toggle_clip(self._by_iid[iid].path)

    def toggle_clip(self, path: Path) -> None:
        self.session.toggle(path)
        iid = self._iid_for.get(Path(path))
        if iid:
            entry = self._by_iid[iid]
            self.tree.item(iid, text=self._row_text(entry), tags=self._row_tags(entry))
        self._refresh_order()

    def _label_for(self, path: Path) -> str:
        iid = self._iid_for.get(Path(path))
        return self._by_iid[iid].label.strip() if iid else Path(path).name

    def _refresh_order(self, select: int | None = None) -> None:
        self.order_box.delete(0, "end")
        for i, p in enumerate(self.session.order, 1):
            self.order_box.insert("end", f"{i}.  {self._label_for(p)}")
        if select is not None and 0 <= select < len(self.session.order):
            self.order_box.selection_set(select)
            self.order_box.see(select)
        self._update_actions()

    def _selected_index(self) -> int | None:
        sel = self.order_box.curselection()
        return sel[0] if sel else None

    def _move_selected(self, delta: int) -> None:
        i = self._selected_index()
        if i is not None and self.session.move_to(i, i + delta):
            self._refresh_order(select=i + delta)

    def _remove_selected(self) -> None:
        i = self._selected_index()
        if i is not None:
            self.toggle_clip(self.session.order[i])
            self._refresh_order(select=min(i, len(self.session.order) - 1))

    def _drag_start(self, event) -> None:
        self._drag_from = self.order_box.nearest(event.y)

    def _drag_move(self, event) -> None:
        if self._drag_from is None or not self.session.order:
            return
        to = self.order_box.nearest(event.y)
        if self.session.move_to(self._drag_from, to):
            self._drag_from = to
            self._refresh_order(select=to)

    # --- review screen ------------------------------------------------------------

    def _build_review(self) -> None:
        f = self.review_frame = ttk.Frame(self.body)
        f.rowconfigure(0, weight=1)
        f.columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(f, highlightthickness=0)
        sb = ttk.Scrollbar(f, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=sb.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        self.review_inner = ttk.Frame(self.canvas, padding=4)
        self._inner_id = self.canvas.create_window((0, 0), window=self.review_inner, anchor="nw")
        self.review_inner.bind("<Configure>", lambda e: self.canvas.configure(
            scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(
            self._inner_id, width=e.width))
        self.canvas.bind_all("<MouseWheel>", self._on_wheel)

    def _on_wheel(self, event) -> None:
        if self._screen == "review":
            self.canvas.yview_scroll(int(-event.delta / 120) or (-1 if event.delta > 0 else 1), "units")

    def _fill_review(self) -> None:
        for child in self.review_inner.winfo_children():
            child.destroy()
        self._kill_vars.clear()
        plan = self.session.summary()
        if plan:
            ttk.Label(self.review_inner, text=plan, style="Plan.TLabel", wraplength=900,
                      justify="left").pack(anchor="w", pady=(0, 4))
        n = 0
        for row in self.session.review():
            box = ttk.Frame(self.review_inner, padding=(0, 6))
            box.pack(fill="x", anchor="w")
            if row.error or (self.session.auto and row.flagged):
                summary, head = "left out", "-"
            else:
                n += 1
                summary = f"{row.cut_count} cut{'s' if row.cut_count != 1 else ''}, {fmt_length(row.seconds)}"
                head = f"{n}."
            role = {"hook": "   [opens]", "ending": "   [closes]"}.get(row.role or "", "")
            ttk.Label(box, text=f"{head}  {self._label_for(row.path)}     ({summary}){role}",
                      style="Head.TLabel").pack(anchor="w")
            if row.note:
                ttk.Label(box, text=f"⚠  {row.note}", style="Flag.TLabel").pack(anchor="w", padx=18)
            for why in row.notes:
                ttk.Label(box, text=f"•  {why}", style="Why.TLabel").pack(anchor="w", padx=18)
            if row.kills:
                grid = ttk.Frame(box)
                grid.pack(anchor="w", padx=18)
                ttk.Label(grid, text="Kills:").grid(row=0, column=0, sticky="w", padx=(0, 6))
                for i, (t, kept) in enumerate(row.kills):
                    var = tk.BooleanVar(master=self.root, value=kept)
                    self._kill_vars.append(var)
                    ttk.Checkbutton(grid, text=fmt_kill(t), variable=var,
                                    command=lambda p=row.path, t=t, v=var: self._kill_changed(p, t, v)
                                    ).grid(row=i // KILLS_PER_ROW, column=1 + i % KILLS_PER_ROW,
                                           sticky="w", padx=4)
            ttk.Separator(self.review_inner).pack(fill="x", pady=(2, 0))
        self._update_actions()

    def _kill_changed(self, path: Path, t: float, var: tk.BooleanVar) -> None:
        self.session.set_kill(path, t, var.get())
        self._fill_review()

    # --- bottom bar -----------------------------------------------------------------

    def _build_bottom(self) -> None:
        bar = ttk.Frame(self.root, padding=(8, 0, 8, 8))
        bar.pack(fill="x", side="bottom")

        mode = ttk.Frame(bar)
        mode.pack(fill="x")
        self.auto_var = tk.BooleanVar(master=self.root, value=self.session.auto)
        self.auto_check = ttk.Checkbutton(
            mode, text="Automatic: Climp picks the timing, order and length (recommended)",
            variable=self.auto_var, command=self._auto_toggled)
        self.auto_check.pack(side="left")

        sliders = ttk.Frame(bar)
        sliders.pack(fill="x")
        self.before_scale = self._slider(sliders, "Seconds before each kill", self.session.before,
                                         self._before_moved)
        self.after_scale = self._slider(sliders, "Seconds after", self.session.after,
                                        self._after_moved)

        actions = ttk.Frame(bar)
        actions.pack(fill="x", pady=(6, 0))
        self.back_button = ttk.Button(actions, text="< Back", command=self._show_pick)
        self.find_button = ttk.Button(actions, text="Find kills", command=self.find_kills)
        self.make_button = ttk.Button(actions, text="Make montage", command=self.make_montage)
        self.cancel_button = ttk.Button(actions, text="Cancel render", command=self.controller.cancel)
        self.back_button.pack(side="left")
        self.cancel_button.pack(side="right")
        self.make_button.pack(side="right", padx=4)
        self.find_button.pack(side="right", padx=4)
        self.progress = ttk.Progressbar(actions, length=220, mode="determinate")
        self.progress.pack(side="right", padx=8)
        self.status = ttk.Label(actions, text="")
        self.status.pack(side="left", padx=8)
        job_row = ttk.Frame(bar)
        job_row.pack(fill="x", pady=(4, 0))
        self.folder_button = ttk.Button(job_row, text="Open montages folder",
                                        command=self._open_folder)
        if self.controller.finisher is None:
            self.folder_button.configure(state="disabled")
        self.folder_button.pack(side="left")
        self.job_label = ttk.Label(job_row, text="", foreground="gray")
        self.job_label.pack(side="right")

    def _slider(self, parent, text: str, value: float, on_move) -> tk.Scale:
        frame = ttk.Frame(parent)
        frame.pack(side="left", fill="x", expand=True, padx=(0, 12))
        ttk.Label(frame, text=text).pack(anchor="w")
        scale = tk.Scale(frame, from_=0.0, to=SLIDER_MAX_S, resolution=SLIDER_STEP_S,
                         orient="horizontal", command=on_move, showvalue=True)
        scale.set(value)
        scale.pack(fill="x")
        return scale

    def _auto_toggled(self) -> None:
        self.set_auto(self.auto_var.get())

    def set_auto(self, on: bool) -> None:
        """Automatic on/off. Off: Kip's order and the sliders decide."""
        self.session.set_auto(on)
        if self.auto_var.get() != self.session.auto:
            self.auto_var.set(self.session.auto)
        state = "disabled" if self.session.auto else "normal"
        for scale in (self.before_scale, self.after_scale):
            scale.configure(state=state)
        self.order_hint.configure(
            text=("Climp orders the montage itself: strongest clip first, next-strongest "
                  "last. Untick Automatic below to use this order instead."
                  if self.session.auto else "Drag to reorder."))
        if self._screen == "review":
            self._fill_review()
        else:
            self._update_actions()

    def _before_moved(self, value) -> None:
        if self.session.set_before(float(value)):
            self._schedule_replan()

    def _after_moved(self, value) -> None:
        if self.session.set_after(float(value)):
            self._schedule_replan()

    def _schedule_replan(self) -> None:
        """Re-plan once the slider settles, not on every pixel of the drag."""
        if self._screen != "review" or self.root is None:
            return
        if self._replan_after:
            self.root.after_cancel(self._replan_after)
        self._replan_after = self.root.after(150, self._replan_now)

    def _replan_now(self) -> None:
        self._replan_after = None
        self._fill_review()

    # --- screens and actions ------------------------------------------------------

    def _show_pick(self) -> None:
        self._screen = "pick"
        self.review_frame.pack_forget()
        self.pick.pack(fill="both", expand=True)
        self.back_button.pack_forget()
        self._update_actions()

    def _show_review(self) -> None:
        self._screen = "review"
        self.pick.pack_forget()
        self.review_frame.pack(fill="both", expand=True)
        self.back_button.pack(side="left", before=self.status)
        self._fill_review()

    def _update_actions(self) -> None:
        busy = self.controller.busy
        picked = bool(self.session.order)
        self.find_button.configure(state="normal" if picked and not self._detecting else "disabled")
        if self._screen == "pick":
            self.find_button.pack(side="right", padx=4, before=self.progress)
            self.make_button.pack_forget()
            if not self._detecting:
                n = len(self.session.order)
                self.status.configure(text=f"{n} clip{'s' if n != 1 else ''} ticked"
                                      if n else "Tick the clips to use.")
        else:
            self.find_button.pack_forget()
            self.make_button.pack(side="right", padx=4, before=self.progress)
            ok = bool(self.session.plans())
            self.make_button.configure(state="normal" if ok and not busy else "disabled")
            self.status.configure(text=f"Montage length: {fmt_length(self.session.total_seconds())}")
        self.cancel_button.configure(state="normal" if busy else "disabled")

    def find_kills(self) -> None:
        if self._detecting or not self.session.order:
            return
        todo = self.session.needs_detection()
        if not todo:
            self._show_review()
            return
        self._detecting = True
        self._update_actions()
        self.progress.configure(maximum=len(todo), value=0)
        self.status.configure(text=f"Finding kills: 0/{len(todo)}")

        def progress(done: int, total: int, _path: Path) -> None:
            self.post(lambda: (self.progress.configure(value=done),
                               self.status.configure(text=f"Finding kills: {done}/{total}")))

        def work() -> None:
            found = detect_all(todo, self._detector, progress, self._stop.is_set)
            self.post(lambda: self._detected(found))

        self._spawn(work, "climp-montage-detect")

    def _detected(self, found) -> None:
        self._detecting = False
        self.session.add_found(found)
        self.progress.configure(value=0)
        self._show_review()

    def make_montage(self) -> None:
        if self.controller.busy:
            return
        try:
            self.controller.start(self.session.plans())
        except (RuntimeError, ValueError) as exc:
            self.job_label.configure(text=str(exc))
            return
        self._update_actions()

    def _show_job(self) -> None:
        job = self.controller.job
        if job is None:
            return
        if job.state in ("queued", "rendering"):
            self.progress.configure(maximum=max(1, job.total_pieces), value=job.done_pieces)
            text = (f"Rendering montage: {job.done_pieces}/{job.total_pieces} cuts  "
                    "(you can close this window)")
        elif job.state == "saving":
            text = "Saving the montage..."
        elif job.state == "done":
            text = f"Montage ready: {job.result}"
            up = getattr(job, "upload_state", None)
            if up == "uploading":
                pct = int(100 * job.upload_done / job.upload_total) if job.upload_total else 0
                text += f"   (uploading to Drive {pct}%)"
            elif up == "uploaded":
                text += "   (in Drive)"
            elif up == "failed":
                text += "   (Drive upload failed - retry from the tray)"
        elif job.state == "failed":
            text = f"Montage failed: {job.error}"
        else:
            text = "Montage cancelled."
        if self.job_label.cget("text") != text:
            self.job_label.configure(text=text)
            self._update_actions()

    def _open_folder(self) -> None:
        try:
            self.controller.reveal()
        except Exception:
            log.exception("could not open the montages folder")


def run_window(controller: MontageController, clips_root: Path, **kwargs) -> None:
    """Show the window and block until it closes. Call through controller.open_window."""
    window = MontageWindow(controller, clips_root, **kwargs)
    window.run()
    del window
    gc.collect()      # any leftover cycle is collected here, on the Tk thread
