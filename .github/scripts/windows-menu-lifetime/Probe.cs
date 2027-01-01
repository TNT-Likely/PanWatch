using System;
using System.ComponentModel;
using System.Runtime.InteropServices;

public static class MenuLifetimeProbe
{
    [StructLayout(LayoutKind.Sequential)]
    private struct MenuBarInfo
    {
        public uint Size;
        public int Left, Top, Right, Bottom;
        public IntPtr Menu, Popup;
        public uint FocusFlags;
    }

    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr CreateWindowEx(uint exStyle, string className, string title, uint style,
        int x, int y, int width, int height, IntPtr parent, IntPtr menu, IntPtr instance, IntPtr param);
    [DllImport("user32.dll", SetLastError = true)] private static extern IntPtr CreateMenu();
    [DllImport("user32.dll", SetLastError = true)] private static extern IntPtr CreatePopupMenu();
    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern bool AppendMenu(IntPtr menu, uint flags, UIntPtr item, string label);
    [DllImport("user32.dll", SetLastError = true)] private static extern bool SetMenu(IntPtr window, IntPtr menu);
    [DllImport("user32.dll", SetLastError = true)] private static extern bool DestroyWindow(IntPtr window);
    [DllImport("user32.dll")] private static extern bool DestroyMenu(IntPtr menu);
    [DllImport("user32.dll")] private static extern bool ShowWindow(IntPtr window, int command);
    [DllImport("user32.dll")] private static extern bool DrawMenuBar(IntPtr window);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")] private static extern bool IsWindow(IntPtr window);
    [DllImport("user32.dll")] private static extern bool IsMenu(IntPtr menu);
    [DllImport("user32.dll")] private static extern IntPtr GetMenu(IntPtr window);
    [DllImport("user32.dll")] private static extern IntPtr GetSubMenu(IntPtr menu, int position);
    [DllImport("user32.dll")] private static extern int GetMenuItemCount(IntPtr menu);
    [DllImport("user32.dll")] private static extern uint GetMenuItemID(IntPtr menu, int position);
    [DllImport("user32.dll")]
    private static extern bool GetMenuBarInfo(IntPtr window, int objectId, int item, ref MenuBarInfo info);

    private const uint OverlappedWindow = 0x00CF0000;
    private const uint PopupItem = 0x0010;
    private const uint QuitItemId = 1001;
    private const int ShowWithoutActivation = 4;
    private const int MenuBarObject = -3;

    private static void Check(bool success, string operation)
    {
        if (!success) throw new Win32Exception(Marshal.GetLastWin32Error(), operation);
    }

    private static IntPtr MakeWindow(IntPtr menu, int index)
    {
        // System STATIC class, deliberately created as an unowned top-level window.
        IntPtr hwnd = CreateWindowEx(0, "STATIC", "Synthetic Shared Menu " + index, OverlappedWindow,
            50 + 120 * index, 60 + 60 * index, 430, 230, IntPtr.Zero, IntPtr.Zero, IntPtr.Zero, IntPtr.Zero);
        Check(hwnd != IntPtr.Zero, "CreateWindowEx");
        try
        {
            Check(SetMenu(hwnd, menu), "Attach the same HMENU with SetMenu");
            ShowWindow(hwnd, ShowWithoutActivation);
            DrawMenuBar(hwnd);
            return hwnd;
        }
        catch
        {
            ReleaseWindow(hwnd);
            throw;
        }
    }

    private static void ReleaseWindow(IntPtr hwnd)
    {
        if (IsWindow(hwnd))
        {
            SetMenu(hwnd, IntPtr.Zero);
            DestroyWindow(hwnd);
        }
    }

    private static MenuState Observe(IntPtr hwnd, IntPtr expectedMenu, IntPtr expectedPopup)
    {
        IntPtr menu = GetMenu(hwnd);
        var info = new MenuBarInfo { Size = (uint)Marshal.SizeOf<MenuBarInfo>() };
        bool windowVisible = IsWindowVisible(hwnd);
        bool menuValid = IsMenu(menu);
        bool menuBar = GetMenuBarInfo(hwnd, MenuBarObject, 0, ref info);
        return new MenuState
        {
            WindowVisible = windowVisible,
            AttachedHandleMatches = menu == expectedMenu,
            ReturnedHandleIsMenu = menuValid,
            OriginalMenuIsValid = IsMenu(expectedMenu),
            OriginalPopupIsValid = IsMenu(expectedPopup),
            ItemCount = menuValid ? GetMenuItemCount(menu) : null,
            QuitItemReadable = menuValid && GetMenuItemID(GetSubMenu(menu, 0), 0) == QuitItemId,
            MenuBarShown = windowVisible && menuValid && menuBar && info.Menu == menu
                && info.Right > info.Left && info.Bottom > info.Top
        };
    }

    private static Transition DestroyFirst(IntPtr first, IntPtr remaining, IntPtr menu, IntPtr popup, bool detachFirst)
    {
        Check(GetMenu(first) == menu, "First HWND has the same HMENU as the second");
        var before = Observe(remaining, menu, popup);
        Check(before.AttachedHandleMatches && before.OriginalMenuIsValid && before.QuitItemReadable && before.MenuBarShown,
            "Remaining window has a valid, shown menu before transition");
        if (detachFirst)
        {
            Check(SetMenu(first, IntPtr.Zero), "Detach the first HWND menu");
            Check(GetMenu(first) == IntPtr.Zero && IsMenu(menu), "Detach keeps the shared HMENU allocated");
        }
        Check(DestroyWindow(first), "Destroy the first HWND");
        Check(!IsWindow(first) && IsWindow(remaining), "Only the first HWND was destroyed");
        bool redraw = DrawMenuBar(remaining);
        return new Transition
        {
            Before = before,
            After = Observe(remaining, menu, popup),
            RedrawSucceeded = redraw
        };
    }

    private static Transition[] RunScenario(bool detachFirst, bool repeatOnSurvivor)
    {
        IntPtr menu = CreateMenu();
        Check(menu != IntPtr.Zero, "Create the menu bar");
        IntPtr popup = CreatePopupMenu();
        IntPtr first = IntPtr.Zero, second = IntPtr.Zero, third = IntPtr.Zero;
        try
        {
            Check(popup != IntPtr.Zero, "Create the submenu");
            Check(AppendMenu(popup, 0, new UIntPtr(QuitItemId), "Quit PanWatch QA"), "Append the synthetic quit command");
            Check(AppendMenu(menu, PopupItem, new UIntPtr((ulong)popup.ToInt64()), "PanWatch QA"), "Append the synthetic submenu");
            first = MakeWindow(menu, 1);
            second = MakeWindow(menu, 2);
            Transition initial = DestroyFirst(first, second, menu, popup, detachFirst);
            first = IntPtr.Zero;
            if (!repeatOnSurvivor || !initial.After.OriginalMenuIsValid) return new[] { initial };
            third = MakeWindow(menu, 3);
            Transition repeated = DestroyFirst(second, third, menu, popup, detachFirst);
            second = IntPtr.Zero;
            return new[] { initial, repeated };
        }
        finally
        {
            ReleaseWindow(first);
            ReleaseWindow(second);
            ReleaseWindow(third);
            if (IsMenu(menu)) DestroyMenu(menu);
            if (IsMenu(popup)) DestroyMenu(popup);
        }
    }

    public static object Run()
    {
        return new
        {
            DestroyAttached = new[] { RunScenario(false, false)[0], RunScenario(false, false)[0] },
            DetachBeforeDestroy = RunScenario(true, true)
        };
    }

    public class MenuState
    {
        public bool WindowVisible { get; set; }
        public bool AttachedHandleMatches { get; set; }
        public bool ReturnedHandleIsMenu { get; set; }
        public bool OriginalMenuIsValid { get; set; }
        public bool OriginalPopupIsValid { get; set; }
        public int? ItemCount { get; set; }
        public bool QuitItemReadable { get; set; }
        public bool MenuBarShown { get; set; }
    }

    public class Transition
    {
        public MenuState Before { get; set; }
        public MenuState After { get; set; }
        public bool RedrawSucceeded { get; set; }
    }
}
