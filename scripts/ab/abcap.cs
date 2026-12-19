// abcap: measures a remote desktop client by the pixels it shows of abscene.
// See scripts/ab/README.md. .NET Framework 4, built by build_abcap.sh.
//
//   abcap locate
//   abcap run --window <title part> --seconds 60 --scene text --out run.csv
//             [--keys 300-700] [--circle x,y] [--drag x,y,dx] [--scale 1]
//   abcap selftest --out self.csv [--seconds 4]
//
// Geometry and colours as in abscene.c. CSV columns:
//   kind,t_ms,counter,valid,response,presses,strip_x,info
// kind: start, end, cap (a captured state that differs from the one before),
// key, move, down, up, net (info: bytes sent + received on all interfaces that
// are up), patch (info: the 16 patch colours as seen), note.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Imaging;
using System.Globalization;
using System.IO;
using System.Net.NetworkInformation;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;

static class Native
{
    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] public static extern IntPtr GetDC(IntPtr hwnd);
    [DllImport("user32.dll")] public static extern int ReleaseDC(IntPtr hwnd, IntPtr dc);
    [DllImport("gdi32.dll")] public static extern bool BitBlt(IntPtr dst, int x, int y, int w, int h, IntPtr src, int sx, int sy, int rop);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr hwnd, StringBuilder sb, int max);
    [DllImport("user32.dll")] public static extern uint SendInput(uint n, INPUT[] inputs, int size);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr hwnd, int msg, IntPtr w, IntPtr l);
    [DllImport("winmm.dll")] public static extern int timeBeginPeriod(int ms);

    public const int SRCCOPY = 0x00CC0020, CAPTUREBLT = 0x40000000;

    [StructLayout(LayoutKind.Sequential)]
    public struct MOUSEINPUT { public int dx, dy; public uint mouseData, dwFlags, time; public IntPtr extra; }
    [StructLayout(LayoutKind.Sequential)]
    public struct KEYBDINPUT { public ushort vk, scan; public uint flags, time; public IntPtr extra; }
    [StructLayout(LayoutKind.Explicit)]
    public struct INPUT
    {
        [FieldOffset(0)] public uint type;
        [FieldOffset(8)] public MOUSEINPUT mi;  // 8 on x64: the union is pointer aligned
        [FieldOffset(8)] public KEYBDINPUT ki;
    }

    public static string ForegroundTitle()
    {
        var sb = new StringBuilder(512);
        GetWindowText(GetForegroundWindow(), sb, sb.Capacity);
        return sb.ToString();
    }
}

class Geometry
{
    public static readonly uint[] Patch = {
        0x123456, 0x89ABCD, 0xFEDCBA, 0x010203, 0xFDFCFB, 0x7F807F, 0x0F1E2D, 0x3C4B5A,
        0x69788F, 0xA5B4C3, 0xD2E1F0, 0xFF0102, 0x01FF02, 0x0201FF, 0x808182, 0xC0C1C2 };
    public const int Width = 256, Height = 56;   // strip, press row, response, patch
}

// A screen rectangle read into an int[] of 0xRRGGBB.
class Grab : IDisposable
{
    public readonly int X, Y, W, H;
    public readonly int[] Px;
    readonly Bitmap bmp;
    readonly Graphics g;

    public Grab(int x, int y, int w, int h)
    {
        X = x; Y = y; W = w; H = h;
        bmp = new Bitmap(w, h, PixelFormat.Format32bppRgb);
        g = Graphics.FromImage(bmp);
        Px = new int[w * h];
    }

    public void Take()
    {
        IntPtr dst = g.GetHdc();
        IntPtr src = Native.GetDC(IntPtr.Zero);
        Native.BitBlt(dst, 0, 0, W, H, src, X, Y, Native.SRCCOPY | Native.CAPTUREBLT);
        Native.ReleaseDC(IntPtr.Zero, src);
        g.ReleaseHdc(dst);
        var data = bmp.LockBits(new Rectangle(0, 0, W, H), ImageLockMode.ReadOnly, PixelFormat.Format32bppRgb);
        for (int row = 0; row < H; row++)
            Marshal.Copy(data.Scan0 + row * data.Stride, Px, row * W, W);
        bmp.UnlockBits(data);
    }

    public int At(int x, int y) { return x < 0 || y < 0 || x >= W || y >= H ? -1 : Px[y * W + x] & 0xFFFFFF; }

    public void Dispose() { g.Dispose(); bmp.Dispose(); }
}

static class Colours
{
    public static char Kind(int c)
    {
        if (c < 0) return '?';
        int r = c >> 16 & 255, g = c >> 8 & 255, b = c & 255;
        if (r < 64 && g < 64 && b < 64) return 'K';
        if (r > 192 && g > 192 && b > 192) return 'W';
        if (r > 192 && g < 64 && b < 64) return 'R';
        if (r < 64 && g < 64 && b > 192) return 'B';
        return '?';
    }
}

// What one capture shows, decoded.
struct State
{
    public int Counter, Presses, StripX;
    public bool Valid;
    public char Response;

    public bool Same(State o)
    {
        return o.Counter == Counter && o.Valid == Valid && o.Response == Response && o.Presses == Presses && o.StripX == StripX;
    }
}

static class Decode
{
    // Block centre of block i in row r (0: counter, 1: presses), origin ox,oy in grab pixels.
    static char Block(Grab g, int ox, int oy, int s, int i, int row)
    {
        return Colours.Kind(g.At(ox + (i * 8 + 4) * s, oy + (row == 0 ? 4 : 16) * s));
    }

    public static bool Sync(Grab g, int ox, int oy, int s, int row)
    {
        return Block(g, ox, oy, s, 0, row) == 'K' && Block(g, ox, oy, s, 1, row) == 'W' &&
               Block(g, ox, oy, s, 2, row) == 'K' && Block(g, ox, oy, s, 3, row) == 'W';
    }

    public static State Read(Grab g, int ox, int oy, int s)
    {
        var st = new State { Counter = -1, Presses = -1, StripX = g.X + ox, Response = '?' };
        if (Sync(g, ox, oy, s, 0) && Block(g, ox, oy, s, 21, 0) == 'K')
        {
            int v = 0, ones = 0;
            bool ok = true;
            for (int i = 0; i < 16 && ok; i++)
            {
                char k = Block(g, ox, oy, s, 4 + i, 0);
                ok = k == 'K' || k == 'W';
                v = v << 1 | (k == 'W' ? 1 : 0);
                ones += k == 'W' ? 1 : 0;
            }
            char p = Block(g, ox, oy, s, 20, 0);
            if (ok && (p == 'W') == ((ones & 1) == 1) && (p == 'W' || p == 'K'))
            {
                st.Counter = v;
                st.Valid = true;
            }
        }
        if (Sync(g, ox, oy, s, 1))
        {
            int v = 0;
            bool ok = true;
            for (int i = 0; i < 8 && ok; i++)
            {
                char k = Block(g, ox, oy, s, 4 + i, 1);
                ok = k == 'K' || k == 'W';
                v = v << 1 | (k == 'W' ? 1 : 0);
            }
            if (ok) st.Presses = v;
        }
        char r = Colours.Kind(g.At(ox + 200 * s, oy + 16 * s));
        st.Response = r == 'R' || r == 'B' ? r : '?';
        return st;
    }

    // The strip's top left corner in a grab: black block 0 with white to its left and above.
    public static bool Find(Grab g, int s, out int fx, out int fy)
    {
        for (int y = 1; y < g.H - 32 * s; y++)
            for (int x = 1; x < g.W - 216 * s; x++)
            {
                if (Colours.Kind(g.At(x, y)) != 'K' || Colours.Kind(g.At(x - 1, y)) != 'W' ||
                    Colours.Kind(g.At(x, y - 1)) != 'W' || Colours.Kind(g.At(x + 8 * s, y)) != 'W' ||
                    Colours.Kind(g.At(x + 8 * s - 1, y)) != 'K')
                    continue;
                if (Sync(g, x, y, s, 0) && Sync(g, x, y, s, 1) && Block(g, x, y, s, 21, 0) == 'K')
                {
                    fx = x; fy = y;
                    return true;
                }
            }
        fx = fy = -1;
        return false;
    }

    // Along the counter row only: where the sync pattern is now (a window being dragged).
    public static int FindInRow(Grab g, int oy, int s, int near)
    {
        int best = -1;
        for (int x = 1; x < g.W - 216 * s; x++)
            if (Colours.Kind(g.At(x, oy)) == 'K' && Colours.Kind(g.At(x - 1, oy)) == 'W' &&
                Colours.Kind(g.At(x + 8 * s, oy)) == 'W' && Colours.Kind(g.At(x + 8 * s - 1, oy)) == 'K' &&
                Sync(g, x, oy, s, 0))
                if (best < 0 || Math.Abs(x - near) < Math.Abs(best - near))
                    best = x;
        return best;
    }

    public static string Patch(Grab g, int ox, int oy, int s)
    {
        var parts = new List<string>();
        for (int i = 0; i < 16; i++)
            parts.Add(g.At(ox + (16 * i + 8) * s, oy + 48 * s).ToString("X6"));
        return string.Join(" ", parts);
    }
}

class Log
{
    readonly StreamWriter w;
    public readonly Stopwatch Clock = Stopwatch.StartNew();
    State last = new State { Counter = int.MinValue };

    public Log(string path)
    {
        w = new StreamWriter(path, false, Encoding.ASCII);
        w.WriteLine("kind,t_ms,counter,valid,response,presses,strip_x,info");
    }

    public double Now { get { return Clock.Elapsed.TotalMilliseconds; } }

    public void Event(string kind, string info = "", double t = -1)
    {
        lock (w)
            w.WriteLine(string.Format(CultureInfo.InvariantCulture, "{0},{1:F3},,,,,,{2}", kind, t < 0 ? Now : t, info));
    }

    public void Cap(State s, double t)
    {
        if (s.Same(last)) return;
        last = s;
        lock (w)
            w.WriteLine(string.Format(CultureInfo.InvariantCulture, "cap,{0:F3},{1},{2},{3},{4},{5},",
                                      t, s.Counter, s.Valid ? 1 : 0, s.Response, s.Presses, s.StripX));
    }

    public void Close() { lock (w) w.Close(); }
}

static class Program
{
    static Dictionary<string, string> Args(string[] a)
    {
        var d = new Dictionary<string, string>();
        for (int i = 1; i < a.Length; i++)
            if (a[i].StartsWith("--"))
                d[a[i].Substring(2)] = i + 1 < a.Length && !a[i + 1].StartsWith("--") ? a[++i] : "1";
        return d;
    }

    static long NetBytes()
    {
        long n = 0;
        foreach (var nic in NetworkInterface.GetAllNetworkInterfaces())
            if (nic.OperationalStatus == OperationalStatus.Up && nic.NetworkInterfaceType != NetworkInterfaceType.Loopback)
            {
                var st = nic.GetIPv4Statistics();
                n += st.BytesReceived + st.BytesSent;
            }
        return n;
    }

    static bool Locate(out int x, out int y, out int s)
    {
        var vs = SystemInformation.VirtualScreen;
        using (var g = new Grab(vs.X, vs.Y, vs.Width, vs.Height))
        {
            g.Take();
            for (s = 1; s <= 2; s++)
                if (Decode.Find(g, s, out x, out y))
                {
                    x += vs.X; y += vs.Y;
                    return true;
                }
        }
        x = y = s = -1;
        return false;
    }

    static int Main(string[] argv)
    {
        Native.SetProcessDPIAware();
        Native.timeBeginPeriod(1);
        if (argv.Length == 0)
        {
            Console.Error.WriteLine("abcap locate | first [--launch \"prog args\"] [--timeout S] --out F | run --window T --seconds N --out F [--keys A-B] [--circle X,Y] [--drag X,Y,DX] | selftest --out F");
            return 2;
        }
        var opt = Args(argv);
        switch (argv[0])
        {
            case "locate":
                {
                    int x, y, s;
                    if (!Locate(out x, out y, out s))
                    {
                        Console.WriteLine("not found: abscene must be on screen, shown at scale 1 or 2");
                        return 1;
                    }
                    Console.WriteLine("scale {0}", s);
                    Console.WriteLine("strip {0},{1} {2}x{3}", x, y, 176 * s, 8 * s);
                    Console.WriteLine("presses {0},{1} {2}x{3}", x, y + 12 * s, 96 * s, 8 * s);
                    Console.WriteLine("response {0},{1} {2}x{3}", x + 184 * s, y, 32 * s, 32 * s);
                    Console.WriteLine("patch {0},{1} {2}x{3}", x, y + 40 * s, 256 * s, 16 * s);
                    return 0;
                }
            case "run":
                return Run(opt, null);
            case "selftest":
                return SelfTest(opt);
            case "first":
                return First(opt);
        }
        Console.Error.WriteLine("unknown mode " + argv[0]);
        return 2;
    }

    // ---------------------------------------------------------------- first picture

    // Time from starting a client (--launch "program args", started here) until
    // abscene's strip shows on the PC screen. Each look is a whole-screen grab,
    // so the time is known to one grab (printed as step_ms).
    static int First(Dictionary<string, string> opt)
    {
        double timeout = opt.ContainsKey("timeout") ? double.Parse(opt["timeout"], CultureInfo.InvariantCulture) : 60;
        string outPath = opt.ContainsKey("out") ? opt["out"] : "first.csv";
        var clock = System.Diagnostics.Stopwatch.StartNew();
        int x, y, s;
        if (Locate(out x, out y, out s))
        {
            Console.WriteLine("abscene is already on screen: hide the old client first");
            return 1;
        }
        double step = 0;
        if (opt.ContainsKey("launch"))
        {
            string cmd = opt["launch"].Trim();
            string exe = cmd, rest = "";
            if (cmd.StartsWith("\""))
            {
                int end = cmd.IndexOf('"', 1);
                exe = cmd.Substring(1, end - 1);
                rest = cmd.Substring(end + 1).Trim();
            }
            else if (cmd.IndexOf(' ') > 0)
            {
                exe = cmd.Substring(0, cmd.IndexOf(' '));
                rest = cmd.Substring(cmd.IndexOf(' ') + 1);
            }
            clock.Restart();
            System.Diagnostics.Process.Start(exe, rest);
        }
        else
            clock.Restart();
        while (clock.Elapsed.TotalSeconds < timeout)
        {
            double before = clock.Elapsed.TotalMilliseconds;
            bool found = Locate(out x, out y, out s);
            step = Math.Max(step, clock.Elapsed.TotalMilliseconds - before);
            if (found)
            {
                double t = clock.Elapsed.TotalMilliseconds;
                File.WriteAllText(outPath, string.Format(CultureInfo.InvariantCulture,
                    "kind,t_ms,step_ms\nfirst,{0:F1},{1:F1}\n", t, step));
                Console.WriteLine(string.Format(CultureInfo.InvariantCulture, "first picture after {0:F0} ms (one look takes up to {1:F0} ms)", t, step));
                return 0;
            }
        }
        Console.WriteLine("no picture within the timeout");
        return 1;
    }

    // ---------------------------------------------------------------- run

    static int Run(Dictionary<string, string> opt, Func<Log, double, bool> pulse)
    {
        string title = opt.ContainsKey("window") ? opt["window"] : null;
        double seconds = opt.ContainsKey("seconds") ? double.Parse(opt["seconds"], CultureInfo.InvariantCulture) : 60;
        string outPath = opt.ContainsKey("out") ? opt["out"] : "abcap.csv";
        int sx, sy, s;
        if (!Locate(out sx, out sy, out s))
        {
            Console.Error.WriteLine("abscene not found on screen");
            return 1;
        }
        var log = new Log(outPath);
        var rnd = new Random(1);
        log.Event("start", string.Format("scene={0} scale={1} strip={2},{3} window={4}",
                                         opt.ContainsKey("scene") ? opt["scene"] : "", s, sx, sy, title ?? ""));
        bool drag = opt.ContainsKey("drag");
        var vs = SystemInformation.VirtualScreen;
        // the band the strip can be in while dragged, else just the strip, response and press row
        var grab = drag ? new Grab(vs.X, sy, vs.Width, 32 * s) : new Grab(sx, sy, 216 * s, 32 * s);
        using (var pg = new Grab(sx, sy, Geometry.Width * s, Geometry.Height * s))
        {
            pg.Take();
            log.Event("patch", Decode.Patch(pg, 0, 0, s));
        }

        double end = log.Now + seconds * 1000, nextNet = 0, nextKey = double.MaxValue, nextMove = 0;
        int ka = 0, kb = 0;
        if (opt.ContainsKey("keys"))
        {
            var p = opt["keys"].Split('-');
            ka = int.Parse(p[0]);
            kb = p.Length > 1 ? int.Parse(p[1]) : ka;
            nextKey = log.Now + 1000;
        }
        int[] circle = opt.ContainsKey("circle") ? Array.ConvertAll(opt["circle"].Split(','), int.Parse) : null;
        int[] dragArg = drag ? Array.ConvertAll(opt["drag"].Split(','), int.Parse) : null;
        int step = 0, offset = 0, dir = 2, stripX = sx - vs.X;
        bool down = false, paused = false;

        while (log.Now < end)
        {
            double now = log.Now;
            bool front = title == null || Native.ForegroundTitle().Contains(title);
            if (!front && !paused) log.Event("note", "not foreground");
            if (front && paused) log.Event("note", "foreground again");
            paused = !front;
            if (now >= nextNet)
            {
                log.Event("net", NetBytes().ToString(CultureInfo.InvariantCulture));
                nextNet = now + 1000;
            }
            if (pulse != null)
                pulse(log, now);
            else if (front && now >= nextKey)
            {
                Key(0x20);
                log.Event("key", "space", now);
                nextKey = now + rnd.Next(ka, kb + 1);
            }
            if (front && circle != null && now >= nextMove)
            {
                double a = step++ * 2 * Math.PI / 60;
                Move(circle[0] + (int)(100 * Math.Cos(a)), circle[1] + (int)(100 * Math.Sin(a)));
                log.Event("move", "", now);
                nextMove = now + 1000.0 / 60;
            }
            if (front && dragArg != null && now >= nextMove)
            {
                if (!down)
                {
                    Move(dragArg[0], dragArg[1]);
                    Button(true);
                    down = true;
                    log.Event("down", "0", now);
                }
                else
                {
                    offset += dir;
                    if (offset >= dragArg[2] || offset <= 0) dir = -dir;
                    Move(dragArg[0] + offset, dragArg[1]);
                    log.Event("move", offset.ToString(CultureInfo.InvariantCulture), now);
                }
                nextMove = now + 1000.0 / 60;
            }
            grab.Take();
            double t = log.Now;
            State st;
            if (drag)
            {
                int x = Decode.FindInRow(grab, 0, s, stripX);
                if (x >= 0) stripX = x;
                st = x >= 0 ? Decode.Read(grab, x, 0, s) : new State { Counter = -1, Presses = -1, Response = '?' };
                st.StripX = x >= 0 ? x + grab.X : -1;
            }
            else
                st = Decode.Read(grab, 0, 0, s);
            log.Cap(st, t);
            Thread.Sleep(0);
        }
        if (down)
        {
            Button(false);
            log.Event("up");
        }
        if (!drag)
            using (var pg = new Grab(sx, sy, Geometry.Width * s, Geometry.Height * s))
            {
                pg.Take();
                log.Event("patch", Decode.Patch(pg, 0, 0, s));
            }
        log.Event("net", NetBytes().ToString(CultureInfo.InvariantCulture));
        log.Event("end");
        log.Close();
        grab.Dispose();
        return 0;
    }

    static void Key(ushort vk)
    {
        var ins = new Native.INPUT[2];
        ins[0].type = ins[1].type = 1;
        ins[0].ki.vk = ins[1].ki.vk = vk;
        ins[1].ki.flags = 2;  // KEYEVENTF_KEYUP
        Native.SendInput(2, ins, Marshal.SizeOf(typeof(Native.INPUT)));
    }

    static void Move(int x, int y)
    {
        var vs = SystemInformation.VirtualScreen;
        var ins = new Native.INPUT[1];
        ins[0].type = 0;
        ins[0].mi.dx = (int)((x - vs.X) * 65535.0 / (vs.Width - 1));
        ins[0].mi.dy = (int)((y - vs.Y) * 65535.0 / (vs.Height - 1));
        ins[0].mi.dwFlags = 0x0001 | 0x8000 | 0x4000;  // MOVE | ABSOLUTE | VIRTUALDESK
        Native.SendInput(1, ins, Marshal.SizeOf(typeof(Native.INPUT)));
    }

    static void Button(bool press)
    {
        var ins = new Native.INPUT[1];
        ins[0].type = 0;
        ins[0].mi.dwFlags = press ? 0x0002u : 0x0004u;
        Native.SendInput(1, ins, Marshal.SizeOf(typeof(Native.INPUT)));
    }

    // ---------------------------------------------------------------- selftest

    // A small window that draws what abscene draws: counter at 50 Hz, the
    // response toggled by messages the capture posts to it. No SendInput, no focus.
    class Scene : Form
    {
        public int Counter, Presses;
        public const int WM_PRESS = 0x0400 + 1;

        public Scene()
        {
            Text = "abcap selftest";
            FormBorderStyle = FormBorderStyle.FixedToolWindow;
            StartPosition = FormStartPosition.Manual;
            Location = new Point(40, 40);
            ClientSize = new Size(Geometry.Width + 16, Geometry.Height + 16);
            BackColor = Color.White;
            TopMost = true;
            ShowInTaskbar = false;
            DoubleBuffered = true;
        }

        protected override bool ShowWithoutActivation { get { return true; } }

        protected override CreateParams CreateParams
        {
            get
            {
                var cp = base.CreateParams;
                cp.ExStyle |= 0x08000000 | 0x00000008;  // WS_EX_NOACTIVATE | WS_EX_TOPMOST
                return cp;
            }
        }

        protected override void WndProc(ref Message m)
        {
            if (m.Msg == WM_PRESS)
            {
                Presses++;
                Invalidate();
            }
            base.WndProc(ref m);
        }

        static void Fill(Graphics g, int x, int y, int w, int h, uint rgb)
        {
            using (var b = new SolidBrush(Color.FromArgb((int)(0xFF000000 | rgb))))
                g.FillRectangle(b, x, y, w, h);
        }

        static void Bits(Graphics g, int x, int y, int v, int n)
        {
            for (int i = n - 1; i >= 0; i--, x += 8)
                Fill(g, x, y, 8, 8, (v >> i & 1) != 0 ? 0xFFFFFFu : 0u);
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            int ox = 4, oy = 4, v = Counter & 0xFFFF, ones = 0;
            for (int t = v; t != 0; t >>= 1) ones += t & 1;
            Bits(g, ox, oy, 5, 4);
            Bits(g, ox + 32, oy, v, 16);
            Fill(g, ox + 160, oy, 8, 8, (ones & 1) != 0 ? 0xFFFFFFu : 0u);
            Fill(g, ox + 168, oy, 8, 8, 0);
            Bits(g, ox, oy + 12, 5, 4);
            Bits(g, ox + 32, oy + 12, Presses & 0xFF, 8);
            Fill(g, ox + 184, oy, 32, 32, (Presses & 1) != 0 ? 0x0000FFu : 0xFF0000u);
            for (int i = 0; i < 16; i++)
                Fill(g, ox + 16 * i, oy + 40, 16, 16, Geometry.Patch[i]);
        }
    }

    static int SelfTest(Dictionary<string, string> opt)
    {
        Scene scene = null;
        var ready = new ManualResetEvent(false);
        var ui = new Thread(() =>
        {
            scene = new Scene();
            var timer = new System.Windows.Forms.Timer { Interval = 20 };
            timer.Tick += (o, e) => { scene.Counter++; scene.Invalidate(); };
            scene.Shown += (o, e) => { timer.Start(); ready.Set(); };
            Application.Run(scene);
        });
        ui.SetApartmentState(ApartmentState.STA);
        ui.Start();
        ready.WaitOne();
        Thread.Sleep(300);
        if (!opt.ContainsKey("seconds")) opt["seconds"] = "4";
        double nextPress = 500;
        int rc = Run(opt, (log, now) =>
        {
            if (now < nextPress) return false;
            Native.PostMessage(scene.Handle, Scene.WM_PRESS, IntPtr.Zero, IntPtr.Zero);
            log.Event("key", "post", now);
            nextPress = now + 400;
            return true;
        });
        scene.Invoke(new Action(() => scene.Close()));
        ui.Join();
        return rc;
    }
}
