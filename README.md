<div align="center">

# ADB Desktop Tools - By Elvan

![Python](https://img.shields.io/badge/Python-3776AB?style=flat&logo=python&logoColor=white)
![Windows](https://img.shields.io/badge/Platform-Windows-0078d7.svg)
![ADB](https://img.shields.io/badge/Android-ADB%20&%20Fastboot-orange.svg)

**ADB Desktop Tools is a modern, fast, and sleek Windows GUI application built with Python.** It simplifies Android debugging, file transfers, and system management by wrapping complex ADB commands into an intuitive, VS Code-inspired interface.

### [Download Executable](https://github.com/Elvandito/ADB-Tools/releases/latest)
**No installation required. Just download the portable version and run it directly!**

<br>

### Application Screenshot
<img width="1919" height="1007" alt="Screenshot 2026-03-28 111237" src="https://github.com/user-attachments/assets/39069ac9-99a1-4a57-8d2e-deae5203487c" />

</div>

---

## Key Features

### Advanced Integrated Terminal
*   **Native Windows Execution:** Executes commands smoothly in the background without annoying console pop-ups (`CREATE_NO_WINDOW`).
*   **Interactive ADB Shell:** Enter `adb shell` to seamlessly transition into your Android device's shell mode.
*   **Smart Device Tracking:** Real-time polling to detect if your Android device is connected or disconnected.

### Intuitive File Manager (Push/Pull)
*   **ADB Push:** Easily select local files on your PC via a native file picker and send them directly to any path on your Android device (e.g., `/sdcard/Download/`).
*   **ADB Pull:** Quickly fetch files from your Android device. Files are automatically saved to your PC's native Downloads folder for maximum convenience.

### Dual-Pane File Explorer (PC ⇄ Android)
*   **Two Side-by-Side Panes:** Browse your PC on the left and the connected Android device on the right, just like a classic file explorer.
*   **Copy & Move Between Systems:** Select files or folders and copy/move them in either direction (`adb push` / `adb pull`), with overwrite confirmation and background progress.
*   **Same-System Operations:** Copy, cut, paste, rename-free duplicate and move items within the PC or within Android, create new folders and delete items permanently.
*   **Navigation:** Editable path bar, history-free go-up/home buttons, drive selector on PC, double-click to open folders, hidden-files toggle, sortable columns and right-click context menu (Ctrl+C / Ctrl+X / Ctrl+V, Del, F5).
*   **Safe by Design:** Protected against deleting root/system locations, cancellable transfers, and automatic refresh when the device connects or disconnects.

### Advanced Scrcpy Integration
*   **Seamless Switching:** Automatically terminates previous Scrcpy instances before launching a new one to prevent window clutter.
*   **Multiple Modes:** Support for Audio+Video, No Audio, Audio Only, and Screen Off (Battery Saver) modes.

---

## Getting Started (Run from Source)

If you want to run the source code directly, follow these steps:

### Prerequisites
*   **Python:** Make sure you have Python 3.8+ installed on your PC.
*   **Android Platform Tools:** Ensure `adb` is installed and added to your Windows Environment Variables (PATH).
*   **USB Debugging:** Must be enabled on your Android device.

### Run Instructions

1.  **Clone the Repository:**
    ```bash
    git clone https://github.com/Elvandito/ADB-Tools.git
    cd ADB-Tools
    ```
2.  **Run the Python Script:**
    ```bash
    python adbtools.py
    ```
    *Note: The app uses standard Python libraries like `tkinter`, `subprocess`, and `threading`. No external modules are required to run the script!*

---

## Building the Executable (.exe)

The easiest way is to run **`build.cmd`** from the project folder. It creates the `.venv` virtual environment if it does not exist (using `python` on PATH), installs `requirements.txt` with `pip` if PyInstaller is missing, and builds the standalone executable.

```bat
build.cmd
```

To remove all generated files (`.venv`, `build`, `dist`, `*.spec`, `__pycache__`, `*.pyc`/`*.pyo`), use **`clean.cmd`**:

```bat
clean.cmd
```

Both scripts accept `--no-pause` to avoid the final "Press any key" prompt (useful for CI/scripts):

```bat
build.cmd --no-pause
clean.cmd --no-pause
```

### Manual build

1.  **Clone the Repository:**
    ```bash
    git clone https://github.com/Elvandito/ADB-Tools.git
    cd ADB-Tools
    ```
2.  **(Optional) Create a virtual environment:**
    ```bash
    python -m venv .venv
    .venv\Scripts\activate
    ```
3.  **Install build dependencies:**
    ```bash
    pip install -r requirements.txt
    ```
4.  **Build the application:**
    ```bash
    python -m PyInstaller --noconfirm --clean --noconsole --onefile --icon=app_icon.ico --add-data "app_icon.ico;." --name="ADB_Tools" adbtools.py
    ```

*Once completed, your compiled `ADB_Tools.exe` file will be waiting inside the `dist/` folder!*

---

## Contributing

Contributions are what make the open-source community such an amazing place to learn, inspire, and create. Any contributions you make are **greatly appreciated**.

1.  Fork the Project
2.  Create your Feature Branch (`git checkout -b feature/AmazingFeature`)
3.  Commit your Changes (`git commit -m 'Add some AmazingFeature'`)
4.  Push to the Branch (`git push origin feature/AmazingFeature`)
5.  Open a Pull Request

---

## License

Distributed under the **MIT License**. See `LICENSE` for more information.

> **Developed with ❤️ for the Android Community by Elvan.**
