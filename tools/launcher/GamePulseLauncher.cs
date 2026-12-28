// GamePulse 启动器源码：编译为项目根目录的 GamePulse.exe（带应用图标、无控制台窗口）。
// 作用：以项目目录为工作目录，用虚拟环境中的 pythonw.exe 启动 main.py；
//       不打包依赖，体积仅数 KB，便于快速更新源码。编译脚本见 tools/build_launcher.ps1。
using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

class GamePulseLauncher
{
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int MessageBoxW(IntPtr hWnd, string text, string caption, uint type);

    [STAThread]
    static int Main(string[] args)
    {
        string baseDir = AppDomain.CurrentDomain.BaseDirectory;
        string venvDir = Path.Combine(baseDir, ".venv", "Scripts");
        string pythonw = Path.Combine(venvDir, "pythonw.exe");
        string python = Path.Combine(venvDir, "python.exe");
        string mainPy = Path.Combine(baseDir, "main.py");

        bool consoleMode = false;
        var argBuilder = new StringBuilder();
        foreach (string a in args)
        {
            if (a == "--console") { consoleMode = true; continue; }
            if (argBuilder.Length > 0) argBuilder.Append(' ');
            argBuilder.Append('"').Append(a.Replace("\"", "\\\"")).Append('"');
        }

        string exe = (consoleMode && File.Exists(python)) ? python : pythonw;
        if (!File.Exists(exe) || !File.Exists(mainPy))
        {
            MessageBoxW(IntPtr.Zero,
                "未找到运行环境（.venv）或 main.py。\n\n请先在 GamePulse 目录中执行：\n" +
                "  python -m venv .venv\n" +
                "  .venv\\Scripts\\python.exe -m pip install -r requirements.txt\n\n" +
                "完成后再次双击 GamePulse.exe 即可启动。",
                "GamePulse", 0x30);
            return 1;
        }

        var arguments = new StringBuilder();
        arguments.Append('"').Append(mainPy).Append('"');
        if (argBuilder.Length > 0) arguments.Append(' ').Append(argBuilder.ToString());

        try
        {
            var psi = new ProcessStartInfo
            {
                FileName = exe,
                Arguments = arguments.ToString(),
                WorkingDirectory = baseDir,
                UseShellExecute = false,
                CreateNoWindow = !consoleMode
            };
            Process.Start(psi);
            return 0;
        }
        catch (Exception ex)
        {
            MessageBoxW(IntPtr.Zero, "启动 GamePulse 失败：\n" + ex.Message, "GamePulse", 0x10);
            return 1;
        }
    }
}
