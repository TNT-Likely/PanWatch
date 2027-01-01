using System;
using System.Runtime.InteropServices;
using System.Text;
[assembly: DefaultDllImportSearchPaths(DllImportSearchPath.System32)]

public static class PanWatchReadOnlyRestartManager
{
    [DllImport("rstrtmgr.dll", CharSet = CharSet.Unicode)]
    private static extern int RmStartSession(out uint session, int flags, StringBuilder key);

    [DllImport("rstrtmgr.dll", CharSet = CharSet.Unicode)]
    private static extern int RmRegisterResources(uint session, uint files,
        [MarshalAs(UnmanagedType.LPArray, ArraySubType = UnmanagedType.LPWStr)] string[] names,
        uint apps, IntPtr appPointers, uint services, IntPtr serviceNames);

    [DllImport("rstrtmgr.dll", CharSet = CharSet.Unicode)]
    private static extern int RmGetList(uint session, out uint needed, ref uint available,
        IntPtr processes, ref uint rebootReasons);

    [DllImport("rstrtmgr.dll")]
    private static extern int RmEndSession(uint session);

    public static uint[] ProbeFile(string filename)
    {
        uint session;
        int result = RmStartSession(out session, 0, new StringBuilder(33));
        if (result != 0) return new uint[] { (uint)result, 0, 0 };
        try
        {
            result = RmRegisterResources(session, 1, new string[] { filename }, 0, IntPtr.Zero, 0, IntPtr.Zero);
            if (result != 0) return new uint[] { (uint)result, 0, 0 };
            uint needed = 0, available = 0, reasons = 0;
            result = RmGetList(session, out needed, ref available, IntPtr.Zero, ref reasons);
            return new uint[] { (uint)result, needed, reasons };
        }
        finally { RmEndSession(session); }
    }
}
