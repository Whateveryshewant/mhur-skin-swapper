"""Drive Unreal Engine 4.27 to turn the merged FBX into a cooked MHUR skeletal mesh.

MHUR runs on UE 4.27 and its project is called ``HerovsGame``, so cooked packages
must come from a project with that exact name. The project is created once in the
work folder; nothing from the real game is needed for it.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = "HerovsGame"

UPROJECT = {
    "FileVersion": 3,
    "EngineAssociation": "4.27",
    "Category": "",
    "Description": "MHUR Skin Swapper cook project",
    "Plugins": [
        {"Name": "PythonScriptPlugin", "Enabled": True},
        {"Name": "EditorScriptingUtilities", "Enabled": True},
    ],
}

DEFAULT_ENGINE_INI = """[/Script/EngineSettings.GameMapsSettings]
GameDefaultMap=/Engine/Maps/Entry
EditorStartupMap=/Engine/Maps/Entry

[/Script/Engine.RendererSettings]
r.SkinCache.CompileShaders=True
r.SupportSkyAtmosphere=True
"""

DEFAULT_GAME_INI = """[/Script/UnrealEd.ProjectPackagingSettings]
bShareMaterialShaderCode=False
bSharedMaterialNativeLibraries=False
UsePakFile=False
bUseIoStore=False
"""


def find_ue(path_hint: str = "") -> str:
    """Locate UE4Editor-Cmd.exe (UE 4.27)."""
    cands = []
    if path_hint:
        cands += [path_hint, os.path.join(path_hint, "Engine", "Binaries", "Win64", "UE4Editor-Cmd.exe")]
    for root in (r"C:\Program Files\Epic Games", r"D:\Epic Games", r"C:\Epic Games"):
        cands.append(os.path.join(root, "UE_4.27", "Engine", "Binaries", "Win64", "UE4Editor-Cmd.exe"))
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return ""


def make_project(work: str) -> str:
    proj_dir = os.path.join(work, PROJECT)
    os.makedirs(os.path.join(proj_dir, "Config"), exist_ok=True)
    os.makedirs(os.path.join(proj_dir, "Content"), exist_ok=True)
    up = os.path.join(proj_dir, PROJECT + ".uproject")
    if not os.path.exists(up):
        json.dump(UPROJECT, open(up, "w"), indent=1)
        open(os.path.join(proj_dir, "Config", "DefaultEngine.ini"), "w").write(DEFAULT_ENGINE_INI)
        open(os.path.join(proj_dir, "Config", "DefaultGame.ini"), "w").write(DEFAULT_GAME_INI)
    return up


def clean_project(uproject: str):
    """Remove previous jobs' assets so every cook only contains the current mesh."""
    d = os.path.dirname(uproject)
    for sub in ("Content/Character", "Saved/Cooked"):
        shutil.rmtree(os.path.join(d, sub), ignore_errors=True)


def _run(cmd: list[str], env=None, log=print, ok_marker: str | None = None):
    log("  $ " + " ".join(f'"{c}"' if " " in c else c for c in cmd))
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         errors="replace", env=env)
    seen_ok = False
    tail = []
    for line in p.stdout:
        line = line.rstrip()
        tail = (tail + [line])[-40:]
        if "[MHUR]" in line or "Error" in line or "Success" in line or "LogCook: Display: Cook" in line:
            log("    " + line[-300:])
        if ok_marker and ok_marker in line:
            seen_ok = True
    p.wait()
    if p.returncode != 0 or (ok_marker and not seen_ok):
        raise RuntimeError(f"Unreal step failed (exit {p.returncode}). Last lines:\n" + "\n".join(tail[-15:]))


def import_job(ue_cmd: str, uproject: str, job: dict, work: str, log=print):
    job_file = os.path.join(work, "ue_job.json")
    json.dump(job, open(job_file, "w", encoding="utf-8"), indent=1)
    env = dict(os.environ, MHUR_JOB=job_file)
    script = os.path.join(HERE, "ue_import.py")
    _run([ue_cmd, uproject, "-run=pythonscript", f"-script={script}", "-unattended",
          "-nosplash", "-nullrhi", "-stdout", "-FullStdOutLogOutput"], env, log, "IMPORT_OK")


def cook(ue_cmd: str, uproject: str, log=print):
    # MHUR mods are cooked unversioned (FileVersionUE4 == 0 in the package header)
    _run([ue_cmd, uproject, "-run=cook", "-targetplatform=WindowsNoEditor", "-unversioned",
          "-unattended", "-nosplash", "-stdout", "-FullStdOutLogOutput", "-NoLogTimes",
          "-cookdir=" + os.path.join(os.path.dirname(uproject), "Content", "Character")], None, log)


def collect(uproject: str, game_paths: list[str]) -> dict[str, bytes]:
    """Read cooked files for the given /Game package paths -> {pak path: bytes}."""
    root = os.path.join(os.path.dirname(uproject), "Saved", "Cooked", "WindowsNoEditor", PROJECT, "Content")
    out = {}
    for g in game_paths:
        rel = g.split(".")[0][len("/Game/"):]
        for ext in (".uasset", ".uexp", ".ubulk", ".uptnl"):
            f = os.path.join(root, *rel.split("/")) + ext
            if os.path.isfile(f):
                out[f"{PROJECT}/Content/{rel}{ext}"] = open(f, "rb").read()
    return out
