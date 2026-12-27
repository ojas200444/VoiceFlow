// A pretend call for the Windows check: named Zoom.exe, it uses the microphone for a while and plays a sound.
using System;
using System.Runtime.InteropServices;
using System.Threading;

class Zoom {
    [StructLayout(LayoutKind.Sequential)]
    struct Format { public ushort Tag, Channels; public uint Rate, Bytes; public ushort Align, Bits, Extra; }
    [DllImport("winmm.dll")] static extern int waveInOpen(out IntPtr h, int device, ref Format f, IntPtr cb, IntPtr inst, int flags);
    [DllImport("winmm.dll")] static extern int waveInStart(IntPtr h);
    [DllImport("winmm.dll")] static extern int waveInStop(IntPtr h);
    [DllImport("winmm.dll")] static extern int waveInClose(IntPtr h);

    static void Main(string[] args) {
        var f = new Format { Tag = 1, Channels = 1, Rate = 16000, Bytes = 32000, Align = 2, Bits = 16 };
        IntPtr h;
        int r = waveInOpen(out h, -1, ref f, IntPtr.Zero, IntPtr.Zero, 0);
        Console.WriteLine("open " + r);
        waveInStart(h);
        if (args.Length > 1) new System.Media.SoundPlayer(args[1]).PlayLooping();
        Thread.Sleep(int.Parse(args[0]) * 1000);
        waveInStop(h); waveInClose(h);
    }
}
