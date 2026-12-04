using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Windows.Forms;

[assembly: AssemblyTitle("Dictation")]
[assembly: AssemblyDescription("Dictation desktop launcher")]
[assembly: AssemblyProduct("Dictation")]
[assembly: AssemblyVersion("2.2.0.0")]

internal static class DictationLauncher
{
    [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
    private static extern int SetCurrentProcessExplicitAppUserModelID(string appId);

    [STAThread]
    private static int Main(string[] args)
    {
        if (args.Length > 1 || (args.Length == 1 && args[0] != "--background"))
            return 2;
        SetCurrentProcessExplicitAppUserModelID("Marino.ToolsDictation");
        string root = AppDomain.CurrentDomain.BaseDirectory;
        string python = Path.Combine(root, ".venv", "Scripts", "pythonw.exe");
        string script = Path.Combine(root, "dictate.py");
        if (!File.Exists(python) || !File.Exists(script))
        {
            MessageBox.Show("Run Setup.cmd in the Dictation folder to prepare the application.",
                "Dictation", MessageBoxButtons.OK, MessageBoxIcon.Information);
            return 1;
        }
        try
        {
            Process.Start(new ProcessStartInfo
            {
                FileName = python,
                Arguments = "\"" + script + "\"" + (args.Length == 1 ? " --background" : ""),
                WorkingDirectory = root,
                UseShellExecute = false,
                CreateNoWindow = true
            });
            return 0;
        }
        catch (Exception)
        {
            MessageBox.Show("Dictation could not start. Run Setup.cmd to check the installation.",
                "Dictation", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
