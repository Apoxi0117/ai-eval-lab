using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

internal static class AIEvalLab
{
    [STAThread]
    private static void Main()
    {
        try
        {
            string root = AppDomain.CurrentDomain.BaseDirectory;
            string python = Path.Combine(root, "runtime", "pythonw.exe");
            string script = Path.Combine(root, "app", "windows_launcher.py");
            var start = new ProcessStartInfo(python, "-B \"" + script + "\" --window");
            start.UseShellExecute = false;
            start.WorkingDirectory = root;
            using (Process launched = Process.Start(start))
            {
                if (launched == null)
                    throw new InvalidOperationException("无法启动桌面窗口。");
                launched.WaitForExit();
            }
        }
        catch (Exception error)
        {
            MessageBox.Show("无法启动 AI Eval Lab。请确认已经解压整个文件夹。\n" + error.Message,
                "AI Eval Lab", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}
