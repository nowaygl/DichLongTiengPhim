# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all, collect_submodules

datas = [
    ("app/web", "app/web"),
    ("assets", "assets"),
]
binaries = []
hiddenimports = [
    "app",
    "app.server",
    "app.core",
    "app.core.asr_engine",
    "app.core.translator",
    "app.core.tts_engine",
    "app.core.ffmpeg_utils",
    "uvicorn",
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.http.httptools_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "anyio._backends._asyncio",
    "h11",
    "multipart",
    "python_multipart",
    "ssl",
    "certifi",
    "aiohttp",
    "requests",
    "bs4",
    "PIL",
    "PIL.Image",
]

packages_to_collect = [
    "fastapi",
    "starlette",
    "pydantic",
    "pydantic_core",
    "anyio",
    "webview",
    "clr_loader",
    "pythonnet",
    "faster_whisper",
    "ctranslate2",
    "onnxruntime",
    "av",
    "tokenizers",
    "huggingface_hub",
    "imageio_ffmpeg",
    "edge_tts",
    "aiohttp",
    "deep_translator",
    "certifi",
]

for pkg in packages_to_collect:
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        pass

for sub_pkg in ["uvicorn", "app"]:
    try:
        hiddenimports += collect_submodules(sub_pkg)
    except Exception:
        pass

hiddenimports = sorted(set(hiddenimports))

a = Analysis(
    ["app/main.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="DichVaLongTiengVideo",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon="assets/app_icon.ico",
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="DichVaLongTiengVideo",
)
