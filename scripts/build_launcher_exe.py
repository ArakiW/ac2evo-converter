"""Generate ac2evo motorsport .ico icon and compile native zero-console AC2EVO_Converter.exe."""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


REPO_ROOT = Path(__file__).resolve().parent.parent
ICO_PATH = REPO_ROOT / "ac2evo" / "assets" / "ac2evo.ico"
EXE_PATH = REPO_ROOT / "AC2EVO_Converter.exe"


def _load_font(size: int, bold: bool = True):
    candidates = [
        r"C:\Windows\Fonts\segoeuib.ttf" if bold else r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\arialbd.ttf" if bold else r"C:\Windows\Fonts\arial.ttf",
    ]
    for fp in candidates:
        if Path(fp).is_file():
            try:
                return ImageFont.truetype(fp, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def build_icon(ico_path: Path) -> None:
    ico_path.parent.mkdir(parents=True, exist_ok=True)
    # Render at 512x512 for crisp supersampled antialiasing across all icon sizes
    sz = 512
    img = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded dark-carbon badge background
    pad = 20
    draw.rounded_rectangle([pad, pad, sz - pad, sz - pad], radius=96, fill=(16, 20, 28, 255), outline=(52, 64, 82, 255), width=12)

    # Bold motorsport red diagonal racing stripe clipped inside badge
    stripe_layer = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
    sd = ImageDraw.Draw(stripe_layer)
    sd.polygon([(0, 310), (sz, 165), (sz, 275), (0, 420)], fill=(225, 38, 28, 255))
    sd.polygon([(0, 428), (sz, 283), (sz, 304), (0, 449)], fill=(250, 204, 21, 255))

    mask = Image.new("L", (sz, sz), 0)
    ImageDraw.Draw(mask).rounded_rectangle([pad + 6, pad + 6, sz - pad - 6, sz - pad - 6], radius=90, fill=255)
    img.paste(stripe_layer, (0, 0), mask)

    # Top label "AC" and bottom bold "EVO"
    draw = ImageDraw.Draw(img)
    f_top = _load_font(126, bold=True)
    f_bot = _load_font(148, bold=True)
    # Subtle drop shadow
    draw.text((76, 66), "AC", font=f_top, fill=(0, 0, 0, 140))
    draw.text((72, 62), "AC", font=f_top, fill=(241, 245, 249, 255))

    # Sleek forward chevron arrow (AC -> EVO)
    draw.polygon([(275, 114), (368, 114), (368, 86), (442, 136), (368, 186), (368, 158), (275, 158)], fill=(250, 204, 21, 255))

    draw.text((112, 308), "EVO", font=f_bot, fill=(0, 0, 0, 170))
    draw.text((108, 304), "EVO", font=f_bot, fill=(255, 255, 255, 255))

    img.save(
        ico_path,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )


def build_launcher_exe(exe_path: Path, ico_path: Path) -> None:
    gcc = shutil.which("gcc")
    windres = shutil.which("windres")
    if not gcc or not windres:
        raise RuntimeError("gcc and windres are required on PATH to compile AC2EVO_Converter.exe")

    # Prefer the exact pythonw.exe paired with the current Python interpreter as primary target
    cur_py = Path(sys.executable).resolve()
    primary_pyw = cur_py.with_name("pythonw.exe")
    primary_pyw_c = str(primary_pyw).replace("\\", "\\\\") if primary_pyw.is_file() else ""

    c_src = rf'''
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shellapi.h>
#include <wchar.h>

static int file_exists_w(const wchar_t *p) {{
    DWORD a = GetFileAttributesW(p);
    return (a != INVALID_FILE_ATTRIBUTES) && !(a & FILE_ATTRIBUTE_DIRECTORY);
}}

static int resolve_pythonw(wchar_t *out, DWORD cap) {{
    const wchar_t *preferred = L"{primary_pyw_c}";
    if (preferred[0] && file_exists_w(preferred)) {{
        wcsncpy(out, preferred, cap - 1);
        out[cap - 1] = 0;
        return 1;
    }}
    const wchar_t *candidates[] = {{ L"pythonw.exe", L"pyw.exe" }};
    for (int i = 0; i < 2; ++i) {{
        DWORD n = SearchPathW(NULL, candidates[i], NULL, cap, out, NULL);
        if (n > 0 && n < cap) return 1;
    }}
    return 0;
}}

static void append_str(wchar_t *dst, size_t cap, const wchar_t *src) {{
    size_t cur = wcslen(dst);
    if (cur + 1 >= cap) return;
    wcsncpy(dst + cur, src, cap - 1 - cur);
    dst[cap - 1] = 0;
}}

static void append_quoted(wchar_t *dst, size_t cap, const wchar_t *arg) {{
    append_str(dst, cap, L" \"");
    for (const wchar_t *p = arg; *p; ++p) {{
        wchar_t buf[3] = {{ 0, 0, 0 }};
        if (*p == L'"') {{
            buf[0] = L'\\';
            buf[1] = L'"';
        }} else {{
            buf[0] = *p;
        }}
        append_str(dst, cap, buf);
    }}
    append_str(dst, cap, L"\"");
}}

int WINAPI wWinMain(HINSTANCE hInst, HINSTANCE hPrev, LPWSTR lpCmdLine, int nCmdShow) {{
    (void)hInst; (void)hPrev; (void)lpCmdLine; (void)nCmdShow;

    wchar_t exe_dir[MAX_PATH] = {{0}};
    DWORD len = GetModuleFileNameW(NULL, exe_dir, MAX_PATH);
    if (len == 0 || len >= MAX_PATH) {{
        MessageBoxW(NULL, L"Could not determine the program path.", L"AC2EVO Converter", MB_OK | MB_ICONERROR);
        return 1;
    }}
    wchar_t *slash = wcsrchr(exe_dir, L'\\');
    if (slash) *slash = 0;

    // Verify ac2evo package exists next to EXE
    wchar_t pkg_check[MAX_PATH] = {{0}};
    _snwprintf(pkg_check, MAX_PATH - 1, L"%s\\ac2evo\\__init__.py", exe_dir);
    if (!file_exists_w(pkg_check)) {{
        MessageBoxW(
            NULL,
            L"The ac2evo module was not found in this folder. Keep AC2EVO_Converter.exe inside the converter folder (to launch from the desktop, right-click it and create a shortcut).",
            L"AC2EVO Converter",
            MB_OK | MB_ICONERROR
        );
        return 1;
    }}

    wchar_t pyw[MAX_PATH] = {{0}};
    if (!resolve_pythonw(pyw, MAX_PATH)) {{
        MessageBoxW(
            NULL,
            L"pythonw.exe was not found. Please install Python 3 first.",
            L"AC2EVO Converter",
            MB_OK | MB_ICONERROR
        );
        return 1;
    }}

    // Build command line: "<pythonw.exe>" -m ac2evo gui [drag-and-dropped car paths...]
    static wchar_t cmd[16384];
    cmd[0] = 0;
    append_str(cmd, 16384, L"\"");
    append_str(cmd, 16384, pyw);
    append_str(cmd, 16384, L"\" -m ac2evo gui");

    int argc = 0;
    LPWSTR *argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (argv) {{
        for (int i = 1; i < argc; ++i) {{
            append_quoted(cmd, 16384, argv[i]);
        }}
        LocalFree(argv);
    }}

    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof(si));
    ZeroMemory(&pi, sizeof(pi));
    si.cb = sizeof(si);

    BOOL ok = CreateProcessW(
        pyw,
        cmd,
        NULL,
        NULL,
        FALSE,
        0,
        NULL,
        exe_dir,
        &si,
        &pi
    );
    if (!ok) {{
        MessageBoxW(NULL, L"Failed to start the ac2evo GUI. Please check your Python environment.", L"AC2EVO Converter", MB_OK | MB_ICONERROR);
        return 1;
    }}
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return 0;
}}
'''

    ico_rc_path = str(ico_path).replace("\\", "\\\\")
    rc_src = f'''
1 ICON "{ico_rc_path}"
1 VERSIONINFO
FILEVERSION 0,10,0,0
PRODUCTVERSION 0,10,0,0
BEGIN
    BLOCK "StringFileInfo"
    BEGIN
        BLOCK "040904B0"
        BEGIN
            VALUE "CompanyName", "ac2evo"
            VALUE "FileDescription", "Assetto Corsa -> Assetto Corsa EVO Mod Converter"
            VALUE "FileVersion", "0.10.0"
            VALUE "InternalName", "AC2EVO_Converter"
            VALUE "OriginalFilename", "AC2EVO_Converter.exe"
            VALUE "ProductName", "AC2EVO Mod Converter"
            VALUE "ProductVersion", "0.10.0"
        END
    END
    BLOCK "VarFileInfo"
    BEGIN
        VALUE "Translation", 0x409, 1200
    END
END
'''

    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        c_file = td_p / "launcher.c"
        rc_file = td_p / "launcher.rc"
        res_file = td_p / "launcher.res"
        c_file.write_text(c_src, encoding="utf-8")
        rc_file.write_text(rc_src, encoding="utf-8")

        subprocess.run([windres, str(rc_file), "-O", "coff", "-o", str(res_file)], check=True)
        subprocess.run(
            [
                gcc,
                "-O2",
                "-s",
                "-mwindows",
                "-municode",
                str(c_file),
                str(res_file),
                "-o",
                str(exe_path),
                "-lshell32",
                "-luser32",
            ],
            check=True,
        )


def main() -> int:
    build_icon(ICO_PATH)
    print(f"Generated icon: {ICO_PATH} ({ICO_PATH.stat().st_size:,} bytes)")
    build_launcher_exe(EXE_PATH, ICO_PATH)
    print(f"Compiled native GUI launcher: {EXE_PATH} ({EXE_PATH.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
