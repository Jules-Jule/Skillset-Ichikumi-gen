import codecs
import json
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import urllib.error
import urllib.request
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
RUNNER_PATH = ROOT / "ichikumi_runner.py"
RUNS_DIR = ROOT / "runs"

MODEL_ROLES = [
    ("brief", "Brief (Tạo chủ đề)"),
    ("design", "Design (Thiết kế N slot)"),
    ("write", "Write (Viết lời kể Nhật)"),
    ("qa_alignment", "QA Alignment (Soi logic)"),
    ("qa_japanese", "QA Japanese (Soi tiếng Nhật)"),
    ("revise", "Revise (Sửa lỗi cục bộ)"),
]


class IchikumiUI:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Ichikumi Local Runner UI")
        self.root.geometry("920x740")
        self.root.minsize(780, 620)

        self.proc: subprocess.Popen | None = None
        self.log_queue: queue.Queue[str | None] = queue.Queue()
        self.cfg: dict = self._load_config_safe()

        self._build_ui()
        self._populate_from_config()
        self._refresh_runs()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(60, self._poll_log_queue)

    def _load_config_safe(self) -> dict:
        if CONFIG_PATH.exists():
            try:
                return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            except Exception as exc:
                messagebox.showwarning("Config Warning", f"Không đọc được config.json:\n{exc}")
        return {
            "api_base": "http://127.0.0.1:8129/v1",
            "api_key": "",
            "timeout_sec": 300,
            "max_repairs_per_slot": 3,
            "models": {role: "" for role, _ in MODEL_ROLES},
            "temperature": {"brief": 0.7, "design": 0.6, "write": 0.75, "qa": 0.15, "revise": 0.5},
        }

    def _build_ui(self) -> None:
        main = ttk.Frame(self.root, padding=10)
        main.pack(fill=tk.BOTH, expand=True)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(3, weight=1)

        # --- 1. Run Mode Frame ---
        mode_frame = ttk.LabelFrame(main, text="1. Đầu vào chạy Pipeline", padding=8)
        mode_frame.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        mode_frame.columnconfigure(1, weight=1)

        self.mode_var = tk.StringVar(value="source")

        ttk.Radiobutton(mode_frame, text="File nguồn (--source-file):", variable=self.mode_var, value="source", command=self._update_mode_states).grid(row=0, column=0, sticky="w", pady=2)
        self.source_var = tk.StringVar()
        self.source_entry = ttk.Entry(mode_frame, textvariable=self.source_var)
        self.source_entry.grid(row=0, column=1, sticky="ew", padx=6, pady=2)
        self.source_btn = ttk.Button(mode_frame, text="Chọn file...", command=self._browse_source)
        self.source_btn.grid(row=0, column=2, pady=2)

        ttk.Radiobutton(mode_frame, text="Chủ đề trực tiếp (--theme):", variable=self.mode_var, value="theme", command=self._update_mode_states).grid(row=1, column=0, sticky="w", pady=2)
        self.theme_var = tk.StringVar()
        self.theme_entry = ttk.Entry(mode_frame, textvariable=self.theme_var)
        self.theme_entry.grid(row=1, column=1, columnspan=2, sticky="ew", padx=(6, 0), pady=2)

        ttk.Radiobutton(mode_frame, text="Chạy tiếp (--resume):", variable=self.mode_var, value="resume", command=self._update_mode_states).grid(row=2, column=0, sticky="w", pady=2)
        resume_box = ttk.Frame(mode_frame)
        resume_box.grid(row=2, column=1, columnspan=2, sticky="ew", padx=(6, 0), pady=2)
        resume_box.columnconfigure(0, weight=1)
        self.resume_var = tk.StringVar()
        self.resume_combo = ttk.Combobox(resume_box, textvariable=self.resume_var, state="readonly")
        self.resume_combo.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.resume_refresh_btn = ttk.Button(resume_box, text="Làm mới", command=self._refresh_runs)
        self.resume_refresh_btn.grid(row=0, column=1, padx=(0, 4))
        self.resume_browse_btn = ttk.Button(resume_box, text="Thư mục...", command=self._browse_resume)
        self.resume_browse_btn.grid(row=0, column=2)

        n_row = ttk.Frame(mode_frame)
        n_row.grid(row=3, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Label(n_row, text="Số lượng bài (N):").pack(side=tk.LEFT)
        self.n_var = tk.IntVar(value=3)
        self.n_spin = ttk.Spinbox(n_row, from_=1, to=50, textvariable=self.n_var, width=6)
        self.n_spin.pack(side=tk.LEFT, padx=(6, 16))
        ttk.Label(n_row, text="(Khuyên test N=3 trước, ổn mới chạy N=25)").pack(side=tk.LEFT)

        # --- 2. API & Models Frame ---
        cfg_frame = ttk.LabelFrame(main, text="2. Cấu hình API & Model (config.json)", padding=8)
        cfg_frame.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        cfg_frame.columnconfigure(1, weight=1)
        cfg_frame.columnconfigure(3, weight=1)

        ttk.Label(cfg_frame, text="API Base:").grid(row=0, column=0, sticky="w", pady=2)
        self.api_base_var = tk.StringVar()
        ttk.Entry(cfg_frame, textvariable=self.api_base_var).grid(row=0, column=1, sticky="ew", padx=6, pady=2)

        ttk.Label(cfg_frame, text="API Token:").grid(row=0, column=2, sticky="w", pady=2)
        token_box = ttk.Frame(cfg_frame)
        token_box.grid(row=0, column=3, sticky="ew", padx=(6, 0), pady=2)
        token_box.columnconfigure(0, weight=1)
        self.api_key_var = tk.StringVar()
        self.token_entry = ttk.Entry(token_box, textvariable=self.api_key_var, show="*")
        self.token_entry.grid(row=0, column=0, sticky="ew")
        self.show_token_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(token_box, text="Hiện", variable=self.show_token_var, command=self._toggle_token).grid(row=0, column=1, padx=(4, 0))

        self.model_vars: dict[str, tk.StringVar] = {}
        self.model_combos: dict[str, ttk.Combobox] = {}
        for idx, (role_key, role_label) in enumerate(MODEL_ROLES):
            r = 1 + (idx // 2)
            c = (idx % 2) * 2
            ttk.Label(cfg_frame, text=f"{role_label}:").grid(row=r, column=c, sticky="w", pady=2, padx=(0 if c == 0 else 10, 0))
            var = tk.StringVar()
            cb = ttk.Combobox(cfg_frame, textvariable=var)
            cb.grid(row=r, column=c + 1, sticky="ew", padx=6, pady=2)
            self.model_vars[role_key] = var
            self.model_combos[role_key] = cb

        cfg_btns = ttk.Frame(cfg_frame)
        cfg_btns.grid(row=4, column=0, columnspan=4, sticky="w", pady=(6, 0))
        ttk.Button(cfg_btns, text="Tải DS Model (LU API)", command=self._fetch_models).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(cfg_btns, text="Lưu config.json", command=self._save_config).pack(side=tk.LEFT)

        # --- 3. Action Buttons ---
        act_frame = ttk.Frame(main)
        act_frame.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        self.run_btn = ttk.Button(act_frame, text="▶ Chạy Pipeline", command=self._start_run)
        self.run_btn.pack(side=tk.LEFT, padx=(0, 6))
        self.stop_btn = ttk.Button(act_frame, text="■ Dừng", command=self._stop_run, state=tk.DISABLED)
        self.stop_btn.pack(side=tk.LEFT, padx=(0, 12))
        ttk.Button(act_frame, text="Mở thư mục runs/", command=self._open_runs_folder).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(act_frame, text="Xóa Log", command=self._clear_log).pack(side=tk.LEFT)

        self.status_var = tk.StringVar(value="Sẵn sàng")
        ttk.Label(act_frame, textvariable=self.status_var).pack(side=tk.RIGHT)

        # --- 4. Live Log ---
        log_frame = ttk.LabelFrame(main, text="Tiến độ & Log trực tiếp", padding=6)
        log_frame.grid(row=3, column=0, sticky="nsew")
        log_frame.rowconfigure(0, weight=1)
        log_frame.columnconfigure(0, weight=1)

        self.log_text = scrolledtext.ScrolledText(log_frame, wrap=tk.WORD, font=("Consolas", 10), state=tk.DISABLED)
        self.log_text.grid(row=0, column=0, sticky="nsew")

        self._update_mode_states()

    def _populate_from_config(self) -> None:
        self.api_base_var.set(self.cfg.get("api_base", "http://127.0.0.1:8129/v1"))
        self.api_key_var.set(self.cfg.get("api_key", ""))
        models = self.cfg.get("models", {})
        for role_key, _ in MODEL_ROLES:
            self.model_vars[role_key].set(models.get(role_key, ""))

    def _toggle_token(self) -> None:
        self.token_entry.config(show="" if self.show_token_var.get() else "*")

    def _update_mode_states(self) -> None:
        m = self.mode_var.get()
        self.source_entry.config(state=tk.NORMAL if m == "source" else tk.DISABLED)
        self.source_btn.config(state=tk.NORMAL if m == "source" else tk.DISABLED)
        self.theme_entry.config(state=tk.NORMAL if m == "theme" else tk.DISABLED)
        self.resume_combo.config(state="readonly" if m == "resume" else tk.DISABLED)
        self.resume_refresh_btn.config(state=tk.NORMAL if m == "resume" else tk.DISABLED)
        self.resume_browse_btn.config(state=tk.NORMAL if m == "resume" else tk.DISABLED)
        self.n_spin.config(state=tk.DISABLED if m == "resume" else tk.NORMAL)

    def _browse_source(self) -> None:
        path = filedialog.askopenfilename(
            title="Chọn file kịch bản nguồn",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
        )
        if path:
            self.source_var.set(path)
            self.mode_var.set("source")
            self._update_mode_states()

    def _browse_resume(self) -> None:
        init_dir = str(RUNS_DIR) if RUNS_DIR.exists() else str(ROOT)
        path = filedialog.askdirectory(title="Chọn thư mục run cần chạy tiếp", initialdir=init_dir)
        if path:
            self.resume_var.set(path)
            self.mode_var.set("resume")
            self._update_mode_states()

    def _refresh_runs(self) -> None:
        if not RUNS_DIR.exists():
            self.resume_combo["values"] = []
            return
        dirs = sorted([d.name for d in RUNS_DIR.iterdir() if d.is_dir()], reverse=True)
        vals = [f"runs/{d}" for d in dirs]
        self.resume_combo["values"] = vals
        if vals and not self.resume_var.get():
            self.resume_var.set(vals[0])

    def _save_config(self, silent: bool = False) -> bool:
        self.cfg["api_base"] = self.api_base_var.get().strip()
        self.cfg["api_key"] = self.api_key_var.get().strip()
        self.cfg.setdefault("models", {})
        for role_key, _ in MODEL_ROLES:
            self.cfg["models"][role_key] = self.model_vars[role_key].get().strip()
        try:
            CONFIG_PATH.write_text(json.dumps(self.cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            if not silent:
                self._append_log("[UI] Đã lưu config.json.\n")
            return True
        except Exception as exc:
            messagebox.showerror("Lỗi lưu config", str(exc))
            return False

    def _fetch_models(self) -> None:
        base = self.api_base_var.get().strip().rstrip("/")
        key = self.api_key_var.get().strip()
        if not base:
            messagebox.showerror("Thiếu API Base", "Vui lòng nhập API Base.")
            return
        self.status_var.set("Đang tải danh sách model...")
        self.root.update_idletasks()
        try:
            req = urllib.request.Request(
                base + "/models",
                headers={"Authorization": f"Bearer {key}"},
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            ids = sorted([item["id"] for item in data.get("data", []) if "id" in item])
            for cb in self.model_combos.values():
                cb["values"] = ids
            self._append_log(f"[UI] Đã tải {len(ids)} model từ {base}/models.\n")
            self.status_var.set(f"Đã tải {len(ids)} model")
        except urllib.error.HTTPError as exc:
            self.status_var.set("Lỗi API")
            messagebox.showerror("Lỗi HTTP", f"HTTP {exc.code}: {exc.reason}\nKiểm tra lại Token hoặc Local API trong LU.")
        except Exception as exc:
            self.status_var.set("Lỗi kết nối")
            messagebox.showerror("Lỗi kết nối", str(exc))

    def _start_run(self) -> None:
        if self.proc is not None:
            return
        if not RUNNER_PATH.exists():
            messagebox.showerror("Thiếu file", f"Không tìm thấy {RUNNER_PATH}")
            return
        if not self._save_config(silent=True):
            return

        mode = self.mode_var.get()
        cmd = [sys.executable, "-u", str(RUNNER_PATH)]

        if mode == "source":
            src = self.source_var.get().strip()
            if not src or not Path(src).exists():
                messagebox.showerror("Thiếu file nguồn", "Vui lòng chọn file .txt hợp lệ.")
                return
            cmd.extend(["--source-file", src, "--n", str(self.n_var.get())])
        elif mode == "theme":
            thm = self.theme_var.get().strip()
            if not thm:
                messagebox.showerror("Thiếu chủ đề", "Vui lòng nhập chủ đề (--theme).")
                return
            cmd.extend(["--theme", thm, "--n", str(self.n_var.get())])
        else:
            res_dir = self.resume_var.get().strip()
            if not res_dir:
                messagebox.showerror("Thiếu thư mục", "Vui lòng chọn thư mục run để tiếp tục.")
                return
            cmd.extend(["--resume", res_dir])

        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

        self._append_log(f"\n=== START: {' '.join(cmd)} ===\n")
        self.run_btn.config(state=tk.DISABLED)
        self.stop_btn.config(state=tk.NORMAL)
        self.status_var.set("Đang chạy...")

        try:
            self.proc = subprocess.Popen(
                cmd,
                cwd=str(ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
                env=env,
            )
        except Exception as exc:
            self.proc = None
            self.run_btn.config(state=tk.NORMAL)
            self.stop_btn.config(state=tk.DISABLED)
            self.status_var.set("Lỗi khởi chạy")
            messagebox.showerror("Lỗi", str(exc))
            return

        threading.Thread(target=self._reader_thread, args=(self.proc,), daemon=True).start()

    def _reader_thread(self, proc: subprocess.Popen) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        try:
            fd = proc.stdout.fileno()
            while True:
                chunk = os.read(fd, 256)
                if not chunk:
                    break
                text = decoder.decode(chunk, final=False)
                if text:
                    self.log_queue.put(text)
            tail = decoder.decode(b"", final=True)
            if tail:
                self.log_queue.put(tail)
            rc = proc.wait()
            self.log_queue.put(f"\n=== DONE (exit code: {rc}) ===\n")
        except Exception as exc:
            self.log_queue.put(f"\n[UI Reader Error] {exc}\n")
        finally:
            self.log_queue.put(None)

    def _poll_log_queue(self) -> None:
        while True:
            try:
                item = self.log_queue.get_nowait()
            except queue.Empty:
                break
            if item is None:
                self.proc = None
                self.run_btn.config(state=tk.NORMAL)
                self.stop_btn.config(state=tk.DISABLED)
                self.status_var.set("Hoàn tất / Đã dừng")
                self._refresh_runs()
            else:
                self._append_log(item)
        self.root.after(60, self._poll_log_queue)

    def _stop_run(self) -> None:
        if self.proc is not None:
            self._append_log("\n[UI] Đang dừng tiến trình...\n")
            try:
                self.proc.terminate()
            except Exception:
                pass

    def _append_log(self, text: str) -> None:
        self.log_text.config(state=tk.NORMAL)
        self.log_text.insert(tk.END, text)
        self.log_text.see(tk.END)
        self.log_text.config(state=tk.DISABLED)

    def _clear_log(self) -> None:
        self.log_text.config(state=tk.NORMAL)
        self.log_text.delete("1.0", tk.END)
        self.log_text.config(state=tk.DISABLED)

    def _open_runs_folder(self) -> None:
        target = RUNS_DIR if RUNS_DIR.exists() else ROOT
        os.startfile(str(target))

    def _on_close(self) -> None:
        if self.proc is not None:
            if not messagebox.askyesno("Đang chạy", "Pipeline vẫn đang chạy. Bạn muốn dừng và thoát không?"):
                return
            try:
                self.proc.terminate()
            except Exception:
                pass
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    IchikumiUI(root)
    root.mainloop()