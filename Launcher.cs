using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Threading;
using System.Windows.Forms;

[assembly: AssemblyTitle("VoiceLab")]
[assembly: AssemblyProduct("VoiceLab")]
[assembly: AssemblyCompany("Мол Программист")]
[assembly: AssemblyDescription("Локальная студия озвучки")]
[assembly: AssemblyVersion("1.0.0.0")]

static class Launcher {
    static string Digest(Stream s) {
        using (var h = SHA256.Create()) return BitConverter.ToString(h.ComputeHash(s)).Replace("-", "");
    }
    static void Unpack(string root) {
        using (var payload = Assembly.GetExecutingAssembly().GetManifestResourceStream("Payload"))
        using (var zip = new ZipArchive(payload, ZipArchiveMode.Read)) {
            foreach (var e in zip.Entries) {
                if (e.FullName != e.Name || e.Name == "." || e.Name == ".." || e.Name.Contains(":"))
                    throw new InvalidDataException("Проверь файлы дистрибутива.");
                var file = Path.Combine(root, e.Name);
                if (File.Exists(file) && new FileInfo(file).Length == e.Length) {
                    using (var actual = File.OpenRead(file))
                    using (var expected = e.Open())
                        if (Digest(actual) == Digest(expected)) continue;
                }
                var temp = file + "." + Guid.NewGuid().ToString("N") + ".new";
                using (var output = new FileStream(temp, FileMode.CreateNew, FileAccess.Write))
                using (var input = e.Open()) input.CopyTo(output);
                if (File.Exists(file)) File.Replace(temp, file, null);
                else File.Move(temp,file);
            }
        }
    }
    [STAThread]
    static int Main(string[] args) {
        bool silent = Array.IndexOf(args, "--hidden") >= 0;
        try {
            var root = Path.Combine(Environment.GetEnvironmentVariable("LOCALAPPDATA"), "VoiceLab", "app-1.0.0");
            Directory.CreateDirectory(root);
            using (var gate = new Mutex(false, @"Local\VoiceLab-Extract-100")) {
                try {
                    if (!gate.WaitOne(30000)) throw new IOException("Повтори запуск через минуту.");
                } catch (AbandonedMutexException) {}
                try { Unpack(root); } finally { gate.ReleaseMutex(); }
            }
            var p = new ProcessStartInfo(Path.Combine(root, "pythonw.exe"),
                "-I -B -X utf8 studio.py" + (silent ? " --hidden" : ""));
            p.WorkingDirectory = root;
            p.UseShellExecute = false;
            p.CreateNoWindow = true;
            Process.Start(p);
            return 0;
        } catch (Exception ex) {
            if (!silent) MessageBox.Show("Не удалось запустить VoiceLab.\n"+ex.Message,
                                        "VoiceLab",MessageBoxButtons.OK,MessageBoxIcon.Error);
            return 1;
        }
    }
}
