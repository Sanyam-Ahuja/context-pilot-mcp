import os
import subprocess
import sys

def build():
    print("Preparing build environment...")
    try:
        import PyInstaller.__main__
    except ImportError:
        print("Installing PyInstaller...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "pyinstaller pillow"])

    # Path to the main entry point
    entry_point = os.path.join("context_pilot", "adapters", "cli.py")
    
    # Path to assets
    icon_path = os.path.join("assets", "icon.png")
    version_info = os.path.join("scripts", "win_version_info.txt")

    print(f"Building EXE for {entry_point}...")
    
    # Build command
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--onefile",
        "--name", "context-pilot",
        f"--version-file={version_info}",
    ]
    
    if os.path.exists(icon_path):
        cmd.extend(["--icon", icon_path])
        
    cmd.append(entry_point)

    try:
        subprocess.check_call(cmd)
        print("\nBuild successful! Check the 'dist' folder for context-pilot.exe")
        print("\nNote: To remove the 'Unknown Publisher' warning, you must sign the EXE with a valid Code Signing Certificate.")
    except subprocess.CalledProcessError as e:
        print(f"Build failed: {e}")

if __name__ == "__main__":
    # Ensure we are in the project root
    if not os.path.exists("pyproject.toml"):
        print("Error: Please run this script from the project root.")
        sys.exit(1)
    build()
