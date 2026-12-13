# -*- coding: utf-8 -*-
"""Centralized, cross-platform environment and toolchain discovery.

Replaces scattered developer-local paths (Windows drive letters, versioned
KiCad install dirs, external bench dirs) with deterministic lookup order:

  1. Explicit environment variable (``FLUXPCB_*`` / ``KICAD_*``)
  2. ``PATH`` via ``shutil.which``
  3. Package-relative / repository-relative directories
  4. Standard OS install locations (Windows, Linux, macOS)

All helpers return ``Path | None`` and never raise on missing tools.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent
REPO_ROOT = PKG_DIR.parent


def repo_root() -> Path:
    """Best-effort repository root (falls back to package parent)."""
    env = os.environ.get("FLUXPCB_ROOT")
    if env:
        p = Path(env)
        if p.exists():
            return p
    return REPO_ROOT


def data_dir(*parts: str) -> Path:
    """Resolve a data path bundled inside ``fluxpcb/`` (falling back to repo root)."""
    cand = PKG_DIR.joinpath(*parts)
    if cand.exists():
        return cand
    return REPO_ROOT.joinpath(*parts)


def prompts_dir() -> Path:
    """Directory holding versioned Markdown prompts (prefers package-bundled)."""
    for cand in (PKG_DIR / "prompts", REPO_ROOT / "prompts"):
        if cand.is_dir():
            return cand
    return PKG_DIR / "prompts"


def _kicad_install_roots() -> list[Path]:
    """Candidate KiCad installation root directories across Windows/Linux/macOS."""
    roots: list[Path] = []
    env_dir = os.environ.get("KICAD_DIR") or os.environ.get("FLUXPCB_KICAD_DIR")
    if env_dir:
        roots.append(Path(env_dir))

    cli = shutil.which("kicad-cli")
    if cli:
        p = Path(cli).resolve()
        # .../KiCad/10.0/bin/kicad-cli.exe -> .../KiCad/10.0
        roots.append(p.parent.parent)
        roots.append(p.parent)

    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA")
        prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        bases = []
        if local_app:
            bases.append(Path(local_app) / "Programs" / "KiCad")
        bases.append(Path(prog_files) / "KiCad")
        for base in bases:
            if base.is_dir():
                # Prefer newest version descending (e.g. 10.0, 9.0, 8.0)
                vers = sorted(
                    (d for d in base.iterdir() if d.is_dir()),
                    key=lambda d: d.name,
                    reverse=True,
                )
                roots.extend(vers)
                roots.append(base)
    elif sys.platform == "darwin":
        roots.extend([
            Path("/Applications/KiCad/KiCad.app/Contents/MacOS"),
            Path("/Applications/KiCad/KiCad.app/Contents"),
        ])
    else:
        roots.extend([Path("/usr"), Path("/usr/local")])

    # Deduplicate preserving order
    seen, out = set(), []
    for r in roots:
        key = str(r).lower() if os.name == "nt" else str(r)
        if key not in seen and r.exists():
            seen.add(key)
            out.append(r)
    return out


def kicad_cli() -> Path | None:
    """Locate the ``kicad-cli`` executable."""
    env = os.environ.get("KICAD_CLI") or os.environ.get("FLUXPCB_KICAD_CLI")
    if env and Path(env).exists():
        return Path(env)
    found = shutil.which("kicad-cli")
    if found:
        return Path(found)
    exe = "kicad-cli.exe" if os.name == "nt" else "kicad-cli"
    for root in _kicad_install_roots():
        for cand in (root / "bin" / exe, root / exe):
            if cand.exists():
                return cand
    return None


def kicad_python() -> Path | None:
    """Locate a Python interpreter that can ``import pcbnew``."""
    env = os.environ.get("KICAD_PYTHON") or os.environ.get("FLUXPCB_KICAD_PYTHON")
    if env and Path(env).exists():
        return Path(env)
    # If the current interpreter already has pcbnew, prefer it!
    try:
        import importlib.util
        if importlib.util.find_spec("pcbnew") is not None:
            return Path(sys.executable)
    except Exception:
        pass
    exe = "python.exe" if os.name == "nt" else "python3"
    for root in _kicad_install_roots():
        for cand in (root / "bin" / exe, root / exe):
            if cand.exists():
                return cand
    if os.name != "nt" and Path("/usr/bin/python3").exists():
        return Path("/usr/bin/python3")
    return None


def kicad_bin_dirs() -> list[Path]:
    """Candidate KiCad ``bin`` directories (for DLLs, CLI tools, etc.)."""
    out = []
    for root in _kicad_install_roots():
        for cand in (root / "bin", root):
            if cand.is_dir() and cand not in out:
                out.append(cand)
    return out


def kicad_share_dir() -> Path | None:
    """Locate KiCad's ``share/kicad`` directory (footprints, symbols, tables)."""
    env = os.environ.get("KICAD_SHARE_DIR") or os.environ.get("KICAD10_FOOTPRINT_DIR")
    if env:
        p = Path(env)
        if p.exists():
            return p.parent if p.name == "footprints" else p
    for root in _kicad_install_roots():
        for cand in (
            root / "share" / "kicad",
            root / "SharedSupport",
            Path("/usr/share/kicad"),
            Path("/usr/local/share/kicad"),
        ):
            if cand.is_dir():
                return cand
    return None


def kicad_footprints_dir() -> Path | None:
    """Locate the official KiCad footprints library directory."""
    env = os.environ.get("KICAD_FOOTPRINTS_DIR") or os.environ.get("KICAD10_FOOTPRINT_DIR")
    if env and Path(env).is_dir():
        return Path(env)
    share = kicad_share_dir()
    if share and (share / "footprints").is_dir():
        return share / "footprints"
    return None


def kicad_fp_lib_table() -> Path | None:
    """Locate KiCad's default ``fp-lib-table`` template."""
    share = kicad_share_dir()
    if share:
        for cand in (share / "template" / "fp-lib-table", share / "fp-lib-table"):
            if cand.exists():
                return cand
    return None


def ngspice_library() -> Path | None:
    """Locate ``ngspice`` shared library (``.dll`` / ``.so`` / ``.dylib``)."""
    env = os.environ.get("FLUXPCB_NGSPICE_LIB") or os.environ.get("NGSPICE_DLL")
    if env and Path(env).exists():
        return Path(env)
    if os.name == "nt":
        names = ("ngspice.dll", "libngspice-0.dll")
        for d in kicad_bin_dirs():
            for n in names:
                if (d / n).exists():
                    return d / n
    elif sys.platform == "darwin":
        for cand in (
            Path("/opt/homebrew/lib/libngspice.dylib"),
            Path("/usr/local/lib/libngspice.dylib"),
        ):
            if cand.exists():
                return cand
    else:
        for cand in (
            Path("/usr/lib/x86_64-linux-gnu/libngspice.so.0"),
            Path("/usr/lib/x86_64-linux-gnu/libngspice.so"),
            Path("/usr/lib/libngspice.so"),
            Path("/usr/local/lib/libngspice.so"),
        ):
            if cand.exists():
                return cand
    return None


def java_executable() -> Path | None:
    """Locate ``java`` executable (env -> bundled tools_bin -> PATH)."""
    env = os.environ.get("FLUXPCB_JAVA") or os.environ.get("JAVA_HOME")
    exe = "java.exe" if os.name == "nt" else "java"
    if env:
        p = Path(env)
        for cand in (p, p / "bin" / exe):
            if cand.is_file():
                return cand
    for cand in (
        repo_root() / "tools_bin" / "jdk25" / "bin" / exe,
        repo_root() / "tools_bin" / "jdk" / "bin" / exe,
    ):
        if cand.is_file():
            return cand
    found = shutil.which("java")
    return Path(found) if found else None


def freerouting_jar() -> Path | None:
    """Locate ``freerouting*.jar`` (env -> bundled tools_bin)."""
    env = os.environ.get("FLUXPCB_FREEROUTING_JAR") or os.environ.get("FREEROUTING_JAR")
    if env and Path(env).is_file():
        return Path(env)
    tb = repo_root() / "tools_bin"
    for name in ("freerouting-2.5.0.jar", "freerouting-2.1.0.jar", "freerouting.jar"):
        if (tb / name).is_file():
            return tb / name
    if tb.is_dir():
        jars = sorted(tb.glob("freerouting*.jar"), reverse=True)
        if jars:
            return jars[0]
    return None


def experience_store_dir() -> Path:
    """Directory for harness experience cards & skills ledger (never hardcoded)."""
    env = os.environ.get("FLUXPCB_LAB_DIR") or os.environ.get("FLUXPCB_EXPERIENCE_DIR")
    if env:
        return Path(env)
    return repo_root() / ".fluxpcb_state"


def benchmark_root() -> Path | None:
    """Optional external benchmark directory (PCBWorld / autorouter-bench)."""
    for var in ("FLUXPCB_BENCH_DIR", "FLUXPCB_FIXTURES", "AUTOROUTER_BENCH_DIR"):
        v = os.environ.get(var)
        if v and Path(v).is_dir():
            return Path(v)
    for cand in (repo_root() / "benchmarks", repo_root() / "pcbworld"):
        if cand.is_dir():
            return cand
    return None


def summary() -> dict[str, str | None]:
    """Snapshot of resolved toolchain paths for diagnostics & ``flux probe``."""
    def _s(p: Path | None) -> str | None:
        return str(p) if p is not None else None
    return {
        "repo_root": str(repo_root()),
        "prompts_dir": str(prompts_dir()),
        "kicad_cli": _s(kicad_cli()),
        "kicad_python": _s(kicad_python()),
        "kicad_footprints_dir": _s(kicad_footprints_dir()),
        "ngspice_library": _s(ngspice_library()),
        "java": _s(java_executable()),
        "freerouting_jar": _s(freerouting_jar()),
        "benchmark_root": _s(benchmark_root()),
    }
