# Desktop Pet Cat 🐈

A lightweight, interactive desktop pet cat for **macOS** built with Python and PyQt6. It walks along the top of your macOS Dock, steps down to the bottom of the screen, chases your cursor, pounces, stretches, waves, and takes naps.

## Features
- **Dock-Aware:** Automatically detects your macOS Dock's position and height so the cat walks along the top of it.
- **Non-Intrusive:** Sits behind your open app windows on the bare desktop (`Desktop only` mode) and lets mouse clicks pass straight through (`Click-through` mode).
- **Interactive:** Hold **`Option` (Alt)** while hovering over the cat to grab, drag, throw, or right-click it.
- **Menu-Bar Controls:** Access actions (*Wave*, *Stretch*, *Take a nap*), toggle *Roam screen edges* or *Chase cursor*, and fine-tune the Dock width anytime from the macOS menu bar.

## Requirements
- **macOS**
- **Python 3.9+**
- **PyQt6** & **PyObjC**

## How to Run on Your Desktop

1. **Download this repository:**
   - Click the green **`<> Code`** button above and select **Download ZIP**, then unzip the folder.
   - *(Or clone via Terminal: `git clone https://github.com/amodrawtoo/pet-cat.git`)*

2. **Open Terminal inside the folder and install dependencies:**
   ```bash
   cd pet-cat
   pip3 install PyQt6 pyobjc-framework-Cocoa
## How to Quit & Uninstall

### Quit the App
- **Menu Bar:** Click the cat icon in the top macOS menu bar and select **Quit Pet**.
- **Right-Click:** Hold **`Option` (Alt)**, right-click on the cat, and select **Quit Pet**.
- **Terminal:** Press **`Control + C`** in the terminal window running the script.

### Uninstall Completely
1. Quit the app using any method above.
2. Delete the `pet-cat` folder (all logs and settings are stored inside this folder).
3. *(Optional)* Remove the installed packages if you no longer need them:
   ```bash
   pip3 uninstall PyQt6 pyobjc-framework-Cocoa

