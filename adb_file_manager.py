"""Dual-pane file manager (PC <-> Android) for ADB Tools.

Left pane: local PC filesystem.
Right pane: Android device (via adb), using the first connected device.

Only standard library modules are used (tkinter/ttk, subprocess, threading...).
"""

import os
import posixpath
import shutil
import stat as stat_module
import string
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

ANDROID_HOME = "/sdcard"

# Root/system locations that must never be removed from the Android device.
PROTECTED_ANDROID_PATHS = {
    "/", "/system", "/vendor", "/product", "/odm", "/data", "/cache", "/etc",
    "/proc", "/sys", "/dev", "/mnt", "/sdcard", "/storage", "/storage/emulated",
    "/storage/emulated/0", "/metadata", "/apex", "/linkerconfig", "/bin",
}


class JobCancelled(Exception):
    """Raised inside a worker when the user cancels the running operation."""


class JobError(Exception):
    """Raised inside a worker for expected, user-facing errors."""


# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------

def human_size(size):
    try:
        value = float(size)
    except (TypeError, ValueError):
        return ""
    if value < 0:
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return ""


def android_quote(path):
    """Quote a path for the Android (POSIX) shell using single quotes."""
    return "'" + str(path).replace("'", "'\"'\"'") + "'"


def normalize_android_path(path):
    path = (path or "").strip()
    if not path:
        return ANDROID_HOME
    if not path.startswith("/"):
        path = "/" + path
    normalized = posixpath.normpath(path)
    if normalized.startswith("//"):
        normalized = "/" + normalized.lstrip("/")
    return normalized or "/"


def android_join(base, name):
    if not base or base == "/":
        return "/" + name.lstrip("/")
    return base.rstrip("/") + "/" + name.lstrip("/")


def android_parent(path):
    normalized = normalize_android_path(path)
    return posixpath.dirname(normalized) or "/"


def android_basename(path):
    cleaned = str(path).rstrip("/")
    return posixpath.basename(cleaned) or "/"


def is_pc_root(path):
    try:
        absolute = os.path.abspath(path)
    except (OSError, ValueError):
        return True
    return not absolute or os.path.dirname(absolute) == absolute


def rmtree_onerror(func, path, exc_info):
    """Make read-only files writable on Windows and retry once."""
    try:
        os.chmod(path, stat_module.S_IWRITE)
        func(path)
    except Exception:
        raise


# ----------------------------------------------------------------------------
# Backends
# ----------------------------------------------------------------------------

class LocalBackend:
    """Filesystem access for the PC pane."""

    def __init__(self, app):
        self.app = app

    def home(self):
        return os.path.expanduser("~")

    def parent(self, path):
        return os.path.dirname(path)

    def drives(self):
        if os.name != "nt":
            return ["/"]
        found = []
        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            if os.path.exists(root):
                found.append(root)
        return found

    def list_dir(self, path):
        entries = []
        try:
            with os.scandir(path) as iterator:
                for entry in iterator:
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    is_link = entry.is_symlink()
                    if hasattr(entry, "is_junction"):
                        try:
                            is_link = is_link or entry.is_junction()
                        except OSError:
                            pass
                    try:
                        is_dir = entry.is_dir(follow_symlinks=True)
                    except OSError:
                        is_dir = False
                    hidden = entry.name.startswith(".")
                    if os.name == "nt":
                        attrs = getattr(st, "st_file_attributes", 0)
                        if attrs & getattr(stat_module, "FILE_ATTRIBUTE_HIDDEN", 0):
                            hidden = True
                    entries.append({
                        "name": entry.name,
                        "path": entry.path,
                        "is_dir": is_dir,
                        "is_link": is_link,
                        "hidden": hidden,
                        "size": None if is_dir else st.st_size,
                        "mtime": st.st_mtime,
                    })
            return entries, None
        except PermissionError:
            return None, "Permiso denegado"
        except FileNotFoundError:
            return None, "La ruta no existe"
        except NotADirectoryError:
            return None, "No es una carpeta"
        except OSError as exc:
            return None, str(exc)


class AndroidBackend:
    """ADB access for the Android pane (first connected device)."""

    def __init__(self, manager):
        self.manager = manager
        self.app = manager.app

    # -- low level ---------------------------------------------------------

    def serial(self):
        return getattr(self.app, "adb_serial", "") or ""

    def connected(self):
        return bool(self.serial())

    def _run(self, args, timeout=60):
        cmd = ["adb"]
        serial = self.serial()
        if serial:
            cmd += ["-s", serial]
        cmd += list(args)
        try:
            res = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                startupinfo=self.app.get_startupinfo(),
                creationflags=self.app.get_creationflags(),
            )
        except FileNotFoundError:
            return 1, "", "adb no está instalado o no está en el PATH"
        except subprocess.TimeoutExpired:
            return 1, "", "Tiempo de espera agotado al ejecutar adb"
        except OSError as exc:
            return 1, "", str(exc)
        return res.returncode, res.stdout, res.stderr

    def shell(self, command, timeout=60):
        return self._run(["shell", command], timeout=timeout)

    # -- queries -----------------------------------------------------------

    def exists(self, path):
        quoted = android_quote(path)
        rc, _out, _err = self.shell(f"[ -e {quoted} ] || [ -L {quoted} ]", timeout=15)
        return rc == 0

    def is_dir(self, path):
        rc, _out, _err = self.shell(f"[ -d {android_quote(path)} ]", timeout=15)
        return rc == 0

    def home(self):
        return ANDROID_HOME

    def parent(self, path):
        return android_parent(path)

    def list_dir(self, path):
        if not self.connected():
            return None, "Sin dispositivo conectado"
        quoted = android_quote(path)
        # Single shell invocation: robust against spaces and unusual names.
        cmd = (
            f"cd {quoted} 2>/dev/null || exit 3; "
            "for f in * .*; do "
            "case \"$f\" in .|..) continue;; esac; "
            "{ [ -e \"$f\" ] || [ -L \"$f\" ]; } || continue; "
            "if [ -d \"$f\" ]; then t=d; sz=0; "
            "else t=f; sz=$(stat -c %s \"$f\" 2>/dev/null || echo 0); fi; "
            "printf '%s\\t%s\\t%s\\n' \"$t\" \"$sz\" \"$f\"; "
            "done"
        )
        rc, out, err = self.shell(cmd, timeout=30)
        if rc == 3:
            return None, "La ruta no existe o no es accesible"
        if rc != 0 and not out.strip():
            message = (err or out or "").strip()
            low = message.lower()
            if "no devices" in low or "not found" in low or "offline" in low:
                return None, "Sin dispositivo conectado"
            if "permission denied" in low:
                return None, "Permiso denegado"
            return None, message or f"Error de adb (código {rc})"
        entries = []
        for line in out.splitlines():
            if "\t" not in line:
                continue
            parts = line.split("\t", 2)
            if len(parts) != 3:
                continue
            kind, size_text, name = parts
            if name in (".", ".."):
                continue
            try:
                size = int(size_text)
            except ValueError:
                size = 0
            is_dir = kind == "d"
            entries.append({
                "name": name,
                "path": android_join(path, name),
                "is_dir": is_dir,
                "is_link": False,
                "hidden": name.startswith("."),
                "size": None if is_dir else size,
                "mtime": None,
            })
        return entries, None


# ----------------------------------------------------------------------------
# File pane widget
# ----------------------------------------------------------------------------

class FilePane(tk.Frame):
    """One explorer panel (used for both the PC and the Android side)."""

    def __init__(self, manager, parent, side, backend, title, icon):
        colors = manager.colors
        super().__init__(
            parent,
            bg=colors["bg_panel"],
            highlightbackground=colors["border"],
            highlightthickness=1,
        )
        self.manager = manager
        self.side = side
        self.backend = backend
        self.current_path = None
        self.entries = []
        self.visible_entries = []
        self._token = 0
        self._sort = ("name", False)
        self.path_var = tk.StringVar(
            value=ANDROID_HOME if side == "android" else ""
        )
        self.drive_var = None
        self.drives = []
        self._build(title, icon)

    # -- UI construction ---------------------------------------------------

    def _build(self, title, icon):
        colors = self.manager.colors
        make_button = self.manager._make_button

        title_row = tk.Frame(self, bg=colors["bg_panel"])
        title_row.pack(fill=tk.X, padx=8, pady=(8, 4))
        tk.Label(
            title_row,
            text=f"{icon} {title}",
            bg=colors["bg_panel"],
            fg=colors["text_light"],
            font=("Segoe UI", 10, "bold"),
        ).pack(side=tk.LEFT)
        if self.side == "android":
            tk.Label(
                title_row,
                text="adb",
                bg=colors["bg_panel"],
                fg=colors["text_muted"],
                font=("Segoe UI", 8),
            ).pack(side=tk.RIGHT)
        else:
            self.drives = self.backend.drives()
            self.drive_var = tk.StringVar()
            self.cmb_drive = ttk.Combobox(
                title_row,
                textvariable=self.drive_var,
                values=self.drives,
                state="readonly",
                width=6,
                style="FM.TCombobox",
                font=("Segoe UI", 9),
            )
            self.cmb_drive.pack(side=tk.RIGHT)
            self.cmb_drive.bind("<<ComboboxSelected>>", self._on_drive_selected)

        nav = tk.Frame(self, bg=colors["bg_panel"])
        nav.pack(fill=tk.X, padx=8, pady=(0, 6))
        make_button(nav, "↑", self.go_up, padx=7, pady=3).pack(side=tk.LEFT, padx=(0, 3))
        make_button(nav, "🏠", self.go_home, padx=7, pady=3).pack(side=tk.LEFT, padx=(0, 3))

        self.entry_path = tk.Entry(
            nav,
            textvariable=self.path_var,
            bg=colors["bg_input"],
            fg=colors["text_light"],
            insertbackground="white",
            relief="flat",
            font=("Consolas", 10),
            highlightthickness=1,
            highlightbackground=colors["border"],
            highlightcolor=colors["accent"],
        )
        self.entry_path.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=4, padx=3)
        self.entry_path.bind("<Return>", self._on_path_enter)
        self.entry_path.bind("<Escape>", self._on_path_escape)
        make_button(nav, "⟳", self.refresh, padx=7, pady=3).pack(side=tk.LEFT, padx=(3, 0))

        tree_wrap = tk.Frame(self, bg=colors["bg_panel"])
        tree_wrap.pack(fill=tk.BOTH, expand=True, padx=8)
        self.tree = ttk.Treeview(
            tree_wrap,
            style="FM.Treeview",
            columns=("size", "modified"),
            show="tree headings",
            selectmode="extended",
        )
        self.tree.heading("#0", text="Nombre", anchor="w", command=lambda: self._on_heading("#0"))
        self.tree.heading("size", text="Tamaño", anchor="e", command=lambda: self._on_heading("size"))
        self.tree.heading("modified", text="Modificado", anchor="w", command=lambda: self._on_heading("modified"))
        self.tree.column("#0", width=260, minwidth=140, stretch=True, anchor="w")
        self.tree.column("size", width=85, minwidth=65, stretch=False, anchor="e")
        self.tree.column("modified", width=125, minwidth=100, stretch=False, anchor="w")
        scroll = tk.Scrollbar(
            tree_wrap,
            orient="vertical",
            command=self.tree.yview,
            bg=colors["bg_card"],
            troughcolor=colors["bg_input"],
            activebackground=colors["border"],
            relief="flat",
            bd=0,
            highlightthickness=0,
            width=12,
        )
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self.lbl_status = tk.Label(
            self,
            text="",
            bg=colors["bg_panel"],
            fg=colors["text_muted"],
            font=("Segoe UI", 8),
            anchor="w",
        )
        self.lbl_status.pack(fill=tk.X, padx=8, pady=(4, 6))

        self._menu = tk.Menu(
            self.tree,
            tearoff=0,
            bg=colors["bg_card"],
            fg=colors["text_light"],
            activebackground=colors["accent"],
            activeforeground="#ffffff",
            bd=0,
            font=("Segoe UI", 9),
        )

        tree = self.tree
        tree.bind("<Double-1>", self.open_selected)
        tree.bind("<Return>", self.open_selected)
        tree.bind("<BackSpace>", lambda _e: self.go_up())
        tree.bind("<Delete>", lambda _e: self.manager.delete_selected(self))
        tree.bind("<Control-c>", lambda _e: self.manager.copy_selection(self, False))
        tree.bind("<Control-x>", lambda _e: self.manager.copy_selection(self, True))
        tree.bind("<Control-v>", lambda _e: self.manager.paste_clipboard(self))
        tree.bind("<<TreeviewSelect>>", self._on_select)
        tree.bind("<Button-3>", self._show_menu)
        tree.bind("<Button-1>", lambda _e: self.manager.set_active(self), add="+")
        tree.bind("<FocusIn>", lambda _e: self.manager.set_active(self), add="+")

    # -- navigation --------------------------------------------------------

    def _on_path_enter(self, _event=None):
        self.navigate()
        return "break"

    def _on_path_escape(self, _event=None):
        if self.current_path:
            self.path_var.set(self.current_path)
        return "break"

    def _on_drive_selected(self, _event=None):
        if self.drive_var:
            self.navigate(self.drive_var.get())

    def navigate(self, path=None):
        if path is None:
            path = self.path_var.get().strip()
        if self.side == "pc":
            raw = path or self.backend.home()
            expanded = os.path.expandvars(os.path.expanduser(raw))
            target = os.path.abspath(expanded)
            if not os.path.isdir(target):
                self._set_status(f"⚠ La carpeta no existe: {target}", error=True)
                if self.current_path:
                    self.path_var.set(self.current_path)
                return
            self.load(target)
        else:
            if not self.manager.connected():
                self.show_unavailable("Sin dispositivo conectado")
                return
            self.load(normalize_android_path(path))

    def go_up(self):
        if self.current_path:
            parent = self.backend.parent(self.current_path)
            if self.side == "android" or parent != self.current_path:
                self.navigate(parent)

    def go_home(self):
        self.navigate(self.backend.home())

    def load(self, path, select_names=None):
        if self.side == "android" and not self.manager.connected():
            self.show_unavailable("Sin dispositivo conectado")
            return
        self._token += 1
        token = self._token
        self._set_status("Cargando...", muted=True)

        def task():
            entries, error = self.backend.list_dir(path)
            self.manager._ui(lambda: self._apply(token, path, select_names, entries, error))

        threading.Thread(target=task, daemon=True).start()

    def refresh(self, select_names=None):
        if self.side == "android" and not self.manager.connected():
            self.show_unavailable("Sin dispositivo conectado")
            return
        if self.current_path:
            self.load(self.current_path, select_names)
        else:
            self.load(self.backend.home(), select_names)

    def _apply(self, token, path, select_names, entries, error):
        if self.manager._destroyed or token != self._token:
            return
        if error is not None:
            self._set_status(f"⚠ {error}", error=True)
            if self.current_path:
                self.path_var.set(self.current_path)
            elif self.side == "android":
                self.path_var.set(ANDROID_HOME)
            return
        self.current_path = path
        self.path_var.set(path)
        if self.side == "pc" and self.drive_var is not None:
            drive = os.path.splitdrive(path)[0]
            if drive:
                if os.name == "nt":
                    drive = drive + "\\"
                if drive in self.drives:
                    self.drive_var.set(drive)
        self._populate(entries or [], select_names)

    def show_unavailable(self, message):
        self._token += 1
        self.current_path = None
        self.entries = []
        self.visible_entries = []
        self.tree.delete(*self.tree.get_children())
        self.path_var.set(ANDROID_HOME)
        self._set_status(message, muted=True)

    # -- listing -----------------------------------------------------------

    def _populate(self, entries, select_names=None):
        self.entries = list(entries)
        show_hidden = self.manager.show_hidden_var.get()
        key_name, reverse = self._sort

        def sort_key(entry):
            if key_name == "size":
                return (entry.get("size") is None, entry.get("size") or 0, entry["name"].casefold())
            if key_name == "modified":
                return (entry.get("mtime") is None, entry.get("mtime") or 0, entry["name"].casefold())
            return (entry["name"].casefold(),)

        visible = [e for e in self.entries if show_hidden or not e.get("hidden")]
        dirs = sorted([e for e in visible if e["is_dir"]], key=sort_key, reverse=reverse)
        files = sorted([e for e in visible if not e["is_dir"]], key=sort_key, reverse=reverse)
        self.visible_entries = dirs + files

        tree = self.tree
        tree.delete(*tree.get_children())
        for index, entry in enumerate(self.visible_entries):
            if entry["is_dir"]:
                icon = "📁"
            elif entry.get("is_link"):
                icon = "🔗"
            else:
                icon = "📄"
            size = "" if entry["is_dir"] else human_size(entry.get("size"))
            mtime = ""
            if entry.get("mtime"):
                mtime = time.strftime("%Y-%m-%d %H:%M", time.localtime(entry["mtime"]))
            tree.insert(
                "",
                tk.END,
                iid=str(index),
                text=f" {icon} {entry['name']}",
                values=(size, mtime),
            )
        if select_names:
            wanted = set(select_names)
            for index, entry in enumerate(self.visible_entries):
                if entry["name"] in wanted:
                    iid = str(index)
                    tree.selection_add(iid)
                    tree.see(iid)
        self._update_count()

    def _on_heading(self, column):
        key = "name" if column == "#0" else column
        if self._sort[0] == key:
            self._sort = (key, not self._sort[1])
        else:
            self._sort = (key, False)
        self._populate(self.entries, self._selected_names())

    def toggle_hidden(self):
        self._populate(self.entries, self._selected_names())

    # -- selection / status ------------------------------------------------

    def get_selected_entries(self):
        selected = []
        for iid in self.tree.selection():
            try:
                index = int(iid)
            except ValueError:
                continue
            if 0 <= index < len(self.visible_entries):
                selected.append(self.visible_entries[index])
        return selected

    def _selected_names(self):
        return [entry["name"] for entry in self.get_selected_entries()]

    def _on_select(self, _event=None):
        self._update_count()

    def _on_status_message(self, text, error=False, muted=False):
        colors = self.manager.colors
        if error:
            color = colors["term_red"]
        elif muted:
            color = colors["text_muted"]
        else:
            color = colors["text"]
        self.lbl_status.config(text=text, fg=color)

    def _set_status(self, text, error=False, muted=False):
        self._on_status_message(text, error=error, muted=muted)

    def _update_count(self):
        total = len(self.visible_entries)
        selected = len(self.tree.selection())
        text = f"{total} elemento{'s' if total != 1 else ''}"
        if selected:
            text += f" · {selected} seleccionado{'s' if selected != 1 else ''}"
        self._set_status(text, muted=True)

    # -- actions -----------------------------------------------------------

    def open_selected(self, _event=None):
        entries = self.get_selected_entries()
        if entries and entries[0]["is_dir"]:
            self.navigate(entries[0]["path"])
        return "break"

    def _show_menu(self, event):
        colors = self.manager.colors
        tree = self.tree
        tree.focus_set()
        row = tree.identify_row(event.y)
        if row:
            if row not in tree.selection():
                tree.selection_set(row)
            tree.focus(row)
        self.manager.set_active(self)
        menu = self._menu
        menu.delete(0, tk.END)
        busy = self.manager.busy
        has_selection = bool(tree.selection())
        entries = self.get_selected_entries()
        other = "android" if self.side == "pc" else "pc"
        other_label = "Android" if other == "android" else "PC"

        def add(label, command, state=tk.NORMAL):
            menu.add_command(label=label, command=command, state=state)

        if entries and entries[0]["is_dir"]:
            add("📂 Abrir", self.open_selected, tk.DISABLED if busy else tk.NORMAL)
            menu.add_separator()

        state_sel = tk.NORMAL if (has_selection and not busy) else tk.DISABLED
        add(f"→ Copiar a {other_label}", lambda: self.manager.transfer(self.side, other, False), state_sel)
        add(f"→ Mover a {other_label}", lambda: self.manager.transfer(self.side, other, True), state_sel)
        menu.add_separator()
        add("Copiar (Ctrl+C)", lambda: self.manager.copy_selection(self, False), state_sel)
        add("Cortar (Ctrl+X)", lambda: self.manager.copy_selection(self, True), state_sel)
        paste_state = tk.NORMAL if (self.manager.clipboard_data and not busy) else tk.DISABLED
        add("Pegar aquí (Ctrl+V)", lambda: self.manager.paste_clipboard(self), paste_state)
        menu.add_separator()
        add("Nueva carpeta", lambda: self.manager.new_folder(self), tk.DISABLED if busy else tk.NORMAL)
        add("Eliminar (Supr)", lambda: self.manager.delete_selected(self), state_sel)
        menu.add_separator()
        add("Actualizar (F5)", self.refresh)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()


# ----------------------------------------------------------------------------
# Main window
# ----------------------------------------------------------------------------

class DualFileManagerWindow:
    """Toplevel window with two explorer panes (PC on the left, Android on the right)."""

    def __init__(self, app):
        self.app = app
        self.colors = app.colors
        self.win = tk.Toplevel(app.root)
        self.win.title("Explorador de archivos — PC ⇄ Android")
        self.win.geometry("1280x760")
        self.win.minsize(940, 520)
        self.win.configure(bg=self.colors["bg_main"])
        self._set_window_icon()

        self.busy = False
        self._destroyed = False
        self._close_when_done = False
        self._cancel_event = threading.Event()
        self._current_proc = None
        self._clear_clipboard_on_success = False
        self.clipboard_data = None

        self._device_connected = self.connected()
        self._serial = self._get_serial()
        self._action_buttons = []

        self.pc_backend = LocalBackend(app)
        self.android_backend = AndroidBackend(self)

        self.show_hidden_var = tk.BooleanVar(value=False)

        self._build_style()
        self._build_ui()
        self._update_device_label()

        self.pc_pane.navigate(self.pc_backend.home())
        self._refresh_android()
        self.set_active(self.pc_pane)

        self.win.protocol("WM_DELETE_WINDOW", self._on_close)
        self.win.bind("<F5>", lambda _e: self.refresh_all())

    def _set_window_icon(self):
        try:
            base_path = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
            icon_path = os.path.join(base_path, "app_icon.ico")
            if os.path.exists(icon_path):
                self.win.iconbitmap(icon_path)
        except Exception:
            pass

    # -- styles ------------------------------------------------------------

    def _build_style(self):
        c = self.colors
        style = ttk.Style(self.win)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "FM.Treeview",
            background=c["bg_card"],
            fieldbackground=c["bg_card"],
            foreground=c["text"],
            borderwidth=0,
            relief="flat",
            rowheight=26,
            font=("Segoe UI", 9),
        )
        style.map(
            "FM.Treeview",
            background=[("selected", c["accent"])],
            foreground=[("selected", "#ffffff")],
        )
        style.configure(
            "FM.Treeview.Heading",
            background=c["bg_panel"],
            foreground=c["text_muted"],
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padding=(6, 4),
        )
        style.map(
            "FM.Treeview.Heading",
            background=[("active", c["border"])],
            foreground=[("active", c["text_light"])],
        )
        style.configure(
            "FM.Horizontal.TProgressbar",
            troughcolor=c["bg_input"],
            background=c["accent"],
            bordercolor=c["bg_input"],
            lightcolor=c["accent"],
            darkcolor=c["accent"],
        )
        style.configure(
            "FM.TCombobox",
            fieldbackground=c["bg_input"],
            background=c["bg_card"],
            foreground=c["text_light"],
            arrowcolor=c["text_light"],
            bordercolor=c["border"],
            lightcolor=c["bg_card"],
            darkcolor=c["bg_card"],
            padding=3,
        )
        style.map(
            "FM.TCombobox",
            fieldbackground=[("readonly", c["bg_input"])],
            foreground=[("readonly", c["text_light"])],
            selectbackground=[("readonly", c["bg_input"])],
            selectforeground=[("readonly", c["text_light"])],
            background=[("active", c["border"])],
        )
        try:
            self.win.option_add("*TCombobox*Listbox.background", c["bg_card"])
            self.win.option_add("*TCombobox*Listbox.foreground", c["text_light"])
            self.win.option_add("*TCombobox*Listbox.selectBackground", c["accent"])
        except tk.TclError:
            pass
        try:
            style.configure("TPanedwindow", background=c["bg_main"])
        except tk.TclError:
            pass

    def _make_button(self, parent, text, command, bg=None, hover=None, padx=10, pady=5):
        c = self.colors
        default_bg = bg or c["bg_card"]
        hover_bg = hover or c["border"]
        btn = tk.Button(
            parent,
            text=text,
            command=command,
            bg=default_bg,
            fg=c["text_light"],
            activebackground=hover_bg,
            activeforeground=c["text_light"],
            disabledforeground=c["text_muted"],
            relief="flat",
            bd=0,
            cursor="hand2",
            font=("Segoe UI", 9, "bold"),
            padx=padx,
            pady=pady,
        )
        btn._default_bg = default_bg
        btn._hover_bg = hover_bg

        def on_enter(_event):
            if btn.cget("state") != "disabled":
                btn.config(bg=hover_bg)

        def on_leave(_event):
            btn.config(bg=default_bg)

        btn.bind("<Enter>", on_enter)
        btn.bind("<Leave>", on_leave)
        return btn

    # -- UI ----------------------------------------------------------------

    def _build_ui(self):
        c = self.colors

        toolbar = tk.Frame(
            self.win,
            bg=c["bg_panel"],
            highlightbackground=c["border"],
            highlightthickness=1,
        )
        toolbar.pack(fill=tk.X, padx=10, pady=(10, 6))

        self.lbl_device = tk.Label(
            toolbar,
            text="",
            bg=c["bg_panel"],
            fg=c["text"],
            font=("Segoe UI", 9, "bold"),
        )
        self.lbl_device.pack(side=tk.LEFT, padx=10, pady=8)

        tk.Checkbutton(
            toolbar,
            text="Mostrar ocultos",
            variable=self.show_hidden_var,
            command=self._on_toggle_hidden,
            bg=c["bg_panel"],
            fg=c["text"],
            activebackground=c["bg_panel"],
            activeforeground=c["text_light"],
            selectcolor=c["bg_card"],
            highlightthickness=0,
            bd=0,
            font=("Segoe UI", 9),
        ).pack(side=tk.LEFT, padx=8)

        buttons = tk.Frame(toolbar, bg=c["bg_panel"])
        buttons.pack(side=tk.RIGHT, padx=8, pady=5)

        def add_action(text, command, bg=None, hover=None):
            btn = self._make_button(buttons, text, command, bg=bg, hover=hover, padx=9, pady=4)
            btn.pack(side=tk.LEFT, padx=2)
            self._action_buttons.append(btn)
            return btn

        accent = c["accent"]
        accent_hover = c["accent_hover"]
        add_action("Copiar →", lambda: self.transfer("pc", "android", False), accent, accent_hover)
        add_action("← Copiar", lambda: self.transfer("android", "pc", False), accent, accent_hover)
        add_action("Mover →", lambda: self.transfer("pc", "android", True), accent, accent_hover)
        add_action("← Mover", lambda: self.transfer("android", "pc", True), accent, accent_hover)

        sep = tk.Frame(buttons, width=1, bg=c["border"])
        sep.pack(side=tk.LEFT, fill=tk.Y, padx=6, pady=2)

        add_action("Nueva carpeta", lambda: self.new_folder(self.active_pane_or_default()))
        add_action("Eliminar", lambda: self.delete_selected(self.active_pane_or_default()))
        add_action("Refrescar", self.refresh_all)

        self.paned = ttk.PanedWindow(self.win, orient=tk.HORIZONTAL)
        self.paned.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 6))

        self.pc_pane = FilePane(self, self.paned, "pc", self.pc_backend, "PC (Local)", "💻")
        self.android_pane = FilePane(self, self.paned, "android", self.android_backend, "Android", "📱")
        self.paned.add(self.pc_pane, weight=1)
        self.paned.add(self.android_pane, weight=1)
        self.active_pane = self.pc_pane

        status_bar = tk.Frame(
            self.win,
            bg=c["bg_panel"],
            highlightbackground=c["border"],
            highlightthickness=1,
        )
        status_bar.pack(fill=tk.X, padx=10, pady=(0, 10))

        self.lbl_status = tk.Label(
            status_bar,
            text="Listo",
            bg=c["bg_panel"],
            fg=c["text"],
            font=("Segoe UI", 9),
            anchor="w",
        )
        self.lbl_status.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=10, pady=6)

        self.progress = ttk.Progressbar(
            status_bar,
            style="FM.Horizontal.TProgressbar",
            mode="indeterminate",
            length=130,
        )
        self.btn_cancel = self._make_button(
            status_bar,
            "Cancelar",
            self._request_cancel,
            bg="#b07d0b",
            hover="#d49a11",
            padx=10,
            pady=3,
        )

        self.win.update_idletasks()
        try:
            width = max(self.win.winfo_width(), 900)
            self.paned.sashpos(0, width // 2)
        except tk.TclError:
            pass

    # -- device state ------------------------------------------------------

    def _get_serial(self):
        return getattr(self.app, "adb_serial", "") or ""

    def connected(self):
        return bool(self._get_serial())

    def _update_device_label(self):
        if self.connected():
            serial = self._get_serial()
            self.lbl_device.config(
                text=f"📱 Android conectado: {serial}",
                fg=self.colors["term_green"],
            )
        else:
            self.lbl_device.config(
                text="🔌 Sin dispositivo Android conectado",
                fg=self.colors["text_muted"],
            )

    def _refresh_android(self):
        if self._destroyed:
            return
        if not self.connected():
            self.android_pane.show_unavailable("Sin dispositivo conectado")
            return
        self.android_pane.refresh()

    def on_device_changed(self, connected, serial=""):
        """Called by the main app poller when the ADB device state changes."""
        if self._destroyed:
            return
        if connected == self._device_connected and serial == self._serial:
            return
        self._device_connected = connected
        self._serial = serial
        self._update_device_label()
        if connected:
            self._refresh_android()
        else:
            self.android_pane.show_unavailable("Sin dispositivo conectado")
            if not self.busy:
                self._set_status("Dispositivo Android desconectado", muted=True)

    # -- UI helpers --------------------------------------------------------

    def _ui(self, callback):
        if self._destroyed:
            return
        try:
            self.win.after(0, callback)
        except (tk.TclError, RuntimeError):
            pass

    def _set_status(self, text, error=False, muted=False):
        if self._destroyed:
            return
        colors = self.colors
        if error:
            color = colors["term_red"]
        elif muted:
            color = colors["text_muted"]
        else:
            color = colors["text"]
        self.lbl_status.config(text=text, fg=color)

    def set_active(self, pane):
        if self._destroyed:
            return
        self.active_pane = pane
        for candidate in (self.pc_pane, self.android_pane):
            color = self.colors["accent"] if candidate is pane else self.colors["border"]
            try:
                candidate.configure(highlightbackground=color)
            except tk.TclError:
                pass

    def active_pane_or_default(self):
        return getattr(self, "active_pane", None) or self.pc_pane

    def _on_toggle_hidden(self):
        for pane in (self.pc_pane, self.android_pane):
            pane.toggle_hidden()

    def refresh_all(self):
        if self._destroyed:
            return
        self.pc_pane.refresh()
        self._refresh_android()

    def _request_cancel(self):
        if not self.busy:
            return
        self._cancel_event.set()
        self.btn_cancel.config(state=tk.DISABLED)
        self._set_status("Cancelando operación...", muted=True)

    def _on_close(self):
        if self.busy:
            if not messagebox.askyesno(
                "Operación en curso",
                "Hay una transferencia u operación en curso.\n\n¿Cancelar la operación y cerrar la ventana?",
                parent=self.win,
            ):
                return
            self._close_when_done = True
            self._cancel_event.set()
            return
        self._destroy()

    def _destroy(self):
        if self._destroyed:
            return
        self._destroyed = True
        try:
            self.progress.stop()
        except Exception:
            pass
        try:
            self.win.destroy()
        except tk.TclError:
            pass


    # -- job / thread management -------------------------------------------

    def _job_check(self):
        if self._cancel_event.is_set():
            raise JobCancelled()

    def _job_status(self, text):
        self._ui(lambda: self._set_status(text) if not self._destroyed else None)

    def _set_busy_ui(self, busy, title=""):
        if self._destroyed:
            return
        self.busy = busy
        state = tk.DISABLED if busy else tk.NORMAL
        for button in self._action_buttons:
            try:
                button.config(state=state)
            except tk.TclError:
                pass
        try:
            if busy:
                self._set_status(title, muted=False)
                self.btn_cancel.config(state=tk.NORMAL)
                self.btn_cancel.pack(side=tk.RIGHT, padx=(0, 8), pady=4)
                self.progress.pack(side=tk.RIGHT, padx=6, pady=8)
                self.progress.start(12)
            else:
                self.progress.stop()
                self.progress.pack_forget()
                self.btn_cancel.pack_forget()
        except tk.TclError:
            pass

    def _run_job(self, title, work):
        """Run ``work()`` in a background thread while showing busy state."""
        if self.busy:
            return False
        self._cancel_event.clear()
        self._current_proc = None
        self._set_busy_ui(True, title)

        def runner():
            kind = "ok"
            detail = title
            try:
                result = work()
                if result:
                    detail = result
            except JobCancelled:
                kind = "cancel"
                detail = "Operación cancelada"
            except JobError as exc:
                kind = "error"
                detail = str(exc) or "Error desconocido"
            except Exception as exc:  # unexpected error
                kind = "error"
                detail = f"{type(exc).__name__}: {exc}"
            self._ui(lambda: self._finish_job(kind, detail))

        threading.Thread(target=runner, daemon=True).start()
        return True

    def _finish_job(self, kind, detail):
        if self._destroyed:
            return
        self._set_busy_ui(False)
        self.busy = False
        self._current_proc = None
        if kind == "ok":
            if self._clear_clipboard_on_success:
                self.clipboard_data = None
            self._clear_clipboard_on_success = False
            self._set_status(f"✔ {detail}", muted=True)
        elif kind == "cancel":
            self._clear_clipboard_on_success = False
            self._set_status("⚠ Operación cancelada", muted=True)
        else:
            self._clear_clipboard_on_success = False
            first_line = (detail.splitlines()[0] if detail else "Error")[:100]
            self._set_status(f"✖ {first_line}", error=True)
            if self._close_when_done:
                self._destroy()
                return
            messagebox.showerror("Error", detail or "Error desconocido", parent=self.win)
        if self._close_when_done:
            self._destroy()
            return
        self.refresh_all()

    def _kill_process(self, proc):
        if proc.poll() is not None:
            return
        try:
            if os.name == "nt":
                subprocess.call(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    startupinfo=self.app.get_startupinfo(),
                    creationflags=self.app.get_creationflags(),
                )
            else:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except Exception:
                    proc.kill()
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def _run_adb(self, args):
        """Run an adb command synchronously (from a worker thread) with cancel support."""
        self._job_check()
        serial = self._get_serial()
        cmd = ["adb"] + (["-s", serial] if serial else []) + list(args)
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                startupinfo=self.app.get_startupinfo(),
                creationflags=self.app.get_creationflags(),
            )
        except FileNotFoundError:
            raise JobError("adb no está instalado o no está en el PATH.")
        except OSError as exc:
            raise JobError(f"No se pudo ejecutar adb: {exc}")

        self._current_proc = proc
        active = getattr(self.app, "active_processes", None)
        if active is not None:
            active.append(proc)
            try:
                self.app.root.after(0, self.app.update_stop_button)
            except tk.TclError:
                pass
        output = ""
        try:
            while True:
                if self._cancel_event.is_set():
                    self._kill_process(proc)
                    try:
                        proc.communicate(timeout=2)
                    except Exception:
                        pass
                    raise JobCancelled()
                try:
                    output, _ = proc.communicate(timeout=0.15)
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            self._current_proc = None
            if active is not None:
                try:
                    active.remove(proc)
                except ValueError:
                    pass
                try:
                    self.app.root.after(0, self.app.update_stop_button)
                except tk.TclError:
                    pass

        if self._cancel_event.is_set():
            raise JobCancelled()
        if proc.returncode != 0:
            text = (output or "").strip()
            low = text.lower()
            if "no devices" in low or "device not found" in low or "device offline" in low:
                raise JobError("El dispositivo Android no está conectado o se ha desconectado.")
            if not text:
                raise JobError(f"adb terminó con código {proc.returncode}.")
            lines = [ln for ln in text.splitlines() if ln.strip()]
            snippet = "\n".join(lines[-5:])
            if len(snippet) > 600:
                snippet = snippet[-600:]
            raise JobError(snippet)
        return output or ""

    def _android_rm(self, path):
        self._run_adb(["shell", f"rm -rf {android_quote(path)}"])

    def _android_cmd(self, command, status_text=None):
        if status_text:
            self._job_status(status_text)
        return self._run_adb(["shell", command])

    def _adb_transfer(self, args, status_text):
        self._job_status(status_text)
        return self._run_adb(args)

    # -- local filesystem operations ---------------------------------------

    def _local_delete(self, path):
        self._job_check()
        try:
            if os.path.islink(path) or not os.path.isdir(path):
                try:
                    os.remove(path)
                except PermissionError:
                    os.chmod(path, stat_module.S_IWRITE)
                    os.remove(path)
            else:
                shutil.rmtree(path, onerror=rmtree_onerror)
        except FileNotFoundError:
            pass

    def _local_copy_file(self, src, dst):
        self._job_check()
        if os.path.islink(src):
            link_target = os.readlink(src)
            try:
                if os.path.lexists(dst):
                    self._local_delete(dst)
                os.symlink(link_target, dst)
                return
            except (OSError, NotImplementedError):
                pass
        last_update = [0.0]
        copied = 0

        def report(force=False):
            now = time.time()
            if force or now - last_update[0] > 0.3:
                last_update[0] = now
                name = os.path.basename(src)
                self._job_status(f"Copiando '{name}'... {human_size(copied)}")

        with open(src, "rb") as fsrc, open(dst, "wb") as fdst:
            while True:
                self._job_check()
                chunk = fsrc.read(1024 * 1024)
                if not chunk:
                    break
                fdst.write(chunk)
                copied += len(chunk)
                report()
        report(force=True)
        try:
            shutil.copystat(src, dst)
        except OSError:
            pass

    def _local_copy(self, src, dst, overwrite):
        self._job_check()
        if overwrite and os.path.lexists(dst):
            self._local_delete(dst)
        src_is_link = os.path.islink(src)
        src_is_dir = os.path.isdir(src) and not src_is_link
        if src_is_dir:
            os.makedirs(dst, exist_ok=True)
            for root, dirs, files in os.walk(src):
                self._job_check()
                rel = os.path.relpath(root, src)
                target_root = dst if rel == "." else os.path.join(dst, rel)
                os.makedirs(target_root, exist_ok=True)
                # Symlinked directories are copied as links (do not recurse into them).
                for directory in list(dirs):
                    source_dir = os.path.join(root, directory)
                    if os.path.islink(source_dir):
                        dirs.remove(directory)
                        target_link = os.path.join(target_root, directory)
                        try:
                            if os.path.lexists(target_link):
                                self._local_delete(target_link)
                            os.symlink(os.readlink(source_dir), target_link)
                        except (OSError, NotImplementedError):
                            pass
                for filename in files:
                    self._job_check()
                    self._local_copy_file(
                        os.path.join(root, filename),
                        os.path.join(target_root, filename),
                    )
            try:
                shutil.copystat(src, dst)
            except OSError:
                pass
        else:
            parent = os.path.dirname(dst)
            if parent:
                os.makedirs(parent, exist_ok=True)
            self._local_copy_file(src, dst)

    def _local_move(self, src, dst, overwrite):
        self._job_check()
        if overwrite and os.path.lexists(dst):
            self._local_delete(dst)
        elif os.path.lexists(dst):
            raise JobError(f"El destino ya existe: {dst}")
        try:
            os.rename(src, dst)
            return
        except OSError:
            pass
        # Different volume: copy then remove the source.
        self._local_copy(src, dst, overwrite=False)
        self._local_delete(src)

    # -- operation execution -----------------------------------------------

    def _execute_op(self, op):
        self._job_check()
        src_side = op["src_side"]
        dest_side = op["dest_side"]
        src = op["src"]
        dst = op["dst"]
        move = op["move"]
        overwrite = op["overwrite"]
        name = op["name"]

        if src_side == "pc" and dest_side == "pc":
            if move:
                self._local_move(src, dst, overwrite)
            else:
                self._local_copy(src, dst, overwrite)
        elif src_side == "android" and dest_side == "android":
            if overwrite:
                self._android_rm(dst)
            self._job_check()
            verb = "Moviendo" if move else "Copiando"
            self._job_status(f"{verb} '{name}' en Android...")
            command = "mv" if move else "cp -r"
            self._run_adb(["shell", f"{command} {android_quote(src)} {android_quote(dst)}"])
        elif src_side == "pc" and dest_side == "android":
            if overwrite:
                self._android_rm(dst)
            self._adb_transfer(["push", src, dst], f"Enviando '{name}' al dispositivo...")
            if move:
                self._job_check()
                self._local_delete(src)
        elif src_side == "android" and dest_side == "pc":
            if overwrite:
                self._local_delete(dst)
            self._adb_transfer(["pull", src, dst], f"Recibiendo '{name}' del dispositivo...")
            if move:
                self._job_check()
                self._android_rm(src)

    def _run_ops(self, ops, move):
        total = len(ops)
        for index, op in enumerate(ops, 1):
            self._job_check()
            verb = "Moviendo" if op["move"] else "Copiando"
            self._job_status(f"{verb} ({index}/{total}): {op['name']}")
            self._execute_op(op)
        action = "movido(s)" if move else "copiado(s)"
        return f"{total} elemento(s) {action}"


    # -- path helpers ------------------------------------------------------

    def _pane_for(self, side):
        return self.pc_pane if side == "pc" else self.android_pane

    def _exists_for_side(self, side, path):
        if side == "pc":
            return os.path.lexists(path)
        return self.android_backend.exists(path)

    def _is_dir_for_side(self, side, path):
        if side == "pc":
            return os.path.isdir(path)
        return self.android_backend.is_dir(path)

    def _join(self, side, base, name):
        if side == "pc":
            return os.path.join(base, name)
        return android_join(base, name)

    def _basename(self, side, path):
        if side == "pc":
            return os.path.basename(path.rstrip("\\/"))
        return android_basename(path)

    def _parent_of(self, side, path):
        if side == "pc":
            return os.path.dirname(path)
        return android_parent(path)

    def _same_path(self, side, first, second):
        if side == "pc":
            try:
                return os.path.normcase(os.path.abspath(first)) == os.path.normcase(os.path.abspath(second))
            except (OSError, ValueError):
                return False
        return normalize_android_path(first) == normalize_android_path(second)

    def _is_inside(self, side, child, parent):
        if side == "pc":
            try:
                p = os.path.normcase(os.path.abspath(parent))
                c = os.path.normcase(os.path.abspath(child))
                return os.path.commonpath([p, c]) == p and p != c
            except (OSError, ValueError):
                return False
        p = normalize_android_path(parent).rstrip("/") + "/"
        return normalize_android_path(child).startswith(p)

    def _unique_target(self, side, dest_dir, name, is_dir):
        if is_dir:
            base, ext = name, ""
        elif side == "pc":
            base, ext = os.path.splitext(name)
        else:
            base, ext = posixpath.splitext(name)
        candidate = self._join(side, dest_dir, f"{base} - copia{ext}")
        counter = 2
        while self._exists_for_side(side, candidate):
            candidate = self._join(side, dest_dir, f"{base} - copia ({counter}){ext}")
            counter += 1
        return candidate

    # -- user actions ------------------------------------------------------

    def transfer(self, src_side, dest_side, move):
        if self.busy:
            return
        if not self.connected() and "android" in (src_side, dest_side):
            messagebox.showwarning(
                "Sin dispositivo",
                "No hay ningún dispositivo Android conectado.",
                parent=self.win,
            )
            return
        src_pane = self._pane_for(src_side)
        dest_pane = self._pane_for(dest_side)
        entries = src_pane.get_selected_entries()
        if not entries:
            panel = "PC" if src_side == "pc" else "Android"
            action = "mover" if move else "copiar"
            self._set_status(
                f"Selecciona uno o más elementos en el panel {panel} para {action}.",
                muted=True,
            )
            return
        if not dest_pane.current_path:
            self._set_status("El panel de destino no tiene una carpeta válida abierta.", muted=True)
            return
        self._plan_and_run(
            src_side,
            dest_side,
            [entry["path"] for entry in entries],
            dest_pane.current_path,
            move,
        )

    def copy_selection(self, pane, cut=False):
        if self.busy:
            return
        entries = pane.get_selected_entries()
        if not entries:
            self._set_status("Selecciona algo para copiar o cortar.", muted=True)
            return
        self.clipboard_data = {
            "src_side": pane.side,
            "paths": [entry["path"] for entry in entries],
            "cut": bool(cut),
        }
        action = "Cortado" if cut else "Copiado"
        self._set_status(
            f"{action}: {len(entries)} elemento(s) listos para pegar (Ctrl+V).",
            muted=True,
        )

    def paste_clipboard(self, pane=None):
        if self.busy:
            return
        clip = self.clipboard_data
        if not clip:
            self._set_status(
                "El portapapeles está vacío. Usa Ctrl+C o Ctrl+X para copiar o cortar.",
                muted=True,
            )
            return
        if pane is None:
            pane = self.active_pane_or_default()
        if not self.connected() and "android" in (clip["src_side"], pane.side):
            messagebox.showwarning(
                "Sin dispositivo",
                "No hay ningún dispositivo Android conectado.",
                parent=self.win,
            )
            return
        if not pane.current_path:
            self._set_status("Abre una carpeta de destino antes de pegar.", muted=True)
            return
        cut = bool(clip["cut"])
        self._plan_and_run(
            clip["src_side"],
            pane.side,
            list(clip["paths"]),
            pane.current_path,
            cut,
            clear_clipboard=cut,
        )

    def _plan_and_run(self, src_side, dest_side, src_paths, dest_dir, move, clear_clipboard=False):
        if self.busy:
            return
        if not self.connected() and "android" in (src_side, dest_side):
            messagebox.showwarning(
                "Sin dispositivo",
                "No hay ningún dispositivo Android conectado.",
                parent=self.win,
            )
            return
        if not dest_dir:
            self._set_status("No hay una carpeta de destino válida.", muted=True)
            return

        ops = []
        missing = 0
        for src in src_paths:
            if not self._exists_for_side(src_side, src):
                missing += 1
                continue
            name = self._basename(src_side, src)
            if not name:
                continue
            same_side = src_side == dest_side
            same_dir = same_side and self._same_path(
                src_side, self._parent_of(src_side, src), dest_dir
            )
            if same_dir:
                if move:
                    continue
                is_dir = self._is_dir_for_side(src_side, src)
                target = self._unique_target(dest_side, dest_dir, name, is_dir)
                overwrite = False
            else:
                target = self._join(dest_side, dest_dir, name)
                if same_side and (
                    self._same_path(src_side, src, target)
                    or self._is_inside(src_side, target, src)
                ):
                    messagebox.showwarning(
                        "Destino no válido",
                        f"No se puede copiar ni mover '{name}' dentro de sí mismo.",
                        parent=self.win,
                    )
                    continue
                overwrite = False
                if self._exists_for_side(dest_side, target):
                    answer = messagebox.askyesnocancel(
                        "Ya existe",
                        f"'{name}' ya existe en la carpeta de destino.\n\n"
                        "¿Quieres sobrescribirlo?\n\n"
                        "Sí = Sobrescribir   ·   No = Omitir   ·   Cancelar = Cancelar todo",
                        parent=self.win,
                    )
                    if answer is None:
                        return
                    if answer is False:
                        continue
                    overwrite = True
            ops.append({
                "src_side": src_side,
                "dest_side": dest_side,
                "src": src,
                "dst": target,
                "move": move,
                "overwrite": overwrite,
                "name": name,
            })

        if missing:
            self._set_status(
                f"Se omitieron {missing} elemento(s) porque ya no existen.",
                muted=True,
            )
        if not ops:
            if not missing:
                self._set_status("No hay nada que copiar o mover.", muted=True)
            return

        self._clear_clipboard_on_success = bool(clear_clipboard)
        self._run_job("Moviendo..." if move else "Copiando...", lambda: self._run_ops(ops, move))

    def delete_selected(self, pane):
        if self.busy:
            return
        entries = pane.get_selected_entries()
        if not entries:
            self._set_status("Selecciona uno o más elementos para eliminar.", muted=True)
            return
        if pane.side == "android" and not self.connected():
            messagebox.showwarning(
                "Sin dispositivo",
                "No hay ningún dispositivo Android conectado.",
                parent=self.win,
            )
            return

        targets = []
        blocked = []
        for entry in entries:
            if pane.side == "android":
                if normalize_android_path(entry["path"]) in PROTECTED_ANDROID_PATHS:
                    blocked.append(entry["name"])
                    continue
            else:
                if is_pc_root(entry["path"]):
                    blocked.append(entry["name"])
                    continue
            targets.append(entry)
        if blocked:
            messagebox.showwarning(
                "Ruta protegida",
                "Por seguridad no se pueden eliminar estas rutas:\n\n" + "\n".join(blocked),
                parent=self.win,
            )
        if not targets:
            return

        names = [entry["name"] for entry in targets]
        preview = ", ".join(names[:6])
        if len(names) > 6:
            preview += f" ... (+{len(names) - 6} más)"
        location = "en el PC" if pane.side == "pc" else "en el dispositivo Android"
        if not messagebox.askyesno(
            "Confirmar eliminación",
            f"¿Eliminar permanentemente {len(targets)} elemento(s) {location}?\n\n"
            f"{preview}\n\nEsta acción no se puede deshacer.",
            icon="warning",
            parent=self.win,
        ):
            return

        side = pane.side

        def work():
            total = len(targets)
            for index, entry in enumerate(targets, 1):
                self._job_check()
                self._job_status(f"Eliminando ({index}/{total}): {entry['name']}")
                if side == "pc":
                    self._local_delete(entry["path"])
                else:
                    self._android_rm(entry["path"])
            return f"{total} elemento(s) eliminado(s)"

        self._run_job("Eliminando...", work)

    def new_folder(self, pane=None):
        if self.busy:
            return
        if pane is None:
            pane = self.active_pane_or_default()
        if not pane.current_path:
            self._set_status("Abre una carpeta antes de crear una nueva.", muted=True)
            return
        if pane.side == "android" and not self.connected():
            messagebox.showwarning(
                "Sin dispositivo",
                "No hay ningún dispositivo Android conectado.",
                parent=self.win,
            )
            return
        name = simpledialog.askstring("Nueva carpeta", "Nombre de la nueva carpeta:", parent=self.win)
        if name is None:
            return
        name = name.strip()
        if not name:
            return
        if name in (".", "..") or "/" in name or "\\" in name:
            messagebox.showwarning(
                "Nombre no válido",
                "El nombre no puede contener '/' ni '\\'.",
                parent=self.win,
            )
            return

        if pane.side == "pc":
            target = os.path.join(pane.current_path, name)
            if os.path.lexists(target):
                messagebox.showwarning("Ya existe", f"'{name}' ya existe.", parent=self.win)
                return
            try:
                os.makedirs(target)
            except OSError as exc:
                messagebox.showerror("Error", str(exc), parent=self.win)
                return
            pane.refresh(select_names=[name])
        else:
            target = android_join(pane.current_path, name)
            if self.android_backend.exists(target):
                messagebox.showwarning("Ya existe", f"'{name}' ya existe.", parent=self.win)
                return

            def work():
                self._android_cmd(f"mkdir {android_quote(target)}", f"Creando carpeta '{name}'...")
                return f"Carpeta '{name}' creada"

            self._run_job("Creando carpeta...", work)

