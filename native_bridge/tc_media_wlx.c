/**
 * tc_media_wlx.c — Native Total Commander Lister Plugin (WLX / WLX64) Bridge
 *
 * Implements Christian Ghisler's Total Commander Lister Plugin API v2.1:
 *   - ListGetDetectString
 *   - ListLoad / ListLoadW
 *   - ListLoadNext / ListLoadNextW
 *   - ListCloseWindow
 *   - ListSendCommand
 *   - ListNotificationReceived
 *   - ListSetDefaultParams
 *
 * Architecture:
 *   Spawns the configured Python 3.13 + PyQt6 viewer host (`main.py`) with
 *   `--parent-hwnd <our child of ParentWin> --ipc-pipe <PipeName>` so Qt docks directly
 *   inside Total Commander's F3 Lister or Ctrl+Q Quick View panel without
 *   blocking Total Commander's Win32 message loop.
 */

#define WIN32_LEAN_AND_MEAN
#define UNICODE
#define _UNICODE
#include <windows.h>
#include <shellapi.h>
#include <wchar.h>
#include <stdio.h>
#include <stdlib.h>

#define TC_EXPORT __declspec(dllexport)

/* Total Commander Lister constants (listplug.h) */
#define lc_copy        1
#define lc_newparams   2
#define lc_selectall   3
#define lc_setpercent  4

#define lcp_wraptext      1
#define lcp_fittowindow   2
#define lcp_ansi          4
#define lcp_ascii         8
#define lcp_variable      12
#define lcp_forceshow     16
#define lcp_fitlargeronly 32
#define lcp_center        64
#define lcp_darkmode      128

#define lcs_findfirst  1
#define lcs_matchcase  2
#define lcs_wholewords 4
#define lcs_backwards  8

#define LISTPLUGIN_OK    0
#define LISTPLUGIN_ERROR 1

typedef struct {
    int size;
    DWORD PluginInterfaceVersionLow;
    DWORD PluginInterfaceVersionHi;
    char DefaultIniName[MAX_PATH];
} ListDefaultParamStruct;

typedef struct {
    HWND parent_hwnd;
    HANDLE process_handle;
    DWORD process_id;
    WCHAR pipe_name[128];
} PluginSession;

static HINSTANCE g_hInstance = NULL;
static WCHAR g_dllDir[MAX_PATH] = {0};

/* Fallback only: build_wlx.py writes the full list to tc_media_player.ini */
static const char* DEFAULT_DETECT_STRING =
    "MULTIMEDIA & (EXT=\"MP4\" | EXT=\"MKV\" | EXT=\"AVI\" | EXT=\"MOV\" | EXT=\"WMV\" | EXT=\"WEBM\" | "
    "EXT=\"MPG\" | EXT=\"MPEG\" | EXT=\"TS\" | EXT=\"M2TS\" | EXT=\"FLV\" | EXT=\"3GP\" | "
    "EXT=\"MP3\" | EXT=\"FLAC\" | EXT=\"WAV\" | EXT=\"OGG\" | EXT=\"OPUS\" | EXT=\"M4A\" | "
    "EXT=\"AAC\" | EXT=\"WMA\")";

BOOL WINAPI DllMain(HINSTANCE hinstDLL, DWORD fdwReason, LPVOID lpvReserved) {
    (void)lpvReserved;
    if (fdwReason == DLL_PROCESS_ATTACH) {
        g_hInstance = hinstDLL;
        DisableThreadLibraryCalls(hinstDLL);
        if (GetModuleFileNameW(hinstDLL, g_dllDir, MAX_PATH) > 0) {
            WCHAR* lastSlash = wcsrchr(g_dllDir, L'\\');
            if (lastSlash) {
                *lastSlash = L'\0';
            }
        }
    }
    return TRUE;
}

static void EscapeJsonW(const WCHAR* src, WCHAR* dst, size_t dstLen) {
    size_t j = 0;
    for (size_t i = 0; src[i] != L'\0' && j + 6 < dstLen; ++i) {
        WCHAR c = src[i];
        if (c == L'\\' || c == L'"') {
            dst[j++] = L'\\';
            dst[j++] = c;
        } else if (c == L'\n') {
            dst[j++] = L'\\';
            dst[j++] = L'n';
        } else if (c == L'\r') {
            dst[j++] = L'\\';
            dst[j++] = L'r';
        } else {
            dst[j++] = c;
        }
    }
    dst[j] = L'\0';
}

static BOOL SendIpcJsonW(const WCHAR* pipeName, const WCHAR* jsonWide) {
    char utf8Buf[8192];
    int bytes = WideCharToMultiByte(CP_UTF8, 0, jsonWide, -1, utf8Buf, sizeof(utf8Buf) - 2, NULL, NULL);
    if (bytes <= 1) {
        return FALSE;
    }
    /* Replace NUL terminator with newline */
    utf8Buf[bytes - 1] = '\n';
    utf8Buf[bytes] = '\0';

    for (int attempt = 0; attempt < 25; ++attempt) {
        HANDLE hPipe = CreateFileW(
            pipeName,
            GENERIC_WRITE,
            0,
            NULL,
            OPEN_EXISTING,
            0,
            NULL
        );
        if (hPipe != INVALID_HANDLE_VALUE) {
            DWORD written = 0;
            BOOL ok = WriteFile(hPipe, utf8Buf, (DWORD)bytes, &written, NULL);
            FlushFileBuffers(hPipe);
            CloseHandle(hPipe);
            return ok;
        }
        if (GetLastError() != ERROR_PIPE_BUSY && GetLastError() != ERROR_FILE_NOT_FOUND) {
            break;
        }
        Sleep(40);
    }
    return FALSE;
}

static const WCHAR* HOST_CLASS = L"TCMediaPlayerHost";

/* Our own child window inside the Lister: TC sizes it, Python docks into it, we forward resizes. */
static LRESULT CALLBACK HostWndProc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam) {
    const WCHAR* note = (const WCHAR*)GetPropW(hwnd, L"TCMediaPlayerNote");
    if (msg == WM_PAINT && note != NULL) {
        PAINTSTRUCT ps;
        HDC dc = BeginPaint(hwnd, &ps);
        RECT rc;
        GetClientRect(hwnd, &rc);
        InflateRect(&rc, -16, -16);
        FillRect(dc, &ps.rcPaint, (HBRUSH)(COLOR_WINDOW + 1));
        DrawTextW(dc, note, -1, &rc, DT_LEFT | DT_TOP | DT_WORDBREAK);
        EndPaint(hwnd, &ps);
        return 0;
    }
    if (msg == WM_SIZE) {
        PluginSession* session = (PluginSession*)GetPropW(hwnd, L"TCMediaPlayerSession");
        if (session != NULL) {
            WCHAR json[256];
            _snwprintf_s(
                json, _countof(json), _TRUNCATE,
                L"{\"cmd\":\"RESIZE\",\"width\":%d,\"height\":%d}",
                LOWORD(lParam), HIWORD(lParam)
            );
            SendIpcJsonW(session->pipe_name, json);
        }
    }
    return DefWindowProcW(hwnd, msg, wParam, lParam);
}

static BOOL EnsureHostClass(void) {
    WNDCLASSEXW wc;
    if (GetClassInfoExW(g_hInstance, HOST_CLASS, &wc)) {
        return TRUE;
    }
    ZeroMemory(&wc, sizeof(wc));
    wc.cbSize = sizeof(wc);
    wc.lpfnWndProc = HostWndProc;
    wc.hInstance = g_hInstance;
    wc.hCursor = LoadCursorW(NULL, IDC_ARROW);
    wc.hbrBackground = (HBRUSH)(COLOR_WINDOW + 1);
    wc.lpszClassName = HOST_CLASS;
    return RegisterClassExW(&wc) != 0;
}

/* FALSE when the Python to run does not exist (setup.cmd not run yet). */
static BOOL ResolvePathsFromIni(WCHAR* pythonExe, size_t pyLen, WCHAR* viewerScript, size_t scLen) {
    WCHAR iniPath[MAX_PATH];
    _snwprintf_s(iniPath, _countof(iniPath), _TRUNCATE, L"%s\\tc_media_player.ini", g_dllDir);

    WCHAR defaultPy[MAX_PATH];
    WCHAR defaultScript[MAX_PATH];
    _snwprintf_s(defaultPy, _countof(defaultPy), _TRUNCATE, L"%s\\.venv\\Scripts\\pythonw.exe", g_dllDir);
    _snwprintf_s(defaultScript, _countof(defaultScript), _TRUNCATE, L"%s\\src\\tc_media_player\\main.py", g_dllDir);

    GetPrivateProfileStringW(L"TCMediaPlayer", L"PythonExe", defaultPy, pythonExe, (DWORD)pyLen, iniPath);
    GetPrivateProfileStringW(L"TCMediaPlayer", L"ViewerScript", defaultScript, viewerScript, (DWORD)scLen, iniPath);

    /* No fallback to pythonw.exe on PATH: that Python rarely has PyQt6, and it failed with nothing on screen. */
    return GetFileAttributesW(pythonExe) != INVALID_FILE_ATTRIBUTES;
}

static WCHAR g_setupNote[MAX_PATH * 2 + 256];
static BOOL g_setupStarted = FALSE;  /* once per TC session, so F3 on several files starts one install */

/* Runs setup.cmd in a visible console (elevated when the plugin folder is read-only, e.g. Program Files). */
static BOOL StartSetup(void) {
    WCHAR setup[MAX_PATH];
    WCHAR probe[MAX_PATH];
    _snwprintf_s(setup, _countof(setup), _TRUNCATE, L"%s\\setup.cmd", g_dllDir);
    if (GetFileAttributesW(setup) == INVALID_FILE_ATTRIBUTES) {
        return FALSE;  /* dev install: the ini points at a Python elsewhere */
    }
    _snwprintf_s(probe, _countof(probe), _TRUNCATE, L"%s\\.write_test", g_dllDir);
    HANDLE h = CreateFileW(probe, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, FILE_FLAG_DELETE_ON_CLOSE, NULL);
    BOOL writable = h != INVALID_HANDLE_VALUE;
    if (writable) {
        CloseHandle(h);
    }
    return (INT_PTR)ShellExecuteW(NULL, writable ? L"open" : L"runas", setup, NULL, g_dllDir, SW_SHOWNORMAL) > 32;
}

TC_EXPORT void __stdcall ListGetDetectString(char* DetectString, int maxlen) {
    if (!DetectString || maxlen <= 0) {
        return;
    }
    WCHAR iniPath[MAX_PATH];
    _snwprintf_s(iniPath, _countof(iniPath), _TRUNCATE, L"%s\\tc_media_player.ini", g_dllDir);

    char iniDetect[2048] = {0};
    char iniPathA[MAX_PATH] = {0};
    WideCharToMultiByte(CP_ACP, 0, iniPath, -1, iniPathA, MAX_PATH, NULL, NULL);

    DWORD copied = GetPrivateProfileStringA(
        "TCMediaPlayer",
        "DetectString",
        DEFAULT_DETECT_STRING,
        iniDetect,
        sizeof(iniDetect),
        iniPathA
    );
    (void)copied;
    strncpy_s(DetectString, (size_t)maxlen, iniDetect, _TRUNCATE);
}

TC_EXPORT HWND __stdcall ListLoadW(HWND ParentWin, WCHAR* FileToLoad, int ShowFlags) {
    if (!ParentWin || !FileToLoad) {
        return NULL;
    }

    WCHAR pythonExe[MAX_PATH] = {0};
    WCHAR viewerScript[MAX_PATH] = {0};
    BOOL ready = ResolvePathsFromIni(pythonExe, _countof(pythonExe), viewerScript, _countof(viewerScript));

    if (!EnsureHostClass()) {
        return NULL;
    }
    RECT rc;
    GetClientRect(ParentWin, &rc);
    HWND host = CreateWindowExW(
        0, HOST_CLASS, L"", WS_CHILD | WS_VISIBLE | WS_CLIPCHILDREN,
        0, 0, rc.right - rc.left, rc.bottom - rc.top,
        ParentWin, NULL, g_hInstance, NULL
    );
    if (!host) {
        return NULL;
    }
    if (!ready) {
        if (!g_setupStarted) {
            g_setupStarted = StartSetup();
        }
        if (g_setupStarted) {
            _snwprintf_s(
                g_setupNote, _countof(g_setupNote), _TRUNCATE,
                L"Setting up TCMediaPlayer...\r\n\r\nA console window is installing PyQt6, mutagen and subliminal.\r\n"
                L"Press F3 again when it says \"TCMediaPlayer is ready\".\r\n\r\nPlugin folder: %s",
                g_dllDir
            );
        } else {
            _snwprintf_s(
                g_setupNote, _countof(g_setupNote), _TRUNCATE,
                L"TCMediaPlayer is not set up yet.\r\n\r\nRun setup.cmd once in:\r\n%s\r\n\r\n"
                L"It needs Python 3.13 or newer. Python not found: %s",
                g_dllDir, pythonExe
            );
        }
        SetPropW(host, L"TCMediaPlayerNote", (HANDLE)g_setupNote);
        InvalidateRect(host, NULL, TRUE);
        return host;
    }

    PluginSession* session = (PluginSession*)calloc(1, sizeof(PluginSession));
    if (!session) {
        DestroyWindow(host);
        return NULL;
    }
    session->parent_hwnd = host;
    _snwprintf_s(
        session->pipe_name,
        _countof(session->pipe_name),
        _TRUNCATE,
        L"\\\\.\\pipe\\TCMediaPlayer_%llu_%lu",
        (unsigned long long)(ULONG_PTR)host,
        GetCurrentProcessId()
    );

    WCHAR cmdLine[4096];
    _snwprintf_s(
        cmdLine,
        _countof(cmdLine),
        _TRUNCATE,
        L"\"%s\" \"%s\" --parent-hwnd %llu --flags %d --ipc-pipe \"%s\" \"%s\"",
        pythonExe,
        viewerScript,
        (unsigned long long)(ULONG_PTR)host,
        ShowFlags,
        session->pipe_name,
        FileToLoad
    );

    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof(si));
    ZeroMemory(&pi, sizeof(pi));
    si.cb = sizeof(si);

    if (!CreateProcessW(
            NULL,
            cmdLine,
            NULL,
            NULL,
            FALSE,
            CREATE_NO_WINDOW,
            NULL,
            g_dllDir,
            &si,
            &pi
        )) {
        free(session);
        DestroyWindow(host);
        return NULL;
    }

    CloseHandle(pi.hThread);
    session->process_handle = pi.hProcess;
    session->process_id = pi.dwProcessId;

    SetPropW(host, L"TCMediaPlayerSession", (HANDLE)session);
    return host;
}

TC_EXPORT HWND __stdcall ListLoad(HWND ParentWin, char* FileToLoad, int ShowFlags) {
    if (!FileToLoad) {
        return NULL;
    }
    WCHAR widePath[MAX_PATH * 2];
    MultiByteToWideChar(CP_ACP, 0, FileToLoad, -1, widePath, _countof(widePath));
    return ListLoadW(ParentWin, widePath, ShowFlags);
}

TC_EXPORT int __stdcall ListLoadNextW(HWND ParentWin, HWND PluginWin, WCHAR* FileToLoad, int ShowFlags) {
    (void)ParentWin;
    PluginSession* session = (PluginSession*)GetPropW(PluginWin, L"TCMediaPlayerSession");
    if (!session || !FileToLoad) {
        return LISTPLUGIN_ERROR;
    }
    WCHAR escaped[2048];
    EscapeJsonW(FileToLoad, escaped, _countof(escaped));
    WCHAR json[2560];
    _snwprintf_s(
        json,
        _countof(json),
        _TRUNCATE,
        L"{\"cmd\":\"LOAD_FILE\",\"path\":\"%s\",\"flags\":%d}",
        escaped,
        ShowFlags
    );
    return SendIpcJsonW(session->pipe_name, json) ? LISTPLUGIN_OK : LISTPLUGIN_ERROR;
}

TC_EXPORT int __stdcall ListLoadNext(HWND ParentWin, HWND PluginWin, char* FileToLoad, int ShowFlags) {
    if (!FileToLoad) {
        return LISTPLUGIN_ERROR;
    }
    WCHAR widePath[MAX_PATH * 2];
    MultiByteToWideChar(CP_ACP, 0, FileToLoad, -1, widePath, _countof(widePath));
    return ListLoadNextW(ParentWin, PluginWin, widePath, ShowFlags);
}

TC_EXPORT void __stdcall ListCloseWindow(HWND ListWin) {
    PluginSession* session = (PluginSession*)GetPropW(ListWin, L"TCMediaPlayerSession");
    if (!session) {  /* the "run setup.cmd" window has no player behind it */
        RemovePropW(ListWin, L"TCMediaPlayerNote");
        DestroyWindow(ListWin);
        return;
    }
    RemovePropW(ListWin, L"TCMediaPlayerSession");

    SendIpcJsonW(session->pipe_name, L"{\"cmd\":\"CLOSE\"}");
    if (WaitForSingleObject(session->process_handle, 1200) == WAIT_TIMEOUT) {
        TerminateProcess(session->process_handle, 0);
    }
    CloseHandle(session->process_handle);
    free(session);
    DestroyWindow(ListWin);
}

TC_EXPORT int __stdcall ListSendCommand(HWND ListWin, int Command, int Parameter) {
    PluginSession* session = (PluginSession*)GetPropW(ListWin, L"TCMediaPlayerSession");
    if (!session) {
        return LISTPLUGIN_ERROR;
    }
    WCHAR json[256];
    _snwprintf_s(
        json,
        _countof(json),
        _TRUNCATE,
        L"{\"cmd\":\"SEND_COMMAND\",\"command\":%d,\"parameter\":%d}",
        Command,
        Parameter
    );
    return SendIpcJsonW(session->pipe_name, json) ? LISTPLUGIN_OK : LISTPLUGIN_ERROR;
}

TC_EXPORT int __stdcall ListNotificationReceived(HWND ListWin, int Message, WPARAM wParam, LPARAM lParam) {
    (void)ListWin;
    (void)Message;
    (void)wParam;
    (void)lParam;
    return 0;
}

TC_EXPORT void __stdcall ListSetDefaultParams(ListDefaultParamStruct* dps) {
    (void)dps;
}

