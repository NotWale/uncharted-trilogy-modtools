// SPDX-License-Identifier: GPL-2.0-or-later
/* Uncharted ucmod Tool.exe: the start program of the Windows version (made by build.py, compiled with zig).
 *
 * The app (Python, Qt and its own files) is packed at the end of this .exe. The first start unpacks it into
 * %LOCALAPPDATA%\uncharted-modtool\app\<version>; later starts only check that it is there and run it.
 *
 * Packed data: per file u16 path length, path (UTF-8, '/'), u32 size, u32 packed size, raw deflate data.
 * After it: u64 offset of the data, u32 files, u32 megabytes unpacked, 16 characters version id, "UCMODEXE".
 * That is the end of the .exe, or, when it was signed, the signature follows it (up to 7 zeros in between). */
#ifndef UNICODE
#define UNICODE
#define _UNICODE
#endif
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shlobj.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <wchar.h>

#define TITLE L"Uncharted Trilogy ucmod Tool"
#define PATHS 4096

/* ---- inflate (RFC 1951) ---- */
typedef struct { const uint8_t *in, *in_end; uint64_t bits; int count, bad; uint8_t *out; size_t at, size; } Stream;
typedef struct { uint16_t fast[1024]; uint16_t count[16], symbol[288]; } Codes;     /* fast: symbol << 4 | length */

static void fill(Stream *s) {
    while (s->count <= 56) {
        if (s->in < s->in_end) s->bits |= (uint64_t)*s->in++ << s->count;
        else if (s->count > 0 && s->in > s->in_end + 8) { s->bad = 1; return; }
        else if (s->in >= s->in_end) s->in++;                       /* zeros after the end, a few at most */
        s->count += 8;
    }
}
static uint32_t take(Stream *s, int n) {
    if (s->count < n) fill(s);
    uint32_t v = (uint32_t)(s->bits & ((1ull << n) - 1));
    s->bits >>= n; s->count -= n;
    return v;
}
static void codes(Codes *c, const uint8_t *length, int n) {
    uint16_t offset[16], next[16]; uint32_t code = 0;
    memset(c, 0, sizeof *c);
    for (int i = 0; i < n; ++i) c->count[length[i]]++;
    c->count[0] = 0;
    offset[1] = 0; next[0] = 0;
    for (int i = 1; i < 15; ++i) offset[i + 1] = (uint16_t)(offset[i] + c->count[i]);
    for (int i = 1; i < 16; ++i) { code = (code + c->count[i - 1]) << 1; next[i] = (uint16_t)code; }
    for (int i = 0; i < n; ++i) if (length[i]) {
        int len = length[i]; uint32_t v = next[len]++, r = 0;
        c->symbol[offset[len]++] = (uint16_t)i;
        if (len <= 10) {
            for (int k = 0; k < len; ++k) r |= (v >> k & 1) << (len - 1 - k);
            for (; r < 1024; r += 1u << len) c->fast[r] = (uint16_t)(i << 4 | len);
        }
    }
}
static int symbol(Stream *s, const Codes *c) {
    if (s->count < 15) fill(s);
    uint16_t f = c->fast[s->bits & 1023];
    if (f) { s->bits >>= f & 15; s->count -= f & 15; return f >> 4; }
    int code = 0, first = 0, index = 0;
    for (int len = 1; len < 16; ++len) {
        code |= (int)(s->bits & 1); s->bits >>= 1; s->count--;
        int n = c->count[len];
        if (code - n < first) return c->symbol[index + code - first];
        index += n; first = (first + n) << 1; code <<= 1;
    }
    s->bad = 1;
    return 256;
}
static int inflate_raw(const uint8_t *in, size_t n, uint8_t *out, size_t size) {
    static const uint16_t lbase[] = {3,4,5,6,7,8,9,10,11,13,15,17,19,23,27,31,35,43,51,59,67,83,99,115,131,163,195,227,258};
    static const uint8_t lextra[] = {0,0,0,0,0,0,0,0,1,1,1,1,2,2,2,2,3,3,3,3,4,4,4,4,5,5,5,5,0};
    static const uint16_t dbase[] = {1,2,3,4,5,7,9,13,17,25,33,49,65,97,129,193,257,385,513,769,1025,1537,2049,3073,4097,6145,8193,12289,16385,24577};
    static const uint8_t dextra[] = {0,0,0,0,1,1,2,2,3,3,4,4,5,5,6,6,7,7,8,8,9,9,10,10,11,11,12,12,13,13};
    static const uint8_t order[] = {16,17,18,0,8,7,9,6,10,5,11,4,12,3,13,2,14,1,15};
    static Codes lit, dist;
    Stream s = {in, in + n, 0, 0, 0, out, 0, size};
    int last;
    do {
        last = (int)take(&s, 1);
        int type = (int)take(&s, 2);
        if (type == 0) {
            int drop = s.count & 7; s.bits >>= drop; s.count -= drop;
            uint32_t len = take(&s, 16); take(&s, 16);
            if (s.at + len > size) return 0;
            while (len--) out[s.at++] = (uint8_t)take(&s, 8);
            continue;
        }
        if (type == 3) return 0;
        uint8_t length[320];
        int nl = 288, nd = 30;
        if (type == 1) {
            for (int i = 0; i < 288; ++i) length[i] = i < 144 ? 8 : i < 256 ? 9 : i < 280 ? 7 : 8;
            for (int i = 0; i < 30; ++i) length[288 + i] = 5;
        } else {
            nl = (int)take(&s, 5) + 257; nd = (int)take(&s, 5) + 1;
            int nc = (int)take(&s, 4) + 4, i = 0;
            uint8_t cl[19] = {0};
            for (int k = 0; k < nc; ++k) cl[order[k]] = (uint8_t)take(&s, 3);
            codes(&lit, cl, 19);
            while (i < nl + nd && !s.bad) {
                int v = symbol(&s, &lit), repeat = 0, value = 0;
                if (v < 16) { length[i++] = (uint8_t)v; continue; }
                if (v == 16) { if (!i) return 0; value = length[i - 1]; repeat = 3 + (int)take(&s, 2); }
                else if (v == 17) repeat = 3 + (int)take(&s, 3);
                else repeat = 11 + (int)take(&s, 7);
                if (i + repeat > nl + nd) return 0;
                while (repeat--) length[i++] = (uint8_t)value;
            }
        }
        codes(&dist, length + nl, nd);
        codes(&lit, length, nl);
        for (;;) {
            int v = symbol(&s, &lit);
            if (s.bad) return 0;
            if (v < 256) { if (s.at >= size) return 0; out[s.at++] = (uint8_t)v; continue; }
            if (v == 256) break;
            v -= 257; if (v > 28) return 0;
            uint32_t len = lbase[v] + take(&s, lextra[v]);
            int d = symbol(&s, &dist); if (d > 29) return 0;
            size_t back = dbase[d] + take(&s, dextra[d]);
            if (back > s.at || s.at + len > size) return 0;
            for (uint8_t *o = out + s.at, *e = o + len; o < e; ++o) *o = o[-(ptrdiff_t)back];
            s.at += len;
        }
    } while (!last && !s.bad);
    return !s.bad && s.at == size;
}

/* ---- the small window of the first start ---- */
static HWND window; static int percent;
static LRESULT CALLBACK on_message(HWND w, UINT m, WPARAM a, LPARAM b) {
    if (m == WM_PAINT) {
        PAINTSTRUCT p; HDC dc = BeginPaint(w, &p); RECT r, bar; GetClientRect(w, &r);
        HBRUSH back = CreateSolidBrush(RGB(21, 23, 27)), line = CreateSolidBrush(RGB(52, 59, 70)), fg = CreateSolidBrush(RGB(227, 155, 131));
        FillRect(dc, &r, back);
        SetBkMode(dc, TRANSPARENT); SetTextColor(dc, RGB(236, 234, 229)); SelectObject(dc, GetStockObject(DEFAULT_GUI_FONT));
        RECT t = {24, 24, r.right - 24, 60};
        DrawTextW(dc, L"First start: unpacking the app. This happens only once.", -1, &t, DT_LEFT | DT_WORDBREAK);
        SetRect(&bar, 24, r.bottom - 36, r.right - 24, r.bottom - 28); FillRect(dc, &bar, line);
        bar.right = bar.left + (bar.right - bar.left) * percent / 100; FillRect(dc, &bar, fg);
        DeleteObject(back); DeleteObject(line); DeleteObject(fg); EndPaint(w, &p);
        return 0;
    }
    if (m == WM_CLOSE) return 0;
    return DefWindowProcW(w, m, a, b);
}
static void show_progress(HINSTANCE instance, int value) {
    if (!window) {
        WNDCLASSW c = {0}; c.lpfnWndProc = on_message; c.hInstance = instance; c.lpszClassName = L"ucmod-unpack";
        c.hCursor = LoadCursorW(NULL, (LPCWSTR)IDC_WAIT); c.hIcon = LoadIconW(instance, MAKEINTRESOURCEW(1));
        RegisterClassW(&c);
        int w = 460, h = 150;
        window = CreateWindowExW(0, c.lpszClassName, TITLE, WS_OVERLAPPED | WS_CAPTION, (GetSystemMetrics(SM_CXSCREEN) - w) / 2,
                                 (GetSystemMetrics(SM_CYSCREEN) - h) / 2, w, h, NULL, NULL, instance, NULL);
        ShowWindow(window, SW_SHOWNORMAL);
    }
    if (value != percent) { percent = value; InvalidateRect(window, NULL, FALSE); }
    MSG m; while (PeekMessageW(&m, NULL, 0, 0, PM_REMOVE)) { TranslateMessage(&m); DispatchMessageW(&m); }
}

static int fail(const wchar_t *what) {
    wchar_t text[PATHS]; DWORD code = GetLastError();
    swprintf(text, PATHS, L"%ls\n\n(Windows error %lu)", what, code);
    MessageBoxW(window, text, TITLE, MB_OK | MB_ICONERROR);
    return 1;
}
static void remove_tree(const wchar_t *path) {          /* never follows links */
    wchar_t p[PATHS]; WIN32_FIND_DATAW f;
    swprintf(p, PATHS, L"%ls\\*", path);
    HANDLE h = FindFirstFileW(p, &f);
    if (h != INVALID_HANDLE_VALUE) {
        do {
            if (!wcscmp(f.cFileName, L".") || !wcscmp(f.cFileName, L"..")) continue;
            swprintf(p, PATHS, L"%ls\\%ls", path, f.cFileName);
            if (f.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) {
                if (f.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) RemoveDirectoryW(p); else remove_tree(p);
            } else DeleteFileW(p);
        } while (FindNextFileW(h, &f));
        FindClose(h);
    }
    RemoveDirectoryW(path);
}
static int make_folders(wchar_t *path) {                /* every folder in front of the last '\' */
    for (wchar_t *p = path + 3; *p; ++p) if (*p == L'\\') { *p = 0; CreateDirectoryW(path, NULL); *p = L'\\'; }
    return 1;
}

/* Where the signature starts, or the end of the file without one. */
static int64_t unsigned_size(HANDLE file, int64_t size) {
    uint8_t head[4096]; DWORD got = 0; LARGE_INTEGER to; to.QuadPart = 0;
    if (!SetFilePointerEx(file, to, NULL, FILE_BEGIN) || !ReadFile(file, head, sizeof(head), &got, NULL)) return size;
    const IMAGE_DOS_HEADER *dos = (const IMAGE_DOS_HEADER *)head;
    if (got < sizeof(*dos) || dos->e_lfanew < 0 || dos->e_lfanew + sizeof(IMAGE_NT_HEADERS64) > got) return size;
    const IMAGE_NT_HEADERS64 *nt = (const IMAGE_NT_HEADERS64 *)(head + dos->e_lfanew);
    const IMAGE_DATA_DIRECTORY *signature = &nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_SECURITY];
    return signature->VirtualAddress && signature->VirtualAddress < size ? signature->VirtualAddress : size;   /* (a file offset here) */
}

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, PWSTR arguments, int show) {
    (void)previous; (void)show;
    static wchar_t self[PATHS], base[PATHS], app[PATHS], part[PATHS], path[PATHS], line[PATHS * 2];
    if (!GetModuleFileNameW(NULL, self, PATHS)) return fail(L"The app could not find itself.");
    HANDLE file = CreateFileW(self, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE, NULL, OPEN_EXISTING, 0, NULL);
    LARGE_INTEGER size;
    if (file == INVALID_HANDLE_VALUE || !GetFileSizeEx(file, &size)) return fail(L"The app could not read itself.");
    uint8_t tail[47], *end = tail + 7; DWORD got; LARGE_INTEGER to; to.QuadPart = unsigned_size(file, size.QuadPart) - 47;
    if (!SetFilePointerEx(file, to, NULL, FILE_BEGIN) || !ReadFile(file, tail, 47, &got, NULL) || got != 47)
        return fail(L"This file is not complete. Download it again.");
    while (end > tail && memcmp(end + 32, "UCMODEXE", 8)) --end;
    if (memcmp(end + 32, "UCMODEXE", 8)) return fail(L"This file is not complete. Download it again.");
    const int64_t data_end = to.QuadPart + (end - tail);
    uint64_t start; uint32_t files, megabytes; char id[17] = {0};
    memcpy(&start, end, 8); memcpy(&files, end + 8, 4); memcpy(&megabytes, end + 12, 4); memcpy(id, end + 16, 16);
    if (SHGetFolderPathW(NULL, CSIDL_LOCAL_APPDATA, NULL, 0, path) != S_OK) return fail(L"The folder for app data was not found.");
    swprintf(base, PATHS, L"%ls\\uncharted-modtool\\app", path);
    swprintf(app, PATHS, L"%ls\\%hs", base, id);
    swprintf(path, PATHS, L"%ls\\ready", app);

    HANDLE lock = CreateMutexW(NULL, FALSE, L"Local\\uncharted-ucmodtool-unpack");
    if (lock) WaitForSingleObject(lock, INFINITE);        /* (started twice at once: the second waits) */
    if (GetFileAttributesW(path) == INVALID_FILE_ATTRIBUTES) {
        show_progress(instance, 0);
        ULARGE_INTEGER space; wchar_t root[4] = {base[0], base[1], base[2], 0};
        if (GetDiskFreeSpaceExW(root, &space, NULL, NULL) && space.QuadPart < (uint64_t)(megabytes + 50) << 20) {
            swprintf(line, PATHS, L"The app needs %u MB of free space on drive %ls", megabytes + 50, root);
            return fail(line);
        }
        HANDLE map = CreateFileMappingW(file, NULL, PAGE_READONLY, 0, 0, NULL);
        const uint8_t *all = map ? MapViewOfFile(map, FILE_MAP_READ, 0, 0, 0) : NULL;
        if (!all) return fail(L"The app could not be unpacked.");
        const uint8_t *p = all + start, *stop = all + data_end;
        swprintf(part, PATHS, L"%ls\\%hs.part", base, id);
        remove_tree(part); remove_tree(app);
        for (uint32_t i = 0; i < files; ++i) {
            uint16_t n; uint32_t full, packed; char name[1024];
            memcpy(&n, p, 2); p += 2;
            if (n >= sizeof name || p + n + 8 > stop) return fail(L"This file is damaged. Download it again.");
            memcpy(name, p, n); name[n] = 0; p += n;
            memcpy(&full, p, 4); memcpy(&packed, p + 4, 4); p += 8;
            if (packed > (uint64_t)(stop - p) || strstr(name, "..")) return fail(L"This file is damaged. Download it again.");
            uint8_t *data = HeapAlloc(GetProcessHeap(), 0, full ? full : 1);
            if (!data || !inflate_raw(p, packed, data, full)) return fail(L"This file is damaged. Download it again.");
            p += packed;
            wchar_t wide[1024]; MultiByteToWideChar(CP_UTF8, 0, name, -1, wide, 1024);
            for (wchar_t *q = wide; *q; ++q) if (*q == L'/') *q = L'\\';
            swprintf(path, PATHS, L"%ls\\%ls", part, wide);
            make_folders(path);
            HANDLE out = CreateFileW(path, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, 0, NULL);
            DWORD wrote = 0;
            if (out == INVALID_HANDLE_VALUE || (full && !WriteFile(out, data, full, &wrote, NULL)) || wrote != full)
                return fail(L"The app could not be unpacked: a file could not be written.");
            CloseHandle(out); HeapFree(GetProcessHeap(), 0, data);
            show_progress(instance, (int)((uint64_t)(p - all - start) * 100 / (uint64_t)(stop - all - start)));
        }
        UnmapViewOfFile(all); CloseHandle(map);
        swprintf(path, PATHS, L"%ls\\ready", part);
        CloseHandle(CreateFileW(path, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, 0, NULL));
        int moved = 0;                                   /* (a virus scanner may hold a new file for a moment) */
        for (int k = 0; k < 40 && !(moved = MoveFileExW(part, app, 0)); ++k) { Sleep(250); show_progress(instance, 100); }
        if (!moved) return fail(L"The app could not be unpacked.");
        WIN32_FIND_DATAW f; swprintf(path, PATHS, L"%ls\\*", base);     /* earlier versions */
        HANDLE h = FindFirstFileW(path, &f);
        if (h != INVALID_HANDLE_VALUE) {
            wchar_t mine[17]; swprintf(mine, 17, L"%hs", id);
            do {
                if (f.cFileName[0] == L'.' || !wcscmp(f.cFileName, mine) || !(f.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)) continue;
                swprintf(path, PATHS, L"%ls\\%ls\\python\\pythonw.exe", base, f.cFileName);
                HANDLE used = CreateFileW(path, GENERIC_WRITE, 0, NULL, OPEN_EXISTING, 0, NULL);
                if (used == INVALID_HANDLE_VALUE && GetLastError() == ERROR_SHARING_VIOLATION) continue;     /* still running */
                if (used != INVALID_HANDLE_VALUE) CloseHandle(used);
                swprintf(path, PATHS, L"%ls\\%ls", base, f.cFileName);
                remove_tree(path);
            } while (FindNextFileW(h, &f));
            FindClose(h);
        }
        if (window) DestroyWindow(window);
        window = NULL;
    }
    if (lock) { ReleaseMutex(lock); CloseHandle(lock); }
    CloseHandle(file);

    SetEnvironmentVariableW(L"UCMODTOOL_BUNDLE", self);
    static const wchar_t *foreign[] = {L"PYTHONHOME", L"PYTHONPATH", L"QT_PLUGIN_PATH", L"QT_QPA_PLATFORM_PLUGIN_PATH"};
    for (int i = 0; i < 4; ++i) SetEnvironmentVariableW(foreign[i], NULL);
    swprintf(line, PATHS * 2, L"\"%ls\\python\\pythonw.exe\" -s -X utf8 \"%ls\\modtool.py\" %ls", app, app, arguments ? arguments : L"");
    swprintf(path, PATHS, L"%ls\\python\\pythonw.exe", app);
    STARTUPINFOW startup = {.cb = sizeof startup}; PROCESS_INFORMATION process;
    if (!CreateProcessW(path, line, NULL, NULL, FALSE, 0, NULL, app, &startup, &process)) {
        swprintf(path, PATHS, L"%ls\\ready", app); DeleteFileW(path);      /* unpacked again next time */
        return fail(L"The app could not be started. Try once more; if it stays like this, a virus scanner may have removed a part of it.");
    }
    CloseHandle(process.hThread); CloseHandle(process.hProcess);
    return 0;
}
