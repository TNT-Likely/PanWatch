using System;
using System.Runtime.InteropServices;
using System.Text;
[assembly: DefaultDllImportSearchPaths(DllImportSearchPath.System32)]

public static class PanWatchCandidateWindow {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr handle, out uint process);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr handle);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr handle, uint message, IntPtr w, IntPtr l);

    private const uint ByPosition = 0x400;
    private const uint DisabledOrGrayed = 0x3;
    private const uint MenuCommand = 0x0111;

    [DllImport("user32.dll")] private static extern IntPtr GetMenu(IntPtr window);
    [DllImport("user32.dll")] private static extern int GetMenuItemCount(IntPtr menu);
    [DllImport("user32.dll")] private static extern IntPtr GetSubMenu(IntPtr menu, int position);
    [DllImport("user32.dll")] private static extern uint GetMenuItemID(IntPtr menu, int position);
    [DllImport("user32.dll")] private static extern uint GetMenuState(IntPtr menu, uint item, uint flags);
    [DllImport("user32.dll", EntryPoint = "GetMenuStringW", CharSet = CharSet.Unicode, ExactSpelling = true)]
    private static extern int GetMenuString(IntPtr menu, uint item, StringBuilder label, int capacity, uint flags);

    private static string MenuLabel(IntPtr menu, int position) {
        var label = new StringBuilder(256);
        if (GetMenuString(menu, (uint)position, label, label.Capacity, ByPosition) == 0) return "";
        // Win32 menu text may contain both a mnemonic and a tab-separated accelerator.
        return label.ToString().Split('\t')[0].Replace("&", "").Trim();
    }

    private static bool IsOwnedForegroundWindow(IntPtr window, uint owner) {
        uint actualOwner;
        return window != IntPtr.Zero &&
               IsWindowVisible(window) &&
               GetWindowThreadProcessId(window, out actualOwner) != 0 &&
               actualOwner == owner;
    }

    private static uint FindMenuCommand(IntPtr window, uint owner, string english, string chinese) {
        if (!IsOwnedForegroundWindow(window, owner)) return 0;
        IntPtr bar = GetMenu(window);
        if (bar == IntPtr.Zero) return 0;
        for (int top = 0; top < GetMenuItemCount(bar); top++) {
            if (MenuLabel(bar, top) != "PanWatch") continue;
            IntPtr menu = GetSubMenu(bar, top);
            if (menu == IntPtr.Zero) return 0;
            for (int row = 0; row < GetMenuItemCount(menu); row++) {
                string label = MenuLabel(menu, row).TrimEnd('.', '\u2026').TrimEnd();
                if (label != english && label != chinese) continue;
                uint flags = GetMenuState(menu, (uint)row, ByPosition);
                uint id = GetMenuItemID(menu, row);
                if ((flags & DisabledOrGrayed) == 0 && id > 0 && id < 0xF000) return id;
                return 0;
            }
            return 0;
        }
        return 0;
    }

    public static uint FindQuitMenuCommand(IntPtr window, uint owner) {
        return FindMenuCommand(window, owner, "Quit PanWatch", "\u9000\u51fa PanWatch");
    }

    public static uint FindWorkspaceMenuCommand(IntPtr window, uint owner) {
        return FindMenuCommand(window, owner, "Workspace", "\u5de5\u4f5c\u533a");
    }

    private static bool PostVerifiedMenuCommand(IntPtr window, uint commandId, uint verifiedId) {
        if (commandId == 0 || commandId != verifiedId) return false;
        // Menu invocation uses a zero high word and zero lParam. Muda resolves the low-word ID.
        return PostMessage(window, MenuCommand, new IntPtr((int)commandId), IntPtr.Zero);
    }

    public static bool PostQuitMenuCommand(IntPtr window, uint owner, uint commandId) {
        return PostVerifiedMenuCommand(window, commandId, FindQuitMenuCommand(window, owner));
    }

    public static bool PostWorkspaceMenuCommand(IntPtr window, uint owner, uint commandId) {
        return PostVerifiedMenuCommand(window, commandId, FindWorkspaceMenuCommand(window, owner));
    }
}
