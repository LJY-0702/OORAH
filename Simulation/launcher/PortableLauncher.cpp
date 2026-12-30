// Original BASTION Windows launcher; static CRT, bundled Python, no shell.
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <string>
#include <vector>
#include <iostream>

static std::wstring Quote(const std::wstring& value) {
    std::wstring result = L"\"";
    size_t slashes = 0;
    for (wchar_t ch : value) {
        if (ch == L'\\') { ++slashes; continue; }
        result.append(ch == L'"' ? slashes * 2 + 1 : slashes, L'\\');
        result += ch; slashes = 0;
    }
    result.append(slashes * 2, L'\\');
    return result + L"\"";
}

int wmain(int argc, wchar_t** argv) {
    std::vector<wchar_t> path(32768);
    DWORD count = GetModuleFileNameW(nullptr, path.data(), static_cast<DWORD>(path.size()));
    if (!count || count >= path.size()) return 2;
    std::wstring executable(path.data(), count);
    std::wstring root = executable.substr(0, executable.find_last_of(L"\\/"));
    std::wstring python = root + L"\\Simulation\\.setup-cache\\python313-embed\\python.exe";
    std::wstring entry = root + L"\\Simulation\\adapter\\portable_entry.py";
    std::wstring command = Quote(python) + L" -B " + Quote(entry);
    for (int i = 1; i < argc; ++i) command += L" " + Quote(argv[i]);
    STARTUPINFOW startup{}; startup.cb = sizeof(startup);
    PROCESS_INFORMATION process{};
    if (!CreateProcessW(python.c_str(), command.data(), nullptr, nullptr, TRUE,
                        0, nullptr, nullptr, &startup, &process)) {
        std::wcerr << L"Bundled Python could not start. Windows error " << GetLastError() << L"\n";
        return 2;
    }
    CloseHandle(process.hThread);
    WaitForSingleObject(process.hProcess, INFINITE);
    DWORD status = 2;
    GetExitCodeProcess(process.hProcess, &status);
    CloseHandle(process.hProcess);
    return static_cast<int>(status);
}
