// Thin Windows launcher. Application code and state stay beside this executable.
using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Windows.Forms;

internal static class HoYoDailyLauncher
{
    private static string Quote(string value)
    {
        StringBuilder result = new StringBuilder("\"");
        int slashes = 0;
        foreach (char ch in value)
        {
            if (ch == '\\') { slashes++; continue; }
            if (ch == '"') { result.Append('\\', slashes * 2 + 1); result.Append(ch); }
            else { result.Append('\\', slashes); result.Append(ch); }
            slashes = 0;
        }
        result.Append('\\', slashes * 2);
        return result.Append('"').ToString();
    }

    [STAThread]
    private static int Main(string[] args)
    {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        bool check = args.Length == 1 && args[0] == "--check-runtime";
        string python = Path.Combine(root, ".runtime", check ? "python.exe" : "pythonw.exe");
        string script = Path.Combine(root, "config_center", "api.py");
        if (!File.Exists(python) || !File.Exists(script))
        {
            if (!check) MessageBox.Show("程序文件不完整，请重新安装 HoYoDaily，或完整解压便携包后再启动。", "HoYoDaily", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 2;
        }
        try
        {
            ProcessStartInfo info = new ProcessStartInfo();
            info.FileName = python;
            info.WorkingDirectory = root;
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            info.RedirectStandardOutput = true;
            info.RedirectStandardError = true;
            info.EnvironmentVariables.Remove("PYTHONHOME");
            info.EnvironmentVariables.Remove("PYTHONPATH");
            if (check)
            {
                string probe = "import json,sys,yaml,py7zr,PIL,pyautogui; import config_center.api; print(json.dumps({'ok':True,'python':sys.version.split()[0],'executable':sys.executable}))";
                info.Arguments = "-c " + Quote(probe);
            }
            else
            {
                StringBuilder arguments = new StringBuilder(Quote(script));
                foreach (string arg in args) arguments.Append(' ').Append(Quote(arg));
                info.Arguments = arguments.ToString();
            }
            Directory.CreateDirectory(Path.Combine(root, "logs"));
            using (Process process = new Process())
            {
                process.StartInfo = info;
                if (check)
                {
                    process.Start();
                    string output = process.StandardOutput.ReadToEnd();
                    string error = process.StandardError.ReadToEnd();
                    process.WaitForExit();
                    Console.Out.Write(output);
                    Console.Error.Write(error);
                }
                else
                {
                    using (StreamWriter log = new StreamWriter(Path.Combine(root, "logs", "launcher.log"), true, new UTF8Encoding(false)))
                    {
                        object logLock = new object();
                        DataReceivedEventHandler collect = delegate(object sender, DataReceivedEventArgs line) {
                            if (line.Data != null) lock (logLock) { log.WriteLine(line.Data); log.Flush(); }
                        };
                        process.OutputDataReceived += collect;
                        process.ErrorDataReceived += collect;
                        process.Start();
                        process.BeginOutputReadLine();
                        process.BeginErrorReadLine();
                        process.WaitForExit();
                    }
                    if (process.ExitCode != 0) MessageBox.Show("配置中心未能启动。请查看安装目录下 logs\\launcher.log，或重新运行安装程序修复。", "HoYoDaily", MessageBoxButtons.OK, MessageBoxIcon.Error);
                }
                return process.ExitCode;
            }
        }
        catch (Exception error)
        {
            if (check) Console.Error.WriteLine(error.GetType().Name);
            else MessageBox.Show("无法启动 HoYoDaily。请确认安装目录可写，或重新运行安装程序。", "HoYoDaily", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 2;
        }
    }
}
